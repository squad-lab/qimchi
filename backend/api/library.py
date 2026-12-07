"""
Library endpoints for measurement state such as hearts, trash, and tags.

Measurements are registered when they are opened, and their library state is
stored in the Qimchi database so the directory tree can filter against it.

Measurements are keyed by the UUID that ``identity_index.py`` finds for them:
the Qanary ``Measurement ID``, a QCoDeS run ``guid``, or one Qimchi remembers
for the file's key. ``measurements.uuid_origin`` records which source produced
the UUID, and ``measurements.abs_path`` only where it was last seen.

Datasets that cannot be identified because they are unreadable are not stored.
In those cases the API returns ``uuid=None``, and state-changing operations are
treated as no-ops.

Database operations are run outside the event loop with ``asyncio.to_thread``,
following the convention used elsewhere in the repository.

"""

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, update
from sqlmodel import Session, select

from . import identity_index
from .db_models import (
    LOCAL_USER_ID,
    FilterPreset,
    Measurement,
    MeasurementState,
    MeasurementTag,
    PlotSetup,
    Tag,
    _utcnow,
)
from .figures import measurement_start
from .logger import logger
from .shared import file_keys
from .shared.db import require_db, session_scope
from .shared.identity import folder_uuid, qcodes_database_uuid

# Report database startup failures as 503 responses.
router = APIRouter(prefix="/library", dependencies=[Depends(require_db)])

# Attrs cached per measurement (mirrors /load-attrs/, minus the
# independents/dependents lists). Kept lean so metadata_json stays small.
_ATTR_KEYS = [
    "Timestamp",
    "Cryostat",
    "Wafer ID",
    "Device Type",
    "Sample Name",
    "Experiment Name",
    "Measurement ID",
    "guid",  # QCoDeS run GUID -- the identity tier for .db/.sqlite runs
]


# --------------------------------------------------------------------------- #
# Request / response models
# --------------------------------------------------------------------------- #
class RegisterRequest(BaseModel):
    path: str
    # The attrs already fetched by /load-attrs/ (avoids re-loading the dataset).
    attrs: dict | None = None
    # A folder rather than a measurement: keyed by its path.
    folder: bool = False


class StateOut(BaseModel):
    uuid: str | None = None
    hearted: bool = False
    trashed: bool = False
    unhearted_paths: list[str] = Field(default_factory=list)
    unhearted_uuids: list[str] = Field(default_factory=list)


class HeartRequest(BaseModel):
    uuid: str
    hearted: bool


class TrashRequest(BaseModel):
    uuid: str
    trashed: bool


class MeasurementStateOut(BaseModel):
    uuid: str
    abs_path: str | None = None
    hearted: bool = False
    trashed: bool = False
    tags: list[int] = []


class TagOut(BaseModel):
    id: int
    name: str
    # "#rrggbb", or None for the default color.
    color: str | None = None
    # Measurements currently carrying this tag. The delete confirmation needs
    # it, and it comes free from the query that lists the tags.
    count: int = 0


class CreateTagRequest(BaseModel):
    name: str


class RenameTagRequest(BaseModel):
    """Update a tag's name, color, or both; ``color: null`` clears the color."""

    name: str | None = None
    color: str | None = None


class TagMeasurementRequest(BaseModel):
    uuid: str
    tag_id: int
    add: bool = True


class PresetFilter(BaseModel):
    """A filter key and its options."""

    name: str
    options: Any = None


class FilterPresetOut(BaseModel):
    id: int
    name: str
    filters: list[PresetFilter]
    updatedAt: datetime


class CreateFilterPresetRequest(BaseModel):
    name: str
    filters: list[PresetFilter]


class UpdateFilterPresetRequest(BaseModel):
    """Fields to rename a preset or replace its filters."""

    name: str | None = None
    filters: list[PresetFilter] | None = None


class PlotSetupOut(BaseModel):
    id: int
    name: str
    setup: dict[str, Any]
    updatedAt: datetime


class CreatePlotSetupRequest(BaseModel):
    name: str
    setup: dict[str, Any]


class UpdatePlotSetupRequest(BaseModel):
    """Optional changes to a plot setup's name or plots."""

    name: str | None = None
    setup: dict[str, Any] | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _na(value) -> str | None:
    """Normalise the ``"N/A"`` sentinel (and blanks) from /load-attrs/ to None."""
    if value is None:
        return None
    s = str(value).strip()
    return None if s in ("", "N/A") else s


