import { test } from "node:test";
import assert from "node:assert/strict";
import Ajv from "ajv/dist/2020.js";
import formats from "ajv-formats";
import schema from "../incident-event.v2.schema.json" with { type: "json" };

const validate = formats(new Ajv()).compile(schema);
const log = {
  schema_version: "2", service_name: "hdfs", source: "syslog",
  event_id: crypto.randomUUID(), timestamp: new Date().toISOString(),
  error_type: "DataNode", error_message: "Block lost", level: "FATAL",
};

test("v2 accepts non-HTTP events and bounds aggregate attributes", () => {
  assert.ok(validate(log));
  assert.ok(validate({ ...log, level: undefined, severity: "critical", count: 1_000_000,
    attributes: { active: true, job: 2, ratio: 0.1, text: "x".repeat(512) } }));
  for (const fields of [{ schema_version: 2 }, { service_name: "Bad" }, { count: 0 },
    { count: 1000001 }, { level: "INFO" }, { attributes: { nested: {} } },
    { attributes: { key: "x".repeat(513) } }, { attributes: { ["x".repeat(65)]: 1 } },
    { attributes: Object.fromEntries(Array.from({length: 33}, (_, i) => [i, i])) }]) {
    assert.equal(validate({ ...log, ...fields }), false);
  }
});
