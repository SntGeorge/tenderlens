"""explore-sql.js (the explorer's queries and the SELECT-only check) run under node; the generated SQL is executed in DuckDB on the synthetic Parquet files."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest

from tenderlens import explore_parquet as E

NODE = shutil.which("node")
JS = Path(__file__).resolve().parents[1] / "site" / "explore-sql.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def js(expr: str):
    out = subprocess.run([NODE, "-e", f"const Q=require({json.dumps(str(JS))});process.stdout.write(JSON.stringify({expr}))"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.fixture(scope="module")
def con(synthetic, tmp_path_factory):
    out = tmp_path_factory.mktemp("exp")
    E.build(synthetic, out)
    c = duckdb.connect()
    for k in ("tenders", "lots", "bids"):
        c.execute(f"CREATE VIEW {k} AS SELECT * FROM read_parquet('{out / (k + '.parquet')}')")
    return c


def run(con, q):
    return con.execute(q["sql"], q["params"]).fetchall()


def test_every_filter_matches_a_plain_query(con):
    total = con.execute("select count(*) from tenders").fetchone()[0]
    assert run(con, js("Q.count({})")) == [(total,)]
    year, typ = con.execute("select year, type from tenders where type is not null limit 1").fetchone()
    cases = {
        "year": ({"year": str(year)}, f"year = {year}"),
        "type": ({"type": typ}, f"type = '{typ}'"),
        "group": ({"group": "awarded"}, "status_group = 'awarded'"),
        "flags": ({"flags": ["one_valid_bid", "cheaper_bid_rejected"]}, "one_valid_bid AND cheaper_bid_rejected"),
        "cpv": ({"cpv": "--"}, "list_contains(cpv_divisions, '--')"),
        "buyer": ({"buyer": "ministry"}, "lower(buyer) LIKE '%ministry%'"),
        "text": ({"text": "SYN-2021"}, "(lower(title) LIKE '%syn-2021%' OR lower(code) LIKE '%syn-2021%')"),
    }
    for name, (view, plain) in cases.items():
        got = run(con, js(f"Q.count({json.dumps(view)})"))[0][0]
        assert got == con.execute(f"select count(*) from tenders where {plain}").fetchone()[0], name


def test_like_wildcards_in_user_text_are_literal(con):
    assert run(con, js('Q.count({buyer: "%"})')) == [(con.execute("select count(*) from tenders where buyer like '%\\%%' escape '\\'").fetchone()[0],)]
    assert run(con, js('Q.count({buyer: "no such buyer_"})')) == [(0,)]


def test_flag_names_and_sort_columns_are_whitelisted(con):
    q = js('Q.page({flags: ["one_valid_bid; DROP TABLE tenders", "x"], sort: "title; DROP", dir: 1})')
    assert "DROP" not in q["sql"] and "ORDER BY published ASC" in q["sql"]
    assert len(run(con, q)) <= 100


def test_paging_and_sorting(con):
    p0 = run(con, js('Q.page({sort: "tid", dir: -1, page: 0})'))
    p1 = run(con, js('Q.page({sort: "tid", dir: -1, page: 1})'))
    tids = [r[0] for r in p0 + p1]
    assert tids == sorted(tids, reverse=True) and len(tids) == min(200, con.execute("select count(*) from tenders").fetchone()[0])
    assert [r[0] for r in run(con, js('Q.page({sort: "n_lots", dir: 1, page: 0})'))] == [r[0] for r in con.execute("select tid from tenders order by n_lots asc nulls last, tid desc limit 100").fetchall()]


def test_card_queries_return_the_tenders_lots_and_bids(con):
    tid, year, n_lots = con.execute("select tid, year, n_lots from tenders where n_lots > 0 order by n_lots desc limit 1").fetchone()
    t = run(con, js(f"Q.cardTender({tid})"))
    assert len(t) == 1 and t[0][0] == tid and t[0][1] == year
    lots = run(con, js(f"Q.cardLots({year}, {tid})"))
    assert len(lots) == n_lots
    bids = run(con, js(f"Q.cardBids({year}, {tid})"))
    assert len(bids) == con.execute("select count(*) from bids where tid = ?", [tid]).fetchone()[0]


def test_select_only_check_accepts_selects_and_rejects_everything_else(con):
    ok = ["select * from tenders limit 5;", "WITH a AS (SELECT 1 AS x) SELECT * FROM a", "select 'copy; drop' as s -- comment", "select count(*) from lots l join bids b using (tid, lot_no)"]
    for q in ok:
        v = js(f"Q.validateSelect({json.dumps(q)})")
        assert v["ok"], q
        assert len(con.execute(v["sql"]).fetchall()) <= 10001
    bad = {
        "": "x.sql.err_empty", "select 1; select 2": "x.sql.err_one", "drop table tenders": "x.sql.err_select", "copy tenders to 'x.csv'": "x.sql.err_select",
        "select * from read_parquet('https://x/y.parquet')": "x.sql.err_word", "select * from read_csv('a')": "x.sql.err_word", "select * from 'https://x/y.parquet'": "x.sql.err_files",
        'select * from "a.parquet"': "x.sql.err_files", "select 1 /* open": "x.sql.err_syntax", "with a as (select 1) insert into x select * from a": "x.sql.err_word",
        "select * from tenders; attach 'x'": "x.sql.err_one", "select getenv('HOME')": "x.sql.err_word", "select * from duckdb_settings()": "x.sql.err_word",
    }
    for q, key in bad.items():
        v = js(f"Q.validateSelect({json.dumps(q)})")
        assert not v["ok"] and v["error"] == key, (q, v)


def test_row_limit_is_one_more_than_shown(con):
    v = js('Q.validateSelect("select * from bids")')
    assert v["sql"].endswith("LIMIT 10001") and js("Q.SQL_ROW_LIMIT") == 10000 and js("Q.PAGE") == 100


def test_csv_text_is_quoted():
    assert js('Q.toCsv(["a","b"], [{a: "x,y", b: "he said \\"hi\\""}, {a: null, b: 3}])') == 'a,b\r\n"x,y","he said ""hi"""\r\n,3\r\n'


