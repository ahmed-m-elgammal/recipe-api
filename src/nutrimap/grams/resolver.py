"""Grams resolution (spec §6): explicit weight -> package weight -> FDC portion
volume x density -> FDC portion count units -> lexicon density -> lexicon per-item
default -> null + W_GRAMS_MISSING. Every result carries `basis` (A14/A15)."""
from __future__ import annotations

import re

from nutrimap.lexicons.loader import Lexicons
from nutrimap.match.index_store import IndexStore
from nutrimap.match.scorer import Matcher
from nutrimap.models.schemas import (
    AnalyzeOptions,
    GramsBasis,
    GramsResult,
    ParsedIngredient,
    UsdaMatch,
    WarningCode,
)

_MASS_TOKENS = {"gram", "kilogram", "ounce", "pound"}
_VOLUME_TOKENS = {"cup", "tablespoon", "teaspoon", "milliliter", "liter", "fluid ounce", "pint", "quart"}
_COUNT_TOKENS = {"clove", "stick", "slice", "can", "package", "bunch", "head", "sprig", "leaf",
                 "square", "sheet", "strip", "bar", "bulb", "ear", "dozen", "count"}

_PORTION_VOLUME_HINTS = [
    # (hint_string, recipe-unit canonical)
    ("cup", "cup"), ("tbsp", "tablespoon"), ("tablespoon", "tablespoon"),
    ("tsp", "teaspoon"), ("teaspoon", "teaspoon"), ("liter", "liter"), ("litre", "liter"),
    ("fl oz", "fluid ounce"), ("fluid ounce", "fluid ounce"), ("pint", "pint"), ("quart", "quart"),
]
_PORTION_COUNT_HINTS = {
    "size_large": ["large", "big"],
    "size_medium": ["medium", "medium"],
    "size_small": ["small"],
    "clove": ["clove"],
    "slice": ["slice"],
    "stick": ["stick"],
}


