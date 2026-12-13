"""Create an API key (D6/A18): writes sha256 hash + label + rpm into data/api_keys.json.

Usage: python scripts/create_api_key.py --label "dev-laptop" --rpm 60
The raw key is printed ONCE and never stored.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--rpm", type=int, default=60)
    ap.add_argument("--keys-file", type=Path, default=Path("data/api_keys.json"))
    a = ap.parse_args()

    raw = "nmk_" + secrets.token_urlsafe(30)
    h = hashlib.sha256(raw.encode()).hexdigest()
    a.keys_file.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(a.keys_file.read_text(encoding="utf-8")) if a.keys_file.exists() else []
    data.append({"key_sha256": h, "label": a.label, "rpm": a.rpm, "enabled": True})
    a.keys_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"key for {a.label!r} (rpm={a.rpm}):")
    print(raw)
    print("(stored hashed only; save it now — it cannot be recovered)")


if __name__ == "__main__":
    sys.exit(main())
