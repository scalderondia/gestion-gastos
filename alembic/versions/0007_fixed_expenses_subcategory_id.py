"""Add subcategory_id to fixed_expenses for data-driven budget exclusion.

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE fixed_expenses ADD COLUMN subcategory_id BIGINT REFERENCES subcategories(id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_fixed_expenses_subcategory ON fixed_expenses(user_id, subcategory_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_fixed_expenses_subcategory")
    op.execute("ALTER TABLE fixed_expenses DROP COLUMN IF EXISTS subcategory_id")
