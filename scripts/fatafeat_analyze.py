"""Analyze fatafeat_results.json: per-ingredient breakdown + failure taxonomy.

Usage: python scripts/fatafeat_analyze.py [--results data/fatafeat_results.json]
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

AR = re.compile(r"[\u0600-\u06ff]")


def is_ar(s: str) -> bool:
    return bool(AR.search(s or ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="data/fatafeat_results.json")
    args = ap.parse_args()
    results = json.loads(Path(args.results).read_text(encoding="utf-8"))

    ok = [r for r in results if r["status"] == "ok"]
    print("=" * 100)
    print("PER-RECIPE SUMMARY")
    print("=" * 100)
    for r in ok:
        n = len(r["ingredients"])
        matched = sum(1 for i in r["ingredients"] if i["fdc_id"])
        gramd = sum(1 for i in r["ingredients"] if i["grams"] is not None)
        ps = r["per_serving"] or {}
        wc = Counter(i for ing in r["ingredients"] for i in ing["warnings"])
        print(f"\n{r['category']:<10} | {r['title'][:44]:<44} | ings {n:>2} | "
              f"match {matched:>2} | grams {gramd:>2} | serv {r['servings']} | "
              f"kcal/serv {ps.get('kcal')}")
        if wc:
            print(f"{'':<12} warnings: {dict(wc)}")

    print("\n" + "=" * 100)
    print("UNMATCHED INGREDIENTS (no FDC match) — lexicon gap candidates")
    print("=" * 100)
    unmatched = [(rec, i) for rec in ok for i in rec["ingredients"] if not i["fdc_id"]]
    for rec, i in unmatched:
        print(f"  [{rec['category']:<10}] {i['original'][:64]}")

    print("\n" + "=" * 100)
    print("MATCHED BUT NULL GRAMS — gram-resolution gap candidates")
    print("=" * 100)
    for rec in ok:
        for i in rec["ingredients"]:
            if i["fdc_id"] and i["grams"] is None:
                print(f"  [{rec['category']:<10}] {i['original'][:52]:<52} -> {i['usda_desc'][:40]}")

    print("\n" + "=" * 100)
    print("MATCHED SAMPLE (first 3 per recipe) — spot-check correctness")
    print("=" * 100)
    for rec in ok:
        m = [i for i in rec["ingredients"] if i["fdc_id"]]
        print(f"\n{rec['title'][:50]}")
        for i in m[:3]:
            print(f"   {i['original'][:38]:<38} -> [{i['confidence'] or '-':<6}] {i['usda_desc'][:52]} "
                  f"| {i['grams']}g ({i['grams_basis']}) | {i['kcal']:.0f} kcal")

    # language + status stats
    ings = [i for rec in ok for i in rec["ingredients"]]
    print("\n" + "=" * 100)
    print("AGGREGATE")
    print("=" * 100)
    langs = Counter("ar" if is_ar(i["original"]) else "en/latn" for i in ings)
    print(f"ingredients: {len(ings)}; lang mix: {dict(langs)}")
    print(f"matched: {sum(1 for i in ings if i['fdc_id'])} / {len(ings)} "
          f"({100 * sum(1 for i in ings if i['fdc_id']) / len(ings):.0f}%)")
    print(f"confidence of matched: {dict(Counter(i['confidence'] for i in ings if i['fdc_id']))}")
    print(f"grams present: {sum(1 for i in ings if i['grams'] is not None)} / {len(ings)}")
    print(f"grams basis: {dict(Counter(i['grams_basis'] for i in ings))}")
    print(f"top warnings: {Counter(w for i in ings for w in i['warnings']).most_common(8)}")
    errs = [r for r in results if r["status"] == "error"]
    print(f"error rows: {[(r['category'], r.get('error', '')[:60]) for r in errs]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
