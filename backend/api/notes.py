"""
FastAPI endpoints for loading and saving measurement and sample notes.

Measurement notes are stored by UUID (see ``identity_index.py``), so they
survive file renames and moves. The adjacent ``.md`` sidecar is a copy.

"""

import asyncio
import functools
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import select

from . import identity_index

# Local imports
from .data_loader import (
    _detect_filesystem_format,
    extract_measurement_id,
    is_memory_reference,
    load_xarray_dataset,
    resolve_to_disk_path,
)
from .db_models import LOCAL_USER_ID, Measurement, Note, _utcnow
from .logger import logger
from .models import NotesData, PathData
from .shared import file_keys
from .shared.db import require_db, session_scope
from .shared.identity import folder_uuid, qcodes_database_uuid

# Notes are DB-backed, so both endpoints are guarded. Loading must 503 rather
# than return empty on a DB failure: an empty editor reads as "my notes are
# gone", inviting the user to retype them into a save that will also fail.
router = APIRouter(dependencies=[Depends(require_db)])

# Measurement notes are DB-backed (source of truth). When enabled (default), a
# ``.md`` sidecar mirror is also written and the pooled sample rollup is kept in
# sync -- this preserves the existing file-based workflow. Disable to run
# DB-only (e.g. for datasets with no writable sidecar location).
_MD_EXPORT_ENABLED = os.getenv("QIMCHI_NOTES_MD_EXPORT", "true").lower() in (
    "1",
    "true",
    "yes",
)

# Notes are read, changed and written back from worker threads.
_notes_lock = threading.RLock()


def _one_at_a_time(func):
    @functools.wraps(func)
    def locked(*args, **kwargs):
        with _notes_lock:
            return func(*args, **kwargs)

    return locked


def _parse_iso(ts: str | None) -> datetime:
    """Best-effort parse of an ISO timestamp string, defaulting to now (UTC)."""
    if ts:
        try:
            return datetime.fromisoformat(ts)
        except ValueError:
            pass
    return _utcnow()


def _db_get_note(uuid: str, run_id: int = 0) -> Tuple[str, datetime] | None:
    """Return (body, updated_at) for a measurement note, or None if absent."""
    with session_scope() as session:
        note = session.get(Note, (uuid, LOCAL_USER_ID, run_id))
        if note is None:
            return None
        return note.body, note.updated_at


def _db_get_qcodes_rollup(db_path: str) -> Tuple[str, datetime | None]:
    """Build the overall QCoDeS view from the current notes for every run."""
    run_ids = {
        guid: run_id for run_id, guid in file_keys.qcodes_run_guids(db_path).items()
    }
    with session_scope() as session:
        run_notes = session.exec(
            select(Note.uuid, Note.body, Note.updated_at).where(
                Note.uuid.in_(list(run_ids)),
                Note.user_id == LOCAL_USER_ID,
                Note.run_id == 0,
            )
        ).all()

    entries: list[str] = []
    latest: datetime | None = None
    for run_id, note_body, updated_at in sorted(
        (run_ids[guid], body, updated) for guid, body, updated in run_notes
    ):
        body = (note_body or "").rstrip()
        if not body:
            continue
        timestamp = updated_at
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        stamp = timestamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        entries.append(f"## Run {run_id}\n_Last saved: {stamp} UTC_\n\n{body}")
        if latest is None or updated_at > latest:
            latest = updated_at

    return "\n\n---\n\n".join(entries), latest


def _db_upsert_note(
    uuid: str, body: str, when: datetime | None = None, run_id: int = 0
) -> datetime:
    """Insert or update a measurement note; returns the stored timestamp."""
    ts = when or _utcnow()
    statement = sqlite_insert(Note).values(
        uuid=uuid,
        user_id=LOCAL_USER_ID,
        run_id=run_id,
        body=body,
        updated_at=ts,
    )
    statement = statement.on_conflict_do_update(
        index_elements=["uuid", "user_id", "run_id"],
        set_={"body": body, "updated_at": ts},
    )
    with session_scope() as session:
        session.exec(statement)
    return ts


def _is_qcodes_database(path_ref: str) -> bool:
    """Return whether a note targets a QCoDeS database rather than a run."""
    return _is_qcodes_reference(path_ref) and "#" not in path_ref


def _qcodes_database_note_uuid(db_path: str) -> str:
    first_guid = file_keys.qcodes_first_guid(db_path)
    return qcodes_database_uuid(first_guid) if first_guid else folder_uuid(db_path)


