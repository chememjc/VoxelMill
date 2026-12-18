"""Widgets of the printer window: connection bar, status, film bar, files, job, history, video.

Every panel here is passive: it shows what it is given and exposes its
buttons, and the window (``printer_window.py``) owns the session, the
derived control model and every command. Panels update a label only when
its text changes, so a status push every layer does not repaint the window.

The text tables (machine and print states, the 0-34 abort reasons, the
Cmd 128 acknowledgements) follow docs/sdcp.md sections 3.3, 5.3-5.5 and 6.3.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from PySide6 import QtCore, QtGui, QtWidgets


# ---------------------------------------------------------------------------
# Protocol text tables
# ---------------------------------------------------------------------------

MACHINE_STATUS_TEXT = {0: "Idle", 1: "Printing", 2: "Receiving a file", 3: "Exposure test",
                       4: "Device self-check"}

PRINT_STATUS_TEXT = {0: "Idle", 1: "Homing", 2: "Lowering", 3: "Exposing", 4: "Lifting",
                     5: "Pausing", 6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete",
                     10: "Checking the file"}

#: ``PrintInfo.ErrorNumber`` (live status), docs/sdcp.md 5.5.
PRINT_ERROR_TEXT = {0: "", 1: "File MD5 check failed", 2: "File read failed",
                    3: "Resolution does not match the printer", 4: "File format not recognized",
                    5: "File is for another machine model"}

#: Cmd 128 acknowledgements, docs/sdcp.md 3.3.
START_ACK_TEXT = {0: "OK", 1: "The printer is busy", 2: "The file was not found on the printer",
                  3: "The file failed its MD5 check", 4: "The printer could not read the file",
                  5: "The file's resolution does not match the printer",
                  6: "The printer does not recognize the file format",
                  7: "The file is for another machine model"}

#: Cmd 386 acknowledgements, docs/sdcp.md 7.
VIDEO_ACK_TEXT = {1: "All of the printer's video stream slots are in use",
                  2: "The printer has no camera", 3: "The printer reported an unknown camera error"}

TASK_STATUS_TEXT = {0: "Other", 1: "Completed", 2: "Failed", 3: "Stopped"}

TIMELAPSE_STATUS_TEXT = {0: "Not recorded", 1: "Available", 2: "Deleted", 3: "Generating",
                         4: "Generation failed"}

#: ``ErrorStatusReason`` in Cmd 321 task details, docs/sdcp.md 6.3.
ERROR_REASON_TEXT = {
    0: "Normal",
    1: "Over-temperature",
    2: "Strain gauge calibration failed",
    3: "Low resin level detected",
    4: "The model needs more resin than the vat holds",
    5: "No resin detected",
    6: "Foreign object detected",
    7: "Auto-levelling failed",
    8: "Model detachment detected",
    9: "Strain gauge not connected",
    10: "LCD screen connection abnormal",
    11: "Release film has reached its maximum use count",
    12: "USB drive removed; printing stopped",
    13: "X-axis motor anomaly; printing stopped",
    14: "Z-axis motor anomaly; printing stopped",
    15: "Resin level above maximum; printing stopped",
    16: "Resin level too low; printing stopped",
    17: "Home position calibration failed (check the motor and limit switch)",
    18: "Model detected on the platform; clean it and restart",
    19: "Printing exception",
    20: "Motor movement abnormality",
    21: "No model detected",
    22: "Model warping detected",
    23: "Y-axis homing failed (deprecated code)",
    24: "File error",
    25: "Camera error; check the connection or turn the feature off",
    26: "Network connection error; or turn the feature off",
    27: "Server connection failed; or turn the feature off",
    28: "Printer not bound to an app; enable remote control for time-lapse or turn it off",
    29: "Check the installation of the automatic resin feeder",
    30: "Resin in the container is running low",
    31: "Auto feeder not installed correctly or its data cable is disconnected",
    32: "Automatic resin feed timed out; check for a blocked resin tube",
    33: "Resin vat temperature sensor not connected",
    34: "Resin vat temperature sensor over-temperature",
}

#: DevicesStatus keys, their label and the value that means "fine".
#: ``RelaseFilmState`` is misspelled on the wire and inverted (1 = normal).
DEVICE_SENSORS = (
    ("TempSensorStatusOfUVLED", "UV LED sensor", {0: "disconnected", 1: "ok", 2: "abnormal"}),
    ("LCDStatus", "LCD", {0: "disconnected", 1: "ok"}),
    ("SgStatus", "Strain gauge", {0: "disconnected", 1: "ok", 2: "calibration failed"}),
    ("ZMotorStatus", "Z motor", {0: "disconnected", 1: "ok"}),
    ("RotateMotorStatus", "Tilt motor", {0: "disconnected", 1: "ok"}),
    ("XMotorStatus", "X motor", {0: "disconnected", 1: "ok"}),
    ("RelaseFilmState", "Release film", {0: "abnormal", 1: "ok"}),
)

#: Written as an escape so the source stays ASCII.
CELSIUS = "\u00b0C"
FILM_WARN_PERCENT = 90.0
FILM_COLORS = {"ok": "#3a9d4a", "warn": "#d99a00", "over": "#c62828", "unknown": "#808080"}


def error_reason_text(code: Any) -> str:
    try:
        number = int(code)
    except (TypeError, ValueError):
        return f"Unknown reason ({code})" if code not in (None, "") else ""
    return ERROR_REASON_TEXT.get(number, f"Unknown reason ({number})")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def machine_statuses(status: Mapping[str, Any] | None) -> frozenset[int]:
    """``CurrentStatus`` as a set; it is an array on the Mars 5 Ultra, a scalar in the spec."""
    body = status.get("Status", status) if isinstance(status, Mapping) else {}
    raw = body.get("CurrentStatus", []) if isinstance(body, Mapping) else []
    values = raw if isinstance(raw, list) else [raw]
    out = set()
    for value in values:
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            continue
    return frozenset(out)


def status_body(status: Mapping[str, Any] | None) -> Mapping[str, Any]:
    body = status.get("Status") if isinstance(status, Mapping) else None
    return body if isinstance(body, Mapping) else {}


def attributes_body(attributes: Mapping[str, Any] | None) -> Mapping[str, Any]:
    body = attributes.get("Attributes") if isinstance(attributes, Mapping) else None
    return body if isinstance(body, Mapping) else {}


def print_info(status: Mapping[str, Any] | None) -> Mapping[str, Any]:
    info = status_body(status).get("PrintInfo")
    return info if isinstance(info, Mapping) else {}


def format_duration(ms: Any) -> str:
    seconds = max(0, as_int(ms) // 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {secs:02d} s"
    return f"{secs} s"


def format_bytes(value: Any) -> str:
    number = as_float(value)
    if number is None or number < 0:
        return "unknown"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if number < 1024 or unit == "TiB":
            return f"{number:.0f} {unit}" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024
    return f"{number:.1f} TiB"


@dataclass(frozen=True)
class FilmState:
    used: int | None
    maximum: int | None
    percent: float | None
    #: "ok" below 90 %, "warn" from 90 % to 100 %, "over" above 100 %,
    #: "unknown" when the printer did not report both numbers.
    level: str

    @property
    def text(self) -> str:
        if self.used is None:
            return "Release film: unknown"
        if not self.maximum:
            return f"Release film: {self.used} uses (no rated maximum reported)"
        return f"Release film: {self.used} / {self.maximum} ({self.percent:.0f} %)"


def film_state(used: Any, maximum: Any) -> FilmState:
    count = as_int(used, -1)
    rated = as_int(maximum, -1)
    if count < 0:
        return FilmState(None, rated if rated > 0 else None, None, "unknown")
    if rated <= 0:
        return FilmState(count, None, None, "unknown")
    percent = count * 100.0 / rated
    level = "over" if percent > 100.0 else ("warn" if percent >= FILM_WARN_PERCENT else "ok")
    return FilmState(count, rated, percent, level)


def film_from(status: Mapping[str, Any] | None, attributes: Mapping[str, Any] | None) -> FilmState:
    return film_state(status_body(status).get("ReleaseFilm"), attributes_body(attributes).get("ReleaseFilmMax"))


def parse_resolution(text: Any) -> tuple[int, int] | None:
    """``"8520x4320"`` -> (8520, 4320); None when absent or malformed."""
    if not isinstance(text, str) or "x" not in text.lower():
        return None
    left, _, right = text.lower().partition("x")
    try:
        width, height = int(left.strip()), int(right.strip())
    except ValueError:
        return None
    return (width, height) if width > 0 and height > 0 else None


#: GOO header offsets of resolution_x / resolution_y (big-endian u16), see goo.HEADER_FIELDS.
_GOO_RESOLUTION_OFFSET = 195314


def local_goo_resolution(path: Path | str | None) -> tuple[int, int] | None:
    """Pixel resolution stored in a local GOO header, read without decoding any layer."""
    if not path:
        return None
    file_path = Path(path)
    if file_path.suffix.lower() != ".goo":
        return None
    try:
        with file_path.open("rb") as stream:
            stream.seek(_GOO_RESOLUTION_OFFSET)
            raw = stream.read(4)
    except OSError:
        return None
    if len(raw) != 4:
        return None
    width, height = struct.unpack(">HH", raw)
    return (width, height) if width and height else None


# ---------------------------------------------------------------------------
# Small widget helpers
# ---------------------------------------------------------------------------

class _TextCache:
    """setText only when the text differs, so a push per layer stays cheap."""

    def __init__(self) -> None:
        self._labels: dict[str, QtWidgets.QLabel] = {}

    def add(self, key: str, label: QtWidgets.QLabel) -> QtWidgets.QLabel:
        self._labels[key] = label
        return label

    def set(self, key: str, text: str, tooltip: str | None = None) -> None:
        label = self._labels[key]
        if label.text() != text:
            label.setText(text)
        if tooltip is not None and label.toolTip() != tooltip:
            label.setToolTip(tooltip)

    def text(self, key: str) -> str:
        return self._labels[key].text()


# ---------------------------------------------------------------------------
# Connection bar
# ---------------------------------------------------------------------------

class ConnectionBar(QtWidgets.QWidget):
    """Saved printers, a host field, Discover and Connect/Disconnect."""

    printer_chosen = QtCore.Signal(object)   # dict(host, mainboard_id, name) or None

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.saved = QtWidgets.QComboBox()
        self.saved.setMinimumContentsLength(18)
        self.saved.setToolTip("Saved and discovered printers. A printer is saved when you connect to it.")
        self.host = QtWidgets.QLineEdit()
        self.host.setPlaceholderText("Printer IP address")
        self.host.setToolTip("Type the printer's address when discovery cannot reach it (VPN, other subnet).")
        self.discover_button = QtWidgets.QPushButton("Discover")
        self.discover_button.setToolTip("Ask every network interface (and the typed address) for SDCP printers.")
        self.connect_button = QtWidgets.QPushButton("Connect")
        self.disconnect_button = QtWidgets.QPushButton("Disconnect")
        self.disconnect_button.setToolTip("Close the connection. This never pauses or stops a print.")
        self.state = QtWidgets.QLabel("Not connected")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QtWidgets.QLabel("Printer"))
        layout.addWidget(self.saved, 1)
        layout.addWidget(self.host, 1)
        for widget in (self.discover_button, self.connect_button, self.disconnect_button):
            layout.addWidget(widget)
        layout.addWidget(self.state, 1)
        self.saved.activated.connect(self._chosen)

    def set_printers(self, entries: Iterable[Mapping[str, Any]], select_host: str = "") -> None:
        """Fill the combo with {"name","host","mainboard_id","saved"} entries."""
        self.saved.blockSignals(True)
        try:
            self.saved.clear()
            self.saved.addItem("(choose a printer)", None)
            chosen = 0
            for entry in entries:
                label = f"{entry.get('name') or entry.get('host')}  ({entry.get('host')})"
                if not entry.get("saved", True):
                    label += "  [found]"
                self.saved.addItem(label, dict(entry))
                if select_host and entry.get("host") == select_host:
                    chosen = self.saved.count() - 1
            self.saved.setCurrentIndex(chosen)
        finally:
            self.saved.blockSignals(False)

    def _chosen(self, index: int) -> None:
        entry = self.saved.itemData(index)
        if isinstance(entry, dict):
            self.host.setText(str(entry.get("host", "")))
        self.printer_chosen.emit(entry if isinstance(entry, dict) else None)

    def current_entry(self) -> dict[str, Any] | None:
        entry = self.saved.currentData()
        return entry if isinstance(entry, dict) else None

    def set_state(self, text: str) -> None:
        if self.state.text() != text:
            self.state.setText(text)


# ---------------------------------------------------------------------------
# Status panel and film bar
# ---------------------------------------------------------------------------

class StatusPanel(QtWidgets.QGroupBox):
    """Machine state, job progress, temperatures, sensors, storage and stream slots."""

    ROWS = (("state", "Machine"), ("job", "Print"), ("layer", "Layer"), ("elapsed", "Elapsed"),
            ("remaining", "Remaining"), ("file", "File"), ("uvled", "UV LED"), ("box", "Enclosure"),
            ("sensors", "Sensors"), ("usb", "USB drive"), ("memory", "Free storage"),
            ("streams", "Video streams"), ("firmware", "Firmware"), ("network", "Network"))

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__("Status", parent)
        self.labels = _TextCache()
        form = QtWidgets.QFormLayout(self)
        for key, title in self.ROWS:
            label = QtWidgets.QLabel("-")
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            form.addRow(title, self.labels.add(key, label))

    def text(self, key: str) -> str:
        return self.labels.text(key)

    def clear(self) -> None:
        for key, _title in self.ROWS:
            self.labels.set(key, "-")

    def update_from(self, status: Mapping[str, Any] | None, attributes: Mapping[str, Any] | None) -> None:
        body, attrs, info = status_body(status), attributes_body(attributes), print_info(status)
        machine = machine_statuses(status)
        if machine:
            self.labels.set("state", ", ".join(MACHINE_STATUS_TEXT.get(m, f"state {m}") for m in sorted(machine)))
        printing = 1 in machine
        sub = as_int(info.get("Status"), -1)
        job = PRINT_STATUS_TEXT.get(sub, "-" if sub < 0 else f"state {sub}")
        if not printing and sub in (8, 9):
            job = f"Last job: {job.lower()}"   # the sub-status is sticky after a job
        error = PRINT_ERROR_TEXT.get(as_int(info.get("ErrorNumber")), "")
        self.labels.set("job", f"{job} -- {error}" if error else job)
        layer, total = as_int(info.get("CurrentLayer")), as_int(info.get("TotalLayer"))
        if total > 0:
            self.labels.set("layer", f"{layer} / {total} ({min(100.0, layer * 100.0 / total):.0f} %)")
        else:
            self.labels.set("layer", "-")
        current, estimate = as_int(info.get("CurrentTicks")), as_int(info.get("TotalTicks"))
        self.labels.set("elapsed", format_duration(current) if (current or printing) else "-")
        self.labels.set("remaining", format_duration(max(0, estimate - current)) if estimate else "-")
        self.labels.set("file", str(info.get("Filename") or "-"))
        temp, temp_max = as_float(body.get("TempOfUVLED")), as_float(attrs.get("TempOfUVLEDMax"))
        if temp is not None:
            self.labels.set("uvled", f"{temp:.1f} {CELSIUS}" + (f" (max {temp_max:.0f} {CELSIUS})" if temp_max else ""))
        box, box_target = as_float(body.get("TempOfBox")), as_float(body.get("TempTargetBox"))
        if box:
            self.labels.set("box", f"{box:.1f} {CELSIUS}" + (f" (target {box_target:.0f} {CELSIUS})" if box_target else ""))
        devices = attrs.get("DevicesStatus")
        if isinstance(devices, Mapping):
            parts, bad = [], []
            for key, name, meanings in DEVICE_SENSORS:
                if key not in devices:
                    continue
                meaning = meanings.get(as_int(devices.get(key), -1), str(devices.get(key)))
                parts.append(f"{name}: {meaning}")
                if meaning != "ok":
                    bad.append(f"{name} {meaning}")
            self.labels.set("sensors", ("All ok" if not bad else "; ".join(bad)) if parts else "-",
                            "\n".join(parts))
        if "UsbDiskStatus" in attrs:
            self.labels.set("usb", "Connected" if as_int(attrs.get("UsbDiskStatus")) == 1 else "Not connected")
        if "RemainingMemory" in attrs:
            # The spec says "bit", but the Mars 5 Ultra's number only makes sense as bytes.
            self.labels.set("memory", format_bytes(attrs.get("RemainingMemory")),
                            "RemainingMemory as reported (the SDCP spec calls the unit bits).")
        if "MaximumVideoStreamAllowed" in attrs:
            self.labels.set("streams", f"{as_int(attrs.get('NumberOfVideoStreamConnected'))} of "
                                       f"{as_int(attrs.get('MaximumVideoStreamAllowed'))} in use")
        if attrs.get("FirmwareVersion"):
            self.labels.set("firmware", f"{attrs.get('FirmwareVersion')} (protocol {attrs.get('ProtocolVersion', '?')})")
        if attrs.get("NetworkStatus"):
            self.labels.set("network", str(attrs.get("NetworkStatus")))


class FilmBar(QtWidgets.QProgressBar):
    """Release-film use: count / max (%), amber from 90 %, red above 100 %."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setTextVisible(True)
        self.setRange(0, 100)
        self.setValue(0)
        self.state = film_state(None, None)
        self.level = ""
        self._apply_level("unknown")
        self.setFormat(self.state.text)
        self.setToolTip("Counted by the printer since the film was last reset. The count does not "
                        "measure the film's physical condition.")

    def color(self) -> str:
        return FILM_COLORS[self.level]

    def _apply_level(self, level: str) -> None:
        if level == self.level:
            return
        self.level = level
        self.setStyleSheet(f"QProgressBar::chunk {{ background-color: {FILM_COLORS[level]}; }}")

    def update_from(self, status: Mapping[str, Any] | None, attributes: Mapping[str, Any] | None) -> None:
        self.set_state(film_from(status, attributes))

    def set_state(self, state: FilmState) -> None:
        if state == self.state:
            return
        self.state = state
        if state.maximum and state.used is not None:
            self.setRange(0, max(state.maximum, state.used))
            self.setValue(state.used)
        else:
            self.setRange(0, 100)
            self.setValue(0)
        self.setFormat(state.text)
        self._apply_level(state.level)


