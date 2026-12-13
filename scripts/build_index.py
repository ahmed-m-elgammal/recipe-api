"""Build the local SQLite + FTS5 index from FDC bulk CSVs (M1).

Usage:
  python scripts/build_index.py \
      --full-dir data/raw/fdc/2026-10-29/FoodData_Central_csv_2026-10-29 \
      --foundation-v2-dir data/raw/fdc/2026-10-29/foundation_v2/FoodData_Central_foundation_food_csv_2026-10-29 \
      --out data/index/nutrimap.sqlite --release 2026-10-29

Core data types only (D1): foundation (from corrected v2 archive), sr_legacy, survey_fndds.
Nutrient IDs are RESOLVED FROM nutrient.csv by name+unit patterns — never hardcoded (A2).
Only the core-8 (+kJ energy) nutrients are stored (A3).
Deterministic inserts (sorted by fdc_id) + logical content hash (A8/A1).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nutrimap.lang.normalize import fold_key, normalize_display  # noqa: E402

CORE_TYPES = ("sr_legacy_food", "survey_fndds_food")

DT_NORMALIZE = {"sr_legacy_food": "sr_legacy", "survey_fndds_food": "survey_fndds",
                "foundation_food": "foundation", "branded_food": "branded"}

# name/unit patterns; RESOLVED against the actual nutrient.csv, asserted below
NUTRIENT_PATTERNS: list[tuple[str, str, list[tuple[str, str]]]] = [
    # (slot, unit expectation, [(name, unit) candidates]) — unit checked case-insensitively
    ("kcal", "kcal", [("Energy", "kcal"), ("Energy", "KCAL")]),
    ("kj", "kj", [("Energy", "kJ"), ("Energy", "KJ")]),
    ("protein_g", "g", [("Protein", "")]),
    ("carbs_g", "g", [("Carbohydrate, by difference", "")]),
    ("fat_g", "g", [("Total lipid (fat)", "")]),
    ("fiber_g", "g", [("Fiber, total dietary", "")]),
    ("sugar_g", "g", [("Sugars, total", ""), ("Sugars, Total", ""), ("Total Sugars", "")]),
    ("sat_fat_g", "g", [("Fatty acids, total saturated", "")]),
    ("sodium_mg", "mg", [("Sodium, Na", "")]),
]


def _read_csv(path: Path) -> csv.DictReader:
    f = open(path, "r", encoding="utf-8", newline="")
    return csv.DictReader(f)


def resolve_nutrient_map(nutrient_csv: Path) -> dict[str, list[int]]:
    """Read nutrient.csv and resolve core nutrient ids by exact name (+unit for Energy).

    A slot may resolve to MULTIPLE ids (e.g. sugar_g: 1063 "Sugars, Total" in SR Legacy
    AND 2000 "Total Sugars" in FNDDS/Foundation). Verified against the actual file (A2).
    """
    found: dict[str, list[int]] = {slot: [] for slot, _, _ in NUTRIENT_PATTERNS}
    for r in _read_csv(nutrient_csv):
        name = (r.get("name") or "").strip()
        unit = (r.get("unit_name") or r.get("unit") or "").strip()
        nid = int(r["id"])
        for slot, unit_exp, cands in NUTRIENT_PATTERNS:
            for cand_name, cand_unit in cands:
                if name.lower() == cand_name.lower() and (
                    cand_unit == "" or unit.lower() == cand_unit.lower()
                ):
                    if name.lower() == "energy" and unit_exp not in unit.lower():
                        continue
                    if nid not in found[slot]:
                        found[slot].append(nid)
    missing = [slot for slot, ids in found.items() if not ids]
    if missing:
        raise SystemExit(f"FATAL: could not resolve nutrient ids from nutrient.csv: {missing}")
    return found


def build(full_dir: Path, foundation_v2_dir: Path | None, out: Path, release: str) -> None:
    t0 = time.time()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    nutrient_map = resolve_nutrient_map(full_dir / "nutrient.csv")
    core_ids = {nid for ids in nutrient_map.values() for nid in ids}
    print(f"[1/6] nutrient map resolved: {nutrient_map}")

    # ---- measure units
    measure_units: dict[int, str] = {}
    for r in _read_csv(full_dir / "measure_unit.csv"):
        measure_units[int(r["id"])] = r["name"]
    print(f"[2/6] measure units: {len(measure_units)}")

    # ---- foods: core types from full dir; foundation from v2 dir when provided
    foods: dict[int, dict] = {}
    for r in _read_csv(full_dir / "food.csv"):
        dt = (r.get("data_type") or "").strip().lower()
        if dt in CORE_TYPES:
            fid = int(r["fdc_id"])
            foods[fid] = {
                "data_type": DT_NORMALIZE[dt],
                "description": r["description"],
                "category": r.get("food_category_id") or "",
            }
    foundation_source = None
    if foundation_v2_dir is not None and (foundation_v2_dir / "food.csv").exists():
        foundation_source = foundation_v2_dir
        n_added = 0
        for r in _read_csv(foundation_v2_dir / "food.csv"):
            dt = (r.get("data_type") or "").strip().lower()
            if dt == "foundation_food":
                fid = int(r["fdc_id"])
                foods[fid] = {"data_type": "foundation", "description": r["description"],
                              "category": r.get("food_category_id") or ""}
                n_added += 1
        print(f"      foundation v2 override applied: {n_added} foundation foods")
    else:
        # The foundation standalone archive (v2 layout) has NO food.csv/food_nutrient.csv
        # (lab-method layout instead). The FULL release archive's food.csv carries the
        # same foundation_food rows — fall back to it so foundation foods are never
        # silently dropped (A34; observed 2026-12-13: 498 foods missing, hash drifted).
        n_added = 0
        for r in _read_csv(full_dir / "food.csv"):
            dt = (r.get("data_type") or "").strip().lower()
            if dt == "foundation_food":
                fid = int(r["fdc_id"])
                foods[fid] = {"data_type": "foundation", "description": r["description"],
                              "category": r.get("food_category_id") or ""}
                n_added += 1
        if n_added:
            foundation_source = full_dir  # nutrients/portions come from the same dir
        print(f"      foundation from full archive: {n_added} foundation foods")
    print(f"[3/6] foods kept: {len(foods)} (sr_legacy_food+survey_fndds_food{'+foundation' if foundation_source else ''})")

    # ---- nutrients (stream both food_nutrient.csv files; filter by id + subset)
    per_food_nutrients: dict[int, dict[int, float]] = {fid: {} for fid in foods}
    for src in [full_dir] + ([foundation_v2_dir] if foundation_source not in (None, full_dir) else []):
        path = src / "food_nutrient.csv"
        rows = 0
        kept = 0
        for r in _read_csv(path):
            rows += 1
            try:
                fid = int(r["fdc_id"]); nid = int(r["nutrient_id"]); amt = float(r["amount"])
            except (ValueError, TypeError):
                continue
            if fid in per_food_nutrients and nid in core_ids:
                if nid not in per_food_nutrients[fid]:  # first wins (deterministic)
                    per_food_nutrients[fid][nid] = amt
                kept += 1
            if rows % 5_000_000 == 0:
                print(f"      ...streamed {rows:,} rows ({time.time()-t0:.0f}s)")
        print(f"      {path.parent.name}/food_nutrient.csv: {rows:,} rows -> kept {kept:,}")

    # ---- portions (stream both)
    per_food_portions: dict[int, list[tuple[str, float, str]]] = {}
    for src in [full_dir] + ([foundation_v2_dir] if foundation_source not in (None, full_dir) else []):
        path = src / "food_portion.csv"
        kept = 0
        for r in _read_csv(path):
            try:
                fid = int(r["fdc_id"])
            except (ValueError, TypeError):
                continue
            if fid not in foods:
                continue
            mw = r.get("gram_weight") or r.get("gram_weight") or ""
            try:
                gram_weight = float(mw)
            except (ValueError, TypeError):
                continue
            mu_id = r.get("measure_unit_id") or ""
            mu_name = measure_units.get(int(mu_id), "") if str(mu_id).isdigit() else ""
            pdesc = (r.get("portion_description") or "").strip()
            modifier = (r.get("modifier") or "").strip()
            label = " ".join(x for x in [pdesc, modifier] if x).strip()
            # normalize to per-1-unit gram weight and drop bare numeric tokens in labels
            try:
                amount = float(r.get("amount") or 1.0)
            except (ValueError, TypeError):
                amount = 1.0
            if amount > 0:
                gram_weight = gram_weight / amount
            label = " ".join(t for t in label.split() if not t.isdigit()).strip()
            row_t = (mu_name or pdesc or "portion", round(gram_weight, 3), label)
            bucket = per_food_portions.setdefault(fid, [])
            if row_t not in bucket:  # dedup identical measures (bunch 581 twice etc.)
                bucket.append(row_t)
            kept += 1
        print(f"      {path.parent.name}/food_portion.csv: kept {kept:,} portions")

    # ---- write SQLite
    con = sqlite3.connect(out)
    con.executescript(
        """
        PRAGMA journal_mode=OFF;
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE foods(
            fdc_id INTEGER PRIMARY KEY,
            data_type TEXT NOT NULL,
            description TEXT NOT NULL,
            description_norm TEXT NOT NULL,
            category TEXT
        );
        CREATE TABLE food_nutrients(fdc_id INTEGER, nutrient_id INTEGER, amount REAL,
            PRIMARY KEY(fdc_id, nutrient_id)) WITHOUT ROWID;
        CREATE TABLE nutrient_map(slot TEXT PRIMARY KEY, nutrient_id INTEGER);
        CREATE TABLE measure_units(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE portions(fdc_id INTEGER, unit_name TEXT, gram_weight REAL, label TEXT);
        CREATE INDEX idx_portions_fdc ON portions(fdc_id);
        CREATE INDEX idx_fn_nid ON food_nutrients(nutrient_id);
        """
    )
    try:
        con.execute(
            "CREATE VIRTUAL TABLE foods_fts USING fts5(description_norm, "
            "content='', tokenize='unicode61 remove_diacritics 2', prefix='2 3')"
        )
    except sqlite3.OperationalError as e:
        raise SystemExit(f"FATAL: FTS5 unavailable in this SQLite build ({e}). Refusing to build a degraded index.")

    hasher = hashlib.sha256()
    foods_sorted = sorted(foods.items())
    for fid, f in foods_sorted:
        dnorm = fold_key(f["description"])
        con.execute(
            "INSERT INTO foods VALUES (?,?,?,?,?)",
            (fid, f["data_type"], f["description"], dnorm, f["category"]),
        )
        con.execute("INSERT INTO foods_fts(rowid, description_norm) VALUES (?,?)", (fid, dnorm))
        hasher.update(f"{fid}|{f['data_type']}|{dnorm}\n".encode())
        nmap = per_food_nutrients.get(fid) or {}
        for nid in sorted(nmap):
            con.execute("INSERT INTO food_nutrients VALUES (?,?,?)", (fid, nid, nmap[nid]))
            hasher.update(f"n{nid}:{nmap[nid]};".encode())
        for row in sorted(per_food_portions.get(fid, [])):
            con.execute("INSERT INTO portions VALUES (?,?,?,?)", (fid, row[0], row[1], row[2]))
            hasher.update(f"p{row[0]}:{row[1]}:{row[2]};".encode())

    con.executemany(
        "INSERT INTO nutrient_map VALUES (?,?)",
        sorted((slot, json.dumps(ids)) for slot, ids in nutrient_map.items()),
    )
    con.executemany("INSERT INTO measure_units VALUES (?,?)", sorted(measure_units.items()))
    con.execute(
        "INSERT INTO meta VALUES ('fdc_release', ?)", (release,)
    )
    con.execute("INSERT INTO meta VALUES ('schema_version', ?)", ("1",))
    con.execute("INSERT INTO meta VALUES ('built_at_utc', ?)", (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),))
    con.execute("INSERT INTO meta VALUES ('nutrient_map', ?)", (json.dumps(nutrient_map, sort_keys=True),))
    con.execute("INSERT INTO meta VALUES ('index_hash', ?)", (hasher.hexdigest()[:16],))
    con.execute("INSERT INTO meta VALUES ('food_count', ?)", (str(len(foods)),))
    con.commit()
    con.execute("PRAGMA optimize")
    con.close()

    size_mb = out.stat().st_size / 1e6
    print(f"[4/6] index written: {out} ({size_mb:.1f} MB)")
    print(f"[5/6] index_hash: {hasher.hexdigest()[:16]}")
    print(f"[6/6] done in {time.time()-t0:.0f}s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full-dir", type=Path, required=True)
    ap.add_argument("--foundation-v2-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=Path("data/index/nutrimap.sqlite"))
    ap.add_argument("--release", default="2026-10-29")
    a = ap.parse_args()
    build(a.full_dir, a.foundation_v2_dir, a.out, a.release)


if __name__ == "__main__":
    main()