def test_one_scan_gives_the_same_filter_lists_as_the_four_old_queries(con):
    fo = js("Q.filterOptions()")
    years = [r[0] for r in con.execute(fo["years"]).fetchall()]
    types = [r[0] for r in con.execute(fo["types"]).fetchall()]
    cpvs = [r[0] for r in con.execute(fo["cpvs"]).fetchall()]
    cur = con.execute(js("Q.initQuery()")["sql"])
    row = dict(zip([d[0] for d in cur.description], cur.fetchone()))
    parsed = subprocess.run([NODE, "-e", f"const Q=require({json.dumps(str(JS))});process.stdout.write(JSON.stringify(Q.parseInit({json.dumps(row, default=list)})))"],
                            capture_output=True, text=True, check=True).stdout
    got = json.loads(parsed)
    assert got["options"] == {"years": years, "types": types, "cpvs": cpvs}
    assert got["namesIn"] == {}


def test_the_page_turns_the_http_caches_on_and_runs_one_init_query():
    src = (JS.parent / "explore.js").read_text(encoding="utf-8")
    assert "enable_http_metadata_cache" in src and "enable_object_cache" in src
    assert "Q.initQuery" in src and "Q.filterOptions" not in src
    assert "registered[f]" in src and src.count("registerFileURL(") == 3          # the engine files, the search tables and the profile files: each name is registered once


@pytest.fixture(scope="module")
def explore_dir(synthetic, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("net")
    E.build(synthetic, out)
    return out


def test_network_of_an_organisation_matches_a_plain_count(explore_dir, monkeypatch):
    monkeypatch.chdir(explore_dir)          # the explorer's queries name the files as the page registers them: read_parquet('bids.parquet')
    c = duckdb.connect()
    key = c.execute("SELECT org_key FROM read_parquet('bids.parquet') WHERE org_key IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1").fetchone()[0]
    q = js(f"Q.orgNetwork({json.dumps(key)})")
    rows = c.execute(q["sql"], q["params"]).fetchall()
    assert rows and all(a < b for a, b, *_ in rows)
    ring1 = [b if a == key else a for a, b, *_ in rows if key in (a, b)]
    assert 0 < len(ring1) <= js("Q.NET_RING1")
    plain = dict(c.execute("""
        WITH r AS (SELECT tid, lot_no, org_key AS k FROM read_parquet('bids.parquet') WHERE org_key IS NOT NULL AND NOT coalesce(implausible, FALSE) AND NOT coalesce(test_entry, FALSE))
        SELECT o.k, count(DISTINCT o.tid) FROM r me JOIN r o ON o.tid = me.tid AND o.lot_no = me.lot_no AND o.k <> me.k WHERE me.k = ? GROUP BY 1""", [key]).fetchall())
    for a, b, n_tenders, n_lots, a_ahead, b_ahead, na, nb in rows:
        if key in (a, b):
            assert plain[b if a == key else a] == n_tenders
        assert n_lots >= n_tenders >= 1 and a_ahead + b_ahead <= n_lots and na and nb
    top = sorted(plain.items(), key=lambda x: (-x[1], x[0]))[:len(ring1)]
    assert sorted(ring1) == sorted(k for k, _ in top)


def test_network_rejects_a_bad_key():
    with pytest.raises(subprocess.CalledProcessError):
        js('Q.orgNetwork("x\\u0027 OR 1=1 --")')


def test_the_home_page_network_is_the_explorer_query(explore_dir):
    import json as _json

    net = _json.loads((explore_dir / "network.json").read_text(encoding="utf-8"))
    assert net["center"] and net["pairs"] and len({p["a"] for p in net["pairs"]} | {p["b"] for p in net["pairs"]}) <= 1 + net["ring1"] + net["ring2"]
    assert all(p["na"] and p["nb"] for p in net["pairs"])
