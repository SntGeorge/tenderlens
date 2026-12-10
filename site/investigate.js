// Shared pieces of the investigator UI (explore.html): the URL scheme, search normalisation and ranking, entity links, number formatting and a sortable
// table with CSV export. The functions that take no DOM run under node (site/tests/investigate.test.js); the DOM builders take the document as an
// argument, so a test can pass a small fake. Everything that comes from the data files goes into the page as text, never as markup.
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); } else { root.TLInvestigate = factory(); }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var LANGS = ["en"], LOCALE = { en: "en-US" };
  var HEX12 = /^[0-9a-f]{12}$/, LIST_ID = /^[a-z0-9_]{1,40}$/;
  var ROUTE_KEYS = ["org", "buyer", "tid", "lot", "list", "of", "with", "year", "type", "n"];
  var TYPE_RE = /^[A-Za-z][A-Za-z ]{0,29}$/;
  var LIST_IDS = ["lots_all", "lots_valid", "lots_one_valid", "lots_all_but_one", "lots_one_or_all_but_one", "lots_no_drop", "lots_cheaper", "lots_with_bids", "lots_implausible", "lots_implausible_open", "lots_bidders",
                  "org_bid", "org_won", "org_lost", "org_rejected", "org_rejected_awarded", "buyer_all", "buyer_awarded", "buyer_one_valid", "buyer_all_but_one_rejected", "buyer_won"];   // the lot lists (explore-sql.js LOT_LISTS / ORG_LISTS / BUYER_LISTS)
  var MIN_CHARS = 2, MAX_SUGGESTIONS = 10, MAX_TENDERS = 5;

  // ---- the URL scheme: ?org=<key> | ?buyer=<key> | ?tid=<tid>[&lot=<n>] | ?list=<id>; every other parameter (filters, lang) is left alone.
  // A route is { kind: "home" } | { kind: "org", key } | { kind: "buyer", key } | { kind: "tender", tid, lot } | { kind: "list", id }.
  // Anything that does not match a strict pattern is ignored (it never reaches a query).
  function parseRoute(search) {
    var sp = new URLSearchParams(search || "");
    if (HEX12.test(sp.get("org") || "")) { return { kind: "org", key: sp.get("org") }; }
    if (HEX12.test(sp.get("buyer") || "")) { return { kind: "buyer", key: sp.get("buyer") }; }
    if (/^\d{1,9}$/.test(sp.get("tid") || "")) {
      var lot = /^\d{1,3}$/.test(sp.get("lot") || "") && Number(sp.get("lot")) >= 1 ? Number(sp.get("lot")) : null;
      return { kind: "tender", tid: Number(sp.get("tid")), lot: lot };
    }
    if (LIST_ID.test(sp.get("list") || "")) {
      var r = { kind: "list", id: sp.get("list") };
      if (HEX12.test(sp.get("of") || "")) { r.of = sp.get("of"); }
      if (HEX12.test(sp.get("with") || "")) { r.with = sp.get("with"); }
      var ys = (sp.get("year") || "").split(",").filter(function (x) { return /^\d{4}$/.test(x); }).map(Number).slice(0, 12);
      if (ys.length === 1) { r.year = ys[0]; } else if (ys.length > 1) { r.years = ys; }
      var ts = (sp.get("type") || "").split(",").filter(function (x) { return TYPE_RE.test(x); }).slice(0, 6);
      if (ts.length === 1) { r.type = ts[0]; } else if (ts.length > 1) { r.types = ts; }
      if (/^[1-5]$/.test(sp.get("n") || "")) { r.n = Number(sp.get("n")); }
      return r;
    }
    return { kind: "home" };
  }
  // the query string (with "?", or "" when empty) for a route, keeping the other parameters of `search`
  function buildRoute(route, search) {
    var sp = new URLSearchParams(search || "");
    ROUTE_KEYS.forEach(function (k) { sp.delete(k); });
    if (route.kind === "org" && HEX12.test(route.key || "")) { sp.set("org", route.key); }
    else if (route.kind === "buyer" && HEX12.test(route.key || "")) { sp.set("buyer", route.key); }
    else if (route.kind === "tender" && Number.isInteger(route.tid) && route.tid >= 0) {
      sp.set("tid", String(route.tid));
      if (Number.isInteger(route.lot) && route.lot >= 1) { sp.set("lot", String(route.lot)); }
    } else if (route.kind === "list" && LIST_ID.test(route.id || "")) {
      sp.set("list", route.id);
      if (HEX12.test(route.of || "")) { sp.set("of", route.of); }
      if (HEX12.test(route.with || "")) { sp.set("with", route.with); }
      var yl = (route.years || (route.year != null ? [route.year] : [])).filter(function (y) { return Number.isInteger(y) && y >= 1000 && y <= 9999; });
      if (yl.length) { sp.set("year", yl.join(",")); }
      var tl = (route.types || (route.type ? [route.type] : [])).filter(function (x) { return TYPE_RE.test(x); });
      if (tl.length) { sp.set("type", tl.join(",")); }
      if (Number.isInteger(route.n) && route.n >= 1 && route.n <= 5) { sp.set("n", String(route.n)); }
    }
    var s = sp.toString();
    return s ? "?" + s : "";
  }
  // a link to a route that carries only the language (filters of another view do not follow a link to a profile)
  function hrefFor(route, lang) { return "explore.html" + buildRoute(route, LANGS.indexOf(lang) >= 0 ? "?lang=" + lang : ""); }
  // a link to the source page of a tender: none for synthetic data (set SOURCE_URL to a template with {tid} for real data)
  var SOURCE_URL = "";
  function sourceUrl(tid) {
    if (!SOURCE_URL || !Number.isInteger(tid) || tid < 0) { return null; }
    return SOURCE_URL.replace("{tid}", String(tid));
  }

  // ---- search normalisation: case, diacritics (accents), punctuation and spacing are ignored, and a few Latin spelling variants are folded
  // ("ph"/"f", "w"/"v", doubled letters), so close spellings of one name meet. Other scripts are only lower-cased: they are matched as typed.
  var FOLD = [["shch", "sh"], ["sch", "sh"], ["zh", "j"], ["kh", "h"], ["ye", "e"], ["yo", "o"], ["yu", "u"], ["ya", "a"], ["ph", "f"], ["ee", "i"], ["ou", "u"],
              ["w", "v"], ["x", "ks"], ["q", "k"], ["y", "i"]];
  function norm(s) {
    s = String(s == null ? "" : s).normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
    return s.replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  }
  function key(s) {
    var out = norm(s);
    FOLD.forEach(function (f) { out = out.split(f[0]).join(f[1]); });
    return out.replace(/([a-z])\1+/g, "$1");
  }
  function tokens(q) { return key(q).split(" ").filter(Boolean); }

  // score of one candidate against the query tokens: 0 = no match, 3 = the key starts with the query, 2 = every token starts a word, 1 = every token occurs
  function score(toks, keys) {
    var best = 0;
    keys.forEach(function (k) {
      if (!k) { return; }
      var hit = toks.every(function (t) { return k.indexOf(t) >= 0; }), s = 0;
      if (hit) { s = k.indexOf(toks.join(" ")) === 0 ? 3 : (toks.every(function (t) { return (" " + k).indexOf(" " + t) >= 0; }) ? 2 : 1); }
      if (s > best) { best = s; }
    });
    return best;
  }
  // rows of orgs / buyers -> candidates {kind, key, label, keys, weight}; `names` lists every spelling to match (name, variants)
  function candidates(kind, rows) {
    return rows.map(function (r) {
      var names = [r.name].concat(r.name_variants || []).filter(function (x) { return x != null && x !== ""; });
      return { kind: kind, key: r.key, label: r.name || "", names: names, keys: names.map(key), weight: Number(r.weight) || 0, row: r };
    });
  }
  // best matches first; ties by weight (bigger first), then by label, so the order never depends on the input order
  function rank(q, cands, limit) {
    var toks = tokens(q);
    if (norm(q).length < MIN_CHARS || !toks.length) { return []; }
    var out = [];
    cands.forEach(function (c) { var s = score(toks, c.keys); if (s > 0) { out.push({ c: c, s: s }); } });
    out.sort(function (a, b) { return b.s - a.s || b.c.weight - a.c.weight || (a.c.label < b.c.label ? -1 : a.c.label > b.c.label ? 1 : 0) || (a.c.key < b.c.key ? -1 : 1); });
    return out.slice(0, limit || MAX_SUGGESTIONS).map(function (x) { return x.c; });
  }
  // the query for a tender code or tid (DuckDB, bound parameters; % _ \ in the text are escaped)
  function tenderLookup(q) {
    var s = String(q == null ? "" : q).trim();
    if (s.length < 3 && !/^\d{2,}$/.test(s)) { return null; }
    var tid = /^\d{1,9}$/.test(s) ? Number(s) : -1;
    return { sql: "SELECT tid, code, title FROM tenders WHERE tid = ? OR code ILIKE ? ESCAPE '\\' ORDER BY published DESC, tid DESC LIMIT " + MAX_TENDERS,
             params: [tid, "%" + s.replace(/[\\%_]/g, "\\$&") + "%"] };
  }

  // ---- numbers and money, in the page language
  function nf(v, lang, digits) { return Number(v).toLocaleString(LOCALE[lang] || LOCALE.en, { minimumFractionDigits: digits, maximumFractionDigits: digits }); }
  function formatInt(v, lang) { return v == null ? "—" : nf(v, lang, 0); }
  function formatMoney(v, currency, lang) {
    if (v == null) { return "—"; }
    return nf(v, lang, 2) + (currency ? " " + currency : "");
  }
  function formatPct(v, lang) { return v == null ? "—" : nf(v, lang, 1) + "%"; }

  // ---- entity link: a name that links to a profile; a masked bidder (or one without a key) is only text, never a link
  function entityRef(kind, k, name, masks, lang) {
    var text = name == null ? "" : String(name);
    if ((masks || []).indexOf(text) >= 0) { return { type: "mask", text: text }; }
    if ((kind === "org" || kind === "buyer") && HEX12.test(k || "")) { return { type: "link", text: text, href: hrefFor({ kind: kind, key: k }, lang) }; }
    return { type: "text", text: text };
  }
  function renderRef(doc, ref) {
    var el = doc.createElement(ref.type === "link" ? "a" : "span");
    el.textContent = ref.text;
    if (ref.type === "link") { el.setAttribute("href", ref.href); }
    if (ref.type === "mask") { el.setAttribute("class", "mask"); }
    return el;
  }

  // ---- sorting: nulls last in both directions, numbers by value, text by code unit (the same in every browser), stable
  function sortRows(rows, getValue, dir) {
    var d = dir < 0 ? -1 : 1;
    return rows.map(function (r, i) { return { r: r, i: i, v: getValue(r) }; }).sort(function (a, b) {
      var an = a.v == null || a.v === "", bn = b.v == null || b.v === "";
      if (an || bn) { return an && bn ? a.i - b.i : (an ? 1 : -1); }
      var x = typeof a.v === "number" && typeof b.v === "number" ? a.v - b.v : (String(a.v).toLowerCase() < String(b.v).toLowerCase() ? -1 : String(a.v).toLowerCase() > String(b.v).toLowerCase() ? 1 : 0);
      return x ? d * x : a.i - b.i;
    }).map(function (x) { return x.r; });
  }

  // ---- a sortable table with CSV export.
  // spec: { columns: [{ key, label, numeric, cell(row) -> text | number | ref, sortValue(row), csv(row) }], rows, sort: { key, dir }, toCsv(columns, rows),
  //         csvLabel, csvFile, onCsv(blobText, fileName) }.  The "cell" of a ref ({type, text, href}) is drawn by renderRef.
  function plainValue(c, row) { var v = c.cell ? c.cell(row) : row[c.key]; return v != null && typeof v === "object" ? v.text : v; }
  function makeTable(doc, spec) {
    var state = { key: (spec.sort && spec.sort.key) || null, dir: (spec.sort && spec.sort.dir) || 1 };
    var table = doc.createElement("table"), thead = doc.createElement("thead"), hr = doc.createElement("tr"), tbody = doc.createElement("tbody"), btns = {};
    table.appendChild(thead); thead.appendChild(hr); table.appendChild(tbody);
    spec.columns.forEach(function (c) {
      var th = doc.createElement("th");
      if (c.numeric) { th.setAttribute("class", "nr"); }
      if (spec.noSort) { th.textContent = c.label; }   // a page of a server-sorted list: sorting the page alone would mislead
      else {
        var b = doc.createElement("button");
        b.setAttribute("type", "button"); b.textContent = c.label;
        b.addEventListener("click", function () { state.dir = state.key === c.key ? -state.dir : (c.numeric ? -1 : 1); state.key = c.key; draw(); });
        th.appendChild(b);
      }
      btns[c.key] = th; hr.appendChild(th);
    });
    function ordered() {
      var c = spec.columns.filter(function (x) { return x.key === state.key; })[0];
      return c ? sortRows(spec.rows, function (r) { return c.sortValue ? c.sortValue(r) : plainValue(c, r); }, state.dir) : spec.rows.slice();
    }
    function draw() {
      while (tbody.firstChild) { tbody.removeChild(tbody.firstChild); }
      ordered().forEach(function (row) {
        var tr = doc.createElement("tr");
        spec.columns.forEach(function (c) {
          var td = doc.createElement("td"), v = c.cell ? c.cell(row) : row[c.key];
          if (c.numeric || c.wrap) { td.setAttribute("class", c.numeric ? "nr" : "wrapcell"); }
          td.setAttribute("data-label", c.label);
          if (v != null && typeof v === "object") { td.appendChild(renderRef(doc, v)); } else { td.textContent = v == null ? "—" : String(v); }
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      spec.columns.forEach(function (c) {
        if (c.key === state.key) { btns[c.key].setAttribute("aria-sort", state.dir < 0 ? "descending" : "ascending"); } else { btns[c.key].removeAttribute("aria-sort"); }
      });
    }
    function csvText() {
      var cols = spec.columns.map(function (c) { return c.key; });
      return spec.toCsv(cols, ordered().map(function (r) {
        var o = {}; spec.columns.forEach(function (c) { o[c.key] = c.csv ? c.csv(r) : plainValue(c, r); }); return o;
      }));
    }
    var wrap = doc.createElement("div"), scroll = doc.createElement("div");
    scroll.setAttribute("class", "tablewrap-in"); scroll.appendChild(table); wrap.appendChild(scroll);
    if (spec.tableClass) { table.setAttribute("class", spec.tableClass); }
    if (spec.toCsv && spec.onCsv) {
      var p = doc.createElement("p"), b = doc.createElement("button");
      b.setAttribute("type", "button"); b.textContent = spec.csvLabel || "CSV";
      b.addEventListener("click", function () { spec.onCsv("﻿" + csvText(), spec.csvFile || "table.csv"); });
      p.appendChild(b); wrap.appendChild(p);
    }
    draw();
    return { el: wrap, redraw: draw, csv: csvText, state: state };
  }

  // ---- the card of one tender: its header, every lot with the facts row, and the bids of each lot.
  // data = { tender, lots, bids } (the rows of explore-sql.js cardTender / cardLots / cardBids); ctx = { t(key, params), lang, masks, flags, typeLabel, statusLabel,
  // groupLabel, cardLot, toCsv, onCsv(text, file), onClose }. Everything that comes from the data is text; links are made only for keys that match HEX12.
  var DEFINITIONS = { one_valid_bid: "m-one-valid-bid", all_but_one_rejected: "m-all-but-one-rejected", one_valid_bid_no_price_drop: "m-no-price-drop",
                      cheaper_bid_rejected: "m-cheaper-bid-rejected", implausible_bid: "m-implausible-bid" };
  function definitionHref(fact, lang) { return DEFINITIONS[fact] ? "methodology.html" + (LANGS.indexOf(lang) >= 0 ? "?lang=" + lang : "") + "#" + DEFINITIONS[fact] : null; }
  function formatDecimal(v, lang, digits) { return v == null ? "—" : nf(v, lang, digits); }
  // an amount or a percentage: no decimals when there is no fractional part, otherwise two
  function formatAmount(v, lang) { return v == null ? "—" : nf(v, lang, Number(v) % 1 === 0 ? 0 : 2); }
  function formatDateTime(v) { return v == null || v === "" ? "—" : String(v).replace("T", " ").slice(0, 16); }
  function el(doc, tag, cls, text) { var e = doc.createElement(tag); if (cls) { e.setAttribute("class", cls); } if (text != null) { e.textContent = text; } return e; }

  function bidsTable(doc, bids, ctx, tid, lotNo) {
    var t = ctx.t, lang = ctx.lang;
    var maskText = function (n) { return n === ctx.masks[0] ? t("x.d.ie") : n === ctx.masks[1] ? t("x.d.no_form") : n; };
    var note = function (b) { var n = []; if (b.implausible) { n.push(t("x.d.note_implausible")); } if (b.test_entry) { n.push(t("x.d.note_test")); } return n.join("; "); };
    return makeTable(doc, {
      columns: [
        { key: "place", label: t("x.d.place"), cell: function (b) { return b.place == null ? null : String(b.place); }, sortValue: function (b) { return b.place; }, csv: function (b) { return b.place; } },
        { key: "participant", label: t("x.d.participant"), wrap: true, cell: function (b) {
            var r = entityRef("org", b.org_key, b.name == null ? "—" : b.name, ctx.masks, lang); if (r.type === "mask") { r.text = maskText(r.text); } return r; } },
        { key: "value", label: t("x.d.value"), numeric: true, cell: function (b) { return formatAmount(b.value, lang); }, sortValue: function (b) { return b.value; }, csv: function (b) { return b.value; } },
        { key: "vat_pct", label: t("x.d.vat"), numeric: true, cell: function (b) { return b.vat_pct == null ? "—" : formatAmount(b.vat_pct, lang) + "%"; }, sortValue: function (b) { return b.vat_pct; }, csv: function (b) { return b.vat_pct; } },
        { key: "price", label: t("x.d.price"), numeric: true, cell: function (b) { return formatAmount(b.price, lang); }, sortValue: function (b) { return b.price; }, csv: function (b) { return b.price; } },
        { key: "below_estimate_pct", label: t("x.d.below"), numeric: true, cell: function (b) { return formatPct(b.below_estimate_pct, lang); }, sortValue: function (b) { return b.below_estimate_pct; }, csv: function (b) { return b.below_estimate_pct; } },
        { key: "rejected", label: t("x.d.status"), cell: function (b) { return b.rejected ? t("x.d.rejected") : t("x.d.accepted"); }, sortValue: function (b) { return b.rejected ? 1 : 0; }, csv: function (b) { return b.rejected ? "rejected" : "not rejected"; } },
        { key: "note", label: t("x.d.note"), wrap: true, cell: function (b) { return note(b) || null; }, csv: function (b) { return note(b); } }],
      rows: bids, tableClass: "bids", sort: { key: "place", dir: 1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv"), csvFile: "tender-" + tid + "-lot-" + lotNo + "-bids.csv" });
  }

  function renderCard(doc, data, ctx) {
    var t = ctx.t, lang = ctx.lang, tn = data.tender, box = el(doc, "div", "cardbody");
    var close = el(doc, "button", "cardclose", t("x.card.close")); close.setAttribute("type", "button"); if (ctx.onClose) { close.addEventListener("click", ctx.onClose); } box.appendChild(close);
    box.appendChild(el(doc, "h2", "", (tn.code || "") + (tn.title ? ": " + tn.title : "")));
    var dl = el(doc, "dl", "facts");
    var add = function (label, value) {
      dl.appendChild(el(doc, "dt", "", label));
      var dd = el(doc, "dd", ""); if (value != null && typeof value === "object") { dd.appendChild(renderRef(doc, value)); } else { dd.textContent = value == null || value === "" ? "—" : value; } dl.appendChild(dd);
    };
    var sum = tn.sum_estimate != null ? formatAmount(tn.sum_estimate, lang) + (tn.currency ? " " + tn.currency : "") : (tn.currency === "mixed" ? t("x.mixed") : "—");
    add(t("x.card.buyer"), tn.buyer ? entityRef("buyer", tn.buyer_key, tn.buyer, ctx.masks, lang) : null);
    add(t("x.card.type"), ctx.typeLabel(tn.type));
    add(t("x.card.status"), ctx.statusLabel(tn.status) + " · " + ctx.groupLabel(tn.status_group));
    var when = function (v) { return formatDateTime(v); };
    add(t("x.card.published"), when(tn.publish_time || tn.published));
    add(t("x.card.bid_end"), when(tn.bid_end_time));
    add(t("x.card.auction"), when(tn.auction_time));
    add(t("x.card.window"), formatDecimal(tn.window_days, lang, 1));
    add(t("x.card.sum"), sum);
    add(t("x.card.lots"), formatInt(tn.n_lots, lang));
    box.appendChild(dl);
    var lots = data.lots || [];
    if (ctx.cardLot != null && !lots.some(function (l) { return l.lot_no === ctx.cardLot; })) { box.appendChild(el(doc, "p", "warn", t("x.card.lot_missing", { n: ctx.cardLot }))); }
    if (!lots.length) { box.appendChild(el(doc, "p", "note", t("x.d.no_lots_status", { status: ctx.statusLabel(tn.status) }))); }
    lots.forEach(function (lot) {
      var lb = el(doc, "div", "lot" + (ctx.cardLot != null && lot.lot_no === ctx.cardLot ? " hl" : "")); lb.setAttribute("data-lot", String(lot.lot_no));
      lb.appendChild(el(doc, "h3", "", t("x.d.lot", { n: lot.lot_no }) + ": " + (lot.title || t("x.no_title"))));
      var meta = [];
      if (lot.estimate != null) { meta.push(t("x.d.estimate", { v: formatAmount(lot.estimate, lang), cur: lot.currency || "" })); }
      meta.push(t("x.card.cpv") + " " + (lot.cpv || "—"));
      meta.push(t("x.card.bids", { n: lot.n_bids, valid: lot.n_valid_bids }));
      lb.appendChild(el(doc, "p", "est", meta.join(" · ")));
      var facts = ctx.flags.filter(function (f) { return lot[f]; });
      if (facts.length) {
        var fp = el(doc, "p", "est factsrow", t("x.card.facts") + " ");
        facts.forEach(function (f, i) {
          if (i) { fp.appendChild(el(doc, "span", "", "; ")); }
          var a = el(doc, "a", "", t("x.flag." + f)); a.setAttribute("href", definitionHref(f, lang)); fp.appendChild(a);
        });
        lb.appendChild(fp);
        if (lot.cheaper_bid_rejected) { lb.appendChild(el(doc, "p", "note small", t("x.card.facts_hint"))); }
      }
      var mine = (data.bids || []).filter(function (b) { return b.lot_no === lot.lot_no; });
      if (mine.length) { lb.appendChild(bidsTable(doc, mine, ctx, tn.tid, lot.lot_no).el); } else { lb.appendChild(el(doc, "p", "note", t("x.d.no_bids"))); }
      box.appendChild(lb);
    });
    var url = sourceUrl(Number(tn.tid));
    if (url) { var a = el(doc, "a", "source", t("x.d.source")); a.setAttribute("href", url); a.setAttribute("target", "_blank"); a.setAttribute("rel", "noopener noreferrer"); box.appendChild(a); }
    return box;
  }

  // ---- the organisation profile. data = { org, years, buyers, lots, hist } (rows of orgs / org_year / org_buyer+buyers / org_lots / drop_hist),
  // ctx = { t, lang, masks, pickName(row), cpvLabel(division), toCsv, onCsv }. Facts only: no score, no rank, no colour that grades, no comparison wording.
  var MIN_CHART_LOTS = 20;
  var SVGNS = "http://www.w3.org/2000/svg";
  function listHref(id, params, lang) {
    if (LIST_IDS.indexOf(id) < 0) { return null; }
    var r = { kind: "list", id: id }; Object.keys(params || {}).forEach(function (k) { r[k] = params[k]; });
    return hrefFor(r, lang);
  }
  function sv(doc, tag, attrs, text) {
    var e = doc.createElementNS ? doc.createElementNS(SVGNS, tag) : doc.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, String(attrs[k])); });
    if (text != null) { e.textContent = text; }
    return e;
  }
  // grouped or overlaid bars. spec: { aria, max, mode: "group" | "overlay", fmt(v), categories: [{ label, tip, values: [..] }], classes: [..] }
  function barChart(doc, spec) {
    var W = 680, H = 250, L = 52, R = 8, T = 14, B = 44, n = Math.max(spec.categories.length, 1), pw = (W - L - R) / n, ph = H - T - B, max = spec.max > 0 ? spec.max : 1;
    var svg = sv(doc, "svg", { "class": "chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": spec.aria });
    svg.appendChild(sv(doc, "title", {}, spec.aria));
    var y = function (v) { return Math.round((T + ph - ph * v / max) * 10) / 10; };
    svg.appendChild(sv(doc, "line", { "class": "axis", x1: L, x2: W - R, y1: T + ph, y2: T + ph }));
    svg.appendChild(sv(doc, "text", { "class": "tick", x: L - 6, y: T + ph + 4, "text-anchor": "end" }, spec.fmt(0)));
    svg.appendChild(sv(doc, "text", { "class": "tick", x: L - 6, y: T + 4, "text-anchor": "end" }, spec.fmt(max)));
    spec.categories.forEach(function (c, i) {
      var g = sv(doc, "g", {}), x0 = L + i * pw + pw * 0.1, inner = pw * 0.8, k = c.values.length;
      g.appendChild(sv(doc, "title", {}, c.tip));
      c.values.forEach(function (v, j) {
        var w = spec.mode === "overlay" ? inner : inner / k, x = spec.mode === "overlay" ? x0 : x0 + j * w, top = y(v || 0);
        g.appendChild(sv(doc, "rect", { "class": spec.classes[j], x: Math.round(x * 10) / 10, y: top, width: Math.round(w * 10) / 10, height: Math.round((T + ph - top) * 10) / 10 }));
      });
      g.appendChild(sv(doc, "text", { "class": "tick", x: Math.round((L + i * pw + pw / 2) * 10) / 10, y: T + ph + 16, "text-anchor": "middle" }, c.label));
      svg.appendChild(g);
    });
    if (spec.xTitle) { svg.appendChild(sv(doc, "text", { "class": "tick", x: Math.round((L + W - R) / 2), y: H - 6, "text-anchor": "middle" }, spec.xTitle)); }
    return svg;
  }
  // a chart with its numbers: the table is always in the page for a screen reader, and a button shows it to everybody (a phone has no hover)
  function chartBlock(doc, ctx, spec) {
    var t = ctx.t, box = el(doc, "div", "chartblock"), tid = "tbl-" + spec.id;
    box.appendChild(barChart(doc, spec.chart));
    if (spec.legend) {
      var lg = el(doc, "p", "legend");
      spec.legend.forEach(function (l) { var sw = el(doc, "span", "swatch " + l.cls); sw.setAttribute("aria-hidden", "true"); lg.appendChild(sw); lg.appendChild(el(doc, "span", "", " " + l.text + "   ")); });
      box.appendChild(lg);
    }
    var btn = el(doc, "button", "numbers", t("x.p.show_numbers")); btn.setAttribute("type", "button"); btn.setAttribute("aria-expanded", "false"); btn.setAttribute("aria-controls", tid);
    var holder = el(doc, "div", "sr-only"); holder.setAttribute("id", tid); holder.appendChild(spec.table.el);
    btn.addEventListener("click", function () {
      var open = btn.getAttribute("aria-expanded") === "true";
      btn.setAttribute("aria-expanded", open ? "false" : "true"); btn.textContent = open ? t("x.p.show_numbers") : t("x.p.hide_numbers"); holder.setAttribute("class", open ? "sr-only" : "numbers-open");
    });
    box.appendChild(btn); box.appendChild(holder);
    return box;
  }
  function binLabel(bin, t, lang, short) {
    var lo = bin.lo, hi = bin.hi, f = function (v) { return formatAmount(v, lang); };
    if (short) { return lo == null ? "<" + f(hi) : hi == null ? f(lo) + "+" : f(lo) + "–" + f(hi); }
    return lo == null ? t("x.p.bin.first", { hi: f(hi) }) : hi == null ? t("x.p.bin.last", { lo: f(lo) }) : t("x.p.bin.mid", { lo: f(lo), hi: f(hi) });
  }
  function binOf(bins, v) {
    for (var i = 0; i < bins.length; i++) { if ((bins[i].lo == null || v >= bins[i].lo) && (bins[i].hi == null || v < bins[i].hi)) { return i; } }
    return -1;
  }
  // who bids with whom: the centre, the first ring evenly around it, each first-ring company's own partners in its sector of the second ring.
  // rows: pairs { a, b, n_tenders, ... } with the pairs of the centre first; returns positions in a W x H box.
  function networkLayout(center, rows, max1, max2) {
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
    var W = 680, H = 520, cx = W / 2, cy = H / 2, R1 = 140, R2 = 228, n1 = Math.max(ring1.length, 1), sector = 2 * Math.PI / n1;
    var r1 = function (v) { return Math.round(v * 10) / 10; };
    pos[center] = [cx, cy];
    ring1.forEach(function (k, i) {
      var a = -Math.PI / 2 + i * sector; pos[k] = [r1(cx + R1 * Math.cos(a)), r1(cy + R1 * Math.sin(a))];
      var c = kids[k], m = c.length;
      c.forEach(function (kk, j) { var b = a + (m > 1 ? (j / (m - 1) - 0.5) * sector * 0.8 : 0); pos[kk] = [r1(cx + R2 * Math.cos(b)), r1(cy + R2 * Math.sin(b))]; });
    });
    return { pos: pos, ring1: ring1, ring2: Object.keys(pos).filter(function (k) { return k !== center && ring1.indexOf(k) < 0; }), W: W, H: H, cx: cx };
  }
  // the network section of the organisation profile: an SVG (names of the centre and the first ring, the others on hover; every node links to its
  // profile) and, for a screen reader or a phone, the first ring as a table behind "show the numbers"
  function networkBlock(doc, ctx, key, centerName, rows, max1, max2) {
    var t = ctx.t, lang = ctx.lang, b = section(doc, t("x.p.net_h"), t("x.p.net_note", { n1: max1, n2: max2 }));
    if (!rows.length) { b.appendChild(el(doc, "p", "note", t("x.p.net_none"))); return b; }
    var names = {}; names[key] = centerName;
    rows.forEach(function (r) { names[r.a] = r.na; names[r.b] = r.nb; });
    var L = networkLayout(key, rows, max1, max2), pos = L.pos;
    var svg = sv(doc, "svg", { "class": "net", viewBox: "0 0 " + L.W + " " + L.H, role: "img", "aria-label": t("x.p.net_aria", { name: centerName }) });
    svg.appendChild(sv(doc, "title", {}, t("x.p.net_aria", { name: centerName })));
    var maxT = rows.reduce(function (m, r) { return Math.max(m, r.n_tenders || 0); }, 1);
    rows.forEach(function (r) {
      if (!pos[r.a] || !pos[r.b]) { return; }
      var inner = r.a === key || r.b === key;
      var ln = sv(doc, "line", { "class": inner ? "net-e net-e1" : "net-e", x1: pos[r.a][0], y1: pos[r.a][1], x2: pos[r.b][0], y2: pos[r.b][1],
                                 "stroke-width": Math.round((0.8 + 4 * Math.sqrt((r.n_tenders || 0) / maxT)) * 10) / 10 });
      ln.appendChild(sv(doc, "title", {}, t("x.p.net_tip_pair", { a: names[r.a], b: names[r.b], tenders: formatInt(r.n_tenders, lang), lots: formatInt(r.n_lots, lang),
                                                                   a_ahead: formatInt(r.a_ahead, lang), b_ahead: formatInt(r.b_ahead, lang) })));
      svg.appendChild(ln);
    });
    var trunc = function (s) { s = String(s || ""); return s.length > 28 ? s.slice(0, 27) + "…" : s; };
    Object.keys(pos).forEach(function (k) {
      var main = k === key, first = L.ring1.indexOf(k) >= 0, x = pos[k][0], y = pos[k][1], right = x >= L.cx;
      var node = main ? sv(doc, "g", { "class": "net-n net-c" }) : sv(doc, "a", { "class": first ? "net-n net-1" : "net-n net-2", href: hrefFor({ kind: "org", key: k }, lang) });
      node.appendChild(sv(doc, "title", {}, names[k] || ""));
      node.appendChild(sv(doc, "circle", { cx: x, cy: y, r: main ? 10 : first ? 7 : 4.5 }));
      if (main || first) {
        node.appendChild(sv(doc, "text", { x: main ? x : x + (right ? 11 : -11), y: main ? y - 15 : y + 4, "text-anchor": main ? "middle" : right ? "start" : "end" }, trunc(names[k])));
      }
      svg.appendChild(node);
    });
    var box = el(doc, "div", "chartblock netblock");
    box.appendChild(svg);
    var ring = rows.filter(function (r) { return r.a === key || r.b === key; }).map(function (r) {
      var other = r.a === key ? r.b : r.a;
      return { key: other, name: names[other], n_tenders: r.n_tenders, n_lots: r.n_lots, ahead: r.a === key ? r.a_ahead : r.b_ahead, behind: r.a === key ? r.b_ahead : r.a_ahead };
    }).filter(function (r) { return L.ring1.indexOf(r.key) >= 0; });
    var table = makeTable(doc, { tableClass: "plain", rows: ring, sort: { key: "n_tenders", dir: -1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"),
      csvFile: "organisation-" + key + "-network.csv", columns: [
        { key: "name", label: t("x.p.net_c.name"), wrap: true, cell: function (r) { return { type: "link", text: r.name, href: hrefFor({ kind: "org", key: r.key }, lang) }; }, sortValue: function (r) { return r.name; }, csv: function (r) { return r.name; } },
        { key: "n_tenders", label: t("x.p.net_c.tenders"), numeric: true, cell: function (r) { return formatInt(r.n_tenders, lang); }, sortValue: function (r) { return r.n_tenders; }, csv: function (r) { return r.n_tenders; } },
        { key: "n_lots", label: t("x.p.net_c.lots"), numeric: true, cell: function (r) { return formatInt(r.n_lots, lang); }, sortValue: function (r) { return r.n_lots; }, csv: function (r) { return r.n_lots; } },
        { key: "ahead", label: t("x.p.net_c.ahead"), numeric: true, cell: function (r) { return formatInt(r.ahead, lang); }, sortValue: function (r) { return r.ahead; }, csv: function (r) { return r.ahead; } },
        { key: "behind", label: t("x.p.net_c.behind"), numeric: true, cell: function (r) { return formatInt(r.behind, lang); }, sortValue: function (r) { return r.behind; }, csv: function (r) { return r.behind; } }] });
    var tid = "tbl-net", btn = el(doc, "button", "numbers", t("x.p.show_numbers")); btn.setAttribute("type", "button"); btn.setAttribute("aria-expanded", "false"); btn.setAttribute("aria-controls", tid);
    var holder = el(doc, "div", "sr-only"); holder.setAttribute("id", tid); holder.appendChild(table.el);
    btn.addEventListener("click", function () {
      var open = btn.getAttribute("aria-expanded") === "true";
      btn.setAttribute("aria-expanded", open ? "false" : "true"); btn.textContent = open ? t("x.p.show_numbers") : t("x.p.hide_numbers"); holder.setAttribute("class", open ? "sr-only" : "numbers-open");
    });
    box.appendChild(btn); box.appendChild(holder);
    b.appendChild(box);
    return b;
  }
  function section(doc, title, noteText) {
    var b = el(doc, "section", "pblock"); b.appendChild(el(doc, "h3", "", title));
    if (noteText) { b.appendChild(el(doc, "p", "note", noteText)); }
    return b;
  }
  function link(doc, text, href) { var a = el(doc, "a", "", text); a.setAttribute("href", href); return a; }

  function renderOrgProfile(doc, data, ctx) {
    var t = ctx.t, lang = ctx.lang, o = data.org, key = o.org_key, box = el(doc, "div", "profilebody");
    var showLots = function (id, extra) { return link(doc, t("x.p.show_lots"), listHref(id, Object.assign({ of: key }, extra || {}), lang)); };
    box.appendChild(el(doc, "p", "kicker", t("x.search.org")));
    var name = ctx.pickName(o);
    box.appendChild(el(doc, "h2", "", name));
    var others = []; [o.name].concat(o.name_variants || []).forEach(function (n) { if (n && n !== name && others.indexOf(n) < 0) { others.push(n); } });
    if (others.length) { box.appendChild(el(doc, "p", "note", t("x.p.also") + " " + others.join("; "))); }

    // ---- totals
    var dl = el(doc, "dl", "facts");
    var add = function (label, value, linkEl) {
      dl.appendChild(el(doc, "dt", "", label));
      var dd = el(doc, "dd", "", value == null || value === "" ? "—" : value); if (linkEl) { dd.appendChild(el(doc, "span", "", " · ")); dd.appendChild(linkEl); } dl.appendChild(dd);
    };
    add(t("x.p.seen_label"), o.first_seen ? t("x.p.seen", { first: String(o.first_seen).slice(0, 10), last: String(o.last_seen).slice(0, 10) }) : null);
    add(t("x.p.f.tenders"), formatInt(o.n_tenders, lang));
    add(t("x.p.f.bid"), formatInt(o.n_lots_bid, lang), showLots("org_bid"));
    add(t("x.p.f.won"), formatInt(o.n_lots_won, lang), showLots("org_won"));
    add(t("x.p.f.won_base"), t("x.p.f.won_base_v", { won: formatInt(o.n_lots_won, lang), bid: formatInt(o.n_lots_bid_awarded, lang) }));
    add(t("x.p.f.value"), formatAmount(o.value_won, lang));
    add(t("x.p.f.buyers"), formatInt(o.n_buyers, lang));
    add(t("x.p.f.rejected"), formatInt(o.n_rejected, lang), showLots("org_rejected"));
    box.appendChild(dl);

    // ---- 1. activity by year
    var years = (data.years || []).slice().sort(function (a, b) { return (a.year || 9999) - (b.year || 9999); });
    var yl = function (y) { return y ? String(y) : t("x.p.year_none"); };
    var b1 = section(doc, t("x.p.years_h"), t("x.p.years_note"));
    var ytable = makeTable(doc, { tableClass: "plain", rows: years, sort: null, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "organisation-" + key + "-years.csv", columns: [
      { key: "year", label: t("x.p.c.year"), cell: function (r) { return yl(r.year); }, sortValue: function (r) { return r.year || 9999; }, csv: function (r) { return r.year; } },
      { key: "n_tenders", label: t("x.p.c.tenders"), numeric: true, cell: function (r) { return formatInt(r.n_tenders, lang); }, sortValue: function (r) { return r.n_tenders; }, csv: function (r) { return r.n_tenders; } },
      { key: "n_lots_bid", label: t("x.p.c.bid"), numeric: true, cell: function (r) { return r.year ? { type: "link", text: formatInt(r.n_lots_bid, lang), href: listHref("org_bid", { of: key, year: r.year }, lang) } : formatInt(r.n_lots_bid, lang); },
        sortValue: function (r) { return r.n_lots_bid; }, csv: function (r) { return r.n_lots_bid; } },
      { key: "n_lots_won", label: t("x.p.c.won"), numeric: true, cell: function (r) { return r.year ? { type: "link", text: formatInt(r.n_lots_won, lang), href: listHref("org_won", { of: key, year: r.year }, lang) } : formatInt(r.n_lots_won, lang); },
        sortValue: function (r) { return r.n_lots_won; }, csv: function (r) { return r.n_lots_won; } },
      { key: "value_won", label: t("x.p.c.value"), numeric: true, cell: function (r) { return formatAmount(r.value_won, lang); }, sortValue: function (r) { return r.value_won; }, csv: function (r) { return r.value_won; } }] });
    var ymax = years.reduce(function (m, r) { return Math.max(m, r.n_lots_bid || 0, r.n_lots_won || 0); }, 0);
    b1.appendChild(chartBlock(doc, ctx, { id: "years", table: ytable, legend: [{ cls: "bar-bid", text: t("x.p.leg.bid") }, { cls: "bar-won", text: t("x.p.leg.won") }],
      chart: { aria: t("x.p.aria_years"), max: ymax, mode: "group", fmt: function (v) { return formatInt(v, lang); }, classes: ["bar-bid", "bar-won"],
               categories: years.map(function (r) { return { label: yl(r.year), values: [r.n_lots_bid, r.n_lots_won], tip: t("x.p.tip_years", { year: yl(r.year), bid: formatInt(r.n_lots_bid, lang), won: formatInt(r.n_lots_won, lang) }) }; }) } }));
    box.appendChild(b1);

    // ---- 2. buyers
    var b2 = section(doc, t("x.p.buyers_h"), t("x.p.buyers_note"));
    var rows = (data.buyers || []).slice();
    b2.appendChild(makeTable(doc, { tableClass: "plain", rows: rows, sort: { key: "n_lots_won", dir: -1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "organisation-" + key + "-buyers.csv", columns: [
      { key: "buyer", label: t("x.p.c.buyer"), wrap: true, cell: function (r) { return entityRef("buyer", r.buyer_key, ctx.pickName(r), ctx.masks, lang); }, sortValue: function (r) { return ctx.pickName(r); }, csv: function (r) { return ctx.pickName(r); } },
      { key: "n_tenders", label: t("x.p.c.tenders"), numeric: true, cell: function (r) { return formatInt(r.n_tenders, lang); }, sortValue: function (r) { return r.n_tenders; }, csv: function (r) { return r.n_tenders; } },
      { key: "n_lots_bid", label: t("x.p.c.bid"), numeric: true, cell: function (r) { return { type: "link", text: formatInt(r.n_lots_bid, lang), href: listHref("org_bid", { of: key, with: r.buyer_key }, lang) }; },
        sortValue: function (r) { return r.n_lots_bid; }, csv: function (r) { return r.n_lots_bid; } },
      { key: "n_lots_won", label: t("x.p.c.won"), numeric: true, cell: function (r) { return { type: "link", text: formatInt(r.n_lots_won, lang), href: listHref("org_won", { of: key, with: r.buyer_key }, lang) }; },
        sortValue: function (r) { return r.n_lots_won; }, csv: function (r) { return r.n_lots_won; } },
      { key: "value_won", label: t("x.p.c.value"), numeric: true, cell: function (r) { return formatAmount(r.value_won, lang); }, sortValue: function (r) { return r.value_won; }, csv: function (r) { return r.value_won; } },
      { key: "first", label: t("x.p.c.first"), cell: function (r) { return r.first ? String(r.first).slice(0, 10) : null; }, sortValue: function (r) { return r.first ? String(r.first) : null; }, csv: function (r) { return r.first ? String(r.first).slice(0, 10) : ""; } },
      { key: "last", label: t("x.p.c.last"), cell: function (r) { return r.last ? String(r.last).slice(0, 10) : null; }, sortValue: function (r) { return r.last ? String(r.last) : null; }, csv: function (r) { return r.last ? String(r.last).slice(0, 10) : ""; } }] }).el);
    box.appendChild(b2);

    // ---- 3. outcomes and the winning price against the estimate
    var lots = data.lots || [], aw = lots.filter(function (l) { return l.awarded; }), won = aw.filter(function (l) { return l.won; });
    var rej = aw.filter(function (l) { return !l.won && l.rejected; }), lost = aw.filter(function (l) { return !l.won && !l.rejected; });
    var b3 = section(doc, t("x.p.out_h"), t("x.p.out_note", { n: formatInt(aw.length, lang), other: formatInt(lots.length - aw.length, lang) }));
    var share = function (n) { return aw.length ? formatPct(100 * n / aw.length, lang) : "—"; };
    b3.appendChild(makeTable(doc, { tableClass: "plain", rows: [{ k: "won", n: won.length, id: "org_won" }, { k: "notwon", n: lost.length, id: "org_lost" }, { k: "rejected", n: rej.length, id: "org_rejected_awarded" }], sort: null, columns: [
      { key: "k", label: t("x.p.c.outcome"), wrap: true, cell: function (r) { return t("x.p.out." + r.k); } },
      { key: "n", label: t("x.p.c.lots"), numeric: true, cell: function (r) { return { type: "link", text: formatInt(r.n, lang), href: listHref(r.id, { of: key }, lang) }; } },
      { key: "share", label: t("x.p.c.share"), numeric: true, cell: function (r) { return share(r.n); } }] }).el);
    var bins = (data.hist || []).slice().sort(function (a, b) { return a.bin_no - b.bin_no; });
    var wv = won.filter(function (l) { return l.below_estimate_pct != null; }), counts = bins.map(function () { return 0; });
    wv.forEach(function (l) { var i = binOf(bins, l.below_estimate_pct); if (i >= 0) { counts[i] += 1; } });
    var marketTotal = bins.reduce(function (s2, b) { return s2 + b.n_lots; }, 0);
    var sh = function (n, tot) { return tot ? n / tot : 0; };
    var dtable = makeTable(doc, { tableClass: "plain", rows: bins.map(function (b, i) { return { bin: b, n: counts[i], m: b.n_lots }; }), sort: null, toCsv: ctx.toCsv, onCsv: ctx.onCsv,
      csvLabel: t("x.d.csv_generic"), csvFile: "organisation-" + key + "-below-estimate.csv", columns: [
      { key: "bin", label: t("x.p.c.bin"), cell: function (r) { return binLabel(r.bin, t, lang, false); }, csv: function (r) { return binLabel(r.bin, t, "en", true); } },
      { key: "n", label: t("x.p.c.org_lots"), numeric: true, cell: function (r) { return formatInt(r.n, lang); }, csv: function (r) { return r.n; } },
      { key: "ns", label: t("x.p.c.org_share"), numeric: true, cell: function (r) { return formatPct(100 * sh(r.n, wv.length), lang); }, csv: function (r) { return Math.round(10000 * sh(r.n, wv.length)) / 100; } },
      { key: "m", label: t("x.p.c.all_lots"), numeric: true, cell: function (r) { return formatInt(r.m, lang); }, csv: function (r) { return r.m; } },
      { key: "ms", label: t("x.p.c.all_share"), numeric: true, cell: function (r) { return formatPct(100 * sh(r.m, marketTotal), lang); }, csv: function (r) { return Math.round(10000 * sh(r.m, marketTotal)) / 100; } }] });
    b3.appendChild(el(doc, "h4", "", t("x.p.drop_h")));
    if (wv.length < MIN_CHART_LOTS) {
      b3.appendChild(el(doc, "p", "note", t("x.p.few", { n: formatInt(wv.length, lang), min: MIN_CHART_LOTS })));
      b3.appendChild(dtable.el);
    } else {
      var smax = Math.max.apply(null, bins.map(function (b, i) { return Math.max(sh(counts[i], wv.length), sh(b.n_lots, marketTotal)); }));
      b3.appendChild(chartBlock(doc, ctx, { id: "drop", table: dtable, legend: [{ cls: "bar-org", text: t("x.p.leg.org") }, { cls: "bar-mkt", text: t("x.p.leg.all") }],
        chart: { aria: t("x.p.aria_drop"), max: smax, mode: "overlay", fmt: function (v) { return formatPct(100 * v, lang); }, classes: ["bar-org", "bar-mkt"], xTitle: t("x.p.c.bin"),
                 categories: bins.map(function (b, i) { return { label: binLabel(b, t, lang, true), values: [sh(counts[i], wv.length), sh(b.n_lots, marketTotal)],
                   tip: t("x.p.tip_drop", { bin: binLabel(b, t, lang, false), a: formatInt(counts[i], lang), sa: formatPct(100 * sh(counts[i], wv.length), lang), b: formatInt(b.n_lots, lang), sb: formatPct(100 * sh(b.n_lots, marketTotal), lang) }) }; }) } }));
    }
    b3.appendChild(el(doc, "p", "note", t("x.p.drop_cap", { a: formatInt(wv.length, lang), b: formatInt(marketTotal, lang) })));
    b3.appendChild(el(doc, "p", "note", t("x.p.drop_cmp")));
    box.appendChild(b3);

    // ---- 4. categories of won lots
    var b4 = section(doc, t("x.p.cpv_h"), t("x.p.cpv_note")), by = {};
    won.forEach(function (l) { var d = l.cpv_division || "--"; by[d] = (by[d] || 0) + 1; });
    var crow = Object.keys(by).map(function (d) { return { d: d, n: by[d] }; });
    b4.appendChild(makeTable(doc, { tableClass: "plain", rows: crow, sort: { key: "n", dir: -1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "organisation-" + key + "-categories.csv", columns: [
      { key: "d", label: t("x.p.c.cpv"), wrap: true, cell: function (r) { return ctx.cpvLabel(r.d); }, sortValue: function (r) { return ctx.cpvLabel(r.d); }, csv: function (r) { return r.d; } },
      { key: "n", label: t("x.p.c.won"), numeric: true, cell: function (r) { return formatInt(r.n, lang); }, sortValue: function (r) { return r.n; }, csv: function (r) { return r.n; } },
      { key: "s", label: t("x.p.c.share"), numeric: true, cell: function (r) { return won.length ? formatPct(100 * r.n / won.length, lang) : "—"; }, sortValue: function (r) { return r.n; }, csv: function (r) { return won.length ? Math.round(10000 * r.n / won.length) / 100 : ""; } }] }).el);
    box.appendChild(b4);

    // ---- 5. who bids with whom (only when the explorer asked for it: data.network)
    if (data.network) { box.appendChild(networkBlock(doc, ctx, key, name, data.network, ctx.netRing1 || 10, ctx.netRing2 || 30)); }
    return box;
  }

  // ---- the buyer profile. data = { buyer, years, suppliers, bases, windows, cpv, peers }; ctx as for the organisation profile plus { windowEdges, peerMin }.
  // Facts and the median of the buyer's peer group side by side; no word and no colour says that one is more or less than the other.
  function winBinLabel(i, edges, t, lang, short) {
    var f = function (v) { return Number(v) % 1 === 0 ? formatInt(v, lang) : formatDecimal(v, lang, 1); }, n = edges.length;
    if (short) { return i === 0 ? "<" + f(edges[0]) : i === n ? f(edges[n - 1]) + "+" : f(edges[i - 1]) + "–" + f(edges[i]); }
    return i === 0 ? t("x.b.win.first", { hi: f(edges[0]) }) : i === n ? t("x.b.win.last", { lo: f(edges[n - 1]) }) : t("x.b.win.mid", { lo: f(edges[i - 1]), hi: f(edges[i]) });
  }
  function renderBuyerProfile(doc, data, ctx) {
    var t = ctx.t, lang = ctx.lang, b = data.buyer, key = b.buyer_key, box = el(doc, "div", "profilebody"), bases = (data.bases && data.bases[0]) || { n_drop: 0, n_window: 0 };
    var lh = function (id, extra) { return listHref(id, Object.assign({ of: key }, extra || {}), lang); };
    var showLots = function (id) { return link(doc, t("x.p.show_lots"), lh(id)); };
    box.appendChild(el(doc, "p", "kicker", t("x.search.buyer")));
    var name = ctx.pickName(b);
    box.appendChild(el(doc, "h2", "", name));
    var others = []; [b.name].forEach(function (n) { if (n && n !== name && others.indexOf(n) < 0) { others.push(n); } });
    if (others.length) { box.appendChild(el(doc, "p", "note", t("x.p.also") + " " + others.join("; "))); }

    var years = (data.years || []).slice().sort(function (a, c) { return (a.year || 9999) - (c.year || 9999); });
    var dated = years.filter(function (r) { return r.year; });
    var dl = el(doc, "dl", "facts");
    var add = function (label, value, linkEl) {
      dl.appendChild(el(doc, "dt", "", label));
      var dd = el(doc, "dd", "", value == null || value === "" ? "—" : value); if (linkEl) { dd.appendChild(el(doc, "span", "", " · ")); dd.appendChild(linkEl); } dl.appendChild(dd);
    };
    add(t("x.b.f.group"), t("x.b.group." + b.peer_group));
    add(t("x.b.f.years"), dated.length ? t("x.p.seen", { first: dated[0].year, last: dated[dated.length - 1].year }) : null);
    add(t("x.p.f.tenders"), formatInt(b.n_tenders, lang));
    add(t("x.b.f.lots"), formatInt(b.n_lots, lang), showLots("buyer_all"));
    add(t("x.b.f.awarded"), formatInt(b.n_lots_valid_awarded, lang), showLots("buyer_awarded"));
    add(t("x.b.f.est"), formatAmount(b.value_estimate, lang));
    box.appendChild(dl);
    box.appendChild(el(doc, "p", "note", t("x.b.group_note")));

    // ---- 1. lots by year
    var b1 = section(doc, t("x.b.years_h"), t("x.b.years_note"));
    var ytable = makeTable(doc, { tableClass: "plain", rows: years, sort: null, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "buyer-" + key + "-years.csv", columns: [
      { key: "year", label: t("x.p.c.year"), cell: function (r) { return r.year ? String(r.year) : t("x.p.year_none"); }, csv: function (r) { return r.year; } },
      { key: "n_tenders", label: t("x.p.c.tenders"), numeric: true, cell: function (r) { return formatInt(r.n_tenders, lang); }, csv: function (r) { return r.n_tenders; } },
      { key: "n_lots", label: t("x.b.c.lots"), numeric: true, cell: function (r) { return r.year ? { type: "link", text: formatInt(r.n_lots, lang), href: lh("buyer_all", { year: r.year }) } : formatInt(r.n_lots, lang); }, csv: function (r) { return r.n_lots; } },
      { key: "n_lots_valid_awarded", label: t("x.b.c.valid"), numeric: true, cell: function (r) { return r.year ? { type: "link", text: formatInt(r.n_lots_valid_awarded, lang), href: lh("buyer_awarded", { year: r.year }) } : formatInt(r.n_lots_valid_awarded, lang); }, csv: function (r) { return r.n_lots_valid_awarded; } },
      { key: "n_lots_one_valid_bid", label: t("x.b.c.one"), numeric: true, cell: function (r) { return r.year ? { type: "link", text: formatInt(r.n_lots_one_valid_bid, lang), href: lh("buyer_one_valid", { year: r.year }) } : formatInt(r.n_lots_one_valid_bid, lang); }, csv: function (r) { return r.n_lots_one_valid_bid; } },
      { key: "value_estimate", label: t("x.b.c.est"), numeric: true, cell: function (r) { return formatAmount(r.value_estimate, lang); }, csv: function (r) { return r.value_estimate; } }] });
    var ymax = years.reduce(function (m, r) { return Math.max(m, r.n_lots || 0); }, 0);
    var yl = function (y) { return y ? String(y) : t("x.p.year_none"); };
    b1.appendChild(chartBlock(doc, ctx, { id: "byears", table: ytable, legend: [{ cls: "bar-bid", text: t("x.b.leg.lots") }, { cls: "bar-won", text: t("x.b.leg.one") }],
      chart: { aria: t("x.b.aria_years"), max: ymax, mode: "group", fmt: function (v) { return formatInt(v, lang); }, classes: ["bar-bid", "bar-won"],
               categories: years.map(function (r) { return { label: yl(r.year), values: [r.n_lots, r.n_lots_one_valid_bid], tip: t("x.b.tip_years", { year: yl(r.year), lots: formatInt(r.n_lots, lang), one: formatInt(r.n_lots_one_valid_bid, lang) }) }; }) } }));
    box.appendChild(b1);

    // ---- 2. organisations that won lots
    var sup = data.suppliers || [], inTable = sup.reduce(function (n, r) { return n + (r.n_lots_won || 0); }, 0);
    var b2 = section(doc, t("x.b.sup_h"), t("x.b.sup_note", { won: formatInt(b.n_lots_won, lang) }));
    var sd = el(doc, "dl", "facts");
    var sadd = function (label, value) { sd.appendChild(el(doc, "dt", "", label)); sd.appendChild(el(doc, "dd", "", value == null ? "—" : value)); };
    sadd(t("x.b.f.suppliers"), formatInt(b.n_suppliers_won, lang));
    sadd(t("x.b.f.top1"), b.top1_share_won == null ? null : formatPct(100 * b.top1_share_won, lang));
    sadd(t("x.b.f.hhi"), b.hhi_won == null ? null : formatDecimal(b.hhi_won, lang, 3));
    sadd(t("x.b.f.masked"), formatInt(Math.max((b.n_lots_won || 0) - inTable, 0), lang));
    b2.appendChild(sd);
    b2.appendChild(makeTable(doc, { tableClass: "plain", rows: sup.slice(), sort: { key: "n_lots_won", dir: -1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "buyer-" + key + "-suppliers.csv", columns: [
      { key: "org", label: t("x.b.c.supplier"), wrap: true, cell: function (r) { return entityRef("org", r.org_key, ctx.pickName(r), ctx.masks, lang); }, sortValue: function (r) { return ctx.pickName(r); }, csv: function (r) { return ctx.pickName(r); } },
      { key: "n_lots_won", label: t("x.p.c.won"), numeric: true, cell: function (r) { return { type: "link", text: formatInt(r.n_lots_won, lang), href: lh("buyer_won", { with: r.org_key }) }; }, sortValue: function (r) { return r.n_lots_won; }, csv: function (r) { return r.n_lots_won; } },
      { key: "share", label: t("x.p.c.share"), numeric: true, cell: function (r) { return b.n_lots_won ? formatPct(100 * r.n_lots_won / b.n_lots_won, lang) : "—"; }, sortValue: function (r) { return r.n_lots_won; }, csv: function (r) { return b.n_lots_won ? Math.round(10000 * r.n_lots_won / b.n_lots_won) / 100 : ""; } },
      { key: "value_won", label: t("x.p.c.value"), numeric: true, cell: function (r) { return formatAmount(r.value_won, lang); }, sortValue: function (r) { return r.value_won; }, csv: function (r) { return r.value_won; } },
      { key: "first", label: t("x.p.c.first"), cell: function (r) { return r.first ? String(r.first).slice(0, 10) : null; }, sortValue: function (r) { return r.first ? String(r.first) : null; }, csv: function (r) { return r.first ? String(r.first).slice(0, 10) : ""; } },
      { key: "last", label: t("x.p.c.last"), cell: function (r) { return r.last ? String(r.last).slice(0, 10) : null; }, sortValue: function (r) { return r.last ? String(r.last) : null; }, csv: function (r) { return r.last ? String(r.last).slice(0, 10) : ""; } }] }).el);
    box.appendChild(b2);

    // ---- 3. competition, next to the median of buyers of the same type
    var peers = {}; (data.peers || []).forEach(function (p) { peers[p.metric] = p; });
    var va = b.n_lots_valid_awarded, pct = function (v) { return v == null ? "—" : formatPct(100 * v, lang); };
    var days = function (v) { return v == null ? "—" : t("x.b.days", { n: formatDecimal(v, lang, 1) }); };
    var dpct = function (v) { return v == null ? "—" : formatPct(v, lang); };
    var rows = [
      { m: "share_one_valid_bid", own: va ? b.n_lots_one_valid_bid / va : null, base: va, fmt: pct, id: "buyer_one_valid", n: b.n_lots_one_valid_bid },
      { m: "share_all_but_one_rejected", own: va ? b.n_lots_all_but_one_rejected / va : null, base: va, fmt: pct, id: "buyer_all_but_one_rejected", n: b.n_lots_all_but_one_rejected },
      { m: "median_drop_pct", own: b.median_drop_pct, base: bases.n_drop, fmt: dpct },
      { m: "median_window_days", own: b.median_window_days, base: bases.n_window, fmt: days }];
    var b3 = section(doc, t("x.b.comp_h"), t("x.b.comp_note"));
    b3.appendChild(makeTable(doc, { tableClass: "plain", rows: rows, sort: null, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "buyer-" + key + "-competition.csv", columns: [
      { key: "m", label: t("x.b.c.indicator"), wrap: true, cell: function (r) { return t("x.b.comp." + r.m); }, csv: function (r) { return r.m; } },
      { key: "own", label: t("x.b.c.this"), numeric: true, cell: function (r) { return r.id && r.n ? { type: "link", text: r.fmt(r.own), href: lh(r.id) } : r.fmt(r.own); }, csv: function (r) { return r.own; } },
      { key: "base", label: t("x.b.c.base"), numeric: true, cell: function (r) { return formatInt(r.base, lang); }, csv: function (r) { return r.base; } },
      { key: "med", label: t("x.b.c.peer_med"), numeric: true, cell: function (r) { var p = peers[r.m]; return p ? r.fmt(p.median) : "—"; }, csv: function (r) { var p = peers[r.m]; return p ? p.median : ""; } },
      { key: "rng", label: t("x.b.c.peer_range"), numeric: true, cell: function (r) { var p = peers[r.m]; return p ? r.fmt(p.p25) + " – " + r.fmt(p.p75) : "—"; }, csv: function (r) { var p = peers[r.m]; return p ? p.p25 + " – " + p.p75 : ""; } },
      { key: "pb", label: t("x.b.c.peer_base"), numeric: true, wrap: true, cell: function (r) { var p = peers[r.m]; return p ? t("x.b.peer_base", { b: formatInt(p.n_buyers, lang), l: formatInt(p.n_lots, lang) }) : "—"; }, csv: function (r) { var p = peers[r.m]; return p ? p.n_buyers : ""; } }] }).el);
    b3.appendChild(el(doc, "p", "note", (data.peers || []).length ? t("x.b.comp_cap", { min: ctx.peerMin }) : t("x.b.comp_none")));
    b3.appendChild(el(doc, "p", "note", t("x.b.comp_cmp")));
    box.appendChild(b3);

    // ---- 4. time to submit bids
    var edges = ctx.windowEdges, wn = {}; (data.windows || []).forEach(function (w) { wn[w.bin_no] = w.n_lots; });
    var wbins = []; for (var i = 0; i <= edges.length; i++) { wbins.push({ i: i, n: wn[i] || 0 }); }
    var wtot = wbins.reduce(function (s2, w) { return s2 + w.n; }, 0);
    var b4 = section(doc, t("x.b.win_h"), t("x.b.win_note", { n: formatInt(wtot, lang) }));
    var wtable = makeTable(doc, { tableClass: "plain", rows: wbins, sort: null, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "buyer-" + key + "-bid-window.csv", columns: [
      { key: "bin", label: t("x.b.c.window"), cell: function (r) { return winBinLabel(r.i, edges, t, lang, false); }, csv: function (r) { return winBinLabel(r.i, edges, t, "en", true); } },
      { key: "n", label: t("x.b.c.lots"), numeric: true, cell: function (r) { return formatInt(r.n, lang); }, csv: function (r) { return r.n; } },
      { key: "s", label: t("x.p.c.share"), numeric: true, cell: function (r) { return wtot ? formatPct(100 * r.n / wtot, lang) : "—"; }, csv: function (r) { return wtot ? Math.round(10000 * r.n / wtot) / 100 : ""; } }] });
    if (wtot < MIN_CHART_LOTS) {
      b4.appendChild(el(doc, "p", "note", t("x.p.few", { n: formatInt(wtot, lang), min: MIN_CHART_LOTS })));
      b4.appendChild(wtable.el);
    } else {
      var wmax = Math.max.apply(null, wbins.map(function (w) { return w.n; }));
      b4.appendChild(chartBlock(doc, ctx, { id: "bwin", table: wtable, legend: [{ cls: "bar-org", text: t("x.b.leg.win") }],
        chart: { aria: t("x.b.aria_win"), max: wmax, mode: "overlay", fmt: function (v) { return formatInt(v, lang); }, classes: ["bar-org"], xTitle: t("x.b.c.window"),
                 categories: wbins.map(function (w) { return { label: winBinLabel(w.i, edges, t, lang, true), values: [w.n], tip: t("x.b.tip_win", { bin: winBinLabel(w.i, edges, t, lang, false), n: formatInt(w.n, lang) }) }; }) } }));
    }
    b4.appendChild(el(doc, "p", "note", t("x.b.win_era")));
    box.appendChild(b4);

    // ---- 5. categories of awarded lots
    var cpv = data.cpv || [], ctot = cpv.reduce(function (n, r) { return n + r.n_lots; }, 0);
    var b5 = section(doc, t("x.b.cpv_h"), t("x.p.cpv_note"));
    b5.appendChild(makeTable(doc, { tableClass: "plain", rows: cpv.slice(), sort: { key: "n", dir: -1 }, toCsv: ctx.toCsv, onCsv: ctx.onCsv, csvLabel: t("x.d.csv_generic"), csvFile: "buyer-" + key + "-categories.csv", columns: [
      { key: "d", label: t("x.p.c.cpv"), wrap: true, cell: function (r) { return ctx.cpvLabel(r.cpv_division); }, sortValue: function (r) { return ctx.cpvLabel(r.cpv_division); }, csv: function (r) { return r.cpv_division; } },
      { key: "n", label: t("x.b.c.lots"), numeric: true, cell: function (r) { return formatInt(r.n_lots, lang); }, sortValue: function (r) { return r.n_lots; }, csv: function (r) { return r.n_lots; } },
      { key: "s", label: t("x.p.c.share"), numeric: true, cell: function (r) { return ctot ? formatPct(100 * r.n_lots / ctot, lang) : "—"; }, sortValue: function (r) { return r.n_lots; }, csv: function (r) { return ctot ? Math.round(10000 * r.n_lots / ctot) / 100 : ""; } }] }).el);
    box.appendChild(b5);
    return box;
  }

  // ---- the lot list: data = { route, total, rows (page rows merged with the lot/tender details), of: {name}|null, with: {...}|null }; ctx = { t, lang, masks, pickName, typeLabel }.
  // The header says in words which lots are in the list and removes nothing silently: every filter is a chip with a link that drops it.
  function listRouteWithout(route, drop) {
    var r = {}; Object.keys(route).forEach(function (k) { if (drop.indexOf(k) < 0) { r[k] = route[k]; } });
    return r;
  }
  function renderLotList(doc, data, ctx) {
    var t = ctx.t, lang = ctx.lang, r = data.route, box = el(doc, "div", "lotlist");
    box.appendChild(el(doc, "h2", "", t("x.l.id." + r.id)));
    var chips = el(doc, "ul", "chips");
    var chip = function (text, dropKeys) {
      var li = el(doc, "li", "chip", text);
      if (dropKeys) { var a = el(doc, "a", "chipx", "×"); a.setAttribute("href", hrefFor(listRouteWithout(r, dropKeys), lang)); a.setAttribute("aria-label", t("x.l.remove", { chip: text })); li.appendChild(el(doc, "span", "", " ")); li.appendChild(a); }
      chips.appendChild(li);
    };
    var fam = r.id.split("_")[0];
    if (data.of) {
      var ofName = ctx.pickName(data.of);
      var ol = el(doc, "li", "chip"); ol.appendChild(el(doc, "span", "", t(fam === "org" ? "x.l.chip.org" : "x.l.chip.buyer") + " "));
      ol.appendChild(link(doc, ofName, hrefFor({ kind: fam === "org" ? "org" : "buyer", key: r.of }, lang))); chips.appendChild(ol);
    }
    if (data.with) { chip(t(fam === "org" ? "x.l.chip.buyer" : "x.l.chip.org") + " " + ctx.pickName(data.with), ["with"]); }
    var years = r.years || (r.year != null ? [r.year] : []), types = r.types || (r.type ? [r.type] : []);
    if (years.length) { chip(t("x.l.chip.year") + " " + years.join(", "), ["year", "years"]); }
    if (types.length) { chip(t("x.l.chip.type") + " " + types.map(ctx.typeLabel).join(", "), ["type", "types"]); }
    if (r.n != null) { chip(t("x.l.chip.n") + " " + (r.n === 5 ? t("x.l.n5") : String(r.n)), ["n"]); }
    box.appendChild(chips);
    if (fam === "lots") { box.appendChild(el(doc, "p", "note", t(r.id === "lots_with_bids" || r.id.indexOf("lots_implausible") === 0 ? "x.l.basis.bids" : "x.l.basis.valid"))); }
    box.appendChild(el(doc, "p", "note", t("x.l.same_number")));
    box.appendChild(el(doc, "p", "count", t("x.l.count", { n: formatInt(data.total, lang) })));
    var det = {}; (data.details || []).forEach(function (d) { det[d.year + "/" + d.tid + "/" + d.lot_no] = d; });
    var rows = (data.rows || []).map(function (x) { return Object.assign({}, x, det[x.year + "/" + x.tid + "/" + x.lot_no] || {}); });
    if (!rows.length) { box.appendChild(el(doc, "p", "note", t("x.l.empty"))); return box; }
    box.appendChild(makeTable(doc, { tableClass: "plain", rows: rows, sort: null, noSort: true, columns: [
      { key: "code", label: t("x.th.code"), cell: function (x) { return { type: "link", text: x.code || String(x.tid), href: hrefFor({ kind: "tender", tid: x.tid, lot: x.lot_no }, lang) }; } },
      { key: "lot_no", label: t("x.l.c.lot"), numeric: true, cell: function (x) { return formatInt(x.lot_no, lang); } },
      { key: "title", label: t("x.th.title"), wrap: true, cell: function (x) { return x.title || "—"; } },
      { key: "buyer", label: t("x.th.buyer"), wrap: true, cell: function (x) { return x.buyer || "—"; } },
      { key: "type", label: t("x.th.type"), cell: function (x) { return x.type ? ctx.typeLabel(x.type) : "—"; } },
      { key: "year", label: t("x.p.c.year"), cell: function (x) { return x.year ? String(x.year) : t("x.p.year_none"); } },
      { key: "estimate", label: t("x.l.c.estimate"), numeric: true, cell: function (x) { return x.estimate == null ? "—" : formatAmount(x.estimate, lang) + (x.currency ? " " + x.currency : ""); } },
      { key: "n_valid_bids", label: t("x.l.c.valid"), numeric: true, cell: function (x) { return x.n_valid_bids == null ? "—" : formatInt(x.n_valid_bids, lang); } },
      { key: "below", label: t("x.p.c.bin"), numeric: true, cell: function (x) { return x.below_estimate_pct == null ? "—" : formatPct(x.below_estimate_pct, lang); } }] }).el);
    return box;
  }

  return { LANGS: LANGS, MIN_CHARS: MIN_CHARS, MAX_SUGGESTIONS: MAX_SUGGESTIONS, MAX_TENDERS: MAX_TENDERS,
           parseRoute: parseRoute, buildRoute: buildRoute, hrefFor: hrefFor, sourceUrl: sourceUrl,
           norm: norm, key: key, tokens: tokens, score: score, candidates: candidates, rank: rank, tenderLookup: tenderLookup,
           formatInt: formatInt, formatMoney: formatMoney, formatPct: formatPct, entityRef: entityRef, renderRef: renderRef, sortRows: sortRows, makeTable: makeTable,
           DEFINITIONS: DEFINITIONS, definitionHref: definitionHref, formatDecimal: formatDecimal, formatAmount: formatAmount, formatDateTime: formatDateTime, renderCard: renderCard,
           MIN_CHART_LOTS: MIN_CHART_LOTS, LIST_IDS: LIST_IDS, listHref: listHref, barChart: barChart, binOf: binOf, renderOrgProfile: renderOrgProfile, networkLayout: networkLayout, renderBuyerProfile: renderBuyerProfile, renderLotList: renderLotList };
});
