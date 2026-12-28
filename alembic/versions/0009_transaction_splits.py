"""Add parent_tx_id column and indexes to transactions for split transactions.

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column(
            "parent_tx_id",
            sa.BigInteger(),
            sa.ForeignKey("transactions.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("idx_tx_parent", "transactions", ["parent_tx_id"])
    op.create_index("idx_tx_user_parent", "transactions", ["user_id", "parent_tx_id"])


def downgrade() -> None:
    op.drop_index("idx_tx_user_parent", table_name="transactions")
    op.drop_index("idx_tx_parent", table_name="transactions")
    op.drop_column("transactions", "parent_tx_id")
