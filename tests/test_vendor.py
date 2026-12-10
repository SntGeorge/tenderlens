"""site/vendor holds our own copy of the DuckDB-WASM module; the pages carry a Content-Security-Policy."""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
MODULE = SITE / "vendor" / "duckdb-wasm-1.28.0.mjs"
SHA384 = "sha384-3t6IOWSnMBSY9QWetIXxFKOHtj40XKy6P4em/ztoWeEHRIZJoAs0Us71M3PGTg61"


def test_vendored_module_is_the_reviewed_file():
    assert "sha384-" + base64.b64encode(hashlib.sha384(MODULE.read_bytes()).digest()).decode() == SHA384
    text = MODULE.read_text(encoding="utf-8")
    assert "AsyncDuckDB" in text and "VoidLogger" in text and "1.28.0" in text


FETCHED = {   # scripts/fetch_vendor.sh puts these next to the module (git-ignored); the pages check the same hashes in the browser
    "duckdb-eh.wasm": "sha384-X+z3uPDAPgNRg46jE81hoYcFpqIldlaUZDbfXldV3vYqL/cNDokT3bLYHRyJKnb+",
    "duckdb-browser-eh.worker.js": "sha384-C3TwR86mkPkyV/7hsKtVRUaTIevJNToxQz9GI4YomfKCD3SjBdQLRJUH4uyka/1V",
    "echarts-5.5.1.min.js": "sha384-Mx5lkUEQPM1pOJCwFtUICyX45KNojXbkWdYhkKUKsbv391mavbfoAmONbzkgYPzR",
}
ROOT = SITE.parent


def sri(p: Path) -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(p.read_bytes()).digest()).decode()


def test_the_same_hashes_in_the_fetch_script_and_the_pages():
    script = (ROOT / "scripts" / "fetch_vendor.sh").read_text(encoding="utf-8")
    explore, app = (SITE / "explore.js").read_text(encoding="utf-8"), (SITE / "app.js").read_text(encoding="utf-8")
    for name, h in FETCHED.items():
        assert f"{name} \"{h}\"" in script, name
        assert h in (explore if name.startswith("duckdb") else app), name
        assert f"vendor/{name}" in (explore if name.startswith("duckdb") else app), name


@pytest.mark.parametrize("name", sorted(FETCHED))
def test_fetched_files_have_the_pinned_hash(name):
    p = SITE / "vendor" / name
    if not p.exists():
        pytest.skip(f"{name} not fetched (scripts/fetch_vendor.sh)")
    assert sri(p) == FETCHED[name]


def test_fetched_files_stay_out_of_git():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "site/vendor/duckdb-eh.wasm" in ignore and "site/vendor/duckdb-browser-eh.worker.js" in ignore and "site/vendor/echarts-*.min.js" in ignore


def test_explorer_uses_local_files_only():
    js = (SITE / "explore.js").read_text(encoding="utf-8")
    assert 'module: "./vendor/duckdb-wasm-1.28.0.mjs"' in js and "/+esm" not in js and "jsdelivr" not in js
    assert 'wasm: "vendor/duckdb-eh.wasm"' in js and 'worker: "vendor/duckdb-browser-eh.worker.js"' in js


@pytest.mark.parametrize("page", ["index.html", "explore.html", "patterns.html", "methodology.html"])
def test_pages_carry_a_strict_csp_without_other_domains(page):
    html = (SITE / page).read_text(encoding="utf-8")
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
    assert m, "no CSP meta"
    csp = dict(d.strip().split(" ", 1) for d in m.group(1).split(";"))
    for d, v in csp.items():
        assert "http" not in v and "*" not in v.split(), (d, v)          # 'self' and blob: only: no other domain anywhere
    assert csp["script-src"].split() == (["'self'", "'wasm-unsafe-eval'"] if page == "explore.html" else ["'self'"])
    assert csp["style-src"] == "'self'" and csp["default-src"] == "'self'" and csp["object-src"] == "'none'" and csp["base-uri"] == "'none'"
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline script"
    assert not re.search(r"<style\b", html) and not re.search(r'\sstyle="', html), "inline style"
    assert not re.findall(r'<script[^>]*\bsrc="https?://', html)
