"""Run the full nutrimap pipeline over fatafeat.com recipe URLs (real-site test).

Usage: PYTHONPATH=src python scripts/fatafeat_run.py [--urls data/fatafeat_urls.json]
      [--out data/fatafeat_results.json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nutrimap.models.schemas import AnalyzeRequest  # noqa: E402
from nutrimap.pipeline import Pipeline  # noqa: E402


def ingredient_row(i: int, ing) -> dict:
    g = ing.grams
    return {
        "index": i,
        "original": ing.original,
        "lang": str(ing.lang),
        "canonical": ing.canonical_name,
        "usda_desc": ing.usda.description if ing.usda else None,
        "usda_type": ing.usda.data_type if ing.usda else None,
        "fdc_id": ing.usda.fdc_id if ing.usda else None,
        "confidence": ing.usda.confidence if ing.usda else None,
        "grams": g.value,
        "grams_basis": g.basis if g.basis is not None else None,
        "kcal": ing.nutrients.kcal,
        "included": ing.included_in_totals,
        "warnings": [w.value for w in ing.warnings],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", default=str(REPO / "data" / "fatafeat_urls.json"))
    ap.add_argument("--out", default=str(REPO / "data" / "fatafeat_results.json"))
    args = ap.parse_args()

    items = json.loads(Path(args.urls).read_text(encoding="utf-8"))
    pipe = Pipeline(REPO / "data" / "index" / "nutrimap.sqlite",
                    REPO / "lexicons", REPO / "scoring" / "config.yaml",
                    REPO / "data" / "fatafeat_runtime.db")

    results = []

    async def run_all() -> None:
        for item in items:
            url, cat = item["url"], item["category"]
            t0 = time.monotonic()
            rec: dict = {"category": cat, "url": url}
            try:
                resp = await pipe.analyze(AnalyzeRequest(url=url))
                recipe = resp.recipe
                rec["status"] = "ok"
                rec["title"] = recipe.get("title")
                rec["servings"] = recipe.get("servings_min") or recipe.get("servings")
                rec["yield_text"] = recipe.get("yield_text")
                rec["fetch_ms"] = round((time.monotonic() - t0) * 1000)
                rec["ingredients"] = [ingredient_row(k, ing) for k, ing in enumerate(resp.ingredients, 1)]
                rec["totals"] = resp.totals.nutrients.model_dump()
                rec["matched_count"] = resp.totals.matched_count
                rec["ingredient_count"] = resp.totals.ingredient_count
                rec["per_serving"] = resp.per_serving.nutrients.model_dump() if resp.per_serving else None
                rec["overall_confidence"] = resp.overall_confidence.model_dump()
                rec["warnings"] = [w.value for w in resp.warnings]
                rec["meta"] = resp.meta.model_dump()
            except Exception as e:  # noqa: BLE001 — report failures per URL
                rec["status"] = "error"
                rec["error"] = f"{type(e).__name__}: {e}"
                rec["fetch_ms"] = round((time.monotonic() - t0) * 1000)
            results.append(rec)
            brief = rec.get("title") or rec.get("error", "")
            print(f"[{rec['status']}] {cat}: {brief[:60]} ({rec['fetch_ms']}ms)", flush=True)

    asyncio.run(run_all())

    Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {args.out} ({len(results)} recipes)")

    # ---- quick aggregate -------------------------------------------------
    ok = [r for r in results if r["status"] == "ok"]
    ings = [r for rec in ok for r in rec["ingredients"]]
    conf = {}
    for r in ings:
        conf[r["confidence"]] = conf.get(r["confidence"], 0) + 1
    bases = {}
    for r in ings:
        bases[r["grams_basis"]] = bases.get(r["grams_basis"], 0) + 1
    null_grams = sum(1 for r in ings if r["grams"] is None)
    ps = [rec["per_serving"]["kcal"] for rec in ok if rec["per_serving"] and rec["per_serving"]["kcal"]]
    print(f"recipes ok: {len(ok)}/{len(results)}")
    print(f"ingredients: {len(ings)}; confidence: {conf}")
    print(f"grams bases: {bases}; null grams: {null_grams}")
    if ps:
        print(f"per-serving kcal: n={len(ps)} median={statistics.median(ps):.0f} "
              f"min={min(ps):.0f} max={max(ps):.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
