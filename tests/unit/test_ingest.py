"""M4: SSRF validation, fetcher (mock transport), JSON-LD extraction, servings parsing."""
from __future__ import annotations

import pytest

from nutrimap.ingest.ssrf import SSRFBlocked, validate_ip, validate_url
from nutrimap.ingest.extract_jsonld import extract_jsonld
from nutrimap.ingest.extract_dom import parse_servings, extract_dom


class TestSSRF:
    def test_private_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                   "172.16.0.9", "100.64.0.1", "::1", "fe80::1"):
            with pytest.raises(SSRFBlocked):
                validate_ip(ip)

    def test_public_ok(self):
        validate_ip("104.18.32.7")
        validate_ip("2606:4700::6810:2003")

    def test_scheme_block(self):
        with pytest.raises(SSRFBlocked):
            validate_url("ftp://example.com/x")
        with pytest.raises(SSRFBlocked):
            validate_url("file:///etc/passwd")

    def test_userinfo_block(self):
        with pytest.raises(SSRFBlocked):
            validate_url("https://user:pass@example.com/")

    def test_localhost_name_block(self):
        with pytest.raises(SSRFBlocked):
            validate_url("http://localhost:8000/")
        with pytest.raises(SSRFBlocked):
            validate_url("http://foo.internal/")

    def test_dns_failure(self):
        with pytest.raises(SSRFBlocked):
            validate_url("http://this-domain-definitely-does-not-exist-zzz.example/")


PAGE_JSONLD = """<!doctype html><html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[{"@type":"WebPage","name":"x"},
{"@type":"Recipe","name":"Shakshuka","recipeYield":"serves 4-6",
 "recipeIngredient":["2 tbsp olive oil","3 tomatoes, chopped","6 eggs"],
 "nutrition":{"calories":"250 kcal"}}]}
</script></head><body></body></html>"""

PAGE_JSONLD_MALFORMED = """<html><head>
<script type="application/ld+json">{"@type":"Recipe","name":"broken", "recipeIngredient":["x"],,,}
</script></head></html>"""

PAGE_NO_RECIPE = "<html><head><title>News</title></head><body><p>hello</p></body></html>"

PAGE_MICRODATA = """<html><body itemscope itemtype="https://schema.org/Recipe">
<h1 itemprop="name">Salad</h1>
<ul><li itemprop="recipeIngredient">2 cups lettuce</li>
<li itemprop="recipeIngredient">1 cucumber</li></ul></body></html>"""


class TestJSONLD:
    def test_graph_and_types(self):
        doc, warns = extract_jsonld(PAGE_JSONLD, "https://example.com/shakshuka")
        assert doc is not None
        assert doc.title == "Shakshuka"
        lines = sum(len(g.lines) for g in doc.groups)
        assert lines == 3
        assert doc.yield_text == "serves 4-6"
        assert doc.site_nutrition_raw == "250 kcal"

    def test_malformed_recorded_not_fatal(self):
        doc, warns = extract_jsonld(PAGE_JSONLD_MALFORMED, None)
        assert doc is None
        assert "W_JSONLD_MALFORMED" in warns

    def test_no_recipe(self):
        doc, warns = extract_jsonld(PAGE_NO_RECIPE, None)
        assert doc is None and warns == []


class TestServings:
    def test_serves_range(self):
        assert parse_servings("serves 4-6") == (4.0, 6.0)

    def test_makes(self):
        assert parse_servings("Makes 12 bars") == (12.0, 12.0)

    def test_servings_word(self):
        assert parse_servings("4 servings") == (4.0, 4.0)

    def test_arabic(self):
        assert parse_servings("يكفي 4 أشخاص") == (4.0, 4.0)
        assert parse_servings("6 حصص") == (6.0, 6.0)

    def test_none(self):
        assert parse_servings("yummy recipe") == (None, None)


class TestDOM:
    def test_heading_list(self):
        html = """<html><body><h2>Ingredients</h2>
        <ul><li>2 cups flour</li><li>1 egg</li></ul></body></html>"""
        doc = extract_dom(html, None)
        assert doc is not None
        assert doc.extraction_method == "dom-heuristic"
        assert doc.extraction_confidence < 0.5
        assert sum(len(g.lines) for g in doc.groups) == 2

    def test_arabic_heading(self):
        html = """<html><body><h2>المقادير</h2>
        <ul><li>كوب أرز</li><li>فص ثوم</li></ul></body></html>"""
        doc = extract_dom(html, None)
        assert doc is not None and sum(len(g.lines) for g in doc.groups) == 2
