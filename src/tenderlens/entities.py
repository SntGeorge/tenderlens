"""Entity tables for the investigator pages: organisations, buyers and their links, as small Parquet files that the browser reads by Range requests.

    python -m tenderlens.entities <data dir> <out dir> [--pairs <path>]

``tenderlens.explore_parquet.build`` calls ``prepare`` and ``write_tables`` on its own connection (the lot-level tables of ``tenderlens.flags_sql`` are reused: real bid,
valid bid, winner, price drop are defined once). Files in the out dir (zstd, small row groups, sorted by the key so that min/max statistics prune the reads):

  orgs.parquet          one row per organisation (legal entity with a supplier id), key ``org_key``
  buyers.parquet        one row per buyer, key ``buyer_key``
  org_buyer.parquet     organisation x buyer, sorted by buyer_key, org_key
  org_year.parquet      organisation x year
  buyer_year.parquet    buyer x year
  org_lots.parquet      organisation x lot it bid on (the rows behind the profile numbers and the "show lots" lists), sorted by org_key, year, tid, lot_no
  drop_hist.parquet     how far below the estimate the winning price is, in fixed bins, over ALL lots with a winner in awarded tenders (the market baseline)

Bases (read this before comparing two numbers; the explorer pages must print the base next to every share):
  * participation (``n_tenders``, ``n_lots_bid``, ``n_rejected``, first/last seen, years) counts the real bids of ALL tender statuses; a real bid is not
    implausible and not a test participant (``docs/flags.md``);
  * outcomes (``n_lots_won``, ``value_won``, ``median_drop_pct_won``, every share about winning) use tenders of the status group ``awarded`` only.
    ``n_lots_bid_awarded`` is the participation in those tenders and is the only valid denominator for a share of wins: ``n_lots_won / n_lots_bid_awarded``;
  * buyer competition columns (``n_lots_one_valid_bid``, ``n_lots_all_but_one_rejected``, ``share_one_valid_bid``, ``median_drop_pct``) use awarded tenders;
    their denominator is ``n_lots_valid_awarded`` (lots with at least one valid bid);
  * money: the main currency of the data only (the most common currency of the lots), comparable lots only; never mixed currencies. ``value_won`` is the winner's price including VAT.

Masked bidders (private persons, sole traders) have no supplier id in the tables, so they get no ``org_key`` and appear in no entity table.
A buyer's top-1 share and HHI group legal entities only; lots won by masked bidders stay in the denominator (``n_lots_won``) and are never grouped.

Co-bidding pairs (``pairs``) are facts about two organisations and would read as an accusation on a public page about real data: they are written only when a path is given
(``--pairs reports/pairs.parquet``, a git-ignored file), never into the public folder.
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

from tenderlens import flags_sql as S
from tenderlens import privacy
from tenderlens.config import DEFAULT_PATH, load_config

ENTITY_ROW_GROUP = 4000
ORGS = ("org_key", "name", "name_variants", "first_seen", "last_seen", "n_tenders", "n_lots_bid", "n_lots_bid_awarded", "n_lots_won",
        "value_won", "n_buyers", "n_buyers_won", "n_rejected", "median_drop_pct_won", "years")
BUYERS = ("buyer_key", "name", "peer_group", "n_tenders", "n_lots", "value_estimate", "n_lots_valid_awarded", "n_lots_one_valid_bid",
          "n_lots_all_but_one_rejected", "share_one_valid_bid", "median_drop_pct", "median_window_days", "n_lots_won", "n_suppliers_won", "top1_share_won",
          "hhi_won", "years")
ORG_BUYER = ("org_key", "buyer_key", "n_tenders", "n_lots_bid", "n_lots_won", "value_won", "first", "last")
ORG_YEAR = ("org_key", "year", "n_tenders", "n_lots_bid", "n_lots_won", "value_won")
BUYER_YEAR = ("buyer_key", "year", "n_tenders", "n_lots", "n_lots_valid_awarded", "n_lots_one_valid_bid", "n_lots_won", "value_estimate")
ORG_LOTS = ("org_key", "year", "tid", "lot_no", "buyer_key", "awarded", "won", "rejected", "below_estimate_pct", "cpv_division")
DROP_HIST = ("bin_no", "lo", "hi", "n_lots")
# bin edges of "% below the estimate": a bin is lo <= x < hi; the first has no lower and the last no upper edge. The same edges are read by the browser from drop_hist.
DROP_EDGES = (0, 1, 2, 5, 10, 15, 20, 30, 50)
BUYER_LOTS = ("buyer_key", "year", "tid", "lot_no", "awarded", "n_valid_bids", "one_valid_bid", "all_but_one_rejected", "below_estimate_pct", "window_days", "winner_org_key", "cpv_division")
PEER_STATS = ("peer_group", "metric", "n_buyers", "n_lots", "median", "p25", "p75")
PEER_METRICS = ("share_one_valid_bid", "share_all_but_one_rejected", "median_drop_pct", "median_window_days")
PAIRS = ("a", "b", "n_joint_tenders", "n_joint_lots", "a_beat_b", "b_beat_a", "n_buyers")
# file -> (columns, sort key columns); the first sort column is the key whose min/max statistics prune the reads
ENTITY_COLUMNS = {
    "orgs": (ORGS, ("org_key",)),
    "buyers": (BUYERS, ("buyer_key",)),
    "org_buyer": (ORG_BUYER, ("buyer_key", "org_key")),
    "org_year": (ORG_YEAR, ("org_key", "year")),
    "buyer_year": (BUYER_YEAR, ("buyer_key", "year")),
    "org_lots": (ORG_LOTS, ("org_key", "year", "tid", "lot_no")),
    "drop_hist": (DROP_HIST, ("bin_no",)),
    "buyer_lots": (BUYER_LOTS, ("buyer_key", "year", "tid", "lot_no")),
    "peer_stats": (PEER_STATS, ("peer_group", "metric")),
}
ENTITY_FILES = tuple(f"{k}.parquet" for k in ENTITY_COLUMNS)


def _q(path) -> str:
    return str(path).replace("'", "''")


def _copy(con, query: str, path: Path, order: str) -> None:
    con.execute(f"COPY (SELECT * FROM ({query}) ORDER BY {order}) TO '{_q(path)}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ENTITY_ROW_GROUP})")


GROUPS = ("ministry", "agency", "municipality", "hospital", "school", "university", "utility", "other")   # buyer types of the data model
_CUR = {"main": ""}   # the main currency of the data, set by ``prepare``


def _main(col: str) -> str:
    return f"{col} IS NOT DISTINCT FROM '{_CUR['main']}'"


def _won_value(p: str = "") -> str:
    """Winner's price including VAT, main currency only, comparable lots only; rounded to 2 decimals."""
    return f"round(CAST(coalesce(sum({p}last_price) FILTER (WHERE {p}comparable AND {_main(p + 'currency')}), 0) AS DOUBLE), 2)"