def _note_db_identity(
    path_ref: str, uuid: str | None = None, run_id: int | None = None
) -> tuple[str, int]:
    """
    Return a measurement note key as its UUID and run 0.

    ``uuid`` is ignored: the measurement is found from ``path_ref``.

    """
    path_ref = path_ref.strip()
    if _is_qcodes_reference(path_ref):
        match = re.search(r"(?:^|&)run_id=(\d+)(?:&|$)", path_ref.partition("#")[2])
        path_run_id = int(match.group(1)) if match else None
        if run_id is not None and path_run_id is not None and run_id != path_run_id:
            raise HTTPException(
                status_code=400,
                detail="QCoDeS note run_id does not match the dataset path",
            )
        if _is_qcodes_database(path_ref):
            return _qcodes_database_note_uuid(path_ref), 0
    resolved, _origin = identity_index.resolve(path_ref)
    if resolved:
        return resolved, 0
    # Keep notes for unreadable files under a path-based fallback key.
    return f"path:{path_ref.replace(chr(92), '/')}", 0


def _legacy_note_keys(path_ref: str) -> list[tuple[str, int]]:
    """Return keys used before notes were stored by measurement UUID."""
    path_ref = path_ref.strip()
    if is_memory_reference(path_ref):
        measurement_id = extract_measurement_id(path_ref)
        return [(measurement_id, 0)] if measurement_id else []
    disk, _, fragment = path_ref.partition("#")
    if _is_qcodes_reference(path_ref):
        with session_scope() as session:
            database_uuid = session.exec(
                select(Measurement.uuid).where(
                    Measurement.abs_path == str(Path(disk)),
                    Measurement.uuid_origin == "qimchi-qcodes-db",
                )
            ).first()
        if not database_uuid:
            return []
        run = fragment.removeprefix("run_id=")
        return [(database_uuid, int(run) if run.isdigit() else 0)]
    store, group = _split_datatree_group(Path(path_ref))
    return [(f"{store.stem}#{group}" if group is not None else Path(path_ref).stem, 0)]


def _adopt_legacy_note(note_uuid: str, path_ref: str) -> None:
    """
    Copy an unclaimed legacy note to the first matching measurement opened.

    """
    if _db_get_note(note_uuid) is not None:
        return
    for key, run_id in _legacy_note_keys(path_ref):
        with session_scope() as session:
            legacy = session.get(Note, (f"legacy:{key}", LOCAL_USER_ID, run_id))
            if legacy is None:
                continue
            session.add(
                Note(
                    uuid=note_uuid,
                    user_id=LOCAL_USER_ID,
                    run_id=0,
                    body=legacy.body,
                    updated_at=legacy.updated_at,
                )
            )
            session.add(
                Note(
                    uuid=f"legacy-copied:{key}",
                    user_id=LOCAL_USER_ID,
                    run_id=run_id,
                    body=legacy.body,
                    updated_at=legacy.updated_at,
                )
            )
            session.delete(legacy)
            logger.info("Notes: moved the note stored as %r to %s", key, note_uuid)
        return


def _resolve_note_path(
    path_ref: str | Path | None, *, required: bool = True
) -> Path | None:
    """Resolve a live reference when notes need its on-disk path."""
    if not path_ref:
        if required:
            raise HTTPException(
                status_code=400,
                detail="Dataset path is required",
            )
        return None

    ref_str = str(path_ref).strip()
    if is_memory_reference(ref_str):
        measurement_id = extract_measurement_id(ref_str)
        if not measurement_id:
            if required:
                raise HTTPException(
                    status_code=400,
                    detail="Memory path must include a measurement id",
                )
            return None
        try:
            resolved_disk = resolve_to_disk_path(ref_str)
            if not resolved_disk or is_memory_reference(str(resolved_disk)):
                if required:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Live dataset path is unavailable for {ref_str}",
                    )
                return None
        except Exception as exc:
            if required:
                raise HTTPException(
                    status_code=404,
                    detail=f"Live dataset path is unavailable: {exc}",
                ) from exc
            logger.debug("No disk path for %s: %s", ref_str, exc)
            return None
        return Path(resolved_disk)
    return Path(path_ref)


def _resolve_sample_dir(
    path: Path | None,
    sample_path: str | None = None,
) -> Path | None:
    """Resolve the sample directory from an explicit sample path or measurement path."""
    if sample_path:
        clean_sample_path = sample_path.strip()
        if is_memory_reference(clean_sample_path):
            if extract_measurement_id(clean_sample_path):
                resolved = _resolve_note_path(clean_sample_path, required=False)
                if resolved is not None and not is_memory_reference(str(resolved)):
                    return _infer_sample_dir_from_measurement_path(resolved)
        else:
            return Path(clean_sample_path)

    if path is not None:
        if is_memory_reference(str(path)):
            resolved = _resolve_note_path(str(path), required=False)
            if resolved is not None and not is_memory_reference(str(resolved)):
                return _infer_sample_dir_from_measurement_path(resolved)
        else:
            return _infer_sample_dir_from_measurement_path(path)

    return None


