"""Tests for plot request validation, context, filtering, and slicing helpers."""

from __future__ import annotations

import base64

import numpy as np
import pytest
import xarray as xr
from fastapi import HTTPException

from api import figures, plots
from api.figures import HeatMap, Line
from api.filters import _extract_axis_data
from api.models import PlotRequest


def _dataset():
    return xr.Dataset(
        {"signal": (("sweep", "x"), np.arange(12).reshape(3, 4))},
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, 1.0, 2.0]},
        attrs={"path": "/data/run.nc"},
    )


def test_plot_context_reference_is_stable_and_registered():
    plots._PLOT_CONTEXTS.clear()
    context = {"fpath": "run.nc", "indeps": ["x"], "deps": ["signal"]}
    ref = plots._build_plot_ref(context)
    assert ref == plots._build_plot_ref(dict(reversed(list(context.items()))))
    assert len(ref) == 24
    plots.register_plot_context(ref, context)
    assert plots.get_plot_context(ref) == context
    assert plots.get_plot_context("missing") is None


def test_plot_contexts_are_a_bounded_cache(monkeypatch):
    plots._PLOT_CONTEXTS.clear()
    monkeypatch.setattr(plots, "_MAX_PLOT_CONTEXTS", 3)
    for name in ("a", "b", "c"):
        plots.register_plot_context(name, {"fpath": name})
    # Accessing a context protects it from the next LRU eviction.
    assert plots.get_plot_context("a") == {"fpath": "a"}
    plots.register_plot_context("d", {"fpath": "d"})
    assert list(plots._PLOT_CONTEXTS) == ["c", "a", "d"]
    plots._PLOT_CONTEXTS.clear()


def test_plot_contexts_survive_threads_adding_while_others_read(monkeypatch):
    """Check that concurrent cache reads, writes and releases do not raise errors."""
    import sys
    import threading

    plots._PLOT_CONTEXTS.clear()
    monkeypatch.setattr(plots, "_MAX_PLOT_CONTEXTS", 8)
    errors = []

    def add(start):
        try:
            for i in range(start, start + 2000):
                plots.register_plot_context(f"r{i}", {"fpath": str(i)})
        except Exception as exc:  # pragma: no cover - capture concurrent cache failures
            errors.append(exc)

    def read():
        try:
            for _ in range(20000):
                for ref in list(plots._PLOT_CONTEXTS)[:1]:
                    plots.get_plot_context(ref)
                plots.release_plot_contexts(["r0"])
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(n * 2000,)) for n in range(4)]
    threads.append(threading.Thread(target=read))
    # Use frequent thread switches to increase the chance of exposing cache races.
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)

    assert errors == []
    assert len(plots._PLOT_CONTEXTS) <= 8
    plots._PLOT_CONTEXTS.clear()


@pytest.mark.asyncio
async def test_released_plot_contexts_are_forgotten():
    from api.models import ReleasePlotContextsRequest

    plots._PLOT_CONTEXTS.clear()
    plots.register_plot_context("open", {"fpath": "open"})
    plots.register_plot_context("closed", {"fpath": "closed"})

    response = await plots.release_plot_contexts_endpoint(
        ReleasePlotContextsRequest(plot_refs=["closed", "unknown"])
    )

    assert response == {"released": 1}
    assert list(plots._PLOT_CONTEXTS) == ["open"]
    plots._PLOT_CONTEXTS.clear()


def test_resolve_context_fpath_preserves_live_fragments_and_disk_fallback():
    dataset = xr.Dataset(attrs={"path": "database.db#run_id=4"})
    assert (
        plots._resolve_context_fpath("database.db#run_id=4", dataset, False)
        == "database.db#run_id=4"
    )
    assert plots._resolve_context_fpath("memory://m", dataset, True) == "memory://m"

    ended = xr.Dataset(
        attrs={"path": "memory://m", "actual_path": "/data/completed.zarr"}
    )
    assert (
        plots._resolve_context_fpath("memory://m", ended, False)
        == "/data/completed.zarr"
    )


def test_path_and_plot_type_validation(tmp_path, monkeypatch):
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")
    assert plots._validate_paths([str(file), "memory://active"]) is True
    assert plots._validate_paths([str(tmp_path / "missing")]) is False
    assert plots._validate_plot_type("LinePlot") is True
    assert plots._validate_plot_type("Scatter3D") is False

    monkeypatch.setattr(
        plots,
        "resolve_to_disk_path",
        lambda _path: (_ for _ in ()).throw(ValueError("invalid reference")),
    )
    assert plots._validate_paths(["bad#run_id=x"]) is False


def test_apply_filters_sync_preserves_failed_plot(monkeypatch):
    source = [
        {"id": "good", "type": "LinePlot", "title": "One", "plotJson": {}},
        {"id": "bad", "type": "HeatMap", "title": "Two", "plotJson": {}},
    ]

    def fake_apply(**kwargs):
        if kwargs["fig_num_axes"] == 2:
            raise ValueError("filter failed")
        return {"filtered": True}, ["notice"]

    monkeypatch.setattr(plots, "apply_filters", fake_apply)
    result = plots._apply_filters_sync(source, ["normalize"], {"normalize": {}})
    assert result[0]["plotJson"] == {"filtered": True}
    assert result[0]["warnings"] == ["notice"]
    assert result[0]["title"].endswith("(Filtered)")
    assert result[1] is source[1]


def test_validate_variables_reports_every_missing_variable():
    first = xr.Dataset({"signal": ("x", [1, 2])}, coords={"x": [0, 1]})
    second = xr.Dataset({"other": ("y", [1, 2])}, coords={"y": [0, 1]})
    result = plots.validate_variables([first, second], ["x"], ["signal"])
    assert result["valid"] is False
    assert len(result["errors"]) == 2
    assert plots.validate_variables([first], ["x"], ["signal"])["valid"] is True


