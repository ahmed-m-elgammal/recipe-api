"""recipe-scrapers (offline scrape_html) + extruct microdata/RDFa + DOM heuristic +
yield/servings parsing. Order per A4; every attempt is recorded."""
from __future__ import annotations

import re

from nutrimap.models.schemas import IngredientGroup, RecipeDoc, WarningCode

SERVINGS_RE = re.compile(
    r"(?:serves|servings?|yield|makes|serving size)\s*[:=]?\s*(\d+)\s*(?:-|to|–)\s*(\d+)?"
    r"|(?:serves|makes|yield[s]?)\s*[:=]?\s*(\d+)"
    r"|(\d+)\s*(?:servings?|portions?)",
    re.IGNORECASE,
)
AR_SERVINGS_RE = re.compile(
    r"(?:يكفي|تكفي|لعدد|لـ)\s*(\d+)\s*(?:\S*)?"
    r"|(\d+)\s*(?:حصة|حصص|أشخاص|شخص|حصّة)",
)
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
             "واحد": 1, "اثنين": 2, "اثنان": 2, "ثلاثة": 3, "ثلاث": 3, "أربع": 4, "اربع": 4,
             "خمسة": 5, "خمس": 5, "ستة": 6, "ست": 6, "سبعة": 7, "ثمانية": 8, "تسعة": 9, "عشرة": 10}


def parse_servings(text: str | None) -> tuple[float | None, float | None]:
    """Parse servings from a yield string like 'serves 4-6' / 'makes 12' / 'يكفي 4 أشخاص'."""
    if not text:
        return None, None
    m = SERVINGS_RE.search(text)
    if m:
        if m.group(1):
            lo = float(m.group(1))
            hi = float(m.group(2)) if m.group(2) else lo
            return lo, hi
        v = m.group(3) or m.group(4)
        if v:
            return float(v), float(v)
    m = AR_SERVINGS_RE.search(text)
    if m:
        v = m.group(1) or m.group(2)
        if v and v.isdigit():
            return float(v), float(v)
    for w, val in NUM_WORDS.items():
        m = re.search(rf"(?:serves|serving|يكفي|لعدد|حصة|حصص)\s+(\w*\s)?{w}\b", text, re.IGNORECASE)
        if m:
            return float(val), float(val)
    return None, None


def extract_scrapers(html: str, source_url: str | None) -> RecipeDoc | None:
    try:
        from recipe_scrapers import scrape_html
        from recipe_scrapers._exceptions import NoSchemaFoundInWildError, WebsiteNotImplementedError
    except Exception:
        return None
    try:
        scraper = scrape_html(html=html, org_url=source_url or "https://unknown.source",
                              online=False, supported_only=False)
    except Exception:
        return None
    try:
        ingredients = [str(x) for x in (scraper.ingredients() or [])]
    except Exception:
        ingredients = []
    if not ingredients:
        return None
    title = None
    try:
        title = scraper.title()
    except Exception:
        pass
    yields = None
    try:
        yields = scraper.yields()
    except Exception:
        pass
    site_nutrition = None
    try:
        n = scraper.nutrients()
        if n and getattr(n, "calories", None):
            site_nutrition = str(n.calories)
    except Exception:
        pass
    lo, hi = parse_servings(yields)
    return RecipeDoc(
        title=title, source_url=source_url, servings_min=lo, servings_max=hi,
        yield_text=yields, groups=[IngredientGroup(heading=None, lines=ingredients)],
        site_nutrition_raw=site_nutrition, extraction_method="recipe-scrapers",
        extraction_confidence=0.9, warnings=[],
    )


