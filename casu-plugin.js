/** vendored casu plug-in signature for wanderlust: declares local facts only; casu declares policy/gates. */
export default {
  project: "wanderlust",
  type: "service",
  traits: ["sqlite", "self-hostable", "synthetic-demo"],
  workpaths: ["new-project"],
  kb: ["taxonomy", "examples", "laziness", "embed"],
  doctorChecks: ["index", "docs", "tests", "plugin", "type-signature", "embed"],
  locations: { index: "index.md", docs: "docs/", tests: "tests/", docgen: "scripts/docgen.py" },
  rollback: "casu deploy rollback wanderlust preview; data file lives outside the staged app dir",
};