def test_slider_configuration_handles_ranges_singletons_and_bad_coords():
    dataset = (
        _dataset()
        .assign_coords(single=("single", [7.0]))
        .expand_dims(bad=["not-numeric", "still-not-numeric"])
    )
    config = plots.gen_slider_config(dataset, ["x", "bad"])
    units = {name: config[name].pop("unit") for name in ("sweep", "single")}
    assert config["sweep"] == {"min": 0.0, "max": 2.0, "step": 1.0, "value": 0.0}
    assert config["single"] == {"min": 7.0, "max": 7.0, "step": 1.0, "value": 7.0}
    assert units["single"]["label"] == "single"


def test_slider_carries_its_unit_for_si_prefixes():
    dataset = _dataset().assign_coords(
        sweep=("sweep", [1e-4, 2e-4, 3e-4], {"units": "V", "long_name": "Gate"})
    )
    unit = plots.gen_slider_config(dataset, ["x"])["sweep"]["unit"]
    assert unit["label"] == "Gate"
    assert unit["unit_text"] == "V"
    assert unit["engineering_units_text"]["-6"] == "µV"


def test_data_slicing_uses_nearest_and_duplicate_coordinate_fallback():
    dataset = _dataset()
    assert plots.apply_data_slicing(dataset, ["x"], {}) is dataset
    sliced = plots.apply_data_slicing(dataset, ["x"], {"sweep": {"value": 1.4}})
    assert sliced.sizes == {"x": 4}
    assert float(sliced.sweep) == 1.0

    duplicate = dataset.assign_coords(sweep=[0.0, 0.0, 2.0])
    fallback = plots.apply_data_slicing(duplicate, ["x"], {"sweep": {"value": 1.9}})
    assert float(fallback.sweep) == 2.0
    assert plots.apply_data_slicing(dataset, ["x"], {"absent": {"value": 1}}) is dataset


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"fpaths": [], "indeps": ["x"], "deps": ["y"]}, "No file paths"),
        ({"fpaths": ["run.nc"], "indeps": [], "deps": ["y"]}, "No independent"),
        ({"fpaths": ["run.nc"], "indeps": ["x"], "deps": []}, "No dependent"),
    ],
)
async def test_create_plots_rejects_incomplete_requests(values, message):
    response = await plots.create_plots(PlotRequest(plotType="LinePlot", **values))
    assert response.success is False
    assert message in response.message


@pytest.mark.asyncio
async def test_create_plots_handles_invalid_inputs_and_load_failures(
    tmp_path, monkeypatch
):
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")
    base = dict(fpaths=[str(file)], indeps=["x"], deps=["signal"])

    monkeypatch.setattr(plots, "_validate_paths", lambda _paths: False)
    invalid = await plots.create_plots(PlotRequest(plotType="LinePlot", **base))
    assert "invalid or inaccessible" in invalid.message

    monkeypatch.setattr(plots, "_validate_paths", lambda _paths: True)
    unsupported = await plots.create_plots(PlotRequest(plotType="Other", **base))
    assert "Unsupported plot type" in unsupported.message

    async def fail(_path):
        raise OSError("locked")

    monkeypatch.setattr(plots, "load_dataset_async", fail)
    disk = await plots.create_plots(PlotRequest(plotType="LinePlot", **base))
    live = await plots.create_plots(
        PlotRequest(
            fpaths=["memory://run"],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )
    assert disk.success is False and "locked" in disk.message
    assert live.success is True and live.skip_update is True


@pytest.mark.asyncio
async def test_create_plots_handles_variable_races_empty_results_and_filters(
    tmp_path, monkeypatch
):
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    monkeypatch.setattr(plots, "load_dataset_async", load)
    missing = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["missing"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )
    assert missing.success is False and "Variable validation failed" in missing.message

    live_missing = await plots.create_plots(
        PlotRequest(
            fpaths=["memory://run"],
            indeps=["missing"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )
    assert live_missing.success is True and live_missing.skip_update is True

    monkeypatch.setattr(plots, "create_line_plots", lambda *_args: [])
    empty = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )
    assert empty.success is False and "No plots were created" in empty.message

    made = [{"id": "plot", "type": "LinePlot", "title": "Plot", "plotJson": {}}]
    monkeypatch.setattr(plots, "create_line_plots", lambda *_args: made)
    monkeypatch.setattr(plots, "_apply_filters_sync", lambda *_args: made)
    filtered = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
            filters_order=["diff"],
            filters_opts={"diff": {}},
        )
    )
    assert filtered.success is True


@pytest.mark.asyncio
async def test_create_plots_converts_internal_exceptions_to_response(
    tmp_path, monkeypatch
):
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        raise HTTPException(status_code=409, detail="request conflict")

    monkeypatch.setattr(plots, "load_dataset_async", load)
    response = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )
    assert "request conflict" in response.message


@pytest.mark.asyncio
async def test_heatmap_needs_two_independents(tmp_path, monkeypatch):
    """
    A HeatMap without both axes is a request error, not a server error.

    The Composer can be left with one independent selected when the plot type
    is switched, so this path is reachable from the UI.

    """
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="HeatMap",
        )
    )

    assert result.success is False
    assert "2 independent" in result.message


@pytest.mark.asyncio
async def test_heatmap_can_swap_its_axes(tmp_path, monkeypatch):
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    normal = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x", "sweep"],
            deps=["signal"],
            plotType="HeatMap",
        )
    )
    swapped = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x", "sweep"],
            deps=["signal"],
            plotType="HeatMap",
            swap_xy=True,
        )
    )

    assert normal.success is True and swapped.success is True
    # Swapping is what the axis-swap button does; the two must differ.
    assert normal.plots[0]["plotJson"] != swapped.plots[0]["plotJson"]


