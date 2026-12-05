"""
Centralized dataset loading with provider-based dispatch.

This module is the single loader entrypoint for API modules in Qimchi.
It defines a provider protocol and implements built-in providers for
common dataset types (e.g., live datasets, NetCDF/HDF5 files).

It also provides utility functions for detecting dataset formats, loading
datasets through xarray, and annotating loaded datasets with source
metadata.

This design allows for extensible support of various dataset
formats and sources while maintaining a consistent loading interface
for the rest of the application.

"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Dict, Literal, Optional, Protocol

import numpy as np
import xarray as xr
from qimchi_connect import client as live_client
from qimchi_connect import registry as live_db

# Local imports
from . import background
from .diagnostics import register_gauge
from .elicit import decode_dataset as decode_elicit_dataset
from .logger import logger
from .qcodes_layout import drop_length_one_axes, qcodes_run_to_xarray

MEMORY_PROTOCOL = "memory://"

SupportedKind = Literal["dataset", "datatree"]


class DataLoaderError(Exception):
    """Base class for dataset loader errors."""


class DatasetResolutionError(DataLoaderError):
    """Raised when a dataset reference cannot be resolved."""


class UnsupportedDatasetFormatError(DataLoaderError):
    """Raised when a path format is not supported by active providers."""


class MissingBackendDependencyError(DataLoaderError):
    """Raised when a file format backend dependency is unavailable."""


class DatasetKindMismatchError(DataLoaderError):
    """Raised when a consumer requires Dataset but provider returned DataTree."""


@dataclass(slots=True)
class LoadedData:
    """
    Structured result of loading a dataset reference.

    Attributes:
        kind (SupportedKind): The kind of the loaded data (e.g., "dataset" or "datatree").
        obj (Any): The loaded dataset object (e.g., xarray.Dataset or xarray.DataTree).
        source_ref (str): The original reference string used to load the dataset.
        actual_path (Optional[str]): The resolved filesystem path if the dataset was loaded from disk, otherwise None.
        format (str): The detected format of the dataset (e.g., "zarr", "netcdf", "hdf5").
        loaded_from (str): Indicates whether the dataset was loaded from "memory" or "disk".
        metadata (Dict[str, Any]): Additional metadata about the loaded dataset, such as measurement info.

    """

    kind: SupportedKind
    obj: Any
    source_ref: str
    actual_path: Optional[str]
    format: str
    loaded_from: str
    metadata: Dict[str, Any] = field(default_factory=dict)


def is_memory_reference(ref: str | None) -> bool:
    """Return whether ``ref`` uses the memory protocol."""
    if not ref or not isinstance(ref, str):
        return False
    return ref.startswith(MEMORY_PROTOCOL) or ref.startswith("memory:")


def normalize_memory_reference(ref: str) -> Optional[str]:
    """Return a normalized memory reference, or None if invalid."""
    if not ref or not isinstance(ref, str):
        return None

    if ref.startswith(MEMORY_PROTOCOL):
        return ref

    stripped = ref.rstrip("/")
    if stripped == MEMORY_PROTOCOL.rstrip("/") or stripped == "memory:":
        return MEMORY_PROTOCOL

    return None


def extract_measurement_id(ref: str) -> str:
    """Extract the measurement ID from a memory reference."""
    if not ref:
        return ""
    if ref.startswith(MEMORY_PROTOCOL):
        return ref[len(MEMORY_PROTOCOL) :].strip("/")
    if ref.startswith("memory:"):
        return ref[len("memory:") :].lstrip("/").strip()
    return ref.strip("/")


def _maintenance_interval() -> float:
    """Seconds between registry maintenance passes (0 disables the throttle)."""
    try:
        return float(os.environ.get("QIMCHI_LIVE_MAINTENANCE_INTERVAL", "30"))
    except ValueError:
        return 30.0


_last_maintenance = 0.0
_maintenance: Future | None = None
_maintenance_lock = threading.Lock()

# Live fetches are shared per measurement and only touched by the event loop.
_live_polls: Dict[str, "asyncio.Task[LoadedData]"] = {}
_live_poll_results: Dict[str, tuple] = {}
register_gauge("live polls", lambda: len(_live_polls))
register_gauge("live poll results", lambda: len(_live_poll_results))


def _forget_live_poll(measurement_id: str, poll: "asyncio.Task[LoadedData]") -> None:
    if _live_polls.get(measurement_id) is poll:
        del _live_polls[measurement_id]


def _expire_live_poll_result(measurement_id: str, fetched_at: float) -> None:
    entry = _live_poll_results.get(measurement_id)
    if entry is not None and entry[0] == fetched_at:
        del _live_poll_results[measurement_id]


def _live_poll_window() -> float:
    """How long one live fetch may be reused for, in seconds."""
    try:
        return float(os.environ.get("QIMCHI_LIVE_POLL_WINDOW", "0.5"))
    except ValueError:
        return 0.5


def _with_own_attrs(loaded: "LoadedData") -> "LoadedData":
    """Return a shallow dataset copy with independent attributes."""
    if loaded.kind != "dataset":
        return loaded
    return replace(loaded, obj=loaded.obj.copy(deep=False))


def maintain_live_registry(registry=None) -> Future | None:
    """Start a due live-registry pass and return it without waiting."""
    global _last_maintenance, _maintenance

    registry = registry if registry is not None else live_db
    now = time.monotonic()
    interval = _maintenance_interval()
    with _maintenance_lock:
        if _maintenance is not None and not _maintenance.done():
            return _maintenance
        if interval > 0 and _last_maintenance and now - _last_maintenance < interval:
            return None
        _last_maintenance = now
        _maintenance = background.submit(_run_live_maintenance, registry)
        _maintenance.add_done_callback(_log_maintenance_failure)
        return _maintenance


def _log_maintenance_failure(future: Future) -> None:
    if not future.cancelled() and future.exception() is not None:
        logger.error("Live registry maintenance failed", exc_info=future.exception())


def _run_live_maintenance(registry) -> None:
    maintenance = registry.maintain_registry(
        retention_days=7,
        # A refused localhost connection can take about two seconds on Windows.
        timeout=2.0,
        retries=2,
    )
    stale = getattr(maintenance, "stale_measurement_ids", ()) or ()
    deleted = getattr(maintenance, "deleted_count", 0) or 0
    if stale or deleted:
        logger.info(
            "Live registry maintenance marked %d stale and deleted %d old "
            "dataset record(s)",
            len(stale),
            deleted,
        )


def get_live_dataset_entries() -> Dict[str, Dict[str, Any]]:
    """
    Return mapping of measurement ids to live dataset info from SQLite DB.

    Args:
        None

    Returns:
        Dict[str, Dict[str, Any]]: A dictionary containing the resolved metadata.
            The returned dictionary maps measurement IDs to their metadata, which includes:
            - "disk_path": The filesystem path to the dataset on disk, if available.
            - "ws_url": The WebSocket URL for live access, if available.
            - "ws_port": The WebSocket port for live access, if available.
            - "started_at": Timestamp of when the measurement started.
            - "ended_at": Timestamp of when the measurement ended, if applicable.

    """
    if not live_db:
        logger.debug("Live database not available")
        return {}

    try:
        maintain_live_registry()
        live_db.init_database()
        measurements = live_db.get_live_measurements()
        entries: Dict[str, Dict[str, Any]] = {}
        for m in measurements:
            entries[m.measurement_id] = {
                "disk_path": m.fpath,
                "ws_url": m.ws_url,
                "ws_port": m.ws_port,
                "started_at": m.started_at,
                "ended_at": m.ended_at,
            }
        return entries
    except Exception as exc:
        logger.error("Failed to query live dataset entries: %s", exc)
        return {}


def resolve_live_dataset(measurement_id: str) -> Dict[str, Any]:
    """
    Resolve measurement metadata from SQLite DB.

    Args:
        measurement_id (str): The ID of the measurement to resolve.

    Returns:
        Dict[str, Any]: A dictionary containing the resolved metadata.
            The returned dictionary includes:
            - "disk_path": The filesystem path to the dataset on disk, if available.
            - "ws_url": The WebSocket URL for live access, if available.
            - "ws_port": The WebSocket port for live access, if available.
            - "live_status": A boolean indicating if the measurement is currently live.
            - "started_at": Timestamp of when the measurement started.
            - "ended_at": Timestamp of when the measurement ended, if applicable.

    """
    default = {
        "disk_path": None,
        "ws_url": None,
        "ws_port": None,
        "live_status": None,
        "started_at": None,
        "ended_at": None,
    }

    if not live_db:
        logger.debug("Live database not available")
        return default

    try:
        live_db.init_database()
        measurement = live_db.get_measurement(measurement_id)
        if measurement is None:
            return default
        return {
            "disk_path": measurement.fpath,
            "ws_url": measurement.ws_url,
            "ws_port": measurement.ws_port,
            "live_status": bool(measurement.live_status),
            "started_at": measurement.started_at,
            "ended_at": measurement.ended_at,
        }
    except Exception as exc:
        logger.error("Failed to resolve measurement %s: %s", measurement_id, exc)
        return default


class DataProvider(Protocol):
    name: str

    def supports(self, ref: str) -> bool: ...

    def load_sync(self, ref: str) -> LoadedData: ...

    async def load_async(self, ref: str) -> LoadedData: ...

    def resolve_disk_path(self, ref: str) -> str: ...


def _annotate_dataset(
    dataset: xr.Dataset,
    *,
    source_ref: str,
    actual_path: Optional[str],
    loaded_from: str,
    measurement_id: Optional[str] = None,
    measurement_live_status: Optional[bool] = None,
    measurement_ended_at: Optional[str] = None,
) -> None:
    """
    Annotate a loaded xarray Dataset with source and measurement metadata.

    This adds attributes to the Dataset to track where it was loaded from,
    the original reference, and any associated measurement metadata.
    This is useful for provenance and debugging.

    Attributes added include:
    - "path": The original source reference used to load the dataset.
    - "actual_path": The resolved filesystem path if different from the source reference.
    - "loaded_from": Indicates whether the dataset was loaded from "memory" or "disk".
    - "measurement_id": The associated measurement ID if applicable.
    - "measurement_live_status": Whether the measurement is currently live (if applicable).
    - "measurement_ended_at": Timestamp of when the measurement ended (if applicable).

    Args:
        dataset (xr.Dataset): The loaded dataset to annotate.
        source_ref (str): The original source reference used to load the dataset.
        actual_path (Optional[str]): The resolved filesystem path if different from the source reference.
        loaded_from (str): Indicates whether the dataset was loaded from "memory" or "disk".
        measurement_id (Optional[str]): The associated measurement ID if applicable.
        measurement_live_status (Optional[bool]): Whether the measurement is currently live (if applicable).
        measurement_ended_at (Optional[str]): Timestamp of when the measurement ended (if applicable).

    Returns:
        None

    """

    dataset.attrs["path"] = source_ref
    dataset.attrs["loaded_from"] = loaded_from
    if actual_path and actual_path != source_ref:
        dataset.attrs["actual_path"] = actual_path
    if measurement_id:
        dataset.attrs.setdefault("measurement_id", measurement_id)
    if measurement_live_status is not None:
        dataset.attrs["measurement_live_status"] = measurement_live_status
    if measurement_ended_at is not None:
        dataset.attrs["measurement_ended_at"] = measurement_ended_at

    _normalize_cf_label_attrs(dataset)


def _normalize_cf_label_attrs(dataset: xr.Dataset) -> None:
    """Fill missing Qimchi labels and units from CF attributes in place."""
    for var in (*dataset.coords.values(), *dataset.data_vars.values()):
        if "long_name" in var.attrs:
            var.attrs.setdefault("label", var.attrs["long_name"])
        if "units" in var.attrs:
            var.attrs.setdefault("unit", var.attrs["units"])


def _unwrap_finite(values: np.ndarray) -> np.ndarray:
    # Skip NaNs, which would otherwise propagate through np.unwrap.
    finite = np.isfinite(values)
    if finite.sum() < 2:
        return values
    values = values.copy()
    values[finite] = np.unwrap(values[finite])
    return values


def unwrapped_phase(values: Any) -> np.ndarray:
    """Return phase in radians, unwrapped from the innermost axis outward."""
    phase = np.angle(np.asarray(values))
    if phase.size == 0:
        return phase
    for axis in reversed(range(phase.ndim)):
        phase = np.apply_along_axis(_unwrap_finite, axis, phase)
    return phase


_COMPLEX_PARTS = (
    ("amplitude", np.abs, None),
    ("phase", unwrapped_phase, "rad"),
    ("real", np.real, None),
    ("imag", np.imag, None),
)


def split_complex_variables(dataset: xr.Dataset) -> xr.Dataset:
    """Replace complex variables with amplitude, phase, real, and imaginary parts."""
    if not any(var.dtype.kind == "c" for var in dataset.data_vars.values()):
        return dataset

    data_vars: Dict[Any, xr.DataArray] = {}
    for name, var in dataset.data_vars.items():
        if var.dtype.kind != "c":
            data_vars[name] = var
            continue
        label = var.attrs.get("label") or str(name)
        for suffix, func, part_unit in _COMPLEX_PARTS:
            part_name = f"{name}_{suffix}"
            if part_name in dataset.variables:
                continue
            part = xr.apply_ufunc(func, var, dask="allowed", keep_attrs=True)
            part.attrs.pop("long_name", None)
            part.attrs["label"] = f"{label} ({suffix})"
            if part_unit is not None:
                part.attrs["unit"] = part_unit
                part.attrs.pop("units", None)
            part.attrs["complex_source"] = str(name)
            part.attrs["complex_dtype"] = str(var.dtype)
            data_vars[part_name] = part

    split = xr.Dataset(data_vars, coords=dataset.coords, attrs=dataset.attrs)
    split.encoding = dict(dataset.encoding)
    return split


def _prepared(loaded: LoadedData) -> LoadedData:
    if loaded.kind != "dataset":
        return loaded
    # A live measurement's arrays may be shared with the rows held for its next
    # refresh, or with other plots polling it at the same time.
    in_place = not loaded.source_ref.startswith(MEMORY_PROTOCOL)
    decoded = decode_elicit_dataset(loaded.obj, in_place=in_place)
    dataset = split_complex_variables(decoded)
    return loaded if dataset is loaded.obj else replace(loaded, obj=dataset)


def _load_xarray_dataset(path: Path, fmt: str) -> xr.Dataset:
    """
    Load dataset through xarray's load APIs.

    Args:
        path (Path): The filesystem path to the dataset.
        fmt (str): The detected format of the dataset (e.g., "zarr", "netcdf", "hdf5").

    Returns:
        xr.Dataset: The loaded dataset.

    Raises:
        UnsupportedDatasetFormatError: If the format is not supported.
        MissingBackendDependencyError: If a required backend dependency is missing.
        DatasetResolutionError: If the dataset cannot be loaded.

    """
    try:
        if fmt == "zarr":
            return xr.load_dataset(str(path), engine="zarr")

        if fmt == "netcdf":
            # Try available netCDF engines in deterministic order.
            # scipy handles netCDF3 files; h5netcdf/netcdf4 handle netCDF4.
            last_exc: Optional[Exception] = None
            for engine in ("h5netcdf", "scipy", "netcdf4"):
                try:
                    return xr.load_dataset(str(path), engine=engine)
                except Exception as exc:  # pragma: no cover - backend-dependent
                    last_exc = exc
            if last_exc is not None:
                raise last_exc

        if fmt == "hdf5":
            # Prefer h5netcdf, then netcdf4 for HDF5-like files.
            last_exc: Optional[Exception] = None
            for engine in ("h5netcdf", "netcdf4"):
                try:
                    return xr.load_dataset(str(path), engine=engine)
                except Exception as exc:  # pragma: no cover - backend-dependent
                    last_exc = exc
            if last_exc is not None:
                raise last_exc

        raise UnsupportedDatasetFormatError(
            f"Unsupported dataset format '{fmt}' for path: {path}"
        )
    except ModuleNotFoundError as exc:
        raise MissingBackendDependencyError(
            f"Missing dependency while loading '{path}': {exc}"
        ) from exc
    except ImportError as exc:
        raise MissingBackendDependencyError(
            f"Missing dependency while loading '{path}': {exc}"
        ) from exc
    except UnsupportedDatasetFormatError:
        raise
    except Exception as exc:
        # Normalize backend/engine errors so callers can return stable API errors.
        if "engine" in str(exc).lower() and "installed" in str(exc).lower():
            raise MissingBackendDependencyError(
                f"No compatible xarray backend engine available for '{path}': {exc}"
            ) from exc
        raise DatasetResolutionError(f"Failed to load dataset '{path}': {exc}") from exc


def load_xarray_dataset(path: str | Path, fmt: str) -> xr.Dataset:
    """
    Public helper - kept for backward compatibility
    See `_load_xarray_dataset()` for details.

    """
    return _load_xarray_dataset(Path(path), fmt)


_QUANTIFY_SETTABLE_COORD_RE = re.compile(r"x(\d+)$")


def _grid_quantify_settables(dataset: xr.Dataset) -> xr.Dataset:
    """
    Reshape a Quantify sparse dataset's flat settables into real dimensions.

    Quantify (quantify-core and its successor `quantify` package) stores
    multi-settable sweeps as flat `x0`, `x1`, ... coordinate arrays along a
    single `dim_0`, and tags a genuinely rectangular sweep with the dataset
    attr `grid_2d=True` -- reshaping is only ever applied when that attr is
    set, matching Quantify's own `to_gridded_dataset()` (which uses the same
    signal and is likewise never set for more than two settables). A single
    settable is already directly plottable via its `dim_0` coordinate and is
    left untouched.

    This mirrors `to_gridded_dataset()`'s pandas-MultiIndex-based reshape
    without depending on the `quantify`/`quantify-core` package.

    Args:
        dataset (xr.Dataset): The dataset to reshape.

    Returns:
        xr.Dataset: The gridded dataset, or the original dataset unchanged
            if it is not a rectangular multi-settable Quantify sweep.

    """
    if not dataset.attrs.get("grid_2d"):
        return dataset

    settable_coords = sorted(
        (
            name
            for name in dataset.coords
            if _QUANTIFY_SETTABLE_COORD_RE.fullmatch(name)
        ),
        key=lambda name: int(_QUANTIFY_SETTABLE_COORD_RE.fullmatch(name).group(1)),
    )
    if len(settable_coords) < 2:
        return dataset

    flat_dims = {dataset[name].dims for name in settable_coords}
    if len(flat_dims) != 1:
        return dataset
    (only_dims,) = flat_dims
    if len(only_dims) != 1:
        return dataset
    (flat_dim,) = only_dims

    try:
        gridded = dataset.set_index({flat_dim: settable_coords}).unstack(flat_dim)
    except Exception as exc:
        logger.warning(
            "Failed to grid Quantify dataset '%s': %s",
            dataset.attrs.get("tuid", "<unknown>"),
            exc,
        )
        return dataset

    gridded.attrs["grid_2d"] = False
    gridded.attrs["qimchi_quantify_gridded"] = True
    return gridded


def _prepare_quantify_dataset(dataset: xr.Dataset, fmt: str) -> tuple[xr.Dataset, str]:
    """
    Grid and tag a dataset if it is a Quantify dataset, otherwise pass through.

    Detection relies on Quantify's `tuid` attribute, which every Quantify
    dataset carries and which no other format in Qimchi's loader sets.

    Args:
        dataset (xr.Dataset): The loaded dataset to inspect.
        fmt (str): The format detected so far (e.g. "hdf5", "netcdf", "live").

    Returns:
        tuple[xr.Dataset, str]: The (possibly gridded) dataset, and "quantify"
            in place of `fmt` if it was a Quantify dataset.

    """
    if not dataset.attrs.get("tuid"):
        return dataset, fmt
    return _grid_quantify_settables(dataset), "quantify"


def _detect_filesystem_format(path: Path) -> str:
    """Detect a dataset format from its path and marker files."""

    if path.is_dir():
        zarr_markers = {
            "zarr.json",  # zarr v3 marker
            ".zgroup",  # zarr v2 group marker
            ".zarray",  # zarr v2 array marker
            ".zmetadata",  # consolidated v2 metadata
        }
        if path.name.endswith(".zarr") or any(
            (path / marker).exists() for marker in zarr_markers
        ):
            return "zarr"

    suffix = path.suffix.lower()
    if suffix == ".nc":
        return "netcdf"
    if suffix in {".h5", ".hdf5"}:
        return "hdf5"
    if suffix == ".csv":
        return "csv"
    if suffix == ".txt":
        return "txt"
    if suffix == ".dat":
        return "dat"
    if suffix in {".sqlite", ".db"}:
        return "sqlite"
    if suffix == ".mat":
        return "matlab"
    return "unknown"


def _load_flat_table_dataset(path: Path) -> xr.Dataset:
    """Load a flat table through Polars with each column as a coordinate."""
    try:
        import polars as pl
    except Exception as exc:
        raise MissingBackendDependencyError(
            f"Polars is required to load flat tabular files: {exc}"
        ) from exc

    try:
        frame = pl.read_csv(str(path))
    except Exception as exc:
        raise DatasetResolutionError(
            f"Failed to read flat table '{path}' with polars: {exc}"
        ) from exc

    if frame.width == 0:
        raise DatasetResolutionError(f"Flat table has no columns: {path}")

    row_dim = "row"
    dataset = xr.Dataset(coords={row_dim: np.arange(frame.height, dtype=np.int64)})

    columns = list(frame.columns)
    for column in columns:
        values = frame.get_column(column).to_numpy()
        dataset = dataset.assign_coords({column: (row_dim, values)})

    dataset.attrs["qimchi_tabular"] = True
    dataset.attrs["qimchi_tabular_row_dim"] = row_dim
    dataset.attrs["qimchi_all_columns"] = columns

    return dataset


def _trim_nan_padding(array: np.ndarray) -> np.ndarray:
    """Remove trailing all-NaN slices from oversized preallocated MATLAB arrays."""
    if array.dtype.kind not in "fc" or array.ndim < 2:
        return array
    for axis in range(array.ndim):
        other = tuple(i for i in range(array.ndim) if i != axis)
        filled = np.flatnonzero(~np.all(np.isnan(array), axis=other))
        if filled.size and filled[-1] + 1 < array.shape[axis]:
            array = np.take(array, np.arange(filled[-1] + 1), axis=axis)
    return np.squeeze(array)


def _is_axis_like(array: np.ndarray) -> bool:
    if array.ndim != 1 or array.size < 2 or array.dtype.kind not in "fiu":
        return False
    steps = np.diff(array.astype(float))
    return bool(np.all(steps > 0) or np.all(steps < 0))


def _flatten_mat_values(
    values: Dict[str, Any],
    prefix: str,
    arrays: Dict[str, np.ndarray],
    attrs: Dict[str, Any],
) -> None:
    """Split loadmat output into numeric arrays and scalar/text metadata."""
    for key, value in values.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            _flatten_mat_values(value, f"{name}.", arrays, attrs)
        elif isinstance(value, str):
            attrs[name] = value
        elif isinstance(value, (bool, int, float, np.number, np.bool_)):
            attrs[name] = value.item() if isinstance(value, np.generic) else value
        elif isinstance(value, np.ndarray) and value.dtype.kind in "biufc":
            if value.size == 1:
                attrs[name] = value.item()
            elif value.size > 1:
                arrays[name] = value
        elif isinstance(value, (list, np.ndarray)) and all(
            isinstance(item, str) for item in value
        ):
            attrs[name] = [str(item) for item in value]
        else:
            logger.debug(f"_load_matlab_dataset | skipping '{name}' ({type(value)})")


_MAT73_SKIPPED_CLASSES = {"function_handle", "sparse", "opaque"}


def _is_mat73(path: Path) -> bool:
    """Detect MATLAB v7.3 files by their text header or HDF5 signature."""
    try:
        with path.open("rb") as handle:
            head = handle.read(512 + 8)
    except OSError:
        return False
    return head.startswith(b"MATLAB 7.3") or head[512:520] == b"\x89HDF\r\n\x1a\n"


def _mat73_value(file: Any, node: Any, name: str) -> Any:
    """
    Decode a v7.3 HDF5 node into the value produced by ``scipy.io.loadmat``
    with ``squeeze_me`` and ``simplify_cells`` enabled.

    Transpose MATLAB arrays, decode UTF-16 text, map groups to structs, and
    dereference cells. Return None for unsupported or empty values.

    """
    import h5py

    matlab_class = node.attrs.get("MATLAB_class", b"")
    if isinstance(matlab_class, bytes):
        matlab_class = matlab_class.decode("ascii", errors="replace")

    if isinstance(node, h5py.Group):
        if "MATLAB_sparse" in node.attrs or matlab_class != "struct":
            logger.debug(f"_load_matlab_dataset | skipping '{name}' ({matlab_class})")
            return None
        fields = {}
        for key, child in node.items():
            value = _mat73_value(file, child, f"{name}.{key}")
            if value is not None:
                fields[key] = value
        return fields

    if (
        node.attrs.get("MATLAB_empty", 0)
        or matlab_class in _MAT73_SKIPPED_CLASSES
        or "MATLAB_object_decode" in node.attrs
    ):
        logger.debug(f"_load_matlab_dataset | skipping '{name}' ({matlab_class})")
        return None

    data = node[()]
    if node.dtype == h5py.ref_dtype or matlab_class == "cell":
        items = [
            _mat73_value(file, file[ref], f"{name}{{{index}}}")
            for index, ref in enumerate(np.asarray(data).T.ravel())
        ]
        return [item for item in items if item is not None]

    array = np.asarray(data).T
    if array.dtype.names and {"real", "imag"} <= set(array.dtype.names):
        array = array["real"] + 1j * array["imag"]
    if matlab_class == "char":
        rows = np.atleast_2d(array)
        text = ["".join(map(chr, row)).rstrip("\x00") for row in rows]
        return text[0] if len(text) == 1 else text
    if matlab_class == "logical":
        array = array.astype(bool)
    array = np.squeeze(array)
    return array[()] if array.ndim == 0 else array


def _read_mat73(path: Path) -> tuple[Dict[str, Any], str]:
    """Return decoded variables and the text header from a v7.3 MAT-file."""
    try:
        import h5py
    except ImportError as exc:
        raise UnsupportedDatasetFormatError(
            f"Reading MATLAB v7.3 files needs h5py; re-save '{path.name}' "
            "with save(..., '-v7') or install Qimchi's dataset extras"
        ) from exc

    with path.open("rb") as handle:
        header = handle.read(116).decode("latin-1", errors="replace").strip()
    values: Dict[str, Any] = {}
    try:
        with h5py.File(path, "r") as file:
            for name, node in file.items():
                # Internal MATLAB objects and cell payloads use reserved #...# names.
                if name.startswith("#"):
                    continue
                value = _mat73_value(file, node, name)
                if value is not None:
                    values[name] = value
    except Exception as exc:
        raise DatasetResolutionError(
            f"Failed to read MATLAB v7.3 file '{path}': {exc}"
        ) from exc
    return values, header


def _load_matlab_dataset(path: Path) -> xr.Dataset:
    """
    Load a MATLAB .mat file (v4 to v7.3) into an xarray Dataset.

    Infer the layout because MAT files do not define a dataset schema:

    - Strictly monotonic 1-D arrays with a length no other such array shares
      become dimension coordinates.
    - Every other numeric array becomes a data variable, its axes matched to
      those coordinates by length. Arrays that cannot be matched unambiguously
      get their own `<name>_dim_<i>` dimensions.
    - Scalars, strings and struct fields become attributes; numeric arrays in
      structs become variables named `struct.field`.

    Args:
        path (Path): Path to the .mat file.

    Returns:
        xr.Dataset: The loaded dataset.

    Raises:
        UnsupportedDatasetFormatError: For a v7.3 file when h5py is missing.
        DatasetResolutionError: If the file cannot be read or holds no arrays.

    """
    if _is_mat73(path):
        raw, header = _read_mat73(path)
    else:
        import scipy.io

        try:
            raw = scipy.io.loadmat(str(path), squeeze_me=True, simplify_cells=True)
        except NotImplementedError:
            # Fall back when the producer uses a nonstandard v7.3 header.
            raw, header = _read_mat73(path)
        except Exception as exc:
            raise DatasetResolutionError(
                f"Failed to read MATLAB file '{path}': {exc}"
            ) from exc
        else:
            header = raw.pop("__header__", b"")
            raw.pop("__version__", None)
            raw.pop("__globals__", None)

    arrays: Dict[str, np.ndarray] = {}
    attrs: Dict[str, Any] = {}
    _flatten_mat_values(raw, "", arrays, attrs)
    if not arrays:
        raise DatasetResolutionError(f"MATLAB file holds no numeric arrays: {path}")
    arrays = {name: _trim_nan_padding(array) for name, array in arrays.items()}

    axes = {name: array for name, array in arrays.items() if _is_axis_like(array)}
    axis_lengths = [array.size for array in axes.values()]
    dim_for_length = {
        array.size: name
        for name, array in axes.items()
        if axis_lengths.count(array.size) == 1
    }

    dataset = xr.Dataset(
        coords={name: (name, arrays[name]) for name in dim_for_length.values()}
    )
    for name, array in arrays.items():
        if name in dataset.coords:
            continue
        dims = [dim_for_length.get(length) for length in array.shape]
        if None in dims or len(set(dims)) != len(dims):
            dims = [f"{name}_dim_{i}" for i in range(array.ndim)]
        dataset[name] = (dims, array)

    if isinstance(header, bytes):
        header = header.decode("latin-1", errors="replace")
    if header:
        attrs["mat_header"] = header.strip()
    dataset.attrs.update(attrs)
    return dataset


def _parse_qcodes_reference(ref: str) -> tuple[Path, Optional[int]]:
    """
    Parse a QCoDeS SQLite reference.

    Supported forms:
    - /path/to/db.sqlite
    - /path/to/db.sqlite#123
    - /path/to/db.sqlite#run_id=123

    Args:
        ref (str): The QCoDeS SQLite reference.

    Returns:
        tuple[Path, Optional[int]]: A tuple containing the Path to the SQLite DB and an optional run_id.

    Raises:
        DatasetResolutionError: If the reference cannot be parsed.
        UnsupportedDatasetFormatError: If the path does not point to a supported QCoDeS SQLite file.

    """
    raw = ref.strip()
    path_part = raw
    fragment: Optional[str] = None

    if "#" in raw:
        path_part, fragment = raw.split("#", 1)

    db_path = Path(path_part)
    if db_path.suffix.lower() not in {".db", ".sqlite"}:
        raise UnsupportedDatasetFormatError(f"Not a QCoDeS sqlite reference: {ref}")

    run_id: Optional[int] = None
    if fragment:
        frag = fragment.strip()
        if frag.lower().startswith("run_id="):
            frag = frag.split("=", 1)[1]
        if frag:
            try:
                run_id = int(frag)
            except ValueError as exc:
                raise DatasetResolutionError(
                    f"Invalid QCoDeS run id fragment '{fragment}' in reference: {ref}"
                ) from exc

    return db_path, run_id


def _parse_datatree_reference(ref: str) -> tuple[Path, Optional[str]]:
    """
    Parse a DataTree reference.

    Supported forms:
    - /path/to/store.zarr
    - /path/to/store.zarr#dt_path=/group/subgroup
    - /path/to/store.zarr#node=/group/subgroup
    - /path/to/store.zarr#/group/subgroup

    Args:
        ref (str): The DataTree reference.

    Returns:
        tuple[Path, Optional[str]]: A tuple containing the Path to the DataTree store and an optional node path.

    Raises:
        DatasetResolutionError: If the reference cannot be parsed.
        UnsupportedDatasetFormatError: If the path does not point to a supported DataTree store.

    """
    raw = ref.strip()
    path_part = raw
    fragment: Optional[str] = None

    if "#" in raw:
        path_part, fragment = raw.split("#", 1)

    store_path = Path(path_part)
    if store_path.suffix.lower() not in {".zarr", ".nc", ".h5", ".hdf5"}:
        raise UnsupportedDatasetFormatError(f"Not a DataTree reference: {ref}")

    node_path: Optional[str] = None
    if fragment:
        frag = fragment.strip()
        lower_frag = frag.lower()
        if lower_frag.startswith("dt_path="):
            node_path = frag.split("=", 1)[1].strip()
        elif lower_frag.startswith("node="):
            node_path = frag.split("=", 1)[1].strip()
        elif frag.startswith("/"):
            node_path = frag

    if node_path:
        if not node_path.startswith("/"):
            node_path = f"/{node_path}"

    return store_path, node_path


def _open_xarray_datatree(path: Path, fmt: str) -> xr.DataTree:
    """
    Open DataTree through xarray's open_datatree API.

    This function attempts to open the given path as a DataTree using xarray's
    `open_datatree` function. It tries different backend engines based on the
    detected format and provides detailed error handling to surface meaningful
    exceptions if loading fails due to unsupported formats or missing dependencies.

    Args:
        path (Path): The filesystem path to the DataTree store.
        fmt (str): The detected format of the DataTree (e.g., "zarr", "netcdf", "hdf5").

    Returns:
        xr.DataTree: The opened DataTree object.

    Raises:
        UnsupportedDatasetFormatError: If the format is not supported for DataTrees.
        MissingBackendDependencyError: If a required backend dependency for opening DataTrees is missing.
        DatasetResolutionError: If the DataTree cannot be opened due to other errors.

    """
    open_datatree = getattr(xr, "open_datatree", None)
    if open_datatree is None:
        raise MissingBackendDependencyError(
            "xarray.open_datatree is unavailable. Install a compatible xarray with DataTree support."
        )

    try:
        if fmt == "zarr":
            return open_datatree(str(path), engine="zarr")

        if fmt == "netcdf":
            last_exc: Optional[Exception] = None
            for engine in ("h5netcdf", "scipy", "netcdf4"):
                try:
                    return open_datatree(str(path), engine=engine)
                except Exception as exc:  # pragma: no cover - backend-dependent
                    last_exc = exc
            if last_exc is not None:
                raise last_exc

        if fmt == "hdf5":
            last_exc: Optional[Exception] = None
            for engine in ("h5netcdf", "netcdf4"):
                try:
                    return open_datatree(str(path), engine=engine)
                except Exception as exc:  # pragma: no cover - backend-dependent
                    last_exc = exc
            if last_exc is not None:
                raise last_exc

        raise UnsupportedDatasetFormatError(
            f"Unsupported datatree format '{fmt}' for path: {path}"
        )
    except ModuleNotFoundError as exc:
        raise MissingBackendDependencyError(
            f"Missing dependency while loading datatree '{path}': {exc}"
        ) from exc
    except ImportError as exc:
        raise MissingBackendDependencyError(
            f"Missing dependency while loading datatree '{path}': {exc}"
        ) from exc
    except UnsupportedDatasetFormatError:
        raise
    except Exception as exc:
        if "engine" in str(exc).lower() and "installed" in str(exc).lower():
            raise MissingBackendDependencyError(
                f"No compatible xarray backend engine available for datatree '{path}': {exc}"
            ) from exc
        raise DatasetResolutionError(
            f"Failed to load datatree '{path}': {exc}"
        ) from exc


def _extract_dataset_from_datatree(dtree: Any, node_path: Optional[str]) -> xr.Dataset:
    """Return a DataTree node with its used coordinates and inherited attributes."""
    selected_path = node_path or "/"
    try:
        node = dtree[selected_path] if selected_path != "/" else dtree
    except Exception as exc:
        raise DatasetResolutionError(
            f"DataTree node not found at '{selected_path}'"
        ) from exc

    try:
        dataset = node.to_dataset()
        own_coords = node.to_dataset(inherit=False).coords
    except Exception as exc:
        raise DatasetKindMismatchError(
            f"DataTree node '{selected_path}' has no dataset payload"
        ) from exc

    used_dims = {dim for var in dataset.data_vars.values() for dim in var.dims}
    unused_inherited = [
        name
        for name in dataset.coords
        if name not in own_coords and not set(dataset[name].dims) <= used_dims
    ]
    dataset = dataset.drop_vars(unused_inherited)

    attrs: dict = {}
    for ancestor in reversed(node.parents):
        attrs.update(ancestor.attrs)
    attrs.update(node.attrs)
    dataset.attrs = attrs
    return dataset


def _read_json_file(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _zarr_has_child_groups(path: Path) -> bool:
    root_meta = path / "zarr.json"
    if root_meta.is_file():
        consolidated = (
            _read_json_file(root_meta).get("consolidated_metadata") or {}
        ).get("metadata")
        if isinstance(consolidated, dict):
            return any(
                isinstance(meta, dict) and meta.get("node_type") == "group"
                for meta in consolidated.values()
            )
        return any(
            _read_json_file(child / "zarr.json").get("node_type") == "group"
            for child in path.iterdir()
            if child.is_dir()
        )

    consolidated_v2 = path / ".zmetadata"
    if consolidated_v2.is_file():
        keys = _read_json_file(consolidated_v2).get("metadata") or {}
        return any(key.endswith("/.zgroup") for key in keys)
    return any(
        (child / ".zgroup").is_file() for child in path.iterdir() if child.is_dir()
    )


def _hdf5_has_child_groups(path: Path) -> bool:
    try:
        import h5py
    except ImportError:
        return False
    try:
        # h5py's low-level calls cost a quarter less than its File API here,
        # which adds up over a folder of thousands of files.
        with h5py.File(path, "r", locking=False) as handle:
            names: list[bytes] = []
            handle.id.links.iterate(names.append)
            return any(
                h5py.h5o.get_info(handle.id, name).type == h5py.h5o.TYPE_GROUP
                for name in names
            )
    except OSError:
        # netCDF3 files are not HDF5 and cannot hold groups.
        return False


def _hdf5_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _netcdf4_datatree_nodes(path: Path) -> Optional[list[dict[str, Any]]]:
    """List netCDF-4 groups from HDF5 metadata without opening the DataTree."""
    import h5py

    with h5py.File(path, "r", locking=False) as handle:
        if "_NCProperties" not in handle.attrs:
            return None
        nodes: list[dict[str, Any]] = []
        pending: list[tuple[str, Any]] = [("/", handle)]
        while pending:
            node_path, group = pending.pop(0)
            variables: list[str] = []
            coordinates = set(_hdf5_text(group.attrs.get("coordinates", "")).split())
            for name, item in group.items():
                if isinstance(item, h5py.Group):
                    pending.append((f"{node_path.rstrip('/')}/{name}", item))
                elif _hdf5_text(item.attrs.get("CLASS", "")) != "DIMENSION_SCALE":
                    variables.append(name)
                    coordinates.update(
                        _hdf5_text(item.attrs.get("coordinates", "")).split()
                    )
            nodes.append(
                {
                    "path": node_path,
                    "name": "root" if node_path == "/" else node_path.rsplit("/", 1)[1],
                    "has_dataset": any(v not in coordinates for v in variables),
                }
            )
        return nodes


def has_datatree_groups(path: str | Path, fmt: Optional[str] = None) -> bool:
    """Check container metadata for groups below the root."""
    path = Path(path)
    fmt = fmt or _detect_filesystem_format(path)
    try:
        if fmt == "zarr":
            return _zarr_has_child_groups(path)
        if fmt in {"netcdf", "hdf5"}:
            return _hdf5_has_child_groups(path)
    except OSError:
        pass
    return False


def sole_data_group(nodes: list[dict[str, Any]]) -> Optional[str]:
    """Return the only group holding data, when the root holds none."""
    groups = [str(n.get("path") or "/") for n in nodes if n.get("has_dataset")]
    return groups[0] if len(groups) == 1 and groups[0] != "/" else None


def _sole_datatree_group(dataset: xr.Dataset, path: Path, fmt: str) -> Optional[str]:
    """Return the only populated group when a DataTree root is empty.

    Returns ``None`` when *dataset* is not an empty DataTree root. A tree with
    one populated group opens that group directly from its bare path.

    Raises:
        DatasetKindMismatchError: If the tree has several populated groups.
    """
    if dataset.data_vars or not has_datatree_groups(path, fmt):
        return None
    group = sole_data_group(list_datatree_nodes(path))
    if group is not None:
        return f"{path}#dt_path={group}"
    raise DatasetKindMismatchError(
        f"'{path.name}' keeps its data in groups (an xarray DataTree), so there "
        "is nothing to plot at its top level. Open it in the Explorer and "
        "choose one of its groups."
    )


def list_datatree_nodes(ref: str | Path) -> list[dict[str, Any]]:
    """List DataTree nodes for discovery views."""
    raw = str(ref)
    path, _ = _parse_datatree_reference(raw if "#" in raw else str(ref))
    if not path.exists():
        raise DatasetResolutionError(f"DataTree path does not exist: {path}")

    fmt = _detect_filesystem_format(path)
    if fmt in {"netcdf", "hdf5"}:
        try:
            nodes = _netcdf4_datatree_nodes(path)
        except (ImportError, OSError):
            nodes = None
        if nodes is not None:
            return nodes
    dtree = _open_xarray_datatree(path, fmt)
    try:
        subtree = getattr(dtree, "subtree", None)
        nodes = list(subtree) if subtree is not None else [dtree]
        out: list[dict[str, Any]] = []
        for node in nodes:
            node_path = str(getattr(node, "path", "/") or "/")
            node_name = str(getattr(node, "name", "") or "")
            if not node_name:
                node_name = "root" if node_path == "/" else Path(node_path).name
            # Every node has a (possibly empty) dataset; only data makes it plottable.
            has_dataset = len(node.data_vars) > 0
            out.append(
                {
                    "path": node_path,
                    "name": node_name,
                    "has_dataset": has_dataset,
                }
            )
        return out
    finally:
        close_fn = getattr(dtree, "close", None)
        if callable(close_fn):
            close_fn()


def _read_qcodes_sqlite(path: Path, query: str) -> list[tuple]:
    """Query a QCoDeS database, falling back to lock-free access."""
    uri = path.as_uri()
    attempts = (f"{uri}?mode=ro", None, f"{uri}?immutable=1")
    last: Exception | None = None

    for attempt in attempts:
        try:
            connection = (
                sqlite3.connect(str(path))
                if attempt is None
                else sqlite3.connect(attempt, uri=True)
            )
            try:
                return connection.execute(query).fetchall()
            finally:
                connection.close()
        except Exception as exc:
            last = exc

    raise last if last else RuntimeError(f"Could not read {path}")


def qcodes_run_id(ref: str) -> Optional[int]:
    """Return the run ID from a QCoDeS reference, if present."""
    try:
        return _parse_qcodes_reference(ref)[1]
    except DataLoaderError:
        return None


def _get_latest_qcodes_run_id(db_path: Path) -> int:
    """Return the latest run ID in a QCoDeS SQLite database."""
    try:
        rows = _read_qcodes_sqlite(db_path, "SELECT MAX(run_id) FROM runs")
    except Exception as exc:
        raise DatasetResolutionError(
            f"Failed to query runs from QCoDeS DB '{db_path}': {exc}"
        ) from exc

    run_id = rows[0][0] if rows else None
    if run_id is None:
        raise DatasetResolutionError(f"No runs found in QCoDeS DB: {db_path}")

    return int(run_id)


def list_qcodes_runs(db_path: str | Path) -> list[dict[str, Any]]:
    """List runs in a QCoDeS SQLite database."""
    path = Path(db_path)
    if not path.exists() or not path.is_file():
        raise DatasetResolutionError(f"QCoDeS database file not found: {path}")

    query = """
        SELECT run_id, name, result_table_name, run_timestamp{guid}
        FROM runs
        ORDER BY run_id DESC
    """
    try:
        try:
            rows = _read_qcodes_sqlite(path, query.format(guid=", guid"))
        except sqlite3.OperationalError:
            # Not every SQLite file with a runs table is from QCoDeS.
            rows = [
                (*row, None) for row in _read_qcodes_sqlite(path, query.format(guid=""))
            ]
    except Exception as exc:
        raise DatasetResolutionError(
            f"Failed to read runs from QCoDeS DB '{path}': {exc}"
        ) from exc

    runs: list[dict[str, Any]] = []
    for row in rows:
        run_id, name, result_table_name, run_timestamp, guid = row
        runs.append(
            {
                "run_id": int(run_id),
                "name": name,
                "result_table_name": result_table_name,
                "run_timestamp": run_timestamp,
                "guid": guid,
            }
        )
    return runs


def _load_qcodes_xarray_dataset(db_path: Path, run_id: int) -> xr.Dataset:
    """Load a QCoDeS run as an xarray dataset."""
    try:
        from qcodes.dataset import load_by_id
        from qcodes.dataset.sqlite.database import connect
    except Exception as exc:
        raise MissingBackendDependencyError(
            f"QCoDeS is required to load sqlite datasets: {exc}"
        ) from exc

    try:
        # Not initialised_database_at: it sets the database for the whole
        # process, so runs loaded in parallel could come from the wrong file.
        conn = connect(db_path)
        try:
            qcodes_dataset = load_by_id(run_id, conn=conn)
            try:
                dataset = qcodes_run_to_xarray(qcodes_dataset)
            except Exception:
                logger.warning(
                    "Could not lay out QCoDeS run_id=%s by its sweeps; "
                    "using QCoDeS' own conversion",
                    run_id,
                    exc_info=True,
                )
                dataset = qcodes_dataset.to_xarray_dataset()
            # Store the result count separately from run metadata.
            dataset.attrs["qimchi_qcodes_records"] = qcodes_dataset.number_of_results
        finally:
            conn.close()
    except Exception as exc:
        raise DatasetResolutionError(
            f"Failed to load QCoDeS run_id={run_id} from '{db_path}': {exc}"
        ) from exc

    dataset.attrs.setdefault("run_id", run_id)
    dataset.attrs.setdefault("qcodes_db_path", str(db_path))

    # Decode QCoDeS station snapshots for Metadata. Preserve malformed legacy
    # values instead of rejecting the run.
    snapshot = dataset.attrs.get("snapshot")
    if isinstance(snapshot, str):
        try:
            dataset.attrs["snapshot"] = json.loads(snapshot)
        except (TypeError, ValueError):
            logger.warning(
                "QCoDeS run_id=%s has an invalid JSON snapshot; keeping raw text",
                run_id,
            )

    return dataset


# Live measurements rejected by their registered server, keyed by started_at.
# A new registration clears the effective rejection.
_WS_DISOWNED: Dict[str, Any] = {}
register_gauge("disowned live producers", lambda: len(_WS_DISOWNED))


def _ws_worth_trying(measurement_id: str, info: Dict[str, Any]) -> bool:
    """Return whether to request a live snapshot over WebSocket."""
    if not info.get("ws_url"):
        return False
    if measurement_id in _WS_DISOWNED and _WS_DISOWNED[measurement_id] == info.get(
        "started_at"
    ):
        return False
    return not (info.get("ended_at") and info.get("disk_path"))


def _note_ws_failure(measurement_id: str, info: Dict[str, Any], exc: Exception) -> None:
    """Cache definitive "not found" responses for this registration."""
    if isinstance(exc, RuntimeError) and "not found" in str(exc):
        _WS_DISOWNED[measurement_id] = info.get("started_at")


# Full snapshots used to accumulate newly measured rows, ordered from least to
# most recently used. Limits on their number and total size bound memory use.
_LIVE_ACCUM: Dict[str, Dict[str, Any]] = {}
_LIVE_ACCUM_MAX = 8
_LIVE_ACCUM_MAX_BYTES = 512 * 1024 * 1024
# A measurement fetched more recently than this is still being followed.
_LIVE_ACCUM_IDLE = 10.0
_LIVE_ACCUM_LOCK = threading.Lock()
register_gauge("live buffers", lambda: len(_LIVE_ACCUM))
register_gauge(
    "live buffer MB",
    lambda: round(sum(e["nbytes"] for e in list(_LIVE_ACCUM.values())) / 2**20),
)


def forget_live_rows(measurement_id: str) -> None:
    """Drop a measurement's accumulated rows."""
    with _LIVE_ACCUM_LOCK:
        _LIVE_ACCUM.pop(measurement_id, None)


