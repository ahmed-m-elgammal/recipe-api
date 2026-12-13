"""Nutrition calculation + sanity checks (spec §7).

Core 8 nutrients (D9). per-ingredient = per100g x grams / 100; totals = sum of
included ingredients; per_serving = totals / servings (range -> midpoint + warning).
Missing Energy -> Atwater 4/4/9 with W_ENERGY_ESTIMATED (A/D8: adjustments all off).
"""
from __future__ import annotations

import re

from nutrimap.match.index_store import IndexStore
from nutrimap.models.schemas import (
    ConfidenceBlock,
    GramsResult,
    IngredientResult,
    Nutrients,
    ParsedIngredient,
    UsdaMatch,
    WarningCode,
)

SLOTS = ["kcal", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g", "sat_fat_g", "sodium_mg"]

_SITE_KCAL_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(kcal|kj|calories?)", re.IGNORECASE)


def nutrients_for(store: IndexStore, match: UsdaMatch | None, grams: GramsResult,
                  warnings: list[WarningCode]) -> Nutrients:
    if match is None or grams.value is None:
        return Nutrients()
    per100 = store.get_nutrients(match.fdc_id)
    if not per100:
        return Nutrients()
    scale = grams.value / 100.0
    out = Nutrients(**{
        s: round(per100[s] * scale, 2) if s in per100 else None for s in SLOTS
    })
    if out.kcal is None:
        # Atwater fallback 4/4/9 (alcohol 7 only if grams known — not derivable here)
        p, c, f = out.protein_g, out.carbs_g, out.fat_g
        if None not in (p, c, f):
            out.kcal = round(4.0 * (p or 0) + 4.0 * (c or 0) + 9.0 * (f or 0), 2)
            warnings.append(WarningCode.W_ENERGY_ESTIMATED)
    if out.kcal is not None and out.kcal == 0 and per100.get("kj"):
        out.kcal = round(per100["kj"] / 4.184, 2)
        warnings.append(WarningCode.W_ENERGY_KJ_CONVERTED)
    return out


def totals_of(ingredients: list[IngredientResult]) -> Nutrients:
    t = Nutrients()
    for ing in ingredients:
        if not ing.included_in_totals:
            continue
        for s in SLOTS:
            v = getattr(ing.nutrients, s)
            if v is not None:
                cur = getattr(t, s) or 0.0
                setattr(t, s, round(cur + v, 2))
    return t


def per_serving_of(totals: Nutrients, servings: float) -> Nutrients:
    out = Nutrients()
    for s in SLOTS:
        v = getattr(totals, s)
        if v is not None:
            setattr(out, s, round(v / servings, 2))
    return out


def parse_site_kcal(raw: str | None) -> tuple[float | None, bool]:
    """Return (kcal, is_kj) from schema.org nutrition text like '250 kcal'."""
    if not raw:
        return None, False
    m = _SITE_KCAL_RE.search(raw)
    if not m:
        return None, False
    v = float(m.group(1))
    is_kj = m.group(2).lower() == "kj"
    return (v / 4.184 if is_kj else v), is_kj


def sanity_checks(
    ingredients: list[IngredientResult],
    totals: Nutrients,
    per_serving: Nutrients | None,
    site_kcal: float | None,
    site_servings: float | None,
) -> list[WarningCode]:
    out: list[WarningCode] = []

    # Atwater consistency (rough): kcal within 25% of 4/4/9 estimate
    p, c, f, k = totals.protein_g, totals.carbs_g, totals.fat_g, totals.kcal
    if None not in (p, c, f, k) and k > 0:
        est = 4.0 * p + 4.0 * c + 9.0 * f
        if est > 0 and abs(k - est) / est > 0.25:
            # sugar/fiber rounding makes small recipes noisy; only flag meaningful totals
            if k > 100:
                out.append(WarningCode.W_ENERGY_ESTIMATED)

    # site nutrition comparison (>15% delta flagged, never adopted)
    if site_kcal and per_serving and per_serving.kcal:
        ours = per_serving.kcal
        if site_servings and site_servings > 0:
            ours = totals.kcal / site_servings if totals.kcal else ours
        if ours and abs(ours - site_kcal) / site_kcal > 0.15:
            out.append(WarningCode.W_SITE_NUTRITION_MISMATCH)

    # implausible per-serving values
    if per_serving:
        if per_serving.kcal is not None and per_serving.kcal > 2500:
            out.append(WarningCode.W_IMPLAUSIBLE_PER_SERVING)
        if per_serving.sodium_mg is not None and per_serving.sodium_mg > 5000:
            out.append(WarningCode.W_IMPLAUSIBLE_PER_SERVING)

    # low-confidence calorie share
    total_kcal = totals.kcal or 0.0
    low_kcal = 0.0
    for ing in ingredients:
        if ing.included_in_totals and ing.nutrients.kcal is not None:
            if ing.usda is None or ing.usda.confidence == "low" or ing.grams.confidence < 0.5:
                low_kcal += ing.nutrients.kcal
    if total_kcal > 0 and low_kcal / total_kcal > 0.30:
        out.append(WarningCode.W_LOWCONF_CALORIE_SHARE)

    # cooking adjustments are OFF by default (D8) — flag recipes where they'd matter
    for ing in ingredients:
        canon = (ing.canonical_name or "") + " " + (ing.parsed.unit_canonical or "")
        if "deep" in ing.original.lower() or "للقلي" in ing.original:
            out.append(WarningCode.W_COOKING_ADJUSTMENT_UNAPPLIED)
            break
    return out


def overall_confidence(ingredients: list[IngredientResult]) -> ConfidenceBlock:
    """kcal-share-weighted product of match and grams confidence (spec)."""
    weight_sum = 0.0
    acc = 0.0
    for ing in ingredients:
        if not ing.included_in_totals or ing.nutrients.kcal is None:
            continue
        w = ing.nutrients.kcal
        m_conf = {"high": 0.95, "medium": 0.7, "low": 0.4}.get(
            ing.usda.confidence if ing.usda else "low", 0.4
        )
        if ing.usda and ing.usda.source in ("request_override", "lexicon_pin"):
            m_conf = 1.0
        g_conf = ing.grams.confidence if ing.grams.value is not None else 0.0
        acc += w * (m_conf * g_conf)
        weight_sum += w
    score = acc / weight_sum if weight_sum > 0 else 0.0
    grade = "high" if score >= 0.8 else ("medium" if score >= 0.55 else "low")
    return ConfidenceBlock(score=round(score, 3), grade=grade)  # type: ignore[arg-type]
