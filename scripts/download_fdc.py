"""Download FDC bulk CSV archives (resumable, size-verified).

Usage:
  python scripts/download_fdc.py --out-dir data/raw/fdc/2026-10-29
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

FULL_ZIP = "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_csv_2026-10-29.zip"
FOUNDATION_ZIP = "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_csv_2026-10-29.zip"
UA = "NutriMapBot/1.0 (recipe nutrition research; contact: local)"


def download(client: httpx.Client, url: str, dest: Path) -> None:
    head = client.head(url)
    head.raise_for_status()
    total = int(head.headers.get("content-length", "0"))
    part = dest.with_suffix(dest.suffix + ".part")
    done = part.stat().st_size if part.exists() else 0
    if total and done >= total:
        part.rename(dest)
        print(f"  complete (cached): {dest.name} ({total:,} bytes)")
        return
    headers = {"Range": f"bytes={done}-"} if done else {}
    with client.stream("GET", url, headers=headers) as resp:
        if resp.status_code == 200 and done:
            done = 0  # server ignored range; restart
        resp.raise_for_status()
        mode = "ab" if done else "wb"
        with open(part, mode) as f:
            for chunk in resp.iter_bytes(1 << 20):
                f.write(chunk)
    size = part.stat().st_size
    if total and size != total:
        raise SystemExit(f"FATAL: size mismatch for {dest.name}: {size} != {total}. Re-run to resume.")
    part.rename(dest)
    print(f"  downloaded: {dest.name} ({size:,} bytes)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    a.out_dir.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": UA}) as client:
        download(client, FULL_ZIP, a.out_dir / "FoodData_Central_csv_2026-10-29.zip")
        download(client, FOUNDATION_ZIP, a.out_dir / "FoodData_Central_foundation_food_csv_2026-10-29.zip")
    print("DONE_OK")


if __name__ == "__main__":
    sys.exit(main())
