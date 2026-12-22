import { createHmac, randomUUID } from "node:crypto";
import { connect } from "node:net";
import { Worker } from "node:worker_threads";

// The demo store speaks one newline-delimited JSON request per connection.
function exchange(port, request) {
  return new Promise((resolve, reject) => {
    const socket = connect(Number(port), "127.0.0.1");
    let data = "";
    socket.setEncoding("utf8");
    socket.setTimeout(250, () => socket.destroy(new Error("deadline")));
    socket.on("error", reject);
    socket.on("close", () => reject(new Error("closed")));
    socket.on("data", (chunk) => {
      data += chunk;
      if (data.endsWith("\n")) {
        socket.destroy();
        try {
          resolve(JSON.parse(data));
        } catch (error) {
          reject(error);
        }
      }
    });
    socket.write(JSON.stringify(request) + "\n");
  });
}

export function installRuntime(app, service, env, fail) {
  const key = env.FAULT_CONTROL_TOKEN;
  const signingKey = env.PEER_SIGNING_KEY;
  let accepted = signingKey;
  let offset = 0;
  let currency = "USD";
  let worker;
  let leak;
  const retained = [];
  const sign = (secret, body) =>
    createHmac("sha256", secret).update(body).digest("hex");

  async function store(id, value, delayed = false) {
    try {
      return await exchange(env.STORE_PORT, { service, id, value, delayed });
    } catch (error) {
      if (error.message === "deadline")
        fail(504, "GatewayError", "Request deadline exceeded");
      fail(503, "TransportError", "Connection closed before reply");
    }
  }

  app.post("/simulate/window/:name", (req, res) => {
    if (req.get("authorization") !== `Bearer ${key}`)
      return res.sendStatus(403);
    const name = req.params.name;
    if (
      name === "metrics" &&
      Number.isSafeInteger(req.body?.start) &&
      Math.abs(Date.now() - req.body.start) < 5000
    ) {
      app.locals.metrics?.reset(req.body.start);
      return res.sendStatus(204);
    }
    if (name === "off") {
      accepted = signingKey;
      currency = "USD";
      offset = 0;
      worker?.terminate();
      worker = null;
      clearInterval(leak);
      leak = null;
      retained.length = 0;
    } else if (name === "expired_credentials") accepted = randomUUID();
    else if (name === "clock_skew") offset = 120000;
    else if (name === "bad_config_deploy") currency = "US";
    else if (name === "cpu_saturation" && !worker) {
      // A single shared authorization worker. Excess work queues behind it.
      worker = new Worker(new URL("./policy-worker.js", import.meta.url));
      worker.setMaxListeners(64);
      worker.unref();
    } else if (name === "memory_leak" && !leak) {
      // A process-local watchdog bounds the leak before host memory is at risk.
      leak = setInterval(
        () => {
          retained.push(Buffer.alloc(1024 * 1024, 1));
          if (retained.length >= 32) process.exit(75);
        },
        Math.max(20, Math.min(5000, Number(req.body?.interval) || 500)),
      );
    } else return res.sendStatus(400);
    res.json({ timestamp: new Date().toISOString() });
  });

  app.post("/internal/authorize", async (req, res) => {
    const body = JSON.stringify(req.body);
    if (
      req.get("x-signature") !== sign(accepted, body) ||
      Math.abs(Date.now() - req.body.sent) > 30000
    )
      fail(401, "AccessDenied", "Request rejected");
    if (!/^[A-Z]{3}$/.test(req.body.currency))
      fail(422, "ValidationError", "Invalid currency");
    if (worker) {
      const id = randomUUID();
      const queue = worker;
      await new Promise((resolve) => {
        const finish = (result) => {
          if (result !== id) return;
          clearTimeout(timer);
          queue.off("message", finish);
          resolve();
        };
        const timer = setTimeout(() => finish(id), 1200);
        queue.on("message", finish);
        queue.postMessage(id);
      });
    }
    // The growing cache also makes full scans progressively more expensive.
    const blocked = retained.some((page) => page.includes(0));
    const policy = await store("policy");
    res.json({ allowed: !blocked && policy.allowed });
  });

  app.use(async (req, res, next) => {
    if (req.path.startsWith("/simulate/")) return next();
    if (req.get("x-delay") === key) await store("policy", undefined, true);
    const body = JSON.stringify({ currency, sent: Date.now() + offset });
    let reply;
    try {
      reply = await fetch(env.PEER_URL + "/internal/authorize", {
        method: "POST",
        body,
        redirect: "error",
        headers: {
          "content-type": "application/json",
          "x-signature": sign(signingKey, body),
        },
        signal: AbortSignal.timeout(350),
      });
      if (reply.ok && (await reply.json()).allowed) return next();
      await reply.body?.cancel();
    } catch (error) {
      if (error.name === "TimeoutError")
        fail(504, "GatewayError", "Request deadline exceeded");
      fail(503, "TransportError", "Connection closed before reply");
    }
    fail(502, "GatewayError", "Upstream request rejected");
  });
  return store;
}
