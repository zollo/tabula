"""Scrapfly source: settings and monthly credit usage.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("scrapfly_monthly_credit_budget", sa.Integer(), "800"),
    ("scrapfly_max_request_cost", sa.Integer(), "40"),
    ("scrapfly_unblocker", sa.Boolean(), sa.false()),
    ("scrapfly_residential", sa.Boolean(), sa.false()),
)


def upgrade() -> None:
    for name, type_, default in _COLUMNS:
        op.add_column(
            "system_settings", sa.Column(name, type_, nullable=False, server_default=default)
        )
    with op.batch_alter_table("system_settings") as batch:
        for name, _, _ in _COLUMNS:
            batch.alter_column(name, server_default=None)
    op.create_table(
        "scrapfly_usage",
        sa.Column("period", sa.String(7), primary_key=True),
        sa.Column("credits_used", sa.Integer(), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False),
        sa.Column("account_remaining", sa.Integer(), nullable=True),
        sa.Column("account_remaining_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("scrapfly_usage")
    for name, _, _ in _COLUMNS:
        op.drop_column("system_settings", name)