# ---------------------------------------------------------------------------
# Printer info: name, time-lapse
# ---------------------------------------------------------------------------

class PrinterInfoPanel(QtWidgets.QGroupBox):
    """Printer name with Rename, and the time-lapse switch with its settings."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__("Printer", parent)
        self.name = QtWidgets.QLabel("-")
        self.rename_button = QtWidgets.QPushButton("Rename...")
        self.timelapse = QtWidgets.QCheckBox("Record time-lapse")
        self.timelapse.setToolTip("Cmd 387: the printer records a time-lapse of each print while this is on.")
        self.timelapse_settings = QtWidgets.QLabel("-")
        self.timelapse_settings.setWordWrap(True)
        self.labels = _TextCache()
        self.labels.add("name", self.name)
        self.labels.add("tlp", self.timelapse_settings)
        grid = QtWidgets.QGridLayout(self)
        grid.addWidget(QtWidgets.QLabel("Name"), 0, 0)
        grid.addWidget(self.name, 0, 1)
        grid.addWidget(self.rename_button, 0, 2)
        grid.addWidget(self.timelapse, 1, 0, 1, 3)
        grid.addWidget(self.timelapse_settings, 2, 0, 1, 3)

    def update_from(self, status: Mapping[str, Any] | None, attributes: Mapping[str, Any] | None) -> None:
        attrs, body = attributes_body(attributes), status_body(status)
        if attrs.get("Name"):
            machine = attrs.get("MachineName") or ""
            self.labels.set("name", f"{attrs.get('Name')}" + (f" ({machine})" if machine else ""))
        if "TimeLapseStatus" in body:
            on = as_int(body.get("TimeLapseStatus")) == 1
            if self.timelapse.isChecked() != on:
                self.timelapse.blockSignals(True)
                self.timelapse.setChecked(on)
                self.timelapse.blockSignals(False)
        start, stop, every = attrs.get("TLPStartCapPos"), attrs.get("TLPNoCapPos"), attrs.get("TLPInterLayers")
        if start is not None or every is not None:
            parts = []
            if start is not None:
                parts.append(f"starts at {start} mm")
            if every is not None:
                parts.append(f"one frame every {every} layers")
            if stop is not None:
                parts.append(f"not on models taller than {stop} mm")
            self.labels.set("tlp", "Time-lapse " + ", ".join(parts) + " (set on the printer).")


# ---------------------------------------------------------------------------
# File browser
# ---------------------------------------------------------------------------

STORAGE_CHOICES = (("/local/", "Printer storage (/local/)"), ("/usb/", "USB drive (/usb/)"))


class FileBrowser(QtWidgets.QWidget):
    """The /local/ and /usb/ listing with upload, download, delete and start buttons."""

    root_changed = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.root = QtWidgets.QComboBox()
        for value, label in STORAGE_CHOICES:
            self.root.addItem(label, value)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(("Name", "Kind"))
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        self.refresh_button = QtWidgets.QPushButton("Refresh")
        self.upload_button = QtWidgets.QPushButton("Upload...")
        self.upload_button.setToolTip("Send a slice file to the printer's own storage.")
        self.cancel_button = QtWidgets.QPushButton("Cancel transfer")
        self.download_button = QtWidgets.QPushButton("Download...")
        self.delete_button = QtWidgets.QPushButton("Delete...")
        self.start_button = QtWidgets.QPushButton("Start print...")
        self.progress = QtWidgets.QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setVisible(False)
        self.cancel_button.setVisible(False)
        self.download_button.setVisible(False)  # shown only once the firmware is known to serve files
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.root, 1)
        top.addWidget(self.refresh_button)
        buttons = QtWidgets.QHBoxLayout()
        for button in (self.upload_button, self.download_button, self.delete_button, self.start_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        transfer = QtWidgets.QHBoxLayout()
        transfer.addWidget(self.progress, 1)
        transfer.addWidget(self.cancel_button)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.note)
        layout.addLayout(buttons)
        layout.addLayout(transfer)
        self.root.currentIndexChanged.connect(lambda _i: self.root_changed.emit(self.current_root()))

    def current_root(self) -> str:
        return str(self.root.currentData())

    def set_files(self, entries: Iterable[Mapping[str, Any]], note: str = "") -> None:
        selected = self.selected_path()
        self.tree.clear()
        for entry in entries:
            kind = "folder" if entry.get("is_dir") else (Path(str(entry.get("basename", ""))).suffix.lstrip(".").upper()
                                                         or "file")
            item = QtWidgets.QTreeWidgetItem((str(entry.get("basename", "")), kind))
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, dict(entry))
            self.tree.addTopLevelItem(item)
            if selected and entry.get("path") == selected:
                item.setSelected(True)
                self.tree.setCurrentItem(item)
        self.tree.resizeColumnToContents(0)
        if self.note.text() != note:
            self.note.setText(note)

    def entries(self) -> list[dict[str, Any]]:
        out = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item is not None:
                out.append(item.data(0, QtCore.Qt.ItemDataRole.UserRole))
        return out

    def selected_entry(self) -> dict[str, Any] | None:
        items = self.tree.selectedItems()
        entry = items[0].data(0, QtCore.Qt.ItemDataRole.UserRole) if items else None
        return entry if isinstance(entry, dict) else None

    def selected_path(self) -> str | None:
        entry = self.selected_entry()
        return str(entry["path"]) if entry and not entry.get("is_dir") else None

    def select(self, path: str) -> bool:
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item is not None and item.data(0, QtCore.Qt.ItemDataRole.UserRole).get("path") == path:
                self.tree.setCurrentItem(item)
                item.setSelected(True)
                return True
        return False

    def show_progress(self, text: str, done: int, total: int) -> None:
        if not self.progress.isVisibleTo(self):
            self.progress.setVisible(True)
            self.cancel_button.setVisible(True)
        if total > 0:
            scaled_total = 1000
            value = int(done * scaled_total / total) if total else 0
            if self.progress.maximum() != scaled_total:
                self.progress.setRange(0, scaled_total)
            self.progress.setValue(min(scaled_total, value))
        else:
            self.progress.setRange(0, 0)
        self.progress.setFormat(text)

    def hide_progress(self) -> None:
        self.progress.setVisible(False)
        self.cancel_button.setVisible(False)


class NameClashDialog(QtWidgets.QDialog):
    """Overwrite, rename or skip when an uploaded name already exists on the printer."""

    def __init__(self, plan: Any, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("File already on the printer")
        self.plan = plan
        self.default_action = str(plan.default_action)
        if plan.size_matches is True:
            detail = f"It has the same size ({plan.local_size} bytes), so it is probably the same file."
        elif plan.size_matches is False:
            detail = f"Its size differs ({plan.remote_size} bytes on the printer, {plan.local_size} here)."
        else:
            detail = "The printer does not report file sizes, so it cannot be compared."
        text = QtWidgets.QLabel(f"{plan.remote_name} already exists in {plan.directory}. {detail}")
        text.setWordWrap(True)
        self.overwrite = QtWidgets.QRadioButton("Overwrite the file on the printer")
        self.rename = QtWidgets.QRadioButton(f"Upload as {plan.suggested_name}")
        self.skip = QtWidgets.QRadioButton("Skip the upload and use the file already there")
        {"overwrite": self.overwrite, "rename": self.rename}.get(self.default_action, self.skip).setChecked(True)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QtWidgets.QVBoxLayout(self)
        for widget in (text, self.overwrite, self.rename, self.skip, buttons):
            layout.addWidget(widget)

    def choice(self) -> str:
        if self.overwrite.isChecked():
            return "overwrite"
        if self.rename.isChecked():
            return "rename"
        return "skip"


# ---------------------------------------------------------------------------
# Start dialog
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PreflightCheck:
    name: str
    #: True passed, False failed, None could not be checked.
    ok: bool | None
    text: str
    #: A failed blocking check disables Start; a non-blocking one is a warning.
    blocking: bool = True


def preflight_checks(*, status: Mapping[str, Any] | None, attributes: Mapping[str, Any] | None,
                     remote_path: str, listed_paths: Iterable[str] | None,
                     local_path: Path | str | None = None) -> list[PreflightCheck]:
    """The checks StartDialog shows before Cmd 128: idle, file, resolution, film, USB, format."""
    checks: list[PreflightCheck] = []
    machine = machine_statuses(status)
    idle = not machine or machine == {0}
    names = ", ".join(MACHINE_STATUS_TEXT.get(m, str(m)) for m in sorted(machine)) or "unknown"
    checks.append(PreflightCheck("Printer idle", idle, "The printer is idle." if idle
                                 else f"The printer is not idle ({names})."))
    listed = None if listed_paths is None else {p.lower() for p in listed_paths}
    if listed is None:
        checks.append(PreflightCheck("File on the printer", None, "The file list has not been read.", False))
    else:
        present = remote_path.lower() in listed
        checks.append(PreflightCheck("File on the printer", present,
                                     f"{remote_path} is on the printer." if present
                                     else f"{remote_path} is not in the printer's file list."))
    attrs = attributes_body(attributes)
    printer_res = parse_resolution(attrs.get("Resolution"))
    file_res = local_goo_resolution(local_path)
    if printer_res is None or file_res is None:
        checks.append(PreflightCheck("Resolution", None, "The resolution could not be compared "
                                     "(only a local GOO file's header can be read).", False))
    else:
        same = printer_res == file_res
        checks.append(PreflightCheck("Resolution", same,
                                     f"{file_res[0]} x {file_res[1]} matches the printer." if same else
                                     f"The file is {file_res[0]} x {file_res[1]} but the printer is "
                                     f"{printer_res[0]} x {printer_res[1]}."))
    film = film_from(status, attributes)
    if film.level == "over":
        checks.append(PreflightCheck("Release film", False, film.text + ": past the rated life. The print "
                                     "may fail or the printer may refuse it.", False))
    elif film.level == "warn":
        checks.append(PreflightCheck("Release film", True, film.text + ": near the rated life.", False))
    else:
        checks.append(PreflightCheck("Release film", True if film.level == "ok" else None, film.text, False))
    if remote_path.startswith("/usb/"):
        usb = as_int(attrs.get("UsbDiskStatus"), -1) == 1
        checks.append(PreflightCheck("USB drive", usb, "The USB drive is connected." if usb
                                     else "The printer reports no USB drive."))
    supported = attrs.get("SupportFileType")
    suffix = Path(remote_path).suffix.lstrip(".").upper()
    if isinstance(supported, list) and supported and suffix:
        known = suffix in {str(s).upper() for s in supported}
        checks.append(PreflightCheck("File format", known, f"The printer accepts {suffix} files." if known else
                                     f"The printer lists {', '.join(map(str, supported))}, not {suffix}."))
    return checks


class StartDialog(QtWidgets.QDialog):
    """Pre-flight checks plus an explicit confirmation before a print starts.

    Start stays disabled until every blocking check passes and the person has
    ticked the confirmation box (and, once per window session, acknowledged a
    release film past its rated life).
    """

    def __init__(self, remote_path: str, checks: list[PreflightCheck], parent: QtWidgets.QWidget | None = None,
                 *, film_acknowledgement: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Start print")
        self.remote_path = remote_path
        self.checks = list(checks)
        intro = QtWidgets.QLabel(f"Start printing <b>{remote_path}</b>? The printer will move.")
        intro.setWordWrap(True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(intro)
        grid = QtWidgets.QGridLayout()
        for row, check in enumerate(self.checks):
            mark = {True: "OK", False: "FAIL" if check.blocking else "WARN", None: "?"}[check.ok]
            badge = QtWidgets.QLabel(mark)
            color = {"OK": "#3a9d4a", "FAIL": "#c62828", "WARN": "#d99a00", "?": "#808080"}[mark]
            badge.setStyleSheet(f"color: {color}; font-weight: bold;")
            text = QtWidgets.QLabel(f"{check.name}: {check.text}")
            text.setWordWrap(True)
            grid.addWidget(badge, row, 0)
            grid.addWidget(text, row, 1)
        layout.addLayout(grid)
        self.blocked = any(c.ok is False and c.blocking for c in self.checks)
        self.film_ack = QtWidgets.QCheckBox("I know the release film is past its rated life")
        self.film_ack.setVisible(film_acknowledgement)
        self.needs_film_ack = film_acknowledgement
        self.confirm = QtWidgets.QCheckBox("I have checked the vat, the resin and the build plate")
        layout.addWidget(self.film_ack)
        layout.addWidget(self.confirm)
        self.buttons = QtWidgets.QDialogButtonBox()
        self.start_button = self.buttons.addButton("Start print", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = self.buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        cancel.setDefault(True)
        self.start_button.setAutoDefault(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.confirm.toggled.connect(self._refresh)
        self.film_ack.toggled.connect(self._refresh)
        self._refresh()

    def _refresh(self, *_args: Any) -> None:
        self.start_button.setEnabled(self.ready())

    def ready(self) -> bool:
        return (not self.blocked and self.confirm.isChecked()
                and (not self.needs_film_ack or self.film_ack.isChecked()))

    def confirmed(self) -> bool:
        """Accepted with every requirement met (exec() alone is not enough)."""
        try:
            accepted = int(self.result()) == int(QtWidgets.QDialog.DialogCode.Accepted)
        except (TypeError, ValueError):
            accepted = self.result() == QtWidgets.QDialog.DialogCode.Accepted
        return accepted and self.ready()


# ---------------------------------------------------------------------------
# Job bar
# ---------------------------------------------------------------------------

class JobBar(QtWidgets.QFrame):
    """Always-visible job line: file, progress, Pause/Resume and Stop."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.summary = QtWidgets.QLabel("No print running")
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setFormat("")
        self.pause_button = QtWidgets.QPushButton("Pause")
        self.stop_button = QtWidgets.QPushButton("Stop...")
        self.stop_button.setToolTip("Stop the print (asks first). The job cannot be resumed afterwards.")
        layout = QtWidgets.QHBoxLayout(self)
        layout.addWidget(self.summary, 2)
        layout.addWidget(self.progress, 2)
        layout.addWidget(self.pause_button)
        layout.addWidget(self.stop_button)
        self.paused = False

    def update_from(self, status: Mapping[str, Any] | None) -> None:
        info = print_info(status)
        printing = 1 in machine_statuses(status)
        sub = as_int(info.get("Status"), -1)
        layer, total = as_int(info.get("CurrentLayer")), as_int(info.get("TotalLayer"))
        if printing:
            text = f"{PRINT_STATUS_TEXT.get(sub, 'Printing')}: {info.get('Filename') or '?'}"
            remaining = max(0, as_int(info.get("TotalTicks")) - as_int(info.get("CurrentTicks")))
            fmt = f"layer {layer} / {total}" + (f", {format_duration(remaining)} left" if remaining else "")
            value = int(layer * 1000 / total) if total > 0 else 0
        else:
            text, fmt, value = "No print running", "", 0
        if self.summary.text() != text:
            self.summary.setText(text)
        if self.progress.format() != fmt:
            self.progress.setFormat(fmt)
        if self.progress.value() != min(1000, value):
            self.progress.setValue(min(1000, value))
        paused = printing and sub in (5, 6)
        if paused != self.paused:
            self.paused = paused
            self.pause_button.setText("Resume" if paused else "Pause")


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

