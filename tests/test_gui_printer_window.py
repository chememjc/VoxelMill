"""The printer window against the loopback C++ printer simulator (offscreen Qt)."""
import json
import time

import pytest

pytest.importorskip("PySide6")
net_sim = pytest.importorskip("voxelmill._native").net_sim

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from voxelmill.gui import printer_window as pw  # noqa: E402
from voxelmill.gui.printer_panels import (FILM_COLORS, StartDialog, error_reason_text,  # noqa: E402
                                          film_state, preflight_checks)
from voxelmill.gui.printer_window import (ControlModel, PrinterSettings, PrinterWindow,  # noqa: E402
                                          VideoBackend, control_states)
from voxelmill.printer import DiscoveryReport  # noqa: E402
from voxelmill.printer_store import PrinterStore  # noqa: E402

MOTION = {128, 129, 130, 131}


def wait_until(application, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        application.processEvents()
        time.sleep(0.005)
    assert predicate()


def settle(application, seconds=0.25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.005)


def requests(sim):
    return [json.loads(text)["Data"] for text in sim.received()]


def cmds(sim):
    return [r["Cmd"] for r in requests(sim)]


class FakeSession:
    """Stands in for voxelmill._native.video.VideoSession: 64x48 BGRA frames, no wake socket."""

    def __init__(self, url, fps_cap):
        import numpy as np
        self.url, self.fps_cap = url, fps_cap
        self.started = self.stopped = False
        self.seq = 0
        self.frame = np.zeros((48, 64, 4), dtype=np.uint8)
        self.frame[..., 1] = 200

    def start(self):
        self.started = True

    def stop(self, timeout=2.0):
        self.stopped = True

    def state(self):
        return "playing"

    def latest_frame(self, newer_than=0):
        self.seq += 1
        return self.frame, self.seq


class FakeVideo(VideoBackend):
    def __init__(self):
        super().__init__(object(), "")
        self.sessions = []

    def open(self, url, fps_cap):
        session = FakeSession(url, fps_cap)
        session.start()
        self.sessions.append(session)
        return session


@pytest.fixture
def sim():
    # A very slow tick: a scripted "printing" status stays where the test put it.
    with net_sim.PrinterSim(tick_ms=600000) as printer:
        # The simulator ticks once as soon as it enters "printing" (its first
        # tick time is in the past); spend that tick on a paused state so
        # later scripted layers stay exactly where the tests put them.
        printer.set_status({"CurrentStatus": [1], "PrintInfo": {"Status": 6}})
        time.sleep(0.05)
        printer.set_status({"CurrentStatus": [0], "PrintInfo": {"Status": 0}})
        yield printer


@pytest.fixture
def make_window(application, sim, tmp_path):
    windows = []

    def make(connect=True, **kwargs):
        kwargs.setdefault("video_backend", VideoBackend(None, "test build: no decoder"))
        kwargs.setdefault("store", PrinterStore(tmp_path / "printers.json", tmp_path / "cache"))
        kwargs.setdefault("settings", PrinterSettings(reconnect_initial_s=0.05, reconnect_max_s=0.2,
                                                      request_timeout_s=3.0))
        window = PrinterWindow(host=sim.host if connect else "", mainboard_id=sim.mainboard_id if connect else "",
                               ws_port=sim.ws_port, discovery_port=sim.udp_port, autoconnect=False, **kwargs)
        window.inform = lambda title, text: None
        windows.append(window)
        if connect:
            wait_until(application, lambda: window.session.connected and window.session.status is not None
                       and window.session.attributes is not None and "/local/" in window._listings)
        return window
    yield make
    for window in windows:
        window.confirm = lambda *_a: True
        window.close()
    settle(application, 0.05)


def printing(sim, layer=5, total=20, sub=3):
    sim.set_status({"CurrentStatus": [1], "PrintInfo": {"Status": sub, "CurrentLayer": layer, "TotalLayer": total,
                                                        "CurrentTicks": layer * 5000, "TotalTicks": total * 5000,
                                                        "Filename": "demo_a.goo", "TaskId": "job-1"}})


def test_connects_once_and_reads_state_with_cmd_1_and_0_only(application, sim, make_window):
    window = make_window()
    settle(application, 0.3)
    sent = cmds(sim)
    assert sent.count(1) == 1 and sent.count(0) == 1
    assert not MOTION & set(sent)
    assert sim.stats()["ws_connections"] == 1
    assert window.status_panel.text("state") == "Idle"
    assert window.connection.state.text().startswith("Connected")
    # The printer was saved for next time.
    assert window.store.find(sim.mainboard_id).host == sim.host


def test_status_updates_are_pushed_without_cmd_0(application, sim, make_window):
    window = make_window()
    sim.clear_received()
    for layer in (3, 4, 5):
        printing(sim, layer=layer)
        wait_until(application, lambda layer=layer: window.status_panel.text("layer").startswith(f"{layer} / 20"))
    settle(application, 0.2)
    assert window.status_panel.text("elapsed") == "25 s"
    assert window.status_panel.text("remaining") == "1 min 15 s"
    assert "Exposing" in window.job_bar.summary.text()
    assert not {0, 1} & set(cmds(sim))


def test_busy_printer_gates_file_actions_without_flashing(application, sim, make_window):
    window = make_window(video_backend=FakeVideo())
    wait_until(application, lambda: window.model.download_supported is True)
    window.files.select("/local/demo_a.goo")
    application.processEvents()
    assert all(window.controls[k] for k in ("upload", "delete", "start", "history", "video"))
    assert window.controls["download"] and window.files.download_button.isVisibleTo(window.files)

    changes = []

    class Counter(QtCore.QObject):
        def eventFilter(self, obj, event):
            if event.type() == QtCore.QEvent.EnabledChange:
                changes.append(obj)
            return False
    counter = Counter()
    buttons = [w for widgets in window._buttons.values() for w in widgets if isinstance(w, QtWidgets.QWidget)]
    for button in buttons:
        button.installEventFilter(counter)

    printing(sim, layer=1)
    wait_until(application, lambda: not window.controls["upload"])
    assert not any(window.controls[k] for k in ("upload", "download", "delete", "start"))
    assert window.controls["history"] and window.controls["video"] and window.controls["stop"]
    assert window.controls["pause"] and window.job_bar.pause_button.text() == "Pause"
    changes.clear()
    for layer in range(2, 8):
        printing(sim, layer=layer)
    wait_until(application, lambda: window.status_panel.text("layer").startswith("7 / 20"))
    settle(application, 0.1)
    assert changes == []   # pushes during a print never touch a button's enabled state
    for button in buttons:
        button.removeEventFilter(counter)


def test_control_model_rules():
    idle = ControlModel(connection="connected", has_status=True, machine=frozenset({0}), file_selected=True,
                        download_supported=False)
    states = control_states(idle)
    assert states["upload"] and states["start"] and states["delete"] and not states["download"]
    assert not control_states(ControlModel(connection="connected", has_status=True, root="/usb/"))["upload"]
    transferring = control_states(ControlModel(connection="connected", has_status=True, uploading=True,
                                               file_selected=True))
    assert transferring["cancel_transfer"] and not transferring["start"] and transferring["history"]
    paused = control_states(ControlModel(connection="connected", has_status=True, machine=frozenset({1}),
                                         print_status=6))
    assert paused["pause"] and paused["stop"]
    assert not control_states(ControlModel(connection="reconnecting"))["connect"]


def test_reconnect_after_drop_rehydrates_the_job_with_cmd_1_and_0_only(application, sim, make_window):
    window = make_window()
    printing(sim, layer=7)
    wait_until(application, lambda: window.status_panel.text("layer").startswith("7 / 20"))
    sim.clear_received()
    sim.drop_connection()
    wait_until(application, lambda: window.session.reconnects == 1 and window.session.connected)
    wait_until(application, lambda: window.connection.state.text().startswith("Connected"))
    settle(application, 0.3)
    sent = set(cmds(sim))
    assert sent == {0, 1}
    assert sim.stats()["ws_connections"] == 2
    assert window.status_panel.text("layer").startswith("7 / 20")
    assert "Exposing" in window.job_bar.summary.text()
    assert sim.status()["CurrentStatus"] == [1]   # the job was left alone


def test_film_bar_colours(application, sim, make_window):
    assert film_state(8581, 60000).level == "ok"
    assert film_state(54000, 60000).level == "warn"
    assert film_state(60000, 60000).level == "warn"
    assert film_state(60001, 60000).level == "over"
    assert film_state(None, 60000).level == "unknown"
    window = make_window()
    assert window.film_bar.level == "ok" and window.film_bar.text() == "Release film: 8581 / 60000 (14 %)"
    for count, level in ((54000, "warn"), (61000, "over"), (100, "ok")):
        sim.set_status({"ReleaseFilm": count})
        wait_until(application, lambda level=level: window.film_bar.level == level)
        assert window.film_bar.color() == FILM_COLORS[level]
    sim.set_status({"ReleaseFilm": 61000})
    wait_until(application, lambda: window.film_bar.text() == "Release film: 61000 / 60000 (102 %)")


def _starter(tick, accept=True, film=False, seen=None):
    def run(dialog):
        if seen is not None:
            seen.append(dialog)
        if isinstance(dialog, StartDialog):
            if tick:
                dialog.confirm.setChecked(True)
            if film:
                dialog.film_ack.setChecked(True)
        if accept:
            dialog.accept()
        else:
            dialog.reject()
        return dialog.result()
    return run


def test_start_needs_explicit_confirmation(application, sim, make_window):
    window = make_window()
    window.files.select("/local/demo_a.goo")
    application.processEvents()
    seen = []
    window.exec_dialog = _starter(tick=False, seen=seen)
    assert not window.start_print_dialog()        # accepted without the confirmation box
    window.exec_dialog = _starter(tick=True, accept=False)
    assert not window.start_print_dialog()        # cancelled
    settle(application, 0.1)
    assert 128 not in cmds(sim)
    checks = {c.name: c for c in seen[0].checks}
    assert checks["Printer idle"].ok and checks["File on the printer"].ok
    window.exec_dialog = _starter(tick=True)
    assert window.start_print_dialog()
    wait_until(application, lambda: 128 in cmds(sim))
    start = next(r for r in requests(sim) if r["Cmd"] == 128)
    assert start["Data"]["Filename"] == "demo_a.goo"
    wait_until(application, lambda: window.controls.get("stop"))
    # Stop asks first; "no" sends nothing.
    window.confirm = lambda *_a: False
    window.stop_print()
    settle(application, 0.1)
    assert 130 not in cmds(sim)
    window.confirm = lambda *_a: True
    window.stop_print()
    wait_until(application, lambda: 130 in cmds(sim))


def test_film_over_limit_is_acknowledged_once_per_window(application, sim, make_window):
    sim.set_status({"ReleaseFilm": 61000})
    window = make_window()
    window.files.select("/local/demo_a.goo")
    seen = []
    window.exec_dialog = _starter(tick=True, seen=seen)
    assert not window.start_print_dialog()        # the film box was not ticked
    assert seen[-1].needs_film_ack
    window.exec_dialog = _starter(tick=True, film=True, seen=seen)
    assert window.start_print_dialog()
    wait_until(application, lambda: 128 in cmds(sim))
    sim.set_status({"CurrentStatus": [0], "PrintInfo": {"Status": 9}})
    wait_until(application, lambda: window.controls.get("start") is False or window.status_panel.text("state") == "Idle")
    wait_until(application, lambda: window.status_panel.text("state") == "Idle")
    window.files.select("/local/demo_a.goo")
    window.exec_dialog = _starter(tick=True, accept=False, seen=seen)
    window.start_print_dialog()
    assert not seen[-1].needs_film_ack
    assert any(c.name == "Release film" and c.ok is False for c in seen[-1].checks)


def test_preflight_flags_resolution_usb_and_busy(tmp_path):
    goo = tmp_path / "small.goo"
    data = bytearray(195400)
    data[195314:195318] = (1000).to_bytes(2, "big") + (500).to_bytes(2, "big")
    goo.write_bytes(bytes(data))
    status = {"Status": {"CurrentStatus": [1], "ReleaseFilm": 10}}
    attributes = {"Attributes": {"Resolution": "8520x4320", "UsbDiskStatus": 0, "ReleaseFilmMax": 100,
                                 "SupportFileType": ["GOO"]}}
    checks = {c.name: c for c in preflight_checks(status=status, attributes=attributes, remote_path="/usb/small.goo",
                                                  listed_paths=["/usb/small.goo"], local_path=goo)}
    assert checks["Printer idle"].ok is False
    assert checks["Resolution"].ok is False and "1000 x 500" in checks["Resolution"].text
    assert checks["USB drive"].ok is False
    assert checks["File format"].ok is True


def test_video_toggle_sends_386_and_paints_frames(application, sim, make_window):
    video = FakeVideo()
    window = make_window(video_backend=video)
    window.show()
    assert not window.video_panel.toggle.isChecked()   # off by default
    window.video_panel.toggle.setChecked(True)
    wait_until(application, lambda: video.sessions and window.video_panel.view.frames_received > 2)
    window.video_panel.view.repaint()
    assert window.video_panel.view.frames_painted > 0
    video_cmds = [r["Data"]["Enable"] for r in requests(sim) if r["Cmd"] == 386]
    assert video_cmds == [1]
    assert video.sessions[0].url.startswith("rtsp://127.0.0.1:")
    # Hidden: the stream stops and the slot is freed; shown again: it resumes.
    window.hide()
    wait_until(application, lambda: [r["Data"]["Enable"] for r in requests(sim) if r["Cmd"] == 386] == [1, 0])
    wait_until(application, lambda: video.sessions[0].stopped)
    window.show()
    wait_until(application, lambda: len(video.sessions) == 2)
    window.video_panel.toggle.setChecked(False)
    wait_until(application, lambda: [r["Data"]["Enable"] for r in requests(sim) if r["Cmd"] == 386] == [1, 0, 1, 0])
    assert not MOTION & set(cmds(sim))


def test_video_toggle_is_disabled_with_a_reason_without_a_decoder(application, sim, make_window):
    window = make_window(video_backend=VideoBackend(None, "This build has no video decoder."))
    assert not window.controls["video"]
    assert window.video_panel.reason.text() == "This build has no video decoder."


def test_real_video_module_paints_simulator_frames(application, sim, make_window):
    backend = VideoBackend.detect()
    if not backend.available:
        pytest.skip(f"native video unavailable: {backend.reason}")
    from voxelmill._native import video
    assert pw.enable_sim_video()
    try:
        window = make_window(video_backend=backend)
        window.show()
        window.video_panel.toggle.setChecked(True)
        wait_until(application, lambda: window.video_panel.view.frames_received > 2, timeout=10)
        window.video_panel.view.repaint()
        view = window.video_panel.view
        assert view.frames_painted > 0
        assert (view.image.width(), view.image.height()) == (64, 48)
        assert window._video_stream.notifier is not None   # woken by the session, not a timer
        window.video_panel.toggle.setChecked(False)
        wait_until(application, lambda: [r["Data"]["Enable"] for r in requests(sim) if r["Cmd"] == 386] == [1, 0])
    finally:
        video.set_sim_video(b"")


def test_close_sends_no_print_command_and_frees_the_video_slot(application, sim, make_window):
    window = make_window(video_backend=FakeVideo())
    printing(sim, layer=3)
    wait_until(application, lambda: window.controls.get("stop"))
    window.video_panel.toggle.setChecked(True)
    wait_until(application, lambda: 386 in cmds(sim))
    window.close()
    wait_until(application, lambda: [r["Data"]["Enable"] for r in requests(sim) if r["Cmd"] == 386][-1:] == [0])
    wait_until(application, lambda: sim.stats()["ws_open"] == 0)
    assert not MOTION & set(cmds(sim))
    assert sim.status()["CurrentStatus"] == [1]


def test_close_with_a_running_upload_asks_then_cancels_with_cmd_255(application, sim, make_window):
    window = make_window()

    class Handle:
        cancelled = False

        def cancel(self):
            Handle.cancelled = True
    window.session.upload = {"handle": Handle(), "name": "big.goo", "uuid": "u" * 32, "path": None}
    window._refresh_controls()
    assert window.controls["cancel_transfer"] and not window.controls["upload"] and not window.controls["start"]
    window.confirm = lambda *_a: False
    window.close()
    assert window.isVisible() or not window._closed
    assert 255 not in cmds(sim)
    window.confirm = lambda *_a: True
    window.close()
    wait_until(application, lambda: 255 in cmds(sim))
    assert Handle.cancelled
    cancel = next(r for r in requests(sim) if r["Cmd"] == 255)
    assert cancel["Data"] == {"Uuid": "u" * 32, "FileName": "big.goo"}
    assert not MOTION & set(cmds(sim))


def test_upload_shows_the_name_clash_dialog_then_uploads(application, sim, make_window, tmp_path):
    window = make_window()
    wait_until(application, lambda: window.model.download_supported is True)
    same = tmp_path / "demo_a.goo"
    same.write_bytes(sim.get_file("/local/demo_a.goo"))
    seen = []

    def decline(dialog):
        seen.append(dialog)
        dialog.reject()
        return dialog.result()
    window.exec_dialog = decline
    assert window.upload_file(same)
    wait_until(application, lambda: seen)
    assert seen[0].default_action == "skip" and seen[0].choice() == "skip"
    wait_until(application, lambda: window.controls["upload"])
    fresh = tmp_path / "part.goo"
    fresh.write_bytes(b"\x01" * 5000)
    sim.clear_received()
    assert window.upload_file(fresh)
    wait_until(application, lambda: "/local/part.goo" in sim.files(), timeout=10)
    wait_until(application, lambda: any(e["path"] == "/local/part.goo" for e in window._listings["/local/"]))
    assert window.files.selected_path() == "/local/part.goo"
    assert window.controls["upload"]
    assert set(cmds(sim)) <= {258}   # the upload itself is HTTP; afterwards one re-list


def test_delete_asks_first(application, sim, make_window):
    window = make_window()
    window.files.select("/local/demo_b.ctb")
    application.processEvents()
    window.confirm = lambda *_a: False
    window.delete_selected()
    settle(application, 0.1)
    assert 259 not in cmds(sim)
    window.confirm = lambda *_a: True
    window.delete_selected()
    wait_until(application, lambda: "/local/demo_b.ctb" not in sim.files())
    wait_until(application, lambda: all(e["path"] != "/local/demo_b.ctb" for e in window._listings["/local/"]))


def test_discover_explains_when_nothing_answers(application, sim, make_window):
    calls = []

    def nothing(**kwargs):
        calls.append(kwargs)
        return DiscoveryReport(hosts=tuple(kwargs.get("hosts", ())), broadcast=True)
    window = make_window(connect=False, discoverer=nothing)
    window.connection.host.setText("10.9.8.7")
    window.discover()
    wait_until(application, lambda: calls and window.connection.discover_button.isEnabled())
    assert calls[0]["hosts"] == ["10.9.8.7"] and calls[0]["broadcast"] is True
    assert window.connection.state.text().startswith("No SDCP printer answered.")


def test_discover_then_connect_learns_the_printer(application, sim, make_window):
    window = make_window(connect=False)
    window.connection.host.setText(sim.host)
    window.discover()
    wait_until(application, lambda: window.connection.saved.count() > 1, timeout=8)
    entry = window.connection.current_entry()
    assert entry["mainboard_id"] == sim.mainboard_id
    window.connection.connect_button.click()
    wait_until(application, lambda: window.session.connected and window.session.status is not None)


def test_history_shows_reasons_thumbnails_and_downloads_timelapse(application, sim, make_window, tmp_path):
    task = sim.add_history("failed.goo", task_status=2, error_reason=11, timelapse=True)
    window = make_window()
    window.tabs.setCurrentWidget(window.history)
    wait_until(application, lambda: task in window.history._items)
    item = window.history._items[task]
    assert item.text(5) == error_reason_text(11) == "Release film has reached its maximum use count"
    wait_until(application, lambda: not item.icon(0).isNull())
    assert window.store.thumbnail_path(sim.mainboard_id, task).is_file()
    window.history.tree.setCurrentItem(item)
    item.setSelected(True)
    application.processEvents()
    assert "11: Release film" in window.history.details.toPlainText()
    assert window.controls["timelapse_download"]
    printing(sim, layer=2)
    wait_until(application, lambda: not window.controls["timelapse_download"])
    assert window.controls["history"]
    sim.set_status({"CurrentStatus": [0]})
    wait_until(application, lambda: window.controls["timelapse_download"])
    target = tmp_path / "out.mp4"
    window.ask_save_path = lambda *_a: str(target)
    window._timelapse_clicked()
    wait_until(application, lambda: target.is_file() and window.session.download is None, timeout=10)
    assert target.stat().st_size == 200 * 1024 or target.stat().st_size > 100000


def test_rename_and_timelapse_toggle(application, sim, make_window):
    window = make_window()
    window.ask_text = lambda *_a: "Bench printer"
    window.rename_printer()
    wait_until(application, lambda: sim.attributes()["Name"] == "Bench printer")
    window.info_panel.timelapse.setChecked(True)
    wait_until(application, lambda: sim.status()["TimeLapseStatus"] == 1)
    assert "every 10 layers" in window.info_panel.timelapse_settings.text()


def test_single_instance_and_settings_persist(application, sim, tmp_path):
    store = PrinterStore(tmp_path / "p.json", tmp_path / "c")
    kwargs = dict(store=store, autoconnect=False, video_backend=VideoBackend(None, "none"))
    first = pw.open_printer_window(show=False, **kwargs)
    try:
        assert pw.open_printer_window(show=False, **kwargs) is first
        assert pw.printer_window_instance() is first
    finally:
        first.close()
    assert pw.printer_window_instance() is None
    pw.save_settings(PrinterSettings(video_fps_cap=500, upload_chunk_kib=1, verify_uploads=False))
    loaded = pw.load_settings()
    assert loaded.video_fps_cap == 60.0 and loaded.upload_chunk_kib == 4 and loaded.verify_uploads is False


def test_send_to_printer_uploads_in_the_background_then_offers_a_start(application, sim, tmp_path):
    from voxelmill.gui.send_to_printer import send_to_printer
    store = PrinterStore(tmp_path / "p.json", tmp_path / "c")
    window = pw.open_printer_window(show=False, host=sim.host, mainboard_id=sim.mainboard_id, ws_port=sim.ws_port,
                                    store=store, autoconnect=False, video_backend=VideoBackend(None, "none"))
    try:
        offered = []
        window.exec_dialog = _starter(tick=False, accept=False, seen=offered)
        editor = QtWidgets.QMainWindow()
        path = tmp_path / "plate.goo"
        path.write_bytes(b"\x02" * 3000)
        assert send_to_printer(editor, path) is window
        wait_until(application, lambda: "/local/plate.goo" in sim.files(), timeout=10)
        wait_until(application, lambda: offered)
        assert isinstance(offered[0], StartDialog) and offered[0].remote_path == "/local/plate.goo"
        assert 128 not in cmds(sim)
        assert not window.isVisible()
    finally:
        window.close()


def test_screenshot_writes_the_window_and_closes_it(application, sim, tmp_path):
    """``monitor --screenshot``: a PNG of the window, then the window closes and nothing is sent."""
    store = PrinterStore(tmp_path / "p.json", tmp_path / "c")
    target = tmp_path / "shots" / "printer.png"
    code = pw.run_printer_window(host=sim.host, mainboard_id=sim.mainboard_id, ws_port=sim.ws_port,
                                 discovery_port=sim.udp_port, store=store,
                                 video_backend=VideoBackend(None, "test build: no decoder"),
                                 screenshot=target, screenshot_delay_ms=1500)
    assert code == 0
    assert target.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    image = QtGui.QImage(str(target))
    assert image.width() > 200 and image.height() > 200
    assert pw.printer_window_instance() is None
    sent = [r for r in requests(sim) if r.get("Cmd") in (128, 129, 130, 131)]
    assert not sent, "a screenshot never sends a print command"


def test_monitor_parsers_take_the_screenshot_options():
    from voxelmill.cli import build_parser
    parser = build_parser()
    args = parser.parse_args(["monitor", "--demo", "--screenshot", "x.png", "--screenshot-delay-ms", "10"])
    assert args.screenshot == "x.png" and args.screenshot_delay_ms == 10
    args = parser.parse_args(["printer", "monitor", "--screenshot", "y.png"])
    assert args.screenshot == "y.png" and args.screenshot_delay_ms == 4000
