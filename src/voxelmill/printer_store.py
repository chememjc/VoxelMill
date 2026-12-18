"""Saved printers and a per-printer cache for print history and thumbnails.

``printers.json`` lives in the per-user config directory (the same root as
profiles and presets, see :func:`voxelmill.profiles.user_config_root`).  The
cache lives under ``$XDG_CACHE_HOME/voxelmill/printers/<mainboard id>/`` (or
``~/.cache``).  Every write is atomic (temporary file, then rename), and a
damaged ``printers.json`` is set aside rather than crashing the application.
Everything read from the printer (task ids, names) is sanitized before it
becomes part of a file name.
"""
from __future__ import annotations

import builtins
import json
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Iterable

from .printer import Discovery, safe_cache_key
from .profiles import user_config_root

STORE_VERSION = 1


@dataclass
class SavedPrinter:
    name: str
    host: str
    mainboard_id: str
    machine: str = ""
    firmware: str = ""
    last_seen: float = 0.0
    default: bool = False
    #: Result of the per-firmware file-download probe:
    #: {"firmware", "supported", "template"}.
    download_probe: dict[str, Any] = field(default_factory=dict)

    def to_discovery(self) -> Discovery:
        return Discovery("", self.name, self.machine, "", self.host, self.mainboard_id,
                         "", self.firmware)


def default_config_path() -> Path:
    return user_config_root() / "printers.json"


def default_cache_root() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or ""
    root = Path(base) if base.strip() else Path.home() / ".cache"
    return root / "voxelmill" / "printers"


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


