"""The privacy gate: person markers and legal forms from the configuration, the mask decision checked before anything is written."""
from __future__ import annotations

import json
import shutil

import duckdb
import pytest

from tenderlens import explore_parquet as E
from tenderlens import privacy as P


@pytest.mark.parametrize("name,reason", [
    ("Northvale Supply Ltd", None), ("Bluefen Trading Co.", None), ("Ashgrove Group Ltd", None), ("Westholm Energy LLC", None),
    ("John Smith IE", "person"), ("J. Smith, sole trader", "person"), ("Smith I.E.", "person"), ("Smith I / E", "person"),
    ("Mary Jones, Individual Entrepreneur", "person"), ("A. Brown (self-employed)", "person"),
    ("Acme", "no_legal_form"), ("", "no_legal_form"), (None, "no_legal_form"), (P.MASK_TEXT, "masked"),
])
def test_mask_reason(name, reason):
    assert P.mask_reason(name) == reason


def test_without_the_strict_rule_a_bare_name_passes_but_a_person_never():
    assert P.mask_reason("Acme", strict=False) is None
    assert P.mask_reason("Ann Lee sole trader", strict=False) == "person"


def test_markers_come_from_the_configuration(tmp_path):
    p = tmp_path / "privacy.json"
    p.write_text(json.dumps({"person_markers": ["einzelunternehmer"], "legal_forms": ["GmbH"]}), encoding="utf-8")
    m = P.load_markers(p)
    assert P.mask_reason("Max Muster Einzelunternehmer", m) == "person"
    assert P.mask_reason("Muster GmbH", m) is None
    assert P.mask_reason("Muster Ltd", m) == "no_legal_form"           # the defaults are replaced, not merged
    assert m["person_abbreviations"] == P.DEFAULTS["person_abbreviations"]
    p.write_text(json.dumps({"unknown": ["x"]}), encoding="utf-8")
    with pytest.raises(ValueError):
        P.load_markers(p)


@pytest.mark.parametrize("name,reason", [
    ("ООО Северный поставщик", None), ("АО Пример", None),
    ("Иванов И. И., индивидуальный предприниматель", "person"), ("ИП Петров", "person"), ("Сидорова (самозанятый)", "person"),
    ("Пример", "no_legal_form"),
])
def test_the_shipped_configuration_knows_russian_markers(name, reason):
    from pathlib import Path
    m = P.load_markers(Path(__file__).resolve().parents[1] / "config" / "privacy.json")
    assert P.mask_reason(name, m) == reason


def test_keys_are_short_stable_and_distinct():
    assert P.org_key(100001) == P.org_key(100001) and len(P.org_key(100001)) == 12
    assert P.org_key(100001) != P.org_key(100002) and P.org_key(1) != P.buyer_key(1)
    assert "100001" not in P.org_key(100001)


def _leaky(src, dst, sql):
    shutil.copytree(src, dst)
    c = duckdb.connect()
    c.execute(f"CREATE TABLE b AS SELECT * FROM read_parquet('{dst / 'bids.parquet'}')")
    c.execute(sql)
    c.execute(f"COPY b TO '{dst / 'bids.parquet'}' (FORMAT PARQUET)")


@pytest.mark.parametrize("sql,expect", [
    ("UPDATE b SET supplier_name = 'Ann Lee, sole trader' WHERE row_no = 1 AND tid = (SELECT min(tid) FROM b WHERE supplier_id IS NOT NULL) AND supplier_id IS NOT NULL",
     "contain a person marker"),
    ("UPDATE b SET supplier_id = 1 WHERE is_masked AND tid = (SELECT min(tid) FROM b WHERE is_masked)", "masked bids carry a supplier id"),
    ("UPDATE b SET supplier_name = 'Acme' WHERE supplier_id = (SELECT min(supplier_id) FROM b)", "show no legal form"),
])
def test_the_gate_stops_the_explorer_build(synthetic, tmp_path, sql, expect):
    _leaky(synthetic, tmp_path / "d", sql)
    problems = P.check_dir(tmp_path / "d")
    assert any(expect in p for p in problems), problems
    with pytest.raises(ValueError):
        E.build(tmp_path / "d", tmp_path / "out")
    assert not (tmp_path / "out" / "bids.parquet").exists()
    assert P.main(["--check", str(tmp_path / "d")]) == 1


def test_problems_never_print_a_name(synthetic, tmp_path):
    _leaky(synthetic, tmp_path / "d", "UPDATE b SET supplier_name = 'Zelda Quirk IE' WHERE supplier_id = (SELECT min(supplier_id) FROM b)")
    assert not any("Zelda" in p for p in P.check_dir(tmp_path / "d"))
