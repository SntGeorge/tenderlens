// tenderlens demo, home page (summary part; the landing is landing.js). Texts: i18n/<lang>.json. Numbers: data/*.json; the charts are drawn
// (Apache ECharts, our own copy in vendor/, loaded when the charts come near the screen) from data/cube.json,
// which cube.js adds up for the filters (year, purchase type). State of the filters is kept in the URL (?y=2022,2023&t=Goods&m=n).
(function () {
  "use strict";
  var FILES = ["summary", "by_year", "by_type", "implausible", "release", "indicators"];
  var CHARTS = ["chart-year", "chart-type", "chart-price", "chart-impl"];
  var A = window.TL, state = A.state, nf = A.nf, t = A.t, H = window.TLInvestigate;
  var filter = { years: [], types: [], cpvs: [] }, mode = "share", inited = false, charts = {}, cubeState = "new";   // new -> loading -> ok | missing

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function pal() { return { ink: css("--ink"), muted: css("--muted"), line: css("--line"), card: css("--card"), a: css("--ch1"), b: css("--ch2"), c: css("--ch3") }; }   // charts: a neutral palette
  function $(id) { return document.getElementById(id); }
  function pct(n, d) { return d ? 100 * n / d : 0; }
  function share() { return mode === "share"; }
  function active() { return !!(filter.years.length || filter.types.length ); }
  function cube() { return state.data.cube; }

  // ---------- state in the URL
  function readUrl() {
    var q;
    try { q = new URLSearchParams(window.location.search); } catch (e) { return; }
    var d = cube().dims;
    function list(key, allowed, conv) {
      var v = q.get(key); if (!v) { return []; }
      return v.split(",").map(conv).filter(function (x) { return allowed.indexOf(x) >= 0; });
    }
    filter.years = list("y", d.year, Number); filter.types = list("t", d.type, String);
    mode = (q.get("m") === "n" || q.get("m") === "count") ? "count" : "share";
  }
  function writeUrl() {
    try {
      var u = new URL(window.location.href), sp = u.searchParams;
      [["y", filter.years], ["t", filter.types]].forEach(function (p) { if (p[1].length) { sp.set(p[0], p[1].join(",")); } else { sp.delete(p[0]); } });
      if (mode === "count") { sp.set("m", "n"); } else { sp.delete("m"); }
      window.history.replaceState(null, "", u.toString());
    } catch (e) { /* no history API: the filters just do not persist */ }
  }

  // ---------- filter panel
  function toggle(list, v) { var i = list.indexOf(v); if (i >= 0) { list.splice(i, 1); } else { list.push(v); } }
  function chip(box, value, label, list) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "chip"; b.textContent = label; b.setAttribute("data-v", String(value));
    b.addEventListener("click", function () { toggle(list, value); changed(); });
    box.appendChild(b);
  }
  function buildFilters() {
    var d = cube().dims, box;
    var few = smallYears().map(function (r) { return r.year; });   // years with little data in all data: muted chips, still clickable
    box = $("f-year"); box.textContent = ""; d.year.forEach(function (y) { chip(box, y, String(y), filter.years); });
    A.each("#f-year .chip", function (b) {
      if (few.indexOf(Number(b.getAttribute("data-v"))) >= 0) { b.classList.add("dim"); b.setAttribute("title", t("f.year_few", { min: cube().min_lots_per_group })); }
    });
    box = $("f-type"); box.textContent = ""; d.type.forEach(function (x) { chip(box, x, t("type." + x), filter.types); });
    $("filters").hidden = false;
  }
  function refreshFilters() {
    A.each("#f-year .chip", function (b) { b.setAttribute("aria-pressed", String(filter.years.indexOf(Number(b.getAttribute("data-v"))) >= 0)); });
    A.each("#f-type .chip", function (b) { b.setAttribute("aria-pressed", String(filter.types.indexOf(b.getAttribute("data-v")) >= 0)); });
    A.each("#mode button", function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-mode") === mode)); });
    $("mode").setAttribute("aria-label", t("f.mode"));
    $("reset").disabled = !active();
  }
  function changed() { writeUrl(); draw(); }

  // ---------- drill-down: every number links to the list of lots behind it (explore.html?list=...); the count of the list is the number shown
  var dr = null, shownRows = {};   // dr: TLCube.drills for the current filter; shownRows: what each chart draws (to map a click to a list)
  function hrefOf(d) {
    var p = {}; Object.keys(d.route).forEach(function (k) { if (k !== "kind" && k !== "id") { p[k] = d.route[k]; } });
    return H.listHref(d.route.id, p, state.lang);
  }
  function link(d, text) {   // null when there is nothing behind the number
    if (!d || !d.n) { return null; }
    var a = document.createElement("a"); a.className = "drill"; a.href = hrefOf(d); a.textContent = text; return a;
  }
  function fill(id, links) {
    var box = $(id); if (!box) { return; }
    while (box.firstChild) { box.removeChild(box.firstChild); }
    links.forEach(function (a) { if (a) { box.appendChild(a); } });
  }
  function showLink(d) { return link(d, t("dl.show", { n: nf(d.n, 0) })); }
  function drillTable(id, head, rows) {   // rows: [label, d, d, ...]; a number with no lots behind it is plain text
    var tb = $(id); if (!tb) { return; }
    var th = tb.querySelector("thead"), tbody = tb.querySelector("tbody");
    [th, tbody].forEach(function (x) { while (x.firstChild) { x.removeChild(x.firstChild); } });
    var hr = document.createElement("tr");
    head.forEach(function (h) { var c = document.createElement("th"); c.textContent = t(h); hr.appendChild(c); });
    th.appendChild(hr);
    rows.forEach(function (r) {
      var tr = document.createElement("tr");
      r.forEach(function (x, i) {
        var td = document.createElement("td");
        if (i === 0) { td.textContent = x; } else { var a = link(x, nf(x.n, 0)); if (a) { td.appendChild(a); } else { td.textContent = nf(x.n, 0); } }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }
  function drills(a) {
    dr = window.TLCube.drills(cube(), filter);
    var T = dr.total, hide = smallYears().map(function (r) { return r.year; });
    fill("hero-drill", [link(T.one_or_elim, t("dl.hero_one_or_elim", { n: nf(T.one_or_elim.n, 0) })), link(T.one, t("dl.hero_one", { n: nf(T.one.n, 0) })),
      link(T.elim, t("dl.hero_elim", { n: nf(T.elim.n, 0) })), link(T.lots, t("dl.hero_all", { n: nf(T.lots.n, 0) }))]);
    fill("drill-cheap", [showLink(T.cheap)]); fill("drill-nodrop", [showLink(T.no_drop)]);
    var im = dr.impl.total;
    fill("impl-drill", [link(im.implausible, t("dl.impl", { n: nf(im.implausible.n, 0) }))]);
    var open = $("impl-open");
    open.textContent = im.implausible.n ? t(im.open.n ? "s4.open" : "s4.open_none", { n: nf(im.open.n, 0) }) : "";
    if (im.open.n) { open.appendChild(document.createTextNode(" ")); open.appendChild(link(im.open, t("dl.show", { n: nf(im.open.n, 0) }))); }
    var yrs = dr.years.filter(function (r) { return hide.indexOf(r.year) < 0; });
    drillTable("dt-year", ["dl.c.group", "dl.c.lots", "dl.c.one", "dl.c.elim", "dl.c.one_or_elim"], yrs.map(function (r) { return [yearLabel(r.year), r.lots, r.one, r.elim, r.one_or_elim]; }));
    drillTable("dt-type", ["dl.c.group", "dl.c.lots", "dl.c.one", "dl.c.elim", "dl.c.one_or_elim"], dr.types.map(function (r) { return [t("type." + r.type), r.lots, r.one, r.elim, r.one_or_elim]; }));
    drillTable("dt-price", ["dl.c.bidders", "dl.c.lots"], dr.price.map(function (r) { return [r.group, r.lots]; }));
    var iy = dr.impl.years.filter(function (r) { return hide.indexOf(r.year) < 0; });
    drillTable("dt-impl", ["dl.c.group", "dl.c.bids", "dl.c.impl", "dl.c.open"], iy.map(function (r) { return [yearLabel(r.year), r.with_bids, r.implausible, r.open]; }));
    shownRows = { "chart-year": yrs.map(function (r) { return r.one_or_elim; }), "chart-type": dr.types.map(function (r) { return r.one_or_elim; }),
      "chart-price": dr.price.map(function (r) { return r.lots; }), "chart-impl": iy.map(function (r) { return r.implausible; }) };
  }
  function bindClicks() {
    Object.keys(shownRows).forEach(function (id) {
      var c = charts[id]; if (!c) { return; }
      c.off("click");
      c.on("click", function (p) { var d = shownRows[id][p.dataIndex]; if (d && d.n) { window.location.href = hrefOf(d); } });
    });
  }

  // ---------- numbers and notes
  function hero(a) {
    var T = a.total, one = pct(T.one_bid + T.elim, T.lots), few = T.lots > 0 && T.lots < cube().min_lots_per_group;
    document.querySelector("#headline span").textContent = T.lots ? nf(one, 1) + "%" : "–";
    $("headline").classList.toggle("dim", few);
    if (T.lots) {
      $("hero-text").innerHTML = A.th("hero.text");
      $("hero-split").innerHTML = A.th("hero.split", { "summary.headline.single_bid_pct": pct(T.one_bid, T.lots), "summary.headline.eliminated_to_one_pct": pct(T.elim, T.lots) });
    } else {
      $("hero-text").innerHTML = A.th("f.empty"); $("hero-split").textContent = "";
    }
    $("hero-split").hidden = !T.lots;
    $("hero-few").hidden = !few; $("hero-few").textContent = few ? t("hero.few", { n: T.lots }) : "";
    $("hero-small").innerHTML = A.th("hero.small", { "summary.headline.lots": T.lots });
    $("f-selected").textContent = T.lots ? t("f.selected", { n: T.lots }) : t("f.empty");
  }
  function yearLabel(y) {
    var inc = state.data.by_year.possibly_incomplete_years, un = state.data.by_year.unfinished_year;
    return y + (inc.indexOf(y) >= 0 ? "*" : "") + (y === un ? "†" : "");
  }
  function notes(a) {
    var minL = cube().min_lots_per_group, inc = state.data.by_year.possibly_incomplete_years, un = state.data.by_year.unfinished_year;
    var small = smallYears(), hide = small.map(function (r) { return r.year; });
    var yrs = a.years.filter(function (r) { return hide.indexOf(r.year) < 0; });
    var shown = yrs.map(function (r) { return r.year; }), incShown = inc.filter(function (y) { return shown.indexOf(y) >= 0; });
    $("note-year-incomplete").textContent = incShown.length ? t("s1.incomplete", { years: incShown.join(", ") }) : "";
    $("note-year-unfinished").textContent = un != null && shown.indexOf(un) >= 0 ? t("s1.unfinished", { years: un }) : "";
    $("note-impl-unfinished").textContent = un != null && a.impl.some(function (r) { return r.year === un && hide.indexOf(r.year) < 0; }) ? t("s1.unfinished", { years: un }) : "";
    var hid = small.filter(function (r) { return !filter.years.length || filter.years.indexOf(r.year) >= 0; });
    $("note-faded-year").textContent = (hid.length ? t("s1.hidden", { min: minL, years: hid.map(function (r) { return r.year; }).join(", "), lots: hid.reduce(function (x, r) { return x + r.lots; }, 0) }) + " " : "") +
      (yrs.some(function (r) { return r.lots < minL; }) ? t("f.faded_lots", { min: minL }) : "");
    $("note-faded-type").textContent = a.types.some(function (r) { return r.lots < minL; }) ? t("f.faded_lots", { min: minL }) : "";
    var step = window.TLCube.priceStep(a.price, minL), tk = $("s3-takeaway");
    tk.hidden = step == null; tk.textContent = step == null ? "" : t("s3.takeaway", { n: step });
    $("note-faded-price").textContent = a.price.some(function (g) { return g.lots > 0 && g.lots < minL; }) ? t("f.faded_lots", { min: minL }) : "";
    $("note-faded-impl").textContent = a.impl.some(function (r) { return r.lots < minL && hide.indexOf(r.year) < 0; }) ? t("f.faded_lots", { min: minL }) : "";
    var T = a.total, c = $("flag-cheap"), n = $("flag-nodrop");
    c.hidden = !T.lots;
    c.innerHTML = T.lots ? A.th("s1.cheap", { "summary.flags.cheaper_rejected_pct": pct(T.cheap, T.lots), "summary.flags.cheaper_rejected": T.cheap, "summary.headline.lots": T.lots }) : "";
    n.hidden = !T.one_bid;
    n.innerHTML = T.one_bid ? A.th("s3.nodrop", { "summary.flags.single_bid_no_drop_pct_of_single_bids": pct(T.no_drop, T.one_bid), "summary.flags.single_bid_no_drop": T.no_drop, "summary.flags.single_bid": T.one_bid }) : "";
    var it = a.impl_total, sn = $("impl-n"), st = $("impl-t");
    sn.textContent = it.lots ? nf(pct(it.with_implausible_bid, it.lots), 1) + "%" : "–";
    st.innerHTML = it.lots ? A.th("s4.stat1.t", { "implausible.lots.with_implausible_bid": it.with_implausible_bid, "implausible.lots.with_bids": it.lots }) : t("f.empty");
  }

  // ---------- charts
  function chartOf(id) {
    if (!window.echarts) { return null; }
    var node = $(id), c = charts[id];
    if (c && c.getDom() !== node) { c.dispose(); c = null; }
    if (!c) { c = charts[id] = window.echarts.init(node, null, { renderer: "svg" }); }
    return c;
  }
  function base(P) {
    var narrow = window.innerWidth < 520, font = getComputedStyle(document.body).fontFamily;   // the real font name: ECharts measures text with it
    return { animation: false, textStyle: { color: P.ink, fontFamily: font },
      tooltip: { trigger: "axis", confine: true, backgroundColor: P.card, borderColor: P.line, textStyle: { color: P.ink, fontSize: 13 },
                 extraCssText: "max-width:min(300px,90vw);white-space:normal;", axisPointer: { type: "shadow" } },
      legend: { top: 0, left: 0, itemWidth: 14, itemHeight: 12, itemGap: 24, textStyle: { color: P.ink, fontSize: narrow ? 12 : 13, fontFamily: font }, inactiveColor: P.muted },
      grid: { left: 4, right: narrow ? 10 : 14, top: narrow ? 56 : 44, bottom: 4, containLabel: true } };
  }
  function axisFmt() { return share() ? function (v) { return nf(v, 0) + "%"; } : function (v) { return nf(v, 0); }; }
  function fade(few) { return few ? { opacity: 0.35 } : {}; }
  function line(label, n, p) { return label + ": " + (share() ? nf(p, 1) + "% (" + nf(n, 0) + ")" : nf(n, 0) + " (" + nf(p, 1) + "%)"); }

  function stackedOption(rows, catOf, horizontal, P, minL, withValue) {
    var o = base(P), s1 = [], s2 = [], tot = [], max = 0;
    rows.forEach(function (r) {
      var f = fade(r.lots < minL), one = pct(r.one_bid + r.elim, r.lots);
      var v1 = share() ? pct(r.one_bid, r.lots) : r.one_bid, v2 = share() ? pct(r.elim, r.lots) : r.elim;
      s1.push({ value: v1, itemStyle: f }); s2.push({ value: v2, itemStyle: f });
      tot.push({ value: v1 + v2, label: { color: P.ink, opacity: r.lots < minL ? 0.5 : 1 }, tt: share() ? nf(one, 1) + "%" : nf(r.one_bid + r.elim, 0) });
      max = Math.max(max, v1 + v2);
    });
    function inner(minShow) { return { show: true, position: "inside", fontSize: 11, color: "#fff", formatter: function (p) { return p.value >= minShow ? nf(p.value, share() ? 1 : 0) : ""; } }; }
    var cats = rows.map(catOf), cat = { type: "category", data: cats, inverse: horizontal, axisLine: { lineStyle: { color: P.line } }, axisLabel: { color: P.ink, fontSize: window.innerWidth < 520 ? 11 : 12, interval: 0 } };
    if (horizontal) { o.grid.right = 52; }
    var val = { type: "value", axisLabel: { color: P.muted, formatter: axisFmt() }, splitLine: { lineStyle: { color: P.line } } };
    o.xAxis = horizontal ? val : cat; o.yAxis = horizontal ? cat : val;
    o.legend.data = [t("chart.single"), t("chart.elim")].concat(withValue && share() ? [t("chart.value_share")] : []);
    var minShow = share() ? 5 : max * 0.1;
    o.series = [
      { name: t("chart.single"), type: "bar", stack: "s", data: s1, color: P.a, barMaxWidth: horizontal ? 30 : 64, label: inner(minShow), labelLayout: { hideOverlap: true } },
      { name: t("chart.elim"), type: "bar", stack: "s", data: s2, color: P.b, barMaxWidth: horizontal ? 30 : 64, label: Object.assign(inner(minShow), { color: "#1b1f24" }), labelLayout: { hideOverlap: true } },
      { name: "total", type: "line", data: tot.map(function (x) { return x.value; }), symbolSize: 0, lineStyle: { opacity: 0 }, silent: true, tooltip: { show: false },
        label: { show: true, position: horizontal ? "right" : "top", color: P.ink, fontWeight: 600, fontSize: window.innerWidth < 520 ? 10.5 : 12, formatter: function (p) { return tot[p.dataIndex].tt; } } }
    ];
    if (withValue && share()) {   // the share of the estimated value in these lots: a dashed line over the bars, drawn only in share mode
      o.series.push({ name: t("chart.value_share"), type: "line", z: 5, symbol: "circle", symbolSize: 7, color: P.ink, lineStyle: { width: 2, type: "dashed", color: P.ink }, itemStyle: { color: P.card, borderColor: P.ink, borderWidth: 2 },
        data: rows.map(function (r) { return window.TLCube.valueShare(r); }), label: { show: false } });
    }
    o.tooltip.formatter = function (ps) {
      var r = rows[ps[0].dataIndex], few = r.lots < minL, one = r.one_bid + r.elim;
      return "<b>" + A.esc(cats[ps[0].dataIndex]) + "</b>" + (few ? " — " + A.th("f.few") : "") + "<br>" + A.th("tip.lots", { n: r.lots }) + "<br>" +
        line(A.th("chart.single"), r.one_bid, pct(r.one_bid, r.lots)) + "<br>" + line(A.th("chart.elim"), r.elim, pct(r.elim, r.lots)) + "<br><b>" +
        line(A.th("chart.one_valid"), one, pct(one, r.lots)) + "</b>" +
        (withValue ? "<br>" + A.th("chart.value_share") + ": " + nf(window.TLCube.valueShare(r), 1) + "%" : "");
    };
    return o;
  }
  // years with fewer than min_lots_per_group lots in ALL data are not drawn in the year chart (a footnote lists them)
  function smallYears() {
    var all = window.TLCube.aggregate(cube(), {}).years, min = cube().min_lots_per_group;
    return all.filter(function (r) { return r.lots < min; });
  }
  function chartYear(a, P) {
    var c = chartOf("chart-year"); if (!c) { return; }
    var hide = smallYears().map(function (r) { return r.year; });
    var rows = a.years.filter(function (r) { return hide.indexOf(r.year) < 0; });
    c.setOption(stackedOption(rows, function (r) { return yearLabel(r.year); }, false, P, cube().min_lots_per_group, true), true);
  }
  function chartType(a, P) {
    var c = chartOf("chart-type"); if (!c) { return; }
    $("chart-type").style.height = (96 + 58 * a.types.length) + "px"; c.resize();
    c.setOption(stackedOption(a.types, function (r) { return t("type." + r.type); }, true, P, cube().min_lots_per_group, false), true);
  }
  // price and number of participants: median (dot) and the middle half (bar) of the winner's price drop below the estimate, per number of valid bids
  function pctTxt(v) { return nf(v, v < 1 ? 1 : 0) + "%"; }
  function chartPrice(a, P) {
    var c = chartOf("chart-price"); if (!c) { return; }
    var o = base(P), g = a.price, minL = cube().min_lots_per_group, narrow = window.innerWidth < 520;
    function ok(x) { return x.lots > 0 && x.median != null; }
    var top = Math.max.apply(null, g.map(function (x) { return ok(x) ? x.median : 0; }).concat([1]));
    o.legend = { show: false };
    o.grid.top = narrow ? 34 : 40;
    // under each bar: the group and, below it, the number of lots in the group
    o.xAxis = { type: "category", data: g.map(function (x) { return x.group; }), axisTick: { show: false }, axisLine: { lineStyle: { color: P.line } },
      axisLabel: { interval: 0, margin: 10, formatter: function (v, i) { return "{g|" + v + "}\n{n|" + nf(g[i].lots, 0) + "}"; },
                   rich: { g: { color: P.ink, fontSize: narrow ? 14 : 15, fontWeight: 600, lineHeight: 22 }, n: { color: P.muted, fontSize: narrow ? 11 : 12, lineHeight: 16 } } } };
    o.yAxis = { type: "value", min: 0, max: Math.ceil(top * 1.15 / 10) * 10, axisLabel: { color: P.muted, formatter: function (v) { return nf(v, 0) + "%"; } }, splitLine: { lineStyle: { color: P.line } } };
    o.series = [{ type: "bar", color: P.a, barMaxWidth: narrow ? 44 : 72,
      data: g.map(function (x) { return ok(x) ? { value: x.median, itemStyle: { opacity: x.lots < minL ? 0.3 : 1 } } : null; }),
      label: { show: true, position: "top", distance: 6, color: P.ink, fontWeight: 700, fontSize: narrow ? 15 : 20, formatter: function (p) { return p.value == null ? "" : pctTxt(p.value); } } }];
    o.tooltip.formatter = function (ps) {
      var x = g[ps[0].dataIndex];
      if (!ok(x)) { return ""; }
      return "<b>" + A.esc(x.group) + "</b>" + (x.lots < minL ? " — " + A.th("f.few") : "") + "<br>" + A.th("tip.price_lots", { n: x.lots }) + "<br><b>" + A.th("tip.median", { v: pctTxt(x.median) }) + "</b><br>" +
        A.th("tip.iqr", { a: pctTxt(x.p25), b: pctTxt(x.p75) });
    };
    c.setOption(o, true);
  }
  function chartImpl(a, P) {
    var c = chartOf("chart-impl"); if (!c) { return; }
    var o = base(P), minL = cube().min_lots_per_group, hide = smallYears().map(function (r) { return r.year; });
    var rows = a.impl.filter(function (r) { return hide.indexOf(r.year) < 0; });
    var cats = rows.map(function (r) { return yearLabel(r.year); });
    o.legend.data = [t("chart.lots_with")];
    o.xAxis = { type: "category", data: cats, axisLine: { lineStyle: { color: P.line } }, axisLabel: { color: P.ink, fontSize: window.innerWidth < 520 ? 11 : 12, interval: 0 } };
    o.yAxis = { type: "value", axisLabel: { color: P.muted, formatter: axisFmt() }, splitLine: { lineStyle: { color: P.line } } };
    o.series = [{ name: t("chart.lots_with"), type: "bar", color: P.a, barMaxWidth: 56,
      data: rows.map(function (r) { return { value: share() ? pct(r.with_implausible_bid, r.lots) : r.with_implausible_bid, itemStyle: fade(r.lots < minL) }; }),
      label: { show: true, position: "top", fontSize: window.innerWidth < 520 ? 10.5 : 12, fontWeight: 600, color: P.ink, formatter: function (p) { return nf(p.value, share() ? 1 : 0) + (share() ? "%" : ""); } } }];
    o.tooltip.formatter = function (ps) {
      var r = rows[ps[0].dataIndex];
      return "<b>" + A.esc(cats[ps[0].dataIndex]) + "</b>" + (r.lots < minL ? " — " + A.th("f.few") : "") + "<br>" + A.th("tip.lots", { n: r.lots }) + "<br>" + A.th("tip.with_impl", { n: r.with_implausible_bid }) +
        "<br><b>" + nf(pct(r.with_implausible_bid, r.lots), 1) + "%</b>";
    };
    c.setOption(o, true);
  }
  function chartsFailed() {
    CHARTS.forEach(function (id) { var n = $(id); n.style.height = "auto"; n.textContent = t("ui.charts_error"); });
  }

  // ECharts (about 1 MB) is fetched only when the first chart comes near the screen: the landing stays light. Same-origin file, SHA-384 checked.
  var ECHARTS = { src: "vendor/echarts-5.5.1.min.js", integrity: "sha384-Mx5lkUEQPM1pOJCwFtUICyX45KNojXbkWdYhkKUKsbv391mavbfoAmONbzkgYPzR" };
  var chartsState = "idle";   // idle -> waiting -> loading -> ok | failed
  function needCharts() {
    if (chartsState !== "idle") { return; }
    chartsState = "waiting";
    var go = function () {
      if (chartsState !== "waiting") { return; }
      chartsState = "loading";
      var s = document.createElement("script");
      s.src = ECHARTS.src; s.integrity = ECHARTS.integrity;
      s.onload = function () { chartsState = "ok"; draw(); };
      s.onerror = function () { chartsState = "failed"; chartsFailed(); };
      document.head.appendChild(s);
    };
    var first = $("chart-year");
    if ("IntersectionObserver" in window && first) {
      var io = new IntersectionObserver(function (es) { if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); go(); } }, { rootMargin: "600px 0px" });
      io.observe(first);
    } else { go(); }
  }

  function draw() {
    var a = window.TLCube.aggregate(cube(), filter), P = pal();
    refreshFilters(); hero(a); notes(a); drills(a);
    if (!window.echarts) { if (chartsState === "failed") { chartsFailed(); } else { needCharts(); } return; }
    chartYear(a, P); chartType(a, P); chartPrice(a, P); chartImpl(a, P); bindClicks();
  }
  function render() {
    if (cubeState === "new") {   // the cube is a build product (not in git); a build without it keeps the texts and says so
      cubeState = "loading";
      A.loadJSON("data/cube.json").then(function (c) { state.data.cube = c; cubeState = "ok"; render(); }, function () { cubeState = "missing"; render(); });
    }
    if (cubeState === "missing") {
      CHARTS.forEach(function (id) { var n = $(id); n.style.height = "auto"; n.textContent = t("ui.cube_error"); });
      return;
    }
    if (cubeState !== "ok") { return; }
    if (!inited) {
      inited = true; readUrl();
      $("reset").addEventListener("click", function () { filter = { years: [], types: [], cpvs: [] }; changed(); });
      A.each("#mode button", function (b) { b.addEventListener("click", function () { mode = b.getAttribute("data-mode"); changed(); }); });
      window.addEventListener("resize", function () { Object.keys(charts).forEach(function (k) { charts[k].resize(); }); });
    }
    buildFilters(); draw();
  }
  A.start({ data: FILES, render: render });
})();
