"""Project memberships and durable actor audit."""
import sqlalchemy as sa
from alembic import op

revision = "0009_project_members"
down_revision = "0008_requirement_concurrency"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("project_members",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("role IN ('EDITOR', 'VIEWER')", name="member_role"))
    op.create_table("project_actions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_project_actions_project_id", "project_actions", ["project_id"])


def downgrade():
    op.drop_table("project_actions")
    op.drop_table("project_members")
