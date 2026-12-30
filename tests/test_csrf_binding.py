"""CSRF tokens are bound to the browser's session (`app.core.csrf`)."""

from __future__ import annotations

from httpx2 import AsyncClient

from app.auth.sessions import SESSION_COOKIE_NAME
from app.db.models.role import Permission


async def _token(client: AsyncClient) -> str:
    await client.get("/account")
    token = client.cookies.get("csrftoken")
    assert token is not None
    return str(token)


async def test_token_is_signed(client):
    token = await _token(client)
    nonce, _, signature = token.rpartition(".")
    assert nonce and len(signature) == 64


async def test_token_from_another_session_is_refused(client, login_as):
    """A matching cookie/form pair minted for one session (say, planted by an
    attacker who has their own) is useless once the browser's session differs."""
    planted = await _token(client)
    await login_as(client, permissions={Permission.FABRIC_VIEW}, username="victim")
    client.cookies.set("csrftoken", planted)
    response = await client.post("/theme", data={"csrf_token": planted, "theme": "dark"})
    assert response.status_code == 403


async def test_stale_token_is_replaced_on_next_page_load(client, login_as):
    old = await _token(client)
    await login_as(client, permissions={Permission.FABRIC_VIEW}, username="someone-else")
    new = await _token(client)
    assert new != old
    response = await client.post("/theme", data={"csrf_token": new, "theme": "dark"})
    assert response.status_code != 403


async def test_unsigned_legacy_token_is_refused_and_replaced(client):
    client.cookies.set("csrftoken", "legacy-random-token")
    response = await client.post("/theme", data={"csrf_token": "legacy-random-token"})
    assert response.status_code == 403
    # The refusal itself already carries a fresh, signed replacement.
    replacement = response.headers.get("set-cookie", "")
    assert replacement.startswith("csrftoken=")
    assert "legacy-random-token" not in replacement


async def test_anonymous_login_form_token_still_works(anonymous_client):
    await anonymous_client.get("/login")
    token = anonymous_client.cookies.get("csrftoken")
    response = await anonymous_client.post(
        "/login", data={"csrf_token": token, "username": "nobody", "next": "/"}
    )
    assert response.status_code != 403
    assert anonymous_client.cookies.get(SESSION_COOKIE_NAME) is None