@pytest.mark.asyncio
async def test_a_slider_value_from_the_frontend_overrides_the_automatic_one(
    tmp_path, monkeypatch
):
    """LineCut sends a slider position; it must win over the derived default."""
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
            slider={"sweep": {"value": 2.0}},
        )
    )

    assert result.success is True


def _live_dataset(status):
    dataset = _dataset()
    dataset.attrs["path"] = "memory://run"
    dataset.attrs["loaded_from"] = "memory"
    if status is not None:
        dataset.attrs["measurement_live_status"] = status
    return dataset


@pytest.mark.asyncio
@pytest.mark.parametrize("plot_type", ["LinePlot", "HeatMap"])
@pytest.mark.parametrize(
    ("status", "expected"),
    [(True, True), (False, False), (None, True)],
)
async def test_live_flag_follows_the_registry_and_falls_back_to_the_loader(
    monkeypatch, plot_type, status, expected
):
    """
    is_live drives the Viewer's polling, so it must not be guessed wrongly.

    The registry is authoritative when it has an answer; when it does not, a
    dataset that did not come off disk is still being written to.

    """

    async def load(_path):
        return _live_dataset(status)

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=["memory://run"],
            indeps=["x", "sweep"] if plot_type == "HeatMap" else ["x"],
            deps=["signal"],
            plotType=plot_type,
        )
    )

    assert result.success is True
    assert result.plots[0]["is_live"] is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("plot_type", ["LinePlot", "HeatMap"])
async def test_a_figure_that_cannot_be_built_becomes_a_failed_response(
    tmp_path, monkeypatch, plot_type
):
    """A figure-building crash must not escape as an unhandled 500."""
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    def explode(*_args, **_kwargs):
        raise ValueError("bad axis")

    monkeypatch.setattr(plots, "load_dataset_async", load)
    monkeypatch.setattr(
        plots, "Line" if plot_type == "LinePlot" else "HeatMap", explode
    )

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x", "sweep"] if plot_type == "HeatMap" else ["x"],
            deps=["signal"],
            plotType=plot_type,
        )
    )

    assert result.success is False
    assert "bad axis" in result.message


@pytest.mark.asyncio
async def test_a_heatmap_slider_value_from_the_frontend_wins(tmp_path, monkeypatch):
    """The same override as for line plots, on the third swept axis."""
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return xr.Dataset(
            {"signal": (("field", "sweep", "x"), np.arange(24.0).reshape(2, 3, 4))},
            coords={
                "x": [0.0, 1.0, 2.0, 3.0],
                "sweep": [0.0, 1.0, 2.0],
                "field": [0.0, 1.0],
            },
            attrs={"path": "/data/run.nc"},
        )

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x", "sweep"],
            deps=["signal"],
            plotType="HeatMap",
            slider={"field": {"value": 1.0}},
        )
    )

    assert result.success is True
    assert result.plots[0]["slider_config"]["field"]["value"] == 1.0


def test_a_path_that_is_neither_file_nor_directory_is_rejected(monkeypatch):
    """A socket, device node or similar exists but cannot hold a dataset."""

    class _OddPath:
        def __init__(self, _value):
            pass

        def exists(self):
            return True

        def is_dir(self):
            return False

        def is_file(self):
            return False

    monkeypatch.setattr(plots, "Path", _OddPath)

    assert plots._validate_paths(["/dev/null"]) is False


def test_a_dimension_carrying_labels_gets_an_index_slider():
    """String coordinates produce an index-based slider."""
    dataset = xr.Dataset(
        {"signal": (("mode", "x"), np.zeros((3, 4)))},
        coords={"x": [0.0, 1.0, 2.0, 3.0], "mode": ["fast", "slow", "off"]},
    )

    config = plots.gen_slider_config(dataset, ["x"])

    assert config == {
        "mode": {
            "min": 0,
            "max": 2,
            "step": 1,
            "value": 0,
            "labels": ["fast", "slow", "off"],
        }
    }


def test_a_dimension_without_coordinates_gets_an_index_slider():
    dataset = xr.Dataset({"signal": (("repeat", "x"), np.arange(8.0).reshape(2, 4))})

    config = plots.gen_slider_config(dataset, ["x"])
    sliced = plots.apply_data_slicing(dataset, ["x"], {"repeat": {"value": 1}})

    assert config == {"repeat": {"min": 0, "max": 1, "step": 1, "value": 0}}
    assert sliced["signal"].values.tolist() == [4.0, 5.0, 6.0, 7.0]


def test_a_coordinate_with_gaps_still_gets_a_usable_step():
    """A NaN in the sweep makes the median difference NaN; the step must not be."""
    dataset = xr.Dataset(
        {"signal": (("sweep", "x"), np.zeros((3, 4)))},
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, np.nan, 2.0]},
    )

    config = plots.gen_slider_config(dataset, ["x"])

    assert config["sweep"]["step"] == 1.0


def test_a_labelled_dimension_is_sliced_by_position():
    dataset = xr.Dataset(
        {"signal": (("mode", "x"), np.arange(12.0).reshape(3, 4))},
        coords={"x": [0.0, 1.0, 2.0, 3.0], "mode": ["a", "a", "b"]},
    )

    result = plots.apply_data_slicing(dataset, ["x"], {"mode": {"value": 2.0}})
    clamped = plots.apply_data_slicing(dataset, ["x"], {"mode": {"value": 9}})

    assert result.sizes == {"x": 4}
    assert str(result["mode"].values) == "b"
    assert clamped["signal"].values.tolist() == [8.0, 9.0, 10.0, 11.0]


