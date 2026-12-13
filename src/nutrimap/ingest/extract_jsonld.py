"""schema.org Recipe JSON-LD extraction — hand-rolled and tolerant (A4):
@graph, arrays, @type lists, missing contexts, malformed JSON (recorded + fallthrough).
"""
from __future__ import annotations

import json
import re
from typing import Any

from nutrimap.models.schemas import IngredientGroup, RecipeDoc, WarningCode

JSONLD_SCRIPT_RE = re.compile(
    r'<script[^>]*type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)


def _as_list(x: Any) -> list:
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _is_recipe(node: dict) -> bool:
    t = node.get("@type", node.get("@Type"))
    types = [str(t).lower() for t in _as_list(t)]
    return any("recipe" in tt for tt in types)


def _walk(node: Any, out: list[dict]) -> None:
    if isinstance(node, dict):
        if _is_recipe(node):
            out.append(node)
        for v in node.values():
            _walk(v, out)
    elif isinstance(node, list):
        for item in node:
            _walk(item, out)


def _collect_ingredients(node: dict) -> list[str]:
    items: list[str] = []
    for key in ("recipeIngredient", "recipeIngredients", "ingredients", "recipeInstructions"):
        if key == "recipeInstructions":
            continue  # instructions are not ingredient lines; too noisy
        raw = node.get(key)
        if isinstance(raw, str) and raw.strip():
            items.append(raw.strip())
        elif isinstance(raw, list):
            for x in raw:
                if isinstance(x, str) and x.strip():
                    items.append(x.strip())
                elif isinstance(x, dict) and isinstance(x.get("text"), str):
                    items.append(x["text"].strip())
    return items


def _node_score(node: dict) -> int:
    ing = _collect_ingredients(node)
    return len(ing)


def extract_jsonld(html: str, source_url: str | None = None) -> tuple[RecipeDoc | None, list[str]]:
    """Return (RecipeDoc|None, warnings as strings). Malformed JSON recorded, not fatal."""
    warnings: list[str] = []
    candidates: list[dict] = []
    malformed = 0
    for m in JSONLD_SCRIPT_RE.finditer(html):
        blob = m.group(1).strip()
        if not blob:
            continue
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            malformed += 1
            continue
        _walk(data, candidates)

    if not candidates:
        return None, (["W_JSONLD_MALFORMED"] if malformed else [])

    if malformed:
        warnings.append("W_JSONLD_MALFORMED")

    # multiple recipes (spec edge case): prefer name match on URL slug, else most ingredients
    chosen = candidates[0]
    if len(candidates) > 1:
        warnings.append("W_MULTIPLE_RECIPES")
        if source_url:
            slug_words = set(re.findall(r"[a-z0-9]+", source_url.lower()))
            best, best_score = None, -1
            for c in candidates:
                name = str(c.get("name", "")).lower()
                words = set(re.findall(r"[a-z0-9]+", name))
                s = len(words & slug_words) * 100 + _node_score(c)
                if s > best_score:
                    best, best_score = c, s
            chosen = best
        else:
            chosen = max(candidates, key=_node_score)

    lines = _collect_ingredients(chosen)
    if not lines:
        return None, warnings

    groups: list[IngredientGroup]
    if isinstance(chosen.get("recipeIngredientSections"), list):
        groups = [
            IngredientGroup(heading=str(s.get("name") or None) if isinstance(s, dict) else None,
                            lines=[str(x) for x in (s.get("recipeIngredient") or [])] if isinstance(s, dict) else [str(s)])
            for s in chosen["recipeIngredientSections"]
        ]
    else:
        groups = [IngredientGroup(heading=None, lines=lines)]

    nutrition = chosen.get("nutrition") or chosen.get("nutritions")
    site_nutrition = None
    if isinstance(nutrition, dict):
        site_nutrition = str(nutrition.get("calories") or "") or None

    yield_text = None
    y = chosen.get("recipeYield") or chosen.get("yield")
    if isinstance(y, list):
        y = " ".join(str(x) for x in y)
    yield_text = str(y) if y else None

    return RecipeDoc(
        title=str(chosen.get("name")) if chosen.get("name") else None,
        source_url=source_url,
        yield_text=yield_text,
        groups=groups,
        site_nutrition_raw=site_nutrition,
        extraction_method="json-ld",
        extraction_confidence=0.95,
        warnings=[],
    ), warnings
