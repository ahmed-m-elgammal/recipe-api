"""Eval harness (M6): runs the pipeline over tests/golden/*.yaml and reports
parse accuracy, lexicon coverage %, match acc@1, unmatched rate, grams error,
median/p90 kcal error (spec §Testing).

Golden entry schema (tests/golden/README.md):
  - input: text | fixture: <file under tests/fixtures/html>
  - servings: optional expected servings
  - expected:
      ingredients: [{contains: <substring of original>, canonical: <expected canonical>, fdc_id: <expected id>}]
      per_serving_kcal: {value: <float>, tolerance_pct: 10}
      totals_kcal: {value: <float>, tolerance_pct: 10}

Usage: PYTHONPATH=src python scripts/eval.py [--gold-dir tests/golden] [--index data/index/nutrimap.sqlite]
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nutrimap.models.schemas import AnalyzeRequest  # noqa: E402
from nutrimap.pipeline import Pipeline  # noqa: E402


def load_gold(gold_dir: Path) -> list[dict]:
    entries = []
    for path in sorted(gold_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            entries.extend(data)
        else:
            entries.append(data)
    return entries


def run(gold_dir: Path, index: Path) -> int:
    pipe = Pipeline(index, REPO / "lexicons", REPO / "scoring" / "config.yaml",
                    REPO / "data" / "eval_runtime.db")
    entries = load_gold(gold_dir)
    if not entries:
        print("No golden entries found — see tests/golden/README.md for the schema.")
        return 0

    n_lines = n_parse_ok = n_match_expected = n_matched = 0
    kcal_errors: list[float] = []
    grams_errors: list[float] = []
    per_recipe = []

    for e in entries:
        inp = e["input"]
        if "text" in inp:
            req = AnalyzeRequest(text=inp["text"])
        else:
            html = (REPO / "tests" / "fixtures" / inp["fixture"]).read_text(encoding="utf-8")
            req = AnalyzeRequest(html=html)
        import asyncio
        from nutrimap.models.schemas import AnalyzeOptions
        opts = e.get("options") or {}
        req2 = req.model_copy(update={"options": AnalyzeOptions(**opts)})
        resp = asyncio.run(pipe.analyze(req2))

        expected = e.get("expected", {})
        recipe_report = {"entry": e.get("name", "?"), "issues": []}

        # per-ingredient checks
        for exp in expected.get("ingredients", []):
            n_lines += 1
            found = None
            for ing in resp.ingredients:
                if exp["contains"].lower() in ing.original.lower():
                    found = ing
                    break
            if found is None:
                recipe_report["issues"].append(f"line not found: {exp['contains']!r}")
                continue
            canon_ok = exp.get("canonical") in (found.canonical_name or "")
            if canon_ok:
                n_parse_ok += 1
            else:
                recipe_report["issues"].append(
                    f"{exp['contains']!r}: canonical {found.canonical_name!r} != {exp.get('canonical')!r}")
            got_id = found.usda.fdc_id if found.usda else None
            if exp.get("fdc_id"):
                if got_id == exp["fdc_id"]:
                    n_match_expected += 1
                else:
                    recipe_report["issues"].append(
                        f"{exp['contains']!r}: fdc_id {got_id} != {exp['fdc_id']}")
            if got_id is not None:
                n_matched += 1
            if exp.get("grams") and found.grams.value is not None:
                grams_errors.append(abs(found.grams.value - exp["grams"]) / exp["grams"])

        # kcal checks
        for key, block_name in (("per_serving_kcal", "per_serving"), ("totals_kcal", "totals")):
            exp = expected.get(key)
            if exp and resp.per_serving and block_name == "per_serving":
                got = resp.per_serving.nutrients.kcal
            elif exp and block_name == "totals":
                got = resp.totals.nutrients.kcal
            else:
                got = None
            if exp and got is not None:
                err = abs(got - exp["value"]) / exp["value"]
                kcal_errors.append(err)
                if err > exp.get("tolerance_pct", 10) / 100:
                    recipe_report["issues"].append(f"{key}: got {got}, expected {exp['value']} (+{err:.0%})")

        if recipe_report["issues"]:
            per_recipe.append(recipe_report)

    # coverage: share of lines with a lexicon canonical
    covered = n_parse_ok
    print("=" * 64)
    print("nutrimap eval report")
    print(f"  entries run:            {len(entries)}")
    print(f"  ingredient checks:      {n_lines}")
    print(f"  parse accuracy:         {covered}/{n_lines} = {covered / n_lines:.0%}" if n_lines else "  parse accuracy:         n/a")
    if n_lines:
        print(f"  match acc@1 (expected): {n_match_expected}/{n_lines} = {n_match_expected / n_lines:.0%}")
        print(f"  unmatched rate:         {1 - n_matched / n_lines:.0%}")
        print(f"  lexicon coverage:       {n_parse_ok / n_lines:.0%}")
    if grams_errors:
        print(f"  grams rel-error:        median {statistics.median(grams_errors):.1%}  p90 {sorted(grams_errors)[int(0.9 * len(grams_errors))]:.1%}")
    if kcal_errors:
        print(f"  kcal rel-error:         median {statistics.median(kcal_errors):.1%}  p90 {sorted(kcal_errors)[int(0.9 * len(kcal_errors))]:.1%}")
    print("=" * 64)
    for r in per_recipe:
        print(f"[{r['entry']}]")
        for issue in r["issues"]:
            print(f"  - {issue}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold-dir", type=Path, default=REPO / "tests" / "golden")
    ap.add_argument("--index", type=Path, default=REPO / "data" / "index" / "nutrimap.sqlite")
    a = ap.parse_args()
    sys.exit(run(a.gold_dir, a.index))


if __name__ == "__main__":
    main()
