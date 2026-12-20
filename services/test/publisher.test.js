import { test } from "node:test";
import assert from "node:assert/strict";
import {
  httpTransport,
  createPublisher,
  incidentEvent,
  maskedMessage,
} from "../shared/events.js";

const event = incidentEvent(
  "payment-service",
  { id: crypto.randomUUID(), path: "/payments" },
  {
    type: "PaymentFailure",
    message: "Processor rejected payment",
    stack: null,
  },
  502,
  1,
);
const config = {
  url: "http://backend.test/api/incidents/events",
  token: "server-only-secret",
};
test("authenticated publication sends a v2 batch to the batch endpoint", async () => {
  let calls = 0;
  const transport = httpTransport({
    ...config,
    fetcher: async (url, options) => {
      calls++;
      assert.equal(url.pathname, "/api/incidents/events/batch");
      assert.equal(options.headers.authorization, "Bearer server-only-secret");
      assert.deepEqual(JSON.parse(options.body), [
        { ...event, schema_version: "2", count: 1, source: "app" },
      ]);
      assert.equal(options.redirect, "error");
      return receipt(202);
    },
  });
  assert.equal(
    await createPublisher({ transport, aggregateMs: 0, timeoutMs: 2000 })(
      event,
    ),
    true,
  );
  assert.equal(calls, 1);
});
test("transient failures retry with the same event id", async () => {
  const payloads = [];
  const transport = httpTransport({
    ...config,
    fetcher: async (_url, options) => {
      payloads.push(options.body);
      return payloads.length < 3
        ? new Response("{}", { status: 503 })
        : receipt(202);
    },
  });
  assert.equal(
    await createPublisher({ transport, aggregateMs: 0, timeoutMs: 2000 })(
      event,
    ),
    true,
  );
  assert.equal(payloads.length, 3);
  assert.equal(new Set(payloads).size, 1);
});
test("permanent rejection does not retry or reveal credentials", async () => {
  let calls = 0;
  const transport = httpTransport({
    ...config,
    fetcher: async () => {
      calls++;
      return new Response("{}", { status: 401 });
    },
  });
  assert.deepEqual(
    await transport([event], { signal: new AbortController().signal }),
    [false],
  );
  assert.equal(calls, 1);
});
test("backend outage is bounded and returns publication failure", async () => {
  let calls = 0;
  const transport = httpTransport({
    ...config,
    fetcher: async () => {
      calls++;
      throw new Error("offline");
    },
  });
  assert.equal(
    await createPublisher({ transport, aggregateMs: 0, timeoutMs: 2000 })(
      event,
    ),
    false,
  );
  assert.equal(calls, 4);
});
test("backend timeout aborts requests and retry budget", async () => {
  let calls = 0;
  const transport = httpTransport({
    ...config,
    attemptTimeoutMs: 5,
    random: () => 0.99,
    fetcher: async (_url, { signal }) => {
      calls++;
      return new Promise((_, reject) =>
        signal.addEventListener("abort", () => reject(new Error("timeout")), {
          once: true,
        }),
      );
    },
  });
  assert.equal(
    await createPublisher({ transport, aggregateMs: 0, timeoutMs: 40 })(event),
    false,
  );
  assert.equal(calls, 1);
});
test("unsafe transport configuration is rejected", () => {
  assert.throws(() =>
    httpTransport({ url: "file:///tmp/event", token: "secret" }),
  );
  assert.throws(() => httpTransport({ url: config.url, token: "" }));
  assert.throws(() =>
    httpTransport({
      url: "http://user:password@backend.test",
      token: "secret",
    }),
  );
});

test("actual producer payload validates against the v1 JSON Schema", async () => {
  const { readFileSync } = await import("node:fs");
  const { default: Ajv } = await import("ajv/dist/2020.js");
  const { default: addFormats } = await import("ajv-formats");
  const ajv = new Ajv();
  addFormats(ajv);
  const validate = ajv.compile(
    JSON.parse(
      readFileSync(new URL("../incident-event.schema.json", import.meta.url)),
    ),
  );
  assert.equal(validate(event), true, JSON.stringify(validate.errors));
  assert.equal(validate({ ...event, event_id: "bad" }), false);
  assert.equal(validate({ ...event, extra: "rejected" }), false);
});

function receipt(...statuses) {
  return Response.json(
    { results: statuses.map((status) => ({ status })) },
    { status: 202 },
  );
}

test("a fixed window groups masked messages, preserves criticality and separates keys", async () => {
  const batches = [];
  const send = createPublisher({
    transport: async (events) => {
      batches.push(events);
    },
  });
  const first = { ...event, error_message: "disk 123 at 10.1.2.3" };
  const one = send(first);
  const two = send({
    ...first,
    event_id: crypto.randomUUID(),
    http_status: 503,
    error_message: "disk 896 at 10.2.3.4",
  });
  assert.equal(one, two);
  for (const change of [
    { service_name: "other" },
    { error_type: "Other" },
    { endpoint: "/other" },
    { error_message: "unrelated" },
  ])
    void send({ ...first, event_id: crypto.randomUUID(), ...change });
  assert.equal(batches.length, 0);
  await send.flush();
  assert.equal(await one, true);
  assert.equal(batches.length, 1);
  assert.equal(batches[0].length, 5);
  assert.equal(batches[0][0].count, 2);
  assert.equal(batches[0][0].severity, "critical");
  assert.deepEqual(send.counters, { sent: 6, aggregated: 1, dropped: 0 });
});

