import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import validate from "../shared/labels.cjs";

const sample = JSON.parse(
  readFileSync(new URL("../../datasets/sample/labels.json", import.meta.url)),
);

test("shared labels enforce complete causes and ordered windows", () => {
  assert.ok(validate(sample));
  for (const key of Object.keys(sample))
    assert.ok(!validate({ ...sample, [key]: undefined }));
  for (const change of [
    { category: "none" },
    { source: "other" },
    { scenario: "baseline" },
    { root_cause_component: null },
    { fault_end: sample.fault_start },
    { fault_end: "bad" },
    { seed: 1.5 },
  ])
    assert.ok(!validate({ ...sample, ...change }));
  const baseline = {
    ...sample,
    scenario: "baseline",
    category: "none",
    root_cause_service: null,
    root_cause_component: null,
    fault_start: null,
    fault_end: null,
  };
  assert.ok(validate(baseline));
  assert.ok(!validate({ ...baseline, category: "config" }));
  assert.ok(!validate({ ...baseline, fault_start: sample.fault_start }));
});
