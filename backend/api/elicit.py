"""
Decode measurements saved by Elicit's ``XRDataBase``.

Elicit escapes spaces and dollar signs in NetCDF names, stores attributes as
JSON text, and records each point's wall-clock time in Unix seconds. Qimchi
recognises these files by their ``elicit version`` attributes.

"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any

import numpy as np
import xarray as xr

_NAME_ESCAPES = (("^SPCHSH^", " "), ("__DLRHSH__", "$"))
_VERSION_ATTRS = ("elicit version", "elicit release version")
_TIME_SUFFIX = " time"
_WALL_CLOCK_SECONDS = 1e8

ELICIT_MD = "elicit_md"
GATE_UNIT = "V"


def is_elicit(attrs: Any) -> bool:
    """Return whether dataset attributes identify an Elicit measurement."""
    return isinstance(attrs, dict) and any(key in attrs for key in _VERSION_ATTRS)


def display_name(name: Any) -> str:
    """Decode an Elicit variable, dimension, or group name."""
    text = str(name)
    for escaped, character in _NAME_ESCAPES:
        text = text.replace(escaped, character)
    return text


def _stored_name(name: str) -> str:
    for escaped, character in _NAME_ESCAPES:
        name = name.replace(character, escaped)
    return name


def _decode_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        # Elicit writes a few attributes, such as fname_root, as plain text.
        return value


def _decode_attrs(attrs: dict) -> dict:
    return {key: _decode_value(value) for key, value in attrs.items()}


def _plain(value: Any) -> Any:
    return value.tolist() if hasattr(value, "tolist") else str(value)


def _encode_attrs(attrs: dict) -> dict:
    return {key: json.dumps(value, default=_plain) for key, value in attrs.items()}


def _rename(dataset: xr.Dataset, convert=display_name) -> xr.Dataset:
    names = {str(name) for name in dataset.variables} | {str(d) for d in dataset.dims}
    renames = {name: convert(name) for name in names}
    renames = {
        old: new for old, new in renames.items() if new != old and new not in names
    }
    return dataset.rename(renames) if renames else dataset


def _elapsed_times(dataset: xr.Dataset, in_place: bool) -> xr.Dataset:
    """Convert time coordinates from Unix time to seconds since the first point."""
    elapsed = {}
    for name in map(str, dataset.coords):
        variable = dataset.variables[name]
        if not name.endswith(_TIME_SUFFIX) or variable.ndim == 0:
            continue
        if name.removesuffix(_TIME_SUFFIX) not in dataset.data_vars:
            continue
        if variable.dtype.kind != "f":
            continue
        values = variable.values
        start = float(np.fmin.reduce(values, axis=None))
        if not math.isfinite(start) or start < _WALL_CLOCK_SECONDS:
            continue
        attrs = {
            **variable.attrs,
            "units": "s",
            "start": datetime.fromtimestamp(start).isoformat(sep=" "),
        }
        # Modify writable loaded arrays in place because copying a large time
        # grid costs more than the rest of the decoding.
        if (
            not in_place
            or name in dataset.xindexes
            or values is not variable.data
            or not values.flags.writeable
        ):
            elapsed[name] = (variable.dims, values - start, attrs)
        else:
            values -= start
            variable.attrs = attrs
    return dataset.assign_coords(elapsed) if elapsed else dataset


def decode_dataset(dataset: xr.Dataset, *, in_place: bool = True) -> xr.Dataset:
    """
    Decode an Elicit measurement's names, attributes and times.

    Args:
        dataset (xr.Dataset): Dataset to decode.
        in_place (bool): Whether writable time arrays may be modified in place.
            Set to ``False`` when the arrays are shared with another dataset.

    Returns:
        xr.Dataset: Decoded dataset, or the original object when it was not
            written by Elicit.

    """
    if not is_elicit(dataset.attrs):
        return dataset
    dataset.attrs = _decode_attrs(dataset.attrs)
    for variable in dataset.variables.values():
        variable.attrs = _decode_attrs(variable.attrs)
    return _elapsed_times(_rename(dataset), in_place)


def encode_dataset(dataset: xr.Dataset) -> xr.Dataset:
    """
    Restore Elicit's escaped names and JSON-encoded attributes.

    NetCDF cannot mark a variable whose name holds a space as a coordinate.

    Args:
        dataset (xr.Dataset): Decoded Elicit dataset to encode.

    Returns:
        xr.Dataset: Encoded dataset, or the original object when it was not
            written by Elicit.

    """
    if not is_elicit(dataset.attrs):
        return dataset
    dataset = _rename(dataset, _stored_name)
    dataset.attrs = _encode_attrs(dataset.attrs)
    for variable in dataset.variables.values():
        variable.attrs = _encode_attrs(variable.attrs)
    return dataset


def _section(metadata: Any, key: str) -> Any:
    return metadata.get(key) if isinstance(metadata, dict) else None


def _recorded(entry: Any) -> Any:
    """Extract the value from an Elicit ``{data, time, dims}`` record."""
    return entry.get("data") if isinstance(entry, dict) and "data" in entry else entry


def gate_parameters(attrs: dict) -> dict[str, dict[str, Any]]:
    """Return saved gate values in Qanary Parameters Snapshot format."""
    gates = _section(attrs.get(ELICIT_MD), "gate")
    if not isinstance(gates, dict):
        return {}
    return {
        str(name): {"value": _recorded(entry), "unit": GATE_UNIT, "label": str(name)}
        for name, entry in gates.items()
    }


def _code(program: Any) -> str | None:
    code = _recorded(_section(program, "code"))
    if isinstance(code, list):
        code = "\n\n".join(str(cell) for cell in code)
    return code if isinstance(code, str) and code.strip() else None


def _duration(text: Any) -> Any:
    # Elicit formats durations like Python timedeltas: 0:01:44.997149.
    if not isinstance(text, str):
        return text
    return text.rsplit(".", 1)[0] if "." in text else text


def metadata_sections(attrs: dict, internal: frozenset) -> dict[str, Any]:
    """Arrange Elicit metadata into sections for the Metadata pane."""
    elicit_md = attrs.get(ELICIT_MD)
    summary = {
        label: value
        for label, value in (
            ("Name", attrs.get("name")),
            ("Date", attrs.get("date")),
            ("Duration", _duration(attrs.get("duration"))),
            ("Elicit release", attrs.get("elicit release version")),
            ("Elicit version", attrs.get("elicit version")),
        )
        if value not in (None, "")
    }
    sections: dict[str, Any] = {"Measurement": summary} if summary else {}
    gates = gate_parameters(attrs)
    if gates:
        sections["Gates"] = gates
    code = _code(_section(elicit_md, "program"))
    if code:
        sections["Code"] = code
    for label, key in (
        ("Instruments", "backend"),
        ("Parameters", "parameters"),
        ("User Metadata", "user_metadata"),
    ):
        value = _section(elicit_md, key)
        if value:
            sections[label] = value
    if attrs.get("program"):
        sections["Pulse Program"] = _decode_value(attrs["program"])

    shown = {
        "name",
        "date",
        "duration",
        "elicit release version",
        "elicit version",
        ELICIT_MD,
        "program",
    }
    for key in sorted(attrs):
        if key not in shown and key not in internal and key not in sections:
            sections[key] = attrs[key]
    return sections


def summary_attrs(attrs: dict) -> dict[str, Any]:
    """Return the Elicit values shown in the Basket summary."""
    out: dict[str, Any] = {}
    date = attrs.get("date")
    if isinstance(date, str) and date:
        out["Timestamp"] = date.rsplit(".", 1)[0]
    duration = _duration(attrs.get("duration"))
    if isinstance(duration, str) and duration:
        out["duration"] = duration
    return out