def _source_format(path: str) -> str | None:
    disk_path, separator, _fragment = path.partition("#")
    suffix = Path(disk_path).suffix.lower()
    if suffix == ".db":
        return "qcodes"
    if suffix == ".sqlite":
        return "qcodes" if separator else "container"
    return {
        ".zarr": "zarr",
        ".nc": "netcdf",
        ".h5": "hdf5",
        ".hdf5": "hdf5",
        ".csv": "csv",
        ".txt": "csv",
    }.get(suffix)


def _upsert_measurement(
    session: Session,
    path: str,
    attrs: dict | None,
    uuid: str | None,
    origin: str | None,
) -> str | None:
    if uuid is None:
        return None

    meas = session.get(Measurement, uuid)
    if meas is None:
        meas = Measurement(uuid=uuid, uuid_origin=origin or "content")
        session.add(meas)

    meas.abs_path = path
    meas.source_format = _source_format(path)
    meas.cryostat = _na((attrs or {}).get("Cryostat"))
    meas.sample = _na((attrs or {}).get("Sample Name"))
    meas.wafer_id = _na((attrs or {}).get("Wafer ID"))
    meas.device_type = _na((attrs or {}).get("Device Type"))
    meas.experiment = _na((attrs or {}).get("Experiment Name"))
    try:
        meas.metadata_json = json.dumps(attrs) if attrs else None
    except (TypeError, ValueError):
        meas.metadata_json = None
    # Stamp the fingerprint alongside the payload so /load-attrs/ can decide
    # whether the cache is still valid (see get_cached_attrs).
    meas.source_fingerprint = _fingerprint(path) if _is_cacheable(path) else None
    meas.last_opened = _utcnow()
    return uuid


def _lean_attrs(ds) -> dict:
    """Build the cached ``/load-attrs/`` payload, including QCoDeS identity."""
    from .dirtree import build_attrs_payload

    out = build_attrs_payload(ds)
    guid = dict(ds.attrs).get("guid")
    if guid is not None:
        out["guid"] = guid if isinstance(guid, (str, int, float, bool)) else str(guid)
    return out


def _canonical_path(path: str, dataset) -> str:
    """Record a bare path that opened a DataTree's only group under that group."""
    source = str(getattr(dataset, "attrs", {}).get("path") or "")
    return source if "#" not in path and "#dt_path=" in source else path


async def _resolve(
    path: str, attrs: dict | None
) -> tuple[str | None, str | None, dict | None, str]:
    """Resolve dataset identity, loading data only when needed."""
    uuid, origin = await asyncio.to_thread(
        identity_index.resolve, path, attrs, None, load=False
    )
    if uuid:
        return uuid, origin, attrs, path

    # Imported lazily to avoid a module-load cycle with the dirtree router.
    from .dirtree import _load_dataset_for_metadata

    try:
        ds = await _load_dataset_for_metadata(path)
    except Exception:
        logger.debug(
            "library: could not load %s to resolve identity", path, exc_info=True
        )
        return None, None, attrs, path

    try:
        if attrs is None:
            attrs = _lean_attrs(ds)
        path = _canonical_path(path, ds)
        uuid, origin = await asyncio.to_thread(identity_index.resolve, path, attrs, ds)
    finally:
        try:
            ds.close()
        except Exception:
            pass
    return uuid, origin, attrs, path


def library_metadata(dataset_path: Path | str, dataset_uuid: str | None = None) -> dict:
    """Return export metadata, including library state when available."""
    if dataset_uuid is None:
        try:
            dataset_uuid = identity_index.resolve(str(dataset_path))[0]
        except Exception:
            logger.debug("No measurement ID for %s", dataset_path, exc_info=True)
        dataset_uuid = dataset_uuid or Path(dataset_path).stem

    meta: dict = {
        "dataset_uuid": dataset_uuid,
        "dataset_path": str(dataset_path),
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "exported_by": "Qimchi",
    }
    try:
        from sqlmodel import select

        from .db_models import (
            LOCAL_USER_ID,
            Measurement,
            MeasurementState,
            MeasurementTag,
            Tag,
        )
        from .shared.db import session_scope

        with session_scope() as session:
            measurement = session.get(Measurement, dataset_uuid)
            measurement_uuid = dataset_uuid
            meta["measurement_uuid"] = measurement_uuid
            if measurement is not None:
                meta["uuid_origin"] = measurement.uuid_origin
            state = session.get(MeasurementState, (measurement_uuid, LOCAL_USER_ID))
            meta["hearted"] = bool(state.hearted) if state else False
            meta["trashed"] = bool(state.trashed) if state else False
            meta["tags"] = sorted(
                session.exec(
                    select(Tag.name)
                    .join(MeasurementTag, MeasurementTag.tag_id == Tag.id)
                    .where(MeasurementTag.uuid == measurement_uuid)
                ).all()
            )
    except Exception as exc:
        logger.info("Export metadata unavailable for %s: %s", dataset_uuid, exc)
    return meta


