"""Set tenant user_id column defaults from app.current_user_id for RLS inserts.

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "categories",
    "subcategories",
    "rules",
    "credit_cards",
    "uploads",
    "transactions",
    "app_settings",
    "fixed_expenses",
    "pending_items",
    "projection_partner_incomes",
    "monthly_category_budgets",
    "receipts",
    "subscriptions",
]

DEFAULT_EXPR = "nullif(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN user_id SET DEFAULT {DEFAULT_EXPR}")


def downgrade() -> None:
    for table in reversed(TENANT_TABLES):
        op.execute(f"ALTER TABLE {table} ALTER COLUMN user_id DROP DEFAULT")
