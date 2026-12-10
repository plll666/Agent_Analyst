"""HTTP-to-worker correlation and operator worker health."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op
revision = "0018_diagnostics"
down_revision = "0017_reasoning_info"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("verifications", sa.Column("request_id", sa.Uuid(), nullable=True))
    op.create_index("ix_verifications_execution_created", "verifications", ["execution_status", "created_at"])
    op.create_index("ix_verifications_deadline", "verifications", ["deadline_at"])
    op.create_table("worker_states", sa.Column("id", sa.Uuid(), primary_key=True),
                    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("capabilities", JSONB(), nullable=False))


def downgrade():
    op.drop_table("worker_states")
    op.drop_index("ix_verifications_deadline", table_name="verifications")
    op.drop_index("ix_verifications_execution_created", table_name="verifications")
    op.drop_column("verifications", "request_id")
