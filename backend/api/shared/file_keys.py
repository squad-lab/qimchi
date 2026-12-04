"""
Identify dataset files without loading them through Xarray.

A file key hashes the parts of a measurement file that identify its contents,
so renaming, moving, or copying the file does not change the key. Zarr keys use
metadata and coordinate values. Other file keys use the file size and sampled
bytes, or the complete contents for small files.

The same pass reads native measurement IDs from the file and its groups. See
``native_id`` for the supported IDs. This module uses only the standard
library, ``h5py``, and ``sqlite3``, so scans and indexing jobs do not need to
load Xarray.

"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

# A single file is hashed whole up to this size, and sampled above it.
_SAMPLE_BYTES = 64 * 1024
# How much of each coordinate's data a Zarr key reads.
_COORDINATE_BYTES = 1024 * 1024

_ZARR_METADATA = ("zarr.json", ".zgroup", ".zattrs", ".zarray", ".zmetadata")
_HDF5_SUFFIXES = {".nc", ".h5", ".hdf5"}

NativeIds = dict[str, tuple[str, str]]


def _clean(value: Any) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if hasattr(value, "tolist") and not isinstance(value, str):
        value = value.tolist()
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
    if value is None or isinstance(value, (list, dict)):
        return None
    text = str(value).strip()
    return None if text in ("", "N/A") else text


def native_id(attrs: dict) -> tuple[str, str] | None:
    """
    Return the native measurement ID in these attributes and its origin.

    Qanary's ``Measurement ID``, QCoDeS' ``guid`` and Quantify's ``tuid``.
    Elicit's ``uuid`` is excluded because Elicit replaces it on every save,
    including after each measurement step.

    """
    measurement_id = _clean(attrs.get("Measurement ID"))
    if measurement_id:
        return measurement_id, "qanary"
    guid = _clean(attrs.get("guid"))
    if guid:
        return guid, "qcodes"
    tuid = _clean(attrs.get("tuid"))
    if tuid:
        return tuid, "quantify"
    return None


def _join(group: str, name: str) -> str:
    return f"{group.rstrip('/')}/{name}"


def _read_json(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            loaded = json.loads(f.read())
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def _hash_files_below(digest, folder: Path, budget: int) -> None:
    """Hash an array folder's data files in a stable order."""
    files: list[Path] = []
    for parent, dirs, names in os.walk(folder):
        dirs.sort()
        files.extend(Path(parent) / name for name in sorted(names))
    for file in files:
        if file.name in _ZARR_METADATA or budget <= 0:
            continue
        try:
            with open(file, "rb") as f:
                chunk = f.read(budget)
        except OSError:
            continue
        budget -= len(chunk)
        digest.update(file.relative_to(folder).as_posix().encode())
        digest.update(chunk)


def _zarr_node(
    digest, folder: Path, root: Path, group: str, inherited: dict, ids: NativeIds
) -> None:
    for name in _ZARR_METADATA:
        meta = folder / name
        try:
            content = meta.read_bytes()
        except OSError:
            continue
        digest.update(meta.relative_to(root).as_posix().encode())
        digest.update(content)

    v3 = _read_json(folder / "zarr.json")
    if v3:
        node_type = v3.get("node_type")
        attrs = v3.get("attributes") or {}
        dims = v3.get("dimension_names") or []
    else:
        node_type = (
            "array"
            if (folder / ".zarray").is_file()
            else "group"
            if (folder / ".zgroup").is_file()
            else None
        )
        attrs = _read_json(folder / ".zattrs")
        dims = attrs.get("_ARRAY_DIMENSIONS") or []

    if node_type == "array":
        # A coordinate is an array named after its only dimension.
        if list(dims) == [folder.name]:
            _hash_files_below(digest, folder, _COORDINATE_BYTES)
        return
    if node_type != "group":
        return

    merged = {**inherited, **attrs}
    found = native_id(merged)
    if found:
        ids[group] = found
    try:
        children = sorted(entry.name for entry in os.scandir(folder) if entry.is_dir())
    except OSError:
        return
    for child in children:
        _zarr_node(digest, folder / child, root, _join(group, child), merged, ids)


def _zarr_key(store: Path) -> tuple[str, NativeIds]:
    digest = hashlib.sha256(b"zarr")
    ids: NativeIds = {}
    _zarr_node(digest, store, store, "/", {}, ids)
    return digest.hexdigest()[:40], ids


def _bytes_key(path: Path, size: int) -> str:
    digest = hashlib.sha256(f"file:{size}".encode())
    with open(path, "rb") as f:
        if size <= 3 * _SAMPLE_BYTES:
            digest.update(f.read())
        else:
            for offset in (0, (size - _SAMPLE_BYTES) // 2, size - _SAMPLE_BYTES):
                f.seek(offset)
                digest.update(f.read(_SAMPLE_BYTES))
    return digest.hexdigest()[:40]


def _hdf5_ids(path: Path) -> NativeIds:
    """Return IDs from an HDF5 file and its groups, or none for NetCDF 3."""
    try:
        import h5py
    except ImportError:
        return {}
    ids: NativeIds = {}
    try:
        with h5py.File(path, "r") as file:

            def visit(group, name: str, inherited: dict) -> None:
                merged = {**inherited, **{k: group.attrs[k] for k in group.attrs}}
                found = native_id(merged)
                if found:
                    ids[name] = found
                for child, item in group.items():
                    if isinstance(item, h5py.Group):
                        visit(item, _join(name, child), merged)

            visit(file, "/", {})
    except Exception:
        return {}
    return ids


def inspect(path: str | Path) -> tuple[str | None, NativeIds]:
    """
    Return a file's key and the native IDs in it, keyed by group (``/`` first).

    The key is ``None`` when the file cannot be read.

    """
    path = Path(path)
    try:
        if path.is_dir():
            key, ids = _zarr_key(path)
            return f"file:{key}", ids
        size = path.stat().st_size
        key = _bytes_key(path, size)
    except OSError:
        return None, {}
    ids = _hdf5_ids(path) if path.suffix.lower() in _HDF5_SUFFIXES else {}
    return f"file:{key}", ids


def _qcodes_query(path: Path, query: str, *args) -> list[tuple]:
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    except (sqlite3.Error, ValueError):
        return []
    try:
        return connection.execute(query, args).fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def qcodes_run_guid(db_path: str | Path, run_id: int) -> str | None:
    """Return a run's GUID from a QCoDeS database."""
    rows = _qcodes_query(
        Path(db_path), "SELECT guid FROM runs WHERE run_id = ?", run_id
    )
    return _clean(rows[0][0]) if rows else None


def qcodes_run_guids(db_path: str | Path) -> dict[int, str]:
    """Return the GUID of every run in a QCoDeS database."""
    rows = _qcodes_query(Path(db_path), "SELECT run_id, guid FROM runs")
    guids = {int(run_id): _clean(guid) for run_id, guid in rows}
    return {run_id: guid for run_id, guid in guids.items() if guid}


def qcodes_first_guid(db_path: str | Path) -> str | None:
    """Return the first run's GUID, which identifies the database."""
    rows = _qcodes_query(Path(db_path), "SELECT guid FROM runs ORDER BY run_id LIMIT 1")
    return _clean(rows[0][0]) if rows else None
