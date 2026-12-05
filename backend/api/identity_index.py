"""
Resolve dataset references to stable measurement IDs.

``shared.identity`` derives measurement IDs. This module indexes them by the
file keys produced by ``shared.file_keys``, allowing later lookups without
depending on a path or loading the dataset:

- Files written with a native Qanary, QCoDeS, or Quantify ID use that ID. See
  ``file_keys.native_id``.
- Other files retain the ID last associated with their key. When a file is
  rewritten in place, its new key inherits the previous key's ID.
- A live measurement without a native ID derives one from its Qimchi-Connect
  measurement ID. Its saved file inherits that ID.
- Only a file never seen before is loaded, to derive an ID from its content.

Keys are stored in ``measurement_keys``. The Explorer scan cache stores each
file's current key and the fingerprint used to read it.

"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from .logger import logger
from .shared import file_keys
from .shared.identity import (
    content_uuid,
    live_uuid,
    qcodes_database_uuid,
    resolve_from_attrs,
)

# IDs with these origins persist when a file changes. Qanary and QCoDeS IDs are
# read directly from the file and do not need to be propagated.
FOLLOWING_ORIGINS = frozenset({"content", "live"})

# NOTE: Qimchi did not recognize IDs from these origins before v0.7.3, so existing
# annotations may still use an older content-derived ID.
NEWLY_RECOGNIZED_ORIGINS = frozenset({"quantify"})

QCODES_DB_KEY = "qcodes-db:"
_QCODES_SUFFIXES = {".db", ".sqlite"}

# Input for one file: path, fingerprint, size, mtime, cached key, and the
# fingerprint associated with that key.
KeyEntry = tuple[str, str, int, float, str | None, str | None]


def stat_fingerprint(st: os.stat_result) -> str:
    """Return the fingerprint format used by the Explorer scan cache."""
    return f"{st.st_mtime_ns}:{st.st_size}"


def split_reference(ref: str) -> tuple[str, str | None]:
    """Split ``file#dt_path=/a/b`` into the file and ``/a/b``."""
    disk, separator, fragment = ref.partition("#")
    if not separator or not fragment.startswith("dt_path="):
        return disk, None
    parts = [
        p for p in fragment.removeprefix("dt_path=").replace("\\", "/").split("/") if p
    ]
    return disk, "/" + "/".join(parts)


def dataset_key(file_key: str, group: str | None) -> str:
    return file_key if not group or group == "/" else f"{file_key}#{group}"


def qcodes_database_identity(key: str | None) -> str | None:
    """Return a QCoDeS database UUID from its scan-cache key."""
    if key and key.startswith(QCODES_DB_KEY) and len(key) > len(QCODES_DB_KEY):
        return qcodes_database_uuid(key.removeprefix(QCODES_DB_KEY))
    return None


def _session():
    from .shared.db import session_scope

    return session_scope()


def lookup(keys: Iterable[str]) -> dict[str, tuple[str, str]]:
    """Return the measurement ID and origin associated with each known key."""
    from sqlmodel import select

    from .db_models import MeasurementKey

    wanted = list(dict.fromkeys(k for k in keys if k))
    found: dict[str, tuple[str, str]] = {}
    with _session() as session:
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            rows = session.exec(
                select(
                    MeasurementKey.key, MeasurementKey.uuid, MeasurementKey.origin
                ).where(MeasurementKey.key.in_(chunk))
            ).all()
            found.update({key: (uuid, origin) for key, uuid, origin in rows})
    return found


def adopt_annotations(session, old: str, new: str, origin: str = "content") -> None:
    """Copy annotations missing from ``new`` from ``old``."""
    from sqlmodel import select

    from .db_models import Measurement, MeasurementState, MeasurementTag, Note

    if old == new:
        return
    # Library state requires a Measurement row.
    if session.get(Measurement, new) is None:
        previous = session.get(Measurement, old)
        session.add(
            Measurement(
                uuid=new,
                abs_path=previous.abs_path if previous else None,
                source_format=previous.source_format if previous else None,
                uuid_origin=origin,
            )
        )
        session.flush()
    state = session.exec(
        select(MeasurementState).where(MeasurementState.uuid == old)
    ).all()
    for row in state:
        if session.get(MeasurementState, (new, row.user_id)) is None:
            session.add(
                MeasurementState(
                    uuid=new,
                    user_id=row.user_id,
                    hearted=row.hearted,
                    trashed=row.trashed,
                )
            )
    for link in session.exec(
        select(MeasurementTag).where(MeasurementTag.uuid == old)
    ).all():
        if session.get(MeasurementTag, (new, link.tag_id)) is None:
            session.add(MeasurementTag(uuid=new, tag_id=link.tag_id))
    notes = session.exec(select(Note).where(Note.uuid == old, Note.run_id == 0)).all()
    for note in notes:
        if session.get(Note, (new, note.user_id, 0)) is None:
            session.add(
                Note(
                    uuid=new,
                    user_id=note.user_id,
                    run_id=0,
                    body=note.body,
                    updated_at=note.updated_at,
                )
            )