def _room_for_live_rows(measurement_id: str, nbytes: int) -> bool:
    """
    Evict idle snapshots until a snapshot of ``nbytes`` bytes fits.

    Call this function while holding ``_LIVE_ACCUM_LOCK``.

    """
    _LIVE_ACCUM.pop(measurement_id, None)
    if nbytes > _LIVE_ACCUM_MAX_BYTES:
        return False
    held = sum(entry["nbytes"] for entry in _LIVE_ACCUM.values())
    now = time.monotonic()
    while _LIVE_ACCUM and (
        len(_LIVE_ACCUM) >= _LIVE_ACCUM_MAX or held + nbytes > _LIVE_ACCUM_MAX_BYTES
    ):
        oldest_id, oldest = next(iter(_LIVE_ACCUM.items()))
        # Evicting an active measurement would force both measurements to fetch
        # complete snapshots on every refresh. Do not cache the newcomer instead.
        if now - oldest["used"] < _LIVE_ACCUM_IDLE:
            return False
        del _LIVE_ACCUM[oldest_id]
        held -= oldest["nbytes"]
    return True


def _remember_live_rows(
    measurement_id: str, info: Dict[str, Any], dataset: xr.Dataset
) -> xr.Dataset:
    """Cache a full snapshot when its producer supports row requests."""
    rows = dataset.encoding.get("qimchi_connect_rows") or {}
    if not dataset.data_vars:
        return dataset
    nbytes = int(dataset.nbytes)
    with _LIVE_ACCUM_LOCK:
        if not rows.get("append_dim") or not _room_for_live_rows(
            measurement_id, nbytes
        ):
            _LIVE_ACCUM.pop(measurement_id, None)
            return dataset

    # Qimchi-Connect returns read-only views of the message. Copy them so later
    # rows can be written into the accumulated snapshot.
    held = dataset.copy(deep=True)
    with _LIVE_ACCUM_LOCK:
        _LIVE_ACCUM[measurement_id] = {
            "dataset": held,
            "dim": rows["append_dim"],
            "rows": int(rows.get("rows_written", 0)),
            "started_at": info.get("started_at"),
            "nbytes": nbytes,
            "used": time.monotonic(),
        }
    return held.copy(deep=False)


