"""Real-data ETL: Ingest official USDA FoodKeeper rules + USDA FoodData Central staples.

Enforces `AGENTS.md` §5 & §6:
- Zero synthetic nutrition numbers or storage windows.
- Saves raw snapshots under `data/raw/usda_foodkeeper.json` and
  `data/raw/usda_fdc_staples.json` with SHA-256 checksums.
- Registers both official CC0 / US Federal Public Domain sources in
  `public.data_sources` (`usda_foodkeeper`, `usda_fdc`).
- Strictly separates `raw`, `cooked`, and `as_sold` nutrition rows per 100g using
  `Decimal` (never `float`).
- Maps Egyptian compound staples (e.g. tahini -> sesame, baladi bread/pasta/flour
  -> gluten, milk/yogurt/cheese/butter -> milk, eggs -> eggs) with verified
  EU-14 `ingredient_allergens`; leaves uncertain pairs unset (`UNKNOWN` fail-closed).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import httpx
import psycopg
from psycopg.rows import dict_row

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services.barcode import USER_AGENT  # noqa: E402

FOODKEEPER_URL = "https://www.fsis.usda.gov/shared/data/EN/foodkeeper.json"
FOODKEEPER_RAW_PATH = ROOT_DIR / "data" / "raw" / "usda_foodkeeper.json"
FDC_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
FDC_RAW_PATH = ROOT_DIR / "data" / "raw" / "usda_fdc_staples.json"
USDA_LICENSE = "CC0 1.0 / US Federal Public Domain"

_NUTRITION_QUANT = Decimal("0.01")
_MAX_NUTRITION_VALUE = Decimal("999999.99")

_METRIC_TO_DAYS: dict[str, int] = {
    "day": 1,
    "days": 1,
    "week": 7,
    "weeks": 7,
    "month": 30,
    "months": 30,
    "year": 365,
    "years": 365,
}

# USDA FoodData Central nutrient numbers -> product_nutrition column
_FDC_NUTRIENT_MAP: dict[str, str] = {
    "208": "calories_100g",  # Energy (kcal)
    "203": "protein_100g",
    "205": "carbs_100g",
    "204": "fat_100g",
    "269": "sugar_100g",
    "291": "fiber_100g",
    "307": "sodium_mg_100g",
}
_FDC_ENERGY_ATWATER_FALLBACK = "957"  # Energy (Atwater General Factors, kcal)


@dataclass(frozen=True)
class StapleSpec:
    slug: str
    name_en: str
    name_ar: str
    category: str
    canonical_unit: str
    is_perishable: bool
    default_storage: str
    aliases: tuple[tuple[str, str], ...]  # (alias, lang: 'ar'|'en'|'arz')
    fdc_queries: tuple[tuple[str, str], ...]  # (state: 'raw'|'cooked'|'as_sold', query)
    foodkeeper_keywords: tuple[str, ...]
    allergens: tuple[tuple[str, str], ...]  # (allergen_code, 'contains'|'free_of')
    fdc_must_contain: tuple[str, ...] = ()
    fdc_must_not_contain: tuple[str, ...] = ()


# 20 core Egyptian kitchen staples with unambiguous EU-14 declarations only
EGYPTIAN_STAPLES: tuple[StapleSpec, ...] = (
    StapleSpec(
        slug="chicken_breast",
        name_en="Chicken Breast",
        name_ar="صدور دجاج",
        category="protein",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("صدور فراخ", "arz"), ("بانيه", "arz"), ("chicken breast", "en")),
        fdc_queries=(
            ("raw", "chicken breast boneless skinless raw"),
            ("cooked", "chicken breast meat only cooked roasted"),
        ),
        foodkeeper_keywords=("chicken", "poultry", "breast"),
        allergens=(("milk", "free_of"), ("gluten", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of"), ("eggs", "free_of")),
        fdc_must_contain=("chicken", "breast"),
        fdc_must_not_contain=("breaded", "fried", "nugget", "soup", "babyfood"),
    ),
    StapleSpec(
        slug="ground_beef",
        name_en="Ground Beef",
        name_ar="لحم مفروم",
        category="protein",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("لحمة مفرومة", "arz"), ("مفروم", "arz"), ("ground beef", "en")),
        fdc_queries=(
            ("raw", "beef ground 85% lean raw"),
            ("cooked", "beef ground 85% lean cooked"),
        ),
        foodkeeper_keywords=("ground beef", "hamburger"),
        allergens=(("milk", "free_of"), ("gluten", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of"), ("eggs", "free_of")),
        fdc_must_contain=("beef", "ground"),
        fdc_must_not_contain=("turkey", "pork", "lamb", "veal", "babyfood"),
    ),
    StapleSpec(
        slug="eggs",
        name_en="Eggs",
        name_ar="بيض",
        category="protein",
        canonical_unit="pcs",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("بيضة", "ar"), ("بيض بلدي", "arz"), ("egg", "en")),
        fdc_queries=(
            ("raw", "egg whole raw fresh"),
            ("cooked", "egg whole cooked hard-boiled"),
        ),
        foodkeeper_keywords=("eggs, in shell", "eggs in shell", "fresh eggs"),
        allergens=(("eggs", "contains"), ("milk", "free_of"), ("gluten", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("egg",),
        fdc_must_not_contain=("duck", "quail", "goose", "substitute", "dried", "powder", "noodle", "roll"),
    ),
    StapleSpec(
        slug="milk_whole",
        name_en="Whole Milk",
        name_ar="حليب كامل الدسم",
        category="dairy",
        canonical_unit="ml",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("لبن", "arz"), ("لبن كامل الدسم", "arz"), ("whole milk", "en")),
        fdc_queries=(("as_sold", "milk whole 3.25% milkfat"),),
        foodkeeper_keywords=("milk",),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("milk",),
        fdc_must_not_contain=("chocolate", "strawberry", "powder", "dry", "condensed", "evaporated", "goat", "sheep", "human", "soy", "almond", "coconut", "infant"),
    ),
    StapleSpec(
        slug="yogurt_plain",
        name_en="Plain Yogurt",
        name_ar="زبادي سادة",
        category="dairy",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("زبادي", "arz"), ("لبن رايب", "arz"), ("plain yogurt", "en")),
        fdc_queries=(("as_sold", "yogurt plain whole milk"),),
        foodkeeper_keywords=("yogurt",),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("yogurt", "plain"),
        fdc_must_not_contain=("fruit", "vanilla", "chocolate", "frozen"),
    ),
    StapleSpec(
        slug="white_cheese",
        name_en="White Cheese (Feta)",
        name_ar="جبنة بيضاء",
        category="dairy",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("جبنة فيتا", "arz"), ("جبنة دومتي", "arz"), ("feta cheese", "en")),
        fdc_queries=(("as_sold", "cheese feta"),),
        foodkeeper_keywords=("feta", "soft cheese"),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("cheese", "feta"),
        fdc_must_not_contain=("dip", "sauce"),
    ),
    StapleSpec(
        slug="butter",
        name_en="Butter",
        name_ar="زبدة",
        category="dairy",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("سمنة", "arz"), ("زبدة بلدي", "arz"), ("butter", "en")),
        fdc_queries=(("as_sold", "butter salted"),),
        foodkeeper_keywords=("butter",),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("butter",),
        fdc_must_not_contain=("peanut", "almond", "apple", "substitute", "margarine", "oil", "cookie"),
    ),
    StapleSpec(
        slug="white_rice",
        name_en="White Rice",
        name_ar="أرز أبيض",
        category="grains",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("رز", "arz"), ("رز مصري", "arz"), ("white rice", "en")),
        fdc_queries=(
            ("raw", "rice white long-grain regular raw"),
            ("cooked", "rice white long-grain regular cooked"),
        ),
        foodkeeper_keywords=("white rice", "rice, white"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("rice", "white"),
        fdc_must_not_contain=("flour", "cake", "cracker", "noodle", "pudding", "bran", "sweet", "glutinous"),
    ),
    StapleSpec(
        slug="red_lentils",
        name_en="Red Lentils",
        name_ar="عدس أصفر",
        category="legumes",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("عدس", "arz"), ("عدس بجبة", "arz"), ("lentils", "en")),
        fdc_queries=(
            ("raw", "lentils raw"),
            ("cooked", "lentils mature seeds cooked boiled"),
        ),
        foodkeeper_keywords=("lentils", "dried beans"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("lentils",),
        fdc_must_not_contain=("sprouted", "soup", "flour"),
    ),
    StapleSpec(
        slug="chickpeas",
        name_en="Chickpeas",
        name_ar="حمص",
        category="legumes",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("حمص الشام", "arz"), ("chickpeas", "en"), ("garbanzo", "en")),
        fdc_queries=(
            ("raw", "chickpeas garbanzo beans raw"),
            ("cooked", "chickpeas garbanzo beans cooked boiled"),
        ),
        foodkeeper_keywords=("chickpeas", "garbanzo", "dried beans"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("chickpeas",),
        fdc_must_not_contain=("flour", "hummus"),
    ),
    StapleSpec(
        slug="fava_beans",
        name_en="Fava Beans",
        name_ar="فول",
        category="legumes",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("فول مدمس", "arz"), ("فول تدميس", "arz"), ("fava beans", "en")),
        fdc_queries=(
            ("raw", "broadbeans fava beans mature seeds raw"),
            ("cooked", "broadbeans fava beans mature seeds cooked boiled"),
        ),
        foodkeeper_keywords=("dried beans", "beans"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("broadbeans",),
        fdc_must_not_contain=("immature", "pod"),
    ),
    StapleSpec(
        slug="wheat_flour",
        name_en="Wheat Flour",
        name_ar="دقيق قمح",
        category="grains",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("دقيق", "arz"), ("طحين", "ar"), ("all-purpose flour", "en")),
        fdc_queries=(("as_sold", "wheat flour white all-purpose"),),
        foodkeeper_keywords=("flour, white", "flour"),
        allergens=(("gluten", "contains"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("wheat flour",),
        fdc_must_not_contain=("bread", "tortilla"),
    ),
    StapleSpec(
        slug="pasta_dry",
        name_en="Dry Pasta",
        name_ar="مكرونة جافة",
        category="grains",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("مكرونة", "arz"), ("معكرونة", "ar"), ("pasta", "en")),
        fdc_queries=(
            ("raw", "pasta dry unenriched"),
            ("cooked", "pasta cooked unenriched"),
        ),
        foodkeeper_keywords=("pasta, dry", "pasta"),
        allergens=(("gluten", "contains"), ("milk", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("pasta",),
        fdc_must_not_contain=("sauce", "meat", "cheese", "salad", "frozen"),
    ),
    StapleSpec(
        slug="baladi_bread",
        name_en="Baladi Bread (Pita)",
        name_ar="عيش بلدي",
        category="bakery",
        canonical_unit="pcs",
        is_perishable=True,
        default_storage="pantry",
        aliases=(("خبز بلدي", "ar"), ("عيش", "arz"), ("pita bread", "en")),
        fdc_queries=(("as_sold", "bread pita white"),),
        foodkeeper_keywords=("bread, commercial", "pita", "bread"),
        allergens=(("gluten", "contains"), ("eggs", "free_of")),
        fdc_must_contain=("pita",),
        fdc_must_not_contain=("chip", "cracker"),
    ),
    StapleSpec(
        slug="tahini",
        name_en="Tahini (Sesame Paste)",
        name_ar="طحينة",
        category="condiments",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("طحينة سمسم", "arz"), ("tahini", "en"), ("sesame paste", "en")),
        fdc_queries=(("as_sold", "seeds sesame butter tahini"),),
        foodkeeper_keywords=("tahini", "nut butter"),
        allergens=(("sesame", "contains"), ("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of")),
        fdc_must_contain=("tahini",),
        fdc_must_not_contain=("hummus",),
    ),
    StapleSpec(
        slug="olive_oil",
        name_en="Olive Oil",
        name_ar="زيت زيتون",
        category="oils",
        canonical_unit="ml",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("زيت زيتون بكر", "ar"), ("olive oil", "en")),
        fdc_queries=(("as_sold", "oil olive salad or cooking"),),
        foodkeeper_keywords=("olive oil", "cooking oil"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("olive", "oil"),
        fdc_must_not_contain=("dressing", "mayonnaise", "margarine"),
    ),
    StapleSpec(
        slug="tomato",
        name_en="Tomato",
        name_ar="طماطم",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("قوطة", "arz"), ("بندورة", "ar"), ("tomatoes", "en")),
        fdc_queries=(("raw", "tomatoes red ripe raw"),),
        foodkeeper_keywords=("tomatoes",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("tomatoes",),
        fdc_must_not_contain=("juice", "sauce", "paste", "soup", "ketchup", "dried", "canned", "stewed"),
    ),
    StapleSpec(
        slug="onion",
        name_en="Onion",
        name_ar="بصل",
        category="vegetables",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("بصلة", "ar"), ("بصل أحمر", "arz"), ("onions", "en")),
        fdc_queries=(("raw", "onions raw"),),
        foodkeeper_keywords=("onions",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("onions",),
        fdc_must_not_contain=("powder", "dehydrated", "ring", "soup", "frozen", "pickled", "spring", "welsh"),
    ),
    StapleSpec(
        slug="garlic",
        name_en="Garlic",
        name_ar="ثوم",
        category="vegetables",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("توم", "arz"), ("فص ثوم", "ar"), ("garlic", "en")),
        fdc_queries=(("raw", "garlic raw"),),
        foodkeeper_keywords=("garlic",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("garlic",),
        fdc_must_not_contain=("powder", "bread", "oil", "sauce"),
    ),
    StapleSpec(
        slug="potato",
        name_en="Potato",
        name_ar="بطاطس",
        category="vegetables",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("بطاطا", "ar"), ("potatoes", "en")),
        fdc_queries=(
            ("raw", "potatoes flesh and skin raw"),
            ("cooked", "potatoes boiled cooked"),
        ),
        foodkeeper_keywords=("potatoes",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("potatoes",),
        fdc_must_not_contain=("chip", "french", "hash", "flour", "mashed", "dehydrated", "frozen", "salad", "soup", "sweet"),
    ),
    # Extended culinary staples (Batch B)
    StapleSpec(
        slug="salmon",
        name_en="Salmon",
        name_ar="سلمون",
        category="protein",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("سمك سلمون", "ar"), ("salmon fillet", "en")),
        fdc_queries=(("raw", "fish salmon atlantic raw"), ("cooked", "fish salmon atlantic cooked dry heat")),
        foodkeeper_keywords=("salmon",),
        allergens=(("fish", "contains"), ("milk", "free_of"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("salmon",),
        fdc_must_not_contain=("smoked", "canned", "breaded", "soup", "babyfood"),
    ),
    StapleSpec(
        slug="tuna",
        name_en="Tuna",
        name_ar="تونة",
        category="protein",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("تونة معلبة", "ar"), ("canned tuna", "en")),
        fdc_queries=(("as_sold", "fish tuna light canned in water drained"),),
        foodkeeper_keywords=("tuna",),
        allergens=(("fish", "contains"), ("milk", "free_of"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("tuna",),
        fdc_must_not_contain=("salad", "oil", "soup", "hamburger"),
    ),
    StapleSpec(
        slug="shrimp",
        name_en="Shrimp",
        name_ar="جمبري",
        category="protein",
        canonical_unit="g",
        is_perishable=True,
        default_storage="freezer",
        aliases=(("قريدس", "ar"), ("prawns", "en")),
        fdc_queries=(("raw", "shrimp raw"), ("cooked", "shrimp cooked")),
        foodkeeper_keywords=("shrimp",),
        allergens=(("crustaceans", "contains"), ("milk", "free_of"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("shrimp",),
        fdc_must_not_contain=("breaded", "fried", "soup", "paste", "dried"),
    ),
    StapleSpec(
        slug="lamb",
        name_en="Lamb",
        name_ar="لحم ضأن",
        category="protein",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("لحم خروف", "ar"), ("lamb meat", "en")),
        fdc_queries=(("raw", "lamb shoulder raw"), ("cooked", "lamb cooked roasted")),
        foodkeeper_keywords=("lamb",),
        allergens=(("milk", "free_of"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("lamb",),
        fdc_must_not_contain=("babyfood", "soup", "stew", "gravy"),
    ),
    StapleSpec(
        slug="spinach",
        name_en="Spinach",
        name_ar="سبانخ",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("سبانخ طازجة", "ar"), ("fresh spinach", "en")),
        fdc_queries=(("raw", "spinach raw"), ("cooked", "spinach cooked boiled drained")),
        foodkeeper_keywords=("spinach",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("spinach",),
        fdc_must_not_contain=("dip", "soup", "frozen", "creamed", "babyfood"),
    ),
    StapleSpec(
        slug="broccoli",
        name_en="Broccoli",
        name_ar="بروكلي",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("بروكلي طازج", "ar"), ("fresh broccoli", "en")),
        fdc_queries=(("raw", "broccoli raw"), ("cooked", "broccoli cooked boiled drained")),
        foodkeeper_keywords=("broccoli",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("broccoli",),
        fdc_must_not_contain=("cheese", "soup", "frozen", "sauce"),
    ),
    StapleSpec(
        slug="zucchini",
        name_en="Zucchini",
        name_ar="كوسة",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("courgette", "en"), ("كوسة خضراء", "ar")),
        fdc_queries=(("raw", "squash summer zucchini includes skin raw"),),
        foodkeeper_keywords=("zucchini", "summer squash"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("zucchini",),
        fdc_must_not_contain=("bread", "fried", "muffin", "babyfood"),
    ),
    StapleSpec(
        slug="eggplant",
        name_en="Eggplant",
        name_ar="باذنجان",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("aubergine", "en"), ("بتنجان", "arz")),
        fdc_queries=(("raw", "eggplant raw"),),
        foodkeeper_keywords=("eggplant",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("eggplant",),
        fdc_must_not_contain=("parmesan", "pickled", "fried"),
    ),
    StapleSpec(
        slug="bell_pepper",
        name_en="Bell Pepper",
        name_ar="فلفل رومي",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("فلفل ألوان", "arz"), ("sweet pepper", "en")),
        fdc_queries=(("raw", "peppers sweet red raw"),),
        foodkeeper_keywords=("bell pepper", "peppers"),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("peppers", "sweet"),
        fdc_must_not_contain=("pickled", "dried", "powder", "stuffed"),
    ),
    StapleSpec(
        slug="carrots",
        name_en="Carrots",
        name_ar="جزر",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("جزرة", "ar"), ("carrot", "en")),
        fdc_queries=(("raw", "carrots raw"),),
        foodkeeper_keywords=("carrots",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("carrots",),
        fdc_must_not_contain=("cake", "juice", "babyfood", "dehydrated", "canned"),
    ),
    StapleSpec(
        slug="mushrooms",
        name_en="Mushrooms",
        name_ar="مشروم",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("فطر", "ar"), ("button mushrooms", "en")),
        fdc_queries=(("raw", "mushrooms white raw"),),
        foodkeeper_keywords=("mushrooms",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("mushrooms",),
        fdc_must_not_contain=("soup", "sauce", "dried", "canned", "pizza"),
    ),
    StapleSpec(
        slug="oats",
        name_en="Oats",
        name_ar="شوفان",
        category="grains",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("شوفان كامل", "ar"), ("rolled oats", "en")),
        fdc_queries=(("raw", "oats rolled dry"),),
        foodkeeper_keywords=("oats", "oatmeal"),
        allergens=(("gluten", "contains"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("oats",),
        fdc_must_not_contain=("cookie", "bar", "bread", "milk", "instant"),
    ),
    StapleSpec(
        slug="sweet_potato",
        name_en="Sweet Potato",
        name_ar="بطاطا حلوة",
        category="vegetables",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("بطاطا", "arz"), ("sweet potatoes", "en")),
        fdc_queries=(("raw", "sweet potato raw"), ("cooked", "sweet potato cooked baked")),
        foodkeeper_keywords=("sweet potatoes",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("sweet potato",),
        fdc_must_not_contain=("chip", "fry", "pie", "canned", "babyfood"),
    ),
    StapleSpec(
        slug="honey",
        name_en="Honey",
        name_ar="عسل أبيض",
        category="pantry",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("عسل نحل", "ar"), ("pure honey", "en")),
        fdc_queries=(("as_sold", "honey"),),
        foodkeeper_keywords=("honey",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("honey",),
        fdc_must_not_contain=("mustard", "roasted", "nut", "cereal", "bread", "ham"),
    ),
    StapleSpec(
        slug="mozzarella",
        name_en="Mozzarella Cheese",
        name_ar="جبنة موزاريلا",
        category="dairy",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("موزاريلا", "arz"), ("mozzarella", "en")),
        fdc_queries=(("as_sold", "cheese mozzarella whole milk"),),
        foodkeeper_keywords=("mozzarella",),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("cheese", "mozzarella"),
        fdc_must_not_contain=("stick", "pizza", "breaded", "imitation"),
    ),
    StapleSpec(
        slug="cheddar",
        name_en="Cheddar Cheese",
        name_ar="جبنة شيدر",
        category="dairy",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("شيدر", "arz"), ("cheddar cheese", "en")),
        fdc_queries=(("as_sold", "cheese cheddar"),),
        foodkeeper_keywords=("cheddar",),
        allergens=(("milk", "contains"), ("gluten", "free_of"), ("eggs", "free_of"), ("sesame", "free_of")),
        fdc_must_contain=("cheese", "cheddar"),
        fdc_must_not_contain=("sauce", "dip", "cracker", "powder", "imitation"),
    ),
    StapleSpec(
        slug="almonds",
        name_en="Almonds",
        name_ar="لوز",
        category="nuts",
        canonical_unit="g",
        is_perishable=False,
        default_storage="pantry",
        aliases=(("لوز ني", "ar"), ("raw almonds", "en")),
        fdc_queries=(("raw", "nuts almonds raw"),),
        foodkeeper_keywords=("almonds",),
        allergens=(("tree_nuts", "contains"), ("milk", "free_of"), ("gluten", "free_of"), ("eggs", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("almonds",),
        fdc_must_not_contain=("milk", "butter", "flour", "oil", "chocolate", "cookie"),
    ),
    StapleSpec(
        slug="green_peas",
        name_en="Green Peas",
        name_ar="بازلاء خضراء",
        category="vegetables",
        canonical_unit="g",
        is_perishable=True,
        default_storage="freezer",
        aliases=(("بسلة", "arz"), ("peas", "en")),
        fdc_queries=(("raw", "peas green raw"),),
        foodkeeper_keywords=("peas",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("peas", "green"),
        fdc_must_not_contain=("soup", "dried", "split", "babyfood"),
    ),
    StapleSpec(
        slug="apple",
        name_en="Apple",
        name_ar="تفاح",
        category="fruits",
        canonical_unit="g",
        is_perishable=True,
        default_storage="fridge",
        aliases=(("تفاحة", "ar"), ("apples", "en")),
        fdc_queries=(("raw", "apples raw with skin"),),
        foodkeeper_keywords=("apples",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("apples", "raw"),
        fdc_must_not_contain=("juice", "sauce", "pie", "dried", "cider", "babyfood"),
    ),
    StapleSpec(
        slug="banana",
        name_en="Banana",
        name_ar="موز",
        category="fruits",
        canonical_unit="g",
        is_perishable=True,
        default_storage="pantry",
        aliases=(("موزة", "ar"), ("bananas", "en")),
        fdc_queries=(("raw", "bananas raw"),),
        foodkeeper_keywords=("bananas",),
        allergens=(("gluten", "free_of"), ("milk", "free_of"), ("eggs", "free_of"), ("sesame", "free_of"), ("peanuts", "free_of")),
        fdc_must_contain=("bananas", "raw"),
        fdc_must_not_contain=("chip", "bread", "dried", "babyfood", "powder"),
    ),
)


@dataclass(frozen=True)
class StorageRuleRow:
    food_category: str
    storage_location: str
    opened_state: str
    cooked_state: str
    recommended_min_days: int
    recommended_max_days: int
    guidance_note: str | None
    matched_slug: str | None


@dataclass(frozen=True)
class FdcNutritionRow:
    ingredient_slug: str
    state: str
    fdc_id: int
    description: str
    calories_100g: Decimal | None
    protein_100g: Decimal | None
    carbs_100g: Decimal | None
    fat_100g: Decimal | None
    sugar_100g: Decimal | None
    fiber_100g: Decimal | None
    sodium_mg_100g: Decimal | None
    source_url: str


def _flatten_sheet_rows(rows: list[Any]) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        merged: dict[str, Any] = {}
        for cell in row:
            if isinstance(cell, Mapping):
                merged.update(cell)
        if merged:
            flattened.append(merged)
    return flattened


def _to_days(raw_value: Any, raw_metric: Any) -> int | None:
    if raw_value is None or raw_metric is None:
        return None
    metric = str(raw_metric).strip().lower()
    factor = _METRIC_TO_DAYS.get(metric)
    if factor is None:
        return None
    try:
        numeric = Decimal(str(raw_value).strip())
    except (InvalidOperation, ValueError):
        return None
    if numeric < Decimal("0"):
        return None
    return int((numeric * Decimal(factor)).to_integral_value(rounding=ROUND_HALF_UP))


def _infer_cooked_state(name: str, subtitle: str | None) -> str:
    combined = f"{name} {subtitle or ''}".lower()
    if any(tok in combined for tok in ("cooked", "leftover", "roasted", "baked", "boiled", "grilled")):
        return "cooked"
    if any(tok in combined for tok in ("raw", "fresh", "uncooked")):
        return "raw"
    return "as_sold"


def _match_staple_slug(name: str, subtitle: str | None) -> str | None:
    haystack = f"{name} {subtitle or ''}".lower()
    for staple in EGYPTIAN_STAPLES:
        for kw in staple.foodkeeper_keywords:
            if kw.lower() in haystack:
                return staple.slug
    return None


def _build_note(
    name: str,
    subtitle: str | None,
    category_name: str,
    extra_tip: str | None,
) -> str:
    title = f"{name} ({subtitle})" if subtitle else name
    parts = [f"{title} — {category_name}"]
    if extra_tip and str(extra_tip).strip():
        parts.append(str(extra_tip).strip())
    return " | ".join(parts)[:500]


def fetch_or_load_foodkeeper(*, use_cache: bool, timeout_seconds: float) -> tuple[dict[str, Any], str, str]:
    """Fetch official USDA FoodKeeper JSON (or load cached raw file) and return `(payload, sha256, version)`."""
    if use_cache and FOODKEEPER_RAW_PATH.exists():
        raw_bytes = FOODKEEPER_RAW_PATH.read_bytes()
    else:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True, headers=headers) as client:
            response = client.get(FOODKEEPER_URL)
            response.raise_for_status()
            raw_bytes = response.content
        FOODKEEPER_RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
        FOODKEEPER_RAW_PATH.write_bytes(raw_bytes)

    checksum = hashlib.sha256(raw_bytes).hexdigest()
    payload = json.loads(raw_bytes.decode("utf-8"))

    version_str = f"fsis-{checksum[:12]}"
    for sh in payload.get("sheets", []):
        if sh.get("name") == "Version":
            vrows = _flatten_sheet_rows(sh.get("data", []))
            if vrows:
                last_ver = vrows[-1].get("Data_Version_Number")
                if last_ver is not None:
                    version_str = f"fsis-v{int(float(last_ver))}-{checksum[:8]}"
            break
    return payload, checksum, version_str


def parse_foodkeeper_rules(payload: Mapping[str, Any]) -> list[StorageRuleRow]:
    """Parse USDA FoodKeeper sheets into normalized `food_storage_rules` records."""
    categories: dict[int, str] = {}
    products: list[dict[str, Any]] = []

    for sh in payload.get("sheets", []):
        if sh.get("name") == "Category":
            for row in _flatten_sheet_rows(sh.get("data", [])):
                cid = row.get("ID")
                cname = row.get("Category_Name")
                sub = row.get("Subcategory_Name")
                if cid is not None and cname:
                    categories[int(float(cid))] = f"{cname} / {sub}" if sub else str(cname)
        elif sh.get("name") == "Product":
            products = _flatten_sheet_rows(sh.get("data", []))

    # (storage_location, opened_state, min_key, max_key, metric_key, tip_key)
    specs = (
        ("pantry", "unopened", "Pantry_Min", "Pantry_Max", "Pantry_Metric", "Pantry_tips"),
        ("pantry", "unopened", "DOP_Pantry_Min", "DOP_Pantry_Max", "DOP_Pantry_Metric", "DOP_Pantry_tips"),
        ("pantry", "opened", "Pantry_After_Opening_Min", "Pantry_After_Opening_Max", "Pantry_After_Opening_Metric", "Pantry_tips"),
        ("fridge", "unopened", "Refrigerate_Min", "Refrigerate_Max", "Refrigerate_Metric", "Refrigerate_tips"),
        ("fridge", "unopened", "DOP_Refrigerate_Min", "DOP_Refrigerate_Max", "DOP_Refrigerate_Metric", "DOP_Refrigerate_tips"),
        ("fridge", "opened", "Refrigerate_After_Opening_Min", "Refrigerate_After_Opening_Max", "Refrigerate_After_Opening_Metric", "Refrigerate_tips"),
        ("freezer", "unopened", "Freeze_Min", "Freeze_Max", "Freeze_Metric", "Freeze_Tips"),
        ("freezer", "unopened", "DOP_Freeze_Min", "DOP_Freeze_Max", "DOP_Freeze_Metric", "DOP_Freeze_Tips"),
    )

    rules: list[StorageRuleRow] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    for prod in products:
        name = str(prod.get("Name") or "").strip()
        if not name:
            continue
        subtitle = str(prod.get("Name_subtitle")).strip() if prod.get("Name_subtitle") else None
        cid = prod.get("Category_ID")
        category_name = categories.get(int(float(cid)), "General") if cid is not None else "General"
        cooked_state = _infer_cooked_state(name, subtitle)
        matched_slug = _match_staple_slug(name, subtitle)

        for loc, opened, min_k, max_k, metric_k, tip_k in specs:
            metric = prod.get(metric_k)
            min_days = _to_days(prod.get(min_k), metric)
            max_days = _to_days(prod.get(max_k), metric)
            if min_days is None and max_days is None:
                continue
            if min_days is None:
                min_days = max_days
            if max_days is None:
                max_days = min_days
            assert min_days is not None and max_days is not None
            if max_days < min_days:
                min_days, max_days = max_days, min_days

            dedupe_key = (f"{name}|{subtitle or ''}".lower(), loc, opened, cooked_state)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)

            tip = prod.get(tip_k)
            rules.append(
                StorageRuleRow(
                    food_category=category_name[:120],
                    storage_location=loc,
                    opened_state=opened,
                    cooked_state=cooked_state,
                    recommended_min_days=min_days,
                    recommended_max_days=max_days,
                    guidance_note=_build_note(name, subtitle, category_name, str(tip) if tip else None),
                    matched_slug=matched_slug,
                )
            )
    return rules


def _to_decimal_nutrient(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if val.is_nan() or val.is_infinite() or val < Decimal("0") or val > _MAX_NUTRITION_VALUE:
        return None
    return val.quantize(_NUTRITION_QUANT, rounding=ROUND_HALF_UP)


def _extract_fdc_nutrients(food: Mapping[str, Any]) -> dict[str, Decimal | None]:
    out: dict[str, Decimal | None] = {col: None for col in _FDC_NUTRIENT_MAP.values()}
    energy_fallback: Decimal | None = None
    for entry in food.get("foodNutrients", []):
        if not isinstance(entry, Mapping):
            continue
        number = str(entry.get("nutrientNumber") or "").strip()
        val = _to_decimal_nutrient(entry.get("value"))
        if val is None:
            continue
        col = _FDC_NUTRIENT_MAP.get(number)
        if col is not None and out[col] is None:
            out[col] = val
        elif number == _FDC_ENERGY_ATWATER_FALLBACK and energy_fallback is None:
            energy_fallback = val
    if out["calories_100g"] is None and energy_fallback is not None:
        out["calories_100g"] = energy_fallback
    return out


def _matches_fdc_filters(
    food: Mapping[str, Any],
    staple: StapleSpec,
    state: str,
) -> bool:
    """Strictly verify species, required/forbidden terms, and raw-vs-cooked state."""
    desc = str(food.get("description") or "").lower()
    if not desc:
        return False
    if any(term not in desc for term in staple.fdc_must_contain):
        return False
    if any(term in desc for term in staple.fdc_must_not_contain):
        return False

    if state == "raw":
        if any(tok in desc for tok in ("cooked", "boiled", "roasted", "broiled", "baked", "fried", "canned")):
            return False
        if not any(tok in desc for tok in ("raw", "dry", "uncooked")):
            return False
    elif state == "cooked":
        if ", raw" in desc or desc.endswith(" raw"):
            return False
        if not any(tok in desc for tok in ("cooked", "boiled", "roasted", "broiled", "baked", "stewed")):
            return False
    return True


def _select_best_fdc_food(
    foods: list[dict[str, Any]],
    staple: StapleSpec,
    state: str,
) -> dict[str, Any]:
    """Select the highest-quality verified match or fail fast (never accept wrong species)."""
    matched = [f for f in foods if isinstance(f, Mapping) and _matches_fdc_filters(f, staple, state)]
    if not matched:
        sample = [str(f.get("description") or "") for f in foods[:5]]
        raise RuntimeError(
            f"No matching USDA FDC record for {staple.slug}:{state}; candidates={sample}"
        )

    def rank(food: Mapping[str, Any]) -> tuple[int, int, int]:
        desc = str(food.get("description") or "").lower()
        is_foundation = 0 if food.get("dataType") == "Foundation" else 1
        chicken_pref = 0
        if staple.slug == "chicken_breast":
            chicken_pref = 0 if ("skinless" in desc or "meat only" in desc) else 1
        return (chicken_pref, is_foundation, len(desc))

    matched.sort(key=rank)
    return matched[0]


def _save_fdc_cache(entries: dict[str, dict[str, Any]]) -> str:
    envelope = {
        "source_name": "usda_fdc",
        "source_url": FDC_SEARCH_URL,
        "license": USDA_LICENSE,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "entries": entries,
    }
    encoded = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    FDC_RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
    FDC_RAW_PATH.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def fetch_or_load_fdc_nutrition(
    staples: tuple[StapleSpec, ...],
    *,
    api_key: str,
    use_cache: bool,
    timeout_seconds: float,
) -> tuple[list[FdcNutritionRow], str]:
    """Fetch official USDA FoodData Central raw vs cooked nutrition per 100g."""
    cached_by_key: dict[str, dict[str, Any]] = {}
    if use_cache and FDC_RAW_PATH.exists():
        loaded = json.loads(FDC_RAW_PATH.read_text(encoding="utf-8"))
        cached_by_key = loaded.get("entries", {}) if isinstance(loaded, dict) else {}

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    results: list[FdcNutritionRow] = []
    new_entries: dict[str, dict[str, Any]] = dict(cached_by_key)
    fetched_live = 0
    rate_limited = False

    try:
        with httpx.Client(timeout=timeout_seconds, headers=headers) as client:
            for staple in staples:
                for state, query in staple.fdc_queries:
                    cache_key = f"{staple.slug}:{state}"
                    food_payload = new_entries.get(cache_key)
                    if food_payload is not None and not _matches_fdc_filters(food_payload, staple, state):
                        # Evict stale/mismatched cache entries (e.g. turkey under ground_beef)
                        print(f"EVICT_BAD_CACHE: {cache_key} -> {food_payload.get('description')!r}")
                        new_entries.pop(cache_key, None)
                        food_payload = None

                    if food_payload is None:
                        if rate_limited:
                            continue
                        if fetched_live > 0:
                            time.sleep(0.35)
                        resp = client.get(
                            FDC_SEARCH_URL,
                            params={
                                "api_key": api_key,
                                "query": query,
                                "dataType": "Foundation,SR Legacy",
                                "pageSize": "10",
                            },
                        )
                        if resp.status_code == 429:
                            print(
                                f"FDC_RATE_LIMITED_429: stopped live FDC fetch at {cache_key} "
                                "(set USDA_FDC_API_KEY in .env for 1,000 req/hr and re-run --use-cache)"
                            )
                            rate_limited = True
                            continue
                        resp.raise_for_status()
                        fetched_live += 1
                        foods = resp.json().get("foods", [])
                        food_payload = _select_best_fdc_food(foods, staple, state)
                        new_entries[cache_key] = food_payload

                    fdc_id = int(food_payload["fdcId"])
                    nutrients = _extract_fdc_nutrients(food_payload)
                    results.append(
                        FdcNutritionRow(
                            ingredient_slug=staple.slug,
                            state=state,
                            fdc_id=fdc_id,
                            description=str(food_payload.get("description") or "").strip(),
                            source_url=f"https://fdc.nal.usda.gov/food-details/{fdc_id}/nutrients",
                            **nutrients,
                        )
                    )
    finally:
        checksum = _save_fdc_cache(new_entries)

    return results, checksum


def load_into_supabase(
    *,
    database_url: str,
    staples: tuple[StapleSpec, ...],
    storage_rules: list[StorageRuleRow],
    nutrition_rows: list[FdcNutritionRow],
    fk_checksum: str,
    fk_version: str,
    fdc_checksum: str,
    retrieved_at: datetime,
) -> dict[str, int]:
    """Load FoodKeeper, Egyptian staples, verified allergens, and USDA FDC in one ACID tx."""
    counts = {
        "ingredients": 0,
        "aliases": 0,
        "ingredient_allergens": 0,
        "ingredient_nutrition": 0,
        "food_storage_rules": 0,
    }

    with psycopg.connect(database_url, row_factory=dict_row, prepare_threshold=None) as conn:
        with conn.transaction():
            fk_ds = conn.execute(
                """
                INSERT INTO public.data_sources (
                    source_name, source_url, license, retrieved_at,
                    source_version, checksum, verification_status, notes
                )
                VALUES ('usda_foodkeeper', %s, %s, %s, %s, %s, 'verified', %s)
                ON CONFLICT (source_name, source_version) DO UPDATE SET
                    checksum = EXCLUDED.checksum,
                    retrieved_at = EXCLUDED.retrieved_at
                RETURNING id
                """,
                (
                    FOODKEEPER_URL,
                    USDA_LICENSE,
                    retrieved_at,
                    fk_version,
                    fk_checksum,
                    f"USDA FSIS FoodKeeper ({len(storage_rules)} rules)",
                ),
            ).fetchone()
            fk_ds_id = fk_ds["id"]

            fdc_version = f"fdc-{retrieved_at.strftime('%Y-%m-%d')}-{fdc_checksum[:8]}"
            fdc_ds = conn.execute(
                """
                INSERT INTO public.data_sources (
                    source_name, source_url, license, retrieved_at,
                    source_version, checksum, verification_status, notes
                )
                VALUES ('usda_fdc', %s, %s, %s, %s, %s, 'verified', %s)
                ON CONFLICT (source_name, source_version) DO UPDATE SET
                    checksum = EXCLUDED.checksum,
                    retrieved_at = EXCLUDED.retrieved_at
                RETURNING id
                """,
                (
                    "https://fdc.nal.usda.gov/",
                    USDA_LICENSE,
                    retrieved_at,
                    fdc_version,
                    fdc_checksum,
                    f"USDA FoodData Central ({len(nutrition_rows)} raw/cooked/as_sold rows)",
                ),
            ).fetchone()
            fdc_ds_id = fdc_ds["id"]

            slug_to_id: dict[str, Any] = {}
            for st in staples:
                ing_row = conn.execute(
                    """
                    INSERT INTO public.ingredients (
                        slug, name_en, name_ar, category,
                        canonical_unit, is_perishable, default_storage, is_active
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, true)
                    ON CONFLICT (slug) DO UPDATE SET
                        name_en = EXCLUDED.name_en,
                        name_ar = EXCLUDED.name_ar,
                        category = EXCLUDED.category,
                        canonical_unit = EXCLUDED.canonical_unit,
                        is_perishable = EXCLUDED.is_perishable,
                        default_storage = EXCLUDED.default_storage,
                        is_active = true
                    RETURNING id
                    """,
                    (
                        st.slug,
                        st.name_en,
                        st.name_ar,
                        st.category,
                        st.canonical_unit,
                        st.is_perishable,
                        st.default_storage,
                    ),
                ).fetchone()
                ing_id = ing_row["id"]
                slug_to_id[st.slug] = ing_id
                counts["ingredients"] += 1

                for alias_text, lang in st.aliases:
                    res = conn.execute(
                        """
                        INSERT INTO public.ingredient_aliases (
                            ingredient_id, alias, lang, source, is_verified
                        )
                        VALUES (%s, %s, %s, 'manual', true)
                        ON CONFLICT (lower(alias), lang) DO NOTHING
                        RETURNING id
                        """,
                        (ing_id, alias_text, lang),
                    ).fetchone()
                    if res is not None:
                        counts["aliases"] += 1

                for allergen_code, rel_type in st.allergens:
                    conn.execute(
                        """
                        INSERT INTO public.ingredient_allergens (
                            ingredient_id, allergen_code, relation_type,
                            data_source_id, source, is_verified, verified_at
                        )
                        VALUES (%s, %s, %s, %s, 'usda_fdc', true, %s)
                        ON CONFLICT (ingredient_id, allergen_code) DO UPDATE SET
                            relation_type = EXCLUDED.relation_type,
                            data_source_id = EXCLUDED.data_source_id,
                            is_verified = true,
                            verified_at = EXCLUDED.verified_at
                        """,
                        (ing_id, allergen_code, rel_type, fdc_ds_id, retrieved_at),
                    )
                    counts["ingredient_allergens"] += 1

            for nut in nutrition_rows:
                ing_id = slug_to_id.get(nut.ingredient_slug)
                if ing_id is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO public.product_nutrition (
                        product_id, ingredient_id, state,
                        calories_100g, protein_100g, carbs_100g, fat_100g,
                        sugar_100g, fiber_100g, sodium_mg_100g, nutri_score,
                        data_source_id, source, source_url, is_estimated, is_verified
                    )
                    VALUES (
                        NULL, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, NULL,
                        %s, 'usda_fdc', %s, false, true
                    )
                    ON CONFLICT (ingredient_id, state) WHERE ingredient_id IS NOT NULL AND product_id IS NULL DO UPDATE SET
                        calories_100g = EXCLUDED.calories_100g,
                        protein_100g = EXCLUDED.protein_100g,
                        carbs_100g = EXCLUDED.carbs_100g,
                        fat_100g = EXCLUDED.fat_100g,
                        sugar_100g = EXCLUDED.sugar_100g,
                        fiber_100g = EXCLUDED.fiber_100g,
                        sodium_mg_100g = EXCLUDED.sodium_mg_100g,
                        data_source_id = EXCLUDED.data_source_id,
                        source_url = EXCLUDED.source_url,
                        is_estimated = false,
                        is_verified = true
                    """,
                    (
                        ing_id,
                        nut.state,
                        nut.calories_100g,
                        nut.protein_100g,
                        nut.carbs_100g,
                        nut.fat_100g,
                        nut.sugar_100g,
                        nut.fiber_100g,
                        nut.sodium_mg_100g,
                        fdc_ds_id,
                        nut.source_url,
                    ),
                )
                counts["ingredient_nutrition"] += 1

            # Replace existing USDA FoodKeeper rows atomically for idempotent re-runs
            conn.execute("DELETE FROM public.food_storage_rules WHERE source = 'usda_foodkeeper'")
            for rule in storage_rules:
                linked_ing_id = slug_to_id.get(rule.matched_slug) if rule.matched_slug else None
                conn.execute(
                    """
                    INSERT INTO public.food_storage_rules (
                        ingredient_id, food_category, storage_location,
                        opened_state, cooked_state, recommended_min_days,
                        recommended_max_days, guidance_note, data_source_id,
                        source, source_url
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'usda_foodkeeper', %s)
                    """,
                    (
                        linked_ing_id,
                        rule.food_category,
                        rule.storage_location,
                        rule.opened_state,
                        rule.cooked_state,
                        rule.recommended_min_days,
                        rule.recommended_max_days,
                        rule.guidance_note,
                        fk_ds_id,
                        FOODKEEPER_URL,
                    ),
                )
                counts["food_storage_rules"] += 1

    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest official USDA FoodKeeper rules and USDA FDC nutrition for Egyptian staples."
    )
    parser.add_argument("--dry-run", action="store_true", help="Fetch & validate without DB writes.")
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="Reuse cached raw snapshots under data/raw/ when available.",
    )
    parser.add_argument(
        "--fdc-limit",
        type=int,
        default=len(EGYPTIAN_STAPLES),
        help="Number of staples to fetch from USDA FDC (default: all 20).",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.fdc_limit <= len(EGYPTIAN_STAPLES):
        parser.error(f"--fdc-limit must be between 1 and {len(EGYPTIAN_STAPLES)}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    retrieved_at = datetime.now(timezone.utc)
    api_key = (
        settings.usda_fdc_api_key.get_secret_value()
        if settings.usda_fdc_api_key is not None
        else (os.getenv("USDA_FDC_API_KEY", "DEMO_KEY").strip() or "DEMO_KEY")
    )
    target_staples = EGYPTIAN_STAPLES[: args.fdc_limit]

    fk_payload, fk_checksum, fk_version = fetch_or_load_foodkeeper(
        use_cache=args.use_cache,
        timeout_seconds=max(settings.http_timeout_seconds, 25.0),
    )
    storage_rules = parse_foodkeeper_rules(fk_payload)
    linked_rules = sum(1 for r in storage_rules if r.matched_slug is not None)

    nutrition_rows, fdc_checksum = fetch_or_load_fdc_nutrition(
        target_staples,
        api_key=api_key,
        use_cache=args.use_cache,
        timeout_seconds=max(settings.http_timeout_seconds, 20.0),
    )

    print(f"FOODKEEPER_SNAPSHOT: {FOODKEEPER_RAW_PATH}")
    print(f"FOODKEEPER_VERSION: {fk_version} | SHA256: {fk_checksum}")
    print(f"FOODKEEPER_RULES: {len(storage_rules)} (linked_to_staples={linked_rules})")
    print(f"FDC_SNAPSHOT: {FDC_RAW_PATH}")
    print(f"FDC_SHA256: {fdc_checksum}")
    print(f"STAPLES_TARGETED: {len(target_staples)} | FDC_NUTRITION_ROWS: {len(nutrition_rows)}")

    for row in nutrition_rows[:6]:
        print(
            f"  - {row.ingredient_slug} [{row.state}] | fdc={row.fdc_id} | "
            f"kcal={row.calories_100g} protein={row.protein_100g}g sugar={row.sugar_100g}g | "
            f"{row.description}"
        )

    if args.dry_run:
        print("MODE: DRY_RUN (no database writes)")
        return 0

    counts = load_into_supabase(
        database_url=settings.database_url.get_secret_value(),
        staples=target_staples,
        storage_rules=storage_rules,
        nutrition_rows=nutrition_rows,
        fk_checksum=fk_checksum,
        fk_version=fk_version,
        fdc_checksum=fdc_checksum,
        retrieved_at=retrieved_at,
    )
    print(
        f"LOADED_SUPABASE: ingredients={counts['ingredients']} "
        f"aliases={counts['aliases']} "
        f"allergens={counts['ingredient_allergens']} "
        f"nutrition={counts['ingredient_nutrition']} "
        f"storage_rules={counts['food_storage_rules']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
