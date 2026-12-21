"""Offline unit tests for PostgreSQL pool lifecycle and transaction-scoped RLS helpers."""

from contextlib import contextmanager
import json
from typing import Any
from uuid import uuid4

import pytest
from psycopg import sql
from psycopg.rows import dict_row

from app import db
from app.config import Settings


class FakeResult:
    def __init__(self, row: dict[str, Any] | None = None) -> None:
        self._row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self._row


class FakeConn:
    def __init__(self, ping_row: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[Any, Any]] = []
        self.in_tx = False
        self._ping_row = ping_row

    @contextmanager
    def transaction(self):
        self.in_tx = True
        try:
            yield self
        finally:
            self.in_tx = False

    def execute(self, query: Any, params: Any = None) -> FakeResult:
        assert self.in_tx, "Queries must run inside an explicit transaction"
        self.calls.append((query, params))
        if isinstance(query, str) and query.strip() == "SELECT 1 AS ok":
            return FakeResult(self._ping_row)
        return FakeResult()


class FakePool:
    def __init__(self, ping_row: dict[str, Any] | None = None) -> None:
        self.conn = FakeConn(ping_row=ping_row)
        self.closed = False
        self.close_calls = 0

    @contextmanager
    def connection(self):
        yield self.conn

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1


@pytest.fixture(autouse=True)
def reset_db_pool():
    """Ensure module-level pool state never leaks across tests."""
    db._pool = None
    yield
    db._pool = None


def test_get_pool_fails_fast_when_uninitialized() -> None:
    with pytest.raises(RuntimeError, match="not initialized"):
        db.get_pool()


def test_init_pool_reuses_open_pool_and_close_pool_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[dict[str, Any]] = []

    def fake_pool_factory(**kwargs: Any) -> FakePool:
        created.append(kwargs)
        return FakePool()

    monkeypatch.setattr(db, "ConnectionPool", fake_pool_factory)
    settings = Settings(
        _env_file=None,
        database_url="postgresql://postgres:test@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-test-key",
        db_pool_min_size=2,
        db_pool_max_size=8,
    )

    first = db.init_pool(settings=settings, open_pool=False)
    second = db.init_pool(settings=settings, open_pool=False)

    assert first is second
    assert db.get_pool() is first
    assert len(created) == 1
    assert created[0]["conninfo"] == "postgresql://postgres:test@localhost:5432/foodwise"
    assert created[0]["min_size"] == 2
    assert created[0]["max_size"] == 8
    assert created[0]["open"] is False
    assert created[0]["kwargs"] == {"row_factory": dict_row, "prepare_threshold": None}

    db.close_pool()
    assert first.closed is True
    assert first.close_calls == 1
    with pytest.raises(RuntimeError, match="not initialized"):
        db.get_pool()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"user_id": uuid4(), "role": "postgres"},
        {"user_id": uuid4(), "role": "service_role"},
        {"user_id": None, "role": "authenticated"},
        {"user_id": "not-a-uuid", "role": "authenticated"},
        {"user_id": uuid4(), "role": "anon"},
        {"user_id": uuid4(), "role": "authenticated", "extra_claims": {"sub": str(uuid4())}},
        {"user_id": uuid4(), "role": "authenticated", "extra_claims": {"role": "postgres"}},
    ],
)
def test_rls_transaction_rejects_invalid_roles_and_claims(kwargs: dict[str, Any]) -> None:
    pool = FakePool()
    with pytest.raises(ValueError):
        with db.rls_transaction(pool=pool, **kwargs):
            pass
    assert pool.conn.calls == []


def test_rls_transaction_authenticated_sets_local_role_and_jwt_claims() -> None:
    uid = uuid4()
    pool = FakePool()

    with db.rls_transaction(
        user_id=uid,
        role="authenticated",
        extra_claims={"aud": "authenticated"},
        pool=pool,
    ) as conn:
        assert conn is pool.conn
        assert conn.in_tx is True

    assert pool.conn.in_tx is False
    assert len(pool.conn.calls) == 2

    role_stmt, role_params = pool.conn.calls[0]
    assert isinstance(role_stmt, sql.Composed)
    assert role_stmt.as_string(None) == 'SET LOCAL ROLE "authenticated"'
    assert role_params is None

    cfg_stmt, cfg_params = pool.conn.calls[1]
    assert "set_config('request.jwt.claims', %s, true)" in cfg_stmt
    assert "set_config('request.jwt.claim.sub', %s, true)" in cfg_stmt
    assert "set_config('request.jwt.claim.role', %s, true)" in cfg_stmt
    assert json.loads(cfg_params[0]) == {
        "aud": "authenticated",
        "role": "authenticated",
        "sub": str(uid),
    }
    assert cfg_params[1] == str(uid)
    assert cfg_params[2] == "authenticated"


def test_rls_transaction_anon_sets_local_role_without_sub() -> None:
    pool = FakePool()

    with db.rls_transaction(user_id=None, role="anon", pool=pool):
        pass

    assert len(pool.conn.calls) == 2
    assert pool.conn.calls[0][0].as_string(None) == 'SET LOCAL ROLE "anon"'
    assert pool.conn.calls[1][1] == ('{"role":"anon"}', "", "anon")


def test_db_transaction_runs_inside_transaction() -> None:
    pool = FakePool()
    with db.db_transaction(pool=pool) as conn:
        assert conn is pool.conn
        assert conn.in_tx is True
    assert pool.conn.in_tx is False


def test_ping_db_returns_true_on_ok_and_false_on_empty() -> None:
    assert db.ping_db(pool=FakePool(ping_row={"ok": 1})) is True
    assert db.ping_db(pool=FakePool(ping_row=None)) is False