def _merge_live_rows(
    measurement_id: str,
    info: Dict[str, Any],
    dataset: xr.Dataset,
    cached: Optional[Dict[str, Any]],
) -> Optional[xr.Dataset]:
    """
    Merge new rows into a cached snapshot.

    Return None if registration, shape, or variables no longer match.
    """
    rows = dataset.encoding.get("qimchi_connect_rows") or {}
    start = int(rows.get("rows_from", 0))
    if not start or cached is None:
        return None
    if cached.get("started_at") != info.get("started_at"):
        return None

    dim = rows.get("append_dim")
    base = cached["dataset"]
    if dim != cached.get("dim") or dim not in base.sizes:
        return None
    if int(rows.get("rows_total", -1)) != int(base.sizes[dim]):
        return None

    if any(name not in base.data_vars for name in dataset.data_vars):
        return None

    stop = int(rows.get("rows_written", start))
    if int(dataset.sizes.get(dim, 0)) != max(stop - start, 0):
        return None
    with _LIVE_ACCUM_LOCK:
        if stop > start:
            for name, var in dataset.variables.items():
                if name in base.indexes or dim not in var.dims or name not in base:
                    continue
                target = base.variables[name]
                target[{dim: slice(start, stop)}] = var.transpose(*target.dims).values
        base.attrs.update(dataset.attrs)
        cached["rows"] = stop
        base.encoding["qimchi_connect_rows"] = rows
        merged = base.copy(deep=False)
    logger.debug(
        "[live] %s: folded rows %d:%d of %s",
        measurement_id,
        start,
        stop,
        rows.get("rows_total"),
    )
    return merged


