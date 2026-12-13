# Golden Set — schema and workflow

The golden set is **user-provided** (decision D3): drop recipe entries here as YAML
files, then run `PYTHONPATH=src python scripts/eval.py`.

## Entry schema

```yaml
name: fattoush-01            # free-form id
input:
  text: |                    # OR  fixture: html/somepage.html  (relative to tests/fixtures)
    Levantine Fattoush (serves 4)
    2 tomatoes, chopped
    ...
  # fixture: html/seriouseats-fattoush.html
options: {}                  # optional AnalyzeOptions dict, e.g. {cup_ml: 240}
expected:
  ingredients:
    - contains: "tomatoes"   # substring of the original line
      canonical: tomato      # expected canonical name
      fdc_id: 170457         # optional: expected USDA match (acc@1)
      grams: 246             # optional: expected grams (relative error reported)
  totals_kcal: {value: 950, tolerance_pct: 10}
  per_serving_kcal: {value: 238, tolerance_pct: 10}
```

## Metrics produced

- parse accuracy — lines whose canonical matches the expectation
- match acc@1 — lines whose chosen fdcId equals the expectation
- unmatched rate — lines with no USDA match
- lexicon coverage — lines resolved by the lexicon
- grams relative error (median / p90)
- kcal relative error (median / p90) — **target: median < 10% on covered recipes**

## Hand-verification

For each entry you add, hand-verify `fdc_id` and the expected kcal/grams against the
FDC description shown in the response before committing. The eval is only as honest
as these annotations.