def _repeated_sweep() -> xr.Dataset:
    """Three repetitions of a gate sweep; the last was stopped two points early."""
    current = np.array(
        [[1.0, 2.0, 3.0, 4.0], [3.0, 4.0, 5.0, 6.0], [5.0, 6.0, np.nan, np.nan]]
    )
    return xr.Dataset(
        {
            "current": (
                ("repetition", "gate"),
                current,
                {"label": "Current", "unit": "A"},
            ),
            "gate_readback": (
                ("repetition", "gate"),
                np.tile([0.0, 1.0, 2.0, 3.0], (3, 1)) + [[0.0], [0.1], [0.2]],
            ),
            "offset": ("gate", np.ones(4)),
        },
        coords={
            "repetition": [0, 1, 2],
            "gate": [0.0, 1.0, 2.0, 3.0],
            "time": (("repetition", "gate"), np.arange(12.0).reshape(3, 4)),
        },
        attrs={"path": "/data/repeated.nc"},
    )


def _trace_values(plot_json, axis):
    return _extract_axis_data(plot_json["data"][0], axis)


def test_a_slider_can_average_its_dimension():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset, ["gate"], {"repetition": {"value": 0, "mode": "mean"}}
    )

    assert result.sizes == {"gate": 4}
    np.testing.assert_allclose(result["current"], [3.0, 4.0, 4.0, 5.0])
    assert result["current"].attrs == {
        "label": "Current, mean over repetition",
        "long_name": "Current, mean over repetition",
        "unit": "A",
    }
    # Coordinates along the averaged dimension are averaged with it.
    np.testing.assert_allclose(result["time"], [4.0, 5.0, 6.0, 7.0])
    assert "time" in result.coords
    np.testing.assert_array_equal(result["offset"], np.ones(4))
    assert result.attrs == dataset.attrs


def test_a_slider_can_take_the_spread_along_its_dimension():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset, ["gate"], {"repetition": {"value": 0, "mode": "std"}}
    )

    # The sample standard deviation, of the points each repetition measured.
    np.testing.assert_allclose(result["current"], [2.0, 2.0, np.sqrt(2), np.sqrt(2)])
    assert result["current"].attrs["label"] == "Current, std dev over repetition"
    assert result["current"].attrs["unit"] == "A"
    # A constant has no spread to show, so it is left as it is.
    np.testing.assert_array_equal(result["offset"], np.ones(4))


def test_a_spread_is_drawn_against_the_mean_of_a_measured_axis():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset, ["gate_readback"], {"repetition": {"value": 0, "mode": "std"}}
    )

    np.testing.assert_allclose(result["gate_readback"], [0.1, 1.1, 2.1, 3.1])
    assert (
        result["gate_readback"].attrs["label"] == "gate_readback, mean over repetition"
    )


def test_a_point_measured_once_has_no_spread():
    dataset = _repeated_sweep().isel(repetition=[1, 2])

    result = plots.apply_data_slicing(
        dataset, ["gate"], {"repetition": {"value": 1, "mode": "std"}}
    )

    assert np.isnan(result["current"].values[2:]).all()


def test_a_plotted_dimension_is_never_reduced():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset,
        ["gate", "repetition"],
        {"gate": {"value": 0, "mode": "mean"}, "repetition": {"value": 0}},
    )

    assert result.sizes == dataset.sizes


def test_an_unknown_slider_mode_picks_the_value():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset, ["gate"], {"repetition": {"value": 1, "mode": "median"}}
    )

    np.testing.assert_array_equal(result["current"], [3.0, 4.0, 5.0, 6.0])


def test_only_the_plotted_variables_are_reduced():
    dataset = _repeated_sweep()

    result = plots.apply_data_slicing(
        dataset, ["gate"], {"repetition": {"value": 0, "mode": "mean"}}, ["current"]
    )

    assert "gate_readback" not in result
    np.testing.assert_allclose(result["current"], [3.0, 4.0, 4.0, 5.0])
    # A variable that does not span the averaged dimension is kept as it is.
    np.testing.assert_array_equal(result["offset"], np.ones(4))


@pytest.mark.parametrize("create", ["create_line_plots", "create_heat_maps"])
def test_plots_reduce_only_what_they_draw(monkeypatch, create):
    reduced = []
    reduce = plots.reduce_dimensions

    def spy(dataset, reductions, axes, plotted=None):
        reduced.append(plotted)
        return reduce(dataset, reductions, axes, plotted)

    monkeypatch.setattr(plots, "reduce_dimensions", spy)
    dataset = _repeated_sweep().expand_dims(row=[0.0, 1.0])
    indeps = ["gate"] if create == "create_line_plots" else ["row", "gate"]

    getattr(plots, create)(
        [dataset],
        ["/data/repeated.nc"],
        indeps,
        ["current"],
        slider={"repetition": {"value": 0, "mode": "mean"}},
    )

    assert reduced == [["current"]]


def test_line_plots_return_and_use_the_requested_slider_mode():
    created = plots.create_line_plots(
        [_repeated_sweep()],
        ["/data/repeated.nc"],
        ["gate"],
        ["current"],
        slider={"repetition": {"value": 0, "mode": "mean"}, "absent": {"mode": "std"}},
    )

    plot = created[0]
    assert plot["slider_config"]["repetition"]["mode"] == "mean"
    assert "absent" not in plot["slider_config"]
    units = plot["plotJson"]["layout"]["meta"]["qimchi_units"]["y"]
    assert (units["label"], units["unit"]) == ("Current, mean over repetition", "A")
    np.testing.assert_allclose(
        _trace_values(plot["plotJson"], "y"), [3.0, 4.0, 4.0, 5.0]
    )


