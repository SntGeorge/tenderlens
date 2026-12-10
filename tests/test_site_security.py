"""Security checks of the static site : data never becomes markup, strict CSP, validated URL parameters, a SQL box that cannot read
files or addresses, CSV cells that a spreadsheet cannot take for formulas. The JavaScript runs under node (skipped when node is missing)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest

from tenderlens import explore_parquet as E

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
EVIL = ['<img src=x onerror=alert(1)>', '"><script>alert(1)</script>']


def node(script: str):
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


# ---- 1. data is rendered as text -----------------------------------------------------------------------------------------------------------------------

def test_no_dangerous_dom_sinks_in_the_scripts():
    bad = re.compile(r"outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|new Function|\.html\(|setAttribute\(\s*[\"']on|srcdoc|javascript:", re.I)
    for js in sorted(SITE.glob("*.js")):
        text = js.read_text(encoding="utf-8")
        assert not bad.search(text), js.name
        if js.name in ("explore.js", "explore-sql.js", "investigate.js", "cube.js"):   # everything from the Parquet files: text only
            assert "innerHTML" not in text, js.name
    for js in ("common.js", "app.js"):   # the only innerHTML users: our own i18n templates, through th() (values escaped)
        for m in re.finditer(r"innerHTML\s*=\s*(.+)", (SITE / js).read_text(encoding="utf-8")):
            assert re.match(r"(?:[\w.]+\s*\?\s*)?(?:A\.)?th\(", m.group(1)), f"{js}: innerHTML takes something other than th(): {m.group(1)[:60]}"


def test_chart_tooltips_escape_what_comes_from_data():
    text = (SITE / "app.js").read_text(encoding="utf-8")
    formatters = re.findall(r"o\.tooltip\.formatter = function[\s\S]*?\n    \};", text)
    assert len(formatters) == 3
    for f in formatters:
        assert not re.search(r"(?<![\w.])t\(\"", f), "a tooltip uses t() (no escaping) instead of A.th()"
        assert "A.esc(" in f


@needs_node
@pytest.mark.parametrize("evil", EVIL)
def test_templates_escape_values_from_the_data_files(evil):
    res = node(f"""
      global.window = {{}}; global.document = {{}};
      require({json.dumps(str(SITE / 'common.js'))});
      const A = window.TL; A.state.lang = 'en';
      A.state.strings = {{ 'k': 'Release <a href="https://example.org/{{release.tag}}">{{release.tag}}</a>, <b>{{n|int}}</b>' }};
      A.state.data = {{ release: {{ tag: {json.dumps(evil)} }} }};
      process.stdout.write(JSON.stringify({{ html: A.th('k', {{ n: 12345 }}), plain: A.t('k', {{ n: 1 }}), key: A.th({json.dumps(evil)}) }}));
    """)
    assert "<script" not in res["html"] and "<img" not in res["html"] and '"><' not in res["html"]
    assert "&lt;" in res["html"] and ("&quot;" in res["html"] or '"' not in evil) and "<b>12,345</b>" in res["html"]   # the template's own markup stays
    assert "<script" not in res["key"] and "<img" not in res["key"]      # a missing key (the name itself) is escaped too
    assert evil in res["plain"] or "{release" in res["plain"]            # t() is plain text for textContent


@needs_node
def test_explorer_script_writes_names_only_through_textcontent():
    text = (SITE / "explore.js").read_text(encoding="utf-8")
    assert "function h(tag, cls, text)" in text and "e.textContent = text" in text
    # participant, title, buyer, error strings: all go through h(...)/textContent; nothing else builds markup
    assert not re.search(r"createContextualFragment|DOMParser|\.append\(\s*[\"'`]<", text)
    inv = (SITE / "investigate.js").read_text(encoding="utf-8")   # the shared pieces: names reach the page through textContent and setAttribute("href") only
    assert "textContent" in inv and not re.search(r"createContextualFragment|DOMParser|innerHTML", inv)


# ---- 2. CSP on every page ------------------------------------------------------------------------------------------------------------------------------

def csp_of(path: Path) -> dict:
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', path.read_text(encoding="utf-8"))
    assert m, f"{path.name}: no CSP meta"
    return dict(d.strip().split(" ", 1) for d in m.group(1).split(";"))


@pytest.mark.parametrize("page", sorted(p.relative_to(SITE).as_posix() for p in SITE.rglob("*.html")))
def test_every_page_has_a_strict_csp(page):
    html = (SITE / page).read_text(encoding="utf-8")
    csp = csp_of(SITE / page)
    for d in ("default-src", "object-src", "base-uri", "form-action"):
        assert d in csp, d
    assert csp["object-src"] == "'none'" and csp["base-uri"] == "'none'" and csp["form-action"] == "'none'"
    assert "frame-ancestors" not in csp, "frame-ancestors is ignored in a meta tag"
    scripts = csp.get("script-src", csp["default-src"])
    assert "'unsafe-inline'" not in scripts and "'unsafe-eval'" not in scripts and "*" not in scripts.split() and "data:" not in scripts
    assert "'unsafe-inline'" not in csp["default-src"]
    connect = csp.get("connect-src", csp["default-src"]).split()
    assert "*" not in connect and all(c in ("'none'", "'self'", "blob:", "https://cdn.jsdelivr.net") for c in connect)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline script"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler"
    assert not re.search(r"javascript:", html, re.I)
    assert "<base" not in html


def test_no_other_domain_in_any_policy():
    for page in ("index.html", "explore.html", "patterns.html", "methodology.html"):
        csp = csp_of(SITE / page)
        assert not [v for v in csp.values() if "http" in v or "jsdelivr" in v], page          # everything, wasm and charts included, is served from the site
        assert csp["connect-src"] == ("'self' blob:" if page == "explore.html" else "'self'"), page


# ---- 3. URL parameters -------------------------------------------------------------------------------------------------------------------------------

DEFAULTS = {"year": "", "type": "", "group": "awarded", "buyer": "", "text": "", "cpv": "", "flags": [], "sort": "published", "dir": -1, "page": 0}


@needs_node
def test_url_parameters_are_whitelisted_before_any_query():
    qs = "?y=2024%27%20OR%201%3D1&ty=x%27%3BDROP%20TABLE%20tenders--&g=evil&cpv=45%27--&f=one_valid_bid,1%3D1&s=title%3Bdrop&d=zzz&p=999999999&tid=12abc&lang=%3Cx%3E"
    r = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify(Q.viewFromSearch({json.dumps(qs)}, {json.dumps(DEFAULTS)})))")
    assert r["view"] == {**DEFAULTS, "flags": ["one_valid_bid"]} and r["tid"] is None   # only the one real flag name survives
    ok = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify(Q.viewFromSearch('?y=2023&g=failed&f=one_valid_bid&s=code&d=a&p=3&tid=901201&cpv=45&ty=Goods', {json.dumps(DEFAULTS)})))")
    assert ok["view"]["year"] == "2023" and ok["view"]["group"] == "failed" and ok["view"]["flags"] == ["one_valid_bid"] and ok["view"]["sort"] == "code"
    assert ok["view"]["dir"] == 1 and ok["view"]["page"] == 2 and ok["view"]["cpv"] == "45" and ok["view"]["type"] == "Goods" and ok["tid"] == 901201


@needs_node
def test_values_not_in_the_data_lists_are_dropped_and_free_text_is_only_a_parameter():
    r = node(f"""const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});
      const v=Q.cleanView({{year:'1999',type:'nope',cpv:'99',group:'awarded',flags:[]}},{{years:[2023,2024],types:['a'],cpvs:['45']}});
      const w=Q.where({{buyer:"x' OR 1=1 --", text:'"; DROP TABLE tenders', type:"t' --", cpv:"45'"}});
      process.stdout.write(JSON.stringify({{v, sql:w.sql, params:w.params}}))""")
    assert r["v"]["year"] == "" and r["v"]["type"] == "" and r["v"]["cpv"] == ""
    assert "DROP" not in r["sql"] and "OR 1=1" not in r["sql"] and "--" not in r["sql"] and "'" not in r["sql"].replace("ESCAPE '\\'", "")
    assert any("DROP TABLE" in p for p in r["params"])


@needs_node
def test_hostile_page_numbers_and_ids_cannot_change_the_sql():
    for expr in ("Q.page({page: 1e30})", "Q.page({page: 'x'})", "Q.page({page: -5})"):
        sql = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify({expr}))")["sql"]
        assert re.search(r"OFFSET \d+$", sql) and "e+" not in sql
    for expr in ("Q.cardTender('1 OR 1=1')", "Q.cardLots(2024, '1;DROP')", "Q.where({year: '2024 OR 1=1'})"):
        with pytest.raises(subprocess.CalledProcessError):
            node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify({expr}))")


@pytest.fixture(scope="module")
def con(synthetic, tmp_path_factory):
    out = tmp_path_factory.mktemp("sec")
    E.build(synthetic, out)
    c = duckdb.connect()
    for k in ("tenders", "lots", "bids"):
        c.execute(f"CREATE VIEW {k} AS SELECT * FROM read_parquet('{out / (k + '.parquet')}')")
    return c


@needs_node
@pytest.mark.parametrize("evil", EVIL + ["x' OR '1'='1", "%_\\"])
def test_hostile_search_text_runs_as_data_and_finds_nothing(con, evil):
    q = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify(Q.page({{buyer:{json.dumps(evil)}, text:{json.dumps(evil)}, type:{json.dumps(evil)}, group:''}})))")
    assert con.execute(q["sql"], q["params"]).fetchall() == []
    assert con.execute("select count(*) from tenders").fetchone()[0] > 0     # nothing was dropped or changed


# ---- 4. the SQL box ----------------------------------------------------------------------------------------------------------------------------------

HOSTILE_SQL = [
    "select * from read_parquet('https://example.org/x.parquet')", "select * from read_csv_auto('/etc/passwd')", "select * from 'https://example.org/x.csv'",
    "select * from tenders, 'https://example.org/x.parquet'", "select * from tenders, '/etc/passwd'", "select * from tenders cross join '../x.json'",
    "select * from tenders, 'x.parquet'", "select * from parquet_metadata('tenders.parquet')", "select * from parquet_schema('tenders.parquet')",
    "select * from sniff_csv('x.csv')", "select * from glob('*')", "select * from \"https://example.org/x.parquet\"", "select * from duckdb_settings()",
    "select * from tenders; drop table tenders", "attach 'https://example.org/x.db'", "copy tenders to '/tmp/x.csv'", "install httpfs", "load httpfs",
    "set enable_external_access=true", "pragma database_list", "create table t as select 1", "select getenv('HOME')", "select current_setting('home_directory')",
    "with a as (select 1) select * from read_text('/etc/passwd')", "select * from tenders /* x */ , 'http://example.org/a'", "select * from query('select 1')",
    "select * from tenders, '~/secret'", "select * from tenders, 'C:\\\\x.csv'", "select * from tenders, ' https://example.org/x'",
]
GOOD_SQL = ["select count(*) from tenders", "select buyer, count(*) n from tenders group by 1 order by n desc", "with a as (select 1 x) select * from a",
            "select * from tenders where title like '%a, b%'", "select concat(buyer, ', ', title) from tenders", "select * from tenders where status in ('a', 'b')"]


@needs_node
def test_sql_box_refuses_every_way_to_reach_a_file_or_an_address():
    res = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify({json.dumps(HOSTILE_SQL)}.map(s=>[s,Q.validateSelect(s).ok])))")
    assert [s for s, ok in res if ok] == []


@needs_node
def test_sql_box_still_accepts_ordinary_selects():
    res = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify({json.dumps(GOOD_SQL)}.map(s=>[s,Q.validateSelect(s).ok])))")
    assert [s for s, ok in res if not ok] == []


# ---- 5. CSV export -----------------------------------------------------------------------------------------------------------------------------------

@needs_node
def test_csv_cells_that_a_spreadsheet_could_run_are_neutralised():
    cells = ["=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd", "ordinary", "a=b", "Ωmega", ""]
    out = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify(Q.toCsv(['c'], {json.dumps(cells)}.map(c=>({{c}}))).split('\\r\\n')))")
    lines = out[1:-1]
    assert lines[0] == '"\'=HYPERLINK(""http://x"")"' and lines[1] == "'+1+1" and lines[2] == "'-2+3" and lines[3] == "'@SUM(A1)"
    assert lines[4].startswith("'\t") and lines[5].startswith('"\'\r') or lines[5].startswith("'\r")
    assert lines[6] == "ordinary" and lines[7] == "a=b" and lines[8] == "Ωmega"
    for ln in lines[:6]:
        assert ln.lstrip('"').startswith("'")


@needs_node
def test_numbers_stay_numbers_in_the_csv():
    out = node(f"const Q=require({json.dumps(str(SITE / 'explore-sql.js'))});process.stdout.write(JSON.stringify(Q.toCsv(['a','b'], [{{a:-5, b:1.5}}, {{a:null, b:'-5'}}])))")
    assert out == "a,b\r\n-5,1.5\r\n,'-5\r\n"
