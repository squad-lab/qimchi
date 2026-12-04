# Plotting live measurements

Qimchi can plot a measurement while it is still running: your script shares the dataset as it fills, and Qimchi redraws its plots automatically. When the measurement ends, Qimchi switches to the saved file without interrupting the plots.

Share the data through the [Qimchi-Connect](https://gitlab.com/squad-lab/qimchi-connect) Python package.

## Do you need Qimchi-Connect?

- **If you measure with [Qanary](https://qanary.squad-lab.org/)**, no. Qanary publishes every measurement for you, and it appears in Qimchi as soon as it starts.
- **If you measure with QCoDeS or Quantify**, yes. Qimchi-Connect has ready-made support for both; see below.
- **If you use anything else**, yes. Qimchi-Connect works with any code that can build an [Xarray Dataset](https://docs.xarray.dev/en/stable/generated/xarray.Dataset.html).

## Install it

Install Qimchi-Connect into the Python environment that runs your measurements:

```console
pip install qimchi-connect
```

Qimchi-Connect requires Python 3.13 or later. Qimchi itself needs nothing extra.

## Your first live measurement

Qimchi-Connect needs two things from your script: a unique measurement ID and a function that returns the current dataset. Wrap your measurement loop in `live_measurement`; the measurement remains live while the block runs:

```python
import threading
from pathlib import Path

import numpy as np
import xarray as xr
from qimchi_connect import live_measurement

plunger = np.linspace(-0.5, 0.5, 101)
barrier = np.linspace(0.0, 0.2, 41)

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
)
path = Path("coulomb_diamonds.zarr").resolve()
lock = threading.Lock()


def snapshot():
    with lock:
        return dataset.copy(deep=True)


with live_measurement(
    measurement_id="coulomb-diamonds-1",
    snapshot=snapshot,
    disk_path=path,
):
    for i, b in enumerate(barrier):
        # Replace this line with your instrument reads.
        row = 1e-9 * np.cos(20 * plunger) ** 2 * (1 + b)
        with lock:
            dataset["current"][i] = row
        dataset.to_zarr(path, mode="w")
```

Run the script with Qimchi open. The measurement appears under **Live** on Qimchi's sidebar and is added to the Basket automatically. Its heat map fills in row by row.

The `live_measurement` arguments are:

- **`measurement_id`**: it must be unique, so include a run number or a UUID. If your dataset has a `Measurement ID` attribute, use the same value here.
- **`snapshot`**: the function Qimchi-Connect calls whenever Qimchi asks for new data. It runs concurrently with the measurement loop, so use a lock and return a copy to prevent Qimchi from receiving a partially updated dataset.
- **`disk_path`**: where your script saves the measurement. When the measurement ends, Qimchi switches to this file. Give the full path, as `Path(...).resolve()` does: Qimchi does not run in your script's folder, so a relative path may point elsewhere.

The measurement ends when the `with` block exits, including after an error or interruption.

The dataset is an ordinary Xarray Dataset. The labels, units, and attributes described in [Writing Qimchi-friendly datasets](https://qimchi.squad-lab.org/docs/custom-datasets/) work the same way for live measurements.

## What you see in Qimchi

- **The Live pane** on the sidebar lists currently running measurements. Add one to the Basket as you would a file. **Hide from Live Measurements** removes a run from the list without stopping it.
- **New live measurements are added to the Basket automatically.** You can turn this off under Settings > Live.
- **Plots refresh automatically**, as often as every 300 ms when Qimchi is not busy. Settings > Live controls the minimum interval.
- **LineCut can follow the newest line** of a live heat map, so you can watch each line as it is measured.
- **Show only live and pinned plots** on the Viewer's ribbon hides every other plot until you select it again.

## QCoDeS

A QCoDeS database cannot be read safely from another thread while the measurement writes to it, so a plain `snapshot` function cannot read the run. `QCoDeSSnapshotProvider` handles this automatically. Pass results through it:

```python
from qimchi_connect import QCoDeSSnapshotProvider, live_measurement

with meas.run() as datasaver:
    live = QCoDeSSnapshotProvider(datasaver)
    with live_measurement(f"qcodes-{datasaver.dataset.captured_run_id}", live):
        for voltage in voltages:
            dac.ch1.set(voltage)
            live.add_result((dac.ch1, voltage), (dmm.v1, dmm.v1.get()))
```

`live.add_result` takes the same arguments as `datasaver.add_result`, and the run is saved to the QCoDeS database as usual. Once it has ended, open it from the database in the Explorer.

## Quantify

For Quantify, `QuantifySnapshotProvider` reads the data file that `MeasurementControl` writes for the run. It needs the run's TUID. Install it with:

```console
pip install "qimchi-connect[quantify]"
```

Quantify creates the TUID inside `MC.run()`, so initialize the provider from a second thread after the TUID becomes available. See the [Quantify example](https://gitlab.com/squad-lab/qimchi-connect/-/blob/main/examples/quantify_measurement.py).

## Measurements that change earlier points

Qimchi normally fetches only the rows added since its last request, which keeps large measurements fast. If your measurement changes existing points, for example by averaging repeated sweeps into the same rows, set `append_only=False` so Qimchi fetches the full dataset each time:

```python
with live_measurement("averaged-sweep-3", snapshot, append_only=False):
    run_measurement()
```

## If the measurement doesn't appear

- **Run your script and Qimchi on the same computer, as the same user.** Qimchi finds live measurements through a small file in `~/.qimchi`, which both use. If you have set `QIMCHI_HOME`, set it to the same folder for both.
- **Check the Live pane.** A measurement there may be missing from the Basket because automatic adding is disabled under Settings > Live, or because the Basket is full.
- **Check that `snapshot` returns a dataset.** If it raises an error, Qimchi-Connect logs it in your script's output.

Measurements left open when a script is killed are removed automatically once they become stale. To remove them manually, run:

```console
qimchi-connect cleanup
```

---

## More

- The [Qimchi-Connect README](https://gitlab.com/squad-lab/qimchi-connect) describes every option.
- The [examples](https://gitlab.com/squad-lab/qimchi-connect/-/tree/main/examples) cover plain Python, QCoDeS, and Quantify.
- [PROTOCOL.md](https://gitlab.com/squad-lab/qimchi-connect/-/blob/main/PROTOCOL.md) describes the communication protocol.