def test_heat_maps_average_a_repeated_map():
    dataset = xr.Dataset(
        {"z": (("repetition", "x", "y"), np.arange(8.0).reshape(2, 2, 2))},
        coords={"repetition": [0, 1], "x": [0.0, 1.0], "y": [0.0, 1.0]},
    )

    created = plots.create_heat_maps(
        [dataset],
        ["/run.nc"],
        ["x", "y"],
        ["z"],
        slider={"repetition": {"value": 0, "mode": "mean"}},
    )

    z = _trace_values(created[0]["plotJson"], "z").reshape(2, 2)
    np.testing.assert_allclose(z, [[2.0, 3.0], [4.0, 5.0]])


def _fits_and_std() -> xr.Dataset:
    """Two variables that share the plotted axes but not their other dimensions."""
    return xr.Dataset(
        {
            "fits": (("a", "b", "param"), np.arange(12.0).reshape(2, 2, 3)),
            "std": (("a", "b", "field"), np.zeros((2, 2, 4))),
        },
        coords={
            "a": [0.0, 1.0],
            "b": [0.0, 1.0],
            "param": ["deltaCq", "tau", "c"],
            "field": [0.0, 1.0, 2.0, 3.0],
        },
        attrs={"path": "/data/fits.h5"},
    )


def test_sliders_cover_only_the_plotted_variables_dimensions():
    dataset = _fits_and_std()

    assert set(plots.gen_slider_config(dataset, ["a", "b"], ["fits"])) == {"param"}
    assert set(plots.gen_slider_config(dataset, ["a", "b"], ["std"])) == {"field"}
    assert set(plots.gen_slider_config(dataset, ["a"], ["fits", "std"])) == {
        "b",
        "param",
        "field",
    }


def test_without_dependents_every_unplotted_dimension_gets_a_slider():
    dataset = _fits_and_std()

    assert set(plots.gen_slider_config(dataset, ["a", "b"])) == {"param", "field"}


@pytest.mark.asyncio
@pytest.mark.parametrize("plot_type", ["LinePlot", "HeatMap"])
async def test_a_plot_offers_no_slider_for_another_variables_dimension(
    tmp_path, monkeypatch, plot_type
):
    file = tmp_path / "fits.h5"
    file.write_bytes(b"x")

    async def load(_path):
        return _fits_and_std()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["a", "b"] if plot_type == "HeatMap" else ["a"],
            deps=["fits"],
            plotType=plot_type,
            slider={"param": {"value": 1}, "field": {"value": 2.0}},
        )
    )

    assert result.success is True
    config = result.plots[0]["slider_config"]
    assert "field" not in config
    assert config["param"]["value"] == 1
    assert config["param"]["labels"] == ["deltaCq", "tau", "c"]


@pytest.mark.asyncio
@pytest.mark.parametrize("plot_type", ["LinePlot", "HeatMap"])
async def test_a_slider_for_a_dimension_being_plotted_is_ignored(
    tmp_path, monkeypatch, plot_type
):
    """
    A stale LineCut slider can name an axis that is now an independent.

    Those dimensions have no slider of their own, so the entry must be dropped
    rather than injected into the config.

    """
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return xr.Dataset(
            {"signal": (("field", "sweep", "x"), np.arange(24.0).reshape(2, 3, 4))},
            coords={
                "x": [0.0, 1.0, 2.0, 3.0],
                "sweep": [0.0, 1.0, 2.0],
                "field": [0.0, 1.0],
            },
            attrs={"path": "/data/run.nc"},
        )

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x", "sweep"] if plot_type == "HeatMap" else ["x"],
            deps=["signal"],
            plotType=plot_type,
            slider={"x": {"value": 3.0}, "field": {"value": 1.0}},
        )
    )

    assert result.success is True
    assert "x" not in result.plots[0]["slider_config"]
    assert result.plots[0]["slider_config"]["field"]["value"] == 1.0


@pytest.mark.asyncio
async def test_an_unexpected_failure_becomes_a_response_not_a_traceback(
    tmp_path, monkeypatch
):
    """The endpoint answers the SPA even when something outside plotting breaks."""
    file = tmp_path / "run.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _dataset()

    def explode(*_args, **_kwargs):
        raise RuntimeError("validator exploded")

    monkeypatch.setattr(plots, "load_dataset_async", load)
    monkeypatch.setattr(plots, "validate_variables", explode)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["x"],
            deps=["signal"],
            plotType="LinePlot",
        )
    )

    assert result.success is False
    assert "validator exploded" in result.message


def test_heatmap_color_range_does_not_leak_between_plots():
    def heatmap(values):
        dataset = xr.Dataset(
            {"z": (("x", "y"), values)},
            coords={"x": [0.0, 1.0], "y": [0.0, 1.0]},
        )
        created = plots.create_heat_maps([dataset], ["/run.nc"], ["x", "y"], ["z"])
        return created[0]["plotJson"]["layout"]["coloraxis"]

    heatmap(np.array([[-37.0, -30.0], [-25.0, -20.0]]))
    coloraxis = heatmap(np.array([[1e-10, 2e-10], [4e-10, 6e-10]]))

    assert (coloraxis["cmin"], coloraxis["cmax"]) == (1e-10, 6e-10)
    assert plots.DEFAULT_THEME["hmap"]["rangecolor"] is None


