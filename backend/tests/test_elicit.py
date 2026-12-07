"""Tests for measurements saved by Elicit's XRDataBase."""

import json

import numpy as np
import pytest
import xarray as xr

from api import data_loader, dirtree, elicit, figures

START = 1_794_237_340.5  # 2026-11-09, in Unix seconds


def _json(value) -> str:
    return json.dumps(value)


def _elicit_md() -> str:
    return _json(
        {
            "gate": {
                "LP": {"data": 0.3, "time": START, "dims": {"__none__": [0, 0, 0]}},
                "EM": {"data": 0.0, "time": START, "dims": {"__none__": [0, 0, 0]}},
            },
            "program": {
                "code": {"data": ["#%%\nsweep(LP, read)"], "time": START, "dims": {}}
            },
            "backend": {"miscellaneous": {"connections": {"LP": "dac1"}}},
        }
    )


def _root_attrs(name: str) -> dict:
    return {
        "name": _json(name),
        "date": _json("2026-11-09 16:17:24.829546"),
        "duration": _json("0:01:44.997149"),
        "elicit version": _json("cda75c98"),
        "elicit release version": _json("2.20261001.1"),
        "uuid": _json("3b027208-a5ac-4b3a-bf17-6a9595e64867"),
        # Elicit writes these three as plain text.
        "uuid_root": "3b027208-a5ac-4b3a-bf17-6a9595e64867",
        "fname_root": "2026-11-09 16_17_24_82 pinch off.nc",
        "elicit_md": _elicit_md(),
    }


def _sweep(n: int = 5) -> xr.Dataset:
    """Return one real-time sweep with Elicit names and JSON attributes."""
    x = "x^SPCHSH^offset"
    return xr.Dataset(
        {
            "I": (
                x,
                np.arange(float(n)),
                {"channel": _json("ch_1"), "freq": "null", "units": _json("deg")},
            )
        },
        coords={
            x: np.linspace(0, 1, n),
            "I^SPCHSH^time": (x, START + np.arange(float(n))),
            "I^SPCHSH^pulse_time": (x, np.zeros(n, dtype=np.float32)),
        },
        attrs={"program": _json({"graph": {"type": "pulse", "t": 20e6}})},
    )


def _write(path, groups: dict, name: str = "pinch off") -> None:
    tree = {"/": xr.Dataset(attrs=_root_attrs(name)), **groups}
    xr.DataTree.from_dict(tree).to_netcdf(path, engine="h5netcdf")


@pytest.fixture
def elicit_file(tmp_path):
    path = tmp_path / "2026-11-09 16_17_24_82 pinch off.nc"
    _write(path, {"/pinch^SPCHSH^off^SPCHSH^__DLRHSH__x": _sweep()})
    return path


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("QIMCHI_HOME", str(tmp_path / "home"))
    from api.shared import db as db_mod

    db_mod._engine = None
    db_mod.run_migrations()
    db_mod.seed_local_user()
    yield
    db_mod._engine = None


def _load(path) -> xr.Dataset:
    return data_loader.load_dataset_sync(str(path))


class TestDecoding:
    def test_names_are_shown_as_they_were_written_in_elicit(self, elicit_file):
        dataset = _load(elicit_file)

        assert list(dataset.data_vars) == ["I"]
        assert set(dataset.coords) == {"x offset", "I time", "I pulse_time"}
        assert dataset["I"].dims == ("x offset",)

    def test_attributes_are_read_from_json(self, elicit_file):
        dataset = _load(elicit_file)

        assert dataset.attrs["name"] == "pinch off"
        assert dataset.attrs["elicit_md"]["gate"]["LP"]["data"] == 0.3
        assert dataset.attrs["program"] == {"graph": {"type": "pulse", "t": 20e6}}
        assert dataset["I"].attrs["channel"] == "ch_1"
        assert dataset["I"].attrs["freq"] is None
        # Units from Elicit's analysis functions read as units again.
        assert dataset["I"].attrs["units"] == "deg"

    def test_attributes_written_as_plain_text_are_kept(self, elicit_file):
        attrs = _load(elicit_file).attrs

        assert attrs["fname_root"] == "2026-11-09 16_17_24_82 pinch off.nc"
        assert attrs["uuid_root"] == "3b027208-a5ac-4b3a-bf17-6a9595e64867"

    def test_point_times_count_seconds_from_the_first_point(self, elicit_file):
        time = _load(elicit_file)["I time"]

        assert list(time.values) == [0.0, 1.0, 2.0, 3.0, 4.0]
        assert time.attrs["units"] == "s"
        assert time.attrs["start"].startswith("2026-11-")

    def test_decoding_twice_changes_nothing(self, elicit_file):
        once = _load(elicit_file)
        twice = elicit.decode_dataset(once.copy(deep=True))

        xr.testing.assert_identical(once, twice)

    def test_other_datasets_are_left_alone(self):
        dataset = xr.Dataset(
            {"a^SPCHSH^b": ("x", [1.0, 2.0])}, attrs={"name": '"quoted"'}
        )

        assert elicit.decode_dataset(dataset) is dataset
        assert dataset.attrs["name"] == '"quoted"'

    def test_a_scalar_time_is_left_in_unix_seconds(self, tmp_path):
        sweep = _sweep().assign_coords({"I^SPCHSH^time": START})
        path = tmp_path / "realtime.nc"
        _write(path, {"/realtime": sweep})

        assert float(_load(path)["I time"]) == START


