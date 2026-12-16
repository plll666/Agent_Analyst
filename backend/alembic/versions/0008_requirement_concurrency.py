"""Atomic requirement versions and provenance (sprint 4)."""
from alembic import op
import sqlalchemy as sa

revision = "0008_requirement_concurrency"
down_revision = "0007_sprint3_execution"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("requirements", sa.Column("parent_requirement_id", sa.Uuid(), nullable=True))
    op.add_column("requirements", sa.Column("restored_from_id", sa.Uuid(), nullable=True))
    op.add_column("requirements", sa.Column("origin", sa.String(20), server_default="UNKNOWN", nullable=False))
    op.add_column("requirements", sa.Column("text_sha256", sa.CHAR(64), nullable=True))
    op.create_foreign_key("fk_requirements_parent", "requirements", "requirements", ["parent_requirement_id"], ["id"])
    op.create_foreign_key("fk_requirements_restored", "requirements", "requirements", ["restored_from_id"], ["id"])
    op.execute("UPDATE requirements SET text_sha256 = encode(sha256(convert_to(raw_text, 'UTF8')), 'hex')")
    op.create_unique_constraint("uq_requirements_project_id_version", "requirements", ["project_id", "version"])
    op.create_index("ix_requirements_current", "requirements", ["project_id"], unique=True, postgresql_where=sa.text("is_current"))


def downgrade():
    op.drop_index("ix_requirements_current", table_name="requirements")
    op.drop_constraint("uq_requirements_project_id_version", "requirements", type_="unique")
    op.drop_constraint("fk_requirements_restored", "requirements", type_="foreignkey")
    op.drop_constraint("fk_requirements_parent", "requirements", type_="foreignkey")
    for column in ("text_sha256", "origin", "restored_from_id", "parent_requirement_id"):
        op.drop_column("requirements", column)
