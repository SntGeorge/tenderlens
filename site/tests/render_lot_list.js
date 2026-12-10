// Renders a lot list with the real code and the real strings. stdin: { lang, lists: [{ route, total, rows, details, of, with }] }; stdout: [{ id, text, hrefs }].
"use strict";
const fs = require("fs"), path = require("path");
const I = require("../investigate.js"), { fakeDoc, dump, find, inline } = require("./fakedom.js");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const strings = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "i18n", input.lang + ".json"), "utf8"));
const fill = (s, p) => s.replace(/\{([^}|]+)(?:\|([\w:]+))?\}/g, (m, k) => (p && p[k] != null ? String(p[k]) : m));
const t = (k, p) => (strings[k] == null ? k : fill(strings[k], p));
const pick = r => r.name || "";
const out = input.lists.map(d => {
  const box = I.renderLotList(fakeDoc(), d, { t, lang: input.lang, pickName: pick, typeLabel: x => t("type." + x) });
  const chips = find(box, "li").map(li => "chip: " + inline(li));   // dump() leaves list items out; the chips are what this view is about
  return { id: d.route.id, text: chips.concat(dump(box)).join("\n") };
});
process.stdout.write(JSON.stringify(out));
