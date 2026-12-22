import { isIPv6 } from "node:net";
import { setTimeout as sleep } from "node:timers/promises";
import { randomUUID } from "node:crypto";

export function incidentEvent(service, request, error, status, duration) {
  return {
    event_id: randomUUID(),
    service_name: service,
    timestamp: new Date().toISOString(),
    severity: status >= 500 ? "error" : "warning",
    error_type: error.type,
    error_message: error.message,
    stack_trace: error.stack ?? null,
    http_status: status,
    request_id: request.id,
    endpoint: request.path,
    duration_ms: duration,
  };
}

// Keep local logging and injected v1 callbacks independent of remote delivery.
export function createLocalPublisher({
  transport = async () => {},
  onFailure = () => {},
  timeoutMs = 100,
  maxPending = 16,
} = {}) {
  let pending = 0;
  return async (event) => {
    if (pending >= maxPending) return false;
    pending++;
    const controller = new AbortController();
    let timer;
    try {
      const task = Promise.resolve()
        .then(() => transport(event, { signal: controller.signal }))
        .finally(() => {
          pending--;
        });
      await Promise.race([
        task,
        new Promise((_, reject) => {
          timer = setTimeout(() => {
            controller.abort();
            reject(new Error("Publication timed out"));
          }, timeoutMs);
        }),
      ]);
      return true;
    } catch {
      try {
        onFailure();
      } catch {
        /* Logging must not break the caller. */
      }
      return false;
    } finally {
      clearTimeout(timer);
    }
  };
}

// Mirror the backend's variable masks. Send the original representative
// message, never the grouping key, as the incident evidence.
const tlds = new Set(
  "com net org edu gov io co uk de cn hk jp in au ca fr us ru br it es nl sg tw kr ch info biz dev app ai me mil xyz".split(
    " ",
  ),
);
const packageRoots = new Set(
  "com org net io java javax kotlin android scala".split(" "),
);

function maskHost(value) {
  const [name, port] = value.split(":");
  const labels = name.split(".");
  if (
    packageRoots.has(labels[0].toLowerCase()) ||
    (labels.length === 1 && name.toLowerCase() !== "localhost")
  )
    return value;
  const suffix = labels.at(-1).toLowerCase();
  if (!/[a-z]/i.test(name)) return value;
  if (!port) return labels.length > 1 && tlds.has(suffix) ? "<host>" : value;
  if (
    Number(port) < 1 ||
    Number(port) > 65535 ||
    /^(java|py|js|ts|cpp|go|rs)$/.test(suffix)
  )
    return value;
  if (
    labels.length > 1 &&
    !tlds.has(suffix) &&
    labels.some(
      (label) => /^[A-Z]/.test(label) && label !== label.toUpperCase(),
    )
  )
    return value;
  return "<host>";
}

export function maskedMessage(message) {
  return message
    .replace(
      /\[[0-9a-f:.]+\](?::\d+)?|(?<![\w:])[0-9a-f:]*:[0-9a-f:]*:[0-9a-f:.]*/gi,
      (value) => {
        const address = value.split("]")[0].replace(/^\[/, "");
        return isIPv6(address)
          ? value.includes("]:")
            ? "<host>"
            : "<ip>"
          : value;
      },
    )
    .replace(/\S+\.exe\b/gi, "<exe>")
    .replace(/\b(?:\d{1,3}\.){3}\d{1,3}(:\d+)?\b/g, (_, port) =>
      port ? "<host>" : "<ip>",
    )
    .replace(
      /(?<![\w.$-])(?:[a-z\d-]+\.)*[a-z\d-]+(?::\d{1,5})?(?![\w$-]|\.[\w$-])/gi,
      maskHost,
    )
    .replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi, "<uuid>")
    .replace(/\bblk_-?\d+\b/gi, "<blk>")
    .replace(/\b(?:0x[0-9a-f]+|[0-9a-f]{12,})\b/gi, "<hex>")
    .replace(/(?:[a-z]:)?(?:[/\\][\w.-]+)+[/\\]?/gi, "<path>")
    .replace(/(?<![\w.$-])([A-Z]+)\d+(?=\s|$)/g, "$1 <num>")
    .replace(/[-+]?\d+(?:\.\d+)?/g, "<num>")
    .toLowerCase()
    .trim()
    .replace(/\s+/g, " ");
}