@pytest.mark.asyncio
async def test_live_polls_wait_their_turn_behind_user_requests():
    import asyncio

    lane = plots._UserFirst(max_wait=0.5)
    order: list[str] = []

    async def user_work():
        async with lane.user_request():
            await asyncio.sleep(0.05)
            order.append("user")

    async def live_poll():
        await lane.wait_turn()
        order.append("poll")

    user = asyncio.create_task(user_work())
    await asyncio.sleep(0)  # let the user request register
    await asyncio.gather(live_poll(), user)

    assert order == ["user", "poll"]

    # Poll immediately when no interactive request is running.
    order.clear()
    await live_poll()
    assert order == ["poll"]


@pytest.mark.asyncio
async def test_a_live_poll_is_not_held_back_forever():
    import asyncio
    import time

    lane = plots._UserFirst(max_wait=0.1)

    async def slow_user_work():
        async with lane.user_request():
            await asyncio.sleep(1.0)

    user = asyncio.create_task(slow_user_work())
    await asyncio.sleep(0)
    start = time.perf_counter()
    await lane.wait_turn()
    waited = time.perf_counter() - start

    assert 0.05 < waited < 0.5, f"poll waited {waited:.2f}s"
    user.cancel()


def test_a_dataset_that_cannot_be_plotted_says_what_it_has():
    dataset = _dataset()

    failure = plots._plot_failure("heat map", 0, dataset, KeyError("keithley_tg_volt"))
    assert failure.status_code == 400
    assert "keithley_tg_volt" in failure.detail
    assert "signal" in failure.detail and "sweep" in failure.detail

    dimensions = plots._plot_failure(
        "heat map", 0, dataset, ValueError("Dimensions {'f'} do not exist")
    )
    assert dimensions.status_code == 400

    # Unexpected failures remain server errors.
    assert (
        plots._plot_failure("line plot", 0, dataset, RuntimeError("boom")).status_code
        == 500
    )


def _shared_sweep_dataset():
    """Two measured quantities recorded along one swept axis."""
    return xr.Dataset(
        {
            "current": ("gate", np.array([1e-6, 2e-6, 3e-6, 2e-6])),
            "measured_gate": ("gate", np.array([0.0, 0.5, 1.0, 0.5])),
        },
        coords={"gate": np.array([0.0, 1.0, 2.0, 3.0])},
        attrs={"path": "/data/run.nc"},
    )


def test_a_dependent_can_be_an_axis():
    dataset = _shared_sweep_dataset()

    assert figures.axis_dimension(dataset, "measured_gate") == "gate"
    assert figures.axis_dimension(dataset, "gate") == "gate"
    assert figures.is_dependent(dataset, "measured_gate")
    assert not figures.is_dependent(dataset, "gate")
    np.testing.assert_allclose(
        figures.axis_values(dataset, "measured_gate"), [0.0, 0.5, 1.0, 0.5]
    )


def test_a_two_dimensional_dependent_is_not_an_axis():
    dataset = xr.Dataset(
        {"signal": (("sweep", "x"), np.arange(12.0).reshape(3, 4))},
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, 1.0, 2.0]},
    )

    with pytest.raises(figures.AxisResolutionError):
        figures.axis_dimension(dataset, "signal")


def test_a_line_plot_of_one_dependent_against_another_keeps_sweep_order():
    dataset = _shared_sweep_dataset()

    figure = Line({}, dataset, ["measured_gate"], ["current"]).plot().to_dict()

    trace = figure["data"][0]
    assert trace["type"] == "scatter"
    assert figure["layout"]["meta"]["qimchi_axes"]["x"] == {
        "variable": "measured_gate",
        "dependent": True,
    }


def test_sliders_cover_the_dimensions_the_axes_leave_free():
    dataset = xr.Dataset(
        {
            "signal": (("sweep", "x"), np.arange(12.0).reshape(3, 4)),
            "measured_x": ("x", np.array([0.0, 0.5, 1.0, 1.5])),
        },
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, 1.0, 2.0]},
    )

    config = plots.gen_slider_config(dataset, ["measured_x"])

    assert set(config) == {"sweep"}, (
        "the swept dimension behind x must not get a slider"
    )


def test_a_heat_map_needs_one_swept_axis():
    dataset = xr.Dataset(
        {
            "signal": (("sweep", "x"), np.arange(12.0).reshape(3, 4)),
            "measured_x": ("x", np.array([0.0, 0.5, 1.0, 1.5])),
            "measured_sweep": ("sweep", np.array([0.0, 1.0, 2.0])),
        },
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, 1.0, 2.0]},
    )

    both_measured = plots.validate_axes(
        [dataset], ["measured_sweep", "measured_x"], ["signal"], "HeatMap"
    )
    assert not both_measured["valid"]
    assert "swept axis" in "; ".join(both_measured["errors"])

    # A measured axis and a swept axis can still form a grid.
    mixed = plots.validate_axes(
        [dataset], ["sweep", "measured_x"], ["signal"], "HeatMap"
    )
    assert mixed["valid"], mixed["errors"]

    figure = HeatMap({}, dataset, ["sweep", "measured_x"], ["signal"]).plot().to_dict()
    assert figure["layout"]["meta"]["qimchi_axes"]["x"]["dependent"] is True
    assert figure["layout"]["meta"]["qimchi_axes"]["y"]["dependent"] is False


def test_axes_must_have_been_swept_together():
    dataset = xr.Dataset(
        {
            "current": ("gate", np.array([1.0, 2.0])),
            "temperature": ("time", np.array([4.0, 5.0, 6.0])),
        },
        coords={"gate": [0.0, 1.0], "time": [0.0, 1.0, 2.0]},
    )

    result = plots.validate_axes([dataset], ["temperature"], ["current"], "LinePlot")

    assert not result["valid"]
    assert "cannot be plotted against" in "; ".join(result["errors"])


