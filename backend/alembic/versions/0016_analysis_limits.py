"""Analysis deadline and deployment-wide leased LLM call slots."""
import sqlalchemy as sa
from alembic import op
revision = "0016_analysis_limits"
down_revision = "0015_run_authorship"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("verifications", sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table("llm_slots", sa.Column("slot", sa.Integer(), primary_key=True),
                    sa.Column("token", sa.Uuid(), nullable=True),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_table("llm_slots")
    op.drop_column("verifications", "deadline_at")
