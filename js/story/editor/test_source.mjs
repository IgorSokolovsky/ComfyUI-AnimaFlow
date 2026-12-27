/** Rules every editor file keeps: nothing global, no markup from data, no style outside the editor. */
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";

const here = new URL("./", import.meta.url);
const read = (name) => readFileSync(new URL(name, here), "utf8");
const modules = readdirSync(here).filter((name) => name.endsWith(".mjs") && !name.startsWith("test_"));
const sheets = readdirSync(new URL("css/", here)).filter((name) => name.endsWith(".css"));

for (const name of modules) {
  const text = read(name);
  for (const banned of [/\.getElementById\(/, /\b(alert|confirm|prompt)\s*\(\s*["'`]/, /window\.(alert|confirm|prompt)/, /innerHTML|outerHTML|insertAdjacentHTML/,
    /position:\s*["']?fixed/, /crossorigin/i, /Array\.isArray\([^)]*\.size\)/, /\bfetch\(/]) {
    assert.doesNotMatch(text, banned, name);
  }
}

// Selectors of one stylesheet, with at-rule wrappers looked into and keyframes skipped.
function selectors(css) {
  const found = [];
  let rest = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "");
  rest = rest.replace(/@(media|container|supports)[^{]*\{/g, "");
  for (const match of rest.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    // Commas inside brackets, such as :not(a, b), do not separate selectors.
    for (const selector of match[1].split(/,(?![^()]*\))/)) found.push({ selector: selector.trim(), body: match[2] });
  }
  return found;
}

let count = 0;
for (const name of sheets) {
  for (const { selector, body } of selectors(read("css/" + name))) {
    count += 1;
    assert.match(selector, /^\.wtn-studio(?![\w-])/, name + ": " + selector);
    if (/position:\s*fixed/.test(body)) assert.match(selector, /\.full\b|\.dlg\b/, name + ": " + selector);
    const size = body.match(/(?:^|[;\s])font(?:-size)?:\s*(?:\d{3}\s+)?([\d.]+)px/);
    if (size) assert.ok(Number(size[1]) >= 12, name + ": text under 12px in " + selector);
  }
}
assert.ok(count > 200, "the selector reader found the rules");

for (const name of [...modules, ...sheets.map((sheet) => "css/" + sheet)]) assert.ok(read(name).split("\n").length <= 300, name + " is too long");
assert.ok(statSync(new URL("../index.js", here)).size < 3072, "index.js stays small");

console.log("test_source: ok");
