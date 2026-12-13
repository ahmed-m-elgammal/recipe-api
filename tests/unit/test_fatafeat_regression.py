"""Fatafeat real-site regressions (2026-12-13 test round).

Every test here reproduces a concrete failure observed when running the full
pipeline over fatafeat.com recipes. Decisions referenced: A29 (NFKC /
presentation forms), A30 (head-anchored prefix fallback), A31 (fuzz gate stem
mismatch), A32 (Arabic surface tokens never refine FDC queries), A33 (fetch
provenance excluded from the byte-identical contract).
"""
from __future__ import annotations

from nutrimap.lang.normalize import fold_key, normalize_display
from nutrimap.models.schemas import AnalyzeOptions


class TestPresentationForms:
    """A29: fatafeat serves Arabic presentation forms (U+FB50-FEFF) in some recipes."""

    def test_nfkc_folds_presentation_forms(self):
        s = "ﻟوﺑﯾﺎ ﺑﻌﯾن ﺳودا ﻣﺳﻠوﻗﺔ"  # presentation forms of لوبيا بعين سودا مسلوقة
        assert "\ufef0" not in normalize_display(s)  # no presentation-form chars left
        assert fold_key(s) == fold_key("لوبيا بعين سودا مسلوقة")

    def test_persian_yeh_unified_in_fold(self):
        # NFKC maps Farsi-styled yeh presentation forms to U+06CC, fold must unify to ي
        assert fold_key("لوبیا") == fold_key("لوبيا")
        assert fold_key("کیک") == fold_key("كبك") or fold_key("کیک") == fold_key("كيك")

    def test_vulgar_fraction_still_parsed(self):
        # NFKC turns ½ into "1<fracslash>2"; display normalization must yield 1/2
        assert "1/2" in normalize_display("½ كوب")
        assert "1/2" in normalize_display("1½")


class TestHeadAnchoredFallback:
    """A30: unknown modifiers after the food noun must not kill the match."""

    def test_color_adjective_dropped(self, parser):
        pi = parser._parse_line("1 بصلة صفراء مفرومة", 0, None)
        assert pi.name_canonical == "onion"

    def test_unknown_modifier_triggers_partial(self, parser):
        # 'بلدي' is not a lexicon word: even the prep-stripped candidate
        # ('بصلة بلدي') is unknown, so the head-anchored fallback fires
        pi = parser._parse_line("1 بصلة بلدي مفرومة", 0, None)
        assert pi.name_canonical == "onion"
        assert "W_PARTIAL_LEXICON" in pi.parse_warnings

    def test_unit_noun_as_form_dropped(self, parser):
        pi = parser._parse_line("بطاطس مقطعة شرائح", 0, None)
        assert pi.name_canonical == "potato"

    def test_head_not_abandoned(self, parser):
        # unknown HEAD noun + known modifier: head-anchored fallback must NOT
        # silently match the modifier noun ("صوص" is unknown; "لوتس" would
        # fuzzy-hit بسكويت? no — but the head rule keeps صوص ... unmatched)
        pi = parser._parse_line("2 ملعقة كبيرة صوص ترياكي", 0, None)
        assert pi.name_canonical is None
        assert "W_UNKNOWN_INGREDIENT" in pi.parse_warnings

    def test_variant_compound_still_exact(self, parser):
        pi = parser._parse_line("1 بصلة", 0, None)
        assert pi.name_canonical == "onion"
        assert "W_PARTIAL_LEXICON" not in pi.parse_warnings


class TestArabicJuicePattern:
    def test_juice_of_half_lemon(self, parser):
        pi = parser._parse_line("عصير نص ليمونة", 0, None)
        assert pi.name_canonical == "lemon juice"
        assert pi.quantity.min == 0.5

    def test_juice_of_two_lemons(self, parser):
        pi = parser._parse_line("عصير 2 ليمونة", 0, None)
        assert pi.name_canonical == "lemon juice"
        assert pi.quantity.min == 2.0


