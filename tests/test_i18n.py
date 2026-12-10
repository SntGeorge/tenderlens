"""The language files stay in step: same keys, same placeholders, complete plural forms, no verdict words; the pages offer both languages."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
LANGS = ("en", "ru")
PLACEHOLDER = re.compile(r"\{([^}|]+)(?:\|([\w:]+))?\}")
CATEGORIES = {"en": {"one", "other"}, "ru": {"one", "few", "many", "other"}}   # Intl.PluralRules categories the pages can ask for
PAGES = ("index.html", "explore.html", "patterns.html", "methodology.html")


def plain(d: dict) -> dict:
    return {k: v for k, v in d.items() if not k.startswith("plural.")}


def load(lang: str) -> dict:
    return json.loads((SITE / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def test_same_key_set_in_both_languages():
    en, ru = set(plain(load("en"))), set(plain(load("ru")))
    assert en == ru, f"ru: missing {sorted(en - ru)}, extra {sorted(ru - en)}"


def test_same_placeholders_in_both_languages():
    en, ru = load("en"), load("ru")
    for k, v in plain(en).items():
        assert {p for p, _ in PLACEHOLDER.findall(v)} == {p for p, _ in PLACEHOLDER.findall(ru[k])}, k
        assert v.count("<") == ru[k].count("<"), f"{k}: different markup"


def test_plural_forms_complete():
    bases = {lang: {k.split(".")[1] for k in load(lang) if k.startswith("plural.")} for lang in LANGS}
    assert bases["en"] and bases["en"] == bases["ru"]
    for lang in LANGS:
        d = load(lang)
        for base in bases[lang]:
            assert {k.split(".")[2] for k in d if k.startswith(f"plural.{base}.")} == CATEGORIES[lang], (lang, base)
        for k, v in d.items():
            for _, f in PLACEHOLDER.findall(v):
                if f.startswith("plural:"):
                    assert f"plural.{f[7:]}.other" in d, (lang, k)


def test_no_empty_strings_except_the_author_line():
    for lang in LANGS:
        assert all(isinstance(v, str) and (v.strip() or k == "ft.author") for k, v in load(lang).items()), lang


def test_russian_is_russian_and_english_is_english():
    ru = plain(load("ru"))
    cyr = sum(1 for v in ru.values() if re.search(r"[Ѐ-ӿ]", v))
    assert cyr > 0.8 * len(ru)
    assert not [k for k, v in plain(load("en")).items() if re.search(r"[Ѐ-ӿ]", v)]


@pytest.mark.parametrize("lang,bad", [("ru", ["наруш", "коррупц", "сговор доказан"]), ("en", ["corrupt", "decoy", "fraud"])])
def test_no_verdict_words(lang, bad):
    text = " ".join(load(lang).values()).lower()
    for w in bad:
        assert w not in text, f"{lang}: {w}"


def test_the_same_banner_in_both_languages():
    assert load("en")["ui.synthetic"] == "All data on this site are synthetic. No real organisations or people."
    assert "синтетическ" in load("ru")["ui.synthetic"]


@pytest.mark.parametrize("page", PAGES)
def test_every_page_offers_both_languages(page):
    html = (SITE / page).read_text(encoding="utf-8")
    for lang in LANGS:
        assert f'data-lang="{lang}"' in html, (page, lang)


def test_common_script_knows_both_languages():
    js = (SITE / "common.js").read_text(encoding="utf-8")
    assert 'var LANGS = ["en", "ru"];' in js and 'ru: "ru-RU"' in js
