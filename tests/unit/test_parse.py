"""M2: normalization, folding, language detection, quantity, units, grammar."""
from __future__ import annotations

import pytest

from nutrimap.lang.normalize import fold_key, normalize_display, tokenize_folded
from nutrimap.lang.detect import detect_language
from nutrimap.parse.quantity import extract_leading_quantity, parse_quantity
from nutrimap.parse.grammar import parse_groups


# ---------------------------------------------------------------- normalization

class TestNormalize:
    def test_arabic_indic_digits(self):
        assert normalize_display("٢ كوب") == "2 كوب"

    def test_persian_digits(self):
        assert normalize_display("۱/۲") == "1/2"

    def test_unicode_fractions(self):
        assert normalize_display("½ cup") == "1/2 cup"

    def test_tatweel_and_diacritics(self):
        assert normalize_display("كـُوبــٌ") == "كوب"

    def test_rtl_marks_removed(self):
        assert normalize_display("\u200fكوب\u200e ماء") == "كوب ماء"

    def test_nfc(self):
        import unicodedata
        s = "e\u0301"  # combining accent
        assert normalize_display(s) == unicodedata.normalize("NFC", s)

    def test_fold_alef(self):
        assert fold_key("أرز") == fold_key("ارز")

    def test_fold_ta_marbuta(self):
        assert fold_key("طحينة") == "طحينه"

    def test_collision_guard_tahini_flour(self):
        # طحين (flour) must never fold onto طحينة (tahini)
        assert fold_key("طحين") != fold_key("طحينة")

    def test_fold_idempotent(self):
        s = "أكواب الملعقة الطازجة"
        assert fold_key(fold_key(s)) == fold_key(s)

    def test_tokenize_dedup(self):
        assert tokenize_folded("أرز أرز") == ["ارز"]


# ---------------------------------------------------------------- language

class TestDetect:
    def test_english(self):
        assert detect_language("2 cups flour") == "en"

    def test_arabic(self):
        assert detect_language("كوبان أرز") == "ar"

    def test_mixed(self):
        assert detect_language("كوب rice") == "mixed"

    def test_other(self):
        assert detect_language("123 ...") == "other"


# ---------------------------------------------------------------- quantity

class TestQuantity:
    def parse(self, text):
        return parse_quantity(text, {"half": 0.5, "three quarters": 0.75, "نصف": 0.5, "ثلاثه ارباع": 0.75})

    def test_integer(self):
        assert self.parse("2").min == 2

    def test_decimal(self):
        assert self.parse("1.5").min == 1.5

    def test_fraction(self):
        assert self.parse("1/2").min == 0.5

    def test_mixed_fraction(self):
        assert self.parse("1 1/2").min == 1.5

    def test_range(self):
        q = self.parse("2-3")
        assert (q.min, q.max) == (2, 3)

    def test_range_to(self):
        q = self.parse("2 to 3")
        assert (q.min, q.max) == (2, 3)

    def test_range_arabic(self):
        q = self.parse("2 إلى 3")
        assert (q.min, q.max) == (2, 3)

    def test_multiplier(self):
        assert self.parse("2 x 400").min == 800

    def test_number_word(self):
        assert self.parse("half").min == 0.5

    def test_arabic_number_word(self):
        assert self.parse("ثلاثة أرباع").min == 0.75

    def test_no_number(self):
        assert self.parse("cups flour").min is None


class TestLeadingQuantity:
    def test_leading(self):
        q, rest = extract_leading_quantity("2 cups flour", {"half": 0.5, "نصف": 0.5, "ثلاثه ارباع": 0.75})
        assert q.min == 2 and rest == "cups flour"

    def test_word_number_leading(self):
        q, rest = extract_leading_quantity("نصف كوب طحين", {"نصف": 0.5})
        assert q.min == 0.5 and rest == "كوب طحين"

    def test_range_leading(self):
        q, rest = extract_leading_quantity("2-3 carrots", {})
        assert q.max == 3 and rest == "carrots"

    def test_no_quantity(self):
        q, rest = extract_leading_quantity("chopped onions", {})
        assert q.min is None and rest == "chopped onions"


# ---------------------------------------------------------------- grammar (EN)

