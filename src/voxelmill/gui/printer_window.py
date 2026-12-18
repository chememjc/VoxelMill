"""The printer window: a separate, non-modal window that runs an SDCP V3 printer.

Structure:

* :class:`PrinterSession` owns the :class:`~voxelmill.printer.SDCPClient`
  and its native link. It wakes only on a ``QSocketNotifier`` on the link's
  wake socket (status is pushed by the printer; nothing polls) plus one
  single-shot timer for the earliest request deadline. Blocking helpers
  (upload planning, the download probe, history, thumbnails, downloads) run
  on worker threads through a :class:`~voxelmill.printer.SDCPPrinterAdapter`
  bound to the same client; every result comes back to the GUI thread as a
  queued call.
* After an unexpected drop the session reconnects with backoff, sending only
  Cmd 1 and Cmd 0; it never resets or pauses a job. Closing the window or
  disconnecting never sends a print command: closing sends Cmd 386 Enable 0
  (frees the camera slot) and, for a running upload the person agreed to
  cancel, Cmd 255.
* :class:`PrinterWindow` derives one :class:`ControlModel` from the session
  and enables buttons from it, touching a widget only when its state changes,
  so pushes never make the buttons flash.

Entry points for the editor: :func:`open_printer_window` (single instance)
and :func:`voxelmill.gui.send_to_printer.send_to_printer`; for the CLI:
:func:`run_printer_window`.
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Callable, Mapping

from PySide6 import QtCore, QtGui, QtWidgets

from ..contracts import Canceled, CancellationToken
from ..printer import (CHUNK_SIZE, DISCOVERY_PORT, WEBSOCKET_PORT, Discovery, PrinterError,
                       PrinterNotConnected, SDCPClient, SDCPPrinterAdapter, discover_report,
                       safe_local_name)
from .notifications import config_dir
from .printer_panels import (START_ACK_TEXT, VIDEO_ACK_TEXT, ConnectionBar, FileBrowser, FilmBar,
                             HistoryPanel, JobBar, NameClashDialog, PrinterInfoPanel, StartDialog,
                             StatusPanel, VideoPanel, as_int, attributes_body, bgra_image, film_from,
                             machine_statuses, preflight_checks, print_info)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@dataclass
class PrinterSettings:
    """Per-person printer-window preferences, stored in ``printer_window.json``."""

    #: First wait after an unexpected drop; doubles up to the maximum.
    reconnect_initial_s: float = 1.0
    reconnect_max_s: float = 30.0
    #: Frames above this rate are skipped by the decoder (non-reference first).
    video_fps_cap: float = 15.0
    #: HTTP upload chunk; the printer accepts at most 1 MiB.
    upload_chunk_kib: int = CHUNK_SIZE // 1024
    #: Ask the printer to verify the upload's MD5 (Check=1).
    verify_uploads: bool = True
    request_timeout_s: float = 5.0
    connect_timeout_s: float = 5.0

    LIMITS = {"reconnect_initial_s": (0.05, 600.0), "reconnect_max_s": (0.1, 3600.0),
              "video_fps_cap": (1.0, 60.0), "upload_chunk_kib": (4, CHUNK_SIZE // 1024),
              "request_timeout_s": (0.5, 120.0), "connect_timeout_s": (0.5, 120.0)}

    def clamped(self) -> "PrinterSettings":
        values = asdict(self)
        for key, (low, high) in self.LIMITS.items():
            kind = type(getattr(PrinterSettings(), key))
            try:
                values[key] = kind(min(high, max(low, kind(values[key]))))
            except (TypeError, ValueError):
                values[key] = getattr(PrinterSettings(), key)
        values["verify_uploads"] = bool(values["verify_uploads"])
        values["reconnect_max_s"] = max(values["reconnect_max_s"], values["reconnect_initial_s"])
        return PrinterSettings(**values)

    @property
    def chunk_bytes(self) -> int:
        return int(self.upload_chunk_kib) * 1024


def settings_path() -> Path:
    return config_dir() / "printer_window.json"


def load_settings() -> PrinterSettings:
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return PrinterSettings()
    known = {f.name for f in fields(PrinterSettings)}
    values = {k: v for k, v in raw.items() if k in known} if isinstance(raw, dict) else {}
    try:
        return PrinterSettings(**values).clamped()
    except TypeError:
        return PrinterSettings()


def save_settings(settings: PrinterSettings) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(asdict(settings.clamped()), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


class PrinterSettingsDialog(QtWidgets.QDialog):
    """Edit :class:`PrinterSettings` (reconnect backoff, video rate, upload chunk and verification)."""

    def __init__(self, settings: PrinterSettings, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Printer window settings")
        limits = PrinterSettings.LIMITS

        def spin(key: str, value: float, suffix: str, decimals: int = 2) -> QtWidgets.QDoubleSpinBox:
            box = QtWidgets.QDoubleSpinBox()
            box.setDecimals(decimals)
            box.setRange(*limits[key])
            box.setValue(value)
            box.setSuffix(suffix)
            return box
        self.reconnect_initial = spin("reconnect_initial_s", settings.reconnect_initial_s, " s")
        self.reconnect_max = spin("reconnect_max_s", settings.reconnect_max_s, " s", 1)
        self.fps = spin("video_fps_cap", settings.video_fps_cap, " fps", 1)
        self.chunk = QtWidgets.QSpinBox()
        self.chunk.setRange(int(limits["upload_chunk_kib"][0]), int(limits["upload_chunk_kib"][1]))
        self.chunk.setValue(settings.upload_chunk_kib)
        self.chunk.setSuffix(" KiB")
        self.verify = QtWidgets.QCheckBox("Ask the printer to verify each upload (MD5)")
        self.verify.setChecked(settings.verify_uploads)
        self.request_timeout = spin("request_timeout_s", settings.request_timeout_s, " s", 1)
        self.connect_timeout = spin("connect_timeout_s", settings.connect_timeout_s, " s", 1)
        form = QtWidgets.QFormLayout(self)
        form.addRow("First reconnect wait", self.reconnect_initial)
        form.addRow("Longest reconnect wait", self.reconnect_max)
        form.addRow("Live video frame cap", self.fps)
        form.addRow("Upload chunk size", self.chunk)
        form.addRow("", self.verify)
        form.addRow("Command timeout", self.request_timeout)
        form.addRow("Connect timeout", self.connect_timeout)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def settings(self) -> PrinterSettings:
        return PrinterSettings(
            reconnect_initial_s=self.reconnect_initial.value(), reconnect_max_s=self.reconnect_max.value(),
            video_fps_cap=self.fps.value(), upload_chunk_kib=self.chunk.value(),
            verify_uploads=self.verify.isChecked(), request_timeout_s=self.request_timeout.value(),
            connect_timeout_s=self.connect_timeout.value()).clamped()


# ---------------------------------------------------------------------------
# Cross-thread delivery
# ---------------------------------------------------------------------------

class _Relay(QtCore.QObject):
    """Runs ``fn(*args)`` later on the GUI thread, whichever thread posted it."""

    deliver = QtCore.Signal(object)

    def __init__(self, parent: QtCore.QObject | None = None):
        super().__init__(parent)
        # Queued even from the GUI thread, so a callback never runs inside
        # process_events() or inside the call that created its future.
        self.deliver.connect(self._run, QtCore.Qt.ConnectionType.QueuedConnection)

    def _run(self, item: tuple[Callable[..., Any], tuple[Any, ...]]) -> None:
        fn, args = item
        fn(*args)

    def post(self, fn: Callable[..., Any], *args: Any) -> None:
        try:
            self.deliver.emit((fn, args))
        except RuntimeError:  # the window (and this relay) is already gone
            pass


# ---------------------------------------------------------------------------
# Video (feature-detected: the native decoder may be missing from a build)
# ---------------------------------------------------------------------------

class VideoBackend:
    """Access to ``voxelmill._native.video``; ``reason`` says why video is unavailable."""

    def __init__(self, module: Any = None, reason: str = ""):
        self.module = module
        self.reason = reason

    @property
    def available(self) -> bool:
        return self.module is not None and not self.reason

    @classmethod
    def detect(cls) -> "VideoBackend":
        """Find the decoder and FFmpeg without loading FFmpeg (that waits for the first toggle)."""
        try:
            from .. import ffmpeg_locate
            from .._native import video
        except ImportError as exc:
            return cls(None, f"Live video is unavailable: {exc}")
        try:
            if video.ffmpeg_probe().get("available") or ffmpeg_locate.locate() is not None:
                return cls(video)
            probe = ffmpeg_locate.ensure_loaded()   # finds nothing; yields the explanation
        except Exception as exc:  # noqa: BLE001 - a broken build disables video, not the window
            return cls(None, f"Live video is unavailable: {exc}")
        return cls(None, f"Live video is unavailable: {probe.get('reason') or 'FFmpeg was not found'}.")

    def open(self, url: str, fps_cap: float) -> Any:
        """Load FFmpeg (first time only), then start an RTSP session on ``url``."""
        from .. import ffmpeg_locate
        probe = ffmpeg_locate.ensure_loaded()
        if not probe.get("available"):
            self.reason = f"Live video is unavailable: {probe.get('reason') or 'FFmpeg could not be loaded'}."
            raise RuntimeError(self.reason)
        session = self.module.VideoSession(url, fps_cap=fps_cap)
        session.start()
        return session


def enable_sim_video() -> bool:
    """Make every ``net_sim.PrinterSim`` answer Cmd 386 with a real RTSP test stream (demo, tests)."""
    try:
        from .. import ffmpeg_locate
        from .._native import video
        video.set_sim_video(str(ffmpeg_locate.sim_video_path()))
    except Exception:  # noqa: BLE001 - the demo simply has no camera then
        return False
    return True


def _session_text(session: Any, name: str) -> str:
    """``state`` / ``error`` of a native session (properties; tolerate methods too)."""
    value = getattr(session, name, "")
    if callable(value):
        value = value()
    return str(value or "")


def _latest_frame(session: Any, newer_than: int) -> tuple[Any, int] | None:
    """(BGRA array, sequence) of a frame newer than ``newer_than``; tolerant of API shapes."""
    getter = getattr(session, "latest_frame", None) or getattr(session, "latest", None)
    if getter is None:
        return None
    try:
        result = getter(newer_than)
    except TypeError:
        result = getter()
    if result is None:
        return None
    if isinstance(result, tuple):
        if len(result) < 2:
            return None
        first, second = result[0], result[1]
        frame, seq = (first, second) if not isinstance(first, int) else (second, first)
    elif isinstance(result, Mapping):
        frame = next((result[k] for k in ("frame", "data", "image", "array") if k in result), None)
        seq = result.get("seq", result.get("sequence", 0))
    else:
        frame = next((getattr(result, k) for k in ("frame", "data", "image", "array") if hasattr(result, k)), None)
        seq = getattr(result, "seq", getattr(result, "sequence", 0))
    if frame is None:
        return None
    try:
        number = int(seq)
    except (TypeError, ValueError):
        number = newer_than + 1
    if number <= newer_than:
        return None
    return frame, number


class VideoStream(QtCore.QObject):
    """Pulls frames from a native session: on its wake socket, or at the fps cap without one."""

    def __init__(self, session: Any, fps_cap: float, on_frame: Callable[[Any], None],
                 on_error: Callable[[str], None], parent: QtCore.QObject | None = None):
        super().__init__(parent)
        self.session = session
        self.on_frame = on_frame
        self.on_error = on_error
        self.seq = 0
        self.notifier: QtCore.QSocketNotifier | None = None
        self.timer: QtCore.QTimer | None = None
        fd = getattr(session, "wakeup_fd", None)
        descriptor = None
        if callable(fd):
            try:
                descriptor = int(fd())
            except Exception:  # noqa: BLE001 - fall back to the frame-rate timer
                descriptor = None
        if descriptor is not None and descriptor >= 0:
            self.notifier = QtCore.QSocketNotifier(descriptor, QtCore.QSocketNotifier.Type.Read, self)
            self.notifier.activated.connect(lambda *_a: self.pull())
        else:
            # Local frame pulls only (no network traffic), and only while video is on.
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(max(10, int(1000 / max(1.0, fps_cap))))
            self.timer.timeout.connect(self.pull)
            self.timer.start()

    def pull(self) -> None:
        if self.session is None:
            return
        try:
            got = _latest_frame(self.session, self.seq)
        except Exception as exc:  # noqa: BLE001 - a decoder error ends the stream, not the window
            self.on_error(str(exc))
            return
        if got is not None:
            frame, self.seq = got
            self.on_frame(frame)
        try:
            current = _session_text(self.session, "state")
        except Exception:  # noqa: BLE001
            current = ""
        if current == "error":
            self.on_error(_session_text(self.session, "error") or "video stream error")

    def stop(self) -> None:
        if self.notifier is not None:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.notifier = None
        if self.timer is not None:
            self.timer.stop()
            self.timer = None
        session, self.session = self.session, None
        if session is not None:
            # TEARDOWN waits up to a couple of seconds; keep it off the GUI thread.
            threading.Thread(target=_stop_session, args=(session,), name="printer-video-stop",
                             daemon=True).start()


def _stop_session(session: Any) -> None:
    try:
        session.stop()
    except Exception:  # noqa: BLE001 - best effort on the way out
        pass


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------

Done = Callable[[bool, Any], None]


class PrinterSession(QtCore.QObject):
    """One printer connection, driven by the link's wake socket."""

    state_changed = QtCore.Signal(str)      # disconnected, connecting, connected, reconnecting
    status_changed = QtCore.Signal()
    attributes_changed = QtCore.Signal()
    printer_event = QtCore.Signal(object)   # {"kind": "error"|"notice", "message": ...}
    message = QtCore.Signal(str)

    def __init__(self, parent: QtCore.QObject | None = None, *, settings: PrinterSettings | None = None,
                 store: Any = None, link_factory: Callable[[str, int, int], Any] | None = None,
                 ws_port: int = WEBSOCKET_PORT, discovery_port: int = DISCOVERY_PORT,
                 discoverer: Callable[..., Any] | None = None):
        super().__init__(parent)
        self.settings = (settings or PrinterSettings()).clamped()
        self.store = store
        self.link_factory = link_factory
        self.ws_port = ws_port
        self.discovery_port = discovery_port
        self.discoverer = discoverer or discover_report
        self.client: SDCPClient | None = None
        self.adapter: SDCPPrinterAdapter | None = None
        self.target: Discovery | None = None
        self.state = "disconnected"
        self.reconnects = 0
        #: True while the current connection came from an automatic reconnect,
        #: which must stay at Cmd 1 and Cmd 0 (the window then re-lists nothing).
        self.reconnected = False
        self.upload: dict[str, Any] | None = None
        self.download: dict[str, Any] | None = None
        self._gui_thread = threading.get_ident()
        self._relay = _Relay(self)
        self._net = ThreadPoolExecutor(1, "printer-net")
        self._io = ThreadPoolExecutor(1, "printer-io")       # serializes http_get on the link
        self._xfer = ThreadPoolExecutor(1, "printer-xfer")
        self._notifier: QtCore.QSocketNotifier | None = None
        self._deadline = QtCore.QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._on_deadline)
        self._reconnect = QtCore.QTimer(self)
        self._reconnect.setSingleShot(True)
        self._reconnect.timeout.connect(self._try_reconnect)
        self._backoff = self.settings.reconnect_initial_s
        self._generation = 0
        self._alive = True
        self._events: list[dict[str, Any]] = []

    # ----- small helpers -----
    @property
    def connected(self) -> bool:
        return self.state == "connected" and self.client is not None and self.client.connected

    @property
    def status(self) -> dict[str, Any] | None:
        return self.client.status if self.client is not None else None

    @property
    def attributes(self) -> dict[str, Any] | None:
        return self.client.attributes if self.client is not None else None

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    def _post(self, fn: Callable[..., Any] | None, *args: Any) -> None:
        if fn is None:
            return

        def guarded() -> None:
            if self._alive:
                fn(*args)
        self._relay.post(guarded)

    def call(self, work: Callable[[], Any], done: Done | None = None, *, executor: str = "io") -> None:
        """Run blocking ``work`` on a worker thread; ``done(ok, value)`` runs on the GUI thread."""
        pool = {"io": self._io, "net": self._net, "xfer": self._xfer}[executor]

        def finished(future: Future) -> None:
            try:
                value, ok = future.result(), True
            except BaseException as exc:  # noqa: BLE001 - delivered to the caller
                value, ok = exc, False
            self._relay.post(self._finish_call, done, ok, value)
        try:
            pool.submit(work).add_done_callback(finished)
        except RuntimeError as exc:  # executor shut down
            self._post(done, False, exc)

    def _finish_call(self, done: Done | None, ok: bool, value: Any) -> None:
        if not self._alive:
            return
        self._arm_deadline()
        if done is not None:
            done(ok, value)

    def watch(self, future: Future, done: Done | None) -> None:
        def finished(f: Future) -> None:
            try:
                value, ok = f.result(), True
            except BaseException as exc:  # noqa: BLE001 - delivered to the caller
                value, ok = exc, False
            self._relay.post(self._finish_call, done, ok, value)
        future.add_done_callback(finished)

    def command(self, make: Callable[[SDCPClient], Future], done: Done | None = None) -> Future | None:
        """Send one command now (GUI thread); its result arrives as ``done(ok, value)``."""
        client = self.client
        if client is None or not self.connected:
            self._post(done, False, PrinterNotConnected())
            return None
        try:
            future = make(client)
        except Exception as exc:  # noqa: BLE001 - argument and state errors go to the caller
            self._post(done, False, exc)
            return None
        self.watch(future, done)
        self._arm_deadline()
        return future

    # ----- connection lifecycle -----
    def connect_to(self, host: str, mainboard_id: str = "", name: str = "") -> None:
        """Connect (Cmd 1 and Cmd 0 only). A host without a MainboardID is asked by unicast discovery."""
        host = host.strip()
        if not host:
            self.message.emit("Type the printer's address or choose a saved printer.")
            return
        self._drop_client(release_video=True)
        self._generation += 1
        generation = self._generation
        self._backoff = self.settings.reconnect_initial_s
        self._set_state("connecting")
        self.message.emit(f"Connecting to {host}...")
        settings = self.settings

        def work() -> SDCPClient:
            target = Discovery("", name or host, "", "", host, mainboard_id) if mainboard_id else \
                self._resolve(host)
            client = SDCPClient(target, link_factory=self.link_factory, request_timeout=settings.request_timeout_s,
                                ws_port=self.ws_port)
            client.open(timeout=settings.connect_timeout_s)
            if not self._alive or generation != self._generation:
                client.close()
                raise PrinterError("Connection abandoned", "abandoned")
            return client
        self.call(work, lambda ok, value: self._opened(generation, ok, value), executor="net")

    def _resolve(self, host: str) -> Discovery:
        report = self.discoverer(hosts=[host], broadcast=False, port=self.discovery_port,
                                 timeout=max(1.5, self.settings.request_timeout_s / 2), retries=3, interval=0.3)
        for found in report.printers:
            if host in (found.host, found.advertised_host):
                return found
        raise PrinterError(f"{host} did not answer discovery, so its MainboardID is unknown. " + report.explain(),
                           "discovery_failed")

    def _opened(self, generation: int, ok: bool, value: Any) -> None:
        if generation != self._generation:
            if ok:
                value.close()
            return
        if not ok:
            self._set_state("disconnected")
            self.message.emit(f"Could not connect: {value}")
            return
        client: SDCPClient = value
        self.client = client
        self.reconnected = False
        self.target = client.target
        self.adapter = _bound_adapter(client, self.store, self.settings.request_timeout_s)
        client.add_listener(self._on_client_event)
        self._attach_notifier()
        try:
            client.rehydrate("connect")       # Cmd 1 and Cmd 0, nothing else
        except PrinterError as exc:
            self.message.emit(f"Could not read the printer state: {exc}")
        self._arm_deadline()
        self._set_state("connected")
        self.message.emit(f"Connected to {client.target.name} ({client.target.host}).")
        self._on_wakeup()

    def disconnect_printer(self) -> None:
        """Close the connection on request. Never sends a print command."""
        self._generation += 1
        self._reconnect.stop()
        self._drop_client(release_video=True)
        self._set_state("disconnected")
        self.message.emit("Disconnected.")

    def _drop_client(self, *, release_video: bool) -> None:
        self._detach_notifier()
        self._deadline.stop()
        client, self.client = self.client, None
        self.adapter = None
        if client is not None:
            client.remove_listener(self._on_client_event)
            try:
                client.close(release_video=release_video)
            except Exception:  # noqa: BLE001 - closing must not raise into the UI
                pass
        self.upload = None

    def shutdown(self) -> None:
        """Release everything (window close): Cmd 386 Enable 0 if video was used; never 128-131."""
        if not self._alive:
            return
        self._generation += 1
        self._reconnect.stop()
        self._drop_client(release_video=True)
        self._alive = False
        for pool in (self._net, self._io, self._xfer):
            pool.shutdown(wait=False, cancel_futures=True)
        self.state = "disconnected"

    # ----- wakeups -----
    def _attach_notifier(self) -> None:
        self._detach_notifier()
        if self.client is None:
            return
        self._notifier = QtCore.QSocketNotifier(int(self.client.wakeup_fd()), QtCore.QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(lambda *_a: self._on_wakeup())

    def _detach_notifier(self) -> None:
        if self._notifier is not None:
            self._notifier.setEnabled(False)
            self._notifier.deleteLater()
            self._notifier = None

    def _on_client_event(self, event: dict[str, Any]) -> None:
        # Called by the client while it dispatches (GUI thread). Kept trivial:
        # the client swallows listener exceptions, so real work happens after.
        if threading.get_ident() == self._gui_thread:
            self._events.append(event)

    def _on_wakeup(self) -> None:
        client = self.client
        if client is None or not self._alive:
            return
        try:
            client.process_events(256)   # bounded batch; the notifier fires again if more wait
        except Exception as exc:  # noqa: BLE001 - a link failure arrives as a closed event too
            self.message.emit(f"Printer link error: {exc}")
        events, self._events = self._events, []
        self._dispatch(events)
        self._arm_deadline()

    def _dispatch(self, events: list[dict[str, Any]]) -> None:
        status = attributes = False
        for event in events:
            kind = event.get("kind")
            if kind == "status":
                status = True
            elif kind == "attributes":
                attributes = True
            elif kind in ("error", "notice"):
                self.printer_event.emit(event)
            elif kind == "link_error":
                self.message.emit(f"Printer link: {event.get('message', '')}")
            elif kind == "disconnect":
                if event.get("code") == "disconnected":
                    self._lost(str(event.get("error", "")))
        if attributes:
            self.attributes_changed.emit()
        if status:
            self.status_changed.emit()

    def _arm_deadline(self) -> None:
        client = self.client
        deadline = client.next_deadline() if client is not None else None
        if deadline is None:
            self._deadline.stop()
            return
        self._deadline.start(max(1, int((deadline - time.monotonic()) * 1000) + 5))

    def _on_deadline(self) -> None:
        if self.client is not None:
            self.client.expire()
        self._on_wakeup()

    # ----- reconnect -----
    def _lost(self, reason: str) -> None:
        if self.state in ("disconnected", "reconnecting"):
            return
        self._detach_notifier()
        self._deadline.stop()
        self.upload = None
        self._set_state("reconnecting")
        self._schedule_reconnect(reason or "connection lost")

    def _schedule_reconnect(self, reason: str) -> None:
        delay = self._backoff
        self._backoff = min(self.settings.reconnect_max_s, self._backoff * 2)
        self.message.emit(f"Printer connection lost ({reason}); reconnecting in {delay:.1f} s.")
        self._reconnect.start(max(1, int(delay * 1000)))

    def _try_reconnect(self) -> None:
        client = self.client
        if client is None or self.state != "reconnecting":
            return
        try:
            client.close()          # the link is already down; this sends nothing
        except Exception:  # noqa: BLE001
            pass
        client.link = None
        generation = self._generation
        timeout = self.settings.connect_timeout_s

        def work() -> SDCPClient:
            client.open(timeout=timeout)
            if not self._alive or generation != self._generation:
                client.close()
                raise PrinterError("Reconnect abandoned", "abandoned")
            return client
        self.call(work, lambda ok, value: self._reopened(generation, ok, value), executor="net")

    def _reopened(self, generation: int, ok: bool, value: Any) -> None:
        if generation != self._generation or self.client is None:
            return
        if not ok:
            self._schedule_reconnect(str(value))
            return
        self.reconnects += 1
        self.reconnected = True
        self._backoff = self.settings.reconnect_initial_s
        self._attach_notifier()
        try:
            self.client.rehydrate("reconnect")   # Cmd 1 and Cmd 0 only; the job is left alone
        except PrinterError as exc:
            self.message.emit(f"Could not re-read the printer state: {exc}")
        self._set_state("connected")
        self.message.emit("Reconnected; the printer state was re-read.")
        self._arm_deadline()
        self._on_wakeup()

    # ----- transfers -----
    def start_upload(self, path: Path, remote_name: str, *, md5: str | None,
                     progress: Callable[[str, int, int], None], done: Done) -> bool:
        client = self.client
        if client is None or not self.connected:
            self._post(done, False, PrinterNotConnected())
            return False

        def finished(ok: bool, value: Any) -> None:
            self.upload = None
            done(ok, value)
        try:
            handle = client.start_upload(path, remote_name, check=self.settings.verify_uploads,
                                         chunk_size=min(CHUNK_SIZE, self.settings.chunk_bytes), md5=md5,
                                         progress=progress)
        except Exception as exc:  # noqa: BLE001 - shown to the person
            self._post(done, False, exc)
            return False
        self.upload = {"handle": handle, "name": remote_name, "uuid": handle.key, "path": Path(path)}
        self.watch(handle.future, finished)
        return True

    def cancel_upload(self) -> bool:
        """Stop the local upload and ask the printer to drop it (Cmd 255)."""
        upload = self.upload
        if upload is None:
            return False
        try:
            upload["handle"].cancel()
        except Exception:  # noqa: BLE001 - the native side may have finished already
            pass
        self.command(lambda c: c.terminate_transfer(upload["uuid"], upload["name"]))
        return True

    def start_download(self, run: Callable[[CancellationToken, Callable[[str, int, int], None]], Path],
                       label: str, progress: Callable[[str, int, int], None], done: Done) -> None:
        token = CancellationToken()
        self.download = {"token": token, "label": label}

        def finished(ok: bool, value: Any) -> None:
            self.download = None
            done(ok, value)
        self.call(lambda: run(token, progress), finished, executor="xfer")

    def cancel_download(self) -> bool:
        if self.download is None:
            return False
        self.download["token"].cancel()
        return True


def _bound_adapter(client: SDCPClient, store: Any, timeout: float) -> SDCPPrinterAdapter:
    """A synchronous adapter that uses ``client`` (no pump of its own) for worker-thread helpers.

    The GUI thread dispatches the client's events, so the adapter's blocking
    waits work from worker threads. Never call the adapter on the GUI thread,
    and never close it (that would close the session's client).
    """
    adapter = SDCPPrinterAdapter(client.target, store=store, request_timeout=timeout)
    adapter.attach(client)
    return adapter


def _accepted(result: Any) -> bool:
    try:
        return int(result) == int(QtWidgets.QDialog.DialogCode.Accepted)
    except (TypeError, ValueError):
        return result == QtWidgets.QDialog.DialogCode.Accepted


# ---------------------------------------------------------------------------
# Derived control model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ControlModel:
    connection: str = "disconnected"
    has_status: bool = False
    machine: frozenset = frozenset()
    print_status: int = -1
    uploading: bool = False
    downloading: bool = False
    download_supported: bool | None = None
    video_capable: bool = False
    root: str = "/local/"
    file_selected: bool = False
    task_has_timelapse: bool = False

    @property
    def connected(self) -> bool:
        return self.connection == "connected"

    @property
    def printing(self) -> bool:
        return 1 in self.machine

    @property
    def busy(self) -> bool:
        """Printing, testing, receiving a file, or one of our own transfers running."""
        return bool(self.machine & {1, 2, 3, 4}) or self.uploading or self.downloading


def control_states(model: ControlModel) -> dict[str, bool]:
    """Which controls are enabled. Status, video and history stay usable while busy."""
    connected = model.connected
    files = connected and model.has_status and not model.busy
    sub = model.print_status
    return {
        "connect": model.connection == "disconnected",
        "disconnect": model.connection != "disconnected",
        "discover": True,
        "refresh_files": connected,
        "upload": files and model.root == "/local/",
        "download": files and model.file_selected and model.download_supported is True,
        "delete": files and model.file_selected,
        "start": files and model.file_selected,
        "cancel_transfer": model.uploading or model.downloading,
        "pause": connected and model.printing and sub in (1, 2, 3, 4, 6),
        "stop": connected and model.printing and sub not in (7, 8, 9),
        "history": connected,
        "timelapse_download": connected and not model.busy and model.task_has_timelapse,
        "timelapse_toggle": connected,
        "rename": connected,
        "video": connected and model.video_capable,
    }


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

_INSTANCE: "PrinterWindow | None" = None


class PrinterWindow(QtWidgets.QMainWindow):
    """Non-modal printer window. Use :func:`open_printer_window` for the single instance."""

    def __init__(self, parent: QtWidgets.QWidget | None = None, *, host: str = "", mainboard_id: str = "",
                 name: str = "", demo: bool = False, settings: PrinterSettings | None = None,
                 store: Any = None, link_factory: Callable[[str, int, int], Any] | None = None,
                 ws_port: int | None = None, discovery_port: int | None = None,
                 discoverer: Callable[..., Any] | None = None, video_backend: VideoBackend | None = None,
                 autoconnect: bool = True):
        super().__init__(parent, QtCore.Qt.WindowType.Window)
        self.setWindowTitle("Printer" + (" (demo simulator)" if demo else ""))
        self.resize(1100, 760)
        self.simulator: Any = None
        self._demo_dir: tempfile.TemporaryDirectory | None = None
        if demo:
            self.simulator, store = self._start_demo()
            ws_port, discovery_port = self.simulator.ws_port, self.simulator.udp_port
            host, mainboard_id, name = self.simulator.host, self.simulator.mainboard_id, self.simulator.name
        elif store is None:
            from ..printer_store import PrinterStore
            store = PrinterStore()
        self.store = store
        self.demo = demo
        self.settings = (settings or load_settings()).clamped()
        self.video_backend = video_backend if video_backend is not None else VideoBackend.detect()
        self.session = PrinterSession(self, settings=self.settings, store=store, link_factory=link_factory,
                                      ws_port=ws_port or WEBSOCKET_PORT,
                                      discovery_port=discovery_port or DISCOVERY_PORT, discoverer=discoverer)
        # Dialog and question hooks; tests replace them.
        self.exec_dialog: Callable[[QtWidgets.QDialog], int] = lambda dialog: dialog.exec()
        self.confirm: Callable[[str, str], bool] = self._confirm
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        self.ask_open_path: Callable[[str, str], str | None] = self._ask_open_path
        self.ask_save_path: Callable[[str, str, str], str | None] = self._ask_save_path
        self.inform: Callable[[str, str], None] = self._inform
        self.last_message = ""
        self.model = ControlModel()
        self._controls: dict[str, bool] = {}
        self._download_visible: bool | None = None
        self._listings: dict[str, list[dict[str, Any]]] = {}
        self._local_sources: dict[str, Path] = {}
        self._discovered: list[dict[str, Any]] = []
        self._upload_preparing = False
        self._film_warned = False
        self._history_loaded = False
        self._closed = False
        self._saved_target = False
        self._video_stream: VideoStream | None = None
        self._video_requested = False
        self._video_resume = False
        self._pending_sends: list[dict[str, Any]] = []
        self._status_sinks: list[Any] = []
        self._build()
        self._wire()
        app = QtCore.QCoreApplication.instance()
        if app is not None:
            # A window owned by the editor is destroyed with it without a
            # closeEvent; quitting must still free the camera slot and the link.
            app.aboutToQuit.connect(self._release)
        self._reload_printers(select_host=host)
        self._apply_controls()
        if host:
            self.connection.host.setText(host)
            self.session.connect_to(host, mainboard_id, name)
        elif autoconnect and self.store is not None:
            default = self.store.default()
            if default is not None:
                self.connection.host.setText(default.host)
                self._reload_printers(select_host=default.host)
                self.session.connect_to(default.host, default.mainboard_id, default.name)

    # ----- construction -----
    def _start_demo(self) -> tuple[Any, Any]:
        from .._native import net_sim
        from ..printer_store import PrinterStore
        enable_sim_video()   # the simulator's camera streams the packaged test clip
        sim = net_sim.PrinterSim(tick_ms=1500, print_layers=40)
        sim.start()
        self._demo_dir = tempfile.TemporaryDirectory(prefix="voxelmill-printer-demo-")
        root = Path(self._demo_dir.name)
        return sim, PrinterStore(root / "printers.json", root / "cache")

    def _build(self) -> None:
        self.connection = ConnectionBar()
        self.status_panel = StatusPanel()
        self.film_bar = FilmBar()
        self.info_panel = PrinterInfoPanel()
        self.video_panel = VideoPanel()
        self.files = FileBrowser()
        self.history = HistoryPanel()
        self.job_bar = JobBar()
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self.files, "Files")
        self.tabs.addTab(self.history, "History")
        left = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.status_panel)
        left_layout.addWidget(self.film_bar)
        left_layout.addWidget(self.info_panel)
        left_layout.addWidget(self.video_panel, 1)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(1, 1)
        central = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(central)
        layout.addWidget(self.connection)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.job_bar)
        self.setCentralWidget(central)
        self.statusBar()
        menu = self.menuBar().addMenu("&Printer")
        self.settings_action = menu.addAction("Settings...", self.edit_settings)
        self.rename_action = menu.addAction("Rename printer...", self.rename_printer)
        menu.addSeparator()
        menu.addAction("Close", self.close)
        self.video_panel.set_reason("" if self.video_backend.available else self.video_backend.reason)
        # Every control the model drives, by name.
        self._buttons: dict[str, list[Any]] = {   # widgets, and the rename menu action
            "connect": [self.connection.connect_button], "disconnect": [self.connection.disconnect_button],
            "discover": [self.connection.discover_button], "refresh_files": [self.files.refresh_button],
            "upload": [self.files.upload_button], "download": [self.files.download_button],
            "delete": [self.files.delete_button], "start": [self.files.start_button],
            "cancel_transfer": [self.files.cancel_button], "pause": [self.job_bar.pause_button],
            "stop": [self.job_bar.stop_button], "history": [self.history.refresh_button],
            "timelapse_download": [self.history.download_button],
            "timelapse_toggle": [self.info_panel.timelapse],
            "rename": [self.info_panel.rename_button, self.rename_action],
            "video": [self.video_panel.toggle],
        }

    def _wire(self) -> None:
        s = self.session
        s.state_changed.connect(self._on_state)
        s.status_changed.connect(self._on_status)
        s.attributes_changed.connect(self._on_attributes)
        s.printer_event.connect(self._on_printer_event)
        s.message.connect(self.notify)
        c = self.connection
        c.connect_button.clicked.connect(self._connect_clicked)
        c.disconnect_button.clicked.connect(self.session.disconnect_printer)
        c.discover_button.clicked.connect(self.discover)
        c.host.returnPressed.connect(self._connect_clicked)
        f = self.files
        f.refresh_button.clicked.connect(lambda: self.refresh_files())
        f.root_changed.connect(lambda _root: self._root_changed())
        f.tree.itemSelectionChanged.connect(self._refresh_controls)
        f.upload_button.clicked.connect(self._upload_clicked)
        f.cancel_button.clicked.connect(self.cancel_transfer)
        f.download_button.clicked.connect(self._download_clicked)
        f.delete_button.clicked.connect(self.delete_selected)
        f.start_button.clicked.connect(lambda: self.start_print_dialog())
        self.job_bar.pause_button.clicked.connect(self.pause_or_resume)
        self.job_bar.stop_button.clicked.connect(self.stop_print)
        self.history.refresh_button.clicked.connect(self.load_history)
        self.history.download_button.clicked.connect(self._timelapse_clicked)
        self.history.tree.itemSelectionChanged.connect(self._refresh_controls)
        self.info_panel.rename_button.clicked.connect(self.rename_printer)
        self.info_panel.timelapse.toggled.connect(self._timelapse_toggled)
        self.video_panel.toggle.toggled.connect(self._video_toggled)
        self.tabs.currentChanged.connect(self._tab_changed)

    # ----- messages and questions -----
    def notify(self, text: str) -> None:
        self.last_message = text
        self.statusBar().showMessage(text, 15000)
        for sink in list(self._status_sinks):
            try:
                sink.showMessage(f"Printer: {text}", 15000)
            except RuntimeError:  # the editor's status bar is gone
                self._status_sinks.remove(sink)

    def _confirm(self, title: str, text: str) -> bool:
        answer = QtWidgets.QMessageBox.question(self, title, text, QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                                                QtWidgets.QMessageBox.StandardButton.No)
        return answer == QtWidgets.QMessageBox.StandardButton.Yes

    def _inform(self, title: str, text: str) -> None:
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Icon.Warning, title, text, QtWidgets.QMessageBox.StandardButton.Ok, self)
        box.setModal(False)   # never block pushes behind a message
        box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    def _ask_text(self, title: str, label: str, value: str) -> str | None:
        text, ok = QtWidgets.QInputDialog.getText(self, title, label, QtWidgets.QLineEdit.EchoMode.Normal, value)
        return text if ok else None

    def _ask_open_path(self, title: str, file_filter: str) -> str | None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, title, "", file_filter)
        return path or None

    def _ask_save_path(self, title: str, suggested: str, file_filter: str) -> str | None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, title, suggested, file_filter)
        return path or None

    # ----- controls -----
    def _derive_model(self) -> ControlModel:
        session = self.session
        status, attributes = session.status, session.attributes
        attrs = attributes_body(attributes)
        caps = attrs.get("Capabilities")
        video_capable = (self.video_backend.available
                         and (not isinstance(caps, list) or "VIDEO_STREAM" in caps)
                         and as_int(attrs.get("CameraStatus"), 1) != 0)
        task = self.history.selected_task()
        return ControlModel(
            connection=session.state, has_status=status is not None, machine=machine_statuses(status),
            print_status=as_int(print_info(status).get("Status"), -1),
            uploading=session.upload is not None or self._upload_preparing,
            downloading=session.download is not None,
            download_supported=self.model.download_supported, video_capable=video_capable,
            root=self.files.current_root(), file_selected=self.files.selected_path() is not None,
            task_has_timelapse=bool(task and as_int(task.get("TimeLapseVideoStatus"), -1) == 1))

    _pending_start: tuple[str, Path] | None = None

    def _refresh_controls(self) -> None:
        model = self._derive_model()
        if model != self.model:
            self.model = model
            self._apply_controls()
        if self._pending_start is not None and self.model.connected and not self.model.busy:
            remote, path = self._pending_start
            self._pending_start = None
            self.start_print_dialog(remote, path)

    def _apply_controls(self) -> None:
        """setEnabled/setVisible only where the derived state changed (no flashing)."""
        states = control_states(self.model)
        for key, enabled in states.items():
            if self._controls.get(key) == enabled:
                continue
            self._controls[key] = enabled
            for widget in self._buttons[key]:
                widget.setEnabled(enabled)
        visible = self.model.download_supported is True
        if visible != self._download_visible:
            self._download_visible = visible
            self.files.download_button.setVisible(visible)

    @property
    def controls(self) -> dict[str, bool]:
        return dict(self._controls)

    # ----- session events -----
    def _on_state(self, state: str) -> None:
        text = {"disconnected": "Not connected", "connecting": "Connecting...",
                "reconnecting": "Connection lost; reconnecting...", "connected": "Connected"}.get(state, state)
        if state == "connected" and self.session.target is not None:
            text = f"Connected to {self.session.target.host}"
        self.connection.set_state(text)
        if state == "connected":
            if not self.session.reconnected:
                # A reconnect only re-reads the state (Cmd 1, 0); the lists stay as they were.
                self.refresh_files("/local/")
                if self._history_loaded or self.tabs.currentWidget() is self.history:
                    self.load_history()
            self._run_pending_sends()
        else:
            if self._video_stream is not None or self._video_requested:
                self._video_off(send=False, reason="Video stopped: the connection closed.")
            self._upload_preparing = False
            if state == "disconnected":
                if self._pending_sends and not self.isVisible():
                    self.show()   # a send is waiting for a connection the person has to make
                self.status_panel.clear()
                self.files.hide_progress()
        self._refresh_controls()

    def _on_status(self) -> None:
        status, attributes = self.session.status, self.session.attributes
        self.status_panel.update_from(status, attributes)
        self.film_bar.update_from(status, attributes)
        self.job_bar.update_from(status)
        self.info_panel.update_from(status, attributes)
        self._refresh_controls()

    def _on_attributes(self) -> None:
        status, attributes = self.session.status, self.session.attributes
        self.status_panel.update_from(status, attributes)
        self.film_bar.update_from(status, attributes)
        self.info_panel.update_from(status, attributes)
        attrs = attributes_body(attributes)
        if attrs.get("Name"):
            title = f"Printer: {attrs.get('Name')}" + (" (demo simulator)" if self.demo else "")
            if self.windowTitle() != title:
                self.setWindowTitle(title)
        self._remember_printer(attrs)
        self._refresh_controls()

    def _remember_printer(self, attrs: Mapping[str, Any]) -> None:
        target = self.session.target
        if self.store is None or target is None or self.demo:
            return
        if not self._saved_target:
            self._saved_target = True
            found = Discovery(target.brand_id, str(attrs.get("Name") or target.name),
                              str(attrs.get("MachineName") or target.machine_name), target.brand_name,
                              target.host, target.mainboard_id, str(attrs.get("ProtocolVersion") or ""),
                              str(attrs.get("FirmwareVersion") or target.firmware_version))
            try:
                self.store.upsert(found)
            except OSError as exc:
                self.notify(f"Could not save the printer: {exc}")
            self._reload_printers(select_host=target.host)
        elif attrs.get("Name"):
            try:
                self.store.touch(target.mainboard_id, host=target.host, name=str(attrs.get("Name")),
                                 firmware=str(attrs.get("FirmwareVersion") or "") or None)
            except OSError:
                pass

    def _on_printer_event(self, event: Mapping[str, Any]) -> None:
        message = event.get("message") or {}
        inner = message.get("Data", {}) if isinstance(message, Mapping) else {}
        data = inner.get("Data", inner) if isinstance(inner, Mapping) else {}
        if event.get("kind") == "error":
            code = data.get("ErrorCode") if isinstance(data, Mapping) else None
            text = {1: "The file transfer failed its MD5 check.", 2: "The file format is incorrect."}.get(
                as_int(code, -1), f"Printer error {code}")
            self.notify(text)
            return
        # Notices: Type 1 is "history synchronized" (a job ended); refresh the lists.
        self.refresh_files()
        if self._history_loaded:
            self.load_history()

    # ----- connection bar -----
    def _reload_printers(self, select_host: str = "") -> None:
        entries: list[dict[str, Any]] = []
        if self.store is not None:
            try:
                saved = self.store.list()
            except OSError:
                saved = []
            entries = [{"name": p.name, "host": p.host, "mainboard_id": p.mainboard_id, "saved": True}
                       for p in saved]
        known = {(e["host"], e["mainboard_id"]) for e in entries}
        entries += [e for e in self._discovered if (e["host"], e["mainboard_id"]) not in known]
        self.connection.set_printers(entries, select_host or self.connection.host.text().strip())

    def _connect_clicked(self) -> None:
        if self.session.state != "disconnected":
            return
        host = self.connection.host.text().strip()
        entry = self.connection.current_entry()
        board = name = ""
        if entry and entry.get("host") == host:
            board, name = str(entry.get("mainboard_id") or ""), str(entry.get("name") or "")
        self._saved_target = False
        self.session.connect_to(host, board, name)

    def connect_to(self, host: str, mainboard_id: str = "", name: str = "") -> None:
        self.connection.host.setText(host)
        self._saved_target = False
        self.session.connect_to(host, mainboard_id, name)

    def discover(self) -> None:
        """Directed broadcast on every interface plus the typed host (UDP 3000)."""
        typed = self.connection.host.text().strip()
        self.notify("Discovering printers...")
        self.connection.discover_button.setEnabled(False)
        self._controls["discover"] = False
        session = self.session
        hosts = [typed] if typed else []

        def work() -> Any:
            return session.discoverer(hosts=hosts, broadcast=True, port=session.discovery_port)
        session.call(work, self._discovered_printers, executor="net")

    def _discovered_printers(self, ok: bool, report: Any) -> None:
        self._controls.pop("discover", None)
        self._apply_controls()
        if not ok:
            self.notify(f"Discovery failed: {report}")
            return
        self._discovered = [{"name": p.name, "host": p.host, "mainboard_id": p.mainboard_id, "saved": False}
                            for p in report.printers]
        if not report.printers:
            self.notify(report.explain())
            self.connection.set_state(report.explain())
            return
        first = report.printers[0]
        self.connection.host.setText(first.host)
        self._reload_printers(select_host=first.host)
        self.notify(report.explain())

    # ----- files -----
    def _root_changed(self) -> None:
        self._refresh_controls()
        root = self.files.current_root()
        if root in self._listings:
            self._show_listing(root)
        elif self.session.connected:
            self.refresh_files(root)

    def refresh_files(self, root: str | None = None) -> None:
        """Cmd 258 for one storage root (on connect, a notice, after upload/delete, or on demand)."""
        root = root or self.files.current_root()
        if not self.session.connected:
            return
        attrs = attributes_body(self.session.attributes)
        if root == "/usb/" and attrs and as_int(attrs.get("UsbDiskStatus"), 0) != 1:
            self._listings[root] = []
            if self.files.current_root() == root:
                self.files.set_files([], "The printer reports no USB drive.")
            return
        self.session.command(lambda c: c.list_files(root), lambda ok, value: self._listed(root, ok, value))

    def _listed(self, root: str, ok: bool, value: Any) -> None:
        if not ok:
            self.notify(f"Could not list {root}: {value}")
            return
        self._listings[root] = list(value)
        if self.files.current_root() == root:
            self._show_listing(root)
        if root == "/local/" and self.model.download_supported is None and self.session.adapter is not None:
            self._probe_download()
        self._refresh_controls()

    def _show_listing(self, root: str) -> None:
        entries = self._listings.get(root, [])
        self.files.set_files(entries, "" if entries else "No printable files here.")
        self._refresh_controls()

    def _probe_download(self) -> None:
        adapter = self.session.adapter
        if adapter is None or not self.session.attributes:
            return

        def done(ok: bool, value: Any) -> None:
            supported = value if ok and isinstance(value, bool) else None
            if supported != self.model.download_supported:
                self.model = replace(self.model, download_supported=supported)
                self._apply_controls()
        self.session.call(adapter.download_supported, done)

    def _upload_clicked(self) -> None:
        path = self.ask_open_path("Upload to the printer", "Slice files (*.goo *.ctb);;All files (*)")
        if path:
            self.upload_file(path)

    def upload_file(self, path: Path | str, *, offer_start: bool = False, status_bar: Any = None,
                    md5: str | None = None) -> bool:
        """Upload a local file to /local/ (name clash asks), then optionally offer a start."""
        self._refresh_controls()
        if not control_states(replace(self.model, root="/local/"))["upload"]:
            self.notify("Upload is not possible now: the printer is busy or not connected.")
            return False
        adapter = self.session.adapter
        file_path = Path(path)
        if adapter is None:
            return False
        if status_bar is not None and status_bar not in self._status_sinks:
            self._status_sinks.append(status_bar)
        self._upload_preparing = True
        self._refresh_controls()
        self.notify(f"Checking the printer for {file_path.name}...")
        self.session.call(lambda: adapter.plan_upload(file_path, directory="/local"),
                          lambda ok, plan: self._planned(file_path, offer_start, md5, ok, plan))
        return True

    def _planned(self, path: Path, offer_start: bool, md5: str | None, ok: bool, plan: Any) -> None:
        if not ok:
            self._upload_preparing = False
            self._refresh_controls()
            self.notify(f"Upload failed: {plan}")
            self._status_sinks.clear()
            return
        name = plan.remote_name
        if plan.exists:
            dialog = NameClashDialog(plan, self)
            if not _accepted(self.exec_dialog(dialog)):
                self._upload_preparing = False
                self._refresh_controls()
                self.notify("Upload cancelled.")
                self._status_sinks.clear()
                return
            action = dialog.choice()
            if action == "skip":
                self._upload_preparing = False
                self._local_sources[plan.remote_path] = path
                self._refresh_controls()
                self.notify(f"Skipped the upload; {name} is already on the printer.")
                self._status_sinks.clear()
                if offer_start:
                    self.start_print_dialog(plan.remote_path, path)
                return
            if action == "rename":
                name = plan.suggested_name
        remote = "/local/" + name
        last = [-1]

        def progress(stage: str, done: int, total: int) -> None:
            percent = int(done * 100 / total) if total else 0
            if percent == last[0]:
                return
            last[0] = percent
            text = f"{'Hashing' if stage == 'hash' else 'Uploading'} {name}: {percent} %"
            self.files.show_progress(text, done, total)
            for sink in list(self._status_sinks):
                try:
                    sink.showMessage(f"Printer: {text}")
                except RuntimeError:
                    self._status_sinks.remove(sink)

        self._upload_preparing = False
        started = self.session.start_upload(path, name, md5=md5, progress=progress,
                                            done=lambda ok, value: self._uploaded(remote, path, offer_start, ok, value))
        self._refresh_controls()
        if started:
            self.notify(f"Uploading {name}...")

    def _uploaded(self, remote: str, path: Path, offer_start: bool, ok: bool, value: Any) -> None:
        self.files.hide_progress()
        self._refresh_controls()
        success = ok and isinstance(value, Mapping) and value.get("ok")
        if not success:
            if isinstance(value, Mapping) and (value.get("cancelled") or value.get("error_code") == "cancelled"):
                text = "Upload cancelled."
            elif isinstance(value, Mapping):
                text = f"Upload failed: {value.get('error') or value.get('error_code') or 'unknown error'}"
            else:
                text = f"Upload failed: {value}"
            self.notify(text)
            self._status_sinks.clear()
            return
        self._local_sources[remote] = path
        self.notify(f"Uploaded {remote}.")
        self._status_sinks.clear()

        def listed(ok: bool, entries: Any) -> None:
            self._listed("/local/", ok, entries)
            if self.files.current_root() == "/local/":
                self.files.select(remote)
            if offer_start:
                # The printer reports "file transferring" for about 10 s after
                # the last chunk and refuses a start meanwhile; offer the start
                # once a status push shows it idle again.
                self._pending_start = (remote, path)
                self._refresh_controls()
        self.session.command(lambda c: c.list_files("/local/"), listed)

    def cancel_transfer(self) -> None:
        if self.session.upload is not None:
            self.session.cancel_upload()
            self.notify("Cancelling the upload...")
        if self.session.download is not None:
            self.session.cancel_download()
            self.notify("Cancelling the download...")

    def delete_selected(self) -> None:
        path = self.files.selected_path()
        if not path or not self._controls.get("delete"):
            return
        if not self.confirm("Delete file", f"Delete {path} from the printer? This cannot be undone."):
            return

        def done(ok: bool, value: Any) -> None:
            if not ok:
                self.notify(f"Could not delete {path}: {value}")
            elif value:
                self.notify(f"The printer could not delete: {', '.join(value)}")
            else:
                self.notify(f"Deleted {path}.")
            self.refresh_files(self.files.current_root())
        self.session.command(lambda c: c.delete(files=[path]), done)

    def _download_clicked(self) -> None:
        path = self.files.selected_path()
        adapter = self.session.adapter
        if not path or adapter is None or not self._controls.get("download"):
            return
        target = self.ask_save_path("Save file from the printer", safe_local_name(Path(path).name),
                                    "Slice files (*.goo *.ctb);;All files (*)")
        if not target:
            return
        self._run_download(lambda token, progress: adapter.download_file(path, target, cancel=token,
                                                                          progress=progress), Path(path).name)

    def _run_download(self, run: Callable[..., Path], label: str) -> None:
        def progress(_stage: str, done: int, total: int) -> None:
            percent = f"{done * 100 // total} %" if total > 0 else f"{done} bytes"
            self.files.show_progress(f"Downloading {label}: {percent}", done, total)

        def finished(ok: bool, value: Any) -> None:
            self.files.hide_progress()
            self._refresh_controls()
            if ok:
                self.notify(f"Saved {value}.")
            elif isinstance(value, Canceled):
                self.notify("Download cancelled.")
            else:
                self.notify(f"Download failed: {value}")
        self.session.start_download(run, label, progress, finished)
        self._refresh_controls()

    # ----- printing -----
    def start_print_dialog(self, remote_path: str | None = None, local_path: Path | str | None = None) -> bool:
        """Pre-flight checks and explicit confirmation, then Cmd 128."""
        remote = remote_path or self.files.selected_path()
        if not remote or not self.session.connected:
            return False
        root = "/usb/" if remote.startswith("/usb/") else "/local/"
        listing = self._listings.get(root)
        status, attributes = self.session.status, self.session.attributes
        checks = preflight_checks(status=status, attributes=attributes, remote_path=remote,
                                  listed_paths=None if listing is None else [e["path"] for e in listing],
                                  local_path=local_path or self._local_sources.get(remote))
        film_ack = film_from(status, attributes).level == "over" and not self._film_warned
        dialog = StartDialog(remote, checks, self, film_acknowledgement=film_ack)
        self.exec_dialog(dialog)
        if not dialog.confirmed():
            self.notify("Print not started.")
            return False
        if film_ack:
            self._film_warned = True
        name = remote[len("/local/"):] if remote.startswith("/local/") else remote
        self.notify(f"Starting {remote}...")
        self.session.command(lambda c: c.start_print(name), self._start_answer)
        return True

    def _start_answer(self, ok: bool, value: Any) -> None:
        if not ok:
            self.notify(f"Start failed: {value}")
            self.inform("Start print", f"The print did not start: {value}")
            return
        ack = value.get("ack") if isinstance(value, Mapping) else None
        if ack:
            text = START_ACK_TEXT.get(as_int(ack, -1), f"Ack {ack}")
            self.notify(f"The printer refused the start: {text}")
            self.inform("Start print", f"The printer refused the start: {text}")
        else:
            self.notify("The printer accepted the start.")

    def pause_or_resume(self) -> None:
        if not self._controls.get("pause"):
            return
        resume = self.job_bar.paused
        verb = "resume" if resume else "pause"

        def done(ok: bool, value: Any) -> None:
            ack = value.get("ack") if ok and isinstance(value, Mapping) else None
            if not ok or ack:
                self.notify(f"Could not {verb} the print: {value if not ok else f'Ack {ack}'}")
        self.session.command(lambda c: c.resume_print() if resume else c.pause_print(), done)

    def stop_print(self) -> None:
        if not self._controls.get("stop"):
            return
        if not self.confirm("Stop print", "Stop the running print? It cannot be resumed afterwards."):
            return

        def done(ok: bool, value: Any) -> None:
            ack = value.get("ack") if ok and isinstance(value, Mapping) else None
            self.notify("Stopping the print..." if ok and not ack else
                        f"Could not stop the print: {value if not ok else f'Ack {ack}'}")
        self.session.command(lambda c: c.stop_print(), done)

    # ----- printer settings on the printer -----
    def rename_printer(self) -> None:
        if not self._controls.get("rename"):
            return
        current = str(attributes_body(self.session.attributes).get("Name") or "")
        name = self.ask_text("Rename printer", "Printer name", current)
        if not name or name.strip() == current:
            return

        def done(ok: bool, value: Any) -> None:
            if not ok:
                self.notify(f"Rename failed: {value}")
                return
            self.notify(f"Renamed the printer to {name.strip()}.")
            target = self.session.target
            if self.store is not None and target is not None and not self.demo:
                try:
                    self.store.touch(target.mainboard_id, name=name.strip())
                except OSError:
                    pass
                self._reload_printers(select_host=target.host)
        self.session.command(lambda c: c.rename(name), done)

    def _timelapse_toggled(self, on: bool) -> None:
        def done(ok: bool, value: Any) -> None:
            if not ok:
                self.notify(f"Could not switch time-lapse: {value}")
                self.info_panel.update_from(self.session.status, self.session.attributes)
        self.session.command(lambda c: c.set_timelapse(on), done)

    # ----- history -----
    def _tab_changed(self, _index: int) -> None:
        if self.tabs.currentWidget() is self.history and not self._history_loaded and self.session.connected:
            self.load_history()

    def load_history(self) -> None:
        adapter = self.session.adapter
        if adapter is None or not self.session.connected:
            return
        self._history_loaded = True
        self.history.note.setText("Loading print history...")
        self.session.call(adapter.history, self._history_loaded_cb)

    def _history_loaded_cb(self, ok: bool, tasks: Any) -> None:
        if not ok:
            self.history.note.setText(f"Could not load the history: {tasks}")
            return
        self.history.set_tasks(tasks)
        self.history.note.setText(f"{len(tasks)} print(s) in the printer's history.")
        adapter = self.session.adapter
        if adapter is None:
            return
        for task in tasks:
            if task.get("Thumbnail") and task.get("TaskId"):
                self._fetch_thumbnail(adapter, task)
        self._refresh_controls()

    def _fetch_thumbnail(self, adapter: SDCPPrinterAdapter, task: Mapping[str, Any]) -> None:
        """One cached-by-TaskId thumbnail; downloaded once, then read from the store."""
        task_id = str(task["TaskId"])

        def shown(ok: bool, path: Any) -> None:
            if ok and path:
                self.history.set_thumbnail(task_id, path)
        self.session.call(lambda: adapter.fetch_thumbnail(task), shown)

    def _timelapse_clicked(self) -> None:
        task = self.history.selected_task()
        adapter = self.session.adapter
        if not task or adapter is None or not self._controls.get("timelapse_download"):
            return
        suggested = safe_local_name(Path(str(task.get("TaskName") or task.get("TaskId") or "timelapse")).stem
                                    + ".mp4")
        target = self.ask_save_path("Save time-lapse", suggested, "Video (*.mp4);;All files (*)")
        if not target:
            return
        self._run_download(lambda token, progress: adapter.download_timelapse(task, Path(target), cancel=token,
                                                                               progress=progress), suggested)

    # ----- video -----
    def _video_toggled(self, on: bool) -> None:
        if on:
            self._video_on()
        else:
            self._video_resume = False
            self._video_off(send=True)

    def _video_on(self) -> None:
        if not self.video_backend.available:
            self.video_panel.set_checked(False)
            self.video_panel.set_reason(self.video_backend.reason)
            return
        if not self.session.connected:
            self.video_panel.set_checked(False)
            return
        self._video_requested = True
        self.video_panel.set_checked(True)
        self.video_panel.set_reason("Starting the camera...")
        self.session.command(lambda c: c.set_video(True), self._video_url)

    def _video_url(self, ok: bool, value: Any) -> None:
        if not self._video_requested:
            return   # turned off again before the answer came
        if not ok:
            ack = getattr(value, "details", {}).get("ack") if isinstance(value, PrinterError) else None
            reason = VIDEO_ACK_TEXT.get(as_int(ack, -1), str(value))
            self._video_requested = False
            self.video_panel.set_checked(False)
            self.video_panel.set_reason(f"Camera unavailable: {reason}")
            return
        if not value:
            self._video_off(send=True, reason="The printer returned no video address.")
            return
        try:
            session = self.video_backend.open(str(value), self.settings.video_fps_cap)
        except Exception as exc:  # noqa: BLE001 - shown, and the stream slot is freed
            self._video_off(send=True, reason=f"Could not open the stream: {exc}")
            return
        self._video_stream = VideoStream(session, self.settings.video_fps_cap, self._video_frame,
                                         self._video_error, self)
        self.video_panel.set_reason("")

    def _video_frame(self, frame: Any) -> None:
        wrapped = bgra_image(frame)
        if wrapped is not None:
            self.video_panel.view.set_frame(*wrapped)

    def _video_error(self, text: str) -> None:
        self._video_off(send=True, reason=f"Video stopped: {text}")

    def _video_off(self, *, send: bool, reason: str = "") -> None:
        stream, self._video_stream = self._video_stream, None
        if stream is not None:
            stream.stop()
            stream.deleteLater()
        if self._video_requested and send and self.session.connected:
            self.session.command(lambda c: c.set_video(False))   # Cmd 386 Enable 0 frees the slot
        self._video_requested = False
        self.video_panel.set_checked(False)
        self.video_panel.set_reason(reason or ("" if self.video_backend.available else self.video_backend.reason))

    def _suspend_video(self) -> None:
        if self._video_requested and not self._closed:
            self._video_off(send=True, reason="Video paused while the window is hidden.")
            self._video_resume = True

    def _resume_video(self) -> None:
        if self._video_resume and not self._closed and self.session.connected and self._controls.get("video"):
            self._video_resume = False
            self.video_panel.toggle.setChecked(True)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802 - Qt override
        self._suspend_video()
        super().hideEvent(event)

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self.isMinimized():
            self._resume_video()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802 - Qt override
        if event.type() == QtCore.QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self._suspend_video()
            else:
                self._resume_video()
        super().changeEvent(event)

    # ----- settings -----
    def edit_settings(self) -> None:
        dialog = PrinterSettingsDialog(self.settings, self)
        if not _accepted(self.exec_dialog(dialog)):
            return
        self.apply_settings(dialog.settings(), save=True)

    def apply_settings(self, settings: PrinterSettings, *, save: bool = False) -> None:
        self.settings = settings.clamped()
        self.session.settings = self.settings
        if self._video_stream is not None and self._video_stream.session is not None:
            try:
                self._video_stream.session.fps_cap = self.settings.video_fps_cap   # applies at once
            except (AttributeError, TypeError, ValueError):
                pass
        if save:
            try:
                save_settings(self.settings)
            except OSError as exc:
                self.notify(f"Could not save the settings: {exc}")

    # ----- send to printer -----
    def queue_send(self, path: Path | str, *, offer_start: bool = True, status_bar: Any = None,
                   md5: str | None = None) -> None:
        """Upload ``path`` now if connected and idle, else as soon as the connection is up."""
        item = {"path": Path(path), "offer_start": offer_start, "status_bar": status_bar, "md5": md5}
        if status_bar is not None and status_bar not in self._status_sinks:
            self._status_sinks.append(status_bar)   # connection trouble is reported there too
        if self.session.connected and self.session.status is not None:
            self._send(item)
        else:
            self._pending_sends.append(item)
            if self.session.state == "disconnected":
                self.show()
                self.raise_()
                self.notify(f"Connect to a printer to send {Path(path).name}.")

    def _run_pending_sends(self) -> None:
        if not self._pending_sends:
            return
        if self.session.status is None:
            # Wait for the first status push so the busy check means something.
            QtCore.QTimer.singleShot(200, self._run_pending_sends)
            return
        items, self._pending_sends = self._pending_sends, []
        for item in items[:1]:
            self._send(item)
        self._pending_sends.extend(items[1:])

    def _send(self, item: Mapping[str, Any]) -> None:
        if not self.upload_file(item["path"], offer_start=item["offer_start"], status_bar=item["status_bar"],
                                md5=item["md5"]):
            bar = item.get("status_bar")
            if bar is not None:
                try:
                    bar.showMessage("Printer: cannot send now (busy or not connected).", 15000)
                except RuntimeError:
                    pass

    # ----- close -----
    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 - Qt override
        if self._closed:
            event.accept()
            return
        if self.session.upload is not None:
            if not self.confirm("Upload running", "An upload is running. Closing the window cancels it. "
                                                  "Close anyway?"):
                event.ignore()
                return
        self._release()
        event.accept()
        super().closeEvent(event)

    def _release(self) -> None:
        """Cancel transfers (Cmd 255 for an upload), free the camera slot, close the link."""
        global _INSTANCE
        if self._closed:
            return
        if self.session.upload is not None:
            self.session.cancel_upload()   # Cmd 255
        if self.session.download is not None:
            self.session.cancel_download()
        self._closed = True
        stream, self._video_stream = self._video_stream, None
        if stream is not None:
            stream.stop()
        self.session.shutdown()             # Cmd 386 Enable 0 if video was used; never 128-131
        if self.simulator is not None:
            try:
                self.simulator.stop()
            except Exception:  # noqa: BLE001
                pass
            self.simulator = None
        if self._demo_dir is not None:
            self._demo_dir.cleanup()
            self._demo_dir = None
        if _INSTANCE is self:
            _INSTANCE = None


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def _alive(window: Any) -> bool:
    if window is None:
        return False
    try:
        import shiboken6
        return bool(shiboken6.isValid(window)) and not window._closed
    except ImportError:  # pragma: no cover - shiboken ships with PySide6
        return not window._closed