def extract_microdata(html: str, source_url: str | None) -> RecipeDoc | None:
    try:
        import extruct
    except Exception:
        return None
    try:
        data = extruct.decode(html, syntaxes=["microdata", "rdfa"], errors="ignore")
    except Exception:
        return None
    cands: list[dict] = []
    for block in data if isinstance(data, list) else [data]:
        for key in ("items", "Application/ld+json"):
            items = block.get(key, []) if isinstance(block, dict) else []
            stack = list(items)
            while stack:
                it = stack.pop()
                if not isinstance(it, dict):
                    continue
                t = str(it.get("type", "")).lower()
                if "recipe" in t:
                    cands.append(it)
                stack.extend(it.get("children", []) or [])
    if not cands:
        return None
    node = max(cands, key=lambda n: len(n.get("properties", {}).get("recipeIngredient", []) or []))
    props = node.get("properties", {})
    lines = []
    for x in props.get("recipeIngredient", []) or []:
        if isinstance(x, str):
            lines.append(x.strip())
        elif isinstance(x, dict) and isinstance(x.get("value"), str):
            lines.append(x["value"].strip())
    if not lines:
        return None
    title = props.get("name")
    title = title[0] if isinstance(title, list) and title else title
    y = props.get("recipeYield")
    y = y[0] if isinstance(y, list) and y else y
    y = y.get("value") if isinstance(y, dict) else y
    lo, hi = parse_servings(str(y) if y else None)
    nut = props.get("nutrition")
    site = None
    if isinstance(nut, list) and nut and isinstance(nut[0], dict):
        cal = nut[0].get("properties", {}).get("calories")
        site = str(cal[0]) if isinstance(cal, list) and cal else None
    return RecipeDoc(
        title=str(title) if title else None, source_url=source_url,
        servings_min=lo, servings_max=hi, yield_text=str(y) if y else None,
        groups=[IngredientGroup(heading=None, lines=lines)],
        site_nutrition_raw=site, extraction_method="microdata/rdfa",
        extraction_confidence=0.8, warnings=[],
    )


DOM_HEADINGS = re.compile(
    r"^\s*(ingredients?|for the ([\w\s]{1,40})|المكونات|المقادير|مكونات|المرقبة|للحشوة|للتزيين)\s*:?\s*$",
    re.IGNORECASE,
)


def extract_dom(html: str, source_url: str | None) -> RecipeDoc | None:
    """Heuristic DOM extraction (low confidence, flagged) — EN/AR ingredient headings."""
    try:
        from selectolax.lexbor import LexborHTMLParser
        TreeParser = LexborHTMLParser
    except Exception:
        from selectolax.parser import HTMLParser as TreeParser
    try:
        tree = TreeParser(html)
    except Exception:
        return None

    lines: list[str] = []
    headings = tree.css("h1, h2, h3, h4, strong, b, .ingredients-title, [class*=ingredient] h2")
    for h in headings:
        text = (h.text() or "").strip()
        if not text or len(text) > 60:
            continue
        if DOM_HEADINGS.match(text):
            # walk forward through siblings (lexbor API: node.next)
            cur = getattr(h, "next", None)
            hops = 0
            while cur is not None and hops < 8:
                try:
                    tag = cur.tag
                except Exception:
                    tag = None
                if tag in ("ul", "ol"):
                    for li in cur.css("li"):
                        t = (li.text() or "").strip()
                        if t and len(t) < 200:
                            lines.append(t)
                    break
                cur = getattr(cur, "next", None)
                hops += 1
        if lines:
            break

    if not lines:
        # fallback: any ul/ol inside an element whose class mentions ingredient
        for ul in tree.css("[class*=ingredient] ul, [class*=ingredient] ol"):
            for li in ul.css("li"):
                t = (li.text() or "").strip()
                if t and len(t) < 200 and len(t.split()) <= 15:
                    lines.append(t)
            if lines:
                break
    if not lines:
        return None

    title = None
    h1 = tree.css_first("h1") or tree.css_first("title")
    if h1 is not None:
        title = (h1.text() or "").strip() or None
    og = tree.css_first('meta[property="og:title"]')
    if og is not None and not title:
        title = og.attributes.get("content")

    body_text = re.sub(r"\s+", " ", tree.body.text(separator=" ") if tree.body else "")
    lo, hi = parse_servings(body_text[:4000])

    return RecipeDoc(
        title=title, source_url=source_url, servings_min=lo, servings_max=hi,
        groups=[IngredientGroup(heading=None, lines=lines[:40])],
        extraction_method="dom-heuristic", extraction_confidence=0.4,
        warnings=[WarningCode.W_EXTRACTION_LOW_CONFIDENCE],
    )
