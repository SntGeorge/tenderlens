// SQL for the explorer (explore.js): one place that turns the filter state into queries over the three Parquet views
// (tenders, lots, bids; see src/tenderlens/explore_parquet.py), and the check for the free SQL box. No DOM here: tests/test_explore_sql.py
// runs this file under node and executes the generated SQL in DuckDB (Python) against the fixture data.
(function (root, factory) {
  if (typeof module === "object" && module.exports) { module.exports = factory(); } else { root.TLExploreSql = factory(); }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var PAGE = 100, MAX_PAGE = 100000, SQL_ROW_LIMIT = 10000, CSV_ROW_LIMIT = 100000;
  var COLUMNS = ["code", "title", "buyer", "type", "status", "published", "n_lots", "sum_estimate", "n_lots_one_valid_bid"];
  var SORTABLE = COLUMNS.concat(["tid"]);
  var FLAGS = ["one_valid_bid", "all_but_one_rejected", "one_valid_bid_no_price_drop", "cheaper_bid_rejected", "implausible_bid"];
  var GROUPS = ["awarded", "evaluation", "failed", "canceled"];
  // One language of names (the data model has one name per buyer, company and title); the page language only changes the interface texts.
  var langOf = function () { return "en"; };
  function setLangSource(fn) { langOf = fn; }
  function loc(col) { return col; }
  function tenderSelect() {
    return "tid, year, CAST(published AS VARCHAR) AS published, code, " + loc("buyer") + ", " + loc("title") +
           ", type, status, status_group, n_lots, currency, sum_estimate, n_lots_one_valid_bid";
  }

  function likeEscape(s) { return String(s).replace(/[\\%_]/g, "\\$&"); }
  // Whole numbers (year, tid) go into the SQL text, not into parameters: DuckDB prunes Parquet row groups by their min/max statistics only
  // for constants in the query, and a prepared parameter would make the browser read the whole file. Number() + isInteger: nothing else gets in.
  function int(v) { var n = Number(v); if (!Number.isInteger(n)) { throw new Error("not a whole number: " + v); } return String(n); }

  // view = { year, type, group, buyer, text, cpv, flags: [..], sort, dir (1 | -1), page }; empty string = no filter
  function where(view) {
    var w = [], p = [];
    if (view.year !== "" && view.year != null) { w.push("year = " + int(view.year)); }
    if (view.type) { w.push("type = ?"); p.push(String(view.type)); }
    if (view.group) { w.push("status_group = ?"); p.push(String(view.group)); }
    if (view.buyer) { w.push("buyer ILIKE ? ESCAPE '\\'"); p.push("%" + likeEscape(view.buyer.trim()) + "%"); }
    if (view.text) { w.push("(title ILIKE ? ESCAPE '\\' OR code ILIKE ? ESCAPE '\\')"); var m = "%" + likeEscape(view.text.trim()) + "%"; p.push(m, m); }
    if (view.cpv) { w.push("list_contains(cpv_divisions, ?)"); p.push(String(view.cpv)); }
    (view.flags || []).forEach(function (f) { if (FLAGS.indexOf(f) >= 0) { w.push(f); } });   // whitelisted column names, no user text in the SQL
    return { sql: w.length ? " WHERE " + w.join(" AND ") : "", params: p };
  }
  function order(view) {
    var col = SORTABLE.indexOf(view.sort) >= 0 ? view.sort : "published";
    return " ORDER BY " + col + (view.dir < 0 ? " DESC" : " ASC") + " NULLS LAST, tid DESC";
  }
  function count(view) { var w = where(view); return { sql: "SELECT count(*) AS n FROM tenders" + w.sql, params: w.params }; }
  function page(view) {
    var w = where(view), off = Math.min(MAX_PAGE, Math.max(0, Math.floor(Number(view.page)) || 0)) * PAGE;
    return { sql: "SELECT " + tenderSelect() + " FROM tenders" + w.sql + order(view) + " LIMIT " + PAGE + " OFFSET " + off, params: w.params };
  }
  function csv(view) { var w = where(view); return { sql: "SELECT " + tenderSelect() + " FROM tenders" + w.sql + order(view) + " LIMIT " + CSV_ROW_LIMIT, params: w.params }; }
  // the card of one tender: its row (gives the year, which prunes the row groups of lots and bids), then lots and bids of that year and tid
  function cardTender(tid) {
    return { sql: "SELECT " + tenderSelect() + ", buyer_key, CAST(publish_time AS VARCHAR) AS publish_time, CAST(bid_end_time AS VARCHAR) AS bid_end_time, CAST(auction_time AS VARCHAR) AS auction_time, window_days FROM tenders WHERE tid = " + int(tid), params: [] };
  }
  function cardLots(year, tid) {
    return { sql: "SELECT lot_no, title, cpv, estimate, currency, n_bids, n_valid_bids, " + FLAGS.join(", ") + " FROM lots WHERE year = " + int(year) + " AND tid = " + int(tid) + " ORDER BY lot_no", params: [] };
  }
  function cardBids(year, tid) {
    return { sql: "SELECT lot_no, " + loc("name") + ", org_key, place, value, vat_pct, price, below_estimate_pct, rejected, implausible, test_entry FROM bids WHERE year = " + int(year) + " AND tid = " + int(tid) + " ORDER BY lot_no, place NULLS LAST", params: [] };
  }
  // the filter lists in ONE scan of tenders (four separate queries made the browser open the file four times)
  function initQuery() {
    return { sql: "SELECT list(DISTINCT year) FILTER (WHERE year > 0) AS years, list(DISTINCT type) FILTER (WHERE type IS NOT NULL) AS types, flatten(list(DISTINCT cpv_divisions)) AS cpvs "
                + "FROM tenders", params: [] };
  }
  function parseInit(row) {
    var arr = function (v) { return v == null ? [] : Array.from(v); }, uniq = function (a) { return a.filter(function (x, i) { return x != null && a.indexOf(x) === i; }); };
    return { options: { years: uniq(arr(row.years).map(Number)).sort(function (x, y) { return y - x; }), types: uniq(arr(row.types)).sort(), cpvs: uniq(arr(row.cpvs)).sort() },
             namesIn: {} };
  }
  function filterOptions() { return { years: "SELECT DISTINCT year FROM tenders WHERE year > 0 ORDER BY year DESC", types: "SELECT DISTINCT type FROM tenders WHERE type IS NOT NULL ORDER BY type",
                                      cpvs: "SELECT DISTINCT unnest(cpv_divisions) AS c FROM tenders ORDER BY c" }; }

  // ---- the free SQL box: one SELECT (or WITH ... SELECT) over tenders, lots, bids. Returns { ok: true, sql } or { ok: false, error: "<key>", detail }.
  function stripComments(s) {
    var out = "", i = 0, q = null;
    while (i < s.length) {
      var c = s[i], n = s[i + 1];
      if (q) { out += c; if (c === q) { q = null; } i++; continue; }
      if (c === "'" || c === '"') { q = c; out += c; i++; continue; }
      if (c === "-" && n === "-") { while (i < s.length && s[i] !== "\n") { i++; } continue; }
      if (c === "/" && n === "*") { var e = s.indexOf("*/", i + 2); if (e < 0) { return null; } i = e + 2; out += " "; continue; }
      out += c; i++;
    }
    return q ? null : out;
  }
  var FORBIDDEN = /\b(attach|detach|copy|export|import|install|load|pragma|call|set|reset|create|drop|alter|insert|update|delete|truncate|vacuum|checkpoint|use|begin|commit|rollback|prepare|execute|summarize|describe|show|explain|glob|getenv|current_setting|query|query_table)\b|\b(read_\w+|\w+_scan|parquet_\w+|sniff_\w+|pragma_\w+|duckdb_\w+|sqlite_\w+)\b/i;
  // a text literal that names a file or an address is never data of ours: DuckDB would open it wherever a table can stand (also after a comma)
  var FILE_LITERAL = /:\/\/|^[\s]*[\/\\.~]|\.(parquet|csv|tsv|json|jsonl|ndjson|db|duckdb|gz|zst|xlsx|arrow)\s*$/i;
  function validateSelect(input) {
    var s = stripComments(String(input == null ? "" : input));
    if (s == null) { return { ok: false, error: "x.sql.err_syntax", detail: "" }; }
    s = s.trim().replace(/;\s*$/, "").trim();
    if (!s) { return { ok: false, error: "x.sql.err_empty", detail: "" }; }
    var plain = s.replace(/'(?:[^']|'')*'/g, "''");              // text inside single quotes is data
    if (plain.indexOf(";") >= 0) { return { ok: false, error: "x.sql.err_one", detail: "" }; }
    if (!/^(select|with)\b/i.test(plain)) { return { ok: false, error: "x.sql.err_select", detail: "" }; }
    var bad = FORBIDDEN.exec(plain);
    if (bad) { return { ok: false, error: "x.sql.err_word", detail: bad[0] }; }
    if (/\b(from|join)\s*'/i.test(s) || /"[^"]*[./\\:][^"]*"/.test(plain)) { return { ok: false, error: "x.sql.err_files", detail: "" }; }
    var lits = s.match(/'(?:[^']|'')*'/g) || [], k;
    for (k = 0; k < lits.length; k++) { if (FILE_LITERAL.test(lits[k].slice(1, -1).replace(/''/g, "'"))) { return { ok: false, error: "x.sql.err_files", detail: "" }; } }
    return { ok: true, sql: "SELECT * FROM (" + s + ") AS q LIMIT " + (SQL_ROW_LIMIT + 1) };
  }

  // ---- the state in the address bar: every value is checked against a whitelist or a strict pattern before it reaches a query
  var TEXT = /^[\p{L}\p{N} _.,()&\/'-]{1,80}$/u, CPV = /^(\d{2}|--)$/;
  function viewFromSearch(search, defaults) {
    var sp = new URLSearchParams(search), v = JSON.parse(JSON.stringify(defaults));
    if (/^\d{4}$/.test(sp.get("y") || "")) { v.year = sp.get("y"); }
    if (TEXT.test(sp.get("ty") || "")) { v.type = sp.get("ty"); }
    if (CPV.test(sp.get("cpv") || "")) { v.cpv = sp.get("cpv"); }
    ["b", "q"].forEach(function (k) { if (sp.get(k)) { v[k === "b" ? "buyer" : "text"] = sp.get(k).replace(/[\u0000-\u001f]/g, " ").slice(0, 200); } });   // free text: always a bound parameter
    if (sp.has("g")) { v.group = sp.get("g") === "all" ? "" : (GROUPS.indexOf(sp.get("g")) >= 0 ? sp.get("g") : defaults.group); }
    if (sp.get("f")) { v.flags = sp.get("f").split(",").filter(function (f) { return FLAGS.indexOf(f) >= 0; }); }
    if (SORTABLE.indexOf(sp.get("s")) >= 0) { v.sort = sp.get("s"); }
    if (sp.get("d") === "a") { v.dir = 1; }
    if (/^\d{1,6}$/.test(sp.get("p") || "")) { v.page = Math.min(MAX_PAGE, Number(sp.get("p"))) - 1; if (v.page < 0) { v.page = 0; } }
    return { view: v, tid: /^\d{1,9}$/.test(sp.get("tid") || "") ? Number(sp.get("tid")) : null };
  }
  // once the real lists are known (years, types, CPV divisions of the data), a value that is not in them is dropped
  function cleanView(view, options) {
    if (view.year !== "" && options.years.map(String).indexOf(String(view.year)) < 0) { view.year = ""; }
    if (view.type && options.types.indexOf(view.type) < 0) { view.type = ""; }
    if (view.cpv && options.cpvs.indexOf(view.cpv) < 0) { view.cpv = ""; }
    return view;
  }

  // ---- ready-made queries for the SQL box (buttons in explore.html fill the box; labels are the strings x.ex.<id>). tests/test_site_security.py runs them through
  // validateSelect and tests/test_explore_sql.py executes them in DuckDB, so an example can never be refused by the box or break on a renamed column.
  var EXAMPLES = [
    { id: "one_bid", sql: "SELECT t.buyer, count(*) AS lots,\n       round(100.0 * count(*) FILTER (WHERE l.one_valid_bid) / count(*), 1) AS one_valid_bid_pct\nFROM lots l\nJOIN tenders t ON t.tid = l.tid AND t.year = l.year\nWHERE t.status_group = 'awarded' AND l.n_valid_bids > 0\nGROUP BY t.buyer\nHAVING count(*) >= 50\nORDER BY one_valid_bid_pct DESC, lots DESC\nLIMIT 50" },
    { id: "top_buyers", sql: "SELECT buyer, currency, count(*) AS tenders, round(sum(sum_estimate)) AS total_estimate\nFROM tenders\nWHERE status_group = 'awarded' AND currency <> 'mixed'\nGROUP BY buyer, currency\nORDER BY total_estimate DESC\nLIMIT 20" },
    { id: "price_drop", sql: "SELECT CASE WHEN l.n_valid_bids >= 5 THEN '5+' ELSE CAST(l.n_valid_bids AS VARCHAR) END AS valid_bids,\n       count(*) AS lots,\n       round(median(100.0 * (l.estimate - b.price) / l.estimate), 1) AS median_drop_pct\nFROM bids b\nJOIN lots l ON l.tid = b.tid AND l.year = b.year AND l.lot_no = b.lot_no\nWHERE b.place = 1 AND NOT b.rejected AND l.estimate > 0 AND l.n_valid_bids > 0\nGROUP BY 1\nORDER BY 1" },
    { id: "implausible", sql: "SELECT year, count(*) AS lots,\n       count(*) FILTER (WHERE implausible_bid) AS lots_with_implausible_bid,\n       round(100.0 * count(*) FILTER (WHERE implausible_bid) / count(*), 1) AS pct\nFROM lots\nWHERE year > 0\nGROUP BY year\nORDER BY year" },
    { id: "search", sql: "SELECT tid, code, published, buyer, title\nFROM tenders\nWHERE title ILIKE '%fuel%'\nORDER BY published DESC\nLIMIT 100" }
  ];

  function csvCell(v) {
    if (v == null) { return ""; }
    var s = v instanceof Date ? v.toISOString().slice(0, 10) : String(v);
    // a text cell that a spreadsheet could read as a formula (= + - @, tab, carriage return first) gets an apostrophe in front; numbers stay as they are
    if (typeof v === "string" && /^[=+\-@\t\r]/.test(s)) { s = "'" + s; }
    return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function toCsv(columns, rows) {
    return columns.map(csvCell).join(",") + "\r\n" + rows.map(function (r) { return columns.map(function (c) { return csvCell(r[c]); }).join(","); }).join("\r\n") + "\r\n";
  }


  // ---- the organisation profile: every query takes the org_key as its only parameter and reads small entity files (sorted by key, read by Range)
  var HEX12 = /^[0-9a-f]{12}$/;
  var PROFILE_FILES = ["orgs", "org_year", "org_buyer", "buyers", "org_lots", "drop_hist"];
  function orgProfile(key) {
    if (!HEX12.test(key || "")) { throw new Error("bad organisation key"); }
    var rp = function (f) { return "read_parquet('" + f + ".parquet')"; }, p = [key];
    return {
      org: { sql: "SELECT org_key, name, name_variants, CAST(first_seen AS VARCHAR) AS first_seen, CAST(last_seen AS VARCHAR) AS last_seen, n_tenders, n_lots_bid, n_lots_bid_awarded, n_lots_won, value_won, n_buyers, n_rejected FROM " + rp("orgs") + " WHERE org_key = ?", params: p },
      years: { sql: "SELECT year, n_tenders, n_lots_bid, n_lots_won, value_won FROM " + rp("org_year") + " WHERE org_key = ? ORDER BY year", params: p },
      buyers: { sql: "SELECT ob.buyer_key, b.name, ob.n_tenders, ob.n_lots_bid, ob.n_lots_won, ob.value_won, CAST(ob.\"first\" AS VARCHAR) AS \"first\", CAST(ob.\"last\" AS VARCHAR) AS \"last\" FROM "
                  + rp("org_buyer") + " ob LEFT JOIN " + rp("buyers") + " b USING (buyer_key) WHERE ob.org_key = ? ORDER BY ob.n_lots_won DESC, ob.n_lots_bid DESC, ob.buyer_key", params: p },
      lots: { sql: "SELECT year, tid, lot_no, buyer_key, awarded, won, rejected, below_estimate_pct, cpv_division FROM " + rp("org_lots") + " WHERE org_key = ? ORDER BY year, tid, lot_no", params: p },
      hist: { sql: "SELECT bin_no, lo, hi, n_lots FROM " + rp("drop_hist") + " ORDER BY bin_no", params: [] },
      network: orgNetwork(key) };
  }

  // ---- who bids with whom: the companies that bid in the same lots as this one (first ring, the NET_RING1 most frequent), and the companies the
  // first ring meets (second ring, up to NET_RING2). Named bids only: masked participants, implausible bids and test entries are never nodes.
  // One row per pair: tenders and lots in which both bid, and how often each one had the better place.
  var NET_RING1 = 10, NET_RING2 = 30;
  function orgNetwork(key) {
    if (!HEX12.test(key || "")) { throw new Error("bad organisation key"); }
    var sql = "WITH r AS (SELECT tid, lot_no, org_key AS k, place FROM read_parquet('bids.parquet') WHERE org_key IS NOT NULL AND NOT coalesce(implausible, FALSE) AND NOT coalesce(test_entry, FALSE)), " +
      "c AS (SELECT DISTINCT tid, lot_no FROM r WHERE k = ?), " +
      "n1 AS (SELECT r.k FROM r JOIN c USING (tid, lot_no) WHERE r.k <> ? GROUP BY r.k ORDER BY count(DISTINCT r.tid) DESC, r.k LIMIT " + NET_RING1 + "), " +
      "fl AS (SELECT DISTINCT tid, lot_no FROM r WHERE k IN (SELECT k FROM n1)), " +
      "rr AS (SELECT r.* FROM r JOIN fl USING (tid, lot_no)), " +
      "p AS (SELECT a.k AS a, b.k AS b, count(DISTINCT a.tid) AS n_tenders, count(*) AS n_lots, count(*) FILTER (WHERE a.place < b.place) AS a_ahead, " +
      "count(*) FILTER (WHERE b.place < a.place) AS b_ahead FROM rr a JOIN rr b ON a.tid = b.tid AND a.lot_no = b.lot_no AND a.k < b.k " +
      "WHERE a.k IN (SELECT k FROM n1) OR b.k IN (SELECT k FROM n1) GROUP BY 1, 2) " +
      "SELECT p.a, p.b, p.n_tenders, p.n_lots, p.a_ahead, p.b_ahead, oa.name AS na, ob.name AS nb FROM p " +
      "JOIN read_parquet('orgs.parquet') oa ON oa.org_key = p.a JOIN read_parquet('orgs.parquet') ob ON ob.org_key = p.b " +
      "ORDER BY (p.a = ? OR p.b = ?) DESC, p.n_tenders DESC, p.a, p.b LIMIT 400";
    return { sql: sql, params: [key, key, key, key] };
  }

  // ---- the buyer profile: totals, years, suppliers (org_buyer + orgs), lots (aggregated in SQL: window bins, CPV divisions) and the median of the buyer's peer group.
  // WINDOW_EDGES are the bin edges of "days between publication and the bid deadline"; a bin is lo <= x < hi, the first has no lower and the last no upper edge.
  var WINDOW_EDGES = [5, 7.5, 10, 11, 12, 15];
  var PEER_MIN_BUYER_LOTS = 20;   // = peer_groups.min_buyer_lots in config/flags.json (a test keeps them equal)
  function windowBinSql() {
    var e = WINDOW_EDGES, parts = e.map(function (v, i) { return "WHEN window_days < " + v + " THEN " + i; });
    return "CASE " + parts.join(" ") + " ELSE " + e.length + " END";
  }
  function buyerProfile(key) {
    if (!HEX12.test(key || "")) { throw new Error("bad buyer key"); }
    var rp = function (f) { return "read_parquet('" + f + ".parquet')"; }, p = [key];
    return {
      buyer: { sql: "SELECT buyer_key, name, peer_group, n_tenders, n_lots, value_estimate, n_lots_valid_awarded, n_lots_one_valid_bid, n_lots_all_but_one_rejected, share_one_valid_bid, median_drop_pct, median_window_days, n_lots_won, n_suppliers_won, top1_share_won, hhi_won FROM "
                  + rp("buyers") + " WHERE buyer_key = ?", params: p },
      years: { sql: "SELECT year, n_tenders, n_lots, n_lots_valid_awarded, n_lots_one_valid_bid, n_lots_won, value_estimate FROM " + rp("buyer_year") + " WHERE buyer_key = ? ORDER BY year", params: p },
      suppliers: { sql: "SELECT ob.org_key, o.name, ob.n_tenders, ob.n_lots_bid, ob.n_lots_won, ob.value_won, CAST(ob.\"first\" AS VARCHAR) AS \"first\", CAST(ob.\"last\" AS VARCHAR) AS \"last\" FROM "
                     + rp("org_buyer") + " ob LEFT JOIN " + rp("orgs") + " o USING (org_key) WHERE ob.buyer_key = ? AND ob.n_lots_won > 0 ORDER BY ob.n_lots_won DESC, ob.value_won DESC, ob.org_key", params: p },
      bases: { sql: "SELECT count(*) FILTER (WHERE below_estimate_pct IS NOT NULL) AS n_drop, count(*) FILTER (WHERE awarded AND window_days IS NOT NULL) AS n_window FROM " + rp("buyer_lots") + " WHERE buyer_key = ?", params: p },
      windows: { sql: "SELECT " + windowBinSql() + " AS bin_no, count(*) AS n_lots FROM " + rp("buyer_lots") + " WHERE buyer_key = ? AND awarded AND window_days IS NOT NULL GROUP BY 1 ORDER BY 1", params: p },
      cpv: { sql: "SELECT cpv_division, count(*) AS n_lots FROM " + rp("buyer_lots") + " WHERE buyer_key = ? AND awarded GROUP BY 1 ORDER BY 2 DESC, 1", params: p },
      peers: { sql: "SELECT metric, n_buyers, n_lots, median, p25, p75 FROM " + rp("peer_stats") + " WHERE peer_group = (SELECT peer_group FROM " + rp("buyers") + " WHERE buyer_key = ?) ORDER BY metric", params: p } };
  }

  // ---- lot lists (?list=<id>&...): every number on the home page and on the profiles links to one. A list is a set of lots (year, tid, lot_no) chosen by an id and
  // a few filters; the count of the list is the number the link was drawn from (tests/test_lot_lists.py checks that for every link). Keys and years go into the SQL
  // text as validated constants (Parquet row groups are pruned only for constants), the purchase types as parameters.
  var HEX12L = /^[0-9a-f]{12}$/, TYPE_RE = /^[A-Za-z][A-Za-z ]{0,29}$/;
  var LIST_PAGE = 100, LIST_CSV_LIMIT = 100000;
  var AWARDED = "status_group = 'awarded' AND year > 0 AND type IS NOT NULL";
  var LOT_LISTS = {
    lots_all: "TRUE",   // every lot in the data (the base of the home page)   // lots.parquet: the populations of the home page (tenderlens.site_data: lots of awarded tenders)
    lots_valid: AWARDED + " AND n_valid_bids > 0",
    lots_one_valid: AWARDED + " AND n_valid_bids > 0 AND one_valid_bid",
    lots_all_but_one: AWARDED + " AND n_valid_bids > 0 AND all_but_one_rejected",
    lots_one_or_all_but_one: AWARDED + " AND n_valid_bids > 0 AND (one_valid_bid OR all_but_one_rejected)",
    lots_no_drop: AWARDED + " AND n_valid_bids > 0 AND one_valid_bid_no_price_drop",
    lots_cheaper: AWARDED + " AND n_valid_bids > 0 AND cheaper_bid_rejected",
    lots_with_bids: AWARDED + " AND n_bids > 0",
    lots_implausible: AWARDED + " AND n_bids > 0 AND implausible_bid",
    lots_implausible_open: AWARDED + " AND n_bids > 0 AND implausible_bid_not_rejected",
    lots_bidders: AWARDED + " AND n_valid_bids > 0 AND below_estimate_pct IS NOT NULL"   // + n (number of valid bids, 5 = five or more)
  };
  var ORG_LISTS = { org_bid: "TRUE", org_won: "won", org_lost: "awarded AND NOT won AND NOT rejected", org_rejected: "rejected", org_rejected_awarded: "awarded AND NOT won AND rejected" };
  var BUYER_LISTS = { buyer_all: "TRUE", buyer_awarded: "awarded AND n_valid_bids >= 1", buyer_one_valid: "one_valid_bid", buyer_all_but_one_rejected: "all_but_one_rejected", buyer_won: "awarded AND winner_org_key IS NOT NULL" };
  var LIST_SORTS = ["published", "below_estimate_pct", "estimate", "n_valid_bids"];
  function listIds() { return Object.keys(LOT_LISTS).concat(Object.keys(ORG_LISTS), Object.keys(BUYER_LISTS)); }
  function yearsOf(route) { return route.years || (route.year != null ? [route.year] : []); }
  // route = { id, of, with, year | years, type | types, n }; returns { from, where: [..], params: [..], source } or throws on anything that is not a known list
  function listSource(route) {
    var id = route && route.id, w = [], p = [], years = yearsOf(route).map(int), types = route.types || (route.type ? [route.type] : []);
    if (LOT_LISTS[id]) {
      w.push(LOT_LISTS[id]);
      if (id === "lots_bidders") {
        var n = Number(route.n); if (!(n >= 1 && n <= 5 && Number.isInteger(n))) { throw new Error("bad group"); }
        w.push(n === 5 ? "n_valid_bids >= 5" : "n_valid_bids = " + n);
      }
      if (years.length) { w.push("year IN (" + years.join(", ") + ")"); }
      if (types.length) { types.forEach(function (x) { if (!TYPE_RE.test(x)) { throw new Error("bad type"); } }); w.push("type IN (" + types.map(function () { return "?"; }).join(", ") + ")"); p = p.concat(types); }
      return { source: "lots", from: "lots", where: w, params: p };
    }
    var org = ORG_LISTS[id], buyer = BUYER_LISTS[id];
    if (!org && !buyer) { throw new Error("unknown list"); }
    if (!HEX12L.test(route.of || "")) { throw new Error("bad key"); }
    w.push(org || buyer);
    if (org) {
      w.push("org_key = '" + route.of + "'");
      if (route.with) { if (!HEX12L.test(route.with)) { throw new Error("bad key"); } w.push("buyer_key = '" + route.with + "'"); }
    } else {
      w.push("buyer_key = '" + route.of + "'");
      if (id === "buyer_won") { if (!HEX12L.test(route.with || "")) { throw new Error("bad key"); } w.push("winner_org_key = '" + route.with + "'"); }
    }
    if (years.length) { w.push("year IN (" + years.join(", ") + ")"); }
    return { source: org ? "org_lots" : "buyer_lots", from: "read_parquet('" + (org ? "org_lots" : "buyer_lots") + ".parquet')", where: w, params: p };
  }
  function listOrder(view, source) {
    var dir = view && view.dir > 0 ? " ASC" : " DESC", sort = LIST_SORTS.indexOf(view && view.sort) >= 0 ? view.sort : "published";
    if (sort === "estimate" || sort === "n_valid_bids") { if (source !== "lots") { sort = "published"; } }
    if (sort === "published") { return " ORDER BY year" + dir + ", tid" + dir + ", lot_no" + dir; }
    return " ORDER BY " + sort + dir + " NULLS LAST, year DESC, tid DESC, lot_no";
  }
  function listCount(route) { var s = listSource(route); return { sql: "SELECT count(*) AS n FROM " + s.from + " WHERE " + s.where.join(" AND "), params: s.params }; }
  // step 1: the keys (and the one extra column every source has) of one page; step 2 (listDetail) fetches what is shown about those lots
  function listPage(route, view) {
    var s = listSource(route), off = Math.min(MAX_PAGE, Math.max(0, Math.floor(Number(view && view.page)) || 0)) * LIST_PAGE;
    return { sql: "SELECT year, tid, lot_no, below_estimate_pct FROM " + s.from + " WHERE " + s.where.join(" AND ") + listOrder(view, s.source) + " LIMIT " + LIST_PAGE + " OFFSET " + off, params: s.params };
  }
  function listDetail(rows) {
    var years = {}, tids = {};
    rows.forEach(function (r) { years[int(r.year)] = true; tids[int(r.tid)] = true; });
    var ys = Object.keys(years), ts = Object.keys(tids);
    if (!ys.length) { return null; }
    return { sql: "SELECT l.year, l.tid, l.lot_no, l.title, l.estimate, l.currency, l.n_valid_bids, l.cpv_division, t.code, " + loc("t.buyer") + ", t.type, t.status FROM lots l JOIN tenders t USING (year, tid) WHERE l.year IN ("
                  + ys.join(", ") + ") AND l.tid IN (" + ts.join(", ") + ")", params: [] };
  }
  function listCsv(route, view) {
    var s = listSource(route);
    return { sql: "SELECT l.year, l.tid, l.lot_no, t.code, l.title, " + loc("t.buyer") + ", t.type, t.status, l.estimate, l.currency, l.n_valid_bids, l.below_estimate_pct FROM lots l JOIN tenders t USING (year, tid) "
                  + "WHERE (l.year, l.tid, l.lot_no) IN (SELECT year, tid, lot_no FROM " + s.from + " WHERE " + s.where.join(" AND ") + ") " + listOrder(view, "lots").replace(/\b(year|tid|lot_no|below_estimate_pct|estimate|n_valid_bids)\b/g, "l.$1") + " LIMIT " + LIST_CSV_LIMIT, params: s.params };
  }
  // the name behind ?of= / ?with= for the chips of the list
  function listOwner(kind, key) {
    if (!HEX12L.test(key || "")) { throw new Error("bad key"); }
    return kind === "org" ? { sql: "SELECT name FROM read_parquet('orgs.parquet') WHERE org_key = '" + key + "'", params: [] }
                          : { sql: "SELECT name FROM read_parquet('buyers.parquet') WHERE buyer_key = '" + key + "'", params: [] };
  }

  return { PAGE: PAGE, SQL_ROW_LIMIT: SQL_ROW_LIMIT, CSV_ROW_LIMIT: CSV_ROW_LIMIT, COLUMNS: COLUMNS, SORTABLE: SORTABLE, FLAGS: FLAGS, GROUPS: GROUPS, TENDER_SELECT: tenderSelect, setLangSource: setLangSource,
           where: where, count: count, page: page, csv: csv, cardTender: cardTender, cardLots: cardLots, cardBids: cardBids, filterOptions: filterOptions, initQuery: initQuery, parseInit: parseInit,
           validateSelect: validateSelect, orgProfile: orgProfile, orgNetwork: orgNetwork, NET_RING1: NET_RING1, NET_RING2: NET_RING2, buyerProfile: buyerProfile, LOT_LISTS: LOT_LISTS, ORG_LISTS: ORG_LISTS, BUYER_LISTS: BUYER_LISTS, LIST_PAGE: LIST_PAGE, LIST_SORTS: LIST_SORTS, listIds: listIds, listSource: listSource, listCount: listCount, listPage: listPage, listDetail: listDetail, listCsv: listCsv, listOwner: listOwner, WINDOW_EDGES: WINDOW_EDGES, PEER_MIN_BUYER_LOTS: PEER_MIN_BUYER_LOTS, BUYER_FILES: ["buyers", "buyer_year", "org_buyer", "orgs", "buyer_lots", "peer_stats"], PROFILE_FILES: PROFILE_FILES, toCsv: toCsv, viewFromSearch: viewFromSearch, cleanView: cleanView, EXAMPLES: EXAMPLES, MAX_PAGE: MAX_PAGE };
});
