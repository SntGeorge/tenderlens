"""Known answers: does the pattern engine find every planted case of ``synth_truth.json``?

    python -m tenderlens.synth.truth <data dir> <pattern output dir> [--site site/data]

Prints one line per pattern: planted found / planted, and the number of other hits (background coincidences at the configured thresholds, and
planted cases of other patterns that fit this one too). Exit code 1 when a planted case is missed. Used by ``tests/test_synth.py``.
With ``--site`` it also writes ``findability.json`` for the patterns page (counts only, no ids).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb

# per pattern: the hit columns that must match the planted keys (a planted key may be a list, compared as a set)
KEYS = {
    "P1": (("supplier_id", "other_supplier_id"), True), "P2": (("bkey", "cpv_division", "supplier_ids"), False),
    "P3": (("supplier_id", "winner_id"), False), "P4": (("supplier_id",), False), "P5": (("supplier_id", "winner_id"), False),
    "P6": (("supplier_id",), False), "P7": (("supplier_id",), False), "P8": (("bkey", "supplier_id"), False),
    "P9": (("supplier_id", "other_supplier_id"), True), "P10": (("supplier_id", "winner_id"), False), "P11": (("supplier_id",), False),
    "P12": (("bkey",), False),
}
ALIASES = {"bkey": "buyer_id"}   # hit column -> key in the truth file


def _norm(v):
    if isinstance(v, list):
        return tuple(sorted(str(x) for x in v))
    return str(v)


def check(data: str | Path, hits: str | Path) -> dict[str, dict]:
    truth = json.loads((Path(data) / "synth_truth.json").read_text(encoding="utf-8"))["patterns"]
    out = {}
    for pid, planted in truth.items():
        cols, unordered = KEYS[pid]
        f = Path(hits) / f"pattern_hits_{pid}.parquet"
        rows = duckdb.execute(f"SELECT {', '.join(cols)} FROM read_parquet('{f}')").fetchall() if f.exists() else []
        got = {tuple(_norm(v) for v in r) for r in rows}
        if unordered:
            got |= {tuple(reversed(g)) for g in got}
        found = sum(1 for p in planted if tuple(_norm(p[ALIASES.get(c, c)]) for c in cols) in got)
        out[pid] = {"planted": len(planted), "found": found, "other_hits": len(rows) - found}
    return out


def site_file(data: str | Path, res: dict) -> dict:
    seed = json.loads((Path(data) / "synth_truth.json").read_text(encoding="utf-8")).get("seed")
    return {"seed": seed, "planted": sum(r["planted"] for r in res.values()), "found": sum(r["found"] for r in res.values()),
            "other_hits": sum(r["other_hits"] for r in res.values()), "items": res}


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    site = None
    if "--site" in a:
        i = a.index("--site")
        site = Path(a[i + 1])
        del a[i:i + 2]
    if len(a) != 2:
        print(__doc__)
        return 2
    res = check(a[0], a[1])
    if site is not None:
        site.mkdir(parents=True, exist_ok=True)
        (site / "findability.json").write_text(json.dumps(site_file(a[0], res), indent=1) + "\n", encoding="utf-8")
    for pid, r in res.items():
        print(f"{pid}: planted found {r['found']}/{r['planted']}, other hits {r['other_hits']}")
    return 0 if all(r["found"] == r["planted"] for r in res.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
