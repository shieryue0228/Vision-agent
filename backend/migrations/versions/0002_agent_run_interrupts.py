"""持久化人工中断与工具尝试标识。"""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_runs", sa.Column("interrupt_id", sa.String(64), nullable=True))
    op.add_column("agent_runs", sa.Column("waiting_payload", sa.JSON(), nullable=True))
    op.add_column("tool_execution_logs", sa.Column("task_id", sa.String(24), nullable=True))
    op.add_column("tool_execution_logs", sa.Column("tool_call_id", sa.String(36), nullable=True))


def downgrade():
    op.drop_column("tool_execution_logs", "tool_call_id")
    op.drop_column("tool_execution_logs", "task_id")
    op.drop_column("agent_runs", "waiting_payload")
    op.drop_column("agent_runs", "interrupt_id")
