"""`voxelmill printer ...` against the native simulator (loopback sockets only)."""
from __future__ import annotations

import argparse
import json

import pytest

from voxelmill import printer_cli
from voxelmill.printer import MOTION_COMMANDS, PrinterError
from voxelmill.printer_store import PrinterStore

net_sim = pytest.importorskip("voxelmill._native").net_sim


@pytest.fixture
def sim():
    with net_sim.PrinterSim() as printer:
        yield printer


def parse(sim, *argv):
    parser = argparse.ArgumentParser()
    printer_cli.add_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(["printer", argv[0], "--host", sim.host, "--ws-port", str(sim.ws_port),
                              "--discovery-port", str(sim.udp_port), "--timeout", "3", "--json", *argv[1:]])


def run(sim, capsys, *argv):
    args = parse(sim, *argv)
    code = args.func(args)
    out = capsys.readouterr().out
    return code, (json.loads(out) if out.strip().startswith(("{", "[")) else out)


def cmds(sim):
    return [json.loads(t)["Data"]["Cmd"] for t in sim.received()]


def test_discover_saves_the_printer(sim, capsys):
    code, data = run(sim, capsys, "discover")
    assert code == 0 and data["printers"][0]["mainboard_id"] == sim.mainboard_id
    assert PrinterStore().find(sim.mainboard_id) is not None


def test_discover_reports_why_nothing_answered(capsys):
    args = argparse.Namespace(host="127.0.0.1", probe=[], discovery_port=9, timeout=1.0, json=True,
                              no_save=True, printer_command="discover")
    assert printer_cli._cmd_discover(args) == 1
    assert "No SDCP printer answered" in json.loads(capsys.readouterr().out)["message"]


def test_status_connects_with_a_bare_host_and_reads_only(sim, capsys):
    code, data = run(sim, capsys, "status")
    assert code == 0 and data["mainboard_id"] == sim.mainboard_id and data["machine"]
    assert set(cmds(sim)) <= {0, 1}
    assert PrinterStore().find(sim.host).firmware


def test_status_watch_prints_pushes_without_polling(sim, capsys):
    import threading
    args = parse(sim, "status", "--watch", "--count", "2", "--duration", "5")
    result = []
    thread = threading.Thread(target=lambda: result.append(args.func(args)))
    thread.start()
    import time
    deadline = time.monotonic() + 3
    while sim.stats()["ws_open"] < 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.2)
    sim.clear_received()
    sim.set_status({"PrintInfo": {"CurrentLayer": 3}})
    sim.set_status({"PrintInfo": {"CurrentLayer": 4}})
    thread.join(6)
    assert result == [0]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"kind"')]
    assert [e["kind"] for e in lines] == ["status", "status"]
    assert cmds(sim) == []  # watching sent nothing at all


def test_ls_upload_delete_roundtrip(sim, capsys, tmp_path):
    code, data = run(sim, capsys, "ls", "--storage")
    assert any(f["path"] == "/local/demo_a.goo" for f in data["files"]) and data["storage"]
    local = tmp_path / "cli.goo"
    local.write_bytes(b"q" * 3000)
    code, data = run(sim, capsys, "upload", str(local))
    assert data == {"uploaded": "cli.goo", "started": False}
    assert sim.get_file("/local/cli.goo") == b"q" * 3000
    with pytest.raises(PrinterError) as caught:
        run(sim, capsys, "upload", str(local))
    assert caught.value.code == "name_exists"
    code, data = run(sim, capsys, "upload", str(local), "--on-conflict", "rename")
    assert data["uploaded"] == "cli-1.goo"
    with pytest.raises(PrinterError) as caught:
        run(sim, capsys, "delete", "/local/cli.goo")
    assert caught.value.code == "confirmation_required" and "/local/cli.goo" in sim.files()
    run(sim, capsys, "delete", "/local/cli.goo", "/local/cli-1.goo", "--yes")
    assert "/local/cli.goo" not in sim.files() and "/local/cli-1.goo" not in sim.files()


def test_motion_commands_need_confirmation_and_nothing_is_sent_without_it(sim, capsys, tmp_path):
    for argv in (("start", "demo_a.goo"), ("stop",)):
        with pytest.raises(PrinterError) as caught:
            run(sim, capsys, *argv)
        assert caught.value.code == "confirmation_required"
    local = tmp_path / "s.goo"
    local.write_bytes(b"1")
    with pytest.raises(PrinterError):
        run(sim, capsys, "upload", str(local), "--start")
    assert not set(cmds(sim)) & MOTION_COMMANDS and sim.stats()["ws_connections"] == 0


def test_start_pause_resume_stop_with_yes(sim, capsys):
    run(sim, capsys, "start", "demo_a.goo", "--yes")
    run(sim, capsys, "pause")
    run(sim, capsys, "resume")
    run(sim, capsys, "stop", "--yes")
    assert [c for c in cmds(sim) if c in MOTION_COMMANDS] == [128, 129, 131, 130]


def test_history_timelapse_video_rename_and_download(sim, capsys, tmp_path):
    code, data = run(sim, capsys, "history", "--thumbnails")
    assert data["tasks"] and PrinterStore().cache_dir(sim.mainboard_id).is_dir()
    assert any("ThumbnailFile" in t for t in data["tasks"])
    task = next(t for t in data["tasks"] if t["TimeLapseVideoStatus"] == 1)
    out = tmp_path / "out"
    out.mkdir()
    code, saved = run(sim, capsys, "timelapse", "download", task["TaskId"], "-o", str(out))
    assert (out / "demo_a.mp4").stat().st_size > 0
    run(sim, capsys, "timelapse", "on")
    run(sim, capsys, "timelapse", "off")
    _code, video = run(sim, capsys, "video", "on")
    assert video["url"].startswith("rtsp://")
    run(sim, capsys, "video", "off")
    run(sim, capsys, "rename", "Bench")
    assert PrinterStore().find(sim.mainboard_id).name == "Bench"
    code, _ = run(sim, capsys, "download", "/local/demo_a.goo", "-o", str(out))
    assert (out / "demo_a.goo").exists()
    sim.set_download_enabled(False)
    store = PrinterStore()
    store.set_download_probe(sim.mainboard_id, {"firmware": "other", "supported": True, "template": "/x"})
    with pytest.raises(PrinterError) as caught:
        run(sim, capsys, "download", "/local/demo_b.ctb", "-o", str(out))
    assert caught.value.code == "download_unsupported"


def test_saved_printers_listing_and_no_save(sim, capsys):
    run(sim, capsys, "discover")
    _code, data = run(sim, capsys, "saved")
    assert len(data["printers"]) == 1
    args = parse(sim, "status", "--no-save")
    PrinterStore().remove(sim.mainboard_id)
    args.func(args)
    capsys.readouterr()
    assert PrinterStore().list() == []
