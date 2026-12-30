"""Shared Jinja2 templates instance (kept separate from `app.main` so it can be
imported from routers without a circular dependency)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import mistune
from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app.core.config import get_settings
from app.core.url_redaction import redact_url, redact_url_in_text
from app.core.version import APP_VERSION, get_git_commit
from app.i18n import get_locale, translate_message
from app.i18n import translate as _translate
from app.releases.versions import normalize_version
from app.services import ui_theme
from app.web.branding import favicon_href, logo_src

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# The lines that only hold `{% if %}`, `{% for %}` and the like leave nothing
# behind in the page. Every row of a long table repeats them.
templates.env.trim_blocks = True
templates.env.lstrip_blocks = True
templates.env.autoescape = True


@lru_cache
def _display_zone(tz_name: str) -> ZoneInfo:
    """`lru_cache`d per zone name so a template rendering many timestamps
    in a loop doesn't re-resolve the zone database on every one. Falls
    back to UTC for an unset or unrecognized `TZ` — see `Settings.tz`."""
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def local_time(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Render a stored datetime in the configured `TZ` (default UTC).

    Every datetime this app writes to the DB is UTC, naive or not — a naive
    one is treated as UTC rather than local time. Include `%Z` in `fmt` to
    print the zone's abbreviation instead of hardcoding "UTC" in the
    template. Returns "—" for `None` so callers don't need their own
    `if value else "—"` ternary.
    """
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(_display_zone(get_settings().tz)).strftime(fmt)


templates.env.filters["local_time"] = local_time
# Webhook URLs carry their own secret — see app.core.url_redaction.
templates.env.filters["redact_url"] = redact_url
templates.env.filters["redact_url_in_text"] = redact_url_in_text
# `UVC.SAV539g.v5.5.45.67.0dda191...` → `5.5.45` (app.releases.versions).
templates.env.filters["normalize_version"] = normalize_version


def tojson_filter(value: object) -> Markup:
    """A minimal `tojson`, since plain `jinja2.Environment` (unlike Flask's)
    doesn't ship one. Escapes the characters that would otherwise break out
    of an HTML attribute or a `<script>` block — same character set Flask's
    own `tojson` escapes — so the result is safe to drop straight into a
    single- or double-quoted attribute, e.g. `data-series='{{ x | tojson }}'`.
    """
    raw = json.dumps(value, default=str)
    escaped = (
        raw.replace("&", "\\u0026")
        .replace("'", "\\u0027")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    return Markup(escaped)  # noqa: S704 - hand-escaped above, not raw interpolation


templates.env.filters["tojson"] = tojson_filter


# Deliberately NOT the `mistune.html` module-level convenience callable —
# that preset has `escape=False` (raw HTML in the source passes straight
# through unescaped), the opposite of what a stored-content renderer
# needs. `escape=True` here is what actually escapes a `<script>` in the
# source to inert text rather than executing it.
_markdown = mistune.create_markdown(escape=True)


def markdown_filter(text: str | None) -> Markup:
    """Renders `text` as Markdown to HTML — for AI-written text (e.g. a
    release assessment's reasoning). Raw HTML in the source is escaped to
    plain text, not passed through — model output is untrusted; `javascript:`-scheme
    links are likewise stripped by mistune's own default link-safety
    check. `None`/empty renders as an empty string rather than an error,
    so a template can call this unconditionally."""
    if not text:
        return Markup("")
    html = _markdown(text)
    assert isinstance(html, str)
    return Markup(html)  # noqa: S704 - escape=True above, not raw interpolation


templates.env.filters["markdown"] = markdown_filter


def t(request: Request, key: str, **kwargs: object) -> str:
    """`{{ t(request, "nav.dashboard") }}` — the current request's language
    (`request.state.locale`, set by `app.auth.middleware` on every request,
    public or not) applied to `key`. See `app.i18n`'s module docstring for
    the lookup/fallback rules and the file format a new language file
    needs. `getattr(..., None)` rather than a direct attribute read: a
    handful of error-page renders (e.g. a raised `HTTPException` before the
    middleware runs, or a test hitting a route through a bare ASGI call)
    have no `request.state.locale` at all, and this should degrade to
    English then, not throw."""
    locale = getattr(request.state, "locale", None) or get_locale(None)
    return _translate(locale, key, **kwargs)


@lru_cache
def static_url(path: str) -> str:
    """`{{ static_url("css/style.css") }}` — the file's URL with a hash of
    its content, so the browser can keep it forever (`app.main` marks a
    `?v=` request immutable) and still fetches it anew after an upgrade.
    The files are part of the image, so one hash per process is enough."""
    digest = hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:12]
    return f"/static/{path}?v={digest}"


def message_text(request: Request, message: object) -> str:
    """An error made in English somewhere without a request at hand (form
    validation, a background job), in the reader's language: see
    `app.i18n.translate_message`."""
    locale = getattr(request.state, "locale", None) or get_locale(None)
    return translate_message(locale, str(message))


templates.env.globals["message_text"] = message_text


def _ui_theme(request: Request) -> str:
    """`dark`, `light` or `system` for this browser (`app.services.ui_theme`)."""
    return ui_theme.normalize(request.cookies.get("theme"))


templates.env.globals["ui_theme"] = _ui_theme
templates.env.globals["ui_theme_next"] = ui_theme.NEXT
templates.env.globals["static_url"] = static_url
templates.env.globals["t"] = t
templates.env.globals["logo_src"] = logo_src
templates.env.globals["favicon_href"] = favicon_href

# Footer (base.html) — same values settings/_general.html's "Version" panel
# used to show before that panel was removed in favor of the footer.
templates.env.globals["app_version"] = APP_VERSION
templates.env.globals["git_commit"] = get_git_commit
