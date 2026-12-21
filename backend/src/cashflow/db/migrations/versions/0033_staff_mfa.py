"""Staff MFA: TOTP secrets and recovery codes for platform staff (fix list P3-22a, ADR-045).

- **`platform_user_mfa`** (no tenant, one row per staff member who started enrolling): the
  TOTP secret envelope-encrypted with KMS under a platform context bound to that person
  (`secret_ciphertext`, `wrapped_data_key`, `kms_key_id`, as `platform_mailbox`),
  `enrolled_at` (NULL until a first code is confirmed), `last_step` (the replay guard),
  `failed_count` and `locked_until` (5 wrong codes -> 15 minutes).
- **`platform_mfa_recovery_codes`**: 10 single-use codes per person, Argon2id hashes only,
  `used_at` once used. Deleted with the MFA row (a platform admin's reset).

Like the other platform tables (0030, 0031): no tenant_id, no RLS, read and written only by
the platform service as `cashflow_app`.

Revision ID: 0033
Revises: 0032
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | Sequence[str] | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _now(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def upgrade() -> None:
    t = "platform_user_mfa"
    op.create_table(
        t,
        sa.Column("platform_user_id", sa.UUID(), nullable=False),
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("wrapped_data_key", sa.LargeBinary(), nullable=False),
        sa.Column("kms_key_id", sa.Text(), nullable=False),
        _now("enrolled_at", nullable=True),
        sa.Column("last_step", sa.BigInteger(), nullable=True),
        sa.Column("failed_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _now("locked_until", nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint("failed_count >= 0", name=op.f(f"ck_{t}_failed_count_not_negative")),
        sa.CheckConstraint(
            "last_step IS NULL OR last_step >= 0", name=op.f(f"ck_{t}_last_step_not_negative")
        ),
        sa.CheckConstraint(
            "enrolled_at IS NOT NULL OR last_step IS NULL", name=op.f(f"ck_{t}_step_after_enrol")
        ),
        sa.ForeignKeyConstraint(
            ["platform_user_id"],
            ["platform_users.id"],
            name=op.f(f"fk_{t}_platform_user_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("platform_user_id", name=op.f(f"pk_{t}")),
    )

    t = "platform_mfa_recovery_codes"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("platform_user_id", sa.UUID(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        _now("used_at", nullable=True),
        _now("created_at"),
        sa.CheckConstraint("code_hash LIKE '$argon2id$%'", name=op.f(f"ck_{t}_code_hash_format")),
        sa.ForeignKeyConstraint(
            ["platform_user_id"],
            ["platform_user_mfa.platform_user_id"],
            name=op.f(f"fk_{t}_platform_user_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index(op.f(f"ix_{t}_platform_user_id"), t, ["platform_user_id"])


def downgrade() -> None:
    op.drop_table("platform_mfa_recovery_codes")
    op.drop_table("platform_user_mfa")
