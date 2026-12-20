const Ajv = require("ajv");
const ajv = require("ajv-formats")(new Ajv());
const validate = ajv.compile(require("../../datasets/labels.schema.json"));

module.exports = (label) =>
  validate(label) &&
  (label.scenario === "baseline" ||
    Date.parse(label.fault_start) < Date.parse(label.fault_end));

if (require.main === module && !module.exports(JSON.parse(require("fs").readFileSync(0))))
  throw new Error(ajv.errorsText(validate.errors) || "Invalid fault window");
