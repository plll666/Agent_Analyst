"""Safe metadata for every actual LLM provider attempt."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op
revision = "0020_llm_metrics"
down_revision = "0019_property_results"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("llm_call_metrics", sa.Column("call_id", sa.Uuid(), primary_key=True),
        sa.Column("verification_id", sa.Uuid(), sa.ForeignKey("verifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("build_index", sa.Integer(), nullable=False), sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False), sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False))
    op.create_index("ix_llm_metrics_run_started", "llm_call_metrics", ["verification_id", "started_at"])


def downgrade():
    op.drop_table("llm_call_metrics")
