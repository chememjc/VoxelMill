"""Send to printer: upload a just-exported GOO in the background, then optionally start it.

The editor calls :func:`send_to_printer` after a GOO export. The upload runs
through the printer window's session (one WebSocket per printer), so the
name-clash question, the busy gating and the start pre-flight are the same
as in the window. Progress goes to the editor's status bar; the window is
only brought up when there is no connection to use yet.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6 import QtWidgets

from .printer_window import PrinterWindow, open_printer_window, printer_window_instance


def _status_bar(parent: Any) -> Any:
    getter = getattr(parent, "statusBar", None)
    if callable(getter):
        try:
            return getter()
        except RuntimeError:
            return None
    return None


def send_to_printer(parent: QtWidgets.QWidget | None, goo_path: Path | str, *, offer_start: bool = True,
                    md5: str | None = None, **window_kwargs: Any) -> PrinterWindow:
    """Upload ``goo_path`` to the current (or default saved) printer; offer a start afterwards.

    ``md5`` is the file's MD5 when the GOO writer already knows it, which saves
    the native upload one hashing pass. Returns the printer window that owns
    the transfer (hidden unless it has to ask for a connection).
    """
    path = Path(goo_path)
    bar = _status_bar(parent)
    if not path.is_file():
        if bar is not None:
            bar.showMessage(f"Printer: {path.name} does not exist.", 15000)
        raise FileNotFoundError(str(path))
    window = printer_window_instance()
    if window is None:
        # Created hidden; it connects to the default saved printer by itself.
        window = open_printer_window(parent, show=False, **window_kwargs)
    if bar is not None:
        bar.showMessage(f"Printer: sending {path.name}...", 15000)
    window.queue_send(path, offer_start=offer_start, status_bar=bar, md5=md5)
    return window


__all__ = ["send_to_printer"]
