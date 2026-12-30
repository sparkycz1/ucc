"""The colour theme button in the top bar (`app.services.ui_theme`).

A display preference kept in a cookie: no DB row, nothing to migrate.
`base.html` puts it in `data-theme` on `<html>`, and `style.css` picks its
colours with `light-dark()` from the `color-scheme` each value sets.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form
from fastapi.responses import RedirectResponse

from app.core.config import get_settings
from app.core.csrf import verify_csrf
from app.services import ui_theme
from app.web.redirects import safe_local_path

router = APIRouter()

THEME_COOKIE_NAME = "theme"
_COOKIE_MAX_AGE_SECONDS = 60 * 60 * 24 * 365


def _safe_redirect_target(next_path: str) -> str:
    """Only ever redirect to a same-origin relative path — `next_path`
    comes from a form field an attacker could tamper with, so an absolute
    or protocol-relative ("//evil.example") value is rejected in favor of
    a safe default, the same way `app.auth.middleware`'s `next=` handling
    already treats it as untrusted input."""
    return safe_local_path(next_path, "/dashboard")


@router.post("/theme", dependencies=[Depends(verify_csrf)])
async def set_theme(theme: str = Form(...), next: str = Form("/dashboard")) -> RedirectResponse:
    chosen = ui_theme.normalize(theme)
    response = RedirectResponse(
        url=_safe_redirect_target(next), status_code=303
    )
    response.set_cookie(
        THEME_COOKIE_NAME,
        chosen,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_production,
    )
    return response
