"""Flags, patterns and the explorer tables on the synthetic data: the formulas on small hand-made lots, aggregates without names in public files."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from tenderlens.synth.generate import SCHEMA, write
from tenderlens import explore_parquet as E
from tenderlens import flags_sql as S
from tenderlens import patterns, published
from tenderlens.config import load_config

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2024, 3, 1, 10)


def tiny(tmp: Path, lots: list[list[tuple]]) -> Path:
    """One awarded tender per lot; a bid is (supplier_id or None, last value excl. VAT, rejected, place). Estimate 120 incl. VAT, VAT 20%."""
    rows = {k: [] for k in SCHEMA}
    rows["buyers"] = [("B1", "Test Buyer", "other")]
    for i, bids in enumerate(lots, 1):
        rows["tenders"].append((i, f"C{i}", "x", "B1", "Test Buyer", "goods", "Awarded", "awarded", T0, T0.replace(day=20), T0.replace(day=21)))
        rows["lots"].append((i, 1, "x", "30190000", 120.0, "CU"))
        for r, (sid, v, rej, place) in enumerate(bids, 1):
            name = "Private person or sole trader (name not published)" if sid is None else f"Firm {sid} Ltd"
            rows["bids"].append((i, 1, r, place, sid, name, sid is None, False, 120.0, v, 20.0, v * 1.2, v, 20.0, v * 1.2, "CU", rej, "x"))
    write(rows, tmp)
    return tmp


def test_lot_formulas(tmp_path):
    d = tiny(tmp_path, [
        [(1, 99.5, False, 1)],                                  # single bid, price 119.4: drop 0.5% -> single bid without a drop
        [(1, 80, False, 1), (2, 85, True, 2)],                  # all but one eliminated
        [(1, 70, True, 1), (2, 90, False, 2)],                  # a cheaper bid was rejected
        [(1, 80, False, 1), (2, 2000, False, 2)],               # the second bid is implausible (>= 10x): a single real bid
        [(None, 80, False, 1), (3, 90, False, 2)],              # masked winner
    ])
    s = S.analyse(d, load_config(None))
    g = s["groups"]["awarded"]
    assert (g["lots_with_valid_bid"], g["single_bid"], g["eliminated_to_one"], g["cheaper_rejected"], g["single_bid_no_drop"]) == (5, 2, 2, 1, 1)
    assert s["extra_flags"]["implausible_bid"]["implausible_bids"] == 1
    assert "Firm" not in json.dumps(s)


def test_patterns_summary_and_site_file_have_no_names_or_ids(synthetic, patterns_run):
    out, summary = patterns_run
    text = (out / "patterns_summary.json").read_text(encoding="utf-8") + (out / "site" / "indicators.json").read_text(encoding="utf-8")
    names = [r[0] for r in duckdb.execute(f"SELECT DISTINCT supplier_name FROM read_parquet('{synthetic / 'bids.parquet'}')").fetchall()]
    names += [r[0] for r in duckdb.execute(f"SELECT name FROM read_parquet('{synthetic / 'buyers.parquet'}')").fetchall()]
    assert not [n for n in names if n in text]
    assert '"supplier_id"' not in text and '"evidence"' not in text and '"evidence_tenders"' not in text
    assert set(summary["patterns"]) == {f"P{i}" for i in range(1, 13)}
    assert all(p["hits"] >= 1 for p in summary["patterns"].values())         # every pattern has its planted case


def test_named_hits_are_private_files(patterns_run, tmp_path):
    out, _ = patterns_run
    hits = sorted(out.glob("pattern_hits_*.parquet"))
    assert len(hits) == 12 and (out / "pattern_entities.parquet").exists()
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "x.parquet").write_bytes(hits[0].read_bytes())
    assert published.problems(tmp_path / "site")                              # the guard catches a copied hit file


def test_breakdowns_only_from_the_minimum_and_never_by_group_for_buyers(patterns_run):
    out, summary = patterns_run
    cfg = load_config(None)
    site = patterns.site_file(summary, cfg)
    mh = cfg["patterns"]["public"]["min_hits_for_breakdowns"]
    for pid, it in site["items"].items():
        assert it["breakdowns"] == (it["hits"] >= mh)
        if not it["breakdowns"]:
            assert "by_year" not in it
        if pid in patterns.BUYER_LEVEL:
            assert "by_group" not in it


def test_explorer_files_build_and_pass_their_check(synthetic, tmp_path):
    res = E.build(synthetic, tmp_path / "x")
    assert res["rows"]["tenders"] > 0 and res["rows"]["orgs"] > 0
    assert E.check(tmp_path / "x") == []
    masked = duckdb.execute(f"SELECT count(*) FROM read_parquet('{tmp_path / 'x' / 'bids.parquet'}') WHERE org_key IS NULL AND name <> 'Test participant'").fetchone()[0]
    assert masked > 0


def test_main_currency_only_in_money_sums(synthetic, tmp_path):
    con = S.connect(synthetic)
    assert patterns.main_currency(con) == "CU"
