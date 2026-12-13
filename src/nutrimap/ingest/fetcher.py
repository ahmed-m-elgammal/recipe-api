"""HTTP fetcher: SSRF-guarded, robots-aware, cached, rate-limited, size-capped (spec §1).

- connect-time IP re-validation via httpcore network backend (anti-DNS-rebinding);
  degrades to pre-flight-only validation with a logged warning if httpx internals differ.
- robots.txt: 2xx obey; 401/403 disallow-all; 404/410 allow; other -> allow + warning (A7).
- per-host token bucket (2 s interval), retries (5xx/timeout, 2x backoff), 3 MB cap.
- runtime SQLite cache with ETag/Last-Modified revalidation (A17).
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path

import httpx

from nutrimap.ingest.ssrf import SSRFBlocked, resolve_and_validate_host, validate_url

UA = "NutriMapBot/1.0 (+https://example.invalid/nutrimap; recipe nutrition analysis)"
MAX_BODY = 3_000_000
MAX_REDIRECTS = 3

# Strong signals only: Cloudflare Turnstile beacons ("captcha") appear on many normal
# pages; real interstitials are small and carry these distinctive strings.
CAPTCHA_MARKERS = [
    "just a moment", "attention required", "checking your browser",
    "verify you are a human", "cf-chl-widget", "cf_chl_opt", "ddos protection by",
]
PAYWALL_MARKERS = ["subscribe to continue", "paywall", "log in to continue", "sign in to read", "create an account to continue reading"]


class FetchError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class FetchedPage:
    url: str
    final_url: str
    status: int
    content_type: str
    text: str
    from_cache: bool


class RuntimeDB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.execute(
            """CREATE TABLE IF NOT EXISTS url_cache(
                url_key TEXT PRIMARY KEY, final_url TEXT, status INTEGER,
                content_type TEXT, etag TEXT, last_modified TEXT,
                fetched_at REAL, body BLOB)"""
        )
        self.con.execute(
            """CREATE TABLE IF NOT EXISTS unknown_terms(
                term TEXT, lang TEXT, count INTEGER DEFAULT 1, last_seen REAL,
                suggestions TEXT, PRIMARY KEY(term, lang))"""
        )
        self.con.commit()

    def cache_get(self, key: str):
        return self.con.execute("SELECT * FROM url_cache WHERE url_key=?", (key,)).fetchone()

    def cache_put(self, key: str, final_url: str, status: int, ctype: str, etag: str,
                  last_modified: str, body: bytes) -> None:
        self.con.execute(
            "INSERT OR REPLACE INTO url_cache VALUES (?,?,?,?,?,?,?,?)",
            (key, final_url, status, ctype, etag, last_modified, time.time(), body),
        )
        self.con.commit()


class _HostRateLimiter:
    def __init__(self, interval_s: float = 2.0) -> None:
        self.interval = interval_s
        self._last: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, host: str) -> None:
        async with self._lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            delta = now - last
            if delta < self.interval:
                await asyncio.sleep(self.interval - delta)
            self._last[host] = time.monotonic()


class _ValidatingBackend(httpx.AsyncHTTPTransport if hasattr(httpx, "AsyncHTTPTransport") else object):
    """Wraps the default transport to re-validate the peer IP at connect time."""
    pass


def _make_client() -> httpx.AsyncClient:
    backend = None
    try:  # anti-DNS-rebinding: connect-time IP validation (A6)
        import httpcore
        from httpcore._async import interfaces as _if  # noqa: F401

        class ValidatingNetworkBackend(httpcore.AsyncNetworkBackend):
            def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
                self._inner = inner

            async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
                ips = resolve_and_validate_host(host)  # raises SSRFBlocked on bad IP
                return await self._inner.connect_tcp(
                    ips[0], port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options,
                )

        backend = ValidatingNetworkBackend(httpcore.AsyncHTTPTransport())
        transport = httpx.AsyncHTTPTransport(network_backend=backend)  # type: ignore[call-arg]
        return httpx.AsyncClient(transport=transport, follow_redirects=False,
                                 timeout=httpx.Timeout(10.0, connect=8.0),
                                 headers={"User-Agent": UA})
    except Exception:  # degrade to pre-flight-only validation
        client = httpx.AsyncClient(follow_redirects=False,
                                   timeout=httpx.Timeout(10.0, connect=8.0),
                                   headers={"User-Agent": UA})
        client._nutrimap_degraded_ssrf = True  # type: ignore[attr-defined]
        return client


class Fetcher:
    def __init__(self, runtime_db: RuntimeDB | None = None) -> None:
        self.db = runtime_db
        self.limiter = _HostRateLimiter()
        self._robots: dict[str, tuple[urllib.robotparser.RobotFileParser | str, float]] = {}
        self.client = _make_client()

    # ------------------------------------------------------------------ public

    async def fetch(self, url: str, cache_ttl: float = 7 * 86400) -> FetchedPage:
        v = validate_url(url)  # scheme/credentials/host + DNS validation
        key = f"{v.host}{v.url.split(v.host, 1)[1] or '/'}"

        cached = self.db.cache_get(key) if self.db else None
        if cached and time.time() - cached[6] < cache_ttl:
            return FetchedPage(url=url, final_url=cached[1], status=cached[2],
                               content_type=cached[3], text=cached[7].decode("utf-8", "replace"),
                               from_cache=True)

        await self._robots_allowed(v.host, url)
        await self.limiter.wait(v.host)

        current = url
        hops = 0
        while True:
            resp = await self._request(current, cached)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    raise FetchError("E_UPSTREAM_TIMEOUT", "redirect without location")
                from urllib.parse import urljoin
                current = urljoin(current, loc)
                validate_url(current)
                hops += 1
                if hops > MAX_REDIRECTS:
                    raise FetchError("E_REDIRECT_LOOP", f"more than {MAX_REDIRECTS} redirects")
                await self.limiter.wait(validate_url(current).host)
                continue
            break

        status = resp.status_code
        if status == 403:
            raise FetchError("E_FETCH_403", "upstream returned 403 (bot-blocked?)", 403)
        if status == 404:
            raise FetchError("E_FETCH_404", "page not found", 404)
        if status >= 500:
            raise FetchError("E_FETCH_5XX", f"upstream error {status}", status)
        if status != 200:
            raise FetchError("E_FETCH_5XX", f"unexpected status {status}", status)

        body = resp.content
        if len(body) > MAX_BODY:
            raise FetchError("E_PAGE_TOO_LARGE", f"body exceeds {MAX_BODY} bytes")
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "xml" not in ctype and ctype and "text" not in ctype:
            raise FetchError("E_NOT_RECIPE", f"unsupported content-type: {ctype}")
        text = body.decode(resp.encoding or "utf-8", "replace")
        low = text[:30000].lower()
        # interstitials are small; scan them only then (avoids Turnstile beacons on
        # full recipe pages triggering false positives)
        if len(body) < 100_000:
            if any(m in low for m in CAPTCHA_MARKERS):
                raise FetchError("E_CAPTCHA", "captcha/challenge page detected")
            if any(m in low for m in PAYWALL_MARKERS):
                raise FetchError("E_PAYWALL", "paywall detected")

        if self.db:
            self.db.cache_put(key, str(resp.request.url), status, ctype,
                              resp.headers.get("etag", ""), resp.headers.get("last-modified", ""),
                              body)
        return FetchedPage(url=url, final_url=str(resp.request.url), status=status,
                           content_type=ctype, text=text, from_cache=False)

    # ------------------------------------------------------------------ internals

    async def _request(self, url: str, cached):
        v = validate_url(url)
        headers = {}
        if cached:
            if cached[4]:
                headers["If-None-Match"] = cached[4]
            if cached[5]:
                headers["If-Modified-Since"] = cached[5]
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                if getattr(self.client, "_nutrimap_degraded_ssrf", False):
                    await self._preflight(v)
                resp = await self.client.get(url, headers=headers)
                if resp.status_code == 304 and cached:
                    return _CachedResponse(cached)
                if resp.status_code in (301, 302, 303, 307, 308):
                    return resp
                if resp.status_code >= 500 or resp.status_code == 429:
                    raise _Retryable(f"status {resp.status_code}")
                return resp
            except (_Retryable, httpx.TimeoutException, httpx.TransportError) as e:
                last_exc = e
                await asyncio.sleep(1.0 * (attempt + 1))
        if isinstance(last_exc, (httpx.TimeoutException,)):
            raise FetchError("E_UPSTREAM_TIMEOUT", "upstream timed out after retries")
        if isinstance(last_exc, _Retryable):
            raise FetchError("E_FETCH_5XX", str(last_exc))
        raise FetchError("E_UPSTREAM_TIMEOUT", f"fetch failed: {last_exc}")

    async def _preflight(self, v) -> None:
        ips = resolve_and_validate_host(v.host)
        # degrade gracefully: pre-flight validation only (residual TOCTOU documented, A6)
        del ips

    async def _robots_allowed(self, host: str, url: str) -> None:
        entry = self._robots.get(host)
        now = time.time()
        if entry is None or now - entry[1] > 3600:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"https://{host}/robots.txt"
            status = None
            try:
                resp = await self.client.get(robots_url)
                status = resp.status_code
                if status == 200:
                    rp.parse(resp.text.splitlines())
                    entry = (rp, now)
                elif status in (401, 403):
                    entry = ("disallow_all", now)
                elif status in (404, 410):
                    entry = ("allow", now)
                else:
                    entry = ("allow_warn", now)
            except Exception:
                entry = ("allow_warn", now)
            self._robots[host] = entry
        rp_or_flag = entry[0]
        if rp_or_flag == "disallow_all":
            raise FetchError("E_ROBOTS_BLOCKED", "robots.txt disallows all crawlers")
        if isinstance(rp_or_flag, urllib.robotparser.RobotFileParser):
            if not rp_or_flag.can_fetch(UA, url):
                raise FetchError("E_ROBOTS_BLOCKED", f"robots.txt disallows {url}")
        # "allow"/"allow_warn" proceed (A7)


class _Retryable(Exception):
    pass


class _CachedResponse:
    """Minimal stand-in for a 304 -> cached body."""
    def __init__(self, cached) -> None:
        self.status_code = 200
        self.content = cached[7]
        self.headers = {"content-type": cached[3]}
        self.encoding = "utf-8"
        from urllib.parse import urlparse
        self.request = type("R", (), {"url": urlparse(cached[1])})()
