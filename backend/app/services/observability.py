"""Observability, Transaction Activity Logs, Error Logs & Customer Feedback service.

Enforces strict secret hygiene: Bearer tokens, JWTs, API keys, passwords, and
secrets are redacted before persisting any error log entry. All error logging
calls are best-effort so telemetry failures never break user requests.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from app import db
from app.schemas import (
    AppErrorLogOut,
    CustomerFeedbackAdminUpdate,
    CustomerFeedbackCreate,
    CustomerFeedbackOut,
    TransactionLogOut,
)

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(api[_-]?key|apikey|password|passwd|secret|access[_-]?token|refresh[_-]?token|service[_-]?role)\s*([=:])\s*['\"]?[^\s'\",&;]+"
)


def sanitize_log_text(text: str | None, max_len: int = 600) -> str:
    """Redact credentials, JWTs, and Bearer tokens, then bound length."""
    if not text:
        return ""
    cleaned = str(text)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _JWT_RE.sub("[JWT_REDACTED]", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = cleaned.replace("\x00", "")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def log_transaction_event(
    conn: Any,
    *,
    event_type: str,
    user_id: UUID | None = None,
    household_id: UUID | None = None,
    store_id: UUID | None = None,
    order_id: UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Best-effort insert into `public.transactions_log` inside current transaction."""
    safe_details = {
        str(k)[:60]: (
            sanitize_log_text(v, 240) if isinstance(v, str) else v
        )
        for k, v in (details or {}).items()
    }
    try:
        conn.execute("SAVEPOINT fw_tx_log")
        conn.execute(
            """
            INSERT INTO public.transactions_log (
                user_id, household_id, store_id, order_id, event_type, details_json
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                user_id,
                household_id,
                store_id,
                order_id,
                event_type[:120],
                json.dumps(safe_details, default=str),
            ),
        )
        conn.execute("RELEASE SAVEPOINT fw_tx_log")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT fw_tx_log")
        except Exception:
            pass


def record_app_error(
    *,
    source: str,
    endpoint_or_path: str,
    message: str,
    severity: str = "error",
    store_id: UUID | None = None,
    user_id: UUID | None = None,
    http_status: int | None = None,
    error_code: str | None = None,
    stack_excerpt: str | None = None,
    user_agent: str | None = None,
    request_id: str | None = None,
) -> None:
    """Best-effort standalone DB insert into `public.app_error_logs`."""
    safe_source = "frontend" if source == "frontend" else "backend"
    safe_severity = severity if severity in ("warning", "error", "critical") else "error"
    safe_message = sanitize_log_text(message, 800) or "Unknown error"
    safe_path = sanitize_log_text(endpoint_or_path, 300) or "/"
    safe_stack = sanitize_log_text(stack_excerpt, 1200) if stack_excerpt else None
    safe_ua = sanitize_log_text(user_agent, 300) if user_agent else None
    safe_code = sanitize_log_text(error_code, 80) if error_code else None
    safe_req_id = sanitize_log_text(request_id, 100) if request_id else None

    try:
        with db.db_transaction() as conn:
            conn.execute(
                """
                INSERT INTO public.app_error_logs (
                    source, severity, store_id, user_id, endpoint_or_path,
                    http_status, error_code, message, stack_excerpt, user_agent, request_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    safe_source,
                    safe_severity,
                    store_id,
                    user_id,
                    safe_path,
                    http_status,
                    safe_code,
                    safe_message,
                    safe_stack,
                    safe_ua,
                    safe_req_id,
                ),
            )
    except Exception:
        # Telemetry must never crash the API or mask the original response
        pass


