"""Hide the secret part of a webhook URL from anyone who only reads it.

A notification rule's `webhook_url` usually *is* its credential — Slack,
Discord, Teams and most private receivers authenticate by a token in the
path or query string (see `app.services.notifications._send_webhook`). So
the full URL is only ever shown to an account that can edit the rule
(`notification.manage`); everywhere else — the delivery history, a
view-only account's rule page and YAML export — it is cut down to scheme,
host and port, enough to tell which receiver a rule goes to.
"""

from __future__ import annotations

from urllib.parse import urlsplit

REDACTED_SUFFIX = "/…"


def redact_url(url: str | None) -> str:
    """`https://hooks.slack.com/services/T0/B0/secret` → `https://hooks.slack.com/…`.

    User info (`user:pass@`), path, query and fragment are dropped. Something
    that doesn't parse as an absolute http(s) URL comes back as `…` rather
    than verbatim, since it can't be told apart from a secret."""
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "…"
    if parts.scheme not in ("http", "https") or not host:
        return "…"
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return f"{parts.scheme}://{netloc}{REDACTED_SUFFIX}"


def redact_url_in_text(text: str | None, url: str | None) -> str:
    """`text` (an error message) with every occurrence of `url` redacted —
    an HTTP library's exception message can quote the request URL."""
    if not text:
        return ""
    if not url:
        return text
    return text.replace(url, redact_url(url))
