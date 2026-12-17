"""Bounded execution context for synchronous CLI workers.

Linux affinity limits CPU execution even for Manifold wheels bundling TBB.
The address-space soft ceiling bounds both resident allocations and mappings.
GUI jobs must use isolated processes before reusing this context.

Which cpus the mask names matters as much as how many. Taking the lowest
`workers` cpu numbers lands on the SMT siblings of one physical core wherever
siblings are numbered adjacently, so the default two workers shared a single
core and left the rest of the machine idle. `topology.select_cpus` spreads the
mask across distinct physical cores, fastest class first, instead.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import sys
try:
    import resource
except ImportError:  # Windows
    resource=None  # type: ignore[assignment]
from .contracts import VoxelMillError
from .topology import select_cpus


def scratch_parent(path):
    """``resources.scratch_dir`` as a directory that exists, created (with parents) if missing.

    ``tempfile`` raises FileNotFoundError for a missing parent, which is an
    unhelpful way to learn that ``--scratch-dir`` named a new directory. None
    stays None (the system default). An unusable path raises a VoxelMillError.
    """
    if path is None:
        return None
    target = Path(path)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise VoxelMillError('scratch_dir_unusable',
                             f'resources.scratch_dir {str(target)!r} cannot be created: {error}',
                             {'path': str(target)}) from error
    return str(target)

def child_memory_limit(budget):
    """Address-space cap in bytes for a child process working for ``budget``."""
    from .memory import child_limit_bytes
    return child_limit_bytes(budget.memory_gib)


@contextmanager
def execution_limits(budget, *, hard_memory=True):
    """Pin cpus and cap memory; yields a ``memory.sample()`` taken on entry."""
    from threadpoolctl import threadpool_limits
    affinity={}
    rlimit_as=getattr(resource,'RLIMIT_AS',None) if resource is not None else None
    old_limit=None
    native_limit=None
    try:
        if hasattr(os,'sched_setaffinity'):
            tasks=Path('/proc/self/task')
            if tasks.is_dir():
                cpus=list(select_cpus(budget.workers,policy=budget.worker_policy))
                for entry in tasks.iterdir():
                    try:
                        tid=int(entry.name)
                        affinity[tid]=os.sched_getaffinity(tid)
                        os.sched_setaffinity(tid,cpus)
                    except ProcessLookupError:
                        continue
        # Darwin exposes RLIMIT_AS but setrlimit raises
        # "current limit exceeds maximum limit". Address-space caps stay Linux.
        if hard_memory and rlimit_as is not None and sys.platform.startswith('linux'):
            old_limit=resource.getrlimit(rlimit_as)
            limit=int(budget.memory_gib*1024**3)
            if old_limit[1]!=resource.RLIM_INFINITY:
                limit=min(limit,old_limit[1])
            resource.setrlimit(rlimit_as,(limit,old_limit[1]))
        from . import _native
        if hasattr(_native,'WorkerLimit'):
            native_limit=_native.WorkerLimit(budget.workers)
        with threadpool_limits(limits=budget.workers):
            from .memory import sample
            yield sample()
    except MemoryError as exc:
        raise VoxelMillError('memory_budget','Operation exhausted the configured address-space memory ceiling') from exc
    finally:
        # Dropping the last reference ends the native worker ceiling.
        del native_limit
        if old_limit is not None:
            resource.setrlimit(rlimit_as,old_limit)
        for tid,cpus in affinity.items():
            try:os.sched_setaffinity(tid,cpus)
            except ProcessLookupError:pass


# Whole-`prepare` peak RSS of the exact union, least-squares fit of the
# 0.5-2 M face runs in docs/performance.md: 0.9 GiB + 1.11 GiB per M faces.
EXACT_UNION_BASE_GIB = 0.9
EXACT_UNION_GIB_PER_MFACE = 1.11
# Share of ``resources.memory_gib`` the estimated exact-union peak may take.
# The budget is also the address-space ceiling, which sits above RSS, and the
# fit was measured to run 2 % low at 20 M faces on the exact path (and 20 % low
# on the raster path), so the exact peak is held to under half of it. At the
# default 32 GiB this gives 12.1 M faces (13.7 GiB), about the 12 000 000 that
# docs/performance.md recommends for that machine; at 16 GiB it gives 5.6 M.
EXACT_UNION_BUDGET_SHARE = 0.45
EXACT_UNION_MIN_AUTO_FACES = 100_000


def exact_union_estimate_gib(faces):
    """Estimated peak RSS of ``prepare`` with the exact union, in GiB."""
    return EXACT_UNION_BASE_GIB + EXACT_UNION_GIB_PER_MFACE * faces / 1e6


def auto_exact_union_max_faces(memory_gib):
    """Largest assembly, in triangles, that the exact union may take on a budget.

    Rounded down to 100 000 faces and never below 100 000, so "auto" can never
    come out as 0, which means unlimited.
    """
    share = float(memory_gib) * EXACT_UNION_BUDGET_SHARE
    faces = (share - EXACT_UNION_BASE_GIB) / EXACT_UNION_GIB_PER_MFACE * 1e6
    return max(EXACT_UNION_MIN_AUTO_FACES, int(faces // 100_000) * 100_000)


def resolve_exact_union_max_faces(setting, memory_gib):
    """``(limit, source)`` for ``assembly.exact_union_max_faces``.

    ``"auto"`` derives the limit from the memory budget; an integer is used as
    given (0 is no limit). ``source`` is ``"auto"`` or ``"explicit"``.
    """
    if setting == 'auto':
        return auto_exact_union_max_faces(memory_gib), 'auto'
    return int(setting), 'explicit'
