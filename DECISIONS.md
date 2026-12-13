# DECISIONS — nutrimap (Recipe → USDA Nutrition Mapper)

Status log of architectural and product decisions. Newest at the bottom of each section.
Each entry: decision, rationale, trade-offs, and what would change it.

## Confirmed product decisions (user, 2026-12-13)

| # | Decision | Choice | Consequence |
|---|----------|--------|-------------|
| D1 | Index scope | **Core only: Foundation (10/2026) + SR Legacy (04/2018) + FNDDS 2021-2023**, October 2026 full-download release (`2026-10-29`) | Smallest/fastest index (~0.5 GB SQLite). Brand-named ingredients (Nutella, store-bought dough) will not match unless a lexicon pin exists. Branded is a pluggable extension: build script accepts `--include-branded` and the scorer already supports the data type. |
| D2 | Arabic scope | **MSA + Levantine** | Matches the project's sample items (jameed, freekeh, samneh). Egyptian/Gulf/Maghrebi variants enter via `foods.ar.yaml` variants as data, not code. |
| D3 | Golden set | **User provides the recipe list** | Eval harness + schema shipped now (`tests/golden/`); metrics run the moment recipes are dropped in. Until then the regression corpus is unit/integration tests only. |
| D4 | Workflow | **Straight through M1–M6, one consolidated report** | No per-milestone pauses. Milestone acceptance criteria still enforced by tests. |
| D5 | Playwright | **Opt-in, deferred** | Not installed by default. `options.render=true` + `NUTRIMAP_ENABLE_RENDER=1` enables the JS fallback; lazy import fails with `E_JS_REQUIRED` if unavailable. |
| D6 | Deployment | **Public service shape** | API-key auth (X-API-Key / Bearer), per-key token-bucket rate limits, CORS config, Dockerfile + compose. Single-replica in-memory rate limiter; Redis noted as the multi-replica upgrade path. |
| D7 | Unknown terms | **Auto-suggest** | Unmatched terms are logged with top-3 scored candidate hints (deterministic scorer output), never auto-adopted into lexicons. Surfaced at `GET /v1/unknown-terms`. |
| D8 | Cooking adjustments | **All off, by default, forever-silent-never** | Oil absorption / marinade discard / alcohol retention are not implemented as defaults; recipes that likely involve deep-frying or long marinades get an explicit warning that values are raw-as-listed. |
| D9 | Nutrient panel | **Core 8**: kcal, protein, carbs, fat, fiber, sugar, saturated fat, sodium | Index stores exactly these (+kJ energy for conversion); response models omit others. |

## Architecture decisions (engineer, 2026-12-13)

