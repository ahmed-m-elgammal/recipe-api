"""FastAPI application: public-service shape (D6/A18) — API keys (sha256-hashed,
X-API-Key or Bearer), per-key token-bucket rate limits, CORS, stable error codes.
/v1/health is unauthenticated; everything else requires a valid key.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from pathlib import Path

import orjson
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from nutrimap.models.schemas import ApiError, ApiErrorBody, ErrorCode
from nutrimap.pipeline import Pipeline


def _json_response(payload, status_code: int = 200) -> Response:
    return Response(
        content=orjson.dumps(payload, option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS),
        status_code=status_code,
        media_type="application/json",
    )


def error_response(code: ErrorCode, message: str, status_code: int,
                   details: dict | None = None) -> Response:
    body = ApiError(
        error=ApiErrorBody(code=code, message=message, details=details),
        request_id=uuid.uuid4().hex[:16],
    )
    return _json_response(json.loads(body.model_dump_json()), status_code)


class KeyStore:
    """data/api_keys.json: [{"key_sha256": ..., "label": ..., "rpm": 60, "enabled": true}]"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._mtime = 0.0
        self._keys: dict[str, dict] = {}

    def _reload(self) -> None:
        if not self.path.exists():
            self._keys = {}
            return
        mtime = self.path.stat().st_mtime
        if mtime != self._mtime:
            data = json.loads(self.path.read_text(encoding="utf-8") or "[]")
            self._keys = {d["key_sha256"]: d for d in data}
            self._mtime = mtime

    def check(self, raw_key: str) -> tuple[bool, dict | None, ErrorCode | None]:
        self._reload()
        h = hashlib.sha256(raw_key.encode()).hexdigest()
        rec = self._keys.get(h)
        if rec is None:
            return False, None, ErrorCode.E_UNAUTHORIZED
        if not rec.get("enabled", True):
            return False, rec, ErrorCode.E_FORBIDDEN
        return True, rec, None


class RateLimiter:
    """Per-key token bucket (rpm). Single-replica in-process (A18)."""

    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = asyncio.Lock()

    async def allow(self, key_hash: str, rpm: int) -> bool:
        async with self._lock:
            now = time.monotonic()
            tokens, last = self._buckets.get(key_hash, (float(rpm), now))
            tokens = min(float(rpm), tokens + (now - last) * (rpm / 60.0))
            if tokens < 1.0:
                self._buckets[key_hash] = (tokens, now)
                return False
            self._buckets[key_hash] = (tokens - 1.0, now)
            return True