class HistoryPanel(QtWidgets.QWidget):
    """Print history with cached thumbnails, details and time-lapse download."""

    COLUMNS = ("Task", "Started", "Result", "Layers", "Time-lapse", "Reason")

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setIconSize(QtCore.QSize(48, 48))
        self.details = QtWidgets.QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(140)
        self.refresh_button = QtWidgets.QPushButton("Refresh history")
        self.download_button = QtWidgets.QPushButton("Download time-lapse...")
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.download_button)
        buttons.addStretch(1)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.details)
        layout.addWidget(self.note)
        layout.addLayout(buttons)
        self._items: dict[str, QtWidgets.QTreeWidgetItem] = {}
        self.tree.itemSelectionChanged.connect(self._show_details)

    def set_tasks(self, tasks: Iterable[Mapping[str, Any]]) -> None:
        selected = self.selected_task()
        selected_id = str(selected.get("TaskId")) if selected else ""
        self.tree.clear()
        self._items.clear()
        for task in tasks:
            begin = task.get("BeginTime")
            try:
                begun = QtCore.QDateTime.fromSecsSinceEpoch(int(str(begin))).toString("yyyy-MM-dd HH:mm")
            except (TypeError, ValueError, OverflowError):
                begun = str(begin or "")
            reason = as_int(task.get("ErrorStatusReason"), 0)
            item = QtWidgets.QTreeWidgetItem((
                str(task.get("TaskName") or task.get("TaskId") or ""), begun,
                TASK_STATUS_TEXT.get(as_int(task.get("TaskStatus"), -1), str(task.get("TaskStatus", ""))),
                str(task.get("AlreadyPrintLayer", "")),
                TIMELAPSE_STATUS_TEXT.get(as_int(task.get("TimeLapseVideoStatus"), -1),
                                          str(task.get("TimeLapseVideoStatus", ""))),
                "" if reason == 0 else error_reason_text(reason)))
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, dict(task))
            self.tree.addTopLevelItem(item)
            task_id = str(task.get("TaskId") or "")
            if task_id:
                self._items[task_id] = item
            if task_id and task_id == selected_id:
                item.setSelected(True)
        self.tree.resizeColumnToContents(0)

    def set_thumbnail(self, task_id: str, path: Path | str) -> bool:
        item = self._items.get(str(task_id))
        if item is None:
            return False
        pixmap = QtGui.QPixmap(str(path))
        if pixmap.isNull():
            return False
        item.setIcon(0, QtGui.QIcon(pixmap))
        return True

    def selected_task(self) -> dict[str, Any] | None:
        items = self.tree.selectedItems()
        task = items[0].data(0, QtCore.Qt.ItemDataRole.UserRole) if items else None
        return task if isinstance(task, dict) else None

    def _show_details(self) -> None:
        task = self.selected_task()
        if not task:
            self.details.setPlainText("")
            return
        lines = []
        for key in ("TaskName", "TaskId", "BeginTime", "EndTime", "TaskStatus", "AlreadyPrintLayer",
                    "CurrentLayerTalVolume", "MD5", "TimeLapseVideoStatus", "ErrorStatusReason"):
            if key not in task:
                continue
            value = task[key]
            if key in ("BeginTime", "EndTime"):
                try:
                    value = QtCore.QDateTime.fromSecsSinceEpoch(int(value)).toString("yyyy-MM-dd HH:mm:ss")
                except (TypeError, ValueError, OverflowError):
                    pass
            elif key == "TaskStatus":
                value = TASK_STATUS_TEXT.get(as_int(value, -1), value)
            elif key == "TimeLapseVideoStatus":
                value = TIMELAPSE_STATUS_TEXT.get(as_int(value, -1), value)
            elif key == "ErrorStatusReason":
                value = f"{value}: {error_reason_text(value)}"
            elif key == "CurrentLayerTalVolume":
                value = f"{value} ml"
            lines.append(f"{key}: {value}")
        self.details.setPlainText("\n".join(lines))


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------

