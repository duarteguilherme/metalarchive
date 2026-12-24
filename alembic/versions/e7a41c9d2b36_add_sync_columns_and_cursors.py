"""add sync columns (origin, updated_at) and sync_cursors

Revision ID: e7a41c9d2b36
Revises: c3f1a9b27d54
Create Date: 2026-12-24 00:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e7a41c9d2b36'
down_revision: Union[str, Sequence[str], None] = 'c3f1a9b27d54'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# tables whose rows can be edited after creation
EDITABLE_TABLES = ("posts", "posts_header", "posts_tags")


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('batch_runs', sa.Column('origin', sa.String(), nullable=True))
    op.add_column('batch_runs', sa.Column('source_run_id', sa.Integer(), nullable=True))
    op.create_unique_constraint('uq_batch_runs_origin_source_run', 'batch_runs', ['origin', 'source_run_id'])

    for table in EDITABLE_TABLES:
        op.add_column(table, sa.Column('updated_at', sa.DateTime(), nullable=True))
        # existing rows were never edited as far as we know: last edit = creation
        op.execute(f"UPDATE {table} SET updated_at = created_at")
        op.alter_column(table, 'updated_at', nullable=False)

    op.create_table('sync_cursors',
    sa.Column('peer', sa.String(), nullable=False),
    sa.Column('stream', sa.String(), nullable=False),
    sa.Column('cursor', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('peer', 'stream')
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('sync_cursors')
    for table in EDITABLE_TABLES:
        op.drop_column(table, 'updated_at')
    op.drop_constraint('uq_batch_runs_origin_source_run', 'batch_runs', type_='unique')
    op.drop_column('batch_runs', 'source_run_id')
    op.drop_column('batch_runs', 'origin')