class TestGrammarEN:
    def test_basic(self, parser):
        pi = parser._parse_line("2 cups flour", 0, None)
        assert pi.name_canonical == "wheat flour"
        assert pi.quantity.min == 2 and pi.unit_canonical == "cup"

    def test_mixed_fraction(self, parser):
        pi = parser._parse_line("1 1/2 cups sugar", 0, None)
        assert pi.quantity.min == 1.5 and pi.name_canonical == "sugar"

    def test_range_with_prep(self, parser):
        pi = parser._parse_line("2-3 carrots, diced", 0, None)
        assert pi.quantity.min == 2 and pi.quantity.max == 3
        assert pi.name_canonical == "carrot" and "diced" in pi.prep

    def test_package_paren_mass(self, parser):
        pi = parser._parse_line("1 (14 oz) can chickpeas, drained", 0, None)
        assert pi.package and pi.package["mass_g"] == pytest.approx(396.89, rel=1e-3)

    def test_package_mult(self, parser):
        pi = parser._parse_line("2 x 400g tins chopped tomatoes", 0, None)
        assert pi.package["mass_g"] == 400 and pi.package["count"] == 2

    def test_juice_of(self, parser):
        pi = parser._parse_line("juice of 1 lemon", 0, None)
        assert pi.name_canonical == "lemon juice" and pi.quantity.min == 1

    def test_dual_unit(self, parser):
        pi = parser._parse_line("1 cup (240 ml) milk", 0, None)
        assert pi.unit_canonical == "cup" and pi.quantity.min == 1

    def test_vague_excluded(self, parser):
        pi = parser._parse_line("Salt and pepper to taste", 0, None)
        # to taste removed by vague marker; salt may or may not be split here
        assert pi.vague

    def test_alternatives(self, parser):
        pi = parser._parse_line("butter or margarine", 0, None)
        assert pi.name_canonical == "butter" and pi.alternatives == ["margarine"]

    def test_trailing_quantity(self, parser):
        pi = parser._parse_line("butter 2 sticks", 0, None)
        assert pi.quantity.min == 2 and pi.unit_canonical == "stick"

    def test_unit_typo(self, parser):
        pi = parser._parse_line("tbspp honey", 0, None)
        assert pi.unit_canonical == "tablespoon"
        assert "W_UNIT_TYPO" in pi.parse_warnings

    def test_unknown_flagged(self, parser):
        pi = parser._parse_line("3 xorflaxen pods", 0, None)
        assert pi.name_canonical is None
        assert "W_UNKNOWN_INGREDIENT" in pi.parse_warnings

    def test_nonfood(self, parser):
        pi = parser._parse_line("wooden skewers", 0, None)
        assert pi.nonfood and "W_NONFOOD_IGNORED" in pi.parse_warnings

    def test_optional(self, parser):
        pi = parser._parse_line("1/4 cup parsley (optional)", 0, None)
        assert pi.optional

    def test_state_frozen(self, parser):
        pi = parser._parse_line("200 g frozen peas", 0, None)
        assert pi.state == "frozen"

    def test_number_word_leading(self, parser):
        pi = parser._parse_line("two cups rice", 0, None)
        assert pi.quantity.min == 2


# ---------------------------------------------------------------- grammar (AR)

class TestGrammarAR:
    def test_dual_cups(self, parser):
        pi = parser._parse_line("كوبان أرز", 0, None)
        assert pi.quantity.min == 2 and pi.unit_canonical == "cup"
        assert pi.name_canonical == "rice"

    def test_half_cup(self, parser):
        pi = parser._parse_line("نصف كوب طحين", 0, None)
        assert pi.quantity.min == 0.5 and pi.name_canonical == "wheat flour"

    def test_tablespoons_dual_with_adjective(self, parser):
        pi = parser._parse_line("ملعقتين كبيرتين زيت زيتون", 0, None)
        assert pi.quantity.min == 2 and pi.unit_canonical == "tablespoon"
        assert pi.name_canonical == "olive oil"

    def test_cloves_plural(self, parser):
        pi = parser._parse_line("فصوص ثوم مفرومة", 0, None)
        assert pi.unit_canonical == "clove" and pi.name_canonical == "garlic"
        assert "W_NO_QUANTITY" in pi.parse_warnings  # plural: no implied 1

    def test_singular_clove(self, parser):
        pi = parser._parse_line("فص ثوم", 0, None)
        assert pi.quantity.min == 1 and pi.unit_canonical == "clove"

    def test_count_unit(self, parser):
        pi = parser._parse_line("3 حبات طماطم", 0, None)
        assert pi.quantity.min == 3 and pi.name_canonical == "tomato"

    def test_kilogram_fraction(self, parser):
        pi = parser._parse_line("ربع كيلو لحم مفروم", 0, None)
        assert pi.quantity.min == 0.25 and pi.unit_canonical == "kilogram"
        assert pi.name_canonical == "ground beef"

    def test_three_quarters_kg(self, parser):
        pi = parser._parse_line("ثلاثة أرباع كيلو عدس", 0, None)
        assert pi.quantity.min == 0.75 and pi.name_canonical == "lentil"

    def test_pinch_vague(self, parser):
        pi = parser._parse_line("رشة ملح حسب الرغبة", 0, None)
        assert pi.vague and pi.name_canonical == "salt"

    def test_feminine_singular_implied(self, parser):
        pi = parser._parse_line("بصلة", 0, None)
        assert pi.quantity.min == 1 and pi.name_canonical == "onion"

    def test_definite_article(self, parser):
        pi = parser._parse_line("الملح", 0, None)
        assert pi.name_canonical == "salt"

    def test_dialect_variant(self, parser):
        pi = parser._parse_line("بندورة", 0, None)
        assert pi.name_canonical == "tomato"

    def test_and_split_arabic(self, parser):
        from nutrimap.models.schemas import RecipeDoc
        doc = RecipeDoc(groups=parse_groups(["بصل وثوم"]), extraction_method="t", extraction_confidence=1.0)
        out = parser.parse_recipe(doc)
        names = [p.name_canonical for p in out]
        assert "onion" in names and "garlic" in names

    def test_transliterated(self, parser):
        pi = parser._parse_line("tahina", 0, None)
        assert pi.name_canonical == "tahini"


# ---------------------------------------------------------------- groups

class TestGroups:
    def test_headings_split(self):
        groups = parse_groups(["For the sauce:", "2 tbsp oil", "المقادير:", "كوب ماء"])
        assert len(groups) == 2
        assert groups[0].heading and groups[1].heading

    def test_no_heading(self):
        groups = parse_groups(["2 eggs", "1 cup milk"])
        assert len(groups) == 1 and groups[0].heading is None
