"""Property-based tests (hypothesis): fractions, ranges, normalization idempotence."""
from __future__ import annotations

from hypothesis import given, strategies as st

from nutrimap.lang.normalize import fold_key, normalize_display
from nutrimap.parse.quantity import parse_number_token


FRACTIONS = st.tuples(st.integers(min_value=1, max_value=50), st.integers(min_value=1, max_value=50))


class TestFractions:
    @given(FRACTIONS)
    def test_fraction_parse(self, nd):
        n, d = nd
        v = parse_number_token(f"{n}/{d}")
        if d > 0:
            assert v is not None
            assert abs(v - n / d) < 1e-6

    @given(st.integers(min_value=0, max_value=9999))
    def test_integer_parse(self, n):
        assert parse_number_token(str(n)) == float(n)

    @given(st.integers(min_value=1, max_value=99), st.integers(min_value=1, max_value=9),
           st.integers(min_value=2, max_value=9))
    def test_mixed_fraction(self, whole, n, d):
        v = parse_number_token(f"{whole} {n}/{d}")
        if n < d:
            assert v is not None
            assert abs(v - (whole + n / d)) < 1e-6


class TestNormalizeIdempotence:
    @given(st.text(max_size=40))
    def test_display_idempotent(self, s):
        once = normalize_display(s)
        assert normalize_display(once) == once

    @given(st.text(max_size=40))
    def test_fold_idempotent(self, s):
        once = fold_key(s)
        assert fold_key(once) == once


class TestUnitRanges:
    @given(st.integers(min_value=1, max_value=10_000))
    def test_grams_scale(self, g):
        assert parse_number_token(str(g)) == float(g)
