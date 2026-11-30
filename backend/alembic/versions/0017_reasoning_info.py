"""Persist requested, effective and confirmed reasoning separately."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op
revision = "0017_reasoning_info"
down_revision = "0016_analysis_limits"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("verifications", sa.Column("reasoning_info", JSONB(), nullable=True))


def downgrade():
    op.drop_column("verifications", "reasoning_info")