# --------------------------------------------------------------------------- #
# Metadata read-through cache
# --------------------------------------------------------------------------- #
# Cache attrs by indexed abs_path and validate them with a stat fingerprint.
# Live and QCoDeS references are excluded because their backing stores change.


# Increment when loader changes require invalidating cached /load-attrs/ payloads.
_ATTRS_CACHE_VERSION = 3


def _fingerprint(path: str) -> str | None:
    """Cheap change signature for a dataset (None if it can't be stat'd)."""
    try:
        # A DataTree group changes only when its container does.
        st = Path(path.partition("#dt_path=")[0]).stat()
    except OSError:
        return None
    return f"{st.st_mtime_ns}:{st.st_size}:v{_ATTRS_CACHE_VERSION}"


def _is_cacheable(path: str) -> bool:
    # ``memory://`` sources are live and can change over time. A ``#run_id=``
    # reference, however, points to a fixed run inside a QCoDeS database. Since
    # the database mtime changes whenever any run is added, using it in the
    # fingerprint would invalidate the cache even when this particular run has
    # not changed.
    return not path.startswith("memory://") and "#run_id=" not in path


def _read_cached_attrs(path: str) -> dict | None:
    fingerprint = _fingerprint(path)
    if fingerprint is None:
        return None
    with session_scope() as session:
        # A path may have held several measurements; use the most recent one.
        row = session.exec(
            select(Measurement)
            .where(Measurement.abs_path == path)
            .order_by(Measurement.last_opened.desc())
        ).first()
        if row is None or not row.metadata_json:
            return None
        if row.source_fingerprint != fingerprint:
            return None  # dataset changed on disk -> reload
        try:
            cached = json.loads(row.metadata_json)
        except (TypeError, ValueError):
            return None
        # Rebuild cached payloads that lack the current dimension fields.
        if not isinstance(cached, dict) or "unlabelled_dimensions" not in cached:
            return None
        # Rebuild Quantify entries cached before Qimchi read the start time from the TUID.
        if cached.get("Timestamp") in (None, "N/A") and isinstance(
            cached.get("tuid"), str
        ):
            if measurement_start({"tuid": cached["tuid"]}) is not None:
                return None
        return cached


def _write_cached_attrs(
    path: str, attrs: dict, uuid: str | None, origin: str | None
) -> None:
    """Upsert the measurement row that stores cached attrs."""
    if uuid is None:
        return  # unidentifiable dataset; nothing to key the cache on
    with session_scope() as session:
        _upsert_measurement(session, path, attrs, uuid, origin)


async def get_cached_attrs(path: str) -> dict | None:
    """Return cached ``/load-attrs/`` payload for ``path``, or None."""
    if not _is_cacheable(path):
        return None
    try:
        return await asyncio.to_thread(_read_cached_attrs, path)
    except Exception:
        logger.debug("library: metadata cache read failed for %s", path, exc_info=True)
        return None


async def store_cached_attrs(path: str, attrs: dict, dataset=None) -> None:
    """Cache attrs and register the measurement without failing metadata loads."""
    if not attrs:
        return
    path = _canonical_path(path, dataset)
    try:
        # Register on first open so caching does not depend on hearting or tagging.
        uuid, origin = await asyncio.to_thread(
            identity_index.resolve, path, attrs, dataset
        )
        await asyncio.to_thread(_write_cached_attrs, path, attrs, uuid, origin)
    except Exception:
        logger.debug("library: metadata cache write failed for %s", path, exc_info=True)


def _get_state_row(session: Session, uuid: str) -> MeasurementState:
    state = session.get(MeasurementState, (uuid, LOCAL_USER_ID))
    if state is None:
        state = MeasurementState(uuid=uuid, user_id=LOCAL_USER_ID)
        session.add(state)
    return state


def _register(
    path: str, attrs: dict | None, uuid: str | None, origin: str | None
) -> StateOut:
    with session_scope() as session:
        uuid = _upsert_measurement(session, path, attrs, uuid, origin)
        if uuid is None:
            return StateOut()
        state = session.get(MeasurementState, (uuid, LOCAL_USER_ID))
        return StateOut(
            uuid=uuid,
            hearted=bool(state.hearted) if state else False,
            trashed=bool(state.trashed) if state else False,
        )


