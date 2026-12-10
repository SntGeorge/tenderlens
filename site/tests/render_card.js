// Renders cards with the real code (site/investigate.js) and the real strings (site/i18n/<lang>.json) on a fake document.
// Reads JSON from stdin: { lang, tenders: [{ tender, lots, bids, cardLot? }] }; prints JSON: [{ tid, text }] (a line-based dump). Used by tests/test_investigate_js.py.
"use strict";
const fs = require("fs"), path = require("path");
const I = require("../investigate.js"), Q = require("../explore-sql.js"), { fakeDoc, dump } = require("./fakedom.js");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const strings = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "i18n", input.lang + ".json"), "utf8"));
const fill = (s, p) => s.replace(/\{([^}|]+)(?:\|([\w:]+))?\}/g, (m, k) => (p && p[k] != null ? String(p[k]) : m));
const t = (k, p) => (strings[k] == null ? k : fill(strings[k], p));
const MASKS = ["Private person or sole trader (name not published)"];
const label = prefix => v => (v == null ? "" : strings[prefix + v] || v);
const out = input.tenders.map(x => {
  const card = I.renderCard(fakeDoc(), x, { t, lang: input.lang, masks: MASKS, flags: Q.FLAGS, typeLabel: label("x.type."), statusLabel: label("x.status."), groupLabel: label("x.group."),
                                          cardLot: x.cardLot == null ? null : x.cardLot, toCsv: Q.toCsv, onCsv: () => {}, onClose: () => {} });
  return { tid: x.tender.tid, text: dump(card).join("\n") };
});
process.stdout.write(JSON.stringify(out));
