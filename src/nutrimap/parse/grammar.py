"""Rule-based ingredient line parser (M2).

Ordered passes per line (spec §4): vague markers -> optional flag -> or-split ->
compound-aware and-split -> parentheticals -> package patterns -> leading quantity ->
unit (longest match + fuzzy typo) -> special patterns (juice/zest of) -> prep/state
scan -> name canonicalization (exact -> morphology -> fuzzy>=88 flagged) ->
nonfood/unknown handling. Every unknown goes to unknown_terms; never guessed.

Outputs ParsedIngredient models. The ORIGINAL text is always preserved.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from nutrimap.lang.detect import detect_language
from nutrimap.lang.normalize import fold_key, normalize_display, tokenize_folded
from nutrimap.lexicons.loader import Lexicons
from nutrimap.models.schemas import (
    AnalyzeOptions,
    IngredientGroup,
    ParsedIngredient,
    ParsedQuantity,
    RecipeDoc,
)
from nutrimap.parse.quantity import (
    Quantity,
    extract_leading_quantity,
    parse_number_token,
)
from nutrimap.parse.units import UnitResolver

# --------------------------------------------------------------------------- patterns

VAGUE_PATTERNS = [
    r"to taste", r"as needed", r"as required", r"for serving", r"for garnish",
    r"for dusting", r"for greasing", r"for frying", r"for deep frying", r"for brushing",
    r"optional garnish", r"desired amount",
    r"حسب الرغبة", r"حسب الذوق", r"على حسب الرغبة", r"للتقديم", r"للتزيين", r"للزينة",
    r"للقلي", r"للتدهين", r"للرش", r"للعجن", r"كما نريد", r"عند الحاجة", r"قد تحتاج",
    r"بقدر الحاجة", r"بقدر الملح",
]
VAGUE_RE = re.compile("|".join(VAGUE_PATTERNS), re.IGNORECASE)

OPTIONAL_RE = re.compile(r"\(?\s*(optional|اختياري|اختياريه)\s*\)?", re.IGNORECASE)

OR_SPLIT_RE = re.compile(r"\s+(?:or|أو|او)\s+", re.IGNORECASE)

AND_SPLIT_RE = re.compile(r"\s+and\s+|،\s*|\s+و\s+|\s+و(?=\S)", re.IGNORECASE)

# package patterns
PKG_MULT_RE = re.compile(r"^(\d+)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(g|gram|grams|kg|ml|l|oz|ounce)\b(.*)$", re.IGNORECASE)
PKG_PAREN_MASS_RE = re.compile(r"^(\d+)?\s*\(\s*(\d+(?:\.\d+)?)\s*(oz|g|gram|grams|ml)\s*\)\s*(can|tin|cans|tins|package|pack|bottle|jar|box|علبة|عبوة)?\s*(.*)$", re.IGNORECASE)
PKG_CAN_FIRST_RE = re.compile(r"^(\d+)\s*(can|tin|package|pack|bottle|jar|علبة|عبوة)\s*\(\s*(\d+(?:\.\d+)?)\s*(oz|g|ml)\s*\)\s*(.*)$", re.IGNORECASE)

MASS_UNIT_G = {"g": 1.0, "gram": 1.0, "grams": 1.0, "kg": 1000.0, "oz": 28.3495, "ounce": 28.3495}

JUICE_ZEST_EN_RE = re.compile(r"^(juice|zest)\s+of\s+(\d+)?\s*([A-Za-z ]+)$", re.IGNORECASE)
JUICE_ZEST_AR_RE = re.compile(
    r"^(عصير|بشر|قشر)\s+(?:(نص|نصف|ربع|ثلث|\d+(?:\s*\d+/\d+)?)\s+)?(.+)$"
)
JUICE_ZEST_MAP_EN = {  # canonical fruit -> derived canonical
    "lemon": ("lemon juice", "lemon zest"),
    "lime": ("lime juice", "lime zest"),
    "orange": ("orange juice", "orange zest"),
}
# grams of juice/zest per whole fruit (documented defaults, flagged)
JUICE_ZEST_GRAMS = {("lemon", "juice"): 45.0, ("lemon", "zest"): 6.0, ("lime", "juice"): 44.0, ("orange", "juice"): 80.0}

GROUP_HEADING_RE = re.compile(
    r"^(for the ([\w\s]+)|المقادير|للتزيين|للعجينة|للحشوة|للصلصة|للطبقة (?:العليا|السفلية)|للخليط)\s*:?\s*$",
    re.IGNORECASE,
)


@dataclass
class SegmentParse:
    parsed: ParsedIngredient
    warnings: list[str] = field(default_factory=list)


class IngredientParser:
    def __init__(self, lexicons: Lexicons, options: AnalyzeOptions | None = None) -> None:
        self.lx = lexicons
        self.units = UnitResolver(lexicons)
        self.options = options or AnalyzeOptions()

    # ------------------------------------------------------------------ public API

    def parse_recipe(self, doc: RecipeDoc) -> list[ParsedIngredient]:
        out: list[ParsedIngredient] = []
        index = 0
        for group in doc.groups:
            heading = group.heading
            for line in group.lines:
                display = normalize_display(line)
                if not display:
                    continue
                if GROUP_HEADING_RE.match(display) and self._looks_like_heading(display):
                    heading = GROUP_HEADING_RE.sub(r"\1", display).strip(" :") or heading
                    continue
                for sub in self._and_split(display):
                    seg = self._parse_line(sub, index, heading)
                    if seg is None:
                        continue  # heading-only or empty
                    out.append(seg)
                    index += 1
        return out

    def _looks_like_heading(self, text: str) -> bool:
        # a heading has no leading quantity
        q, _ = extract_leading_quantity(text, self._number_words())
        return q.min is None

    def _number_words(self) -> dict[str, float]:
        if not hasattr(self, "_numwords_cache"):
            cache: dict[str, float] = {}
            for k, w in self.lx.words.items():
                if w.kind == "number" and w.value is not None:
                    cache[k] = w.value
            self._numwords_cache = cache
        return self._numwords_cache

    # ------------------------------------------------------------------ splitting

    def _and_split(self, text: str) -> list[str]:
        """Split on and/و only when BOTH sides independently resolve as known foods
        (exact lexicon hits) or both carry leading quantities. Compounds protected."""
        parts = AND_SPLIT_RE.split(text)
        if len(parts) < 2:
            return [text]
        folded_full = fold_key(text)
        if any(fold_key(c) == folded_full for c in self.lx.compounds):
            return [text]
        # full phrase may itself be a lexicon entry ("fish and chips" style) -> no split
        if self.lx.lookup_food(text) is not None:
            return [text]

        def side_ok(side: str) -> bool:
            side = VAGUE_RE.sub(" ", side).strip(" ,؛;.")
            if not side:
                return False
            q, rest = extract_leading_quantity(side, self._number_words())
            if q.min is not None:
                return True
            return self.lx.lookup_food(rest if rest else side) is not None

        if all(side_ok(p) for p in parts):
            return [p.strip(" ,؛;.") for p in parts]
        # attached-و split for Arabic: "بصل وثوم" already handled above; "بصل وثومه"? guard
        return [text]

    # ------------------------------------------------------------------ core line parse

    def _parse_line(self, text: str, index: int, group: str | None) -> ParsedIngredient | None:
        display = normalize_display(text)
        if not display:
            return None

        pi = ParsedIngredient(index=index, group=group, original=text, lang="other")

        # language (lexicon hit boosts detection)
        hint = None
        probe = self.lx.lookup_food(display)
        if probe is not None:
            hint = probe.lang if probe.lang in ("ar", "en") else None
        pi.lang = detect_language(display, lexicon_hint=hint, lang_hint=self.options.lang_hint)

        warnings = pi.parse_warnings  # shared list: appends below flow into the model

        # vague markers
        vague_m = VAGUE_RE.search(display)
        if vague_m:
            pi.vague = True
            pi.excluded_reason = vague_m.group(0).lower()
            display = VAGUE_RE.sub(" ", display)
            display = normalize_display(display)

        # optional flag
        if OPTIONAL_RE.search(display):
            pi.optional = True
            display = normalize_display(OPTIONAL_RE.sub(" ", display))

        # or-split -> alternatives (guard: "2 or 3 cups" is a range, not alternatives)
        or_parts = OR_SPLIT_RE.split(display)
        if len(or_parts) > 1:
            first = or_parts[0].strip()
            if re.match(r"^\d+(\.\d+)?$", first) and re.match(r"^\d+", or_parts[1].strip()):
                display = "-".join(p.strip() for p in or_parts)
            else:
                display = first
                pi.alternatives = [p.strip() for p in or_parts[1:] if p.strip()]

        working = display

        # parenthetical extraction
        inner_parts, rest = _extract_parens(working)
        package_mass_g: float | None = None
        package_ml: float | None = None
        package_desc: str | None = None
        paren_secondary: tuple[float, str] | None = None  # (qty, unit_text)
        for inner, kind in inner_parts:
            if kind == "optional":
                pi.optional = True
            elif kind == "text":
                note = normalize_display(inner)
                if note and fold_key(note) not in self.lx.units and self.lx.lookup_food(note) is None:
                    pi.prep.append(note)  # keep as note in prep list
            else:  # qty-like content
                inner_q, inner_rest = extract_leading_quantity(inner, self._number_words())
                if inner_q.min is not None:
                    res = self.units.resolve(inner_rest.split(" ")[0] if inner_rest else "")
                    if res is not None and res.unit.dimension == "mass":
                        package_mass_g = inner_q.min * (res.unit.grams or 1.0)
                    elif res is not None:
                        paren_secondary = (inner_q.min, inner_rest)

        # package patterns on the head of the remaining text
        working = rest
        pkg = _match_package(working, self._number_words())
        if pkg is not None:
            count, mass_g, ml, desc, remaining = pkg
            pi.package = {"count": count, "mass_g": mass_g, "ml": ml, "desc": desc}
            if mass_g is not None:
                package_mass_g = count * mass_g
            elif ml is not None:
                package_ml = count * ml
            package_desc = desc
            working = remaining

        # leading quantity
        qty, after = extract_leading_quantity(working, self._number_words())
        # paren-provided package weight ("1 (28 oz) can ..."): attach as package
        if package_mass_g is not None and pi.package is None:
            pi.package = {
                "count": qty.min if qty.min is not None else 1.0,
                "mass_g": package_mass_g,
                "desc": package_desc or "package",
            }
            qty = Quantity(None, None, None)  # grams come from the package
        if qty.min is None and pi.package is None:
            # maybe inverted order "butter 2 sticks"? rare; try trailing number+unit
            trailing = _match_trailing_quantity(working, self._number_words(), self.units)
            if trailing is not None:
                qty, working, trailing_unit_res = trailing
                after = ""  # number AND unit already consumed by the trailing match
        pi.quantity = ParsedQuantity(min=qty.min, max=qty.max, raw=qty.raw)

        # unit resolution on the remainder tokens (or from a trailing match)
        tokens = after.split(" ") if after else []
        span, res = 0, None
        if not tokens and trailing_unit_res is not None:
            res = trailing_unit_res
        if tokens:
            span, res = self.units.resolve_best_span(tokens, 0, max_span=4)
        if res is not None and (span > 0 or not tokens):
            pi.unit_raw = " ".join(tokens[:span]) if tokens else (res.raw or res.unit.name)
            pi.unit_canonical = res.unit.name
            pi.unit_dimension = res.unit.dimension
            if res.unit.dimension == "volume":
                pi.unit_ml = res.unit.ml
            if res.unit.dimension == "mass":
                pi.unit_grams = res.unit.grams
            if res.fuzzy:
                pi.parse_warnings.append("W_UNIT_TYPO")
            if res.dual_multiplier > 1 and qty.min is None:
                pi.quantity = ParsedQuantity(
                    min=float(res.dual_multiplier), max=float(res.dual_multiplier),
                    raw=f"{res.dual_multiplier} (dual)",
                )
            elif qty.min is None and not res.plural and not res.unit.vague and pi.package is None:
                # singular unit with no explicit quantity -> implied 1 (deterministic)
                pi.quantity = ParsedQuantity(min=1.0, max=1.0, raw="1 (implied)")
            if res.unit.vague:
                pi.vague = True
                pi.excluded_reason = pi.excluded_reason or f"vague unit: {res.unit.name}"
            tokens = tokens[span:]
        elif after and pi.package is None:
            # contextual typo rescue: fuzzy unit (>=85) accepted ONLY when the rest
            # canonicalizes to a known food (strict, flagged)
            rescued = False
            if tokens:
                res1 = self.units.resolve_fuzzy_loose(tokens[0], threshold=85.0)
                if res1 is not None:
                    rest_name = " ".join(tokens[1:]).strip()
                    if rest_name and self.lx.lookup_food(rest_name) is not None:
                        pi.unit_raw = tokens[0]
                        pi.unit_canonical = res1.unit.name
                        pi.unit_dimension = res1.unit.dimension
                        if res1.unit.dimension == "volume":
                            pi.unit_ml = res1.unit.ml
                        if res1.unit.dimension == "mass":
                            pi.unit_grams = res1.unit.grams
                        pi.parse_warnings.append("W_UNIT_TYPO")
                        tokens = tokens[1:]
                        rescued = True
            if not rescued:
                pi.parse_warnings.append("W_NO_UNIT")

        # juice/zest special
        name_text = " ".join(t for t in tokens if t).strip(" ,؛;.-")
        name_text = self._strip_arabic_prefixes(name_text)
        juice = self._try_juice_zest(display if not name_text else name_text, pi)
        if juice is not None:
            canonical, derived_from, kind = juice
            pi.name_canonical = canonical
            pi.lexicon_matched = True
            pi.unit_canonical = pi.unit_canonical or "count"
            pi.unit_dimension = pi.unit_dimension or "count"
            if pi.quantity.min is None:
                pi.quantity = ParsedQuantity(min=1.0, max=1.0, raw="1 (implied)")
            self._set_state(pi)
            return pi

        # prep/state scan + name tokens
        prep_words: list[str] = []
        name_tokens: list[str] = []
        for tok in name_text.split(" "):
            if not tok:
                continue
            wdef = self.lx.lookup_word(tok)
            if wdef is not None and wdef.kind == "prep":
                prep_words.append(wdef.prep or tok)
                if wdef.state_hint:
                    pi.state = wdef.state_hint  # type: ignore[assignment]
                continue
            if wdef is not None and wdef.kind == "stopword":
                continue  # articles/prepositions are never part of the food name
            if wdef is not None and wdef.kind == "nonfood":
                pi.nonfood = True
                name_tokens.append(tok)
                continue
            name_tokens.append(tok)

        pi.prep = prep_words
        pi.name_original_tokens = [t.strip(" ,؛;.-") for t in name_tokens if t.strip(" ,؛;.-")]
        name_candidate = " ".join(pi.name_original_tokens).strip()

        # nonfood?
        if name_candidate and fold_key(name_candidate) in self.lx.nonfood_keys:
            pi.nonfood = True

        if pi.nonfood:
            pi.parse_warnings.append("W_NONFOOD_IGNORED")
            self._set_state(pi)
            return pi

        # canonicalization: exact compounds first (full text, e.g. "لحم مفروم"),
        # then exact prep-stripped, then fuzzy on the stripped name
        canon, matched, fuzzy, surface = self._canonicalize(name_text, exact_only=True)
        if not canon:
            canon, matched, fuzzy, surface = self._canonicalize(name_candidate, exact_only=True)
        if not canon and pi.prep:
            canon, matched, fuzzy, surface = self._canonicalize(name_text)
        if not canon:
            canon, matched, fuzzy, surface = self._canonicalize(name_candidate)
        if not canon:
            # trailing clauses after a comma ("all-purpose flour, spooned and leveled",
            # "milk, plus more") — try the first comma segment of both name forms
            for _src in (name_candidate, name_text):
                _seg = _src.split(",")[0].strip()
                if _seg and _seg != _src:
                    canon, matched, fuzzy, surface = self._canonicalize(_seg)
                    if canon:
                        break
        if not canon:
            # head-anchored prefix fallback (A30): unknown modifier after the food
            # noun ("بصلة صفراء مفرومة", "tortilla strips fried") must not kill the
            # match. Deterministic: drop tokens from the END, longest-first.
            toks = [t for t in pi.name_original_tokens if t]
            for size in range(len(toks) - 1, 0, -1):
                cand = " ".join(toks[:size])
                canon, matched, fuzzy, surface = self._canonicalize(cand)
                if canon:
                    pi.parse_warnings.append("W_PARTIAL_LEXICON")
                    break
        self._last_matched_surface = surface
        if canon:
            pi.name_canonical = canon
            pi.lexicon_matched = matched
            if fuzzy:
                pi.parse_warnings.append("W_FUZZY_LEXICON")
        else:
            pi.name_canonical = None
            pi.parse_warnings.append("W_UNKNOWN_INGREDIENT")

        # implied quantity 1: Arabic feminine-singular count nouns (بصلة/بيضة/طماطمه)
        # or leading EN article ("an onion") — deterministic, unit stays None (count)
        if pi.quantity.min is None and not pi.vague and not pi.package:
            matched_surface = getattr(self, "_last_matched_surface", None)
            stripped = name_candidate or name_text
            ar_sing = (
                pi.lang == "ar"
                and matched_surface
                and fold_key(matched_surface).endswith("ه")
                and len(fold_key(matched_surface).split(" ")) == 1
                and len(pi.name_original_tokens) <= 2
            )
            en_article = bool(re.match(r"^(a|an)\s+", name_text, re.IGNORECASE))
            if ar_sing or en_article:
                pi.quantity = ParsedQuantity(min=1.0, max=1.0, raw="1 (implied singular)")

        if pi.quantity.min is None and pi.package is None and not pi.vague:
            pi.parse_warnings.append("W_NO_QUANTITY")

        self._set_state(pi)
        return pi

    # ------------------------------------------------------------------ helpers

    def _try_juice_zest(self, text: str, pi: ParsedIngredient) -> tuple[str, str, str] | None:
        m = JUICE_ZEST_EN_RE.match(text.strip())
        if m:
            kind, cnt, fruit = m.group(1).lower(), m.group(2), m.group(3).strip().lower()
            fruit_canon = None
            probe = self.lx.lookup_food(fruit)
            if probe is not None:
                fruit_canon = probe.canonical_en
            elif fruit in JUICE_ZEST_MAP_EN:
                fruit_canon = fruit
            if fruit_canon and fruit_canon in JUICE_ZEST_MAP_EN:
                idx = 0 if kind == "juice" else 1
                if cnt:
                    q = parse_number_token(cnt)
                    if q is not None:
                        pi.quantity = ParsedQuantity(min=q, max=q, raw=cnt)
                return JUICE_ZEST_MAP_EN[fruit_canon][idx], fruit_canon, kind
        m = JUICE_ZEST_AR_RE.match(text.strip())
        if m:
            kind, cnt_ar, rest = m.group(1), m.group(2), m.group(3).strip()
            probe = self.lx.lookup_food(rest)
            if probe is None:
                # strip feminine/dual suffix of the fruit: ليمونة -> ليمون
                probe = self.lx.lookup_food(rest[:-1]) if len(rest) > 2 else None
            if probe is not None:
                canon = probe.canonical_en
                if cnt_ar is not None:
                    # "عصير نص ليمونة" / "عصير 2 ليمونة" — fruit count (juice-of chain)
                    q = self._number_words().get(fold_key(cnt_ar))
                    if q is None:
                        q = parse_number_token(cnt_ar)
                    if q is not None:
                        pi.quantity = ParsedQuantity(min=q, max=q, raw=cnt_ar)
                if kind == "عصير" and f"{canon} juice" in self.lx.food_by_canonical:
                    return f"{canon} juice", canon, "juice"
                if kind in ("بشر", "قشر") and f"{canon} zest" in self.lx.food_by_canonical:
                    return f"{canon} zest", canon, "zest"
        return None

    def _strip_arabic_prefixes(self, text: str) -> str:
        """Strip الـ/و/ب/ل/ف/ك prefixes ONLY when remainder resolves (A11)."""
        tokens = text.split(" ")
        out: list[str] = []
        for tok in tokens:
            k = fold_key(tok)
            if k.startswith("ال") and len(k) > 3:
                stripped = k[2:]
                if self._known_word(stripped):
                    tok = tok[2:] if len(tok) > 3 else tok
                    out.append(tok)
                    continue
            if len(k) > 3 and k[0] in "وبلفك":
                stripped = k[1:]
                if self._known_word(stripped):
                    out.append(tok[1:] if len(tok) > 3 else tok)
                    continue
            out.append(tok)
        return " ".join(out)

    def _known_word(self, folded: str) -> bool:
        return (
            folded in self.lx.foods
            or folded in self.lx.units
            or folded in self.lx.words
            or any(fk.startswith(folded) for fk in list(self.lx.foods)[:2000])
        )

    def _canonicalize(self, name: str, exact_only: bool = False) -> tuple[str | None, bool, bool, str | None]:
        """Return (canonical, matched, fuzzy, matched_surface)."""
        if not name:
            return None, False, False, None
        k = fold_key(name)
        if k in self.lx.foods:
            return self.lx.foods[k].canonical_en, True, False, name
        # try stripping plural-ish trailing s (EN)
        if k.endswith("s") and k[:-1] in self.lx.foods:
            return self.lx.foods[k[:-1]].canonical_en, True, False, name
        if exact_only:
            return None, False, False, None
        # fuzzy over foods (bounded by key length similarity)
        best: tuple[float, str] | None = None
        for key, fdef in self.lx.foods.items():
            if abs(len(key) - len(k)) > max(3, len(k) // 2):
                continue
            s = fuzz.ratio(k, key)
            if best is None or s > best[0]:
                best = (s, key)
        if best and best[0] >= 88.0:
            return self.lx.foods[best[1]].canonical_en, True, True, name
        return None, False, False, None

    def _set_state(self, pi: ParsedIngredient) -> None:
        if pi.state == "raw":
            if pi.unit_canonical in ("can", "tin") or (
                pi.package and (pi.package.get("desc") or "").lower() in ("can", "tin")
            ):
                pi.state = "canned"
        if pi.name_canonical:
            entry = self.lx.food_by_canonical.get(pi.name_canonical)
            if entry is not None and pi.state == "raw":
                pi.state = entry.default_state  # type: ignore[assignment]


# --------------------------------------------------------------------------- utilities


def _extract_parens(text: str) -> tuple[list[tuple[str, str]], str]:
    """Extract balanced parentheticals. Returns ([(inner, kind)], remaining_text).
    kind: 'qty' (starts with digits/fraction), 'optional', 'text'."""
    out: list[tuple[str, str]] = []
    stack: list[int] = []
    spans: list[tuple[int, int]] = []
    for i, ch in enumerate(text):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            start = stack.pop()
            if not stack:
                spans.append((start, i + 1))
    remaining = text
    for start, end in spans:
        inner = text[start + 1 : end - 1].strip()
        if re.match(r"^\d", inner) or re.match(r"^\d+\s*/\s*\d+", inner):
            kind = "qty"
        elif inner.lower() in ("optional", "اختياري"):
            kind = "optional"
        else:
            kind = "text"
        out.append((inner, kind))
        remaining = remaining.replace(text[start:end], " ", 1)
    return out, normalize_display(remaining)


def _match_package(text: str, numwords: dict[str, float]) -> tuple[float, float | None, float | None, str | None, str] | None:
    """Detect '2 x 400g tins', '1 (14 oz) can diced', '2 (400 ml) tins'."""
    t = text.strip()

    m = PKG_MULT_RE.match(t)
    if m:
        count = float(m.group(1))
        amount = float(m.group(2))
        u = m.group(3).lower()
        rest = m.group(4) or ""
        mass = amount * MASS_UNIT_G.get(u, 0.0) if u in ("g", "gram", "grams", "kg", "oz", "ounce") else None
        if u == "kg":
            mass = amount * 1000.0
        ml = amount * (1000.0 if u in ("l",) else 1.0) if u in ("ml", "l") else None
        desc = None
        rest_words = rest.strip().split(" ")
        if rest_words and fold_key(rest_words[0]) in ("tin", "tins", "can", "cans", "علبة", "علبتين", "عبوة"):
            desc = "tin"
            rest = " ".join(rest_words[1:])
        return count, mass, ml, desc, rest.strip()

    m = PKG_CAN_FIRST_RE.match(t)
    if m:
        count = float(m.group(1))
        amount = float(m.group(3))
        u = m.group(4).lower()
        rest = m.group(5) or ""
        mass = amount * MASS_UNIT_G.get(u, 1.0) if u != "ml" else None
        ml = amount if u == "ml" else None
        return count, mass, ml, "tin", rest.strip()

    m = PKG_PAREN_MASS_RE.match(t)
    if m:
        count = float(m.group(1)) if m.group(1) else 1.0
        amount = float(m.group(2))
        u = m.group(3).lower()
        unit_word = (m.group(4) or "").lower()
        rest = m.group(5) or ""
        mass = amount * MASS_UNIT_G.get(u, 1.0) if u != "ml" else None
        ml = amount if u == "ml" else None
        desc = "tin" if unit_word else None
        return count, mass, ml, desc, rest.strip()
    return None


def _match_trailing_quantity(text: str, numwords: dict[str, float], unit_resolver: UnitResolver) -> tuple[Quantity, str, object] | None:
    """'butter 2 sticks' inverted order support (conservative: unit must resolve)."""
    m = re.match(r"^(.+?)\s+(\d+(?:\.\d+)?(?:\s*/\s*\d+)?)\s+([A-Za-z\u0600-\u06ff]+)$", text)
    if not m:
        return None
    res = unit_resolver.resolve(m.group(3))
    if res is None:
        return None
    q = parse_number_token(m.group(2))
    if q is None:
        return None
    return Quantity(q, q, m.group(2)), m.group(1), res


def heading_or_ingredient(line: str) -> str | None:
    """Return group heading text if the line looks like one, else None."""
    d = normalize_display(line)
    m = GROUP_HEADING_RE.match(d)
    if m:
        return m.group(0).strip(" :")
    if d.endswith(":") and not re.match(r"^\d", d):
        return d.strip(":").strip()
    return None


def parse_groups(lines: list[str]) -> list[IngredientGroup]:
    """Group flat lines by detected headings (EN/AR)."""
    groups: list[IngredientGroup] = []
    current = IngredientGroup(heading=None, lines=[])
    for line in lines:
        d = normalize_display(line)
        if not d:
            continue
        h = heading_or_ingredient(d)
        if h is not None and not re.match(r"^\d", d) and len(d) < 60:
            if current.lines or current.heading:
                groups.append(current)
            current = IngredientGroup(heading=h, lines=[])
            continue
        current.lines.append(line)
    if current.lines or current.heading:
        groups.append(current)
    return groups
