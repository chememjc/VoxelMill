"""Memory probe and ledger behind the working-memory budget.

``ResourceBudget.require`` used to compare one estimate against a fixed share
of ``memory_gib``. That ignores what other steps already hold and what the
machine (or its container) really has free, so two steps that each fit could
together drive the box into the OOM killer. ``check`` adds both: a running
total of reserved bytes and a fresh free-memory sample on every call.

The probe is native (``_native.available_memory``) when the extension has it,
else a pure-Python read of /proc/meminfo, so importing this never fails.
Tests fake the free-memory number with VOXELMILL_TEST_HOOKS=1 plus
VOXELMILL_FAKE_AVAILABLE_BYTES.
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager

from .contracts import VoxelMillError

#: Share of ``memory_gib`` that reserved plus requested bytes may take.
BUDGET_SHARE = 0.8
#: Share of the effective free memory one request may take.
FREE_SHARE = 0.9
#: A child process is never capped below this; smaller caps kill the interpreter.
CHILD_FLOOR_BYTES = 256 * 1024**2


def _native():
    try:
        from . import _native
        return _native
    except ImportError:
        return None


def _proc_meminfo():
    info = {}
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                key, _, rest = line.partition(':')
                parts = rest.split()
                if parts:
                    info[key] = int(parts[0]) * 1024
    except (OSError, ValueError):
        return {'total': 0, 'available': 0, 'cgroup_limit': 0, 'cgroup_usage': 0}
    avail = info.get('MemAvailable', info.get('MemFree', 0))
    return {'total': info.get('MemTotal', 0), 'available': avail,
            'cgroup_limit': 0, 'cgroup_usage': 0}


def _read_int(path):
    try:
        with open(path) as f:
            text = f.read().strip()
        return None if text == 'max' else int(text)
    except (OSError, ValueError):
        return None


def _python_cgroup():
    """cgroup v2 limit and usage of this process, (0, 0) when there is none."""
    try:
        with open('/proc/self/cgroup') as f:
            for line in f:
                hier, _, rest = line.strip().partition(':')
                _, _, path = rest.partition(':')
                if hier == '0':
                    base = '/sys/fs/cgroup' + path
                    limit = _read_int(base + '/memory.max')
                    usage = _read_int(base + '/memory.current')
                    if limit and usage is not None:
                        return limit, usage
    except OSError:
        pass
    return 0, 0


def _raw_info():
    native = _native()
    if native is not None and hasattr(native, 'memory_info'):
        return dict(native.memory_info())
    info = _proc_meminfo()
    info['cgroup_limit'], info['cgroup_usage'] = _python_cgroup()
    return info


def _fake_available():
    if os.environ.get('VOXELMILL_TEST_HOOKS') != '1':
        return None
    text = os.environ.get('VOXELMILL_FAKE_AVAILABLE_BYTES')
    return int(text) if text else None


def available_bytes():
    """Effective free bytes: the OS estimate capped by any cgroup or job limit."""
    fake = _fake_available()
    if fake is not None:
        return fake
    info = _raw_info()
    avail = int(info.get('available', 0))
    limit = int(info.get('cgroup_limit', 0))
    if limit:
        room = max(0, limit - int(info.get('cgroup_usage', 0)))
        avail = min(avail, room) if avail else room
    return avail


def process_rss(pid=None):
    """Resident bytes of a process (this one by default); 0 when unknown."""
    pid = os.getpid() if pid is None else int(pid)
    native = _native()
    if native is not None and hasattr(native, 'process_rss'):
        return int(native.process_rss(pid))
    try:
        with open(f'/proc/{pid}/statm') as f:
            return int(f.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
    except (OSError, ValueError, IndexError, AttributeError):
        return 0


def sample():
    """One snapshot: available, total, this process's rss and the cgroup figures."""
    info = _raw_info()
    return {'available_bytes': available_bytes(), 'total_bytes': int(info.get('total', 0)),
            'rss_bytes': process_rss(),
            'cgroup_limit_bytes': int(info.get('cgroup_limit', 0)),
            'cgroup_usage_bytes': int(info.get('cgroup_usage', 0))}


class MemoryLedger:
    """Running total of bytes that steps in this process have reserved."""

    def __init__(self):
        self._lock = threading.Lock()
        self._reserved = 0

    @property
    def reserved(self):
        with self._lock:
            return self._reserved

    @contextmanager
    def reserve(self, nbytes, op='operation'):
        nbytes = max(0, int(nbytes))
        with self._lock:
            self._reserved += nbytes
        try:
            yield nbytes
        finally:
            with self._lock:
                self._reserved -= nbytes


_LEDGER = MemoryLedger()


def ledger():
    """The process-global ledger."""
    return _LEDGER


def check(estimated_bytes, op, memory_gib):
    """Raise ``memory_budget`` when the request does not fit; see module doc."""
    estimated_bytes = int(estimated_bytes)
    reserved = _LEDGER.reserved
    budget = int(memory_gib * 1024**3)
    available = available_bytes()
    over_budget = reserved + estimated_bytes > BUDGET_SHARE * budget
    over_free = available > 0 and estimated_bytes > FREE_SHARE * available
    if over_budget or over_free:
        why = ('exceeds working memory budget' if over_budget
               else 'exceeds the memory currently available')
        raise VoxelMillError('memory_budget', f'{op} {why}', {
            'estimated_bytes': estimated_bytes, 'reserved_bytes': reserved,
            'available_bytes': available, 'budget_bytes': budget})


def child_limit_bytes(memory_gib):
    """Address-space cap for a child process, never below ``CHILD_FLOOR_BYTES``."""
    budget_room = BUDGET_SHARE * memory_gib * 1024**3 - _LEDGER.reserved
    cap = budget_room
    available = available_bytes()
    if available > 0:
        cap = min(cap, FREE_SHARE * available)
    return int(max(CHILD_FLOOR_BYTES, cap))
