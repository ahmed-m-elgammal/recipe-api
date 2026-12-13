"""Deterministic USDA matching (M3): FTS5 retrieval -> rapidfuzz re-rank -> weighted
feature scorer -> confidence from margin over runner-up -> stable tie-breaking.

Ordering contract: candidates sorted by (-score, data_type_rank, fdc_id). Same input +
same index + same config = identical output (A8). Branded only via opt-in (D1).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from nutrimap.lexicons.loader import Lexicons
from nutrimap.match.index_store import FoodRow, IndexStore
from nutrimap.models.schemas import (
    AnalyzeOptions,
    MatchFeatureBreakdown,
    ParsedIngredient,
    UsdaAlternative,
    UsdaMatch,
)

DATA_TYPE_RANK = {"foundation": 0, "survey_fndds": 1, "sr_legacy": 2, "branded": 3}

_TOKEN_RE = re.compile(r"[a-z0-9]+")


_SUBJECT_SPLIT_RE = re.compile(r"[,;]")


def _head_tokens(description_norm: str) -> list[str]:
    """FDC head phrase = subject noun + first qualifier segment (up to 2 commas).
    'Beef, ground, 70% lean / patty, raw' -> ['beef','ground']."""
    parts = _SUBJECT_SPLIT_RE.split(description_norm, 2)
    out: list[str] = []
    for seg in parts[:2]:
        out.extend(_TOKEN_RE.findall(seg))
    return out


def stem(tok: str) -> str:
    """Light plural stem (tomatoes->tomato, berries->berry, cucumbers->cucumber)."""
    if len(tok) > 4 and tok.endswith("oes"):
        return tok[:-2]
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@dataclass
class ScoringConfig:
    scoring_version: str
    data_type_priors: dict[str, float]
    weights: dict[str, float]
    penalty_terms: list[str]
    term_penalty: float
    branded_without_brand: float
    min_score: float
    high_score: float
    high_margin: float
    medium_score: float
    medium_margin: float
    state_keywords: dict[str, list[str]]
    raw_text: str = ""
    _hash_cache: str | None = field(default=None, repr=False)

    @classmethod
    def load(cls, path: Path) -> "ScoringConfig":
        raw = path.read_text(encoding="utf-8")
        d = yaml.safe_load(raw)
        return cls(
            scoring_version=d["scoring_version"],
            data_type_priors=d["data_type_priors"],
            weights=d["weights"],
            penalty_terms=d["penalties"]["terms"],
            term_penalty=d["penalties"]["term_penalty"],
            branded_without_brand=d["penalties"]["branded_without_brand"],
            min_score=d["confidence"]["min_score"],
            high_score=d["confidence"]["high_score"],
            high_margin=d["confidence"]["high_margin"],
            medium_score=d["confidence"]["medium_score"],
            medium_margin=d["confidence"]["medium_margin"],
            state_keywords=d["state_keywords"],
            raw_text=raw,
        )

    @property
    def content_hash(self) -> str:
        if self._hash_cache is None:
            self._hash_cache = hashlib.sha256(self.raw_text.encode()).hexdigest()[:12]
        return self._hash_cache


class Matcher:
    def __init__(self, store: IndexStore, lexicons: Lexicons, cfg: ScoringConfig) -> None:
        self.store = store
        self.lx = lexicons
        self.cfg = cfg

    # ------------------------------------------------------------------ public

    def match(self, pi: ParsedIngredient, options: AnalyzeOptions) -> UsdaMatch | None:
        # 1) per-request override (spec resolution order #1)
        ov_fdc = self._request_override(pi, options)
        if ov_fdc is not None:
            food = self.store.get_food(ov_fdc)
            if food is None:
                return None  # caller turns this into E_OVERRIDE_INVALID
            return UsdaMatch(
                fdc_id=food.fdc_id, description=food.description, data_type=food.data_type,
                score=100.0, confidence="high", margin=100.0,
                reason=MatchFeatureBreakdown(token_recall=0, token_precision=0, order_bonus=0,
                                             data_type_prior=0, state_agreement=0, penalty=0,
                                             brevity=0, portion_bonus=0, synonym_bonus=0),
                alternatives=[], source="request_override",
            )

        if pi.name_canonical is None:
            return None

        # 2) lexicon pin / manual overrides (spec #2)
        pin = None
        fdef = self.lx.food_by_canonical.get(pi.name_canonical)
        if fdef is not None and fdef.pin_fdc_id:
            pin = fdef.pin_fdc_id
        elif pi.name_canonical in self.lx.pins:
            pin = self.lx.pins[pi.name_canonical][0]
        if pin is not None:
            food = self.store.get_food(pin)
            if food is not None:
                return UsdaMatch(
                    fdc_id=food.fdc_id, description=food.description, data_type=food.data_type,
                    score=100.0, confidence="high", margin=100.0,
                    reason=MatchFeatureBreakdown(token_recall=0, token_precision=0, order_bonus=0,
                                                 data_type_prior=0, state_agreement=0, penalty=0,
                                                 brevity=0, portion_bonus=0, synonym_bonus=0),
                    alternatives=[], source="lexicon_pin",
                )

        # 3) scored search
        min_score = options.match_min_score if options.match_min_score is not None else self.cfg.min_score
        candidates = self._candidates(pi, options)
        if not candidates:
            return None
        scored: list[tuple[float, MatchFeatureBreakdown, FoodRow]] = []
        for food in candidates:
            s, br = self._score(pi, food, options)
            if s >= min_score:
                scored.append((s, br, food))
        if not scored:
            return None
        scored.sort(key=lambda t: (-t[0], DATA_TYPE_RANK.get(t[2].data_type, 9), t[2].fdc_id))
        top_s, top_br, top = scored[0]
        margin = top_s - scored[1][0] if len(scored) > 1 else top_s
        confidence = self._confidence(top_s, margin)
        alts = [
            UsdaAlternative(fdc_id=f.fdc_id, description=f.description, data_type=f.data_type, score=round(s, 2))
            for s, _, f in scored[1:4]
        ]
        return UsdaMatch(
            fdc_id=top.fdc_id, description=top.description, data_type=top.data_type,
            score=round(top_s, 2), confidence=confidence, margin=round(margin, 2),
            reason=top_br, alternatives=alts, source="scored",
        )

    # ------------------------------------------------------------------ internals

    def _request_override(self, pi: ParsedIngredient, options: AnalyzeOptions) -> int | None:
        if str(pi.index) in options.overrides:
            return int(options.overrides[str(pi.index)])
        if pi.original in options.overrides:
            return int(options.overrides[pi.original])
        return None

    def _candidates(self, pi: ParsedIngredient, options: AnalyzeOptions) -> list[FoodRow]:
        query = pi.name_canonical or ""
        tokens = tokenize(query)
        rows = self.store.fts_search(tokens, limit=400)
        if tokens:
            for r in self.store.fts_phrase(tokens, limit=200):
                rows.append(r)
        seen = set()
        unique = []
        for r in rows:
            if options.allow_branded is False and r.data_type == "branded":
                continue
            if r.fdc_id not in seen:
                seen.add(r.fdc_id)
                unique.append(r)
        rows = unique
        rows.sort(key=lambda r: r.fdc_id)  # deterministic input order for fuzz
        # fuzz re-rank drops only junk; TIED candidates must all survive to the
        # feature scorer (token_set ties are ubiquitous for single-token queries).
        # Compare like-for-like stems as well as the legacy raw-vs-stemmed form:
        # plural canonicals ("cloves" -> stem "clove") died at this gate with zero
        # candidates (A31).
        q_norm = " ".join(tokens)
        q_stem = " ".join(stem(t) for t in tokens)
        ranked: list[tuple[float, int, FoodRow]] = []
        for r in rows:
            d_tokens = [stem(t) for t in tokenize(r.description_norm)]
            s = max(
                fuzz.token_set_ratio(q_norm, " ".join(d_tokens)),
                fuzz.token_set_ratio(q_stem, " ".join(d_tokens)),
            )
            ranked.append((s, r.fdc_id, r))
        ranked.sort(key=lambda t: (-t[0], t[1]))
        return [r for s, _, r in ranked if s >= 60]

    def _score(self, pi: ParsedIngredient, food: FoodRow, options: AnalyzeOptions) -> tuple[float, MatchFeatureBreakdown]:
        w = self.cfg.weights
        canonical_tokens = [stem(t) for t in tokenize(pi.name_canonical or "")]
        fdef = self.lx.food_by_canonical.get(pi.name_canonical or "")
        synonym = 0.0
        prefer = [stem(t) for t in (fdef.prefer if fdef else [])]
        # recipe name tokens refine the match ("chicken breast" vs "Chicken, back").
        # Non-Latin (Arabic) surface tokens can never appear in FDC English
        # descriptions — including them only dilutes token recall, so they are
        # filtered out deterministically (A32).
        extra_recipe = [
            stem(t) for t in pi.name_original_tokens
            if t.isascii() and stem(t) not in canonical_tokens
        ]
        q_set_extra = set(extra_recipe)
        q_tokens = canonical_tokens + prefer + extra_recipe
        d_tokens = [stem(t) for t in tokenize(food.description_norm)]
        q_set, d_set = set(q_tokens), set(d_tokens)
        overlap = q_set & d_set

        recall = len(overlap) / max(1, len(q_set))
        # precision over the head phrase: FDC category words ("Spices, basil") must
        # not dilute precision relative to short FNDDS names
        head = _head_tokens(food.description_norm)
        precision = len(overlap & set(head)) / max(1, len(set(head)))
        order = 0.0
        if overlap:
            positions = [d_tokens.index(t) for t in q_tokens if t in d_tokens]
            if positions == sorted(positions):
                order = 1.0

        fdef = self.lx.food_by_canonical.get(pi.name_canonical or "")

        # FDC descriptions lead with the subject food: "Salt, table", "Olive oil",
        # "Tomatoes, red, ripe..." -> prefix match is the strongest subject signal
        qc = [stem(t) for t in tokenize(pi.name_canonical or "")]
        prefix = 0.0
        if qc:
            if d_tokens[: len(qc)] == qc:
                prefix = 1.0
            elif set(qc) <= set(head) or (d_tokens and qc[0] == d_tokens[0]):
                prefix = 0.5

        # subject-word rule: FDC subject = tokens before the first comma.
        # exact subject == requested subject -> bonus; extra unrequested SUBJECT words
        # ("rice cake", "rice milk", "Chicken, back"?) are penalized, while extra
        # requested ones ("Chicken breast" when recipe says chicken breast) are not.
        q_subject = list(dict.fromkeys(qc + prefer + extra_recipe))
        subject = 0.0
        if d_tokens:
            # FDC head phrase = subject noun + first qualifier segment:
            #   "Beef, ground, 70%..." -> {beef, ground};  "Rice paper" -> {rice, paper}
            head = _head_tokens(food.description_norm)
            requested = set(q_subject)
            benign = {
                "table", "regular", "whole", "fresh", "small", "medium", "large", "nlea",
                "cheese", "spices", "seeds", "leaves", "dry", "dried", "cream", "fluid", "enriched", "unenriched",
            }
            extra_words = set(head) - requested - benign
            if set(canonical_tokens) <= set(head) and not extra_words:
                subject = 1.0     # head is exactly the requested subject (+ qualifiers)
            elif set(canonical_tokens) <= set(head) and extra_words <= requested:
                subject = 0.8     # requested tokens present, rest benign
            elif set(canonical_tokens) <= set(head):
                subject = -0.5    # unrequested subject extension (rice cake, rice milk)
            elif head and head[0] == qc[0] and qc:
                subject = 0.3     # subject noun matches, qualifiers differ

        # state agreement: compare desired state vs description keywords
        state_score = 0.0
        desired = pi.state
        kws = self.cfg.state_keywords
        d_lower = food.description_norm
        if desired == "cooked" and any(k in d_lower for k in kws["cooked"]):
            state_score = 1.0
        elif desired in ("canned", "dried", "frozen") and any(k in d_lower for k in kws[desired]):
            state_score = 1.0
        elif desired == "canned" and "can" in d_tokens:
            state_score = 1.0
        elif desired == "raw":
            # raw is the default; plain entries and explicit raw both agree
            state_score = 1.0 if not any(
                k in d_lower for k in kws["cooked"] + kws["canned"] + kws["dried"] + kws["frozen"]
            ) else 0.0
            if any(k in d_lower for k in kws["raw"]):
                state_score = 1.0

        penalty = 0.0
        # SR Legacy brand-chain entries carry ALL-CAPS names ("APPLEBEE'S, ...")
        if re.search(r"\b[A-Z]{4,}'?S?\b", food.description) and "NFS" not in food.description:
            penalty += self.cfg.term_penalty
        canon_lower = (pi.name_canonical or "").lower()
        for term in self.cfg.penalty_terms:
            # conditional: only penalize when the term is NOT part of the canonical
            # (e.g. "rice milk" vs rice, but "lemon juice"/"tomato sauce" are fine)
            if term in d_lower and term not in canon_lower:
                penalty += self.cfg.term_penalty
        if food.data_type == "branded" and not pi.package:
            penalty += self.cfg.branded_without_brand

        brevity = max(0.0, 1.0 - len(d_lower) / 90.0)
        # tiered portion availability: home-measure portions (cup/tbsp/count) beat
        # weight-only rows (e.g. "bunch 581g") for recipe use
        portion = 0.0
        for unit_name, _gw, label in list(self.store.get_portions(food.fdc_id))[:50]:
            blob = (unit_name + " " + label).lower()
            if any(h in blob for h in ("cup", "tablespoon", "tbsp", "teaspoon", "tsp",
                                       "medium", "large", "small", "regular", "clove",
                                       "slice", "piece", "stick", "sprig", "leaf", "yields")):
                portion = 1.0
                break
            portion = max(portion, 0.3)

        prior = self.cfg.data_type_priors.get(food.data_type, 0.0)

        score = (
            w["token_recall"] * recall
            + w["token_precision"] * precision
            + w["order_bonus"] * order
            + w["synonym_bonus"] * (synonym if subject >= 0.5 else 0.0)
            + w.get("prefix_bonus", 0.0) * prefix
            + w.get("subject_bonus", 10.0) * subject
            + w["state_agreement"] * state_score
            + w["brevity"] * brevity
            + w["portion_bonus"] * portion
            + prior
            + penalty
        )
        score = max(0.0, min(100.0, score))
        syn_effective = synonym if subject >= 0.5 else 0.0
        br = MatchFeatureBreakdown(
            token_recall=round(recall, 3), token_precision=round(precision, 3),
            order_bonus=round(order, 3), data_type_prior=prior,
            state_agreement=round(state_score, 3), penalty=penalty,
            brevity=round(brevity, 3), portion_bonus=round(portion, 3),
            synonym_bonus=round(syn_effective, 3), prefix_bonus=round(prefix, 3),
            subject_bonus=round(subject, 3),
        )
        return score, br

    def _confidence(self, score: float, margin: float) -> str:
        c = self.cfg
        if score >= c.high_score and margin >= c.high_margin:
            return "high"
        if score >= c.medium_score and margin >= c.medium_margin:
            return "medium"
        return "low"

    def suggest(self, unknown_text: str, options: AnalyzeOptions, limit: int = 3) -> list[UsdaAlternative]:
        """Auto-suggest for unknown terms (D7): deterministic scored hints, never auto-adopted."""
        tokens = tokenize(fold_key(unknown_text))
        rows = self.store.fts_search(tokens, limit=100)
        rows = [r for r in rows if options.allow_branded or r.data_type != "branded"]
        q = " ".join(tokenize(unknown_text))
        ranked: list[tuple[float, int, FoodRow]] = []
        for r in sorted(rows, key=lambda r: r.fdc_id):
            s = fuzz.token_set_ratio(q, r.description_norm)
            ranked.append((s, r.fdc_id, r))
        ranked.sort(key=lambda t: (-t[0], t[1]))
        return [
            UsdaAlternative(fdc_id=r.fdc_id, description=r.description, data_type=r.data_type, score=round(s, 2))
            for s, _, r in ranked[:limit]
        ]


from nutrimap.lang.normalize import fold_key  # noqa: E402  (kept last to avoid cycle)
