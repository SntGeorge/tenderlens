// Adds up the rows of data/cube.json for a filter. Pure functions, no DOM: the page (app.js) and the test (tests/test_cube_js.py, node) use the same code.
// filter = { years: [..]|null, types: [..]|null }; null or an empty list means "all".
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); } else { root.TLCube = factory(); }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function mask(values, wanted) {   // index -> true; null / empty filter keeps everything
    if (!wanted || !wanted.length) { return values.map(function () { return true; }); }
    return values.map(function (v) { return wanted.indexOf(v) >= 0; });
  }
  function blank() { return { lots: 0, one_bid: 0, elim: 0, comp: 0, no_drop: 0, cheap: 0, v_one: 0, v_elim: 0, v_comp: 0 }; }
  function addLot(o, r) {   // r = a "lots" row without its two index columns: [one_bid, elim, comp, no_drop, cheap, v_one, v_elim, v_comp]
    o.one_bid += r[2]; o.elim += r[3]; o.comp += r[4]; o.lots += r[2] + r[3] + r[4]; o.no_drop += r[5]; o.cheap += r[6];
    o.v_one += r[7]; o.v_elim += r[8]; o.v_comp += r[9];
  }

  // Quantile (0..1) of the winner's price drop below the estimate, from a histogram: counts = [above the estimate, exactly at it, then one count per bin];
  // edges = the bins' lower edges plus the last upper edge (cube.price_edges: tenths of a point up to 1%, then whole points).
  // Lots above or at the estimate count as a drop of 0; inside a bin the value is interpolated (the error stays inside one bin: 0.1 point under 1%, one point above; on the real data it is usually below half a point).
  function quantile(counts, q, edges) {
    var n = counts.reduce(function (a, b) { return a + b; }, 0);
    if (!n) { return null; }
    var target = q * n, cum = 0;
    for (var i = 0; i < counts.length; i++) {
      var c = counts[i];
      if (c && cum + c >= target) { return i < 2 ? 0 : edges[i - 2] + (edges[i - 1] - edges[i - 2]) * (target - cum) / c; }
      cum += c;
    }
    return edges[edges.length - 1];
  }

  function aggregate(cube, f) {
    f = f || {};
    var d = cube.dims, my = mask(d.year, f.years), mt = mask(d.type, f.types);
    var out = { total: blank(), years: [], types: [], price: [], impl: [], impl_total: { lots: 0, with_implausible_bid: 0, not_rejected: 0 } };
    var yr = d.year.map(blank), ty = d.type.map(blank);
    cube.lots.forEach(function (r) {
      if (!(my[r[0]] && mt[r[1]])) { return; }
      addLot(out.total, r); addLot(yr[r[0]], r); addLot(ty[r[1]], r);
    });
    yr.forEach(function (o, i) { if (my[i] && o.lots > 0) { o.year = d.year[i]; out.years.push(o); } });
    ty.forEach(function (o, i) { if (mt[i] && o.lots > 0) { o.type = d.type[i]; out.types.push(o); } });

    var hist = cube.price_groups.map(function () { return new Array(cube.price_bins + 2).fill(0); });
    cube.price.forEach(function (r) {
      if (!(my[r[0]] && mt[r[1]])) { return; }
      for (var i = 0; i < cube.price_bins + 2; i++) { hist[r[2]][i] += r[3 + i]; }
    });
    hist.forEach(function (h, k) {
      var n = h.reduce(function (a, b) { return a + b; }, 0);
      out.price.push({ group: cube.price_groups[k], lots: n, counts: h, median: quantile(h, 0.5, cube.price_edges), p25: quantile(h, 0.25, cube.price_edges), p75: quantile(h, 0.75, cube.price_edges) });
    });

    var byYear = {};
    cube.impl.forEach(function (r) {
      if (!(my[r[0]] && mt[r[1]])) { return; }
      var o = byYear[r[0]] || (byYear[r[0]] = { year: d.year[r[0]], lots: 0, with_implausible_bid: 0, not_rejected: 0 });
      o.lots += r[2]; o.with_implausible_bid += r[3]; o.not_rejected += r[4] || 0;
      out.impl_total.lots += r[2]; out.impl_total.with_implausible_bid += r[3]; out.impl_total.not_rejected += r[4] || 0;
    });
    Object.keys(byYear).map(Number).sort(function (a, b) { return a - b; }).forEach(function (i) { out.impl.push(byYear[i]); });
    return out;
  }

  function pct(n, d) { return d ? 100 * n / d : null; }
  function valueShare(o) { var t = o.v_one + o.v_elim + o.v_comp; return t ? 100 * (o.v_one + o.v_elim) / t : null; }   // share of the estimated value in lots with one valid bid

  // Average step of the median price drop per extra valid bid, in percentage points, over the groups with enough lots (the groups are 1, 2, 3, 4, 5+).
  // null when fewer than three groups have enough lots, the medians do not grow, or the step rounds to less than one point: the headline would not hold.
  function priceStep(groups, minLots) {
    var g = groups.map(function (x, i) { return { i: i, lots: x.lots, m: x.median }; }).filter(function (x) { return x.lots >= minLots && x.m != null; });
    if (g.length < 3) { return null; }
    for (var k = 1; k < g.length; k++) { if (g[k].m < g[k - 1].m) { return null; } }
    var step = Math.round((g[g.length - 1].m - g[0].m) / (g[g.length - 1].i - g[0].i));
    return step >= 1 ? step : null;
  }

  // ---- drill-down: for every number the home page shows, the list of lots behind it. A drill is { n, route } with route = { kind: "list", id, years, types[, n] } (the same scheme as
  // ?list= in explore.html); n is the number printed on the page, so that a test can run the list's count and compare. f = the page's filter ({ years, types }).
  function drills(cube, f) {
    f = f || {};
    var a = aggregate(cube, f), yrs = f.years || [], tps = f.types || [];
    function d(n, id, years, types, extra) {
      var route = { kind: "list", id: id }; if (years && years.length) { route.years = years.slice(); } if (types && types.length) { route.types = types.slice(); }
      if (extra) { Object.keys(extra).forEach(function (k) { route[k] = extra[k]; }); }
      return { n: n, route: route };
    }
    var out = { total: {}, years: [], types: [], price: [], impl: { total: {}, years: [] } };
    var T = a.total;
    out.total = { lots: d(T.lots, "lots_valid", yrs, tps), one: d(T.one_bid, "lots_one_valid", yrs, tps), elim: d(T.elim, "lots_all_but_one", yrs, tps), one_or_elim: d(T.one_bid + T.elim, "lots_one_or_all_but_one", yrs, tps),
                  cheap: d(T.cheap, "lots_cheaper", yrs, tps), no_drop: d(T.no_drop, "lots_no_drop", yrs, tps) };
    a.years.forEach(function (r) { out.years.push({ year: r.year, lots: d(r.lots, "lots_valid", [r.year], tps), one: d(r.one_bid, "lots_one_valid", [r.year], tps), elim: d(r.elim, "lots_all_but_one", [r.year], tps), one_or_elim: d(r.one_bid + r.elim, "lots_one_or_all_but_one", [r.year], tps) }); });
    a.types.forEach(function (r) { out.types.push({ type: r.type, lots: d(r.lots, "lots_valid", yrs, [r.type]), one: d(r.one_bid, "lots_one_valid", yrs, [r.type]), elim: d(r.elim, "lots_all_but_one", yrs, [r.type]), one_or_elim: d(r.one_bid + r.elim, "lots_one_or_all_but_one", yrs, [r.type]) }); });
    a.price.forEach(function (g, i) { out.price.push({ group: g.group, lots: d(g.lots, "lots_bidders", yrs, tps, { n: i + 1 }) }); });
    var it = a.impl_total;
    out.impl.total = { with_bids: d(it.lots, "lots_with_bids", yrs, tps), implausible: d(it.with_implausible_bid, "lots_implausible", yrs, tps), open: d(it.not_rejected, "lots_implausible_open", yrs, tps) };
    a.impl.forEach(function (r) { out.impl.years.push({ year: r.year, with_bids: d(r.lots, "lots_with_bids", [r.year], tps), implausible: d(r.with_implausible_bid, "lots_implausible", [r.year], tps), open: d(r.not_rejected, "lots_implausible_open", [r.year], tps) }); });
    return out;
  }

  return { drills: drills, aggregate: aggregate, pct: pct, quantile: quantile, valueShare: valueShare, priceStep: priceStep };
});