class GramsResolver:
    def __init__(self, store: IndexStore, lexicons: Lexicons, matcher: Matcher) -> None:
        self.store = store
        self.lx = lexicons
        self.matcher = matcher

    def resolve(
        self,
        pi: ParsedIngredient,
        match: UsdaMatch | None,
        options: AnalyzeOptions,
    ) -> tuple[GramsResult, list[WarningCode]]:
        warnings: list[WarningCode] = []

        # excluded / nonfood lines never get grams
        if pi.nonfood:
            return GramsResult(basis="none"), []

        if pi.vague and pi.excluded_reason:
            # "to taste" stays out of totals unless options.include_vague
            if not options.include_vague:
                return GramsResult(basis="excluded_vague"), [WarningCode.W_VAGUE_EXCLUDED]

        qmid = _midpoint(pi.quantity.min, pi.quantity.max)
        qmax = pi.quantity.max or pi.quantity.min
        if pi.quantity.min is not None and pi.quantity.max is not None and pi.quantity.min != pi.quantity.max:
            warnings.append(WarningCode.W_GRAMS_MIDPOINT)

        # 1) explicit weight in the line
        if pi.unit_grams is not None and qmid is not None:
            g = qmid * pi.unit_grams
            return _res(g, "explicit_weight", 1.0, qmax, warnings), warnings

        # package weight (e.g. "1 (14 oz) can", "2 x 400g tins")
        if pi.package and pi.package.get("mass_g"):
            count = pi.package.get("count") or qmid or 1.0
            g = float(pi.package["mass_g"]) * float(count)
            return _res(g, "package_weight", 1.0, None, warnings), warnings

        if qmid is None:
            return GramsResult(basis="none"), [WarningCode.W_NO_QUANTITY, WarningCode.W_GRAMS_MISSING]

        # 2-3) FDC portions (volume via density, or count units)
        if match is not None:
            portions = self.store.get_portions(match.fdc_id)
            fdc_g, basis, conf, extra = self._from_portions(pi, portions, qmid, options)
            if fdc_g is not None:
                return _res(fdc_g, basis, conf, qmax, warnings, extra), warnings

        # 4) lexicon density table (volume units only)
        if pi.unit_canonical in _VOLUME_TOKENS and pi.name_canonical:
            d = self.lx.density.get(pi.name_canonical)  # canonical key folded
            entry = d or self.lx.density.get(pi.name_canonical)
            if entry is None:
                # try folded lookup
                from nutrimap.lang.normalize import fold_key
                entry = self.lx.density.get(fold_key(pi.name_canonical))
            if entry is not None:
                per_cup = entry.get("per_cup_g")
                per_tbsp = entry.get("per_tbsp_g")
                ml = self._unit_ml(pi, options)
                if ml is not None:
                    grams_per_ml = None
                    if per_cup and "cup" in pi.unit_canonical:
                        grams_per_ml = per_cup / 240.0
                    elif per_tbsp and "tablespoon" in pi.unit_canonical:
                        grams_per_ml = per_tbsp / 15.0
                    elif per_cup:
                        grams_per_ml = per_cup / 240.0
                    elif per_tbsp:
                        grams_per_ml = per_tbsp / 15.0
                    if grams_per_ml is not None:
                        g = qmid * ml * grams_per_ml
                        warnings.append(WarningCode.W_GRAMS_CLASS_DEFAULT)
                        return _res(g, "lexicon_density", 0.6, qmax, warnings), warnings

        # 5) lexicon per-item default (eggs: 50g, lemon juice: 45g per lemon)
        if pi.name_canonical:
            from nutrimap.lang.normalize import fold_key
            fdef = self.lx.food_by_canonical.get(pi.name_canonical)
            if fdef is not None and fdef.count_default_g is not None and (
                pi.unit_canonical in _COUNT_TOKENS or pi.unit_canonical in ("count", None)
            ):
                g = qmid * fdef.count_default_g
                warnings.append(WarningCode.W_GRAMS_CLASS_DEFAULT)
                return _res(g, "lexicon_default", 0.5, qmax, warnings), warnings
            d = self.lx.density.get(fold_key(pi.name_canonical))
            if d is not None and d.get("per_item_g") and (
                pi.unit_canonical in _COUNT_TOKENS or pi.unit_canonical in ("count", None)
            ):
                g = qmid * d["per_item_g"]
                warnings.append(WarningCode.W_GRAMS_CLASS_DEFAULT)
                return _res(g, "lexicon_default", 0.5, qmax, warnings), warnings

        return GramsResult(basis="none"), [WarningCode.W_GRAMS_MISSING]

    # ------------------------------------------------------------------ internals

    def _unit_ml(self, pi: ParsedIngredient, options: AnalyzeOptions) -> float | None:
        if pi.unit_ml is None:
            return None
        canon = pi.unit_canonical
        if canon == "cup":
            return options.cup_ml
        if canon == "tablespoon":
            return options.tablespoon_ml
        if canon == "teaspoon":
            return options.teaspoon_ml
        return pi.unit_ml

    def _from_portions(
        self, pi: ParsedIngredient, portions: list[tuple[str, float, str]], qmid: float, options: AnalyzeOptions
    ) -> tuple[float | None, GramsBasis, float, str | None]:
        """Volume -> density; count units -> portion gram weight. Deterministic picks."""
        ml = self._unit_ml(pi, options)
        if ml is not None:
            want = _portion_unit_match(pi.unit_canonical or "", portions, volume=True)
            if want is not None:
                unit_name, gram_weight, label = want
                portion_ml = _portion_ml((unit_name + " " + label).lower(), options) or ml
                if portion_ml and gram_weight > 0:
                    g = qmid * ml * (gram_weight / portion_ml)
                    return g, "fdc_portion_volume", 0.9, f"{unit_name} {label}".strip()
        if pi.unit_canonical in _COUNT_TOKENS or pi.unit_canonical == "count":
            want = _portion_unit_match(pi.unit_canonical or "", portions, volume=False)
            if want is not None:
                unit_name, gram_weight, label = want
                if pi.prep:
                    for p in pi.prep:
                        hints = _PORTION_COUNT_HINTS.get(p)
                        if hints:
                            refined = _portion_label_match(hints, portions)
                            if refined is not None:
                                return qmid * refined[1], "fdc_portion_count", 0.85, f"{refined[0]} {refined[2]}".strip()
                return qmid * gram_weight, "fdc_portion_count", 0.85, f"{unit_name} {label}".strip()
        # bare item with implied/derived count (lemon juice from 1 lemon, "an egg")
        if pi.unit_canonical is None or pi.unit_canonical == "count":
            medium = _portion_label_match(["medium", "regular", "whole", "large"], portions)
            if medium is not None:
                return qmid * medium[1], "fdc_portion_count", 0.8, f"{medium[0]} {medium[2]}".strip()
        return None, "none", 0.0, None


