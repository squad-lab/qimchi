"""Verify that measurement identity follows file contents rather than paths.

Favorites, tags, and notes must survive renames, moves, in-place rewrites, and
the transition from a live measurement to its saved file.
"""

import json
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pytest
import xarray as xr
from sqlmodel import select

from api import dirtree, identity_index, library, notes
from api.db_models import Measurement, MeasurementState, Note
from api.models import NotesData, PathData
from api.shared import file_keys
from api.shared.db import session_scope
from api.shared.identity import live_uuid


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("QIMCHI_HOME", str(tmp_path / "home"))
    from api.shared import db as db_mod

    db_mod._engine = None
    db_mod.run_migrations()
    db_mod.seed_local_user()
    monkeypatch.setattr(notes, "_read_dataset_names", lambda _path: (None, None))
    yield
    if db_mod._engine is not None:
        db_mod._engine.dispose()
    db_mod._engine = None


def _dataset(start: float = 0.0, **attrs) -> xr.Dataset:
    gate = np.linspace(start, start + 1, 21)
    return xr.Dataset(
        {"current": ("gate", np.sin(gate), {"unit": "A"})},
        coords={"gate": ("gate", gate, {"unit": "V"})},
        attrs=attrs,
    )


def _leaves(node) -> dict:
    out = {}
    if node.get("type") == "file":
        out[node["path"]] = node
    for child in node.get("children") or []:
        out.update(_leaves(child))
    return out


# --------------------------------------------------------------------------- #
# File keys
# --------------------------------------------------------------------------- #
def test_zarr_key_survives_rename_and_changes_with_coordinates(tmp_path):
    first = tmp_path / "first.zarr"
    _dataset().to_zarr(first)
    key, _ = file_keys.inspect(first)

    moved = tmp_path / "elsewhere" / "renamed.zarr"
    moved.parent.mkdir()
    first.rename(moved)
    assert file_keys.inspect(moved)[0] == key

    other = tmp_path / "other.zarr"
    _dataset(start=5.0).to_zarr(other)
    assert file_keys.inspect(other)[0] != key


def test_native_ids_are_read_without_xarray(tmp_path):
    zarr_store = tmp_path / "run.zarr"
    _dataset(**{"Measurement ID": "7-abc"}).to_zarr(zarr_store)
    netcdf = tmp_path / "run.nc"
    _dataset(guid="qcodes-guid").to_netcdf(netcdf, engine="h5netcdf")

    assert file_keys.inspect(zarr_store)[1] == {"/": ("7-abc", "qanary")}
    assert file_keys.inspect(netcdf)[1] == {"/": ("qcodes-guid", "qcodes")}


def test_datatree_groups_inherit_the_root_id_unless_they_have_their_own(tmp_path):
    store = tmp_path / "tree.zarr"
    tree = xr.DataTree.from_dict(
        {
            "/": xr.Dataset(attrs={"Measurement ID": "root-id"}),
            "/a": _dataset(),
            "/b": _dataset(start=2.0, **{"Measurement ID": "b-id"}),
        }
    )
    tree.to_zarr(store)

    ids = file_keys.inspect(store)[1]

    assert ids["/a"] == ("root-id", "qanary")
    assert ids["/b"] == ("b-id", "qanary")


# --------------------------------------------------------------------------- #
# Resolving a measurement
# --------------------------------------------------------------------------- #
def test_file_without_native_id_is_recognized_after_move(tmp_path):
    original = tmp_path / "run.nc"
    _dataset().to_netcdf(original)
    uuid, origin = identity_index.resolve(str(original))
    assert origin == "content"

    moved = tmp_path / "sorted" / "renamed.nc"
    moved.parent.mkdir()
    original.rename(moved)

    assert identity_index.resolve(str(moved), load=False) == (uuid, "content")


def test_file_rewritten_in_place_keeps_its_id(tmp_path):
    path = tmp_path / "run.zarr"
    _dataset().to_zarr(path)
    uuid, _ = identity_index.resolve(str(path))

    _dataset(start=3.0).to_zarr(path, mode="w")

    assert identity_index.resolve(str(path), load=False)[0] == uuid