def _qcodes_folder_uuid(path: str) -> str | None:
    """Return the stable UUID of a QCoDeS database or date group."""
    disk, _, fragment = path.partition("#")
    if Path(disk).suffix.lower() not in {".db", ".sqlite"}:
        return None
    if fragment and not fragment.startswith("date="):
        return None
    first_guid = file_keys.qcodes_first_guid(disk)
    if not first_guid:
        return None
    return qcodes_database_uuid(first_guid, fragment.removeprefix("date=") or None)


def _register_folder(path: str) -> StateOut:
    # Explorer treats QCoDeS databases and date groups as folders.
    if not Path(path.partition("#")[0]).exists():
        raise HTTPException(status_code=404, detail=f"No folder at {path}")
    database_uuid = _qcodes_folder_uuid(path)
    uuid = database_uuid or folder_uuid(path)
    with session_scope() as session:
        folder = session.get(Measurement, uuid)
        if folder is None:
            folder = Measurement(
                uuid=uuid, uuid_origin="qcodes-db" if database_uuid else "folder-path"
            )
            session.add(folder)
            if database_uuid:
                # Hearts given before databases were named after their first run.
                session.flush()
                identity_index.adopt_annotations(
                    session, folder_uuid(path), database_uuid
                )
        folder.abs_path = path
        folder.source_format = "folder"
        folder.last_opened = _utcnow()
        state = session.get(MeasurementState, (uuid, LOCAL_USER_ID))
        return StateOut(
            uuid=uuid,
            hearted=bool(state.hearted) if state else False,
            trashed=bool(state.trashed) if state else False,
        )


def _set_heart(uuid: str, hearted: bool) -> StateOut:
    with session_scope() as session:
        if session.get(Measurement, uuid) is None:
            raise HTTPException(status_code=404, detail=f"Unknown measurement {uuid}")
        state = _get_state_row(session, uuid)
        state.hearted = hearted
        state.updated_at = _utcnow()
        return StateOut(uuid=uuid, hearted=hearted, trashed=bool(state.trashed))


def _qcodes_folder_runs(folder_path: str) -> list[str]:
    """Return run GUIDs from a QCoDeS database or date group."""
    from .data_loader import list_qcodes_runs
    from .dirtree import qcodes_run_day

    db_path, _, fragment = folder_path.partition("#")
    if Path(db_path).suffix.lower() not in {".db", ".sqlite"}:
        return []
    if fragment and not fragment.startswith("date="):
        return []
    day = fragment.removeprefix("date=") if fragment else None
    try:
        runs = list_qcodes_runs(db_path)
    except Exception:
        logger.warning("library: could not list the runs in %s", db_path, exc_info=True)
        return []
    return [
        run["guid"]
        for run in runs
        if run.get("guid")
        and (day is None or qcodes_run_day(run["run_timestamp"]) == day)
    ]


def _qcodes_date_folder_runs(folder_path: str) -> list[str]:
    """Return run references for a QCoDeS date group."""
    from .data_loader import list_qcodes_runs
    from .dirtree import qcodes_run_day

    db_path, _, fragment = folder_path.partition("#")
    day = fragment.removeprefix("date=")
    try:
        runs = list_qcodes_runs(db_path)
    except Exception:
        return []
    return [
        f"{db_path}#run_id={run['run_id']}"
        for run in runs
        if qcodes_run_day(run["run_timestamp"]) == day
    ]


def _uuids_with_key_below(session: Session, prefix: str, separator: str) -> set[str]:
    from .db_models import MeasurementKey

    return set(
        session.exec(
            select(MeasurementKey.uuid).where(
                or_(
                    MeasurementKey.key == prefix,
                    MeasurementKey.key.startswith(
                        f"{prefix}{separator}", autoescape=True
                    ),
                )
            )
        ).all()
    )


def _measurements_below(session: Session, base: str) -> set[str]:
    """Return measurement UUIDs currently found below a folder."""
    from .db_models import DatasetScanCache

    store, separator, group = base.partition("#dt_group=")
    if separator:
        # A DataTree group holds the file's groups below it.
        key = session.exec(
            select(DatasetScanCache.file_key).where(DatasetScanCache.abs_path == store)
        ).first()
        if not key:
            return set()
        return _uuids_with_key_below(
            session, identity_index.dataset_key(key, group), "/"
        )
    if "#" in base:
        return set()
    keys = session.exec(
        select(DatasetScanCache.file_key).where(
            or_(
                DatasetScanCache.abs_path.startswith(f"{base}/", autoescape=True),
                DatasetScanCache.abs_path.startswith(f"{base}\\", autoescape=True),
            ),
            DatasetScanCache.file_key.is_not(None),
        )
    ).all()
    found: set[str] = set()
    for key in keys:
        found |= _uuids_with_key_below(session, key, "#")
    return found