// One bounded collection window plus in-flight batches. Every occurrence
// in a group shares one promise and one event ID, including across retries.
export function createPublisher({
  transport,
  onFailure = () => {},
  maxPending = 16,
  aggregateMs = Number(process.env.AGGREGATE_MS ?? 1000),
  timeoutMs = 5000,
} = {}) {
  if (
    !Number.isInteger(aggregateMs) ||
    aggregateMs < 0 ||
    aggregateMs >= 5000 ||
    !Number.isInteger(maxPending) ||
    maxPending < 1
  )
    throw new Error("Invalid publisher bounds");
  const counters = { sent: 0, aggregated: 0, dropped: 0 };
  const groups = new Map();
  const pending = new Set();
  let timer, started;
  function failure() {
    try {
      onFailure();
    } catch {
      /* Logging is best effort. */
    }
  }
  function flush() {
    if (!groups.size) return;
    clearTimeout(timer);
    const batch = [...groups.values()];
    groups.clear();
    const controller = new AbortController();
    const deadline = setTimeout(
      () => controller.abort(),
      Math.max(0, timeoutMs - (performance.now() - started)),
    );
    const sent = batch.map(() => false);
    let finished = false;
    function settle(outcomes) {
      if (finished) return;
      finished = true;
      clearTimeout(deadline);
      let failed = false;
      for (const [i, group] of batch.entries()) {
        const ok = outcomes?.[i] === true;
        counters[ok ? "sent" : "dropped"] += group.event.count;
        group.resolve(ok);
        failed ||= !ok;
      }
      if (failed) failure();
    }
    controller.signal.addEventListener("abort", () => settle(sent), {
      once: true,
    });
    // Retain the slot until even an abort-ignoring transport settles.
    const task = Promise.resolve()
      .then(() =>
        transport(
          batch.map((group) => group.event),
          { signal: controller.signal, sent },
        ),
      )
      .finally(() => pending.delete(task))
      .then(
        (results) => settle(results ?? batch.map(() => true)),
        () => settle(sent),
      );
    pending.add(task);
  }
  function publish(event) {
    const count = event.count ?? 1;
    const key = JSON.stringify([
      event.service_name,
      event.error_type,
      maskedMessage(event.error_message ?? ""),
      event.endpoint,
    ]);
    const existing = groups.get(key);
    if (existing && existing.event.count + count <= 1_000_000) {
      existing.event.count += count;
      counters.aggregated += count;
      if (
        event.severity === "critical" ||
        /^(fatal|critical|emerg|alert)$/i.test(event.level ?? "") ||
        [503, 504].includes(event.http_status)
      ) {
        existing.event.severity = "critical";
        delete existing.event.level;
      }
      return existing.promise;
    }
    if (existing) flush();
    if (pending.size >= maxPending) {
      counters.dropped += count;
      failure();
      return Promise.resolve(false);
    }
    if (!groups.size) {
      started = performance.now();
      timer = setTimeout(flush, Math.min(aggregateMs, timeoutMs));
    }
    let resolve;
    const promise = new Promise((done) => {
      resolve = done;
    });
    groups.set(key, {
      event: { source: "app", ...event, schema_version: "2", count },
      promise,
      resolve,
    });
    if (!aggregateMs || groups.size === 500) flush();
    return promise;
  }
  publish.counters = counters;
  publish.flush = async () => {
    flush();
    await Promise.all(pending);
  };
  return publish;
}

function retryAfter(response) {
  const value = response.headers.get("retry-after");
  if (!value) return 0;
  if (/^\d+$/.test(value)) return Number(value) * 1000;
  return Math.max(0, Date.parse(value) - Date.now()) || 0;
}