def _key_and_groups(base: str):
    """Match ``base`` and its group keys using an indexed range."""
    from sqlmodel import and_, or_

    from .db_models import MeasurementKey

    # "$" follows "#", so this range contains every "base#..." key.
    return or_(
        MeasurementKey.key == base,
        and_(MeasurementKey.key >= f"{base}#", MeasurementKey.key < f"{base}$"),
    )


def remember(entries: Iterable[tuple[str, str, str]]) -> None:
    """
    Record which measurement each key belongs to.

    If a key gains a native ID after using a content-derived ID, transfer the
    measurement's annotations to the native ID.

    """
    from sqlalchemy.dialects.sqlite import insert

    from .db_models import MeasurementKey

    now = datetime.now(timezone.utc)
    rows = {
        key: {"key": key, "uuid": uuid, "origin": origin, "updated_at": now}
        for key, uuid, origin in entries
        if key and uuid
    }
    if not rows:
        return
    known = lookup(rows)
    replaced = [
        (old_uuid, rows[key]["uuid"], rows[key]["origin"])
        for key, (old_uuid, old_origin) in known.items()
        if old_origin in FOLLOWING_ORIGINS
        and rows[key]["origin"] not in FOLLOWING_ORIGINS
        and old_uuid != rows[key]["uuid"]
    ]
    changed = [
        row
        for key, row in rows.items()
        if known.get(key) != (row["uuid"], row["origin"])
    ]
    if not changed:
        return
    statement = insert(MeasurementKey)
    statement = statement.on_conflict_do_update(
        index_elements=["key"],
        set_={c: statement.excluded[c] for c in ("uuid", "origin", "updated_at")},
    )
    with _session() as session:
        session.execute(statement, changed)
        for old_uuid, new_uuid, origin in replaced:
            adopt_annotations(session, old_uuid, new_uuid, origin)


def uuids_for_keys_below(base: str) -> list[str]:
    """Return IDs associated with a file key and its group keys."""
    from sqlmodel import select

    from .db_models import MeasurementKey

    with _session() as session:
        return list(
            session.exec(select(MeasurementKey.uuid).where(_key_and_groups(base))).all()
        )


def _carried_forward(session, old: str, new: str, taken: set[str]) -> list[tuple]:
    """Map IDs from a file's old key to its new key."""
    from sqlmodel import select

    from .db_models import MeasurementKey

    rows = session.exec(
        select(MeasurementKey.key, MeasurementKey.uuid, MeasurementKey.origin).where(
            _key_and_groups(old)
        )
    ).all()
    carried = []
    for key, uuid, origin in rows:
        new_key = new + key[len(old) :]
        if origin in FOLLOWING_ORIGINS and new_key not in taken:
            carried.append((new_key, uuid, origin))
    return carried


