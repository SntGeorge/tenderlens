"""Pattern engine: recurring constellations of facts that are a reason to look closer, never a verdict.

    python -m tenderlens.patterns <data dir> [--out reports] [--only P1,P2] [--perms 100] [--site DIR]
    python -m tenderlens.patterns --site-only [site/data]      # site/data/indicators.json from the reports/patterns_summary.json

Writes
  ``<out>/patterns_summary.json`` and ``.md``   public:    per pattern the threshold, the number of hits and of entities, counts of the evidence lots by
                                              year, procurement type and buyer peer group, the distribution the threshold was chosen from and, where
                                              there is a null model, observed vs expected under random outcomes. No names, no ids, no lot ids.
  ``<out>/pattern_hits_<P>.parquet``           git-ignored: the named hits (who, with whom, which lots). Legal entities only: a masked bidder
                                              (private person, sole trader) has no supplier id in the tables and can never be part of a hit.
  ``<out>/pattern_entities.parquet``          git-ignored: one row per organisation and buyer with every pattern it is part of (composite view).

Formulas, thresholds, why these thresholds, null models and caveats: ``docs/patterns.md``. Thresholds: ``config/flags.json`` key ``patterns``.
Definitions reused from ``tenderlens.flags_sql``: real bid (not a test participant, not implausible), valid bid (real, not rejected), winner (valid, place 1),
awarded tenders (status group ``awarded``), price basis (estimate vs price including VAT; ranking by value excluding VAT).
Money: amounts are summed only in the main currency of the data (the most common currency of the lots); lots in other currencies are left out.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from tenderlens import flags_sql as S
from tenderlens.config import DEFAULT_PATH, load_config

PATTERNS: dict[str, dict] = {}   # id -> {"name", "fn"}
QUANTILES = (0.5, 0.75, 0.9, 0.95, 0.99)


def pattern(pid: str, name: str):
    def deco(fn):
        PATTERNS[pid] = {"name": name, "fn": fn}
        return fn
    return deco


# ---- shared tables --------------------------------------------------------------------------------------------------------------------------------

def main_currency(con) -> str:
    """The most common currency of the lots: money is only summed in it."""
    r = con.execute("SELECT currency FROM lots WHERE currency IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()
    return (r[0] if r else "").replace("'", "")


def base_tables(con, cfg) -> None:
    """``pb``: real bids of legal entities in awarded tenders (one row per bid) with the lot's buyer, year, type and peer group; ``pg``: buyer -> peer group
    (the buyer type given with the data); ``won``: winners (legal entities) of lots of awarded tenders."""
    S.prepare(con, cfg)
    con.execute("CREATE TEMP TABLE pg AS SELECT DISTINCT bkey, bkey AS buyer_key, btype AS peer_group FROM tinfo")
    con.execute("""CREATE TEMP TABLE tlot AS
        SELECT t.tid, t.bkey, coalesce(g.peer_group, 'other') AS peer_group, CAST(year(t.publish_time) AS INTEGER) AS yr, t.publish_time, t.code,
               coalesce(tt.procurement_type, '') AS ptype, t.grp
        FROM tinfo t JOIN tenders tt USING (tid) LEFT JOIN pg g ON g.bkey = t.bkey""")
    con.execute("""CREATE TEMP TABLE pb AS
        SELECT b.tid, b.lot_no, b.supplier_id AS sid, b.place, b.rejected, b.first_value, b.first_vat_pct, b.last_value, b.last_price, b.currency, b.comparable,
               b.estimated_price AS est, b.row_no, l.bkey, l.peer_group, l.yr, l.ptype, l.publish_time
        FROM bj b JOIN tlot l USING (tid)
        WHERE l.grp = 'awarded' AND NOT b.excluded AND b.supplier_id IS NOT NULL""")
    con.execute("""CREATE TEMP TABLE won AS
        SELECT w.tid, w.lot_no, w.supplier_id AS sid, l.bkey, l.peer_group, l.yr, l.ptype, l.publish_time
        FROM winner w JOIN tlot l USING (tid) WHERE l.grp = 'awarded' AND w.supplier_id IS NOT NULL""")
    con.execute("""CREATE TEMP TABLE sname AS SELECT supplier_id AS sid, arg_max(supplier_name, tid * 100000 + row_no) AS name
                   FROM bids WHERE supplier_id IS NOT NULL GROUP BY supplier_id""")
    con.execute("CREATE TEMP TABLE bname AS SELECT bkey, arg_max(bname, tid) AS name FROM tinfo GROUP BY bkey")


def quantiles(con, sql: str) -> dict:
    """Quantiles and count of the single column returned by ``sql``."""
    qs = ", ".join(f"quantile_cont(v, {q})" for q in QUANTILES)
    r = con.execute(f"SELECT count(v), {qs} FROM ({sql}) x(v)").fetchone()
    return {"n": r[0], **{f"p{int(q * 100)}": (None if v is None else round(float(v), 4)) for q, v in zip(QUANTILES, r[1:])}}


def breakdown(con, evidence_table: str) -> dict:
    """Counts of distinct evidence lots (``evidence_table(tid, lot_no)``) by year, procurement type and peer group: aggregates, no names."""
    out = {"evidence_lots": con.execute(f"SELECT count(*) FROM (SELECT DISTINCT tid, lot_no FROM {evidence_table})").fetchone()[0]}
    for key, col in (("by_year", "yr"), ("by_type", "ptype"), ("by_peer_group", "peer_group")):
        out[key] = {str(k): n for k, n in con.execute(f"""SELECT l.{col}, count(*) FROM (SELECT DISTINCT tid, lot_no FROM {evidence_table}) e
                                                          JOIN tlot l USING (tid) GROUP BY 1 ORDER BY 1""").fetchall()}
    return out


def null_band(observed: int, sims: list[int]) -> dict:
    s = sorted(sims)
    lo, hi = s[int(0.025 * (len(s) - 1))], s[int(round(0.975 * (len(s) - 1)))]
    mean = sum(s) / len(s)
    return {"observed": observed, "expected_mean": round(mean, 1), "band95": [lo, hi], "permutations": len(s),
            "distinguishable_from_chance": not (lo <= observed <= hi)}


def write_hits(con, sql: str, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    con.execute(f"COPY ({sql}) TO '{str(tmp).replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    tmp.replace(path)
    return con.execute(f"SELECT count(*) FROM read_parquet('{str(path).replace(chr(39), chr(39) * 2)}')").fetchone()[0]


# ---- patterns ----------------------------------------------------------------------------------------------------------------------------------

def pair_tables(con, cfg) -> None:
    """``p1_bids`` (bids of lots with 2..pairs_max_participants organisations), ``p1_joint`` (one row per pair and joint lot, a < b, who is ahead) and
    ``p1_pairs`` (per pair: joint lots, tenders, buyers, how often each is ahead). Built once, shared by P1, P3, P9."""
    if con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'p1_pairs'").fetchone()[0]:
        return
    maxp = int(cfg["entities"]["pairs_max_participants"])
    con.execute(f"""CREATE TEMP TABLE p1_bids AS SELECT * FROM pb WHERE (tid, lot_no) IN (SELECT tid, lot_no FROM pb GROUP BY 1, 2 HAVING count(*) BETWEEN 2 AND {maxp})""")
    con.execute("""CREATE TEMP TABLE p1_joint AS
        SELECT a.tid, a.lot_no, a.sid AS a, b.sid AS b, a.bkey,
               (NOT a.rejected AND (b.rejected OR a.place < b.place)) AS a_ahead, (NOT b.rejected AND (a.rejected OR b.place < a.place)) AS b_ahead,
               a.rejected AS a_rej, b.rejected AS b_rej
        FROM p1_bids a JOIN p1_bids b ON a.tid = b.tid AND a.lot_no = b.lot_no AND a.sid < b.sid""")
    con.execute("""CREATE TEMP TABLE p1_pairs AS
        SELECT a, b, count(*) AS n_joint_lots, count(DISTINCT tid) AS n_joint_tenders, count(DISTINCT bkey) AS n_buyers,
               count(*) FILTER (WHERE a_ahead) AS a_ahead, count(*) FILTER (WHERE b_ahead) AS b_ahead,
               count(*) FILTER (WHERE a_ahead AND b_rej) AS a_ahead_b_rejected, count(*) FILTER (WHERE b_ahead AND a_rej) AS b_ahead_a_rejected
        FROM p1_joint GROUP BY a, b""")


@pattern("P1", "dominant pair")
def p1(con, cfg, out: Path, perms: int) -> dict:
    """Two organisations meet in many lots and one of them comes out ahead in almost all lots where one of them comes out ahead.

    ``a`` is ahead of ``b`` in a lot: ``a`` is valid and (``b`` is rejected or ``a`` has the better place). Decided lots: one of the two is ahead."""
    c = cfg["patterns"]["P1"]
    pair_tables(con, cfg)
    nl, nt, nd, s = int(c["min_joint_lots"]), int(c["min_joint_tenders"]), int(c["min_decided_lots"]), float(c["min_share"])
    cand = f"n_joint_lots >= {nl} AND n_joint_tenders >= {nt} AND a_ahead + b_ahead >= {nd}"
    share = "greatest(a_ahead, b_ahead) / (a_ahead + b_ahead)"
    dist = {"pairs_meeting": con.execute("SELECT count(*) FROM p1_pairs").fetchone()[0],
            "pairs_eligible": con.execute(f"SELECT count(*) FROM p1_pairs WHERE {cand}").fetchone()[0],
            "share_of_leader_in_eligible_pairs": quantiles(con, f"SELECT {share} FROM p1_pairs WHERE {cand}"),
            "eligible_pairs_at_share": {str(x): con.execute(f"SELECT count(*) FROM p1_pairs WHERE {cand} AND {share} >= {x}").fetchone()[0]
                                        for x in (0.7, 0.8, 0.9, 0.95, 1.0)}}
    hit = f"{cand} AND {share} >= {s}"
    con.execute(f"""CREATE TEMP TABLE p1_hits AS SELECT CASE WHEN a_ahead >= b_ahead THEN a ELSE b END AS leader,
                    CASE WHEN a_ahead >= b_ahead THEN b ELSE a END AS other, * FROM p1_pairs WHERE {hit}""")
    con.execute("CREATE TEMP TABLE p1_ev AS SELECT j.tid, j.lot_no FROM p1_joint j JOIN p1_hits h ON h.a = j.a AND h.b = j.b")
    observed = con.execute("SELECT count(*) FROM p1_hits").fetchone()[0]
    # null model: in every joint lot of an eligible pair, the outcomes (place, rejected) are dealt to the same participants in a random order
    con.execute(f"""CREATE TEMP TABLE p1_cl AS SELECT DISTINCT j.tid, j.lot_no FROM p1_joint j JOIN p1_pairs p ON p.a = j.a AND p.b = j.b WHERE {cand.replace('n_joint', 'p.n_joint').replace('a_ahead + b_ahead', 'p.a_ahead + p.b_ahead')}""")
    con.execute("""CREATE TEMP TABLE p1_slot AS SELECT tid, lot_no, sid, place, rejected,
                       row_number() OVER (PARTITION BY tid, lot_no ORDER BY sid) AS r0 FROM p1_bids WHERE (tid, lot_no) IN (SELECT tid, lot_no FROM p1_cl)""")
    con.execute(f"CREATE TEMP TABLE perm AS SELECT range AS k FROM range({perms})")
    con.execute("""CREATE TEMP TABLE p1_sh AS
        WITH s AS (SELECT k, tid, lot_no, sid, row_number() OVER (PARTITION BY k, tid, lot_no ORDER BY hash(tid, lot_no, sid, k)) AS r FROM p1_slot, perm)
        SELECT s.k, s.tid, s.lot_no, s.sid, o.place, o.rejected FROM s JOIN p1_slot o ON o.tid = s.tid AND o.lot_no = s.lot_no AND o.r0 = s.r""")
    con.execute(f"""CREATE TEMP TABLE p1_cj AS SELECT j.tid, j.lot_no, j.a, j.b FROM p1_joint j JOIN p1_pairs p ON p.a = j.a AND p.b = j.b
                    WHERE {cand.replace('n_joint', 'p.n_joint').replace('a_ahead + b_ahead', 'p.a_ahead + p.b_ahead')}""")
    gs = share.replace("a_ahead", "g.a_ahead").replace("b_ahead", "g.b_ahead")
    sims = dict(con.execute(f"""
        WITH j AS (SELECT p.k, c.a, c.b, (NOT x.rejected AND (y.rejected OR x.place < y.place)) AS aa, (NOT y.rejected AND (x.rejected OR y.place < x.place)) AS ba
                   FROM p1_cj c CROSS JOIN perm p
                   JOIN p1_sh x ON x.k = p.k AND x.tid = c.tid AND x.lot_no = c.lot_no AND x.sid = c.a
                   JOIN p1_sh y ON y.k = p.k AND y.tid = c.tid AND y.lot_no = c.lot_no AND y.sid = c.b),
             g AS (SELECT k, a, b, count(*) FILTER (WHERE aa) AS a_ahead, count(*) FILTER (WHERE ba) AS b_ahead FROM j GROUP BY k, a, b)
        SELECT p.k, count(g.k) FROM perm p LEFT JOIN g ON g.k = p.k AND g.a_ahead + g.b_ahead >= {nd} AND {gs} >= {s} GROUP BY p.k""").fetchall())
    con.execute("""CREATE TEMP TABLE p1_hy AS SELECT j.a, j.b, min(x.yr) AS first_year, max(x.yr) AS last_year,
                       list(j.tid || ':' || j.lot_no ORDER BY j.tid, j.lot_no) AS evidence
                   FROM p1_joint j JOIN p1_hits h ON h.a = j.a AND h.b = j.b JOIN tlot x ON x.tid = j.tid GROUP BY j.a, j.b""")
    n = write_hits(con, """SELECT 'P1' AS pattern_id, h.leader AS supplier_id, nl.name AS supplier_name, h.other AS other_supplier_id, no.name AS other_name,
                                  h.n_joint_lots, h.n_joint_tenders, h.n_buyers, greatest(h.a_ahead, h.b_ahead) AS leader_ahead, least(h.a_ahead, h.b_ahead) AS other_ahead,
                                  round(greatest(h.a_ahead, h.b_ahead) / (h.a_ahead + h.b_ahead), 4) AS leader_share,
                                  CASE WHEN h.leader = h.a THEN h.a_ahead_b_rejected ELSE h.b_ahead_a_rejected END AS leader_ahead_other_rejected, y.first_year, y.last_year, y.evidence
                           FROM p1_hits h JOIN sname nl ON nl.sid = h.leader JOIN sname no ON no.sid = h.other JOIN p1_hy y ON y.a = h.a AND y.b = h.b
                           ORDER BY h.n_joint_lots DESC, leader_share DESC, h.leader, h.other""", out / "pattern_hits_P1.parquet")
    dist["hits_where_most_of_the_lead_is_the_other_being_rejected"] = con.execute(
        "SELECT count(*) FROM p1_hits WHERE 2 * (CASE WHEN leader = a THEN a_ahead_b_rejected ELSE b_ahead_a_rejected END) > greatest(a_ahead, b_ahead)").fetchone()[0]
    return {"hits": n, "entities": con.execute("SELECT count(*) FROM (SELECT leader FROM p1_hits UNION SELECT other FROM p1_hits)").fetchone()[0],
            "distribution": dist, "null": null_band(observed, [sims[k] for k in sorted(sims)]), **breakdown(con, "p1_ev")}


@pattern("P3", "permanent runner-up")
def p3(con, cfg, out: Path, perms: int) -> dict:
    """An organisation takes the valid second place behind the same winner in many lots and is almost never ahead of that winner."""
    c = cfg["patterns"]["P3"]
    pair_tables(con, cfg)
    con.execute("""CREATE TEMP TABLE p3_two AS
        SELECT w.tid, w.lot_no, w.sid AS w, x.sid AS x FROM p1_bids w JOIN p1_bids x ON x.tid = w.tid AND x.lot_no = w.lot_no
        WHERE NOT w.rejected AND w.place = 1 AND NOT x.rejected AND x.place = 2""")
    con.execute("""CREATE TEMP TABLE p3_pairs AS
        SELECT t.w, t.x, count(*) AS n_second, count(DISTINCT t.tid) AS n_tenders, any_value(p.n_joint_lots) AS n_joint_lots,
               any_value(CASE WHEN t.x = p.a THEN p.a_ahead ELSE p.b_ahead END) AS x_ahead, any_value(p.a_ahead + p.b_ahead) AS decided
        FROM p3_two t JOIN p1_pairs p ON p.a = least(t.w, t.x) AND p.b = greatest(t.w, t.x) GROUP BY t.w, t.x""")
    k, nt, mx = int(c["min_second_places"]), int(c["min_tenders"]), float(c["max_share_ahead"])
    elig = f"n_second >= {k} AND n_tenders >= {nt}"
    dist = {"pairs_with_a_second_place": con.execute("SELECT count(*) FROM p3_pairs").fetchone()[0],
            "second_places_per_pair": quantiles(con, "SELECT n_second FROM p3_pairs"),
            "eligible_pairs": con.execute(f"SELECT count(*) FROM p3_pairs WHERE {elig}").fetchone()[0],
            "share_runner_up_ahead_in_eligible": quantiles(con, f"SELECT x_ahead / decided FROM p3_pairs WHERE {elig} AND decided > 0"),
            "eligible_at_max_share": {str(x): con.execute(f"SELECT count(*) FROM p3_pairs WHERE {elig} AND x_ahead <= {x} * decided").fetchone()[0]
                                      for x in (0.0, 0.05, 0.1, 0.2)},
            "eligible_pairs_at_second_places": {str(x): con.execute(f"SELECT count(*) FROM p3_pairs WHERE n_second >= {x} AND n_tenders >= {nt} AND x_ahead <= {mx} * decided").fetchone()[0]
                                                for x in (5, 8, 12, 20)}}
    con.execute(f"CREATE TEMP TABLE p3_hits AS SELECT * FROM p3_pairs WHERE {elig} AND x_ahead <= {mx} * decided")
    con.execute("CREATE TEMP TABLE p3_ev AS SELECT t.tid, t.lot_no FROM p3_two t JOIN p3_hits h ON h.w = t.w AND h.x = t.x")
    con.execute("""CREATE TEMP TABLE p3_y AS SELECT t.w, t.x, min(l.yr) AS first_year, max(l.yr) AS last_year, count(DISTINCT l.bkey) AS n_buyers,
                       list(t.tid || ':' || t.lot_no ORDER BY t.tid, t.lot_no) AS evidence
                   FROM p3_two t JOIN p3_hits h ON h.w = t.w AND h.x = t.x JOIN tlot l ON l.tid = t.tid GROUP BY t.w, t.x""")
    n = write_hits(con, """SELECT 'P3' AS pattern_id, h.x AS supplier_id, sx.name AS supplier_name, h.w AS winner_id, sw.name AS winner_name,
                                  h.n_second, h.n_tenders, y.n_buyers, h.n_joint_lots, h.x_ahead, h.decided, y.first_year, y.last_year, y.evidence
                           FROM p3_hits h JOIN sname sx ON sx.sid = h.x JOIN sname sw ON sw.sid = h.w JOIN p3_y y ON y.w = h.w AND y.x = h.x
                           ORDER BY h.n_second DESC, h.n_tenders DESC, h.x, h.w""", out / "pattern_hits_P3.parquet")
    return {"hits": n, "entities": con.execute("SELECT count(*) FROM (SELECT w FROM p3_hits UNION SELECT x FROM p3_hits)").fetchone()[0],
            "distribution": dist, **breakdown(con, "p3_ev")}


@pattern("P4", "cheaper bid rejected, same beneficiary")
def p4(con, cfg, out: Path, perms: int) -> dict:
    """Lots where a cheaper bid within the estimate was rejected (flag ``cheaper_rejected``, ``docs/flags.md`` 3a) and the same organisation holds the
    best valid bid, across tenders and buyers. ``n_won`` = its lots won plus these lots."""
    c = cfg["patterns"]["P4"]
    # the beneficiary is the best-placed valid bid: place 1 itself was the rejected cheaper bid, so these lots have no "winner" in the strict sense
    con.execute("""CREATE TEMP TABLE p4_l AS SELECT DISTINCT ON (b.tid, b.lot_no) b.tid, b.lot_no, b.supplier_id AS sid, l.bkey, f.n_cheap
                   FROM bj b JOIN lotf f USING (tid, lot_no) JOIN tlot l USING (tid)
                   WHERE f.n_cheap > 0 AND l.grp = 'awarded' AND NOT b.excluded AND NOT b.rejected ORDER BY b.tid, b.lot_no, b.place NULLS LAST, b.row_no""")
    con.execute("DELETE FROM p4_l WHERE sid IS NULL")   # a masked beneficiary never enters a hit
    con.execute("""CREATE TEMP TABLE p4_w AS SELECT sid, count(*) AS n_lots, count(DISTINCT tid) AS n_tenders, count(DISTINCT bkey) AS n_buyers,
                       (SELECT count(*) FROM won x WHERE x.sid = p4_l.sid) + count(*) AS n_won FROM p4_l GROUP BY sid""")
    k, nt, nb = int(c["min_lots"]), int(c["min_tenders"]), int(c["min_buyers"])
    elig = f"n_lots >= {k} AND n_tenders >= {nt} AND n_buyers >= {nb}"
    dist = {"lots_with_cheaper_bid_rejected_and_an_organisation_beneficiary": con.execute("SELECT count(*) FROM p4_l").fetchone()[0],
            "winners_with_such_lots": con.execute("SELECT count(*) FROM p4_w").fetchone()[0],
            "such_lots_per_winner": quantiles(con, "SELECT n_lots FROM p4_w"),
            "such_tenders_per_winner": quantiles(con, "SELECT n_tenders FROM p4_w"),
            "winners_at": {f"{x} lots, {nt} tenders, {nb} buyers": con.execute(f"SELECT count(*) FROM p4_w WHERE n_lots >= {x} AND n_tenders >= {nt} AND n_buyers >= {nb}").fetchone()[0]
                           for x in (3, 5, 10, 20)},
            "share_of_won_lots_in_hits": quantiles(con, f"SELECT n_lots / n_won FROM p4_w WHERE {elig}")}
    con.execute(f"CREATE TEMP TABLE p4_hits AS SELECT * FROM p4_w WHERE {elig}")
    con.execute("CREATE TEMP TABLE p4_ev AS SELECT tid, lot_no FROM p4_l WHERE sid IN (SELECT sid FROM p4_hits)")
    n = write_hits(con, """SELECT 'P4' AS pattern_id, h.sid AS supplier_id, s.name AS supplier_name, h.n_lots, h.n_tenders, h.n_buyers, h.n_won,
                                  round(h.n_lots / h.n_won, 4) AS share_of_won_lots,
                                  (SELECT count(DISTINCT b.sid) FROM p4_l l JOIN pb b ON b.tid = l.tid AND b.lot_no = l.lot_no AND b.rejected WHERE l.sid = h.sid) AS rejected_organisations,
                                  (SELECT min(t.yr) FROM p4_l l JOIN tlot t USING (tid) WHERE l.sid = h.sid) AS first_year,
                                  (SELECT max(t.yr) FROM p4_l l JOIN tlot t USING (tid) WHERE l.sid = h.sid) AS last_year,
                                  (SELECT list(l.tid || ':' || l.lot_no ORDER BY l.tid, l.lot_no) FROM p4_l l WHERE l.sid = h.sid) AS evidence
                           FROM p4_hits h JOIN sname s USING (sid) ORDER BY h.n_tenders DESC, h.n_lots DESC, h.sid""", out / "pattern_hits_P4.parquet")
    return {"hits": n, "entities": n, "distribution": dist, **breakdown(con, "p4_ev")}


@pattern("P5", "passive participant")
def p5(con, cfg, out: Path, perms: int) -> dict:
    """An organisation submits a bid but places no bid in the live auction, again and again in lots won by the same organisation, while it does bid live
    in its other lots (a company that never bids live anywhere is an offline bidder, not this pattern).

    Lots with a live log only (``bids_live.parquet``; a step without a supplier id, e.g. of a masked bidder, is not attributed)."""
    c = cfg["patterns"]["P5"]
    con.execute("""CREATE TEMP TABLE p5_act AS SELECT DISTINCT tid, lot_no, supplier_id AS sid FROM bids_live WHERE supplier_id IS NOT NULL""")
    con.execute("""CREATE TEMP TABLE p5_lots AS SELECT DISTINCT tid, lot_no FROM bids_live""")
    con.execute("""CREATE TEMP TABLE p5_x AS
        SELECT b.tid, b.lot_no, b.sid AS x, w.sid AS w, w.bkey, (a.sid IS NULL) AS passive
        FROM pb b JOIN p5_lots USING (tid, lot_no) JOIN won w USING (tid, lot_no) LEFT JOIN p5_act a ON a.tid = b.tid AND a.lot_no = b.lot_no AND a.sid = b.sid
        WHERE b.sid <> w.sid""")
    con.execute("""CREATE TEMP TABLE p5_all AS SELECT b.sid AS x, count(*) AS n_live_lots, count(*) FILTER (WHERE a.sid IS NULL) AS n_passive_all
                   FROM pb b JOIN p5_lots USING (tid, lot_no) LEFT JOIN p5_act a ON a.tid = b.tid AND a.lot_no = b.lot_no AND a.sid = b.sid GROUP BY b.sid""")
    con.execute("""CREATE TEMP TABLE p5_p AS SELECT x, w, count(*) AS n_met, count(*) FILTER (WHERE passive) AS n_passive,
                       count(DISTINCT tid) FILTER (WHERE passive) AS n_passive_tenders, count(DISTINCT bkey) AS n_buyers FROM p5_x GROUP BY x, w""")
    k, nt, sh = int(c["min_passive_lots"]), int(c["min_tenders"]), float(c["min_passive_share"])
    elig = f"n_passive >= {k} AND n_passive_tenders >= {nt}"
    dist = {"organisation_lots_in_lots_with_a_live_log": con.execute("SELECT count(*) FROM pb JOIN p5_lots USING (tid, lot_no)").fetchone()[0],
            "passive_share_of_those": round(con.execute("SELECT sum(n_passive_all) / sum(n_live_lots) FROM p5_all").fetchone()[0] or 0, 4),
            "passive_share_per_organisation": quantiles(con, "SELECT n_passive_all / n_live_lots FROM p5_all WHERE n_live_lots >= 10"),
            "pairs_eligible": con.execute(f"SELECT count(*) FROM p5_p WHERE {elig}").fetchone()[0],
            "passive_share_in_eligible_pairs": quantiles(con, f"SELECT n_passive / n_met FROM p5_p WHERE {elig}"),
            "eligible_at_share": {str(x): con.execute(f"SELECT count(*) FROM p5_p WHERE {elig} AND n_passive >= {x} * n_met").fetchone()[0] for x in (0.5, 0.8, 0.9, 1.0)},
            "hits_by_passive_lots": {str(x): con.execute(f"SELECT count(*) FROM p5_p WHERE n_passive >= {x} AND n_passive_tenders >= {nt} AND n_passive >= {sh} * n_met").fetchone()[0]
                                     for x in (5, 10, 20)}}
    # specific to this winner: elsewhere (lots with a live log not won by w) the company does bid live; a company passive everywhere is an offline bidder
    ne, me = int(c["min_lots_elsewhere"]), float(c["max_passive_share_elsewhere"])
    con.execute("""CREATE TEMP TABLE p5_pe AS SELECT p.*, a.n_live_lots, a.n_passive_all, a.n_live_lots - p.n_met AS n_else, a.n_passive_all - p.n_passive AS n_passive_else
                   FROM p5_p p JOIN p5_all a USING (x)""")
    base = f"{elig} AND n_passive >= {sh} * n_met"
    dist["pairs_at_passive_share_before_the_elsewhere_condition"] = con.execute(f"SELECT count(*) FROM p5_pe WHERE {base}").fetchone()[0]
    dist["their_passive_share_elsewhere"] = quantiles(con, f"SELECT n_passive_else / n_else FROM p5_pe WHERE {base} AND n_else >= {ne}")
    dist["their_count_without_enough_lots_elsewhere"] = con.execute(f"SELECT count(*) FROM p5_pe WHERE {base} AND n_else < {ne}").fetchone()[0]
    dist["hits_at_max_passive_share_elsewhere"] = {str(x): con.execute(f"SELECT count(*) FROM p5_pe WHERE {base} AND n_else >= {ne} AND n_passive_else <= {x} * n_else").fetchone()[0]
                                                   for x in (0.2, 0.35, 0.5, 0.65)}
    con.execute(f"CREATE TEMP TABLE p5_hits AS SELECT * FROM p5_pe WHERE {base} AND n_else >= {ne} AND n_passive_else <= {me} * n_else")
    con.execute("CREATE TEMP TABLE p5_ev AS SELECT x.tid, x.lot_no FROM p5_x x JOIN p5_hits h ON h.x = x.x AND h.w = x.w WHERE x.passive")
    con.execute("""CREATE TEMP TABLE p5_y AS SELECT x.x, x.w, min(l.yr) AS first_year, max(l.yr) AS last_year, list(x.tid || ':' || x.lot_no ORDER BY x.tid, x.lot_no) AS evidence
                   FROM p5_x x JOIN p5_hits h ON h.x = x.x AND h.w = x.w JOIN tlot l ON l.tid = x.tid WHERE x.passive GROUP BY x.x, x.w""")
    n = write_hits(con, f"""SELECT 'P5' AS pattern_id, h.x AS supplier_id, sx.name AS supplier_name, h.w AS winner_id, sw.name AS winner_name,
                                   h.n_met, h.n_passive, h.n_passive_tenders, h.n_buyers, h.n_else AS lots_elsewhere, h.n_passive_else AS passive_elsewhere,
                                   round(h.n_passive_else / h.n_else, 4) AS passive_share_elsewhere, y.first_year, y.last_year, y.evidence
                            FROM p5_hits h JOIN sname sx ON sx.sid = h.x JOIN sname sw ON sw.sid = h.w JOIN p5_y y ON y.x = h.x AND y.w = h.w
                            ORDER BY h.n_passive_tenders DESC, h.n_passive DESC, h.x, h.w""", out / "pattern_hits_P5.parquet")
    return {"hits": n, "entities": con.execute("SELECT count(*) FROM (SELECT x FROM p5_hits UNION SELECT w FROM p5_hits)").fetchone()[0],
            "distribution": dist, **breakdown(con, "p5_ev")}


@pattern("P6", "estimate hugging")
def p6(con, cfg, out: Path, perms: int) -> dict:
    """An organisation wins competitive lots (two or more valid bids) at a price just under the estimate, again and again.

    Hugging lot: the winner's price including VAT is at or below the estimate and less than ``max_below_pct`` percent below it (``drop_pct`` of tenderlens.flags_sql)."""
    c = cfg["patterns"]["P6"]
    mx = float(c["max_below_pct"])
    con.execute(f"""CREATE TEMP TABLE p6_l AS SELECT w.tid, w.lot_no, w.sid, w.bkey, f.drop_pct, (f.drop_pct >= 0 AND f.drop_pct < {mx}) AS hug
                    FROM won w JOIN lotf f USING (tid, lot_no) WHERE f.n_valid >= {int(c['min_valid_bids'])} AND f.has_drop""")
    con.execute("""CREATE TEMP TABLE p6_w AS SELECT sid, count(*) AS n_won_competitive, count(*) FILTER (WHERE hug) AS n_hug,
                       count(DISTINCT tid) FILTER (WHERE hug) AS n_hug_tenders, count(DISTINCT bkey) FILTER (WHERE hug) AS n_buyers FROM p6_l GROUP BY sid""")
    k, nt, sh = int(c["min_lots"]), int(c["min_tenders"]), float(c["min_share"])
    elig = f"n_hug >= {k} AND n_hug_tenders >= {nt}"
    dist = {"competitive_won_lots": con.execute("SELECT count(*) FROM p6_l").fetchone()[0],
            "share_hugging_of_those": round(con.execute("SELECT avg(CASE WHEN hug THEN 1 ELSE 0 END) FROM p6_l").fetchone()[0] or 0, 4),
            "below_estimate_pct_of_competitive_wins": quantiles(con, "SELECT drop_pct FROM p6_l"),
            "winners_with_10_competitive_wins": con.execute("SELECT count(*) FROM p6_w WHERE n_won_competitive >= 10").fetchone()[0],
            "hug_share_per_winner_with_10_competitive_wins": quantiles(con, "SELECT n_hug / n_won_competitive FROM p6_w WHERE n_won_competitive >= 10"),
            "eligible_at_share": {str(x): con.execute(f"SELECT count(*) FROM p6_w WHERE {elig} AND n_hug >= {x} * n_won_competitive").fetchone()[0] for x in (0.3, 0.45, 0.6, 0.8)}}
    con.execute(f"CREATE TEMP TABLE p6_hits AS SELECT * FROM p6_w WHERE {elig} AND n_hug >= {sh} * n_won_competitive")
    con.execute("CREATE TEMP TABLE p6_ev AS SELECT tid, lot_no FROM p6_l WHERE hug AND sid IN (SELECT sid FROM p6_hits)")
    n = write_hits(con, """SELECT 'P6' AS pattern_id, h.sid AS supplier_id, s.name AS supplier_name, h.n_hug, h.n_won_competitive,
                                  round(h.n_hug / h.n_won_competitive, 4) AS hug_share, h.n_hug_tenders, h.n_buyers,
                                  (SELECT round(median(l.drop_pct), 3) FROM p6_l l WHERE l.sid = h.sid AND l.hug) AS median_below_pct,
                                  (SELECT min(t.yr) FROM p6_l l JOIN tlot t USING (tid) WHERE l.sid = h.sid AND l.hug) AS first_year,
                                  (SELECT max(t.yr) FROM p6_l l JOIN tlot t USING (tid) WHERE l.sid = h.sid AND l.hug) AS last_year,
                                  (SELECT list(l.tid || ':' || l.lot_no ORDER BY l.tid, l.lot_no) FROM p6_l l WHERE l.sid = h.sid AND l.hug) AS evidence
                           FROM p6_hits h JOIN sname s USING (sid) ORDER BY h.n_hug_tenders DESC, hug_share DESC, h.sid""", out / "pattern_hits_P6.parquet")
    return {"hits": n, "entities": n, "distribution": dist, **breakdown(con, "p6_ev")}


