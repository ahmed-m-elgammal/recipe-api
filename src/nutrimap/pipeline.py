"""Pipeline orchestration: input -> extraction -> parse -> match -> grams -> nutrition.

Every stage's inputs/outputs are recorded for auditability; response is deterministic
given (input, fdc_release, lexicon_version, scoring_version, package versions).
"""
from __future__ import annotations

import json
import re
import time
from importlib import metadata as importlib_metadata
from pathlib import Path

from nutrimap.grams.resolver import GramsResolver
from nutrimap.ingest.extract_dom import extract_dom, extract_microdata, extract_scrapers
from nutrimap.ingest.extract_jsonld import extract_jsonld
from nutrimap.ingest.fetcher import FetchError, Fetcher, RuntimeDB
from nutrimap.lang.detect import detect_language
from nutrimap.lexicons.loader import Lexicons, load_lexicons
from nutrimap.match.index_store import IndexMissingError, IndexStore
from nutrimap.match.scorer import Matcher, ScoringConfig
from nutrimap.models.schemas import (
    AnalyzeOptions,
    AnalyzeRequest,
    AnalyzeResponse,
    ConfidenceBlock,
    ErrorCode,
    GramsResult,
    IngredientGroup,
    IngredientResult,
    MetaBlock,
    Nutrients,
    RecipeDoc,
    TotalsBlock,
    UsdaMatch,
    WarningCode,
)
from nutrimap.nutrition.calc import (
    nutrients_for,
    overall_confidence,
    parse_site_kcal,
    per_serving_of,
    sanity_checks,
    totals_of,
)
from nutrimap.parse.grammar import IngredientParser, parse_groups

PINNED_PACKAGES = ["nutrimap", "pydantic", "httpx", "rapidfuzz", "recipe-scrapers",
                   "extruct", "selectolax", "PyYAML", "orjson", "fastapi"]

AR_LINE_RE = re.compile(r"[\u0600-\u06ff]")


