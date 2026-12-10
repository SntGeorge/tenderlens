"""The generator: canonical schema, same output for the same seed, the privacy gate passes, and the engine finds every planted case."""
from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from tenderlens.synth import truth
from tenderlens.synth.generate import MASK_TEXT, PARAMS, generate
from tenderlens import privacy

ROOT = Path(__file__).resolve().parents[1]


def documented_columns() -> dict[str, list[str]]:
    """Columns of every table in docs/data-model.md (the first column of each table; ``a``, ``b`` cells list several columns)."""
    text = (ROOT / "docs" / "data-model.md").read_text(encoding="utf-8")
    out = {}
    for name, body in re.findall(r"^## (\w+)(?: \(optional\))?\n(.*?)(?=^## |\Z)", text, flags=re.S | re.M):
        cols = []
        for row in re.findall(r"^\| (`[^|]+`) \|", body, flags=re.M):
            cols += re.findall(r"`(\w+)`", row)
        if cols:
            out[name] = cols
    return out


def test_tables_have_exactly_the_documented_columns(synthetic):
    doc = documented_columns()
    assert set(doc) == {"buyers", "tenders", "lots", "bids", "bids_live"}
    for t, cols in doc.items():
        got = [r[0] for r in duckdb.execute(f"DESCRIBE SELECT * FROM read_parquet('{synthetic / (t + '.parquet')}')").fetchall()]
        assert got == cols, t


def test_same_seed_same_tables_other_seed_other_tables(synthetic, tmp_path):
    generate(tmp_path / "a", seed=7)
    generate(tmp_path / "b", seed=8)
    for t in ("tenders", "bids", "bids_live"):
        q = lambda d: duckdb.execute(f"SELECT md5(string_agg(CAST(x AS VARCHAR), '|')) FROM read_parquet('{d / (t + '.parquet')}') x").fetchone()[0]
        assert q(tmp_path / "a") == q(synthetic), t
        assert q(tmp_path / "b") != q(synthetic), t


def test_required_columns_are_filled_and_keys_unique(synthetic):
    c = duckdb.connect()
    for t in ("buyers", "tenders", "lots", "bids", "bids_live"):
        c.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{synthetic / (t + '.parquet')}')")
    assert c.execute("SELECT count(*) - count(DISTINCT tid) FROM tenders").fetchone()[0] == 0
    assert c.execute("SELECT count(*) - count(DISTINCT (tid, lot_no)) FROM lots").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM tenders t ANTI JOIN buyers b USING (buyer_id)").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM bids b ANTI JOIN lots l USING (tid, lot_no)").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM tenders WHERE status_group NOT IN ('awarded', 'failed', 'canceled', 'evaluation')").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM bids WHERE last_value IS NULL OR last_price IS NULL OR rejected IS NULL").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM bids WHERE is_masked AND (supplier_id IS NOT NULL OR supplier_name <> ?)", [MASK_TEXT]).fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM bids WHERE is_masked").fetchone()[0] > 0          # the masking path is exercised
    assert c.execute("SELECT count(*) FROM bids_live WHERE supplier_id IS NOT NULL").fetchone()[0] > 0


def test_privacy_gate_passes_on_the_synthetic_data(synthetic):
    assert privacy.check_dir(synthetic, ROOT / "config" / "privacy.json") == []


def test_every_planted_case_is_found(synthetic, patterns_run):
    res = truth.check(synthetic, patterns_run[0])
    assert set(res) == {f"P{i}" for i in range(1, 13)}
    missed = {p: r for p, r in res.items() if r["found"] < r["planted"]}
    assert not missed, missed


def test_truth_file_names_existing_ids_only(synthetic):
    t = json.loads((synthetic / "synth_truth.json").read_text(encoding="utf-8"))["patterns"]
    sids = {r[0] for r in duckdb.execute(f"SELECT DISTINCT supplier_id FROM read_parquet('{synthetic / 'bids.parquet'}') WHERE supplier_id IS NOT NULL").fetchall()}
    bids = {r[0] for r in duckdb.execute(f"SELECT buyer_id FROM read_parquet('{synthetic / 'buyers.parquet'}')").fetchall()}
    for cases in t.values():
        for case in cases:
            for k, v in case.items():
                if k in ("supplier_id", "other_supplier_id", "winner_id"):
                    assert v in sids, (k, v)
                elif k == "supplier_ids":
                    assert set(v) <= sids
                elif k == "buyer_id":
                    assert v in bids


