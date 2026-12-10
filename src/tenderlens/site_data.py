"""JSON for the static site (``site/``): aggregates only, no buyer or supplier names, no tender codes (the explorer files in ``data/explore/`` are the exception, see ``tenderlens.explore_parquet``).

    python -m tenderlens.site_data <data dir> [<out dir>]       # default out dir: site/data
    python -m tenderlens.site_data --check <site data dir>              # fails if a file is missing or a key could carry a name

``cube.json`` (build product, git-ignored) is what the home page filters and re-adds.
Reads the canonical Parquet tables (``docs/data-model.md``) through DuckDB and re-uses the lot-level tables of ``tenderlens.flags_sql``,
so every number is the one of ``reports/flags_summary.*``. Shares are computed from integer counts (the counts are in the files too).
Population of all shares: lots of awarded tenders with at least one valid (not rejected, not implausible) bid. A flag is a competition indicator, not proof.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from tenderlens import flags_sql as S
from tenderlens.config import DEFAULT_PATH, load_config

MIN_LOTS_PER_ROW = 200           # a year / type with fewer lots is listed under "not shown", shares of tiny groups mislead
DROP_EDGES = (0, 1, 5, 10, 20, 30, 50)   # winner's price drop below the estimate, percent
DROP_BINS = ("0-1", "1-5", "5-10", "10-20", "20-30", "30-50", "50+")   # ids; the page writes the labels
MIN_TENDERS_PER_YEAR = 50        # implausible-bid shares by year: smaller years are not shown
INCOMPLETE_RATIO = 0.6           # a year with fewer than 60% of the next year's tenders is marked "may be incomplete"
CUBE_FILE = "cube.json"          # counts by year x purchase type (x number of valid bids for the price chart): the page's filters add them up (``_cube``)
CUBE_MAX_BYTES = 400_000
PRICE_EDGES = [round(i / 10, 1) for i in range(10)] + list(range(1, 101))   # price chart: bin edges of the drop below the estimate, percent (tenths up to 1, then whole points)
PRICE_BINS = len(PRICE_EDGES) - 1   # 109 bins; two more counts come first: "above the estimate" and "exactly at it"
PRICE_GROUPS = ("1", "2", "3", "4", "5+")   # lots by the number of valid bids
FILES = ("summary.json", "by_year.json", "by_type.json", "price_drop.json", "price_by_bidders.json", "implausible.json", "gallery.json")
RELEASE_FILE = "release.json"   # where the data tables are published; the demo has no release


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 2) if d else None


def _share_row(n, single, elim, sbnd, sb_priced, cheap) -> dict:
    return {"lots": n, "single_bid": single, "single_bid_pct": _pct(single, n),
            "eliminated_to_one": elim, "eliminated_to_one_pct": _pct(elim, n),
            "one_valid_bid_pct": _pct(single + elim, n),
            "single_bid_no_drop": sbnd, "single_bid_no_drop_pct": _pct(sbnd, n),
            "single_bid_no_drop_pct_of_single_bids_with_price": _pct(sbnd, sb_priced),
            "single_bid_no_drop_pct_of_single_bids": _pct(sbnd, single),
            "cheaper_rejected": cheap, "cheaper_rejected_pct": _pct(cheap, n)}


_AGG = """count(*), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim), count(*) FILTER (WHERE sbnd),
         count(*) FILTER (WHERE single AND has_drop), count(*) FILTER (WHERE n_cheap > 0)"""


def _grouped(con, col: str, key: str) -> dict:
    rows, hidden = [], []
    for k, *v in con.execute(f"SELECT {col}, {_AGG} FROM pop GROUP BY 1 ORDER BY 1").fetchall():
        if k is None:
            continue
        if v[0] < MIN_LOTS_PER_ROW:
            hidden.append({key: k, "lots": v[0]})
        else:
            rows.append({key: k, **_share_row(*v)})
    return {"population": "lots of awarded tenders with at least one valid bid", "min_lots_per_row": MIN_LOTS_PER_ROW,
            "rows": rows, "not_shown_too_few_lots": hidden}


def _drop(con) -> dict:
    out = {"population": "awarded lots with a valid first-place bid and a comparable estimate",
           "bins": list(DROP_BINS), "single_bid": None, "competitive": None,
           "definition": {"single_bid": "exactly one real valid bid", "competitive": "two or more valid bids"}}
    case = "CASE " + " ".join(f"WHEN drop_pct < {e} THEN {i}" for i, e in enumerate(DROP_EDGES)) + f" ELSE {len(DROP_EDGES)} END"
    for name, cond in (("single_bid", "single"), ("competitive", "n_valid >= 2")):
        counts = [0] * (len(DROP_BINS) + 1)       # index 0: winning price above the estimate (a handful of lots, not drawn)
        for b, n in con.execute(f"SELECT {case} b, count(*) FROM pop WHERE has_drop AND {cond} GROUP BY 1").fetchall():
            counts[b] = n
        total = sum(counts)
        med = con.execute(f"SELECT median(drop_pct) FROM pop WHERE has_drop AND {cond}").fetchone()[0]
        out[name] = {"lots": total, "lots_above_estimate_not_drawn": counts[0], "counts": counts[1:], "pct": [_pct(c, total) for c in counts[1:]],
                     "median_drop_pct": None if med is None else round(med, 2)}
    return out


def _implausible(con, cfg) -> dict:
    """Aggregates about implausible bids (last price >= ratio x estimate) in awarded tenders. No names, no ids."""
    n_t = con.execute("SELECT count(*) FROM tinfo WHERE grp = 'awarded'").fetchone()[0]
    t_with = con.execute("SELECT count(DISTINCT b.tid) FROM bj b JOIN tinfo t USING (tid) WHERE t.grp = 'awarded' AND b.implausible").fetchone()[0]
    lots_b, lots_with = con.execute("""SELECT count(*), count(*) FILTER (WHERE n_implausible > 0) FROM lotf WHERE grp = 'awarded'""").fetchone()
    nb, ni, nrej, nie = con.execute("""SELECT count(*), count(*) FILTER (WHERE b.implausible), count(*) FILTER (WHERE b.implausible AND b.rejected),
                                              count(*) FILTER (WHERE b.implausible AND b.is_masked)
                                       FROM bj b JOIN tinfo t USING (tid) WHERE t.grp = 'awarded'""").fetchone()
    rows, hidden = [], []
    for y, n, k, ib in con.execute("""
            SELECT year(t.publish_time), count(DISTINCT t.tid), count(DISTINCT t.tid) FILTER (WHERE b.implausible), count(*) FILTER (WHERE b.implausible)
            FROM tinfo t LEFT JOIN bj b USING (tid) WHERE t.grp = 'awarded' AND t.publish_time IS NOT NULL GROUP BY 1 ORDER BY 1""").fetchall():
        (rows if n >= MIN_TENDERS_PER_YEAR else hidden).append({"year": y, "tenders": n, "with_implausible_bid": k, "pct": _pct(k, n), "implausible_bids": ib})
    lrows, lhidden = [], []
    for y, n, k in con.execute("""SELECT year(t.publish_time), count(*), count(*) FILTER (WHERE f.n_implausible > 0)
                                  FROM lotf f JOIN tenders t USING (tid) WHERE f.grp = 'awarded' AND f.n_raw > 0 AND t.publish_time IS NOT NULL GROUP BY 1 ORDER BY 1""").fetchall():
        (lrows if n >= MIN_LOTS_PER_ROW else lhidden).append({"year": y, "lots_with_bids": n, "with_implausible_bid": k, "pct": _pct(k, n)})
    per_firm = [c for (c,) in con.execute("""SELECT count(*) FROM bj b JOIN tinfo t USING (tid)
        WHERE t.grp = 'awarded' AND b.implausible AND b.supplier_id IS NOT NULL AND NOT b.is_masked GROUP BY b.supplier_id ORDER BY 1 DESC""").fetchall()]
    total = sum(per_firm)

    def firms_for(share: float) -> int:
        run = 0
        for i, c in enumerate(per_firm, 1):
            run += c
            if run >= share * total:
                return i
        return 0
    return {"population": "awarded tenders", "ratio": cfg["implausible_bid"]["ratio"],
            "tenders": {"awarded": n_t, "with_implausible_bid": t_with, "pct": _pct(t_with, n_t)},
            "lots": {"with_bids": lots_b, "with_implausible_bid": lots_with, "pct": _pct(lots_with, lots_b)},
            "bids": {"all": nb, "implausible": ni, "pct": _pct(ni, nb), "implausible_rejected_pct": _pct(nrej, ni)},
            "lots_by_year": {"min_lots_per_row": MIN_LOTS_PER_ROW, "rows": lrows, "not_shown_too_few_lots": lhidden},
            "by_year": {"min_tenders_per_row": MIN_TENDERS_PER_YEAR, "rows": rows, "not_shown_too_few_tenders": hidden,
                        "note": "tender-level shares grow with the number of lots per tender; use lots_by_year"},
            "concentration": {"companies": len(per_firm), "bids_by_companies": total, "firms_for_50pct_of_bids": firms_for(0.5),
                              "firms_for_90pct_of_bids": firms_for(0.9), "top10_firms_pct_of_bids": _pct(sum(per_firm[:10]), total),
                              "bids_by_masked_bidders_not_counted_here": nie}}


def price_bin_sql(col: str) -> str:
    """SQL for the index of the histogram count a drop belongs to: 0 above the estimate, 1 exactly at it, then one per bin of ``PRICE_EDGES``."""
    return (f"CASE WHEN {col} < 0 THEN 0 WHEN {col} = 0 THEN 1 WHEN {col} < 1 THEN 2 + CAST(floor({col} * 10) AS INTEGER) "
            f"ELSE 11 + least(CAST(floor({col}) AS INTEGER), {PRICE_BINS - 10}) END")


def _price_by_bidders(con) -> dict:
    """Winner's price drop below the estimate by the number of valid bids (exact quantiles; the page re-adds histograms from the cube)."""
    rows = con.execute("""SELECT least(n_valid, 5) AS k, count(*), count(*) FILTER (WHERE has_drop), median(drop_pct), quantile_cont(drop_pct, 0.25), quantile_cont(drop_pct, 0.75)
                          FROM pop GROUP BY 1 ORDER BY 1""").fetchall()
    r2 = lambda v: None if v is None else round(v, 2)
    return {"population": "lots of awarded tenders with at least one valid bid; the drop is known when the winner (place 1, valid bid) and a comparable estimate exist",
            "drop_pct": "(estimate - winning price) / estimate, in percent; negative when the winning price is above the estimate",
            "groups": [{"valid_bids": PRICE_GROUPS[k - 1], "lots": n, "lots_with_known_drop": nd, "median_drop_pct": r2(med), "p25_drop_pct": r2(q1), "p75_drop_pct": r2(q3)}
                       for k, n, nd, med, q1, q3 in rows]}


