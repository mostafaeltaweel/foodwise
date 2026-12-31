"""Pure-stdlib Excel (`.xlsx`) and `.csv` bulk product catalog importer.

Supports Arabic & English headers, UTF-8 BOM, Windows-1256 fallback, image URL
validation (`https://` or `http://`), and a strict 2-step dry-run preview → apply.
Zero extra dependencies required (safe on Vercel serverless cold starts).
"""

from __future__ import annotations

import base64
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import re
from typing import Any
from uuid import UUID
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
import zipfile

from app.schemas import BulkImportResultOut, BulkImportRowPreview
from app.services.observability import log_transaction_event
from app.services.store_ops import StoreOpsError, _write_audit

_MONEY_QUANT = Decimal("0.01")
_CAIRO_TZ = ZoneInfo("Africa/Cairo")
_MAX_ROWS = 500
_COL_REF_RE = re.compile(r"^([A-Za-z]+)")

_HEADER_ALIASES: dict[str, str] = {
    "name_ar": "name_ar",
    "الاسم": "name_ar",
    "اسم المنتج": "name_ar",
    "اسم المنتج عربي": "name_ar",
    "name_en": "name_en",
    "الاسم بالانجليزية": "name_en",
    "english name": "name_en",
    "brand": "brand",
    "العلامة": "brand",
    "الماركة": "brand",
    "category": "category",
    "التصنيف": "category",
    "القسم": "category",
    "barcode": "barcode",
    "الباركود": "barcode",
    "ean": "barcode",
    "pack_size_value": "pack_size_value",
    "الحجم": "pack_size_value",
    "pack_size": "pack_size_value",
    "pack_size_unit": "pack_size_unit",
    "الوحدة": "pack_size_unit",
    "unit": "pack_size_unit",
    "is_perishable": "is_perishable",
    "طازج": "is_perishable",
    "perishable": "is_perishable",
    "price_egp": "price_egp",
    "price": "price_egp",
    "السعر": "price_egp",
    "سعر البيع": "price_egp",
    "cost_price_egp": "cost_price_egp",
    "cost": "cost_price_egp",
    "التكلفة": "cost_price_egp",
    "سعر التكلفة": "cost_price_egp",
    "markdown_pct": "markdown_pct",
    "discount_pct": "markdown_pct",
    "الخصم": "markdown_pct",
    "نسبة الخصم": "markdown_pct",
    "initial_qty": "initial_qty",
    "qty": "initial_qty",
    "stock": "initial_qty",
    "الكمية": "initial_qty",
    "expires_at": "expires_at",
    "expiry": "expires_at",
    "الصلاحية": "expires_at",
    "تاريخ الانتهاء": "expires_at",
    "image_url": "image_url",
    "image": "image_url",
    "الصورة": "image_url",
    "رابط الصورة": "image_url",
}


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _normalize_header(raw: str) -> str:
    cleaned = raw.replace("\ufeff", "").strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return _HEADER_ALIASES.get(cleaned, cleaned)


def parse_csv_rows(raw_bytes: bytes) -> list[dict[str, str]]:
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp1256"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text.strip():
        raise StoreOpsError("الملف فارغ.")

    sample = text[:2048]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows_raw = [r for r in reader if any(cell.strip() for cell in r)]
    if len(rows_raw) < 2:
        raise StoreOpsError("يجب أن يحتوي الملف على صف عناوين وصف بيانات واحد على الأقل.")

    headers = [_normalize_header(h) for h in rows_raw[0]]
    out: list[dict[str, str]] = []
    for r in rows_raw[1 : _MAX_ROWS + 1]:
        item: dict[str, str] = {}
        for i, h in enumerate(headers):
            if h:
                item[h] = r[i].strip() if i < len(r) else ""
        out.append(item)
    return out


