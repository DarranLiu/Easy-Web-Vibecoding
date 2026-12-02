const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const read = name => fs.readFileSync(path.join(__dirname,"../ui",name),"utf8");
const html = read("index.html"), script = ["workspace.js","workbench.js","tasks.js","web-layout.js","deploy.js","updates.js"].map(read).join("\n");
test("every desktop action and status has a corresponding element", () => {
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
  assert.equal(new Set(ids).size, ids.length);
  for (const m of script.matchAll(/(?:\$|action|wire)\("([^"]+)"(?=\s*[,\)])/g)) assert.ok(ids.includes(m[1]),m[1]);
});
test("the packaged workspace loads local terminal assets", () => {
  for (const asset of ["vendor/xterm.min.css","vendor/xterm.min.js","vendor/addon-fit.min.js","workspace.js","workbench.js","updates.js","deploy.js","tasks.js","web-layout.js","web-layout.css","vendor/web-workspace.css","vendor/lucide.min.js"]) assert.ok(html.includes('"'+asset+'"'));
  assert.doesNotMatch(html, /<script[^>]+src="https?:/i);
});
