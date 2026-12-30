"""The colour theme: dark, light, or whatever the operating system says
(`system`, through `prefers-color-scheme`). Kept in the `theme` cookie, so
the pages shown before sign-in follow it too; dark is the default."""

from __future__ import annotations

DARK = "dark"
LIGHT = "light"
SYSTEM = "system"
DEFAULT = DARK
# What the button in the top bar switches to next.
NEXT = {DARK: LIGHT, LIGHT: SYSTEM, SYSTEM: DARK}


def normalize(value: str | None) -> str:
    """One of our own constants (looked up, never echoed), else the default."""
    return {choice: choice for choice in NEXT}.get(value or "", DEFAULT)