_EMPTY_SNAPSHOT_RETRIES = 3
_EMPTY_SNAPSHOT_WAIT = 0.05


def _fetch_live_snapshot(measurement_id: str, ws_url: Any, **extra: Any) -> xr.Dataset:
    """
    Fetch a snapshot, retrying briefly if it has no variables.

    Qanary sometimes empties its in-memory store before rewriting it.
    Qimchi-Connect 0.4.1 and older may return an empty snapshot during this
    interval.

    """
    dataset = live_client.open_live_measurement_sync(
        measurement_id, ws_url=ws_url, **extra
    )
    for _ in range(_EMPTY_SNAPSHOT_RETRIES):
        if dataset.data_vars:
            break
        time.sleep(_EMPTY_SNAPSHOT_WAIT)
        dataset = live_client.open_live_measurement_sync(
            measurement_id, ws_url=ws_url, **extra
        )
    return dataset


def _held_live_snapshot(measurement_id: str) -> Optional[xr.Dataset]:
    with _LIVE_ACCUM_LOCK:
        cached = _LIVE_ACCUM.get(measurement_id)
        return cached["dataset"].copy(deep=False) if cached else None


def _live_since_rows(measurement_id: str, info: Dict[str, Any]) -> Optional[int]:
    """Return the row to fetch from for this registration."""
    with _LIVE_ACCUM_LOCK:
        cached = _LIVE_ACCUM.pop(measurement_id, None)
        if cached is None:
            return None
        if cached.get("started_at") != info.get("started_at"):
            return None
        cached["used"] = time.monotonic()
        _LIVE_ACCUM[measurement_id] = cached
        # Refetch the last row because it may have been incomplete.
        return max(cached["rows"] - 1, 0) or None