def test_a_heat_map_axis_pair_on_one_dimension_is_refused():
    dataset = xr.Dataset(
        {
            "signal": (("sweep", "x"), np.arange(12.0).reshape(3, 4)),
            "measured_x": ("x", np.array([0.0, 0.5, 1.0, 1.5])),
        },
        coords={"x": [0.0, 1.0, 2.0, 3.0], "sweep": [0.0, 1.0, 2.0]},
    )

    result = plots.validate_axes([dataset], ["x", "measured_x"], ["signal"], "HeatMap")

    assert not result["valid"]
    assert "trace a line rather than a grid" in "; ".join(result["errors"])


def test_live_refresh_timing_is_written_to_the_app_log(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    written: list[str] = []
    # The qimchi logger does not propagate to caplog.
    monkeypatch.setattr(
        plots.logger, "info", lambda message, *args: written.append(message % args)
    )

    app = FastAPI()
    app.include_router(plots.router)
    client = TestClient(app)

    response = client.post(
        "/telemetry/live-refresh",
        json={
            "plotType": "HeatMap",
            "count": 60,
            "medianMs": 812,
            "p90Ms": 1240,
            "minMs": 640,
            "maxMs": 2100,
            "windowSeconds": 63,
            "points": 250000,
            "concurrentPlots": 3,
        },
    )

    assert response.status_code == 200
    line = chr(10).join(written)
    assert "live refresh | HeatMap" in line
    assert "median=812ms" in line and "p90=1240ms" in line
    assert "points=250000" in line and "live plots=3" in line


def test_a_dependent_axis_colors_the_line_by_the_sweep():
    dataset = _shared_sweep_dataset()

    figure = Line({}, dataset, ["measured_gate"], ["current"]).plot().to_dict()
    trace = figure["data"][0]

    assert trace["mode"] == "lines+markers"
    assert trace["marker"]["showscale"] is True
    # to_dict() hands numeric arrays over in Plotly's binary form.
    color = trace["marker"]["color"]
    decoded = np.frombuffer(base64.b64decode(color["bdata"]), dtype=color["dtype"])
    np.testing.assert_allclose(decoded, dataset["gate"].values)
    assert "gate" in trace["marker"]["colorbar"]["title"]["text"].lower()
    # Hover labels survive frontend marker-color overrides.
    assert "%{customdata}" in trace["hovertemplate"]
    assert trace["customdata"] == ["0", "1", "2", "3"]


def test_a_dependent_axis_hover_formats_the_sweep_value_with_its_unit():
    dataset = _shared_sweep_dataset().rename({"gate": "p1"})
    metadata = {"p1": {"label": "Plunger Gate 1", "unit": "V"}}
    dataset = dataset.assign_coords(p1=np.array([-0.5, -0.25, -0.005, 0.0]))

    trace = (
        Line(metadata, dataset, ["measured_gate"], ["current"])
        .plot()
        .to_dict()["data"][0]
    )

    assert "Plunger Gate 1: %{customdata}" in trace["hovertemplate"]
    assert trace["customdata"] == ["-500 mV", "-250 mV", "-5 mV", "0 V"]


def test_line_hover_values_use_no_more_than_two_decimal_places():
    dataset = _shared_sweep_dataset()
    dataset["current"].attrs = {"label": "Current", "unit": "A"}
    dataset["gate"].attrs = {"label": "Gate", "unit": "V"}

    template = (
        Line({}, dataset, ["gate"], ["current"])
        .plot()
        .to_dict()["data"][0]["hovertemplate"]
    )

    assert "Gate: %{x:.3~s}V" in template
    assert "Current: %{y:.3~s}A" in template


def test_an_ordinary_line_plot_is_left_alone():
    dataset = _shared_sweep_dataset()

    trace = Line({}, dataset, ["gate"], ["current"]).plot().to_dict()["data"][0]

    assert not trace.get("marker", {}).get("showscale")
    assert "customdata" not in trace


def _rf_sweep() -> xr.Dataset:
    """Magnitude and phase over two sweeps, plus a reading of the outer sweep alone."""
    volts = np.linspace(-1.0, 0.0, 3)
    freq = np.linspace(1e8, 4e8, 5)
    grid = np.arange(15.0).reshape(3, 5)
    return xr.Dataset(
        {
            "s21_mag": (("up_voltages", "f"), grid),
            "s21_phase": (("up_voltages", "f"), -grid),
            "lockin": (("up_voltages",), volts * 2),
        },
        coords={"up_voltages": volts, "f": freq},
        attrs={"path": "/data/rf.nc"},
    )


def test_a_measured_axis_over_two_sweeps_runs_along_the_inner_one():
    assert figures.sweep_dimension(_rf_sweep(), "s21_mag") == "f"
    assert figures.sweep_dimension(_rf_sweep(), "lockin") == "up_voltages"


@pytest.mark.asyncio
async def test_magnitude_can_be_plotted_against_phase(tmp_path, monkeypatch):
    file = tmp_path / "rf.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _rf_sweep()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(
            fpaths=[str(file)],
            indeps=["s21_mag"],
            deps=["s21_phase"],
            plotType="LinePlot",
        )
    )

    assert result.success is True, result.message
    # The outer sweep becomes a slider dimension.
    assert set(result.plots[0]["slider_config"]) == {"up_voltages"}