def _is_qcodes_reference(path: str) -> bool:
    """Return whether a note target is a QCoDeS database or one of its runs."""
    disk_path = path.split("#", 1)[0]
    return Path(disk_path).suffix.lower() in {".db", ".sqlite"}


FRONTMATTER_TEMPLATE = '---\nLast Saved: "{timestamp}"\nFilename: "{filename}"\n\n---\n'


def _parse_frontmatter(text: str):
    """
    Parse a frontmatter block from the top of a markdown file.

    Args:
        text (str): Full text of the markdown file.

    Returns:
        Tuple[str, Optional[str], Optional[str]]: (body_text, last_saved_str_or_None, filename_or_None)

    """
    if not text:
        return "", None, None

    # Match a frontmatter block starting with --- and ending with ---
    m = re.match(r"^\s*---\s*(.*?)\s*---\s*(.*)$", text, re.DOTALL)
    if not m:
        return text, None, None

    fm = m.group(1)
    rest = m.group(2)

    last_saved = None
    filename = None
    for line in fm.splitlines():
        if line.strip().startswith("Last Saved:"):
            last_saved = line.split("Last Saved:", 1)[1].strip()
            # Strip surrounding quotes if present
            if (last_saved.startswith('"') and last_saved.endswith('"')) or (
                last_saved.startswith("'") and last_saved.endswith("'")
            ):
                last_saved = last_saved[1:-1]
        elif line.strip().startswith("Filename:"):
            filename = line.split("Filename:", 1)[1].strip()
            if (filename.startswith('"') and filename.endswith('"')) or (
                filename.startswith("'") and filename.endswith("'")
            ):
                filename = filename[1:-1]

    return rest, last_saved, filename


def _make_frontmatter(filename: str, when: datetime) -> str:
    """
    Create a frontmatter block with the given filename and timestamp.

    Args:
        filename (str): The filename to include in the frontmatter.
        when (datetime): The timestamp to include in the frontmatter.

    Returns:
        str: The formatted frontmatter string.

    """
    # Use ISO 8601 with timezone for maximum compatibility (e.g. 2025-08-17T14:23:05+00:00)
    ts = when.isoformat()
    return FRONTMATTER_TEMPLATE.format(timestamp=ts, filename=filename)


def _measurement_notes_paths(path: Path) -> Tuple[str, Path, Path]:
    """
    Build measurement notes paths from a .zarr dataset path.

    Returns:
        Tuple[str, Path, Path]: (dataset_uuid, notes_dir, notes_path)

    """
    store, group = _split_datatree_group(path)
    if group is not None:
        # One notes folder per file, as for any dataset, with a note per group.
        notes_dir = store.parent / store.stem
        return group, notes_dir, notes_dir / f"{group}.md"

    dataset_uuid = path.stem
    notes_dir = path.parent / dataset_uuid
    notes_path = notes_dir / f"{dataset_uuid}.md"
    return dataset_uuid, notes_dir, notes_path


def _split_datatree_group(path: Path) -> Tuple[Path, str | None]:
    """Split a ``file#dt_path=/group`` reference into the file and a group name."""
    store, separator, group = str(path).partition("#dt_path=")
    if not separator:
        return path, None
    # Path() turns the group's slashes into backslashes on Windows.
    parts = [part for part in group.replace("\\", "/").split("/") if part]
    return Path(store), "_".join(parts) or "root"


def _infer_sample_dir_from_measurement_path(path: Path) -> Path:
    """
    Infer sample directory from a measurement path with layout:
    .../<sample>/<experiment>/<measurement>.zarr

    """
    path, _ = _split_datatree_group(path)
    if path.parent and path.parent.parent:
        return path.parent.parent
    if path.parent:
        return path.parent
    return path


def _read_dataset_names(path: Path) -> Tuple[str | None, str | None]:
    """
    Read (sample_name, cryostat_name) from dataset metadata when possible.

    """
    try:
        path, _ = _split_datatree_group(path)
        fmt = _detect_filesystem_format(path)
        ds = load_xarray_dataset(path, fmt)
        attrs = ds.attrs if hasattr(ds, "attrs") else {}
        sample_name = attrs.get("Sample Name") or attrs.get("sample_name")
        cryostat_name = attrs.get("Cryostat") or attrs.get("cryostat")
        ds.close()
        return (
            str(sample_name).strip() if sample_name else None,
            str(cryostat_name).strip() if cryostat_name else None,
        )
    except Exception:
        return None, None


