// Renders a buyer profile with the real code and the real strings. stdin: { lang, profiles: [{ buyer, years, suppliers, bases, windows, cpv, peers }] }; stdout: [{ key, text }].
"use strict";
const fs = require("fs"), path = require("path");
const I = require("../investigate.js"), Q = require("../explore-sql.js"), { fakeDoc, dump } = require("./fakedom.js");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const strings = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "i18n", input.lang + ".json"), "utf8"));
const fill = (s, p) => s.replace(/\{([^}|]+)(?:\|([\w:]+))?\}/g, (m, k) => (p && p[k] != null ? String(p[k]) : m));
const t = (k, p) => (strings[k] == null ? k : fill(strings[k], p));
const pick = r => r.name || "";
const cpvLabel = d => (d === "--" ? t("f.cpv_none") : strings["cpv." + d] || "CPV " + d);
const out = input.profiles.map(p => {
  const box = I.renderBuyerProfile(fakeDoc(), p, { t, lang: input.lang, masks: ["Private person or sole trader (name not published)"], pickName: pick, cpvLabel, toCsv: Q.toCsv, onCsv: () => {},
                                                   windowEdges: Q.WINDOW_EDGES, peerMin: Q.PEER_MIN_BUYER_LOTS });
  return { key: p.buyer.buyer_key, text: dump(box).join("\n") };
});
process.stdout.write(JSON.stringify(out));
