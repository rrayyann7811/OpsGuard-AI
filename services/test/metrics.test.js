import { test } from "node:test";
import assert from "node:assert/strict";
import { requestMetrics, httpTransport } from "../shared/events.js";

test("complete windows share batch transport, preserve empty intervals and skip control requests", async () => {
  let at = 0;
  const requests = [];
  const send = httpTransport({
    url: "http://localhost:8000/api/incidents/events",
    token: "local",
    metrics: true,
    fetcher: async (url, options) => {
      const rows = JSON.parse(options.body);
      requests.push({
        url: url.pathname,
        auth: options.headers.authorization,
        rows,
      });
      return new Response(
        JSON.stringify({ results: rows.map(() => ({ status: 202 })) }),
      );
    },
  });
  const metrics = requestMetrics("orders", send, assert.fail, () => at);
  metrics.record(1, "/simulate/window/:name", 500, 999);
  metrics.record(2, "/health", 200, 999);
  for (let i = 1; i <= 20; i++)
    metrics.record(i, "/orders", i === 1 ? 400 : i === 2 ? 504 : 200, 21 - i);
  at = 20000;
  metrics.record(at, "/orders", 200, 8);
  await metrics.close();
  assert.equal(requests.length, 1);
  const [{ auth, url, rows }] = requests;
  assert.equal(auth, "Bearer local");
  assert.equal(url, "/api/metrics");
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0], {
    service_name: "orders",
    timestamp: new Date(0).toISOString(),
    seconds: 10,
    requests: 20,
    request_rate: 2,
    error_rate: 0.1,
    count_4xx: 1,
    count_5xx: 1,
    p50_ms: 10,
    p95_ms: 19,
  });
  assert.equal(rows[1].requests, 0);
  assert.equal(rows[1].p95_ms, null);
});