def list_transactions_log(
    conn: Any,
    *,
    store_id: UUID,
    event_type: str | None = None,
    limit: int = 100,
) -> list[TransactionLogOut]:
    params: list[Any] = [store_id]
    where = "(t.store_id = %s OR t.store_id IS NULL)"
    if event_type and event_type.strip():
        where += " AND t.event_type ILIKE %s"
        params.append(f"%{event_type.strip()}%")
    params.append(min(max(limit, 1), 200))

    rows = conn.execute(
        f"""
        SELECT
            t.id, t.user_id, p.full_name AS user_name,
            t.household_id, t.store_id, t.order_id,
            t.event_type, t.details_json, t.created_at
        FROM public.transactions_log t
        LEFT JOIN public.profiles p ON p.id = t.user_id
        WHERE {where}
        ORDER BY t.created_at DESC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [TransactionLogOut.model_validate(r) for r in rows]


def list_app_error_logs(
    conn: Any,
    *,
    store_id: UUID,
    source: str | None = None,
    unresolved_only: bool = False,
    limit: int = 100,
) -> list[AppErrorLogOut]:
    params: list[Any] = [store_id]
    where = "(store_id = %s OR store_id IS NULL)"
    if source in ("backend", "frontend"):
        where += " AND source = %s"
        params.append(source)
    if unresolved_only:
        where += " AND is_resolved = false"
    params.append(min(max(limit, 1), 200))

    rows = conn.execute(
        f"""
        SELECT
            id, source, severity, store_id, user_id, endpoint_or_path,
            http_status, error_code, message, stack_excerpt, user_agent,
            request_id, is_resolved, resolved_by, resolved_at, created_at
        FROM public.app_error_logs
        WHERE {where}
        ORDER BY created_at DESC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [AppErrorLogOut.model_validate(r) for r in rows]


def resolve_app_error_log(
    conn: Any,
    *,
    store_id: UUID,
    error_id: UUID,
    actor_user_id: UUID,
    is_resolved: bool = True,
) -> AppErrorLogOut | None:
    row = conn.execute(
        """
        UPDATE public.app_error_logs
        SET is_resolved = %s,
            resolved_by = CASE WHEN %s THEN %s ELSE NULL END,
            resolved_at = CASE WHEN %s THEN now() ELSE NULL END
        WHERE id = %s AND (store_id = %s OR store_id IS NULL)
        RETURNING
            id, source, severity, store_id, user_id, endpoint_or_path,
            http_status, error_code, message, stack_excerpt, user_agent,
            request_id, is_resolved, resolved_by, resolved_at, created_at
        """,
        (is_resolved, is_resolved, actor_user_id, is_resolved, error_id, store_id),
    ).fetchone()
    return AppErrorLogOut.model_validate(row) if row else None


def purge_old_error_logs(conn: Any, *, store_id: UUID, older_than_days: int = 30) -> int:
    days = min(max(older_than_days, 1), 365)
    cur = conn.execute(
        """
        DELETE FROM public.app_error_logs
        WHERE (store_id = %s OR store_id IS NULL)
          AND created_at < (now() - make_interval(days => %s))
        RETURNING id
        """,
        (store_id, days),
    ).fetchall()
    return len(cur)


def submit_customer_feedback(
    conn: Any,
    *,
    payload: CustomerFeedbackCreate,
    user_id: UUID | None = None,
    household_id: UUID | None = None,
) -> CustomerFeedbackOut:
    safe_msg = sanitize_log_text(payload.message.strip(), 1500)
    safe_page = sanitize_log_text(payload.page_path, 200) if payload.page_path else None
    safe_contact = sanitize_log_text(payload.contact_info, 120) if payload.contact_info else None
    row = conn.execute(
        """
        INSERT INTO public.customer_feedback (
            store_id, user_id, household_id, category, rating,
            message, page_path, contact_info
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING
            id, store_id, user_id, household_id, category, rating,
            message, page_path, contact_info, status, admin_note,
            admin_reply, replied_at, handled_by, created_at, updated_at
        """,
        (
            payload.store_id,
            user_id,
            household_id,
            payload.category,
            payload.rating,
            safe_msg,
            safe_page,
            safe_contact,
        ),
    ).fetchone()
    log_transaction_event(
        conn,
        event_type="customer.feedback_submitted",
        user_id=user_id,
        household_id=household_id,
        store_id=payload.store_id,
        details={"category": payload.category, "rating": payload.rating},
    )
    return CustomerFeedbackOut.model_validate(row)


def list_customer_feedback(
    conn: Any,
    *,
    store_id: UUID,
    status: str | None = None,
    limit: int = 100,
) -> list[CustomerFeedbackOut]:
    params: list[Any] = [store_id]
    where = "(cf.store_id = %s OR cf.store_id IS NULL)"
    if status in ("new", "in_review", "resolved", "dismissed"):
        where += " AND cf.status = %s"
        params.append(status)
    params.append(min(max(limit, 1), 200))

    rows = conn.execute(
        f"""
        SELECT
            cf.id, cf.store_id, cf.user_id, p.full_name AS user_name,
            cf.household_id, cf.category, cf.rating, cf.message,
            cf.page_path, cf.contact_info, cf.status, cf.admin_note,
            cf.admin_reply, cf.replied_at, cf.handled_by, cf.created_at, cf.updated_at
        FROM public.customer_feedback cf
        LEFT JOIN public.profiles p ON p.id = cf.user_id
        WHERE {where}
        ORDER BY cf.created_at DESC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [CustomerFeedbackOut.model_validate(r) for r in rows]


def update_customer_feedback(
    conn: Any,
    *,
    store_id: UUID,
    feedback_id: UUID,
    actor_user_id: UUID,
    payload: CustomerFeedbackAdminUpdate,
) -> CustomerFeedbackOut | None:
    assignments = ["handled_by = %s", "updated_at = now()"]
    params: list[Any] = [actor_user_id]
    if "status" in payload.model_fields_set and payload.status is not None:
        assignments.append("status = %s")
        params.append(payload.status)
    if "admin_note" in payload.model_fields_set:
        assignments.append("admin_note = %s")
        params.append(sanitize_log_text(payload.admin_note, 600) if payload.admin_note else None)
    reply_clean: str | None = None
    if "admin_reply" in payload.model_fields_set and payload.admin_reply and payload.admin_reply.strip():
        reply_clean = sanitize_log_text(payload.admin_reply.strip(), 800)
        assignments.append("admin_reply = %s")
        params.append(reply_clean)
        assignments.append("replied_at = now()")

    params.extend([feedback_id, store_id])
    row = conn.execute(
        f"""
        UPDATE public.customer_feedback
        SET {', '.join(assignments)}
        WHERE id = %s AND (store_id = %s OR store_id IS NULL)
        RETURNING
            id, store_id, user_id, household_id, category, rating,
            message, page_path, contact_info, status, admin_note,
            admin_reply, replied_at, handled_by, created_at, updated_at
        """,
        tuple(params),
    ).fetchone()
    if row and payload.send_notification and reply_clean and row.get("user_id"):
        from app.services.crm import send_notification

        send_notification(
            conn,
            user_id=row["user_id"],
            household_id=row.get("household_id"),
            store_id=store_id,
            notification_type="feedback_reply",
            title="رد من إدارة المتجر على ملاحظتك 💬",
            body=reply_clean,
            payload={"feedback_id": str(feedback_id)},
        )
    return CustomerFeedbackOut.model_validate(row) if row else None