def _unheart_folder_descendants(session: Session, folder_path: str) -> list[tuple]:
    """Clear the hearts of everything in a folder; return their UUIDs and paths."""
    base = folder_path.rstrip("/\\")
    uuids = _measurements_below(session, base) | set(_qcodes_folder_runs(base))
    # Measurements in files not scanned since Qimchi started reading file keys.
    store, separator, group = base.partition("#dt_group=")
    exact: list[str] = []
    if separator:
        exact.append(f"{store}#dt_path={group}")
        prefixes = [f"{store}#dt_path={group}/"]
    elif "#date=" in base:
        prefixes = []
        exact = _qcodes_date_folder_runs(base)
    elif "#" in base:
        prefixes = []
    else:
        prefixes = [f"{base}/", f"{base}\\", f"{base}#"]
    if prefixes or exact:
        uuids.update(
            session.exec(
                select(Measurement.uuid).where(
                    or_(
                        *(
                            Measurement.abs_path.startswith(prefix, autoescape=True)
                            for prefix in prefixes
                        ),
                        Measurement.abs_path.in_(exact),
                    )
                )
            ).all()
        )
    if not uuids:
        return []
    hearted = session.exec(
        select(MeasurementState.uuid, Measurement.abs_path)
        .join(Measurement, Measurement.uuid == MeasurementState.uuid, isouter=True)
        .where(
            MeasurementState.user_id == LOCAL_USER_ID,
            MeasurementState.hearted == True,  # noqa: E712
            MeasurementState.uuid.in_(uuids),
        )
    ).all()
    if not hearted:
        return []
    session.execute(
        update(MeasurementState)
        .where(
            MeasurementState.user_id == LOCAL_USER_ID,
            MeasurementState.uuid.in_([uuid for uuid, _ in hearted]),
        )
        .values(hearted=False, updated_at=_utcnow())
    )
    return list(hearted)


def _set_trash(uuid: str, trashed: bool) -> StateOut:
    with session_scope() as session:
        measurement = session.get(Measurement, uuid)
        if measurement is None:
            raise HTTPException(status_code=404, detail=f"Unknown measurement {uuid}")
        state = _get_state_row(session, uuid)
        state.trashed = trashed
        unhearted: list[tuple] = []
        if trashed:
            state.hearted = False
            if measurement.source_format == "folder" and measurement.abs_path:
                unhearted = _unheart_folder_descendants(session, measurement.abs_path)
        state.updated_at = _utcnow()
        return StateOut(
            uuid=uuid,
            hearted=bool(state.hearted),
            trashed=trashed,
            unhearted_paths=[path for _uuid, path in unhearted if path],
            unhearted_uuids=[uuid for uuid, _path in unhearted],
        )


def _list_states() -> list[MeasurementStateOut]:
    """All measurements that are hearted/trashed OR tagged, for DirTree filters."""
    with session_scope() as session:
        # uuid -> [tag_id] (this user's tags only)
        tag_rows = session.exec(
            select(MeasurementTag.uuid, MeasurementTag.tag_id)
            .join(Tag, Tag.id == MeasurementTag.tag_id)
            .where(Tag.user_id == LOCAL_USER_ID)
        ).all()
        tags_by_uuid: dict[str, list[int]] = {}
        for uuid, tag_id in tag_rows:
            tags_by_uuid.setdefault(uuid, []).append(tag_id)

        state_rows = session.exec(
            select(MeasurementState).where(
                MeasurementState.user_id == LOCAL_USER_ID,
                (MeasurementState.hearted == True)  # noqa: E712
                | (MeasurementState.trashed == True),  # noqa: E712
            )
        ).all()
        state_by_uuid = {st.uuid: st for st in state_rows}

        relevant = set(tags_by_uuid) | set(state_by_uuid)
        if not relevant:
            return []
        meas_by_uuid = {
            m.uuid: m
            for m in session.exec(
                select(Measurement).where(Measurement.uuid.in_(relevant))
            ).all()
        }

        out: list[MeasurementStateOut] = []
        for uuid in relevant:
            st = state_by_uuid.get(uuid)
            meas = meas_by_uuid.get(uuid)
            out.append(
                MeasurementStateOut(
                    uuid=uuid,
                    abs_path=meas.abs_path if meas else None,
                    hearted=bool(st.hearted) if st else False,
                    trashed=bool(st.trashed) if st else False,
                    tags=sorted(tags_by_uuid.get(uuid, [])),
                )
            )
        return out


