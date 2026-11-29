// Renders every formula from a JSON list with the vendored KaTeX and reports
// the ones it cannot parse. Used by apps/content/tests_mathtext.py; needs only
// Node, no npm install.
//   node katex_render.cjs <katex.min.js> <formulas.json>
// formulas.json: [{"id": "...", "tex": "..."}, ...]
const fs = require("fs");
const katex = require(process.argv[2]);
const items = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
let failed = 0;
for (const { id, tex } of items) {
  try {
    katex.renderToString(tex, { throwOnError: true, strict: "error" });
  } catch (error) {
    failed += 1;
    console.log(`${id}: ${tex} :: ${error.message.slice(0, 160)}`);
  }
}
process.exit(failed ? 1 : 0);
