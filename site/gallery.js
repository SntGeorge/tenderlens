// The home page's gallery: seven ways to draw the same synthetic tenders, lots and bids (data/gallery.json, data/explore/network.json).
// Every chart is plain SVG drawn at the width of its box (so the text stays readable on a phone), one accent colour and greys from style.css,
// direct labels instead of legends, a tooltip on hover or tap, and for each chart a CSV file and a table of the same numbers.
// Text from the data goes in as text, never as markup. The pure helpers (beeswarm, csv, scales) run under node: site/tests/gallery.test.js.
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(null); } else { root.TLGallery = factory(root); }
})(typeof self !== "undefined" ? self : this, function (win) {
  "use strict";
  var SVGNS = "http://www.w3.org/2000/svg";

  // ---------- pure helpers
  function scale(d0, d1, r0, r1) { return function (v) { return d1 === d0 ? (r0 + r1) / 2 : r0 + (v - d0) * (r1 - r0) / (d1 - d0); }; }
  function niceMax(v) {
    if (!(v > 0)) { return 1; }
    var p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
    var steps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
    for (var i = 0; i < steps.length; i++) { if (m <= steps[i] + 1e-9) { return steps[i] * p; } }
    return 10 * p;
  }
  // a beeswarm along x: every point keeps its x and takes the free y offset nearest to the middle line (0, +d, -d, +2d, ...); points that find
  // no room within maxOff stay on the outermost row they tried. xs: pixel positions; returns offsets in the same order.
  function beeswarm(xs, r, maxOff) {
    var order = xs.map(function (x, i) { return i; }).sort(function (a, b) { return xs[a] - xs[b] || a - b; });
    var placed = [], out = new Array(xs.length), d = 2 * r;
    order.forEach(function (i) {
      var x = xs[i], best = null;
      for (var k = 0; best === null; k++) {
        var off = k === 0 ? 0 : (k % 2 ? 1 : -1) * Math.ceil(k / 2) * d * 0.9;
        if (Math.abs(off) > maxOff) { best = off > 0 ? maxOff : -maxOff; break; }
        var free = true;
        for (var j = placed.length - 1; j >= 0 && x - placed[j][0] < d; j--) {
          var dx = x - placed[j][0], dy = off - placed[j][1];
          if (dx * dx + dy * dy < d * d) { free = false; break; }
        }
        if (free) { best = off; }
      }
      out[i] = Math.round(best * 10) / 10;
      placed.push([x, best]);
      placed.sort(function (a, b) { return a[0] - b[0]; });
    });
    return out;
  }
  function csvCell(v) { var s = v == null ? "" : String(v); return /[",\n;]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; }
  function toCsv(head, rows) { return [head].concat(rows).map(function (r) { return r.map(csvCell).join(","); }).join("\n") + "\n"; }

  // ---------- the tables behind the charts: { head: [keys of strings], rows: [[...]] } in plain numbers (CSV) ------------------------------------
  function tableOf(id, D, A) {
    var g = D.gallery, typeName = function (ty) { return A.t("x.b.group." + ty); };
    if (id === "line") { return { head: ["g.c.year", "g.c.lots", "g.c.one_valid", "g.c.share"], rows: g.one_valid_bid_by_year.map(function (r) { return [r.year, r.lots, r.one_valid_bid, r.pct]; }) }; }
    if (id === "season") {
      return { head: ["g.c.year"].concat(months(A).map(function (m, i) { return { text: m, key: "m" + (i + 1) }; })), rows: g.season.years.map(function (y, i) { return [y].concat(g.season.lots[i]); }) };
    }
    if (id === "swarm") {
      return { head: ["g.c.valid_bids", "g.c.lots", "g.c.median", "g.c.sample"], rows: g.swarm.groups.map(function (x) { return [x.valid_bids, x.lots, x.median, x.sample.length]; }),
               csv: { head: ["g.c.valid_bids", "g.c.drop"], rows: [].concat.apply([], g.swarm.groups.map(function (x) { return x.sample.map(function (v) { return [x.valid_bids, v]; }); })) } };
    }
    if (id === "conc") {
      var types = g.concentration.types, rows = [];
      for (var n = 1; n <= g.concentration.top; n++) { rows.push([n].concat(types.map(function (x) { return x.top_n_pct[n - 1] == null ? "" : x.top_n_pct[n - 1]; }))); }
      return { head: ["g.c.top_n"].concat(types.map(function (x) { return { text: typeName(x.type), key: x.type }; })), rows: rows };
    }
    if (id === "net") {
      var N = D.network || { pairs: [] };
      return { head: ["g.c.company_a", "g.c.company_b", "g.c.tenders", "g.c.lots"], rows: N.pairs.map(function (p) { return [p.na, p.nb, p.n_tenders, p.n_lots]; }) };
    }
    if (id === "small") {
      var out = [];
      g.small_multiples.forEach(function (s) { s.years.forEach(function (r) { out.push([{ text: typeName(s.type), raw: s.type }, r.year, r.lots, r.pct]); }); });
      return { head: ["g.c.type", "g.c.year", "g.c.lots", "g.c.share"], rows: out };
    }
    if (id === "funnel") { return { head: ["g.c.step", "g.c.count"], rows: g.funnel.map(function (s) { return [{ text: A.t("g.funnel." + s.step), raw: s.step }, s.n]; }) }; }
    return { head: [], rows: [] };
  }
  function months(A) {
    var f = new Intl.DateTimeFormat(A.LOCALE[A.state.lang], { month: "short", timeZone: "UTC" });
    return [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11].map(function (m) { return f.format(new Date(Date.UTC(2001, m, 1))); });
  }

  if (!win) { return { beeswarm: beeswarm, toCsv: toCsv, niceMax: niceMax, scale: scale, tableOf: tableOf }; }

  // ---------- the page
  var A = win.TL, doc = win.document, D = { gallery: null, network: null }, drawn = {}, tip = null;
  if (!A) { return {}; }
  var $ = function (id) { return doc.getElementById(id); };
  function sv(tag, attrs, text) {
    var e = doc.createElementNS(SVGNS, tag);
    Object.keys(attrs || {}).forEach(function (k) { if (attrs[k] != null) { e.setAttribute(k, String(attrs[k])); } });
    if (text != null) { e.textContent = text; }
    return e;
  }
  function el(tag, cls, text) { var e = doc.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function t(k, p) { return A.t(k, p); }
  function nf(v, d) { return A.nf(v, d || 0); }
  function pct(v) { return v == null ? "—" : A.nf(v, 1) + "%"; }
  function r1(v) { return Math.round(v * 10) / 10; }
  function svgBox(box, w, h, label) {
    while (box.firstChild) { box.removeChild(box.firstChild); }
    var s = sv("svg", { viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "img", "aria-label": label, "class": "gsvg" });
    s.appendChild(sv("title", {}, label));
    box.appendChild(s);
    return s;
  }
  function tipped(node, text) { node.setAttribute("data-tip", text); return node; }
  function widthOf(box) { return Math.max(300, Math.min(1100, Math.round(box.clientWidth || 680))); }
  function textW(str, px) { return Math.ceil(String(str).length * (px || 13) * 0.56); }   // a rough width of a label, enough to leave it room
  function heading(id) { var h = $("c-" + id + "-h"); return h ? h.textContent : ""; }

  // 1. a line by year with a direct label on the line
  function drawLine(box) {
    var rows = D.gallery.one_valid_bid_by_year, W = widthOf(box), H = 300, L = 44, R = Math.max(70, textW(t("g.line.label")) + 18), T = 18, B = 34;
    var s = svgBox(box, W, H, heading("line"));
    var ymax = niceMax(Math.max.apply(null, rows.map(function (r) { return r.pct; })) * 1.15);
    var x = scale(rows[0].year, rows[rows.length - 1].year, L, W - R), y = scale(0, ymax, H - B, T);
    [0, ymax / 2, ymax].forEach(function (v) {
      s.appendChild(sv("line", { "class": "g-grid", x1: L, x2: W - R, y1: r1(y(v)), y2: r1(y(v)) }));
      s.appendChild(sv("text", { "class": "g-tick", x: L - 6, y: r1(y(v)) + 4, "text-anchor": "end" }, nf(v, 0) + "%"));
    });
    rows.forEach(function (r, i) { var lastI = rows.length - 1; if (W >= 560 || (i % 2 === lastI % 2)) { s.appendChild(sv("text", { "class": "g-tick", x: r1(x(r.year)), y: H - B + 18, "text-anchor": "middle" }, String(r.year))); } });
    s.appendChild(sv("path", { "class": "g-line g-acc-stroke", d: rows.map(function (r, i) { return (i ? "L" : "M") + r1(x(r.year)) + " " + r1(y(r.pct)); }).join(" ") }));
    rows.forEach(function (r) {
      s.appendChild(tipped(sv("circle", { "class": "g-dot g-acc-fill", cx: r1(x(r.year)), cy: r1(y(r.pct)), r: 4 }), t("g.line.tip", { year: r.year, pct: pct(r.pct), k: nf(r.one_valid_bid), n: nf(r.lots) })));
    });
    var last = rows[rows.length - 1];
    s.appendChild(sv("text", { "class": "g-direct g-acc-text", x: r1(x(last.year)) + 10, y: r1(y(last.pct)) + 4 }, pct(last.pct)));
    s.appendChild(sv("text", { "class": "g-lbl", x: r1(x(last.year)) + 10, y: r1(y(last.pct)) + 20 }, t("g.line.label")));
  }

  // 2. a heat map: months x years, number of lots
  function drawSeason(box) {
    var g = D.gallery.season, W = widthOf(box), L = 48, T = 22, cw = (W - L - 8) / 12, ch = Math.min(34, Math.max(22, cw * 0.62)), H = T + ch * g.years.length + 34;
    var s = svgBox(box, W, H, heading("season")), max = 0, mn = months(A);
    g.lots.forEach(function (row) { row.forEach(function (v) { max = Math.max(max, v); }); });
    mn.forEach(function (m, i) { s.appendChild(sv("text", { "class": "g-tick", x: r1(L + (i + 0.5) * cw), y: T - 7, "text-anchor": "middle" }, W < 560 ? m.slice(0, 1) : m)); });
    g.years.forEach(function (yr, j) {
      s.appendChild(sv("text", { "class": "g-tick", x: L - 8, y: r1(T + (j + 0.5) * ch) + 4, "text-anchor": "end" }, String(yr)));
      g.lots[j].forEach(function (v, i) {
        var k = max ? Math.min(9, Math.floor(10 * v / (max + 1))) : 0;
        s.appendChild(tipped(sv("rect", { "class": "g-heat h" + k, x: r1(L + i * cw + 1), y: r1(T + j * ch + 1), width: r1(cw - 2), height: r1(ch - 2), rx: 2 }),
          t("g.season.tip", { month: mn[i], year: yr, n: nf(v) })));
      });
    });
    var ky = H - 18, kx = L, kw = Math.min(220, W - L - 140);
    for (var k = 0; k < 10; k++) { s.appendChild(sv("rect", { "class": "g-heat h" + k, x: r1(kx + k * kw / 10), y: ky, width: r1(kw / 10), height: 8 })); }
    s.appendChild(sv("text", { "class": "g-tick", x: kx + kw + 8, y: ky + 8 }, t("g.season.key", { max: nf(max) })));
  }

  // 3. a beeswarm: the winner's price drop by the number of valid bids, the median marked
  function drawSwarm(box) {
    var gr = D.gallery.swarm.groups, W = widthOf(box), L = Math.max.apply(null, gr.map(function (g) { return textW(t("g.swarm.group", { n: g.valid_bids })); })) + 16, R = 16, T = 10, band = 64, H = T + band * gr.length + 34;
    var s = svgBox(box, W, H, heading("swarm")), lo = -5, hi = 100, x = scale(lo, hi, L, W - R), rad = W < 560 ? 2.2 : 3;
    [0, 25, 50, 75, 100].forEach(function (v) {
      s.appendChild(sv("line", { "class": "g-grid", x1: r1(x(v)), x2: r1(x(v)), y1: T, y2: H - 30 }));
      s.appendChild(sv("text", { "class": "g-tick", x: r1(x(v)), y: H - 12, "text-anchor": "middle" }, v + "%"));
    });
    gr.forEach(function (g, j) {
      var cy = T + (j + 0.5) * band, xs = g.sample.map(function (v) { return x(Math.max(lo, Math.min(hi, v))); }), off = beeswarm(xs, rad, band / 2 - 4);
      s.appendChild(sv("text", { "class": "g-lbl", x: L - 10, y: r1(cy) + 4, "text-anchor": "end" }, t("g.swarm.group", { n: g.valid_bids })));
      g.sample.forEach(function (v, i) {
        s.appendChild(tipped(sv("circle", { "class": "g-pt", cx: r1(xs[i]), cy: r1(cy + off[i]), r: rad }), t("g.swarm.tip", { n: g.valid_bids, v: pct(v) })));
      });
      if (g.median != null) {
        var mx = r1(x(g.median));
        s.appendChild(tipped(sv("line", { "class": "g-median g-acc-stroke", x1: mx, x2: mx, y1: r1(cy - band / 2 + 4), y2: r1(cy + band / 2 - 4) }), t("g.swarm.tip_median", { n: g.valid_bids, v: pct(g.median), lots: nf(g.lots) })));
        s.appendChild(sv("text", { "class": "g-direct g-acc-text g-halo", x: mx + 6, y: r1(cy - band / 2 + 12) }, (j === 0 ? t("g.swarm.median") + " " : "") + pct(g.median)));
      }
    });
  }

  // 4. concentration curves: the share of won lots that the top N suppliers of a buyer type hold; the first type in the accent colour
  function drawConc(box) {
    var c = D.gallery.concentration, W = widthOf(box), H = 320, L = 44, T = 16, B = 40;
    var R = Math.min(Math.round(W * 0.42), Math.max.apply(null, c.types.map(function (x) { return textW(t("x.b.group." + x.type), 14); })) + 14);
    var s = svgBox(box, W, H, heading("conc")), ymax = niceMax(Math.max.apply(null, c.types.map(function (x) { return x.top_n_pct[x.top_n_pct.length - 1] || 0; })) * 1.1);
    var x = scale(1, c.top, L, W - R), y = scale(0, ymax, H - B, T);
    [0, ymax / 2, ymax].forEach(function (v) {
      s.appendChild(sv("line", { "class": "g-grid", x1: L, x2: W - R, y1: r1(y(v)), y2: r1(y(v)) }));
      s.appendChild(sv("text", { "class": "g-tick", x: L - 6, y: r1(y(v)) + 4, "text-anchor": "end" }, nf(v, 0) + "%"));
    });
    [1, 5, 10, 15, 20].filter(function (n) { return n <= c.top; }).forEach(function (n) { s.appendChild(sv("text", { "class": "g-tick", x: r1(x(n)), y: H - B + 18, "text-anchor": "middle" }, String(n))); });
    s.appendChild(sv("text", { "class": "g-tick", x: r1((L + W - R) / 2), y: H - 6, "text-anchor": "middle" }, t("g.conc.x")));
    var ends = [];
    c.types.slice().reverse().forEach(function (ty, jj) {
      var acc = jj === c.types.length - 1, v = ty.top_n_pct, name = t("x.b.group." + ty.type);
      s.appendChild(sv("path", { "class": "g-line " + (acc ? "g-acc-stroke" : "g-gray-stroke"), d: v.map(function (p, i) { return (i ? "L" : "M") + r1(x(i + 1)) + " " + r1(y(p)); }).join(" ") }));
      v.forEach(function (p, i) { s.appendChild(tipped(sv("circle", { "class": "g-hit", cx: r1(x(i + 1)), cy: r1(y(p)), r: 6 }), t("g.conc.tip", { type: name, n: i + 1, v: pct(p) }))); });
      ends.push({ y: y(v[v.length - 1]), name: name, acc: acc, last: v[v.length - 1] });
    });
    ends.sort(function (a, b) { return a.y - b.y; });
    for (var i = 1; i < ends.length; i++) {   // labels do not overlap (a two-line label takes more room)
      ends[i].y = Math.max(ends[i].y, ends[i - 1].y + (textW(ends[i - 1].name, 14) > R - 10 ? 30 : 15));
    }
    ends.forEach(function (e) {   // a long name takes two lines when the label column is narrow
      var tx = sv("text", { "class": "g-direct " + (e.acc ? "g-acc-text" : "g-gray-text"), x: W - R + 8, y: r1(e.y) + 4 }), words = e.name.split(" ");
      if (textW(e.name, 14) > R - 10 && words.length > 1) {
        tx.appendChild(sv("tspan", { x: W - R + 8 }, words[0]));
        tx.appendChild(sv("tspan", { x: W - R + 8, dy: 15 }, words.slice(1).join(" ")));
      } else { tx.textContent = e.name; }
      s.appendChild(tx);
    });
  }

  // 5. who bids with whom (the same layout as the explorer's profile, larger)
  function drawNet(box) {
    var N = D.network;
    while (box.firstChild) { box.removeChild(box.firstChild); }
    if (N === null) { return; }   // still loading: drawn when network.json arrives
    if (!N.center || !N.pairs.length) { box.appendChild(el("p", "g-empty", t("g.net.none"))); return; }
    var names = {}; names[N.center] = N.center_name;
    N.pairs.forEach(function (p) { names[p.a] = p.na; names[p.b] = p.nb; });
    var L = win.TLNetLayout.networkLayout(N.center, N.pairs, N.ring1 || 10, N.ring2 || 30, { W: 900, H: 640, R1: 180, R2: 290 }), pos = L.pos;
    var s = svgBox(box, L.W, L.H, heading("net"));
    s.setAttribute("class", "gsvg gnet"); s.removeAttribute("width"); s.removeAttribute("height");
    var maxT = N.pairs.reduce(function (m, p) { return Math.max(m, p.n_tenders); }, 1);
    N.pairs.forEach(function (p) {
      if (!pos[p.a] || !pos[p.b]) { return; }
      var inner = p.a === N.center || p.b === N.center;
      s.appendChild(tipped(sv("line", { "class": inner ? "g-edge g-edge1" : "g-edge", x1: pos[p.a][0], y1: pos[p.a][1], x2: pos[p.b][0], y2: pos[p.b][1],
        "stroke-width": r1(0.8 + 4.5 * Math.sqrt(p.n_tenders / maxT)) }), t("g.net.tip_pair", { a: names[p.a], b: names[p.b], n: nf(p.n_tenders), lots: nf(p.n_lots) })));
    });
    Object.keys(pos).forEach(function (k) {
      var main = k === N.center, first = L.ring1.indexOf(k) >= 0, x = pos[k][0], y = pos[k][1], right = x >= L.cx;
      var a = sv("a", { "class": main ? "g-node g-node0" : first ? "g-node g-node1" : "g-node g-node2", href: "explore.html?org=" + k + "&lang=" + A.state.lang });
      tipped(a, names[k] || "");
      a.appendChild(sv("circle", { cx: x, cy: y, r: main ? 12 : first ? 8 : 5 }));
      if (main || first) {
        var nm = String(names[k] || ""); if (nm.length > 26) { nm = nm.slice(0, 25) + "…"; }
        a.appendChild(sv("text", { x: main ? x : x + (right ? 13 : -13), y: main ? y - 18 : y + 4, "text-anchor": main ? "middle" : right ? "start" : "end" }, nm));
      }
      s.appendChild(a);
    });
    if (box.scrollWidth > box.clientWidth) { box.scrollLeft = Math.round((box.scrollWidth - box.clientWidth) / 2); }   // a phone scrolls the picture; start in the middle
  }

  // 6. small multiples: one valid bid by year, one small chart for each buyer type, one scale for all
  function drawSmall(box) {
    var sm = D.gallery.small_multiples, all = [];
    sm.forEach(function (x) { x.years.forEach(function (r) { all.push(r.year); }); });
    var y0 = Math.min.apply(null, all), y1 = Math.max.apply(null, all), ymax = niceMax(Math.max.apply(null, [].concat.apply([], sm.map(function (x) { return x.years.map(function (r) { return r.pct || 0; }); }))) * 1.1);
    while (box.firstChild) { box.removeChild(box.firstChild); }
    var grid = el("div", "g-grid8");
    box.appendChild(grid);
    var cols = (box.clientWidth || 680) < 560 ? 2 : 4, cw = Math.floor(((box.clientWidth || 680) - (cols - 1) * 16) / cols), H = 120, L = 6, R = 40, T = 22, B = 18;
    sm.forEach(function (x0) {
      var cell = el("div", "g-cell"), name = t("x.b.group." + x0.type), rows = x0.years.filter(function (r) { return r.pct != null; });
      grid.appendChild(cell);
      var s = sv("svg", { viewBox: "0 0 " + cw + " " + H, width: cw, height: H, role: "img", "aria-label": name, "class": "gsvg" });
      cell.appendChild(s);
      s.appendChild(sv("text", { "class": "g-lbl g-strong", x: L, y: 14 }, name));
      var x = scale(y0, y1, L, cw - R), y = scale(0, ymax, H - B, T);
      s.appendChild(sv("line", { "class": "g-grid", x1: L, x2: cw - R, y1: H - B, y2: H - B }));
      if (!rows.length) { return; }
      s.appendChild(sv("path", { "class": "g-line g-gray-stroke", d: rows.map(function (r, i) { return (i ? "L" : "M") + r1(x(r.year)) + " " + r1(y(r.pct)); }).join(" ") }));
      rows.forEach(function (r) { s.appendChild(tipped(sv("circle", { "class": "g-hit", cx: r1(x(r.year)), cy: r1(y(r.pct)), r: 6 }), t("g.small.tip", { type: name, year: r.year, v: pct(r.pct), n: nf(r.lots) }))); });
      var last = rows[rows.length - 1];
      s.appendChild(sv("circle", { "class": "g-dot g-acc-fill", cx: r1(x(last.year)), cy: r1(y(last.pct)), r: 3.5 }));
      s.appendChild(sv("text", { "class": "g-tick g-acc-text", x: r1(x(last.year)) + 6, y: r1(y(last.pct)) + 4 }, nf(last.pct, 0) + "%"));
      s.appendChild(sv("text", { "class": "g-tick", x: L, y: H - 3 }, String(y0)));
      s.appendChild(sv("text", { "class": "g-tick", x: cw - R, y: H - 3, "text-anchor": "end" }, String(y1)));
    });
  }

  // 7. from tenders to winners: one bar per step, the number written at its end
  function drawFunnel(box) {
    var f = D.gallery.funnel, W = widthOf(box), L = Math.max.apply(null, f.map(function (x) { return textW(t("g.funnel." + x.step)); })) + 14, R = 80, bh = 30, gap = 12, T = 6, H = T + f.length * (bh + gap);
    var s = svgBox(box, W, H, heading("funnel")), max = Math.max.apply(null, f.map(function (x) { return x.n; })), x = scale(0, max, 0, W - L - R);
    f.forEach(function (st, i) {
      var yy = T + i * (bh + gap), w = Math.max(2, x(st.n)), last = i === f.length - 1;
      s.appendChild(sv("text", { "class": "g-lbl", x: L - 10, y: yy + bh / 2 + 5, "text-anchor": "end" }, t("g.funnel." + st.step)));
      s.appendChild(tipped(sv("rect", { "class": last ? "g-bar g-acc-fill" : "g-bar", x: L, y: yy, width: r1(w), height: bh }), t("g.funnel.tip", { step: t("g.funnel." + st.step), n: nf(st.n) })));
      s.appendChild(sv("text", { "class": "g-direct" + (last ? " g-acc-text" : ""), x: r1(L + w + 8), y: yy + bh / 2 + 5 }, nf(st.n)));
    });
  }

  var DRAW = { line: drawLine, season: drawSeason, swarm: drawSwarm, conc: drawConc, net: drawNet, small: drawSmall, funnel: drawFunnel };

  // ---------- tooltip (pointer: hover; touch: tap), tables and CSV
  function showTip(text, cx, cy) {
    if (!tip) { tip = el("div", "gtip"); tip.setAttribute("role", "status"); doc.body.appendChild(tip); }
    tip.textContent = text; tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight, vw = doc.documentElement.clientWidth;
    tip.style.left = Math.max(8, Math.min(vw - w - 8, cx - w / 2)) + "px";
    tip.style.top = Math.max(8, cy - h - 14 + win.scrollY) + "px";
  }
  function hideTip() { if (tip) { tip.hidden = true; } }
  function wireTips(root) {
    root.addEventListener("pointermove", function (e) { var n = e.target.closest && e.target.closest("[data-tip]"); if (n && root.contains(n)) { showTip(n.getAttribute("data-tip"), e.clientX, e.clientY); } else { hideTip(); } });
    root.addEventListener("pointerleave", hideTip);
    root.addEventListener("pointerdown", function (e) { var n = e.target.closest && e.target.closest("[data-tip]"); if (n && e.pointerType !== "mouse") { showTip(n.getAttribute("data-tip"), e.clientX, e.clientY); } });
  }
  var PLAIN = /year|top_n|valid_bids/;
  function cellText(v, h) {   // years and ranks as they are, shares and drops with one decimal, counts with a thousands separator
    var key = typeof h === "object" ? h.key : String(h).replace(/^g\.c\./, "");
    if (v && typeof v === "object") { return v.text; }
    if (typeof v !== "number") { return v == null ? "" : String(v); }
    if (PLAIN.test(key)) { return String(v); }
    if (/share|median|drop/.test(key) || (typeof h === "object" && key !== "" && !/^m\d+$/.test(key))) { return A.nf(v, 1); }
    return A.nf(v, 0);
  }
  function headText(h) { return typeof h === "object" ? h.text : t(h); }
  function fillTable(id) {
    var box = $("t-" + id), tb = tableOf(id, D, A), table = el("table", "plain");
    while (box.firstChild) { box.removeChild(box.firstChild); }
    var tr = el("tr"); tb.head.forEach(function (h) { tr.appendChild(el("th", "", headText(h))); });
    var thead = el("thead"); thead.appendChild(tr); table.appendChild(thead);
    var body = el("tbody");
    tb.rows.forEach(function (r) { var row = el("tr"); r.forEach(function (v, i) { row.appendChild(el("td", typeof v === "number" ? "nr" : "", cellText(v, tb.head[i]))); }); body.appendChild(row); });
    table.appendChild(body);
    var wrap = el("div", "tablewrap"); wrap.appendChild(table); box.appendChild(wrap);
  }
  function download(id) {
    var tb = tableOf(id, D, A), c = tb.csv || tb, raw = function (v) { return v && typeof v === "object" ? v.raw || v.key || v.text : v; };
    var text = toCsv(c.head.map(function (h) { return typeof h === "object" ? h.key : h.replace(/^g\.c\./, ""); }), c.rows.map(function (r) { return r.map(raw); }));
    var a = doc.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
    a.download = "tenderlens-" + id + ".csv";
    doc.body.appendChild(a); a.click(); doc.body.removeChild(a);
    win.setTimeout(function () { URL.revokeObjectURL(a.href); }, 2000);
  }
  function wireTools() {
    A.each("[data-csv]", function (b) { b.addEventListener("click", function () { if (D.gallery) { download(b.getAttribute("data-csv")); } }); });
    A.each("[data-table]", function (b) {
      b.addEventListener("click", function () {
        var id = b.getAttribute("data-table"), box = $("t-" + id), open = b.getAttribute("aria-expanded") === "true";
        if (!open && D.gallery) { fillTable(id); }
        box.hidden = open; b.setAttribute("aria-expanded", open ? "false" : "true");
      });
    });
  }

  // ---------- drawing when a chart comes into view, again after a language change or a resize
  function draw(id) {
    var box = $("v-" + id);
    if (!box || !D.gallery) { return; }
    try { DRAW[id](box); drawn[id] = true; } catch (e) { while (box.firstChild) { box.removeChild(box.firstChild); } box.appendChild(el("p", "g-empty", t("g.error"))); }
    var tb = $("t-" + id); if (tb && !tb.hidden) { fillTable(id); }
  }
  function redrawAll() { Object.keys(drawn).forEach(draw); }
  function observe() {
    var ids = Object.keys(DRAW);
    if (!("IntersectionObserver" in win)) { ids.forEach(draw); return; }
    var io = new win.IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { draw(e.target.getAttribute("data-viz")); io.unobserve(e.target); } });
    }, { rootMargin: "300px 0px" });
    ids.forEach(function (id) { var b = $("v-" + id); if (b) { b.setAttribute("data-viz", id); io.observe(b); } });
  }
  var lastW = 0, resizeT = 0;
  win.addEventListener("resize", function () {
    win.clearTimeout(resizeT);
    resizeT = win.setTimeout(function () { var w = doc.documentElement.clientWidth; if (Math.abs(w - lastW) > 40) { lastW = w; redrawAll(); } }, 200);
  });

  var paper = $("gallery");
  if (paper) { wireTips(paper); wireTools(); }
  A.start({ data: ["summary", "indicators", "gallery"], render: function () {
    D.gallery = A.state.data.gallery;
    lastW = doc.documentElement.clientWidth;
    if (!D.network) {
      A.loadJSON("data/explore/network.json").then(function (n) { D.network = n; if (drawn.net) { draw("net"); } }).catch(function () { D.network = { pairs: [] }; if (drawn.net) { draw("net"); } });
    }
    if (Object.keys(drawn).length) { redrawAll(); } else { observe(); }
  } });
  return {};
});
