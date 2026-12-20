import { parentPort } from "node:worker_threads";

// Simulate an expensive policy evaluation on one isolated worker thread.
let cost = 50;
parentPort.on("message", (id) => {
  cost = Math.min(450, cost + 40);
  const until = performance.now() + cost;
  while (performance.now() < until) {
    // Keep the worker busy without blocking HTTP or the control channel.
  }
  parentPort.postMessage(id);
});
