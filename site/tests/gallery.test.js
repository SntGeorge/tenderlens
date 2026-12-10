"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const G = require("../gallery.js");

test("beeswarm: no two dots overlap within the room, every dot keeps its x, the middle line first", () => {
  const xs = [];
  for (let i = 0; i < 200; i++) { xs.push(100 + (i * 37) % 300); }
  const r = 3, off = G.beeswarm(xs, r, 40);
  assert.equal(off.length, xs.length);
  for (let i = 0; i < xs.length; i++) {
    assert.ok(Math.abs(off[i]) <= 40);
    for (let j = 0; j < i; j++) {
      const dx = xs[i] - xs[j], dy = off[i] - off[j];
      if (Math.abs(off[i]) < 40 && Math.abs(off[j]) < 40) { assert.ok(dx * dx + dy * dy >= (2 * r) ** 2 - 1e-6, `${i} and ${j} overlap`); }
    }
  }
  assert.deepEqual(G.beeswarm([10, 100, 200], 3, 20), [0, 0, 0]);
});

test("csv: a header and quoted cells where needed", () => {
  assert.equal(G.toCsv(["a", "b"], [[1, "x,y"], [2, 'say "hi"']]), 'a,b\n1,"x,y"\n2,"say ""hi"""\n');
});

test("niceMax rounds up to a readable axis end", () => {
  assert.equal(G.niceMax(52 * 1.15), 60);
  assert.equal(G.niceMax(23), 25);
  assert.equal(G.niceMax(0), 1);
});

test("the tables behind the charts have one cell per column", () => {
  const gallery = require("../data/gallery.json");
  const A = { t: (k) => k, LOCALE: { en: "en-US" }, state: { lang: "en" } };
  for (const id of ["line", "season", "swarm", "conc", "small", "funnel", "net"]) {
    const tb = G.tableOf(id, { gallery, network: { pairs: [{ a: "a", b: "b", na: "A", nb: "B", n_tenders: 2, n_lots: 3 }] } }, A);
    assert.ok(tb.rows.length > 0, id);
    for (const r of tb.rows) { assert.equal(r.length, tb.head.length, id); }
    if (tb.csv) { for (const r of tb.csv.rows) { assert.equal(r.length, tb.csv.head.length, id); } }
  }
});
