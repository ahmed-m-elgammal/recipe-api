"""Collect a deterministic random sample of recipe URLs from fatafeat.com.

Usage: python scripts/fatafeat_sample.py [--per-category 2] [--out data/fatafeat_urls.json]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import OrderedDict

import httpx

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"

CATEGORIES = OrderedDict([
    ("main",      "https://www.fatafeat.com/recipes-list/110-طبق-رئيسي"),
    ("desserts",  "https://www.fatafeat.com/recipes-list/117-حلويات"),
    ("salads",    "https://www.fatafeat.com/recipes-list/207246-سلطة"),
    ("seafood",   "https://www.fatafeat.com/recipes-list/207110-ماكولات-بحرية"),
    ("breakfast", "https://www.fatafeat.com/recipes-list/134-فطور"),
    ("vegetarian","https://www.fatafeat.com/recipes-list/207098-وصفات-نباتية"),
])

RECIPE_RE = re.compile(r'href="((?:https://www\.fatafeat\.com)?/recipe/\d+/[^"#?]+)"')


def fetch(client: httpx.Client, url: str) -> str:
    r = client.get(url, headers={"User-Agent": UA}, follow_redirects=True, timeout=30)
    r.raise_for_status()
    return r.text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-category", type=int, default=2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="data/fatafeat_urls.json")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    sample: dict[str, list[dict]] = {}
    with httpx.Client() as client:
        for cat, list_url in CATEGORIES.items():
            try:
                html = fetch(client, list_url)
            except Exception as e:
                print(f"[warn] {cat}: {e}", file=sys.stderr)
                sample[cat] = []
                continue
            paths = sorted(set(RECIPE_RE.findall(html)))
            urls = [p if p.startswith("http") else f"https://www.fatafeat.com{p}" for p in paths]
            picked = rng.sample(urls, min(args.per_category, len(urls)))
            sample[cat] = [{"url": u, "pool_size": len(urls)} for u in picked]
            print(f"{cat}: {len(urls)} recipes in pool -> picked {len(picked)}")

    flat = [dict(item, category=cat) for cat, items in sample.items() for item in items]
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(flat, f, ensure_ascii=False, indent=2)
    print(f"total: {len(flat)} -> {args.out}")


if __name__ == "__main__":
    main()
