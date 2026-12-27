"""Grant DELETE on users and subscriptions to gastos_app for self-service account purge.

Revision ID: 0006
Revises: 0005
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

APP_ROLE = "gastos_app"


def upgrade() -> None:
    op.execute(f"GRANT DELETE ON users TO {APP_ROLE}")
    op.execute(f"GRANT DELETE ON subscriptions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE DELETE ON subscriptions FROM {APP_ROLE}")
    op.execute(f"REVOKE DELETE ON users FROM {APP_ROLE}")
