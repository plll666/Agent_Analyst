"""Run initiators and clarification lineage."""
import sqlalchemy as sa
from alembic import op
revision = "0015_run_authorship"
down_revision = "0014_worker_lease"
branch_labels = None
depends_on = None


def upgrade():
    for name, target in (("created_by", "users"), ("cancel_requested_by", "users"), ("parent_verification_id", "verifications")):
        op.add_column("verifications", sa.Column(name, sa.Uuid(), nullable=True))
        op.create_foreign_key("fk_verifications_" + name, "verifications", target, [name], ["id"])


def downgrade():
    for name in ("parent_verification_id", "cancel_requested_by", "created_by"):
        op.drop_constraint("fk_verifications_" + name, "verifications", type_="foreignkey")
        op.drop_column("verifications", name)