@pattern("P7", "newcomer, big win")
def p7(con, cfg, out: Path, perms: int) -> dict:
    """An organisation that first appears in our data wins a large amount within its first days.

    First appearance: its first real bid in any tender (any status). Organisations first seen in the first ``warmup_days`` of the data are left out
    (everyone is "new" when the data starts); the data start is the first percentile of the dates of organisation bids. Value: sum of winning prices including VAT in the main currency (comparable lots) within ``window_days``. The threshold V
    is the ``value_quantile`` of that value over all newcomers that won something; it is printed in the summary."""
    c = cfg["patterns"]["P7"]
    con.execute("""CREATE TEMP TABLE p7_first AS SELECT b.supplier_id AS sid, min(t.publish_time) AS first_seen
                   FROM bj b JOIN tinfo t USING (tid) WHERE NOT b.excluded AND b.supplier_id IS NOT NULL AND t.publish_time IS NOT NULL GROUP BY 1""")
    # the start is the date of the first percentile of organisation bids, not the first bid (a few early tenders do not make a data start)
    start = con.execute("SELECT quantile_disc(t.publish_time, 0.01) FROM bj b JOIN tinfo t USING (tid) WHERE b.supplier_id IS NOT NULL AND t.publish_time IS NOT NULL").fetchone()[0]
    wd, ww = int(c["warmup_days"]), int(c["window_days"])
    con.execute(f"""CREATE TEMP TABLE p7_new AS SELECT * FROM p7_first WHERE first_seen >= TIMESTAMP '{start}' + INTERVAL {wd} DAY""")
    con.execute(f"""CREATE TEMP TABLE p7_won AS
        SELECT n.sid, w.tid, w.lot_no, w.bkey, CAST(x.last_price AS DOUBLE) AS v
        FROM p7_new n JOIN won w ON w.sid = n.sid AND w.publish_time < n.first_seen + INTERVAL {ww} DAY
        JOIN bj x ON x.tid = w.tid AND x.lot_no = w.lot_no AND x.supplier_id = w.sid AND NOT x.rejected AND NOT x.excluded
        WHERE x.comparable AND x.currency IS NOT DISTINCT FROM '{main_currency(con)}'""")
    con.execute("""CREATE TEMP TABLE p7_v AS SELECT sid, sum(v) AS value, count(*) AS n_lots, count(DISTINCT tid) AS n_tenders, count(DISTINCT bkey) AS n_buyers
                   FROM p7_won GROUP BY sid""")
    v = con.execute(f"SELECT quantile_cont(value, {float(c['value_quantile'])}) FROM p7_v").fetchone()[0] or 0
    dist = {"data_starts": str(start)[:10], "newcomers": con.execute("SELECT count(*) FROM p7_new").fetchone()[0],
            "newcomers_winning_in_window": con.execute("SELECT count(*) FROM p7_v").fetchone()[0],
            "value_won_in_window": quantiles(con, "SELECT value FROM p7_v"), "threshold_value": round(v)}
    con.execute(f"CREATE TEMP TABLE p7_hits AS SELECT * FROM p7_v WHERE value >= {v} AND value > 0")
    con.execute("CREATE TEMP TABLE p7_ev AS SELECT tid, lot_no FROM p7_won WHERE sid IN (SELECT sid FROM p7_hits)")
    n = write_hits(con, """SELECT 'P7' AS pattern_id, h.sid AS supplier_id, s.name AS supplier_name, CAST(f.first_seen AS DATE) AS first_seen, round(h.value) AS value_won,
                                  h.n_lots, h.n_tenders, h.n_buyers,
                                  (SELECT list(DISTINCT b.name) FROM p7_won w JOIN bname b USING (bkey) WHERE w.sid = h.sid) AS buyer_names,
                                  (SELECT list(w.tid || ':' || w.lot_no ORDER BY w.tid, w.lot_no) FROM p7_won w WHERE w.sid = h.sid) AS evidence
                           FROM p7_hits h JOIN sname s USING (sid) JOIN p7_first f USING (sid) ORDER BY h.value DESC, h.sid""", out / "pattern_hits_P7.parquet")
    return {"hits": n, "entities": n, "distribution": dist, **breakdown(con, "p7_ev")}