def _sample_notes_path(
    path: Path,
    sample_path: str | None = None,
    sample_name: str | None = None,
    cryostat_name: str | None = None,
    sample_dir: Path | None = None,
) -> Tuple[str, Path, Path]:
    """
    Build pooled sample notes path from either a sample folder path or measurement path.

    Args:
        path (Path): Measurement path or sample path fallback.
        sample_path (str | None): Optional explicit sample folder path.
        sample_name (str | None): Optional sample name override.
        cryostat_name (str | None): Optional cryostat name override.
        sample_dir (Path | None): Optional pre-resolved sample directory.

    Returns:
        Tuple[str, Path, Path]: (filename, sample_dir, sample_notes_path)

    """
    if sample_dir is None:
        sample_dir = _resolve_sample_dir(path, sample_path)
    if sample_dir is None:
        sample_dir = _infer_sample_dir_from_measurement_path(path)

    meta_sample_name, meta_cryostat_name = (
        _read_dataset_names(path)
        if not is_memory_reference(str(path))
        else (None, None)
    )
    resolved_sample_name = (
        (sample_name or "").strip()
        or (meta_sample_name or "").strip()
        or sample_dir.name
        or "sample"
    )
    resolved_cryostat_name = (
        (cryostat_name or "").strip()
        or (meta_cryostat_name or "").strip()
        or "cryostat"
    )

    filename = f"{resolved_cryostat_name}_{resolved_sample_name}.md"
    return filename, sample_dir, sample_dir / filename


def _ensure_notes_file(notes_path: Path, filename: str) -> None:
    """
    Ensure a notes file exists and has frontmatter.

    Args:
        notes_path (Path): Notes file path.
        filename (str): Filename value for frontmatter.

    """
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    if not notes_path.exists():
        fm = _make_frontmatter(filename, datetime.now(timezone.utc))
        with open(notes_path, "w", encoding="utf-8") as f:
            f.write(fm)


def _format_sample_rollup_entry(
    when: datetime,
    measurement_path: Path,
    measurement_notes_path: Path,
    measurement_notes_body: str,
) -> str:
    """
    Build a pooled sample notes entry in the required markdown format.

    """
    ts = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    header = (
        f"[{ts}] [Measurement]({measurement_path}) [Notes]({measurement_notes_path})"
    )
    body = (measurement_notes_body or "").rstrip()
    if body:
        return f"{header}\n\n{body}"
    return header


_ROLLOUT_HEADER_RE = re.compile(
    r"^\[(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2})\]\s+"
    r"\[(?P<mtext>[^\]]+)\]\((?P<mpath>[^)]+)\)\s+"
    r"\[(?P<ntext>[^\]]+)\]\((?P<npath>[^)]+)\)\s*$"
)


def _normalize_link_path(path: str) -> str:
    """Normalize path strings for robust comparisons across slash styles."""
    return path.replace("\\", "/").strip().lower()


def _find_last_synced_measurement_body(
    sample_notes_body: str,
    measurement_path: Path,
) -> str | None:
    """
    Return body of the latest pooled entry for this measurement path, if present.

    """
    if not sample_notes_body.strip():
        return None

    target_path = _normalize_link_path(str(measurement_path))
    lines = sample_notes_body.splitlines()

    entries: list[tuple[str, list[str]]] = []
    current_path: str | None = None
    current_body_lines: list[str] = []

    for line in lines:
        m = _ROLLOUT_HEADER_RE.match(line.strip())
        if m:
            if current_path is not None:
                entries.append((current_path, current_body_lines))
            current_path = _normalize_link_path(m.group("mpath"))
            current_body_lines = []
            continue

        if current_path is not None:
            current_body_lines.append(line)

    if current_path is not None:
        entries.append((current_path, current_body_lines))

    for entry_path, body_lines in reversed(entries):
        if entry_path == target_path:
            return "\n".join(body_lines).strip()

    return None


def _compute_incremental_body(prev_body: str | None, new_body: str) -> str:
    """
    Compute incremental body to append from previous -> current measurement note.

    If content is unchanged, returns empty string.
    If current starts with previous, returns only the appended suffix.
    Otherwise, returns full current body as a safe fallback.

    """
    current = (new_body or "").rstrip()
    previous = (prev_body or "").rstrip()

    if not current:
        return ""

    if not previous:
        return current

    if current == previous:
        return ""

    if current.startswith(previous):
        return current[len(previous) :].lstrip("\n")

    return current