class TestGroupsPerLoopValue:
    def test_the_loop_value_is_kept_but_not_plotted_as_an_axis(self, tmp_path):
        # save_as_enclosed_child_in_tree writes one group per outer loop value.
        path = tmp_path / "enclosed.nc"
        groups = {
            f"/enclosed/B_idx{i}": _sweep(4 + i)
            .expand_dims(B=[float(i)])
            .assign_coords({"I^SPCHSH^time": ("B", [START + i])})
            for i in range(2)
        }
        _write(path, groups)

        dataset = _load(f"{path}#dt_path=/enclosed/B_idx1")

        assert dict(dataset.sizes) == {"x offset": 5}
        assert float(dataset["B"]) == 1.0


class TestExplorer:
    def test_a_file_with_one_group_is_listed_as_that_group(
        self, elicit_file, isolated_db
    ):
        tree = dirtree._build_directory_tree_zarr(str(elicit_file.parent))
        (node,) = [c for c in tree["children"] if c["name"] == elicit_file.name]

        assert node["type"] == "file"
        assert (
            node["path"]
            == f"{elicit_file}#dt_path=/pinch^SPCHSH^off^SPCHSH^__DLRHSH__x"
        )
        assert node["tags"] == ["datatree-node", "netcdf"]

    def test_group_names_are_shown_decoded(self, tmp_path, isolated_db):
        path = tmp_path / "two.nc"
        _write(path, {"/up^SPCHSH^sweep": _sweep(), "/down^SPCHSH^sweep": _sweep(3)})

        tree = dirtree._build_directory_tree_zarr(str(tmp_path))
        (container,) = [c for c in tree["children"] if c["name"] == "two.nc"]
        leaves = {c["name"]: c["path"] for c in container["children"]}

        assert leaves == {
            "down sweep": f"{path}#dt_path=/down^SPCHSH^sweep",
            "up sweep": f"{path}#dt_path=/up^SPCHSH^sweep",
        }

    def test_the_plot_title_names_the_group_as_elicit_does(self, elicit_file):
        attrs = _load(elicit_file).attrs

        title = figures.plot_title_layout(attrs, "fallback")

        assert title["text"] == "pinch off $x"
        assert title["subtitle"]["text"] == elicit_file.name

    def test_the_plot_carries_the_save_date(self, elicit_file):
        attrs = _load(elicit_file).attrs

        assert figures.measured_at_meta(attrs) == {
            "qimchi_measured_at": "2026-11-09 16:17:24"
        }


class TestMetadata:
    def test_the_summary_shows_the_save_date_and_duration(self, elicit_file):
        payload = dirtree.build_attrs_payload(_load(elicit_file))

        assert payload["Timestamp"] == "2026-11-09 16:17:24"
        assert payload["duration"] == "0:01:44"
        assert payload["name"] == "pinch off"
        assert payload["independents"] == ["x offset", "I time", "I pulse_time"]

    def test_metadata_is_arranged_in_sections(self, elicit_file):
        sections = dirtree._metadata_sections(_load(elicit_file))

        assert list(sections)[:5] == [
            "Measurement",
            "Gates",
            "Code",
            "Instruments",
            "Pulse Program",
        ]
        assert sections["Measurement"]["Elicit release"] == "2.20261001.1"
        assert sections["Gates"]["LP"] == {"value": 0.3, "unit": "V", "label": "LP"}
        assert sections["Code"] == "#%%\nsweep(LP, read)"
        assert sections["Instruments"] == {
            "miscellaneous": {"connections": {"LP": "dac1"}}
        }
        assert "elicit_md" not in sections and "path" not in sections

    def test_gates_can_be_pinned(self, elicit_file):
        pinned = dirtree._pinned_parameters(_load(elicit_file), ["LP", "EM", "RP"])

        assert pinned["parameters"] == [
            {"name": "LP", "label": "LP", "display": "300 mV"},
            {"name": "EM", "label": "EM", "display": "0 V"},
            {"name": "RP", "missing": True},
        ]


