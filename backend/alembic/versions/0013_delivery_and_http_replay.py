"""Durable delivery intention and atomic HTTP idempotency records."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op
revision = "0013_delivery_and_http_replay"
down_revision = "0012_run_reason_code"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("run_deliveries",
        sa.Column("verification_id", sa.Uuid(), sa.ForeignKey("verifications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("task_name", sa.String(32), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_table("http_operations",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("operation", sa.String(255), primary_key=True),
        sa.Column("key", sa.Uuid(), primary_key=True),
        sa.Column("fingerprint", sa.CHAR(64), nullable=False),
        sa.Column("response", JSONB(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))


def downgrade():
    op.drop_table("http_operations")
    op.drop_table("run_deliveries")