def read_key_rows(paths: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """Return each path's cached key and key fingerprint."""
    from sqlmodel import select

    from .db_models import DatasetScanCache

    found: dict[str, tuple[str | None, str | None]] = {}
    with _session() as session:
        for start in range(0, len(paths), 500):
            rows = session.exec(
                select(
                    DatasetScanCache.abs_path,
                    DatasetScanCache.file_key,
                    DatasetScanCache.key_fingerprint,
                ).where(DatasetScanCache.abs_path.in_(paths[start : start + 500]))
            ).all()
            found.update({p: (key, fp) for p, key, fp in rows})
    return found


def _write_key_rows(rows: list[tuple[str, str, str]]) -> None:
    """Store each path's key without changing its scan metadata."""
    if not rows:
        return
    from sqlalchemy.dialects.sqlite import insert

    from .db_models import DatasetScanCache

    now = datetime.now(timezone.utc)
    # An empty fingerprint makes the scan fill in its own columns next time.
    values = [
        {
            "abs_path": path,
            "fingerprint": "",
            "file_key": key,
            "key_fingerprint": key_fingerprint,
            "updated_at": now,
        }
        for path, key, key_fingerprint in rows
    ]
    statement = insert(DatasetScanCache)
    statement = statement.on_conflict_do_update(
        index_elements=["abs_path"],
        set_={
            c: statement.excluded[c]
            for c in ("file_key", "key_fingerprint", "updated_at")
        },
    )
    with _session() as session:
        session.execute(statement, values)


def _forget_replaced_keys(old_keys: Iterable[str]) -> None:
    """
    Delete obsolete keys that contain only a native ID.

    Native IDs can be read from the file again if it returns to its old
    contents. Content-derived and live IDs may have been inherited from an
    earlier version and cannot be reconstructed, so their keys are retained.

    """
    from sqlmodel import delete, select

    from .db_models import DatasetScanCache, MeasurementKey

    old_keys = [k for k in dict.fromkeys(old_keys) if k.startswith("file:")]
    if not old_keys:
        return
    with _session() as session:
        for old in old_keys:
            # A copy of the file elsewhere may still have the old contents.
            held = session.exec(
                select(DatasetScanCache.abs_path).where(
                    DatasetScanCache.file_key == old
                )
            ).first()
            if held is None:
                session.exec(
                    delete(MeasurementKey).where(
                        _key_and_groups(old),
                        MeasurementKey.origin.not_in(FOLLOWING_ORIGINS),
                    )
                )


def _read_key(path: str) -> tuple[str | None, file_keys.NativeIds]:
    if Path(path).suffix.lower() in _QCODES_SUFFIXES:
        return QCODES_DB_KEY + (file_keys.qcodes_first_guid(path) or ""), {}
    return file_keys.inspect(path)


def refresh_keys(
    entries: list[KeyEntry], deadline: float | None = None, minimum: int = 0
) -> tuple[dict[str, str | None], list[KeyEntry]]:
    """
    Make sure each path's key is current, and return the keys.

    Re-read changed files until ``deadline``, after processing at least
    ``minimum`` entries. Deferred entries retain their old keys and are
    returned for background processing.

    """
    keys: dict[str, str | None] = {}
    pending: list[KeyEntry] = []
    rows: list[tuple[str, str, str]] = []
    changed: list[tuple[str, str, set[str]]] = []
    native: list[tuple[str, str, str]] = []

    for entry in entries:
        path, fingerprint, _size, _mtime, old_key, old_fingerprint = entry
        if old_key and old_fingerprint == fingerprint:
            keys[path] = old_key
            continue
        if deadline is not None and minimum <= 0 and time.monotonic() > deadline:
            pending.append(entry)
            keys[path] = old_key
            continue
        minimum -= 1
        try:
            key, ids = _read_key(path)
        except Exception:
            logger.debug("identity: could not read a key for %s", path, exc_info=True)
            key, ids = None, {}
        keys[path] = key
        if key is None:
            continue
        rows.append((path, key, fingerprint))
        found = {dataset_key(key, group): value for group, value in ids.items()}
        native.extend((k, uuid, origin) for k, (uuid, origin) in found.items())
        if old_key and old_key != key and not key.startswith(QCODES_DB_KEY):
            changed.append((old_key, key, set(found)))

    if rows:
        carried: list[tuple] = []
        if changed:
            with _session() as session:
                for old, new, taken in changed:
                    carried.extend(_carried_forward(session, old, new, taken))
        _write_key_rows(rows)
        remember(native + carried)
        _forget_replaced_keys(old for old, _new, _taken in changed)
    return keys, pending


def current_key(path: str) -> str | None:
    """Return a file's key, recomputing it only after the file changes."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    old_key, old_fingerprint = read_key_rows([path]).get(path, (None, None))
    entry = (
        path,
        stat_fingerprint(st),
        st.st_size,
        st.st_mtime,
        old_key,
        old_fingerprint,
    )
    return refresh_keys([entry])[0].get(path)


def link_live_measurement(measurement_id: str, uuid: str, disk_path: str) -> None:
    """Associate a live measurement's saved file with its measurement ID."""
    old_key, _ = read_key_rows([disk_path]).get(disk_path, (None, None))
    if old_key and lookup([old_key]).get(old_key, (None,))[0] == uuid:
        return
    # Use a sentinel fingerprint so the next scan reads the file's key and
    # transfers this ID to it.
    _write_key_rows([(disk_path, f"live:{measurement_id}", "live")])


def _native(attrs: dict | None, dataset) -> tuple[str, str] | None:
    uuid, origin = resolve_from_attrs(attrs)
    if uuid:
        return uuid, origin
    if dataset is not None:
        uuid, origin = resolve_from_attrs(dict(getattr(dataset, "attrs", {}) or {}))
        if uuid:
            return uuid, origin
    return None


def _live_disk_path(measurement_id: str) -> str | None:
    try:
        from .data_loader import resolve_live_dataset

        disk_path = resolve_live_dataset(measurement_id).get("disk_path")
    except Exception:
        return None
    return str(Path(disk_path)) if disk_path else None


def _resolve_live(
    ref: str, native: tuple[str, str] | None
) -> tuple[str | None, str | None]:
    from .data_loader import extract_measurement_id

    measurement_id = extract_measurement_id(ref)
    if not measurement_id:
        return native or (None, None)
    key = f"live:{measurement_id}"
    if native:
        uuid, origin = native
    else:
        uuid, origin = lookup([key]).get(key) or (live_uuid(measurement_id), "live")
    remember([(key, uuid, origin)])
    if origin in FOLLOWING_ORIGINS:
        disk_path = _live_disk_path(measurement_id)
        if disk_path:
            link_live_measurement(measurement_id, uuid, disk_path)
    return uuid, origin


def resolve(
    ref: str, attrs: dict | None = None, dataset=None, *, load: bool = True
) -> tuple[str | None, str | None]:
    """
    Return the ID of the measurement ``ref`` points to, and its origin.

    Pass ``attrs`` or ``dataset`` to avoid rereading data the caller already
    has. With ``load=False``, unseen files return ``(None, None)`` without
    being loaded.

    """
    from .data_loader import is_memory_reference

    ref = (ref or "").strip()
    native = _native(attrs, dataset)
    if is_memory_reference(ref):
        return _resolve_live(ref, native)

    disk, separator, fragment = ref.partition("#")
    if fragment.startswith("run_id="):
        if native:
            return native
        try:
            guid = file_keys.qcodes_run_guid(
                disk, int(fragment.removeprefix("run_id="))
            )
        except ValueError:
            guid = None
        return (guid, "qcodes") if guid else (None, None)
    if separator and not fragment.startswith("dt_path="):
        return native or (None, None)

    disk, group = split_reference(ref)
    file_key = current_key(disk)
    key = dataset_key(file_key, group) if file_key else None
    if native:
        if key:
            remember([(key, *native)])
        if native[1] in NEWLY_RECOGNIZED_ORIGINS and dataset is not None:
            _adopt_from_content_id(dataset, *native)
        return native
    if key:
        found = lookup([key]).get(key)
        if found:
            return found

    opened = None
    if dataset is None and load:
        from .data_loader import load_dataset_sync

        try:
            dataset = opened = load_dataset_sync(ref)
        except Exception:
            logger.debug("identity: could not load %s", ref, exc_info=True)
            return None, None
    if dataset is None:
        return None, None
    try:
        # A bare path can open a file's only group.
        source = str(getattr(dataset, "attrs", {}).get("path") or "")
        if not separator and "#dt_path=" in source and file_key:
            key = dataset_key(file_key, split_reference(source)[1])
            found = lookup([key]).get(key)
            if found:
                return found
        native = _native(None, dataset)
        if native:
            uuid, origin = native
        else:
            uuid, origin = content_uuid(dataset), "content"
        if key:
            remember([(key, uuid, origin)])
        return uuid, origin
    except Exception:
        logger.exception("identity: could not derive an ID for %s", ref)
        return None, None
    finally:
        if opened is not None:
            try:
                opened.close()
            except Exception:
                pass


def _adopt_from_content_id(dataset, uuid: str, origin: str) -> None:
    """Copy annotations from a content-derived ID to a native ID."""
    try:
        old = content_uuid(dataset)
    except Exception:
        logger.debug("identity: no content ID to carry marks from", exc_info=True)
        return
    with _session() as session:
        adopt_annotations(session, old, uuid, origin)


def backfill_annotated_measurements() -> int:
    """
    Record keys for annotated measurements created before key indexing.

    A key can be recovered without loading the dataset only when the stored
    fingerprint shows that the file has not changed since it was last opened.

    """
    from sqlmodel import select

    from .db_models import (
        Measurement,
        MeasurementKey,
        MeasurementState,
        MeasurementTag,
        Note,
    )

    with _session() as session:
        annotated = (
            set(session.exec(select(MeasurementState.uuid)).all())
            | set(session.exec(select(MeasurementTag.uuid)).all())
            | set(session.exec(select(Note.uuid)).all())
        )
        known = set(session.exec(select(MeasurementKey.uuid)).all())
        candidates = [
            (m.uuid, m.uuid_origin, m.abs_path, m.source_fingerprint)
            for m in session.exec(
                select(Measurement).where(Measurement.uuid.in_(annotated - known))
            ).all()
        ]

    remembered = 0
    for uuid, origin, abs_path, stored in candidates:
        if not abs_path or not stored or origin not in FOLLOWING_ORIGINS:
            continue
        disk, group = split_reference(abs_path)
        if "#" in abs_path and group is None:
            continue
        try:
            st = os.stat(disk)
        except OSError:
            continue
        if not stored.startswith(f"{stat_fingerprint(st)}:"):
            continue
        key = current_key(disk)
        if not key:
            continue
        found = lookup([dataset_key(key, group)]).get(dataset_key(key, group))
        if found is None:
            remember([(dataset_key(key, group), uuid, origin)])
            remembered += 1
        elif found[0] != uuid and found[1] not in FOLLOWING_ORIGINS:
            # The file has its own ID now (a Quantify run).
            with _session() as session:
                adopt_annotations(session, uuid, *found)
            remembered += 1
    return remembered
