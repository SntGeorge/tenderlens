"""Nothing private may reach a published folder (``site/``, the Pages artifact): named pattern hits, the composite view, co-bidding pairs.

On a public page about real data those files would read as accusations; the site shows counts only. This module looks at a folder by file names
and by the columns of its Parquet files, so a mistake in a copy step is caught whatever produced the file.

    python -m tenderlens.published <folder> [<folder> ...]     # exit 1 and a list of problems (file names, never contents)
"""
from __future__ import annotations

import sys
from pathlib import Path

FORBIDDEN_STEMS = frozenset({"pairs", "pattern_entities", "synth_truth"})
FORBIDDEN_SUFFIXES = (".tar", ".tar.enc", ".enc")
FORBIDDEN_PREFIXES = ("pattern_hits", "analyst")
# columns that only the named hit files have (a published explorer table never needs them)
HIT_ONLY_COLUMNS = frozenset({"pattern_id", "evidence", "evidence_tenders", "other_supplier_id", "winner_id"})


def _stem(name: str) -> str:
    for suffix in (".parquet", ".csv.gz", ".csv", ".json", ".jsonl", ".tar.enc", ".tar", ".enc"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def problems(folder: str | Path) -> list[str]:
    root = Path(folder)
    if not root.exists():
        return [f"{root}: does not exist"]
    out: list[str] = []
    parquet: list[Path] = []
    for p in sorted(q for q in root.rglob("*") if q.is_file()):
        rel = p.relative_to(root)
        if _stem(p.name) in FORBIDDEN_STEMS or p.name.endswith(FORBIDDEN_SUFFIXES) or p.name.startswith(FORBIDDEN_PREFIXES):
            out.append(f"{root}: {rel} is a private output and must not be published")
        if p.suffix == ".parquet":
            parquet.append(p)
    if parquet:
        import duckdb

        con = duckdb.connect()
        try:
            for p in parquet:
                q = str(p).replace("'", "''")
                try:
                    cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{q}')").fetchall()}
                except duckdb.Error:
                    out.append(f"{root}: {p.relative_to(root)} cannot be read as Parquet, so its columns are not known")
                    continue
                if cols & HIT_ONLY_COLUMNS:
                    out.append(f"{root}: {p.relative_to(root)} has columns of the named hit files {sorted(cols & HIT_ONLY_COLUMNS)}")
        finally:
            con.close()
    return out


def main(argv: list[str] | None = None) -> int:
    folders = sys.argv[1:] if argv is None else argv
    if not folders:
        print(__doc__)
        return 2
    bad = [m for f in folders for m in problems(f)]
    print("\n".join(bad) if bad else "nothing private in: " + ", ".join(folders))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
