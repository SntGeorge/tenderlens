"""Lot-level flags in SQL (DuckDB) over the canonical tables (``docs/data-model.md``), and the aggregate summary.

    python -m tenderlens.flags_sql <data dir> <output prefix, e.g. reports/flags> [config json, default config/flags.json]

Writes ``<prefix>_summary.json`` and ``.md``: aggregates only, no buyer names, no supplier ids. Every flag is a competition indicator, not proof of anything;
formulas, thresholds and caveats: ``docs/flags.md``. Thresholds: ``config/flags.json`` (defaults in ``tenderlens.config``).

Definitions used everywhere (patterns, explorer, entity tables reuse these tables):
  real bid     not a test participant and not implausible (last price incl. VAT at least ``implausible_bid.ratio`` times the estimate)
  valid bid    real and not rejected
  winner       the valid bid at place 1
  price basis  the estimate is compared with the price including VAT; places follow the value excluding VAT
Population of the headline: lots of tenders whose status group is ``awarded``; ``evaluation`` is reported separately.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import duckdb

from tenderlens.config import load_config

FLAG_ORDER = ("single_bid", "eliminated_to_one", "low_price_drop", "single_bid_no_drop")
MAX_PARTICIPANTS_FOR_PAIRS = 50   # a tender with more participants is skipped for co-bidding (pairs grow quadratically)
TABLES = ("buyers", "tenders", "lots", "bids")

FLAGS: dict[str, dict[str, str]] = {
    "single_bid": {
        "title": "Single bid",
        "formula": "exactly 1 real bid submitted in the lot AND it was not rejected",
        "threshold": "n_submitted_real == 1 and n_valid == 1",
        "caveat": "Niche goods, tiny lots, small buyers or a short deadline give single bids without any wrongdoing. "
                  "The share over many lots is the signal; one lot proves nothing.",
    },
    "eliminated_to_one": {
        "title": "All but one eliminated",
        "formula": "2 or more real bids submitted, exactly 1 not rejected",
        "threshold": "n_submitted_real >= 2 and n_valid == 1",
        "caveat": "Rejection is normal when bidders miss documents or bid above the estimate. The tables do not carry the reason. "
                  "Look at WHICH bids were rejected before reading anything into it.",
    },
    "implausible_bid": {
        "title": "Implausible bid (information, not a risk flag)",
        "formula": "a bid whose last price (incl. VAT) is at least `ratio` times the lot's estimated price",
        "threshold": "last_price >= implausible_bid.ratio * estimated_price (default 10)",
        "caveat": "Implausible bids are not counted as participants: single_bid / eliminated_to_one use the real bids only. "
                  "A bid with an extra zero typed by mistake looks the same. An estimate of 0 is not comparable, so such bids stay real.",
    },
    "low_price_drop": {
        "title": "Small price drop with several bidders",
        "formula": "the winner's last price is less than `max_drop_pct` % below the estimated price, with at least `min_valid_bids` valid bids",
        "threshold": "(estimate - winner price) / estimate < low_price_drop.max_drop_pct % and n_valid >= low_price_drop.min_valid_bids",
        "caveat": "In a well-estimated market several honest bidders may stay near the estimate. The estimate may be set from the same prices.",
    },
    "cheaper_rejected": {
        "title": "Cheaper bid rejected",
        "formula": "a real bid was rejected although it was cheaper than the best valid bid (value without VAT) and not above the estimate (price incl. VAT)",
        "threshold": "exists rejected real bid with last_value < best valid last_value and last_price <= estimate",
        "caveat": "Missing documents or a formal non-compliance are common reasons; the tables do not carry the reason.",
    },
    "single_bid_no_drop": {
        "title": "One real bidder and no price drop",
        "formula": "exactly one real bid (valid) and the winner's price is less than `max_drop_pct` % below the estimate",
        "threshold": "single_bid and (estimate - price) / estimate < single_bid_no_drop.max_drop_pct %",
        "caveat": "A buyer may set the estimate close to the market price and a niche supplier bid exactly at it. Both parts are weak alone.",
    },
    "short_submission": {
        "title": "Short bidding window",
        "formula": "fewer than `min_days` days between publish_time and bid_end_time of the tender",
        "threshold": "(bid_end_time - publish_time) < short_submission.min_days days, awarded tenders with both times",
        "caveat": "Rules on the minimum window differ between procurement systems and over time; the share per buyer is the signal, one tender is not. "
                  "Windows below `floor_days` are counted separately as a data check.",
    },
    "repeat_winner": {
        "title": "Repeat winner at a buyer",
        "formula": "one company won at least `min_share` of all the lots the buyer awarded",
        "threshold": "buyer won lots >= repeat_winner.min_won_lots, supplier share >= repeat_winner.min_share, supplier tenders >= repeat_winner.min_tenders",
        "caveat": "A specialised buyer may have one capable supplier. Several lots of one tender are correlated, hence the minimum on tenders. "
                  "Masked bidders (private persons, sole traders) are never listed.",
    },
    "co_bidding": {
        "title": "Co-bidding pair",
        "formula": "two companies take part in the same tenders far more often than independence predicts",
        "threshold": "joint tenders >= co_bidding.min_joint_tenders, joint / min(own tenders) >= co_bidding.min_conditional_share, "
                     "lift >= co_bidding.min_lift, at least co_bidding.min_distinct_buyers buyers",
        "caveat": "Two small firms in one niche meet often by chance; consortia and related companies bid together openly. A hint, not a finding.",
    },
}


def _dec(x) -> str:
    return f"CAST('{Decimal(str(x))}' AS DECIMAL(38,8))"


def _q(path: Path) -> str:
    return str(path).replace("'", "''")


def connect(data_dir: str | Path) -> duckdb.DuckDBPyConnection:
    d = Path(data_dir)
    con = duckdb.connect()
    for t in TABLES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{_q(d / (t + '.parquet'))}')")
    return con


def _reference_tables(con) -> None:
    """``tinfo``: one row per tender with its status group and buyer (``bkey`` = buyer id, ``bname`` = buyer name; ``bamb`` is always false here:
    the canonical data have one id per buyer)."""
    con.execute("""CREATE TEMP TABLE tinfo AS
        SELECT t.tid, t.code, t.status, t.publish_time, t.bid_end_time, t.status_group AS grp, t.buyer_id AS bkey, coalesce(b.name, t.buyer_id) AS bname,
               FALSE AS bamb, coalesce(b.buyer_type, 'other') AS btype
        FROM tenders t LEFT JOIN buyers b USING (buyer_id)""")


def _lot_tables(con, cfg) -> None:
    """Implausible split, lot counts, winner, best valid bid, cheaper-rejected count, price drop: the lot-level formulas."""
    ratio = _dec(cfg["implausible_bid"]["ratio"])
    con.execute(f"""CREATE TEMP TABLE bj AS
        SELECT *, (NOT coalesce(is_test_participant, FALSE) AND comparable AND last_price >= {ratio} * estimated_price) AS implausible,
               coalesce(is_test_participant, FALSE) AS is_test,
               (coalesce(is_test_participant, FALSE) OR (comparable AND last_price >= {ratio} * estimated_price)) AS excluded FROM (
            SELECT *, (estimated_price IS NOT NULL AND estimated_price > 0 AND last_price IS NOT NULL) AS comparable FROM bids)""")
    con.execute("""CREATE TEMP TABLE lot AS
        SELECT tid, lot_no, count(*) AS n_raw,
               count(*) FILTER (WHERE implausible) AS n_implausible,
               count(*) FILTER (WHERE implausible AND NOT rejected) AS n_implausible_valid,
               count(*) FILTER (WHERE NOT excluded) AS n_sub,
               count(*) FILTER (WHERE NOT excluded AND NOT rejected) AS n_valid,
               count(*) FILTER (WHERE NOT excluded AND NOT rejected AND place = 1) AS n_p1
        FROM bj GROUP BY tid, lot_no""")
    con.execute("""CREATE TEMP TABLE winner AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, estimated_price AS est, last_price AS price, comparable,
               supplier_id, supplier_name, is_masked AS is_ie
        FROM bj WHERE NOT excluded AND NOT rejected AND place = 1 ORDER BY tid, lot_no, row_no""")
    con.execute("""CREATE TEMP TABLE ref AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, last_value, currency
        FROM bj WHERE NOT excluded AND NOT rejected ORDER BY tid, lot_no, place NULLS LAST, row_no""")
    con.execute("""CREATE TEMP TABLE cheap AS
        SELECT b.tid, b.lot_no, count(*) AS n FROM bj b JOIN ref r USING (tid, lot_no)
        WHERE NOT b.excluded AND b.rejected AND b.last_value IS NOT NULL AND r.last_value IS NOT NULL AND b.last_value < r.last_value
          AND b.comparable AND b.last_price <= b.estimated_price AND b.currency IS NOT DISTINCT FROM r.currency
        GROUP BY b.tid, b.lot_no""")
    con.execute("""CREATE TEMP TABLE first_valid AS
        SELECT DISTINCT ON (tid, lot_no) tid, lot_no, supplier_id, is_masked AS is_ie
        FROM bids WHERE NOT rejected ORDER BY tid, lot_no, row_no""")
    lo, sb, mv = _dec(cfg["low_price_drop"]["max_drop_pct"]), _dec(cfg["single_bid_no_drop"]["max_drop_pct"]), int(cfg["low_price_drop"]["min_valid_bids"])
    con.execute(f"""CREATE TEMP TABLE lotf AS
        SELECT l.*, t.code, t.grp, t.bkey, t.bname, t.bamb,
               CASE WHEN l.n_valid = 0 THEN 'no_valid_bid' WHEN l.n_p1 > 0 THEN 'won' ELSE 'winner_unclear' END AS outcome,
               (l.n_sub = 1 AND l.n_valid = 1) AS single, (l.n_sub >= 2 AND l.n_valid = 1) AS elim,
               coalesce(c.n, 0) AS n_cheap,
               (w.tid IS NOT NULL AND w.comparable) AS has_drop,
               CASE WHEN w.tid IS NOT NULL AND w.comparable THEN CAST((w.est - w.price) * 100 AS DOUBLE) / CAST(w.est AS DOUBLE) END AS drop_pct,
               (w.tid IS NOT NULL AND w.comparable AND l.n_valid >= {mv}) AS in_drop_pop,
               (w.tid IS NOT NULL AND w.comparable AND l.n_valid >= {mv} AND (w.est - w.price) * 100 < {lo} * w.est) AS low_drop,
               (l.n_sub = 1 AND l.n_valid = 1 AND w.tid IS NOT NULL AND w.comparable AND (w.est - w.price) * 100 < {sb} * w.est) AS sbnd
        FROM lot l JOIN tinfo t USING (tid) LEFT JOIN winner w USING (tid, lot_no) LEFT JOIN cheap c USING (tid, lot_no)""")


def prepare(con, cfg) -> None:
    """Every shared temp table (``tinfo``, ``bj``, ``lot``, ``winner``, ``ref``, ``cheap``, ``first_valid``, ``lotf``)."""
    _reference_tables(con)
    _lot_tables(con, cfg)


# ---- summary ----------------------------------------------------------------------------------------------------------------------------------

def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, max(0, round(p / 100 * (len(sorted_vals) - 1))))
    return round(sorted_vals[i], 2)


def _group_summary(c: Counter) -> dict:
    base = c["lots_with_valid_bid"]

    def pct(x: int) -> float:
        return round(100 * x / base, 2) if base else 0.0

    return {"tenders": c["tenders"], "lots_with_bids": c["lots_with_bids"], "lots_with_valid_bid": base,
            "lots_no_valid_bid": c["outcome_no_valid_bid"], "lots_only_implausible_bids": c["lots_only_implausible_bids"],
            "single_bid": c["single_bid"], "single_bid_pct": pct(c["single_bid"]),
            "eliminated_to_one": c["eliminated_to_one"], "eliminated_to_one_pct": pct(c["eliminated_to_one"]),
            "single_bid_no_drop": c["single_bid_no_drop"], "single_bid_no_drop_pct": pct(c["single_bid_no_drop"]),
            "cheaper_rejected": c["cheaper_rejected"], "cheaper_rejected_pct": pct(c["cheaper_rejected"]),
            "exactly_one_valid_pct": pct(c["single_bid"] + c["eliminated_to_one"])}


_BINS = [("under 10%", 0, 10), ("10-25%", 10, 25), ("25-50%", 25, 50), ("50-75%", 50, 75), ("75% and over", 75, 101)]


def _buyers_overview(buyer_rows: list[dict], min_lots: int) -> dict:
    """Counts only: no buyer names, no ids."""
    ranked = [b for b in buyer_rows if b["lots_with_valid_bid"] >= min_lots]

    def bins(f: str) -> dict:
        return {label: sum(lo <= b[f] < hi for b in ranked) for label, lo, hi in _BINS}

    return {"buyers_with_lots_in_awarded_tenders": len(buyer_rows),
            "buyers_with_a_single_bid_lot": sum(b["single_bid"] > 0 for b in buyer_rows),
            "buyers_with_an_all_but_one_eliminated_lot": sum(b["eliminated_to_one"] > 0 for b in buyer_rows),
            "ranked_buyers_min_lots": min_lots, "ranked_buyers": len(ranked),
            "ranked_buyers_by_single_bid_share": bins("single_bid_pct"),
            "ranked_buyers_by_all_but_one_eliminated_share": bins("eliminated_to_one_pct")}


def _short_submission(con, cfg) -> dict:
    c = cfg["short_submission"]
    lo, floor = float(c["min_days"]), float(c["floor_days"])
    rows = con.execute("""SELECT bkey, (epoch(bid_end_time) - epoch(publish_time)) / 86400.0 FROM tinfo
                          WHERE grp = 'awarded' AND publish_time IS NOT NULL AND bid_end_time IS NOT NULL""").fetchall()
    days = sorted(d for _, d in rows)
    n = len(days)
    edges = sorted({floor, lo, 8.0, 10.0, 15.0})
    labels = [f"< {edges[0]:g}"] + [f"{a:g} to < {b:g}" for a, b in zip(edges, edges[1:])] + [f"{edges[-1]:g} and over"]
    hist = dict.fromkeys(labels, 0)
    for d in days:
        hist[labels[sum(d >= e for e in edges)]] += 1
    per: dict[str, list[int]] = {}
    for k, d in rows:
        per.setdefault(k, [0, 0])
        per[k][0] += 1
        per[k][1] += d < lo
    ev = {k: v for k, v in per.items() if v[0] >= int(c["buyer_min_tenders"])}
    flagged = sum(d < lo for d in days)
    return {"population": "awarded tenders with both times", "tenders_with_times": n, "flagged": flagged,
            "flagged_pct": round(100 * flagged / n, 2) if n else 0.0, "below_floor": sum(d < floor for d in days),
            "days_percentiles": {str(p): percentile(days, p) for p in (1, 5, 10, 25, 50, 75, 90, 99)}, "days_histogram": hist,
            "buyers": {"min_tenders": int(c["buyer_min_tenders"]), "min_share_pct": round(100 * float(c["buyer_min_share"])),
                       "evaluated": len(ev), "typically_short": sum(1 for v in ev.values() if v[1] / v[0] >= float(c["buyer_min_share"]))}}


def analyse_connection(con, cfg: dict) -> dict:
    prepare(con, cfg)
    min_lots = int(cfg["min_lots_for_buyer_ranking"])
    summary: dict = {"flag_definitions": FLAGS, "thresholds": cfg, "groups": {}}
    rows = con.execute("""SELECT grp, count(*), count(*) FILTER (WHERE n_sub = 0), count(*) FILTER (WHERE outcome = 'no_valid_bid'),
                                 count(*) FILTER (WHERE n_valid > 0), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim),
                                 count(*) FILTER (WHERE sbnd), count(*) FILTER (WHERE n_valid > 0 AND n_cheap > 0)
                          FROM lotf WHERE grp IN ('awarded', 'evaluation') GROUP BY grp""").fetchall()
    tenders = dict(con.execute("SELECT grp, count(*) FROM tinfo GROUP BY grp").fetchall())
    by_grp = {r[0]: r for r in rows}
    for g in ("awarded", "evaluation"):
        r = by_grp.get(g, (g, 0, 0, 0, 0, 0, 0, 0, 0))
        summary["groups"][g] = _group_summary(Counter({
            "tenders": tenders.get(g, 0), "lots_with_bids": r[1], "lots_only_implausible_bids": r[2], "outcome_no_valid_bid": r[3],
            "lots_with_valid_bid": r[4], "single_bid": r[5], "eliminated_to_one": r[6], "single_bid_no_drop": r[7], "cheaper_rejected": r[8]}))
    buyer_rows = [{"lots_with_valid_bid": n, "single_bid": sb, "single_bid_pct": round(100 * sb / n, 1), "eliminated_to_one": el,
                   "eliminated_to_one_pct": round(100 * el / n, 1)}
                  for n, sb, el in con.execute("""SELECT count(*), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim)
                                                  FROM lotf WHERE grp = 'awarded' AND n_valid > 0 GROUP BY bkey""").fetchall()]
    summary["min_lots_for_buyer_ranking"] = min_lots
    summary["buyers_overview"] = _buyers_overview(buyer_rows, min_lots)
    by_status = {}
    for st, grp, n, sb, el in con.execute("""SELECT t.status, any_value(t.grp), count(*), count(*) FILTER (WHERE l.single), count(*) FILTER (WHERE l.elim)
                                             FROM lotf l JOIN tinfo t USING (tid) WHERE l.n_valid > 0 GROUP BY t.status""").fetchall():
        by_status[str(st)] = {"group": grp, "lots_with_valid_bid": n, "single_bid": sb, "single_bid_pct": round(100 * sb / n, 1),
                              "eliminated_to_one": el, "eliminated_to_one_pct": round(100 * el / n, 1)}
    summary["by_tender_status"] = dict(sorted(by_status.items(), key=lambda kv: -kv[1]["lots_with_valid_bid"]))
    e = con.execute("""SELECT count(*), count(*) FILTER (WHERE n_implausible > 0), coalesce(sum(n_implausible), 0), coalesce(sum(n_implausible_valid), 0),
                              count(*) FILTER (WHERE n_implausible > 0 AND n_valid = 0), count(*) FILTER (WHERE n_implausible > 0 AND n_valid = 1),
                              count(*) FILTER (WHERE n_implausible > 0 AND n_valid >= 2), count(*) FILTER (WHERE in_drop_pop),
                              count(*) FILTER (WHERE low_drop), count(*) FILTER (WHERE single AND has_drop), count(*) FILTER (WHERE sbnd),
                              count(*) FILTER (WHERE n_sub > n_valid AND n_valid > 0), count(*) FILTER (WHERE n_valid > 0 AND n_cheap > 0)
                       FROM lotf WHERE grp = 'awarded'""").fetchone()
    drops = [d for (d,) in con.execute("SELECT drop_pct FROM lotf WHERE grp = 'awarded' AND has_drop ORDER BY drop_pct").fetchall()]
    g = summary["groups"]["awarded"]
    summary["extra_flags"] = {
        "population": "awarded tenders",
        "implausible_bid": {"lots_with_bids": e[0], "lots_with_implausible_bids": e[1], "lots_with_implausible_bids_pct": round(100 * e[1] / e[0], 2) if e[0] else 0.0,
                            "implausible_bids": int(e[2]), "implausible_bids_not_rejected": int(e[3]),
                            "implausible_lots_by_real_valid_bids": {"0": e[4], "1": e[5], "2 or more": e[6]}},
        "cheaper_rejected": {"lots_with_valid_bid": g["lots_with_valid_bid"], "lots_with_a_rejected_real_bid": e[11], "flagged": e[12],
                             "flagged_pct_of_lots_with_valid_bid": g["cheaper_rejected_pct"],
                             "flagged_pct_of_lots_with_a_rejected_bid": round(100 * e[12] / e[11], 2) if e[11] else 0.0},
        "single_bid_no_drop": {"single_bid_lots_with_comparable_price": e[9], "flagged": e[10], "flagged_pct_of_those": round(100 * e[10] / e[9], 2) if e[9] else 0.0},
        "low_price_drop": {"lots_in_population": e[7], "flagged": e[8], "flagged_pct": round(100 * e[8] / e[7], 2) if e[7] else 0.0,
                           "winner_drop_percentiles_pct": {str(p): percentile(drops, p) for p in (1, 5, 10, 25, 50, 75, 90)}},
        "short_submission": _short_submission(con, cfg),
        "repeat_winner": _repeat_winners(con, cfg),
        "co_bidding": _co_bidding(con, cfg),
    }
    return summary


def _repeat_winners(con, cfg) -> dict:
    c = cfg["repeat_winner"]
    con.execute("""CREATE OR REPLACE TEMP TABLE rw AS SELECT w.tid, w.lot_no, t.bkey, w.supplier_id, w.is_ie
                   FROM winner w JOIN tinfo t USING (tid) WHERE t.grp = 'awarded'""")
    con.execute(f"CREATE OR REPLACE TEMP TABLE rw_b AS SELECT bkey, count(*) AS won FROM rw GROUP BY bkey HAVING count(*) >= {int(c['min_won_lots'])}")
    pairs = con.execute(f"""SELECT r.bkey, r.supplier_id, count(*) AS lots FROM rw r JOIN rw_b b USING (bkey)
                            WHERE NOT r.is_ie AND r.supplier_id IS NOT NULL GROUP BY r.bkey, r.supplier_id, b.won
                            HAVING count(*) >= {float(c['min_share'])} * b.won AND count(DISTINCT r.tid) >= {int(c['min_tenders'])}""").fetchall()
    total = con.execute("SELECT coalesce(sum(won), 0) FROM rw_b").fetchone()[0]
    in_pairs = sum(p[2] for p in pairs)
    return {"buyers_with_won_lots": con.execute("SELECT count(DISTINCT bkey) FROM rw").fetchone()[0],
            "buyers_evaluated": con.execute("SELECT count(*) FROM rw_b").fetchone()[0], "buyers_flagged": len({p[0] for p in pairs}),
            "pairs_flagged": len(pairs), "won_lots_in_evaluated_buyers": int(total), "won_lots_in_flagged_pairs": in_pairs,
            "won_lots_in_flagged_pairs_pct": round(100 * in_pairs / total, 2) if total else 0.0}


def _co_bidding(con, cfg) -> dict:
    c = cfg["co_bidding"]
    mj = int(c["min_joint_tenders"])
    con.execute("""CREATE OR REPLACE TEMP TABLE tp AS
        SELECT DISTINCT b.tid, b.supplier_id AS sid FROM bj b JOIN tinfo t USING (tid)
        WHERE t.grp = 'awarded' AND NOT b.excluded AND b.supplier_id IS NOT NULL AND NOT b.is_masked""")
    skipped = con.execute(f"SELECT count(*) FROM (SELECT tid FROM tp GROUP BY tid HAVING count(*) > {MAX_PARTICIPANTS_FOR_PAIRS})").fetchone()[0]
    con.execute(f"""CREATE OR REPLACE TEMP TABLE tp2 AS SELECT tp.tid, tp.sid, t.bkey FROM tp JOIN tinfo t USING (tid)
                    WHERE tp.tid IN (SELECT tid FROM tp GROUP BY tid HAVING count(*) <= {MAX_PARTICIPANTS_FOR_PAIRS})""")
    n_total = con.execute("SELECT count(DISTINCT tid) FROM tp2").fetchone()[0]
    con.execute(f"CREATE OR REPLACE TEMP TABLE cand AS SELECT sid, count(*) AS n FROM tp2 GROUP BY sid HAVING count(*) >= {mj}")
    pairs = con.execute(f"""SELECT a.sid, b.sid, count(*), count(DISTINCT a.bkey), any_value(ca.n), any_value(cb.n)
        FROM tp2 a JOIN tp2 b ON a.tid = b.tid AND a.sid < b.sid JOIN cand ca ON ca.sid = a.sid JOIN cand cb ON cb.sid = b.sid
        GROUP BY a.sid, b.sid HAVING count(*) >= {mj}""").fetchall()
    flagged = [(a, b) for a, b, j, nb, na, nbb in pairs
               if j / min(na, nbb) >= float(c["min_conditional_share"]) and j * n_total / (na * nbb) >= float(c["min_lift"]) and nb >= int(c["min_distinct_buyers"])]
    return {"tenders_considered": n_total, "tenders_skipped_too_many_participants": skipped,
            "suppliers_with_enough_tenders": con.execute("SELECT count(*) FROM cand").fetchone()[0],
            "pairs_with_enough_joint_tenders": len(pairs), "pairs_flagged": len(flagged),
            "suppliers_in_flagged_pairs": len({a for a, _ in flagged} | {b for _, b in flagged})}


def analyse(data_dir: str | Path, config: dict | None = None) -> dict:
    cfg = config or load_config(None)
    con = connect(data_dir)
    try:
        return analyse_connection(con, cfg)
    finally:
        con.close()


def to_markdown(s: dict) -> str:
    def table(rows, head):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])

    L = ["# Flags: aggregate summary", "", "_Generated by `python -m tenderlens.flags_sql`. Aggregates only. Every flag is a competition indicator, not proof; see `docs/flags.md`._", ""]
    for k, d in s["flag_definitions"].items():
        L.append(f"- **{d['title']}** (`{k}`): {d['formula']}. Caveat: {d['caveat']}")
    L += ["", "## Share of lots by tender group", "", "Denominator = lots with at least one valid bid.", "",
          table([(g, v["tenders"], v["lots_with_bids"], v["lots_no_valid_bid"], v["lots_with_valid_bid"], f"{v['single_bid']} ({v['single_bid_pct']}%)",
                  f"{v['eliminated_to_one']} ({v['eliminated_to_one_pct']}%)") for g, v in s["groups"].items()],
                ("tender group", "tenders", "lots with bids", "no valid bid", "lots with valid bid", "single bid", "all but one eliminated")), ""]
    e = s["extra_flags"]
    L += ["## More flags (awarded tenders)", "", "```json", json.dumps({k: v for k, v in e.items() if k != "population"}, indent=1), "```", ""]
    return "\n".join(L)


def write_outputs(s: dict, prefix: Path) -> None:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_name(prefix.name + "_summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    prefix.with_name(prefix.name + "_summary.md").write_text(to_markdown(s), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print(__doc__)
        return 2
    write_outputs(analyse(args[0], load_config(args[2] if len(args) == 3 else "config/flags.json")), Path(args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
