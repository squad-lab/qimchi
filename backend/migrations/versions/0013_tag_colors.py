"""Add optional colors to tags.

Revision ID: 0013_tag_colors
Revises: 0012_measurement_keys
Create Date: 2026-12-03

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013_tag_colors"
down_revision: Union[str, None] = "0012_measurement_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tags", sa.Column("color", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tags") as batch_op:
        batch_op.drop_column("color")
