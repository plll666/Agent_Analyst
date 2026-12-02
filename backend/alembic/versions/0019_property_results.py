"""Immutable per-property results for every model build."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op
revision = "0019_property_results"
down_revision = "0018_diagnostics"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("property_results", sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("verification_id", sa.Uuid(), sa.ForeignKey("verifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model_version_id", sa.Uuid(), sa.ForeignKey("model_versions.id"), nullable=False),
        sa.Column("build_index", sa.Integer(), nullable=False),
        sa.Column("property_id", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("result", JSONB(), nullable=False), sa.Column("explanation", JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_property_results_run_build_property", "property_results", ["verification_id", "build_index", "property_id"])


def downgrade():
    op.drop_table("property_results")
