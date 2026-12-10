// Explorer: DuckDB-WASM reads three Parquet files (data/explore/{tenders,lots,bids}.parquet) with HTTP Range requests, so only the row groups
// a query needs are downloaded. SQL text is built in explore-sql.js. Everything from the data files is untrusted text: it only goes into the
// page with textContent.
(function () {
  "use strict";
  var A = window.TL, state = A.state, t = A.t, Q = window.TLExploreSql, I = window.TLInvestigate;
  Q.setLangSource(function () { return state.lang; });
  var namesIn = {};
  // DuckDB-WASM 1.28.0 (pinned: Parquet is built in). Every file is our own copy in vendor/ (docs/vendor.md, scripts/fetch_vendor.sh);
  // the wasm and the worker are checked against these SHA-384 hashes before they run. No other domain is contacted.
  var ENGINE = {
    module: "./vendor/duckdb-wasm-1.28.0.mjs",
    wasm: "vendor/duckdb-eh.wasm", wasm_integrity: "sha384-X+z3uPDAPgNRg46jE81hoYcFpqIldlaUZDbfXldV3vYqL/cNDokT3bLYHRyJKnb+",
    worker: "vendor/duckdb-browser-eh.worker.js", worker_integrity: "sha384-C3TwR86mkPkyV/7hsKtVRUaTIevJNToxQz9GI4YomfKCD3SjBdQLRJUH4uyka/1V"
  };
  var FILES = ["tenders", "lots", "bids"];
  var MASKED = "Private person or sole trader (name not published)", MASKED_UNNAMED = MASKED;   // tenderlens.privacy.MASK_TEXT
  var DEFAULTS = { year: "", type: "", group: "awarded", buyer: "", text: "", cpv: "", flags: [], sort: "published", dir: -1, page: 0 };
  var route = { kind: "home" }, cardLot = null, dbHandle = null, duckMod = null, entities = null, sugg = [], active = -1, sseq = 0, stimer = null, pseq = 0;
  var view = copy(DEFAULTS), conn = null, total = 0, cardTid = null, started = false, seq = 0, timer = null, options = null;
  var $ = function (id) { return document.getElementById(id); };
  window.__explore = { loadMs: null, bytes: null };

  function copy(o) { return JSON.parse(JSON.stringify(o)); }
  function num(v, digits) { return Number(v).toLocaleString(A.LOCALE[state.lang], { maximumFractionDigits: digits }); }
  function h(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function clear(n) { while (n.firstChild) { n.removeChild(n.firstChild); } }
  function plain(v) { return typeof v === "bigint" ? Number(v) : v; }
  function typeLabel(v) { return v == null ? "" : (state.strings["x.type." + v] || v); }
  function statusLabel(v) { return v == null ? "" : (state.strings["x.status." + v] || v); }
  function groupLabel(v) { return state.strings["x.group." + v] || v; }
  function cpvLabel(c) { return c === "--" ? t("f.cpv_none") : c + (state.strings["cpv." + c] ? " · " + t("cpv." + c) : ""); }

  // ---------- engine
  function fetchBlob(url, integrity, type, onProgress) {
    return fetch(url, { integrity: integrity, mode: "cors" }).then(function (r) {
      if (!r.ok) { throw new Error(url + " (" + r.status + ")"); }
      var size = Number(r.headers.get("content-length")) || 0, reader = r.body.getReader(), parts = [], got = 0;
      return (function pump() {
        return reader.read().then(function (x) {
          if (x.done) { return new Blob(parts, { type: type }); }
          parts.push(x.value); got += x.value.length; onProgress(got, size); return pump();
        });
      })();
    });
  }
  function progress(text, value) {
    $("loader").hidden = false; $("loader-text").textContent = text;
    var bar = $("loader-bar"); if (value == null) { bar.removeAttribute("value"); } else { bar.value = value; }
  }
  function absolute(path) { return new URL(path, window.location.href).href; }
  function startEngine() {
    var t0 = performance.now();
    var upd = function (n, size) { progress(t("x.engine.loading", { mb: num(n / 1048576, 1) }), size && n <= size ? Math.round(100 * n / size) : null); };
    progress(t("x.engine.loading", { mb: "0" }), null);
    var sources = [import(/* webpackIgnore: true */ ENGINE.module), fetchBlob(ENGINE.worker, ENGINE.worker_integrity, "text/javascript", function () {}),
                   fetchBlob(ENGINE.wasm, ENGINE.wasm_integrity, "application/wasm", upd)];
    return Promise.all(sources).then(function (r) {
      var duckdb = r[0];
      progress(t("x.engine.starting"), null);
      var worker = new Worker(URL.createObjectURL(r[1])), db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), worker);
      dbHandle = db; duckMod = duckdb;
      return db.instantiate(URL.createObjectURL(r[2])).then(function () {
        // 4th argument true = allowFullHttpReads: DuckDB-WASM 1.28 opens an HTTP file with HEAD + "Range: bytes=0-" and wants a 206 back;
        // GitHub Pages answers that HEAD with 200, and only with this flag does DuckDB go on to GET "bytes=0-0" (206) and read by ranges
        // instead of downloading the whole file. Checked by tests/test_range_server.py.
        return Promise.all(FILES.map(function (f) { return db.registerFileURL(f + ".parquet", absolute("data/explore/" + f + ".parquet"), duckdb.DuckDBDataProtocol.HTTP, true); }));
      }).then(function () { return db.connect(); }).then(function (c) {
        conn = c;
        return FILES.reduce(function (p, f) { return p.then(function () { return conn.query("CREATE VIEW " + f + " AS SELECT * FROM read_parquet('" + f + ".parquet')"); }); }, Promise.resolve());
      }).then(function () {
        // the HTTP metadata (file size, time) and the Parquet footers are read once per file for the whole session, not once per query; a setting this DuckDB build
        // does not know is skipped
        return ["SET enable_http_metadata_cache = true", "SET enable_object_cache = true"].reduce(function (p, q) { return p.then(function () { return conn.query(q).catch(function () { return null; }); }); }, Promise.resolve());
      });
    }).then(function () { window.__explore.loadMs = Math.round(performance.now() - t0); });
  }
  // rows as plain objects (BigInt turned into numbers); the Arrow table gives the column names too
  function run(q) {
    var take = function (res) { return { columns: res.schema.fields.map(function (f) { return f.name; }), rows: res.toArray().map(function (r) { var o = r.toJSON(), k; for (k in o) { o[k] = plain(o[k]); } return o; }) }; };
    if (!q.params || !q.params.length) { return conn.query(q.sql).then(take); }
    return conn.prepare(q.sql).then(function (st) {
      return st.query.apply(st, q.params).then(function (res) { st.close(); return take(res); }, function (e) { st.close(); throw e; });
    });
  }

  // ---------- state in the URL
  function readUrl() {
    var r;
    try { r = Q.viewFromSearch(window.location.search, DEFAULTS); } catch (e) { return; }   // parameters are validated in explore-sql.js (whitelists, patterns, limits)
    view = r.view; route = I.parseRoute(window.location.search);
    cardTid = route.kind === "tender" ? route.tid : null; cardLot = route.kind === "tender" ? route.lot : null;
  }
  function writeUrl() {
    try {
      var u = new URL(window.location.href), sp = u.searchParams;
      ["y", "ty", "g", "b", "q", "cpv", "f", "s", "d", "p", "tid", "lot"].forEach(function (k) { sp.delete(k); });
      if (view.year) { sp.set("y", view.year); }
      if (view.type) { sp.set("ty", view.type); }
      if (view.group !== DEFAULTS.group) { sp.set("g", view.group || "all"); }
      if (view.buyer) { sp.set("b", view.buyer); }
      if (view.text) { sp.set("q", view.text); }
      if (view.cpv) { sp.set("cpv", view.cpv); }
      if (view.flags.length) { sp.set("f", view.flags.join(",")); }
      if (view.sort !== DEFAULTS.sort) { sp.set("s", view.sort); }
      if (view.dir > 0) { sp.set("d", "a"); }
      if (view.page > 0) { sp.set("p", String(view.page + 1)); }
      if (cardTid != null) { sp.set("tid", String(cardTid)); if (cardLot != null) { sp.set("lot", String(cardLot)); } }
      window.history.replaceState(null, "", u.toString());
    } catch (e) { /* no history API: the state just does not persist */ }
  }

  // ---------- controls
  function fillSelect(sel, values, label, current, first) {
    clear(sel);
    var o0 = h("option", null, first || t("x.all")); o0.value = ""; sel.appendChild(o0);
    values.forEach(function (v) { var o = h("option", null, label(v)); o.value = String(v); sel.appendChild(o); });
    sel.value = current;
  }
  function controls() {
    if (!options) { return; }
    fillSelect($("f-year"), options.years, String, view.year);
    fillSelect($("f-type"), options.types, typeLabel, view.type);
    fillSelect($("f-group"), Q.GROUPS, groupLabel, view.group, t("x.group.all"));
    fillSelect($("f-cpv"), options.cpvs, cpvLabel, view.cpv);
    $("f-buyer").value = view.buyer; $("f-text").value = view.text;
    var s = $("f-sort"); clear(s);
    Q.COLUMNS.forEach(function (c) { var o = h("option", null, t("x.th." + c)); o.value = c; s.appendChild(o); });
    s.value = Q.COLUMNS.indexOf(view.sort) >= 0 ? view.sort : "published";
    $("f-dir").textContent = view.dir < 0 ? "↓" : "↑";
    A.each("#ex thead th", function (th) {
      if (th.getAttribute("data-col") === view.sort) { th.setAttribute("aria-sort", view.dir < 0 ? "descending" : "ascending"); } else { th.removeAttribute("aria-sort"); }
    });
    var box = $("f-flags");
    A.each("#f-flags label", function (n) { box.removeChild(n); });
    Q.FLAGS.forEach(function (f) {
      var l = h("label"), i = h("input"); i.type = "checkbox"; i.value = f; i.checked = view.flags.indexOf(f) >= 0;
      i.addEventListener("change", function () {
        view.flags = Q.FLAGS.filter(function (x) { return x === f ? i.checked : view.flags.indexOf(x) >= 0; }); view.page = 0; refresh();
      });
      l.appendChild(i); l.appendChild(document.createTextNode(" " + t("x.flag." + f))); box.appendChild(l);
    });
    var w = $("cpv-warn"); w.hidden = true; w.textContent = "";
    $("reset").disabled = JSON.stringify(view) === JSON.stringify(copy(DEFAULTS));
  }

  // ---------- table
  function cell(row, col, text, cls) { var td = h("td", cls, text); td.setAttribute("data-label", t("x.th." + col)); row.appendChild(td); return td; }
  function estimate(r) {
    if (r.sum_estimate != null) { return num(r.sum_estimate, 2) + (r.currency ? " " + r.currency : ""); }
    return r.currency === "mixed" ? t("x.mixed") : "—";
  }
  function draw(rows) {
    var body = document.querySelector("#ex tbody"), pages = Math.max(1, Math.ceil(total / Q.PAGE));
    clear(body);
    rows.forEach(function (r) {
      var tr = h("tr", "row" + (r.tid === cardTid ? " open" : "")); tr.setAttribute("data-tid", r.tid);
      var td = cell(tr, "code", null), b = h("button", "toggle", r.code || "—");
      b.type = "button"; b.setAttribute("title", t("x.open")); td.appendChild(b);
      cell(tr, "title", r.title || "—"); cell(tr, "buyer", r.buyer || "—"); cell(tr, "type", typeLabel(r.type) || "—");
      cell(tr, "status", statusLabel(r.status) || "—"); cell(tr, "published", r.published || "—");
      cell(tr, "n_lots", num(r.n_lots, 0), "nr"); cell(tr, "sum_estimate", estimate(r), "nr"); cell(tr, "n_lots_one_valid_bid", num(r.n_lots_one_valid_bid, 0), "nr");
      body.appendChild(tr);
    });
    if (!rows.length) { var tr = h("tr"), td = h("td", "empty", t("x.empty")); td.colSpan = 9; tr.appendChild(td); body.appendChild(tr); }
    $("count").textContent = t("x.count", { n: total });
    $("pageinfo").textContent = t("x.page", { p: view.page + 1, total: pages });
    $("prev").disabled = view.page === 0; $("next").disabled = view.page >= pages - 1;
  }
  function refresh() {
    var my = ++seq;
    writeUrl(); controls();
    $("count").textContent = t("x.working");
    return run(Q.count(view)).then(function (c) {
      if (my !== seq) { return; }
      total = c.rows[0].n;
      var pages = Math.max(1, Math.ceil(total / Q.PAGE));
      if (view.page >= pages) { view.page = pages - 1; writeUrl(); }
      return run(Q.page(view)).then(function (p) { if (my === seq) { draw(p.rows); } });
    }).catch(function (e) { $("count").textContent = t("x.query_error", { error: e.message }); });
  }

  // ---------- card of one tender (its row, then the lots and bids of its year)
  function drawCard(tn, lots, bids) {
    var box = $("card"); clear(box); box.hidden = false;
    box.appendChild(I.renderCard(document, { tender: tn, lots: lots, bids: bids }, {
      t: t, lang: state.lang, masks: [MASKED, MASKED_UNNAMED], flags: Q.FLAGS, typeLabel: typeLabel, statusLabel: statusLabel, groupLabel: groupLabel,
      cardLot: cardLot, toCsv: Q.toCsv, onCsv: saveText, onClose: closeCard }));
  }
  function openCard(tid, scroll) {
    cardTid = tid;
    var box = $("card"); clear(box); box.hidden = false; box.appendChild(h("p", "note", t("x.loading")));
    return run(Q.cardTender(tid)).then(function (r) {
      if (cardTid !== tid) { return; }
      if (!r.rows.length) { box.textContent = t("x.card.none", { tid: tid }); return; }
      var tn = r.rows[0];
      return Promise.all([run(Q.cardLots(tn.year, tid)), run(Q.cardBids(tn.year, tid))]).then(function (x) {
        if (cardTid === tid) { drawCard(tn, x[0].rows, x[1].rows); var hl = box.querySelector(".lot.hl"); if (hl) { hl.scrollIntoView(); } else if (scroll) { box.scrollIntoView(); } }
      });
    }).catch(function (e) { box.textContent = t("x.card.error", { error: e.message }); });
  }
  function closeCard() { return navigate({ kind: "home" }); }

  // ---------- CSV of the filtered tenders (all matching rows up to the limit, not only the page)
  function saveText(text, file) {   // a text file to the person's disk (nothing is sent anywhere)
    var blob = new Blob([text], { type: "text/csv;charset=utf-8" }), a = h("a"); a.href = URL.createObjectURL(blob); a.download = file;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }
  function download() {
    var note = $("csv-note"); note.textContent = t("x.working");
    run(Q.csv(view)).then(function (r) {
      saveText("\ufeff" + Q.toCsv(r.columns, r.rows), "tenderlens-tenders.csv");
      note.textContent = t("x.csv.done", { n: r.rows.length }) + (r.rows.length >= Q.CSV_ROW_LIMIT ? " " + t("x.csv.cut", { max: Q.CSV_ROW_LIMIT }) : "");
    }).catch(function (e) { note.textContent = t("x.query_error", { error: e.message }); });
  }

  // ---------- free SQL (collapsed; SELECT only)
  function runSql() {
    var err = $("sql-error"), out = $("sql-out"), note = $("sql-note"), v = Q.validateSelect($("sql").value);
    clear(out); note.textContent = ""; err.hidden = true;
    if (!v.ok) { err.hidden = false; err.textContent = t(v.error, { word: v.detail }); return; }
    note.textContent = t("x.working");
    var t0 = performance.now();
    run({ sql: v.sql, params: [] }).then(function (r) {
      var cut = r.rows.length > Q.SQL_ROW_LIMIT, rows = cut ? r.rows.slice(0, Q.SQL_ROW_LIMIT) : r.rows;
      var tb = h("table", "bids"), head = h("tr");
      r.columns.forEach(function (c) { head.appendChild(h("th", "", c)); }); var th = h("thead"); th.appendChild(head); tb.appendChild(th);
      var body = h("tbody");
      rows.forEach(function (row) {
        var tr = h("tr");
        r.columns.forEach(function (c) { var x = row[c]; tr.appendChild(h("td", typeof x === "number" ? "nr" : "", x == null ? "" : (x instanceof Date ? x.toISOString().slice(0, 10) : String(x)))); });
        body.appendChild(tr);
      });
      tb.appendChild(body); out.appendChild(tb);
      note.textContent = t("x.sql.done", { n: rows.length, ms: Math.round(performance.now() - t0) }) + (cut ? " " + t("x.sql.cut", { max: Q.SQL_ROW_LIMIT }) : "");
    }).catch(function (e) { note.textContent = ""; err.hidden = false; err.textContent = t("x.sql.err_run", { error: e.message }); });
  }

  // ---------- examples for the SQL box
  function drawExamples() {
    var box = $("sql-examples"); clear(box);
    Q.EXAMPLES.forEach(function (ex) {
      var b = h("button", "ex", t("x.ex." + ex.id)); b.type = "button";
      b.addEventListener("click", function () { $("sql").value = ex.sql; $("sqlbox").open = true; $("sql").focus(); $("sql-error").hidden = true; });
      box.appendChild(b); box.appendChild(document.createTextNode(" "));
    });
  }

  // ---------- schema: descriptions and examples from data/schema.json (page language, English as the fallback), types from the Parquet files (DESCRIBE)
  var schema = null, types = {};
  function loadSchema() {
    if (schema) { return Promise.resolve(); }
    return A.loadJSON("data/schema.json").then(function (s) {
      schema = s;
      return Promise.all(FILES.map(function (f) {
        return run({ sql: "DESCRIBE " + f }).then(function (r) { types[f] = {}; r.rows.forEach(function (x) { types[f][x.column_name] = x.column_type; }); });
      }));
    });
  }
  function say(o) { return (o && (o[state.lang] || o.en)) || ""; }
  function drawSchema() {
    var box = $("schema-out"), err = $("schema-error"); clear(box); err.hidden = true;
    if (!schema) { return; }
    FILES.forEach(function (f) {
      var tb = schema.tables[f]; if (!tb) { return; }
      box.appendChild(h("h3", "", f)); box.appendChild(h("p", "note", say(tb.description)));
      var table = h("table", "bids schema"), head = h("tr"), th = h("thead"), body = h("tbody");
      ["field", "type", "desc", "example"].forEach(function (c) { head.appendChild(h("th", "", t("x.schema." + c))); });
      th.appendChild(head); table.appendChild(th);
      Object.keys(types[f] || {}).forEach(function (name) {
        var d = tb.fields[name] || {}, tr = h("tr");
        [["field", name, "code"], ["type", types[f][name], "code"], ["desc", say(d.description) || "—", ""], ["example", d.example == null ? "—" : String(d.example), "code"]].forEach(function (c) {
          var td = h("td", c[2], c[1]); td.setAttribute("data-label", t("x.schema." + c[0])); tr.appendChild(td);
        });
        body.appendChild(tr);
      });
      table.appendChild(body); var wrap = h("div", "tablewrap-in"); wrap.appendChild(table); box.appendChild(wrap);
    });
    [["relations", schema.relations], ["masks", schema.masks]].forEach(function (g) {
      box.appendChild(h("h3", "", t("x.schema." + g[0])));
      var ul = h("ul"); (g[1][state.lang] || g[1].en || []).forEach(function (x) { ul.appendChild(h("li", "", x)); }); box.appendChild(ul);
    });
  }
  function showSchema() {
    if ($("schemabox").open) {
      loadSchema().then(drawSchema).catch(function (e) { var err = $("schema-error"); err.hidden = false; err.textContent = t("x.schema.error", { error: e.message }); });
    }
  }


  // ---------- routes: ?org= / ?buyer= (profile), ?tid=&lot= (tender card), ?list= (lot list), the filters; one history entry per move
  function navigate(next, opts) {
    var keepFilters = next.kind === "home" || next.kind === "tender", base = keepFilters ? window.location.search : "?lang=" + state.lang;
    var search = I.buildRoute(next, base);
    try { window.history[opts && opts.replace ? "replaceState" : "pushState"](null, "", window.location.pathname + search); } catch (e) { /* no history API */ }
    var before = JSON.stringify(view), wasList = !$("listview").hidden;
    readUrl(); if (options) { Q.cleanView(view, options); }
    return applyRoute(JSON.stringify(view) !== before || !wasList);
  }
  function applyRoute(refreshList) {
    var showList = route.kind !== "org" && route.kind !== "buyer" && route.kind !== "list", prof = $("profile"), note = $("route-note"), tasks = [];
    $("listview").hidden = !showList; $("lotlist").hidden = route.kind !== "list";
    prof.hidden = true; clear(prof); note.hidden = true; note.textContent = "";
    A.each("#ex tr.row", function (n) { n.classList.toggle("open", route.kind === "tender" && Number(n.getAttribute("data-tid")) === route.tid); });
    if (showList && refreshList) { tasks.push(refresh()); }
    if (route.kind === "tender") { tasks.push(openCard(route.tid, true)); }
    else { cardTid = null; cardLot = null; $("card").hidden = true; clear($("card")); }
    if (route.kind === "org" || route.kind === "buyer") { tasks.push(showProfile(route)); }
    if (route.kind === "list") { tasks.push(showLotList()); }
    return Promise.all(tasks);
  }
  function pickName(r) { return r.name || ""; }
  // a header with the name proves the link, the key and the file work
  function showProfile(r) {
    var box = $("profile"), my = ++pseq;
    box.hidden = false; clear(box); box.appendChild(h("p", "note", t("x.loading")));
    return loadEntities().then(function () {
      return r.kind === "org" ? orgProfile(r.key) : buyerProfile(r.key);
    }).then(function (res) {
      if (my !== pseq) { return; }
      clear(box);
      if (r.kind === "org") {
        if (!res.org.length) { box.appendChild(h("p", "warn", t("x.profile.notfound"))); return; }
        var o = res.org[0]; o.name_variants = o.name_variants ? Array.from(o.name_variants) : [];
        box.appendChild(I.renderOrgProfile(document, { org: o, years: res.years, buyers: res.buyers, lots: res.lots, hist: res.hist, network: res.network }, {
          t: t, lang: state.lang, masks: [MASKED, MASKED_UNNAMED], pickName: pickName, cpvLabel: cpvLabel, toCsv: Q.toCsv, onCsv: saveText, netRing1: Q.NET_RING1, netRing2: Q.NET_RING2 }));
        return;
      }
      if (!res.buyer.length) { box.appendChild(h("p", "warn", t("x.profile.notfound"))); return; }
      box.appendChild(I.renderBuyerProfile(document, res, {
        t: t, lang: state.lang, masks: [MASKED, MASKED_UNNAMED], pickName: pickName, cpvLabel: cpvLabel, toCsv: Q.toCsv, onCsv: saveText, windowEdges: Q.WINDOW_EDGES, peerMin: Q.PEER_MIN_BUYER_LOTS }));
    }).catch(function (e) { if (my === pseq) { clear(box); box.appendChild(h("p", "warn", t("x.query_error", { error: e.message }))); } });
  }
  function cpvLabel(d) { return d === "--" ? t("f.cpv_none") : (state.strings["cpv." + d] || ("CPV " + d)); }
  // the extra files of a profile are registered once per page (orgs and buyers come with loadEntities); the queries are in explore-sql.js
  var registered = {};
  function registerFiles(names) {
    var D = duckMod.DuckDBDataProtocol.HTTP;
    return Promise.all(names.filter(function (f) { return !registered[f]; }).map(function (f) {
      registered[f] = true;
      return dbHandle.registerFileURL(f + ".parquet", absolute("data/explore/" + f + ".parquet"), D, true).catch(function (e) { registered[f] = false; throw e; });
    }));
  }
  function runAll(qs) {
    var names = Object.keys(qs);
    return Promise.all(names.map(function (k) { return run(qs[k]); })).then(function (rs) { var out = {}; names.forEach(function (k, i) { out[k] = rs[i].rows; }); return out; });
  }
  function orgProfile(key) { return registerFiles(["org_year", "org_buyer", "org_lots", "drop_hist"]).then(function () { return runAll(Q.orgProfile(key)); }); }
  function buyerProfile(key) { return registerFiles(["buyer_year", "org_buyer", "buyer_lots", "peer_stats"]).then(function () { return runAll(Q.buyerProfile(key)); }); }

  // ---------- a list of lots (?list=<id>&of=&with=&year=&type=&n=): the lots behind a number of the home page or of a profile. Sort, page and CSV are kept in ls / ld / lp.
  var lseq = 0, lview = { sort: "published", dir: -1, page: 0 }, ltotal = 0;
  function readListView() {
    var sp = new URLSearchParams(window.location.search);
    lview = { sort: Q.LIST_SORTS.indexOf(sp.get("ls")) >= 0 ? sp.get("ls") : "published", dir: sp.get("ld") === "a" ? 1 : -1,
              page: /^\d{1,6}$/.test(sp.get("lp") || "") ? Math.max(0, Number(sp.get("lp")) - 1) : 0 };
  }
  function writeListView() {
    try {
      var u = new URL(window.location.href), sp = u.searchParams;
      ["ls", "ld", "lp"].forEach(function (k) { sp.delete(k); });
      if (lview.sort !== "published") { sp.set("ls", lview.sort); }
      if (lview.dir > 0) { sp.set("ld", "a"); }
      if (lview.page > 0) { sp.set("lp", String(lview.page + 1)); }
      window.history.replaceState(null, "", u.toString());
    } catch (e) { /* no history API */ }
  }
  function showLotList() {
    var my = ++lseq, body = $("ll-body"), r = route, q;
    readListView(); clear(body); body.appendChild(h("p", "note", t("x.loading")));
    try { q = Q.listCount(r); Q.listPage(r, lview); } catch (e) { clear(body); body.appendChild(h("p", "warn", t("x.l.bad"))); $("ll-tools").hidden = true; return Promise.resolve(); }
    $("ll-tools").hidden = false;
    return registerFiles(["org_lots", "buyer_lots"]).then(function () { return loadEntities(); }).then(function () { return run(q); }).then(function (c) {
      if (my !== lseq) { return null; }
      ltotal = c.rows[0].n;
      var pages = Math.max(1, Math.ceil(ltotal / Q.LIST_PAGE));
      if (lview.page >= pages) { lview.page = pages - 1; }
      return run(Q.listPage(r, lview));
    }).then(function (p) {
      if (!p || my !== lseq) { return null; }
      var d = Q.listDetail(p.rows), owners = [r.of ? run(Q.listOwner(r.id.split("_")[0] === "org" ? "org" : "buyer", r.of)) : null, r.with ? run(Q.listOwner(r.id.split("_")[0] === "org" ? "buyer" : "org", r.with)) : null];
      return Promise.all([d ? run(d) : { rows: [] }].concat(owners)).then(function (x) { return { page: p, detail: x[0], of: x[1], with: x[2] }; });
    }).then(function (x) {
      if (!x || my !== lseq) { return; }
      clear(body);
      body.appendChild(I.renderLotList(document, { route: r, total: ltotal, rows: x.page.rows, details: x.detail.rows, of: x.of && x.of.rows[0] || null, with: x.with && x.with.rows[0] || null },
        { t: t, lang: state.lang, masks: [MASKED, MASKED_UNNAMED], pickName: pickName, typeLabel: typeLabel }));
      listControls();
    }).catch(function (e) { if (my === lseq) { clear(body); body.appendChild(h("p", "warn", t("x.query_error", { error: e.message }))); } });
  }
  function listControls() {
    var s = $("ll-sort"), pages = Math.max(1, Math.ceil(ltotal / Q.LIST_PAGE)), lotsSrc = route.id && route.id.indexOf("lots_") === 0;
    clear(s);
    Q.LIST_SORTS.filter(function (c) { return lotsSrc || c === "published" || c === "below_estimate_pct"; }).forEach(function (c) { var o = h("option", null, t("x.l.sort." + c)); o.value = c; s.appendChild(o); });
    s.value = lview.sort; $("ll-dir").textContent = lview.dir < 0 ? "↓" : "↑";
    $("ll-page").textContent = t("x.page", { p: lview.page + 1, total: pages });
    $("ll-prev").disabled = lview.page === 0; $("ll-next").disabled = lview.page >= pages - 1;
  }
  function listMove(patch) { Object.keys(patch).forEach(function (k) { lview[k] = patch[k]; }); writeListView(); showLotList(); }
  function wireList() {
    $("ll-sort").addEventListener("change", function () { listMove({ sort: this.value, page: 0 }); });
    $("ll-dir").addEventListener("click", function () { listMove({ dir: -lview.dir, page: 0 }); });
    $("ll-prev").addEventListener("click", function () { listMove({ page: Math.max(0, lview.page - 1) }); $("ll-body").scrollIntoView(); });
    $("ll-next").addEventListener("click", function () { listMove({ page: lview.page + 1 }); $("ll-body").scrollIntoView(); });
    $("ll-csv").addEventListener("click", function () {
      var note = $("ll-note"); note.textContent = t("x.working");
      run(Q.listCsv(route, lview)).then(function (r) {
        saveText("﻿" + Q.toCsv(r.columns, r.rows), "tenderlens-lots-" + route.id + ".csv");
        note.textContent = t("x.csv.done", { n: r.rows.length }) + (r.rows.length >= Q.CSV_ROW_LIMIT ? " " + t("x.csv.cut", { max: Q.CSV_ROW_LIMIT }) : "");
      }).catch(function (e) { note.textContent = t("x.query_error", { error: e.message }); });
    });
  }

  // ---------- search box: organisations and buyers (names in every language, variants), tenders by code or tid. The tables are read once, on first use.
  function loadEntities() {
    if (entities) { return entities; }
    var D = duckMod.DuckDBDataProtocol.HTTP;
    entities = Promise.all(["orgs", "buyers"].map(function (f) { return dbHandle.registerFileURL(f + ".parquet", absolute("data/explore/" + f + ".parquet"), D, true); })).then(function () {
      return Promise.all([run({ sql: "SELECT org_key AS key, name, name_variants, n_lots_bid AS weight FROM read_parquet('orgs.parquet')" }),
                          run({ sql: "SELECT buyer_key AS key, name, n_lots AS weight FROM read_parquet('buyers.parquet')" })]);
    }).then(function (r) {
      r[0].rows.forEach(function (x) { x.name_variants = x.name_variants ? Array.from(x.name_variants) : []; });
      return { org: I.candidates("org", r[0].rows), buyer: I.candidates("buyer", r[1].rows) };
    }).catch(function (e) { entities = null; throw e; });
    return entities;
  }
  function closeSuggest() { var l = $("gs-list"); l.hidden = true; clear(l); sugg = []; active = -1; $("gs").setAttribute("aria-expanded", "false"); $("gs").removeAttribute("aria-activedescendant"); }
  function setActive(i) {
    active = i; var inp = $("gs");
    A.each("#gs-list li", function (li, k) { li.setAttribute("aria-selected", String(k === i)); });
    if (i >= 0) { inp.setAttribute("aria-activedescendant", "gs-o-" + i); var li = $("gs-o-" + i); if (li && li.scrollIntoView) { li.scrollIntoView({ block: "nearest" }); } } else { inp.removeAttribute("aria-activedescendant"); }
  }
  function choose(i) {
    var it = sugg[i]; if (!it) { return; }
    closeSuggest(); $("gs").value = ""; $("gs-status").textContent = "";
    navigate(it.route);
  }
  function drawSuggest(items) {
    var l = $("gs-list"); clear(l); sugg = items; active = -1;
    items.forEach(function (it, i) {
      var li = h("li"); li.setAttribute("role", "option"); li.id = "gs-o-" + i; li.setAttribute("aria-selected", "false");
      li.appendChild(h("span", "kind", t("x.search." + it.kind))); li.appendChild(h("span", "", it.label));
      if (it.sub) { li.appendChild(h("span", "sub", it.sub)); }
      li.addEventListener("mousedown", function (e) { e.preventDefault(); });
      li.addEventListener("click", function () { choose(i); });
      l.appendChild(li);
    });
    l.hidden = !items.length; $("gs").setAttribute("aria-expanded", String(items.length > 0)); $("gs").removeAttribute("aria-activedescendant");
    $("gs-status").textContent = items.length ? t("x.search.some", { n: items.length }) : t("x.search.none");
  }
  function suggest(q) {
    var my = ++sseq, tl = I.tenderLookup(q);
    if (I.norm(q).length < I.MIN_CHARS && !tl) { closeSuggest(); $("gs-status").textContent = ""; return; }
    loadEntities().then(function (e) {
      var found = I.rank(q, e.org.concat(e.buyer), I.MAX_SUGGESTIONS).map(function (c) {
        return { kind: c.kind, label: pickName(c.row), route: { kind: c.kind, key: c.key } };
      });
      return (tl ? run({ sql: tl.sql, params: tl.params }) : Promise.resolve({ rows: [] })).then(function (tr) {
        if (my !== sseq) { return; }
        drawSuggest(found.concat(tr.rows.map(function (x) {
          return { kind: "tender", label: x.code || String(x.tid), sub: x.title || "", route: { kind: "tender", tid: Number(x.tid), lot: null } };
        })));
      });
    }).catch(function (e) { if (my === sseq) { closeSuggest(); $("gs-status").textContent = t("x.query_error", { error: e.message }); } });
  }
  function wireSearch() {
    var inp = $("gs");
    inp.addEventListener("input", function () { clearTimeout(stimer); var v = inp.value; stimer = setTimeout(function () { suggest(v); }, 150); });
    inp.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        if (!sugg.length) { return; }
        e.preventDefault(); setActive(e.key === "ArrowDown" ? (active + 1) % sugg.length : (active <= 0 ? sugg.length - 1 : active - 1));
      } else if (e.key === "Enter") { if (sugg.length) { e.preventDefault(); choose(active >= 0 ? active : 0); } }
      else if (e.key === "Escape") { closeSuggest(); }
    });
    inp.addEventListener("blur", function () { closeSuggest(); });
  }

  // ---------- wiring
  function setView(patch) { Object.keys(patch).forEach(function (k) { view[k] = patch[k]; }); view.page = 0; refresh(); }
  function wire() {
    [["f-year", "year"], ["f-type", "type"], ["f-group", "group"], ["f-cpv", "cpv"]].forEach(function (p) {
      $(p[0]).addEventListener("change", function () { var o = {}; o[p[1]] = this.value; setView(o); });
    });
    [["f-buyer", "buyer"], ["f-text", "text"]].forEach(function (p) {
      $(p[0]).addEventListener("input", function () { var el = this; clearTimeout(timer); timer = setTimeout(function () { var o = {}; o[p[1]] = el.value; setView(o); }, 300); });
    });
    $("f-sort").addEventListener("change", function () { setView({ sort: this.value }); });
    $("f-dir").addEventListener("click", function () { setView({ dir: -view.dir }); });
    A.each("#ex thead button", function (b) {
      b.addEventListener("click", function () {
        var c = b.getAttribute("data-sort");
        if (view.sort === c) { setView({ dir: -view.dir }); } else { setView({ sort: c, dir: ["code", "title", "buyer", "type", "status"].indexOf(c) >= 0 ? 1 : -1 }); }
      });
    });
    $("prev").addEventListener("click", function () { view.page = Math.max(0, view.page - 1); refresh(); $("count").scrollIntoView(); });
    $("next").addEventListener("click", function () { view.page += 1; refresh(); $("count").scrollIntoView(); });
    $("reset").addEventListener("click", function () { view = copy(DEFAULTS); refresh(); });
    $("csv").addEventListener("click", download);
    $("sql-run").addEventListener("click", runSql);
    $("schemabox").addEventListener("toggle", showSchema);
    drawExamples(); wireSearch(); wireList();
    document.querySelector("#ex tbody").addEventListener("click", function (e) {
      var tr = e.target.closest("tr.row"); if (!tr) { return; }
      navigate({ kind: "tender", tid: Number(tr.getAttribute("data-tid")), lot: null });
    });
  }

  function showError(key, params) {   // the message is text (it may carry an error string); the link to the release is an element
    var n = $("engine-error"), rel = state.data.release;
    n.hidden = false; n.textContent = t(key, params) + " ";
    n.appendChild(document.createTextNode(t("x.release_soon")));
    $("loader").hidden = true;
  }
  function begin() {
    started = true;
    if (typeof WebAssembly !== "object" || typeof Worker !== "function") { showError("x.nowasm"); return; }
    window.addEventListener("popstate", function () { readUrl(); if (options) { Q.cleanView(view, options); } if (options) { applyRoute(true); } });
    readUrl();
    startEngine().then(function () {
      return run(Q.initQuery());
    }).then(function (r) {
      var init = Q.parseInit(r.rows[0]);
      namesIn = init.namesIn; options = init.options;
      Q.cleanView(view, options);
      $("loader").hidden = true; $("app").hidden = false;
      wire(); return applyRoute(true);
    }).catch(function (e) { showError("x.engine.error", { error: e.message }); });
  }
  function namesNote() {
    var n = $("names-note"), key = "x.names_note";
    if (n) { n.setAttribute("data-i18n", key); n.textContent = t(key); }
  }
  function render() {
    if (!started) { begin(); return; }
    namesNote();
    if (options) { drawExamples(); showSchema(); }
    if (options) { controls(); closeSuggest(); applyRoute(true); }
  }
  A.start({ data: ["summary", "release"], render: render });
})();
