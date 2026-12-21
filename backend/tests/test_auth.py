"""Offline unit tests for Supabase Bearer JWT verification and FastAPI auth dependency."""

from uuid import uuid4

from fastapi import HTTPException
import httpx
import pytest

from app import auth
from app.config import Settings


def _test_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://postgres:test@localhost:5432/foodwise",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-test-key",
    )


def test_extract_bearer_token_valid() -> None:
    assert auth.extract_bearer_token("Bearer abc.def.ghi") == "abc.def.ghi"
    assert auth.extract_bearer_token("  bearer token-123  ") == "token-123"


@pytest.mark.parametrize("header", [None, "", "   ", "Basic abc", "Bearer", "Bearer ", "Bearer a b"])
def test_extract_bearer_token_rejects_malformed(header: str | None) -> None:
    with pytest.raises(auth.AuthInvalidTokenError):
        auth.extract_bearer_token(header)


def test_verify_supabase_token_succeeds_with_anon_key_and_bearer() -> None:
    uid = uuid4()
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["apikey"] = request.headers["apikey"]
        seen["authorization"] = request.headers["authorization"]
        return httpx.Response(200, json={"id": str(uid), "email": " mostafa@example.com "})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        user = auth.verify_supabase_token(
            "valid-jwt",
            supabase_url="https://example.supabase.co/",
            supabase_anon_key="anon-test-key",
            client=client,
        )

    assert seen == {
        "url": "https://example.supabase.co/auth/v1/user",
        "apikey": "anon-test-key",
        "authorization": "Bearer valid-jwt",
    }
    assert user.id == uid
    assert user.email == "mostafa@example.com"
    assert user.role == "authenticated"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401),
        httpx.Response(403),
        httpx.Response(200, json={"email": "missing-id@example.com"}),
        httpx.Response(200, json={"id": "not-a-uuid"}),
        httpx.Response(200, json=["unexpected", "list"]),
    ],
)
def test_verify_supabase_token_rejects_invalid_status_or_payload(
    response: httpx.Response,
) -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda r: response)) as client:
        with pytest.raises(auth.AuthInvalidTokenError):
            auth.verify_supabase_token(
                "bad-jwt",
                supabase_url="https://example.supabase.co",
                supabase_anon_key="anon-test-key",
                client=client,
            )


@pytest.mark.parametrize("mode", ["timeout", "http_500", "invalid_json"])
def test_verify_supabase_token_raises_unavailable_on_outages(mode: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if mode == "http_500":
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(200, content=b"{bad", headers={"content-type": "application/json"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(auth.AuthServiceUnavailableError):
            auth.verify_supabase_token(
                "jwt",
                supabase_url="https://example.supabase.co",
                supabase_anon_key="anon-test-key",
                client=client,
            )


def test_get_current_user_maps_errors_to_http_401_and_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _test_settings()

    with pytest.raises(HTTPException) as exc_401:
        auth.get_current_user(settings=settings, authorization=None)
    assert exc_401.value.status_code == 401
    assert exc_401.value.headers == {"WWW-Authenticate": "Bearer"}

    def raise_unavailable(*args, **kwargs):
        raise auth.AuthServiceUnavailableError("down")

    monkeypatch.setattr(auth, "verify_supabase_token", raise_unavailable)
    with pytest.raises(HTTPException) as exc_503:
        auth.get_current_user(settings=settings, authorization="Bearer some-token")
    assert exc_503.value.status_code == 503
