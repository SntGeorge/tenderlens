// Run with: node --test site/tests/*.test.js   (Node is a development tool only; the site itself has no build step and no runtime dependency.)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const I = require("../investigate.js");
const Q = require("../explore-sql.js");

const KEY = "0123456789ab";

test("a route survives build -> parse, and the other parameters are kept", () => {
  const routes = [{ kind: "home" }, { kind: "org", key: KEY }, { kind: "buyer", key: "ffffffffffff" }, { kind: "tender", tid: 901234, lot: 20 },
                  { kind: "tender", tid: 900007, lot: null }, { kind: "list", id: "one_valid_bid_2023" }];
  for (const r of routes) {
    for (const base of ["", "?lang=en", "?y=2023&g=failed&lang=en&f=one_valid_bid"]) {
      const search = I.buildRoute(r, base);
      assert.deepEqual(I.parseRoute(search), r, search);
      const kept = new URLSearchParams(base);
      for (const [k, v] of kept) { assert.equal(new URLSearchParams(search).get(k), v, `${k} lost in ${search}`); }
    }
  }
  assert.equal(I.buildRoute({ kind: "home" }, "?org=" + KEY + "&lang=en"), "?lang=en");                    // leaving a profile drops its parameter only
  assert.equal(I.buildRoute({ kind: "org", key: KEY }, "?tid=900005&lot=2&lang=en"), "?lang=en&org=" + KEY);    // one route at a time
});

test("a malformed route parameter is ignored, never passed on", () => {
  for (const bad of ["?org=XYZ", "?org=0123456789AB", "?org=0123456789abc", "?org=' or 1=1", "?buyer=", "?tid=abc", "?tid=1234567890", "?tid=-900003", "?list=A B", "?list=" + "a".repeat(41), "?lot=3"]) {
    assert.deepEqual(I.parseRoute(bad), { kind: "home" }, bad);
  }
  assert.deepEqual(I.parseRoute("?tid=900005&lot=0"), { kind: "tender", tid: 900005, lot: null });
  assert.deepEqual(I.parseRoute("?tid=900005&lot=1000"), { kind: "tender", tid: 900005, lot: null });
  assert.deepEqual(I.parseRoute("?org=" + KEY + "&buyer=ffffffffffff&tid=900004"), { kind: "org", key: KEY });   // org wins, then buyer, then tender
  assert.equal(I.buildRoute({ kind: "org", key: "not-a-key" }, "?lang=en"), "?lang=en");
});

test("links to profiles carry the language only", () => {
  assert.equal(I.hrefFor({ kind: "org", key: KEY }, "en"), "explore.html?lang=en&org=" + KEY);
  assert.equal(I.hrefFor({ kind: "buyer", key: KEY }, "xx"), "explore.html?buyer=" + KEY);
  assert.equal(I.sourceUrl(1234), null);                                           // synthetic data: no source page
  assert.equal(I.sourceUrl("1234; drop"), null);
});

test("search normalisation: case, diacritics, punctuation and script", () => {
  assert.equal(I.key("NORTHVALE"), I.key("northvale"));
  assert.equal(I.key("Phillmore"), I.key("Filmore"));                               // ph/f and doubled letters fold
  assert.equal(I.key("Café  «Élan», Ltd."), I.key("cafe elan ltd"));               // accents and punctuation go
  assert.equal(I.key("Wexford"), I.key("vexford"));
  assert.equal(I.norm("Ωmega  Co."), "ωmega co");                                    // another script: only lower-cased
  assert.equal(I.norm(null), "");
});