test("partial receipt retries only busy items and honors Retry-After", async () => {
  const calls = [],
    delays = [];
  const transport = httpTransport({
    ...config,
    random: () => 0.5,
    pause: async (ms) => {
      delays.push(ms);
    },
    fetcher: async (_, options) => {
      calls.push(JSON.parse(options.body));
      if (calls.length === 1) {
        const result = receipt(202, 429, 422);
        result.headers.set("Retry-After", "1");
        return result;
      }
      if (calls.length === 2) return new Response("", { status: 503 });
      return receipt(202);
    },
  });
  const items = [
    event,
    { ...event, event_id: crypto.randomUUID() },
    { ...event, event_id: crypto.randomUUID() },
  ];
  assert.deepEqual(
    await transport(items, { signal: new AbortController().signal }),
    [true, true, false],
  );
  assert.deepEqual(delays, [1000, 100]);
  assert.deepEqual(calls, [items, [items[1]], [items[1]]]);
});

test("four attempts apply full jitter and report drops by count", async () => {
  const delays = [];
  const send = createPublisher({
    aggregateMs: 0,
    transport: httpTransport({
      ...config,
      random: () => 0.25,
      pause: async (ms) => {
        delays.push(ms);
      },
      fetcher: async () => new Response("", { status: 503 }),
    }),
  });
  assert.equal(await send({ ...event, count: 7 }), false);
  assert.deepEqual(delays, [25, 50, 100]);
  assert.equal(send.counters.dropped, 7);
});

test("full batches flush and saturation stays bounded", async () => {
  const batches = [];
  const send = createPublisher({
    maxPending: 1,
    transport: async (events) => {
      batches.push(events);
    },
  });
  for (let i = 0; i < 500; i++)
    void send({ ...event, endpoint: "/" + i, event_id: crypto.randomUUID() });
  assert.equal(await send(event), false);
  await send.flush();
  assert.equal(batches[0].length, 500);
  assert.deepEqual(send.counters, { sent: 500, aggregated: 0, dropped: 1 });
});

test("the aggregation timer sends once without an explicit flush", async () => {
  const requests = [];
  const send = createPublisher({
    aggregateMs: 10,
    transport: async (batch) => {
      requests.push(batch);
    },
  });
  const result = send(event);
  void send({ ...event, event_id: crypto.randomUUID() });
  assert.equal(await result, true);
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0].count, 2);
});

test("publisher masks IDs, hosts and paths without merging Java classes", () => {
  assert.equal(
    maskedMessage("Failed blk_-12 from 10.1.2.3:8080 in /var/log/test"),
    maskedMessage("Failed blk_34 from node.example.com:80 in /other/file"),
  );
  assert.equal(
    maskedMessage("Job 0x123 ::1"),
    maskedMessage("Job 0xabc fe80::2"),
  );
  assert.notEqual(
    maskedMessage("org.apache.Job.run:12"),
    maskedMessage("org.apache.Task.run:32"),
  );
  assert.equal(maskedMessage("abc.exe " + crypto.randomUUID()), "<exe> <uuid>");
});

test("a deadline preserves already accepted items on a partial retry", async () => {
  const send = createPublisher({
    timeoutMs: 100,
    transport: httpTransport({
      ...config,
      fetcher: async () => {
        const response = receipt(202, 429);
        response.headers.set("Retry-After", "1");
        return response;
      },
    }),
  });
  const first = send(event);
  const second = send({
    ...event,
    event_id: crypto.randomUUID(),
    endpoint: "/other",
  });
  await send.flush();
  assert.equal(await first, true);
  assert.equal(await second, false);
  assert.deepEqual(send.counters, { sent: 1, aggregated: 0, dropped: 1 });
});

test("a completed request frees capacity before its caller resumes", async () => {
  const send = createPublisher({
    maxPending: 1,
    aggregateMs: 0,
    transport: async () => {},
  });
  assert.equal(await send(event), true);
  assert.equal(await send({ ...event, event_id: crypto.randomUUID() }), true);
  assert.equal(send.counters.dropped, 0);
});

test("masking distinguishes numeric fields and packages from hosts", () => {
  assert.equal(
    maskedMessage(
      "status:500 retry:3 worker:3 com.google.common.io com.example.app",
    ),
    "status:<num> retry:<num> worker:<num> com.google.common.io com.example.app",
  );
  assert.equal(
    maskedMessage("localhost:80 www.google.com proxy.cse.cuhk.edu.hk:5070"),
    "<host> <host> <host>",
  );
});