def _build_initial_sample_pool_body(sample_dir: Path, when: datetime) -> str:
    """
    Build initial pooled sample body by collecting all existing measurement notes.

    The same initialization timestamp is used for all imported entries.

    """
    entries: list[str] = []

    try:
        measurement_paths = []
        for ext in [
            "*.zarr",
            "*.nc",
            "*.h5",
            "*.hdf5",
            "*.csv",
            "*.txt",
            "*.dat",
            "*.mat",
        ]:
            for p in sample_dir.rglob(ext):
                if ext == "*.zarr" and not p.is_dir():
                    continue
                if ext != "*.zarr" and not p.is_file():
                    continue
                measurement_paths.append(p)
        measurement_paths.sort()
    except Exception:
        measurement_paths = []

    for measurement_path in measurement_paths:
        _, _, measurement_notes_path = _measurement_notes_paths(measurement_path)
        if not measurement_notes_path.exists() or not measurement_notes_path.is_file():
            continue

        try:
            with open(measurement_notes_path, "r", encoding="utf-8") as f:
                measurement_text = f.read()
            body, _, _ = _parse_frontmatter(measurement_text)
            body = (body or "").rstrip()
            if not body:
                continue

            entries.append(
                _format_sample_rollup_entry(
                    when,
                    measurement_path,
                    measurement_notes_path,
                    body,
                )
            )
        except Exception:
            continue

    if not entries:
        return ""

    return "\n\n".join(entries).rstrip() + "\n"


def append_sample_rollup(
    measurement_path: str | Path,
    measurement_notes_body: str,
    when: datetime | None = None,
    sample_path: str | None = None,
    sample_name: str | None = None,
    cryostat_name: str | None = None,
    previous_measurement_notes_body: str | None = None,
) -> Dict[str, str]:
    """
    Append a measurement snapshot to the pooled sample notes file.

    This function rewrites frontmatter on each append so Last Saved remains accurate.

    Args:
        measurement_path (str | Path): Path to the measurement .zarr folder.
        measurement_notes_body (str): Body of measurement notes (without frontmatter).
        when (datetime | None): Optional timestamp override.

    Returns:
        Dict[str, str]: paths for created/updated note files.

    """
    now = when or datetime.now(timezone.utc)
    if is_memory_reference(str(measurement_path)):
        resolved_m = _resolve_note_path(str(measurement_path), required=False)
        if resolved_m is None:
            return {
                "measurement_path": str(measurement_path),
                "measurement_notes_path": "",
                "sample_notes_path": "",
                "dataset_uuid": extract_measurement_id(str(measurement_path)),
                "appended": "false",
            }
        path = resolved_m
    else:
        path = Path(measurement_path)

    dataset_uuid, _, measurement_notes_path = _measurement_notes_paths(path)
    sample_filename, _, sample_notes_path = _sample_notes_path(
        path,
        sample_path=sample_path,
        sample_name=sample_name,
        cryostat_name=cryostat_name,
    )

    # Read without creating: an empty or unchanged note appends nothing, and must
    # not leave an empty pooled file behind. The file is created below, only
    # once there is an entry to write into it.
    existing_body = ""
    if sample_notes_path.is_file():
        with open(sample_notes_path, "r", encoding="utf-8") as f:
            existing_body, _, _ = _parse_frontmatter(f.read())
        existing_body = existing_body or ""

    if previous_measurement_notes_body is not None:
        incremental_body = _compute_incremental_body(
            previous_measurement_notes_body,
            measurement_notes_body,
        )
    else:
        # Fallback for callers that do not provide previous measurement state.
        last_synced_body = _find_last_synced_measurement_body(existing_body, path)
        incremental_body = _compute_incremental_body(
            last_synced_body,
            measurement_notes_body,
        )

    if not incremental_body:
        return {
            "measurement_path": str(path),
            "measurement_notes_path": str(measurement_notes_path),
            "sample_notes_path": str(sample_notes_path),
            "dataset_uuid": dataset_uuid,
            "appended": "false",
        }

    new_entry = _format_sample_rollup_entry(
        now,
        path,
        measurement_notes_path,
        incremental_body,
    )

    existing_body = existing_body.rstrip()
    if existing_body:
        merged_body = f"{existing_body}\n\n{new_entry}\n"
    else:
        merged_body = f"{new_entry}\n"

    sample_frontmatter = _make_frontmatter(sample_filename, now)
    sample_notes_path.parent.mkdir(parents=True, exist_ok=True)
    with open(sample_notes_path, "w", encoding="utf-8") as f:
        f.write(sample_frontmatter + merged_body)

    return {
        "measurement_path": str(path),
        "measurement_notes_path": str(measurement_notes_path),
        "sample_notes_path": str(sample_notes_path),
        "dataset_uuid": dataset_uuid,
        "appended": "true",
    }