def _keys() -> dict[str, str]:
    from api.db_models import MeasurementKey

    with session_scope() as session:
        rows = session.exec(select(MeasurementKey.key, MeasurementKey.uuid)).all()
    return dict(rows)


def test_growing_file_with_native_id_forgets_its_old_key(tmp_path):
    path = tmp_path / "run.zarr"
    _dataset(**{"Measurement ID": "3-qanary"}).to_zarr(path)
    old_key = identity_index.current_key(str(path))
    assert _keys()[old_key] == "3-qanary"

    _dataset(start=3.0, **{"Measurement ID": "3-qanary"}).to_zarr(path, mode="w")
    new_key = identity_index.current_key(str(path))

    assert old_key not in _keys()
    assert _keys()[new_key] == "3-qanary"


def test_content_id_keys_are_never_deleted(tmp_path):
    """Retain keys for inherited content IDs that cannot be reconstructed."""
    path = tmp_path / "run.zarr"
    _dataset().to_zarr(path)
    uuid, _ = identity_index.resolve(str(path))
    old_key = identity_index.current_key(str(path))

    _dataset(start=3.0).to_zarr(path, mode="w")
    identity_index.current_key(str(path))
    _dataset(start=6.0).to_zarr(path, mode="w")
    identity_index.current_key(str(path))
    assert _keys()[old_key] == uuid

    # Restoring an older version finds the measurement again.
    _dataset(start=3.0).to_zarr(path, mode="w")
    assert identity_index.resolve(str(path), load=False)[0] == uuid


def test_old_key_is_kept_while_a_copy_still_has_it(tmp_path):
    import shutil

    path = tmp_path / "run.zarr"
    _dataset(**{"Measurement ID": "3-qanary"}).to_zarr(path)
    identity_index.current_key(str(path))
    copy = tmp_path / "copy" / "run.zarr"
    shutil.copytree(path, copy)
    old_key = identity_index.current_key(str(copy))

    _dataset(start=3.0, **{"Measurement ID": "3-qanary"}).to_zarr(path, mode="w")
    identity_index.current_key(str(path))

    assert _keys()[old_key] == "3-qanary"


def test_group_keys_match_only_their_own_file():
    identity_index.remember(
        [
            ("file:ab", "u1", "content"),
            ("file:ab#/g", "u2", "content"),
            ("file:abc", "u3", "content"),
            ("file:ab$", "u4", "content"),
        ]
    )

    assert sorted(identity_index.uuids_for_keys_below("file:ab")) == ["u1", "u2"]


def test_remembering_an_unchanged_key_writes_nothing():
    from api.db_models import MeasurementKey

    identity_index.remember([("file:ab", "u1", "content")])
    with session_scope() as session:
        first = session.get(MeasurementKey, "file:ab").updated_at

    identity_index.remember([("file:ab", "u1", "content")])
    with session_scope() as session:
        assert session.get(MeasurementKey, "file:ab").updated_at == first


def test_file_with_native_id_uses_that_id(tmp_path):
    path = tmp_path / "run.zarr"
    _dataset(**{"Measurement ID": "3-qanary"}).to_zarr(path)

    assert identity_index.resolve(str(path), load=False) == ("3-qanary", "qanary")


def test_live_measurement_passes_its_id_to_saved_file(tmp_path, monkeypatch):
    disk_path = tmp_path / "live.zarr"
    monkeypatch.setattr(
        "api.data_loader.resolve_live_dataset",
        lambda _id: {"disk_path": str(disk_path)},
    )

    live_id, origin = identity_index.resolve(
        "memory://coulomb-1", attrs={"Measurement ID": "N/A"}
    )
    assert (live_id, origin) == (live_uuid("coulomb-1"), "live")

    # The measurement writes and then extends its file.
    _dataset().to_zarr(disk_path)
    assert identity_index.resolve(str(disk_path), load=False)[0] == live_id
    _dataset(start=1.0).to_zarr(disk_path, mode="w")
    assert identity_index.resolve(str(disk_path), load=False)[0] == live_id