def _list_tags() -> list[TagOut]:
    with session_scope() as session:
        rows = session.exec(
            select(Tag).where(Tag.user_id == LOCAL_USER_ID).order_by(Tag.name)
        ).all()
        counts: dict[int, int] = {}
        for tag_id, count in session.exec(
            select(MeasurementTag.tag_id, func.count()).group_by(MeasurementTag.tag_id)
        ).all():
            counts[tag_id] = int(count)
        return [
            TagOut(id=t.id, name=t.name, color=t.color, count=counts.get(t.id, 0))
            for t in rows
        ]


def _rename_tag(tag_id: int, name: str) -> TagOut:
    """Rename a tag without changing its measurement assignments."""
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Tag name cannot be empty")
    with session_scope() as session:
        tag = session.get(Tag, tag_id)
        if tag is None or tag.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown tag")
        clash = session.exec(
            select(Tag).where(
                Tag.user_id == LOCAL_USER_ID,
                Tag.name == name,
                Tag.id != tag_id,
            )
        ).first()
        if clash is not None:
            raise HTTPException(
                status_code=409, detail=f"A tag named {name!r} already exists"
            )
        tag.name = name
        session.add(tag)
        count = len(
            session.exec(
                select(MeasurementTag).where(MeasurementTag.tag_id == tag_id)
            ).all()
        )
        return TagOut(id=tag.id, name=tag.name, color=tag.color, count=count)


_TAG_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _set_tag_color(tag_id: int, color: str | None) -> TagOut:
    """Set a tag color, or pass ``None`` to clear it."""
    if color is not None and not _TAG_COLOR.match(color):
        raise HTTPException(status_code=400, detail="Use a hex color such as #3b82f6")
    with session_scope() as session:
        tag = session.get(Tag, tag_id)
        if tag is None or tag.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown tag")
        tag.color = color.lower() if color else None
        session.add(tag)
        count = len(
            session.exec(
                select(MeasurementTag).where(MeasurementTag.tag_id == tag_id)
            ).all()
        )
        return TagOut(id=tag.id, name=tag.name, color=tag.color, count=count)


def _create_tag(name: str) -> TagOut:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Tag name cannot be empty")
    with session_scope() as session:
        existing = session.exec(
            select(Tag).where(Tag.user_id == LOCAL_USER_ID, Tag.name == name)
        ).first()
        if existing is not None:
            return TagOut(id=existing.id, name=existing.name, color=existing.color)
        tag = Tag(user_id=LOCAL_USER_ID, name=name)
        session.add(tag)
        session.flush()  # populate tag.id before the session closes
        return TagOut(id=tag.id, name=tag.name)


def _delete_tag(tag_id: int) -> None:
    with session_scope() as session:
        tag = session.get(Tag, tag_id)
        if tag is None or tag.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown tag")
        # Remove associations first (no FK cascade on the plain uuid column).
        for mt in session.exec(
            select(MeasurementTag).where(MeasurementTag.tag_id == tag_id)
        ).all():
            session.delete(mt)
        session.delete(tag)


def _set_measurement_tag(uuid: str, tag_id: int, add: bool) -> list[int]:
    with session_scope() as session:
        tag = session.get(Tag, tag_id)
        if tag is None or tag.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown tag")
        link = session.get(MeasurementTag, (uuid, tag_id))
        if add and link is None:
            session.add(MeasurementTag(uuid=uuid, tag_id=tag_id))
        elif not add and link is not None:
            session.delete(link)
        # Autoflush makes this query reflect the pending add/delete.
        rows = session.exec(
            select(MeasurementTag.tag_id)
            .join(Tag, Tag.id == MeasurementTag.tag_id)
            .where(MeasurementTag.uuid == uuid, Tag.user_id == LOCAL_USER_ID)
        ).all()
        return sorted(set(rows))


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
def _preset_out(preset: FilterPreset) -> FilterPresetOut:
    return FilterPresetOut(
        id=preset.id,
        name=preset.name,
        filters=json.loads(preset.filters_json or "[]"),
        updatedAt=preset.updated_at,
    )