@_one_at_a_time
def append_measurement_note(
    measurement_path: Path,
    path_ref: str,
    text: str,
    when: datetime,
    uuid: str | None = None,
    run_id: int | None = None,
) -> Dict:
    """
    Append a block of text to a measurement's note, in the DB and its mirror.

    The DB is the source of truth -- load_notes serves it before any sidecar --
    so appending to the .md alone is invisible once a note exists in the DB.

    Args:
        measurement_path (Path): Measurement path on disk (sidecar location).
        path_ref (str): The dataset reference used for the note's DB identity.
        text (str): Markdown to append.
        when (datetime): Timestamp for the note and its frontmatter.
        uuid (str | None): Registered measurement UUID (required for QCoDeS).
        run_id (int | None): QCoDeS run, when the path does not carry it.

    Returns:
        Dict: ``notes_path`` and the ``sample_rollup`` result (None if not run).

    Raises:
        HTTPException: 400 when the note identity cannot be resolved.

    """
    note_uuid, note_run_id = _note_db_identity(path_ref, uuid, run_id)
    _adopt_legacy_note(note_uuid, path_ref)
    dataset_uuid, notes_dir, notes_path = _measurement_notes_paths(measurement_path)

    prev = _db_get_note(note_uuid, note_run_id)
    if prev is not None:
        previous_body = prev[0].rstrip()
    elif notes_path.is_file():
        # A sidecar the Notes pane has not imported yet: carry it in rather
        # than overwrite it with just the new text.
        with open(notes_path, "r", encoding="utf-8") as f:
            previous_body = (_parse_frontmatter(f.read())[0] or "").rstrip()
    else:
        previous_body = ""

    addition = text.strip()
    body = f"{previous_body}\n\n{addition}\n" if previous_body else f"{addition}\n"
    _db_upsert_note(note_uuid, body, when, note_run_id)

    sample_rollup = None
    if _MD_EXPORT_ENABLED and not _is_qcodes_reference(path_ref):
        try:
            notes_dir.mkdir(parents=True, exist_ok=True)
            with open(notes_path, "w", encoding="utf-8") as f:
                f.write(_make_frontmatter(dataset_uuid, when) + body)
            sample_rollup = append_sample_rollup(
                measurement_path,
                body,
                when,
                previous_measurement_notes_body=previous_body,
            )
        except Exception:
            logger.warning(
                "append_measurement_note | .md mirror/rollup failed (DB save succeeded)",
                exc_info=True,
            )

    return {"notes_path": str(notes_path), "sample_rollup": sample_rollup}


@router.post("/load-notes/")
async def load_notes(path: PathData) -> Dict:
    """
    Load notes for a .zarr file at the given path.

    Args:
        path (PathData): Path to the .zarr dataset directory.

    Returns:
        Dict: Notes for the zarr dataset

    """
    return await asyncio.to_thread(_load_notes, path)


