"""Add optional category_id and subcategory_id to fixed_expenses.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE fixed_expenses "
        "ADD COLUMN IF NOT EXISTS category_id BIGINT REFERENCES categories(id) ON DELETE SET NULL"
    )
    op.execute(
        "ALTER TABLE fixed_expenses "
        "ADD COLUMN IF NOT EXISTS subcategory_id BIGINT REFERENCES subcategories(id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_fixed_expenses_cat_sub "
        "ON fixed_expenses (category_id, subcategory_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_fixed_expenses_cat_sub")
    op.execute("ALTER TABLE fixed_expenses DROP COLUMN IF EXISTS subcategory_id")
    op.execute("ALTER TABLE fixed_expenses DROP COLUMN IF EXISTS category_id")
