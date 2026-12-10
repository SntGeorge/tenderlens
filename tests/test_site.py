"""The demo site: pages rendered from en.json and the committed data, every number reproducible from the generator, the synthetic banner on
every page, no private file in the folder, no country or source left in the public text, and the JavaScript unit tests (node)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tenderlens import patterns, published, site_data, site_static
from tenderlens.config import load_config

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
NODE = shutil.which("node")
STRINGS = json.loads((SITE / "i18n" / "en.json").read_text(encoding="utf-8"))


def test_pages_are_rendered_from_the_strings_and_the_data():
    assert site_static.main(["--check", str(SITE)]) == 0


@pytest.mark.parametrize("page", site_static.PAGES)
def test_every_page_says_the_data_are_synthetic(page):
    html = (SITE / page).read_text(encoding="utf-8")
    assert 'class="synthetic"' in html and "All data on this site are synthetic. No real organisations or people." in html


def test_every_key_used_in_the_pages_exists():
    for page in site_static.PAGES:
        html = (SITE / page).read_text(encoding="utf-8")
        for k in re.findall(r'data-(?:i18n|i18n-soon|i18n-aria|i18n-placeholder|if-patterns)="([^"]+)"', html):
            assert k in STRINGS, (page, k)
    for js in SITE.glob("*.js"):
        for k in re.findall(r'\bt[h]?\("([a-z][\w.]*[\w])"', js.read_text(encoding="utf-8")):
            assert k in STRINGS, (js.name, k)


def test_no_empty_strings_and_no_verdict_words():
    for k, v in STRINGS.items():
        assert v.strip() or k in ("ft.author",), k
        assert not re.search(r"\b(corrupt|fraud|cartel|collusion proven|guilty)\w*", v, re.I) or k.startswith("pt."), k


def test_committed_numbers_come_from_the_generator(synthetic, tmp_path):
    """R4: every figure on the pages is reproducible: seed 7 gives exactly the committed JSON (apart from the build date)."""
    files = site_data.build(synthetic, tmp_path / "data")
    for name in site_data.FILES:
        got, committed = files[name], json.loads((SITE / "data" / name).read_text(encoding="utf-8"))
        got.pop("generated_on", None), committed.pop("generated_on", None)
        assert json.loads(json.dumps(got)) == committed, name


def test_committed_pattern_counts_come_from_the_generator(patterns_run):
    _, summary = patterns_run
    committed = json.loads((SITE / "data" / "indicators.json").read_text(encoding="utf-8"))
    site = patterns.site_file(summary, load_config(ROOT / "config" / "flags.json"))
    for pid, it in committed["items"].items():
        assert it["hits"] == site["items"][pid]["hits"] and it["evidence_lots"] == site["items"][pid]["evidence_lots"], pid


def test_site_folder_has_nothing_private():
    assert published.problems(SITE) == []
    assert site_data.check(SITE / "data") == [] or not (SITE / "data" / "cube.json").exists()


# Words that would tie the public repository to a country, a source or a person. They are kept as hashes (sha256, first 16 hex digits) so that
# this test does not spell them out: PREFIXES match the start of a word (any of 4 to 8 letters), WORDS a whole word, PAIRS two words in a row.
PREFIXES = {"da38c1f4f9bf8621", "bef0e826d7e7856f", "89505c0f2d116c48", "c40d62a8a2b77890", "2c1818975345a13a", "c06d7d4301e7cda0", "30a829cb5cf257f1",
            "87f511527614cf6a", "78a7edfb3adb263c"}
WORDS = {"65b07bc5f3ff97b0", "240389f4b730bad4", "e528e908837a6f2c"}
PAIRS = {"5e6b2d8171f20b43"}
SCRIPT = re.compile(r"[\u0530-\u058F\uFB13-\uFB17]")   # a script that would name the region
CYRILLIC = re.compile(r"[\u0400-\u04FF]")
CYRILLIC_ALLOWED = {"site/i18n/ru.json", "config/privacy.json", "tests/test_privacy.py", "tests/test_i18n.py"}   # Russian texts and the Russian privacy markers
SKIP = {".git", "__pycache__", ".pytest_cache", "vendor", "node_modules", ".venv", "data", "reports", "release"}
BINARY = {".parquet", ".png", ".ico", ".wasm", ".gz"}


def _h(w: str) -> str:
    return hashlib.sha256(w.encode()).hexdigest()[:16]


def tied(text: str) -> bool:
    words = re.findall(r"[^\W\d_]+", text.lower())
    if any(_h(w) in WORDS or any(_h(w[:n]) in PREFIXES for n in range(4, min(8, len(w)) + 1)) for w in words):
        return True
    return any(_h(a + " " + b) in PAIRS for a, b in zip(words, words[1:])) or bool(SCRIPT.search(text))


def public_files() -> list[Path]:
    """The files git would publish (tracked or not ignored); a plain walk without the build folders when this is not a git checkout."""
    if (ROOT / ".git").exists() and shutil.which("git"):
        r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
        files = [ROOT / f for f in r.stdout.split("\0") if f]
    else:
        files = [p for p in ROOT.rglob("*") if p.is_file() and not any(part in SKIP for part in p.relative_to(ROOT).parts)]
    return [p for p in files if p.is_file() and p.suffix not in BINARY and "vendor" not in p.relative_to(ROOT).parts]


def test_repository_is_country_neutral():
    hits = []
    for p in public_files():
        rel = p.relative_to(ROOT).as_posix()
        if rel == "tests/test_site.py":
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if tied(line) or (CYRILLIC.search(line) and rel not in CYRILLIC_ALLOWED):
                hits.append(f"{rel}:{i}")
    assert hits == []


def test_the_check_knows_its_words(monkeypatch):
    assert not tied("tenderlens: competition indicators for public e-auctions, synthetic data, Agency of Example Affairs 4")
    assert tied("\u0561\u0562")
    monkeypatch.setattr(sys.modules[__name__], "WORDS", WORDS | {_h("zzqx")})
    monkeypatch.setattr(sys.modules[__name__], "PREFIXES", PREFIXES | {_h("qqxw")})
    monkeypatch.setattr(sys.modules[__name__], "PAIRS", PAIRS | {_h("open data")})
    assert tied("a zzqx 100") and tied("qqxwian") and tied("Open  data") and not tied("zzqxy") and not tied("data open")


def test_no_tied_word_in_file_names():
    assert [p.name for p in public_files() if tied(p.relative_to(ROOT).as_posix().replace("/", " ").replace("-", " ").replace("_", " "))] == []


ALLOWED_URLS = re.compile(r"https?://(www\.w3\.org/(2000/svg|1999/xlink)|github\.com/SntGeorge/tenderlens\b|sntgeorge\.github\.io/tenderlens\b|localhost\b|127\.0\.0\.1\b)")


def test_site_has_no_address_of_another_domain():
    hits = []
    for p in SITE.rglob("*"):
        if not p.is_file() or "vendor" in p.relative_to(SITE).parts or p.suffix in BINARY:
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for m in re.finditer(r"https?://[^\s\"'<>)]+", line):
                if not ALLOWED_URLS.match(m.group(0)):
                    hits.append(f"{p.relative_to(SITE)}:{i} {m.group(0)[:60]}")
    assert hits == []


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_javascript_unit_tests():
    r = subprocess.run([NODE, "--test", *sorted(str(p) for p in (SITE / "tests").glob("*.test.js"))], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_no_year_is_marked_incomplete_on_the_synthetic_data():
    assert json.loads((SITE / "data" / "by_year.json").read_text(encoding="utf-8"))["possibly_incomplete_years"] == []


def test_small_multiples_leave_out_years_with_few_lots():
    g = json.loads((SITE / "data" / "gallery.json").read_text(encoding="utf-8"))
    rows = [r for s in g["small_multiples"] for r in s["years"]]
    assert all((r["pct"] is None) == (r["lots"] < g["small_min_lots"]) for r in rows) and any(r["pct"] is None for r in rows)
