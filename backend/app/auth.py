"""Supabase Bearer JWT authentication dependency for FastAPI routes.

Verifies caller tokens against Supabase Auth (`/auth/v1/user`) using only
`SUPABASE_ANON_KEY` (never `SUPABASE_SERVICE_ROLE_KEY`, never client-trusted
`X-User-Id` headers). Automatically honors asymmetric JWKS/HS256 signatures,
token expiry, and revoked sessions.
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
import httpx
from pydantic import BaseModel

from app.config import Settings, get_settings


class AuthenticatedUser(BaseModel):
    """Verified Supabase user identity passed into `rls_transaction(user_id=...)`."""

    id: UUID
    email: str | None = None
    role: Literal["authenticated"] = "authenticated"


class AuthInvalidTokenError(ValueError):
    """Raised when the Bearer token is missing, malformed, expired, or rejected."""


class AuthServiceUnavailableError(RuntimeError):
    """Raised when Supabase Auth cannot be reached or returns an unexpected 5xx."""


def extract_bearer_token(authorization: str | None) -> str:
    """Extract a non-empty Bearer token from an HTTP Authorization header."""
    if not authorization:
        raise AuthInvalidTokenError("Missing Authorization header")

    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthInvalidTokenError("Authorization header must use 'Bearer <token>' format")

    return parts[1]


def verify_supabase_token(
    token: str,
    *,
    supabase_url: str,
    supabase_anon_key: str,
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
) -> AuthenticatedUser:
    """Verify a Supabase access token via `GET /auth/v1/user`."""
    endpoint = f"{supabase_url.rstrip('/')}/auth/v1/user"
    headers = {
        "apikey": supabase_anon_key,
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    try:
        if client is not None:
            response = client.get(endpoint, headers=headers, timeout=timeout_seconds)
        else:
            with httpx.Client(timeout=timeout_seconds) as managed_client:
                response = managed_client.get(endpoint, headers=headers)
    except httpx.HTTPError as exc:
        raise AuthServiceUnavailableError("Authentication service unavailable") from exc

    if response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
        raise AuthInvalidTokenError("Invalid or expired authentication token")

    if response.status_code != status.HTTP_200_OK:
        raise AuthServiceUnavailableError(
            f"Unexpected authentication service status: {response.status_code}"
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise AuthServiceUnavailableError("Malformed authentication service response") from exc

    if not isinstance(payload, dict) or not payload.get("id"):
        raise AuthInvalidTokenError("Authentication response missing user id")

    try:
        user_id = UUID(str(payload["id"]))
    except ValueError as exc:
        raise AuthInvalidTokenError("Authentication response contained invalid user id") from exc

    raw_email = payload.get("email")
    email = str(raw_email).strip() if isinstance(raw_email, str) and raw_email.strip() else None
    return AuthenticatedUser(id=user_id, email=email, role="authenticated")


def get_current_user(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthenticatedUser:
    """FastAPI dependency returning a verified Supabase user or raising 401/503."""
    try:
        token = extract_bearer_token(authorization)
        return verify_supabase_token(
            token,
            supabase_url=str(settings.supabase_url),
            supabase_anon_key=settings.supabase_anon_key.get_secret_value(),
            timeout_seconds=settings.http_timeout_seconds,
        )
    except AuthInvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AuthServiceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service temporarily unavailable",
        ) from exc