- **A1 Local SQLite + FTS5 index.** Zero rate limits, offline CI, reproducible. FTS5 availability asserted at build; no silent fallback that changes ranking.
- **A2 Nutrient IDs resolved from `nutrient.csv` at build time** by name+unit patterns; stored in `index meta` and exposed at `GET /v1/health`. Never hardcoded from memory. kcal/ kJ both captured; kJ→kcal conversion only when a food lacks kcal, flagged `W_ENERGY_KJ_CONVERTED`.
- **A3 Only the core-8 (+kJ) nutrients are stored** per food (~14 nutrient ids). Keeps index small; full CSVs remain on disk for rebuilds with different subsets.
- **A4 Extraction order**: hand-rolled JSON-LD (tolerant: `@graph`, arrays, `@type` lists, malformed-JSON fallthrough) → recipe-scrapers 15.x `scrape_html` (offline) → extruct microdata/RDFa → Playwright (opt-in) → DOM heuristic (EN/AR headings, low confidence). Every attempt recorded in `meta.extraction_attempts`.
- **A5 Multiple recipes on one page**: choose the recipe whose name best matches the URL slug; otherwise the first with the most ingredient lines; warning `W_MULTIPLE_RECIPES`.
- **A6 SSRF**: scheme allowlist, no userinfo, resolve all A/AAAA, validate every address (private/loopback/link-local/ULA/multicast/reserved/CGNAT/metadata), re-validate each redirect hop, and connect through an httpcore network backend that re-checks the peer IP at connect time (anti-DNS-rebinding). If httpx transport introspection fails at runtime, degrades to pre-flight-only validation with a startup warning logged. Residual TOCTOU window documented.
- **A7 robots.txt**: 2xx → obey; 401/403 → treat site as disallowed; 404/410 → allow; other/timeout → allow + `W_ROBOTS_UNREACHABLE` (Google-conservative behavior documented). UA: `NutriMapBot/1.0`.
- **A8 Determinism contract**: response contains no wall-clock fields by default (`meta.generated_at` opt-in via `options.include_timestamp=true`, which breaks byte-identity and is excluded from the determinism test). All lists sorted deterministically; candidate ties broken by `(-score, data_type_rank, fdc_id)`; rapidfuzz/recipe-scrapers/extruct versions pinned in `requirements.txt` and echoed in `meta`. Error envelopes include a `request_id` (uuid) — determinism applies to successful analysis bodies.
- **A9 Quantity rounding**: nutrients and grams rounded to 2 decimals at the response boundary only; internal math in float; no Decimal (perf) — deterministic given pinned interpreter.
- **A10 Arabic matching key folding**: tatweel/diacritics stripped, alef forms → ا, ى→ي, ة→ه (never deleted — طحين flour vs طحينة tahini stay distinct), digits unified, punctuation → space. A collision checker runs over the full lexicon at load: two different canonicals folding to the same key is a load-time error.
- **A11 Arabic morphology is lookup-guarded**: الـ/و/ب/ل/ف prefixes and dual/plural suffixes are stripped only when the remainder resolves in the lexicon; the system never generates guesses from morphology.
- **A12 Unit defaults**: كوب=240 ml (request-overridable `options.cup_ml`), tbsp=15 ml (`options.tablespoon_ml`), tsp=5 ml, رطل=454 g, oz=28.35 g. Range quantities → midpoint grams with min/max echoed.
- **A13 Vague quantities** ("to taste", "a pinch", "حسب الرغبة", "for serving"): parsed, listed, excluded from totals by default; `options.include_vague=true` includes them with their documented default grams.
- **A14 Grams priority**: explicit weight in line → package weight ("1 (14 oz) can") → FDC portion volume×density → FDC portion count units (medium onion, clove, slice) → lexicon density table → lexicon per-ingredient default → null + `W_GRAMS_MISSING`. `grams.basis` records which rung.
- **A15 FDC volume density is derived from `food_portion.csv`** (grams per cup/tbsp of the matched food), not a static table; the static table in `lexicons/density.yaml` is only for foods whose FDC entry lacks volume portions, and carries a documented source + low confidence flag.
- **A16 Site nutrition comparison**: schema.org `NutritionInformation` captured when present; compared per-serving against ours; >15% delta → `W_SITE_NUTRITION_MISMATCH` (their data may include branding errors; we never adopt their numbers).
- **A17 Caching**: runtime SQLite `runtime.db` (url_cache + unknown_terms) separate from the read-only index. Cache keyed by normalized URL, TTL 7 d, ETag/Last-Modified revalidation. Cache poisoning guarded by response size cap + content-type sanity + storing status.
- **A18 Public-service auth**: keys stored as sha256 hashes in `data/api_keys.json` (never plaintext), created by `scripts/create_api_key.py`; `X-API-Key` or `Authorization: Bearer`; per-key rpm token bucket in-process; `/v1/health` unauthenticated; 401/403/429 with stable codes.
- **A19 Package name `nutrimap`**, repo `recipe-nutrition-api/`, package layout `src/nutrimap/`, Python 3.12 (3.12.16 in this environment).
- **A20 The API fetches only URLs the client explicitly submits.** No crawling, no discovery.

## Open items

- Golden set recipes pending from user (D3). Harness + schema ready.
- Branded index activation deferred (D1); scorer/config support exists.
- Multi-replica rate limiting (Redis) deferred until scale demands it (D6/A18).
- Confidence bucket thresholds are initial values; recalibrate with golden set in M6.

## Implementation decisions (M1-M6 build, 2026-12-13)

- **A21 Data reality vs assumptions.** `food.csv` data types are `sr_legacy_food` /
  `survey_fndds_food` / `foundation_food` (normalized to `sr_legacy`/`survey_fndds`/`foundation`
  at build). Sugars exist under BOTH `1063 Sugars, Total` (SR Legacy) and `2000 Total Sugars`
  (FNDDS/Foundation) — slots map to id lists (A2 hardened). Foundation taken from the
  corrected v2 archive (498 foods).
- **A22 Index size:** 13,723 foods (7,793 SR + 5,432 FNDDS + 498 Foundation), 116k nutrient
  rows, 36.9k portions → 9 MB SQLite. Build ~75 s streaming 27.4M nutrient rows. Portion
  gram weights normalized per 1 unit; duplicate measure rows deduped.
- **A23 Matching signal stack** (what actually made acc correct): FTS5 prefix queries
  (`tomato*` → tomatoes) → exact-phrase assist query (guarantees subject entries surface) →
  plural stems (tomatoes→tomato) → subject-phrase rule (FDC head = subject + first qualifier;
  "Beef, ground" matches "ground beef"; unrequested subject extensions like "rice milk" /
  "Pasta mix" / composed dishes with " with " are penalized) → prefix bonus (desc leads with
  subject) → conditional penalties (milk/juice/sauce/… only when not in canonical; babyfood/
  toddler/restaurant/immitation/fat-free/low-sodium; ALL-CAPS brand chains) → recipe name
  tokens refine the query ("chicken breast" beats "Chicken, back") → prefer keywords
  (tomato→red ripe) → brevity + tiered portion bonus (home measures beat weight-only rows).
- **A24 No fuzz cap.** Candidate lists are NOT truncated by fuzzy rank ties (ties are
  ubiquitous); the feature scorer is cheap and decides. Portions lookups are lru_cached.