test("search ranks prefix before word start before substring, and ties by weight then label", () => {
  const c = I.candidates("org", [
    { key: "000000000001", name: "Erebuni Medical Center", name_variants: ["EREBUNI MED", "Erebuny Medical Centre"], weight: 5 },
    { key: "000000000002", name: "New Erebuni LLC", weight: 50 },
    { key: "000000000003", name: "Superebuni", weight: 900 },
    { key: "000000000004", name: "Zeta", weight: 1 }]);
  assert.deepEqual(I.rank("erebuny", c).map(x => x.key), ["000000000001", "000000000002", "000000000003"]);   // y/i fold
  assert.deepEqual(I.rank("EREBUNI", c).map(x => x.key), ["000000000001", "000000000002", "000000000003"]);
  assert.deepEqual(I.rank("centre", c).map(x => x.key), ["000000000001"]);           // found through a name variant
  assert.deepEqual(I.rank("erebuni med", c).map(x => x.key), ["000000000001"]);     // every token must match
  assert.deepEqual(I.rank("e", c), []);                                             // fewer than 2 characters: nothing
  assert.deepEqual(I.rank("   ", c), []);
  assert.deepEqual(I.rank("erebuni", c.slice().reverse()).map(x => x.key), I.rank("erebuni", c).map(x => x.key));   // the order never depends on the input order
  assert.equal(I.rank("erebuni", c, 2).length, 2);
});

test("tender lookup binds its values; wildcards in the text are escaped", () => {
  assert.equal(I.tenderLookup("a"), null);
  const n = I.tenderLookup("1234");
  assert.deepEqual(n.params, [1234, "%1234%"]);
  const w = I.tenderLookup("ab_c%d\\e");
  assert.deepEqual(w.params, [-1, "%ab\\_c\\%d\\\\e%"]);
  assert.ok(!/ab_c/.test(w.sql) && w.sql.includes("ILIKE ? ESCAPE"));
});

test("numbers and money in the page language", () => {
  assert.equal(I.formatInt(1234567, "en"), "1,234,567");
  assert.equal(I.formatMoney(1234567.891, "XTS", "en"), "1,234,567.89 XTS");
  assert.equal(I.formatMoney(12.5, "USD", "en"), "12.50 USD");
  assert.equal(I.formatMoney(null, "XTS", "en"), "—");
  assert.equal(I.formatPct(12.34, "en"), "12.3%");
});

test("a masked bidder is never a link", () => {
  const masks = ["Private person or sole trader (name not published)"];
  assert.deepEqual(I.entityRef("org", KEY, "Acme LLC", masks, "en"), { type: "link", text: "Acme LLC", href: "explore.html?lang=en&org=" + KEY });
  assert.deepEqual(I.entityRef("org", null, "Private person or sole trader (name not published)", masks, "en"), { type: "mask", text: "Private person or sole trader (name not published)" });
  assert.equal(I.entityRef("org", KEY, "Private person or sole trader (name not published)", masks, "en").type, "mask");   // even if a key were present
  assert.equal(I.entityRef("org", null, "Acme LLC", masks, "en").type, "text");
  assert.equal(I.entityRef("org", "ZZ", "Acme LLC", masks, "en").type, "text");
});

test("CSV: formula cells are escaped, quotes and line breaks are quoted", () => {
  assert.equal(Q.toCsv(["c"], [{ c: "=1+1" }, { c: "+7" }, { c: "-5" }, { c: "@x" }, { c: "\tx" }, { c: 'a"b' }, { c: "a,b" }, { c: "l1\nl2" }, { c: null }, { c: 5 }, { c: -5 }]).split("\r\n").slice(1, -1).join("|"),
               "'=1+1|'+7|'-5|'@x|'\tx|\"a\"\"b\"|\"a,b\"|\"l1\nl2\"||5|-5");
});

// ---- the table builder, on a minimal fake document
const { fakeDoc, find, dump } = require("./fakedom.js");
const bodyTexts = t => find(t.el, "tbody")[0].children.map(tr => tr.children.map(td => td.children.length ? td.children[0].text : td.text));