def create_app(
    index_path: Path = Path("data/index/nutrimap.sqlite"),
    lexicon_dir: Path = Path("lexicons"),
    scoring_path: Path = Path("scoring/config.yaml"),
    runtime_db: Path = Path("data/runtime.db"),
    keys_path: Path = Path("data/api_keys.json"),
    cors_origins: list[str] | None = None,
) -> FastAPI:
    pipeline = Pipeline(index_path, lexicon_dir, scoring_path, runtime_db)
    keystore = KeyStore(keys_path)
    limiter = RateLimiter()

    app = FastAPI(
        title="nutrimap",
        version="0.1.0",
        description="Deterministic recipe -> USDA FDC nutrition mapper. No LLM, no external AI calls.",
    )
    if cors_origins:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["X-API-Key", "Authorization", "Content-Type"],
        )

    PUBLIC_PATHS = {"/v1/health", "/", "/docs", "/openapi.json"}

    @app.middleware("http")
    async def auth_and_ratelimit(request: Request, call_next):
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        raw = request.headers.get("X-API-Key") or ""
        auth = request.headers.get("Authorization") or ""
        if not raw and auth.startswith("Bearer "):
            raw = auth[7:].strip()
        if not raw:
            return error_response(ErrorCode.E_UNAUTHORIZED,
                                  "missing API key (X-API-Key or Bearer)", 401)
        ok, rec, code = keystore.check(raw)
        if not ok:
            return error_response(code, "invalid or disabled API key", 401 if code == ErrorCode.E_UNAUTHORIZED else 403)
        key_hash = hashlib.sha256(raw.encode()).hexdigest()
        rpm = int(rec.get("rpm", 60))
        if not await limiter.allow(key_hash, rpm):
            return error_response(ErrorCode.E_RATE_LIMITED,
                                  f"rate limit exceeded ({rpm} req/min)", 429,
                                  {"rpm": rpm})
        return await call_next(request)

    @app.exception_handler(ValidationError)
    async def validation_handler(request: Request, exc: ValidationError):
        return error_response(ErrorCode.E_BAD_REQUEST, "invalid request body", 422,
                              {"errors": json.loads(exc.json())})

    @app.exception_handler(ValueError)
    async def value_handler(request: Request, exc: ValueError):
        # pipeline raises stable error codes as ValueError(str(code))
        code_str = str(exc)
        try:
            code = ErrorCode(code_str)
        except ValueError:
            code = ErrorCode.E_INTERNAL
        status = {
            ErrorCode.E_NO_INPUT: 422, ErrorCode.E_MULTIPLE_INPUTS: 422,
            ErrorCode.E_NO_INGREDIENTS: 422, ErrorCode.E_NOT_RECIPE: 422,
            ErrorCode.E_SERVINGS_INVALID: 422,
        }.get(code, 502)
        return error_response(code, code.value.replace("_", " ").lower(), status)

    @app.exception_handler(IndexMissingError)
    async def index_handler(request: Request, exc: IndexMissingError):
        return error_response(ErrorCode.E_INDEX_MISSING, str(exc), 503)

    @app.get("/")
    async def root():
        return {"service": "nutrimap", "docs": "/docs"}

    @app.get("/v1/health")
    async def health():
        return {
            "status": "ok",
            "fdc_release": pipeline.store.meta.fdc_release,
            "index_hash": pipeline.store.meta.index_hash,
            "food_count": pipeline.store.meta.food_count,
            "nutrient_map": pipeline.store.meta.nutrient_map,
            "lexicon_version": pipeline.lexicons.version,
            "scoring_version": pipeline.scoring.content_hash,
            "package_versions": pipeline.package_versions,
        }

    @app.get("/v1/unknown-terms")
    async def unknown_terms(limit: int = 100, since_version: str | None = None):
        rows = pipeline.runtime.con.execute(
            "SELECT term, lang, count, suggestions FROM unknown_terms ORDER BY count DESC, term LIMIT ?",
            (min(limit, 500),),
        ).fetchall()
        return {
            "terms": [
                {
                    "term": r[0], "lang": r[1], "count": r[2],
                    "suggestions": json.loads(r[3]) if r[3] else [],
                }
                for r in rows
            ],
            "lexicon_version": pipeline.lexicons.version,
        }

    @app.post("/v1/recipes/analyze")
    async def analyze(request: Request):
        try:
            raw = await request.body()
            if len(raw) > 5_000_000:
                return error_response(ErrorCode.E_BAD_REQUEST, "request body too large", 413)
            req = AnalyzeRequest.model_validate_json(raw)
        except ValidationError as e:
            return error_response(ErrorCode.E_BAD_REQUEST, "invalid request body", 422,
                                  {"errors": json.loads(e.json())})
        try:
            resp = await pipeline.analyze(req)
        except ValueError as e:
            return await value_handler(request, e)
        except Exception as e:  # noqa: BLE001
            return error_response(ErrorCode.E_INTERNAL, f"{type(e).__name__}: {e}"[:300], 500)
        return _json_response(json.loads(resp.model_dump_json()))

    return app


from nutrimap.match.index_store import IndexMissingError  # noqa: E402
from nutrimap.models.schemas import AnalyzeRequest  # noqa: E402


def main() -> None:  # pragma: no cover
    import os
    import uvicorn

    cors = os.getenv("NUTRIMAP_CORS_ORIGINS", "").split(",") if os.getenv("NUTRIMAP_CORS_ORIGINS") else None
    cors = [o.strip() for o in cors if o.strip()] if cors else None
    app = create_app(
        index_path=Path(os.getenv("NUTRIMAP_INDEX", "data/index/nutrimap.sqlite")),
        lexicon_dir=Path(os.getenv("NUTRIMAP_LEXICONS", "lexicons")),
        scoring_path=Path(os.getenv("NUTRIMAP_SCORING", "scoring/config.yaml")),
        runtime_db=Path(os.getenv("NUTRIMAP_RUNTIME_DB", "data/runtime.db")),
        keys_path=Path(os.getenv("NUTRIMAP_KEYS", "data/api_keys.json")),
        cors_origins=cors,
    )
    uvicorn.run(app, host=os.getenv("NUTRIMAP_HOST", "0.0.0.0"),
                port=int(os.getenv("NUTRIMAP_PORT", "8000")))


if __name__ == "__main__":
    main()