- **A25 Standard-portion ml.** FDC household weights are defined against STANDARD measures
  (240/15/5 ml). Request `cup_ml`/`tablespoon_ml` scale the recipe side only; density =
  gram_weight / standard_ml. Guarantees `cup_ml=200` converts physically correctly.
- **A26 Live-page findings** (loveandlemons, BBC Good Food probes): bot walls return 403/406
  (mapped to stable codes); Cloudflare Turnstile beacons appear on normal pages — captcha
  markers only on small bodies with strong interstitial strings; ingredient bullets
  (▢/•) stripped; glued fractions "1½" → "1 1/2"; trailing comma clauses
  ("all-purpose flour, spooned and leveled", "milk, plus more") fall back to the first
  comma segment; unit plurals (tablespoons/teaspoons) added to exact variants.
- **A27 Determinism verified** on the real index: two identical analyze calls hash equal.
  20 concurrent server requests all 200; live URL analyze ~0.8 s cached (fetch+extract).
- **A28 Eval seeds:** 2 regression recipes (EN + AR): parse accuracy 12/12, lexicon
  coverage 100%, kcal median error 1.1%, p90 1.5%. Full golden metrics await the
  user-provided recipe list (D3).
- **A29 Fatafeat presentation forms (2026-12-13 live test):** fatafeat.com serves Arabic
  PRESENTATION FORM glyphs (U+FB50-FDFF / U+FE70-FEFF) in some recipes — a whole recipe
  matched 0%. normalize_display now uses NFKC (folds glyph forms + ligatures; fraction
  slash U+2044 mapped back to "/"), and fold_key unifies Persian yeh ی (U+06CC) / kaf ک
  (U+06A9) emitted by NFKC onto Arabic ي/ك. Peh گ/پ intentionally NOT folded (no safe
  Arabic target; unknown beats wrong).
- **A30 Head-anchored prefix fallback:** unknown modifiers after the food noun
  ("بصلة صفراء مفرومة", "بطاطس مقطعة شرائح") killed matches. Parser now drops tokens from
  the END (longest-first, deterministic) and flags W_PARTIAL_LEXICON (new WarningCode).
  Head is never abandoned: "مرق لحم بقري" cannot degrade to "beef" — only prefixes of the
  head are tried.
- **A31 Fuzz gate stem mismatch:** the candidate re-rank compared raw query tokens vs
  stemmed description tokens, so plural canonicals ("cloves"→"clove", "cowpeas", "oysters")
  died with ZERO candidates. Gate now takes max(raw-vs-stemmed, stem-vs-stem) — strictly
  additive, no legacy candidate can be lost.
- **A32 Arabic surface tokens never refine FDC queries:** non-Latin name tokens streamed
  into extra_recipe and diluted token recall ("باكينج بودر" → Baking chocolate beat the
  true Leavening agents entry). extra_recipe filters to ASCII tokens.
- **A33 Fetch provenance excluded from the byte-identical contract:** meta
  extraction_attempts carried from_cache (runtime state) — first vs cached URL analyses
  differed by one byte-path. Removed from the response; cache provenance stays in logs.
  Re-verified: 3 consecutive live URL analyses byte-identical.
- **A34 Foundation sourcing fallback:** the standalone foundation archive (v2 layout) has
  no food.csv/food_nutrient.csv; passing it as --foundation-v2-dir silently produced a
  13,225-food index (no foundation). build_index.py now falls back to the full archive's
  foundation_food rows (498) and streams its nutrients/portions — index reproducibly
  13,723 foods, hash 588cc4a02e6c3ee0.
- **A35 Fatafeat test round results (before → after fixes):** live sample of 12 URLs
  (deterministic seed=42, 6 categories): 11/12 processed (1 how-to article correctly
  rejected E_NO_INGREDIENTS); ingredients 136: unmatched 83 → 7; high-confidence 11 → 54;
  null grams 91 → 48; per-serving kcal present 9 → 10 recipes. Lexicon: +28 AR entries,
  +AR units (كجم, bare ملعقة→tablespoon, Gulf معالق كبار, ثمرة counter, أعواد/عود sprig),
  +prep (مطحون/مفتت/ناشف), +stopwords (شوية/للتزيين); pins: beef stock 172883, chicken
  stock 172884; prefer fixes: sugar→white granulated, cinnamon→ground, cloves→ground,
  tea→hot black, mango/pineapple→raw, oysters→raw, cowpeas→common blackeyes, baking
  powder→leavening agents. Rice vinegar has NO FDC core entry — left unmappable (generic
  vinegar via subset fallback, D7 honest-unknown).
- **A36 Known open gaps from the Fatafeat round:** generic لحم → lamb (tacos context wants
  beef; lexicon keeps deterministic لحم بقر variant for beef); "Lamb, chop" chosen for
  boneless generic meat (no NS cut entry); كريمة اللوتس / صوص اللوتس (brand) resolve to
  generic cream / unknown — branded index remains off (D1); mustard teaspoon gram weight
  unresolved (W_GRAMS_MISSING, honest null). Confidence thresholds still await the
  user-provided golden set (D3) for calibration.
