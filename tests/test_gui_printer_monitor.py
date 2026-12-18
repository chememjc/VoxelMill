"""The old printer-monitor entry points now open the printer window (demo mode uses the simulator)."""
import json
import time

import pytest

pytest.importorskip("PySide6")
net_sim = pytest.importorskip("voxelmill._native").net_sim

from voxelmill.gui import printer_window as pw  # noqa: E402
from voxelmill.gui.printer_monitor import PrinterMonitorDialog, run_monitor  # noqa: E402


def wait_until(application, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        application.processEvents()
        time.sleep(0.005)
    assert predicate()


def test_monitor_shim_opens_the_window_in_demo_mode_against_the_simulator(application):
    dialog = PrinterMonitorDialog(demo=True, video_backend=pw.VideoBackend(None, "none"))
    window = dialog.window
    try:
        assert isinstance(window, pw.PrinterWindow) and pw.printer_window_instance() is window
        assert dialog.exec() == 0          # non-modal: returns at once
        assert window.isVisible()
        sim = window.simulator
        assert sim is not None and sim.running
        wait_until(application, lambda: window.session.connected and window.files.tree.topLevelItemCount() > 0)
        assert window.connection.host.text() == "127.0.0.1"
        assert "demo" in window.windowTitle()
        sent = [json.loads(t)["Data"]["Cmd"] for t in sim.received()]
        assert sent.count(0) == 1 and sent.count(1) == 1
    finally:
        dialog.close()
    assert pw.printer_window_instance() is None
    assert window.simulator is None        # the demo simulator stops with the window


def test_monitor_shim_is_a_single_instance(application, tmp_path):
    from voxelmill.printer_store import PrinterStore
    kwargs = dict(store=PrinterStore(tmp_path / "p.json", tmp_path / "c"), autoconnect=False,
                  video_backend=pw.VideoBackend(None, "none"))
    first = PrinterMonitorDialog(**kwargs)
    try:
        second = PrinterMonitorDialog(**kwargs)
        assert second.window is first.window
    finally:
        first.close()


def test_run_monitor_keeps_its_signature(monkeypatch):
    calls = []
    monkeypatch.setattr("voxelmill.gui.printer_monitor.run_printer_window", lambda **kw: calls.append(kw) or 0)
    assert run_monitor(host="10.0.0.2", mainboard_id="abc", demo=False) == 0
    assert calls == [{"host": "10.0.0.2", "mainboard_id": "abc", "demo": False,
                      "screenshot": None, "screenshot_delay_ms": 4000}]
