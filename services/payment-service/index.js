import { createApp } from "../shared/app.js";
const port = Number(process.env.PORT ?? 3003);
if (!Number.isInteger(port) || port < 1 || port > 65535)
  throw new Error("Invalid PORT");
if (
  process.env.ENABLE_FAULT_INJECTION === "true" &&
  process.env.NODE_ENV !== "development"
)
  throw new Error("Fault injection requires NODE_ENV=development");
const app = createApp("payment-service");
const server = app.listen(port, process.env.HOST ?? "127.0.0.1");
server.requestTimeout = 5000;
server.headersTimeout = 5000;
for (const signal of ["SIGINT", "SIGTERM"])
  process.on(signal, () => {
    server.close(async () => {
      await Promise.all([
        app.locals.publisher?.flush(),
        app.locals.metrics?.close(),
      ]);
      process.exit(0);
    });
    setTimeout(() => process.exit(1), 6000).unref();
  });
