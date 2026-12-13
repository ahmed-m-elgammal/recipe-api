"""Pydantic models defining the pipeline contract and the API response.

Every field that appears in a response is deterministic given
(input, fdc_release, lexicon_version, scoring_version, package versions).
No wall-clock values are emitted by default (DECISIONS A8).
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# ----------------------------------------------------------------------------- enums

Lang = Literal["ar", "en", "mixed", "other"]
State = Literal["raw", "cooked", "canned", "dried", "frozen", "unknown"]
GramsBasis = Literal[
    "explicit_weight",
    "package_weight",
    "fdc_portion_volume",
    "fdc_portion_count",
    "lexicon_density",
    "lexicon_default",
    "excluded_vague",
    "none",
]
ConfidenceGrade = Literal["high", "medium", "low"]


class ErrorCode(str, Enum):
    # fetch / extraction
    E_NO_INPUT = "E_NO_INPUT"
    E_MULTIPLE_INPUTS = "E_MULTIPLE_INPUTS"
    E_UNSUPPORTED_SCHEME = "E_UNSUPPORTED_SCHEME"
    E_BLOCKED_HOST_SSRF = "E_BLOCKED_HOST_SSRF"
    E_DNS_FAILURE = "E_DNS_FAILURE"
    E_ROBOTS_BLOCKED = "E_ROBOTS_BLOCKED"
    E_UPSTREAM_TIMEOUT = "E_UPSTREAM_TIMEOUT"
    E_PAGE_TOO_LARGE = "E_PAGE_TOO_LARGE"
    E_FETCH_403 = "E_FETCH_403"
    E_FETCH_404 = "E_FETCH_404"
    E_FETCH_5XX = "E_FETCH_5XX"
    E_CAPTCHA = "E_CAPTCHA"
    E_PAYWALL = "E_PAYWALL"
    E_REDIRECT_LOOP = "E_REDIRECT_LOOP"
    E_NOT_RECIPE = "E_NOT_RECIPE"
    E_NO_INGREDIENTS = "E_NO_INGREDIENTS"
    E_JS_REQUIRED = "E_JS_REQUIRED"
    # input / system
    E_BAD_REQUEST = "E_BAD_REQUEST"
    E_INDEX_MISSING = "E_INDEX_MISSING"
    E_INDEX_CORRUPT = "E_INDEX_CORRUPT"
    E_OVERRIDE_INVALID = "E_OVERRIDE_INVALID"
    E_SERVINGS_INVALID = "E_SERVINGS_INVALID"
    E_UNAUTHORIZED = "E_UNAUTHORIZED"
    E_FORBIDDEN = "E_FORBIDDEN"
    E_RATE_LIMITED = "E_RATE_LIMITED"
    E_INTERNAL = "E_INTERNAL"


class WarningCode(str, Enum):
    W_MULTIPLE_RECIPES = "W_MULTIPLE_RECIPES"
    W_JSONLD_MALFORMED = "W_JSONLD_MALFORMED"
    W_EXTRACTION_LOW_CONFIDENCE = "W_EXTRACTION_LOW_CONFIDENCE"
    W_ROBOTS_UNREACHABLE = "W_ROBOTS_UNREACHABLE"
    W_SERVINGS_MISSING = "W_SERVINGS_MISSING"
    W_SERVINGS_PARSED_RANGE = "W_SERVINGS_PARSED_RANGE"
    W_LANG_UNKNOWN = "W_LANG_UNKNOWN"
    W_UNKNOWN_INGREDIENT = "W_UNKNOWN_INGREDIENT"
    W_FUZZY_LEXICON = "W_FUZZY_LEXICON"
    W_PARTIAL_LEXICON = "W_PARTIAL_LEXICON"
    W_FUZZY_UNIT = "W_FUZZY_UNIT"
    W_UNIT_TYPO = "W_UNIT_TYPO"
    W_NO_QUANTITY = "W_NO_QUANTITY"
    W_NO_UNIT = "W_NO_UNIT"
    W_VAGUE_EXCLUDED = "W_VAGUE_EXCLUDED"
    W_LOW_CONFIDENCE_MATCH = "W_LOW_CONFIDENCE_MATCH"
    W_GRAMS_MISSING = "W_GRAMS_MISSING"
    W_GRAMS_CLASS_DEFAULT = "W_GRAMS_CLASS_DEFAULT"
    W_GRAMS_MIDPOINT = "W_GRAMS_MIDPOINT"
    W_ENERGY_ESTIMATED = "W_ENERGY_ESTIMATED"
    W_ENERGY_KJ_CONVERTED = "W_ENERGY_KJ_CONVERTED"
    W_SITE_NUTRITION_MISMATCH = "W_SITE_NUTRITION_MISMATCH"
    W_IMPLAUSIBLE_PER_SERVING = "W_IMPLAUSIBLE_PER_SERVING"
    W_LOWCONF_CALORIE_SHARE = "W_LOWCONF_CALORIE_SHARE"
    W_COOKING_ADJUSTMENT_UNAPPLIED = "W_COOKING_ADJUSTMENT_UNAPPLIED"
    W_OPTIONAL_EXCLUDED = "W_OPTIONAL_EXCLUDED"
    W_OPTIONAL_INCLUDED = "W_OPTIONAL_INCLUDED"
    W_NONFOOD_IGNORED = "W_NONFOOD_IGNORED"


# ----------------------------------------------------------------------------- request


class AnalyzeOptions(BaseModel):
    model_config = {"extra": "forbid"}

    cup_ml: float = Field(default=240, gt=0, description="Arabic/regional cup volume in ml")
    tablespoon_ml: float = Field(default=15, gt=0, description="Tablespoon volume (AU=20)")
    teaspoon_ml: float = Field(default=5, gt=0)
    include_vague: bool = Field(default=False, description="Include 'to taste' items in totals")
    include_optional: bool = Field(default=False, description="Include optional items in totals")
    allow_branded: bool = Field(default=False, description="Permit branded FDC candidates")
    render: bool = Field(default=False, description="Allow headless-browser fallback (needs playwright)")
    lang_hint: str | None = Field(default=None)
    match_min_score: float | None = Field(default=None, ge=0, le=100)
    overrides: dict[str, int] = Field(
        default_factory=dict,
        description='{"<ingredient index>" | "original text": fdcId}',
    )
    include_timestamp: bool = Field(default=False, description="Adds meta.generated_at (breaks byte-identity)")


class AnalyzeRequest(BaseModel):
    model_config = {"extra": "forbid"}

    url: str | None = None
    html: str | None = None
    text: str | None = None
    servings: float | None = Field(default=None, gt=0, le=10_000)
    options: AnalyzeOptions = AnalyzeOptions()

    @model_validator(mode="after")
    def _exactly_one(self) -> "AnalyzeRequest":
        provided = [k for k in ("url", "html", "text") if getattr(self, k)]
        if len(provided) == 0:
            raise ValueError(ErrorCode.E_NO_INPUT.value)
        if len(provided) > 1:
            raise ValueError(ErrorCode.E_MULTIPLE_INPUTS.value)
        return self


# ----------------------------------------------------------------------------- pipeline docs


class IngredientGroup(BaseModel):
    heading: str | None = None
    lines: list[str]


class RecipeDoc(BaseModel):
    """Extraction output: recipe metadata + ingredient lines, pre-parsing."""

    title: str | None = None
    source_url: str | None = None
    servings_min: float | None = None
    servings_max: float | None = None
    yield_text: str | None = None
    groups: list[IngredientGroup]
    site_nutrition_raw: str | None = None  # e.g. "250 kcal" from schema.org
    extraction_method: str
    extraction_confidence: float
    warnings: list[WarningCode] = Field(default_factory=list)


class ParsedQuantity(BaseModel):
    min: float | None = None
    max: float | None = None
    raw: str | None = None


class ParsedIngredient(BaseModel):
    index: int
    group: str | None = None
    original: str
    lang: Lang
    quantity: ParsedQuantity = ParsedQuantity()
    unit_raw: str | None = None
    unit_canonical: str | None = None  # e.g. "cup", "tablespoon", "gram", "clove"
    unit_dimension: Literal["volume", "mass", "count", "vague", None] = None
    unit_ml: float | None = None
    unit_grams: float | None = None  # for explicit mass units after conversion
    package: dict[str, Any] | None = None  # {"count":2,"mass_g":400,"desc":"tin"}
    prep: list[str] = Field(default_factory=list)
    state: State = "raw"
    optional: bool = False
    vague: bool = False
    excluded_reason: str | None = None  # "to taste", "for serving", ...
    alternatives: list[str] = Field(default_factory=list)
    name_canonical: str | None = None
    name_original_tokens: list[str] = Field(default_factory=list)
    lexicon_matched: bool = False
    nonfood: bool = False
    parse_warnings: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------------------- match


class MatchFeatureBreakdown(BaseModel):
    model_config = {"extra": "allow"}
    token_recall: float
    token_precision: float
    order_bonus: float
    data_type_prior: float
    state_agreement: float
    penalty: float
    brevity: float
    portion_bonus: float
    synonym_bonus: float


class UsdaAlternative(BaseModel):
    fdc_id: int
    description: str
    data_type: str
    score: float


class UsdaMatch(BaseModel):
    fdc_id: int
    description: str
    data_type: str
    score: float
    confidence: ConfidenceGrade
    margin: float
    reason: MatchFeatureBreakdown
    alternatives: list[UsdaAlternative] = Field(default_factory=list)
    source: Literal["request_override", "lexicon_pin", "scored", "none"]


# ----------------------------------------------------------------------------- grams / nutrition


class GramsResult(BaseModel):
    value: float | None = None
    min: float | None = None
    max: float | None = None
    basis: GramsBasis = "none"
    confidence: float = 0.0


class Nutrients(BaseModel):
    kcal: float | None = None
    protein_g: float | None = None
    carbs_g: float | None = None
    fat_g: float | None = None
    fiber_g: float | None = None
    sugar_g: float | None = None
    sat_fat_g: float | None = None
    sodium_mg: float | None = None


class IngredientResult(BaseModel):
    index: int
    group: str | None
    original: str
    lang: Lang
    parsed: ParsedIngredient
    canonical_name: str | None = None
    usda: UsdaMatch | None = None
    grams: GramsResult
    nutrients: Nutrients
    included_in_totals: bool
    warnings: list[WarningCode] = Field(default_factory=list)


class TotalsBlock(BaseModel):
    nutrients: Nutrients
    ingredient_count: int
    matched_count: int


class ConfidenceBlock(BaseModel):
    score: float
    grade: ConfidenceGrade


class MetaBlock(BaseModel):
    fdc_release: str
    index_hash: str
    lexicon_version: str
    scoring_version: str
    package_versions: dict[str, str]
    extraction_method: str
    extraction_confidence: float
    extraction_attempts: list[dict[str, Any]] = Field(default_factory=list)
    generated_at: str | None = None  # only when options.include_timestamp


class AnalyzeResponse(BaseModel):
    model_config = {"extra": "forbid"}

    recipe: dict[str, Any]  # title/source/servings block
    ingredients: list[IngredientResult]
    totals: TotalsBlock
    per_serving: TotalsBlock | None
    overall_confidence: ConfidenceBlock
    warnings: list[WarningCode]
    meta: MetaBlock


class ApiErrorBody(BaseModel):
    code: ErrorCode
    message: str
    details: dict[str, Any] | None = None


class ApiError(BaseModel):
    error: ApiErrorBody
    request_id: str
