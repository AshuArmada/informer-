import datetime as dt
import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import firebase_auth, http_security
from app.config import Settings
from app.firebase_auth import AuthError, clear_jwks_cache, verify_firebase_token
from app.http_security import LocalSecurityMiddleware


def _make_rsa_jwk(kid: str = "test-key-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def _mint_token(
    private_key,
    *,
    kid: str = "test-key-1",
    project_id: str = "informer-proj",
    email: str = "owner@gmail.com",
    email_verified: bool = True,
    exp_offset: int = 3600,
) -> str:
    now = int(time.time())
    payload = {
        "iss": f"https://securetoken.google.com/{project_id}",
        "aud": project_id,
        "sub": "user-123",
        "iat": now - 10,
        "exp": now + exp_offset,
        "email": email,
        "email_verified": email_verified,
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid})


def _mock_jwks(monkeypatch, jwk_dict):
    clear_jwks_cache()
    original = httpx.AsyncClient

    def handler(request):
        assert str(request.url) == firebase_auth.JWKS_URL
        return httpx.Response(200, json={"keys": [jwk_dict]}, headers={"Cache-Control": "max-age=300"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.asyncio
async def test_verify_firebase_token_accepts_allowlisted_user(monkeypatch):
    private_key, jwk_dict = _make_rsa_jwk()
    _mock_jwks(monkeypatch, jwk_dict)
    token = _mint_token(private_key, email="Owner@Gmail.com")
    user = await verify_firebase_token(token, "informer-proj", {"owner@gmail.com"})
    assert user.uid == "user-123"
    assert user.email == "owner@gmail.com"


@pytest.mark.asyncio
async def test_verify_firebase_token_rejects_unauthorized_or_invalid(monkeypatch):
    private_key, jwk_dict = _make_rsa_jwk()
    _mock_jwks(monkeypatch, jwk_dict)

    # Non-allowlisted email
    with pytest.raises(AuthError) as exc:
        await verify_firebase_token(_mint_token(private_key, email="stranger@gmail.com"), "informer-proj", {"owner@gmail.com"})
    assert exc.value.status_code == 403

    # Unverified email
    with pytest.raises(AuthError) as exc:
        await verify_firebase_token(_mint_token(private_key, email_verified=False), "informer-proj", {"owner@gmail.com"})
    assert exc.value.status_code == 403

    # Expired token
    with pytest.raises(AuthError) as exc:
        await verify_firebase_token(_mint_token(private_key, exp_offset=-60), "informer-proj", {"owner@gmail.com"})
    assert exc.value.status_code == 401

    # Wrong project audience
    with pytest.raises(AuthError) as exc:
        await verify_firebase_token(_mint_token(private_key, project_id="other-proj"), "informer-proj", {"owner@gmail.com"})
    assert exc.value.status_code == 401

    # Empty allowlist fails closed
    with pytest.raises(AuthError) as exc:
        await verify_firebase_token(_mint_token(private_key), "informer-proj", set())
    assert exc.value.status_code == 503


def test_cloud_middleware_enforces_firebase_and_cron_auth(monkeypatch):
    private_key, jwk_dict = _make_rsa_jwk()
    _mock_jwks(monkeypatch, jwk_dict)

    cloud_settings = Settings(
        _env_file=None,
        secret_key="test-secret",
        deployment_mode="vercel",
        firebase_project_id="informer-proj",
        allowed_emails="owner@gmail.com",
        cron_secret="super-cron-secret",
        public_app_url="https://informer.vercel.app",
    )
    monkeypatch.setattr(http_security, "get_settings", lambda: cloud_settings)

    app = FastAPI()
    app.add_middleware(LocalSecurityMiddleware)

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/private")
    async def private():
        return {"secret": True}

    @app.get("/api/cron/poll")
    async def cron_poll():
        return {"polled": True}

    client = TestClient(app, base_url="https://informer.vercel.app", client=("203.0.113.10", 443))

    # Public health endpoint works without auth
    assert client.get("/api/health").status_code == 200

    # Private route rejects missing or wrong token
    assert client.get("/api/private").status_code == 401
    token = _mint_token(private_key)
    assert client.get("/api/private", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    # Cron endpoint rejects user or missing token, accepts CRON_SECRET
    assert client.get("/api/cron/poll").status_code == 401
    assert client.get("/api/cron/poll", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/cron/poll", headers={"Authorization": "Bearer super-cron-secret"}).status_code == 200

    # Disallowed Host header is rejected
    bad_host_client = TestClient(app, base_url="https://evil.example", client=("203.0.113.10", 443))
    assert bad_host_client.get("/api/health").status_code == 403