test("table: sorts by a click, nulls last, ref cells are links or masks, CSV follows the visible order", () => {
  const rows = [{ n: "Beta LLC", k: KEY, won: 3, mask: false }, { n: "Private person or sole trader (name not published)", k: null, won: 9, mask: true }, { n: "Alpha LLC", k: "ffffffffffff", won: null, mask: false }, { n: "Gamma", k: "aaaaaaaaaaaa", won: 1, mask: false }];
  let saved = null;
  const t = I.makeTable(fakeDoc(), {
    columns: [{ key: "name", label: "Organisation", cell: r => I.entityRef("org", r.k, r.n, ["Private person or sole trader (name not published)"], "en") },
              { key: "won", label: "Lots won", numeric: true, cell: r => (r.won == null ? null : r.won) }],
    rows, sort: { key: "name", dir: 1 }, toCsv: Q.toCsv, csvLabel: "CSV", csvFile: "t.csv", onCsv: (text, name) => { saved = [text, name]; } });
  assert.deepEqual(bodyTexts(t).map(r => r[0]), ["Alpha LLC", "Beta LLC", "Gamma", "Private person or sole trader (name not published)"]);
  const kinds = find(t.el, "tbody")[0].children.map(tr => tr.children[0].children[0]);
  assert.deepEqual(kinds.map(x => [x.tag, x.attrs.href || x.attrs.class || null]), [["a", "explore.html?lang=en&org=ffffffffffff"], ["a", "explore.html?lang=en&org=" + KEY], ["a", "explore.html?lang=en&org=aaaaaaaaaaaa"], ["span", "mask"]]);
  const heads = find(t.el, "thead")[0].children[0].children;
  heads[1].children[0].listeners.click();                                  // numeric column: first click = descending
  assert.deepEqual(bodyTexts(t).map(r => r[1]), ["9", "3", "1", "—"]);        // numbers by value, the empty cell last
  assert.equal(heads[1].attrs["aria-sort"], "descending"); assert.equal(heads[0].attrs["aria-sort"], undefined);
  heads[1].children[0].listeners.click();
  assert.equal(heads[1].attrs["aria-sort"], "ascending");
  const csv = t.csv().split("\r\n");
  assert.equal(csv[0], "name,won"); assert.equal(csv[1], "Gamma,1");       // the exported rows follow the visible order; ref cells export their text
  find(t.el, "button").pop().listeners.click();
  assert.equal(saved[1], "t.csv"); assert.ok(saved[0].startsWith("﻿name,won"));
});

test("network layout: centre in the middle, first ring of at most max1, second ring of at most max2, every node once", () => {
  const rows = [];
  for (let i = 0; i < 14; i++) { rows.push({ a: "c", b: "f" + i, n_tenders: 20 - i }); }
  for (let i = 0; i < 14; i++) { for (let j = 0; j < 5; j++) { rows.push({ a: "f" + i, b: "s" + i + "_" + j, n_tenders: 1 }); } }
  const L = I.networkLayout("c", rows, 10, 30);
  assert.deepEqual(L.pos.c, [L.W / 2, L.H / 2]);
  assert.equal(L.ring1.length, 10);
  assert.equal(L.ring2.length, 30);
  assert.deepEqual(L.ring1, rows.slice(0, 10).map((r) => r.b));
  for (const k of Object.keys(L.pos)) { const [x, y] = L.pos[k]; assert.ok(x >= 0 && x <= L.W && y >= 0 && y <= L.H, k); }
  assert.ok(!("f12" in L.pos));
});

test("network layout: every second-ring company has one first-ring parent, the one it was dealt to", () => {
  const rows = [{ a: "c", b: "f1", n_tenders: 9 }, { a: "c", b: "f2", n_tenders: 8 }, { a: "f1", b: "s1", n_tenders: 3 }, { a: "f2", b: "s1", n_tenders: 2 }, { a: "f2", b: "s2", n_tenders: 1 }];
  const L = require("../netlayout.js").networkLayout("c", rows, 10, 30);
  assert.deepEqual(L.parent, { s1: "f1", s2: "f2" });
});