@pattern("P8", "buyer concentration")
def p8(con, cfg, out: Path, perms: int) -> dict:
    """A buyer whose won lots go mostly to one organisation (top-1 share) or to very few (HHI). Replaces the flag ``repeat_winner`` in the workbench.

    Base: lots of the buyer's awarded tenders that have a winner; masked winners stay in the denominator but in no organisation's share (so the HHI is a
    lower bound). Needs ``min_tenders`` such tenders and the top organisation winning in ``min_top_tenders`` of them."""
    c = cfg["patterns"]["P8"]
    con.execute("""CREATE TEMP TABLE p8_l AS SELECT w.tid, w.lot_no, w.supplier_id AS sid, l.bkey FROM winner w JOIN tlot l USING (tid)
                   JOIN tinfo t USING (tid) WHERE l.grp = 'awarded' AND NOT t.bamb""")
    con.execute("""CREATE TEMP TABLE p8_b AS SELECT bkey, count(*) AS n_lots, count(DISTINCT tid) AS n_tenders FROM p8_l GROUP BY bkey""")
    con.execute("""CREATE TEMP TABLE p8_s AS SELECT l.bkey, l.sid, count(*) AS n, count(DISTINCT l.tid) AS nt, count(*) / any_value(b.n_lots) AS share
                   FROM p8_l l JOIN p8_b b USING (bkey) WHERE l.sid IS NOT NULL GROUP BY l.bkey, l.sid""")
    con.execute("""CREATE TEMP TABLE p8_m AS SELECT b.*, s.sid AS top_sid, s.share AS top1, s.nt AS top_tenders, s.n AS top_lots,
                       (SELECT sum(x.share * x.share) FROM p8_s x WHERE x.bkey = b.bkey) AS hhi,
                       (SELECT count(*) FROM p8_s x WHERE x.bkey = b.bkey) AS n_winners
                   FROM p8_b b LEFT JOIN (SELECT DISTINCT ON (bkey) * FROM p8_s ORDER BY bkey, share DESC, sid) s USING (bkey)""")
    m, mt, s1, h = int(c["min_tenders"]), int(c["min_top_tenders"]), float(c["min_top1_share"]), float(c["min_hhi"])
    elig = f"n_tenders >= {m}"
    dist = {"buyers": con.execute("SELECT count(*) FROM p8_m").fetchone()[0], "buyers_eligible": con.execute(f"SELECT count(*) FROM p8_m WHERE {elig}").fetchone()[0],
            "top1_share_of_eligible": quantiles(con, f"SELECT top1 FROM p8_m WHERE {elig}"), "hhi_of_eligible": quantiles(con, f"SELECT hhi FROM p8_m WHERE {elig}"),
            "eligible_at_top1": {str(x): con.execute(f"SELECT count(*) FROM p8_m WHERE {elig} AND top1 >= {x} AND top_tenders >= {mt}").fetchone()[0] for x in (0.3, 0.4, 0.5, 0.7)},
            "eligible_at_hhi": {str(x): con.execute(f"SELECT count(*) FROM p8_m WHERE {elig} AND hhi >= {x} AND top_tenders >= {mt}").fetchone()[0] for x in (0.15, 0.25, 0.4)}}
    con.execute(f"CREATE TEMP TABLE p8_hits AS SELECT * FROM p8_m WHERE {elig} AND top_tenders >= {mt} AND (top1 >= {s1} OR hhi >= {h})")
    dist["hits_by_top1_only_hhi_only_both"] = [con.execute(f"SELECT count(*) FROM p8_hits WHERE {q}").fetchone()[0]
                                              for q in (f"top1 >= {s1} AND hhi < {h}", f"top1 < {s1} AND hhi >= {h}", f"top1 >= {s1} AND hhi >= {h}")]
    con.execute("CREATE TEMP TABLE p8_ev AS SELECT l.tid, l.lot_no FROM p8_l l JOIN p8_hits h ON h.bkey = l.bkey AND h.top_sid = l.sid")
    n = write_hits(con, """SELECT 'P8' AS pattern_id, h.bkey, b.name AS buyer_name, g.peer_group, h.n_tenders, h.n_lots, h.n_winners,
                                  round(h.top1, 4) AS top1_share, round(h.hhi, 4) AS hhi, h.top_sid AS supplier_id, s.name AS supplier_name, h.top_lots, h.top_tenders,
                                  (SELECT min(t.yr) FROM p8_l l JOIN tlot t USING (tid) WHERE l.bkey = h.bkey) AS first_year,
                                  (SELECT max(t.yr) FROM p8_l l JOIN tlot t USING (tid) WHERE l.bkey = h.bkey) AS last_year,
                                  (SELECT list(l.tid || ':' || l.lot_no ORDER BY l.tid, l.lot_no) FROM p8_l l WHERE l.bkey = h.bkey AND l.sid = h.top_sid) AS evidence
                           FROM p8_hits h LEFT JOIN bname b USING (bkey) LEFT JOIN pg g USING (bkey) LEFT JOIN sname s ON s.sid = h.top_sid
                           ORDER BY h.top1 DESC, h.n_tenders DESC, h.bkey""", out / "pattern_hits_P8.parquet")
    return {"hits": n, "entities": n, "buyers": n, "distribution": dist, **breakdown(con, "p8_ev")}


