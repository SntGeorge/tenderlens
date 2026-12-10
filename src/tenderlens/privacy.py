"""Privacy gate: a private person or sole trader is never published by name or by id.

    python -m tenderlens.privacy --check <data dir> [--markers config/privacy.json]

The rule is "in doubt, mask": a bidder is published by name only when it is clearly an organisation. The canonical tables carry the decision
(``bids.is_masked``: the name is replaced by ``MASK_TEXT`` and the supplier id is empty); this module checks the decision before anything is written:

  * a masked bid has no supplier id and shows the mask text, nothing else;
  * a published name contains no person marker (``person_markers``, ``person_abbreviations`` in ``config/privacy.json``: "sole trader", "IE", ...);
  * strict rule: a published name shows a legal form of an organisation (``legal_forms``: "Ltd", "LLC", ...); a name without one is reported.

The markers are configuration, not code: a procurement system in another language needs its own words (both the person markers and the legal forms).
The defaults below are English examples. Test participants (``is_test_participant``) are exempt: they are not real bidders.

Public keys (``org_key``, ``buyer_key``) are 12 hex characters of a SHA-256 of the id. There is no secret: the ids of the synthetic data are public
anyway, and a key only has to be stable and short. (Data with ids that must not be recoverable need a keyed hash instead.)
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import duckdb

MASK_TEXT = "Private person or sole trader (name not published)"
TEST_NAME = "Test participant"
MASKED_NAMES = (MASK_TEXT,)
DEFAULT_PATH = Path("config/privacy.json")
DEFAULTS = {
    "person_markers": ["sole trader", "sole proprietor", "individual entrepreneur", "private entrepreneur", "private person", "self-employed", "natural person"],
    "person_abbreviations": ["IE", "PE", "SP"],
    "legal_forms": ["Ltd", "LLC", "Inc", "Co.", "Corp", "JSC", "PLC", "LLP", "GmbH", "AG", "S.A.", "Foundation", "Cooperative", "Association"],
}


def load_markers(path: str | Path | None = DEFAULT_PATH) -> dict:
    """Defaults, replaced key by key by the JSON file when it exists."""
    out = {k: list(v) for k, v in DEFAULTS.items()}
    if path is not None and Path(path).exists():
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for k, v in data.items():
            if k not in DEFAULTS or not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
                raise ValueError(f"{path}: {k} must be one of {list(DEFAULTS)} and a list of words")
            out[k] = v
    return out


def _word(w: str) -> str:
    return r"(?<!\w)" + re.escape(w) + r"(?!\w)"


def _abbr(w: str) -> str:
    """An abbreviation with any dots, slashes or spaces between its letters ("IE", "I.E.", "I/E", "I E")."""
    return r"(?<!\w)" + r"[\s./\\]*".join(re.escape(c) for c in w) + r"\.?(?!\w)"


def matchers(markers: dict) -> tuple[re.Pattern, re.Pattern]:
    person = "|".join([_word(w) for w in markers["person_markers"]] + [_abbr(w) for w in markers["person_abbreviations"]])
    forms = "|".join(_word(w.rstrip(".")) + (r"\.?" if w.endswith(".") else "") for w in markers["legal_forms"])
    return re.compile(person, re.IGNORECASE), re.compile(forms, re.IGNORECASE)


def mask_reason(name: str | None, markers: dict | None = None, strict: bool = True) -> str | None:
    """Why ``name`` must not be published: ``"masked"`` (it is the mask text: fine on its own, wrong next to an id), ``"person"`` (a person marker),
    ``"no_legal_form"`` (strict rule only), or None (an organisation name)."""
    if name is None or not name.strip():
        return "no_legal_form" if strict else None
    if name in MASKED_NAMES:
        return "masked"
    person, forms = matchers(markers or DEFAULTS)
    if person.search(name):
        return "person"
    if strict and not forms.search(name):
        return "no_legal_form"
    return None


def org_key(supplier_id) -> str:
    return hashlib.sha256(f"org|{supplier_id}".encode()).hexdigest()[:12]


def buyer_key(buyer_id) -> str:
    return hashlib.sha256(f"buyer|{buyer_id}".encode()).hexdigest()[:12]


def check_bids(con, table_sql: str, markers: dict | None = None) -> list[str]:
    """Problems of a bids table (``table_sql``: a table name or ``read_parquet('...')``). Counts only, never a name."""
    m = markers or load_markers(None)
    problems = []
    n = con.execute(f"""SELECT count(*) FROM {table_sql} WHERE coalesce(is_masked, FALSE)
                        AND (supplier_id IS NOT NULL OR supplier_name IS DISTINCT FROM ?)""", [MASK_TEXT]).fetchone()[0]
    if n:
        problems.append(f"{n} masked bids carry a supplier id or a name other than the mask text")
    n = con.execute(f"SELECT count(*) FROM {table_sql} WHERE NOT coalesce(is_masked, FALSE) AND NOT coalesce(is_test_participant, FALSE) AND supplier_id IS NULL").fetchone()[0]
    if n:
        problems.append(f"{n} bids have neither a supplier id nor a mask")
    names = [r[0] for r in con.execute(f"""SELECT DISTINCT supplier_name FROM {table_sql}
                                           WHERE NOT coalesce(is_masked, FALSE) AND NOT coalesce(is_test_participant, FALSE)""").fetchall()]
    reasons = [mask_reason(x, m) for x in names]
    for r, what in (("masked", "show the mask text without being masked"), ("person", "contain a person marker"),
                    ("no_legal_form", "show no legal form (strict rule: in doubt, mask)")):
        k = reasons.count(r)
        if k:
            problems.append(f"{k} published supplier names {what}")
    return problems


def check_dir(data: str | Path, markers_path: str | Path | None = DEFAULT_PATH) -> list[str]:
    p = Path(data) / "bids.parquet"
    if not p.exists():
        return [f"{p}: missing"]
    return check_bids(duckdb.connect(), f"read_parquet('{str(p).replace(chr(39), chr(39) * 2)}')", load_markers(markers_path))


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    mp = DEFAULT_PATH
    if "--markers" in a:
        i = a.index("--markers")
        mp = Path(a[i + 1])
        del a[i:i + 2]
    if len(a) != 2 or a[0] != "--check":
        print(__doc__)
        return 2
    bad = check_dir(a[1], mp)
    print("\n".join(bad) if bad else f"{a[1]}: ok")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