class FrameView(QtWidgets.QWidget):
    """Paints the newest camera frame, scaled to fit. Paints only; never starts timers."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(160, 120)
        self.image: QtGui.QImage | None = None
        self._keepalive: Any = None   # the native buffer the QImage points into
        self.frames_received = 0
        self.frames_painted = 0

    def set_frame(self, image: QtGui.QImage | None, keepalive: Any = None) -> None:
        self.image = image
        self._keepalive = keepalive
        if image is not None:
            self.frames_received += 1
        self.update()

    def clear(self) -> None:
        self.set_frame(None)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802 - Qt override
        painter = QtGui.QPainter(self)
        try:
            painter.fillRect(self.rect(), QtGui.QColor("#202020"))
            if self.image is None or self.image.isNull():
                return
            size = self.image.size().scaled(self.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
            target = QtCore.QRect(QtCore.QPoint(0, 0), size)
            target.moveCenter(self.rect().center())
            painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(target, self.image)
            self.frames_painted += 1
        finally:
            painter.end()


class VideoPanel(QtWidgets.QGroupBox):
    """Live-video toggle (off by default), the frame view and why video is unavailable."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__("Camera", parent)
        self.toggle = QtWidgets.QPushButton("Live video")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(False)
        self.toggle.setToolTip("Stream the printer's camera. Uses one of the printer's stream slots and "
                               "turns off while this window is hidden or minimized.")
        self.reason = QtWidgets.QLabel("")
        self.reason.setWordWrap(True)
        self.view = FrameView()
        self.view.setVisible(False)
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.toggle)
        row.addWidget(self.reason, 1)
        layout.addLayout(row)
        layout.addWidget(self.view, 1)

    def set_reason(self, text: str) -> None:
        if self.reason.text() != text:
            self.reason.setText(text)

    def set_checked(self, on: bool) -> None:
        if self.toggle.isChecked() != on:
            self.toggle.blockSignals(True)
            self.toggle.setChecked(on)
            self.toggle.blockSignals(False)
        if self.view.isVisibleTo(self) != on:
            self.view.setVisible(on)
        if not on:
            self.view.clear()