export function httpTransport({
  url,
  token,
  fetcher = fetch,
  metrics = false,
  attempts = 4,
  attemptTimeoutMs = 500,
  random = Math.random,
  pause = sleep,
}) {
  const target = new URL(url);
  if (
    !["http:", "https:"].includes(target.protocol) ||
    target.username ||
    target.password
  )
    throw new Error("Invalid incident ingestion URL");
  if (!token) throw new Error("Incident webhook token is required");
  target.pathname = target.pathname.replace(/\/$/, "");
  if (metrics) target.pathname = "/api/metrics";
  else if (!target.pathname.endsWith("/batch")) target.pathname += "/batch";
  return async (batch, { signal, sent = batch.map(() => false) }) => {
    const deadline = AbortSignal.any([signal, AbortSignal.timeout(5000)]);
    let remaining = batch.map((_, index) => index);
    const limit = Math.min(4, Math.max(1, attempts));
    for (let attempt = 0; remaining.length && attempt < limit; attempt++) {
      let delay = 0;
      try {
        const response = await fetcher(target, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(remaining.map((index) => batch[index])),
          signal: AbortSignal.any([
            deadline,
            AbortSignal.timeout(attemptTimeoutMs),
          ]),
          redirect: "error",
        });
        delay = retryAfter(response);
        if (response.ok) {
          const { results } = await response.json();
          if (!Array.isArray(results) || results.length !== remaining.length)
            throw new Error("Missing batch receipt");
          remaining = remaining.filter((index, i) => {
            const status = results[i].status;
            if (status === 202) sent[index] = true;
            return status === 429 || status >= 500;
          });
        } else {
          await response.body?.cancel();
          if (response.status !== 429 && response.status < 500) break;
        }
      } catch {
        if (deadline.aborted) break;
      }
      if (remaining.length && attempt + 1 < limit) {
        if (delay >= 5000) break;
        const jitter = random() * Math.min(2000, 100 * 2 ** attempt);
        try {
          await pause(Math.max(delay, jitter), undefined, { signal: deadline });
        } catch {
          break;
        }
      }
    }
    return sent;
  };
}

// Bucket by completion time, including empty windows. Exact nearest-rank percentiles.
export function requestMetrics(
  service,
  transport,
  onFailure,
  clock = Date.now,
) {
  let start = Math.floor(clock() / 10000) * 10000,
    samples = [],
    client = 0,
    server = 0,
    timer;
  const pending = new Set();
  function advance(at) {
    const batch = [];
    if (at - start >= 1010000) {
      start += Math.floor((at - start) / 10000 - 100) * 10000;
      samples = [];
      client = server = 0;
      onFailure();
    }
    while (at >= start + 10000) {
      samples.sort((a, b) => a - b);
      const n = samples.length;
      const percentile = (p) => samples[Math.ceil(n * p) - 1] ?? null;
      batch.push({
        service_name: service,
        timestamp: new Date(start).toISOString(),
        seconds: 10,
        requests: n,
        count_4xx: client,
        count_5xx: server,
        request_rate: n / 10,
        error_rate: n ? (client + server) / n : 0,
        p50_ms: percentile(0.5),
        p95_ms: percentile(0.95),
      });
      start += 10000;
      samples = [];
      client = server = 0;
    }
    if (!batch.length) return;
    const job = transport(batch, { signal: AbortSignal.timeout(5000) })
      .then((sent) => {
        if (!sent.every(Boolean)) onFailure();
      })
      .catch(onFailure)
      .finally(() => pending.delete(job));
    pending.add(job);
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(
      () => {
        advance(clock());
        schedule();
      },
      Math.max(1, start + 10000 - clock()),
    ).unref();
  }
  schedule();
  return {
    reset(at) {
      start = at;
      samples = [];
      client = server = 0;
      schedule();
    },
    record(at, path, status, ms) {
      if (
        at < start ||
        path.startsWith("/health") ||
        path.startsWith("/simulate")
      )
        return;
      advance(at);
      samples.push(ms);
      if (status >= 500) server++;
      else if (status >= 400) client++;
    },
    async close() {
      clearTimeout(timer);
      advance(clock());
      await Promise.all(pending);
    },
  };
}
