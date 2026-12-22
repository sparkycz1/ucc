"""Runtime, user-editable application settings — as opposed to
`app.core.config.Settings`, which comes from the environment and needs a
restart to change. This is a singleton table (one row, fixed id), edited
from the **Settings** page.

Deliberately a separate table/mechanism from `app.core.config.Settings`
rather than, say, letting the Settings page rewrite `.env`: the two have
different lifecycles (env config is infrastructure, decided at deploy
time; this is app behavior, decided by whoever's operating it day to day)
and different trust models — this was the first *value* editable through
the UI, not just secrets provisioned outside it.

Also holds the LDAP and OIDC configuration used for user login (see
`app.auth.ldap` / `app.auth.oidc`) and the syslog forwarding configuration
(see `app.audit_syslog`) — deliberately settings-page config, not
environment variables, same reasoning as retention: these are things
whoever's operating the app day to day turns on/off and tunes, not
deploy-time infrastructure. Secrets in here (`ldap_bind_password_encrypted`,
`oidc_client_secret_encrypted`) are encrypted at rest with
`app.core.security`, exactly like `Fabric.api_key_encrypted`.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, LargeBinary, String, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.pg_enum import pg_enum

SINGLETON_ID = 1

# Sensible default for a typical OpenLDAP directory — Active Directory
# deployments commonly need "(sAMAccountName={username})" instead. `{username}`
# is filter-escaped before substitution (see app.auth.ldap).
DEFAULT_LDAP_USER_SEARCH_FILTER = "(uid={username})"
DEFAULT_OIDC_USERNAME_CLAIM = "email"
DEFAULT_OIDC_SCOPES = "openid email profile"


class SyslogProtocol(enum.StrEnum):
    """Transport for `app.audit_syslog` — UDP and TCP are plaintext (RFC 6587
    octet-counting framing for TCP; UDP needs none, one datagram per
    message); TLS wraps the same TCP framing in a TLS session, for sending
    to a SIEM over an untrusted network."""

    UDP = "udp"
    TCP = "tcp"
    TLS = "tls"


DEFAULT_SYSLOG_PORT = 514


class SmtpEncryption(enum.StrEnum):
    """Transport security for the SMTP relay (config only, for now — see
    `AppSettings.smtp_*`'s own comment for what's built and what's a
    deliberate follow-up). `NONE` is plaintext, for an internal/trusted
    relay only; `STARTTLS` upgrades a plain connection (the common case,
    port 587); `SSL_TLS` connects already-encrypted from the start (the
    older convention, typically port 465)."""

    NONE = "none"
    STARTTLS = "starttls"
    SSL_TLS = "ssl_tls"


DEFAULT_SMTP_PORT = 587

# Risk levels 1 (stable) .. 5 (broken); see `app.db.models.release`. 2 =
# "minor, isolated reports only" is acceptable out of the box.
DEFAULT_MAX_ACCEPTABLE_RISK_LEVEL = 2


class WebSearchKind(enum.StrEnum):
    """The general web search used next to community.ui.com and Reddit when
    assessing a release (`app.releases.sources.web`). Stored as a plain
    string; `NONE` turns that source off."""

    NONE = "none"
    SEARXNG = "searxng"
    BRAVE = "brave"


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True)

    # How many days of audit_log_entries to keep before the daily purge job
    # (app.tasks.jobs.purge_old_audit_log_entries) deletes them. NULL still
    # means "keep forever" if an operator wants that — but the default is a
    # bounded 90 days, same as the operational-data retention settings below,
    # rather than unbounded: a real fleet's audit trail otherwise grows
    # forever with nothing here to bound it, and 90 days is long enough to
    # cover almost any investigation window while still being an explicit,
    # visible choice on the Settings page (not a silent app-side default
    # someone has to go looking for).
    audit_log_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=90)

    # Same idea again, for `NotificationLog` rows (app.tasks.jobs.
    # purge_old_notification_logs) — one row per actual send attempt (per
    # recipient for email, per rule for webhook), which can accumulate
    # quickly. This is
    # delivery history for troubleshooting ("did that alert actually go
    # out"), not the audit-worthy fact itself (that already has its own
    # `notification_rule.*` audit entries with their own retention), so it
    # defaults to a bounded window (90 days). NULL still means "keep forever."
    notification_log_retention_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=90
    )

    # --- Background checks ---
    # How often (seconds) Beat syncs every enabled Fabric's inventory from
    # Site Manager (app.tasks.jobs.sync_all_fabrics). Read once at Beat's
    # process start (app.tasks.celery_app) — restart Beat to apply a change.
    inventory_sync_interval_seconds: Mapped[int] = mapped_column(
        Integer, default=900, nullable=False
    )
    # How often (hours) Beat refreshes the Releases catalogue from
    # community.ui.com (app.tasks.release_jobs.refresh_release_catalog).
    # Same "read at Beat start" contract; Beat also refreshes once right
    # after it starts, and the Releases page has a button for it.
    release_catalog_interval_hours: Mapped[int] = mapped_column(
        Integer, default=24, server_default="24", nullable=False
    )

    # --- AI assistant token limits (app.ai.usage) ---
    #
    # Global (deployment-wide, not per-user) ceilings on total tokens — input +
    # output, summed across every provider and model — spent by the AI
    # assistant in a rolling window. Same shape and spirit as the two
    # retention settings above: NULL means "no limit", which is the default.
    #
    # "Day"/"week"/"month" here are rolling windows (the last 24 hours, 7
    # days, 30 days), NOT calendar-aligned buckets — see
    # `app.ai.usage.check_within_limits` and the wiki page for why that's the
    # deliberate choice.
    ai_daily_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_weekly_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_monthly_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # --- LDAP login (app.auth.ldap) ---
    ldap_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ldap_server_uri: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ldap_use_starttls: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Service/bind account used to search for the user's DN — the user's own
    # credentials are only ever used for the final bind-as-them check (see
    # app.auth.ldap.authenticate).
    ldap_bind_dn: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ldap_bind_password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    ldap_user_search_base: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ldap_user_search_filter: Mapped[str] = mapped_column(
        String(255), default=DEFAULT_LDAP_USER_SEARCH_FILTER, nullable=False
    )
    ldap_connect_timeout_seconds: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    # Verify the directory's TLS certificate against the system CA bundle
    # for `ldaps://`/STARTTLS — on by default. Turning it off accepts any
    # certificate (self-signed, expired, wrong hostname) with no chain-of-
    # trust check at all, an explicit opt-out for a directory whose
    # certificate an admin already knows isn't (or can't easily be made)
    # verifiable, not a default anyone should want. See app.auth.ldap.
    ldap_tls_verify: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # --- OIDC login (app.auth.oidc) ---
    oidc_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    oidc_issuer_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oidc_client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    oidc_client_secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Which ID-token claim is compared against a user's `username` to decide
    # which ucc account just logged in — see the module docstring and
    # User.username. Configurable since it varies by provider.
    oidc_username_claim: Mapped[str] = mapped_column(
        String(100), default=DEFAULT_OIDC_USERNAME_CLAIM, nullable=False
    )
    oidc_scopes: Mapped[str] = mapped_column(
        String(255), default=DEFAULT_OIDC_SCOPES, nullable=False
    )
    # Shown on the login button ("Log in with {name}") instead of the
    # generic "OIDC" — purely cosmetic, e.g. "Entra ID"/"Authentik"/"Google
    # Workspace". Blank (the default) falls back to the generic label; see
    # login.html.
    oidc_provider_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # --- Syslog forwarding of audit log entries (app.audit_syslog), e.g. to
    # a SIEM. Best-effort/fire-and-forget: the DB row is always the source
    # of truth, this is only ever a live mirror of it. ---
    syslog_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    syslog_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    syslog_port: Mapped[int] = mapped_column(Integer, default=DEFAULT_SYSLOG_PORT, nullable=False)
    syslog_protocol: Mapped[SyslogProtocol] = mapped_column(
        pg_enum(SyslogProtocol, name="syslog_protocol"),
        default=SyslogProtocol.UDP,
        nullable=False,
    )

    # --- SMTP relay for notification e-mails (app.services.notifications).
    # Same encrypted-secret convention as the LDAP/OIDC secrets above. ---
    smtp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    smtp_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_port: Mapped[int] = mapped_column(Integer, default=DEFAULT_SMTP_PORT, nullable=False)
    smtp_encryption: Mapped[SmtpEncryption] = mapped_column(
        pg_enum(SmtpEncryption, name="smtp_encryption"),
        default=SmtpEncryption.STARTTLS,
        nullable=False,
    )
    # Off accepts any certificate. Relays configured before this existed were
    # never checked and stay that way until an admin turns it on (migration
    # 0010), so an upgrade can't stop their e-mails.
    smtp_tls_verify: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    smtp_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Envelope/header From — most relays (and SPF/DKIM-checking recipients)
    # reject a send whose From doesn't match an address the relay account is
    # actually allowed to send as, so this is its own field rather than
    # reusing `smtp_username`.
    smtp_from_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_from_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # --- Release assessment (app.releases) ---
    # A pending update whose release's risk level is above this is STOP;
    # `Fabric.max_acceptable_risk_level` overrides it per Fabric.
    max_acceptable_risk_level: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_MAX_ACCEPTABLE_RISK_LEVEL,
        server_default=str(DEFAULT_MAX_ACCEPTABLE_RISK_LEVEL),
        nullable=False,
    )
    # The primary AI model (Settings → AI): rates releases and is the
    # assistant's default. NULL = assessment is off (releases are still
    # discovered and listed, just never rated). The column keeps its
    # pre-0.4.0 name so an upgrade keeps the model already chosen.
    release_assessment_model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    # Tried when the primary fails (provider error, timeout, an unusable
    # answer) — for assessments and the assistant alike (`app.ai.fallback`).
    ai_fallback_model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    # How many release assessments may call the AI at once, across every
    # worker (`app.ai.slots`) — a local model times out when "Assess all"
    # sends it dozens of requests together.
    ai_max_concurrent_assessments: Mapped[int] = mapped_column(
        Integer, default=2, server_default="2", nullable=False
    )
    # Release stages ("GA", "RC", "T", "U" — `app.releases.policy.STAGES`)
    # hidden everywhere unless a Fabric, console or device overrides it:
    # not listed, not offered as an update, not rated.
    hidden_release_stages: Mapped[list[str]] = mapped_column(
        JSON, default=list, server_default="[]", nullable=False
    )
    # Reddit only answers API calls with an app's OAuth credentials
    # ("script"/installed app at reddit.com/prefs/apps); both empty = Reddit
    # is skipped as a source.
    reddit_client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reddit_client_secret_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    web_search_kind: Mapped[str] = mapped_column(
        String(16), default=WebSearchKind.NONE.value, server_default="none", nullable=False
    )
    # SearXNG base URL (its JSON API must be enabled).
    web_search_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Brave Search API key.
    web_search_api_key_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )

    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid only
        return f"AppSettings(audit_log_retention_days={self.audit_log_retention_days!r})"