@pattern("P9", "fixed price ratio")
def p9(con, cfg, out: Path, perms: int) -> dict:
    """Two organisations whose submitted bids keep the same ratio from lot to lot (low coefficient of variation of value_a / value_b over their joint lots).

    Submitted (first) values excluding VAT, both bids real, estimate > 0, same currency; the count on final values is printed for comparison. Null model: within each pair, the other company's value relative to the estimate
    is shuffled across the pair's joint lots (100 runs), which keeps each company's price level and breaks the lot-by-lot coupling."""
    c = cfg["patterns"]["P9"]
    pair_tables(con, cfg)
    n6, cv = int(c["min_joint_lots"]), float(c["max_cv"])
    def at_est(t: str, col: str) -> str:
        """The bid equals the estimate, with or without VAT (an opening bid at the estimate carries no price information)."""
        if col != "first_value":
            return "FALSE"
        return f"(abs({t}.first_value / {t}.est - 1) < 0.001 OR abs({t}.first_value * (1 + coalesce({t}.first_vat_pct, 0) / 100) / {t}.est - 1) < 0.001)"

    def joint(col: str, name: str) -> None:
        con.execute(f"""CREATE TEMP TABLE {name} AS
            SELECT j.a, j.b, j.tid, j.lot_no, CAST(x.{col} / x.est AS DOUBLE) AS ra, CAST(y.{col} / y.est AS DOUBLE) AS rb
            FROM p1_joint j JOIN p1_pairs p ON p.a = j.a AND p.b = j.b AND p.n_joint_lots >= {n6}
            JOIN p1_bids x ON x.tid = j.tid AND x.lot_no = j.lot_no AND x.sid = j.a JOIN p1_bids y ON y.tid = j.tid AND y.lot_no = j.lot_no AND y.sid = j.b
            WHERE x.est > 0 AND y.est > 0 AND x.{col} > 0 AND y.{col} > 0 AND x.currency IS NOT DISTINCT FROM y.currency
              AND NOT {at_est('x', col)} AND NOT {at_est('y', col)}""")
        con.execute(f"""CREATE TEMP TABLE {name}_p AS SELECT a, b, count(*) AS n, count(DISTINCT tid) AS n_tenders, avg(ra / rb) AS mean_ratio,
                           stddev_pop(ra / rb) / avg(ra / rb) AS cv, stddev_pop(ra) / avg(ra) AS cv_a FROM {name} GROUP BY a, b HAVING count(*) >= {n6}""")

    # submitted bids (first values): the live auction pulls the final values of the last two bidders to about one bid step apart, which would make
    # any close duel look like a fixed ratio; the submitted prices are where a common price list shows. Submitted bids equal to the estimate (with or
    # without VAT) are opening bids, not prices, and are left out
    joint("first_value", "p9_j")
    joint("last_value", "p9_last")
    con.execute("CREATE TEMP TABLE p9_p AS SELECT * FROM p9_j_p")
    nt, va = int(c["min_tenders"]), float(c["min_price_variation"])
    # the prices must move from lot to lot (relative to the estimate) while the ratio stays: a company that always bids the same percentage of the
    # estimate makes a constant ratio with anybody else who does the same, without any coupling
    dist0 = {"pairs_with_enough_joint_lots_and_tenders": con.execute(f"SELECT count(*) FROM p9_p WHERE n_tenders >= {nt}").fetchone()[0],
             "of_those_with_moving_prices": con.execute(f"SELECT count(*) FROM p9_p WHERE n_tenders >= {nt} AND cv_a >= {va}").fetchone()[0],
             "hits_without_the_moving_price_condition": con.execute(f"SELECT count(*) FROM p9_p WHERE n_tenders >= {nt} AND cv <= {cv}").fetchone()[0]}
    elig = f"n_tenders >= {nt} AND cv_a >= {va}"
    dist = {**dist0, "pairs_eligible": con.execute(f"SELECT count(*) FROM p9_p WHERE {elig}").fetchone()[0], "cv_of_eligible": quantiles(con, f"SELECT cv FROM p9_p WHERE {elig}"),
            "eligible_at_cv": {str(x): con.execute(f"SELECT count(*) FROM p9_p WHERE {elig} AND cv <= {x}").fetchone()[0] for x in (0.005, 0.01, 0.02, 0.05)},
            "same_rule_on_final_values_hits": con.execute(f"SELECT count(*) FROM p9_last_p WHERE {elig} AND cv <= {cv}").fetchone()[0]}
    con.execute(f"CREATE TEMP TABLE p9_hits AS SELECT * FROM p9_p WHERE {elig} AND cv <= {cv}")
    dist["hits_with_identical_bids"] = con.execute("SELECT count(*) FROM p9_hits WHERE abs(mean_ratio - 1) < 1e-9 AND cv = 0").fetchone()[0]
    con.execute("CREATE TEMP TABLE p9_e AS SELECT * FROM p9_j WHERE (a, b) IN (SELECT a, b FROM p9_p WHERE " + elig + ")")
    sims = {}
    for start in range(0, perms, 10):   # batches of 10 runs keep the memory small
        con.execute(f"CREATE OR REPLACE TEMP TABLE perm9 AS SELECT range AS k FROM range({start}, {min(perms, start + 10)})")
        sims.update(dict(con.execute(f"""
            WITH x AS (SELECT k, a, b, ra, row_number() OVER (PARTITION BY k, a, b ORDER BY tid, lot_no) AS i FROM p9_e, perm9),
                 y AS (SELECT k, a, b, rb, row_number() OVER (PARTITION BY k, a, b ORDER BY hash(tid, lot_no, k)) AS i FROM p9_e, perm9),
                 g AS (SELECT x.k, x.a, x.b, stddev_pop(ra / rb) / avg(ra / rb) AS cv FROM x JOIN y USING (k, a, b, i) GROUP BY x.k, x.a, x.b)
            SELECT p.k, count(g.k) FROM perm9 p LEFT JOIN g ON g.k = p.k AND g.cv <= {cv} GROUP BY p.k""").fetchall()))
    con.execute("CREATE TEMP TABLE p9_ev AS SELECT j.tid, j.lot_no FROM p9_j j JOIN p9_hits h USING (a, b)")
    n = write_hits(con, """SELECT 'P9' AS pattern_id, h.a AS supplier_id, sa.name AS supplier_name, h.b AS other_supplier_id, sb.name AS other_name,
                                  h.n AS n_joint_lots, h.n_tenders, round(h.mean_ratio, 6) AS mean_ratio, round(h.cv, 6) AS cv,
                                  (SELECT min(t.yr) FROM p9_j j JOIN tlot t USING (tid) WHERE j.a = h.a AND j.b = h.b) AS first_year,
                                  (SELECT max(t.yr) FROM p9_j j JOIN tlot t USING (tid) WHERE j.a = h.a AND j.b = h.b) AS last_year,
                                  (SELECT list(j.tid || ':' || j.lot_no ORDER BY j.tid, j.lot_no) FROM p9_j j WHERE j.a = h.a AND j.b = h.b) AS evidence
                           FROM p9_hits h JOIN sname sa ON sa.sid = h.a JOIN sname sb ON sb.sid = h.b ORDER BY h.n_tenders DESC, h.cv, h.a, h.b""",
                   out / "pattern_hits_P9.parquet")
    return {"hits": n, "entities": con.execute("SELECT count(*) FROM (SELECT a FROM p9_hits UNION SELECT b FROM p9_hits)").fetchone()[0],
            "distribution": dist, "null": null_band(n, [sims[k] for k in sorted(sims)]), **breakdown(con, "p9_ev")}


