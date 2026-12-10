"""Data for the explorer page (``site/explore.html``): three Parquet files that the browser reads with DuckDB-WASM over HTTP Range requests.

    python -m tenderlens.explore_parquet <data dir> [<out dir, default site/data/explore>]
    python -m tenderlens.explore_parquet --check <explore dir>

Files (zstd, row groups of about ROW_GROUP rows, every file sorted by ``year, tid``; ``tid`` and ``year`` min/max statistics let the
browser fetch only the row groups a query needs):
  tenders.parquet  one row per tender: tid, year, published, code, buyer, title, type, status, status_group, n_lots, currency, sum_estimate,
                   n_lots_one_valid_bid, cpv_divisions (list of 2-digit CPV divisions of its lots, "--" = a lot without CPV), and five yes/no
                   columns: true when at least one lot of the tender has the property (definitions below)
  lots.parquet     one row per lot: tid, year, lot_no, title, cpv, cpv_division, estimate, currency, n_bids, n_valid_bids, the same five yes/no columns, and
                   implausible_bid_not_rejected, below_estimate_pct (winner's price below the estimate, comparable prices), type, status_group (of its tender)
  bids.parquet     one row per participant per lot: tid, year, lot_no, name, place, value, vat_pct, price, rejected, org_key, below_estimate_pct, implausible, test_entry

Yes/no columns (the formulas of ``tenderlens.flags_sql``, thresholds from ``config/flags.json``; "yes" is a fact about the bids, not a verdict):
  one_valid_bid              exactly one counted bid and it was not rejected
  all_but_one_rejected       two or more counted bids, exactly one of them not rejected
  one_valid_bid_no_price_drop  one valid bid and the winning price is below the estimate by less than the configured percentage
  cheaper_bid_rejected       a rejected bid was cheaper than the best valid one and not above the estimate
  implausible_bid            a bid at or above the configured multiple of the estimate (such bids are not counted as participants)
Money: ``value`` is the last bid without VAT, ``price`` the last bid with VAT. ``name`` is exactly as in the bids table (masked bidders show the
mask text); supplier ids are not published (``org_key`` is a short hash). ``build`` runs ``privacy.check_bids`` first and refuses to write anything
if it fails; ``check`` looks at every published name again in the finished files.
Size: the three files together stay below MAX_TOTAL_BYTES and none is above MAX_FILE_BYTES (GitHub Pages and release-asset limits).
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

from tenderlens import entities
from tenderlens import flags_sql as S
from tenderlens import privacy
from tenderlens.config import DEFAULT_PATH, load_config

ROW_GROUP = 50_000
MAX_TOTAL_BYTES = 60 * 1_000_000
MAX_FILE_BYTES = 90 * 1_000_000
NO_CPV = "--"
FLAG_COLUMNS = ("one_valid_bid", "all_but_one_rejected", "one_valid_bid_no_price_drop", "cheaper_bid_rejected", "implausible_bid")
COLUMNS = {
    "tenders": ("tid", "year", "published", "publish_time", "bid_end_time", "auction_time", "window_days", "code", "buyer", "title", "type", "status", "status_group", "n_lots", "currency", "sum_estimate",
                "n_lots_one_valid_bid", "cpv_divisions") + FLAG_COLUMNS + ("buyer_key",),
    "lots": ("tid", "year", "lot_no", "title", "cpv", "cpv_division", "estimate", "currency", "n_bids", "n_valid_bids") + FLAG_COLUMNS
            + ("implausible_bid_not_rejected", "below_estimate_pct", "type", "status_group"),
    "bids": ("tid", "year", "lot_no", "name", "place", "value", "vat_pct", "price", "rejected", "org_key", "below_estimate_pct", "implausible", "test_entry"),
}
FILES = tuple(f"{k}.parquet" for k in COLUMNS)
ENTITY_FILES = entities.ENTITY_FILES   # organisations, buyers and their links (tenderlens.entities); built together with the three files above
# words that would mean a verdict; none of them may appear in a column name (the yes/no columns above are named after what they measure)
JUDGEMENT_WORDS = ("flag", "risk", "decoy", "junk", "suspicious", "anomal", "red_", "corrupt", "pattern", "score", "rotation", "cover", "collus", "rigg", "cartel", "fraud", "shell")


def _copy(con, query: str, path: Path, order: str, cols: str = "*") -> None:
    p = str(path).replace("'", "''")
    con.execute(f"COPY (SELECT {cols} FROM ({query}) ORDER BY {order}) TO '{p}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ROW_GROUP})")


def build(data_dir: str | Path, out_dir: str | Path = "site/data/explore", *, config: dict | None = None, pairs_path: str | Path | None = None,
          markers_path: str | Path | None = privacy.DEFAULT_PATH) -> dict:
    src, out = Path(data_dir), Path(out_dir)
    cfg = config if config is not None else load_config(DEFAULT_PATH)
    con = S.connect(src)
    try:
        bids = str(src / "bids.parquet").replace("'", "''")
        problems = privacy.check_bids(con, f"read_parquet('{bids}')", privacy.load_markers(markers_path))
        if problems:
            raise ValueError("explorer data not built: " + "; ".join(problems))
        S.prepare(con, cfg)
        entities.prepare(con)
        out.mkdir(parents=True, exist_ok=True)
        for old in list(out.glob("*.parquet")) + list(out.glob("lots_bids_*.json")) + [out / "tenders.json", out / "shards.json"]:
            if old.exists():
                old.unlink()   # files of an earlier build (including the old JSON shards) must not stay published
        con.execute(f"""CREATE TEMP TABLE xlot AS
            SELECT l.tid, l.lot_no, l.title, nullif(trim(l.cpv), '') AS cpv, l.estimated_price AS est, l.currency AS cur FROM lots l""")
        con.execute(f"""CREATE TEMP TABLE xlotf AS
            SELECT x.*, coalesce(left(x.cpv, 2), '{NO_CPV}') AS cpv2, coalesce(f.n_raw, 0) AS n_bids, coalesce(f.n_valid, 0) AS n_valid,
                   coalesce(f.single, FALSE) AS one_valid_bid, coalesce(f.elim, FALSE) AS all_but_one_rejected,
                   coalesce(f.sbnd, FALSE) AS one_valid_bid_no_price_drop, coalesce(f.n_cheap > 0, FALSE) AS cheaper_bid_rejected,
                   coalesce(f.n_implausible > 0, FALSE) AS implausible_bid, coalesce(f.n_implausible_valid > 0, FALSE) AS implausible_bid_not_rejected,
                   CASE WHEN f.has_drop THEN round(CAST(f.drop_pct AS DOUBLE), 2) END AS below_pct
            FROM xlot x LEFT JOIN lotf f USING (tid, lot_no)""")
        year = "coalesce(year(t.publish_time), 0)"
        flags = ", ".join(FLAG_COLUMNS)
        _copy(con, f"""
            SELECT CAST(t.tid AS INTEGER) AS tid, CAST({year} AS SMALLINT) AS year, CAST(t.publish_time AS DATE) AS published, t.publish_time, t.bid_end_time, t.auction_time,
                   CASE WHEN t.publish_time IS NOT NULL AND t.bid_end_time IS NOT NULL THEN round(CAST(epoch(t.bid_end_time - t.publish_time) / 86400.0 AS DOUBLE), 2) END AS window_days, t.code, m.bname AS buyer, t.title,
                   t.procurement_type AS type, t.status, m.grp AS status_group,
                   CAST(coalesce(a.n_lots, 0) AS INTEGER) AS n_lots, CASE WHEN a.n_cur > 1 THEN 'mixed' ELSE a.cur END AS currency,
                   CASE WHEN a.n_cur = 1 THEN round(CAST(a.total AS DOUBLE), 2) END AS sum_estimate,
                   CAST(coalesce(a.n_one, 0) AS INTEGER) AS n_lots_one_valid_bid, coalesce(a.cpvs, []::VARCHAR[]) AS cpv_divisions,
                   {", ".join(f"coalesce(a.{c}, FALSE) AS {c}" for c in FLAG_COLUMNS)}, tb.buyer_key
            FROM tenders t LEFT JOIN (SELECT tid AS btid, buyer_key FROM tbuy) tb ON tb.btid = t.tid JOIN tinfo m USING (tid)
            LEFT JOIN (SELECT tid, count(*) AS n_lots, count(*) FILTER (WHERE n_valid = 1) AS n_one, count(DISTINCT cur) AS n_cur, any_value(cur) AS cur,
                              sum(est) AS total, list_sort(list(DISTINCT cpv2)) AS cpvs, {", ".join(f"bool_or({c}) AS {c}" for c in FLAG_COLUMNS)}
                       FROM xlotf GROUP BY tid) a USING (tid)""", out / "tenders.parquet", "year, tid")
        _copy(con, f"""
            SELECT CAST(x.tid AS INTEGER) AS tid, CAST({year} AS SMALLINT) AS year, CAST(x.lot_no AS INTEGER) AS lot_no, x.title, x.cpv, x.cpv2 AS cpv_division,
                   round(CAST(x.est AS DOUBLE), 2) AS estimate, x.cur AS currency, CAST(x.n_bids AS INTEGER) AS n_bids, CAST(x.n_valid AS INTEGER) AS n_valid_bids,
                   {", ".join("x." + c for c in FLAG_COLUMNS)}, x.implausible_bid_not_rejected, x.below_pct AS below_estimate_pct, t.procurement_type AS type, m.grp AS status_group
            FROM xlotf x JOIN tenders t USING (tid) JOIN tinfo m USING (tid)""", out / "lots.parquet", "year, tid, lot_no")
        _copy(con, f"""
            SELECT CAST(b.tid AS INTEGER) AS tid, CAST({year} AS SMALLINT) AS year, CAST(b.lot_no AS INTEGER) AS lot_no, b.supplier_name AS name, CAST(b.place AS INTEGER) AS place,
                   round(CAST(b.last_value AS DOUBLE), 2) AS value, round(CAST(b.last_vat_pct AS DOUBLE), 4) AS vat_pct,
                   round(CAST(b.last_price AS DOUBLE), 2) AS price, coalesce(b.rejected, FALSE) AS rejected, om.org_key,
                   CASE WHEN b.comparable THEN round(CAST((b.estimated_price - b.last_price) * 100 / b.estimated_price AS DOUBLE), 2) END AS below_estimate_pct,
                   b.implausible, b.is_test AS test_entry, b.row_no
            FROM bj b JOIN tenders t USING (tid) LEFT JOIN orgmap om ON om.supplier_id = b.supplier_id""", out / "bids.parquet", "year, tid, lot_no, place NULLS LAST, row_no", ", ".join(COLUMNS["bids"]))   # row_no only breaks ties
        counts = {k: con.execute(f"SELECT count(*) FROM read_parquet('{str(out / (k + '.parquet')).replace(chr(39), chr(39) * 2)}')").fetchone()[0] for k in COLUMNS}
        ent = entities.write_tables(con, out, cfg, pairs_path)
    finally:
        con.close()
    return {"rows": {**counts, **ent["rows"]}, "bytes": {f: (out / f).stat().st_size for f in FILES + ENTITY_FILES}}


def check(explore_dir: str | Path, markers_path: str | Path | None = privacy.DEFAULT_PATH) -> list[str]:
    """Problems: a missing or oversized file, columns other than the documented ones, a verdict-like column name, rows not sorted by year and tid,
    a participant name that looks like a private person or sole trader (or shows no legal form: strict rule) and is not masked."""
    d, problems = Path(explore_dir), []
    con = duckdb.connect()
    total = sum((d / f).stat().st_size for f in ENTITY_FILES if (d / f).exists())
    markers = privacy.load_markers(markers_path)
    problems += entities.check(d)
    for f in ENTITY_FILES:
        if (d / f).exists() and (d / f).stat().st_size > MAX_FILE_BYTES:
            problems.append(f"{f} is {(d / f).stat().st_size} bytes, above {MAX_FILE_BYTES}")
    try:
        for kind, cols in COLUMNS.items():
            p = d / f"{kind}.parquet"
            q = str(p).replace("'", "''")
            if not p.exists():
                problems.append(f"{p.name}: missing")
                continue
            size = p.stat().st_size
            total += size
            if size > MAX_FILE_BYTES:
                problems.append(f"{p.name} is {size} bytes, above {MAX_FILE_BYTES}")
            try:
                got = tuple(r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{q}')").fetchall())
            except duckdb.Error as e:
                problems.append(f"{p.name}: {e}")
                continue
            if got != cols:
                problems.append(f"{p.name}: columns {list(got)} differ from the documented {list(cols)}")
            for w in JUDGEMENT_WORDS:
                hit = [c for c in got if w in c]
                if hit:
                    problems.append(f"{p.name}: column names with a judgement word {w!r}: {hit}")
            bad = con.execute(f"""SELECT count(*) FROM (SELECT year, tid, lag(year) OVER w AS py, lag(tid) OVER w AS pt FROM (SELECT *, file_row_number AS rn
                                  FROM read_parquet('{q}', file_row_number = true)) WINDOW w AS (ORDER BY rn))
                                  WHERE py IS NOT NULL AND (year < py OR (year = py AND tid < pt))""").fetchone()[0]
            if bad:
                problems.append(f"{p.name}: {bad} rows are not sorted by year, tid")
        if total > MAX_TOTAL_BYTES:
            problems.append(f"the Parquet files together are {total} bytes, above {MAX_TOTAL_BYTES}")
        bp = d / "bids.parquet"
        if bp.exists() and not any(x.startswith("bids.parquet:") for x in problems):
            q = str(bp).replace("'", "''")
            names = [r[0] for r in con.execute(f"SELECT DISTINCT name FROM read_parquet('{q}') WHERE name IS NOT NULL").fetchall()]
            names = [n for n in names if n != privacy.TEST_NAME]
            n_ie = sum(1 for n in names if privacy.mask_reason(n, markers) == "person")
            n_nf = sum(1 for n in names if privacy.mask_reason(n, markers) == "no_legal_form")
            if con.execute(f"SELECT count(*) FROM read_parquet('{q}') WHERE org_key IS NOT NULL AND name = ?", [privacy.MASK_TEXT]).fetchone()[0]:
                problems.append("bids.parquet: a masked bid carries an org_key")
            if n_ie:
                problems.append(f"bids.parquet: {n_ie} participant names look like private persons or sole traders and are not masked")
            if n_nf:
                problems.append(f"bids.parquet: {n_nf} participant names show no legal form and are not masked (strict rule)")
    finally:
        con.close()
    from tenderlens import published
    return problems + published.problems(d)


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if len(a) >= 2 and a[0] == "--check":
        bad = check(a[1])
        print("\n".join(bad) if bad else f"{a[1]}: ok")
        return 1 if bad else 0
    if not 1 <= len(a) <= 2:
        print(__doc__)
        return 2
    res = build(a[0], a[1] if len(a) > 1 else "site/data/explore")
    print(", ".join(f"{f}: {res['rows'][f.split('.')[0]]} rows, {b / 1e6:.1f} MB" for f, b in res["bytes"].items()) + f"; {sum(res['bytes'].values()) / 1e6:.1f} MB in all")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
