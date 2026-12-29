"""Isolated PostgreSQL connection pool and transaction-scoped RLS helpers.

Uses synchronous `psycopg_pool.ConnectionPool` (rather than `AsyncConnectionPool`)
so the backend runs reliably on Windows and Linux without `ProactorEventLoop`
incompatibilities while FastAPI runs sync handlers in its worker threadpool.
"""

from collections.abc import Iterator
from contextlib import contextmanager
import json
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import Settings, get_settings

RlsRole = Literal["authenticated", "anon"]
ALLOWED_RLS_ROLES: frozenset[str] = frozenset({"authenticated", "anon"})
_RESERVED_JWT_CLAIMS: frozenset[str] = frozenset({"sub", "role"})
BACKEND_WRITE_ROLE = "foodwise_backend"
OPS_WRITE_ROLE = "foodwise_ops"

_pool: ConnectionPool | None = None


def init_pool(
    settings: Settings | None = None,
    *,
    open_pool: bool = True,
) -> ConnectionPool:
    """Initialize and cache the process-wide PostgreSQL connection pool."""
    global _pool
    if _pool is not None and not _pool.closed:
        return _pool

    cfg = settings or get_settings()
    _pool = ConnectionPool(
        conninfo=cfg.database_url.get_secret_value(),
        min_size=cfg.db_pool_min_size,
        max_size=cfg.db_pool_max_size,
        open=open_pool,
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
    )
    return _pool


def get_pool() -> ConnectionPool:
    """Return the active connection pool or fail fast if uninitialized."""
    if _pool is None or _pool.closed:
        raise RuntimeError("Database pool is not initialized. Call init_pool() first.")
    return _pool


def close_pool() -> None:
    """Close the active connection pool and clear the module reference."""
    global _pool
    if _pool is not None:
        if not _pool.closed:
            _pool.close()
        _pool = None


def _build_rls_claims(
    *,
    user_id: UUID | None,
    role: RlsRole,
    extra_claims: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Validate role/user_id invariants and return (claims_json, sub_claim)."""
    if role not in ALLOWED_RLS_ROLES:
        raise ValueError(f"Unsupported RLS role: {role!r}")

    if role == "authenticated":
        if not isinstance(user_id, UUID):
            raise ValueError("authenticated RLS transaction requires a valid UUID user_id")
        sub_claim = str(user_id)
    else:
        if user_id is not None:
            raise ValueError("anon RLS transaction must not specify user_id")
        sub_claim = ""

    claims: dict[str, Any] = {}
    if extra_claims:
        overlapping = _RESERVED_JWT_CLAIMS.intersection(extra_claims.keys())
        if overlapping:
            raise ValueError(f"extra_claims cannot override reserved keys: {sorted(overlapping)}")
        claims.update(extra_claims)

    claims["role"] = role
    if sub_claim:
        claims["sub"] = sub_claim

    return json.dumps(claims, separators=(",", ":")), sub_claim


@contextmanager
def db_transaction(
    pool: ConnectionPool | None = None,
) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """Open an ACID transaction for system/catalog queries (no RLS role switch).

    User- and household-scoped reads should use `rls_transaction()`. Commerce
    writes must use `backend_write_transaction()` so they run with the limited
    `foodwise_backend` role and the verified actor's RLS context.
    """
    active_pool = pool or get_pool()
    with active_pool.connection() as conn:
        with conn.transaction():
            yield conn


@contextmanager
def backend_write_transaction(
    *,
    user_id: UUID,
    pool: ConnectionPool | None = None,
) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """Open a transaction as the restricted commerce writer for one verified user.

    The caller must pass the UUID returned by the verified FastAPI auth
    dependency. The database login must be allowed to `SET ROLE
    foodwise_backend`. The custom role does not bypass RLS, so commerce policies
    scope every read and write to this transaction-local `auth.uid()` value.
    Role and claims automatically reset on commit or rollback before the pooled
    connection is reused.
    """
    claims_json, sub_claim = _build_rls_claims(
        user_id=user_id,
        role="authenticated",
    )
    active_pool = pool or get_pool()

    with active_pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(BACKEND_WRITE_ROLE))
            )
            conn.execute(
                "SELECT "
                "set_config('request.jwt.claims', %s, true), "
                "set_config('request.jwt.claim.sub', %s, true), "
                "set_config('request.jwt.claim.role', %s, true)",
                (claims_json, sub_claim, "authenticated"),
            )
            yield conn


@contextmanager
def ops_write_transaction(
    *,
    user_id: UUID,
    pool: ConnectionPool | None = None,
) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """Open a transaction as the restricted store-ops writer (`foodwise_ops`).

    Enforces PostgreSQL RLS scoped to the verified caller's `auth.uid()` so
    picker/admin/substitution mutations never bypass store tenancy or RBAC.
    """
    claims_json, sub_claim = _build_rls_claims(
        user_id=user_id,
        role="authenticated",
    )
    active_pool = pool or get_pool()

    with active_pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(OPS_WRITE_ROLE))
            )
            conn.execute(
                "SELECT "
                "set_config('request.jwt.claims', %s, true), "
                "set_config('request.jwt.claim.sub', %s, true), "
                "set_config('request.jwt.claim.role', %s, true)",
                (claims_json, sub_claim, "authenticated"),
            )
            yield conn


@contextmanager
def rls_transaction(
    *,
    user_id: UUID | None,
    role: RlsRole = "authenticated",
    extra_claims: dict[str, Any] | None = None,
    pool: ConnectionPool | None = None,
) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """Open an ACID transaction with transaction-local Supabase RLS context.

    Uses `SET LOCAL ROLE` and `set_config(..., is_local=true)` inside an explicit
    transaction so role and JWT claims automatically reset on COMMIT or ROLLBACK
    before the connection returns to the pool.
    """
    claims_json, sub_claim = _build_rls_claims(
        user_id=user_id,
        role=role,
        extra_claims=extra_claims,
    )
    active_pool = pool or get_pool()

    with active_pool.connection() as conn:
        with conn.transaction():
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            conn.execute(
                "SELECT "
                "set_config('request.jwt.claims', %s, true), "
                "set_config('request.jwt.claim.sub', %s, true), "
                "set_config('request.jwt.claim.role', %s, true)",
                (claims_json, sub_claim, role),
            )
            yield conn


def ping_db(pool: ConnectionPool | None = None) -> bool:
    """Verify PostgreSQL connectivity via a lightweight transaction."""
    with db_transaction(pool=pool) as conn:
        row = conn.execute("SELECT 1 AS ok").fetchone()
        return bool(row and row.get("ok") == 1)