def bgra_image(frame: Any) -> tuple[QtGui.QImage, Any] | None:
    """Wrap a BGRA ``H x W x 4`` uint8 array as a QImage without copying.

    Returns the image and the object that must stay alive while it is shown.
    Rows may be padded (bytesPerLine = ``strides[0]``); the native decoder's
    read-only view is used in place, kept alive by the returned object.
    """
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - numpy is a hard dependency
        return None
    array = np.asarray(frame)
    if array.ndim != 3 or array.shape[2] != 4 or array.dtype != np.uint8:
        return None
    height, width = int(array.shape[0]), int(array.shape[1])
    if height <= 0 or width <= 0:
        return None
    if array.strides[2] != 1 or array.strides[1] != 4 or array.strides[0] < width * 4:
        array = np.ascontiguousarray(array)   # one copy for an unusual view
    stride = int(array.strides[0])            # bytesPerLine; rows may be padded
    # One buffer spanning every row (the last row's padding is never read).
    span = stride * (height - 1) + width * 4
    flat = np.lib.stride_tricks.as_strided(array, shape=(span,), strides=(1,))
    # Little-endian BGRA bytes are Qt's 0xAARRGGBB (RGB32 ignores alpha).
    image = QtGui.QImage(flat.tobytes() if not flat.flags.c_contiguous else flat.data, width, height, stride,
                         QtGui.QImage.Format.Format_RGB32)
    return image, (array, flat)
