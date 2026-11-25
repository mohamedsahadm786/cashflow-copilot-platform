"""The AR mailbox: email_messages, webhook_subscriptions, webhook_receipts (phase 3.1a).

`email_messages` holds one row per message fetched from a tenant's mailbox (the raw `.eml`
is in S3); `webhook_subscriptions` the provider's push subscription per mailbox (a Gmail
watch, renewed daily); `webhook_receipts` one row per push accepted, so a push delivered
twice is handled once. All three are tenant tables with forced RLS (0002).

A push arrives with no tenant: only the mailbox address (Gmail's `emailAddress`). The
SECURITY DEFINER function `mail_find_connection` (owned by `cashflow_lookup`, like 0003 and
0010) turns it into the tenant and the connection, and returns nothing else.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
TABLES = ("email_messages", "webhook_subscriptions", "webhook_receipts")
SHA256_HEX = "'^[0-9a-f]{64}$'"
# Column list (a constant), not a secret or user input. `config` holds non-secret settings.
CONNECTION_COLUMNS = "id, tenant_id, kind, status, config"

FUNCTIONS = {
    "mail_find_connection(text, text)": """
        CREATE FUNCTION mail_find_connection(p_provider text, p_mailbox text)
        RETURNS TABLE (tenant_id uuid, connection_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- Only an active mailbox connection of an active tenant. Two tenants claiming the
            -- same address return two rows, and the caller refuses both (no guessing).
            SELECT c.tenant_id, c.id
            FROM public.connections AS c
            JOIN public.tenants AS t ON t.id = c.tenant_id
            WHERE p_provider IN ('gmail', 'm365')
              AND c.kind = p_provider
              AND c.status = 'active'
              AND t.status = 'active'
              AND lower(c.config->>'mailbox') = lower(p_mailbox)
        $$
    """,
}


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True)


def _base_columns() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "email_messages",
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("provider_message_id", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("from_email", sa.Text(), nullable=True),
        sa.Column("subject", sa.Text(), server_default="", nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("language", _enum("email_language", "en", "ar", "mixed"), nullable=True),
        sa.Column(
            "classification",
            _enum(
                "email_classification",
                "dispute",
                "remittance",
                "promise_to_pay",
                "query",
                "other",
                "spam",
            ),
            nullable=True,
        ),
        sa.Column(
            "status",
            _enum("email_status", "fetched", "extracted", "needs_review", "processed"),
            server_default="fetched",
            nullable=False,
        ),
        *_base_columns(),
        sa.CheckConstraint(
            "length(provider_message_id) BETWEEN 1 AND 500",
            name=op.f("ck_email_messages_provider_message_id_length"),
        ),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_email_messages_size_not_negative")),
        sa.CheckConstraint(
            f"sha256 IS NULL OR sha256 ~ {SHA256_HEX}", name=op.f("ck_email_messages_sha256_format")
        ),
        sa.CheckConstraint(
            "(object_key IS NULL) = (sha256 IS NULL)",
            name=op.f("ck_email_messages_object_has_hash"),
        ),
        sa.CheckConstraint(
            "object_key IS NOT NULL OR status = 'needs_review'",
            name=op.f("ck_email_messages_no_object_needs_review"),
        ),
        sa.CheckConstraint(
            "body_text IS NULL OR octet_length(body_text) <= 102400",
            name=op.f("ck_email_messages_body_text_capped"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(attachments) = 'array'",
            name=op.f("ck_email_messages_attachments_is_a_list"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_email_messages_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            name=op.f("fk_email_messages_tenant_id_connection_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_messages")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_email_messages_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            "provider_message_id",
            name=op.f("uq_email_messages_tenant_id_connection_id_provider_message_id"),
        ),
    )
    op.create_index(
        op.f("ix_email_messages_tenant_id_status"), "email_messages", ["tenant_id", "status"]
    )
    op.create_table(
        "webhook_subscriptions",
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("provider", _enum("mail_provider", "gmail", "m365"), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("client_state_hash", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        *_base_columns(),
        sa.CheckConstraint(
            "length(external_id) BETWEEN 1 AND 500",
            name=op.f("ck_webhook_subscriptions_external_id_length"),
        ),
        sa.CheckConstraint(
            f"client_state_hash IS NULL OR client_state_hash ~ {SHA256_HEX}",
            name=op.f("ck_webhook_subscriptions_client_state_hash_format"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_webhook_subscriptions_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            name=op.f("fk_webhook_subscriptions_tenant_id_connection_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_subscriptions")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_webhook_subscriptions_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            name=op.f("uq_webhook_subscriptions_tenant_id_connection_id"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "provider",
            "external_id",
            name=op.f("uq_webhook_subscriptions_tenant_id_provider_external_id"),
        ),
    )
    op.create_table(
        "webhook_receipts",
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("provider", _enum("mail_provider", "gmail", "m365"), nullable=False),
        sa.Column("notification_id", sa.Text(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(notification_id) BETWEEN 1 AND 200",
            name=op.f("ck_webhook_receipts_notification_id_length"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_webhook_receipts_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "provider", "notification_id", name=op.f("pk_webhook_receipts")
        ),
    )
    for table in TABLES:  # same isolation as every tenant table (0002)
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table}"
            f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
        )
    # Column-level grant: the lookup role reads these columns of connections and nothing else.
    op.execute(f"GRANT SELECT ({CONNECTION_COLUMNS}) ON connections TO cashflow_lookup")
    for signature, sql in FUNCTIONS.items():
        op.execute(sql)
        op.execute(f"ALTER FUNCTION {signature} OWNER TO cashflow_lookup")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO cashflow_app")


def downgrade() -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # see 0002: only the owner can drop them
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")
    op.execute(f"REVOKE SELECT ({CONNECTION_COLUMNS}) ON connections FROM cashflow_lookup")
    for table in reversed(TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
    op.drop_table("webhook_receipts")
    op.drop_table("webhook_subscriptions")
    op.drop_index(op.f("ix_email_messages_tenant_id_status"), table_name="email_messages")
    op.drop_table("email_messages")
