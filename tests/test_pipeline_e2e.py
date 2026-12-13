"""End-to-end pipeline tests with the tiny test index + determinism + unknown terms."""
from __future__ import annotations

import hashlib
import json

import pytest

from nutrimap.models.schemas import AnalyzeRequest, WarningCode
from nutrimap.pipeline import Pipeline


@pytest.fixture()
def pipe(test_index, tmp_path):
    REPO = tmp_path
    return Pipeline(test_index, Path_lexicons(), Path_scoring(), tmp_path / "runtime.db")


def Path_lexicons():
    from pathlib import Path
    return Path(__file__).resolve().parents[1] / "lexicons"


def Path_scoring():
    from pathlib import Path
    return Path(__file__).resolve().parents[1] / "scoring" / "config.yaml"


class TestPipeline:
    def test_full_recipe(self, pipe):
        req = AnalyzeRequest(text="2 tomatoes\n1 cup flour\nserves 2")
        resp = asyncio_run(pipe.analyze(req))
        assert resp.recipe["servings_used"] == 2
        assert resp.totals.ingredient_count == 2
        assert resp.per_serving is not None
        kinds = {i.canonical_name for i in resp.ingredients}
        assert "tomato" in kinds and "wheat flour" in kinds

    def test_servings_missing_warning(self, pipe):
        resp = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 egg")))
        assert WarningCode.W_SERVINGS_MISSING in resp.warnings
        assert resp.per_serving is None

    def test_servings_range(self, pipe):
        resp = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 egg\nserves 4-6")))
        assert resp.recipe["servings_used"] == 5.0
        assert WarningCode.W_SERVINGS_PARSED_RANGE in resp.warnings

    def test_vague_excluded_from_totals(self, pipe):
        resp = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 cup flour\nsalt to taste")))
        vague = [i for i in resp.ingredients if i.parsed.vague]
        assert vague and all(not i.included_in_totals for i in vague)

    def test_unknown_term_logged_with_suggestions(self, pipe):
        resp = asyncio_run(pipe.analyze(AnalyzeRequest(text="2 xorflaxen pods")))
        rows = pipe.runtime.con.execute("SELECT term, suggestions FROM unknown_terms").fetchall()
        assert rows, "unknown term should be logged"
        suggestions = json.loads(rows[0][1])
        assert isinstance(suggestions, list)

    def test_request_override_changes_result(self, pipe):
        r1 = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 cup flour")))
        r2 = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 cup flour",
                                                     options={"overrides": {"0": 174830}})))
        assert r1.ingredients[0].usda.fdc_id == 169761
        assert r2.ingredients[0].usda.fdc_id == 174830  # butter override

    def test_determinism_byte_identical(self, pipe):
        text = "2 tomatoes, chopped\n1 cup flour\n1/2 tsp salt\nserves 4"
        r1 = asyncio_run(pipe.analyze(AnalyzeRequest(text=text)))
        r2 = asyncio_run(pipe.analyze(AnalyzeRequest(text=text)))
        b1 = json.dumps(json.loads(r1.model_dump_json()), sort_keys=True).encode()
        b2 = json.dumps(json.loads(r2.model_dump_json()), sort_keys=True).encode()
        assert hashlib.sha256(b1).hexdigest() == hashlib.sha256(b2).hexdigest()

    def test_no_input_rejected(self, pipe):
        from nutrimap.models.schemas import ErrorCode
        with pytest.raises(Exception):
            asyncio_run(pipe.analyze(AnalyzeRequest(text=None, url=None, html=None)))

    def test_cup_ml_option(self, pipe):
        r = asyncio_run(pipe.analyze(AnalyzeRequest(
            text="1 cup milk", options={"cup_ml": 200})))
        ing = r.ingredients[0]
        assert ing.grams.value is not None

    def test_meta_versions(self, pipe):
        r = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 egg")))
        assert r.meta.fdc_release == "test-release"
        assert r.meta.lexicon_version
        assert r.meta.scoring_version
        assert r.meta.generated_at is None  # determinism by default

    def test_timestamp_opt_in(self, pipe):
        r = asyncio_run(pipe.analyze(AnalyzeRequest(text="1 egg", options={"include_timestamp": True})))
        assert r.meta.generated_at is not None


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)