@_one_at_a_time
def _load_notes(path: PathData) -> Dict:
    # NOTE: Measurement notes are stored in: /.../{dataset_uuid}.zarr/../{dataset_uuid}/{dataset_uuid}.md
    # NOTE: Sample notes are stored in sample folder: /.../{sample}/{cryostat}_{sample}.md
    resolved_path = _resolve_note_path(path.path, required=False)

    if path.note_scope == "sample":
        sample_dir = _resolve_sample_dir(resolved_path, path.sample_path)
        if sample_dir is None:
            raise HTTPException(
                status_code=404,
                detail="Live dataset path is unavailable for sample notes",
            )
        filename, sample_dir, notes_path = _sample_notes_path(
            resolved_path or sample_dir,
            sample_dir=sample_dir,
            sample_name=path.sample_name,
            cryostat_name=path.cryostat_name,
        )
        frontmatter_filename = filename
    else:
        sample_dir = None
        if resolved_path is None:
            dataset_uuid = extract_measurement_id(path.path)
            notes_path = None
        else:
            dataset_uuid, _, notes_path = _measurement_notes_paths(resolved_path)
        frontmatter_filename = dataset_uuid
        note_uuid, note_run_id = _note_db_identity(path.path, path.uuid, path.run_id)

    logger.debug(
        f"load_notes | POST scope={path.note_scope} path={resolved_path}, notes_path={notes_path}"
    )

    # Measurement notes are DB-backed, with a one-time read-through import from
    # the legacy .md sidecar (then served from the DB).
    if path.note_scope != "sample":
        try:
            if not _is_qcodes_database(path.path):
                _adopt_legacy_note(note_uuid, path.path)
            if _is_qcodes_database(path.path):
                body, updated = _db_get_qcodes_rollup(path.path.strip())
                return {
                    "notes": body,
                    "last_saved": updated.isoformat() if updated else None,
                    "filename": frontmatter_filename,
                    "note_scope": "measurement",
                }
            db = _db_get_note(note_uuid, note_run_id)
            if db is not None:
                body, updated = db
                return {
                    "notes": body,
                    "last_saved": updated.isoformat(),
                    "filename": frontmatter_filename,
                }
            # Import an existing sidecar once, if present.
            if notes_path is not None and notes_path.is_file():
                with open(notes_path, "r", encoding="utf-8") as f:
                    file_text = f.read()
                body, last_saved, filename = _parse_frontmatter(file_text)
                _db_upsert_note(
                    note_uuid, body or "", _parse_iso(last_saved), note_run_id
                )
                logger.debug(f"load_notes | imported sidecar into DB for {note_uuid}")
                return {
                    "notes": body,
                    "last_saved": last_saved,
                    "filename": filename or frontmatter_filename,
                }
            # No note yet. Nothing is written: opening a measurement must not
            # leave an empty sidecar folder next to it. save_notes creates the
            # sidecar once there is something to put in it.
            return {
                "notes": "",
                "last_saved": None,
                "filename": frontmatter_filename,
                "note_scope": "measurement",
                "notes_path": str(notes_path) if notes_path is not None else None,
            }
        except Exception as e:
            logger.error(f"load_notes | DB error: {str(e)}", exc_info=True)
            return {"notes": "", "error": f"Error loading notes: {str(e)}"}

    try:
        if notes_path.exists() and notes_path.is_file():
            with open(notes_path, "r", encoding="utf-8") as f:
                file_text = f.read()

            body, last_saved, filename = _parse_frontmatter(file_text)

            logger.debug(f"load_notes | Successfully loaded notes from {notes_path}")
            return {"notes": body, "last_saved": last_saved, "filename": filename}

        else:
            # Create a new notes file if it doesn't exist
            logger.debug(
                f"load_notes | No notes file found at {notes_path}, creating new one"
            )
            if path.note_scope == "sample" and sample_dir is not None:
                now = datetime.now(timezone.utc)
                initial_body = _build_initial_sample_pool_body(sample_dir, now)
                notes_path.parent.mkdir(parents=True, exist_ok=True)
                with open(notes_path, "w", encoding="utf-8") as f:
                    f.write(_make_frontmatter(frontmatter_filename, now) + initial_body)
            else:
                _ensure_notes_file(notes_path, frontmatter_filename)
            logger.debug(f"load_notes | Created empty notes file: {notes_path}")

            return {
                "notes": "",
                "last_saved": None,
                "filename": frontmatter_filename,
                "note_scope": path.note_scope,
                "notes_path": str(notes_path),
            }

    except Exception as e:
        logger.error(f"load_notes | Error loading notes: {str(e)}", exc_info=True)
        return {"notes": "", "error": f"Error loading notes: {str(e)}"}


@router.post("/save-notes/")
async def save_notes(data: NotesData) -> Dict:
    """
    Save notes for a .zarr file at the given path.

    Args:
        data (NotesData): Path to the .zarr dataset directory and notes content.

    Returns:
        Dict: Confirmation message

    """
    return await asyncio.to_thread(_save_notes, data)


