// Who bids with whom: the radial layout of a company's co-bidders, shared by the explorer's profile (investigate.js) and the home page (gallery.js).
// The centre in the middle, the first ring (the companies it meets most) evenly around it, each first-ring company's own partners in its sector of
// the second ring. rows: pairs { a, b, n_tenders, ... }, the pairs of the centre first, strongest first. Runs under node for the tests.
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); } else { root.TLNetLayout = factory(); }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  function networkLayout(center, rows, max1, max2, size) {
    var ring1 = [], kids = {}, pos = {}, seen = {}, n2 = 0;
    rows.forEach(function (r) { var o = r.a === center ? r.b : r.b === center ? r.a : null; if (o && ring1.indexOf(o) < 0 && ring1.length < max1) { ring1.push(o); } });
    seen[center] = true; ring1.forEach(function (k) { seen[k] = true; kids[k] = []; });
    // the second ring is dealt out in turns, so that every first-ring company shows its strongest partners (rows come strongest first)
    var cand = {}; ring1.forEach(function (k) { cand[k] = []; });
    rows.forEach(function (r) { [[r.a, r.b], [r.b, r.a]].forEach(function (p) { if (cand[p[0]] && !seen[p[1]] && cand[p[0]].indexOf(p[1]) < 0) { cand[p[0]].push(p[1]); } }); });
    for (var more = true; more && n2 < max2;) {
      more = false;
      ring1.forEach(function (k) {
        while (cand[k].length && n2 < max2) { var c = cand[k].shift(); if (!seen[c]) { kids[k].push(c); seen[c] = true; n2++; more = true; return; } }
      });
    }
    var z = size || {}, W = z.W || 680, H = z.H || 520, cx = W / 2, cy = H / 2, R1 = z.R1 || 140, R2 = z.R2 || 228, n1 = Math.max(ring1.length, 1), sector = 2 * Math.PI / n1;
    var r1 = function (v) { return Math.round(v * 10) / 10; };
    pos[center] = [cx, cy];
    ring1.forEach(function (k, i) {
      var a = -Math.PI / 2 + i * sector; pos[k] = [r1(cx + R1 * Math.cos(a)), r1(cy + R1 * Math.sin(a))];
      var c = kids[k], m = c.length;
      c.forEach(function (kk, j) { var b = a + (m > 1 ? (j / (m - 1) - 0.5) * sector * 0.8 : 0); pos[kk] = [r1(cx + R2 * Math.cos(b)), r1(cy + R2 * Math.sin(b))]; });
    });
    var parent = {}; ring1.forEach(function (k) { kids[k].forEach(function (kk) { parent[kk] = k; }); });
    return { pos: pos, ring1: ring1, parent: parent, ring2: Object.keys(pos).filter(function (k) { return k !== center && ring1.indexOf(k) < 0; }), W: W, H: H, cx: cx };
  }
  return { networkLayout: networkLayout };
});
