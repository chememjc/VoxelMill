"""Run heavy native work in a child VoxelMill process and classify how it ended.

A segfault in a native library kills the process it happens in, and the
kernel's OOM killer picks whatever is largest. Running the work in a child
keeps the CLI run or the editor alive either way: the parent sees an exit
status, turns it into ``native_crash`` or ``memory_budget`` and falls back.

The child is capped twice. ``_native.limit_child_memory`` sets an
address-space limit (Linux) or a job-object memory limit (Windows) right
after the spawn, and a :class:`Watchdog` thread samples the child's resident
memory and the machine's free memory every 100 ms and kills the child before
either runs out (macOS has no hard cap, so the watchdog is its only guard).
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import memory
from .geomworker import MEMORY_MARKER
from .selfexec import self_command

POLL_SECONDS = 0.1
#: How much of the child's stderr is kept in the result.
LOG_TAIL_BYTES = 4096
STDERR_FILE = 'stderr.log'

_CRASH_SIGNALS = frozenset(getattr(signal, name) for name in
                           ('SIGSEGV', 'SIGBUS', 'SIGABRT', 'SIGILL', 'SIGFPE', 'SIGSYS')
                           if hasattr(signal, name))
#: NTSTATUS codes a crashed Windows process exits with.
_WIN_CRASH = {0xC0000005: 'EXCEPTION_ACCESS_VIOLATION',
              0xC000001D: 'EXCEPTION_ILLEGAL_INSTRUCTION',
              0xC0000094: 'EXCEPTION_INT_DIVIDE_BY_ZERO',
              0xC00000FD: 'EXCEPTION_STACK_OVERFLOW',
              0xC0000374: 'STATUS_HEAP_CORRUPTION',
              0xC0000409: 'STATUS_STACK_BUFFER_OVERRUN'}
_WIN_MEMORY = {0xC0000017: 'STATUS_NO_MEMORY',
               0xC000012D: 'STATUS_COMMITMENT_LIMIT'}


def memory_floor_bytes(total=None):
    """Free memory below which the watchdog stops the child.

    2 % of the machine, but at least 256 MiB and at most 1 GiB: enough to keep
    the parent and the desktop out of the OOM killer's way.
    """
    if total is None:
        total = memory.sample().get('total_bytes', 0)
    return int(min(1024**3, max(256 * 1024**2, 0.02 * total)))


def address_space_headroom():
    """Bytes of address space a threaded child reserves beyond what it touches.

    glibc gives each thread that allocates its own 64 MiB malloc arena, and
    every thread has a stack, all counted by RLIMIT_AS though barely resident.
    manifold3d starts one TBB thread per core: on 32 cores the worker died
    creating threads under a 1 GiB cap (SIGSEGV, or "cannot allocate memory
    for thread-local data") while resident at 65 MiB, and ran under 1.5 GiB.
    ``MALLOC_ARENA_MAX=2`` let it run under 512 MiB but made a 650k-face union
    65 % slower, so the cap gets this headroom instead.
    """
    return max(1024**3, ((os.cpu_count() or 1) + 2) * 72 * 1024**2)


@dataclass
class ChildResult:
    """How a child ended.

    ``status`` is ``ok``, ``native_crash``, ``memory_budget``, ``timeout``,
    ``worker_error`` or ``killed``. ``signal`` names the POSIX signal or the
    Windows exception code, when there was one.
    """
    status: str
    returncode: int | None
    signal: str | None = None
    reason: str = ''
    log_tail: str = ''
    peak_rss_bytes: int = 0
    elapsed_s: float = 0.0
    memory_limit_bytes: int = 0
    hard_limit_applied: bool = False
    details: dict = field(default_factory=dict)

    @property
    def ok(self):
        return self.status == 'ok'

    def to_dict(self):
        return {'status': self.status, 'returncode': self.returncode, 'signal': self.signal,
                'reason': self.reason, 'log_tail': self.log_tail,
                'peak_rss_bytes': int(self.peak_rss_bytes), 'seconds': round(self.elapsed_s, 3),
                'memory_limit_bytes': int(self.memory_limit_bytes),
                'hard_limit_applied': bool(self.hard_limit_applied), **self.details}


def _signal_name(number):
    try:
        return signal.Signals(number).name
    except ValueError:
        return f'signal {number}'


def classify_exit(returncode, stderr_tail='', killed_for=None):
    """``(status, signal_name, reason)`` for a finished child.

    ``killed_for`` is why the parent killed it (``memory``, ``timeout``), if it
    did. Order matters: a parent kill explains the SIGKILL that follows it, and
    the MemoryError marker explains a nonzero exit.
    """
    tail = stderr_tail or ''
    if killed_for == 'memory':
        return 'memory_budget', _describe_code(returncode), 'stopped by the memory watchdog'
    if killed_for == 'timeout':
        return 'timeout', _describe_code(returncode), 'stopped after the time limit'
    if returncode == 0:
        return 'ok', None, ''
    if MEMORY_MARKER in tail or 'MemoryError' in tail or 'std::bad_alloc' in tail:
        return 'memory_budget', _describe_code(returncode), 'the child ran out of memory'
    if _is_signal(returncode):
        number = -returncode
        name = _signal_name(number)
        if number in _CRASH_SIGNALS:
            return 'native_crash', name, f'the child died with {name}'
        if hasattr(signal, 'SIGKILL') and number == signal.SIGKILL:
            # Nobody here sent it, so it is almost always the kernel OOM killer.
            return 'memory_budget', name, 'the child was killed (SIGKILL), most likely by the OOM killer'
        return 'killed', name, f'the child was stopped by {name}'
    code = (returncode or 0) & 0xFFFFFFFF
    if code in _WIN_CRASH:
        return 'native_crash', _WIN_CRASH[code], f'the child died with {_WIN_CRASH[code]}'
    if code in _WIN_MEMORY:
        return 'memory_budget', _WIN_MEMORY[code], f'the child failed with {_WIN_MEMORY[code]}'
    if code >= 0xC0000000:
        return 'native_crash', f'0x{code:08X}', f'the child died with exception 0x{code:08X}'
    return 'worker_error', None, f'the child exited with status {returncode}'


def _is_signal(returncode):
    # POSIX reports a signal as -N; a Windows NTSTATUS can also come back as
    # a negative 32-bit value, which is far below any signal number.
    return returncode is not None and -256 < returncode < 0


def _describe_code(returncode):
    if returncode is None:
        return None
    if _is_signal(returncode):
        return _signal_name(-returncode)
    code = returncode & 0xFFFFFFFF
    return _WIN_CRASH.get(code) or _WIN_MEMORY.get(code)


class Watchdog(threading.Thread):
    """Kill ``proc`` when its RSS passes ``rss_limit`` or free memory drops below ``floor``.

    Records the peak resident size it saw. ``tripped`` is set (to a short
    reason) when it killed the child.
    """

    def __init__(self, proc, rss_limit_bytes=0, floor_bytes=0, interval=POLL_SECONDS):
        super().__init__(name=f'voxelmill-watchdog-{proc.pid}', daemon=True)
        self.proc = proc
        self.rss_limit = int(rss_limit_bytes or 0)
        self.floor = int(floor_bytes or 0)
        self.interval = interval
        self.peak_rss = 0
        self.tripped = None
        self.details = {}
        self._halt = threading.Event()

    def poll_once(self):
        rss = memory.process_rss(self.proc.pid)
        self.peak_rss = max(self.peak_rss, rss)
        if self.rss_limit and rss > self.rss_limit:
            return self._trip('rss', rss_bytes=rss, rss_limit_bytes=self.rss_limit)
        if self.floor:
            free = memory.available_bytes()
            if 0 < free < self.floor:
                return self._trip('free_memory', available_bytes=free, floor_bytes=self.floor)
        return False

    def _trip(self, why, **details):
        self.tripped = why
        self.details = details
        _kill(self.proc)
        return True

    def run(self):
        while not self._halt.is_set() and self.proc.poll() is None:
            if self.poll_once():
                return
            self._halt.wait(self.interval)

    def stop(self):
        self._halt.set()


def _kill(proc):
    try:
        proc.kill()
    except OSError:
        pass


def _tail(path, limit=LOG_TAIL_BYTES):
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode('utf-8', 'replace')
    except OSError:
        return ''


def _apply_hard_limit(pid, limit):
    try:
        from . import _native
    except ImportError:
        return False
    fn = getattr(_native, 'limit_child_memory', None)
    return bool(fn(pid, int(limit))) if fn is not None else False


def _release_hard_limit(pid):
    try:
        from . import _native
    except ImportError:
        return
    fn = getattr(_native, 'release_child_limit', None)
    if fn is not None:
        fn(pid)


def run_child(args, job_dir, *, memory_limit_bytes, rss_limit_bytes=None, hard_limit=True,
              floor_bytes=None, timeout=None, cancel=None, env=None):
    """Run ``self_command() + args`` to completion and classify the result.

    ``memory_limit_bytes`` is the hard cap (address space on Linux, committed
    memory on Windows) unless ``hard_limit`` is false; the watchdog kills the
    child above ``rss_limit_bytes`` resident (default: the same figure) or
    when free memory falls under ``floor_bytes`` (default
    :func:`memory_floor_bytes`). stderr goes to ``job_dir/stderr.log``.
    ``cancel.check()`` is polled every 100 ms; a cancel kills the child and
    re-raises. Never raises for a crash: see :class:`ChildResult`.
    """
    job_dir = Path(job_dir)
    rss_limit = memory_limit_bytes if rss_limit_bytes is None else rss_limit_bytes
    floor = memory_floor_bytes() if floor_bytes is None else floor_bytes
    command = self_command() + [str(a) for a in args]
    stderr_path = job_dir / STDERR_FILE
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    started = time.monotonic()
    with open(stderr_path, 'wb') as stderr:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=stderr, cwd=str(job_dir), env=env, creationflags=flags)
    applied = False
    watchdog = None
    killed_for = None
    try:
        if hard_limit and memory_limit_bytes:
            applied = _apply_hard_limit(proc.pid, memory_limit_bytes)
        watchdog = Watchdog(proc, rss_limit, floor)
        watchdog.start()
        while True:
            try:
                proc.wait(timeout=POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancel is not None:
                cancel.check()  # raises; the handler below kills the child
            if timeout is not None and time.monotonic() - started > timeout:
                killed_for = 'timeout'
                _kill(proc)
                proc.wait()
                break
    except BaseException:
        _kill(proc)
        proc.wait()
        raise
    finally:
        if watchdog is not None:
            watchdog.stop()
            watchdog.join()
        if applied:
            _release_hard_limit(proc.pid)
    if watchdog is not None and watchdog.tripped:
        killed_for = 'memory'
    tail = _tail(stderr_path)
    status, signame, reason = classify_exit(proc.returncode, tail, killed_for)
    details = dict(watchdog.details) if watchdog is not None and watchdog.tripped else {}
    if watchdog is not None and watchdog.tripped:
        details['watchdog'] = watchdog.tripped
    return ChildResult(status, proc.returncode, signame, reason, tail,
                       watchdog.peak_rss if watchdog is not None else 0,
                       time.monotonic() - started, int(memory_limit_bytes or 0), applied, details)
