"""Tests for Notifications: rules, role-based targeting, templates, and
the dispatch/send logic in `app.services.notifications`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import encrypt_secret
from app.db.models.app_settings import AppSettings, SmtpEncryption
from app.db.models.fabric import Fabric
from app.db.models.notification_log import NotificationLog
from app.db.models.notification_rule import (
    NotificationCustomTemplate,
    NotificationEventType,
    NotificationRule,
    NotificationTemplate,
)
from app.db.models.role import Role
from app.db.models.user import User
from app.services.notifications import (
    default_template,
    notify,
    render_template,
    send_test_notification,
)


async def _make_role(db: AsyncSession, name: str) -> Role:
    role = Role(name=name)
    db.add(role)
    await db.flush()
    return role


def _smtp_ready_settings() -> AppSettings:
    return AppSettings(
        id=1,
        smtp_enabled=True,
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_encryption=SmtpEncryption.STARTTLS,
        smtp_username="relay@example.com",
        smtp_password_encrypted=encrypt_secret("s3cret"),
        smtp_from_address="ucc@example.com",
        smtp_from_name="ucc",
    )


async def test_list_notifications_renders(client):
    response = await client.get("/notifications")
    assert response.status_code == 200
    assert "Notifications" in response.text


async def test_new_rule_form_lists_custom_templates(client, db_session_factory):
    async with db_session_factory() as db:
        db.add(NotificationCustomTemplate(name="Weekend on-call", subject="s", body="b"))
        await db.commit()

    response = await client.get("/notifications/rules/new")
    assert response.status_code == 200
    assert "Weekend on-call" in response.text


async def test_create_rule_persists_recipients_and_scope(client, db_session_factory):
    async with db_session_factory() as db:
        role = await _make_role(db, "role-alice")
        user = User(username="alice", auth_provider="local", email="alice@example.com", role=role)
        db.add(user)
        fabric = Fabric(name="db1", api_key_encrypted=b"k")
        db.add(fabric)
        await db.commit()
        await db.refresh(user)
        await db.refresh(fabric)
        user_id, fabric_id = user.id, fabric.id

    await client.get("/notifications/rules/new")
    csrf_token = client.cookies.get("csrftoken")

    missing_events = await client.post(
        "/notifications/rules",
        data={
            "name": "db1 down",
            "csrf_token": csrf_token,
        },
    )
    assert "Choose at least one event" in missing_events.text

    response = await client.post(
        "/notifications/rules",
        data={
            "name": "db1 down",
            "description": "Alert on db1 going unreachable",
            "enabled": "1",
            "event_types": [NotificationEventType.FABRIC_SYNC_FAILED.value],
            "user_ids": [str(user_id)],
            "fabric_ids": [str(fabric_id)],
            "csrf_token": csrf_token,
        },
    )
    assert response.status_code == 303

    async with db_session_factory() as db:
        rule = (await db.execute(select(NotificationRule))).scalar_one()
        assert rule.name == "db1 down"
        assert rule.event_types == [NotificationEventType.FABRIC_SYNC_FAILED.value]
        assert [u.id for u in rule.users] == [user_id]
        assert [m.id for m in rule.fabrics] == [fabric_id]

    log = await client.get("/audit")
    assert "notification_rule.create" in log.text


async def test_create_rule_targeting_a_role(client, db_session_factory):
    async with db_session_factory() as db:
        role = await _make_role(db, "role-oncall-team")
        db.add(role)
        await db.commit()
        await db.refresh(role)
        role_id = role.id

    await client.get("/notifications/rules/new")
    csrf_token = client.cookies.get("csrftoken")

    response = await client.post(
        "/notifications/rules",
        data={
            "name": "role-targeted rule",
            "event_types": [NotificationEventType.FABRIC_SYNC_FAILED.value],
            "role_ids": [str(role_id)],
            "csrf_token": csrf_token,
        },
    )
    assert response.status_code == 303

    async with db_session_factory() as db:
        rule = (await db.execute(select(NotificationRule))).scalar_one()
        assert [r.id for r in rule.roles] == [role_id]


async def test_create_and_select_custom_template(client, db_session_factory):
    csrf_token = client.cookies.get("csrftoken")
    if csrf_token is None:
        await client.get("/notifications")
        csrf_token = client.cookies.get("csrftoken")

    create = await client.post(
        "/notifications/templates/custom",
        data={
            "name": "Urgent CPU alert",
            "subject": "URGENT: {fabric_name} is on fire",
            "body": "{fabric_name} tripped a condition: {details}",
            "csrf_token": csrf_token,
        },
    )
    assert create.status_code == 303

    async with db_session_factory() as db:
        template = (await db.execute(select(NotificationCustomTemplate))).scalar_one()
        assert template.name == "Urgent CPU alert"
        template_id = template.id

    # Duplicate name is rejected, not silently overwritten.
    dupe = await client.post(
        "/notifications/templates/custom",
        data={
            "name": "Urgent CPU alert",
            "subject": "x",
            "body": "y",
            "csrf_token": csrf_token,
        },
    )
    assert dupe.status_code == 409

    templates_page = await client.get("/notifications/templates")
    assert "Urgent CPU alert" in templates_page.text

    rule_response = await client.post(
        "/notifications/rules",
        data={
            "name": "cpu rule",
            "event_types": [NotificationEventType.FABRIC_SYNC_FAILED.value],
            "custom_template_id": str(template_id),
            "csrf_token": csrf_token,
        },
    )
    assert rule_response.status_code == 303

    async with db_session_factory() as db:
        rule = (await db.execute(select(NotificationRule))).scalar_one()
        assert rule.custom_template_id == template_id

    edit_page = await client.get(f"/notifications/rules/{rule.id}/edit")
    assert f'value="{template_id}" selected' in edit_page.text


async def test_deleting_custom_template_clears_rule_reference(client, db_session_factory):
    async with db_session_factory() as db:
        template = NotificationCustomTemplate(name="Temp", subject="s", body="b")
        db.add(template)
        await db.flush()
        rule = NotificationRule(
            name="uses temp template",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
            custom_template_id=template.id,
        )
        db.add(rule)
        await db.commit()
        rule_id, template_id = rule.id, template.id

    csrf_token = client.cookies.get("csrftoken")
    if csrf_token is None:
        await client.get("/notifications")
        csrf_token = client.cookies.get("csrftoken")

    response = await client.post(
        f"/notifications/templates/custom/{template_id}/delete",
        data={"csrf_token": csrf_token},
    )
    assert response.status_code == 303

    async with db_session_factory() as db:
        refreshed = await db.get(NotificationRule, rule_id)
        assert refreshed is not None
        assert refreshed.custom_template_id is None


async def test_notify_uses_rules_own_custom_template(db_session_factory, monkeypatch):
    sent: list[tuple[str, str]] = []

    def _fake_send(app_settings, to_address, subject, body):  # noqa: ANN001 - test double
        sent.append((subject, body))

    monkeypatch.setattr("app.services.notifications._send_smtp_message", _fake_send)

    async with db_session_factory() as db:
        db.add(_smtp_ready_settings())
        role = await _make_role(db, "role-custom-template")
        recipient = User(
            username="templated", auth_provider="local", email="templated@example.com", role=role
        )
        fabric = Fabric(name="web9", api_key_encrypted=b"k")
        db.add_all([recipient, fabric])
        await db.flush()

        custom = NotificationCustomTemplate(
            name="Custom unreachable",
            subject="Custom subject for {fabric_name}",
            body="Custom body",
        )
        db.add(custom)
        await db.flush()

        rule = NotificationRule(
            name="uses custom template",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
            custom_template_id=custom.id,
        )
        rule.roles = [role]
        db.add(rule)
        await db.commit()

        await notify(db, NotificationEventType.FABRIC_SYNC_FAILED, fabric=fabric)

    assert len(sent) == 1
    subject, body = sent[0]
    assert subject == "Custom subject for web9"
    assert body == "Custom body"


async def test_notify_webhook_channel_posts_and_logs(db_session_factory, monkeypatch):
    posted: list[tuple[str, dict[str, str]]] = []
    from app.db.models.notification_log import NotificationDeliveryStatus

    async def _fake_post(url, event_type, rule_name, subject, body, context):  # noqa: ANN001
        posted.append((url, {"event": event_type, "rule_name": rule_name}))
        return NotificationDeliveryStatus.SENT, None

    monkeypatch.setattr("app.services.notifications._send_webhook", _fake_post)

    async with db_session_factory() as db:
        # A webhook rule fires regardless of SMTP — no _smtp_ready_settings() here.
        fabric = Fabric(name="web10", api_key_encrypted=b"k")
        db.add(fabric)
        await db.flush()

        rule = NotificationRule(
            name="webhook rule",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
            delivery_channel="webhook",
            webhook_url="https://hooks.example.com/abc",
        )
        db.add(rule)
        await db.commit()

        await notify(db, NotificationEventType.FABRIC_SYNC_FAILED, fabric=fabric)

    assert len(posted) == 1
    assert posted[0][0] == "https://hooks.example.com/abc"
    assert posted[0][1]["rule_name"] == "webhook rule"

    async with db_session_factory() as db:
        log = (await db.execute(select(NotificationLog))).scalar_one()
        assert log.channel == "webhook"
        assert log.target == "https://hooks.example.com/abc"
        assert log.status == "sent"
        assert log.is_test is False


async def test_send_test_notification_email_logs_and_targets_caller_only(
    db_session_factory, monkeypatch
):
    sent: list[str] = []

    def _fake_send(app_settings, to_address, subject, body):  # noqa: ANN001
        sent.append(to_address)

    monkeypatch.setattr("app.services.notifications._send_smtp_message", _fake_send)

    async with db_session_factory() as db:
        db.add(_smtp_ready_settings())
        role = await _make_role(db, "role-real-recipient")
        real_recipient = User(
            username="real", auth_provider="local", email="real@example.com", role=role
        )
        rule = NotificationRule(
            name="tested rule",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
        )
        rule.roles = [role]
        db.add_all([real_recipient, rule])
        await db.commit()
        await db.refresh(rule)

        ok, error = await send_test_notification(db, rule, to_email="admin@example.com")

    assert ok is True
    assert error is None
    # Only the admin clicking the button gets the test, never the rule's
    # real recipients.
    assert sent == ["admin@example.com"]

    async with db_session_factory() as db:
        log = (await db.execute(select(NotificationLog))).scalar_one()
        assert log.is_test is True
        assert log.target == "admin@example.com"
        assert log.status == "sent"


async def test_create_webhook_rule_requires_url(client):
    await client.get("/notifications/rules/new")
    csrf_token = client.cookies.get("csrftoken")

    response = await client.post(
        "/notifications/rules",
        data={
            "name": "bad webhook rule",
            "event_types": [NotificationEventType.FABRIC_SYNC_FAILED.value],
            "delivery_channel": "webhook",
            "csrf_token": csrf_token,
        },
    )
    assert "webhook URL is required" in response.text


async def test_notification_history_page_lists_entries(client, db_session_factory):
    async with db_session_factory() as db:
        db.add(
            NotificationLog(
                rule_name="history rule",
                event_type="fabric.sync_failed",
                channel="email",
                target="someone@example.com",
                status="sent",
            )
        )
        await db.commit()

    response = await client.get("/notifications/history")
    assert response.status_code == 200
    assert "history rule" in response.text
    assert "someone@example.com" in response.text


async def test_notification_history_can_be_filtered_to_one_rule(client, db_session_factory):
    async with db_session_factory() as db:
        rule = NotificationRule(
            name="rule A",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
        )
        db.add(rule)
        await db.flush()
        db.add(
            NotificationLog(
                rule_id=rule.id,
                rule_name="rule A",
                event_type="fabric.sync_failed",
                channel="email",
                target="a@example.com",
                status="sent",
            )
        )
        db.add(
            NotificationLog(
                rule_name="rule B",
                event_type="fabric.sync_failed",
                channel="email",
                target="b@example.com",
                status="sent",
            )
        )
        await db.commit()
        rule_id = rule.id

    unfiltered = await client.get("/notifications/history")
    assert "rule A" in unfiltered.text
    assert "rule B" in unfiltered.text

    filtered = await client.get(f"/notifications/history?rule_id={rule_id}")
    assert filtered.status_code == 200
    assert "rule A" in filtered.text
    assert "rule B" not in filtered.text


async def test_template_default_then_override_then_reset(client, db_session_factory):
    response = await client.get("/notifications/templates")
    assert response.status_code == 200
    assert "default" in response.text

    edit_page = await client.get(
        f"/notifications/templates/{NotificationEventType.FABRIC_SYNC_FAILED.value}/edit"
    )
    assert edit_page.status_code == 200
    csrf_token = client.cookies.get("csrftoken")

    update = await client.post(
        f"/notifications/templates/{NotificationEventType.FABRIC_SYNC_FAILED.value}/edit",
        data={
            "subject": "Custom subject {fabric_name}",
            "body": "Custom body",
            "csrf_token": csrf_token,
        },
    )
    assert update.status_code == 303

    async with db_session_factory() as db:
        template = (await db.execute(select(NotificationTemplate))).scalar_one()
        assert template.subject == "Custom subject {fabric_name}"

    reset = await client.post(
        f"/notifications/templates/{NotificationEventType.FABRIC_SYNC_FAILED.value}/reset",
        data={"csrf_token": csrf_token},
    )
    assert reset.status_code == 303

    async with db_session_factory() as db:
        remaining = (await db.execute(select(NotificationTemplate))).scalars().all()
        assert remaining == []


def test_default_template_is_localized():
    en_subject, _ = default_template(NotificationEventType.FABRIC_SYNC_FAILED, "en")
    cs_subject, _ = default_template(NotificationEventType.FABRIC_SYNC_FAILED, "cs")
    assert "sync" in en_subject
    assert "synchronizace" in cs_subject
    # Unknown locale falls back to English rather than raising.
    assert default_template(NotificationEventType.FABRIC_SYNC_FAILED, "xx") == (
        en_subject,
        default_template(NotificationEventType.FABRIC_SYNC_FAILED, "en")[1],
    )


def test_render_template_leaves_unknown_placeholder_literal():
    template = SimpleNamespace(subject="{fabric_name} {no_such_placeholder}", body="{details}")
    subject, body = render_template(
        NotificationEventType.FABRIC_SYNC_FAILED,
        template,
        {"fabric_name": "db1", "timestamp": "now", "details": "x"},
    )
    assert subject == "db1 {no_such_placeholder}"
    assert body == "x"


async def test_notify_sends_to_matching_recipients_only(db_session_factory, monkeypatch):
    sent: list[tuple[str, str, str]] = []

    def _fake_send(app_settings, to_address, subject, body):  # noqa: ANN001 - test double
        sent.append((to_address, subject, body))

    monkeypatch.setattr("app.services.notifications._send_smtp_message", _fake_send)

    async with db_session_factory() as db:
        db.add(_smtp_ready_settings())

        in_scope = Fabric(name="web1", api_key_encrypted=b"k")
        out_of_scope = Fabric(name="web2", api_key_encrypted=b"k")
        role1 = await _make_role(db, "role-oncall")
        role2 = await _make_role(db, "role-noemail")
        recipient = User(
            username="oncall", auth_provider="local", email="oncall@example.com", role=role1
        )
        no_email_user = User(username="noemail", auth_provider="local", role=role2)
        db.add_all([in_scope, out_of_scope, recipient, no_email_user])
        await db.flush()

        rule = NotificationRule(
            name="web1 unreachable",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
        )
        rule.users = [recipient]
        # role2's only member has no usable email — deliberately dropped.
        rule.roles = [role2]
        rule.fabrics = [in_scope]
        db.add(rule)
        await db.commit()

        # Matches: event + in-scope fabric.
        await notify(db, NotificationEventType.FABRIC_SYNC_FAILED, fabric=in_scope)
        # Doesn't match: right event, wrong fabric (out of this rule's scope).
        await notify(db, NotificationEventType.FABRIC_SYNC_FAILED, fabric=out_of_scope)
        # Doesn't match: right fabric, wrong event.
        await notify(db, NotificationEventType.UPDATE_RUN_FAILED, fabric=in_scope)

    assert len(sent) == 1
    to_address, subject, body = sent[0]
    assert to_address == "oncall@example.com"
    assert "web1" in subject


async def test_notify_is_noop_when_smtp_disabled(db_session_factory, monkeypatch):
    sent: list[object] = []

    monkeypatch.setattr(
        "app.services.notifications._send_smtp_message", lambda *a, **k: sent.append(1)
    )

    async with db_session_factory() as db:
        # No AppSettings row at all — get_or_create_app_settings makes one
        # with smtp_enabled defaulting to False.
        fabric = Fabric(name="db2", api_key_encrypted=b"k")
        role = await _make_role(db, "role-carol")
        recipient = User(
            username="carol", auth_provider="local", email="carol@example.com", role=role
        )
        db.add_all([fabric, recipient])
        await db.flush()
        rule = NotificationRule(
            name="db2 unreachable",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
        )
        rule.users = [recipient]
        db.add(rule)
        await db.commit()

        await notify(db, NotificationEventType.FABRIC_SYNC_FAILED, fabric=fabric)

    assert sent == []


# --- Webhook URL secrecy (app.core.url_redaction) ---------------------------

_SECRET_HOOK = "https://hooks.example.com/services/T000/B000/s3cr3t-token"


async def _make_webhook_rule(db_session_factory: Any) -> NotificationRule:
    async with db_session_factory() as db:
        rule = NotificationRule(
            name="secret hook rule",
            enabled=True,
            event_types=[NotificationEventType.FABRIC_SYNC_FAILED.value],
            delivery_channel="webhook",
            webhook_url=_SECRET_HOOK,
        )
        db.add(rule)
        db.add(
            NotificationLog(
                rule_name="secret hook rule",
                event_type="fabric.sync_failed",
                channel="webhook",
                target=_SECRET_HOOK,
                status="failed",
                error=f"Client error for url {_SECRET_HOOK}",
            )
        )
        await db.commit()
        await db.refresh(rule)
        return rule


def test_redact_url_keeps_only_scheme_and_host():
    from app.core.url_redaction import redact_url

    assert redact_url(_SECRET_HOOK) == "https://hooks.example.com/…"
    assert redact_url("http://user:pw@10.0.0.5:8443/x?token=1") == "http://10.0.0.5:8443/…"
    assert redact_url("http://[::1]:9000/hook") == "http://[::1]:9000/…"
    assert redact_url("not a url") == "…"
    assert redact_url(None) == ""


async def test_history_never_shows_full_webhook_url(client, db_session_factory):
    await _make_webhook_rule(db_session_factory)
    response = await client.get("/notifications/history")
    assert response.status_code == 200
    assert "s3cr3t-token" not in response.text
    assert "https://hooks.example.com/…" in response.text


async def test_view_only_account_sees_redacted_webhook_url(
    client, login_as, db_session_factory
):
    from app.db.models.role import Permission

    rule = await _make_webhook_rule(db_session_factory)
    await login_as(client, permissions={Permission.NOTIFICATION_VIEW}, username="viewer")

    for path in (
        f"/notifications/rules/{rule.id}/edit",
        f"/notifications/rules/{rule.id}/export",
        "/notifications/rules/export",
    ):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert "s3cr3t-token" not in response.text, path
        assert "https://hooks.example.com/…" in response.text, path


async def test_manager_still_sees_full_webhook_url(client, db_session_factory):
    rule = await _make_webhook_rule(db_session_factory)
    assert _SECRET_HOOK in (await client.get(f"/notifications/rules/{rule.id}/edit")).text
    assert _SECRET_HOOK in (await client.get(f"/notifications/rules/{rule.id}/export")).text


async def test_importing_a_redacted_webhook_url_is_rejected(client):
    await client.get("/notifications/rules/import")
    csrf_token = client.cookies.get("csrftoken")
    yaml_text = (
        "name: redacted import\n"
        "event_types: [fabric.sync_failed]\n"
        "delivery_channel: webhook\n"
        "webhook_url: https://hooks.example.com/…\n"
    )
    response = await client.post(
        "/notifications/rules/import", data={"yaml_text": yaml_text, "csrf_token": csrf_token}
    )
    assert response.status_code == 422
    assert "shortened" in response.text
