"""Compatibility shim: the old modal printer monitor is now the non-modal printer window.

``PrinterMonitorDialog`` and ``run_monitor`` keep their signatures for the
callers that still use them (``voxelmill monitor``, the editor's
Tasks > Printer monitor...), and simply open :mod:`.printer_window`. Demo
mode runs the window against the loopback C++ printer simulator.
"""
from __future__ import annotations

from typing import Any

from PySide6 import QtWidgets

from .printer_window import PrinterWindow, open_printer_window, run_printer_window


class PrinterMonitorDialog:
    """Opens (or raises) the single printer window. ``exec()`` returns at once: the window is non-modal."""

    def __init__(self, parent: QtWidgets.QWidget | None = None, *, host: str = "", mainboard_id: str = "",
                 demo: bool = False, **kwargs: Any):
        self.window: PrinterWindow = open_printer_window(parent, host=host, mainboard_id=mainboard_id,
                                                         demo=demo, show=False, **kwargs)

    def exec(self) -> int:
        self.show()
        return 0

    def show(self) -> None:
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def close(self) -> bool:
        return bool(self.window.close())


def run_monitor(*, host: str = "", mainboard_id: str = "", demo: bool = False,
                screenshot: str | None = None, screenshot_delay_ms: int = 4000) -> int:
    """``voxelmill monitor``: the printer window on its own (``demo`` uses the simulator)."""
    return run_printer_window(host=host, mainboard_id=mainboard_id, demo=demo, screenshot=screenshot,
                              screenshot_delay_ms=screenshot_delay_ms)


__all__ = ["PrinterMonitorDialog", "run_monitor"]
