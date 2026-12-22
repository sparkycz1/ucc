"""TOTP code reuse, SMTP certificate checks, audit purge anchor

- users.totp_last_timestep: the last accepted code's time step, so a code
  works only once.
- app_settings.smtp_tls_verify: on for new instances. A relay configured
  before this column existed was never checked; it stays that way (off, and
  shown as off in Settings) so an upgrade can't stop its e-mails.
- audit_chain_state.purged_*: where the retention policy cut the chain.
- an index on audit_log_entries.outcome, for the dashboard's count.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: Sequence[str] | str | None = None
depends_on: Sequence[str] | str | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_last_timestep", sa.Integer(), nullable=True))
    op.add_column(
        "app_settings",
        sa.Column("smtp_tls_verify", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.execute("UPDATE app_settings SET smtp_tls_verify = false WHERE smtp_host IS NOT NULL")
    op.add_column("audit_chain_state", sa.Column("purged_sequence", sa.Integer(), nullable=True))
    op.add_column("audit_chain_state", sa.Column("purged_hash", sa.String(64), nullable=True))
    op.create_index("ix_audit_log_entries_outcome", "audit_log_entries", ["outcome"])


def downgrade() -> None:
    op.drop_index("ix_audit_log_entries_outcome", table_name="audit_log_entries")
    op.drop_column("audit_chain_state", "purged_hash")
    op.drop_column("audit_chain_state", "purged_sequence")
    op.drop_column("app_settings", "smtp_tls_verify")
    op.drop_column("users", "totp_last_timestep")