@pattern("P10", "implausible companion")
def p10(con, cfg, out: Path, perms: int) -> dict:
    """An organisation that places implausible bids (``docs/flags.md`` 3) keeps appearing in tenders won by the same organisation.

    Unit = awarded tender: ``joint`` = tenders where J has an implausible bid and W wins a lot (J is not W);
    ``lift`` = joint x N / (nJ x nW), N = awarded tenders with an organisation winner; J needs ``min_firm_tenders`` tenders with an implausible bid;
    ``share`` = joint / nJ."""
    c = cfg["patterns"]["P10"]
    con.execute("""CREATE TEMP TABLE p10_j AS SELECT DISTINCT b.supplier_id AS sid, b.tid, l.bkey FROM bj b JOIN tlot l USING (tid)
                   WHERE b.implausible AND l.grp = 'awarded' AND b.supplier_id IS NOT NULL""")
    con.execute("CREATE TEMP TABLE p10_w AS SELECT DISTINCT sid AS wid, tid FROM won")
    n_all = con.execute("SELECT count(DISTINCT tid) FROM p10_w").fetchone()[0] or 1
    con.execute("CREATE TEMP TABLE p10_nj AS SELECT sid, count(DISTINCT tid) AS n FROM p10_j GROUP BY sid")
    con.execute("CREATE TEMP TABLE p10_nw AS SELECT wid, count(*) AS n FROM p10_w GROUP BY wid")
    mf = int(c["min_firm_tenders"])
    con.execute(f"""CREATE TEMP TABLE p10_p AS
        SELECT j.sid, w.wid, count(DISTINCT j.tid) AS joint, count(DISTINCT j.bkey) AS n_buyers, any_value(nj.n) AS nj, any_value(nw.n) AS nw,
               count(DISTINCT j.tid) * {n_all} / (any_value(nj.n) * any_value(nw.n)) AS lift
        FROM p10_j j JOIN p10_w w ON w.tid = j.tid AND w.wid <> j.sid JOIN p10_nj nj ON nj.sid = j.sid JOIN p10_nw nw ON nw.wid = w.wid
        WHERE nj.n >= {mf} GROUP BY j.sid, w.wid""")
    k, lf, sh = int(c["min_joint_tenders"]), float(c["min_lift"]), float(c["min_share"])
    dist = {"organisations_with_implausible_bids": con.execute("SELECT count(*) FROM p10_nj").fetchone()[0],
            "of_those_with_enough_tenders": con.execute(f"SELECT count(*) FROM p10_nj WHERE n >= {mf}").fetchone()[0],
            "joint_tenders_per_pair": quantiles(con, "SELECT joint FROM p10_p"), "lift_of_pairs_at_k": quantiles(con, f"SELECT lift FROM p10_p WHERE joint >= {k}"),
            "pairs_at_k_and_lift": {f"{x} tenders": con.execute(f"SELECT count(*) FROM p10_p WHERE joint >= {x} AND lift >= {lf}").fetchone()[0] for x in (3, 5, 10)},
            "share_of_the_implausible_bidder_tenders_at_k": quantiles(con, f"SELECT joint / nj FROM p10_p WHERE joint >= {k}"),
            "pairs_at_k_lift_and_share": {str(x): con.execute(f"SELECT count(*) FROM p10_p WHERE joint >= {k} AND lift >= {lf} AND joint >= {x} * nj").fetchone()[0]
                                          for x in (0.3, 0.5, 0.7)}}
    # lift alone selects almost every frequent pair (implausible bidders take part in few, large tenders): the companion must also be with this
    # winner in at least min_share of its own tenders with an implausible bid
    con.execute(f"CREATE TEMP TABLE p10_hits AS SELECT * FROM p10_p WHERE joint >= {k} AND lift >= {lf} AND joint >= {sh} * nj")
    con.execute("""CREATE TEMP TABLE p10_ev AS SELECT DISTINCT b.tid, b.lot_no FROM bj b JOIN p10_hits h ON h.sid = b.supplier_id
                   JOIN p10_w w ON w.tid = b.tid AND w.wid = h.wid WHERE b.implausible""")
    n = write_hits(con, """SELECT 'P10' AS pattern_id, h.sid AS supplier_id, sj.name AS supplier_name, h.wid AS winner_id, sw.name AS winner_name, h.joint AS joint_tenders,
                                  h.n_buyers, h.nj AS implausible_tenders, h.nw AS winner_tenders, round(h.lift, 2) AS lift, round(h.joint / h.nj, 3) AS share,
                                  (SELECT list(DISTINCT j.tid ORDER BY j.tid) FROM p10_j j JOIN p10_w w ON w.tid = j.tid AND w.wid = h.wid WHERE j.sid = h.sid) AS evidence_tenders
                           FROM p10_hits h JOIN sname sj ON sj.sid = h.sid JOIN sname sw ON sw.sid = h.wid ORDER BY h.joint DESC, h.lift DESC, h.sid, h.wid""",
                   out / "pattern_hits_P10.parquet")
    return {"hits": n, "entities": con.execute("SELECT count(*) FROM (SELECT sid FROM p10_hits UNION SELECT wid FROM p10_hits)").fetchone()[0],
            "distribution": dist, **breakdown(con, "p10_ev")}


