"""Add transaction_reconciliations table with RLS and tenant user_id default.

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

APP_ROLE = "gastos_app"
DEFAULT_EXPR = "nullif(current_setting('app.current_user_id', true), '')::uuid"
TENANT_EXPR = "user_id = nullif(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "transaction_reconciliations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            server_default=sa.text(DEFAULT_EXPR),
        ),
        sa.Column(
            "source_tx_id",
            sa.BigInteger(),
            sa.ForeignKey("transactions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_tx_id",
            sa.BigInteger(),
            sa.ForeignKey("transactions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'confirmed'")),
        sa.Column("confidence", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("match_reason", sa.Text(), nullable=True),
        sa.Column("prev_source_tx_type", sa.Text(), nullable=True),
        sa.Column("prev_target_tx_type", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=False, server_default=sa.text("'auto'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("user_id", "source_tx_id", "target_tx_id", name="uq_tr_rec_user_pair"),
        sa.CheckConstraint("source_tx_id <> target_tx_id", name="ck_tr_rec_distinct_tx"),
    )
    op.create_index("idx_tr_rec_status", "transaction_reconciliations", ["status"])
    op.create_index("idx_tr_rec_source", "transaction_reconciliations", ["source_tx_id"])
    op.create_index("idx_tr_rec_target", "transaction_reconciliations", ["target_tx_id"])

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON transaction_reconciliations TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    op.execute("ALTER TABLE transaction_reconciliations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE transaction_reconciliations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON transaction_reconciliations "
        f"USING ({TENANT_EXPR}) WITH CHECK ({TENANT_EXPR})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON transaction_reconciliations")
    op.execute("ALTER TABLE transaction_reconciliations NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE transaction_reconciliations DISABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON transaction_reconciliations FROM {APP_ROLE}")
    op.drop_index("idx_tr_rec_target", table_name="transaction_reconciliations")
    op.drop_index("idx_tr_rec_source", table_name="transaction_reconciliations")
    op.drop_index("idx_tr_rec_status", table_name="transaction_reconciliations")
    op.drop_table("transaction_reconciliations")