# --------------------------------------------------------------------------- #
# Explorer
# --------------------------------------------------------------------------- #
def test_explorer_uses_id_for_moved_measurement(tmp_path):
    root = tmp_path / "data"
    (root / "a").mkdir(parents=True)
    path = root / "a" / "run.nc"
    _dataset().to_netcdf(path)
    uuid, _ = identity_index.resolve(str(path))

    moved = root / "b" / "renamed.nc"
    moved.parent.mkdir()
    path.rename(moved)
    leaves = _leaves(dirtree._build_directory_tree_zarr(str(root)))

    assert leaves[str(moved)]["uuid"] == uuid


def test_trashing_a_folder_unhearts_a_measurement_moved_into_it(tmp_path):
    root = tmp_path / "data"
    (root / "old").mkdir(parents=True)
    folder = root / "cooldown"
    folder.mkdir()
    path = root / "old" / "run.nc"
    _dataset().to_netcdf(path)
    uuid, _ = identity_index.resolve(str(path))
    with session_scope() as session:
        session.add(Measurement(uuid=uuid, abs_path=str(path), uuid_origin="content"))
        session.add(MeasurementState(uuid=uuid, user_id=1, hearted=True))

    path.rename(folder / "run.nc")
    dirtree._build_directory_tree_zarr(str(root))
    registered = library._register_folder(str(folder))
    trashed = library._set_trash(registered.uuid, True)

    assert trashed.unhearted_uuids == [uuid]


def _qcodes_database(path, guids: dict[int, str]) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE runs (run_id INTEGER, name TEXT, result_table_name TEXT, "
            "run_timestamp REAL, guid TEXT)"
        )
        for run_id, guid in guids.items():
            connection.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
                (run_id, f"run{run_id}", f"results-{run_id}", 1.7e9, guid),
            )
    connection.close()


def test_qcodes_database_keeps_favorite_when_renamed(tmp_path):
    db_path = tmp_path / "fridge.db"
    _qcodes_database(db_path, {1: "guid-1", 2: "guid-2"})
    first = library._register_folder(str(db_path))
    library._set_heart(first.uuid, True)

    renamed = tmp_path / "fridge-2026.db"
    db_path.rename(renamed)

    assert library._register_folder(str(renamed)).hearted is True
    tree = dirtree._build_sqlite_tree(renamed)
    assert tree["uuid"] == first.uuid
    assert {run["uuid"] for day in tree["children"] for run in day["children"]} == {
        "guid-1",
        "guid-2",
    }


def test_qcodes_database_keeps_legacy_path_favorite(tmp_path):
    from api.shared.identity import folder_uuid

    db_path = tmp_path / "fridge.db"
    _qcodes_database(db_path, {1: "guid-1"})
    old = folder_uuid(str(db_path))
    with session_scope() as session:
        session.add(
            Measurement(uuid=old, abs_path=str(db_path), uuid_origin="folder-path")
        )
        session.add(MeasurementState(uuid=old, user_id=1, hearted=True))

    assert library._register_folder(str(db_path)).hearted is True


# --------------------------------------------------------------------------- #
# Notes
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_note_follows_measurement_after_rename(tmp_path):
    path = tmp_path / "run.nc"
    _dataset().to_netcdf(path)
    await notes.save_notes(NotesData(path=str(path), notes="gate leaks above 1 V"))

    renamed = tmp_path / "gate-sweep.nc"
    path.rename(renamed)
    loaded = await notes.load_notes(PathData(path=str(renamed)))

    assert loaded["notes"] == "gate leaks above 1 V"


@pytest.mark.asyncio
async def test_files_with_the_same_name_have_their_own_notes(tmp_path):
    first = tmp_path / "a" / "data.nc"
    second = tmp_path / "b" / "data.nc"
    first.parent.mkdir()
    second.parent.mkdir()
    _dataset().to_netcdf(first)
    _dataset(start=4.0).to_netcdf(second)

    await notes.save_notes(NotesData(path=str(first), notes="first"))

    assert (await notes.load_notes(PathData(path=str(second))))["notes"] == ""


