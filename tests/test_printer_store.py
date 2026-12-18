"""Saved printers and the per-printer cache."""
import json
import os

import pytest

from voxelmill.printer import Discovery, PrinterError
from voxelmill.printer_store import PrinterStore, SavedPrinter, atomic_write_bytes, default_cache_root, default_config_path


@pytest.fixture
def store(tmp_path):
    return PrinterStore(tmp_path / "cfg" / "printers.json", tmp_path / "cache")


def test_default_locations_follow_the_xdg_variables(tmp_path):
    assert default_config_path().name == "printers.json" and default_config_path().parent.name == "voxelmill"
    assert str(default_cache_root()).endswith(os.path.join("voxelmill", "printers"))
    assert str(default_config_path()).startswith(os.environ["XDG_CONFIG_HOME"])
    assert str(default_cache_root()).startswith(os.environ["XDG_CACHE_HOME"])


def test_first_printer_becomes_default_and_upsert_updates_by_mainboard_id(store):
    a = store.upsert(SavedPrinter("A", "10.0.0.1", "id1", "Mars", "V1", 1.0))
    assert a.default
    store.upsert(SavedPrinter("A2", "10.0.0.2", "id1", firmware="V2", last_seen=5.0))
    only = store.list()
    assert len(only) == 1 and only[0].host == "10.0.0.2" and only[0].name == "A2" and only[0].machine == "Mars"
    assert only[0].firmware == "V2" and only[0].last_seen == 5.0
    store.upsert(Discovery("", "B", "Mars", "X", "10.0.0.3", "id2", "", "V1"))
    assert store.default().mainboard_id == "id1"
    assert store.set_default("B") and store.default().mainboard_id == "id2"
    assert sum(p.default for p in store.list()) == 1
    assert store.find("10.0.0.3").name == "B" and store.find("b").name == "B"
    assert store.remove("id1") and not store.remove("id1")


def test_file_has_the_documented_fields_and_survives_unknown_keys(store):
    store.upsert(SavedPrinter("A", "h", "id1"))
    data = json.loads(store.config_path.read_text())
    assert set(data["printers"][0]) >= {"name", "host", "mainboard_id", "machine", "firmware", "last_seen", "default"}
    data["printers"][0]["future"] = 1
    store.config_path.write_text(json.dumps(data))
    assert store.list()[0].name == "A"


def test_corrupt_file_is_set_aside_not_fatal(store):
    store.config_path.parent.mkdir(parents=True)
    store.config_path.write_text("{not json")
    assert store.list() == []
    assert store.config_path.with_suffix(".json.corrupt").exists()
    store.upsert(SavedPrinter("A", "h", "id1"))
    assert len(store.list()) == 1


def test_atomic_write_leaves_no_temp_files_and_keeps_old_content_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "f.json"
    atomic_write_bytes(target, b"old")

    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_bytes(target, b"new")
    monkeypatch.undo()
    assert target.read_bytes() == b"old" and list(tmp_path.glob(".f.json.*")) == []


def test_download_probe_is_per_firmware(store):
    store.upsert(SavedPrinter("A", "h", "id1", firmware="V1"))
    store.set_download_probe("id1", {"firmware": "V1", "supported": False, "template": None})
    assert store.download_probe("id1", "V1")["supported"] is False
    assert store.download_probe("id1", "V2") is None


def test_history_and_thumbnail_cache_is_keyed_by_sanitized_task_id(store):
    store.save_task("id1", "task-1", {"TaskId": "task-1", "x": 1})
    assert store.load_task("id1", "task-1")["x"] == 1 and store.load_task("id1", "other") is None
    store.save_task("id1", "../../evil", {"TaskId": "evil"})
    cache = store.cache_dir("id1").resolve()
    assert all(cache in p.resolve().parents for p in cache.rglob("*.json"))
    path = store.write_thumbnail("id1", "task-1", b"\x89PNG")
    assert path.read_bytes() == b"\x89PNG" and path == store.thumbnail_path("id1", "task-1")
    assert "task-1" in store.cached_task_ids("id1")
    store.clear_cache("id1")
    assert store.cached_task_ids("id1") == []
    with pytest.raises(PrinterError):
        store.cache_dir("")
