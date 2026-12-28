"""Add index on transactions(user_id, upload_id) for upload detail and rollback.

Revision ID: 0008
Revises: 0007
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_tx_user_upload_id ON transactions(user_id, upload_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_tx_user_upload_id")