def parse_xlsx_rows(raw_bytes: bytes) -> list[dict[str, str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise StoreOpsError("ملف Excel غير صالح (.xlsx).") from exc

    with zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            s_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in s_root.findall("s:si", ns):
                parts = [t.text or "" for t in si.findall(".//s:t", ns)]
                shared.append("".join(parts))

        sheet_name = next(
            (n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
            None,
        )
        if not sheet_name:
            raise StoreOpsError("لم يُعثر على ورقة عمل داخل ملف Excel.")

        root = ET.fromstring(zf.read(sheet_name))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        matrix: list[list[str]] = []
        for row_el in root.findall(".//s:sheetData/s:row", ns):
            row_map: dict[int, str] = {}
            max_col = -1
            for c_el in row_el.findall("s:c", ns):
                ref = c_el.attrib.get("r", "A1")
                m = _COL_REF_RE.match(ref)
                col_idx = _col_letters_to_index(m.group(1)) if m else len(row_map)
                max_col = max(max_col, col_idx)
                c_type = c_el.attrib.get("t", "")
                val = ""
                if c_type == "inlineStr":
                    val = "".join(t.text or "" for t in c_el.findall(".//s:t", ns))
                else:
                    v_el = c_el.find("s:v", ns)
                    if v_el is not None and v_el.text is not None:
                        if c_type == "s":
                            si_idx = int(v_el.text)
                            val = shared[si_idx] if 0 <= si_idx < len(shared) else ""
                        else:
                            val = v_el.text
                row_map[col_idx] = val.strip()
            if max_col >= 0:
                row_vals = [row_map.get(i, "") for i in range(max_col + 1)]
                if any(v for v in row_vals):
                    matrix.append(row_vals)

    if len(matrix) < 2:
        raise StoreOpsError("يجب أن يحتوي شيت Excel على صف عناوين وصف بيانات واحد على الأقل.")

    headers = [_normalize_header(h) for h in matrix[0]]
    out: list[dict[str, str]] = []
    for r in matrix[1 : _MAX_ROWS + 1]:
        item: dict[str, str] = {}
        for i, h in enumerate(headers):
            if h:
                item[h] = r[i].strip() if i < len(r) else ""
        out.append(item)
    return out


def parse_spreadsheet_base64(filename: str, content_base64: str) -> list[dict[str, str]]:
    clean_b64 = content_base64.split(",", 1)[1] if "," in content_base64 else content_base64
    try:
        raw_bytes = base64.b64decode(clean_b64)
    except Exception as exc:
        raise StoreOpsError("تعذر فك ترميز الملف المرفوع.") from exc
    if len(raw_bytes) > 4 * 1024 * 1024:
        raise StoreOpsError("حجم الملف يتجاوز 4 ميجابايت.")
    lower = filename.lower().strip()
    if lower.endswith(".xlsx"):
        return parse_xlsx_rows(raw_bytes)
    if lower.endswith(".csv"):
        return parse_csv_rows(raw_bytes)
    raise StoreOpsError("صيغة الملف غير مدعومة. استخدم .xlsx أو .csv فقط.")


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "نعم", "طازج", "y")


def _parse_decimal(raw: str, *, allow_zero: bool = False) -> Decimal:
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        raise InvalidOperation("empty")
    val = Decimal(cleaned).quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)
    if allow_zero and val < 0:
        raise InvalidOperation("negative")
    if not allow_zero and val <= 0:
        raise InvalidOperation("non-positive")
    return val


def _validate_row(
    row_number: int,
    raw: dict[str, str],
    existing_by_barcode: dict[str, dict[str, Any]],
) -> tuple[BulkImportRowPreview, dict[str, Any] | None]:
    name_ar = raw.get("name_ar", "").strip()
    if not name_ar:
        return (
            BulkImportRowPreview(row_number=row_number, action="error", error="اسم المنتج (name_ar) مطلوب"),
            None,
        )

    try:
        price = _parse_decimal(raw.get("price_egp", ""))
    except (InvalidOperation, ValueError):
        return (
            BulkImportRowPreview(row_number=row_number, action="error", name_ar=name_ar, error="سعر البيع غير صالح (يجب > 0)"),
            None,
        )

    try:
        cost = _parse_decimal(raw.get("cost_price_egp", ""))
    except (InvalidOperation, ValueError):
        return (
            BulkImportRowPreview(row_number=row_number, action="error", name_ar=name_ar, error="التكلفة غير صالحة (يجب > 0)"),
            None,
        )

    try:
        markdown = _parse_decimal(raw.get("markdown_pct") or "0", allow_zero=True)
        if markdown > Decimal("100"):
            raise InvalidOperation("gt100")
    except (InvalidOperation, ValueError):
        return (
            BulkImportRowPreview(row_number=row_number, action="error", name_ar=name_ar, error="نسبة الخصم يجب أن تكون 0–100"),
            None,
        )

    unit = (raw.get("pack_size_unit") or "pcs").strip().lower()
    if unit not in ("g", "ml", "pcs"):
        unit = "pcs"

    try:
        pack_size = Decimal((raw.get("pack_size_value") or "1").replace(",", ""))
        if pack_size <= 0:
            pack_size = Decimal("1")
    except InvalidOperation:
        pack_size = Decimal("1")

    try:
        initial_qty = int(Decimal((raw.get("initial_qty") or "0").replace(",", "")))
        if initial_qty < 0:
            initial_qty = 0
    except InvalidOperation:
        initial_qty = 0

    img = (raw.get("image_url") or "").strip() or None
    if img and not (img.startswith("https://") or img.startswith("http://")):
        return (
            BulkImportRowPreview(row_number=row_number, action="error", name_ar=name_ar, error="رابط الصورة يجب أن يبدأ بـ https:// أو http://"),
            None,
        )

    exp_date: date | None = None
    exp_raw = (raw.get("expires_at") or "").strip()
    if exp_raw:
        try:
            exp_date = date.fromisoformat(exp_raw[:10])
        except ValueError:
            exp_date = None

    barcode = (raw.get("barcode") or "").strip() or None
    existing = existing_by_barcode.get(barcode) if barcode else None
    action: str = "update" if existing else "create"

    preview = BulkImportRowPreview(
        row_number=row_number,
        action=action,  # type: ignore[arg-type]
        name_ar=name_ar,
        barcode=barcode,
        price_egp=str(price),
        cost_price_egp=str(cost),
        initial_qty=initial_qty,
        image_url=img,
    )
    cleaned = {
        "name_ar": name_ar,
        "name_en": (raw.get("name_en") or "").strip() or None,
        "brand": (raw.get("brand") or "").strip() or None,
        "category": (raw.get("category") or "بقالة").strip() or "بقالة",
        "barcode": barcode,
        "pack_size_value": pack_size,
        "pack_size_unit": unit,
        "is_perishable": _parse_bool(raw.get("is_perishable", "")),
        "price_egp": price,
        "cost_price_egp": cost,
        "markdown_pct": markdown,
        "initial_qty": initial_qty,
        "expires_at": exp_date,
        "image_url": img,
        "existing": existing,
    }
    return preview, cleaned


def preview_or_apply_bulk_import(
    conn: Any,
    *,
    store_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    filename: str,
    content_base64: str,
    dry_run: bool = True,
) -> BulkImportResultOut:
    parsed_rows = parse_spreadsheet_base64(filename, content_base64)
    barcodes = [r.get("barcode", "").strip() for r in parsed_rows if r.get("barcode", "").strip()]

    existing_by_barcode: dict[str, dict[str, Any]] = {}
    if barcodes:
        found = conn.execute(
            """
            SELECT p.id AS product_id, p.barcode, so.id AS store_offer_id
            FROM public.products p
            LEFT JOIN public.store_offers so ON so.product_id = p.id AND so.store_id = %s
            WHERE p.barcode = ANY(%s)
            """,
            (store_id, barcodes),
        ).fetchall()
        for r in found:
            if r.get("barcode"):
                existing_by_barcode[r["barcode"]] = dict(r)

    previews: list[BulkImportRowPreview] = []
    valid_items: list[dict[str, Any]] = []
    new_count = 0
    update_count = 0
    error_count = 0

    for idx, raw in enumerate(parsed_rows, start=2):
        prev, cleaned = _validate_row(idx, raw, existing_by_barcode)
        previews.append(prev)
        if prev.action == "error" or cleaned is None:
            error_count += 1
        else:
            valid_items.append(cleaned)
            if prev.action == "update":
                update_count += 1
            else:
                new_count += 1

    applied_created = 0
    applied_updated = 0

    if not dry_run and valid_items:
        settings_row = conn.execute(
            "SELECT feature_flags FROM public.store_settings WHERE store_id = %s",
            (store_id,),
        ).fetchone()
        fefo_on = bool(
            ((settings_row.get("feature_flags") if settings_row else None) or {}).get(
                "enable_fefo_batches", True
            )
        )
        default_exp = datetime.now(_CAIRO_TZ).date().replace(
            year=datetime.now(_CAIRO_TZ).year + 1
        )

        for item in valid_items:
            existing = item["existing"]
            canonical = item["pack_size_value"] if item["pack_size_unit"] in ("g", "ml") else None
            if existing:
                product_id: UUID = existing["product_id"]
                conn.execute(
                    """
                    UPDATE public.products
                    SET name_ar = %s,
                        name_en = coalesce(%s, name_en),
                        brand = coalesce(%s, brand),
                        category = coalesce(%s, category),
                        image_url = coalesce(%s, image_url),
                        pack_size_value = %s,
                        pack_size_unit = %s,
                        is_perishable = %s,
                        updated_at = now()
                    WHERE id = %s
                    """,
                    (
                        item["name_ar"], item["name_en"], item["brand"], item["category"],
                        item["image_url"], item["pack_size_value"], item["pack_size_unit"],
                        item["is_perishable"], product_id,
                    ),
                )
                if existing.get("store_offer_id"):
                    offer_id: UUID = existing["store_offer_id"]
                    conn.execute(
                        """
                        UPDATE public.store_offers
                        SET price_egp = %s,
                            cost_price_egp = %s,
                            markdown_pct = %s,
                            on_hand_qty = CASE WHEN %s > 0 THEN %s ELSE on_hand_qty END
                        WHERE id = %s AND store_id = %s
                        """,
                        (
                            item["price_egp"], item["cost_price_egp"], item["markdown_pct"],
                            item["initial_qty"], item["initial_qty"], offer_id, store_id,
                        ),
                    )
                else:
                    offer_row = conn.execute(
                        """
                        INSERT INTO public.store_offers (
                            store_id, product_id, price_egp, cost_price_egp,
                            on_hand_qty, reserved_qty, markdown_pct, is_active
                        )
                        VALUES (%s, %s, %s, %s, %s, 0, %s, true)
                        RETURNING id
                        """,
                        (
                            store_id, product_id, item["price_egp"], item["cost_price_egp"],
                            item["initial_qty"], item["markdown_pct"],
                        ),
                    ).fetchone()
                    if item["initial_qty"] > 0 and fefo_on:
                        conn.execute(
                            """
                            INSERT INTO public.store_inventory_batches (
                                store_id, store_offer_id, lot_code, on_hand_qty,
                                expires_at, verification_status, unit_cost_egp
                            )
                            VALUES (%s, %s, 'BULK-01', %s, %s, 'verified', %s)
                            """,
                            (
                                store_id, offer_row["id"], item["initial_qty"],
                                item["expires_at"] or default_exp, item["cost_price_egp"],
                            ),
                        )
                applied_updated += 1
            else:
                prod_row = conn.execute(
                    """
                    INSERT INTO public.products (
                        barcode, name_ar, name_en, brand, category,
                        pack_size_value, pack_size_unit, pack_size_canonical_g_ml,
                        is_perishable, image_url, data_source, is_estimated, is_verified
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'local_store', false, false)
                    RETURNING id
                    """,
                    (
                        item["barcode"], item["name_ar"], item["name_en"], item["brand"],
                        item["category"], item["pack_size_value"], item["pack_size_unit"],
                        canonical, item["is_perishable"], item["image_url"],
                    ),
                ).fetchone()
                offer_row = conn.execute(
                    """
                    INSERT INTO public.store_offers (
                        store_id, product_id, price_egp, cost_price_egp,
                        on_hand_qty, reserved_qty, markdown_pct, is_active
                    )
                    VALUES (%s, %s, %s, %s, %s, 0, %s, true)
                    RETURNING id
                    """,
                    (
                        store_id, prod_row["id"], item["price_egp"], item["cost_price_egp"],
                        item["initial_qty"], item["markdown_pct"],
                    ),
                ).fetchone()
                if item["initial_qty"] > 0 and (fefo_on or item["expires_at"] is not None):
                    conn.execute(
                        """
                        INSERT INTO public.store_inventory_batches (
                            store_id, store_offer_id, lot_code, on_hand_qty,
                            expires_at, verification_status, unit_cost_egp
                        )
                        VALUES (%s, %s, 'BULK-01', %s, %s, 'verified', %s)
                        """,
                        (
                            store_id, offer_row["id"], item["initial_qty"],
                            item["expires_at"] or default_exp, item["cost_price_egp"],
                        ),
                    )
                applied_created += 1

        _write_audit(
            conn,
            store_id=store_id,
            actor_id=actor_user_id,
            actor_role=actor_role,
            action="catalog.bulk_imported",
            entity_type="store",
            entity_id=store_id,
            after_json={
                "filename": filename,
                "created": applied_created,
                "updated": applied_updated,
                "errors": error_count,
            },
        )
        log_transaction_event(
            conn,
            event_type="catalog.bulk_imported",
            user_id=actor_user_id,
            store_id=store_id,
            details={"created": applied_created, "updated": applied_updated, "filename": filename},
        )

    return BulkImportResultOut(
        dry_run=dry_run,
        total_rows=len(parsed_rows),
        valid_rows=len(valid_items),
        new_count=new_count,
        update_count=update_count,
        error_count=error_count,
        applied_created=applied_created,
        applied_updated=applied_updated,
        rows=previews[:100],
    )
