"""Bring historical run column comments into sync with ORM metadata."""
from alembic import op

revision = "0022_run_column_comments"
down_revision = "0021_model_audits"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("verifications", "execution_status", comment="QUEUED/RUNNING/CANCELLING/COMPLETED/FAILED/CANCELLED")
    op.alter_column("verifications", "input_key", comment="sha256:... зафиксированного входа; NULL у старых прогонов")


def downgrade():
    op.alter_column("verifications", "execution_status", comment=None)
    op.alter_column("verifications", "input_key", comment=None)
