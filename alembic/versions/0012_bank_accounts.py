"""Add bank_accounts table, FKs on uploads/transactions, RLS, and grants.

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

APP_ROLE = "gastos_app"
DEFAULT_EXPR = "nullif(current_setting('app.current_user_id', true), '')::uuid"
TENANT_EXPR = "user_id = nullif(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "bank_accounts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            server_default=sa.text(DEFAULT_EXPR),
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("bank", sa.Text(), nullable=False, server_default=sa.text("'Falabella'")),
        sa.Column("account_type", sa.Text(), nullable=False, server_default=sa.text("'checking'")),
        sa.Column("account_number", sa.Text(), nullable=True),
        sa.Column("last4", sa.Text(), nullable=True),
        sa.Column("initial_balance", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("color", sa.Text(), nullable=False, server_default=sa.text("'#0f766e'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("user_id", "name", name="uq_bank_accounts_user_name"),
    )

    op.add_column(
        "uploads",
        sa.Column("bank_account_id", sa.BigInteger(), sa.ForeignKey("bank_accounts.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "transactions",
        sa.Column("bank_account_id", sa.BigInteger(), sa.ForeignKey("bank_accounts.id", ondelete="SET NULL"), nullable=True),
    )

    op.create_index("idx_uploads_user_bank_account", "uploads", ["user_id", "bank_account_id"])
    op.create_index("idx_tx_user_bank_account", "transactions", ["user_id", "bank_account_id"])

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON bank_accounts TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    op.execute("ALTER TABLE bank_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bank_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON bank_accounts "
        f"USING ({TENANT_EXPR}) WITH CHECK ({TENANT_EXPR})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON bank_accounts")
    op.execute("ALTER TABLE bank_accounts NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bank_accounts DISABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON bank_accounts FROM {APP_ROLE}")
    op.drop_index("idx_tx_user_bank_account", table_name="transactions")
    op.drop_index("idx_uploads_user_bank_account", table_name="uploads")
    op.drop_column("transactions", "bank_account_id")
    op.drop_column("uploads", "bank_account_id")
    op.drop_table("bank_accounts")