def test_a_downloaded_group_is_stored_as_elicit_stores_it(elicit_file, tmp_path):
    from api import download

    target = tmp_path / "group.nc"
    download._write_netcdf(_load(elicit_file), target)

    with xr.open_dataset(target, engine="h5netcdf") as written:
        assert list(written.data_vars) == ["I"]
        assert written.attrs["name"] == '"pinch off"'
    reopened = _load(target)
    assert set(reopened.coords) == {"x offset", "I time", "I pulse_time"}
    assert reopened.attrs["elicit_md"]["gate"]["LP"]["data"] == 0.3
    assert list(reopened["I time"].values) == [0.0, 1.0, 2.0, 3.0, 4.0]


def test_a_downloaded_group_keeps_its_identity(elicit_file, tmp_path):
    from api import download
    from api.shared.identity import resolve_identity

    original = _load(elicit_file)
    uuid, _origin = resolve_identity(None, original)
    target = tmp_path / "group.nc"
    download._write_netcdf(original, target)

    assert resolve_identity(None, _load(target))[0] == uuid


@pytest.mark.parametrize("disk_path", ["group", "file"])
def test_an_ended_live_measurement_opens_its_group_in_the_saved_file(
    elicit_file, monkeypatch, disk_path
):
    group = f"{elicit_file}#dt_path=/pinch^SPCHSH^off^SPCHSH^__DLRHSH__x"
    monkeypatch.setattr(
        data_loader,
        "resolve_live_dataset",
        lambda _m: {
            "disk_path": group if disk_path == "group" else str(elicit_file),
            "ws_url": "ws://localhost:9999",
            "live_status": False,
            "started_at": "2026-11-09T16:17:24",
            "ended_at": "2026-11-09T16:19:09",
        },
    )

    loaded = data_loader.load_data_sync("memory://pinch off")

    assert loaded.loaded_from == "disk"
    assert loaded.actual_path == group
    assert loaded.obj.attrs["actual_path"] == group
    assert list(loaded.obj.data_vars) == ["I"]
    assert loaded.obj.attrs["elicit_md"]["gate"]["LP"]["data"] == 0.3


def test_live_point_times_stay_right_as_new_rows_arrive(monkeypatch):
    """Decoding must not modify rows retained for the next refresh."""
    x = "x^SPCHSH^offset"

    def snapshot(written, rows_from=0):
        dataset = _sweep()
        dataset["I"][written:] = np.nan
        dataset["I^SPCHSH^time"][written:] = np.nan
        dataset.attrs.update(_root_attrs("pinch off"))
        if rows_from:
            dataset = dataset.isel({x: slice(rows_from, written)})
        dataset.encoding["qimchi_connect_rows"] = {
            "append_dim": x,
            "rows_from": rows_from,
            "rows_written": written,
            "rows_total": 5,
        }
        return dataset

    responses = iter([snapshot(2), snapshot(4, rows_from=1)])
    monkeypatch.setattr(data_loader, "_LIVE_ACCUM", {})
    monkeypatch.setattr(
        data_loader.live_client,
        "open_live_measurement_sync",
        lambda *_args, **_kwargs: next(responses),
    )
    monkeypatch.setattr(
        data_loader,
        "resolve_live_dataset",
        lambda _m: {"ws_url": "ws://localhost:1", "live_status": True},
    )

    first = data_loader.load_dataset_sync("memory://pinch off")
    second = data_loader.load_dataset_sync("memory://pinch off")

    np.testing.assert_array_equal(first["I time"].values[:2], [0.0, 1.0])
    np.testing.assert_array_equal(second["I time"].values[:4], [0.0, 1.0, 2.0, 3.0])
    held = data_loader._LIVE_ACCUM["pinch off"]["dataset"]
    assert held["I^SPCHSH^time"].values[0] == START