def _portion_unit_match(unit_canonical: str, portions: list[tuple[str, float, str]], volume: bool) -> tuple[str, float, str] | None:
    """Match a portion row to the recipe unit. Deterministic: first match by hint order."""
    if volume:
        hints = [h for h, need in _PORTION_VOLUME_HINTS if need == unit_canonical] or \
                [h for _, h in _PORTION_VOLUME_HINTS]
    else:
        hints = _PORTION_COUNT_HINTS.get("clove", []) if unit_canonical == "clove" else \
                [unit_canonical, unit_canonical + "s"]
    for h in hints:
        for unit_name, gram_weight, label in portions:
            if h in unit_name.lower() or h in label.lower():
                return (unit_name, gram_weight, label)
    return None


_NON_WHOLE_LABELS = ("slice", "chopped", "piece", "wedge", "cup", "serving", "nlea",
                     "cherry", "plum", "italian", "package", "container", "tbsp",
                     "tablespoon", "teaspoon", "tsp", "sprig", "leaf", "stick")


def _portion_label_match(labels: list[str], portions: list[tuple[str, float, str]]) -> tuple[str, float, str] | None:
    """Whole-item portion lookup; labels checked in priority order; processing-style
    rows (slice/cup/serving) are excluded so 'slice, medium' never wins for 'medium'."""
    for label in labels:
        for unit_name, gram_weight, plabel in portions:
            blob = (unit_name + " " + plabel).lower()
            if any(x in blob for x in _NON_WHOLE_LABELS):
                continue
            if label in blob:
                return (unit_name, gram_weight, plabel)
    return None


def _portion_ml(text: str, options: AnalyzeOptions) -> float | None:
    """Standard measure ml for an FDC portion label. FDC household weights are defined
    against STANDARD US measures (240 ml cup, 15 ml tbsp, 5 ml tsp) — the per-request
    cup_ml/tablespoon_ml options only scale the RECIPE side (ml), not the portion side."""
    u = text.lower()
    if "tablespoon" in u or " tbsp" in u:
        return 15.0
    if "teaspoon" in u or " tsp" in u:
        return 5.0
    if "cup" in u:
        return 240.0
    if "liter" in u or "litre" in u:
        return 1000.0
    if "fl oz" in u or "fluid ounce" in u:
        return 29.5735
    if "pint" in u:
        return 473.176
    if "quart" in u:
        return 946.353
    return None


def _midpoint(lo: float | None, hi: float | None) -> float | None:
    if lo is None:
        return None
    if hi is None or hi == lo:
        return lo
    return (lo + hi) / 2.0


def _res(value: float, basis: GramsBasis, conf: float, _qmax: float | None,
         warnings: list, _extra: str | None = None) -> GramsResult:
    return GramsResult(value=round(value, 2), basis=basis, confidence=conf)
