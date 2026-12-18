"""SDCP V3 printer layer: discovery, an event-driven client and a synchronous adapter.

The network work (UDP discovery, the persistent WebSocket, HTTP upload and
download) is native C++ in ``voxelmill._native.net``.  This module keeps only
the SDCP JSON semantics:

* :func:`discover` / :func:`discover_report` -- UDP discovery, optionally
  aimed at known hosts, with a report of every invalid reply and send error.
* :class:`SDCPClient` -- event driven.  It owns one ``PrinterLink``, keeps the
  status and attribute model up to date from the pushes the printer sends,
  correlates responses by ``RequestID`` and exposes futures.  Nothing polls: a
  GUI connects ``wakeup_fd()`` to a notifier and calls :meth:`process_events`;
  :class:`SDCPPrinterAdapter` runs a blocking pump thread instead.
* :class:`SDCPPrinterAdapter` -- a synchronous facade for the CLI, scripts and
  the existing monitor dialog.

Safety rules enforced here:

* Connecting, rehydrating, reconnecting and closing can only send the commands
  in :data:`LIFECYCLE_COMMANDS`; none of them is a print or motion command
  (128-131).  Motion commands go only through the named helpers
  (``start_print``, ``pause_print``, ``resume_print``, ``stop_print``).
* A dropped connection is never re-established automatically.  The caller
  decides when to call ``reconnect()``, which only re-reads state (Cmd 1, Cmd 0).
* Paths sent to the printer are limited to ``/local/`` and ``/usb/``; ``..`` is
  refused.  Names the printer supplies are untrusted and are sanitized before
  they touch the local file system.

SDCP has no authentication or encryption; use it only on a trusted LAN.
"""
from __future__ import annotations

import json
import os
import queue
import re
import socket
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as _FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote, urlparse

from .contracts import Canceled, VoxelMillError


DISCOVERY_PORT = 3000
DISCOVERY_PAYLOAD = b"M99999"
WEBSOCKET_PORT = 3030
UPLOAD_PATH = "/uploadFile/upload"
CHUNK_SIZE = 1024 * 1024
MAX_WS_MESSAGE = 8 * 1024 * 1024
MAX_PENDING_REQUESTS = 64

MACHINE_IDLE = 0
MACHINE_PRINTING = 1
MACHINE_FILE_TRANSFERRING = 2
#: After the last upload chunk the printer stays "file transferring" while it
#: processes the file (about 10 s for a small GOO on V1.4.3).
UPLOAD_SETTLE_GRACE_S = 2.0
UPLOAD_SETTLE_TIMEOUT_S = 300.0

#: Readable names for ``CurrentStatus`` and ``PrintInfo.Status`` (docs/sdcp.md).
MACHINE_STATUS_TEXT = {0: "Idle", 1: "Printing", 2: "Receiving a file", 3: "Exposure test",
                       4: "Device self-check"}
PRINT_STATUS_TEXT = {0: "Idle", 1: "Homing", 2: "Lowering", 3: "Exposing", 4: "Lifting",
                     5: "Pausing", 6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete",
                     10: "Checking the file"}
PRINT_IDLE = 0
PRINT_HOMING = 1
PRINT_DROPPING = 2
PRINT_EXPOSURING = 3
PRINT_LIFTING = 4
PRINT_PAUSING = 5
PRINT_PAUSED = 6
PRINT_STOPPING = 7
PRINT_STOPPED = 8
PRINT_COMPLETE = 9
PRINT_FILE_CHECKING = 10

CMD_STATUS = 0
CMD_ATTRIBUTES = 1
CMD_START = 128
CMD_PAUSE = 129
CMD_STOP = 130
CMD_RESUME = 131
CMD_RENAME = 192
CMD_TERMINATE_TRANSFER = 255
CMD_LIST_FILES = 258
CMD_DELETE = 259
CMD_HISTORY_IDS = 320
CMD_HISTORY_DETAILS = 321
CMD_VIDEO = 386
CMD_TIMELAPSE = 387

#: Commands that start, pause, stop or resume a print (the printer moves).
MOTION_COMMANDS = frozenset({CMD_START, CMD_PAUSE, CMD_STOP, CMD_RESUME})

#: What each entry point may send.  "user" is any ordinary command except the
#: motion ones; "motion" is only the motion ones and is reachable only through
#: the named print-control helpers.  Connect, rehydrate, reconnect and close
#: are restricted to reads (and, on close, freeing the video slot).
LIFECYCLE_COMMANDS: dict[str, frozenset[int]] = {
    "connect": frozenset({CMD_ATTRIBUTES, CMD_STATUS}),
    "rehydrate": frozenset({CMD_ATTRIBUTES, CMD_STATUS}),
    "reconnect": frozenset({CMD_ATTRIBUTES, CMD_STATUS}),
    "close": frozenset({CMD_VIDEO}),
}
assert not any(MOTION_COMMANDS & allowed for allowed in LIFECYCLE_COMMANDS.values())

STORAGE_ROOTS = ("local", "usb")


class PrinterError(VoxelMillError):
    """Base exception for adapter and protocol failures."""

    def __init__(self, message: str, code: str = "printer_error", details: Mapping[str, Any] | None = None):
        super().__init__(code, message, dict(details or {}))


class PrinterTimeout(PrinterError):
    def __init__(self, message: str = "Timed out waiting for printer", **details: Any):
        super().__init__(message, "timeout", details)


class PrinterBusy(PrinterError):
    def __init__(self, message: str = "Printer is busy", **details: Any):
        super().__init__(message, "busy", details)


class PrinterProtocolError(PrinterError):
    def __init__(self, message: str, **details: Any):
        super().__init__(message, "protocol_error", details)


class PrinterNotConnected(PrinterError):
    def __init__(self):
        super().__init__("Printer is not connected", "not_connected")


class PrinterDisconnected(PrinterError):
    def __init__(self, message: str = "Printer connection closed", **details: Any):
        super().__init__(message, "disconnected", details)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Discovery:
    """A validated SDCP UDP discovery result."""

    brand_id: str
    name: str
    machine_name: str
    brand_name: str
    host: str
    mainboard_id: str
    protocol_version: str = ""
    firmware_version: str = ""
    #: The address the printer claims for itself when it differs from the one
    #: the reply came from (DHCP changes, NAT).  ``host`` is the reply sender.
    advertised_host: str = ""

    @classmethod
    def from_message(cls, value: Mapping[str, Any], sender: str | None = None) -> "Discovery":
        if not isinstance(value, Mapping):
            raise PrinterProtocolError("Discovery response is not an object")
        data = value.get("Data")
        if not isinstance(data, Mapping):
            raise PrinterProtocolError("Discovery response has no Data object")

        def required(key: str) -> str:
            item = data.get(key)
            if not isinstance(item, str) or not item.strip():
                raise PrinterProtocolError(f"Discovery response field {key!r} is missing")
            return item

        advertised = required("MainboardIP")
        # The address a reply really came from always works for a connection;
        # an advertised one can be stale or unreachable.
        host, note = advertised, ""
        if sender and sender != advertised:
            host, note = sender, advertised
        return cls(
            brand_id=str(value.get("Id", "")),
            name=required("Name"), machine_name=required("MachineName"),
            brand_name=required("BrandName"), host=host,
            mainboard_id=required("MainboardID"),
            protocol_version=str(data.get("ProtocolVersion", "")),
            firmware_version=str(data.get("FirmwareVersion", "")),
            advertised_host=note,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "Id": self.brand_id,
            "Data": {
                "Name": self.name, "MachineName": self.machine_name,
                "BrandName": self.brand_name, "MainboardIP": self.host,
                "MainboardID": self.mainboard_id,
                "ProtocolVersion": self.protocol_version,
                "FirmwareVersion": self.firmware_version,
            },
        }


@dataclass
class DiscoveryReport:
    """Everything a discovery run learned, including why it may have found nothing."""

    printers: list[Discovery] = field(default_factory=list)
    #: Replies that arrived but are not valid SDCP discovery answers:
    #: {"sender", "port", "interface", "error", "raw"}.
    invalid: list[dict[str, Any]] = field(default_factory=list)
    #: Packets that could not be sent: {"target", "interface", "kind", "error", "errno"}.
    send_errors: list[dict[str, Any]] = field(default_factory=list)
    hosts: tuple[str, ...] = ()
    broadcast: bool = True

    def explain(self) -> str:
        """One human sentence for the GUI and CLI when nothing was found."""
        if self.printers:
            return f"Found {len(self.printers)} printer(s)."
        parts = ["No SDCP printer answered."]
        if self.invalid:
            first = self.invalid[0]
            parts.append(f"{len(self.invalid)} reply(ies) were not valid SDCP answers "
                         f"(first from {first.get('sender', '?')}: {first.get('error', 'invalid')}).")
        if self.send_errors:
            first = self.send_errors[0]
            parts.append(f"{len(self.send_errors)} packet(s) could not be sent "
                         f"(first to {first.get('target', '?')}: {first.get('error', 'error')}).")
        if not self.invalid and not self.send_errors:
            if self.hosts and not self.broadcast:
                parts.append("The host did not answer on UDP port 3000. Check the address and that the "
                             "printer is on, on the same network, and not blocked by a firewall.")
            else:
                parts.append("Nothing answered on UDP port 3000. Check that the printer is on and on "
                             "this network (a VPN can hide the LAN); you can also type its IP address.")
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "printers": [{"host": p.host, "advertised_host": p.advertised_host, "name": p.name,
                          "machine": p.machine_name, "brand": p.brand_name,
                          "mainboard_id": p.mainboard_id, "protocol": p.protocol_version,
                          "firmware": p.firmware_version} for p in self.printers],
            "invalid": [{k: v for k, v in item.items() if k != "raw"} for item in self.invalid],
            "send_errors": list(self.send_errors),
            "message": self.explain(),
        }


def _native_net() -> Any:
    from ._native import net
    return net


