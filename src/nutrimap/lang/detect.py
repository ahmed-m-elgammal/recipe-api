"""Rule-based per-line language detection: Unicode script ratios + lexicon hits.

No external AI. Lines can be mixed; we tag the line-level lang plus per-token tags
where relevant. Unknown scripts -> "other" and the pipeline returns unmatched with a
warning rather than guessing (hard rule).
"""
from __future__ import annotations

import re

_AR = re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN = re.compile("[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")
_OTHER_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


def detect_language(text: str, lexicon_hint: str | None = None, lang_hint: str | None = None) -> str:
    """Return 'ar' | 'en' | 'mixed' | 'other'.

    lexicon_hint: canonical lang when a known-lexicon word is present (strong signal).
    lang_hint: request-level hint (options.lang_hint) wins only when script evidence is weak.
    """
    ar = len(_AR.findall(text))
    la = len(_LATIN.findall(text))
    letters = ar + la + len(re.findall(r"[^\W\d_]", text))
    if letters == 0:
        return "other"
    ar_r, la_r = ar / letters, la / letters
    if lexicon_hint in ("ar", "en"):
        # lexicon hit with any meaningful script support
        if (lexicon_hint == "ar" and ar_r > 0.15) or (lexicon_hint == "en" and la_r > 0.15):
            return lexicon_hint if not (ar_r > 0.15 and la_r > 0.15) else "mixed"
    if ar_r > 0.15 and la_r > 0.15:
        return "mixed"
    if ar_r >= 0.15:
        return "ar"
    if la_r >= 0.15:
        return "en"
    if lang_hint in ("ar", "en"):
        return lang_hint
    return "other"


def script_ratio(text: str) -> dict[str, float]:
    total_letters = max(1, len(re.findall(r"[^\W\d_]", text)))
    return {
        "arabic": len(_AR.findall(text)) / total_letters,
        "latin": len(_LATIN.findall(text)) / total_letters,
    }