def _cube(con) -> dict:
    """Counts the page can filter and re-add, aggregates only. Rows are integer lists indexing ``dims`` (smaller than objects).
    Axes: year of publication, purchase type. (CPV is not an axis: the explorer filters by CPV.)

    - ``lots``:  [year, type, one_bid, all_but_one_rejected, two_or_more_valid, one_bid_no_drop, cheaper_rejected, value_one_bid, value_all_but_one_rejected, value_two_or_more]
                 population ``pop`` (as every share on the site); the three values are the sums of the lots' estimated prices in the main currency (``lot_est``)
    - ``price``: [year, type, valid_bids (0..4 = 1, 2, 3, 4, 5+), above_estimate, exactly_at_estimate, 109 counts for the bins of the price drop (``price_edges``: tenths up to 1%, then whole points)]
                 lots of ``pop`` with a known drop; quantiles are read from these histograms (the error stays inside one bin)
    - ``impl``:  [year, type, lots_with_bids, lots_with_an_implausible_bid, lots_with_one_that_was_not_rejected]: lots of awarded tenders with at least one bid of any kind
    """
    cur = con.execute("SELECT currency FROM lots WHERE currency IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()
    cur = (cur[0] if cur else "").replace("'", "")
    con.execute(f"""CREATE TEMP TABLE lot_est AS SELECT tid, lot_no, estimated_price AS est FROM lots
                    WHERE estimated_price IS NOT NULL AND currency IS NOT DISTINCT FROM '{cur}'""")
    con.execute("""CREATE TEMP TABLE cpop AS SELECT p.*, e.est FROM pop p LEFT JOIN lot_est e USING (tid, lot_no) WHERE p.yr IS NOT NULL AND p.ptype IS NOT NULL""")
    years = sorted(y for (y,) in con.execute("SELECT DISTINCT yr FROM cpop").fetchall())
    types = sorted(t for (t,) in con.execute("SELECT DISTINCT ptype FROM cpop").fetchall())
    yi, ti = ({v: i for i, v in enumerate(x)} for x in (years, types))
    val = lambda cond: f"CAST(coalesce(round(sum(est) FILTER (WHERE {cond})), 0) AS BIGINT)"
    lots = [[yi[y], ti[t], *rest] for y, t, *rest in con.execute(f"""
        SELECT yr, ptype, count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim), count(*) FILTER (WHERE n_valid >= 2),
               count(*) FILTER (WHERE sbnd), count(*) FILTER (WHERE n_cheap > 0), {val('single')}, {val('elim')}, {val('n_valid >= 2')}
        FROM cpop GROUP BY ALL ORDER BY ALL""").fetchall()]
    price_rows: dict[tuple, list[int]] = {}
    for y, t, k, b, n in con.execute(f"""
            SELECT yr, ptype, least(n_valid, 5) - 1,
                   {price_bin_sql("drop_pct")}, count(*)
            FROM cpop WHERE has_drop GROUP BY ALL""").fetchall():
        price_rows.setdefault((yi[y], ti[t], k), [0] * (PRICE_BINS + 2))[b] = n
    price = [list(k) + v for k, v in sorted(price_rows.items())]
    impl = [[yi[y], ti[t], n, k, o] for y, t, n, k, o in con.execute("""
        SELECT year(t.publish_time), t.procurement_type, count(*), count(*) FILTER (WHERE f.n_implausible > 0), count(*) FILTER (WHERE f.n_implausible_valid > 0)
        FROM lotf f JOIN tenders t USING (tid)
        WHERE f.grp = 'awarded' AND f.n_raw > 0 AND t.publish_time IS NOT NULL AND t.procurement_type IS NOT NULL GROUP BY ALL ORDER BY ALL""").fetchall()
        if y in yi and t in ti]
    return {"population": "lots of awarded tenders with at least one valid bid (implausible and test bids are not participants)",
            "min_lots_per_group": MIN_LOTS_PER_ROW, "currency": cur,
            "dims": {"year": years, "type": types},
            "price_groups": list(PRICE_GROUPS), "price_bins": PRICE_BINS, "price_edges": PRICE_EDGES,
            "columns": {"lots": ["year", "type", "one_bid", "all_but_one_rejected", "two_or_more_valid", "one_bid_no_drop", "cheaper_rejected",
                                 "value_one_bid", "value_all_but_one_rejected", "value_two_or_more"],
                        "price": ["year", "type", "valid_bids", "above_estimate", "at_estimate"] + [f"bin_{i}" for i in range(PRICE_BINS)],
                        "impl": ["year", "type", "lots_with_bids", "lots_with_implausible_bid", "lots_with_implausible_bid_not_rejected"]},
            "lots": lots, "price": price, "impl": impl}


def _synthetic(data_dir) -> dict | None:
    """The generator's report (``_build_report.json``): seed and row counts, so the page can say which synthetic run it shows."""
    p = Path(data_dir) / "_build_report.json"
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"seed": r.get("seed")} if r.get("synthetic") else None


