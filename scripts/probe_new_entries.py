"""Probe newly added Arabic lexicon entries end-to-end and verify FDC matches.

Run: PYTHONPATH=src python3 scripts/probe_new_entries.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nutrimap.models.schemas import AnalyzeRequest  # noqa: E402
from nutrimap.pipeline import Pipeline  # noqa: E402

PROBES = [
    "1/2 كوب حليب مبخر",
    "1/2 كوب حليب مكثف محلى",
    "1 ملعقة صغيرة فانيليا",
    "2 كوب آيس كريم",
    "6 أكواب مرق لحم بقري",
    "6 أكواب مرق دجاج",
    "2 ملعقة كبيرة من الفلفل الحار المعلب",
    "1 بصلة صفراء مفرومة",
    "1 ملعقة صغيرة خردل ديجون",
    "1/2 كوب زيت سمسم",
    "1 ملعقة صغيرة خل ارز",
    "1 ملعقة كبيرة خل بلسميك",
    "1 ملعقة صغيرة كاري باودر",
    "10 حبات محار",
    "6 سمكات دينيس متوسطة",
    "100 جرام لوبيا بعين سودا مسلوقة",
    "1/2 كوب فول أخضر",
    "1 عود قرفة",
    "2 ورقة غار",
    "2 حبة هيل مفتوحة",
    "2 قرنفل",
    "1 ملعقة صغيرة كزبرة ناشفة",
    "1/2 ملعقة صغيرة فلفل حار مجفف",
    "1 ملعقة صغيرة بابريكا مدخنة",
    "1 حبة خس أمريكي",
    "1 حبة كيل",
    "1 حبة أفوكادو مكعبات",
    "1 ثمرة مانجو كبيرة",
    "1 ثمرة أناناس كاملة",
    "1 كوب توت مشكل",
    "1 خبز تورتيلا أصابع مقلية",
    "6 تورتيلا من الذرة",
    "1/2 كوب بسكويت اللوتس",
    "2 كيس شاي أسود",
    "عصير نص ليمونة",
    "ملح وفلفل",
    "1 2/5 كجم من اللحم بدون عظم",
    "1/2 ملعقة خميرة فورية",
    "1 ملعقة باكينج بودر",
    "طماطم شيري نصفين",
    "1/4 كوب شبت مفروم",
]


async def main() -> int:
    pipe = Pipeline(REPO / "data" / "index" / "nutrimap.sqlite", REPO / "lexicons",
                    REPO / "scoring" / "config.yaml", REPO / "data" / "probe.db")
    bad = 0
    for t in PROBES:
        r = await pipe.analyze(AnalyzeRequest(text=t))
        ing = r.ingredients[0]
        u = ing.usda
        desc = u.description if u else "-"
        conf = u.confidence if u else "-"
        flags = []
        if ing.parsed.parse_warnings:
            flags.extend(ing.parsed.parse_warnings)
        print(f"{t!r:42} -> {desc[:52]:<52} [{conf}] g={ing.grams.value} "
              f"b={ing.grams.basis} {' '.join(flags)}")
        if u is None:
            bad += 1
    print(f"\nunmatched: {bad}/{len(PROBES)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