def _unique_name(
    model: type[FilterPreset] | type[PlotSetup],
    noun: str,
    name: str,
    session: Session,
    exclude_id: int | None = None,
) -> str:
    """Trim a name and reject empty or duplicate values for this user."""
    name = name.strip()
    if not name:
        raise HTTPException(
            status_code=400, detail=f"{noun.capitalize()} name cannot be empty"
        )
    query = select(model).where(model.user_id == LOCAL_USER_ID, model.name == name)
    if exclude_id is not None:
        query = query.where(model.id != exclude_id)
    if session.exec(query).first() is not None:
        raise HTTPException(
            status_code=409, detail=f"A {noun} named {name!r} already exists"
        )
    return name


def _filters_json(filters: list[PresetFilter]) -> str:
    if not filters:
        raise HTTPException(
            status_code=400, detail="A preset needs at least one filter"
        )
    return json.dumps([f.model_dump() for f in filters])


def _list_filter_presets() -> list[FilterPresetOut]:
    with session_scope() as session:
        rows = session.exec(
            select(FilterPreset)
            .where(FilterPreset.user_id == LOCAL_USER_ID)
            .order_by(FilterPreset.name)
        ).all()
        return [_preset_out(row) for row in rows]


def _create_filter_preset(req: CreateFilterPresetRequest) -> FilterPresetOut:
    with session_scope() as session:
        preset = FilterPreset(
            user_id=LOCAL_USER_ID,
            name=_unique_name(FilterPreset, "preset", req.name, session),
            filters_json=_filters_json(req.filters),
        )
        session.add(preset)
        session.flush()
        return _preset_out(preset)


def _update_filter_preset(
    preset_id: int, req: UpdateFilterPresetRequest
) -> FilterPresetOut:
    with session_scope() as session:
        preset = session.get(FilterPreset, preset_id)
        if preset is None or preset.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown preset")
        if req.name is not None:
            preset.name = _unique_name(
                FilterPreset, "preset", req.name, session, exclude_id=preset_id
            )
        if req.filters is not None:
            preset.filters_json = _filters_json(req.filters)
        preset.updated_at = _utcnow()
        session.add(preset)
        session.flush()
        return _preset_out(preset)


def _delete_filter_preset(preset_id: int) -> None:
    with session_scope() as session:
        preset = session.get(FilterPreset, preset_id)
        if preset is None or preset.user_id != LOCAL_USER_ID:
            raise HTTPException(status_code=404, detail="Unknown preset")
        session.delete(preset)


def _plot_setup_out(row: PlotSetup) -> PlotSetupOut:
    return PlotSetupOut(
        id=row.id,
        name=row.name,
        setup=json.loads(row.setup_json or "{}"),
        updatedAt=row.updated_at,
    )


def _setup_json(setup: dict[str, Any]) -> str:
    """Validate the plot setup envelope and serialize it."""
    plots = setup.get("plots")
    if setup.get("qimchi") != "plot-setup" or not isinstance(plots, list):
        raise HTTPException(status_code=400, detail="This is not a plot setup")
    if not plots:
        raise HTTPException(
            status_code=400, detail="A plot setup needs at least one plot"
        )
    return json.dumps(setup)


def _owned_plot_setup(session: Session, setup_id: int) -> PlotSetup:
    row = session.get(PlotSetup, setup_id)
    if row is None or row.user_id != LOCAL_USER_ID:
        raise HTTPException(status_code=404, detail="Unknown plot setup")
    return row


def _list_plot_setups() -> list[PlotSetupOut]:
    with session_scope() as session:
        rows = session.exec(
            select(PlotSetup)
            .where(PlotSetup.user_id == LOCAL_USER_ID)
            .order_by(PlotSetup.name)
        ).all()
        return [_plot_setup_out(row) for row in rows]


def _create_plot_setup(req: CreatePlotSetupRequest) -> PlotSetupOut:
    with session_scope() as session:
        row = PlotSetup(
            user_id=LOCAL_USER_ID,
            name=_unique_name(PlotSetup, "plot setup", req.name, session),
            setup_json=_setup_json(req.setup),
        )
        session.add(row)
        session.flush()
        return _plot_setup_out(row)


def _update_plot_setup(setup_id: int, req: UpdatePlotSetupRequest) -> PlotSetupOut:
    with session_scope() as session:
        row = _owned_plot_setup(session, setup_id)
        if req.name is not None:
            row.name = _unique_name(
                PlotSetup, "plot setup", req.name, session, exclude_id=setup_id
            )
        if req.setup is not None:
            row.setup_json = _setup_json(req.setup)
        row.updated_at = _utcnow()
        session.add(row)
        session.flush()
        return _plot_setup_out(row)