@pattern("P11", "relaunch won by an earlier loser")
def p11(con, cfg, out: Path, perms: int) -> dict:
    """A failed tender is relaunched with the same code and an organisation that was rejected in the failed one, or absent from it, wins the relaunch.

    Relaunch R of a failed tender F: the next tender (by tid) with the same code; R awarded. Event (F, R, W): W wins a lot of R; in F, W had only rejected
    bids (``rejected``) or no bid (``absent``). A hit is an organisation with at least ``min_events`` events at ``min_buyers`` buyers; events where F had
    no real bid at all are counted but not used (nobody lost anything)."""
    c = cfg["patterns"]["P11"]
    con.execute("""CREATE TEMP TABLE p11_r AS
        WITH t AS (SELECT tid, code, grp, bkey, lead(tid) OVER (PARTITION BY code ORDER BY tid) AS next_tid FROM tlot WHERE nullif(trim(code), '') IS NOT NULL)
        SELECT t.tid AS f, t.next_tid AS r, t.bkey FROM t JOIN tlot n ON n.tid = t.next_tid WHERE t.grp = 'failed' AND n.grp = 'awarded'""")
    con.execute("""CREATE TEMP TABLE p11_e AS
        SELECT r.f, r.r, r.bkey, w.sid, count(*) AS lots_won,
               (SELECT count(*) FROM bj b WHERE b.tid = r.f AND NOT b.excluded) AS f_real_bids,
               (SELECT count(*) FROM bj b WHERE b.tid = r.f AND b.supplier_id = w.sid AND NOT b.excluded) AS w_bids_in_f,
               (SELECT count(*) FROM bj b WHERE b.tid = r.f AND b.supplier_id = w.sid AND NOT b.excluded AND NOT b.rejected) AS w_valid_in_f
        FROM p11_r r JOIN won w ON w.tid = r.r GROUP BY r.f, r.r, r.bkey, w.sid""")
    con.execute("""CREATE TEMP TABLE p11_ev AS SELECT *, CASE WHEN w_bids_in_f = 0 THEN 'absent' WHEN w_valid_in_f = 0 THEN 'rejected' ELSE 'valid' END AS status_in_f
                   FROM p11_e WHERE f_real_bids > 0""")
    k, nb = int(c["min_events"]), int(c["min_buyers"])
    con.execute("""CREATE TEMP TABLE p11_c AS SELECT sid, count(*) FILTER (WHERE status_in_f <> 'valid') AS n_events,
                       count(*) FILTER (WHERE status_in_f = 'rejected') AS n_rejected_before, count(*) FILTER (WHERE status_in_f = 'absent') AS n_absent_before,
                       count(DISTINCT bkey) FILTER (WHERE status_in_f <> 'valid') AS n_buyers, count(*) AS n_relaunch_wins FROM p11_ev GROUP BY sid""")
    dist = {"failed_tenders_relaunched_and_awarded": con.execute("SELECT count(*) FROM p11_r").fetchone()[0],
            "of_those_where_the_failed_one_had_real_bids": con.execute("SELECT count(DISTINCT f) FROM p11_ev").fetchone()[0],
            "relaunch_winners_by_status_in_the_failed_tender": dict(con.execute("SELECT status_in_f, count(*) FROM p11_ev GROUP BY 1 ORDER BY 1").fetchall()),
            "events_per_organisation": quantiles(con, "SELECT n_events FROM p11_c WHERE n_events > 0"),
            "organisations_at": {f"{x} events, {nb} buyers": con.execute(f"SELECT count(*) FROM p11_c WHERE n_events >= {x} AND n_buyers >= {nb}").fetchone()[0] for x in (2, 3, 5)}}
    con.execute(f"CREATE TEMP TABLE p11_hits AS SELECT * FROM p11_c WHERE n_events >= {k} AND n_buyers >= {nb}")
    con.execute("""CREATE TEMP TABLE p11_evl AS SELECT w.tid, w.lot_no FROM won w JOIN p11_ev e ON e.r = w.tid AND e.sid = w.sid
                   WHERE e.status_in_f <> 'valid' AND w.sid IN (SELECT sid FROM p11_hits)""")
    n = write_hits(con, """SELECT 'P11' AS pattern_id, h.sid AS supplier_id, s.name AS supplier_name, h.n_events, h.n_rejected_before, h.n_absent_before, h.n_buyers,
                                  h.n_relaunch_wins,
                                  (SELECT list(e.f || '>' || e.r || ':' || e.status_in_f ORDER BY e.f) FROM p11_ev e WHERE e.sid = h.sid AND e.status_in_f <> 'valid') AS evidence
                           FROM p11_hits h JOIN sname s USING (sid) ORDER BY h.n_rejected_before DESC, h.n_events DESC, h.sid""", out / "pattern_hits_P11.parquet")
    return {"hits": n, "entities": n, "distribution": dist, **breakdown(con, "p11_evl")}


@pattern("P12", "short window habit")
def p12(con, cfg, out: Path, perms: int) -> dict:
    """A buyer that gives bidders the minimum time again and again, judged within one era (``docs/flags.md`` 7: short windows exist almost only before
    ``era_split_year``). Window = days between publication and the end of bidding of awarded tenders; short = below ``short_submission.min_days``;
    a hit is a buyer and era with at least ``short_submission.buyer_min_tenders`` tenders and a short share of at least ``short_submission.buyer_min_share``."""
    c, ss = cfg["patterns"]["P12"], cfg["short_submission"]
    split, lo = int(c["era_split_year"]), float(ss["min_days"])
    con.execute(f"""CREATE TEMP TABLE p12_t AS
        SELECT t.tid, t.bkey, CASE WHEN l.yr < {split} THEN 'before_{split}' ELSE 'from_{split}' END AS era,
               date_diff('second', t.publish_time, t.bid_end_time) / 86400.0 AS days
        FROM tinfo t JOIN tlot l USING (tid) WHERE t.grp = 'awarded' AND NOT t.bamb AND t.publish_time IS NOT NULL AND t.bid_end_time IS NOT NULL""")
    con.execute(f"""CREATE TEMP TABLE p12_b AS SELECT bkey, era, count(*) AS n, count(*) FILTER (WHERE days < {lo}) AS n_short FROM p12_t GROUP BY bkey, era""")
    mt, ms = int(ss["buyer_min_tenders"]), float(ss["buyer_min_share"])
    dist = {"tenders_by_era": dict(con.execute("SELECT era, count(*) FROM p12_t GROUP BY 1 ORDER BY 1").fetchall()),
            "short_share_by_era": {e: round(v, 4) for e, v in con.execute(f"SELECT era, avg(CASE WHEN days < {lo} THEN 1 ELSE 0 END) FROM p12_t GROUP BY 1 ORDER BY 1").fetchall()},
            "buyers_evaluated_by_era": dict(con.execute(f"SELECT era, count(*) FROM p12_b WHERE n >= {mt} GROUP BY 1 ORDER BY 1").fetchall()),
            "short_share_per_buyer_by_era": {e: quantiles(con, f"SELECT n_short / n FROM p12_b WHERE n >= {mt} AND era = '{e}'")
                                             for (e,) in con.execute("SELECT DISTINCT era FROM p12_b ORDER BY 1").fetchall()},
            "buyers_at_share": {str(x): con.execute(f"SELECT count(*) FROM p12_b WHERE n >= {mt} AND n_short >= {x} * n").fetchone()[0] for x in (0.25, 0.5, 0.75)}}
    con.execute(f"CREATE TEMP TABLE p12_hits AS SELECT * FROM p12_b WHERE n >= {mt} AND n_short >= {ms} * n")
    con.execute(f"""CREATE TEMP TABLE p12_ev AS SELECT x.tid, w.lot_no FROM p12_t x JOIN p12_hits h ON h.bkey = x.bkey AND h.era = x.era
                    JOIN (SELECT DISTINCT tid, lot_no FROM bids) w USING (tid) WHERE x.days < {lo}""")
    n = write_hits(con, f"""SELECT 'P12' AS pattern_id, h.bkey, b.name AS buyer_name, g.peer_group, h.era, h.n AS n_tenders, h.n_short,
                                   round(h.n_short / h.n, 4) AS short_share,
                                   (SELECT round(median(x.days), 2) FROM p12_t x WHERE x.bkey = h.bkey AND x.era = h.era) AS median_days,
                                   (SELECT list(x.tid ORDER BY x.tid) FROM p12_t x WHERE x.bkey = h.bkey AND x.era = h.era AND x.days < {lo}) AS evidence_tenders
                            FROM p12_hits h LEFT JOIN bname b USING (bkey) LEFT JOIN pg g USING (bkey) ORDER BY short_share DESC, h.n DESC, h.bkey""",
                   out / "pattern_hits_P12.parquet")
    return {"hits": n, "entities": con.execute("SELECT count(DISTINCT bkey) FROM p12_hits").fetchone()[0], "buyers": n,
            "hits_by_era": dict(con.execute("SELECT era, count(*) FROM p12_hits GROUP BY 1 ORDER BY 1").fetchall()), "distribution": dist, **breakdown(con, "p12_ev")}


def _switches(seq) -> int:
    return sum(1 for x, y in zip(seq, seq[1:]) if x != y)


def _rotation_groups(rows, parts, c) -> list[dict]:
    """rows: (group key, tid, time, winner); parts: {(group key, tid): {sid}} -> sequences with enough core companies and tenders, with their
    co-participation (the caller applies ``min_coparticipation`` and the alternation test; see P2)."""
    import random
    from collections import Counter, defaultdict
    seqs = defaultdict(list)
    for g, tid, t, w in rows:
        seqs[g].append((t, tid, w))
    out = []
    for g, items in seqs.items():
        items.sort()
        wins = Counter(w for _, _, w in items)
        core = {w for w, n in wins.items() if n >= int(c["min_wins_each"])}
        if len(core) < int(c["min_companies"]):
            continue
        seq = [(tid, w) for _, tid, w in items if w in core]
        if len(seq) < int(c["min_tenders"]):
            continue
        # every core company takes part (and loses) in at least min_coparticipation of the tenders the other core companies win
        cop = []
        for x in core:
            others = [tid for tid, w in seq if w != x]
            cop.append(sum(1 for tid in others if x in parts.get((g, tid), ())) / len(others))
        out.append({"g": g, "seq": seq, "core": core, "switches": _switches([w for _, w in seq]), "coparticipation_min": round(min(cop), 3)})
    return out


_ALT_CACHE: dict = {}


def _alternation_p(winners: list, n_perm: int, seed: int) -> float:
    """One-sided permutation p-value of the number of switches (more switches than a random order of the same wins)."""
    import random
    key = (tuple(sorted(__import__("collections").Counter(winners).values())), n_perm, seed)
    if key not in _ALT_CACHE:
        rng = random.Random(seed)
        lab = [i for i, n in enumerate(key[0]) for _ in range(n)]
        sims = []
        for _ in range(n_perm):
            rng.shuffle(lab)
            sims.append(_switches(lab))
        _ALT_CACHE[key] = sorted(sims)
    sims = _ALT_CACHE[key]
    obs = _switches(winners)
    import bisect
    ge = len(sims) - bisect.bisect_left(sims, obs)
    return (1 + ge) / (1 + len(sims))