def test_parameters_are_rounded_and_carry_the_notice():
    text = PARAMS.read_text(encoding="utf-8")
    assert "Not the source's figures" in text and "rounded" in text
    fitted = text.split("# ---- set here")[0]          # the [size] section after it is chosen, not fitted
    for m in re.finditer(r"=\s*\[?([0-9eE.\-+, ]+)\]?\s*$", fitted, flags=re.M):
        for v in m.group(1).split(","):
            v = v.strip()
            if v and "e" not in v.lower():
                digits = v.replace("-", "").replace(".", "").lstrip("0")
                assert len(digits.rstrip("0")) <= 4, v          # two significant digits, three or four where two would undo the shift


def test_sizes_years_and_currency_follow_the_parameters(synthetic):
    import tomllib
    import duckdb

    size = tomllib.loads(PARAMS.read_text(encoding="utf-8"))["size"]
    assert size["currency"] == "CU" and size["start_year"] == 2019 and size["years"] == 8
    c = duckdb.connect()
    q = lambda t, sql: c.execute(sql.format(t=f"read_parquet('{synthetic / (t + '.parquet')}')")).fetchone()
    # planted cases and relaunches come on top of the drawn tenders
    n, y0, y1 = q("tenders", "SELECT count(*), min(year(publish_time)), max(year(publish_time)) FROM {t}")
    assert size["tenders"] <= n <= 1.1 * size["tenders"] and (y0, y1) == (2019, 2026)
    assert abs(q("buyers", "SELECT count(*) FROM {t}")[0] - size["buyers"]) <= 0.1 * size["buyers"]
    masked, named = q("bids", "SELECT count(DISTINCT supplier_name) FILTER (WHERE is_masked), count(DISTINCT supplier_id) FROM {t}")
    assert named > 0.5 * size["suppliers"] and masked == 1


def test_status_shares_stay_near_the_parameters(synthetic):
    import tomllib
    import duckdb

    w = tomllib.loads(PARAMS.read_text(encoding="utf-8"))["tenders"]["status_share"]
    want = {k: v / sum(w.values()) for k, v in w.items()}   # shares are weights: the generator normalises them
    rows = duckdb.connect().execute(f"SELECT status_group, count(*) / sum(count(*)) OVER () FROM read_parquet('{synthetic / 'tenders.parquet'}') GROUP BY 1").fetchall()
    got = dict(rows)
    for k in ("awarded", "failed"):
        assert abs(got.get(k, 0) - want[k]) < 0.06, (k, got.get(k), want[k])


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_other_seeds_still_plant_findable_cases(tmp_path, seed):
    from tenderlens import patterns

    d = tmp_path / "d"
    generate(d, seed=seed)
    patterns.run(d, tmp_path / "out", perms=5)
    assert all(r["found"] == r["planted"] for r in truth.check(d, tmp_path / "out").values())


def test_every_year_is_covered_evenly(synthetic):
    """The generator spreads the tenders over its years: no year looks like a gap of collection (the site would mark it as incomplete)."""
    import duckdb

    n = [k for _, k in duckdb.connect().execute(f"SELECT year(publish_time), count(*) FROM read_parquet('{synthetic / 'tenders.parquet'}') GROUP BY 1").fetchall()]
    assert len(n) == 8 and min(n) >= 0.75 * max(n)


def test_implausible_bids_sit_in_a_minority_of_lots(synthetic):
    import duckdb

    share = duckdb.connect().execute(f"""SELECT avg((ni > 0)::INT) FROM (SELECT tid, lot_no, count(*) FILTER (WHERE estimated_price > 0 AND last_price >= 10 * estimated_price) AS ni
                                         FROM read_parquet('{synthetic / 'bids.parquet'}') GROUP BY 1, 2)""").fetchone()[0]
    assert 0.1 < share < 0.45