SWARM_GROUPS = ("1", "2", "3", "4", "5+")   # gallery: the winner's drop by the number of valid bids
SWARM_POINTS = 160                          # points per group: an even sample over the lots in a fixed order (tid, lot)
CONC_TOP = 20                               # concentration curve: the top 1..20 suppliers of a buyer type
CONC_TYPES = 4                              # the buyer types with most won lots
SMALL_MIN_LOTS = 50                         # small multiples: a year of a buyer type with fewer lots gets no point (a share of a few lots jumps around)


def _gallery(con) -> dict:
    """Aggregates for the home page's charts (no names, no ids): one valid bid by year, lots by month and year, a sample of the winner's price drop
    by the number of valid bids, the concentration of won lots by buyer type, one valid bid by year for every buyer type, and the counts from
    tenders to winners. Every value is a count, a share computed from counts, or a price drop of one lot (rounded to 0.1)."""
    one = [{"year": y, "lots": n, "one_valid_bid": k, "pct": _pct(k, n)} for y, n, k in con.execute(
        "SELECT yr, count(*), count(*) FILTER (WHERE single OR elim) FROM pop WHERE yr IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()]
    season = con.execute("""SELECT year(t.publish_time) AS y, month(t.publish_time) AS m, count(*) FROM lots l JOIN tenders t USING (tid)
                            WHERE t.publish_time IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    years = sorted({y for y, _, _ in season})
    grid = {y: [0] * 12 for y in years}
    for y, m, n in season:
        grid[y][m - 1] = n
    groups = []
    grp = "CASE WHEN n_valid >= 5 THEN '5+' ELSE CAST(n_valid AS VARCHAR) END"
    for g in SWARM_GROUPS:
        n, med = con.execute(f"SELECT count(*), median(drop_pct) FROM pop WHERE has_drop AND {grp} = ?", [g]).fetchone()
        step = max(1, n // SWARM_POINTS)
        pts = [round(float(v), 1) for (v,) in con.execute(f"""SELECT drop_pct FROM (SELECT drop_pct, row_number() OVER (ORDER BY tid, lot_no) - 1 AS i
                   FROM pop WHERE has_drop AND {grp} = ?) WHERE i % {step} = 0 ORDER BY i LIMIT {SWARM_POINTS}""", [g]).fetchall()]
        groups.append({"valid_bids": g, "lots": n, "median": None if med is None else round(float(med), 1), "sample": pts})
    won = """SELECT t.btype, w.supplier_id, coalesce(w.is_ie, FALSE) AS masked FROM pop p JOIN winner w USING (tid, lot_no) JOIN tinfo t USING (tid)"""
    conc = []
    for ty, n in con.execute(f"SELECT btype, count(*) FROM ({won}) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {CONC_TYPES}").fetchall():
        tops = [k for (k,) in con.execute(f"""SELECT count(*) AS k FROM ({won}) WHERE btype = ? AND NOT masked AND supplier_id IS NOT NULL
                                              GROUP BY supplier_id ORDER BY k DESC LIMIT {CONC_TOP}""", [ty]).fetchall()]
        cum, acc = [], 0
        for k in tops:
            acc += k
            cum.append(_pct(acc, n))
        conc.append({"type": ty, "won_lots": n, "top_n_pct": cum})
    small = {}
    for ty, y, n, k in con.execute("""SELECT t.btype, p.yr, count(*), count(*) FILTER (WHERE p.single OR p.elim) FROM pop p JOIN tinfo t USING (tid)
                                      WHERE p.yr IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2""").fetchall():
        small.setdefault(ty, []).append({"year": y, "lots": n, "pct": _pct(k, n) if n >= SMALL_MIN_LOTS else None})
    n_t, n_l, n_b, n_v, n_w = con.execute("""SELECT (SELECT count(*) FROM tenders), (SELECT count(*) FROM lots), (SELECT count(*) FROM bids),
        (SELECT count(*) FROM bj WHERE NOT excluded AND NOT rejected), (SELECT count(*) FROM winner)""").fetchone()
    return {"population": {"one_valid_bid": "lots of awarded tenders with at least one valid bid", "season": "all lots, by the tender's publication month",
                           "swarm": "awarded lots with a valid first-place bid and a comparable estimate", "concentration": "won lots of awarded tenders, by buyer type; masked winners count in the base only",
                           "funnel": "all tenders, lots and bids; valid = not rejected, not implausible, not a test entry; winners = valid first-place bids"},
            "one_valid_bid_by_year": one, "season": {"years": years, "lots": [grid[y] for y in years]},
            "swarm": {"points_per_group": SWARM_POINTS, "groups": groups},
            "concentration": {"top": CONC_TOP, "types": conc},
            "small_multiples": [{"type": ty, "years": rows} for ty, rows in sorted(small.items())], "small_min_lots": SMALL_MIN_LOTS,
            "funnel": [{"step": "tenders", "n": n_t}, {"step": "lots", "n": n_l}, {"step": "bids", "n": n_b}, {"step": "valid_bids", "n": n_v}, {"step": "winners", "n": n_w}]}


def build(data_dir: str | Path, out_dir: str | Path = "site/data", config: dict | None = None, generated_at: datetime | None = None) -> dict:
    cfg = config if config is not None else load_config(DEFAULT_PATH)
    con = S.connect(data_dir)
    try:
        S.prepare(con, cfg)
        con.execute("""CREATE TEMP TABLE pop AS
            SELECT f.*, t.procurement_type AS ptype, year(t.publish_time) AS yr
            FROM lotf f JOIN tenders t USING (tid) WHERE f.grp = 'awarded' AND f.n_valid > 0""")
        total = con.execute(f"SELECT {_AGG} FROM pop").fetchone()
        by_year = _grouped(con, "yr", "year")
        by_type = _grouped(con, "ptype", "type")
        drop = _drop(con)
        med_all = con.execute("SELECT median(drop_pct) FROM pop WHERE has_drop").fetchone()[0]
        med_all = None if med_all is None else round(med_all, 2)
        by_bidders = _price_by_bidders(con)
        implausible = _implausible(con, cfg)
        cube = _cube(con)
        gallery = _gallery(con)
        year_tenders = dict(con.execute("SELECT year(publish_time), count(*) FROM tenders WHERE publish_time IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall())

        n_tenders, n_awarded, n_lots, n_bids, first, last = con.execute("""
            SELECT (SELECT count(*) FROM tenders), (SELECT count(*) FROM tinfo WHERE grp = 'awarded'),
                   (SELECT count(*) FROM lots), (SELECT count(*) FROM bids),
                   (SELECT min(publish_time) FROM tenders), (SELECT max(publish_time) FROM tenders)""").fetchone()
        buyers = con.execute("SELECT count(DISTINCT bkey) FROM tinfo WHERE grp = 'awarded' AND NOT bamb").fetchone()[0]
    finally:
        con.close()

    gen = generated_at or datetime.now(timezone.utc)
    stamp = gen.strftime("%Y-%m-%d")
    row = _share_row(*total)
    shown = [r["year"] for r in by_year["rows"]]
    by_year["tenders_by_year_all_statuses"] = {str(y): year_tenders.get(y, 0) for y in sorted(year_tenders)}
    by_year["unfinished_year"] = None if last is None or (last.month, last.day) >= (12, 31) else last.year   # the year of the newest tender, until it ends
    by_year["possibly_incomplete_years"] = [y for y in shown if y + 1 in year_tenders and year_tenders[y] < INCOMPLETE_RATIO * year_tenders[y + 1]]
    summary = {
        "generated_on": stamp,
        "synthetic": _synthetic(data_dir),
        "tenders_published": {"from": None if first is None else first.strftime("%Y-%m-%d"), "to": None if last is None else last.strftime("%Y-%m-%d")},
        "population": "lots of awarded tenders with at least one valid bid",
        "headline": {"one_valid_bid_pct": row["one_valid_bid_pct"], "single_bid_pct": row["single_bid_pct"],
                     "eliminated_to_one_pct": row["eliminated_to_one_pct"], "lots": row["lots"]},
        "flags": {k: row[k] for k in ("single_bid", "single_bid_pct", "eliminated_to_one", "eliminated_to_one_pct", "single_bid_no_drop", "single_bid_no_drop_pct",
                                      "single_bid_no_drop_pct_of_single_bids_with_price", "single_bid_no_drop_pct_of_single_bids", "cheaper_rejected", "cheaper_rejected_pct")},
        "counts": {"tenders": n_tenders, "awarded_tenders": n_awarded, "lots": n_lots, "bids": n_bids, "buyers_awarded_tenders": buyers},
        "thresholds": {k: cfg[k] for k in ("implausible_bid", "single_bid_no_drop", "peer_groups")},
        "currency": cube["currency"],
        "median_drop_pct": {"single_bid": drop["single_bid"]["median_drop_pct"], "competitive": drop["competitive"]["median_drop_pct"], "all": med_all},
    }
    files = {"summary.json": summary, "by_year.json": by_year, "by_type.json": by_type, "price_drop.json": drop, "price_by_bidders.json": by_bidders, "implausible.json": implausible, "gallery.json": gallery, CUBE_FILE: cube}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        if name == CUBE_FILE:   # one row per line: readable diffs of a big file, still small
            text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        else:
            text = json.dumps(data, ensure_ascii=False, indent=1)
        (out / name).write_text(text + "\n", encoding="utf-8")
    if not (out / RELEASE_FILE).exists():   # the demo publishes no data release: the pages say so
        (out / RELEASE_FILE).write_text(json.dumps({"tag": "none", "published": False, "released_on": None}, indent=1) + "\n", encoding="utf-8")
    return files


FORBIDDEN_KEYS = {"name", "buyer", "procurer", "supplier", "supplier_name", "supplier_id", "code", "tid", "url", "title", "buyer_name"}


def check(data_dir: str | Path, require_cube: bool = False) -> list[str]:
    """Problems found in a site data folder: a missing or broken file, no headline, or a key that could carry a name or an id.
    ``cube.json`` is a build product (not in git): it is checked when present, and must be there with ``require_cube`` (the pages build)."""
    problems: list[str] = []

    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                if str(k).lower() in FORBIDDEN_KEYS:
                    problems.append(f"{where}: key {k!r} may carry a name or id")
                walk(v, where)
        elif isinstance(x, list):
            for v in x:
                walk(v, where)

    for f in FILES + ((CUBE_FILE,) if require_cube or (Path(data_dir) / CUBE_FILE).exists() else ()):
        p = Path(data_dir) / f
        try:
            walk(json.loads(p.read_text(encoding="utf-8")), f)
        except (OSError, ValueError) as e:
            problems.append(f"{f}: {e}")
    cube = Path(data_dir) / CUBE_FILE
    if cube.exists() and cube.stat().st_size > CUBE_MAX_BYTES:
        problems.append(f"{CUBE_FILE}: {cube.stat().st_size} bytes, more than {CUBE_MAX_BYTES}")
    try:
        rel = json.loads((Path(data_dir) / RELEASE_FILE).read_text(encoding="utf-8"))
        if not isinstance(rel.get("published"), bool) or not rel.get("tag"):
            problems.append(f"{RELEASE_FILE}: needs a boolean 'published' and a 'tag'")
    except (OSError, ValueError) as e:
        problems.append(f"{RELEASE_FILE}: {e}")
    try:
        if not json.loads((Path(data_dir) / "summary.json").read_text(encoding="utf-8"))["headline"]["lots"] > 0:
            problems.append("summary.json: no lots")
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"summary.json headline: {e}")
    from tenderlens import published
    problems += published.problems(data_dir)   # no build state or store archive anywhere in the folder (explore/ included)
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--check":
        bad = check(args[1], require_cube=True)
        print("\n".join(bad) if bad else f"{args[1]}: ok")
        return 1 if bad else 0
    if not 1 <= len(args) <= 2:
        print(__doc__)
        return 2
    out = args[1] if len(args) > 1 else "site/data"
    files = build(args[0], out)
    from tenderlens import explore_parquet
    # tenders, lots and bids with names: built for the page (never committed); refuses to run when the privacy gate fails
    ex = explore_parquet.build(args[0], Path(out) / "explore")
    print(f"explorer data -> {Path(out) / 'explore'}/ ({', '.join(f'{f} {b / 1e6:.1f} MB' for f, b in ex['bytes'].items())})")
    if (Path(out).parent / "index.html").exists():
        from tenderlens import site_static
        site_static.write(Path(out).parent)   # keep the English fallback text in index.html in step with the numbers
    h = files["summary.json"]["headline"]
    print(f"{h['one_valid_bid_pct']}% of {h['lots']} lots with one valid bid -> {args[1] if len(args) > 1 else 'site/data'}/ ({', '.join(FILES)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
