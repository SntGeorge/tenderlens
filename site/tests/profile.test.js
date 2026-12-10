"use strict";
const test = require("node:test"), assert = require("node:assert");
const I = require("../investigate.js"), { fakeDoc, find } = require("./fakedom.js");
const t = (k, p) => k + (p ? JSON.stringify(p) : "");
const org = { org_key: "0123456789ab", name: "A LLC", n_lots_bid: 3, n_lots_bid_awarded: 3, n_lots_won: 1, value_won: 10, n_buyers: 1, n_rejected: 0, n_tenders: 1, name_variants: [] };
const ctx = { t, lang: "en", masks: [], pickName: r => r.name, cpvLabel: d => d, toCsv: () => "", onCsv: () => {} };

test("list routes carry only a valid org key, buyer key and year, and round-trip", () => {
  const r = { kind: "list", id: "org_won", of: "0123456789ab", with: "abcdefabcdef", year: 2022 };
  assert.deepStrictEqual(I.parseRoute(I.buildRoute(r, "?lang=ru")), r);
  assert.deepStrictEqual(I.parseRoute("?list=org_won&of=XYZ&year=22&with=1"), { kind: "list", id: "org_won" });
  assert.strictEqual(I.listHref("nope", { of: "0123456789ab" }, "en"), null);
  assert.strictEqual(I.listHref("org_bid", { of: "0123456789ab" }, "en"), "explore.html?lang=en&list=org_bid&of=0123456789ab");
});

test("the numbers button shows the table to everybody and hides it again", () => {
  const box = I.renderOrgProfile(fakeDoc(), { org, years: [{ year: 2020, n_tenders: 1, n_lots_bid: 3, n_lots_won: 1, value_won: 10 }], buyers: [], lots: [], hist: [] }, ctx);
  const btn = find(box, "button").filter(b => (b.attrs.class || "").includes("numbers"))[0];
  assert.ok(btn); assert.strictEqual(btn.attrs["aria-expanded"], "false");
  const holder = btn.parent.children.filter(c => c.attrs.id === btn.attrs["aria-controls"])[0];
  assert.strictEqual(holder.attrs.class, "sr-only");
  btn.listeners.click();
  assert.strictEqual(btn.attrs["aria-expanded"], "true"); assert.notStrictEqual(holder.attrs.class, "sr-only");
  btn.listeners.click();
  assert.strictEqual(holder.attrs.class, "sr-only");
});

test("a bin belongs to exactly one range and an empty profile renders", () => {
  const bins = [{ lo: null, hi: 0 }, { lo: 0, hi: 1 }, { lo: 1, hi: null }];
  assert.deepStrictEqual([-5, 0, 0.99, 1, 80].map(v => I.binOf(bins, v)), [0, 1, 1, 2, 2]);
  assert.ok(I.renderOrgProfile(fakeDoc(), { org, years: [], buyers: [], lots: [], hist: [] }, ctx));
});
