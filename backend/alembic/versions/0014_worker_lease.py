"""Worker attempt identity and expiring lease."""
import sqlalchemy as sa
from alembic import op
revision = "0014_worker_lease"
down_revision = "0013_delivery_and_http_replay"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("verifications", sa.Column("attempt", sa.Integer(), server_default="0", nullable=False))
    op.add_column("verifications", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column("verifications", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    for name in ("lease_until", "lease_token", "attempt"):
        op.drop_column("verifications", name)
