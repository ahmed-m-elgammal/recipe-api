"""Text normalization + Arabic matching-key folding (DECISIONS A10).

Two layers:
- ``normalize_display``: safe transformations for parsing (NFC, strip bidi/zero-width
  marks, tatweel, Arabic diacritics, Arabic-Indic/Persian digits -> ASCII, collapse ws).
  The ORIGINAL string is always preserved separately by callers.
- ``fold_key``: aggressive matching key (adds alef/ya unification, ta-marbuta -> ha,
  lowercase, punctuation removal). Used ONLY for lexicon/FTS keys, never displayed.

Collision guard (A10): طحين (flour) -> "طحين", طحينة (tahini) -> "طحينه" — distinct.
``assert_no_collisions`` runs over the whole lexicon at load time.
"""
from __future__ import annotations

import re
import unicodedata

# zero-width / bidi controls that must never influence parsing
_INVISIBLES = re.compile(
    "[\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]"
)
_TATWEEL = "\u0640"
_AR_DIACRITICS = re.compile("[\u064b-\u0652\u0670\u0653-\u0655]")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_WS = re.compile(r"\s+")

# Arabic folding maps (matching key only); ی/ک unify Persian yeh/kaf (NFKC emits
# them from Farsi-styled presentation forms) (A29)
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه",
                       "ی": "ي", "ک": "ك"})
_PUNCT_TO_SPACE = re.compile(
    r"[،؛؟%!()\[\]{}\"'«»„“”·:;,.|/\\~^*\-–—+_=<>@#&$€£¥]+"
)

UNICODE_FRACTIONS: dict[str, str] = {
    "½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4",
    "⅕": "1/5", "⅖": "2/5", "⅗": "3/5", "⅘": "4/5", "⅙": "1/6",
    "⅚": "5/6", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
    "⅐": "1/7", "⅑": "1/9", "⅒": "1/10", "⅓" if False else "⅟": "1/",  # placeholder guard
}
# remove the placeholder artifact
UNICODE_FRACTIONS = {k: v for k, v in UNICODE_FRACTIONS.items() if v.endswith(("2", "3", "4", "5", "6", "7", "8", "9", "10"))}


def normalize_display(text: str) -> str:
    """NFKC + strip invisibles + tatweel + diacritics + Arabic digits -> ASCII + ws collapse.

    NFKC (not just NFC) folds Arabic PRESENTATION FORMS (U+FB50-FDFF, U+FE70-FEFF)
    to their base letters — some sites (e.g. fatafeat.com) emit those glyph forms,
    which otherwise match nothing (A29). NFKC also turns vulgar fractions into
    "1<fracslash>2", so the fraction slash is mapped back to "/".
    """
    s = unicodedata.normalize("NFKC", text)
    s = s.replace("\u2044", "/")  # fraction slash produced by NFKC from vulgar fractions
    s = _INVISIBLES.sub("", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)  # control chars (global)
    s = s.replace(_TATWEEL, "")
    s = _AR_DIACRITICS.sub("", s)
    s = s.translate(_AR_DIGITS)
    for frac, repl in UNICODE_FRACTIONS.items():
        # "1½" -> "1 1/2" (space before expanded fraction when glued to a digit)
        s = re.sub(r"(?<=[0-9])" + re.escape(frac), " " + repl, s)
        s = s.replace(frac, repl)
    s = re.sub(r"^[^\w\u0600-\u06ff\d]+", " ", s)  # leading bullets/dashes
    s = _WS.sub(" ", s).strip()
    return s


def fold_key(text: str) -> str:
    """Aggressive matching key. Not for display."""
    s = normalize_display(text)
    s = s.lower()
    s = s.translate(_ALEF)
    s = _PUNCT_TO_SPACE.sub(" ", s)
    s = re.sub(r"^[^\w\u0600-\u06ff\d]+", " ", s)  # leading symbols again after punct
    s = _WS.sub(" ", s).strip()
    return s


def tokenize_folded(text: str) -> list[str]:
    """Folded tokens, len>=1, deduped preserving order."""
    seen: list[str] = []
    for tok in fold_key(text).split(" "):
        if tok and tok not in seen:
            seen.append(tok)
    return seen


# ----------------------------------------------------------------------------- collisions

# Explicit pairs that must never fold together (regression set, extendable in tests).
MUST_DIFFER: list[tuple[str, str]] = [
    ("طحين", "طحينة"),      # flour vs tahini
    ("كوب", "كوبان"),        # cup vs two cups (dual marker handled by units, not folding)
    ("ملح", "ملحة"),         # salt vs (unlikely but guard)
    ("تين", "تينة"),         # figs vs pot
]


def assert_no_collisions(keys_to_canonical: dict[str, str]) -> None:
    """Load-time guard: two distinct canonicals sharing one fold key is fatal (A10)."""
    by_key: dict[str, set[str]] = {}
    for key, canon in keys_to_canonical.items():
        by_key.setdefault(key, set()).add(canon)
    clashes = {k: v for k, v in by_key.items() if len(v) > 1}
    if clashes:
        raise ValueError(f"lexicon fold-key collision: {clashes}")
    for a, b in MUST_DIFFER:
        ka, kb = fold_key(a), fold_key(b)
        if ka == kb:
            raise ValueError(f"folding merges distinct words: {a!r} vs {b!r}")