def _delete_plot_setup(setup_id: int) -> None:
    with session_scope() as session:
        session.delete(_owned_plot_setup(session, setup_id))


@router.post("/register", response_model=StateOut)
async def register(req: RegisterRequest) -> StateOut:
    """Register a measurement and return its heart and trash state."""
    try:
        if req.folder:
            return await asyncio.to_thread(_register_folder, req.path)
        uuid, origin, attrs, path = await _resolve(req.path, req.attrs)
        return await asyncio.to_thread(_register, path, attrs, uuid, origin)
    except HTTPException:
        raise
    except Exception:
        logger.exception("library.register failed for %s", req.path)
        raise HTTPException(status_code=500, detail="Failed to register measurement")


@router.post("/heart", response_model=StateOut)
async def heart(req: HeartRequest) -> StateOut:
    return await asyncio.to_thread(_set_heart, req.uuid, req.hearted)


@router.post("/trash", response_model=StateOut)
async def trash(req: TrashRequest) -> StateOut:
    return await asyncio.to_thread(_set_trash, req.uuid, req.trashed)


@router.get("/states", response_model=list[MeasurementStateOut])
async def states() -> list[MeasurementStateOut]:
    """All hearted/trashed/tagged measurements for the current user (DirTree filters)."""
    return await asyncio.to_thread(_list_states)


@router.get("/tags", response_model=list[TagOut])
async def list_tags() -> list[TagOut]:
    return await asyncio.to_thread(_list_tags)


@router.post("/tags", response_model=TagOut)
async def create_tag(req: CreateTagRequest) -> TagOut:
    return await asyncio.to_thread(_create_tag, req.name)


@router.patch("/tags/{tag_id}", response_model=TagOut)
async def rename_tag(tag_id: int, req: RenameTagRequest) -> TagOut:
    """Update a tag's name, color, or both."""
    if req.name is None and "color" not in req.model_fields_set:
        raise HTTPException(status_code=400, detail="Nothing to change")
    out = None
    if req.name is not None:
        out = await asyncio.to_thread(_rename_tag, tag_id, req.name)
    if "color" in req.model_fields_set:
        out = await asyncio.to_thread(_set_tag_color, tag_id, req.color)
    return out


@router.delete("/tags/{tag_id}")
async def delete_tag(tag_id: int) -> dict:
    await asyncio.to_thread(_delete_tag, tag_id)
    return {"deleted": tag_id}


@router.post("/tag", response_model=list[int])
async def tag_measurement(req: TagMeasurementRequest) -> list[int]:
    """Add/remove a tag on a measurement; returns the measurement's tag ids."""
    return await asyncio.to_thread(_set_measurement_tag, req.uuid, req.tag_id, req.add)


@router.get("/filter-presets", response_model=list[FilterPresetOut])
async def list_filter_presets() -> list[FilterPresetOut]:
    return await asyncio.to_thread(_list_filter_presets)


@router.post("/filter-presets", response_model=FilterPresetOut)
async def create_filter_preset(req: CreateFilterPresetRequest) -> FilterPresetOut:
    return await asyncio.to_thread(_create_filter_preset, req)


@router.patch("/filter-presets/{preset_id}", response_model=FilterPresetOut)
async def update_filter_preset(
    preset_id: int, req: UpdateFilterPresetRequest
) -> FilterPresetOut:
    return await asyncio.to_thread(_update_filter_preset, preset_id, req)


@router.delete("/filter-presets/{preset_id}")
async def delete_filter_preset(preset_id: int) -> dict:
    await asyncio.to_thread(_delete_filter_preset, preset_id)
    return {"deleted": preset_id}


@router.get("/plot-setups", response_model=list[PlotSetupOut])
async def list_plot_setups() -> list[PlotSetupOut]:
    return await asyncio.to_thread(_list_plot_setups)


@router.post("/plot-setups", response_model=PlotSetupOut)
async def create_plot_setup(req: CreatePlotSetupRequest) -> PlotSetupOut:
    return await asyncio.to_thread(_create_plot_setup, req)


@router.patch("/plot-setups/{setup_id}", response_model=PlotSetupOut)
async def update_plot_setup(setup_id: int, req: UpdatePlotSetupRequest) -> PlotSetupOut:
    return await asyncio.to_thread(_update_plot_setup, setup_id, req)


@router.delete("/plot-setups/{setup_id}")
async def delete_plot_setup(setup_id: int) -> dict:
    await asyncio.to_thread(_delete_plot_setup, setup_id)
    return {"deleted": setup_id}