def printer_window_instance() -> PrinterWindow | None:
    """The open printer window, if any."""
    return _INSTANCE if _alive(_INSTANCE) else None


def open_printer_window(parent: QtWidgets.QWidget | None = None, *, host: str = "", mainboard_id: str = "",
                        demo: bool = False, show: bool = True, **kwargs: Any) -> PrinterWindow:
    """Show the single printer window (creating it once). For the editor's Tasks > Printer..."""
    global _INSTANCE
    window = printer_window_instance()
    if window is None:
        window = PrinterWindow(parent, host=host, mainboard_id=mainboard_id, demo=demo, **kwargs)
        _INSTANCE = window
    elif host and not window.session.connected and window.session.state == "disconnected":
        window.connect_to(host, mainboard_id)
    if show:
        window.show()
        if window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()
    return window


def _application_icon() -> QtGui.QIcon | None:
    try:
        from .window import application_icon
    except Exception:  # noqa: BLE001 - the icon is cosmetic
        return None
    try:
        return application_icon()
    except Exception:  # noqa: BLE001
        return None


def capture_printer_window(window: QtWidgets.QWidget, path: str | Path) -> Path:
    """Write a PNG of ``window`` drawn through Qt's own painter.

    Like the editor's ``--screenshot`` it needs no screen-recording grant
    and works over SSH or a session without the console (the video frame is
    a widget, so it is included).
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not window.grab().save(str(target), "PNG"):
        raise OSError(f"could not write a PNG to {target}")
    return target


def run_printer_window(*, host: str = "", mainboard_id: str = "", demo: bool = False,
                       screenshot: str | Path | None = None, screenshot_delay_ms: int = 4000,
                       **kwargs: Any) -> int:
    """``voxelmill printer monitor``: the printer window on its own, without the editor.

    With ``screenshot`` the window is captured to that PNG after
    ``screenshot_delay_ms`` (time to connect and fill in), then closed --
    closing never sends a print command -- and the exit code says whether
    the PNG was written.
    """
    import sys
    existing = QtWidgets.QApplication.instance()
    app = existing if isinstance(existing, QtWidgets.QApplication) else QtWidgets.QApplication([])
    icon = _application_icon()
    if icon is not None:
        app.setWindowIcon(icon)
    window = open_printer_window(None, host=host, mainboard_id=mainboard_id, demo=demo, **kwargs)
    if icon is not None:
        window.setWindowIcon(icon)
    if not screenshot:
        return int(app.exec())
    status = {"code": 0}

    def capture() -> None:
        try:
            print(f"screenshot: {capture_printer_window(window, screenshot)}")
        except Exception as error:  # noqa: BLE001 - reported through the exit code
            print(f"screenshot failed: {error}", file=sys.stderr)
            status["code"] = 1
        window.close()
        app.quit()

    QtCore.QTimer.singleShot(max(0, int(screenshot_delay_ms)), capture)
    app.exec()
    return status["code"]


__all__ = ["ControlModel", "PrinterSession", "PrinterSettings", "PrinterSettingsDialog", "PrinterWindow",
           "VideoBackend", "capture_printer_window", "control_states", "enable_sim_video", "load_settings",
           "open_printer_window", "printer_window_instance",
           "run_printer_window", "save_settings"]
