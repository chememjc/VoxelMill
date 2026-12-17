"""Crash- and memory-safe exact booleans.

manifold3d 3.3.2 segfaults in ``Manifold.batch_boolean`` once a plate holds a
few hundred separate support solids, and a large union can take more memory
than the machine has free. Either used to kill the CLI run or the editor.
Every large union and subtraction now goes through here:

1. **Small plate** (at most ``SMALL_SOLIDS`` solids and under ``SMALL_FACES``
   faces, and ``assembly.isolate_booleans`` is not ``always``): exactly the
   one ``batch_boolean`` call VoxelMill always made, in the same order, so
   small outputs stay byte-identical.
2. **Otherwise** ``geomworker.tree_union``: solids grouped by overlapping
   bounding boxes, each group unioned in spatially sorted chunks of about 64
   up a tree, disjoint groups joined with ``Manifold.compose``.
3. **Isolation**: with ``isolate_booleans = auto`` that large union runs in a
   child VoxelMill process (``always``: every union; ``never``: in this
   process). The child's estimated peak is reserved in the memory ledger
   first, its memory is capped, and a watchdog stops it before the machine
   runs out.
4. **Fallback**: when the child crashes or runs out of memory,
   ``assembly.union = auto`` gets an outcome with ``solid=None`` and an
   ``exact_union_unavailable`` warning (signal, log tail, peak RSS) so the
   caller uses its raster union; ``union = exact`` raises
   ``VoxelMillError('exact_union_unavailable')``.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from .contracts import ResourceBudget, VoxelMillError
from .geomworker import DEFAULT_CHUNK, JOB_FILE, JOB_FORMAT, read_solids, tree_union, write_solids

#: The small-plate path keeps today's single batch_boolean at or below this many solids...
SMALL_SOLIDS = 256
#: ... and under this many faces in total. Above either, auto isolation starts.
SMALL_FACES = 200_000
#: Characters of the child's stderr kept in a warning.
WARNING_LOG_CHARS = 2000

ISOLATE_CHOICES = ('auto', 'always', 'never')
UNION_CHOICES = ('auto', 'exact', 'raster')

__all__ = ['BooleanOutcome', 'safe_union', 'safe_boolean', 'tree_union',
           'SMALL_SOLIDS', 'SMALL_FACES']


@dataclass
class BooleanOutcome:
    """Result of :func:`safe_union` / :func:`safe_boolean`.

    ``solid`` is the Manifold, or None when the exact boolean was unavailable
    and the caller should fall back (``warning`` then says why). ``path`` is
    ``batch`` (the single call), ``tree`` (chunked, in process), ``child``
    (chunked, isolated) or ``empty``.
    """
    solid: object
    path: str
    op: str
    solids: int
    faces: int
    elapsed_s: float = 0.0
    child: dict | None = None
    warning: dict | None = None

    @property
    def fallback(self):
        return self.solid is None

    def record(self):
        """A small JSON-safe summary for reports."""
        out = {'op': self.op, 'path': self.path, 'solids': self.solids, 'faces': self.faces,
               'seconds': round(self.elapsed_s, 3), 'exact': self.solid is not None}
        if self.child is not None:
            out['child'] = {k: self.child[k] for k in
                            ('status', 'signal', 'peak_rss_bytes', 'seconds') if k in self.child}
        return out


def _policy(settings, isolate, union):
    assembly = (settings or {}).get('assembly', {}) if settings else {}
    isolate = isolate or assembly.get('isolate_booleans', 'auto')
    union = union or assembly.get('union', 'auto')
    if isolate not in ISOLATE_CHOICES:
        raise VoxelMillError('invalid_setting', f'assembly.isolate_booleans must be one of '
                             f'{", ".join(ISOLATE_CHOICES)}, not {isolate!r}')
    return isolate, union


def _budget(budget, settings):
    if budget is not None:
        return budget
    if settings and 'resources' in settings:
        return ResourceBudget(**settings['resources'])
    return ResourceBudget()


def _faces(solids):
    return int(sum(int(s.num_tri()) for s in solids))


def _child_estimate_bytes(faces):
    from .resources import exact_union_estimate_gib
    return int(exact_union_estimate_gib(faces) * 1024**3)


def _failure(op, solids, faces, union, started, reason, message, child=None):
    """Outcome (union=auto) or exception (union=exact) for an unavailable boolean."""
    warning = {'code': 'exact_union_unavailable', 'reason': reason, 'op': op,
               'message': message, 'solids': solids, 'faces': faces}
    if child is not None:
        warning.update({'signal': child.get('signal'),
                        'log_tail': (child.get('log_tail') or '')[-WARNING_LOG_CHARS:],
                        'peak_rss_bytes': child.get('peak_rss_bytes', 0),
                        'returncode': child.get('returncode')})
    if union == 'exact':
        raise VoxelMillError('exact_union_unavailable',
                             f'Exact {op} required, but {message}', {'findings': [warning], **warning})
    return BooleanOutcome(None, 'child', op, solids, faces, time.monotonic() - started,
                          child, warning)


def _worker_env():
    """This environment, minus NumPy's BLAS thread pool the worker never uses.

    OpenBLAS starts one thread per core at import; on 32 cores that alone
    took 0.1 s of the worker's start-up (2 s of CPU).
    """
    env = dict(os.environ)
    env['OPENBLAS_NUM_THREADS'] = '1'
    return env


def _run_isolated(op, solids, faces, *, union, budget, cancel, chunk, started):
    """Run ``op`` over ``solids`` in a child; see the module doc for failures."""
    from . import memory
    from .isolation import address_space_headroom, run_child
    estimate = _child_estimate_bytes(faces)
    # The cap is what is free before this reservation, so the reservation
    # does not shrink the very child it is made for. The watchdog holds the
    # child's resident memory to it; the hard address-space cap sits above by
    # the thread reservations RLIMIT_AS also counts.
    limit = memory.child_limit_bytes(budget.memory_gib)
    with ExitStack() as stack:
        try:
            stack.enter_context(budget.reserve(estimate, f'isolated exact {op}'))
        except VoxelMillError as error:
            if error.code != 'memory_budget':
                raise
            return _failure(op, len(solids), faces, union, started, 'memory_budget',
                            f'the {op} of {faces} triangles was not started: {error}',
                            {'status': 'not_started', **error.details})
        job = Path(tempfile.mkdtemp(prefix='voxelmill-geom-', dir=budget.scratch_dir))
        stack.callback(shutil.rmtree, job, ignore_errors=True)
        write_solids(job / 'inputs.vmmesh', solids)
        (job / JOB_FILE).write_text(json.dumps({
            'format': JOB_FORMAT, 'op': op, 'inputs': 'inputs.vmmesh',
            'output': 'output.vmmesh', 'chunk': int(chunk)}))
        result = run_child(['--geomworker', str(job)], job,
                           memory_limit_bytes=limit + address_space_headroom(),
                           rss_limit_bytes=limit, cancel=cancel, env=_worker_env())
        child = result.to_dict()
        if result.ok and (job / 'output.vmmesh').is_file():
            solid = read_solids(job / 'output.vmmesh')[0]
            return BooleanOutcome(solid, 'child', op, len(solids), faces,
                                  time.monotonic() - started, child)
    what = {'native_crash': f'the boolean worker crashed ({result.signal or result.reason})',
            'memory_budget': f'the boolean worker ran out of memory ({result.reason})',
            }.get(result.status, f'the boolean worker failed ({result.reason})')
    return _failure(op, len(solids), faces, union, started, result.status, what, child)


def safe_union(solids, *, settings=None, isolate=None, union=None, budget=None, cancel=None,
               chunk=DEFAULT_CHUNK):
    """Union ``solids`` (Manifolds; None entries are skipped) safely.

    ``settings`` supplies ``assembly.isolate_booleans`` and ``assembly.union``
    unless ``isolate`` / ``union`` are given. Exceptions from an in-process
    boolean (ValueError) propagate as before; failures of the isolated child
    are handled as the module doc describes.
    """
    import manifold3d as m
    started = time.monotonic()
    isolate, union = _policy(settings, isolate, union)
    solids = [s for s in solids if s is not None]
    faces = _faces(solids)
    if not solids:
        return BooleanOutcome(m.Manifold(), 'empty', 'union', 0, 0)
    if isolate != 'always' and len(solids) <= SMALL_SOLIDS and faces < SMALL_FACES:
        solid = m.Manifold.batch_boolean(solids, m.OpType.Add)
        return BooleanOutcome(solid, 'batch', 'union', len(solids), faces,
                              time.monotonic() - started)
    if isolate == 'never':
        solid = tree_union(solids, chunk=chunk, cancel=cancel)
        return BooleanOutcome(solid, 'tree', 'union', len(solids), faces,
                              time.monotonic() - started)
    return _run_isolated('union', solids, faces, union=union, budget=_budget(budget, settings),
                         cancel=cancel, chunk=chunk, started=started)


def safe_boolean(a, b, op, *, settings=None, isolate=None, union=None, budget=None, cancel=None):
    """``a op b`` for ``op`` in ``union``, ``subtract``, ``intersect``, safely.

    Under ``SMALL_FACES`` (and not ``isolate = always``) this is today's
    ``batch_boolean([a, b], op)`` call; above it the boolean runs isolated
    unless ``isolate = never``.
    """
    import manifold3d as m
    if op == 'union':
        return safe_union([a, b], settings=settings, isolate=isolate, union=union,
                          budget=budget, cancel=cancel)
    kinds = {'subtract': m.OpType.Subtract, 'intersect': m.OpType.Intersect}
    if op not in kinds:
        raise ValueError(f'unknown boolean op {op!r}')
    started = time.monotonic()
    isolate, union = _policy(settings, isolate, union)
    faces = _faces([a, b])
    if isolate == 'never' or (isolate == 'auto' and faces < SMALL_FACES):
        solid = m.Manifold.batch_boolean([a, b], kinds[op])
        return BooleanOutcome(solid, 'batch', op, 2, faces, time.monotonic() - started)
    return _run_isolated(op, [a, b], faces, union=union, budget=_budget(budget, settings),
                         cancel=cancel, chunk=DEFAULT_CHUNK, started=started)
