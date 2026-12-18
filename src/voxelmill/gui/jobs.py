"""Background work for the editor.

Every heavy operation runs on a thread pool, never on the UI thread. Each job
carries a generation number: when the document changes, the generation is bumped
and any result that arrives from an older generation is dropped rather than
painted, so a slow placement can never overwrite a newer one. Cancellation is
cooperative through the same :class:`CancellationToken` the CLI uses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import multiprocessing
import time
import traceback
from typing import Any, Callable

from PySide6 import QtCore

from ..contracts import Canceled, CancellationToken, VoxelMillError


@dataclass
class JobResult:
    name: str
    generation: int
    value: Any = None
    error: dict | None = None
    canceled: bool = False
    traceback: str = ''
    request_id: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and not self.canceled


class _Signals(QtCore.QObject):
    progress = QtCore.Signal(str, str, int, int, int, int)   # name, label, done, total, generation, request
    finished = QtCore.Signal(object)               # JobResult


class _Runnable(QtCore.QRunnable):
    def __init__(self, name, generation, request_id, function, token, signals):
        super().__init__()
        self.name, self.generation, self.request_id = name, generation, request_id
        self.function, self.token, self.signals = function, token, signals

    def run(self):
        def progress(stage, done, total):
            self.token.check()
            self.signals.progress.emit(self.name, f'{self.name}: {stage}', int(done), int(total),
                                       self.generation, self.request_id)
        try:
            value = self.function(self.token, progress)
        except Canceled:
            self.signals.finished.emit(JobResult(self.name, self.generation, canceled=True,
                                                 request_id=self.request_id))
        except VoxelMillError as error:
            self.signals.finished.emit(JobResult(self.name, self.generation, error=error.to_dict(),
                                                 traceback=traceback.format_exc(),
                                                 request_id=self.request_id))
        except Exception as error:  # a crash in a worker must not kill the window
            self.signals.finished.emit(JobResult(
                self.name, self.generation,
                error={'code': 'internal_error', 'message': str(error), 'details': {}},
                traceback=traceback.format_exc(), request_id=self.request_id))
        else:
            self.signals.finished.emit(JobResult(self.name, self.generation, value=value,
                                                 request_id=self.request_id))


#: Jobs of different names overlap (a layer scrub during a routing run), but
#: each job already runs its own worker pool, so a few are enough.
MAX_EDITOR_JOBS = 4


def editor_job_threads(workers):
    """Concurrent editor jobs for a ``resources.workers`` setting.

    ``0`` means derive, exactly as the CLI does; reading it literally would
    serialize every background job behind the one before it.
    """
    workers = int(workers)
    if workers <= 0:
        from ..topology import default_workers
        workers = max(2, default_workers())
    return max(1, min(MAX_EDITOR_JOBS, workers))


class JobRunner(QtCore.QObject):
    """Submits jobs and forwards only results from the current generation."""

    progress = QtCore.Signal(str, int, int)
    completed = QtCore.Signal(object)
    stale = QtCore.Signal(object)

    def __init__(self, parent=None, max_threads=2):
        super().__init__(parent)
        self.pool = QtCore.QThreadPool(self)
        self.pool.setMaxThreadCount(max(1, int(max_threads)))
        self.generation = 0
        self.tokens: dict[str, CancellationToken] = {}
        self._requests: dict[str, int] = {}
        self._next_request_id = 0
        self._signals = _Signals(self)
        self._signals.progress.connect(self._on_progress)
        self._signals.finished.connect(self._on_finished)

    def invalidate(self):
        """Bump the generation and cancel everything in flight."""
        self.generation += 1
        self.cancel_all()
        return self.generation

    def cancel(self, name):
        token = self.tokens.pop(name, None)
        if token is not None:
            token.cancel()

    def cancel_all(self):
        for token in list(self.tokens.values()):
            token.cancel()
        self.tokens.clear()

    def submit(self, name: str, function: Callable):
        self.cancel(name)
        token = CancellationToken()
        self._next_request_id += 1
        request_id = self._next_request_id
        self._requests[name] = request_id
        self.tokens[name] = token
        self.pool.start(_Runnable(name, self.generation, request_id, function, token, self._signals))
        return token

    def wait(self, milliseconds=120000):
        return self.pool.waitForDone(milliseconds)

    @property
    def busy(self):
        return self.pool.activeThreadCount() > 0

    def _on_progress(self, name, label, done, total, generation, request_id):
        if (generation == self.generation and
                self._requests.get(name) == request_id):
            self.progress.emit(label, done, total)

    def _on_finished(self, result: JobResult):
        # A replacement with the same name may finish before the canceled
        # request.  Only the current request owns the token and result slot.
        if self._requests.get(result.name) != result.request_id:
            return
        self._requests.pop(result.name, None)
        self.tokens.pop(result.name, None)
        if result.generation != self.generation:
            self.stale.emit(result)
            return
        self.completed.emit(result)


# ---- jobs in a child process -------------------------------------------------

#: How often the pipes are drained, and only while a process job runs.
DRAIN_MS = 50
#: Seconds a finished child gets to exit before it is killed.
EXIT_GRACE_S = 2.0


class _ProcessToken(CancellationToken):
    """A token whose cancel kills the child, as cancel is the only way to stop one."""

    def __init__(self, on_cancel):
        super().__init__()
        self._on_cancel = on_cancel

    def cancel(self):
        super().cancel()
        self._on_cancel()


class _SentinelProc:
    """What ``isolation.Watchdog`` needs of a process, over a ``multiprocessing.Process``.

    ``Process.exitcode`` reaps the child, and the watchdog thread and the UI
    thread would race for the status; the sentinel handle is safe to poll
    from both.
    """

    def __init__(self, process):
        self.process, self.pid = process, process.pid

    def poll(self):
        from multiprocessing.connection import wait
        return 0 if wait([self.process.sentinel], 0) else None

    def kill(self):
        self.process.kill()


@dataclass
class _ProcessJob:
    name: str
    generation: int
    request_id: int
    process: Any
    conn: Any
    token: Any = None
    watchdog: Any = None
    hard_limit: bool = False
    limit_bytes: int = 0
    started: float = field(default_factory=time.monotonic)
    final: tuple | None = None
    canceled: bool = False
    pid: int = 0
    exitcode: int | None = None


class ProcessJobRunner(QtCore.QObject):
    """:class:`JobRunner` with each job in its own spawned child process.

    A native crash (segfault, the OOM killer) in a union, slice or verify then
    ends one job instead of the editor: the parent turns the exit status into
    a ``native_crash`` or ``memory_budget`` result. The signals, ``submit``
    naming, generations, ``cancel``/``cancel_all``/``invalidate``/``wait``,
    ``busy`` and ``tokens`` match :class:`JobRunner`; the differences are:

    * ``submit(name, target, payload)`` names a function in
      ``procjobs.TARGETS`` (or any picklable top-level function) instead of
      taking a closure, because a closure cannot be sent to a spawned child.
      The function receives ``(payload, token, progress)``; payload and result
      must pickle.
    * Canceling kills the child, so it stops at once rather than at the next
      check.

    Why ``multiprocessing`` spawn rather than ``isolation.run_child``:
    ``run_child`` blocks its thread until the child exits and carries data
    through files, which suits the boolean worker; a job needs a live channel
    for progress and a pickled result. ``spawn`` also works frozen, where the
    child is the executable itself (``__main__`` calls ``freeze_support``).
    The memory limit, address-space cap and watchdog are the ones
    ``run_child`` uses.

    One QTimer drains the pipes every ``DRAIN_MS`` and runs only while there
    is a job: nothing polls when the editor is idle.
    """

    progress = QtCore.Signal(str, int, int)
    completed = QtCore.Signal(object)
    stale = QtCore.Signal(object)

    def __init__(self, parent=None, memory_gib=32.0):
        super().__init__(parent)
        self.memory_gib = float(memory_gib)
        self.generation = 0
        self.tokens: dict[str, CancellationToken] = {}
        self._jobs: dict[str, _ProcessJob] = {}
        self._next_request_id = 0
        self._context = multiprocessing.get_context('spawn')
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(DRAIN_MS)
        self._timer.timeout.connect(self._drain)

    # -- JobRunner API ----------------------------------------------------
    def invalidate(self):
        self.generation += 1
        self.cancel_all()
        return self.generation

    def cancel(self, name):
        token = self.tokens.pop(name, None)
        if token is not None:
            token.cancel()

    def cancel_all(self):
        for token in list(self.tokens.values()):
            token.cancel()
        self.tokens.clear()

    @property
    def busy(self):
        return bool(self._jobs)

    def wait(self, milliseconds=120000):
        """Drain until every job has reported, or the time is up."""
        deadline = time.monotonic() + milliseconds / 1000.0
        while self._jobs and time.monotonic() < deadline:
            self._drain()
            if self._jobs:
                time.sleep(0.01)
        return not self._jobs

    def submit(self, name: str, target, payload=None, *, memory_gib=None):
        from .. import isolation, memory
        old = self._jobs.pop(name, None)
        if old is not None:
            self._discard(old)  # superseded: its result is never reported
        self.tokens.pop(name, None)
        self._next_request_id += 1
        parent_conn, child_conn = self._context.Pipe(duplex=False)
        from . import procjobs
        process = self._context.Process(target=procjobs.child_main,
                                        args=(child_conn, target, payload), daemon=True)
        process.start()
        child_conn.close()  # only the child holds the write end, so its death is EOF here
        job = _ProcessJob(name, self.generation, self._next_request_id, process, parent_conn,
                          pid=process.pid)
        limit = memory.child_limit_bytes(self.memory_gib if memory_gib is None else memory_gib)
        job.limit_bytes = limit
        job.hard_limit = isolation._apply_hard_limit(
            process.pid, limit + isolation.address_space_headroom())
        job.watchdog = isolation.Watchdog(_SentinelProc(process), limit, isolation.memory_floor_bytes())
        job.watchdog.start()
        job.token = _ProcessToken(lambda job=job: self._on_cancel(job))
        self.tokens[name] = job.token
        self._jobs[name] = job
        if not self._timer.isActive():
            self._timer.start()
        return job.token

    # -- internals --------------------------------------------------------
    def _on_cancel(self, job):
        job.canceled = True
        try:
            job.process.kill()
        except (OSError, ValueError):
            pass

    def _discard(self, job):
        job.canceled = True
        self._release(job, kill=True)

    def _release(self, job, kill=False):
        from .. import isolation
        if job.watchdog is not None:
            job.watchdog.stop()
            job.watchdog.join(1)
        if kill:
            try:
                job.process.kill()
            except (OSError, ValueError):
                pass
        job.process.join(EXIT_GRACE_S)
        if job.process.is_alive():
            job.process.kill()
            job.process.join(EXIT_GRACE_S)
        job.exitcode = job.process.exitcode
        if job.hard_limit:
            isolation._release_hard_limit(job.pid)
        try:
            job.conn.close()
        except OSError:
            pass
        try:
            job.process.close()
        except ValueError:
            pass

    def _read(self, job):
        """Take every message waiting on the pipe; the final one ends the job."""
        try:
            while job.final is None and job.conn.poll():
                message = job.conn.recv()
                if message[0] == 'progress':
                    if job.generation == self.generation and self._jobs.get(job.name) is job:
                        _, stage, done, total = message
                        self.progress.emit(f'{job.name}: {stage}', done, total)
                else:
                    job.final = message
        except (EOFError, OSError):
            pass  # the child is gone; its exit status explains why

    def _drain(self):
        for name, job in list(self._jobs.items()):
            alive_before = _SentinelProc(job.process).poll() is None
            self._read(job)
            if job.final is None and not alive_before and not job.canceled:
                self._read(job)  # data written just before the exit
            if job.final is not None or job.canceled or not alive_before:
                self._finish(name, job)
        if not self._jobs:
            self._timer.stop()

    def _finish(self, name, job):
        self._jobs.pop(name, None)
        self.tokens.pop(name, None)
        tripped = job.watchdog.tripped if job.watchdog is not None else None
        if job.watchdog is not None:
            job.watchdog.stop()
            job.watchdog.join(1)
        self._release(job)
        result = self._result(job, tripped)
        if result.generation != self.generation:
            self.stale.emit(result)
            return
        self.completed.emit(result)

    def _result(self, job, tripped):
        base = dict(name=job.name, generation=job.generation, request_id=job.request_id)
        if job.canceled:
            return JobResult(canceled=True, **base)
        if job.final is not None and not tripped:
            if job.final[0] == 'ok':
                return JobResult(value=job.final[1], **base)
            error, text = job.final[1], job.final[2]
            return JobResult(error=error, traceback=text, **base)
        return JobResult(error=self._exit_error(job, tripped), **base)

    def _exit_error(self, job, tripped):
        """A ``VoxelMillError``-shaped dict for a child that died without reporting."""
        from .. import crashlog, isolation
        code = job.exitcode
        status, signame, reason = isolation.classify_exit(
            code, '', 'memory' if tripped else None)
        details = {'status': status, 'returncode': code, 'signal': signame, 'reason': reason,
                   'peak_rss_bytes': int(job.watchdog.peak_rss if job.watchdog else 0),
                   'memory_limit_bytes': int(job.limit_bytes),
                   'seconds': round(time.monotonic() - job.started, 3)}
        if tripped:
            details.update(job.watchdog.details, watchdog=tripped)
        log = _child_crash_log(job.pid, crashlog)
        if log:
            details['crash_log'] = str(log)
        if status == 'memory_budget':
            message = (f'{job.name} was stopped because it ran out of memory ({reason}); '
                       'the editor is unaffected. Reduce the model or free memory and retry.')
        elif status == 'native_crash':
            message = (f'{job.name} crashed in native code ({signame or reason}); the editor '
                       'is unaffected.' + (f' Crash log: {log}' if log else ''))
        else:
            message = f'{job.name} stopped unexpectedly ({reason}).'
            status = 'job_process_failed'
        return {'code': status, 'message': message, 'details': details}


def _child_crash_log(pid, crashlog):
    """The non-empty fault log the child ``pid`` left, if it died natively.

    A killed or cleanly finished child leaves an empty log (the clean exit
    hook never ran); that one is removed here.
    """
    found = None
    try:
        for path in crashlog.faults_dir().glob(f'gui-job-{pid}-*.log'):
            if path.stat().st_size > 0:
                found = path
            else:
                path.unlink()
    except OSError:
        pass
    return found
