# nutrimap — Recipe → USDA Nutrition Mapper API

Deterministic recipe parsing + USDA FoodData Central mapping. **No LLM, no external AI
calls anywhere** — rules, lexicons, and a local SQLite/FTS5 index only. Same input +
same data versions = byte-identical output. Unknown means `null` + warning, never a guess.

## Layout

```
src/nutrimap/        pipeline: ingest → parse → match → grams → nutrition → api
lexicons/            ALL language knowledge (units/foods/prep/numbers EN+AR, density, pins)
scoring/config.yaml  matcher weights + confidence thresholds (versioned, hashed into meta)
scripts/             download_fdc.py · build_index.py · create_api_key.py · eval.py
data/                raw FDC CSVs + built index + runtime db + api_keys.json (gitignored)
tests/               unit · property · fixtures · golden (user-provided set)
DECISIONS.md         every trade-off, logged
```

## Quick start

```bash
pip install -e ".[dev]"                    # Python 3.12
python scripts/download_fdc.py --out-dir data/raw/fdc/2026-10-29      # 463 MB
python scripts/build_index.py \
  --full-dir data/raw/fdc/2026-10-29/FoodData_Central_csv_2026-10-29 \
  --foundation-v2-dir data/raw/fdc/2026-10-29/foundation_v2/FoodData_Central_foundation_food_csv_2026-10-29 \
  --out data/index/nutrimap.sqlite --release 2026-10-29               # ~75 s
python scripts/create_api_key.py --label dev --rpm 120
uvicorn --factory nutrimap.api.app:create_app --port 8000
```

## API

- `POST /v1/recipes/analyze` — body: `{url | html | text, servings?, options?}`.
  Auth: `X-API-Key` (or `Authorization: Bearer`). Returns per-ingredient
  `{original, parsed, canonical_name, usda{fdcId, description, dataType, score,
  confidence, margin, alternatives, reason}, grams{value, basis}, nutrients, warnings}`,
  `totals`, `per_serving`, `overall_confidence`, `warnings[]`,
  `meta{fdc_release, lexicon_version, scoring_version, package_versions, extraction_attempts}`.
- `GET /v1/health` — releases, versions, resolved nutrient-id map (public).
- `GET /v1/unknown-terms` — unmapped ingredients + top-3 deterministic suggestions (auth).

## Reproduce the index

FDC release **2026-10-29** (October 2026 full download + corrected Foundation v2).
The builder resolves nutrient IDs from `nutrient.csv` at build time (never hardcoded),
keeps core types only (Foundation + SR Legacy + FNDDS 2021-2023, decision D1), and
records `index_hash` in `meta`. Rebuild deterministically; the hash goes into every response.

## Testing / eval

```bash
PYTHONPATH=src pytest tests/ -q
PYTHONPATH=src python scripts/eval.py        # golden set (tests/golden/README.md schema)
```

CI runs fully offline (fixtures only). Add your recipe list to `tests/golden/` (D3)
and re-run eval for parse accuracy, match acc@1, unmatched rate, and median/p90 kcal error.

## Notes

- Playwright render fallback is opt-in (`options.render=true`) and must be installed
  separately (`pip install ".[render]" && playwright install chromium`) — decision D5.
- Cooking adjustments (oil absorption, marinade discard) are intentionally OFF (D8);
  recipes that likely involve frying get `W_COOKING_ADJUSTMENT_UNAPPLIED` instead.
- Per-key rate limits are in-process token buckets; for multi-replica deployment put
  Redis behind the limiter (A18).
- Licensing: USDA FoodData Central data is CC0 public domain.
