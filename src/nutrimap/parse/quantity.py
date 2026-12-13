"""Quantity parsing: digits, mixed fractions, ranges, number words (EN/AR), multipliers.

Pure rules, property-tested (M2). Operates on *display-normalized* text (Arabic-Indic
digits already converted, unicode fractions expanded by normalize_display).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

FRACTION_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
MIXED_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s*/\s*(\d+)\s*$")
DECIMAL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
INTEGER_RE = re.compile(r"^\s*(\d+)\s*$")

# ranges: "2-3", "2 - 3", "2 to 3", "2–3", "2 إلى 3"
RANGE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(?:-|–|—|to|إلى|الي)\s*(\d+(?:\.\d+)?)\s*$"
)

# "2 x 400" / "2×400" multiplier prefix
MULT_RE = re.compile(r"^\s*(\d+)\s*[x×]\s*(\d+(?:\.\d+)?)\s*$")


@dataclass
class Quantity:
    min: float | None
    max: float | None
    raw: str | None


def _frac(num: int, den: int) -> float | None:
    if den == 0:
        return None
    return round(num / den, 6)


def parse_number_token(tok: str) -> float | None:
    """Parse a single numeric token: '2', '1.5', '1/2', '1 1/2'."""
    m = MIXED_RE.match(tok)
    if m:
        whole, n, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        v = _frac(n, d)
        return None if v is None else whole + v
    m = FRACTION_RE.match(tok)
    if m:
        return _frac(int(m.group(1)), int(m.group(2)))
    m = DECIMAL_RE.match(tok)
    if m:
        return float(m.group(1))
    m = INTEGER_RE.match(tok)
    if m:
        return float(m.group(1))
    return None


from nutrimap.lang.normalize import fold_key


def parse_quantity(text: str, number_words: dict[str, float]) -> Quantity:
    """Parse leading quantity from normalized text. Returns Quantity (possibly empty).

    Handles:
      "2", "1.5", "1/2", "1 1/2", "2-3", "2 to 3", "2 إلى 3", "two", "half",
      "2 x 400" (multiplier -> 800), "one and a half" (partial EN support),
      "نصف" / "ثلاثة أرباع" via number_words lexicon.
    """
    t = text.strip()
    if not t:
        return Quantity(None, None, None)

    m = MULT_RE.match(t)
    if m:
        v = float(m.group(1)) * float(m.group(2))
        return Quantity(v, v, m.group(0))

    m = RANGE_RE.match(t)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo <= hi:
            return Quantity(lo, hi, m.group(0))
        return Quantity(hi, lo, m.group(0))

    v = parse_number_token(t)
    if v is not None:
        return Quantity(v, v, t)

    # number words: longest multi-word phrase first ("three quarters", "ثلاثة أرباع")
    words = t.split(" ")
    for n in (3, 2, 1):
        if len(words) >= n:
            head = " ".join(words[:n]).lower()
            val = number_words.get(fold_key(head))
            if val is not None:
                # EN compound: "one and a half" -> 1.5 ; "three and a quarter"
                rest = words[n:]
                if len(rest) >= 3 and rest[0] in ("and", "و") and rest[1] in ("a", ""):
                    frac_word = " ".join(rest[2:]).lower()
                    fv = number_words.get(frac_word)
                    if fv is not None and val >= 1 and val == int(val):
                        val = val + fv
                        rest = []
                return Quantity(val, val, " ".join(words[: len(words) - len(rest)]).strip())

    # leading digit followed by more text (e.g. "2 cups flour") -> handled by caller regex
    return Quantity(None, None, None)


LEADING_NUM_RE = re.compile(
    r"^(?P<num>\d+(?:\.\d+)?(?:\s*/\s*\d+)?(?:\s+\d+\s*/\s*\d+)?)\s+(?P<rest>.+)$"
)
RANGE_IN_LINE_RE = re.compile(
    r"^(?P<a>\d+(?:\.\d+)?)\s*(?:-|–|—|to|إلى|الي)\s*(?P<b>\d+(?:\.\d+)?)\s+(?P<rest>.+)$"
)
LEADING_WORD_NUM_RE = re.compile(r"^(?P<w>[A-Za-z\u0600-\u06ff]+)\s+(?P<rest>.+)$")


def extract_leading_quantity(text: str, number_words: dict[str, float]) -> tuple[Quantity, str]:
    """Split '2 cups flour' -> (Quantity(2,2), 'cups flour'); 'half cup milk' -> etc."""
    t = text.strip()

    m = RANGE_IN_LINE_RE.match(t)
    if m and float(m.group("a")) <= float(m.group("b")):
        return (
            Quantity(float(m.group("a")), float(m.group("b")), f"{m.group('a')}-{m.group('b')}"),
            m.group("rest"),
        )

    m = LEADING_NUM_RE.match(t)
    if m:
        q = parse_quantity(m.group("num"), number_words)
        if q.min is not None:
            return q, m.group("rest")

    # word-number leading: "two cups", "نصف كوب", "ثلاثة أرباع كيلو"
    for n in (3, 2, 1):
        words = t.split(" ")
        if len(words) > n:
            head = " ".join(words[:n]).lower()
            val = number_words.get(fold_key(head))
            if val is not None:
                rest = " ".join(words[n:])
                return Quantity(val, val, head), rest
        if len(words) == n:
            val = number_words.get(fold_key(head := t.lower()))
            if val is not None:
                return Quantity(val, val, head), ""

    # bare number with no rest
    q = parse_quantity(t, number_words)
    if q.min is not None:
        return q, ""
    return Quantity(None, None, None), t
