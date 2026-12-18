"""Job targets that run in a child process for ``ProcessJobRunner``.

Everything here must work with plain picklable inputs (paths, settings dicts,
small snapshots), never Qt objects or the live ``Document``, and must import
without Qt: the child is started with the ``spawn`` method, so it unpickles
this module afresh and should load only NumPy and the pipeline.

A target is ``function(payload, token, progress) -> value``. ``token`` is a
never-cancelled :class:`CancellationToken` (canceling a process job kills the
child) and ``progress(stage, done, total)`` is forwarded to the editor.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any


@dataclass
class DocumentSnapshot:
    """The few ``Document`` fields ``services.island_policy`` / ``export_goo`` read.

    ``services`` takes a document for its settings, keep-outs, removed
    contacts and paint; this carries exactly those so the export runs in a
    child with nothing else of the editor crossing the pipe.
    """
    settings: dict
    keepout_set: list = field(default_factory=list)
    removed_contacts: list = field(default_factory=list)
    placement_matrix: Any = None
    paint: list | None = None
    part_matrices: Any = None

    @classmethod
    def of(cls, document):
        placement = getattr(document, 'placement', None)
        records = document.normalized_paint() if hasattr(document, 'normalized_paint') else None
        return cls(settings=document.settings,
                   keepout_set=list(getattr(document, 'keepout_set', None) or ()),
                   removed_contacts=[list(p) for p in (getattr(document, 'removed_contacts', None) or ())],
                   placement_matrix=None if placement is None else placement.matrix,
                   paint=records,
                   part_matrices=getattr(document.derived, 'part_matrices', None))

    # The document interface services.py reads.
    @property
    def placement(self):
        return None if self.placement_matrix is None else SimpleNamespace(matrix=self.placement_matrix)

    @property
    def derived(self):
        return SimpleNamespace(part_matrices=self.part_matrices)

    def normalized_paint(self):
        return self.paint


# ---- targets ---------------------------------------------------------------

def verify(payload, token, progress):
    from . import services
    return services.verify_goo_file(payload['path'], payload['settings'], cancel=token, progress=progress)


def inspect(payload, token, progress):
    from . import services
    return services.inspect_file(payload['path'], payload['settings'], cancel=token, progress=progress)


def validate(payload, token, progress):
    from . import services
    return services.validate_file(payload['path'], payload['settings'], cancel=token, progress=progress)


def export_goo(payload, token, progress):
    from . import services
    return services.export_goo(
        payload['snapshot'], Path(payload['source']), Path(payload['path']), token, progress,
        allow_unresolved=payload.get('allow_unresolved', False), islands=payload.get('islands'))


def _test_hook(payload, token, progress):
    """Failures for tests; inert unless VOXELMILL_TEST_HOOKS=1."""
    import time
    if os.environ.get('VOXELMILL_TEST_HOOKS') != '1':
        raise RuntimeError('test targets need VOXELMILL_TEST_HOOKS=1')
    mode = payload.get('mode', 'echo')
    progress('testing', 1, 2)
    if mode == 'echo':
        return payload.get('value')
    if mode == 'segv':
        from ..geomworker import _not_dumpable
        import faulthandler
        _not_dumpable()
        faulthandler._sigsegv()
    if mode == 'oom':
        import numpy as np
        held = []
        while True:
            block = np.empty(32 * 1024**2, dtype=np.uint8)
            block.fill(1)
            held.append(block)
            time.sleep(0.01)
    if mode == 'sleep':
        time.sleep(float(payload.get('seconds', 60)))
        return 'slept'
    if mode == 'error':
        from ..contracts import VoxelMillError
        raise VoxelMillError('test_error', 'simulated failure', {'k': 1})
    raise ValueError(f'unknown test mode {mode!r}')


TARGETS = {'verify': verify, 'inspect': inspect, 'validate_file': validate,
           'export_goo': export_goo, 'test': _test_hook}


# ---- child entry -----------------------------------------------------------

#: Seconds between progress messages; a pipe message per raster layer would
#: cost more than it tells.
PROGRESS_INTERVAL = 0.1


def child_main(conn, target, payload):
    """Entry of the spawned child: run ``target`` and send exactly one final message.

    Messages: ``('progress', stage, done, total)`` and then either
    ``('ok', value)`` or ``('error', error_dict, traceback_text)``. A native
    crash sends nothing; the parent classifies the exit status instead, and
    the fault log written here names the crash.
    """
    import time
    import traceback
    from .. import crashlog
    from ..contracts import CancellationToken, VoxelMillError
    crashlog.install('gui-job')
    last = [0.0]

    def progress(stage, done, total):
        now = time.monotonic()
        if now - last[0] >= PROGRESS_INTERVAL or done >= total:
            last[0] = now
            conn.send(('progress', str(stage), int(done), int(total)))

    try:
        function = TARGETS[target] if isinstance(target, str) else target
        value = function(payload, CancellationToken(), progress)
        message = ('ok', value)
    except VoxelMillError as error:
        message = ('error', error.to_dict(), traceback.format_exc())
    except MemoryError as error:
        message = ('error', {'code': 'memory_budget', 'message': 'the job ran out of memory',
                             'details': {'detail': str(error)}}, traceback.format_exc())
    except Exception as error:
        message = ('error', {'code': 'internal_error', 'message': str(error), 'details': {}},
                   traceback.format_exc())
    try:
        conn.send(message)
    except Exception as error:  # an unpicklable result is a defect, not a hang
        conn.send(('error', {'code': 'internal_error',
                             'message': f'job result could not be sent: {error}', 'details': {}}, ''))
    conn.close()