class LiveMemoryProvider:
    """
    Provider for live datasets loaded through memory/WebSocket.

    This provider detects memory references with the "memory://" protocol and
    resolves them to live datasets based on measurement IDs. It attempts to
    load the dataset through a WebSocket connection for real-time access, and
    falls back to disk loading if the WebSocket is unavailable. The provider
    annotates the loaded dataset with source and measurement metadata for
    provenance. This allows users to access live datasets in a seamless way
    through Qimchi's dataset APIs, even if the underlying data is changing in
    real time or only partially available on disk.

    """

    name = "live_memory_provider"

    def supports(self, ref: str) -> bool:
        return normalize_memory_reference(ref) is not None

    def resolve_disk_path(self, ref: str) -> str:
        normalized = normalize_memory_reference(ref)
        if normalized is None:
            raise DatasetResolutionError(f"Not a memory reference: {ref}")

        measurement_id = extract_measurement_id(normalized)
        if not measurement_id:
            raise DatasetResolutionError(
                "Memory path must include a measurement id (memory://<id>)"
            )

        info = resolve_live_dataset(measurement_id)
        disk_path = info.get("disk_path")

        if not disk_path:
            try:
                from . import live_measurements

                measurement_info = live_measurements.get_measurement_info(
                    measurement_id
                )
                if measurement_info and measurement_info.fpath:
                    disk_path = measurement_info.fpath
            except Exception:
                disk_path = None

        if not disk_path:
            raise DatasetResolutionError(
                f"Live dataset {measurement_id} has no disk path available"
            )

        return str(disk_path)

    def _load_from_disk(
        self, ref: str, measurement_id: str, info: Dict[str, Any]
    ) -> LoadedData:
        if info.get("ended_at"):
            # The run is over and its data is on disk, so the rows held for
            # incremental polling are dead weight.
            forget_live_rows(measurement_id)

        disk_path = self.resolve_disk_path(ref)
        if "#" in disk_path:
            # Load a specific group, such as a measurement in an Elicit file.
            loaded = _select_provider(disk_path).load_sync(disk_path)
            if loaded.kind != "dataset":
                raise DatasetKindMismatchError(
                    f"Disk path of {measurement_id} is not a dataset: {disk_path}"
                )
            dataset, fmt, actual_path = loaded.obj, loaded.format, disk_path
        else:
            path = Path(disk_path)
            if not path.exists():
                raise DatasetResolutionError(
                    f"Resolved disk path does not exist for {measurement_id}: {path}"
                )
            fmt = _detect_filesystem_format(path)
            dataset = _load_xarray_dataset(path, fmt)
            actual_path = _sole_datatree_group(dataset, path, fmt)
            if actual_path is not None:
                dataset = DataTreeProvider().load_sync(actual_path).obj
            else:
                dataset, fmt = _prepare_quantify_dataset(dataset, fmt)
                actual_path = str(path)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=actual_path,
            loaded_from="disk",
            measurement_id=measurement_id,
            measurement_live_status=info.get("live_status"),
            measurement_ended_at=info.get("ended_at"),
        )
        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=actual_path,
            format=fmt,
            loaded_from="disk",
            metadata={
                "measurement_id": measurement_id,
                "ws_url": info.get("ws_url"),
                "live_status": info.get("live_status"),
                "ended_at": info.get("ended_at"),
            },
        )

    def load_sync(self, ref: str) -> LoadedData:
        normalized = normalize_memory_reference(ref)
        if normalized is None:
            raise DatasetResolutionError(f"Not a memory reference: {ref}")

        measurement_id = extract_measurement_id(normalized)
        if not measurement_id:
            raise DatasetResolutionError(
                "Memory path must include a measurement id (memory://<id>)"
            )

        info = resolve_live_dataset(measurement_id)
        ws_url = info.get("ws_url")

        if _ws_worth_trying(measurement_id, info):
            try:
                since_rows = _live_since_rows(measurement_id, info)
                # Older producers never create a row cache, so they receive no
                # start_row parameter.
                extra = {"since_rows": since_rows} if since_rows else {}
                dataset = _fetch_live_snapshot(measurement_id, ws_url, **extra)
                held = (
                    None if dataset.data_vars else _held_live_snapshot(measurement_id)
                )
                merged = (
                    None
                    if held is not None
                    else _merge_live_rows(
                        measurement_id, info, dataset, _LIVE_ACCUM.get(measurement_id)
                    )
                )
                if held is not None:
                    # Keep showing the last snapshot until the next refresh.
                    dataset = held
                elif merged is not None:
                    dataset = merged
                else:
                    if since_rows and (
                        dataset.encoding.get("qimchi_connect_rows") or {}
                    ).get("rows_from"):
                        # Rows that cannot be folded into what is held: start
                        # again from a whole snapshot rather than plot a gap.
                        dataset = _fetch_live_snapshot(measurement_id, ws_url)
                    dataset = _remember_live_rows(measurement_id, info, dataset)
                source = dataset.encoding.get("qimchi_connect_source", {})
                fmt = source.get("source_format", "live")
                dataset, fmt = _prepare_quantify_dataset(dataset, fmt)
                _annotate_dataset(
                    dataset,
                    source_ref=normalized,
                    actual_path=info.get("disk_path"),
                    loaded_from="memory",
                    measurement_id=measurement_id,
                    measurement_live_status=info.get("live_status"),
                    measurement_ended_at=info.get("ended_at"),
                )
                return LoadedData(
                    kind="dataset",
                    obj=dataset,
                    source_ref=normalized,
                    actual_path=info.get("disk_path"),
                    format=fmt,
                    loaded_from="memory",
                    metadata={
                        "measurement_id": measurement_id,
                        "ws_url": ws_url,
                        "live_status": info.get("live_status"),
                        "ended_at": info.get("ended_at"),
                        "source": source,
                    },
                )
            except Exception as exc:
                _note_ws_failure(measurement_id, info, exc)
                logger.info(
                    "WebSocket unavailable for '%s': %s. Falling back to disk.",
                    measurement_id,
                    exc,
                )

        return self._load_from_disk(normalized, measurement_id, info)

    async def load_async(self, ref: str) -> LoadedData:
        """Share concurrent and closely spaced fetches for one measurement."""
        measurement_id = extract_measurement_id(normalize_memory_reference(ref) or "")
        if not measurement_id:
            return await self._fetch(ref)

        # Drop expired cached datasets, including those no longer polled.
        now = time.monotonic()
        window = _live_poll_window()
        for key, (fetched_at, _loaded) in list(_live_poll_results.items()):
            if now - fetched_at >= window:
                del _live_poll_results[key]

        cached = _live_poll_results.get(measurement_id)
        if cached:
            return _with_own_attrs(cached[1])

        poll = _live_polls.get(measurement_id)
        if poll is None or poll.done():
            poll = asyncio.create_task(self._fetch(ref))
            _live_polls[measurement_id] = poll
            poll.add_done_callback(partial(_forget_live_poll, measurement_id))

        # One cancelled caller must not cancel the shared fetch.
        loaded = await asyncio.shield(poll)
        fetched_at = time.monotonic()
        _live_poll_results[measurement_id] = (fetched_at, loaded)
        # Expire the result when its reuse window closes, even without another poll.
        asyncio.get_running_loop().call_later(
            window, _expire_live_poll_result, measurement_id, fetched_at
        )
        return _with_own_attrs(loaded)

    async def _fetch(self, ref: str) -> LoadedData:
        normalized = normalize_memory_reference(ref)
        if normalized is None:
            raise DatasetResolutionError(f"Not a memory reference: {ref}")

        measurement_id = extract_measurement_id(normalized)
        if not measurement_id:
            raise DatasetResolutionError(
                "Memory path must include a measurement id (memory://<id>)"
            )

        info = resolve_live_dataset(measurement_id)
        ws_url = info.get("ws_url")

        if _ws_worth_trying(measurement_id, info):
            try:
                since_rows = _live_since_rows(measurement_id, info)
                # See the note in load_sync: not sent unless rows are held.
                extra = {"since_rows": since_rows} if since_rows else {}
                dataset = await live_client.open_live_measurement(
                    measurement_id, ws_url=ws_url, **extra
                )
                merged = _merge_live_rows(
                    measurement_id, info, dataset, _LIVE_ACCUM.get(measurement_id)
                )
                if merged is not None:
                    dataset = merged
                else:
                    if since_rows and (
                        dataset.encoding.get("qimchi_connect_rows") or {}
                    ).get("rows_from"):
                        # Rows that cannot be folded into what is held: start
                        # again from a whole snapshot rather than plot a gap.
                        dataset = await live_client.open_live_measurement(
                            measurement_id, ws_url=ws_url
                        )
                    dataset = _remember_live_rows(measurement_id, info, dataset)
                source = dataset.encoding.get("qimchi_connect_source", {})
                fmt = source.get("source_format", "live")
                dataset, fmt = _prepare_quantify_dataset(dataset, fmt)
                _annotate_dataset(
                    dataset,
                    source_ref=normalized,
                    actual_path=info.get("disk_path"),
                    loaded_from="memory",
                    measurement_id=measurement_id,
                    measurement_live_status=info.get("live_status"),
                    measurement_ended_at=info.get("ended_at"),
                )
                return LoadedData(
                    kind="dataset",
                    obj=dataset,
                    source_ref=normalized,
                    actual_path=info.get("disk_path"),
                    format=fmt,
                    loaded_from="memory",
                    metadata={
                        "measurement_id": measurement_id,
                        "ws_url": ws_url,
                        "live_status": info.get("live_status"),
                        "ended_at": info.get("ended_at"),
                        "source": source,
                    },
                )
            except Exception as exc:
                _note_ws_failure(measurement_id, info, exc)
                logger.info(
                    "WebSocket unavailable for '%s': %s. Falling back to disk.",
                    measurement_id,
                    exc,
                )

        return self._load_from_disk(normalized, measurement_id, info)


