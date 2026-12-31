"""Add origin_month column to pending_items.

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pending_items", sa.Column("origin_month", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("pending_items", "origin_month")
