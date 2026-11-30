"""Safe machine-readable run failure reason."""
import sqlalchemy as sa
from alembic import op
revision = "0012_run_reason_code"
down_revision = "0011_artifact_provenance"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("verifications", sa.Column("reason_code", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("verifications", "reason_code")
