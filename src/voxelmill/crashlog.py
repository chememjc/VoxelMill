"""Fault logs for native crashes (segfaults) that Python cannot catch.

``install(kind)`` points faulthandler at a per-process file under the user
cache directory. A clean exit removes an empty file, so only runs that died
leave one behind, and ``previous_crashes()`` lists those for the next start.
"""
from __future__ import annotations

import atexit
import faulthandler
import os
import sys
import time
from typing import Any
from pathlib import Path

_state: dict[str, Any] = {'file': None, 'path': None}


def faults_dir() -> Path:
    """``voxelmill-faults`` under the same cache root the GUI uses."""
    base = os.environ.get('XDG_CACHE_HOME') or ''
    if base.strip():
        root = Path(base)
    elif sys.platform == 'darwin':
        root = Path.home() / 'Library' / 'Caches'
    elif sys.platform == 'win32':
        root = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    else:
        root = Path.home() / '.cache'
    return root / 'voxelmill' / 'voxelmill-faults'


def log_path():
    """The current process's log file, or None before ``install``."""
    return _state['path']


def install(kind: str):
    """Enable faulthandler for all threads into a new log; returns its path."""
    if _state['file'] is not None:
        return _state['path']
    folder = faults_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    path = folder / f'{kind}-{os.getpid()}-{stamp}.log'
    handle = open(path, 'w')  # kept open for the life of the process
    faulthandler.enable(file=handle, all_threads=True)
    _state['file'] = handle
    _state['path'] = path
    atexit.register(_cleanup)
    return path


def _cleanup():
    handle, path = _state['file'], _state['path']
    if handle is None:
        return
    try:
        faulthandler.disable()
        handle.close()
        if path.stat().st_size == 0:
            path.unlink()
    except OSError:
        pass
    _state['file'] = None


def previous_crashes():
    """Non-empty logs from other runs, newest first."""
    folder = faults_dir()
    if not folder.is_dir():
        return []
    mine = _state['path']
    found = []
    for entry in folder.glob('*.log'):
        try:
            stat = entry.stat()
        except OSError:
            continue
        if stat.st_size > 0 and entry != mine:
            found.append((stat.st_mtime, entry))
    return [p for _, p in sorted(found, key=lambda t: (-t[0], str(t[1])))]
