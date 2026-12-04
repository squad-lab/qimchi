"""
Index the Explorer scan cache by file key.

Revision ID: 0014_scan_cache_key_index
Revises: 0013_tag_colors
Create Date: 2026-12-04

"""

from typing import Sequence, Union

from alembic import op

revision: str = "0014_scan_cache_key_index"
down_revision: Union[str, None] = "0013_tag_colors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_dataset_scan_cache_file_key", "dataset_scan_cache", ["file_key"]
    )


def downgrade() -> None:
    op.drop_index("ix_dataset_scan_cache_file_key", table_name="dataset_scan_cache")
