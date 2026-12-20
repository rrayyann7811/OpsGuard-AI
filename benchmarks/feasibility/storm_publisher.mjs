// Drive the actual service publisher at a fixed total offered rate.
import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";
import {
  createPublisher,
  httpTransport,
} from "../../services/shared/events.js";

const { url, token, events, rate, seconds } = JSON.parse(
  readFileSync(0, "utf8"),
);
const latencies = [];
const services = ["user-service", "order-service", "payment-service"];
const publishers = services.map(() =>
  createPublisher({
    aggregateMs: 1000,
    transport: httpTransport({
      url,
      token,
      fetcher: async (...args) => {
        const start = performance.now();
        const response = await fetch(...args);
        if (response.status === 202) latencies.push(performance.now() - start);
        return response;
      },
    }),
  }),
);
const emitted = Math.floor(rate * seconds);
const start = performance.now();
for (let i = 0; i < emitted; i++) {
  const delay = start + (1000 * i) / rate - performance.now();
  if (delay > 0) await sleep(delay);
  const service = i % publishers.length;
  void publishers[service]({
    ...events[i % events.length],
    service_name: services[service],
    event_id: randomUUID(),
  });
}
const emissionMs = performance.now() - start;
await Promise.all(publishers.map((p) => p.flush()));
const counters = { sent: 0, aggregated: 0, dropped: 0 };
for (const p of publishers)
  for (const name of Object.keys(counters)) counters[name] += p.counters[name];
latencies.sort((a, b) => a - b);
console.log(
  JSON.stringify({
    emitted,
    ...counters,
    emission_ms: emissionMs,
    responses_202: latencies.length,
    p99_202_ms: latencies[Math.ceil(latencies.length * 0.99) - 1] ?? null,
  }),
);