@pattern("P2", "rotation at a buyer")
def p2(con, cfg, out: Path, perms: int) -> dict:
    """At one buyer, in one CPV division, three or more organisations win the repeated purchases in turns and take part in each other's wins.

    Unit: (buyer, CPV division) over awarded tenders in time order; the tender's winner in that division is the organisation that won most of its lots
    there. Core companies win at least ``min_wins_each`` times; the core sequence must have ``min_tenders`` tenders and ``min_companies`` companies;
    every core company takes part in at least ``min_coparticipation`` of the tenders the others win; the number of winner changes is higher than in
    random orders of the same wins (permutation test, ``alt_permutations`` orders, p < ``max_p``)."""
    import random
    c = cfg["patterns"]["P2"]
    con.execute("""CREATE TEMP TABLE p2_w AS
        SELECT w.bkey, left(l.cpv, 2) AS cpv2, w.tid, w.sid, count(*) AS n, min(w.lot_no) AS first_lot
        FROM won w JOIN lots l USING (tid, lot_no) WHERE nullif(trim(l.cpv), '') IS NOT NULL GROUP BY 1, 2, 3, 4""")
    rows = con.execute("""SELECT bkey || '|' || cpv2, tid, (SELECT publish_time FROM tlot t WHERE t.tid = x.tid), arg_max(sid, n * 100000 - first_lot)
                          FROM p2_w x GROUP BY bkey, cpv2, tid""").fetchall()
    parts = {}
    for g, tid, sid in con.execute("""SELECT DISTINCT p.bkey || '|' || left(l.cpv, 2), p.tid, p.sid FROM pb p JOIN lots l USING (tid, lot_no)
                                      WHERE nullif(trim(l.cpv), '') IS NOT NULL""").fetchall():
        parts.setdefault((g, tid), set()).add(sid)
    n_alt, maxp = int(c["alt_permutations"]), float(c["max_p"])

    def hits_of(rws):
        res = []
        for r in _rotation_groups(rws, parts, c):
            if r["coparticipation_min"] < float(c["min_coparticipation"]):
                continue
            r["p"] = _alternation_p([w for _, w in r["seq"]], n_alt, 20261208)
            if r["p"] < maxp:
                res.append(r)
        return res

    seqs = _rotation_groups(rows, parts, c)
    cands = [r for r in seqs if r["coparticipation_min"] >= float(c["min_coparticipation"])]
    for r in cands:
        r["p"] = _alternation_p([w for _, w in r["seq"]], n_alt, 20261208)
    hits = [r for r in cands if r["p"] < maxp]
    groups_any = len({g for g, *_ in rows})
    dist = {"buyer_division_sequences": groups_any, "sequences_with_enough_core_companies_and_tenders": len(seqs),
            "coparticipation_min_of_those": _qs([r["coparticipation_min"] for r in seqs]),
            "those_at_coparticipation": {str(x): sum(1 for r in seqs if r["coparticipation_min"] >= x) for x in (0.1, 0.25, 0.5)},
            "candidates_before_alternation_test": len(cands),
            "p_value_of_candidates": _qs([r["p"] for r in cands]),
            "candidates_at_p": {str(x): sum(1 for r in cands if r["p"] < x) for x in (0.05, 0.01, 0.005)},
            "tenders_per_candidate": _qs([len(r["seq"]) for r in cands])}
    # null model: winners shuffled among the tender-division items of the same buyer and year (100 runs, fixed seed)
    yr = dict(con.execute("SELECT tid, yr FROM tlot").fetchall())
    by_by = {}
    for i, (g, tid, t, w) in enumerate(rows):
        by_by.setdefault((g.split("|")[0], yr.get(tid)), []).append(i)
    sims = []
    for k in range(perms):
        rng = random.Random(1000 + k)
        ws = [r[3] for r in rows]
        for idx in by_by.values():
            vals = [ws[i] for i in idx]
            rng.shuffle(vals)
            for i, v in zip(idx, vals):
                ws[i] = v
        sims.append(len(hits_of([(g, tid, t, w) for (g, tid, t, _), w in zip(rows, ws)])))
    con.execute("CREATE TEMP TABLE p2_hits (g VARCHAR, tid BIGINT, sid BIGINT)")
    ins = [(r["g"], tid, w) for r in hits for tid, w in r["seq"]]
    if ins:
        con.executemany("INSERT INTO p2_hits VALUES (?, ?, ?)", ins)
    meta = [(r["g"], len(r["seq"]), len(r["core"]), r["switches"], r["p"], r["coparticipation_min"]) for r in hits]
    con.execute("CREATE TEMP TABLE p2_meta (g VARCHAR, n_tenders INTEGER, n_companies INTEGER, switches INTEGER, p_value DOUBLE, coparticipation_min DOUBLE)")
    if meta:
        con.executemany("INSERT INTO p2_meta VALUES (?, ?, ?, ?, ?, ?)", meta)
    con.execute("""CREATE TEMP TABLE p2_ev AS SELECT DISTINCT w.tid, w.lot_no FROM won w JOIN lots l USING (tid, lot_no) JOIN p2_hits h
                   ON h.tid = w.tid AND h.g = w.bkey || '|' || left(l.cpv, 2)""")
    n = write_hits(con, """SELECT 'P2' AS pattern_id, split_part(m.g, '|', 1) AS bkey, b.name AS buyer_name, split_part(m.g, '|', 2) AS cpv_division,
                                  m.n_tenders, m.n_companies, m.switches, round(m.p_value, 4) AS p_value, m.coparticipation_min,
                                  (SELECT list(DISTINCT h.sid ORDER BY h.sid) FROM p2_hits h WHERE h.g = m.g) AS supplier_ids,
                                  (SELECT list(DISTINCT s.name ORDER BY s.name) FROM p2_hits h JOIN sname s ON s.sid = h.sid WHERE h.g = m.g) AS supplier_names,
                                  (SELECT list(h.sid ORDER BY t.publish_time, h.tid) FROM p2_hits h JOIN tlot t USING (tid) WHERE h.g = m.g) AS winner_sequence,
                                  (SELECT min(t.yr) FROM p2_hits h JOIN tlot t USING (tid) WHERE h.g = m.g) AS first_year,
                                  (SELECT max(t.yr) FROM p2_hits h JOIN tlot t USING (tid) WHERE h.g = m.g) AS last_year,
                                  (SELECT list(DISTINCT h.tid ORDER BY h.tid) FROM p2_hits h WHERE h.g = m.g) AS evidence_tenders
                           FROM p2_meta m LEFT JOIN bname b ON b.bkey = split_part(m.g, '|', 1) ORDER BY m.n_tenders DESC, m.p_value, m.g""",
                   out / "pattern_hits_P2.parquet")
    return {"hits": n, "entities": len({w for r in hits for w in r["core"]}), "buyers": len({r["g"].split("|")[0] for r in hits}),
            "distribution": dist, "null": null_band(len(hits), sims), **breakdown(con, "p2_ev")}


def _qs(vals) -> dict:
    v = sorted(vals)
    if not v:
        return {"n": 0}
    pick = lambda q: round(float(v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))]), 4)
    return {"n": len(v), **{f"p{int(q * 100)}": pick(q) for q in QUANTILES}}


# ---- composite view -----------------------------------------------------------------------------------------------------------------------

# per pattern: (entity type, key column, role, list-valued key?) and how the evidence is given ("lots" = 'tid:lot' strings, "tenders" = tids,
# "relaunch" = 'f>r:status' strings: the relaunch tender r counts)
ROLES = {
    "P1": ([("org", "supplier_id", "ahead", False), ("org", "other_supplier_id", "behind", False)], "evidence", "lots"),
    "P2": ([("org", "supplier_ids", "rotating", True), ("buyer", "bkey", "buyer", False)], "evidence_tenders", "tenders"),
    "P3": ([("org", "supplier_id", "runner-up", False), ("org", "winner_id", "winner", False)], "evidence", "lots"),
    "P4": ([("org", "supplier_id", "beneficiary", False)], "evidence", "lots"),
    "P5": ([("org", "supplier_id", "silent", False), ("org", "winner_id", "winner", False)], "evidence", "lots"),
    "P6": ([("org", "supplier_id", "winner", False)], "evidence", "lots"),
    "P7": ([("org", "supplier_id", "newcomer", False)], "evidence", "lots"),
    "P8": ([("buyer", "bkey", "buyer", False), ("org", "supplier_id", "top winner", False)], "evidence", "lots"),
    "P9": ([("org", "supplier_id", "pair", False), ("org", "other_supplier_id", "pair", False)], "evidence", "lots"),
    "P10": ([("org", "supplier_id", "implausible bidder", False), ("org", "winner_id", "winner", False)], "evidence_tenders", "tenders"),
    "P11": ([("org", "supplier_id", "relaunch winner", False)], "evidence", "relaunch"),
    "P12": ([("buyer", "bkey", "buyer", False)], "evidence_tenders", "tenders"),
}


