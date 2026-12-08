from __future__ import annotations

import datetime as dt
import json
import logging

import httpx

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.github import GitHubClient
from app.models import AppSettings, ProviderSettings
from app.ai import Provider, provider_config
from app.config import get_settings
from app.provider_settings import ProviderUpdate, decode_overrides, effective_settings, public_settings
from app.schemas import SettingsStatus, SettingsUpdate
from app.security import encrypt_token, try_decrypt_token

router = APIRouter(prefix="/api/settings", tags=["settings"])
audit = logging.getLogger("informer.security")

_VALID_PREFIXES = ("ghp_", "github_pat_", "gho_")


def _mask(token: str) -> str:
    if len(token) <= 8:
        return "•" * len(token)
    return f"{token[:4]}{'•' * 4}{token[-4:]}"


async def _get_row(db: AsyncSession) -> AppSettings | None:
    result = await db.execute(select(AppSettings).limit(1))
    return result.scalar_one_or_none()


async def _get_or_create_row(db: AsyncSession) -> AppSettings:
    row = await _get_row(db)
    if row is None:
        row = AppSettings()
        db.add(row)
        await db.flush()
    return row


@router.get("", response_model=SettingsStatus)
async def get_settings_status(db: AsyncSession = Depends(get_db)) -> SettingsStatus:
    row = await _get_row(db)
    if row is not None and row.github_token_encrypted is not None:
        if row.github_token_encrypted == "":
            return SettingsStatus(configured=False)
        token = try_decrypt_token(row.github_token_encrypted)
        if token is None:
            # SECRET_KEY changed since the PAT was saved — the stored token is
            # unrecoverable, so present as unconfigured and let the user re-enter it.
            return SettingsStatus(configured=False)
        return SettingsStatus(configured=True, valid=None, login=row.github_login, masked_hint=_mask(token))
    env_token = get_settings().github_token
    if env_token and env_token.strip():
        return SettingsStatus(configured=True, valid=None, login=None, masked_hint=_mask(env_token.strip()))
    return SettingsStatus(configured=False)


@router.put("", response_model=SettingsStatus)
async def update_settings(body: SettingsUpdate, db: AsyncSession = Depends(get_db)) -> SettingsStatus:
    token = body.github_token.strip()
    if not token.startswith(_VALID_PREFIXES):
        raise HTTPException(
            status_code=400,
            detail="Doesn't look like a GitHub PAT (expected it to start with ghp_ or github_pat_)",
        )

    row = await _get_or_create_row(db)
    row.github_token_encrypted = encrypt_token(token)
    row.github_login = None
    row.token_updated_at = dt.datetime.now(dt.timezone.utc)
    await db.commit()
    audit.warning("GitHub credential updated")
    return SettingsStatus(configured=True, valid=None, login=None, masked_hint=_mask(token))


@router.post("/validate", response_model=SettingsStatus)
async def validate_settings(db: AsyncSession = Depends(get_db)) -> SettingsStatus:
    row = await _get_row(db)
    token: str | None = None
    if row is not None and row.github_token_encrypted is not None:
        if row.github_token_encrypted == "":
            raise HTTPException(status_code=400, detail="No GitHub token configured yet")
        token = try_decrypt_token(row.github_token_encrypted)
        if token is None:
            raise HTTPException(
                status_code=400,
                detail="Stored token can't be decrypted (SECRET_KEY changed) — re-enter your PAT.",
            )
    else:
        env_token = get_settings().github_token
        if env_token and env_token.strip():
            token = env_token.strip()
    if not token:
        raise HTTPException(status_code=400, detail="No GitHub token configured yet")
    try:
        async with GitHubClient(token) as client:
            user = await client.get_authenticated_user()
    except Exception:
        return SettingsStatus(configured=True, valid=False, login=row.github_login if row else None, masked_hint=_mask(token))

    login = user.get("login")
    if row is not None:
        row.github_login = login
        await db.commit()
    return SettingsStatus(configured=True, valid=True, login=login, masked_hint=_mask(token))


@router.delete("", response_model=SettingsStatus)
async def remove_token(db: AsyncSession = Depends(get_db)):
    row = await _get_or_create_row(db)
    row.github_token_encrypted = ""
    row.github_login = None
    await db.commit()
    audit.warning("GitHub credential removed")
    return SettingsStatus(configured=False)


@router.get("/providers")
async def get_providers(settings=Depends(effective_settings)):
    return public_settings(settings)


@router.put("/providers")
async def update_providers(body: ProviderUpdate, db: AsyncSession = Depends(get_db)):
    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name is None:
        dialect_name = "sqlite" if get_settings().database_url.strip().startswith("sqlite") else "postgresql"
    insert_fn = sqlite_insert if dialect_name == "sqlite" else pg_insert
    await db.execute(insert_fn(ProviderSettings).values(id=1, encrypted_payload=encrypt_token("{}"))
                     .on_conflict_do_nothing(index_elements=["id"]))
    row = (await db.execute(select(ProviderSettings).where(ProviderSettings.id == 1).with_for_update())).scalar_one()
    overrides = decode_overrides(row)
    values = body.model_dump(exclude={"openai_api_key", "gemini_api_key"})
    for key in ("openai_api_key", "gemini_api_key"):
        secret = getattr(body, key)
        if secret is not None:
            values[key] = secret.get_secret_value()
    overrides.update(values)
    row.encrypted_payload = encrypt_token(json.dumps(overrides))
    await db.commit()
    audit.warning("Provider configuration updated; fields=%s", ",".join(sorted(values)))
    return public_settings(get_settings().model_copy(update=overrides))


@router.delete("/providers")
async def reset_providers(db: AsyncSession = Depends(get_db)):
    await db.execute(delete(ProviderSettings).where(ProviderSettings.id == 1))
    await db.commit()
    audit.warning("Provider configuration reset to installation defaults")
    return public_settings(get_settings())


@router.post("/providers/{provider}/test")
async def test_provider(provider: Provider, settings=Depends(effective_settings)):
    if not provider_config(settings, provider)["configured"]:
        raise HTTPException(400, "Save an API key for this provider first.")
    headers = {}
    if provider == "openai":
        url = "https://api.openai.com/v1/models"
        headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
    elif provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key": settings.gemini_api_key}
    else:
        url = settings.ollama_base_url.rstrip("/") + "/api/tags"
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
        return {"message": "Connection succeeded. Credentials accepted; model access and generation quota are checked when you request advice."}
    except httpx.HTTPError:
        raise HTTPException(502, "Connection failed. Check the saved key and provider availability. For Ollama, start the local server.") from None
