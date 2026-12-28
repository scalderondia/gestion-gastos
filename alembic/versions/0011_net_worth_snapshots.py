"""Add net_worth_snapshots table with RLS and tenant user_id default.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

APP_ROLE = "gastos_app"
DEFAULT_EXPR = "nullif(current_setting('app.current_user_id', true), '')::uuid"
TENANT_EXPR = "user_id = nullif(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "net_worth_snapshots",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            server_default=sa.text(DEFAULT_EXPR),
        ),
        sa.Column("month", sa.Text(), nullable=False),
        sa.Column("debit_balance", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("mercado_pago_balance", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("cash_balance", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("fintual_balance", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("liquid_cash", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("third_party_receivable", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_assets", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("own_installments_debt", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("third_party_installments_debt", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("cmr_current_1c", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_liabilities", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("net_worth", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("monthly_base_burn", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("emergency_months", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("source", sa.Text(), nullable=False, server_default=sa.text("'manual'")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("user_id", "month", name="uq_nw_snapshots_user_month"),
    )
    op.create_index("idx_nw_snapshots_month", "net_worth_snapshots", ["month"])

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON net_worth_snapshots TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    op.execute("ALTER TABLE net_worth_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE net_worth_snapshots FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON net_worth_snapshots "
        f"USING ({TENANT_EXPR}) WITH CHECK ({TENANT_EXPR})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON net_worth_snapshots")
    op.execute("ALTER TABLE net_worth_snapshots NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE net_worth_snapshots DISABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON net_worth_snapshots FROM {APP_ROLE}")
    op.drop_index("idx_nw_snapshots_month", table_name="net_worth_snapshots")
    op.drop_table("net_worth_snapshots")
