"""Shared test fixtures: a tiny deterministic index (30 foods with hand-written
nutrients/portions in FDC-like shape) so matcher/grams/API tests run offline."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nutrimap.lexicons.loader import load_lexicons  # noqa: E402
from nutrimap.match.index_store import IndexStore  # noqa: E402
from nutrimap.match.scorer import Matcher, ScoringConfig  # noqa: E402
from nutrimap.parse.grammar import IngredientParser  # noqa: E402


# fdc_id, data_type, description, nutrients {slot: per100g}, portions [(unit,label,g)]
TEST_FOODS = [
    (171287, "sr_legacy", "Egg, whole, raw, fresh",
     {"kcal": 143, "protein_g": 12.6, "carbs_g": 0.72, "fat_g": 9.51, "fiber_g": 0, "sugar_g": 0.37, "sat_fat_g": 3.04, "sodium_mg": 142, "kj": 598},
     [("undetermined", 38.0, "small"), ("undetermined", 44.0, "medium"), ("undetermined", 50.0, "large"), ("undetermined", 50.0, "1 egg")]),
    (170457, "sr_legacy", "Tomatoes, red, ripe, raw, year round average",
     {"kcal": 18, "protein_g": 0.88, "carbs_g": 3.89, "fat_g": 0.2, "fiber_g": 1.2, "sugar_g": 2.63, "sat_fat_g": 0.028, "sodium_mg": 5, "kj": 74},
     [("undetermined", 123.0, "medium whole"), ("undetermined", 180.0, "cup, chopped or sliced")]),
    (170456, "sr_legacy", "Tomatoes, green, raw",
     {"kcal": 23, "protein_g": 1.2, "carbs_g": 5.1, "fat_g": 0.21, "fiber_g": 1.1, "sugar_g": 3.0, "sat_fat_g": 0.03, "sodium_mg": 6, "kj": 95},
     [("undetermined", 123.0, "medium whole")]),
    (169761, "sr_legacy", "Wheat flour, white, all-purpose, unenriched",
     {"kcal": 364, "protein_g": 10.33, "carbs_g": 76.31, "fat_g": 0.98, "fiber_g": 2.7, "sugar_g": 0.27, "sat_fat_g": 0.16, "sodium_mg": 2, "kj": 1524},
     [("undetermined", 125.0, "cup")]),
    (174830, "sr_legacy", "Butter, without salt",
     {"kcal": 717, "protein_g": 0.85, "carbs_g": 0.06, "fat_g": 81.11, "fiber_g": 0, "sugar_g": 0.06, "sat_fat_g": 51.37, "sodium_mg": 11, "kj": 3000},
     [("undetermined", 14.2, "tablespoon"), ("undetermined", 227.0, "cup")]),
    (171413, "sr_legacy", "Oil, olive, salad or cooking",
     {"kcal": 884, "protein_g": 0, "carbs_g": 0, "fat_g": 100, "fiber_g": 0, "sugar_g": 0, "sat_fat_g": 13.81, "sodium_mg": 2, "kj": 3699},
     [("undetermined", 13.5, "tablespoon"), ("undetermined", 216.0, "cup")]),
    (171286, "sr_legacy", "Garlic, raw",
     {"kcal": 149, "protein_g": 6.36, "carbs_g": 33.06, "fat_g": 0.5, "fiber_g": 2.1, "sugar_g": 1.0, "sat_fat_g": 0.09, "sodium_mg": 17, "kj": 623},
     [("undetermined", 3.0, "clove")]),
    (170108, "sr_legacy", "Milk, whole, 3.25% milkfat, with added vitamin D",
     {"kcal": 60, "protein_g": 3.15, "carbs_g": 4.8, "fat_g": 3.25, "fiber_g": 0, "sugar_g": 5.05, "sat_fat_g": 1.87, "sodium_mg": 43, "kj": 251},
     [("undetermined", 244.0, "cup")]),
    (1001, "survey_fndds", "Rice, white, cooked", {"kcal": 130, "protein_g": 2.7, "carbs_g": 28, "fat_g": 0.3, "fiber_g": 0.4, "sugar_g": 0.05, "sat_fat_g": 0.08, "sodium_mg": 1, "kj": 544},
     [("undetermined", 158.0, "cup")]),
    (2001, "foundation", "Spinach, raw", {"kcal": 23, "protein_g": 2.86, "carbs_g": 3.63, "fat_g": 0.39, "fiber_g": 2.2, "sugar_g": 0.42, "sat_fat_g": 0.06, "sodium_mg": 79, "kj": 97},
     [("undetermined", 30.0, "cup")]),
    (3001, "sr_legacy", "Salt, table", {"kcal": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0, "fiber_g": 0, "sugar_g": 0, "sat_fat_g": 0, "sodium_mg": 38758, "kj": 0},
     [("undetermined", 6.0, "teaspoon")]),
    (4001, "sr_legacy", "Sugar, granulated", {"kcal": 387, "protein_g": 0, "carbs_g": 100, "fat_g": 0, "fiber_g": 0, "sugar_g": 100, "sat_fat_g": 0, "sodium_mg": 0, "kj": 1618},
     [("undetermined", 200.0, "cup")]),
    (5001, "sr_legacy", "Honey", {"kcal": 304, "protein_g": 0.3, "carbs_g": 82.4, "fat_g": 0, "fiber_g": 0.2, "sugar_g": 82.12, "sat_fat_g": 0, "sodium_mg": 4, "kj": 1272},
     [("undetermined", 21.0, "tablespoon")]),
    (167747, "sr_legacy", "Lemon juice, raw", {"kcal": 22, "protein_g": 0.35, "carbs_g": 6.9, "fat_g": 0.24, "fiber_g": 0.3, "sugar_g": 2.5, "sat_fat_g": 0.03, "sodium_mg": 1, "kj": 92},
     [("undetermined", 15.0, "tablespoon")]),
    (9001, "sr_legacy", "Imitation cheese", {"kcal": 100, "protein_g": 5, "carbs_g": 10, "fat_g": 5, "fiber_g": 0, "sugar_g": 1, "sat_fat_g": 3, "sodium_mg": 300, "kj": 418}, []),
    # plural-description row: canonical "cloves" stems to "clove" — the candidate
    # fuzz gate must still pass it (A31 regression seed)
    (179998, "sr_legacy", "Spices, cloves, ground", {"kcal": 397, "protein_g": 6.02, "carbs_g": 27.03, "fat_g": 20.07, "fiber_g": 33.0, "sugar_g": 2.61, "sat_fat_g": 5.44, "sodium_mg": 243, "kj": 1657},
     [("undetermined", 2.1, "teaspoon")]),
    (179997, "sr_legacy", "Leavening agents, baking powder, double-acting, straight phosphate", {"kcal": 53, "protein_g": 0, "carbs_g": 27.7, "fat_g": 0, "fiber_g": 0.2, "sugar_g": 0, "sat_fat_g": 0, "sodium_mg": 10657, "kj": 221},
     [("undetermined", 4.6, "teaspoon"), ("undetermined", 12.0, "cup")]),
    # competing distractor: "Baking ..." shares the head noun but is the wrong food;
    # the leavening/agents prefer keywords must keep the true entry on top
    (179996, "sr_legacy", "Baking chocolate, unsweetened, squares", {"kcal": 537, "protein_g": 8.13, "carbs_g": 45.84, "fat_g": 37.14, "fiber_g": 14.2, "sugar_g": 20.57, "sat_fat_g": 22.27, "sodium_mg": 24, "kj": 2236},
     [("undetermined", 28.0, "square")]),
]


@pytest.fixture(scope="session")
def test_index(tmp_path_factory) -> Path:
    """Build a tiny FTS5 index in tmp from TEST_FOODS."""
    path = tmp_path_factory.mktemp("idx") / "test_index.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE foods(fdc_id INTEGER PRIMARY KEY, data_type TEXT, description TEXT,
            description_norm TEXT, category TEXT);
        CREATE TABLE food_nutrients(fdc_id INTEGER, nutrient_id INTEGER, amount REAL,
            PRIMARY KEY(fdc_id, nutrient_id)) WITHOUT ROWID;
        CREATE TABLE nutrient_map(slot TEXT PRIMARY KEY, nutrient_id TEXT);
        CREATE TABLE measure_units(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE portions(fdc_id INTEGER, unit_name TEXT, gram_weight REAL, label TEXT);
        CREATE INDEX idx_portions_fdc ON portions(fdc_id);
        """
    )
    con.execute("CREATE VIRTUAL TABLE foods_fts USING fts5(description_norm, content='', tokenize='unicode61 remove_diacritics 2', prefix='2 3')")
    from nutrimap.lang.normalize import fold_key
    slot_to_id = {"kcal": 1008, "kj": 1062, "protein_g": 1003, "carbs_g": 1005, "fat_g": 1004,
                  "fiber_g": 1079, "sugar_g": 1063, "sat_fat_g": 1258, "sodium_mg": 1093}
    for fid, dt, desc, nutrients, portions in TEST_FOODS:
        dnorm = fold_key(desc)
        con.execute("INSERT INTO foods VALUES (?,?,?,?,?)", (fid, dt, desc, dnorm, ""))
        con.execute("INSERT INTO foods_fts(rowid, description_norm) VALUES (?,?)", (fid, dnorm))
        for slot, amt in nutrients.items():
            con.execute("INSERT INTO food_nutrients VALUES (?,?,?)", (fid, slot_to_id[slot], amt))
        for unit, gram_weight, label in portions:
            con.execute("INSERT INTO portions VALUES (?,?,?,?)", (fid, unit, gram_weight, label))
    nmap = {slot: [nid] for slot, nid in slot_to_id.items()}
    con.execute("INSERT INTO meta VALUES ('fdc_release','test-release')")
    con.execute("INSERT INTO meta VALUES ('index_hash','testhash')")
    con.execute("INSERT INTO meta VALUES ('schema_version','1')")
    con.execute("INSERT INTO meta VALUES ('food_count','13')")
    con.execute("INSERT INTO meta VALUES ('nutrient_map', ?)", (json.dumps(nmap),))
    con.commit(); con.close()
    return path


@pytest.fixture(scope="session")
def lexicons():
    return load_lexicons(REPO / "lexicons")


@pytest.fixture(scope="session")
def scoring_config():
    return ScoringConfig.load(REPO / "scoring" / "config.yaml")


@pytest.fixture(scope="session")
def matcher(test_index, lexicons, scoring_config):
    return Matcher(IndexStore(test_index), lexicons, scoring_config)


@pytest.fixture(scope="session")
def parser(lexicons):
    return IngredientParser(lexicons)
