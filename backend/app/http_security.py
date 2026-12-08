"""Browser and resource protections for local loopback or Firebase-protected cloud API."""
import asyncio
import hmac
import ipaddress
import logging
import os
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from app.config import Settings, get_settings
from app.firebase_auth import AuthError, verify_firebase_token

audit = logging.getLogger("informer.security")
MAX_BODY = 64 * 1024
_PUBLIC_PATHS = frozenset({"/api/health", "/api/auth/status"})
_CRON_PATHS = frozenset({"/api/cron/poll", "/api/cron/report"})


def effective_cors_origins(settings: Settings) -> list[str]:
    origins = list(settings.cors_origins)
    for env_key in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
        host = os.environ.get(env_key, "").strip()
        if host:
            origin = host if host.startswith(("http://", "https://")) else f"https://{host}"
            if origin not in origins:
                origins.append(origin)
    if settings.public_app_url:
        origin = settings.public_app_url.strip().rstrip("/")
        if origin and origin not in origins:
            origins.append(origin)
    return origins


def _allowed_hosts(settings: Settings, origins: list[str]) -> set[str]:
    hosts: set[str] = set()
    if not settings.is_vercel:
        hosts.update({"localhost", "127.0.0.1", "::1"})
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    return hosts


def _extract_bearer(headers: Headers) -> str | None:
    auth = headers.get("authorization", "")
    parts = auth.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


class LocalSecurityMiddleware:
    def __init__(self, app):
        self.app = app
        # Global limits are intentional: this is a single-user personal service.
        self.windows = defaultdict(deque)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        settings = get_settings()
        cloud_mode = settings.is_vercel or settings.firebase_auth_enabled

        async def secured_send(message):
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Content-Type-Options"] = "nosniff"
                response_headers["X-Frame-Options"] = "DENY"
                response_headers["Referrer-Policy"] = "no-referrer"
                response_headers["Cache-Control"] = "no-store"
                response_headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
                response_headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            await send(message)

        async def reject(status, detail, extra=None):
            audit.warning("API request rejected; status=%s", status)
            await JSONResponse({"detail": detail}, status_code=status, headers=extra)(scope, receive, secured_send)

        try:
            host = (urlsplit("http://" + headers.get("host", "")).hostname or "").lower()
        except ValueError:
            return await reject(403, "Invalid host header.")

        origins = effective_cors_origins(settings)
        if not cloud_mode:
            try:
                peer = ipaddress.ip_address(scope.get("client", ("", 0))[0])
                local_peer = peer.is_loopback or bool(getattr(peer, "ipv4_mapped", None) and peer.ipv4_mapped.is_loopback)
            except ValueError:
                return await reject(403, "Informer accepts local connections only.")
            if host not in ("localhost", "127.0.0.1", "::1") or not local_peer:
                return await reject(403, "Informer accepts local connections only.")
        else:
            allowed_hosts = _allowed_hosts(settings, origins)
            if not host or (allowed_hosts and host not in allowed_hosts):
                return await reject(403, "This deployment host is not allowed.")

        origin = headers.get("origin")
        same_origin_candidates = {f"https://{host}", f"http://{host}"} if host else set()
        if origin and origin not in origins and origin not in same_origin_candidates:
            return await reject(403, "This browser origin is not allowed.")
        if headers.get("sec-fetch-site") == "cross-site" and not origin:
            return await reject(403, "Cross-site requests are not allowed.")

        method = scope["method"]
        path = scope["path"]
        is_cron = path in _CRON_PATHS

        if cloud_mode and method != "OPTIONS" and path not in _PUBLIC_PATHS:
            token = _extract_bearer(headers)
            if is_cron:
                if not settings.cron_secret:
                    return await reject(503, "CRON_SECRET is not configured.")
                if not token or not hmac.compare_digest(token, settings.cron_secret):
                    return await reject(401, "Invalid cron authorization.")
            else:
                if not settings.firebase_auth_enabled:
                    return await reject(503, "Firebase authentication is not configured.")
                if not token:
                    return await reject(401, "Sign in with Google to continue.")
                try:
                    scope["user"] = await verify_firebase_token(
                        token,
                        settings.firebase_project_id or "",
                        settings.allowed_email_set,
                    )
                except AuthError as exc:
                    return await reject(exc.status_code, exc.detail)

        mutation = method not in ("GET", "HEAD", "OPTIONS")
        if mutation and not is_cron and headers.get("x-informer-request") != "1":
            return await reject(403, "Missing browser request protection header.")
        if mutation and not is_cron and headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return await reject(415, "Use application/json for API changes.")
        if method != "OPTIONS":
            bucket = "advice" if path.endswith("/advice") else "changes" if mutation else "reads"
            limit = {"advice": 6, "changes": 30, "reads": 120}[bucket]
            now = time.monotonic()
            window = self.windows[bucket]
            while window and window[0] <= now - 60:
                window.popleft()
            if len(window) >= limit:
                return await reject(429, "Too many requests. Wait a minute and retry.", {"Retry-After": "60"})
            window.append(now)
        try:
            if int(headers.get("content-length", "0")) > MAX_BODY:
                return await reject(413, "Request body exceeds 64 KiB.")
        except ValueError:
            return await reject(400, "Invalid request length.")
        # Enforce the real size too, including requests without Content-Length.
        body = bytearray()
        while True:
            try:
                message = await asyncio.wait_for(receive(), timeout=10)
            except TimeoutError:
                return await reject(408, "Request body timed out.")
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > MAX_BODY:
                return await reject(413, "Request body exceeds 64 KiB.")
            if not message.get("more_body", False):
                break
        consumed = False

        async def bounded_receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, secured_send)
