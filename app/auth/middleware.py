"""The ASGI middleware that puts auth in front of every page.

Registered in `app.main` — see that module's comment on middleware
ordering for why it has to be registered *before* the security-headers
middleware (so CSP etc. still land on a redirect-to-login response, not
just on responses that reached a real route).

Three things happen on every request, public or not:

1. A CSRF token is ensured (`app.core.csrf`) and stashed on
   `request.state.csrf_token` — this lets `base.html` (and the login pages)
   render a token-carrying form without every route needing its own
   `get_or_create_csrf_token`/`set_csrf_cookie` dance just for that. Routes
   that already do that dance themselves (most of the pre-existing ones)
   are unaffected — they just read back the same cookie this already set.
2. `request.state.locale` is set to the default (English) — overwritten
   below with the session's own account's chosen language, if any — so
   every template can call `t(request, "some.key")` unconditionally,
   logged in or not. See `app.i18n`'s module docstring.
3. Everything *not* on the public allowlist below requires a valid session
   (`app.auth.sessions`); `request.state.user`/`request.state.session` are
   set from it for the rest of the request. A missing/expired/revoked
   session redirects to `/login?next=<path>`.

This opens its own DB session via `request.app.state.db_session_factory`
rather than FastAPI's `Depends(get_db)` — middleware runs outside the
dependency-injection system. Same reasoning `app/tasks/jobs.py` already
uses `AsyncSessionLocal` directly for background jobs; the factory is on
`app.state` (see `app.main`'s `lifespan`) rather than imported directly so
tests can point it at their own SQLite engine (see `tests/conftest.py`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlsplit

from fastapi import Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from app.auth import password_change, second_factor
from app.auth.sessions import SESSION_COOKIE_NAME, get_valid_session
from app.core.config import get_settings
from app.core.csrf import get_or_create_csrf_token, set_csrf_cookie
from app.i18n import get_locale

# Reachable with no session at all. Exact paths, plus two prefixes below.
_PUBLIC_PATHS = frozenset(
    {
        "/login",
        "/login/password",
        "/login/totp",
        "/login/webauthn/options",
        "/login/webauthn/verify",
        "/logout",
        "/healthz",
        "/auth/oidc/login",
        "/auth/oidc/callback",
    }
)
# `/static/`: CSS/JS/the vendored htmx build — the login page needs these
# too. `/branding/`: a deployer's custom logo/favicon (app.web.routes.branding) —
# same reasoning as `/static/`, the login page needs these too.
_PUBLIC_PREFIXES = ("/static/", "/branding/")


# Reachable with a valid session even while a role's `require_totp` block is
# in effect — enrolling TOTP (GET renders the form, POST confirms it),
# registering a passkey instead (same enrollment requirement, satisfied
# either way — see `app.auth.second_factor`), the account page it's all
# linked from, and logging out (a blocked user who won't or can't enroll
# right now must still be able to end their own session, not just be
# trapped on the enrollment page). Nothing else.
_TOTP_ENROLL_ALLOWLIST = frozenset(
    {
        "/account",
        "/account/totp/enroll",
        "/account/webauthn/register/options",
        "/account/webauthn/register/verify",
        "/logout",
    }
)


def _is_public(path: str) -> bool:
    return path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES)


# Reachable while the account must still replace a password an administrator
# chose (`app.auth.password_change`): the form for it, and signing out.
_PASSWORD_CHANGE_ALLOWLIST = frozenset({"/account", "/account/password", "/logout"})


def _return_path(request: Request) -> str:
    """The page to come back to after signing in. For htmx that is the page
    the request came from, not the fragment it asked for; a form post has no
    page of its own to go back to. `/login` re-checks whatever it is given
    (`app.web.redirects`)."""
    if request.headers.get("HX-Request") == "true":
        try:
            url = urlsplit(request.headers.get("HX-Current-URL", "/"))
        except ValueError:
            return "/"
        path, query = url.path or "/", url.query
    elif request.method in ("GET", "HEAD"):
        path, query = request.url.path, request.url.query
    else:
        return "/"
    return f"{path}?{query}" if query else path


def _redirect_to_login(request: Request) -> Response:
    next_path = _return_path(request)
    login_url = f"/login?next={quote(next_path, safe='')}"
    if request.headers.get("HX-Request") == "true":
        # A plain redirect response to an htmx-driven request gets its HTML
        # swapped into whatever element made the request, not navigated —
        # HX-Redirect tells
        # htmx to navigate the whole page instead.
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": login_url})
    return RedirectResponse(url=login_url, status_code=status.HTTP_303_SEE_OTHER)


def _redirect_to_owed_step(request: Request, url: str) -> Response:
    """Off to `url`, where the account finishes what it owes before it may
    do anything else."""
    if request.headers.get("HX-Request") == "true":
        # Same reasoning as `_redirect_to_login` above.
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


async def require_auth(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    csrf_token, new_csrf_cookie = get_or_create_csrf_token(request)
    request.state.csrf_token = csrf_token
    # Default for every request, including the login page and every other
    # public/anonymous one — there's no account yet to have a preference.
    # Overwritten below once a session resolves to one that has chosen a
    # non-default language. `Settings.default_locale` (DEFAULT_LANGUAGE)
    # is the deploy-wide starting point; see app.i18n's module docstring.
    request.state.locale = get_locale(None, default=get_settings().default_locale)

    if not _is_public(request.url.path):
        session = None
        enrollment_required = False
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        if raw_token:
            db_session_factory = request.app.state.db_session_factory
            async with db_session_factory() as db:
                session = await get_valid_session(db, raw_token)
                if session is not None:
                    enrollment_required = await second_factor.is_missing(db, session.user)

        if session is None:
            if request.headers.get("accept", "").startswith("application/json"):
                response: Response = JSONResponse(
                    {"detail": "Not authenticated."}, status_code=status.HTTP_401_UNAUTHORIZED
                )
            else:
                response = _redirect_to_login(request)
            if new_csrf_cookie:
                set_csrf_cookie(response, new_csrf_cookie)
            return response

        request.state.user = session.user
        request.state.session = session
        request.state.impersonator = session.impersonator
        request.state.locale = get_locale(
            session.user.locale, default=get_settings().default_locale
        )

        # The password first: the second factor is confirmed with it, and an
        # account that owes both would otherwise be sent in circles.
        owed_step = None
        if password_change.is_due_for_session(session):
            if request.url.path not in _PASSWORD_CHANGE_ALLOWLIST:
                owed_step = "/account"
        elif enrollment_required and request.url.path not in _TOTP_ENROLL_ALLOWLIST:
            owed_step = "/account/totp/enroll"
        if owed_step is not None:
            response = _redirect_to_owed_step(request, owed_step)
            if new_csrf_cookie:
                set_csrf_cookie(response, new_csrf_cookie)
            return response

    response = await call_next(request)
    if new_csrf_cookie:
        set_csrf_cookie(response, new_csrf_cookie)
    return response
