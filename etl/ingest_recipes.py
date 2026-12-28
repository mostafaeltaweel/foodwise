"""Real-data ETL: Ingest attributed recipes from TheMealDB API + Gemini 768-dim embeddings.

Enforces `AGENTS.md` §5 & §6:
- Zero synthetic recipes, images, instructions, or guessed gram conversions.
- Stores raw fetched meals in `data/raw/themealdb_recipes.json` (SHA-256 checksum)
  and caches embeddings in `data/raw/themealdb_embeddings.json`.
- Registers provenance in `public.data_sources` (`source_name='themealdb'`).
- Never drops an ingredient from allergen safety: unverified household measures
  (`cup`, `tbsp`, `tsp`, `to taste`, `pinch`) are preserved with an explicit
  `[UNVERIFIED_UNIT]` prefix on `display_note` so SQL fail-closed allergen checks
  see 100% of required ingredients while cost/deduction engines block unverified math.
- Uses `Decimal` exclusively (never `float`) for parsed quantities.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

from google import genai
from google.genai import types
import httpx
import psycopg
from psycopg.rows import dict_row

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services.barcode import USER_AGENT  # noqa: E402

THEMEALDB_BASE = "https://www.themealdb.com/api/json/v1/1"
RECIPES_RAW_PATH = ROOT_DIR / "data" / "raw" / "themealdb_recipes.json"
EMBEDDINGS_CACHE_PATH = ROOT_DIR / "data" / "raw" / "themealdb_embeddings.json"
SOURCE_NAME = "themealdb"
SOURCE_LICENSE = "TheMealDB Public API (free tier; non-commercial review required)"
DEFAULT_AREAS = (
    "Egyptian",
    "Lebanese",
    "Syrian",
    "Moroccan",
    "Tunisian",
    "Turkish",
    "Greek",
    "Italian",
    "Indian",
    "Mexican",
    "French",
    "Spanish",
    "American",
    "British",
    "Chinese",
    "Thai",
)
UNVERIFIED_PREFIX = "[UNVERIFIED_UNIT] "
TASTE_ONLY_PREFIX = "[TASTE_ONLY] "

EU14_CODES: tuple[str, ...] = (
    "celery",
    "crustaceans",
    "eggs",
    "fish",
    "gluten",
    "lupin",
    "milk",
    "molluscs",
    "mustard",
    "peanuts",
    "sesame",
    "soybeans",
    "sulphites",
    "tree_nuts",
)

# Universal liquid-only volumetric conversions stored in public.unit_conversions
# (dry 'g' ingredients stay blocked because units.py requires to_canonical_unit match)
_LIQUID_UNIT_CONVERSIONS: tuple[tuple[str, Decimal, str], ...] = (
    ("tsp", Decimal("5.0000"), "1 metric/culinary teaspoon (liquid) = 5 ml"),
    ("teaspoon", Decimal("5.0000"), "1 metric/culinary teaspoon (liquid) = 5 ml"),
    ("teaspoons", Decimal("5.0000"), "1 metric/culinary teaspoon (liquid) = 5 ml"),
    ("tbsp", Decimal("15.0000"), "1 tablespoon (liquid) = 15 ml"),
    ("tbs", Decimal("15.0000"), "1 tablespoon (liquid) = 15 ml"),
    ("tblsp", Decimal("15.0000"), "1 tablespoon (liquid) = 15 ml"),
    ("tablespoon", Decimal("15.0000"), "1 tablespoon (liquid) = 15 ml"),
    ("tablespoons", Decimal("15.0000"), "1 tablespoon (liquid) = 15 ml"),
    ("cup", Decimal("240.0000"), "1 standard cup (liquid) = 240 ml"),
    ("cups", Decimal("240.0000"), "1 standard cup (liquid) = 240 ml"),
)

# Unambiguous single-ingredient EU-14 declarations (compound blends stay UNKNOWN)
_PURE_FREE_ALL_EU14_SLUGS: frozenset[str] = frozenset(
    {
        "chicken_breast",
        "chicken_thighs",
        "ground_beef",
        "lamb",
        "lamb_leg",
        "lamb_mince",
        "white_rice",
        "red_lentils",
        "chickpeas",
        "fava_beans",
        "olive_oil",
        "sunflower_oil",
        "tomato",
        "onion",
        "garlic",
        "potato",
        "allspice",
        "apricot",
        "butternut_squash",
        "cardamom",
        "carrots",
        "cayenne_pepper",
        "cilantro",
        "cinnamon",
        "clove",
        "coriander",
        "courgettes",
        "cucumber",
        "cumin",
        "egg_plants",
        "fennel_bulb",
        "ginger",
        "green_beans",
        "green_pepper",
        "honey",
        "kale",
        "lemon",
        "lemon_juice",
        "lettuce",
        "lime",
        "mint",
        "mulukhiyah",
        "orange",
        "orange_blossom_water",
        "paprika",
        "parsley",
        "pepper",
        "pul_biber",
        "pumpkin",
        "red_chilli",
        "red_pepper",
        "rocket",
        "romano_pepper",
        "saffron",
        "salt",
        "spinach",
        "spring_onions",
        "sugar",
        "vine_leaves",
        "water",
        "yeast",
        "yellow_pepper",
        "apple",
        "avocado",
        "banana",
        "basil",
        "bell_pepper",
        "broccoli",
        "cauliflower",
        "green_peas",
        "mushrooms",
        "oregano",
        "sweetcorn",
        "sweet_potato",
        "thyme",
        "turmeric",
        "zucchini",
        "eggplant",
        "corn",
    }
)

_SINGLE_ALLERGEN_SLUGS: dict[str, str] = {
    "eggs": "eggs",
    "egg_yolks": "eggs",
    "milk_whole": "milk",
    "yogurt_plain": "milk",
    "white_cheese": "milk",
    "butter": "milk",
    "mascarpone": "milk",
    "mozzarella": "milk",
    "cheddar": "milk",
    "parmesan": "milk",
    "almonds": "tree_nuts",
    "cashew_nuts": "tree_nuts",
    "walnuts": "tree_nuts",
    "tuna": "fish",
    "salmon": "fish",
    "shrimp": "crustaceans",
    "prawns": "crustaceans",
    "tahini": "sesame",
    "wheat_flour": "gluten",
    "oats": "gluten",
}

_NEW_ARABIC_NAMES: dict[str, str] = {
    "salmon": "سلمون",
    "tuna": "تونة",
    "shrimp": "جمبري",
    "prawns": "جمبري",
    "lamb": "لحم ضأن",
    "spinach": "سبانخ",
    "broccoli": "بروكلي",
    "cauliflower": "قرنبيط",
    "zucchini": "كوسة",
    "eggplant": "باذنجان",
    "bell_pepper": "فلفل رومي",
    "carrots": "جزر",
    "mushrooms": "مشروم",
    "oats": "شوفان",
    "sweet_potato": "بطاطا حلوة",
    "honey": "عسل أبيض",
    "mozzarella": "جبنة موزاريلا",
    "cheddar": "جبنة شيدر",
    "parmesan": "جبنة بارميزان",
    "almonds": "لوز",
    "walnuts": "عين جمل",
    "green_peas": "بازلاء خضراء",
    "sweetcorn": "ذرة حلوة",
    "corn": "ذرة",
    "apple": "تفاح",
    "banana": "موز",
    "orange": "برتقال",
    "avocado": "أفوكادو",
    "basil": "ريحان",
    "mint": "نعناع",
    "thyme": "زعتر",
    "oregano": "أوريجانو",
    "paprika": "بابريكا",
    "turmeric": "كركم",
    "cinnamon": "قرفة",
    "ginger": "زنجبيل",
    "cumin": "كمون",
    "coriander": "كزبرة",
    "cucumber": "خيار",
    "lettuce": "خس",
    "lemon": "ليمون",
    "lime": "ليمون أخضر",
    "sugar": "سكر",
    "salt": "ملح",
    "pepper": "فلفل أسود",
    "parsley": "بقدونس",
}

_PARTIAL_FREE_EXCEPT_SULPHITES: frozenset[str] = frozenset(
    {"dried_apricots", "white_wine_vinegar"}
)
_VEGETABLE_OIL_FREE_CODES: tuple[str, ...] = (
    "celery",
    "crustaceans",
    "eggs",
    "fish",
    "gluten",
    "lupin",
    "milk",
    "molluscs",
    "mustard",
    "sulphites",
)
_PINE_NUTS_FREE_CODES: tuple[str, ...] = tuple(
    c for c in EU14_CODES if c != "tree_nuts"
)
_CONTAINS_ONLY_SLUGS: dict[str, tuple[str, ...]] = {
    "couscous": ("gluten",),
    "filo_pastry": ("gluten",),
    "noodles": ("gluten",),
    "pasta_dry": ("gluten",),
    "baladi_bread": ("gluten",),
    "meringue_nests": ("eggs",),
}

_ORPHAN_DUPLICATE_SLUGS: tuple[str, ...] = (
    "red_onions",
    "small_potatoes",
    "cherry_tomatoes",
    "unsalted_butter",
    "lemons",
    "chopped_parsley",
    "kosher_salt",
    "black_pepper",
    "caster_sugar",
)

_QTY_QUANT = Decimal("0.001")
_MIN_QTY = Decimal("0.001")
_EMBED_BATCH_SIZE = 15

# Authentic Arabic names ONLY for the 8 Egyptian classics on TheMealDB
_EGYPTIAN_ARABIC_TITLES: dict[str, str] = {
    "Egyptian Fatteh": "فتة مصرية",
    "Feteer Meshaltet": "فطير مشلتت",
    "Ful Medames": "فول مدمس",
    "Koshari": "كشري مصري",
    "Mulukhiyah": "ملوخية",
    "Shakshuka": "شكشوكة",
    "Shawarma": "شاورما",
    "Tamiya": "طعمية",
}

# Exact mapping of common TheMealDB ingredient strings -> existing 20 canonical slugs
_CANONICAL_SLUG_MAP: dict[str, str] = {
    "chicken": "chicken_breast",
    "chicken breast": "chicken_breast",
    "chicken breasts": "chicken_breast",
    "boneless skinless chicken breasts": "chicken_breast",
    "beef": "ground_beef",
    "ground beef": "ground_beef",
    "minced beef": "ground_beef",
    "egg": "eggs",
    "eggs": "eggs",
    "milk": "milk_whole",
    "whole milk": "milk_whole",
    "yogurt": "yogurt_plain",
    "greek yogurt": "yogurt_plain",
    "plain yogurt": "yogurt_plain",
    "feta": "white_cheese",
    "feta cheese": "white_cheese",
    "white cheese": "white_cheese",
    "butter": "butter",
    "ghee": "butter",
    "unsalted butter": "butter",
    "salted butter": "butter",
    "rice": "white_rice",
    "white rice": "white_rice",
    "basmati rice": "white_rice",
    "brown lentils": "red_lentils",
    "red lentils": "red_lentils",
    "lentils": "red_lentils",
    "chickpeas": "chickpeas",
    "garbanzo beans": "chickpeas",
    "fava beans": "fava_beans",
    "broad beans": "fava_beans",
    "flour": "wheat_flour",
    "plain flour": "wheat_flour",
    "all purpose flour": "wheat_flour",
    "all-purpose flour": "wheat_flour",
    "pasta": "pasta_dry",
    "macaroni": "pasta_dry",
    "spaghetti": "pasta_dry",
    "pita bread": "baladi_bread",
    "pitta bread": "baladi_bread",
    "baladi bread": "baladi_bread",
    "flatbread": "baladi_bread",
    "tahini": "tahini",
    "olive oil": "olive_oil",
    "extra virgin olive oil": "olive_oil",
    "tomato": "tomato",
    "tomatoes": "tomato",
    "chopped tomatoes": "tomato",
    "cherry tomatoes": "tomato",
    "plum tomatoes": "tomato",
    "onion": "onion",
    "onions": "onion",
    "red onion": "onion",
    "red onions": "onion",
    "yellow onion": "onion",
    "chopped onion": "onion",
    "diced onion": "onion",
    "garlic": "garlic",
    "garlic clove": "garlic",
    "garlic cloves": "garlic",
    "minced garlic": "garlic",
    "potato": "potato",
    "potatoes": "potato",
    "small potatoes": "potato",
    "new potatoes": "potato",
    "lemons": "lemon",
    "chopped parsley": "parsley",
    "fresh parsley": "parsley",
    "kosher salt": "salt",
    "sea salt": "salt",
    "table salt": "salt",
    "black pepper": "pepper",
    "ground black pepper": "pepper",
    "white pepper": "pepper",
    "caster sugar": "sugar",
    "granulated sugar": "sugar",
    "white sugar": "sugar",
}

_LIQUID_ML_SLUGS: frozenset[str] = frozenset(
    {
        "water",
        "milk_whole",
        "olive_oil",
        "vegetable_oil",
        "sunflower_oil",
        "lemon_juice",
        "orange_blossom_water",
        "white_wine_vinegar",
        "vanilla_extract",
    }
)
_PCS_SLUGS: frozenset[str] = frozenset(
    {
        "eggs",
        "baladi_bread",
        "lemon",
        "lime",
        "orange",
        "egg_plants",
        "fennel_bulb",
        "romano_pepper",
        "green_pepper",
        "red_pepper",
        "yellow_pepper",
        "red_chilli",
        "courgettes",
        "cucumber",
    }
)


def _expected_canonical_unit(slug: str) -> str:
    if slug in _LIQUID_ML_SLUGS:
        return "ml"
    if slug in _PCS_SLUGS:
        return "pcs"
    return "g"

_UNICODE_FRACTIONS = {
    "½": " 1/2 ",
    "¼": " 1/4 ",
    "¾": " 3/4 ",
    "⅓": " 1/3 ",
    "⅔": " 2/3 ",
    "⅛": " 1/8 ",
}

# Exact universal mass/volume conversions (never guesses cup/tbsp/tsp grams)
_EXACT_MASS_TO_G: dict[str, Decimal] = {
    "g": Decimal("1"),
    "gram": Decimal("1"),
    "grams": Decimal("1"),
    "kg": Decimal("1000"),
    "kilogram": Decimal("1000"),
    "kilograms": Decimal("1000"),
    "lb": Decimal("453.592"),
    "lbs": Decimal("453.592"),
    "pound": Decimal("453.592"),
    "pounds": Decimal("453.592"),
    "oz": Decimal("28.3495"),
    "ounce": Decimal("28.3495"),
    "ounces": Decimal("28.3495"),
}
_EXACT_VOL_TO_ML: dict[str, Decimal] = {
    "ml": Decimal("1"),
    "milliliter": Decimal("1"),
    "milliliters": Decimal("1"),
    "millilitres": Decimal("1"),
    "l": Decimal("1000"),
    "liter": Decimal("1000"),
    "liters": Decimal("1000"),
    "litre": Decimal("1000"),
    "litres": Decimal("1000"),
}
_EXACT_LIQUID_SPOON_CUP_TO_ML: dict[str, Decimal] = {
    "tsp": Decimal("5"),
    "teaspoon": Decimal("5"),
    "teaspoons": Decimal("5"),
    "tbsp": Decimal("15"),
    "tbs": Decimal("15"),
    "tblsp": Decimal("15"),
    "tablespoon": Decimal("15"),
    "tablespoons": Decimal("15"),
    "cup": Decimal("240"),
    "cups": Decimal("240"),
}
_TASTE_ONLY_TOKENS: frozenset[str] = frozenset(
    {
        "pinch",
        "pinches",
        "dash",
        "dashes",
        "splash",
        "to taste",
        "as required",
        "garnish",
        "sprinkling",
        "spinkling",
        "sprinking",
    }
)
_COUNT_DESCRIPTORS: frozenset[str] = frozenset(
    {
        "",
        "pcs",
        "pc",
        "piece",
        "pieces",
        "whole",
        "small",
        "medium",
        "large",
        "skinned",
        "chopped",
        "sliced",
        "diced",
        "finely",
    }
)

_NUMBER_RE = re.compile(
    r"^\s*(?:(\d+)\s+(\d+)/(\d+)|(\d+)/(\d+)|(\d+(?:\.\d+)?))(?:\s*[-–to]+\s*\d+(?:\.\d+)?)?\s*(.*)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedIngredient:
    slug: str
    name_en: str
    quantity: Decimal
    unit: str
    canonical_qty: Decimal
    canonical_unit: str
    display_note: str | None
    measure_status: str  # 'verified' | 'taste_only' | 'unverified'

    @property
    def is_verified_unit(self) -> bool:
        return self.measure_status == "verified"


@dataclass(frozen=True)
class ParsedRecipe:
    meal_id: str
    slug: str
    title_ar: str
    title_en: str
    cuisine: str
    instructions_en: str | None
    image_url: str | None
    source_url: str
    youtube_query: str | None
    tags: list[str]
    ingredients: list[ParsedIngredient]

    def embedding_text(self) -> str:
        ing_names = ", ".join(item.name_en for item in self.ingredients)
        parts = [
            self.title_ar,
            self.title_en,
            f"cuisine: {self.cuisine}",
            f"ingredients: {ing_names}",
        ]
        if self.tags:
            parts.append(f"tags: {', '.join(self.tags)}")
        return " | ".join(parts)


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_https_url(value: Any) -> str | None:
    text = _clean_text(value)
    if text and text.startswith("https://"):
        return text
    return None


def _parse_decimal_measure(
    raw_measure: str | None,
    *,
    target_canonical_unit: str = "g",
) -> tuple[Decimal, str, Decimal, str, str]:
    """Return `(quantity, unit, canonical_qty, canonical_unit, measure_status)` using Decimal."""
    cleaned = (raw_measure or "").strip()
    if not cleaned:
        return Decimal("1.000"), "unspec", Decimal("1.000"), target_canonical_unit, "unverified"

    normalized = cleaned
    for sym, rep in _UNICODE_FRACTIONS.items():
        normalized = normalized.replace(sym, rep)
    normalized = re.sub(r"(\d)\s+and\s+(\d+/\d+)", r"\1 \2", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    lower_norm = normalized.lower()

    match = _NUMBER_RE.match(normalized)
    if not match:
        if any(
            lower_norm == tok or lower_norm.startswith(f"{tok} ")
            for tok in _TASTE_ONLY_TOKENS
        ):
            return (
                Decimal("1.000"),
                lower_norm[:32],
                Decimal("1.000"),
                target_canonical_unit,
                "taste_only",
            )
        return (
            Decimal("1.000"),
            (cleaned[:32].lower() or "unspec"),
            Decimal("1.000"),
            target_canonical_unit,
            "unverified",
        )

    try:
        if match.group(1) and match.group(2) and match.group(3):
            denom = Decimal(match.group(3))
            if denom == 0:
                return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), target_canonical_unit, "unverified"
            value = Decimal(match.group(1)) + (Decimal(match.group(2)) / denom)
        elif match.group(4) and match.group(5):
            denom = Decimal(match.group(5))
            if denom == 0:
                return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), target_canonical_unit, "unverified"
            value = Decimal(match.group(4)) / denom
        else:
            value = Decimal(match.group(6))
    except InvalidOperation:
        return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), target_canonical_unit, "unverified"

    if value <= Decimal("0"):
        return Decimal("1.000"), cleaned[:32].lower(), Decimal("1.000"), target_canonical_unit, "unverified"

    qty = max(_MIN_QTY, value.quantize(_QTY_QUANT, rounding=ROUND_HALF_UP))
    rest = (match.group(7) or "").strip().lower()
    first_unit_tok = re.split(r"[\s,;()/]+", rest, maxsplit=1)[0] if rest else ""

    if first_unit_tok in _TASTE_ONLY_TOKENS:
        return qty, first_unit_tok[:32], Decimal("1.000"), target_canonical_unit, "taste_only"

    if first_unit_tok in _EXACT_MASS_TO_G:
        grams = max(
            _MIN_QTY,
            (value * _EXACT_MASS_TO_G[first_unit_tok]).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP),
        )
        return qty, first_unit_tok[:32], grams, "g", "verified"

    if first_unit_tok in _EXACT_VOL_TO_ML:
        ml = max(
            _MIN_QTY,
            (value * _EXACT_VOL_TO_ML[first_unit_tok]).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP),
        )
        return qty, first_unit_tok[:32], ml, "ml", "verified"

    if target_canonical_unit == "ml" and first_unit_tok in _EXACT_LIQUID_SPOON_CUP_TO_ML:
        ml = max(
            _MIN_QTY,
            (value * _EXACT_LIQUID_SPOON_CUP_TO_ML[first_unit_tok]).quantize(
                _QTY_QUANT, rounding=ROUND_HALF_UP
            ),
        )
        return qty, first_unit_tok[:32], ml, "ml", "verified"

    if target_canonical_unit == "pcs" and first_unit_tok in _COUNT_DESCRIPTORS:
        return qty, (first_unit_tok or "pcs")[:32], qty, "pcs", "verified"

    # Dry household measures (cup flour/rice/sugar), garlic cloves, cans, etc. — never guess grams!
    return qty, (first_unit_tok or "unspec")[:32], Decimal("1.000"), target_canonical_unit, "unverified"


def _parse_meal(meal: Mapping[str, Any]) -> ParsedRecipe | None:
    meal_id = _clean_text(meal.get("idMeal"))
    title_en = _clean_text(meal.get("strMeal"))
    if not meal_id or not title_en:
        return None

    area = (_clean_text(meal.get("strArea")) or "international").lower()
    title_ar = _EGYPTIAN_ARABIC_TITLES.get(title_en, title_en)
    raw_tags = _clean_text(meal.get("strTags")) or ""
    tags = [t.strip().lower() for t in raw_tags.split(",") if t.strip()]
    category = _clean_text(meal.get("strCategory"))
    if category and category.lower() not in tags:
        tags.append(category.lower())

    source_url = _clean_https_url(meal.get("strSource")) or (
        f"https://www.themealdb.com/meal/{meal_id}"
    )
    image_url = _clean_https_url(meal.get("strMealThumb"))
    youtube_url = _clean_https_url(meal.get("strYoutube"))
    youtube_query = youtube_url or f"{title_ar} {title_en} recipe"

    ingredients: list[ParsedIngredient] = []
    for idx in range(1, 21):
        ing_name = _clean_text(meal.get(f"strIngredient{idx}"))
        if not ing_name:
            continue
        raw_measure = _clean_text(meal.get(f"strMeasure{idx}"))
        lower_name = ing_name.lower()
        slug = _CANONICAL_SLUG_MAP.get(lower_name) or _slugify(ing_name)
        if not slug:
            continue

        target_unit = _expected_canonical_unit(slug[:120])
        qty, unit, canon_qty, canon_unit, measure_status = _parse_decimal_measure(
            raw_measure,
            target_canonical_unit=target_unit,
        )
        note_base = f"{raw_measure} {ing_name}".strip() if raw_measure else ing_name
        if measure_status == "verified":
            display_note = note_base
        elif measure_status == "taste_only":
            display_note = f"{TASTE_ONLY_PREFIX}{note_base}"
        else:
            display_note = f"{UNVERIFIED_PREFIX}{note_base}"

        ingredients.append(
            ParsedIngredient(
                slug=slug[:120],
                name_en=ing_name[:150],
                quantity=qty,
                unit=unit,
                canonical_qty=canon_qty,
                canonical_unit=canon_unit,
                display_note=display_note[:255],
                measure_status=measure_status,
            )
        )

    if not ingredients:
        return None

    return ParsedRecipe(
        meal_id=meal_id,
        slug=f"themealdb_{meal_id}_{_slugify(title_en)}"[:120],
        title_ar=title_ar,
        title_en=title_en,
        cuisine=area,
        instructions_en=_clean_text(meal.get("strInstructions")),
        image_url=image_url,
        source_url=source_url,
        youtube_query=youtube_query,
        tags=tags,
        ingredients=ingredients,
    )


def fetch_or_load_themealdb(
    *,
    areas: tuple[str, ...],
    limit: int,
    use_cache: bool,
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], list[ParsedRecipe], str]:
    """Fetch real meals from TheMealDB API v1 (or load raw cache) prioritizing Egyptian classics."""
    raw_meals: list[dict[str, Any]] = []
    if use_cache and RECIPES_RAW_PATH.exists():
        loaded = json.loads(RECIPES_RAW_PATH.read_text(encoding="utf-8"))
        cached = loaded.get("meals", []) if isinstance(loaded, dict) else []
        if len(cached) >= limit:
            raw_meals = cached[:limit]

    if not raw_meals:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        seen_ids: set[str] = set()
        with httpx.Client(timeout=timeout_seconds, headers=headers) as client:
            for area in areas:
                if len(raw_meals) >= limit:
                    break
                r_list = client.get(f"{THEMEALDB_BASE}/filter.php", params={"a": area})
                r_list.raise_for_status()
                stubs = r_list.json().get("meals") or []
                for stub in stubs:
                    if len(raw_meals) >= limit:
                        break
                    meal_id = _clean_text(stub.get("idMeal"))
                    if not meal_id or meal_id in seen_ids:
                        continue
                    seen_ids.add(meal_id)
                    time.sleep(0.15)
                    r_detail = client.get(f"{THEMEALDB_BASE}/lookup.php", params={"i": meal_id})
                    r_detail.raise_for_status()
                    details = r_detail.json().get("meals") or []
                    if details and isinstance(details[0], dict):
                        raw_meals.append(details[0])

        RECIPES_RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "source_name": SOURCE_NAME,
            "source_url": f"{THEMEALDB_BASE}/filter.php",
            "license": SOURCE_LICENSE,
            "areas": list(areas),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "meals": raw_meals,
        }
        encoded = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        RECIPES_RAW_PATH.write_bytes(encoded)
        checksum = hashlib.sha256(encoded).hexdigest()
    else:
        checksum = hashlib.sha256(RECIPES_RAW_PATH.read_bytes()).hexdigest()

    parsed: list[ParsedRecipe] = []
    for meal in raw_meals:
        rec = _parse_meal(meal)
        if rec is not None:
            parsed.append(rec)
    return raw_meals, parsed, checksum


def generate_or_load_embeddings(
    recipes: list[ParsedRecipe],
    *,
    api_key: str,
    model_name: str,
    dimensions: int,
    use_cache: bool,
) -> dict[str, list[float]]:
    """Generate/cache 768-dim Gemini embeddings for every recipe."""
    cached: dict[str, list[float]] = {}
    if EMBEDDINGS_CACHE_PATH.exists():
        loaded = json.loads(EMBEDDINGS_CACHE_PATH.read_text(encoding="utf-8"))
        raw_map = loaded.get("embeddings", {}) if isinstance(loaded, dict) else {}
        cached = {
            k: v
            for k, v in raw_map.items()
            if isinstance(v, list) and len(v) == dimensions
        }

    missing = [rec for rec in recipes if rec.slug not in cached]
    if missing:
        client = genai.Client(api_key=api_key)
        try:
            for start in range(0, len(missing), _EMBED_BATCH_SIZE):
                batch = missing[start : start + _EMBED_BATCH_SIZE]
                texts = [rec.embedding_text() for rec in batch]
                resp = None
                for attempt in range(4):
                    try:
                        resp = client.models.embed_content(
                            model=model_name,
                            contents=texts,
                            config=types.EmbedContentConfig(output_dimensionality=dimensions),
                        )
                        break
                    except Exception as exc:
                        msg = str(exc)
                        if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 3:
                            wait_s = 65
                            print(f"Embedding rate limit (429); sleeping {wait_s}s before retry {attempt + 2}/4...")
                            time.sleep(wait_s)
                            continue
                        raise
                if resp is None or not resp.embeddings or len(resp.embeddings) != len(batch):
                    raise RuntimeError(
                        f"Expected {len(batch)} embeddings, got {len(resp.embeddings or []) if resp else 0}"
                    )
                for rec, emb_obj in zip(batch, resp.embeddings, strict=True):
                    vec = list(emb_obj.values)
                    if len(vec) != dimensions:
                        raise RuntimeError(
                            f"Embedding dim mismatch for {rec.slug}: expected {dimensions}, got {len(vec)}"
                        )
                    cached[rec.slug] = vec
                # Gentle pacing for Gemini free-tier (100 embed requests/min)
                if start + _EMBED_BATCH_SIZE < len(missing):
                    time.sleep(10)
        finally:
            EMBEDDINGS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            EMBEDDINGS_CACHE_PATH.write_text(
                json.dumps(
                    {
                        "model": model_name,
                        "dimensions": dimensions,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "embeddings": cached,
                    }
                ),
                encoding="utf-8",
            )
    return {rec.slug: cached[rec.slug] for rec in recipes if rec.slug in cached}


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def _eu14_declarations_for_slug(slug: str) -> list[tuple[str, str]]:
    """Return strictly unambiguous `(allergen_code, relation_type)` pairs for EU-14 single items."""
    if slug in _PURE_FREE_ALL_EU14_SLUGS:
        return [(code, "free_of") for code in EU14_CODES]
    if slug in _SINGLE_ALLERGEN_SLUGS:
        present = _SINGLE_ALLERGEN_SLUGS[slug]
        return [
            (code, "contains" if code == present else "free_of")
            for code in EU14_CODES
        ]
    if slug in _PARTIAL_FREE_EXCEPT_SULPHITES:
        return [(code, "free_of") for code in EU14_CODES if code != "sulphites"]
    if slug == "vegetable_oil":
        return [(code, "free_of") for code in _VEGETABLE_OIL_FREE_CODES]
    if slug == "pine_nuts":
        return [(code, "free_of") for code in _PINE_NUTS_FREE_CODES]
    if slug in _CONTAINS_ONLY_SLUGS:
        return [(code, "contains") for code in _CONTAINS_ONLY_SLUGS[slug]]
    return []


def load_into_supabase(
    recipes: list[ParsedRecipe],
    embeddings: dict[str, list[float]],
    *,
    database_url: str,
    checksum: str,
    retrieved_at: datetime,
) -> dict[str, int]:
    """Load provenance, canonical ingredients, liquid conversions, EU-14 allergen metadata, and recipes."""
    source_version = f"v1-{retrieved_at.strftime('%Y-%m-%d')}-{checksum[:12]}"
    counts = {
        "new_ingredients": 0,
        "liquid_conversions_inserted": 0,
        "allergen_rows_inserted": 0,
        "orphan_duplicates_removed": 0,
        "recipes_upserted": 0,
        "recipe_ingredients_inserted": 0,
    }

    with psycopg.connect(database_url, row_factory=dict_row, prepare_threshold=None) as conn:
        with conn.transaction():
            ds_row = conn.execute(
                """
                INSERT INTO public.data_sources (
                    source_name, source_url, license, retrieved_at,
                    source_version, checksum, verification_status, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'needs_review', %s)
                ON CONFLICT (source_name, source_version) DO UPDATE SET
                    checksum = EXCLUDED.checksum,
                    retrieved_at = EXCLUDED.retrieved_at,
                    notes = EXCLUDED.notes
                RETURNING id
                """,
                (
                    SOURCE_NAME,
                    f"{THEMEALDB_BASE}/filter.php",
                    SOURCE_LICENSE,
                    retrieved_at,
                    source_version,
                    checksum,
                    f"Fetched {len(recipes)} attributed recipes from TheMealDB API v1",
                ),
            ).fetchone()
            ds_id = ds_row["id"]

            # Seed universal liquid-only volumetric conversions (never guesses dry goods in grams)
            for from_unit, factor, note in _LIQUID_UNIT_CONVERSIONS:
                res = conn.execute(
                    """
                    INSERT INTO public.unit_conversions (
                        ingredient_id, from_unit, to_canonical_unit, factor, is_verified, notes
                    )
                    VALUES (NULL, %s, 'ml', %s, true, %s)
                    ON CONFLICT ((lower(from_unit)), to_canonical_unit)
                        WHERE ingredient_id IS NULL DO NOTHING
                    """,
                    (from_unit, factor, note),
                )
                counts["liquid_conversions_inserted"] += res.rowcount or 0

            # Ensure every referenced ingredient slug exists with proper canonical unit
            existing_rows = conn.execute(
                "SELECT id, slug, category, canonical_unit FROM public.ingredients"
            ).fetchall()
            slug_to_id: dict[str, Any] = {row["slug"]: row["id"] for row in existing_rows}
            existing_meta: dict[str, tuple[str, str]] = {
                row["slug"]: (row["category"], row["canonical_unit"]) for row in existing_rows
            }

            for rec in recipes:
                for ing in rec.ingredients:
                    expected_unit = _expected_canonical_unit(ing.slug)
                    if ing.slug in slug_to_id:
                        cat, cur_unit = existing_meta[ing.slug]
                        if cat == "general" and cur_unit != expected_unit:
                            conn.execute(
                                """
                                UPDATE public.ingredients
                                SET canonical_unit = %s
                                WHERE id = %s AND category = 'general'
                                """,
                                (expected_unit, slug_to_id[ing.slug]),
                            )
                            existing_meta[ing.slug] = (cat, expected_unit)
                        continue
                    inserted = conn.execute(
                        """
                        INSERT INTO public.ingredients (
                            slug, name_en, name_ar, category,
                            canonical_unit, is_perishable, default_storage, is_active
                        )
                        VALUES (%s, %s, %s, 'general', %s, false, 'pantry', true)
                        ON CONFLICT (slug) DO NOTHING
                        RETURNING id
                        """,
                        (ing.slug, ing.name_en, _NEW_ARABIC_NAMES.get(ing.slug, ing.name_en), expected_unit),
                    ).fetchone()
                    if inserted is not None:
                        slug_to_id[ing.slug] = inserted["id"]
                        existing_meta[ing.slug] = ("general", expected_unit)
                        counts["new_ingredients"] += 1
                    else:
                        found = conn.execute(
                            "SELECT id, category, canonical_unit FROM public.ingredients WHERE slug = %s LIMIT 1",
                            (ing.slug,),
                        ).fetchone()
                        slug_to_id[ing.slug] = found["id"]
                        existing_meta[ing.slug] = (found["category"], found["canonical_unit"])

            # Seed unambiguous EU-14 single-ingredient allergen declarations (ON CONFLICT DO NOTHING)
            for slug, ing_id in slug_to_id.items():
                declarations = _eu14_declarations_for_slug(slug)
                for allergen_code, relation_type in declarations:
                    res = conn.execute(
                        """
                        INSERT INTO public.ingredient_allergens (
                            ingredient_id, allergen_code, relation_type,
                            data_source_id, source, is_verified, verified_at
                        )
                        VALUES (%s, %s, %s, %s, 'eu14_single_ingredient_reference', true, %s)
                        ON CONFLICT (ingredient_id, allergen_code) DO NOTHING
                        """,
                        (ing_id, allergen_code, relation_type, ds_id, retrieved_at),
                    )
                    counts["allergen_rows_inserted"] += res.rowcount or 0

            for rec in recipes:
                vec = embeddings.get(rec.slug)
                vec_str = _vector_literal(vec) if vec is not None else None
                rec_row = conn.execute(
                    """
                    INSERT INTO public.recipes (
                        slug, title_ar, title_en, cuisine, servings,
                        instructions_en, tags, data_source_id, source,
                        source_url, image_url, license_status, youtube_query,
                        embedding, is_verified
                    )
                    VALUES (
                        %s, %s, %s, %s, 4,
                        %s, %s, %s, 'themealdb',
                        %s, %s, 'needs_review', %s,
                        %s::extensions.vector(768), false
                    )
                    ON CONFLICT (slug) DO UPDATE SET
                        title_ar = EXCLUDED.title_ar,
                        title_en = EXCLUDED.title_en,
                        cuisine = EXCLUDED.cuisine,
                        instructions_en = EXCLUDED.instructions_en,
                        tags = EXCLUDED.tags,
                        data_source_id = EXCLUDED.data_source_id,
                        source_url = EXCLUDED.source_url,
                        image_url = EXCLUDED.image_url,
                        youtube_query = EXCLUDED.youtube_query,
                        embedding = COALESCE(EXCLUDED.embedding, public.recipes.embedding)
                    RETURNING id
                    """,
                    (
                        rec.slug,
                        rec.title_ar,
                        rec.title_en,
                        rec.cuisine,
                        rec.instructions_en,
                        rec.tags,
                        ds_id,
                        rec.source_url,
                        rec.image_url,
                        rec.youtube_query,
                        vec_str,
                    ),
                ).fetchone()
                recipe_id = rec_row["id"]
                counts["recipes_upserted"] += 1

                conn.execute(
                    "DELETE FROM public.recipe_ingredients WHERE recipe_id = %s",
                    (recipe_id,),
                )
                for ing in rec.ingredients:
                    conn.execute(
                        """
                        INSERT INTO public.recipe_ingredients (
                            recipe_id, ingredient_id, quantity, unit,
                            canonical_qty, canonical_unit, preparation_state,
                            is_optional, display_note
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'raw', false, %s)
                        """,
                        (
                            recipe_id,
                            slug_to_id[ing.slug],
                            ing.quantity,
                            ing.unit,
                            ing.canonical_qty,
                            ing.canonical_unit,
                            ing.display_note,
                        ),
                    )
                    counts["recipe_ingredients_inserted"] += 1

            # Safely remove unreferenced duplicate 'general' ingredient rows merged into canonical slugs
            del_res = conn.execute(
                """
                DELETE FROM public.ingredients i
                WHERE i.slug = ANY(%s)
                  AND i.category = 'general'
                  AND NOT EXISTS (SELECT 1 FROM public.recipe_ingredients ri WHERE ri.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.user_inventory ui WHERE ui.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.consumption_logs cl WHERE cl.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.product_nutrition pn WHERE pn.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.product_ingredient_matches pim WHERE pim.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.food_storage_rules fsr WHERE fsr.ingredient_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM public.unit_conversions uc WHERE uc.ingredient_id = i.id)
                """,
                (list(_ORPHAN_DUPLICATE_SLUGS),),
            )
            counts["orphan_duplicates_removed"] = del_res.rowcount or 0

    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest real recipes from TheMealDB API + Gemini 768-dim embeddings."
    )
    parser.add_argument("--limit", type=int, default=30, help="Target recipe count (1..300).")
    parser.add_argument(
        "--areas",
        default=",".join(DEFAULT_AREAS),
        help="Comma-separated TheMealDB cuisine areas.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Fetch & embed without DB writes.")
    parser.add_argument("--use-cache", action="store_true", help="Reuse cached raw JSON/embeddings.")
    parser.add_argument("--skip-embeddings", action="store_true", help="Skip Gemini embedding calls.")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 300:
        parser.error("--limit must be between 1 and 300")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    retrieved_at = datetime.now(timezone.utc)
    areas = tuple(a.strip() for a in args.areas.split(",") if a.strip())

    raw_meals, parsed_recipes, checksum = fetch_or_load_themealdb(
        areas=areas,
        limit=args.limit,
        use_cache=args.use_cache,
        timeout_seconds=max(settings.http_timeout_seconds, 20.0),
    )

    embeddings: dict[str, list[float]] = {}
    if not args.skip_embeddings:
        if settings.gemini_api_key is None:
            raise SystemExit("GEMINI_API_KEY missing in .env (or pass --skip-embeddings)")
        embeddings = generate_or_load_embeddings(
            parsed_recipes,
            api_key=settings.gemini_api_key.get_secret_value(),
            model_name=settings.gemini_embedding_model,
            dimensions=settings.embedding_dimensions,
            use_cache=args.use_cache,
        )

    total_ings = sum(len(r.ingredients) for r in parsed_recipes)
    verified_units = sum(
        1 for r in parsed_recipes for i in r.ingredients if i.measure_status == "verified"
    )
    taste_only_units = sum(
        1 for r in parsed_recipes for i in r.ingredients if i.measure_status == "taste_only"
    )
    unverified_units = sum(
        1 for r in parsed_recipes for i in r.ingredients if i.measure_status == "unverified"
    )
    with_images = sum(1 for r in parsed_recipes if r.image_url)

    print(f"RAW_SNAPSHOT: {RECIPES_RAW_PATH}")
    print(f"SHA256: {checksum}")
    print(f"RAW_FETCHED: {len(raw_meals)} | PARSED_RECIPES: {len(parsed_recipes)}")
    print(f"WITH_HTTPS_IMAGE: {with_images}/{len(parsed_recipes)}")
    print(f"EMBEDDINGS_768D: {len(embeddings)}/{len(parsed_recipes)}")
    print(
        f"INGREDIENT_ROWS: {total_ings} "
        f"(verified_units={verified_units}, taste_only_units={taste_only_units}, "
        f"unverified_units={unverified_units})"
    )

    for rec in parsed_recipes[:10]:
        print(
            f"  - {rec.cuisine} | {rec.title_ar} ({rec.title_en}) | "
            f"ings={len(rec.ingredients)} | img={bool(rec.image_url)} | src={rec.source_url}"
        )

    if args.dry_run:
        print("MODE: DRY_RUN (no database writes)")
        return 0

    counts = load_into_supabase(
        parsed_recipes,
        embeddings,
        database_url=settings.database_url.get_secret_value(),
        checksum=checksum,
        retrieved_at=retrieved_at,
    )
    print(
        f"LOADED_SUPABASE: new_ingredients={counts['new_ingredients']} "
        f"liquid_conversions={counts['liquid_conversions_inserted']} "
        f"allergen_rows={counts['allergen_rows_inserted']} "
        f"orphan_duplicates_removed={counts['orphan_duplicates_removed']} "
        f"recipes={counts['recipes_upserted']} "
        f"recipe_ingredients={counts['recipe_ingredients_inserted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