def discover_report(*, hosts: Iterable[str] = (), timeout: float = 2.0, retries: int = 3,
                    interval: float = 0.4, broadcast: bool = True, port: int = DISCOVERY_PORT,
                    native: Any = None) -> DiscoveryReport:
    """Run an explicit UDP discovery and report valid replies, invalid replies and send errors.

    ``hosts`` are probed by unicast in addition to (or, with ``broadcast=False``,
    instead of) the per-interface broadcasts.  The adapter never calls this
    implicitly except to learn a missing MainboardID by unicast.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    net = native if native is not None else _native_net()
    host_tuple = tuple(str(h).strip() for h in hosts if str(h).strip())
    try:
        entries = net.discover(hosts=host_tuple, port=port, timeout=timeout, retries=retries,
                               interval=interval, broadcast=broadcast)
    except OSError as exc:
        raise PrinterError(f"Discovery failed: {exc}", "discovery_failed", {"errno": exc.errno}) from exc
    report = DiscoveryReport(hosts=host_tuple, broadcast=broadcast)
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        kind = entry.get("kind")
        if "reply" in entry:
            sender = str(entry.get("sender", ""))
            try:
                found = Discovery.from_message(entry["reply"], sender or None)
            except PrinterError as exc:
                report.invalid.append({"sender": sender, "port": entry.get("port"),
                                       "interface": entry.get("interface", ""), "error": str(exc),
                                       "raw": json.dumps(entry["reply"], default=str)[:512]})
                continue
            key = (found.mainboard_id, found.host)
            if key not in seen:
                seen.add(key)
                report.printers.append(found)
        elif kind == "malformed":
            raw = entry.get("raw", b"")
            report.invalid.append({"sender": str(entry.get("sender", "")), "port": entry.get("port"),
                                   "interface": entry.get("interface", ""),
                                   "error": str(entry.get("error", "malformed")),
                                   "raw": bytes(raw)[:512].decode("utf-8", "replace")})
        else:
            report.send_errors.append({"kind": kind, "target": str(entry.get("target", "")),
                                       "interface": str(entry.get("interface", "")),
                                       "error": str(entry.get("error", "")), "errno": entry.get("errno")})
    return report


def discover(*, hosts: Iterable[str] = (), timeout: float = 2.0, retries: int = 3,
             interval: float = 0.4, broadcast: bool = True, port: int = DISCOVERY_PORT,
             native: Any = None) -> list[Discovery]:
    """Explicitly discover printers; see :func:`discover_report` for the failure details."""
    return discover_report(hosts=hosts, timeout=timeout, retries=retries, interval=interval,
                           broadcast=broadcast, port=port, native=native).printers


# ---------------------------------------------------------------------------
# Path and name safety
# ---------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                     *(f"lpt{i}" for i in range(1, 10))}


def normalize_remote_path(path: str, *, directory: bool = False, allow_root: bool = False) -> str:
    """Return a canonical absolute printer path under /local or /usb.

    Doubled slashes (the firmware lists ``/local//name.goo``) and ``.`` segments
    collapse; ``..``, control characters and backslashes are refused, as is
    anything outside the two storage roots.  ``directory=True`` keeps a
    trailing slash.  ``allow_root`` permits ``/`` itself (storage listing).
    """
    if not isinstance(path, str) or not path:
        raise PrinterError("Printer path must be a nonempty string", "invalid_path")
    if _CONTROL.search(path) or "\\" in path:
        raise PrinterError("Printer path contains control characters or backslashes", "invalid_path",
                           {"path": path})
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise PrinterError("Printer path may not contain '..'", "invalid_path", {"path": path})
    if not parts:
        if allow_root and path.strip("/") == "":
            return "/"
        raise PrinterError("Printer path must be under /local/ or /usb/", "invalid_path", {"path": path})
    if not path.startswith("/") or parts[0] not in STORAGE_ROOTS:
        raise PrinterError("Printer path must be under /local/ or /usb/", "invalid_path", {"path": path})
    text = "/" + "/".join(parts)
    if directory or path.endswith("/"):
        text += "/"
    return text


def safe_remote_name(name: str) -> str:
    """Validate a bare file name used for upload (no directories, no multipart-unsafe characters)."""
    if not isinstance(name, str) or not name.strip():
        raise PrinterError("Remote file name is empty", "invalid_filename")
    if name in (".", "..") or "/" in name or "\\" in name or _CONTROL.search(name) or '"' in name:
        raise PrinterError("Remote file name contains unsafe characters", "invalid_filename", {"name": name})
    if len(name.encode("utf-8")) > 200:
        raise PrinterError("Remote file name is too long", "invalid_filename", {"name": name[:40]})
    return name


def safe_local_name(name: Any, default: str = "download") -> str:
    """Turn a printer-supplied name into one safe local file name (never a path)."""
    text = str(name or "")
    text = _CONTROL.sub("", text)
    text = re.split(r"[\\/]", text)[-1].strip().strip(".").strip()
    text = re.sub(r'[<>:"|?*]', "_", text)
    if not text:
        text = default
    stem, dot, suffix = text.partition(".")
    if stem.lower() in _WINDOWS_RESERVED:
        text = "_" + text
    if len(text) > 150:
        base, ext = os.path.splitext(text)
        text = base[:150 - len(ext)] + ext
    return text


def safe_cache_key(value: Any) -> str:
    """A file-name-safe key for a TaskId or mainboard ID from the printer."""
    text = re.sub(r"[^A-Za-z0-9._-]", "_", str(value or ""))[:128].lstrip(".")
    if not text:
        raise PrinterError("Identifier is empty or unsafe", "invalid_identifier")
    return text


def safe_destination(directory: Path | str, name: Any, default: str = "download") -> Path:
    """``directory / sanitized name``, verified to stay inside ``directory``."""
    base = Path(directory).resolve()
    target = (base / safe_local_name(name, default)).resolve()
    if target.parent != base:
        raise PrinterError("Refusing a destination outside the target directory", "invalid_path",
                           {"name": str(name)[:80]})
    return target


def _number(value: Any, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise PrinterProtocolError(f"{name} is not numeric", value=value) from exc


def parse_file_list(entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize a Cmd 258 listing: canonical paths, placeholders and unsafe names dropped.

    Each result keeps the printer's keys and adds ``path`` (canonical),
    ``basename`` and ``is_dir``.  The empty placeholder records an absent USB
    disk produces, and names outside /local and /usb (``/local/..`` listings)
    are discarded.
    """
    out: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        raw = item.get("name")
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            is_dir = str(item.get("type")) == "0"
            path = normalize_remote_path(raw, directory=is_dir)
        except PrinterError:
            continue
        entry = dict(item)
        entry["name"] = path
        entry["path"] = path
        entry["basename"] = PurePosixPath(path.rstrip("/")).name
        entry["is_dir"] = is_dir
        out.append(entry)
    return out


def parse_storage(entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Capacity of each storage root from the Cmd 258 root listing.

    Sizes the firmware omits or sends unparseably stay ``None``: unknown free
    space and zero free space are different claims.
    """
    roots: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        total, used = entry.get("totalSize"), entry.get("usedSize")
        try:
            total_bytes, used_bytes = int(total), int(used)
        except (TypeError, ValueError):
            total_bytes = used_bytes = None
        free_bytes = percent = None
        if total_bytes is not None and used_bytes is not None and total_bytes > 0:
            free_bytes = max(0, total_bytes - used_bytes)
            percent = used_bytes * 100.0 / total_bytes
        roots.append({"name": entry.get("name"), "storage_type": entry.get("storageType"),
                      "total_bytes": total_bytes, "used_bytes": used_bytes,
                      "free_bytes": free_bytes, "percent_used": percent})
    return roots


def unique_remote_name(name: str, existing: Iterable[str]) -> str:
    """``name`` with ``-1``, ``-2`` ... before the suffix until it is not in ``existing``."""
    taken = {e.lower() for e in existing}
    if name.lower() not in taken:
        return name
    stem, ext = os.path.splitext(name)
    number = 1
    while f"{stem}-{number}{ext}".lower() in taken:
        number += 1
    return f"{stem}-{number}{ext}"


@dataclass
class UploadPlan:
    """What an upload would collide with, so a UI can ask overwrite / rename / skip."""

    remote_name: str
    directory: str
    exists: bool
    local_size: int
    remote_size: int | None
    size_matches: bool | None
    suggested_name: str
    #: "skip" when the existing file has the same size, otherwise the safe
    #: non-destructive "rename"; "overwrite" when nothing exists (the name is free).
    default_action: str

    @property
    def remote_path(self) -> str:
        return self.directory.rstrip("/") + "/" + self.remote_name


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

@dataclass
class TransferHandle:
    """A running native upload or download; ``future`` resolves with its done-event."""

    kind: str
    key: str
    future: Future
    _cancel: Callable[[], Any]
    progress: Callable[[str, int, int], None] | None = None

    def cancel(self) -> None:
        self._cancel()


class SDCPClient:
    """Event-driven SDCP client over one native ``PrinterLink``.

    Thread-safety: public methods may be called from any thread; events must be
    dispatched from exactly one place (``process_events`` on the GUI thread, or
    the adapter's pump thread).
    """

    def __init__(self, target: Discovery, *, link_factory: Callable[[str, int, int], Any] | None = None,
                 request_timeout: float = 5.0, clock: Callable[[], float] = time.monotonic,
                 ws_port: int = WEBSOCKET_PORT):
        if request_timeout <= 0:
            raise ValueError("request_timeout must be positive")
        self.target = target
        self.ws_port = ws_port
        self.request_timeout = request_timeout
        self._clock = clock
        self._link_factory = link_factory or _default_link_factory
        self.link: Any = None
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._connected = False
        self._closing = False
        self._pending: dict[str, tuple[Future, int, float]] = {}
        self._uploads: dict[str, TransferHandle] = {}
        self._downloads: dict[str, TransferHandle] = {}
        self._status: dict[str, Any] | None = None
        self._attributes: dict[str, Any] | None = None
        self._last_error: dict[str, Any] | None = None
        self._last_notice: dict[str, Any] | None = None
        self.status_generation = 0
        self.attributes_generation = 0
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._video_requested = False
        self.invalid_messages = 0

    # ----- state model -----
    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def status(self) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self._status)) if self._status is not None else None

    @property
    def attributes(self) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self._attributes)) if self._attributes is not None else None

    @property
    def last_error(self) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self._last_error)) if self._last_error else None

    @property
    def last_notice(self) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self._last_notice)) if self._last_notice else None

    def topic(self, kind: str) -> str:
        return f"sdcp/{kind}/{self.target.mainboard_id}"

    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(event)
            except Exception:  # a broken listener must not stop event dispatch
                pass

    def wait_for(self, predicate: Callable[[], bool], timeout: float, what: str) -> None:
        """Block until ``predicate()`` holds, woken by every dispatched event (no sleeping)."""
        deadline = self._clock() + timeout
        with self._cond:
            while not predicate():
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise PrinterTimeout(f"Timed out waiting for {what}")
                self._cond.wait(min(remaining, 1.0))

    # ----- lifecycle -----
    def open(self, timeout: float = 5.0) -> None:
        """Open the WebSocket.  Sends nothing."""
        if not self.target.host:
            raise PrinterError("A known printer host is required", "target_required")
        if not self.target.mainboard_id:
            raise PrinterError("Target is missing MainboardID", "target_required")
        with self._lock:
            if self._connected:
                return
            self._closing = False
        if self.link is None:
            self.link = self._link_factory(self.target.host, self.ws_port, 0)
        try:
            self.link.connect(timeout=timeout)
        except TimeoutError as exc:
            raise PrinterTimeout(f"Timed out connecting to {self.target.host}", host=self.target.host) from exc
        except (OSError, ConnectionError) as exc:
            raise PrinterDisconnected(f"Could not connect to {self.target.host}: {exc}",
                                      host=self.target.host, exception=type(exc).__name__) from exc
        with self._cond:
            self._connected = True
            self._cond.notify_all()
        self._emit({"kind": "connected", "host": self.target.host})

    def rehydrate(self, entry: str = "rehydrate") -> tuple[Future, Future]:
        """Re-read the attribute and status models: sends only Cmd 1 and Cmd 0.

        Safe at any time, including while a print runs; it changes nothing on
        the printer.  The status and attributes also arrive as pushes, which
        update the model; the futures resolve with the command acknowledgements.
        """
        attributes = self.request(CMD_ATTRIBUTES, entry=entry)
        status = self.request(CMD_STATUS, entry=entry)
        return attributes, status

    def connect(self, timeout: float = 5.0) -> tuple[Future, Future]:
        """Open the link and rehydrate.  Non-blocking after the socket is up."""
        self.open(timeout)
        return self.rehydrate("connect")

    def reconnect(self, timeout: float = 5.0) -> tuple[Future, Future]:
        """Drop the link (sending nothing) and connect again, reading state only."""
        self._drop_link(clean=True)
        self.link = None
        self.open(timeout)
        return self.rehydrate("reconnect")

    def close(self, *, release_video: bool = False, timeout: float = 1.0) -> None:
        """Close the link.  Never sends a print command.

        ``release_video`` first sends Cmd 386 Enable 0 (the only command the
        close entry point may send) so the printer's stream slot is freed.
        """
        if release_video and self._connected and self._video_requested:
            try:
                self.request(CMD_VIDEO, {"Enable": 0}, entry="close", timeout=min(2.0, self.request_timeout))
            except PrinterError:
                pass
        self._drop_link(clean=True, timeout=timeout)

    def _drop_link(self, *, clean: bool, timeout: float = 1.0) -> None:
        with self._lock:
            self._closing = True
            was_connected = self._connected
            self._connected = False
        link = self.link
        if link is not None:
            try:
                link.close(timeout=timeout)
            except Exception:
                pass
        self._fail_all(PrinterNotConnected())
        if was_connected:
            self._emit({"kind": "disconnect", "error": "closed", "code": "not_connected"})
        with self._cond:
            self._cond.notify_all()

    def _fail_all(self, error: PrinterError) -> None:
        with self._lock:
            pending, self._pending = self._pending, {}
            uploads, self._uploads = self._uploads, {}
            downloads, self._downloads = self._downloads, {}
        for future, _cmd, _deadline in pending.values():
            if not future.done():
                future.set_exception(error)
        for handle in (*uploads.values(), *downloads.values()):
            if not handle.future.done():
                handle.future.set_exception(error)

    # ----- requests -----
    def request(self, cmd: int, data: Mapping[str, Any] | None = None, *, timeout: float | None = None,
                entry: str = "user") -> Future:
        """Send one command; the future resolves to ``{"envelope","data","ack"}``.

        ``entry`` names the calling entry point and selects its allow-list.
        """
        if entry == "user":
            if cmd in MOTION_COMMANDS:
                raise PrinterError(f"Command {cmd} moves the printer; use the print-control helpers",
                                   "command_not_allowed", {"cmd": cmd, "entry": entry})
        elif entry == "motion":
            if cmd not in MOTION_COMMANDS:
                raise PrinterError(f"Command {cmd} is not a print-control command",
                                   "command_not_allowed", {"cmd": cmd, "entry": entry})
        else:
            allowed = LIFECYCLE_COMMANDS.get(entry)
            if allowed is None or cmd not in allowed:
                raise PrinterError(f"Entry point {entry!r} may not send command {cmd}",
                                   "command_not_allowed", {"cmd": cmd, "entry": entry})
        if not self._connected or self.link is None:
            raise PrinterNotConnected()
        request_id = uuid.uuid4().hex
        future: Future = Future()
        wait = self.request_timeout if timeout is None else timeout
        with self._lock:
            if len(self._pending) >= MAX_PENDING_REQUESTS:
                raise PrinterError("Too many outstanding printer requests", "overloaded")
            self._pending[request_id] = (future, cmd, self._clock() + wait)
        envelope = {
            "Id": self.target.brand_id,
            "Data": {"Cmd": cmd, "Data": dict(data or {}), "RequestID": request_id,
                     "MainboardID": self.target.mainboard_id, "TimeStamp": int(time.time()), "From": 0},
            "Topic": self.topic("request"),
        }
        try:
            self.link.send_text(json.dumps(envelope, separators=(",", ":")))
        except (OSError, ConnectionError) as exc:
            with self._lock:
                self._pending.pop(request_id, None)
            raise PrinterDisconnected(str(exc), exception=type(exc).__name__) from exc
        return future

    def next_deadline(self) -> float | None:
        """Earliest pending-request deadline (clock seconds), so a UI can arm one timer."""
        with self._lock:
            return min((d for _f, _c, d in self._pending.values()), default=None)

    def wait_timeout(self, cap: float = 0.5) -> float:
        deadline = self.next_deadline()
        if deadline is None:
            return cap
        return max(0.001, min(cap, deadline - self._clock()))

    def expire(self) -> int:
        """Fail every request past its deadline; returns how many."""
        now = self._clock()
        with self._lock:
            late = [(rid, item) for rid, item in self._pending.items() if item[2] <= now]
            for rid, _item in late:
                del self._pending[rid]
        for _rid, (future, cmd, _deadline) in late:
            if not future.done():
                future.set_exception(PrinterTimeout(f"Timed out waiting for command {cmd} response", cmd=cmd))
        return len(late)

    # ----- event dispatch -----
    def wakeup_fd(self) -> int:
        return self.link.wakeup_fd()

    def process_events(self, max_events: int = 0) -> int:
        """Drain the link's event queue (GUI thread, from a wakeup notifier)."""
        if self.link is None:
            return 0
        events = self.link.poll_events(max_events)
        for event in events:
            self.handle_event(event)
        self.expire()
        return len(events)

    def handle_event(self, event: Mapping[str, Any]) -> None:
        kind = event.get("type")
        try:
            if kind == "text":
                self._handle_text(str(event.get("text", "")), str(event.get("topic", "")))
            elif kind == "error":
                self._emit({"kind": "link_error", "message": str(event.get("message", "")),
                            "errno": event.get("errno")})
            elif kind == "closed":
                self._handle_closed(event)
            elif kind in ("upload_progress", "upload_done"):
                self._handle_transfer(event, self._uploads, "upload")
            elif kind in ("download_progress", "download_done"):
                self._handle_transfer(event, self._downloads, "download")
        finally:
            with self._cond:
                self._cond.notify_all()

    def _handle_closed(self, event: Mapping[str, Any]) -> None:
        with self._lock:
            already = not self._connected
            self._connected = False
            closing = self._closing
        reason = str(event.get("reason", "")) or str(event.get("initiator", ""))
        error = PrinterNotConnected() if closing else PrinterDisconnected(
            f"Printer connection closed ({reason})" if reason else "Printer connection closed",
            initiator=event.get("initiator"), clean=event.get("clean"))
        self._fail_all(error)
        if not already:
            self._emit({"kind": "disconnect", "error": str(error), "code": error.code,
                        "initiator": event.get("initiator")})

    def _handle_text(self, text: str, topic: str) -> None:
        if len(text) > MAX_WS_MESSAGE:
            self.invalid_messages += 1
            return
        try:
            message = json.loads(text)
        except (TypeError, ValueError):
            self.invalid_messages += 1
            self._emit({"kind": "invalid", "raw": text[:256]})
            return
        if not isinstance(message, Mapping):
            self.invalid_messages += 1
            return
        topic = str(message.get("Topic") or topic)
        kind = topic.split("/")[1] if topic.startswith("sdcp/") and topic.count("/") >= 2 else ""
        board = message.get("MainboardID")
        inner = message.get("Data")
        if board is None and isinstance(inner, Mapping):
            board = inner.get("MainboardID")
        if board and str(board) != self.target.mainboard_id:
            return  # another mainboard's message; never mix state
        if kind == "response":
            self._handle_response(message)
        elif kind == "status":
            with self._lock:
                self._status = _merge_status(self._status, message)
                self.status_generation += 1
                generation = self.status_generation
            self._emit({"kind": "status", "message": dict(message), "generation": generation})
        elif kind == "attributes":
            with self._lock:
                self._attributes = dict(message)
                self.attributes_generation += 1
                generation = self.attributes_generation
            self._emit({"kind": "attributes", "message": dict(message), "generation": generation})
        elif kind == "error":
            with self._lock:
                self._last_error = dict(message)
            self._emit({"kind": "error", "message": dict(message)})
        elif kind == "notice":
            with self._lock:
                self._last_notice = dict(message)
            self._emit({"kind": "notice", "message": dict(message)})

    def _handle_response(self, message: Mapping[str, Any]) -> None:
        data = message.get("Data")
        if not isinstance(data, Mapping):
            return
        request_id = str(data.get("RequestID", ""))
        with self._lock:
            pending = self._pending.pop(request_id, None)
        if pending is None:
            return  # a duplicate or a response that arrived after its timeout
        future, cmd, _deadline = pending
        # RequestID is the correlation key; Cmd 258 is documented with a wrong
        # echoed Cmd, so a Cmd mismatch is deliberately not an error.
        inner = data.get("Data")
        ack = inner.get("Ack") if isinstance(inner, Mapping) else None
        try:
            ack_number = _number(ack, "Ack") if ack is not None else None
        except PrinterProtocolError as exc:
            future.set_exception(exc)
            return
        future.set_result({"envelope": dict(message), "data": dict(data), "ack": ack_number, "cmd": cmd})

    def _handle_transfer(self, event: Mapping[str, Any], table: dict[str, TransferHandle], noun: str) -> None:
        key = str(event.get("uuid") if noun == "upload" else event.get("dest"))
        with self._lock:
            handle = table.get(key)
        kind = str(event.get("type"))
        if kind.endswith("progress"):
            if handle is not None and handle.progress is not None:
                if noun == "upload":
                    stage = "hash" if event.get("phase") == "hash" else "upload"
                    done, total = int(event.get("sent", 0)), int(event.get("total", 0))
                else:
                    stage, done, total = "download", int(event.get("received", 0)), max(0, int(event.get("total", 0)))
                try:
                    handle.progress(stage, done, total)
                except Exception:
                    pass
            self._emit({"kind": kind, **{k: v for k, v in event.items() if k != "type"}})
            return
        with self._lock:
            table.pop(key, None)
        if handle is not None and not handle.future.done():
            handle.future.set_result(dict(event))
        self._emit({"kind": kind, **{k: v for k, v in event.items() if k != "type"}})

    # ----- transfers -----
    def start_upload(self, local_path: Path | str, remote_name: str, *, check: bool = True,
                     chunk_size: int = CHUNK_SIZE, md5: str | None = None, offset: int = 0,
                     uuid_hex: str | None = None,
                     progress: Callable[[str, int, int], None] | None = None) -> TransferHandle:
        """Start a native HTTP upload; the handle's future resolves with ``upload_done``."""
        if not self._connected or self.link is None:
            raise PrinterNotConnected()
        remote_name = safe_remote_name(remote_name)
        if chunk_size <= 0 or chunk_size > CHUNK_SIZE:
            raise ValueError("chunk_size must be between 1 and 1 MiB")
        key = uuid_hex or uuid.uuid4().hex
        handle = TransferHandle("upload", key, Future(), lambda: self.link.cancel_upload(), progress)
        with self._lock:
            self._uploads[key] = handle
        try:
            self.link.upload(str(local_path), remote_name, md5=md5, chunk=chunk_size, check=check,
                             uuid=key, offset=offset)
        except (OSError, RuntimeError, ValueError, ConnectionError):
            with self._lock:
                self._uploads.pop(key, None)
            raise
        return handle

    def start_download(self, url_path: str, destination: Path | str, *, resume: bool = True,
                       progress: Callable[[str, int, int], None] | None = None) -> TransferHandle:
        if not self._connected or self.link is None:
            raise PrinterNotConnected()
        key = str(destination)
        handle = TransferHandle("download", key, Future(), lambda: self.link.cancel_download(), progress)
        with self._lock:
            self._downloads[key] = handle
        try:
            self.link.download(url_path, key, resume=resume)
        except (OSError, RuntimeError, ValueError, ConnectionError):
            with self._lock:
                self._downloads.pop(key, None)
            raise
        return handle

    def http_get(self, path: str, *, range: Any = None, timeout: float = 10.0,
                 max_body: int = 64 * 1024 * 1024) -> tuple[int, dict[str, str], bytes]:
        if self.link is None:
            raise PrinterNotConnected()
        return self.link.http_get(path, range=range, timeout=timeout, max_body=max_body)

    # ----- command helpers (each returns a Future of the parsed result) -----
    @staticmethod
    def _then(source: Future, convert: Callable[[dict[str, Any]], Any]) -> Future:
        out: Future = Future()

        def done(done_future: Future) -> None:
            try:
                out.set_result(convert(done_future.result()))
            except BaseException as exc:  # noqa: BLE001 - propagate any failure to the caller's future
                out.set_exception(exc)
        source.add_done_callback(done)
        return out

    def request_status(self) -> Future:
        return self.request(CMD_STATUS)

    def request_attributes(self) -> Future:
        return self.request(CMD_ATTRIBUTES)

    def list_files(self, url: str = "/local/") -> Future:
        """Future of the normalized listing (see :func:`parse_file_list`)."""
        path = normalize_remote_path(url, directory=True)
        return self._then(self.request(CMD_LIST_FILES, {"Url": path}),
                          lambda r: parse_file_list(_list_field(r, "FileList", CMD_LIST_FILES)))

    def storage(self) -> Future:
        return self._then(self.request(CMD_LIST_FILES, {"Url": "/"}),
                          lambda r: parse_storage(_list_field(r, "FileList", CMD_LIST_FILES)))

    def delete(self, files: Sequence[str] = (), folders: Sequence[str] = ()) -> Future:
        """Delete files/folders (Cmd 259).  Future of the list of paths that failed."""
        clean_files = [_deletable(p) for p in files]
        clean_folders = [_deletable(p) for p in folders]
        if not clean_files and not clean_folders:
            raise ValueError("nothing to delete")

        def convert(response: dict[str, Any]) -> list[str]:
            _ack_or_raise(response, CMD_DELETE)
            inner = response["data"].get("Data", {})
            errors = inner.get("ErrData", []) if isinstance(inner, Mapping) else []
            return [str(e) for e in errors] if isinstance(errors, list) else []
        return self._then(self.request(CMD_DELETE, {"FileList": clean_files, "FolderList": clean_folders}), convert)

    def rename(self, name: str) -> Future:
        """Change the printer's display name (Cmd 192)."""
        if not isinstance(name, str) or not name.strip() or _CONTROL.search(name) or len(name) > 64:
            raise PrinterError("Printer name must be 1-64 printable characters", "invalid_name")
        return self._then(self.request(CMD_RENAME, {"Name": name.strip()}),
                          lambda r: _ack_or_raise(r, CMD_RENAME))

    def history_ids(self) -> Future:
        def convert(response: dict[str, Any]) -> list[str]:
            _ack_or_raise(response, CMD_HISTORY_IDS)
            items = _list_field(response, "HistoryData", CMD_HISTORY_IDS)
            return [str(i) for i in items if isinstance(i, (str, int)) and str(i)]
        return self._then(self.request(CMD_HISTORY_IDS), convert)

    def history_details(self, task_ids: Sequence[str]) -> Future:
        ids = [str(i) for i in task_ids]
        if not ids or len(ids) > 10 or any(not i for i in ids):
            raise ValueError("Cmd 321 takes 1-10 nonempty task ids")

        def convert(response: dict[str, Any]) -> list[dict[str, Any]]:
            _ack_or_raise(response, CMD_HISTORY_DETAILS)
            return [dict(i) for i in _list_field(response, "HistoryDetailList", CMD_HISTORY_DETAILS)
                    if isinstance(i, Mapping)]
        return self._then(self.request(CMD_HISTORY_DETAILS, {"Id": ids}), convert)

    def set_video(self, enable: bool) -> Future:
        """Cmd 386.  Future of the RTSP URL (enable) or None (disable)."""
        def convert(response: dict[str, Any]) -> str | None:
            _ack_or_raise(response, CMD_VIDEO)
            if not enable:
                return None
            inner = response["data"].get("Data", {})
            url = inner.get("VideoUrl") if isinstance(inner, Mapping) else None
            return str(url) if url else None
        self._video_requested = self._video_requested or bool(enable)
        return self._then(self.request(CMD_VIDEO, {"Enable": 1 if enable else 0}), convert)

    def set_timelapse(self, enable: bool) -> Future:
        return self._then(self.request(CMD_TIMELAPSE, {"Enable": 1 if enable else 0}),
                          lambda r: _ack_or_raise(r, CMD_TIMELAPSE))

    def terminate_transfer(self, uuid_hex: str, filename: str) -> Future:
        return self.request(CMD_TERMINATE_TRANSFER, {"Uuid": uuid_hex, "FileName": filename})

    # print control: the only door to commands 128-131
    def start_print(self, filename: str, start_layer: int = 0) -> Future:
        if not isinstance(filename, str) or not filename or _CONTROL.search(filename):
            raise ValueError("filename must be a nonempty printable string")
        if start_layer < 0:
            raise ValueError("start_layer must be nonnegative")
        return self.request(CMD_START, {"Filename": filename, "StartLayer": start_layer}, entry="motion")

    def pause_print(self) -> Future:
        return self.request(CMD_PAUSE, {}, entry="motion")

    def resume_print(self) -> Future:
        return self.request(CMD_RESUME, {}, entry="motion")

    def stop_print(self) -> Future:
        return self.request(CMD_STOP, {}, entry="motion")


def _default_link_factory(host: str, port: int, http_port: int) -> Any:
    return _native_net().PrinterLink(host, port, http_port)


def _merge_status(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay a pushed status on the previous one so omitted keys keep their last value."""
    merged = dict(new)
    if old is None:
        return merged
    old_body, new_body = old.get("Status"), new.get("Status")
    if isinstance(old_body, Mapping) and isinstance(new_body, Mapping):
        body = {**old_body, **new_body}
        old_info, new_info = old_body.get("PrintInfo"), new_body.get("PrintInfo")
        if isinstance(old_info, Mapping) and isinstance(new_info, Mapping):
            body["PrintInfo"] = {**old_info, **new_info}
        merged["Status"] = body
    return merged


def _list_field(response: Mapping[str, Any], key: str, cmd: int) -> list[Any]:
    inner = response["data"].get("Data", {})
    value = inner.get(key, []) if isinstance(inner, Mapping) else []
    if not isinstance(value, list):
        raise PrinterProtocolError(f"{key} is not an array", cmd=cmd)
    return value


def _deletable(path: str) -> str:
    normalized = normalize_remote_path(path)
    if normalized.strip("/").count("/") < 1:
        raise PrinterError("Refusing to delete a storage root", "invalid_path", {"path": path})
    return normalized.rstrip("/")


def _ack_or_raise(result: Mapping[str, Any], cmd: int) -> int:
    ack = result.get("ack")
    if ack is None:
        raise PrinterProtocolError("Response has no Ack", cmd=cmd)
    if ack == 0:
        return ack
    if cmd == CMD_START and ack == 1:
        raise PrinterBusy(cmd=cmd, ack=ack)
    raise PrinterError(f"Printer rejected command {cmd} (Ack {ack})", "command_rejected", {"cmd": cmd, "ack": ack})


# ---------------------------------------------------------------------------
# Loopback (in-memory printer for tests and the offline demo)
# ---------------------------------------------------------------------------

class LoopbackLink:
    """In-memory stand-in for a native ``PrinterLink``.

    ``on_send(text, link)`` sees every outgoing frame and may call
    :meth:`inject`.  Uploads and downloads complete immediately against
    ``uploads`` / ``http_files``.  No socket is opened (except the optional
    wakeup pair).
    """

    def __init__(self, on_send: Callable[[str, "LoopbackLink"], None] | None = None, *, host: str = "loopback"):
        self.on_send = on_send
        self.host = host
        self.sent: list[str] = []
        self.closed = False
        self.connected = False
        self.connects = 0
        self.http_files: dict[str, bytes] = {}
        self.uploads: list[dict[str, Any]] = []
        self.upload_error: str = ""
        self._events: deque[dict[str, Any]] = deque()
        self._cond = threading.Condition()
        self._pair: tuple[socket.socket, socket.socket] | None = None

    # events
    def _push(self, event: dict[str, Any]) -> None:
        with self._cond:
            self._events.append(event)
            self._cond.notify_all()
            if self._pair is not None:
                try:
                    self._pair[1].send(b"x")
                except OSError:
                    pass

    def inject(self, message: Mapping[str, Any] | str) -> None:
        topic = ""
        if isinstance(message, Mapping):
            topic = str(message.get("Topic", ""))
            message = json.dumps(message, separators=(",", ":"))
        self._push({"type": "text", "text": message, "topic": topic})

    def wakeup_fd(self) -> int:
        with self._cond:
            if self._pair is None:
                self._pair = socket.socketpair()
                self._pair[0].setblocking(False)
                self._pair[1].setblocking(False)
                if self._events:
                    self._pair[1].send(b"x")
            return self._pair[0].fileno()

    def _drain_wakeup(self) -> None:
        if self._pair is not None and not self._events:
            try:
                while self._pair[0].recv(256):
                    pass
            except (BlockingIOError, OSError):
                pass

    def poll_events(self, max: int = 0) -> list[dict[str, Any]]:  # noqa: A002 - mirrors the native API
        with self._cond:
            out: list[dict[str, Any]] = []
            while self._events and (max <= 0 or len(out) < max):
                out.append(self._events.popleft())
            self._drain_wakeup()
            return out

    def wait_event(self, timeout: float | None = None) -> dict[str, Any] | None:
        with self._cond:
            if not self._events:
                self._cond.wait(timeout)
            if not self._events:
                return None
            event = self._events.popleft()
            self._drain_wakeup()
            return event

    # connection
    def connect(self, timeout: float = 5.0, path: str = "/websocket") -> None:
        self.connected, self.closed = True, False
        self.connects += 1

    def close(self, timeout: float = 1.0) -> None:
        if not self.connected:
            return
        self.connected, self.closed = False, True
        self._push({"type": "closed", "code": 1000, "reason": "", "clean": True, "initiator": "local"})

    def drop(self, reason: str = "connection lost") -> None:
        """Simulate the printer vanishing (remote close)."""
        self.connected = False
        self._push({"type": "error", "source": "websocket", "message": reason, "errno": 104})
        self._push({"type": "closed", "code": 1006, "reason": reason, "clean": False, "initiator": "error"})

    def send_text(self, text: str) -> None:
        if not self.connected:
            raise ConnectionError("loopback link is closed")
        self.sent.append(text)
        if self.on_send:
            self.on_send(text, self)

    # transfers
    def upload(self, local_path: str, remote_name: str, md5: str | None = None, chunk: int = CHUNK_SIZE,
               check: bool = True, uuid: str | None = None, offset: int = 0,
               path: str = UPLOAD_PATH, timeout: float = 30.0) -> str:
        uuid = uuid or "loopback-upload"
        size = Path(local_path).stat().st_size
        record = {"local_path": local_path, "remote_name": remote_name, "check": check, "size": size,
                  "uuid": uuid, "md5": md5, "chunk": chunk}
        ok = not self.upload_error
        if ok:
            self.uploads.append(record)
        self._push({"type": "upload_progress", "uuid": uuid, "phase": "send", "sent": size, "total": size})
        self._push({"type": "upload_done", "uuid": uuid, "ok": ok, "cancelled": False, "sent": size,
                    "total": size, "md5": md5 or "", "remote_name": remote_name,
                    "error": self.upload_error, "error_code": "rejected" if not ok else "",
                    "http_status": 200, "response": ""})
        return uuid

    def cancel_upload(self) -> bool:
        return False

    def download(self, url_path: str, dest: str, resume: bool = True, timeout: float = 30.0) -> None:
        body = self.http_files.get(url_path)
        if body is None:
            self._push({"type": "download_done", "url": url_path, "dest": dest, "ok": False,
                        "cancelled": False, "received": 0, "total": -1, "resumed_from": 0,
                        "http_status": 404, "error": "HTTP 404", "error_code": "http_status"})
            return
        Path(dest).write_bytes(body)
        self._push({"type": "download_progress", "url": url_path, "dest": dest,
                    "received": len(body), "total": len(body)})
        self._push({"type": "download_done", "url": url_path, "dest": dest, "ok": True,
                    "cancelled": False, "received": len(body), "total": len(body), "resumed_from": 0,
                    "http_status": 200, "error": "", "error_code": ""})

    def cancel_download(self) -> bool:
        return False

    def http_get(self, path: str, range: Any = None, timeout: float = 10.0,  # noqa: A002
                 max_body: int = 64 * 1024 * 1024) -> tuple[int, dict[str, str], bytes]:
        body = self.http_files.get(path)
        if body is None:
            return 404, {}, b""
        if range is not None:
            start, end = (range, None) if isinstance(range, int) else range
            end = len(body) - 1 if end is None else min(end, len(body) - 1)
            part = body[start:end + 1]
            return 206, {"content-range": f"bytes {start}-{end}/{len(body)}",
                         "content-length": str(len(part))}, part
        return 200, {"content-length": str(len(body))}, body

    def stats(self) -> dict[str, Any]:
        return {"messages_sent": len(self.sent)}


#: Older name for the in-memory link.
LoopbackTransport = LoopbackLink


class LoopbackPrinterSimulator:
    """Deterministic in-memory SDCP printer for GUI/CLI demos and fakes in tests.

    It never opens a socket.  The C++ simulator in ``voxelmill._native`` is the
    one used for end-to-end socket tests.
    """

    def __init__(self, *, host: str = "loopback", mainboard_id: str = "demo-mainboard"):
        self.discovery = Discovery("demo-brand", "Loopback Printer", "SDCP Demo", "voxelmill", host,
                                   mainboard_id, "V3.0.0", "demo")
        self.transport = LoopbackLink(self._on_send, host=host)
        self.machine_status = MACHINE_IDLE
        self.print_status = PRINT_IDLE
        self.filename = ""
        self.task_id = ""
        self.files: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self.timelapse = 0
        self.storage_total = 6742212608
        self.storage_used = 4303093760
        self.attributes = {
            "Name": self.discovery.name, "MachineName": self.discovery.machine_name,
            "BrandName": self.discovery.brand_name, "ProtocolVersion": "V3.0.0",
            "FirmwareVersion": "demo", "Capabilities": ["FILE_TRANSFER", "PRINT_CONTROL", "VIDEO_STREAM"],
            "CameraStatus": 1,
        }

    def _status_message(self) -> dict[str, Any]:
        return {"Status": {"CurrentStatus": self.machine_status, "PreviousStatus": 0,
                            "TimeLapseStatus": self.timelapse,
                            "PrintInfo": {"Status": self.print_status, "Filename": self.filename,
                                          "TaskId": self.task_id, "CurrentLayer": 0,
                                          "TotalLayer": 1, "ErrorNumber": 0}},
                "MainboardID": self.discovery.mainboard_id,
                "Topic": f"sdcp/status/{self.discovery.mainboard_id}"}

    def _on_send(self, raw: str, link: LoopbackLink) -> None:
        request = json.loads(raw)
        data = request["Data"]
        cmd, payload, request_id = data["Cmd"], data.get("Data", {}), data["RequestID"]
        response_data: dict[str, Any] = {"Ack": 0}
        board = self.discovery.mainboard_id
        if cmd == CMD_ATTRIBUTES:
            link.inject({"Attributes": self.attributes, "MainboardID": board,
                         "Topic": f"sdcp/attributes/{board}"})
        elif cmd == CMD_STATUS:
            link.inject(self._status_message())
        elif cmd == CMD_START:
            self.filename = str(payload.get("Filename", ""))
            self.task_id = uuid.uuid4().hex
            self.machine_status, self.print_status = MACHINE_PRINTING, PRINT_HOMING
            link.inject(self._status_message())
        elif cmd == CMD_VIDEO:
            response_data["VideoUrl"] = "rtsp://loopback/demo" if payload.get("Enable") else ""
        elif cmd == CMD_TIMELAPSE:
            self.timelapse = 1 if payload.get("Enable") else 0
            link.inject(self._status_message())
        elif cmd == CMD_RENAME:
            self.discovery = Discovery(self.discovery.brand_id, str(payload.get("Name", "")),
                                       *[getattr(self.discovery, n) for n in
                                         ("machine_name", "brand_name", "host", "mainboard_id",
                                          "protocol_version", "firmware_version")])
        elif cmd == CMD_DELETE:
            failed = []
            for name in payload.get("FileList", []):
                base = str(name).rsplit("/", 1)[-1]
                if base in self.files:
                    self.files.discard(base)
                else:
                    failed.append(name)
            if failed:
                response_data["ErrData"] = failed
        elif cmd == CMD_HISTORY_IDS:
            response_data["HistoryData"] = [h["TaskId"] for h in self.history]
        elif cmd == CMD_HISTORY_DETAILS:
            wanted = set(payload.get("Id", []))
            response_data["HistoryDetailList"] = [h for h in self.history if h["TaskId"] in wanted]
        elif cmd == CMD_LIST_FILES:
            # "/" answers storage roots with capacity; anything else lists
            # entries, with the firmware's doubled slash after the prefix.
            if str(payload.get("Url", "")) == "/":
                response_data["FileList"] = [{"name": "/local", "storageType": 0, "type": 0,
                                              "totalSize": self.storage_total,
                                              "usedSize": self.storage_used}]
            else:
                response_data["FileList"] = [{"name": f"/local//{name}", "type": 1}
                                             for name in sorted(self.files)]
        link.inject({"Data": {"Cmd": cmd, "Data": response_data, "RequestID": request_id,
                              "MainboardID": board},
                     "Topic": f"sdcp/response/{board}"})

    def link_factory(self, _host: str, _port: int, _http_port: int) -> LoopbackLink:
        return self.transport

    def make_adapter(self, **kwargs: Any) -> "SDCPPrinterAdapter":
        adapter = SDCPPrinterAdapter(self.discovery, link_factory=self.link_factory, **kwargs)
        adapter.connect()
        return adapter


# ---------------------------------------------------------------------------
# Synchronous adapter
# ---------------------------------------------------------------------------

#: Where a stored file might be served over HTTP.  The 1.4.3 firmware serves
#: time-lapse files at absolute /media/... paths but answered 404 for stored
#: slice files on every guess, so this is probed per firmware and cached.
DOWNLOAD_PATH_TEMPLATES = (
    "/local/{name}",
    "/{name}",
    "/media/mmcblk0p2/local/{name}",
    "/media/mmcblk0p3/{name}",
    "/uploadFile/{name}",
)

_UPLOAD_ERRORS = {"cancelled": "canceled", "timeout": "timeout"}


class SDCPPrinterAdapter:
    """Synchronous SDCP V3 facade over :class:`SDCPClient` with a blocking pump thread."""

    def __init__(self, target: Discovery | Mapping[str, Any] | str | None = None, *,
                 link_factory: Callable[[str, int, int], Any] | None = None,
                 request_timeout: float = 5.0, start_timeout: float = 30.0,
                 clock: Callable[[], float] = time.monotonic,
                 store: Any = None, discoverer: Callable[..., DiscoveryReport] | None = None,
                 ws_port: int = WEBSOCKET_PORT, discovery_port: int = DISCOVERY_PORT):
        if request_timeout <= 0 or start_timeout <= 0:
            raise ValueError("timeouts must be positive")
        self.target = self._coerce_target(target) if target is not None else None
        self.request_timeout = request_timeout
        self.start_timeout = start_timeout
        self._clock = clock
        self._link_factory = link_factory
        self._store = store
        self.ws_port = ws_port
        self.discovery_port = discovery_port
        self._discoverer = discoverer or discover_report
        self._client: SDCPClient | None = None
        self._pump: threading.Thread | None = None
        self._stop = threading.Event()
        self._events: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        self._upload_state: dict[str, Any] | None = None
        self._uncertain_start: dict[str, Any] | None = None
        self._download_cache: dict[str, dict[str, Any]] = {}
        self._state_lock = threading.RLock()

    @staticmethod
    def _coerce_target(target: Discovery | Mapping[str, Any] | str) -> Discovery:
        if isinstance(target, Discovery):
            return target
        if isinstance(target, str):
            return Discovery("", target, target, "", target, "")
        if isinstance(target, Mapping):
            if "Data" in target:
                return Discovery.from_message(target)
            return Discovery(
                str(target.get("Id", target.get("brand_id", ""))),
                str(target.get("Name", target.get("name", "Printer"))),
                str(target.get("MachineName", target.get("machine_name", ""))),
                str(target.get("BrandName", target.get("brand_name", ""))),
                str(target.get("MainboardIP", target.get("host", ""))),
                str(target.get("MainboardID", target.get("mainboard_id", ""))),
                str(target.get("ProtocolVersion", target.get("protocol_version", ""))),
                str(target.get("FirmwareVersion", target.get("firmware_version", ""))),
            )
        raise TypeError("target must be Discovery, mapping, host string, or None")

    # ----- state -----
    @property
    def client(self) -> SDCPClient | None:
        return self._client

    def attach(self, client: SDCPClient) -> None:
        """Use a client someone else owns and pumps (the printer window's session).

        The adapter's blocking helpers then wait on that client's events, so
        call them from worker threads only, and never close this adapter: that
        would close the shared client.
        """
        self._client = client

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.connected

    @property
    def attributes(self) -> dict[str, Any] | None:
        return self._client.attributes if self._client else None

    @property
    def last_error(self) -> dict[str, Any] | None:
        return self._client.last_error if self._client else None

    @property
    def last_notice(self) -> dict[str, Any] | None:
        return self._client.last_notice if self._client else None

    @property
    def upload_state(self) -> dict[str, Any] | None:
        """Process-local upload checkpoint, suitable for displaying recovery state."""
        with self._state_lock:
            return json.loads(json.dumps(self._upload_state)) if self._upload_state else None

    def _require_connected(self) -> SDCPClient:
        if self._client is None or not self._client.connected:
            raise PrinterNotConnected()
        return self._client

    def _on_client_event(self, event: dict[str, Any]) -> None:
        if event.get("kind") in ("upload_progress", "download_progress"):
            return  # transfer progress goes to the caller's callback, not the event queue
        try:
            self._events.put_nowait(event)
        except queue.Full:
            try:
                self._events.get_nowait()
                self._events.put_nowait(event)
            except (queue.Empty, queue.Full):
                pass

    def poll_event(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Next pushed event (status, attributes, error, notice, disconnect), blocking up to ``timeout``."""
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty:
            return None

    # ----- connection -----
    def resolve_target(self) -> Discovery:
        """Make sure the target has a MainboardID, learning it by unicast discovery if needed."""
        if self.target is None or not self.target.host:
            raise PrinterError("A known printer target is required", "target_required")
        if self.target.mainboard_id:
            return self.target
        host = self.target.host
        report = self._discoverer(hosts=[host], broadcast=False, timeout=max(1.5, self.request_timeout / 2),
                                  retries=3, interval=0.3, port=self.discovery_port)
        for found in report.printers:
            if found.host == host or found.advertised_host == host:
                self.target = found
                return found
        raise PrinterError(f"{host} did not answer discovery, so its MainboardID is unknown. "
                           + report.explain(), "discovery_failed", report.to_dict())

    def connect(self, target: Discovery | Mapping[str, Any] | str | None = None) -> dict[str, Any]:
        """Connect and read state (Cmd 1, Cmd 0 only; never a print command).

        A host without a MainboardID first runs a unicast discovery to learn it.
        """
        if self.connected:
            return self.attributes or {}
        if target is not None:
            self.target = self._coerce_target(target)
        resolved = self.resolve_target()
        client = SDCPClient(resolved, link_factory=self._link_factory, request_timeout=self.request_timeout,
                            clock=self._clock, ws_port=self.ws_port)
        client.add_listener(self._on_client_event)
        self._client = client
        try:
            client.open(timeout=self.request_timeout)
            self._start_pump(client)
            attributes, status = client.rehydrate("connect")
            self._result(attributes, self.request_timeout)
            self._result(status, self.request_timeout)
            client.wait_for(lambda: client.attributes_generation > 0, self.request_timeout, "attribute message")
            client.wait_for(lambda: client.status_generation > 0, self.request_timeout, "status message")
        except BaseException:
            self.close()
            raise
        return self.attributes or {}

    def _start_pump(self, client: SDCPClient) -> None:
        self._stop.clear()
        self._pump = threading.Thread(target=self._pump_loop, args=(client,), name="sdcp-pump", daemon=True)
        self._pump.start()

    def _pump_loop(self, client: SDCPClient) -> None:
        link = client.link
        while not self._stop.is_set():
            event = link.wait_event(client.wait_timeout(0.5))
            if event is not None:
                client.handle_event(event)
                for extra in link.poll_events(0):
                    client.handle_event(extra)
            client.expire()
            if not client.connected and event is not None and event.get("type") == "closed":
                break

    def close(self, *, release_video: bool = False) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        client.close(release_video=release_video)
        self._stop.set()
        pump, self._pump = self._pump, None
        if pump is not None and pump is not threading.current_thread():
            pump.join(timeout=2.0)

    def reconnect(self) -> dict[str, Any]:
        """Close and open again; only re-reads state (Cmd 1, Cmd 0), never touches a running job."""
        client = self._require_client_object()
        self._stop.set()
        pump, self._pump = self._pump, None
        client._drop_link(clean=True)
        if pump is not None and pump is not threading.current_thread():
            pump.join(timeout=2.0)
        client.link = None
        client.open(timeout=self.request_timeout)
        self._start_pump(client)
        generation = client.status_generation
        attributes, status = client.rehydrate("reconnect")
        self._result(attributes, self.request_timeout)
        self._result(status, self.request_timeout)
        client.wait_for(lambda: client.status_generation > generation, self.request_timeout, "status message")
        return self.attributes or {}

    def _require_client_object(self) -> SDCPClient:
        if self._client is None:
            raise PrinterNotConnected()
        return self._client

    # ----- plumbing -----
    def _result(self, future: Future, timeout: float | None = None) -> Any:
        wait = (self.request_timeout if timeout is None else timeout) + 2.0
        try:
            return future.result(timeout=wait)
        except _FutureTimeout as exc:  # the pump's expire() normally fires first
            raise PrinterTimeout("Timed out waiting for the printer") from exc

    def _command(self, cmd: int, payload: Mapping[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        client = self._require_connected()
        entry = "motion" if cmd in MOTION_COMMANDS else "user"
        return self._result(client.request(cmd, payload, timeout=timeout, entry=entry), timeout)

    @staticmethod
    def _ack_or_raise(result: Mapping[str, Any], *, cmd: int) -> int:
        return _ack_or_raise(result, cmd)

    def _wait_for(self, predicate: Callable[[], bool], timeout: float, what: str) -> None:
        self._require_connected().wait_for(predicate, timeout, what)

    def status(self, *, refresh: bool = True) -> dict[str, Any]:
        client = self._require_connected()
        if refresh:
            generation = client.status_generation
            self._result(client.request_status())
            client.wait_for(lambda: client.status_generation > generation, self.request_timeout,
                            "fresh status message")
        return client.status or {}

    def request_attributes(self) -> dict[str, Any]:
        client = self._require_connected()
        generation = client.attributes_generation
        self._result(client.request_attributes())
        client.wait_for(lambda: client.attributes_generation > generation, self.request_timeout,
                        "fresh attribute message")
        return client.attributes or {}

    def _require_capability(self, capability: str) -> None:
        attrs = self.attributes
        if attrs is None:
            attrs = self.request_attributes()
        data = attrs.get("Attributes", {}) if isinstance(attrs, Mapping) else {}
        capabilities = data.get("Capabilities") if isinstance(data, Mapping) else None
        if not isinstance(capabilities, list):
            raise PrinterProtocolError("Attributes.Capabilities is missing or not an array")
        if capability not in capabilities:
            raise PrinterError(f"Printer does not advertise {capability}", "unsupported", {"capability": capability})

    def _machine_statuses(self, status: Mapping[str, Any] | None = None) -> set[int]:
        if status is None:
            status = self._client.status if self._client else None
        body = status.get("Status", {}) if isinstance(status, Mapping) else {}
        raw = body.get("CurrentStatus", []) if isinstance(body, Mapping) else []
        values = raw if isinstance(raw, list) else [raw]
        return {_number(item, "CurrentStatus") for item in values}

    # ----- files -----
    def list_files(self, url: str = "/local/") -> list[dict[str, Any]]:
        """The printer's file list (Cmd 258), normalized; see :func:`parse_file_list`."""
        self._require_capability("FILE_TRANSFER")
        client = self._require_connected()
        return self._result(client.list_files(url))

    def storage(self) -> list[dict[str, Any]]:
        """Storage roots with capacity, from the Cmd 258 root listing."""
        self._require_capability("FILE_TRANSFER")
        return self._result(self._require_connected().storage())

    def delete(self, paths: str | Sequence[str]) -> list[str]:
        """Delete stored files (Cmd 259).  Raises if the printer reports any failure."""
        self._require_capability("FILE_TRANSFER")
        names = [paths] if isinstance(paths, str) else list(paths)
        failed = self._result(self._require_connected().delete(files=names))
        if failed:
            raise PrinterError(f"The printer could not delete: {', '.join(failed)}", "delete_failed",
                               {"failed": failed})
        return [normalize_remote_path(p) for p in names]

    def rename(self, name: str) -> None:
        """Change the printer's display name (Cmd 192)."""
        self._result(self._require_connected().rename(name))
        if self.target is not None:
            self.target = Discovery(self.target.brand_id, name.strip(), *[
                getattr(self.target, n) for n in ("machine_name", "brand_name", "host", "mainboard_id",
                                                  "protocol_version", "firmware_version", "advertised_host")])

    def set_video(self, enable: bool) -> str | None:
        """Turn the camera stream on (returns the RTSP URL) or off (frees the stream slot)."""
        self._require_capability("VIDEO_STREAM")
        return self._result(self._require_connected().set_video(enable))

    def camera(self, enable: bool = True) -> str | None:
        return self.set_video(enable)

    def set_timelapse(self, enable: bool) -> None:
        self._result(self._require_connected().set_timelapse(enable))

    def plan_upload(self, path: Path | str, remote_name: str | None = None, *,
                    directory: str = "/local") -> UploadPlan:
        """Check for a same-named file so a UI can offer overwrite, rename or skip.

        The file list carries no sizes, so the remote size is learned only when
        file download is supported (a one-byte ranged GET reads the total);
        otherwise ``size_matches`` is ``None`` and the default is the
        non-destructive "rename".
        """
        file_path = Path(path)
        if not file_path.is_file():
            raise PrinterError(f"File does not exist: {file_path}", "file_not_found")
        name = safe_remote_name(remote_name or self._safe_filename(file_path))
        folder = normalize_remote_path(directory, directory=True)
        listing = self.list_files(folder)
        names = [e["basename"] for e in listing if not e["is_dir"]]
        exists = name.lower() in {n.lower() for n in names}
        local_size = file_path.stat().st_size
        remote_size = matches = None
        if exists:
            remote_size = self._remote_size(folder.rstrip("/") + "/" + next(
                n for n in names if n.lower() == name.lower()))
            matches = None if remote_size is None else remote_size == local_size
        suggested = unique_remote_name(name, names)
        action = "overwrite" if not exists else ("skip" if matches else "rename")
        return UploadPlan(name, folder, exists, local_size, remote_size, matches, suggested, action)

    def _remote_size(self, remote_path: str) -> int | None:
        if self.download_supported() is not True:
            return None
        probe = self._download_probe(refresh=False) or {}
        try:
            status, headers, _body = self._require_connected().http_get(
                _download_target(probe["template"], remote_path), range=(0, 0), timeout=5.0, max_body=1 << 20)
        except (OSError, ConnectionError, TimeoutError):
            return None
        if status == 206:
            total = headers.get("content-range", "").rpartition("/")[2]
            return int(total) if total.isdigit() else None
        if status == 200 and headers.get("content-length", "").isdigit():
            return int(headers["content-length"])
        return None

    @staticmethod
    def _safe_filename(path: Path) -> str:
        filename = path.name
        if not filename or filename in (".", "..") or filename != str(path).split("/")[-1]:
            raise PrinterError("Upload path must end in a filename", "invalid_filename")
        return safe_remote_name(filename)

    def upload(self, path: Path, cancel: Any = None, progress: Callable[[str, int, int], None] | None = None,
               *, check: bool = True, chunk_size: int = CHUNK_SIZE, remote_name: str | None = None,
               on_conflict: str = "error", directory: str = "/local") -> str:
        """Upload a file over HTTP (native, chunked, MD5 checked) and return its remote name.

        ``on_conflict`` decides what happens when the name exists: ``"error"``
        (the default, raise), ``"overwrite"``, ``"rename"`` (pick a free name)
        or ``"skip"`` (return the name without sending anything).  ``check=True``
        asks the printer to verify the MD5 after receiving.
        """
        if on_conflict not in ("error", "overwrite", "rename", "skip"):
            raise ValueError("on_conflict must be error, overwrite, rename or skip")
        self._require_capability("FILE_TRANSFER")
        client = self._require_connected()
        current = self.status(refresh=True)
        if self._machine_statuses(current) & {MACHINE_PRINTING, MACHINE_FILE_TRANSFERRING}:
            raise PrinterBusy("Cannot upload while printer is busy", statuses=sorted(self._machine_statuses(current)))
        file_path = Path(path)
        if not file_path.is_file():
            raise PrinterError(f"File does not exist: {file_path}", "file_not_found")
        name = safe_remote_name(remote_name or self._safe_filename(file_path))
        plan = self.plan_upload(file_path, name, directory=directory)
        if plan.exists:
            if on_conflict == "error":
                raise PrinterError(f"{name} already exists on the printer", "name_exists",
                                   {"name": name, "size_matches": plan.size_matches})
            if on_conflict == "skip":
                return name
            if on_conflict == "rename":
                name = plan.suggested_name
        if cancel is not None:
            cancel.check()
        total = file_path.stat().st_size
        upload_uuid = uuid.uuid4().hex
        with self._state_lock:
            self._upload_state = {"uuid": upload_uuid, "filename": name, "offset": 0, "total_size": total}

        def relay(stage: str, done: int, count: int) -> None:
            if stage == "upload" and self._upload_state is not None:
                self._upload_state["offset"] = done
            if progress:
                progress(stage, done, count)
        seen = {"transferring": False}

        def watch(event: Mapping[str, Any]) -> None:
            if event.get("kind") == "status" and MACHINE_FILE_TRANSFERRING in self._machine_statuses():
                seen["transferring"] = True
        client.add_listener(watch)
        try:
            handle = client.start_upload(file_path, name, check=check, chunk_size=chunk_size,
                                         uuid_hex=upload_uuid, progress=relay)
            done = self._await_transfer(handle, cancel)
            if not done.get("ok"):
                self._raise_transfer_failure(done, "upload")
            if progress:
                progress("processing", total, total)
            self._await_upload_settled(client, seen)
        finally:
            client.remove_listener(watch)
        with self._state_lock:
            self._upload_state = None
        return name

    def _await_upload_settled(self, client: SDCPClient, seen: Mapping[str, bool]) -> None:
        """Wait, on status pushes, until the printer has finished taking the file.

        The Mars 5 Ultra (V1.4.3) reports CurrentStatus [2] (file transferring)
        for about 10 s after the last HTTP chunk of even a small file, and
        refuses a start, a delete or another upload meanwhile. The [2] push can
        arrive just after the HTTP reply, so allow a short grace for it first.
        """
        def transferring() -> bool:
            return MACHINE_FILE_TRANSFERRING in self._machine_statuses()
        try:
            client.wait_for(lambda: seen["transferring"] or transferring(), UPLOAD_SETTLE_GRACE_S,
                            "the printer to start processing the upload")
        except PrinterTimeout:
            return  # never entered the transferring state: nothing to wait for
        client.wait_for(lambda: not transferring(), UPLOAD_SETTLE_TIMEOUT_S,
                        "the printer to finish processing the upload")

    def _await_transfer(self, handle: TransferHandle, cancel: Any) -> dict[str, Any]:
        # A cancel token is not event driven, so wait in short slices only
        # while one is given; otherwise block on the future.
        cancelled = False
        while True:
            try:
                return handle.future.result(timeout=0.25 if cancel is not None else None)
            except _FutureTimeout:
                if cancel is not None and not cancelled:
                    try:
                        cancel.check()
                    except Canceled:
                        cancelled = True
                        handle.cancel()

    @staticmethod
    def _raise_transfer_failure(done: Mapping[str, Any], noun: str) -> None:
        code = str(done.get("error_code", ""))
        if done.get("cancelled") or code == "cancelled":
            raise Canceled()
        if code == "timeout":
            raise PrinterTimeout(f"{noun.capitalize()} timed out", error=str(done.get("error", "")))
        raise PrinterError(f"{noun.capitalize()} failed: {done.get('error') or code or 'unknown error'}",
                           f"{noun}_failed", {"error_code": code, "http_status": done.get("http_status"),
                                              "response": str(done.get("response", ""))[:300]})

    def abort_upload(self) -> int:
        """Ask the printer to terminate the current upload, if one is tracked."""
        self._require_capability("FILE_TRANSFER")
        state = self.upload_state
        client = self._require_connected()
        if not state:
            return 1  # SDCP NOT_TRANSFER; harmless local no-op.
        client.link.cancel_upload()
        result = self._result(client.terminate_transfer(state["uuid"], state["filename"]))
        ack = result.get("ack")
        if ack is None:
            raise PrinterProtocolError("Terminate-transfer response has no Ack")
        if ack in (0, 1, 3):
            with self._state_lock:
                self._upload_state = None
            return ack
        raise PrinterError(f"Printer rejected upload termination (Ack {ack})", "upload_abort_failed", {"ack": ack})

    # ----- downloads -----
    def _firmware(self) -> str:
        attrs = (self.attributes or {}).get("Attributes", {})
        value = attrs.get("FirmwareVersion") if isinstance(attrs, Mapping) else None
        return str(value or (self.target.firmware_version if self.target else "") or "")

    def _download_probe(self, *, refresh: bool) -> dict[str, Any] | None:
        firmware = self._firmware()
        if not firmware:
            return None
        cached = self._download_cache.get(firmware)
        if cached is None and self._store is not None and self.target is not None and not refresh:
            cached = self._store.download_probe(self.target.mainboard_id, firmware)
            if cached is not None:
                self._download_cache[firmware] = cached
        return None if refresh else cached

    def download_supported(self, *, refresh: bool = False) -> bool | None:
        """Whether the firmware serves stored files over HTTP.  ``None`` if it cannot be decided yet.

        The answer is cached per firmware version (in memory and, with a store,
        on disk), so one ranged GET per candidate path is sent at most once per
        firmware.  The UI should hide Download when this is ``False``.
        """
        cached = self._download_probe(refresh=refresh)
        if cached is not None:
            return bool(cached.get("supported"))
        firmware = self._firmware()
        client = self._require_connected()
        names = [e for e in self.list_files("/local/") if not e["is_dir"]]
        if not names or not firmware:
            return None  # nothing to test with; do not cache a guess
        sample = names[0]["path"]
        template = None
        for candidate in DOWNLOAD_PATH_TEMPLATES:
            try:
                status, _headers, _body = client.http_get(_download_target(candidate, sample),
                                                          range=(0, 0), timeout=5.0, max_body=1 << 20)
            except (OSError, ConnectionError, TimeoutError):
                return None  # a transport problem says nothing about support
            except Exception:  # native ProtocolError and friends
                return None
            if status in (200, 206):
                template = candidate
                break
        result = {"firmware": firmware, "supported": template is not None, "template": template}
        self._download_cache[firmware] = result
        if self._store is not None and self.target is not None:
            self._store.set_download_probe(self.target.mainboard_id, result)
        return result["supported"]

    def download_file(self, remote_path: str, destination: Path | str, *, cancel: Any = None,
                      progress: Callable[[str, int, int], None] | None = None) -> Path:
        """Download a stored file (only when :meth:`download_supported` is True).

        ``destination`` may be a directory (the name is then taken from the
        printer's path and sanitized) or a file path.
        """
        path = normalize_remote_path(remote_path)
        if self.download_supported() is not True:
            raise PrinterError("This firmware does not serve stored files for download", "download_unsupported")
        probe = self._download_probe(refresh=False) or {}
        dest = Path(destination)
        if dest.is_dir():
            dest = safe_destination(dest, PurePosixPath(path).name)
        return self._download_to(_download_target(probe["template"], path), dest, cancel, progress)

    def _download_url(self, value: str) -> str:
        """Reduce a printer-supplied URL to a safe path on the printer itself."""
        if not isinstance(value, str) or not value.strip():
            raise PrinterError("Download URL is missing", "download_url")
        text = value.strip()
        parsed = urlparse(text)
        if parsed.scheme:
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise PrinterError("Printer supplied an unsupported download URL", "download_url",
                                   {"url": value, "scheme": parsed.scheme})
            assert self.target is not None
            if parsed.hostname not in {self.target.host, self.target.advertised_host}:
                raise PrinterError("Download URL points at a different host", "download_url", {"url": value})
            text = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        if not text.startswith("/") or ".." in text.split("?")[0].split("/") or _CONTROL.search(text):
            raise PrinterError("Download URL is not a safe printer path", "download_url", {"url": value})
        return text

    def download(self, url: str, destination: Path, *, cancel: Any = None,
                 progress: Callable[[str, int, int], None] | None = None) -> Path:
        """Download a printer-provided history asset (time-lapse, thumbnail) with Range resume."""
        self._require_connected()
        target = Path(destination)
        if not target.name:
            raise ValueError("destination must name a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        return self._download_to(self._download_url(url), target, cancel, progress)

    def _download_to(self, url_path: str, target: Path, cancel: Any,
                     progress: Callable[[str, int, int], None] | None) -> Path:
        client = self._require_connected()
        target.parent.mkdir(parents=True, exist_ok=True)
        handle = client.start_download(url_path, target, progress=progress)
        done = self._await_transfer(handle, cancel)
        if not done.get("ok"):
            self._raise_transfer_failure(done, "download")
        return target

    def download_timelapse(self, task: Mapping[str, Any], destination: Path, **kwargs: Any) -> Path:
        """Download a task's completed time-lapse video."""
        status = task.get("TimeLapseVideoStatus")
        try:
            available = int(status) == 1
        except (TypeError, ValueError):
            available = False
        if not available:
            raise PrinterError("Time-lapse video is not available", "timelapse_unavailable",
                               {"status": status, "task_id": task.get("TaskId")})
        return self.download(str(task.get("TimeLapseVideoUrl", "")), destination, **kwargs)

    def fetch_thumbnail(self, task: Mapping[str, Any]) -> Path | None:
        """The task's thumbnail from the on-disk cache, downloading it once if needed (needs a store)."""
        url = task.get("Thumbnail")
        if not url or self._store is None or self.target is None or not task.get("TaskId"):
            return None
        cached = self._store.thumbnail_path(self.target.mainboard_id, str(task["TaskId"]))
        if cached.is_file():
            return cached
        try:
            status, _headers, body = self._require_connected().http_get(self._download_url(str(url)),
                                                                         timeout=10.0, max_body=4 << 20)
        except (PrinterError, OSError, ConnectionError, TimeoutError):
            return None
        if status != 200 or not body:
            return None
        return self._store.write_thumbnail(self.target.mainboard_id, str(task["TaskId"]), body)

    # ----- history -----
    def history_ids(self) -> list[str]:
        return self._result(self._require_connected().history_ids())

    def history(self, task_ids: list[str] | tuple[str, ...] | None = None, *, batch_size: int = 10,
                use_cache: bool = True) -> list[dict[str, Any]]:
        """Print-history details; with a store, only tasks not yet cached are fetched (Cmd 321)."""
        ids = self.history_ids() if task_ids is None else [str(item) for item in task_ids]
        if not ids:
            return []
        if any(not item for item in ids):
            raise ValueError("task IDs must be nonempty")
        if batch_size < 1 or batch_size > 10:
            raise ValueError("batch_size must be between 1 and 10")
        client = self._require_connected()
        cache = self._store if (use_cache and self._store is not None and self.target is not None) else None
        found: dict[str, dict[str, Any]] = {}
        todo: list[str] = []
        for task_id in ids:
            record = cache.load_task(self.target.mainboard_id, task_id) if cache else None
            if record is not None:
                found[task_id] = record
            else:
                todo.append(task_id)
        extras: list[dict[str, Any]] = []
        for offset in range(0, len(todo), batch_size):
            for record in self._result(client.history_details(todo[offset:offset + batch_size])):
                tid = str(record.get("TaskId", ""))
                if tid:
                    found[tid] = record
                    if cache and _task_is_final(record):
                        cache.save_task(self.target.mainboard_id, tid, record)
                else:
                    extras.append(record)  # keep id-less records for inspection
        ordered = [found[i] for i in ids if i in found]
        return ordered + extras

    # ----- telemetry -----
    def information(self, *, refresh: bool = True) -> dict[str, Any]:
        """Normalized read-only telemetry without inventing health claims."""
        status = self.status(refresh=refresh)
        attributes = self.request_attributes() if refresh else (self.attributes or {})
        body = status.get("Status", {}) if isinstance(status, Mapping) else {}
        attrs = attributes.get("Attributes", {}) if isinstance(attributes, Mapping) else {}
        body = body if isinstance(body, Mapping) else {}
        attrs = attrs if isinstance(attrs, Mapping) else {}
        devices = attrs.get("DevicesStatus", {})
        devices = devices if isinstance(devices, Mapping) else {}
        used, maximum = body.get("ReleaseFilm"), attrs.get("ReleaseFilmMax")
        try:
            remaining = max(0, int(maximum) - int(used)) if int(maximum) > 0 else None
            percent = float(used) * 100.0 / float(maximum) if float(maximum) > 0 else None
        except (TypeError, ValueError, ZeroDivisionError):
            remaining = percent = None
        return {
            "target": self.target.to_dict() if self.target else None,
            "status": dict(body), "attributes": dict(attrs),
            "release_film": {
                "uses": used, "rated_max": maximum, "remaining_uses": remaining,
                "percent_of_rated_max": percent,
                "device_state": devices.get("RelaseFilmState"),
                "assessment": "telemetry_only",
            },
        }

    # ----- print control -----
    def _start_matches(self, remote_id: str, previous_info: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
        body = current.get("Status", {})
        if not isinstance(body, Mapping) or MACHINE_PRINTING not in self._machine_statuses(current):
            return False
        info = body.get("PrintInfo", {})
        if not isinstance(info, Mapping) or _number(info.get("Status", -1), "PrintInfo.Status") not in {
                PRINT_HOMING, PRINT_DROPPING, PRINT_EXPOSURING, PRINT_LIFTING}:
            return False
        expected_name = Path(remote_id).name
        filename = info.get("Filename")
        if filename is not None and str(filename) and Path(str(filename)).name != expected_name:
            return False
        old_task, new_task = previous_info.get("TaskId"), info.get("TaskId")
        if old_task and new_task:
            return str(old_task) != str(new_task)
        if filename is not None and str(filename):
            return Path(str(filename)).name == expected_name
        # A device that omits both identity fields cannot safely confirm a
        # newly accepted start; keep it ambiguous rather than guessing.
        return bool(new_task)

    def _reconcile_uncertain_start(self) -> bool | None:
        pending = self._uncertain_start
        if pending is None:
            return None
        try:
            current = self.status(refresh=True)
        except (PrinterTimeout, PrinterNotConnected, PrinterDisconnected) as exc:
            raise PrinterError("Previous start outcome is still uncertain; status refresh failed",
                               "uncertain_start", {"remote_id": pending["remote_id"], "cause": str(exc)}) from exc
        if self._start_matches(pending["remote_id"], pending.get("previous_info", {}), current):
            self._uncertain_start = None
            return True
        statuses = self._machine_statuses(current)
        if statuses & {MACHINE_PRINTING, MACHINE_FILE_TRANSFERRING}:
            raise PrinterBusy("Previous start outcome is unresolved", remote_id=pending["remote_id"],
                              statuses=sorted(statuses))
        if statuses == {MACHINE_IDLE} or not statuses:
            self._uncertain_start = None
            return False
        raise PrinterError("Previous start outcome is unresolved", "uncertain_start",
                           {"remote_id": pending["remote_id"], "statuses": sorted(statuses)})

    def reconcile_start(self) -> bool | None:
        """Reconcile an accepted-but-unconfirmed start without issuing Cmd 128.

        ``True`` when the requested task is live, ``False`` when the printer is
        idle and a retry is safe, ``None`` when no start is pending.  Raises
        while the printer's state remains ambiguous.
        """
        return self._reconcile_uncertain_start()

    def start(self, remote_id: str, *, wait: bool = True, start_layer: int = 0) -> None:
        """Start a print (Cmd 128).  This moves the printer; callers must have confirmation."""
        if not isinstance(remote_id, str) or not remote_id:
            raise ValueError("remote_id must be a nonempty filename")
        if start_layer < 0:
            raise ValueError("start_layer must be nonnegative")
        self._require_capability("PRINT_CONTROL")
        client = self._require_connected()
        reconciled = self._reconcile_uncertain_start()
        if reconciled:
            return
        current = self.status(refresh=True)
        current_statuses = self._machine_statuses(current)
        if current_statuses & {MACHINE_PRINTING, MACHINE_FILE_TRANSFERRING}:
            raise PrinterBusy("Cannot start while printer is busy", statuses=sorted(current_statuses))
        previous_info = current.get("Status", {}).get("PrintInfo", {}) if isinstance(current.get("Status"), Mapping) else {}
        self._uncertain_start = {"remote_id": remote_id,
                                 "previous_info": dict(previous_info) if isinstance(previous_info, Mapping) else {},
                                 "issued_at": self._clock()}
        generation = client.status_generation
        try:
            result = self._result(client.start_print(remote_id, start_layer))
        except (PrinterTimeout, PrinterNotConnected, PrinterDisconnected) as exc:
            raise PrinterTimeout("Start outcome is uncertain; refresh status before retrying",
                                 remote_id=remote_id, uncertain=True) from exc
        try:
            _ack_or_raise(result, CMD_START)
        except PrinterError:
            self._uncertain_start = None
            raise
        if not wait:
            return
        previous = dict(self._uncertain_start["previous_info"])

        def started() -> bool:
            status = client.status
            return (client.status_generation > generation and status is not None
                    and self._start_matches(remote_id, previous, status))
        try:
            client.wait_for(started, self.start_timeout, "the print to start")
        except PrinterTimeout as late:
            # One forced refresh before declaring an accepted start ambiguous.
            try:
                self.status(refresh=True)
            except (PrinterTimeout, PrinterNotConnected, PrinterDisconnected) as error:
                raise PrinterTimeout("Start was acknowledged but could not be reconciled",
                                     remote_id=remote_id, uncertain=True) from error
            status = client.status
            if not (status is not None and self._start_matches(remote_id, previous, status)):
                raise PrinterTimeout("Start was acknowledged but printing did not begin",
                                     remote_id=remote_id, uncertain=True) from late
        self._uncertain_start = None

    def _control(self, send: Callable[[SDCPClient], Future], cmd: int) -> None:
        self._require_capability("PRINT_CONTROL")
        result = self._result(send(self._require_connected()))
        _ack_or_raise(result, cmd)

    def pause(self) -> None:
        self._control(lambda c: c.pause_print(), CMD_PAUSE)

    def resume(self) -> None:
        self._control(lambda c: c.resume_print(), CMD_RESUME)

    def cancel(self) -> None:
        """Stop the running print (Cmd 130)."""
        self._control(lambda c: c.stop_print(), CMD_STOP)

    stop = cancel


def _task_is_final(record: Mapping[str, Any]) -> bool:
    """Only tasks whose details can no longer change are cached forever."""
    return str(record.get("TimeLapseVideoStatus", "0")) != "3" and "EndTime" in record


def _download_target(template: str, remote_path: str) -> str:
    name = remote_path.split("/", 2)[2] if remote_path.count("/") >= 2 else remote_path.lstrip("/")
    return quote(template.format(name=name), safe="/")


def create_loopback_adapter(**kwargs: Any) -> tuple[SDCPPrinterAdapter, LoopbackPrinterSimulator]:
    """Create and connect a no-network demo adapter and its simulator."""
    simulator = LoopbackPrinterSimulator()
    adapter = simulator.make_adapter(**kwargs)
    return adapter, simulator


# Name used by integrations that prefer the protocol acronym in the class name.
PrinterAdapter = SDCPPrinterAdapter
