# Writing Qimchi-friendly datasets

Qimchi supports most common measurement data formats: QCoDeS databases, Quantify runs, NetCDF, Zarr, HDF5, CSV, and MATLAB files. The available plotting and metadata features depend on what your measurement script stores: the swept and measured values, their units, and the measurement metadata.

This page describes how to write a dataset that uses all of Qimchi's features. It follows the layout of [Qanary](https://qanary.squad-lab.org/), but works with any measurement code. Qanary already writes the metadata in the format described here.

## What you get

When a dataset follows this guide, Qimchi provides the following without additional setup:

- by default, a heat map or a line plot as soon as you add the measurement to the Basket
- axis titles with names and units, and values shown with SI prefixes, such as 250 mV or 1.2 nA
- units that carry through filters; for example, the derivative of current in amperes (A) with respect to voltage in volts (V) is shown in siemens (S)
- plot titles showing the experiment name, measurement ID, and device
- the measurement's details in the Explorer and on exported images
- instrument settings you can pin beside your plots
- hearts, tags, and notes that stay with the measurement when you rename or move the file

## The short version

Qimchi is designed to work well with [Xarray Datasets](https://docs.xarray.dev/en/stable/generated/xarray.Dataset.html) in which:

1. every swept value is a coordinate and every measured value is a data variable
2. every coordinate and variable has a `label` and a `unit`
3. the dataset has a few attributes that describe the measurement, including a unique `Measurement ID`
4. instrument settings are stored in a `Parameters Snapshot` attribute

The sections below explain each point, with a complete example after them.

## 1. Coordinates and data variables

Give each swept parameter its own dimension, with the swept values as its coordinate. Store each measured quantity as a data variable over those dimensions. For example, consider the following run, measuring current while sweeping a barrier gate slowly and a plunger gate quickly:

```python
dataset = xr.Dataset(
    data_vars={"current": (("barrier", "plunger"), values)},
    coords={"barrier": barrier_voltages, "plunger": plunger_voltages},
)
```

Qimchi treats coordinates as the axes you can plot against and data variables as the values you plot. When a variable depends on two coordinates, Qimchi draws it as a heat map; otherwise it draws a line plot.

A few things make this work better:

- **Put the slow axis first and the fast axis last.** A heat map draws the last dimension along x, so `("barrier", "plunger")` puts the plunger gate along x, with one row per barrier step.
- **Use real values, not step numbers.** A dimension without a coordinate is plotted against 0, 1, 2, and so on.
- **Create the whole grid at the start, filled with NaN.** Qimchi shows the points measured so far and leaves the rest empty, so an aborted measurement still opens and plots.
- **Store every measured quantity in the same dataset.** If you measure a current and a voltage at each point, make them both data variables. You can then plot either one, or both, from the same measurement.

## 2. Labels and units

Add a `label` and a `unit` attribute to every coordinate and data variable:

```python
dataset["current"].attrs.update(label="Drain current", unit="A")
dataset["plunger"].attrs.update(label="Plunger gate", unit="V")
```

The label becomes the axis title. Without one, Qimchi shows the variable's name. Qimchi also reads the names `long_name` and `units`, which many other tools write.

Store values in the unit you name. If you store `0.002` with the unit `V`, Qimchi shows 2 mV. If you store `2` with the unit `mV`, it also shows 2 mV.

### Smart units

Qimchi uses the stored unit wherever a value appears. Automatic conversion works only for recognized units, which are listed below.

- **Prefixes follow your data.** Axis titles, tick labels, hover labels, the color bar, and pinned parameters each get a suitable prefix, from yocto (y) to yotta (Y). Zoom into a sweep in V, and the axis switches to mV, then µV.
- **Filters work out the new unit.** For example, the derivative of a current in A by a gate voltage in V is shown in S, the inverse of a resistance in Ω is shown in S, and an FFT along a gate in V shows its frequency axis in 1/V.
- **Conductance quanta.** The Scale filter can divide a conductance by e²/h or 2e²/h, or a resistance by h/e², and label the result accordingly.

Qimchi recognizes these units:

- **SI units:** `A`, `V`, `s`, `Hz`, `K`, `T`, `m`, `g`, `mol`, `cd`, `C`, `F`, `H`, `J`, `Pa`, `Wb`, `rad`, `Ω`, `S`, and `W`.
- **Prefixes** from `y` to `Y`, written in front of the unit: `mV`, `nA`, `GHz`, `mK`. Write micro as `µ` or `u`, so `uV` is read as µV.
- **A few spelled-out names:** `volt`, `amp`, `ampere`, `ohm`, `siemens`, and `second`, singular or plural. They are shown as symbols.
- **Combinations:** `*` or `·` multiplies, `/` divides, and `^` raises to a power, as in `A/V`, `V*A`, or `1/T`. Everything after a `/` is in the denominator, so `A/V*s` means A/(V·s). Combinations that make up a named unit are shown by their name: `V/A` as Ω, `A/V` as S, `V*A` as W, and `1/s` as Hz.
- **`a.u.`** for arbitrary units, also accepted as `arb`, `arb.`, or `a.u`. It is never given a prefix.

Any other unit, such as `dBm`, `°C`, `deg`, `counts`, `e^2/h`, or `Φ0`, is shown exactly as you wrote it. Qimchi doesn't add prefixes to it, and filters can only write it out as it is, so the derivative of `counts` by `V` is shown as "counts / V". If you can, convert such values to one of the units above when you save them; for example, store a conductance in S rather than in units of e²/h, and let the Scale filter show it in e²/h when you need it.

The list of recognized units is part of Qimchi itself. If you need another one, [open an issue](https://gitlab.com/squad-lab/qimchi/-/issues) and we'll look into adding it.

## 3. Measurement details

Add these attributes to the dataset itself:

```python
dataset.attrs.update(
    {
        "Measurement ID": f"{run_number}-{uuid.uuid4()}",
        "Timestamp": datetime.now().astimezone().isoformat(),
        "Experiment Name": "Coulomb diamonds",
        "Sample Name": "D3",
        "Device Type": "SET",
        "Wafer ID": "W12",
        "Cryostat": "Fridge A",
    }
)
```

Qimchi shows them in the Explorer when you select a measurement, and in the details block on exported images. Leave out any that don't apply to you.

- **`Measurement ID`** identifies the measurement. Hearts, tags, and notes are attached to it, so they remain associated after the file is renamed or moved. Create it once when the measurement starts and never change it. Any unique text works; Qanary uses a run number followed by a UUID. Without an ID, Qimchi identifies the file by its contents. This survives renaming, moving, or rewriting the file in place, but not changing and moving it at the same time. Identical copies without an ID also share hearts, tags, and notes.
- **`Timestamp`** records when the measurement started. Qimchi shows it in the corner of each plot. Store a time-zone-aware value in ISO 8601 format, as returned by `datetime.now().astimezone().isoformat()`.
- **`Experiment Name`** and **`Measurement ID`** together make the plot title, followed by the device, wafer, and sample. A Qanary-style ID is shortened in the title, so `7-3f2a9c1e-0b4d-...` is shown as `7-3f2a9c1e*`.

Use these names exactly as written here, with the spaces and capitals.

## 4. Instrument settings

Store the instrument settings used during the measurement, such as bias voltage, magnetic field, or temperature, in a `Parameters Snapshot` attribute. Map each parameter name to its label, value, and unit:

```python
dataset.attrs["Parameters Snapshot"] = json.dumps(
    {
        "bias": {"label": "Bias voltage", "value": 0.0005, "unit": "V"},
        "field": {"label": "Magnetic field", "value": 0.1, "unit": "T"},
    }
)
```

You can browse these values in the Metadata panel and pin any of them. Pinned parameters remain beside your plots and continue to show values from the measurement where they were pinned, for example, "Bias voltage 500 µV".

Qanary writes three additional metadata sections that Qimchi shows in the Metadata panel:

- `Sweeps`: what was swept, over which range, and with how many points
- `Extra Metadata`: anything else you want to keep with the measurement, such as the operator or a comment
- `Instruments Snapshot`: the full settings of every instrument

Each value can be a dictionary or a JSON string. Qimchi shows nested values as expandable sections.

> **Note:** once a dataset has any of these four sections, the Metadata panel shows only those sections. Put any other information you want to see there in `Extra Metadata`. The measurement details from step 3 are shown in the Explorer either way.

## 5. Saving

Save each measurement to its own Zarr or NetCDF file:

```python
dataset.to_zarr("coulomb_diamonds.zarr", mode="w")
```

Qanary writes measurements to an in-memory Zarr store and periodically saves them to disk as NetCDF files, including when a measurement finishes. Save periodically, for example after each row, so the file remains useful if the measurement exits early. To keep several related measurements in one file, save each one as a group of an [Xarray DataTree](https://docs.xarray.dev/en/stable/user-guide/hierarchical-data.html); Qimchi lists each group as its own measurement. Give each group its own `Measurement ID`, and don't put one on the file's root group: every group takes the root's attributes, so they would all share its ID.

## A complete example

This instrument-free example writes a dataset containing everything described on this page:

```python
import json
import uuid
from datetime import datetime

import numpy as np
import xarray as xr

plunger = np.linspace(-0.5, 0.5, 101)  # fast axis, in V
barrier = np.linspace(0.0, 0.2, 41)  # slow axis, in V

dataset = xr.Dataset(
    data_vars={
        "current": (
            ("barrier", "plunger"),
            np.full((barrier.size, plunger.size), np.nan),
            {"label": "Drain current", "unit": "A"},
        ),
    },
    coords={
        "barrier": ("barrier", barrier, {"label": "Barrier gate", "unit": "V"}),
        "plunger": ("plunger", plunger, {"label": "Plunger gate", "unit": "V"}),
    },
    attrs={
        "Measurement ID": f"1-{uuid.uuid4()}",
        "Timestamp": datetime.now().astimezone().isoformat(),
        "Experiment Name": "Coulomb diamonds",
        "Sample Name": "D3",
        "Device Type": "SET",
        "Wafer ID": "W12",
        "Cryostat": "Fridge A",
        "Parameters Snapshot": json.dumps(
            {
                "bias": {"label": "Bias voltage", "value": 0.0005, "unit": "V"},
                "field": {"label": "Magnetic field", "value": 0.1, "unit": "T"},
            }
        ),
        "Extra Metadata": json.dumps({"operator": "Ada", "comment": "First cooldown"}),
    },
)

for i, b in enumerate(barrier):
    # Replace this line with your instrument reads.
    row = 1e-9 * np.cos(20 * plunger) ** 2 * (1 + b)
    dataset["current"][i] = row
    dataset.to_zarr("coulomb_diamonds.zarr", mode="w")
```

Open the folder containing `coulomb_diamonds.zarr` in Qimchi's Explorer and add the measurement to the Basket. Qimchi plots the drain current in nA, with the plunger gate along x and the barrier gate along y, and titles the plot with the experiment and measurement.

## Other measurement packages

Qimchi reads QCoDeS and Quantify runs directly and extracts most of the metadata described above. A few conventions improve the results:

- **QCoDeS:** give every parameter a `label` and a `unit`, and use descriptive experiment and sample names. Qimchi uses them for axis and plot titles. It identifies each run by its GUID, so hearts, tags, and notes remain attached to it.
- **Quantify:** give settables and gettables a `label` and a `unit`, and name each run. Qimchi rebuilds Quantify's flat points as a grid and identifies each run by its TUID, so hearts, tags, and notes remain attached to it.

To add details these packages do not store, such as the wafer or cryostat, add the attributes from step 3 when you export a run, or write a dataset as shown above.

## Live measurements

To plot a measurement while it runs, publish the dataset from your script with Qimchi-Connect. See [Plotting live measurements](https://qimchi.squad-lab.org/docs/live-measurements/) for instructions. Qimchi adds the run to its Basket and redraws plots automatically.

## Checklist

- Each swept value is a coordinate, with the slow axis first.
- Each measured value is a data variable over those coordinates.
- Every coordinate and variable has a `label` and a `unit`, written as an SI symbol where there is one.
- The dataset has a `Measurement ID` that is created once and never changes.
- It has a `Timestamp` with a time zone and an `Experiment Name`.
- Instrument settings are in `Parameters Snapshot`, with a label, value, and unit for each.
- Other information you want to keep is in `Extra Metadata`.
- Each measurement is saved to its own Zarr or NetCDF file, or its own DataTree group, as it runs.