class NetcdfHdf5Provider:
    """
    Provider for NetCDF/HDF5 files loaded through xarray.

    This provider detects references to NetCDF or HDF5 files based on their suffix
    and attempts to load them through xarray's supported backends. It annotates
    the loaded dataset with source metadata for provenance. This allows users to
    load common scientific data formats in a consistent way through Qimchi's dataset APIs.

    """

    name = "netcdf_hdf5_provider"
    _suffixes = {".nc", ".h5", ".hdf5"}

    def supports(self, ref: str) -> bool:
        if is_memory_reference(ref):
            return False
        return Path(ref).suffix.lower() in self._suffixes

    def resolve_disk_path(self, ref: str) -> str:
        path = Path(ref)
        if not path.exists() or not path.is_file():
            raise DatasetResolutionError(f"Dataset file not found: {path}")
        return str(path)

    def _load(self, ref: str) -> LoadedData:
        path = Path(ref)
        if not path.exists() or not path.is_file():
            raise DatasetResolutionError(f"Dataset file not found: {path}")

        fmt = _detect_filesystem_format(path)
        dataset = _load_xarray_dataset(path, fmt)
        group_ref = _sole_datatree_group(dataset, path, fmt)
        if group_ref is not None:
            return DataTreeProvider().load_sync(group_ref)
        dataset, fmt = _prepare_quantify_dataset(dataset, fmt)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=str(path),
            loaded_from="disk",
        )
        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=str(path),
            format=fmt,
            loaded_from="disk",
            metadata={},
        )

    def load_sync(self, ref: str) -> LoadedData:
        return self._load(ref)

    async def load_async(self, ref: str) -> LoadedData:
        # Keep blocking dataset I/O off the event loop.
        return await asyncio.to_thread(self._load, ref)