# ---- keys ---------------------------------------------------------------------------------------------------------------------------------------------

def prepare(con) -> None:
    """Temp tables ``orgmap`` (supplier_id -> org_key) and ``tbuy`` (tid -> buyer_key). Needs ``tinfo`` from ``flags_sql.prepare``.
    Raises if two different organisations or buyers would share a key."""
    r = con.execute("SELECT currency FROM lots WHERE currency IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()
    _CUR["main"] = (r[0] if r else "").replace("'", "")
    ids = [r[0] for r in con.execute("SELECT DISTINCT supplier_id FROM bids WHERE supplier_id IS NOT NULL").fetchall()]
    con.execute("CREATE TEMP TABLE orgmap (supplier_id BIGINT, org_key VARCHAR)")
    rows = [(i, privacy.org_key(i)) for i in ids]
    if len({k for _, k in rows}) != len(rows):
        raise ValueError("two organisations share an org_key: the key would have to be longer")
    if rows:
        con.executemany("INSERT INTO orgmap VALUES (?, ?)", rows)
    bids = [b for (b,) in con.execute("SELECT DISTINCT bkey FROM tinfo WHERE bkey IS NOT NULL").fetchall()]
    keys = {b: privacy.buyer_key(b) for b in bids}
    if len(set(keys.values())) != len(keys):
        raise ValueError("two buyers share a buyer_key: the key would have to be longer")
    con.execute("CREATE TEMP TABLE bmap (bkey VARCHAR, buyer_key VARCHAR)")
    if keys:
        con.executemany("INSERT INTO bmap VALUES (?, ?)", sorted(keys.items()))
    con.execute("CREATE TEMP TABLE tbuy AS SELECT t.tid, m.buyer_key FROM tinfo t LEFT JOIN bmap m USING (bkey)")


# ---- names --------------------------------------------------------------------------------------------------------------------------------------------

def pick_names(con, src: str, key: str, out: str) -> None:
    """From ``src(key, lang, name, cnt, last_time, last_tid)`` (one row per key, language and spelling) create ``out`` with the chosen name per key and language.

    The rule is deterministic: the most frequent spelling; on equal frequency the spelling of the latest tender (publish time, then tid); then alphabetical."""
    con.execute(f"""CREATE TEMP TABLE {out} AS
        SELECT DISTINCT ON ({key}, lang) {key}, lang, name FROM {src}
        ORDER BY {key}, lang, cnt DESC, last_time DESC NULLS LAST, last_tid DESC, name""")


# ---- tables -------------------------------------------------------------------------------------------------------------------------------------------

def _base(con) -> None:
    con.execute("""CREATE TEMP TABLE eb AS
        SELECT b.tid, b.lot_no, om.org_key, b.supplier_name, coalesce(b.rejected, FALSE) AS rej, b.place,
               ti.publish_time, tb.buyer_key, (ti.grp = 'awarded') AS awarded, CAST(coalesce(year(ti.publish_time), 0) AS SMALLINT) AS year
        FROM bj b JOIN orgmap om USING (supplier_id) JOIN tinfo ti USING (tid) LEFT JOIN tbuy tb USING (tid)
        WHERE NOT b.excluded""")
    con.execute("""CREATE TEMP TABLE elot AS
        SELECT org_key, tid, lot_no, any_value(buyer_key) AS buyer_key, any_value(awarded) AS awarded, any_value(year) AS year, any_value(publish_time) AS publish_time,
               bool_or(rej) AS rej, min(place) AS place
        FROM eb GROUP BY org_key, tid, lot_no""")
    con.execute("""CREATE TEMP TABLE ew AS
        SELECT DISTINCT ON (b.tid, b.lot_no) b.tid, b.lot_no, om.org_key, b.last_price, b.currency, b.comparable, b.estimated_price AS est, ti.grp, tb.buyer_key,
               CAST(coalesce(year(ti.publish_time), 0) AS SMALLINT) AS year
        FROM bj b LEFT JOIN orgmap om USING (supplier_id) JOIN tinfo ti USING (tid) LEFT JOIN tbuy tb USING (tid)
        WHERE NOT b.excluded AND NOT b.rejected AND b.place = 1 ORDER BY b.tid, b.lot_no, b.row_no""")


def _names(con) -> None:
    con.execute("""CREATE TEMP TABLE ename AS SELECT org_key, 'en' AS lang, supplier_name AS name, count(*) AS cnt, max(publish_time) AS last_time, max(tid) AS last_tid
                   FROM eb WHERE supplier_name IS NOT NULL AND trim(supplier_name) <> '' GROUP BY org_key, supplier_name""")
    pick_names(con, "ename", "org_key", "ename_pick")
    con.execute("""CREATE TEMP TABLE bname_pick AS SELECT DISTINCT tb.buyer_key, 'en' AS lang, ti.bname AS name, ti.btype
                   FROM tbuy tb JOIN tinfo ti USING (tid) WHERE tb.buyer_key IS NOT NULL""")


def drop_bins() -> list[tuple]:
    """[(lo, hi)] for the "% below the estimate" bins; None = open end (SQL NULL)."""
    e = list(DROP_EDGES)
    return [("NULL", e[0])] + [(a, b) for a, b in zip(e, e[1:])] + [(e[-1], "NULL")]


def write_tables(con, out_dir: str | Path, cfg: dict, pairs_path: str | Path | None = None) -> dict:
    """Write the five public entity files (and the private pairs file when ``pairs_path`` is given). ``prepare``, the flags_sql lot tables and
    ``xlotf`` (explorer lot table) must exist."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    _base(con)
    _names(con)
    est_main = f"round(CAST(coalesce(sum(est) FILTER (WHERE {_main('cur')}), 0) AS DOUBLE), 2)"

    _copy(con, f"""
        WITH a AS (SELECT org_key, count(DISTINCT tid) AS n_tenders, count(*) AS n_lots_bid, count(*) FILTER (WHERE awarded) AS n_lots_bid_awarded,
                          count(*) FILTER (WHERE rej) AS n_rejected, count(DISTINCT buyer_key) AS n_buyers, CAST(min(publish_time) AS DATE) AS first_seen,
                          CAST(max(publish_time) AS DATE) AS last_seen, list_sort(list(DISTINCT year) FILTER (WHERE year > 0)) AS years
                   FROM elot GROUP BY org_key),
             w AS (SELECT e.org_key, count(*) AS n_lots_won, {_won_value("e.")} AS value_won, count(DISTINCT e.buyer_key) AS n_buyers_won,
                          round(CAST(median(l.drop_pct) FILTER (WHERE l.has_drop) AS DOUBLE), 2) AS median_drop_pct_won
                   FROM ew e LEFT JOIN lotf l USING (tid, lot_no) WHERE e.grp = 'awarded' AND e.org_key IS NOT NULL GROUP BY e.org_key),
             v AS (SELECT org_key, list(name ORDER BY cnt DESC, last_time DESC NULLS LAST, name) AS name_variants FROM ename WHERE lang = 'en' GROUP BY org_key)
        SELECT a.org_key, en.name AS name, coalesce(v.name_variants, []::VARCHAR[]) AS name_variants, a.first_seen, a.last_seen,
               CAST(a.n_tenders AS INTEGER) AS n_tenders, CAST(a.n_lots_bid AS INTEGER) AS n_lots_bid, CAST(a.n_lots_bid_awarded AS INTEGER) AS n_lots_bid_awarded,
               CAST(coalesce(w.n_lots_won, 0) AS INTEGER) AS n_lots_won, coalesce(w.value_won, 0) AS value_won, CAST(a.n_buyers AS INTEGER) AS n_buyers,
               CAST(coalesce(w.n_buyers_won, 0) AS INTEGER) AS n_buyers_won, CAST(a.n_rejected AS INTEGER) AS n_rejected, w.median_drop_pct_won,
               coalesce(a.years, []::SMALLINT[]) AS years
        FROM a LEFT JOIN w USING (org_key) LEFT JOIN v USING (org_key)
        LEFT JOIN ename_pick en ON en.org_key = a.org_key AND en.lang = 'en'""", out / "orgs.parquet", "org_key")

    con.execute("CREATE TEMP TABLE bgroup AS SELECT DISTINCT buyer_key, btype AS peer_group FROM bname_pick")
    con.execute("""CREATE TEMP TABLE blot AS
        SELECT tb.buyer_key, x.tid, x.lot_no, x.est, x.cur, x.n_valid, x.all_but_one_rejected AS elim, (ti.grp = 'awarded') AS awarded, f.drop_pct, f.has_drop, x.cpv2,
               CASE WHEN ti.bid_end_time IS NOT NULL AND ti.publish_time IS NOT NULL THEN round(CAST(epoch(ti.bid_end_time - ti.publish_time) / 86400.0 AS DOUBLE), 2) END AS window_days,
               CAST(coalesce(year(ti.publish_time), 0) AS SMALLINT) AS year
        FROM xlotf x JOIN tbuy tb USING (tid) JOIN tinfo ti USING (tid) LEFT JOIN lotf f USING (tid, lot_no) WHERE tb.buyer_key IS NOT NULL""")
    con.execute("""CREATE TEMP TABLE bwin AS
        SELECT buyer_key, org_key, count(*) AS n FROM ew WHERE grp = 'awarded' AND buyer_key IS NOT NULL GROUP BY buyer_key, org_key""")
    _copy(con, f"""
        WITH t AS (SELECT tb.buyer_key, count(*) AS n_tenders,
                          list_sort(list(DISTINCT CAST(year(ti.publish_time) AS SMALLINT)) FILTER (WHERE ti.publish_time IS NOT NULL)) AS years,
                          round(CAST(median(epoch(ti.bid_end_time - ti.publish_time) / 86400.0) FILTER (WHERE ti.grp = 'awarded' AND ti.bid_end_time IS NOT NULL
                                AND ti.publish_time IS NOT NULL) AS DOUBLE), 2) AS median_window_days
                   FROM tbuy tb JOIN tinfo ti USING (tid) WHERE tb.buyer_key IS NOT NULL GROUP BY tb.buyer_key),
             l AS (SELECT buyer_key, count(*) AS n_lots, {est_main} AS value_estimate,
                          count(*) FILTER (WHERE awarded AND n_valid >= 1) AS n_lots_valid_awarded, count(*) FILTER (WHERE awarded AND n_valid = 1) AS n_lots_one_valid_bid,
                          count(*) FILTER (WHERE awarded AND elim) AS n_lots_all_but_one_rejected,
                          round(CAST(median(drop_pct) FILTER (WHERE awarded AND has_drop) AS DOUBLE), 2) AS median_drop_pct
                   FROM blot GROUP BY buyer_key),
             s AS (SELECT buyer_key, sum(n) AS n_won, count(*) FILTER (WHERE org_key IS NOT NULL) AS n_suppliers_won, max(n) FILTER (WHERE org_key IS NOT NULL) AS top1,
                          sum(n * n) FILTER (WHERE org_key IS NOT NULL) AS sq FROM bwin GROUP BY buyer_key)
        SELECT t.buyer_key, en.name AS name, coalesce(bg.peer_group, 'other') AS peer_group, CAST(t.n_tenders AS INTEGER) AS n_tenders,
               CAST(coalesce(l.n_lots, 0) AS INTEGER) AS n_lots, coalesce(l.value_estimate, 0) AS value_estimate,
               CAST(coalesce(l.n_lots_valid_awarded, 0) AS INTEGER) AS n_lots_valid_awarded, CAST(coalesce(l.n_lots_one_valid_bid, 0) AS INTEGER) AS n_lots_one_valid_bid,
               CAST(coalesce(l.n_lots_all_but_one_rejected, 0) AS INTEGER) AS n_lots_all_but_one_rejected,
               CASE WHEN l.n_lots_valid_awarded > 0 THEN round(CAST(l.n_lots_one_valid_bid AS DOUBLE) / l.n_lots_valid_awarded, 4) END AS share_one_valid_bid,
               l.median_drop_pct, t.median_window_days, CAST(coalesce(s.n_won, 0) AS INTEGER) AS n_lots_won, CAST(coalesce(s.n_suppliers_won, 0) AS INTEGER) AS n_suppliers_won,
               CASE WHEN s.n_won > 0 AND s.top1 IS NOT NULL THEN round(CAST(s.top1 AS DOUBLE) / s.n_won, 4) END AS top1_share_won,
               CASE WHEN s.n_won > 0 THEN round(coalesce(CAST(s.sq AS DOUBLE), 0) / (CAST(s.n_won AS DOUBLE) * s.n_won), 4) END AS hhi_won,
               coalesce(t.years, []::SMALLINT[]) AS years
        FROM t LEFT JOIN l USING (buyer_key) LEFT JOIN s USING (buyer_key) LEFT JOIN bgroup bg ON bg.buyer_key = t.buyer_key
        LEFT JOIN bname_pick en ON en.buyer_key = t.buyer_key AND en.lang = 'en'""", out / "buyers.parquet", "buyer_key")

    pg = cfg["peer_groups"]
    bq = _q(out / "buyers.parquet")
    metric_sql = " UNION ALL ".join(
        f"""SELECT peer_group, '{m}' AS metric, count(*) AS n_buyers, sum(n_lots) AS n_lots, round(median(v), 4) AS median, round(quantile_cont(v, 0.25), 4) AS p25, round(quantile_cont(v, 0.75), 4) AS p75
            FROM (SELECT peer_group, n_lots, {expr} AS v FROM read_parquet('{bq}') WHERE peer_group != 'other' AND n_lots_valid_awarded >= {int(pg["min_buyer_lots"])}) WHERE v IS NOT NULL GROUP BY peer_group"""
        for m, expr in (("share_one_valid_bid", "share_one_valid_bid"), ("share_all_but_one_rejected", "CAST(n_lots_all_but_one_rejected AS DOUBLE) / n_lots_valid_awarded"),
                        ("median_drop_pct", "median_drop_pct"), ("median_window_days", "median_window_days")))
    _copy(con, f"""SELECT peer_group, metric, CAST(n_buyers AS INTEGER) AS n_buyers, CAST(n_lots AS INTEGER) AS n_lots, median, p25, p75 FROM ({metric_sql})
                   WHERE n_buyers >= {int(pg["min_buyers"])} AND n_lots >= {int(pg["min_lots"])}""", out / "peer_stats.parquet", "peer_group, metric")
    _copy(con, """
        WITH w AS (SELECT tid, lot_no, min(org_key) AS org_key FROM ew WHERE grp = 'awarded' GROUP BY tid, lot_no)
        SELECT b.buyer_key, b.year, CAST(b.tid AS INTEGER) AS tid, CAST(b.lot_no AS SMALLINT) AS lot_no, b.awarded, CAST(b.n_valid AS SMALLINT) AS n_valid_bids,
               (b.awarded AND b.n_valid = 1) AS one_valid_bid, (b.awarded AND b.elim) AS all_but_one_rejected,
               CASE WHEN b.awarded AND b.has_drop THEN round(CAST(b.drop_pct AS DOUBLE), 2) END AS below_estimate_pct, b.window_days,
               CASE WHEN b.awarded THEN w.org_key END AS winner_org_key, b.cpv2 AS cpv_division
        FROM blot b LEFT JOIN w ON w.tid = b.tid AND w.lot_no = b.lot_no""", out / "buyer_lots.parquet", "buyer_key, year, tid, lot_no")

    _copy(con, f"""
        WITH a AS (SELECT org_key, buyer_key, count(DISTINCT tid) AS n_tenders, count(*) AS n_lots_bid, CAST(min(publish_time) AS DATE) AS d1, CAST(max(publish_time) AS DATE) AS d2
                   FROM elot WHERE buyer_key IS NOT NULL GROUP BY org_key, buyer_key),
             w AS (SELECT e.org_key, e.buyer_key, count(*) AS n_lots_won, {_won_value("e.")} AS value_won FROM ew e
                   WHERE e.grp = 'awarded' AND e.org_key IS NOT NULL AND e.buyer_key IS NOT NULL GROUP BY e.org_key, e.buyer_key)
        SELECT a.org_key, a.buyer_key, CAST(a.n_tenders AS INTEGER) AS n_tenders, CAST(a.n_lots_bid AS INTEGER) AS n_lots_bid, CAST(coalesce(w.n_lots_won, 0) AS INTEGER) AS n_lots_won,
               coalesce(w.value_won, 0) AS value_won, a.d1 AS "first", a.d2 AS "last" FROM a LEFT JOIN w USING (org_key, buyer_key)""", out / "org_buyer.parquet", "buyer_key, org_key")

    _copy(con, f"""
        WITH a AS (SELECT org_key, year, count(DISTINCT tid) AS n_tenders, count(*) AS n_lots_bid FROM elot GROUP BY org_key, year),
             w AS (SELECT e.org_key, e.year, count(*) AS n_lots_won, {_won_value("e.")} AS value_won FROM ew e WHERE e.grp = 'awarded' AND e.org_key IS NOT NULL GROUP BY e.org_key, e.year)
        SELECT a.org_key, a.year, CAST(a.n_tenders AS INTEGER) AS n_tenders, CAST(a.n_lots_bid AS INTEGER) AS n_lots_bid, CAST(coalesce(w.n_lots_won, 0) AS INTEGER) AS n_lots_won,
               coalesce(w.value_won, 0) AS value_won FROM a LEFT JOIN w USING (org_key, year)""", out / "org_year.parquet", "org_key, year")

    _copy(con, f"""
        WITH t AS (SELECT tb.buyer_key, CAST(coalesce(year(ti.publish_time), 0) AS SMALLINT) AS year, count(*) AS n_tenders FROM tbuy tb JOIN tinfo ti USING (tid)
                   WHERE tb.buyer_key IS NOT NULL GROUP BY 1, 2),
             l AS (SELECT buyer_key, year, count(*) AS n_lots, {est_main} AS value_estimate, count(*) FILTER (WHERE awarded AND n_valid >= 1) AS n_lots_valid_awarded,
                          count(*) FILTER (WHERE awarded AND n_valid = 1) AS n_lots_one_valid_bid FROM blot GROUP BY buyer_key, year),
             w AS (SELECT buyer_key, year, count(*) AS n_lots_won FROM ew WHERE grp = 'awarded' AND buyer_key IS NOT NULL GROUP BY buyer_key, year)
        SELECT t.buyer_key, t.year, CAST(t.n_tenders AS INTEGER) AS n_tenders, CAST(coalesce(l.n_lots, 0) AS INTEGER) AS n_lots,
               CAST(coalesce(l.n_lots_valid_awarded, 0) AS INTEGER) AS n_lots_valid_awarded, CAST(coalesce(l.n_lots_one_valid_bid, 0) AS INTEGER) AS n_lots_one_valid_bid,
               CAST(coalesce(w.n_lots_won, 0) AS INTEGER) AS n_lots_won, coalesce(l.value_estimate, 0) AS value_estimate
        FROM t LEFT JOIN l USING (buyer_key, year) LEFT JOIN w USING (buyer_key, year)""", out / "buyer_year.parquet", "buyer_key, year")

    # below_estimate_pct: the same formula as the lot card (bids.below_estimate_pct): (estimate - winning price) * 100 / estimate, comparable lots only
    below = "CASE WHEN w.comparable THEN round(CAST((w.est - w.last_price) * 100 / w.est AS DOUBLE), 2) END"
    _copy(con, f"""
        SELECT l.org_key, l.year, CAST(l.tid AS INTEGER) AS tid, CAST(l.lot_no AS SMALLINT) AS lot_no, l.buyer_key, coalesce(l.awarded, FALSE) AS awarded,
               (w.org_key IS NOT NULL AND w.grp = 'awarded') AS won, coalesce(l.rej, FALSE) AS rejected,
               CASE WHEN w.org_key IS NOT NULL AND w.grp = 'awarded' THEN {below} END AS below_estimate_pct, x.cpv2 AS cpv_division
        FROM elot l LEFT JOIN ew w ON w.tid = l.tid AND w.lot_no = l.lot_no AND w.org_key = l.org_key LEFT JOIN xlotf x ON x.tid = l.tid AND x.lot_no = l.lot_no""",
          out / "org_lots.parquet", "org_key, year, tid, lot_no")
    _copy(con, f"""
        WITH e AS (SELECT * FROM (VALUES {", ".join(f"({i}, {lo}, {hi})" for i, (lo, hi) in enumerate(drop_bins()))}) AS v(bin_no, lo, hi)),
             p AS (SELECT {below} AS pct FROM ew w WHERE w.grp = 'awarded' AND w.comparable)
        SELECT CAST(e.bin_no AS SMALLINT) AS bin_no, CAST(e.lo AS DOUBLE) AS lo, CAST(e.hi AS DOUBLE) AS hi, CAST(count(p.pct) AS INTEGER) AS n_lots
        FROM e LEFT JOIN p ON (e.lo IS NULL OR p.pct >= e.lo) AND (e.hi IS NULL OR p.pct < e.hi) GROUP BY e.bin_no, e.lo, e.hi""", out / "drop_hist.parquet", "bin_no")

    if pairs_path is not None:
        write_pairs(con, pairs_path, cfg)
    counts = {k: con.execute(f"SELECT count(*) FROM read_parquet('{_q(out / (k + '.parquet'))}')").fetchone()[0] for k in ENTITY_COLUMNS}
    return {"rows": counts, "bytes": {f: (out / f).stat().st_size for f in ENTITY_FILES}}


def write_pairs(con, path: str | Path, cfg: dict) -> int:
    """Private file: facts about pairs of organisations that met in at least ``entities.pairs_min_joint_tenders`` tenders (tenders with more than
    ``pairs_max_participants`` organisations are skipped: pairs grow quadratically). No lift, no score, no flag: only counts."""
    lo, mx = int(cfg["entities"]["pairs_min_joint_tenders"]), int(cfg["entities"]["pairs_max_participants"])
    con.execute(f"""CREATE TEMP TABLE ptp AS SELECT DISTINCT tid, org_key FROM elot WHERE tid IN
                    (SELECT tid FROM (SELECT tid, count(DISTINCT org_key) AS n FROM elot GROUP BY tid) WHERE n <= {mx})""")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"""COPY (
        WITH jt AS (SELECT a.org_key AS a, b.org_key AS b, count(*) AS n_joint_tenders FROM ptp a JOIN ptp b ON a.tid = b.tid AND a.org_key < b.org_key
                    GROUP BY 1, 2 HAVING count(*) >= {lo}),
             jl AS (SELECT x.org_key AS a, y.org_key AS b, count(*) AS n_joint_lots,
                           count(*) FILTER (WHERE NOT x.rej AND NOT y.rej AND x.place < y.place) AS a_beat_b,
                           count(*) FILTER (WHERE NOT x.rej AND NOT y.rej AND y.place < x.place) AS b_beat_a,
                           count(DISTINCT x.buyer_key) AS n_buyers
                    FROM elot x JOIN elot y ON x.tid = y.tid AND x.lot_no = y.lot_no AND x.org_key < y.org_key
                    WHERE x.tid IN (SELECT tid FROM ptp) GROUP BY 1, 2)
        SELECT jt.a, jt.b, CAST(jt.n_joint_tenders AS INTEGER) AS n_joint_tenders, CAST(jl.n_joint_lots AS INTEGER) AS n_joint_lots, CAST(jl.a_beat_b AS INTEGER) AS a_beat_b,
               CAST(jl.b_beat_a AS INTEGER) AS b_beat_a, CAST(jl.n_buyers AS INTEGER) AS n_buyers
        FROM jt JOIN jl USING (a, b) ORDER BY jt.a, jt.b) TO '{_q(p)}' (FORMAT parquet, COMPRESSION zstd)""")
    return con.execute(f"SELECT count(*) FROM read_parquet('{_q(p)}')").fetchone()[0]


# ---- checks -------------------------------------------------------------------------------------------------------------------------------------------

def check(explore_dir: str | Path, org_names_exempt: set[str] | None = None) -> list[str]:
    """Problems in the finished entity files: missing, other columns than documented, rows not sorted by the key, a verdict-like column name, a key that is
    not 12 hex characters, an organisation name that looks like a private person or sole trader or is the mask text."""
    from tenderlens.explore_parquet import JUDGEMENT_WORDS

    d, problems, exempt = Path(explore_dir), [], org_names_exempt or set()
    con = duckdb.connect()
    try:
        for kind, (cols, order) in ENTITY_COLUMNS.items():
            p = d / f"{kind}.parquet"
            if not p.exists():
                problems.append(f"{p.name}: missing")
                continue
            q = _q(p)
            try:
                got = tuple(r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{q}')").fetchall())
            except duckdb.Error as e:
                problems.append(f"{p.name}: {e}")
                continue
            if got != cols:
                problems.append(f"{p.name}: columns {list(got)} differ from the documented {list(cols)}")
                continue
            for w in JUDGEMENT_WORDS:
                hit = [c for c in got if w in c]
                if hit:
                    problems.append(f"{p.name}: column names with a judgement word {w!r}: {hit}")
            ocols = ", ".join(order)
            bad = con.execute(f"""SELECT count(*) FROM (SELECT ({ocols}) AS k, lag(({ocols})) OVER (ORDER BY rn) AS prev
                                  FROM (SELECT *, file_row_number AS rn FROM read_parquet('{q}', file_row_number = true))) WHERE prev IS NOT NULL AND k < prev""").fetchone()[0]
            if bad:
                problems.append(f"{p.name}: {bad} rows are not sorted by {ocols}")
            for kc in [c for c in order if c.endswith("_key")]:
                n = con.execute(f"SELECT count(*) FROM read_parquet('{q}') WHERE {kc} IS NULL OR NOT regexp_full_match({kc}, '[0-9a-f]{{12}}')").fetchone()[0]
                if n:
                    problems.append(f"{p.name}: {n} values of {kc} are not 12 hex characters")
        p = d / "orgs.parquet"
        if p.exists() and not any(x.startswith("orgs.parquet:") for x in problems):
            q = _q(p)
            for c in ("name",):
                names = [r[0] for r in con.execute(f"SELECT DISTINCT {c} FROM read_parquet('{q}') WHERE {c} IS NOT NULL").fetchall()]
                if any(n in privacy.MASKED_NAMES for n in names):
                    problems.append(f"orgs.parquet: {c} shows a mask placeholder: a masked bidder has no organisation profile")
                if sum(1 for n in names if privacy.mask_reason(n, None, False) == "person"):
                    problems.append(f"orgs.parquet: {c} has names that look like private persons or sole traders")
                if c == "name":
                    nf = [n for n in names if privacy.mask_reason(n) == "no_legal_form" and n not in exempt]
                    if nf:
                        problems.append(f"orgs.parquet: {len(nf)} organisation names show no legal form and are not listed as organisations (strict rule)")
            variants = {v for (vs,) in con.execute(f"SELECT name_variants FROM read_parquet('{q}')").fetchall() for v in (vs or [])}
            if sum(1 for n in variants if privacy.mask_reason(n, None, False) == "person"):
                problems.append("orgs.parquet: name_variants has names that look like private persons or sole traders")
        if not any(x.startswith(("orgs.parquet", "org_lots.parquet")) for x in problems) and (d / "orgs.parquet").exists() and (d / "org_lots.parquet").exists():
            n = con.execute(f"""SELECT count(*) FROM (SELECT o.org_key, o.n_lots_bid, o.n_lots_won, o.n_lots_bid_awarded, o.n_rejected, count(l.tid) n, count(*) FILTER (l.won) w,
                                count(*) FILTER (l.awarded) a, count(*) FILTER (l.rejected) r
                                FROM read_parquet('{_q(d / "orgs.parquet")}') o LEFT JOIN read_parquet('{_q(d / "org_lots.parquet")}') l USING (org_key) GROUP BY ALL)
                                WHERE n != n_lots_bid OR w != n_lots_won OR a != n_lots_bid_awarded OR r != n_rejected""").fetchone()[0]
            if n:
                problems.append(f"org_lots.parquet: the rows of {n} organisations do not add up to the totals in orgs.parquet")
            n = con.execute(f"SELECT count(*) FROM read_parquet('{_q(d / 'org_lots.parquet')}') l ANTI JOIN read_parquet('{_q(d / 'orgs.parquet')}') o USING (org_key)").fetchone()[0]
            if n:
                problems.append(f"org_lots.parquet: {n} rows belong to an organisation without a profile")
        if not any(x.startswith(("buyers.parquet", "buyer_lots.parquet")) for x in problems) and (d / "buyers.parquet").exists() and (d / "buyer_lots.parquet").exists():
            n = con.execute(f"""SELECT count(*) FROM (SELECT b.buyer_key, b.n_lots, b.n_lots_one_valid_bid, b.n_lots_all_but_one_rejected, count(l.tid) n, count(*) FILTER (l.one_valid_bid) o,
                                count(*) FILTER (l.all_but_one_rejected) r
                                FROM read_parquet('{_q(d / "buyers.parquet")}') b LEFT JOIN read_parquet('{_q(d / "buyer_lots.parquet")}') l USING (buyer_key) GROUP BY ALL)
                                WHERE n != n_lots OR o != n_lots_one_valid_bid OR r != n_lots_all_but_one_rejected""").fetchone()[0]
            if n:
                problems.append(f"buyer_lots.parquet: the rows of {n} buyers do not add up to the totals in buyers.parquet")
            bad = con.execute(f"SELECT DISTINCT peer_group FROM read_parquet('{_q(d / 'buyers.parquet')}')").fetchall()
            unknown = sorted(g for (g,) in bad if g not in GROUPS)
            if unknown:
                problems.append(f"buyers.parquet: unknown peer_group {unknown}")
    finally:
        con.close()
    return problems


def lot_tables(con) -> None:
    """``xlot`` and ``xlotf`` (the explorer's lot tables) for the stand-alone run; ``explore_parquet.build`` has made its own already."""
    con.execute("""CREATE TEMP TABLE xlot AS
        SELECT l.tid, l.lot_no, l.estimated_price AS est, l.currency AS cur FROM lots l""")
    con.execute("""CREATE TEMP TABLE xlotf AS
        SELECT x.*, coalesce(left(nullif(trim(l.cpv), ''), 2), '--') AS cpv2, coalesce(f.n_valid, 0) AS n_valid, coalesce(f.elim, FALSE) AS all_but_one_rejected
        FROM xlot x LEFT JOIN lots l USING (tid, lot_no) LEFT JOIN lotf f USING (tid, lot_no)""")


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    pairs = None
    if "--pairs" in a:
        i = a.index("--pairs")
        pairs = a[i + 1]
        a = a[:i] + a[i + 2:]
    if len(a) != 2:
        print(__doc__)
        return 2
    cfg = load_config(DEFAULT_PATH)
    con = S.connect(a[0])
    try:
        S.prepare(con, cfg)
        lot_tables(con)
        prepare(con)
        res = write_tables(con, a[1], cfg, pairs)
    finally:
        con.close()
    print(", ".join(f"{f}: {res['rows'][f.split('.')[0]]} rows, {b / 1e6:.2f} MB" for f, b in res["bytes"].items()) + f"; {sum(res['bytes'].values()) / 1e6:.2f} MB in all")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