class PrinterStore:
    """The saved-printer list plus the history/thumbnail cache."""

    def __init__(self, config_path: Path | str | None = None, cache_root: Path | str | None = None):
        self.config_path = Path(config_path) if config_path else default_config_path()
        self.cache_root = Path(cache_root) if cache_root else default_cache_root()
        self._lock = threading.RLock()

    # ----- printers -----
    def _read(self) -> list[SavedPrinter]:
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            self._set_aside()
            return []
        items = raw.get("printers") if isinstance(raw, dict) else None
        known = {f.name for f in fields(SavedPrinter)}
        out: list[SavedPrinter] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("host"):
                continue
            data = {k: v for k, v in item.items() if k in known}
            data.setdefault("name", str(item.get("host")))
            data.setdefault("mainboard_id", "")
            try:
                data["last_seen"] = float(data.get("last_seen") or 0.0)
                out.append(SavedPrinter(**data))
            except (TypeError, ValueError):
                continue
        return out

    def _set_aside(self) -> None:
        try:
            os.replace(self.config_path, self.config_path.with_suffix(".json.corrupt"))
        except OSError:
            pass

    def _write(self, printers: list[SavedPrinter]) -> None:
        # At most one default, and it must exist.
        seen_default = False
        for p in printers:
            if p.default and seen_default:
                p.default = False
            seen_default = seen_default or p.default
        payload = {"version": STORE_VERSION, "printers": [asdict(p) for p in printers]}
        atomic_write_bytes(self.config_path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode())

    def list(self) -> list[SavedPrinter]:
        with self._lock:
            return self._read()

    def find(self, key: str) -> SavedPrinter | None:
        """Look a printer up by name, host or mainboard id (exact, then case-insensitive name)."""
        with self._lock:
            printers = self._read()
        for p in printers:
            if key in (p.mainboard_id, p.host, p.name):
                return p
        low = key.lower()
        return next((p for p in printers if p.name.lower() == low), None)

    def default(self) -> SavedPrinter | None:
        with self._lock:
            printers = self._read()
        return next((p for p in printers if p.default), printers[0] if len(printers) == 1 else None)

    def upsert(self, printer: SavedPrinter | Discovery, *, make_default: bool | None = None) -> SavedPrinter:
        """Insert or update by mainboard id (or host when the id is unknown); returns the stored record."""
        if isinstance(printer, Discovery):
            printer = SavedPrinter(printer.name, printer.host, printer.mainboard_id,
                                   printer.machine_name, printer.firmware_version, time.time())
        with self._lock:
            printers = self._read()
            current = next((p for p in printers if (printer.mainboard_id and p.mainboard_id == printer.mainboard_id)
                            or (not printer.mainboard_id and p.host == printer.host)), None)
            if current is None:
                current = printer
                if not printers and make_default is None:
                    current.default = True  # the first printer becomes the default
                printers.append(current)
            else:
                current.host = printer.host or current.host
                current.name = printer.name or current.name
                current.machine = printer.machine or current.machine
                current.firmware = printer.firmware or current.firmware
                current.last_seen = printer.last_seen or current.last_seen
            if make_default:
                for p in printers:
                    p.default = p is current
            elif make_default is False:
                current.default = False
            self._write(printers)
            return current

    def remove(self, key: str) -> bool:
        with self._lock:
            printers = self._read()
            keep = [p for p in printers if key not in (p.mainboard_id, p.host, p.name)]
            if len(keep) == len(printers):
                return False
            self._write(keep)
            return True

    def set_default(self, key: str) -> bool:
        with self._lock:
            printers = self._read()
            chosen = next((p for p in printers if key in (p.mainboard_id, p.host, p.name)), None)
            if chosen is None:
                return False
            for p in printers:
                p.default = p is chosen
            self._write(printers)
            return True

    def touch(self, mainboard_id: str, *, host: str | None = None, firmware: str | None = None,
              name: str | None = None) -> None:
        """Record that a printer was just seen (and its latest address/firmware/name)."""
        with self._lock:
            printers = self._read()
            for p in printers:
                if p.mainboard_id == mainboard_id:
                    p.last_seen = time.time()
                    p.host = host or p.host
                    p.firmware = firmware or p.firmware
                    p.name = name or p.name
                    self._write(printers)
                    return

    # ----- download probe (per firmware) -----
    def download_probe(self, mainboard_id: str, firmware: str) -> dict[str, Any] | None:
        printer = self.find(mainboard_id) if mainboard_id else None
        probe = printer.download_probe if printer else None
        if probe and probe.get("firmware") == firmware:
            return dict(probe)
        return None

    def set_download_probe(self, mainboard_id: str, probe: dict[str, Any]) -> None:
        with self._lock:
            printers = self._read()
            for p in printers:
                if p.mainboard_id == mainboard_id:
                    p.download_probe = dict(probe)
                    self._write(printers)
                    return

    # ----- per-printer cache -----
    def cache_dir(self, mainboard_id: str, *, create: bool = False) -> Path:
        path = self.cache_root / safe_cache_key(mainboard_id)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _task_file(self, mainboard_id: str, task_id: str) -> Path:
        return self.cache_dir(mainboard_id) / "history" / f"{safe_cache_key(task_id)}.json"

    def save_task(self, mainboard_id: str, task_id: str, record: dict[str, Any]) -> None:
        atomic_write_bytes(self._task_file(mainboard_id, task_id),
                           json.dumps(record, sort_keys=True).encode("utf-8"))

    def load_task(self, mainboard_id: str, task_id: str) -> dict[str, Any] | None:
        try:
            value = json.loads(self._task_file(mainboard_id, task_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def cached_task_ids(self, mainboard_id: str) -> builtins.list[str]:
        folder = self.cache_dir(mainboard_id) / "history"
        return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []

    def thumbnail_path(self, mainboard_id: str, task_id: str) -> Path:
        return self.cache_dir(mainboard_id) / "thumbnails" / f"{safe_cache_key(task_id)}.img"

    def write_thumbnail(self, mainboard_id: str, task_id: str, data: bytes) -> Path:
        path = self.thumbnail_path(mainboard_id, task_id)
        atomic_write_bytes(path, data)
        return path

    def clear_cache(self, mainboard_id: str) -> None:
        import shutil
        shutil.rmtree(self.cache_dir(mainboard_id), ignore_errors=True)


def remember_all(store: PrinterStore, printers: Iterable[Discovery]) -> list[SavedPrinter]:
    return [store.upsert(p) for p in printers]
