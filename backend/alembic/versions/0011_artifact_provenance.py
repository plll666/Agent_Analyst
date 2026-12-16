"""Artifact model build and property provenance."""
import sqlalchemy as sa
from alembic import op
revision = "0011_artifact_provenance"
down_revision = "0010_pdf_import"
branch_labels = None
depends_on = None


def upgrade():
    for name, kind in (("build_index", sa.Integer()), ("property_id", sa.String(64)), ("filename", sa.String(255))):
        op.add_column("artifacts", sa.Column(name, kind, nullable=True))
    op.add_column("artifacts", sa.Column("content_type", sa.String(100), server_default="text/plain; charset=utf-8", nullable=False))


def downgrade():
    for name in ("content_type", "filename", "property_id", "build_index"):
        op.drop_column("artifacts", name)
