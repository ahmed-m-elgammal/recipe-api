"""Query the built FTS5 index directly for candidate FDC entries.

Run: PYTHONPATH=src python3 scripts/index_lookup.py --q "tea" [--limit 12]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DB = REPO / "data" / "index" / "nutrimap.sqlite"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--q", required=True)
    ap.add_argument("--limit", type=int, default=12)
    args = ap.parse_args()
    con = sqlite3.connect(DB)
    terms = " ".join(f'"{t}"*' for t in args.q.split())
    rows = con.execute(
        "SELECT f.fdc_id, f.description, f.data_type FROM foods_fts "
        "JOIN foods f ON f.fdc_id = foods_fts.rowid "
        "WHERE foods_fts MATCH ? ORDER BY bm25(foods_fts) LIMIT ?",
        (terms, args.limit)).fetchall()
    for fdc_id, desc, dt in rows:
        print(f"{fdc_id:>9}  [{dt:<12}] {desc}")
    if not rows:
        print("(no FTS hits)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
