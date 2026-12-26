"""Grant DELETE on users to gastos_app for self-service account purge.

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

APP_ROLE = "gastos_app"


def upgrade() -> None:
    op.execute(f"GRANT DELETE ON users TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE DELETE ON users FROM {APP_ROLE}")
