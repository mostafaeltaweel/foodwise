"""Unit & smoke tests for 0003l 6-stage lifecycle, bulk Excel/CSV import & finance."""

import base64
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import io
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4
import zipfile

from fastapi.testclient import TestClient
import pytest

from app import main
from app.auth import AuthenticatedUser
from app.schemas import StoreFeatureFlags
from app.services.bulk_catalog import (
    _validate_row,
    parse_csv_rows,
    parse_xlsx_rows,
)


def _make_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Build a valid minimal `.xlsx` workbook in memory using stdlib zipfile."""
    sheet_rows: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            esc = (
                val.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            cells.append(f'<c r="{col_letter}{r_idx}" t="inlineStr"><is><t>{esc}</t></is></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        "</worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))
    return buf.getvalue()


def test_parse_csv_utf8_bom_arabic_headers() -> None:
    csv_text = (
        "\ufeffاسم المنتج,الباركود,السعر,التكلفة,الكمية,رابط الصورة\n"
        "جبنة فيتا 500 جم,6221007011111,45.00,34.00,12,https://example.com/feta.jpg\n"
    )
    rows = parse_csv_rows(csv_text.encode("utf-8"))
    assert len(rows) == 1
    assert rows[0]["name_ar"] == "جبنة فيتا 500 جم"
    assert rows[0]["price_egp"] == "45.00"
    assert rows[0]["cost_price_egp"] == "34.00"
    assert rows[0]["image_url"] == "https://example.com/feta.jpg"


def test_parse_xlsx_arabic_and_validation() -> None:
    xlsx = _make_minimal_xlsx([
        ["name_ar", "barcode", "price_egp", "cost_price_egp", "initial_qty", "image_url"],
        ["زبادي طبيعي", "6221007022222", "18.50", "14.00", "20", "https://example.com/y.jpg"],
        ["صنف خطأ", "6221007033333", "0", "10.00", "5", "javascript:alert(1)"],
    ])
    rows = parse_xlsx_rows(xlsx)
    assert len(rows) == 2

    prev1, clean1 = _validate_row(2, rows[0], {"6221007022222": {"product_id": uuid4(), "store_offer_id": uuid4()}})
    assert prev1.action == "update"
    assert clean1 is not None and clean1["price_egp"] == Decimal("18.50")

    prev2, clean2 = _validate_row(3, rows[1], {})
    assert prev2.action == "error"
    assert clean2 is None


def test_require_manual_order_confirm_defaults_true() -> None:
    assert StoreFeatureFlags().require_manual_order_confirm is True


def test_0003l_routes_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    store_id = uuid4()
    order_id = uuid4()
    admin = AuthenticatedUser(id=uuid4(), email="admin@test.local")

    @contextmanager
    def _fake_tx(*_a: Any, **_k: Any):
        yield MagicMock()

    app = main.create_app(manage_pool=False, cors_origins=["https://foodwise.mostafa-eltaweel000.workers.dev"])
    app.dependency_overrides[main.get_db_pool] = lambda: object()
    app.dependency_overrides[main.get_current_user] = lambda: admin

    monkeypatch.setattr(main.db, "ops_write_transaction", _fake_tx)
    monkeypatch.setattr(main, "confirm_store_order", lambda _c, **_k: {"order_id": str(order_id), "status": "confirmed"})
    monkeypatch.setattr(main, "dispatch_packed_order", lambda _c, **_k: {"order_id": str(order_id), "status": "out_for_delivery"})
    monkeypatch.setattr(main, "mark_order_delivered", lambda _c, **_k: {"order_id": str(order_id), "status": "delivered"})
    monkeypatch.setattr(main, "_get_actor_permissions", lambda _c, _s, _u: ("store_admin", main.StaffPermissionsOut(can_edit_prices=True, can_view_costs=True, can_manage_staff=True) if hasattr(main, "StaffPermissionsOut") else type("P", (), {"can_edit_prices": True, "can_view_costs": True, "can_manage_staff": True})()))
    monkeypatch.setattr(
        main,
        "get_store_finance_summary",
        lambda _c, **_k: {
            "store_id": store_id,
            "days": 30,
            "total_payroll_egp": Decimal("5000.00"),
            "total_other_expenses_egp": Decimal("1000.00"),
            "total_expenses_egp": Decimal("6000.00"),
            "total_purchases_egp": Decimal("12000.00"),
            "purchases_cash_paid_egp": Decimal("8000.00"),
            "purchases_credit_due_egp": Decimal("4000.00"),
        },
    )
    monkeypatch.setattr(main, "list_store_expenses", lambda _c, **_k: [])
    monkeypatch.setattr(main, "list_supplier_purchases", lambda _c, **_k: [])
    monkeypatch.setattr(
        main,
        "preview_or_apply_bulk_import",
        lambda _c, **_k: {
            "dry_run": True,
            "total_rows": 1,
            "valid_rows": 1,
            "new_count": 1,
            "update_count": 0,
            "error_count": 0,
            "applied_created": 0,
            "applied_updated": 0,
            "rows": [],
        },
    )

    client = TestClient(app)
    assert client.post(f"/api/v1/stores/{store_id}/picker/orders/{order_id}/confirm", json={}).status_code == 200
    assert client.post(f"/api/v1/stores/{store_id}/picker/orders/{order_id}/dispatch", json={"driver_name": "أحمد"}).status_code == 200
    assert client.post(f"/api/v1/stores/{store_id}/picker/orders/{order_id}/deliver").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/finance-summary").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/expenses").status_code == 200
    assert client.get(f"/api/v1/stores/{store_id}/admin/purchases").status_code == 200
    b64 = base64.b64encode(b"name_ar,price_egp,cost_price_egp\n\xd9\x84\xd8\xa8\xd9\x86,40,30\n").decode()
    assert client.post(f"/api/v1/stores/{store_id}/admin/products/bulk-import", json={"filename": "p.csv", "content_base64": b64, "dry_run": True}).status_code == 200
