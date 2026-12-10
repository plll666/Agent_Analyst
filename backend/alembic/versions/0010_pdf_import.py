"""PDF import metadata and accepted format."""
import sqlalchemy as sa
from alembic import op

revision = "0010_pdf_import"
down_revision = "0009_project_members"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("requirement_imports", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column("requirement_imports", sa.Column("extraction_version", sa.String(100), nullable=True))
    op.drop_constraint(op.f("ck_requirement_imports_ck_requirement_imports_format"), "requirement_imports", type_="check")
    op.create_check_constraint("ck_requirement_imports_format", "requirement_imports", "format IN ('txt', 'docx', 'pdf')")


def downgrade():
    # Refuse destructive downgrade while PDF sources exist.
    op.create_check_constraint("legacy_import_formats", "requirement_imports", "format IN ('txt', 'docx')")
    op.drop_constraint(op.f("ck_requirement_imports_ck_requirement_imports_format"), "requirement_imports", type_="check")
    op.create_check_constraint("ck_requirement_imports_format", "requirement_imports", "format IN ('txt', 'docx')")
    op.drop_constraint(op.f("ck_requirement_imports_legacy_import_formats"), "requirement_imports", type_="check")
    op.drop_column("requirement_imports", "extraction_version")
    op.drop_column("requirement_imports", "page_count")