@_one_at_a_time
def _save_notes(data: NotesData) -> Dict:
    resolved_path = _resolve_note_path(data.path, required=False)

    if data.note_scope == "sample":
        sample_dir = _resolve_sample_dir(resolved_path, data.sample_path)
        if sample_dir is None:
            raise HTTPException(
                status_code=404,
                detail="Live dataset path is unavailable for sample notes",
            )
        filename, notes_dir, notes_path = _sample_notes_path(
            resolved_path or sample_dir,
            sample_dir=sample_dir,
            sample_name=data.sample_name,
            cryostat_name=data.cryostat_name,
        )
        frontmatter_filename = filename
    else:
        if resolved_path is None:
            dataset_uuid = extract_measurement_id(data.path)
            notes_dir = notes_path = None
        else:
            dataset_uuid, notes_dir, notes_path = _measurement_notes_paths(
                resolved_path
            )
        frontmatter_filename = dataset_uuid
        note_uuid, note_run_id = _note_db_identity(data.path, data.uuid, data.run_id)

    logger.debug(
        f"save_notes | POST scope={data.note_scope} path={resolved_path}, notes_path={notes_path}"
    )

    # Measurement notes: DB is the source of truth. The .md mirror + pooled
    # sample rollup are best-effort and only when QIMCHI_NOTES_MD_EXPORT is on.
    if data.note_scope != "sample":
        now = datetime.now(timezone.utc)
        body = data.notes or ""
        has_content = bool(body.strip())
        mirror = (
            _MD_EXPORT_ENABLED
            and resolved_path is not None
            and not _is_qcodes_reference(data.path)
        )
        try:
            if not _is_qcodes_database(data.path):
                _adopt_legacy_note(note_uuid, data.path)
            prev = _db_get_note(note_uuid, note_run_id)
            previous_measurement_body = prev[0].rstrip() if prev else None
            # An empty save only matters when it clears an existing note. With
            # nothing stored, it is a no-op: no row, no sidecar folder.
            if (
                not has_content
                and prev is None
                and (notes_path is None or not notes_path.is_file())
            ):
                return {
                    "message": "Nothing to save.",
                    "path": str(notes_path) if notes_path is not None else None,
                    "last_saved": None,
                    "filename": frontmatter_filename,
                    "note_scope": "measurement",
                    "frontmatter": None,
                    "sample_rollup": None,
                }
            # Clearing writes the empty body rather than deleting the row: with
            # the row gone, load_notes would re-import a surviving .md and bring
            # the cleared note back.
            _db_upsert_note(note_uuid, body, now, note_run_id)
        except Exception as e:
            logger.error(f"save_notes | DB error: {str(e)}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"Error saving notes: {str(e)}")

        frontmatter = _make_frontmatter(dataset_uuid, now)
        sample_rollup = None
        # The sidecar folder is created only for a note with content. Clearing
        # an existing note rewrites its .md in place and never deletes it: the
        # folder also holds exported plot images that the note links to.
        if mirror and (has_content or notes_path.is_file()):
            assert notes_dir is not None
            assert notes_path is not None
            assert resolved_path is not None
            try:
                notes_dir.mkdir(parents=True, exist_ok=True)
                with open(notes_path, "w", encoding="utf-8") as f:
                    f.write(frontmatter + body)
                sample_rollup = append_sample_rollup(
                    resolved_path,
                    body,
                    now,
                    sample_path=data.sample_path,
                    sample_name=data.sample_name,
                    cryostat_name=data.cryostat_name,
                    previous_measurement_notes_body=previous_measurement_body,
                )
            except Exception:
                logger.warning(
                    "save_notes | .md mirror/rollup failed (DB save succeeded)",
                    exc_info=True,
                )

        logger.debug(
            f"save_notes | Saved notes to DB for {note_uuid}, run {note_run_id}"
        )
        return {
            "message": "Notes saved successfully.",
            "path": str(notes_path) if notes_path is not None else None,
            "last_saved": now.isoformat(),
            "filename": frontmatter_filename,
            "note_scope": "measurement",
            "frontmatter": frontmatter,
            "sample_rollup": sample_rollup,
        }

    try:
        # Create the directory if it doesn't exist
        notes_dir.mkdir(parents=True, exist_ok=True)

        previous_measurement_body = None
        if (
            data.note_scope == "measurement"
            and notes_path.exists()
            and notes_path.is_file()
        ):
            with open(notes_path, "r", encoding="utf-8") as f:
                previous_text = f.read()
            previous_measurement_body, _, _ = _parse_frontmatter(previous_text)
            previous_measurement_body = (previous_measurement_body or "").rstrip()

        # Build frontmatter and write the notes
        now = datetime.now(timezone.utc)
        frontmatter = _make_frontmatter(frontmatter_filename, now)
        to_write = frontmatter + (data.notes or "")

        # Debug logging disabled
        # logger.debug(f"save_notes | Writing frontmatter: {frontmatter!r}")
        # logger.debug(f"save_notes | Writing notes length: {len(data.notes or '')}")

        with open(notes_path, "w", encoding="utf-8") as f:
            f.write(to_write)

        sample_rollup = None
        if data.note_scope == "measurement":
            sample_rollup = append_sample_rollup(
                resolved_path,
                data.notes or "",
                now,
                sample_path=data.sample_path,
                sample_name=data.sample_name,
                cryostat_name=data.cryostat_name,
                previous_measurement_notes_body=previous_measurement_body,
            )

        logger.debug(f"save_notes | Successfully saved notes to {notes_path}")
        return {
            "message": "Notes saved successfully.",
            "path": str(notes_path),
            "last_saved": now.isoformat(),
            "filename": frontmatter_filename,
            "note_scope": data.note_scope,
            "frontmatter": frontmatter,
            "sample_rollup": sample_rollup,
        }

    except Exception as e:
        logger.error(f"save_notes | Error saving notes: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Error saving notes: {str(e)}")