@pytest.mark.asyncio
async def test_live_note_stays_with_saved_file(tmp_path, monkeypatch):
    disk_path = tmp_path / "live.zarr"
    monkeypatch.setattr(
        "api.data_loader.resolve_live_dataset",
        lambda _id: {"disk_path": str(disk_path)},
    )
    monkeypatch.setattr(notes, "resolve_to_disk_path", lambda _ref: str(disk_path))
    _dataset().to_zarr(disk_path)

    await notes.save_notes(NotesData(path="memory://coulomb-1", notes="live note"))
    _dataset(start=1.0).to_zarr(disk_path, mode="w")

    assert (await notes.load_notes(PathData(path=str(disk_path))))[
        "notes"
    ] == "live note"


@pytest.mark.asyncio
async def test_unclaimed_legacy_note_moves_to_first_opened_measurement(tmp_path):
    path = tmp_path / "run.nc"
    _dataset().to_netcdf(path)
    when = datetime(2026, 5, 1, tzinfo=timezone.utc)
    notes._db_upsert_note("legacy:run", "written before notes moved", when)

    loaded = await notes.load_notes(PathData(path=str(path)))

    assert loaded["notes"] == "written before notes moved"
    assert notes._db_get_note("legacy:run") is None
    assert notes._db_get_note("legacy-copied:run")[0] == "written before notes moved"


# --------------------------------------------------------------------------- #
# Migration
# --------------------------------------------------------------------------- #
def test_migration_copies_shared_notes_to_each_measurement(tmp_path, monkeypatch):
    from alembic import command

    from api.shared import db as db_mod

    monkeypatch.setenv("QIMCHI_HOME", str(tmp_path / "migrating"))
    db_mod._engine = None
    config = db_mod._alembic_config()
    command.upgrade(config, "0011_scan_cache_datatree")
    stamp = "2026-05-01 00:00:00"
    with sqlite3.connect(db_mod.db_path()) as connection:
        connection.execute("INSERT INTO users (id, email) VALUES (1, 'local')")
        rows = [
            ("content-a", "C:/one/data.nc", "content"),
            ("content-b", "C:/two/data.nc", "content"),
            ("7-qanary", "C:/three/7-qanary.zarr", "qanary"),
            ("db-uid", "C:/runs.db", "qimchi-qcodes-db"),
            ("guid-4", "C:/runs.db#run_id=4", "qcodes"),
        ]
        connection.executemany(
            "INSERT INTO measurements (uuid, abs_path, uuid_origin, first_seen, "
            f"last_opened) VALUES (?, ?, ?, '{stamp}', '{stamp}')",
            rows,
        )
        connection.executemany(
            "INSERT INTO notes (uuid, user_id, run_id, body, updated_at) "
            f"VALUES (?, 1, ?, ?, '{stamp}')",
            [
                ("data", 0, "shared by name"),
                ("7-qanary", 0, "already keyed"),
                ("db-uid", 4, "run four"),
                ("gone", 0, "nobody's"),
            ],
        )
    connection.close()
    db_mod._engine = None
    command.upgrade(config, "head")

    with session_scope() as session:
        stored = {
            (note.uuid, note.run_id): note.body
            for note in session.exec(select(Note)).all()
        }
    assert stored[("content-a", 0)] == "shared by name"
    assert stored[("content-b", 0)] == "shared by name"
    assert stored[("legacy-copied:data", 0)] == "shared by name"
    assert stored[("7-qanary", 0)] == "already keyed"
    assert stored[("guid-4", 0)] == "run four"
    assert stored[("legacy:gone", 0)] == "nobody's"
    assert ("data", 0) not in stored