class DataTreeProvider:
    """
    Provider for DataTree node references.

    This provider is intentionally fragment-driven and activates when the
    reference contains a DataTree node selector fragment:
    - #dt_path=/group/subgroup
    - #node=/group/subgroup
    - #/group/subgroup

    """

    name = "datatree_provider"
    _suffixes = {".zarr", ".nc", ".h5", ".hdf5"}

    def supports(self, ref: str) -> bool:
        if is_memory_reference(ref):
            return False
        if "#" not in ref:
            return False
        try:
            path, node_path = _parse_datatree_reference(ref)
        except Exception:
            return False
        return path.suffix.lower() in self._suffixes and node_path is not None

    def resolve_disk_path(self, ref: str) -> str:
        path, _ = _parse_datatree_reference(ref)
        return str(path)

    def load_sync(self, ref: str) -> LoadedData:
        path, node_path = _parse_datatree_reference(ref)
        if not path.exists():
            raise DatasetResolutionError(f"DataTree path does not exist: {path}")

        fmt = _detect_filesystem_format(path)
        dtree = _open_xarray_datatree(path, fmt)
        try:
            dataset = drop_length_one_axes(
                _extract_dataset_from_datatree(dtree, node_path)
            ).load()
            _annotate_dataset(
                dataset,
                source_ref=ref,
                actual_path=str(path),
                loaded_from="disk",
            )
            return LoadedData(
                kind="dataset",
                obj=dataset,
                source_ref=ref,
                actual_path=str(path),
                format=fmt,
                loaded_from="disk",
                metadata={"dt_path": node_path or "/"},
            )
        finally:
            # Dataset is loaded in-memory; safe to close underlying DataTree store.
            close_fn = getattr(dtree, "close", None)
            if callable(close_fn):
                close_fn()

    async def load_async(self, ref: str) -> LoadedData:
        return await asyncio.to_thread(self.load_sync, ref)


