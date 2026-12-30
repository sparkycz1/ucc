"""CSRF protection for forms (signed double-submit cookie, bound to the session).

Pattern: a GET that renders a form sets (if missing, or bound to another
session) a `csrftoken` cookie, and the same value is embedded as a hidden
form field. On POST, both values must match *and* the token's HMAC must be
valid for the browser's current session cookie (see
`is_token_bound_to_request`). An attacker's cross-site page can neither
read nor set the user's cookie (SameSite=Strict, HttpOnly); one that can
plant a cookie anyway (a sibling subdomain) still can't produce a token
signed for the victim's session.

Usage in a router that renders a form:

    csrf_token, new_cookie = get_or_create_csrf_token(request)
    response = templates.TemplateResponse(request, "tpl.html", {"csrf_token": csrf_token, ...})
    if new_cookie:
        set_csrf_cookie(response, new_cookie)
    return response

The token must be in `context` BEFORE the template renders (`TemplateResponse`
renders the body immediately in its constructor) — that's why this is split
into "get the value" and "store it in a cookie" instead of one function
operating on an already-built response.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db

CSRF_COOKIE_NAME = "csrftoken"
CSRF_FORM_FIELD = "csrf_token"
# As long as a session can last: a page left open longer than the cookie had
# its next button rejected although the user was signed in.
_COOKIE_MAX_AGE_SECONDS = 60 * 60 * 24 * 30


def _session_binding(request: Request) -> str:
    """What a token is bound to: the browser's current login-session cookie
    (or "" before login). Imported lazily — `app.auth.sessions` pulls in the
    models, which this low-level module shouldn't need at import time."""
    from app.auth.sessions import SESSION_COOKIE_NAME

    return request.cookies.get(SESSION_COOKIE_NAME) or ""


def _signature(nonce: str, binding: str) -> str:
    key = get_settings().secret_key.get_secret_value().encode("utf-8")
    message = f"csrf|{nonce}|{binding}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _mint_token(request: Request) -> str:
    nonce = secrets.token_urlsafe(32)
    return f"{nonce}.{_signature(nonce, _session_binding(request))}"


def is_token_bound_to_request(request: Request, token: str) -> bool:
    """Does `token` carry a valid signature for *this* browser's session?

    A token is `<nonce>.<HMAC(SECRET_KEY, nonce + session cookie)>` — the
    "signed double-submit cookie" pattern. Matching cookie and form values
    alone would accept a pair an attacker planted (a sibling subdomain can
    set cookies for the parent domain); bound to the session, a planted
    token stops working the moment the victim's session differs from the
    attacker's, and every token rotates at login, logout and impersonation.
    A pre-0.4.6 token (no signature) is simply not valid and gets replaced
    on the next page load."""
    nonce, sep, signature = token.rpartition(".")
    if not sep or not nonce or not signature:
        return False
    expected = _signature(nonce, _session_binding(request))
    return hmac.compare_digest(signature, expected)


def get_or_create_csrf_token(request: Request) -> tuple[str, str | None]:
    """Return (token_for_template, value_for_new_cookie_or_None).

    The second element is `None` when the client already has a cookie that
    is valid for its current session (see `is_token_bound_to_request`) — in
    that case it shouldn't be re-set (that would needlessly extend its
    lifetime). It's also `None` when `app.auth.middleware` already decided
    on a token for this same request (`request.state.csrf_token`, set
    before any route runs) — reusing that instead of minting a second,
    different one is what keeps a route's own token-in-the-form consistent
    with the one cookie the middleware will actually set on the response.
    A cookie bound to another session (say, the anonymous one from before
    login) is replaced, not reused.
    """
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    if existing and is_token_bound_to_request(request, existing):
        return existing, None
    already_provisioned = getattr(request.state, "csrf_token", None)
    if already_provisioned:
        return already_provisioned, None
    new_token = _mint_token(request)
    return new_token, new_token


def set_csrf_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=get_settings().is_production,
        max_age=_COOKIE_MAX_AGE_SECONDS,
    )


async def verify_csrf(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """FastAPI dependency — add to every state-changing (POST/PUT/DELETE) endpoint."""
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    form = await request.form()
    form_token = form.get(CSRF_FORM_FIELD)
    if (
        not cookie_token
        or not form_token
        or not secrets.compare_digest(
            # Bytes: `compare_digest` raises on non-ASCII text, a 500 for junk.
            str(form_token).encode(errors="replace"),
            cookie_token.encode(errors="replace"),
        )
        or not is_token_bound_to_request(request, cookie_token)
    ):
        # Imported lazily: app.audit -> app.db.session -> app.core.config
        # would otherwise be a real import-time cycle with app.core.csrf
        # (app.auth.middleware imports both this module and app.audit).
        from app.audit import log_event
        from app.db.models.audit_log import AuditOutcome

        await log_event(
            db,
            request=request,
            action="auth.csrf_rejected",
            summary=f"Blocked {request.method} {request.url.path}: missing or invalid CSRF token",
            outcome=AuditOutcome.DENIED,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token — reload the page and try again.",
        )
