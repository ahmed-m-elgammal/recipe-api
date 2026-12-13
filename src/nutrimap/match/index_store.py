"""Read-only access to the built SQLite index: foods, nutrients, portions, FTS5 search."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


class IndexMissingError(RuntimeError):
    pass


@dataclass(frozen=True)
class IndexMeta:
    fdc_release: str
    index_hash: str
    schema_version: str
    food_count: int
    nutrient_map: dict[str, int]


@dataclass(frozen=True)
class FoodRow:
    fdc_id: int
    data_type: str
    description: str
    description_norm: str


class IndexStore:
    def __init__(self, path: Path) -> None:
        if not path.exists():
            raise IndexMissingError(f"index not found at {path}; run scripts/build_index.py")
        uri = f"file:{path}?mode=ro"
        self.con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self.con.execute("PRAGMA query_only=1")
        self.con.execute("PRAGMA mmap_size=268435456")
        self.con.row_factory = sqlite3.Row
        self._load_meta()

    def _load_meta(self) -> None:
        meta = {r["key"]: r["value"] for r in self.con.execute("SELECT key, value FROM meta")}
        if not meta:
            raise IndexMissingError("index has empty meta table (corrupt?)")
        raw_map = json.loads(meta.get("nutrient_map", "{}"))
        # accept both legacy {slot: id} and current {slot: [ids]}
        nutrient_map = {k: (v if isinstance(v, list) else [v]) for k, v in raw_map.items()}
        self.meta = IndexMeta(
            fdc_release=meta["fdc_release"],
            index_hash=meta["index_hash"],
            schema_version=meta.get("schema_version", "?"),
            food_count=int(meta.get("food_count", "0")),
            nutrient_map=nutrient_map,
        )

    # ---------------------------------------------------------------- queries

    def get_food(self, fdc_id: int) -> FoodRow | None:
        r = self.con.execute(
            "SELECT fdc_id, data_type, description, description_norm FROM foods WHERE fdc_id=?",
            (fdc_id,),
        ).fetchone()
        return FoodRow(**dict(r)) if r else None

    def get_nutrients(self, fdc_id: int) -> dict[str, float]:
        """slot -> amount (slots: kcal,kj,protein_g,...). Slots may have several ids
        (e.g. sugar 1063/2000); first row present wins deterministically."""
        out: dict[str, float] = {}
        inv: dict[int, str] = {}
        for slot, ids in self.meta.nutrient_map.items():
            for nid in ids:
                inv.setdefault(nid, slot)
        for r in self.con.execute(
            "SELECT nutrient_id, amount FROM food_nutrients WHERE fdc_id=?", (fdc_id,)
        ):
            slot = inv.get(r["nutrient_id"])
            if slot and slot not in out:
                out[slot] = r["amount"]
        return out

    @lru_cache(maxsize=16384)
    def get_portions(self, fdc_id: int) -> tuple[tuple[str, float, str], ...]:
        return tuple(
            (r["unit_name"], r["gram_weight"], r["label"] or "")
            for r in self.con.execute(
                "SELECT unit_name, gram_weight, label FROM portions WHERE fdc_id=? ORDER BY gram_weight",
                (fdc_id,),
            )
        )

    @lru_cache(maxsize=16384)
    def has_portions(self, fdc_id: int) -> bool:
        r = self.con.execute("SELECT 1 FROM portions WHERE fdc_id=? LIMIT 1", (fdc_id,)).fetchone()
        return r is not None

    def fts_search(self, tokens: list[str], limit: int = 200) -> list[FoodRow]:
        """BM25 search; OR-semantics so partial token hits still surface candidates."""
        toks = [t for t in tokens if len(t) >= 2 and t not in ("and", "or", "not")]
        if not toks:
            return []
        query = " OR ".join(f"{t}*" for t in toks)  # prefix match: tomato* -> tomatoes
        try:
            rows = self.con.execute(
                "SELECT f.fdc_id, f.data_type, f.description, f.description_norm "
                "FROM foods_fts JOIN foods f ON f.fdc_id = foods_fts.rowid "
                "WHERE foods_fts MATCH ? ORDER BY bm25(foods_fts) LIMIT ?",
                (query, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [FoodRow(**dict(r)) for r in rows]

    def fts_phrase(self, phrase_tokens: list[str], limit: int = 100) -> list[FoodRow]:
        """Exact token-sequence (phrase) search: guarantees subject-phrase entries
        surface even when the OR query floods with mixed dishes."""
        toks = [t for t in phrase_tokens if len(t) >= 2]
        if not toks:
            return []
        query = '"' + " ".join(toks) + '"'  # FTS5 phrase: exact token sequence
        try:
            rows = self.con.execute(
                "SELECT f.fdc_id, f.data_type, f.description, f.description_norm "
                "FROM foods_fts JOIN foods f ON f.fdc_id = foods_fts.rowid "
                "WHERE foods_fts MATCH ? ORDER BY bm25(foods_fts) LIMIT ?",
                (query, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [FoodRow(**dict(r)) for r in rows]

    def count_foods(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM foods").fetchone()[0]
