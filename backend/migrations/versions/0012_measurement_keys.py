"""Index measurements by file key and migrate notes to measurement IDs.

Revision ID: 0012_measurement_keys
Revises: 0011_scan_cache_datatree
Create Date: 2026-12-03

Notes were previously keyed by the file name (``run`` for ``run.zarr``), a
live measurement ID, or a QCoDeS database ID and run number. This migration
copies each note to the matching measurement IDs from ``measurements``. Notes
shared by same-named files are copied to every matching measurement.

Existing rows are retained as ``legacy-copied:<key>`` after a successful copy
or ``legacy:<key>`` when no measurement matched. Qimchi claims a ``legacy:``
note when a matching measurement is first opened.

"""

from pathlib import PurePath
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_measurement_keys"
down_revision: Union[str, None] = "0011_scan_cache_datatree"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _stem(path: str) -> str:
    return PurePath(path.replace("\\", "/")).stem


def _legacy_key(
    abs_path: str, database_uuids: dict[str, str]
) -> tuple[str, int] | None:
    """Return the legacy note key and run number for a measurement path."""
    if abs_path.startswith("memory:"):
        measurement_id = abs_path.removeprefix("memory:").lstrip("/").strip()
        return (measurement_id, 0) if measurement_id else None
    disk, separator, fragment = abs_path.partition("#")
    if separator and fragment.startswith("run_id="):
        database_uuid = database_uuids.get(disk)
        try:
            run_id = int(fragment.removeprefix("run_id="))
        except ValueError:
            return None
        return (database_uuid, run_id) if database_uuid else None
    if separator and fragment.startswith("dt_path="):
        parts = [p for p in fragment.removeprefix("dt_path=").split("/") if p]
        return f"{_stem(disk)}#{'_'.join(parts) or 'root'}", 0
    if separator:
        return None
    return _stem(disk), 0


def upgrade() -> None:
    op.add_column(
        "dataset_scan_cache", sa.Column("file_key", sa.String(), nullable=True)
    )
    op.add_column(
        "dataset_scan_cache", sa.Column("key_fingerprint", sa.String(), nullable=True)
    )
    op.create_table(
        "measurement_keys",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("uuid", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index("ix_measurement_keys_uuid", "measurement_keys", ["uuid"])

    connection = op.get_bind()
    measurements = connection.execute(
        sa.text("SELECT uuid, abs_path, uuid_origin FROM measurements")
    ).all()
    database_uuids = {
        abs_path: uuid
        for uuid, abs_path, origin in measurements
        if origin == "qimchi-qcodes-db" and abs_path
    }
    owners: dict[tuple[str, int], list[str]] = {}
    keyed_by_uuid = set()
    for uuid, abs_path, origin in measurements:
        if origin in ("folder-path", "qimchi-qcodes-db") or not abs_path:
            continue
        keyed_by_uuid.add(uuid)
        legacy = _legacy_key(abs_path, database_uuids)
        if legacy:
            owners.setdefault(legacy, []).append(uuid)

    notes = connection.execute(
        sa.text("SELECT uuid, user_id, run_id, body, updated_at FROM notes")
    ).all()
    stored = {
        (uuid, user_id, run_id): updated for uuid, user_id, run_id, _, updated in notes
    }
    for key, user_id, run_id, body, updated in notes:
        # Qanary names its files after the Measurement ID, so those notes
        # already have the right key.
        if run_id == 0 and key in keyed_by_uuid:
            continue
        targets = [t for t in owners.get((key, run_id), []) if t != key]
        for target in targets:
            existing = stored.get((target, user_id, 0))
            if existing is None:
                connection.execute(
                    sa.text(
                        "INSERT INTO notes (uuid, user_id, run_id, body, updated_at) "
                        "VALUES (:uuid, :user_id, 0, :body, :updated)"
                    ),
                    {
                        "uuid": target,
                        "user_id": user_id,
                        "body": body,
                        "updated": updated,
                    },
                )
                stored[(target, user_id, 0)] = updated
            elif updated > existing:
                connection.execute(
                    sa.text(
                        "UPDATE notes SET body = :body, updated_at = :updated "
                        "WHERE uuid = :uuid AND user_id = :user_id AND run_id = 0"
                    ),
                    {
                        "uuid": target,
                        "user_id": user_id,
                        "body": body,
                        "updated": updated,
                    },
                )
                stored[(target, user_id, 0)] = updated
        prefix = "legacy-copied:" if targets else "legacy:"
        connection.execute(
            sa.text(
                "UPDATE notes SET uuid = :new WHERE uuid = :old "
                "AND user_id = :user_id AND run_id = :run_id"
            ),
            {"new": prefix + key, "old": key, "user_id": user_id, "run_id": run_id},
        )


def downgrade() -> None:
    # Copied notes stay where they are; the originals get their keys back.
    connection = op.get_bind()
    for prefix in ("legacy-copied:", "legacy:"):
        connection.execute(
            sa.text(
                "UPDATE notes SET uuid = substr(uuid, :start) WHERE uuid LIKE :pattern"
            ),
            {"start": len(prefix) + 1, "pattern": prefix + "%"},
        )
    op.drop_index("ix_measurement_keys_uuid", table_name="measurement_keys")
    op.drop_table("measurement_keys")
    with op.batch_alter_table("dataset_scan_cache") as batch_op:
        batch_op.drop_column("key_fingerprint")
        batch_op.drop_column("file_key")