def test_annotated_measurements_get_their_keys_recorded(tmp_path):
    path = tmp_path / "run.nc"
    _dataset().to_netcdf(path)
    st = path.stat()
    with session_scope() as session:
        session.add(
            Measurement(
                uuid="old-content-id",
                abs_path=str(path),
                uuid_origin="content",
                source_fingerprint=f"{st.st_mtime_ns}:{st.st_size}:v3",
            )
        )
        session.add(MeasurementState(uuid="old-content-id", user_id=1, hearted=True))

    assert identity_index.backfill_annotated_measurements() == 1

    moved = tmp_path / "moved.nc"
    path.rename(moved)
    assert identity_index.resolve(str(moved), load=False)[0] == "old-content-id"


def test_key_cache_row_does_not_fake_store_size(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    store = root / "run.zarr"
    _dataset().to_zarr(store)
    identity_index.resolve(str(store))

    leaves = _leaves(dirtree._build_directory_tree_zarr(str(root)))

    assert leaves[str(store)]["size"] > 0
    assert json.dumps(leaves[str(store)]["uuid"])


# --------------------------------------------------------------------------- #
# Quantify and Elicit
# --------------------------------------------------------------------------- #
def _elicit(uuid: str) -> dict:
    return {"elicit version": '"cda75c98"', "uuid": f'"{uuid}"'}


def test_quantify_run_uses_its_tuid(tmp_path):
    path = tmp_path / "dataset.hdf5"
    _dataset(tuid="20261203-141502-123-a1b2c3").to_netcdf(path, engine="h5netcdf")

    assert file_keys.inspect(path)[1] == {
        "/": ("20261203-141502-123-a1b2c3", "quantify")
    }
    assert identity_index.resolve(str(path), load=False) == (
        "20261203-141502-123-a1b2c3",
        "quantify",
    )


def test_elicit_file_rewritten_in_place_keeps_its_id(tmp_path):
    """Elicit writes a new UUID on every save, so Qimchi does not use it."""
    path = tmp_path / "pinch off_INTERMEDIATE.nc"
    _dataset(**_elicit("3b027208-a5ac-4b3a-bf17-6a9595e64867")).to_netcdf(path)
    uuid, origin = identity_index.resolve(str(path))
    assert origin == "content"

    # The next measurement step rewrites the file with a new UUID.
    _dataset(**_elicit("9f1c8e2d-0000-4000-8000-000000000000")).to_netcdf(path)

    assert identity_index.resolve(str(path), load=False) == (uuid, "content")


def test_annotations_move_to_newly_recognized_native_id(tmp_path):
    path = tmp_path / "dataset.hdf5"
    _dataset(tuid="20261203-141502-123-a1b2c3").to_netcdf(path, engine="h5netcdf")
    key = identity_index.current_key(str(path))
    # Simulate the content-derived ID used before Qimchi recognized Quantify TUIDs.
    identity_index.remember([(key, "old-content-id", "content")])
    with session_scope() as session:
        session.add(Measurement(uuid="old-content-id", uuid_origin="content"))
        session.add(MeasurementState(uuid="old-content-id", user_id=1, hearted=True))
    notes._db_upsert_note("old-content-id", "kept")

    identity_index.remember([(key, "20261203-141502-123-a1b2c3", "quantify")])

    with session_scope() as session:
        state = session.get(MeasurementState, ("20261203-141502-123-a1b2c3", 1))
        assert state is not None and state.hearted
    assert notes._db_get_note("20261203-141502-123-a1b2c3")[0] == "kept"


def test_opened_run_adopts_annotations_from_content_id(tmp_path):
    from api.shared.identity import content_uuid

    path = tmp_path / "dataset.hdf5"
    _dataset(tuid="20261203-141502-123-a1b2c3").to_netcdf(path, engine="h5netcdf")
    dataset = xr.load_dataset(path)
    old = content_uuid(dataset)
    with session_scope() as session:
        session.add(Measurement(uuid=old, uuid_origin="content"))
        session.add(MeasurementState(uuid=old, user_id=1, hearted=True))

    uuid, _ = identity_index.resolve(str(path), dict(dataset.attrs), dataset)

    with session_scope() as session:
        assert session.get(MeasurementState, (uuid, 1)).hearted
