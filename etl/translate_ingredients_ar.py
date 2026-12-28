"""Localize all English-only `public.ingredients.name_ar` rows into Egyptian Arabic.

Also seeds Egyptian colloquial aliases (`lang = 'arz'`) into `public.ingredient_aliases`
so searches like 'وراك', 'ملوخية', 'قوطة', 'فراخ', 'ليمون' match cleanly.

Usage:
    uv run --directory backend python ../etl/translate_ingredients_ar.py
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path
from typing import Any

import psycopg
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.copilot import DEFAULT_FALLBACK_MODELS  # noqa: E402


def _load_env_map() -> dict[str, str]:
    env_map: dict[str, str] = {}
    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_map[k.strip()] = v.strip().strip('"').strip("'")
    return env_map

_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
_BATCH_SIZE = 40

# Curated overrides for core Egyptian staples & screenshot examples
CURATED_OVERRIDES: dict[str, tuple[str, list[str]]] = {
    "chicken_thighs": ("أوراك دجاج", ["وراك", "وراك فراخ", "افخاد دجاج"]),
    "chicken_breasts": ("صدور دجاج", ["بانيه", "صدور فراخ"]),
    "chicken_breast": ("صدر دجاج", ["صدور فراخ", "بانيه"]),
    "chicken": ("دجاج", ["فراخ", "فرخة"]),
    "lemon": ("ليمون", ["لمون", "ليمون بلدي"]),
    "lemon_juice": ("عصير ليمون", ["عصير لمون", "مياه ليمون"]),
    "lime": ("ليمون أخضر", ["لمون اخضر", "لايم"]),
    "lime_juice": ("عصير ليمون أخضر", ["عصير لايم"]),
    "mulukhiyah": ("ملوخية", ["ملوخيه", "ملوخية خضراء", "ملوخية ناشفة"]),
    "red_chilli": ("فلفل أحمر حار", ["شطة", "فلفل حار", "قرن فلفل احمر"]),
    "green_chilli": ("فلفل أخضر حار", ["فلفل حار", "شطة خضراء"]),
    "vegetable_oil": ("زيت نباتي", ["زيت قلي", "زيت ذرة", "زيت عباد شمس"]),
    "olive_oil": ("زيت زيتون", ["زيت زتون"]),
    "aubergine": ("باذنجان", ["بتنجان", "بدنجان"]),
    "courgettes": ("كوسة", ["كوسه"]),
    "spring_onions": ("بصل أخضر", ["بصل اخضر"]),
    "vine_leaves": ("ورق عنب", ["ورق عنب"]),
}


class TranslatedIngredient(BaseModel):
    slug: str
    name_ar: str = Field(min_length=2, max_length=120)
    arz_aliases: list[str] = Field(default_factory=list, max_length=4)


class TranslationBatch(BaseModel):
    items: list[TranslatedIngredient]


def _translate_batch(
    client: genai.Client,
    model_candidates: list[str],
    rows: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    listing = "\n".join(f"- slug: {r['slug']} | name_en: {r['name_en']}" for r in rows)
    prompt = (
        "Translate each cooking ingredient below into natural, concise Egyptian Arabic "
        "(`name_ar`) suitable for an Egyptian grocery & meal planning app. "
        "Also provide 1-3 short Egyptian colloquial search aliases (`arz_aliases`) without duplicates "
        "(e.g. for 'Chicken Thighs' -> name_ar='أوراك دجاج', arz_aliases=['وراك','وراك فراخ']; "
        "for 'Eggplant' -> 'باذنجان', ['بتنجان']; for 'Cilantro' -> 'كزبرة', ['كسبرة']). "
        "Every `name_ar` MUST contain Arabic script only (no English fallback). "
        "Keep every exact `slug` unchanged.\n\n"
        f"{listing}"
    )

    last_err: Exception | None = None
    for attempt in range(3):
        for model_name in model_candidates:
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=TranslationBatch,
                        temperature=0.1,
                    ),
                )
                if not resp.text:
                    continue
                parsed = TranslationBatch.model_validate_json(resp.text)
                out: dict[str, tuple[str, list[str]]] = {}
                for item in parsed.items:
                    ar = item.name_ar.strip()
                    if not _ARABIC_RE.search(ar):
                        continue
                    aliases = [a.strip() for a in item.arz_aliases if a.strip() and _ARABIC_RE.search(a)]
                    out[item.slug.strip()] = (ar, aliases)
                return out
            except Exception as exc:
                last_err = exc
                msg = str(exc).lower()
                if "429" in msg or "resource_exhausted" in msg:
                    time.sleep(15)
                continue
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"Translation batch failed after retries: {last_err}")


def main() -> None:
    import os

    env_map = _load_env_map()
    gemini_key = os.getenv("GEMINI_API_KEY") or env_map.get("GEMINI_API_KEY")
    db_url = os.getenv("DATABASE_URL") or env_map.get("DATABASE_URL")
    primary_model = os.getenv("GEMINI_MODEL") or env_map.get("GEMINI_MODEL") or "gemini-2.5-flash"
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY is required")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required")

    client = genai.Client(api_key=gemini_key)
    model_candidates = [primary_model] + [
        m for m in DEFAULT_FALLBACK_MODELS if m != primary_model
    ]

    with psycopg.connect(db_url, prepare_threshold=None) as conn:
        pending = conn.execute(
            """
            SELECT id, slug, name_en, name_ar
            FROM public.ingredients
            WHERE is_active = true
              AND name_ar !~ '[\u0600-\u06FF]'
            ORDER BY slug ASC
            """
        ).fetchall()

        print(f"Found {len(pending)} active ingredients without Arabic name_ar.")
        if not pending:
            return

        updated_count = 0
        alias_count = 0
        to_llm: list[dict[str, Any]] = []

        for row_id, slug, name_en, name_ar in pending:
            if slug in CURATED_OVERRIDES:
                ar, aliases = CURATED_OVERRIDES[slug]
                conn.execute(
                    "UPDATE public.ingredients SET name_ar = %s WHERE id = %s",
                    (ar, row_id),
                )
                updated_count += 1
                for alias in set([ar, *aliases]):
                    res = conn.execute(
                        """
                        INSERT INTO public.ingredient_aliases (ingredient_id, alias, lang, source, is_verified)
                        VALUES (%s, %s, 'arz', 'etl_ar_localization', true)
                        ON CONFLICT DO NOTHING
                        """,
                        (row_id, alias),
                    )
                    alias_count += res.rowcount or 0
            else:
                to_llm.append({"id": row_id, "slug": slug, "name_en": name_en, "name_ar": name_ar})
        conn.commit()
        print(f"Curated overrides applied: {updated_count} ingredients, {alias_count} aliases.")

        for start in range(0, len(to_llm), _BATCH_SIZE):
            batch = to_llm[start : start + _BATCH_SIZE]
            print(f"Translating batch {start + 1}..{start + len(batch)} / {len(to_llm)}...")
            translated = _translate_batch(client, model_candidates, batch)

            # Retry once for any missing slug
            missing = [r for r in batch if r["slug"] not in translated]
            if missing:
                print(f"  Retrying {len(missing)} missed slug(s)...")
                retry_map = _translate_batch(client, model_candidates, missing)
                translated.update(retry_map)

            for r in batch:
                entry = translated.get(r["slug"])
                if not entry:
                    print(f"  WARN: still missing Arabic for {r['slug']} ({r['name_en']})")
                    continue
                ar, aliases = entry
                conn.execute(
                    "UPDATE public.ingredients SET name_ar = %s WHERE id = %s",
                    (ar, r["id"]),
                )
                updated_count += 1
                for alias in set([ar, *aliases]):
                    res = conn.execute(
                        """
                        INSERT INTO public.ingredient_aliases (ingredient_id, alias, lang, source, is_verified)
                        VALUES (%s, %s, 'arz', 'etl_ar_localization', false)
                        ON CONFLICT DO NOTHING
                        """,
                        (r["id"], alias),
                    )
                    alias_count += res.rowcount or 0
            conn.commit()
            time.sleep(2)

        remaining = conn.execute(
            """
            SELECT count(*) FROM public.ingredients
            WHERE is_active = true AND name_ar !~ '[\u0600-\u06FF]'
            """
        ).fetchone()[0]
        print(f"Done! Updated={updated_count}, AliasesInserted={alias_count}, RemainingNonArabic={remaining}")


if __name__ == "__main__":
    main()