def composite(con, out: Path, summary: dict) -> int:
    """``pattern_entities.parquet``: one row per organisation and per buyer with every pattern it is part of (role, hits, evidence lots), the number of
    distinct evidence lots and the value involved. No single composite score: rows are ordered by evidence lots, then value.
    Patterns marked "not distinguishable from chance" are listed but flagged (``queued`` false)."""
    con.execute("CREATE OR REPLACE TEMP TABLE cev (pattern_id VARCHAR, etype VARCHAR, ekey VARCHAR, role VARCHAR, hit BIGINT, tid BIGINT, lot_no BIGINT)")
    for pid, (roles, col, kind) in ROLES.items():
        f = out / f"pattern_hits_{pid}.parquet"
        if not f.exists():
            continue
        src = f"(SELECT row_number() OVER () AS hit, * FROM read_parquet('{str(f).replace(chr(39), chr(39) * 2)}'))"
        if kind == "lots":
            ev = f"SELECT h.*, CAST(split_part(e, ':', 1) AS BIGINT) AS tid, CAST(split_part(e, ':', 2) AS BIGINT) AS lot_no FROM {src} h, unnest(h.{col}) u(e)"
        elif kind == "relaunch":
            ev = f"""SELECT h.*, l.tid, l.lot_no FROM {src} h, unnest(h.{col}) u(e)
                     JOIN (SELECT DISTINCT tid, lot_no FROM bids) l ON l.tid = CAST(split_part(split_part(e, ':', 1), '>', 2) AS BIGINT)"""
        else:
            ev = f"SELECT h.*, l.tid, l.lot_no FROM {src} h, unnest(h.{col}) u(t) JOIN (SELECT DISTINCT tid, lot_no FROM bids) l ON l.tid = t"
        for etype, key, role, is_list in roles:
            k = f"CAST(k AS VARCHAR)" if is_list else f"CAST(x.{key} AS VARCHAR)"
            frm = f"({ev}) x, unnest(x.{key}) v(k)" if is_list else f"({ev}) x"
            con.execute(f"INSERT INTO cev SELECT '{pid}', '{etype}', {k}, '{role}', x.hit, x.tid, x.lot_no FROM {frm} WHERE {k} IS NOT NULL")
    queued = {pid for pid, p in summary.get("patterns", {}).items() if not p.get("null") or p["null"]["distinguishable_from_chance"]}
    con.execute("CREATE OR REPLACE TEMP TABLE cq (pattern_id VARCHAR)")
    if queued:
        con.executemany("INSERT INTO cq VALUES (?)", [(q,) for q in sorted(queued)])
    con.execute(f"""CREATE OR REPLACE TEMP TABLE cval AS
        SELECT b.tid, b.lot_no, CAST(b.supplier_id AS VARCHAR) AS sid, CAST(b.last_price AS DOUBLE) AS won_value
        FROM bj b WHERE NOT b.excluded AND NOT b.rejected AND b.place = 1 AND b.comparable AND b.currency IS NOT DISTINCT FROM '{main_currency(con)}'""")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE cest AS SELECT tid, lot_no, max(CAST(estimated_price AS DOUBLE)) AS est FROM bids
                   WHERE currency IS NOT DISTINCT FROM '{main_currency(con)}' GROUP BY 1, 2""")
    return write_hits(con, """
        WITH per AS (SELECT etype, ekey, pattern_id, string_agg(DISTINCT role, ', ' ORDER BY role) AS roles, count(DISTINCT hit) AS hits,
                            count(DISTINCT (tid, lot_no)) AS evidence_lots, pattern_id IN (SELECT pattern_id FROM cq) AS queued
                     FROM cev GROUP BY etype, ekey, pattern_id),
             lots AS (SELECT DISTINCT etype, ekey, tid, lot_no FROM cev WHERE pattern_id IN (SELECT pattern_id FROM cq)),
             val AS (SELECT l.etype, l.ekey, sum(CASE WHEN l.etype = 'org' THEN v.won_value ELSE e.est END) AS value_involved, count(*) AS evidence_lots
                     FROM lots l LEFT JOIN cval v ON v.tid = l.tid AND v.lot_no = l.lot_no AND v.sid = l.ekey LEFT JOIN cest e ON e.tid = l.tid AND e.lot_no = l.lot_no
                     GROUP BY l.etype, l.ekey)
        SELECT p.etype AS entity_type, p.ekey AS entity_key,
               CASE WHEN p.etype = 'org' THEN (SELECT name FROM sname s WHERE CAST(s.sid AS VARCHAR) = p.ekey) ELSE (SELECT name FROM bname b WHERE b.bkey = p.ekey) END AS name,
               count(*) FILTER (WHERE p.queued) AS n_patterns, list(p.pattern_id ORDER BY CAST(substr(p.pattern_id, 2) AS INTEGER)) AS pattern_ids,
               list({'pattern_id': p.pattern_id, 'roles': p.roles, 'hits': p.hits, 'evidence_lots': p.evidence_lots, 'queued': p.queued}
                    ORDER BY CAST(substr(p.pattern_id, 2) AS INTEGER)) AS patterns,
               coalesce(any_value(v.evidence_lots), 0) AS evidence_lots, round(coalesce(any_value(v.value_involved), 0)) AS value_involved
        FROM per p LEFT JOIN val v ON v.etype = p.etype AND v.ekey = p.ekey
        GROUP BY p.etype, p.ekey ORDER BY evidence_lots DESC, value_involved DESC, entity_type, entity_key""", out / "pattern_entities.parquet")


# ---- public file for site/patterns.html --------------------------------------------------------------------------------------------------

BUYER_LEVEL = ("P8", "P12")   # patterns about buyers: no peer-group breakdown in public (few buyers per group would be singled out)


def site_file(summary: dict, cfg: dict) -> dict:
    """``site/data/indicators.json``: counts only, from ``reports/patterns_summary.json``. No names, ids or lot ids; breakdowns only for patterns with
    at least ``patterns.public.min_hits_for_breakdowns`` hits, and no peer-group breakdown for buyer-level patterns."""
    mh = int(cfg["patterns"]["public"]["min_hits_for_breakdowns"])
    items = {}
    for pid, p in summary.get("patterns", {}).items():
        it = {"hits": p["hits"], "entities": p.get("entities", 0), "evidence_lots": p.get("evidence_lots", 0), "breakdowns": p["hits"] >= mh}
        if p.get("note", "").startswith("all cases before"):
            it["all_before_year"] = int(cfg["patterns"]["P12"]["era_split_year"])
        if it["breakdowns"]:
            it["by_year"] = p.get("by_year", {})
            it["by_type"] = p.get("by_type", {})
            if pid not in BUYER_LEVEL:
                it["by_group"] = p.get("by_peer_group", {})
        if p.get("null"):
            n = p["null"]
            it["chance"] = {"expected": n["expected_mean"], "low": n["band95"][0], "high": n["band95"][1], "runs": n["permutations"],
                            "distinguishable": n["distinguishable_from_chance"]}
        items[pid] = it
    for pid, t in thresholds_for_text(cfg).items():
        if pid in items:
            items[pid]["t"] = t
    runs = next((it["chance"]["runs"] for it in items.values() if "chance" in it), 0)
    return {"generated_on": summary.get("generated_on"), "data_built_at": summary.get("data_built_at"), "min_hits_for_breakdowns": mh, "runs": runs,
            "n_patterns": len(PATTERNS), "items": items}


def thresholds_for_text(cfg: dict) -> dict:
    """The thresholds the page text quotes, from the config (so no figure is typed into the text)."""
    c, pct = cfg["patterns"], (lambda v: round(100 * float(v), 4))
    ss = cfg["short_submission"]
    return {
        "P1": {"lots": c["P1"]["min_joint_lots"], "tenders": c["P1"]["min_joint_tenders"], "share_pct": pct(c["P1"]["min_share"])},
        "P2": {"companies": c["P2"]["min_companies"]},
        "P3": {"lots": c["P3"]["min_second_places"], "tenders": c["P3"]["min_tenders"], "max_pct": pct(c["P3"]["max_share_ahead"])},
        "P4": {"lots": c["P4"]["min_lots"], "tenders": c["P4"]["min_tenders"], "buyers": c["P4"]["min_buyers"]},
        "P5": {"lots": c["P5"]["min_passive_lots"], "tenders": c["P5"]["min_tenders"], "share_pct": pct(c["P5"]["min_passive_share"]),
               "else_pct": pct(c["P5"]["max_passive_share_elsewhere"])},
        "P6": {"below_pct": c["P6"]["max_below_pct"], "lots": c["P6"]["min_lots"], "tenders": c["P6"]["min_tenders"], "share_pct": pct(c["P6"]["min_share"])},
        "P7": {"days": c["P7"]["window_days"], "quantile_pct": pct(c["P7"]["value_quantile"])},
        "P8": {"share_pct": pct(c["P8"]["min_top1_share"]), "tenders": c["P8"]["min_tenders"], "hhi": c["P8"]["min_hhi"], "top_tenders": c["P8"]["min_top_tenders"]},
        "P9": {"cv_pct": pct(c["P9"]["max_cv"]), "lots": c["P9"]["min_joint_lots"], "tenders": c["P9"]["min_tenders"]},
        "P10": {"ratio": cfg["implausible_bid"]["ratio"], "tenders": c["P10"]["min_joint_tenders"], "share_pct": pct(c["P10"]["min_share"]), "lift": c["P10"]["min_lift"]},
        "P11": {"events": c["P11"]["min_events"], "buyers": c["P11"]["min_buyers"]},
        "P12": {"days": ss["min_days"], "share_pct": pct(ss["buyer_min_share"]), "tenders": ss["buyer_min_tenders"], "year": c["P12"]["era_split_year"]},
    }


# ---- run --------------------------------------------------------------------------------------------------------------------------------------

def run(processed: str | Path, out: str | Path = "reports", only: list[str] | None = None, perms: int = 100, config: dict | None = None,
        site: str | Path | None = None) -> dict:
    cfg = config or load_config(DEFAULT_PATH)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    con = S.connect(processed)
    con.execute(f"SET temp_directory = '{tempfile.gettempdir()}/tenderlens-duckdb'")   # never spill into the repository
    live = Path(processed) / "bids_live.parquet"
    if live.exists():   # live auction steps (P5); without them P5 is skipped
        con.execute(f"CREATE VIEW bids_live AS SELECT * FROM read_parquet('{str(live).replace(chr(39), chr(39) * 2)}')")
    path = out / "patterns_summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"patterns": {}}
    try:
        base_tables(con, cfg)
        built = json.loads((Path(processed) / "_build_report.json").read_text(encoding="utf-8")).get("built_at") if (Path(processed) / "_build_report.json").exists() else None
        for pid, p in PATTERNS.items():
            if only and pid not in only:
                continue
            if pid == "P5" and not live.exists():
                continue
            res = p["fn"](con, cfg, out, perms)
            summary["patterns"][pid] = {"name": p["name"], "thresholds": cfg["patterns"][pid], **res, **notes(pid, res, cfg)}
        summary.update({"generated_on": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "data_built_at": built,
                        "note": "Aggregates only: no names, no ids, no lot ids. A pattern is a reason to look closer, not a finding. Method: docs/patterns.md."})
        summary["patterns"] = dict(sorted(summary["patterns"].items(), key=lambda kv: int(kv[0][1:])))
        n_ent = composite(con, out, summary)
        summary["composite"] = {"entities": n_ent, "file": "pattern_entities.parquet (git-ignored)",
                                "by_type_and_patterns": {f"{t} with {n} pattern(s)": c for t, n, c in con.execute(
                                    f"SELECT entity_type, n_patterns, count(*) FROM read_parquet('{str(out / 'pattern_entities.parquet').replace(chr(39), chr(39) * 2)}') GROUP BY 1, 2 ORDER BY 1, 2").fetchall()}}
    finally:
        con.close()
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out / "patterns_summary.md").write_text(markdown(summary), encoding="utf-8")
    if site is not None:
        write_site(summary, cfg, site)
    return summary


def write_site(summary: dict, cfg: dict, site: str | Path) -> Path:
    p = Path(site) / "indicators.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(site_file(summary, cfg), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return p


def notes(pid: str, res: dict, cfg: dict) -> dict:
    """Plain notes the summary and the page print next to the counts ."""
    if res["hits"] == 0:
        return {"note": "not found in these data", "queued": False}
    if pid == "P12" and set(res.get("hits_by_era", {})) == {f"before_{int(cfg['patterns']['P12']['era_split_year'])}"}:
        return {"note": f"all cases before {int(cfg['patterns']['P12']['era_split_year'])} (earlier regime)"}
    return {}


def markdown(s: dict) -> str:
    lines = ["# Patterns: summary (aggregates only)", "", f"Generated {s.get('generated_on')} from data built {s.get('data_built_at')}. {s.get('note', '')}", "",
             "| id | pattern | hits | entities | evidence lots | observed vs chance (mean, 95% band) | note |", "|---|---|---|---|---|---|---|"]
    for pid, p in s["patterns"].items():
        nm = p.get("null")
        ch = (f"{nm['observed']} vs {nm['expected_mean']} [{nm['band95'][0]}-{nm['band95'][1]}]" + ("" if nm["distinguishable_from_chance"] or not p["hits"] else " (not distinguishable)")) if nm else "-"
        lines.append(f"| {pid} | {p['name']} | {p['hits']} | {p.get('entities', '-')} | {p.get('evidence_lots', '-')} | {ch} | {p.get('note', '')} |")
    for pid, p in s["patterns"].items():
        lines += ["", f"## {pid} {p['name']}", "", "Thresholds: `" + json.dumps(p["thresholds"]) + "`", "",
                  "By year: " + ", ".join(f"{k}: {v}" for k, v in p.get("by_year", {}).items()),
                  "", "By peer group: " + ", ".join(f"{k}: {v}" for k, v in p.get("by_peer_group", {}).items()),
                  "", "Distribution: `" + json.dumps(p.get("distribution", {}), ensure_ascii=False) + "`"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    opts = {}
    if a and a[0] == "--site-only":   # site/data/indicators.json from the committed summary, no data needed: python -m tenderlens.patterns --site-only [site/data]
        cfg = load_config(DEFAULT_PATH)
        summary = json.loads(Path("reports/patterns_summary.json").read_text(encoding="utf-8"))
        print(write_site(summary, cfg, a[1] if len(a) > 1 else "site/data"))
        return 0
    for k in ("--out", "--only", "--perms", "--site"):
        if k in a:
            i = a.index(k)
            opts[k] = a[i + 1]
            del a[i:i + 2]
    if len(a) != 1:
        print(__doc__)
        return 2
    site = opts.get("--site")
    s = run(a[0], opts.get("--out", "reports"), opts["--only"].split(",") if "--only" in opts else None, int(opts.get("--perms", 100)), site=site)
    if site is not None:
        print(f"public counts: {Path(site) / 'indicators.json'}")
    for pid, p in s["patterns"].items():
        nm = p.get("null")
        print(f"{pid} {p['name']}: {p['hits']} hits" + (f", chance {nm['expected_mean']} [{nm['band95'][0]}-{nm['band95'][1]}]" if nm else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
