from __future__ import annotations

import hmac
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

CSRF_COOKIE_NAME = "freecord_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FIELD_NAME = "csrf_token"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_EXEMPT_PREFIXES = ("/api/oauth/", "/verify")


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def set_csrf_cookie(response, token: str) -> str:
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=token,
        httponly=False,
        max_age=60 * 60 * 24 * 7,
        samesite="lax",
        secure=False,
        path="/",
    )
    return token


def request_csrf_token(request: Request) -> str:
    token = getattr(request.state, "csrf_token", None)
    if token:
        return token
    token = request.cookies.get(CSRF_COOKIE_NAME) or generate_csrf_token()
    request.state.csrf_token = token
    return token


def tokens_match(cookie_token: str | None, submitted_token: str | None) -> bool:
    if not cookie_token or not submitted_token:
        return False
    return hmac.compare_digest(cookie_token, submitted_token)


def _extract_multipart_token(body: bytes, content_type: str) -> str | None:
    boundary = None
    for chunk in content_type.split(";")[1:]:
        key, _, value = chunk.strip().partition("=")
        if key.strip().lower() == "boundary":
            boundary = value.strip().strip('"')
            break
    if not boundary:
        return None
    marker = boundary.encode()
    for part in body.split(b"--" + marker):
        head, sep, payload = part.partition(b"\r\n\r\n")
        if sep and b'name="csrf_token"' in head:
            return payload.rstrip(b"\r\n").decode("utf-8", "ignore")
    return None


def _extract_body_token(body: bytes, content_type: str) -> str | None:
    if "application/x-www-form-urlencoded" in content_type:
        from urllib.parse import parse_qs

        parsed = parse_qs(body.decode("utf-8", "ignore"))
        values = parsed.get(CSRF_FIELD_NAME)
        return values[0] if values else None
    if "multipart/form-data" in content_type:
        return _extract_multipart_token(body, content_type)
    return None


def attach_csrf(request: Request) -> str:
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    token = existing or generate_csrf_token()
    request.state.csrf_token = token
    return token


async def csrf_protect_middleware(request: Request, call_next):
    token = attach_csrf(request)
    existing_cookie = request.cookies.get(CSRF_COOKIE_NAME)

    if request.method.upper() in _SAFE_METHODS:
        response = await call_next(request)
        if existing_cookie != token:
            set_csrf_cookie(response, token)
        return response

    path = request.url.path
    if path.startswith(_EXEMPT_PREFIXES):
        return await call_next(request)

    submitted = request.headers.get(CSRF_HEADER_NAME)
    if not submitted:
        content_type = request.headers.get("content-type", "")
        body = await request.body()
        submitted = _extract_body_token(body, content_type)

        async def replay_receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request._receive = replay_receive
    if not tokens_match(token, submitted):
        return JSONResponse(
            status_code=403,
            content={"detail": "CSRF token missing or invalid. Refresh the page and try again."},
        )
    return await call_next(request)


def csrf_token_processor(request: Request) -> dict:
    return {"csrf_token": lambda: request_csrf_token(request)}