class Pipeline:
    def __init__(self, index_path: Path, lexicon_dir: Path, scoring_path: Path,
                 runtime_db_path: Path) -> None:
        self.store = IndexStore(index_path)
        self.lexicons: Lexicons = load_lexicons(lexicon_dir)
        self.scoring = ScoringConfig.load(scoring_path)
        self.matcher = Matcher(self.store, self.lexicons, self.scoring)
        self.grams_resolver = GramsResolver(self.store, self.lexicons, self.matcher)
        self.parser = IngredientParser(self.lexicons)
        self.runtime = RuntimeDB(runtime_db_path)
        self.fetcher = Fetcher(self.runtime)
        self.package_versions = {}
        for pkg in PINNED_PACKAGES:
            try:
                self.package_versions[pkg] = importlib_metadata.version(pkg)
            except importlib_metadata.PackageNotFoundError:
                self.package_versions[pkg] = "unknown"

    # ------------------------------------------------------------------ public

    async def analyze(self, req: AnalyzeRequest) -> AnalyzeResponse:
        doc, attempts, doc_warnings, site_kcal, site_servings = await self._extract(req)

        # servings resolution (request > extraction > yield text)
        servings_min, servings_max, servings_warning = self._resolve_servings(doc, req)
        if doc.servings_min is None and doc.yield_text:
            lo, hi = self._servings_from_text(doc.yield_text)
            doc.servings_min = doc.servings_min or lo
            doc.servings_max = doc.servings_max or hi

        # parse
        parsed = self.parser.parse_recipe(doc)

        # match + grams + nutrition
        ingredients: list[IngredientResult] = []
        for pi in parsed:
            ings_warnings: list[WarningCode] = []
            match: UsdaMatch | None = None
            if pi.nonfood:
                grams = GramsResult(basis="none")
                nutrients = Nutrients()
                included = False
            else:
                match = self.matcher.match(pi, req.options)
                if match is None and pi.name_canonical is None and not pi.vague:
                    self._log_unknown(pi, req.options)
                grams, g_warns = self.grams_resolver.resolve(pi, match, req.options)
                ings_warnings.extend(g_warns)
                nutrients = nutrients_for(self.store, match, grams, ings_warnings)
                included = self._included(pi, req.options, grams)
            if pi.vague and pi.excluded_reason and not req.options.include_vague:
                included = False
            if pi.optional and not req.options.include_optional:
                included = False
                ings_warnings.append(WarningCode.W_OPTIONAL_EXCLUDED)
            elif pi.optional and req.options.include_optional:
                ings_warnings.append(WarningCode.W_OPTIONAL_INCLUDED)
            ingredients.append(IngredientResult(
                index=pi.index, group=pi.group, original=pi.original, lang=pi.lang,
                parsed=pi, canonical_name=pi.name_canonical, usda=match,
                grams=grams, nutrients=nutrients, included_in_totals=included,
                warnings=_sort_warnings(ings_warnings),
            ))

        totals = totals_of(ingredients)
        matched_count = sum(1 for i in ingredients if i.usda is not None)
        per_serving = None
        ps_warnings: list[WarningCode] = []
        servings_val = _midpoint(servings_min, servings_max)
        if servings_val is None:
            ps_warnings.append(WarningCode.W_SERVINGS_MISSING)
        elif servings_val <= 0:
            raise ValueError(ErrorCode.E_SERVINGS_INVALID.value)
        else:
            per_serving = TotalsBlock(nutrients=per_serving_of(totals, servings_val),
                                      ingredient_count=len(ingredients), matched_count=matched_count)
        ps_warnings.extend(sanity_checks(ingredients, totals,
                                         per_serving.nutrients if per_serving else None,
                                         site_kcal, site_servings))
        conf = overall_confidence(ingredients)

        all_warnings = _sort_warnings(doc_warnings + ps_warnings)
        if servings_min is not None and servings_max is not None and servings_min != servings_max:
            all_warnings.append(WarningCode.W_SERVINGS_PARSED_RANGE)
        all_warnings = _sort_warnings(all_warnings)

        return AnalyzeResponse(
            recipe={
                "title": doc.title,
                "source_url": doc.source_url,
                "servings_min": servings_min,
                "servings_max": servings_max,
                "servings_used": servings_val,
                "yield_text": doc.yield_text,
            },
            ingredients=ingredients,
            totals=TotalsBlock(nutrients=totals, ingredient_count=len(ingredients),
                               matched_count=matched_count),
            per_serving=per_serving,
            overall_confidence=conf,
            warnings=all_warnings,
            meta=MetaBlock(
                fdc_release=self.store.meta.fdc_release,
                index_hash=self.store.meta.index_hash,
                lexicon_version=self.lexicons.version,
                scoring_version=self.scoring.content_hash,
                package_versions=self.package_versions,
                extraction_method=doc.extraction_method,
                extraction_confidence=doc.extraction_confidence,
                extraction_attempts=attempts,
                generated_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if req.options.include_timestamp else None,
            ),
        )

    # ------------------------------------------------------------------ internals

    async def _extract(self, req: AnalyzeRequest) -> tuple[RecipeDoc, list[dict], list[WarningCode], float | None, float | None]:
        attempts: list[dict] = []
        warnings: list[WarningCode] = []

        if req.text:
            from nutrimap.ingest.extract_dom import parse_servings
            raw_lines = [ln.strip() for ln in req.text.splitlines() if ln.strip()]
            lines: list[str] = []
            title: str | None = None
            serv_lo: float | None = None
            serv_hi: float | None = None
            for i, ln in enumerate(raw_lines):
                lo, hi = parse_servings(ln)
                if lo is not None and (i == 0 or len(ln) < 80):
                    if serv_lo is None:
                        serv_lo, serv_hi = lo, hi
                    remaining = re.sub(
                        r"\(\s*(?:serves|servings?|yield|makes)[^)]*\)|"
                        r"(?:serves|servings?|yield[s]?|makes)\s*[:=]?\s*\d+(\s*[-–]\s*\d+)?|"
                        r"\d+\s*(?:servings?|portions?|حصص|حصة|أشخاص|شخص)|"
                        r"(?:يكفي|تكفي|لعدد)\s*\d+\s*\S*",
                        " ", ln, flags=re.IGNORECASE,
                    )
                    remaining = re.sub(r"[\(\)\[\]:-]+$", "", remaining).strip(" -–—(")
                    if remaining and len(remaining) <= 60:
                        title = title or remaining
                    continue
                lines.append(ln)
            doc = RecipeDoc(
                title=title, servings_min=serv_lo, servings_max=serv_hi,
                groups=parse_groups(lines), extraction_method="text",
                extraction_confidence=1.0,
            )
            return doc, [{"method": "text", "ok": True}], warnings, None, None

        if req.html:
            html, source = req.html, None
        else:
            try:
                page = await self.fetcher.fetch(req.url)
                html, source = page.text, page.final_url
                # NOTE: from_cache is runtime state, NOT a function of (input, data
                # version) — including it broke the byte-identical contract (A33).
                # Cache provenance stays in the runtime DB / operator logs only.
                attempts.append({"method": "fetch", "ok": True})
            except FetchError as e:
                attempts.append({"method": "fetch", "ok": False, "code": e.code})
                raise ValueError(e.code) from e

        from nutrimap.ingest.extract_jsonld import extract_jsonld as _jsonld

        chain = [
            ("json-ld", lambda: _jsonld(html, source)),
            ("recipe-scrapers", lambda: (extract_scrapers(html, source), [])),
            ("microdata/rdfa", lambda: (extract_microdata(html, source), [])),
            ("dom-heuristic", lambda: (extract_dom(html, source), [])),
        ]
        if req.options.render:
            attempts.append({"method": "playwright", "ok": False,
                             "code": "E_JS_REQUIRED", "note": "render fallback not installed (D5)"})

        doc: RecipeDoc | None = None
        for name, fn in chain:
            try:
                result, extra_w = fn()
            except Exception as e:  # extraction must never take the API down
                attempts.append({"method": name, "ok": False, "error": str(e)[:200]})
                continue
            attempts.append({"method": name, "ok": result is not None,
                             "n_ingredients": sum(len(g.lines) for g in result.groups) if result else 0})
            for w in extra_w:
                try:
                    warnings.append(WarningCode(w))
                except ValueError:
                    pass
            if result is not None and sum(len(g.lines) for g in result.groups) > 0:
                doc = result
                break

        if doc is None:
            raise ValueError(ErrorCode.E_NO_INGREDIENTS.value)
        if req.options.render:
            doc.warnings.append(WarningCode.W_EXTRACTION_LOW_CONFIDENCE)

        site_kcal, is_kj = parse_site_kcal(doc.site_nutrition_raw)
        site_servings = _midpoint(doc.servings_min, doc.servings_max)
        return doc, attempts, warnings, site_kcal, site_servings

    def _resolve_servings(self, doc: RecipeDoc, req: AnalyzeRequest) -> tuple[float | None, float | None, WarningCode | None]:
        if req.servings:
            return req.servings, req.servings, None
        lo, hi = doc.servings_min, doc.servings_max
        if lo is None and doc.yield_text:
            lo, hi = self._servings_from_text(doc.yield_text)
        if lo is not None and hi is not None and hi < lo:
            lo, hi = hi, lo
        return lo, hi, None

    def _servings_from_text(self, text: str) -> tuple[float | None, float | None]:
        from nutrimap.ingest.extract_dom import parse_servings
        return parse_servings(text)

    def _included(self, pi, options: AnalyzeOptions, grams: GramsResult) -> bool:
        if pi.nonfood:
            return False
        if pi.vague and pi.excluded_reason and not options.include_vague:
            return False
        if grams.value is None and grams.basis == "none":
            return False
        return True

    def _log_unknown(self, pi, options: AnalyzeOptions) -> None:
        term = " ".join(pi.name_original_tokens) or pi.original[:80]
        lang = detect_language(term, lang_hint=options.lang_hint)
        suggestions = self.matcher.suggest(term, options, limit=3)
        sug_json = json.dumps([s.model_dump() for s in suggestions], ensure_ascii=False)
        row = self.runtime.con.execute(
            "SELECT count FROM unknown_terms WHERE term=? AND lang=?", (term, lang)
        ).fetchone()
        if row:
            self.runtime.con.execute(
                "UPDATE unknown_terms SET count=?, last_seen=?, suggestions=? WHERE term=? AND lang=?",
                (row[0] + 1, time.time(), sug_json, term, lang),
            )
        else:
            self.runtime.con.execute(
                "INSERT INTO unknown_terms VALUES (?,?,?,?,?)", (term, lang, 1, time.time(), sug_json)
            )
        self.runtime.con.commit()


def _midpoint(lo: float | None, hi: float | None) -> float | None:
    if lo is None:
        return None
    if hi is None or hi == lo:
        return lo
    return (lo + hi) / 2.0


def _sort_warnings(ws: list[WarningCode]) -> list[WarningCode]:
    return sorted(set(ws), key=lambda w: w.value)
