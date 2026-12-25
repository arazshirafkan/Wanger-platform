"""config, alerts, second factor, mail blocks

Revision: 0002
Follows: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA config")
    op.execute("CREATE SCHEMA operations")
    op.create_table(
        "flags",
        sa.Column("product_slug", sa.String(length=40), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("percentage", sa.Integer(), nullable=False),
        sa.Column("public", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("percentage BETWEEN 0 AND 100", name=op.f("ck_flags_percentage")),
        sa.PrimaryKeyConstraint("product_slug", "key", name=op.f("pk_flags")),
        schema="config",
    )
    op.create_table(
        "settings",
        sa.Column("product_slug", sa.String(length=40), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("public", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("product_slug", "key", name=op.f("pk_settings")),
        schema="config",
    )
    op.create_table(
        "schema_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("oldest_compatible", sa.String(length=32), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_schema_state_one_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schema_state")),
        schema="core",
    )
    op.create_table(
        "mail_blocks",
        sa.Column("address_hash", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("reason IN ('bounced', 'complained')", name=op.f("ck_mail_blocks_reason")),
        sa.PrimaryKeyConstraint("address_hash", name=op.f("pk_mail_blocks")),
        schema="notifications",
    )
    op.create_table(
        "alerts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("product_slug", sa.String(length=40), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("count", sa.Integer(), server_default="1", nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("reached_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("severity IN ('info', 'warning', 'critical')", name=op.f("ck_alerts_severity")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts")),
        schema="operations",
    )
    op.create_index("ix_alerts_key", "alerts", ["key"], unique=False, schema="operations")
    op.create_index(
        "uq_alerts_open_key",
        "alerts",
        ["key"],
        unique=True,
        schema="operations",
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_table(
        "flag_users",
        sa.Column("product_slug", sa.String(length=40), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["product_slug", "key"],
            ["config.flags.product_slug", "config.flags.key"],
            name=op.f("fk_flag_users_product_slug"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("product_slug", "key", "user_id", name=op.f("pk_flag_users")),
        schema="config",
    )
    op.create_index("ix_flag_users_user_id", "flag_users", ["user_id"], unique=False, schema="config")
    op.create_table(
        "audit_notes",
        sa.Column("audit_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("text", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["audit_id"], ["core.audit_log.id"], name=op.f("fk_audit_notes_audit_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("audit_id", name=op.f("pk_audit_notes")),
        schema="core",
    )
    op.create_index("ix_audit_notes_user_id", "audit_notes", ["user_id"], unique=False, schema="core")
    op.create_table(
        "known_devices",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_known_devices_user_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "token_hash", name=op.f("pk_known_devices")),
        schema="identity",
    )
    op.create_table(
        "recovery_codes",
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_recovery_codes_user_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("code_hash", name=op.f("pk_recovery_codes")),
        schema="identity",
    )
    op.create_index(
        "ix_recovery_codes_user_id", "recovery_codes", ["user_id"], unique=False, schema="identity"
    )
    op.create_table(
        "second_factors",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("secret_encrypted", sa.String(length=300), nullable=False),
        sa.Column("last_step", sa.Integer(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_second_factors_user_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_second_factors")),
        schema="identity",
    )
    op.create_index("ix_webhook_deliveries_event_id", "webhook_deliveries", ["event_id"], schema="connect")
    # An older release does not know the second factor and would let people in without it.
    op.execute("INSERT INTO core.schema_state (id, oldest_compatible) VALUES (1, '0002')")


def downgrade() -> None:
    op.drop_index("ix_webhook_deliveries_event_id", table_name="webhook_deliveries", schema="connect")
    op.drop_table("second_factors", schema="identity")
    op.drop_index("ix_recovery_codes_user_id", table_name="recovery_codes", schema="identity")
    op.drop_table("recovery_codes", schema="identity")
    op.drop_table("known_devices", schema="identity")
    op.drop_index("ix_audit_notes_user_id", table_name="audit_notes", schema="core")
    op.drop_table("audit_notes", schema="core")
    op.drop_index("ix_flag_users_user_id", table_name="flag_users", schema="config")
    op.drop_table("flag_users", schema="config")
    op.drop_index(
        "uq_alerts_open_key",
        table_name="alerts",
        schema="operations",
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.drop_index("ix_alerts_key", table_name="alerts", schema="operations")
    op.drop_table("alerts", schema="operations")
    op.drop_table("mail_blocks", schema="notifications")
    op.drop_table("schema_state", schema="core")
    op.drop_table("settings", schema="config")
    op.drop_table("flags", schema="config")
    op.execute("DROP SCHEMA operations")
    op.execute("DROP SCHEMA config")
