"""M5: grams priority chain + nutrition calculation + sanity."""
from __future__ import annotations

import pytest

from nutrimap.grams.resolver import GramsResolver
from nutrimap.nutrition.calc import (
    nutrients_for, overall_confidence, parse_site_kcal, per_serving_of, sanity_checks, totals_of,
)
from nutrimap.models.schemas import (
    AnalyzeOptions, GramsResult, IngredientResult, Nutrients, ParsedIngredient, UsdaMatch,
    WarningCode,
)


def _ing(index, nutrients, included):
    return IngredientResult(index=index, group=None, original="x", lang="en",
                            parsed=ParsedIngredient(index=index, original="x", lang="en"),
                            grams=GramsResult(value=1), nutrients=nutrients,
                            included_in_totals=included, warnings=[])


def _mk(pi, match, grams):
    return IngredientResult(index=pi.index, group=pi.group, original=pi.original, lang=pi.lang,
                            parsed=pi, canonical_name=pi.name_canonical, usda=match, grams=grams,
                            nutrients=Nutrients(), included_in_totals=True, warnings=[])


class TestGrams:
    def test_explicit_weight(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("200 g chicken", 0, None)
        g, w = gr.resolve(pi, None, AnalyzeOptions())
        assert g.value == 200 and g.basis == "explicit_weight"

    def test_ounce(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("8 oz flour", 0, None)
        g, _ = gr.resolve(pi, None, AnalyzeOptions())
        assert g.value == 226.8

    def test_volume_via_portion(self, parser, matcher, lexicons):
        gr = GramsResolver(matcher.store, lexicons, matcher)
        pi = parser._parse_line("1 cup flour", 0, None)
        m = matcher.match(pi, AnalyzeOptions())
        g, w = gr.resolve(pi, m, AnalyzeOptions())
        assert g.value == 125 and g.basis == "fdc_portion_volume"

    def test_count_via_portion(self, parser, matcher, lexicons):
        gr = GramsResolver(matcher.store, lexicons, matcher)
        pi = parser._parse_line("1 clove garlic", 0, None)
        m = matcher.match(pi, AnalyzeOptions())
        g, _ = gr.resolve(pi, m, AnalyzeOptions())
        assert g.value == 3 and g.basis == "fdc_portion_count"

    def test_package_weight(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("1 (28 oz) can tomatoes", 0, None)
        g, _ = gr.resolve(pi, None, AnalyzeOptions())
        assert g.value == 793.79

    def test_range_midpoint(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("2-3 g salt", 0, None)
        g, w = gr.resolve(pi, None, AnalyzeOptions())
        assert g.value == 2.5 and WarningCode.W_GRAMS_MIDPOINT in w

    def test_egg_portion_count(self, parser, matcher, lexicons):
        gr = GramsResolver(matcher.store, lexicons, matcher)
        pi = parser._parse_line("2 eggs", 0, None)
        m = matcher.match(pi, AnalyzeOptions())
        g, w = gr.resolve(pi, m, AnalyzeOptions())
        assert g.value == 88  # 2 x 44g (FDC "medium" portion beats lexicon default)
        assert g.basis == "fdc_portion_count"

    def test_vague_excluded(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("salt to taste", 0, None)
        g, w = gr.resolve(pi, None, AnalyzeOptions())
        assert g.basis == "excluded_vague" and WarningCode.W_VAGUE_EXCLUDED in w

    def test_missing_grams(self, parser, matcher):
        gr = GramsResolver(matcher.store, None, matcher)
        pi = parser._parse_line("xorflaxen pods", 0, None)
        g, w = gr.resolve(pi, None, AnalyzeOptions())
        assert g.value is None and WarningCode.W_GRAMS_MISSING in w

    def test_cup_ml_override(self, parser, matcher, lexicons):
        gr = GramsResolver(matcher.store, lexicons, matcher)
        pi = parser._parse_line("1 cup milk", 0, None)
        m = matcher.match(pi, AnalyzeOptions())
        g, _ = gr.resolve(pi, m, AnalyzeOptions(cup_ml=200))
        assert g.value == 203.33  # 200 ml x (244g / 240ml standard cup) density


class TestNutrition:
    def test_per_ingredient_math(self, test_index):
        from nutrimap.match.index_store import IndexStore
        from nutrimap.models.schemas import MatchFeatureBreakdown
        store = IndexStore(test_index)
        br = MatchFeatureBreakdown(token_recall=1, token_precision=1, order_bonus=0,
                                   data_type_prior=0, state_agreement=0, penalty=0,
                                   brevity=0, portion_bonus=0, synonym_bonus=0)
        m = UsdaMatch(fdc_id=171287, description="Egg", data_type="sr_legacy", score=90,
                      confidence="high", margin=20, reason=br, alternatives=[], source="scored")
        w = []
        n = nutrients_for(store, m, GramsResult(value=50, basis="explicit_weight", confidence=1.0), w)
        assert n.kcal == 71.5  # 143 * 50/100
        assert n.protein_g == 6.3

    def test_totals_sum(self):
        ings = [_ing(0, Nutrients(kcal=100, protein_g=5), True),
                _ing(1, Nutrients(kcal=50), False)]
        t = totals_of(ings)
        assert t.kcal == 100 and t.protein_g == 5

    def test_per_serving(self):
        ps = per_serving_of(Nutrients(kcal=300, sodium_mg=900), 3)
        assert ps.kcal == 100 and ps.sodium_mg == 300

    def test_site_kcal_parse(self):
        assert parse_site_kcal("250 kcal")[0] == 250
        assert parse_site_kcal("1000 kJ")[0] == pytest.approx(239.01, rel=1e-3)
        assert parse_site_kcal("no numbers")[0] is None

    def test_sanity_site_mismatch(self):
        ings = [_ing(0, Nutrients(kcal=500), True)]
        totals = totals_of(ings)
        w = sanity_checks(ings, totals, Nutrients(kcal=500), site_kcal=100, site_servings=1)
        assert WarningCode.W_SITE_NUTRITION_MISMATCH in w

    def test_sanity_implausible(self):
        ings = [_ing(0, Nutrients(kcal=4000), True)]
        totals = totals_of(ings)
        w = sanity_checks(ings, totals, Nutrients(kcal=4000), None, None)
        assert WarningCode.W_IMPLAUSIBLE_PER_SERVING in w

    def test_overall_confidence_weighted(self):
        from nutrimap.models.schemas import MatchFeatureBreakdown
        br = MatchFeatureBreakdown(token_recall=1, token_precision=1, order_bonus=0,
                                   data_type_prior=0, state_agreement=0, penalty=0,
                                   brevity=0, portion_bonus=0, synonym_bonus=0)
        ings = [_ing(0, Nutrients(kcal=800), True)]
        ings[0] = ings[0].model_copy(update={
            "canonical_name": "a",
            "usda": UsdaMatch(fdc_id=1, description="a", data_type="sr_legacy", score=90,
                              confidence="high", margin=20, reason=br, alternatives=[], source="scored"),
            "grams": GramsResult(value=1, confidence=1.0, basis="explicit_weight"),
        })
        c = overall_confidence(ings)
        assert c.grade == "high" and c.score == 0.95
