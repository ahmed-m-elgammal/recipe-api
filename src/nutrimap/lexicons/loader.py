"""Lexicon loading: YAML data files -> validated lookup structures.

All language knowledge lives in versioned YAML under ``lexicons/`` (spec: data, not code).
Adding a language = adding files. Fold-key collisions abort loading (DECISIONS A10).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from nutrimap.lang.normalize import assert_no_collisions, fold_key, tokenize_folded


@dataclass(frozen=True)
class UnitDef:
    name: str                 # canonical, e.g. "cup"
    dimension: str            # volume | mass | count | vague
    variants: tuple[str, ...] = ()
    ml: float | None = None   # volume default (overridable per request)
    grams: float | None = None  # mass conversion or count default
    vague: bool = False


@dataclass(frozen=True)
class FoodDef:
    name: str                 # entry name as written in recipes (any lang)
    canonical_en: str
    variants: tuple[str, ...] = ()
    default_state: str = "raw"
    pin_fdc_id: int | None = None
    pin_reason: str | None = None
    lang: str = "en"
    class_: str = "unknown"   # vegetable/dairy/meat/spice/...
    count_default_g: float | None = None  # e.g. egg 50g when no FDC portion fits
    prefer: tuple[str, ...] = ()          # default-variant keywords (tomato -> red ripe)


@dataclass(frozen=True)
class WordDef:
    text: str
    lang: str
    value: float | None = None     # numbers
    prep: str | None = None        # prep words
    state_hint: str | None = None  # e.g. frozen, canned
    kind: str = "stopword"         # stopword | nonfood | number | prep


@dataclass
class Lexicons:
    units: dict[str, UnitDef] = field(default_factory=dict)          # fold_key(variant|name) -> UnitDef
    unit_by_canonical: dict[str, UnitDef] = field(default_factory=dict)
    foods: dict[str, FoodDef] = field(default_factory=dict)          # fold_key -> FoodDef
    food_by_canonical: dict[str, FoodDef] = field(default_factory=dict)
    words: dict[str, WordDef] = field(default_factory=dict)          # fold_key -> WordDef
    nonfood_keys: frozenset[str] = frozenset()
    density: dict[str, dict] = field(default_factory=dict)           # canonical_en -> {"per_cup_g":..., ...}
    pins: dict[str, tuple[int, str]] = field(default_factory=dict)   # canonical_en -> (fdc_id, reason)
    version: str = ""
    compounds: tuple[str, ...] = ()                                  # multi-word names protected from "and"-split

    def lookup_unit(self, text: str) -> UnitDef | None:
        return self.units.get(fold_key(text))

    def lookup_food(self, text: str) -> FoodDef | None:
        return self.foods.get(fold_key(text))

    def lookup_word(self, text: str) -> WordDef | None:
        return self.words.get(fold_key(text))


_FILE_RE = re.compile(r"^(units|foods|prep|numbers|stopwords|nonfood|overrides)\.([a-z]+|translit|shared|manual)\.ya?ml$")


def load_lexicons(lexicon_dir: Path) -> Lexicons:
    lx = Lexicons()
    food_keys: dict[str, str] = {}  # fold_key -> canonical_en (for collision check)
    unit_keys: dict[str, str] = {}

    files = sorted(p for p in lexicon_dir.glob("*.yaml") if p.name != "density.yaml")
    for path in files:
        m = _FILE_RE.match(path.name)
        if not m:
            raise ValueError(f"unexpected lexicon file name: {path.name}")
        kind, lang = m.group(1), m.group(2)
        _kind_singular = {"numbers": "number", "prep": "prep", "stopwords": "stopword",
                          "nonfood": "nonfood", "overrides": "override"}
        kind = _kind_singular.get(kind, kind)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries = data.get("entries", [])
        for e in entries:
            if kind == "units":
                u = UnitDef(
                    name=e["name"],
                    dimension=e.get("dimension", "count"),
                    variants=tuple(e.get("variants", [])),
                    ml=e.get("ml"),
                    grams=e.get("grams"),
                    vague=bool(e.get("vague", e.get("dimension") == "vague")),
                )
                for surface in [u.name, *u.variants]:
                    k = fold_key(surface)
                    prev = unit_keys.get(k)
                    if prev is not None and prev != u.name:
                        raise ValueError(f"unit fold collision {surface!r}: {prev} vs {u.name}")
                    unit_keys[k] = u.name
                    lx.units[k] = u
                lx.unit_by_canonical[u.name] = u
            elif kind == "foods":
                f = FoodDef(
                    name=e["name"],
                    canonical_en=e["canonical_en"],
                    variants=tuple(e.get("variants", [])),
                    default_state=e.get("default_state", "raw"),
                    pin_fdc_id=e.get("pin", {}).get("fdc_id") if e.get("pin") else None,
                    pin_reason=e.get("pin", {}).get("reason") if e.get("pin") else None,
                    lang=lang,
                    class_=e.get("class", "unknown"),
                    count_default_g=e.get("count_default_g"),
                    prefer=tuple(e.get("prefer", [])),
                )
                for surface in [f.name, *f.variants]:
                    k = fold_key(surface)
                    prev = food_keys.get(k)
                    if prev is not None and prev != f.canonical_en:
                        raise ValueError(
                            f"food fold collision {surface!r}: {prev} vs {f.canonical_en}"
                        )
                    food_keys[k] = f.canonical_en
                    lx.foods[k] = f
                lx.food_by_canonical[f.canonical_en] = f
            else:  # prep | numbers | stopwords | nonfood | overrides
                if kind == "override":
                    canon = fold_key(e["canonical_en"])
                    lx.pins[canon] = (int(e["fdc_id"]), e.get("reason", "manual override"))
                elif kind == "nonfood":
                    for surface in [e if isinstance(e, str) else e["name"]]:
                        k = fold_key(surface)
                        lx.words[k] = WordDef(text=surface, lang=lang, kind="nonfood")
                elif kind == "stopword":
                    for surface in [e if isinstance(e, str) else e["name"]]:
                        lx.words[fold_key(surface)] = WordDef(text=surface, lang=lang, kind="stopword")
                else:  # prep | number
                    value = e.get("value")
                    prep = e.get("prep")
                    state = e.get("state_hint")
                    for surface in [e["name"], *e.get("variants", [])]:
                        lx.words[fold_key(surface)] = WordDef(
                            text=surface, lang=lang, value=value, prep=prep,
                            state_hint=state, kind=kind,
                        )

    lx.nonfood_keys = frozenset(k for k, w in lx.words.items() if w.kind == "nonfood")
    lx.compounds = tuple(
        sorted({f.canonical_en for f in lx.food_by_canonical.values() if " " in f.canonical_en})
    )
    lx.density = _load_density(lexicon_dir / "density.yaml")
    lx.version = _hash_lexicons(lexicon_dir)
    assert_no_collisions({k: f.canonical_en for k, f in lx.foods.items()})
    assert_no_collisions({k: u.name for k, u in lx.units.items()})
    return lx


def _load_density(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, dict] = {}
    for canon, d in (data.get("entries") or {}).items():
        out[fold_key(canon)] = {
            "canonical_en": canon,
            "per_cup_g": d.get("per_cup_g"),
            "per_tbsp_g": d.get("per_tbsp_g"),
            "per_item_g": d.get("per_item_g"),
            "item_name": d.get("item_name"),
            "source": d.get("source", "unspecified"),
        }
    return out


def _hash_lexicons(lexicon_dir: Path) -> str:
    """Content hash over all lexicon files (sorted) — this IS lexicon_version (A8)."""
    h = hashlib.sha256()
    for path in sorted(lexicon_dir.glob("*.yaml")):
        h.update(path.name.encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:12]
