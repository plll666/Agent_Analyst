"""Structured audits retain their own accepted or rejected model identity."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0021_model_audits"
down_revision = "0020_llm_metrics"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("model_audits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("verification_id", sa.Uuid(), sa.ForeignKey("verifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model_version_id", sa.Uuid(), sa.ForeignKey("model_versions.id"), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), sa.ForeignKey("requirements.id"), nullable=False),
        sa.Column("build_index", sa.Integer(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.UniqueConstraint("verification_id", "build_index", name="uq_model_audits_run_build"))


def downgrade():
    op.drop_table("model_audits")