class FilesystemXarrayProvider:
    """
    Provider for generic filesystem paths that can be loaded through xarray.

    This provider detects references that are not memory references and attempts
    to load them through xarray's supported backends based on filesystem heuristics.

    """

    name = "filesystem_xarray_provider"

    def supports(self, ref: str) -> bool:
        return not is_memory_reference(ref)

    def resolve_disk_path(self, ref: str) -> str:
        return str(Path(ref))

    def _load(self, ref: str) -> LoadedData:
        path = Path(ref)
        if not path.exists():
            raise DatasetResolutionError(f"Dataset path does not exist: {path}")

        fmt = _detect_filesystem_format(path)
        if fmt == "unknown":
            raise UnsupportedDatasetFormatError(
                f"Unsupported dataset path/format: {path}"
            )
        if fmt in {"sqlite"}:
            raise UnsupportedDatasetFormatError(
                f"Format '{fmt}' support is scaffolded but not implemented yet: {path}"
            )

        dataset = _load_xarray_dataset(path, fmt)
        group_ref = _sole_datatree_group(dataset, path, fmt)
        if group_ref is not None:
            return DataTreeProvider().load_sync(group_ref)
        dataset, fmt = _prepare_quantify_dataset(dataset, fmt)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=str(path),
            loaded_from="disk",
        )
        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=str(path),
            format=fmt,
            loaded_from="disk",
            metadata={},
        )

    def load_sync(self, ref: str) -> LoadedData:
        return self._load(ref)

    async def load_async(self, ref: str) -> LoadedData:
        # Keep blocking dataset I/O off the event loop.
        return await asyncio.to_thread(self._load, ref)


class QcodesSqliteProvider:
    """
    Provider for QCoDeS SQLite database files.

    This provider detects references to QCoDeS SQLite databases
    based on their file suffix and an optional run_id fragment.
    It loads the specified run (or the latest run if no run_id is
    provided) from the database and converts it to an xarray Dataset.

    """

    name = "qcodes_sqlite_provider"
    _suffixes = {".db", ".sqlite"}

    def supports(self, ref: str) -> bool:
        if is_memory_reference(ref):
            return False
        try:
            path, _ = _parse_qcodes_reference(ref)
        except Exception:
            return False
        return path.suffix.lower() in self._suffixes

    def resolve_disk_path(self, ref: str) -> str:
        db_path, _ = _parse_qcodes_reference(ref)
        return str(db_path)

    def load_sync(self, ref: str) -> LoadedData:
        db_path, requested_run_id = _parse_qcodes_reference(ref)
        if not db_path.exists() or not db_path.is_file():
            raise DatasetResolutionError(f"QCoDeS database file not found: {db_path}")

        run_id = requested_run_id or _get_latest_qcodes_run_id(db_path)
        dataset = _load_qcodes_xarray_dataset(db_path, run_id)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=str(db_path),
            loaded_from="disk",
        )
        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=str(db_path),
            format="sqlite",
            loaded_from="disk",
            metadata={"run_id": run_id},
        )

    async def load_async(self, ref: str) -> LoadedData:
        return self.load_sync(ref)


class FlatFmtProvider:
    """
    Provider for flat tabular files like CSV, TXT, and DAT loaded through polars.

    This provider detects flat files based on their suffix and loads
    them into an xarray Dataset where each column is exposed as a
    coordinate.

    This allows simple tabular data to be easily loaded and accessed
    in a consistent way through Qimchi's dataset APIs, even if they
    don't conform to more complex formats like Zarr or NetCDF. The
    provider relies on the polars library for efficient CSV parsing
    and supports basic annotation of the loaded dataset with source
    metadata.

    """

    name = "flat_fmt_provider"
    _suffixes = {".csv", ".txt", ".dat"}

    def supports(self, ref: str) -> bool:
        return Path(ref).suffix.lower() in self._suffixes and not is_memory_reference(
            ref
        )

    def resolve_disk_path(self, ref: str) -> str:
        path = Path(ref)
        if not path.exists() or not path.is_file():
            raise DatasetResolutionError(f"Dataset file not found: {path}")
        return str(path)

    def load_sync(self, ref: str) -> LoadedData:
        path = Path(ref)
        if not path.exists() or not path.is_file():
            raise DatasetResolutionError(f"Dataset file not found: {path}")

        fmt = _detect_filesystem_format(path)
        dataset = _load_flat_table_dataset(path)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=str(path),
            loaded_from="disk",
        )

        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=str(path),
            format=fmt,
            loaded_from="disk",
            metadata={"columns": dataset.attrs.get("qimchi_all_columns", [])},
        )

    async def load_async(self, ref: str) -> LoadedData:
        return self.load_sync(ref)


class MatlabProvider:
    """
    Load MATLAB v4-v7 files with scipy.io.loadmat.

    See `_load_matlab_dataset` for how the file's arrays are laid out.

    """

    name = "matlab_provider"
    _suffixes = {".mat"}

    def supports(self, ref: str) -> bool:
        return Path(ref).suffix.lower() in self._suffixes and not is_memory_reference(
            ref
        )

    def resolve_disk_path(self, ref: str) -> str:
        path = Path(ref)
        if not path.exists() or not path.is_file():
            raise DatasetResolutionError(f"Dataset file not found: {path}")
        return str(path)

    def load_sync(self, ref: str) -> LoadedData:
        path = Path(self.resolve_disk_path(ref))
        dataset = _load_matlab_dataset(path)
        _annotate_dataset(
            dataset,
            source_ref=ref,
            actual_path=str(path),
            loaded_from="disk",
        )
        return LoadedData(
            kind="dataset",
            obj=dataset,
            source_ref=ref,
            actual_path=str(path),
            format="matlab",
            loaded_from="disk",
            metadata={},
        )

    async def load_async(self, ref: str) -> LoadedData:
        return await asyncio.to_thread(self.load_sync, ref)


# NOTE: These are the default built-in providers.
# NOTE: Custom providers can be registered at runtime and
# will take precedence over these based on registration order.
_BUILTIN_PROVIDERS: list[DataProvider] = [
    LiveMemoryProvider(),
    QcodesSqliteProvider(),
    FlatFmtProvider(),
    MatlabProvider(),
    DataTreeProvider(),
    NetcdfHdf5Provider(),
    FilesystemXarrayProvider(),
]
_CUSTOM_PROVIDERS: list[DataProvider] = []


def register_provider(provider: DataProvider, *, prepend: bool = False) -> None:
    if prepend:
        _CUSTOM_PROVIDERS.insert(0, provider)
    else:
        _CUSTOM_PROVIDERS.append(provider)


def clear_custom_providers() -> None:
    _CUSTOM_PROVIDERS.clear()


def _iter_providers() -> list[DataProvider]:
    return [*_CUSTOM_PROVIDERS, *_BUILTIN_PROVIDERS]


def _select_provider(ref: str) -> DataProvider:
    for provider in _iter_providers():
        try:
            if provider.supports(ref):
                return provider
        except Exception as exc:
            logger.warning(
                "Provider '%s' errored during supports(%s): %s",
                getattr(provider, "name", provider.__class__.__name__),
                ref,
                exc,
            )
    raise UnsupportedDatasetFormatError(
        f"No provider supports dataset reference: {ref}"
    )


def resolve_to_disk_path(ref: str) -> str:
    provider = _select_provider(ref)
    return provider.resolve_disk_path(ref)


def load_data_sync(ref: str) -> LoadedData:
    provider = _select_provider(ref)
    return _prepared(provider.load_sync(ref))


async def load_data_async(ref: str) -> LoadedData:
    provider = _select_provider(ref)
    return _prepared(await provider.load_async(ref))


def load_dataset_sync(ref: str) -> xr.Dataset:
    loaded = load_data_sync(ref)
    if loaded.kind != "dataset":
        raise DatasetKindMismatchError(f"Reference {ref} resolved to {loaded.kind}")
    return loaded.obj


async def load_dataset_async(ref: str) -> xr.Dataset:
    loaded = await load_data_async(ref)
    if loaded.kind != "dataset":
        raise DatasetKindMismatchError(f"Reference {ref} resolved to {loaded.kind}")
    return loaded.obj
