"""API e2e: auth, rate limiting, health, analyze over ASGI transport."""
from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

import httpx
import pytest

from nutrimap.api.app import create_app


@pytest.fixture()
def api_env(test_index, tmp_path):
    keys = tmp_path / "api_keys.json"
    app = create_app(
        index_path=test_index,
        lexicon_dir=Path(__file__).resolve().parents[1] / "lexicons",
        scoring_path=Path(__file__).resolve().parents[1] / "scoring" / "config.yaml",
        runtime_db=tmp_path / "runtime.db",
        keys_path=keys,
        cors_origins=["https://example.org"],
    )
    raw = "nmk_" + secrets.token_urlsafe(20)
    keys.write_text(json.dumps([
        {"key_sha256": hashlib.sha256(raw.encode()).hexdigest(), "label": "t1", "rpm": 1000, "enabled": True},
    ]))
    raw_small = "nmk_" + secrets.token_urlsafe(20)
    keys.write_text(json.dumps([
        {"key_sha256": hashlib.sha256(raw.encode()).hexdigest(), "label": "t1", "rpm": 1000, "enabled": True},
        {"key_sha256": hashlib.sha256(raw_small.encode()).hexdigest(), "label": "t2", "rpm": 1, "enabled": True},
    ]))
    return app, raw, raw_small


class TestAPI:
    async def test_health_public(self, api_env):
        app, raw, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/v1/health")
            assert r.status_code == 200
            assert r.json()["fdc_release"] == "test-release"

    async def test_401_without_key(self, api_env):
        app, _, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/recipes/analyze", json={"text": "1 egg"})
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "E_UNAUTHORIZED"

    async def test_analyze_with_key(self, api_env):
        app, raw, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/recipes/analyze", json={"text": "2 tomatoes\nserves 2"},
                             headers={"X-API-Key": raw})
            assert r.status_code == 200
            body = r.json()
            assert body["recipe"]["servings_used"] == 2
            assert body["ingredients"][0]["canonical_name"] == "tomato"
            assert body["per_serving"]["nutrients"]["kcal"] is not None

    async def test_bearer_auth(self, api_env):
        app, raw, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/recipes/analyze", json={"text": "1 egg"},
                             headers={"Authorization": f"Bearer {raw}"})
            assert r.status_code == 200

    async def test_rate_limit_429(self, api_env):
        app, _, raw_small = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r1 = await c.post("/v1/recipes/analyze", json={"text": "1 egg"}, headers={"X-API-Key": raw_small})
            r2 = await c.post("/v1/recipes/analyze", json={"text": "1 egg"}, headers={"X-API-Key": raw_small})
            assert r1.status_code == 200
            assert r2.status_code == 429
            assert r2.json()["error"]["code"] == "E_RATE_LIMITED"

    async def test_422_on_bad_request(self, api_env):
        app, raw, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/recipes/analyze", json={"text": None, "url": None},
                             headers={"X-API-Key": raw})
            assert r.status_code == 422
            assert r.json()["error"]["code"] == "E_BAD_REQUEST"

    async def test_unknown_terms_endpoint(self, api_env):
        app, raw, _ = api_env
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            await c.post("/v1/recipes/analyze", json={"text": "2 xorflaxen pods"}, headers={"X-API-Key": raw})
            r = await c.get("/v1/unknown-terms", headers={"X-API-Key": raw})
            assert r.status_code == 200
            assert any(t["term"] for t in r.json()["terms"])