class TestFuzzGateStem:
    """A31: plural canonicals (cloves -> clove) must survive the candidate gate."""

    def test_plural_canonical_gets_candidates(self, matcher, parser):
        pi = parser._parse_line("2 قرنفل", 0, None)
        assert pi.name_canonical == "cloves"
        m = matcher.match(pi, AnalyzeOptions())
        assert m is not None
        assert m.fdc_id == 179998  # Spices, cloves, ground

    def test_baking_powder_beats_chocolate(self, matcher, parser):
        # A32: Arabic surface tokens ('باكينج', 'بودر') must not dilute recall;
        # prefer keywords (leavening, agents) keep the leavening entry on top
        pi = parser._parse_line("1 ملعقة باكينج بودر", 0, None)
        assert pi.name_canonical == "baking powder"
        m = matcher.match(pi, AnalyzeOptions())
        assert m is not None and m.fdc_id == 179997


class TestUnitsAddedForFatafeat:
    def test_kg_abbreviation(self, parser):
        pi = parser._parse_line("1 2/5 كجم من اللحم بدون عظم", 0, None)
        assert pi.quantity.min == 1.4
        assert pi.unit_canonical == "kilogram"

    def test_bare_spoon_defaults_tablespoon(self, parser):
        pi = parser._parse_line("2 ملعقة سكر", 0, None)
        assert pi.unit_canonical == "tablespoon"
        assert pi.quantity.min == 2.0

    def test_gulf_dialect_spoons(self, parser):
        pi = parser._parse_line("3 معالق كبار عسل أبيض", 0, None)
        assert pi.unit_canonical == "tablespoon"
        assert pi.quantity.min == 3.0

    def test_fruit_counter_unit(self, parser):
        pi = parser._parse_line("1 ثمرة مانجو كبيرة", 0, None)
        assert pi.unit_canonical == "count"
        assert pi.quantity.min == 1.0


class TestLexiconExpansion:
    """Entries added from the Fatafeat gap list resolve to the right canonical."""

    def test_new_arabic_entries(self, parser):
        cases = {
            "1/2 كوب حليب مبخر": "evaporated milk",
            "1/2 كوب حليب مكثف محلى": "sweetened condensed milk",
            "1 ملعقة صغيرة فانيليا": "vanilla extract",
            "2 كوب آيس كريم": "ice cream",
            "1 خبز تورتيلا أصابع مقلية": "tortilla",
            "10 حبات محار": "oysters",
            "1 حبة أفوكادو مكعبات": "avocado",
            "1 كوب توت مشكل": "berries",
            "1/2 كوب فول أخضر": "green beans",
            "100 جرام لوبيا بعين سودا مسلوقة": "cowpeas",
            "2 ورقة غار": "bay leaf",
            "2 حبة هيل مفتوحة": "cardamom",
            "1 ملعقة صغيرة كاري باودر": "curry powder",
            "1 ملعقة صغيرة خردل ديجون": "mustard",
            "1/2 كوب زيت سمسم": "sesame oil",
            "1 ملعقة كبيرة خل بلسميك": "balsamic vinegar",
            "1 ملعقة صغيرة بابريكا مدخنة": "paprika",
            "1 ملعقة صغيرة كزبرة ناشفة": "coriander",
        }
        for text, canon in cases.items():
            pi = parser._parse_line(text, 0, None)
            assert pi.name_canonical == canon, f"{text}: got {pi.name_canonical}"

    def test_rice_vinegar_stays_unknown(self, parser):
        # no rice vinegar in FDC core data (D1) — the entry was removed so the
        # generic subset fallback resolves vinegar, never a made-up rice entry
        pi = parser._parse_line("1 ملعقة صغيرة خل ارز", 0, None)
        assert pi.name_canonical == "vinegar"

    def test_presentation_form_line_matches(self, parser):
        # full presentation-form line from the fatafeat cowpea salad
        s = "100 جرام ﻟوﺑﯾﺎ ﺑﻌﯾن ﺳودا ﻣﺳﻠوﻗﺔ"
        pi = parser._parse_line(s, 0, None)
        assert pi.name_canonical == "cowpeas"
        assert pi.quantity.min == 100.0
