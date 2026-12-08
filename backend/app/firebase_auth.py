"""Lightweight Firebase ID token verification using Google's public JWKS."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx
import jwt
from jwt import InvalidTokenError, PyJWK

JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"

_cache_lock = asyncio.Lock()
_jwks_by_kid: dict[str, dict] = {}
_jwks_expires_at: float = 0.0


@dataclass(frozen=True)
class AuthenticatedUser:
    uid: str
    email: str


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def clear_jwks_cache() -> None:
    global _jwks_by_kid, _jwks_expires_at
    _jwks_by_kid = {}
    _jwks_expires_at = 0.0


def _parse_max_age(cache_control: str | None) -> int:
    if not cache_control:
        return 300
    for part in cache_control.split(","):
        part = part.strip().lower()
        if part.startswith("max-age="):
            try:
                return max(60, min(86400, int(part.split("=", 1)[1])))
            except ValueError:
                return 300
    return 300


async def _fetch_jwks(force_refresh: bool = False) -> dict[str, dict]:
    global _jwks_by_kid, _jwks_expires_at
    now = time.monotonic()
    if not force_refresh and _jwks_by_kid and now < _jwks_expires_at:
        return _jwks_by_kid

    async with _cache_lock:
        now = time.monotonic()
        if not force_refresh and _jwks_by_kid and now < _jwks_expires_at:
            return _jwks_by_kid
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
                response = await client.get(JWKS_URL)
                response.raise_for_status()
                payload = response.json()
        except Exception as exc:
            raise AuthError(503, "Could not fetch Google token signing keys.") from exc

        keys = {k["kid"]: k for k in payload.get("keys", []) if isinstance(k, dict) and k.get("kid")}
        if not keys:
            raise AuthError(503, "Google JWKS response contained no signing keys.")
        _jwks_by_kid = keys
        _jwks_expires_at = time.monotonic() + _parse_max_age(response.headers.get("cache-control"))
        return _jwks_by_kid


async def verify_firebase_token(
    token: str,
    project_id: str,
    allowed_emails: set[str],
) -> AuthenticatedUser:
    if not project_id:
        raise AuthError(503, "FIREBASE_PROJECT_ID is not configured.")
    if not allowed_emails:
        raise AuthError(503, "ALLOWED_EMAILS must be configured for Google sign-in.")

    try:
        header = jwt.get_unverified_header(token)
    except InvalidTokenError as exc:
        raise AuthError(401, "Invalid authentication token.") from exc

    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise AuthError(401, "Authentication token is missing key ID.")

    keys = await _fetch_jwks(force_refresh=False)
    jwk_dict = keys.get(kid)
    if jwk_dict is None:
        keys = await _fetch_jwks(force_refresh=True)
        jwk_dict = keys.get(kid)
    if jwk_dict is None:
        raise AuthError(401, "Authentication token signing key is unknown.")

    try:
        signing_key = PyJWK.from_dict(jwk_dict).key
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            audience=project_id,
            issuer=f"https://securetoken.google.com/{project_id}",
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except InvalidTokenError as exc:
        raise AuthError(401, "Authentication token expired or invalid.") from exc

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub or len(sub) > 128:
        raise AuthError(401, "Authentication token subject is invalid.")

    email = claims.get("email")
    email_verified = claims.get("email_verified") is True
    if not isinstance(email, str) or not email or not email_verified:
        raise AuthError(403, "A verified Google email address is required.")

    if email.strip().lower() not in allowed_emails:
        raise AuthError(403, "This Google account is not authorized for this Informer instance.")

    return AuthenticatedUser(uid=sub, email=email.strip().lower())
