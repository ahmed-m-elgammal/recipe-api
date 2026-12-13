"""Unit resolution: exact variant match -> Arabic dual/plural morphology ->
fuzzy typo detection (>=92, flagged). Case-sensitive T/t bypass folding.

Dual morphology is lookup-guarded (A11): كوبان/كوبين/ملعقتين/حبتين map back to
singular fold keys only; the resolver never invents units from morphology alone.
"""
from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from nutrimap.lang.normalize import fold_key
from nutrimap.lexicons.loader import Lexicons, UnitDef

CASE_SENSITIVE_UNITS: dict[str, str] = {"T": "tablespoon", "t": "teaspoon"}

# fold-keyed dual/plural -> singular (folded) surfaces
_AR_DUAL_MAP: dict[str, str] = {
    fold_key(w): fold_key(s)
    for w, s in {
        "كوبان": "كوب", "كوبين": "كوب", "أكواب": "كوب", "اكواب": "كوب",
        "ملعقتين": "ملعقة", "ملعقتان": "ملعقة", "ملاعق": "ملعقة",
        "ملاعق كبيرة": "ملعقة كبيرة", "ملاعق صغيرة": "ملعقة صغيرة",
        "ملعقة كبيرتين": "ملعقة كبيرة", "ملعقة صغيرتين": "ملعقة صغيرة",
        "فصين": "فص", "فصوص": "فص", "فصوصات": "فص",
        "حبتين": "حبة", "حبتان": "حبة", "حبات": "حبة",
        "شرائح": "شريحة", "حزم": "حزمة", "حزمتين": "حزمة",
        "رؤوس": "رأس", "رؤوسين": "رأس", "علب": "علبة", "علبتين": "علبة",
        "قطع": "قطعة", "قطعتين": "قطعة", "غصون": "غصن", "أوراق": "ورقة",
        "كبيرتين": "كبيرة", "كبيرتان": "كبيرة", "صغيرتين": "صغيرة",
        "متوسطتين": "متوسطة", "رطلات": "رطل", "أوقيات": "أوقية",
        "لترات": "لتر", "جرامات": "جرام", "غرامات": "غرام", "كيلوغرامات": "كيلوغرام",
    }.items()
}

# plural surfaces that must NOT imply quantity 1 (Arabic plurals w/o suffix rule)
_AR_PLURAL_SURFACES = {
    fold_key(w)
    for w in [
        "فصوص", "فصوصات", "حبات", "شرائح", "حزم", "رؤوس", "ملاعق", "أكواب",
        "علب", "قطع", "غصون", "أوراق", "كوبين", "كوبان", "ملعقتين", "حبتين",
        "ملاعق كبيرة", "ملاعق صغيرة", "فصين", "حبتان", "علبتين", "حزمتين",
    ]
}


@dataclass
class UnitResolution:
    unit: UnitDef
    raw: str
    fuzzy: bool = False
    dual_multiplier: int = 1  # كوبان => 2 when no explicit quantity
    plural: bool = False      # plural count surface -> never imply qty 1
    score: float = 1.0


class UnitResolver:
    def __init__(self, lexicons: Lexicons) -> None:
        self.lx = lexicons

    def resolve(self, text: str) -> UnitResolution | None:
        raw = text.strip()
        if not raw:
            return None

        if raw in CASE_SENSITIVE_UNITS:
            canon = CASE_SENSITIVE_UNITS[raw]
            if canon in self.lx.unit_by_canonical:
                return UnitResolution(self.lx.unit_by_canonical[canon], raw)

        k = fold_key(raw)
        unit = self.lx.units.get(k)
        if unit is not None:
            return UnitResolution(unit, raw, plural=k in _AR_PLURAL_SURFACES or k.endswith(("ات", "ون")))

        # token-wise dual normalization (handles multi-word units: ملعقتين كبيرتين)
        tokens = k.split(" ")
        normed = [_AR_DUAL_MAP.get(t, t) for t in tokens]
        cand = " ".join(normed)
        if cand != k:
            unit = self.lx.units.get(cand)
            if unit is not None:
                dual = 2 if any(t.endswith(("ين", "ان")) for t in tokens) else 1
                plural = dual > 1 or k in _AR_PLURAL_SURFACES
                return UnitResolution(unit, raw, dual_multiplier=dual, plural=plural)

        # whole-key dual map
        if k in _AR_DUAL_MAP:
            unit = self.lx.units.get(_AR_DUAL_MAP[k])
            if unit is not None:
                return UnitResolution(unit, raw, dual_multiplier=1, plural=True)

        # suffix strip fallback (lookup-guarded)
        for suf in ("ين", "ان", "ات"):
            if k.endswith(suf) and len(k) > len(suf) + 1:
                base = self.lx.units.get(k[: -len(suf)])
                if base is not None:
                    mult = 2 if suf in ("ين", "ان") else 1
                    return UnitResolution(base, raw, dual_multiplier=mult, plural=True)

        # fuzzy typo detection (strict 92 threshold, flagged)
        best: tuple[float, UnitDef] | None = None
        for key, unit_def in self.lx.units.items():
            if abs(len(key) - len(k)) > max(3, len(k) // 2):
                continue
            s = fuzz.ratio(k, key)
            if best is None or s > best[0]:
                best = (s, unit_def)
        if best and best[0] >= 92.0:
            return UnitResolution(best[1], raw, fuzzy=True, score=best[0] / 100.0)
        return None

    def resolve_fuzzy_loose(self, token: str, threshold: float = 85.0) -> UnitResolution | None:
        """Loose fuzzy match for contextual typo rescue (caller guards with food check)."""
        k = fold_key(token.strip())
        if not k:
            return None
        best: tuple[float, UnitDef] | None = None
        for key, unit_def in self.lx.units.items():
            if abs(len(key) - len(k)) > max(3, len(k) // 2):
                continue
            s = fuzz.ratio(k, key)
            if best is None or s > best[0]:
                best = (s, unit_def)
        if best and best[0] >= threshold:
            return UnitResolution(best[1], token, fuzzy=True, score=best[0] / 100.0)
        return None

    def resolve_best_span(self, tokens: list[str], start: int, max_span: int = 4) -> tuple[int, UnitResolution | None]:
        """Longest non-fuzzy match at position; single-token fuzzy fallback."""
        for span in range(min(max_span, len(tokens) - start), 0, -1):
            cand = " ".join(tokens[start : start + span])
            res = self.resolve(cand)
            if res is not None and not res.fuzzy:
                return span, res
        if start < len(tokens):
            res = self.resolve(tokens[start])
            if res is not None and res.fuzzy:
                return 1, res
        return 0, None