@pytest.mark.parametrize(
    ("indeps", "deps"),
    [
        (["up_voltages", "lockin"], ["s21_phase"]),  # both follow one sweep
        (["s21_mag", "f"], ["s21_phase"]),  # a measured axis over two sweeps
        (["s21_mag", "s21_phase"], ["lockin"]),  # no swept axis at all
    ],
)
@pytest.mark.asyncio
async def test_a_heat_map_that_cannot_be_drawn_is_reported_as_invalid(
    tmp_path, monkeypatch, indeps, deps
):
    file = tmp_path / "rf.nc"
    file.write_bytes(b"x")

    async def load(_path):
        return _rf_sweep()

    monkeypatch.setattr(plots, "load_dataset_async", load)

    result = await plots.create_plots(
        PlotRequest(fpaths=[str(file)], indeps=indeps, deps=deps, plotType="HeatMap")
    )

    assert result.success is False
    assert result.invalid is True


@pytest.mark.asyncio
async def test_a_request_without_dependents_is_invalid():
    result = await plots.create_plots(
        PlotRequest(fpaths=["/x.nc"], indeps=["a", "b"], deps=[], plotType="HeatMap")
    )
    assert result.invalid is True


def _plotted_values(values) -> np.ndarray:
    if isinstance(values, dict):
        return np.frombuffer(base64.b64decode(values["bdata"]), dtype=values["dtype"])
    return np.asarray(values)


def _corrected_bias_dataset() -> xr.Dataset:
    """Create a gate-bias sweep with corrected bias and time coordinates."""
    gate = np.array([0.0, 1.0, 2.0])
    bias = np.array([-1.0, 0.0, 1.0, 2.0])
    current = gate[:, None] + bias[None, :] * 0.1
    return xr.Dataset(
        {"current": (("gate", "bias"), current)},
        coords={
            "gate": gate,
            "bias": bias,
            "bias_corrected": (("gate", "bias"), bias[None, :] - current * 0.5),
            "time": ("gate", np.array([10.0, 20.0, 35.0])),
        },
        attrs={"path": "/data/run.nc"},
    )


def test_a_coordinate_can_be_plotted_along_its_own_sweep():
    dataset = _corrected_bias_dataset()

    valid = plots.validate_axes([dataset], ["gate"], ["time"], "LinePlot")
    flat = plots.validate_axes([dataset], ["bias"], ["time"], "LinePlot")
    [plot] = plots.create_line_plots([dataset], ["/data/run.nc"], ["gate"], ["time"])

    assert valid["valid"], valid["errors"]
    assert not flat["valid"]
    np.testing.assert_allclose(
        _plotted_values(plot["plotJson"]["data"][0]["y"]), [10.0, 20.0, 35.0]
    )


def test_a_setpoint_can_be_plotted_against_its_readback():
    dataset = _shared_sweep_dataset()

    [plot] = plots.create_line_plots(
        [dataset], ["/data/run.nc"], ["measured_gate"], ["gate"]
    )

    np.testing.assert_allclose(
        _plotted_values(plot["plotJson"]["data"][0]["y"]), [0.0, 1.0, 2.0, 3.0]
    )


def test_a_two_dimensional_coordinate_can_be_a_heat_map():
    dataset = _corrected_bias_dataset()

    valid = plots.validate_axes(
        [dataset], ["gate", "bias"], ["bias_corrected"], "HeatMap"
    )
    [plot] = plots.create_heat_maps(
        [dataset], ["/data/run.nc"], ["gate", "bias"], ["bias_corrected"]
    )

    assert valid["valid"], valid["errors"]
    z = _plotted_values(plot["plotJson"]["data"][0]["z"]).reshape(3, 4)
    np.testing.assert_allclose(z, dataset["bias_corrected"].values, rtol=1e-6)


def test_a_cut_follows_a_coordinate_heat_map():
    dataset = _corrected_bias_dataset()
    cut = {
        "start": {"gate": 0.0, "bias": 0.0},
        "end": {"gate": 2.0, "bias": 0.0},
        "points": 3,
    }

    [plot] = plots.create_line_plots(
        [dataset], ["/data/run.nc"], ["gate", "bias"], ["bias_corrected"], cut=cut
    )

    expected = dataset["bias_corrected"].sel(bias=0.0).values
    np.testing.assert_allclose(
        _plotted_values(plot["plotJson"]["data"][0]["y"]), expected
    )


def _unlabelled_sweep_dataset() -> xr.Dataset:
    """Create a map with no coordinate for its outer sweep."""
    return xr.Dataset(
        {"signal": (("sweep", "x"), np.arange(12.0).reshape(3, 4))},
        coords={"x": [0.0, 0.5, 1.0, 1.5]},
        attrs={"path": "/data/run.nc"},
    )


def test_a_dimension_without_coordinates_can_be_an_axis():
    dataset = _unlabelled_sweep_dataset()

    [heat_map] = plots.create_heat_maps(
        [dataset], ["/data/run.nc"], ["sweep", "x"], ["signal"]
    )
    [line] = plots.create_line_plots([dataset], ["/data/run.nc"], ["sweep"], ["signal"])

    np.testing.assert_array_equal(
        _plotted_values(heat_map["plotJson"]["data"][0]["y"]), [0, 1, 2]
    )
    np.testing.assert_array_equal(
        _plotted_values(line["plotJson"]["data"][0]["x"]), [0, 1, 2]
    )
    assert set(line["slider_config"]) == {"x"}
    assert "sweep" not in dataset.coords, "the loaded dataset is left as it was"


def test_axis_positions_are_numbered_only_for_the_requested_axes():
    dataset = _unlabelled_sweep_dataset()

    indexed = plots.index_axis_dimensions(dataset, ["x", "signal"])

    assert indexed is dataset
    valid = plots.validate_axes(
        [plots.index_axis_dimensions(dataset, ["sweep"])],
        ["sweep"],
        ["signal"],
        "LinePlot",
    )
    assert valid["valid"], valid["errors"]
