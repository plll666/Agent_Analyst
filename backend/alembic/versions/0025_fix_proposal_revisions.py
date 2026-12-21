"""Preserve every manually edited fix as a separate candidate."""

import sqlalchemy as sa
from alembic import op

revision = "0025_fix_proposal_revisions"
down_revision = "0024_fix_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fix_proposals", sa.Column("parent_proposal_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_fix_proposals_parent", "fix_proposals", "fix_proposals", ["parent_proposal_id"], ["id"])
    op.drop_constraint("uq_fix_proposals_source_property", "fix_proposals", type_="unique")
    op.create_index("uq_fix_proposals_source_property", "fix_proposals", ["source_verification_id", "source_model_version_id", "property_id"], unique=True, postgresql_where=sa.text("parent_proposal_id IS NULL"))
    op.create_index("ix_fix_proposals_parent", "fix_proposals", ["parent_proposal_id"])


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM fix_proposals WHERE parent_proposal_id IS NOT NULL)")):
        raise RuntimeError("Cannot discard edited candidate history; export revisions before downgrade")
    op.drop_index("ix_fix_proposals_parent", table_name="fix_proposals")
    op.drop_index("uq_fix_proposals_source_property", table_name="fix_proposals")
    op.create_unique_constraint("uq_fix_proposals_source_property", "fix_proposals", ["source_verification_id", "source_model_version_id", "property_id"])
    op.drop_constraint("fk_fix_proposals_parent", "fix_proposals", type_="foreignkey")
    op.drop_column("fix_proposals", "parent_proposal_id")
