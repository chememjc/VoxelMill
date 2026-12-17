"""Isolated boolean worker: mesh exchange format, chunked tree union, child entry.

A native crash in manifold3d (3.3.2 segfaults in ``batch_boolean`` once a
plate holds a few hundred separate support solids) cannot be caught in
Python, so a large union runs in a child process (``geomsafe``). The child is
VoxelMill itself, started as ``<self_command> --geomworker <job_dir>``, and
this module is all it imports: NumPy and manifold3d, no CLI, no Qt.

Job directory
-------------
``job.json``::

    {"format": 1, "op": "union" | "subtract" | "intersect",
     "inputs": "inputs.vmmesh", "output": "output.vmmesh", "chunk": 64}

``union`` joins every input mesh with :func:`tree_union`. ``subtract`` and
``intersect`` take exactly two meshes, ``a`` then ``b``.

VMMESH1 file
------------
Little-endian, every array 64-byte aligned so it can be memory-mapped
straight into a NumPy view (and later read by a standalone C++ worker)::

    offset  0  char[8]   magic "VMMESH1\\0"
            8  uint32    bytes per vertex coordinate: 4 (float32) or 8 (float64)
           12  uint32    bytes per triangle index: 4 (uint32)
           16  uint64    mesh count
           24  uint64    total vertices
           32  uint64    total triangles
           40  uint64    offset of the range table
           48  uint64    offset of the vertices
           56  uint64    offset of the triangles
    ranges     uint64[mesh count][4]  vertex start, vertex count,
                                      triangle start, triangle count
    vertices   float32 or float64 [total vertices][3]
    triangles  uint32[total triangles][3], indices local to their mesh
    padding    to the next 64-byte boundary (the file size)

The exchange writes float64 by default. float32 is smaller, but rounding the
solids moves coplanar faces apart: a 600-pillar plate came back from the union
with 20 % more triangles (72 652 against 60 466) and a different surface,
while float64 reproduces the in-process union exactly.

Exit status: 0 done, 1 an exception (traceback on stderr), 3 MemoryError
(``MEMORY_MARKER`` on stderr). A native crash kills the process by signal
(POSIX) or exception code (Windows); faulthandler writes the Python stack to
stderr first.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np

MAGIC = b'VMMESH1\0'
HEADER_BYTES = 64
ALIGN = 64
JOB_FILE = 'job.json'
JOB_FORMAT = 1
#: Line the worker prints on MemoryError, read back by ``isolation.classify_exit``.
MEMORY_MARKER = 'VOXELMILL_WORKER_MEMORYERROR'
#: Solids per ``batch_boolean`` call in :func:`tree_union`.
DEFAULT_CHUNK = 64
#: Bounding boxes closer than this (mm) count as overlapping; merging two
#: disjoint solids into one cluster is harmless, missing a touch is not.
OVERLAP_EPS_MM = 1e-5

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MEMORY = 3


def _align(offset):
    return (offset + ALIGN - 1) // ALIGN * ALIGN


# --------------------------------------------------------------------------
# Mesh exchange

def mesh_arrays(solid, dtype=np.float64):
    """``(vertices (n, 3), triangles uint32 (m, 3))`` of a Manifold.

    A solid with extra vertex properties is exported with split vertices and
    merge vectors; those are folded back so the triangles index unique
    positions and the mesh stays closed.
    """
    mesh = solid.to_mesh64() if np.dtype(dtype) == np.float64 else solid.to_mesh()
    verts = np.asarray(mesh.vert_properties)[:, :3]
    tris = np.asarray(mesh.tri_verts, dtype=np.int64).reshape(-1, 3)
    merge_from = np.asarray(mesh.merge_from_vert, dtype=np.int64)
    if len(merge_from):
        remap = np.arange(len(verts), dtype=np.int64)
        remap[merge_from] = np.asarray(mesh.merge_to_vert, dtype=np.int64)
        tris = remap[tris]
        used = np.unique(tris)
        compact = np.full(len(verts), -1, dtype=np.int64)
        compact[used] = np.arange(len(used), dtype=np.int64)
        verts, tris = verts[used], compact[tris]
    return np.ascontiguousarray(verts, dtype=dtype), np.ascontiguousarray(tris, dtype=np.uint32)


def solid_from_arrays(verts, tris):
    """A Manifold from float32 or float64 vertices and uint32 triangles.

    manifold3d's binding refuses read-only arrays, so a memory-mapped view is
    copied here (Manifold copies the data again internally either way).
    """
    import manifold3d as m
    if np.asarray(verts).dtype == np.float32:
        return m.Manifold(m.Mesh(vert_properties=np.require(verts, np.float32, ('C', 'W')),
                                 tri_verts=np.require(tris, np.uint32, ('C', 'W'))))
    return m.Manifold(m.Mesh64(np.require(verts, np.float64, ('C', 'W')),
                               np.require(tris, np.uint64, ('C', 'W'))))


def write_vmmesh(path, meshes, dtype=np.float64):
    """Write ``[(vertices, triangles), ...]`` as one VMMESH1 file; returns its size."""
    dtype = np.dtype(dtype)
    if dtype not in (np.dtype(np.float32), np.dtype(np.float64)):
        raise ValueError(f'VMMESH1 vertices are float32 or float64, not {dtype}')
    vbytes = dtype.itemsize
    meshes = [(np.asarray(v, dtype=dtype).reshape(-1, 3),
               np.asarray(t, dtype=np.uint32).reshape(-1, 3)) for v, t in meshes]
    count = len(meshes)
    nverts = sum(len(v) for v, _ in meshes)
    ntris = sum(len(t) for _, t in meshes)
    ranges_at = _align(HEADER_BYTES)
    verts_at = _align(ranges_at + count * 32)
    tris_at = _align(verts_at + nverts * 3 * vbytes)
    size = _align(tris_at + ntris * 12)
    ranges = np.zeros((count, 4), dtype='<u8')
    vstart = tstart = 0
    for k, (v, t) in enumerate(meshes):
        ranges[k] = (vstart, len(v), tstart, len(t))
        vstart += len(v)
        tstart += len(t)
    widths = np.array([vbytes, 4], dtype='<u4')
    header = np.array([count, nverts, ntris, ranges_at, verts_at, tris_at], dtype='<u8')
    with open(path, 'wb') as f:
        f.write(MAGIC)
        f.write(widths.tobytes())
        f.write(header.tobytes())
        f.write(b'\0' * (ranges_at - HEADER_BYTES))
        f.write(ranges.tobytes())
        f.write(b'\0' * (verts_at - ranges_at - count * 32))
        for v, _ in meshes:
            f.write(np.ascontiguousarray(v, dtype=dtype.newbyteorder('<')).tobytes())
        f.write(b'\0' * (tris_at - verts_at - nverts * 3 * vbytes))
        for _, t in meshes:
            f.write(np.ascontiguousarray(t, dtype='<u4').tobytes())
        f.write(b'\0' * (size - tris_at - ntris * 12))
    return size


class VMMesh:
    """A memory-mapped VMMESH1 file; ``meshes`` are read-only views into it.

    Call :meth:`close` (or use it as a context manager) before deleting the
    file: Windows refuses to remove a mapped file.
    """

    def __init__(self, path):
        self.path = Path(path)
        raw = np.memmap(self.path, dtype=np.uint8, mode='r')
        if len(raw) < HEADER_BYTES or bytes(raw[:8]) != MAGIC:
            raise ValueError(f'{self.path} is not a VMMESH1 file')
        vbytes, ibytes = (int(x) for x in np.frombuffer(raw[8:16], dtype='<u4'))
        if vbytes not in (4, 8) or ibytes != 4:
            raise ValueError(f'{self.path}: unsupported VMMESH1 widths ({vbytes}, {ibytes})')
        count, nverts, ntris, ranges_at, verts_at, tris_at = (
            int(x) for x in np.frombuffer(raw[16:HEADER_BYTES], dtype='<u8'))
        end = tris_at + ntris * 12
        if end > len(raw) or verts_at + nverts * 3 * vbytes > tris_at:
            raise ValueError(f'{self.path} is truncated ({len(raw)} of {_align(end)} bytes)')
        ranges = np.frombuffer(raw[ranges_at:ranges_at + count * 32], dtype='<u8').reshape(count, 4)
        verts = np.frombuffer(raw[verts_at:verts_at + nverts * 3 * vbytes],
                              dtype='<f4' if vbytes == 4 else '<f8').reshape(nverts, 3)
        tris = np.frombuffer(raw[tris_at:end], dtype='<u4').reshape(ntris, 3)
        self._raw = raw
        self.meshes = [(verts[int(v0):int(v0 + vn)], tris[int(t0):int(t0 + tn)])
                       for v0, vn, t0, tn in ranges.tolist()]

    def solids(self):
        """Each mesh as a Manifold."""
        return [solid_from_arrays(v, t) for v, t in self.meshes]

    def close(self):
        self.meshes = []
        raw, self._raw = getattr(self, '_raw', None), None
        mapping = getattr(raw, '_mmap', None)
        if mapping is not None:
            try:
                mapping.close()
            except BufferError:
                pass  # a caller still holds a view; the mapping goes with it

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def write_solids(path, solids, dtype=np.float64):
    """Write Manifolds as one VMMESH1 file; returns its size."""
    return write_vmmesh(path, [mesh_arrays(solid, dtype) for solid in solids], dtype)


def read_solids(path):
    """The Manifolds stored in a VMMESH1 file (the file is closed afterwards)."""
    with VMMesh(path) as mapped:
        return mapped.solids()


# --------------------------------------------------------------------------
# Chunked tree union

def _boxes(solids):
    lo = np.empty((len(solids), 3), dtype=np.float64)
    hi = np.empty((len(solids), 3), dtype=np.float64)
    for k, solid in enumerate(solids):
        box = np.asarray(solid.bounding_box(), dtype=np.float64).reshape(2, 3)
        lo[k], hi[k] = box[0], box[1]
    return lo, hi


def _find(parent, k):
    root = k
    while parent[root] != root:
        root = parent[root]
    while parent[k] != root:
        parent[k], k = root, parent[k]
    return root


def overlap_clusters(lo, hi, eps=OVERLAP_EPS_MM):
    """Groups of box indices joined by overlap, by sweep and prune plus union-find.

    Sorted on the low x edge, each box tests (vectorized) only the boxes whose
    low x edge falls inside its own x span. Groups come back ordered by their
    smallest index, each sorted ascending, so the result is deterministic.
    """
    n = len(lo)
    parent = list(range(n))
    if n:
        order = np.lexsort((np.arange(n), lo[:, 0]))
        lo_x = lo[order, 0]
        ends = np.searchsorted(lo_x, hi[order, 0] + eps, side='right')
        lo_s, hi_s = lo[order], hi[order]
        for i in range(n):
            j0, j1 = i + 1, int(ends[i])
            if j1 <= j0:
                continue
            hit = np.all((lo_s[j0:j1, 1:] <= hi_s[i, 1:] + eps)
                         & (hi_s[j0:j1, 1:] + eps >= lo_s[i, 1:]), axis=1)
            a = _find(parent, int(order[i]))
            for j in (order[j0:j1][hit]).tolist():
                b = _find(parent, j)
                if a != b:
                    # Smaller index becomes the root, so roots do not depend
                    # on the sweep order.
                    if b < a:
                        a, b = b, a
                    parent[b] = a
    groups = {}
    for k in range(n):
        groups.setdefault(_find(parent, k), []).append(k)
    return [groups[root] for root in sorted(groups)]


def _morton_order(centers):
    """Indices of ``centers`` along a Z-order curve (ties by index)."""
    n = len(centers)
    if n < 2:
        return list(range(n))
    low, high = centers.min(axis=0), centers.max(axis=0)
    span = np.where(high > low, high - low, 1.0)
    q = np.clip(((centers - low) / span * 1023).astype(np.int64), 0, 1023)
    code = np.zeros(n, dtype=np.int64)
    for bit in range(10):
        for axis in range(3):
            code |= ((q[:, axis] >> bit) & 1) << (3 * bit + axis)
    return np.lexsort((np.arange(n), code)).tolist()


def _check(cancel):
    if cancel is not None:
        cancel.check()


def _union_cluster(solids, centers, chunk, cancel):
    import manifold3d as m
    level = [solids[k] for k in _morton_order(centers)]
    while len(level) > 1:
        joined = []
        for start in range(0, len(level), chunk):
            _check(cancel)
            part = level[start:start + chunk]
            joined.append(part[0] if len(part) == 1 else m.Manifold.batch_boolean(part, m.OpType.Add))
        level = joined
    return level[0]


def tree_union(solids, *, chunk=DEFAULT_CHUNK, cancel=None):
    """Union of ``solids`` without one huge ``batch_boolean`` call.

    Solids are grouped by overlapping bounding boxes. Each group is unioned in
    spatially sorted chunks of ``chunk`` solids, combined up a tree; groups
    whose boxes do not overlap cannot share material and are joined with
    ``Manifold.compose`` (no boolean at all).
    """
    import manifold3d as m
    solids = [s for s in solids if s is not None]
    if not solids:
        return m.Manifold()
    if len(solids) == 1:
        return solids[0]
    chunk = max(2, int(chunk))
    lo, hi = _boxes(solids)
    centers = (lo + hi) * 0.5
    parts = []
    for group in overlap_clusters(lo, hi):
        _check(cancel)
        if len(group) == 1:
            parts.append(solids[group[0]])
        else:
            parts.append(_union_cluster([solids[k] for k in group], centers[group], chunk, cancel))
    return parts[0] if len(parts) == 1 else m.Manifold.compose(parts)


# --------------------------------------------------------------------------
# Child entry

def _no_core_files():
    """A crash here is handled by the parent; a multi-GiB core file helps nobody."""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
    except (ImportError, ValueError, OSError):
        pass


def _not_dumpable():
    """Keep a deliberate test crash away from crash reporters (apport, systemd-coredump).

    A piped ``core_pattern`` runs the reporter whatever RLIMIT_CORE says; the
    kernel skips it for a process that is not dumpable.
    """
    if not sys.platform.startswith('linux'):
        return
    try:
        import ctypes
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE, 0
    except (OSError, AttributeError):
        pass


def _test_hook():
    """Simulated failures for tests; inert unless VOXELMILL_TEST_HOOKS=1."""
    if os.environ.get('VOXELMILL_TEST_HOOKS') != '1':
        return
    mode = os.environ.get('VOXELMILL_TEST_GEOMWORKER_CRASH', '')
    if mode in ('segv', 'abort'):
        _not_dumpable()
    if mode == 'segv':
        import faulthandler
        faulthandler._sigsegv()
    elif mode == 'abort':
        os.abort()
    elif mode == 'memoryerror':
        raise MemoryError('test hook')
    elif mode == 'oom':
        # Grow resident memory until the watchdog (or the address-space cap)
        # stops us; each block is written so it is really resident.
        import time
        held = []
        while True:
            block = np.empty(32 * 1024**2, dtype=np.uint8)
            block.fill(1)
            held.append(block)
            time.sleep(0.01)
    elif mode == 'hang':
        import time
        Path('worker.pid').write_text(str(os.getpid()))  # cwd is the job directory
        while True:
            time.sleep(0.05)


def run_job(job_dir):
    """Execute ``job_dir/job.json``; writes the output mesh named there."""
    import manifold3d as m
    job_dir = Path(job_dir)
    job = json.loads((job_dir / JOB_FILE).read_text())
    if job.get('format') != JOB_FORMAT:
        raise ValueError(f'unsupported geomworker job format {job.get("format")!r}')
    op = job['op']
    solids = read_solids(job_dir / job['inputs'])
    _test_hook()
    if op == 'union':
        result = tree_union(solids, chunk=int(job.get('chunk', DEFAULT_CHUNK)))
    elif op in ('subtract', 'intersect'):
        if len(solids) != 2:
            raise ValueError(f'{op} takes two meshes, got {len(solids)}')
        kind = m.OpType.Subtract if op == 'subtract' else m.OpType.Intersect
        result = m.Manifold.batch_boolean(solids, kind)
    else:
        raise ValueError(f'unknown geomworker op {op!r}')
    del solids
    status = result.status()
    if status != m.Error.NoError:
        raise ValueError(f'manifold status {status}')
    output = job_dir / job['output']
    partial = output.with_name(output.name + '.part')
    write_solids(partial, [result])
    os.replace(partial, output)


def main(argv=None):
    """``--geomworker <job_dir>`` entry; returns the exit status."""
    import faulthandler
    import traceback
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) != 1:
        sys.stderr.write('usage: voxelmill --geomworker JOB_DIR\n')
        return 2
    faulthandler.enable(file=sys.stderr, all_threads=True)
    _no_core_files()
    try:
        run_job(argv[0])
    except MemoryError:
        traceback.print_exc()
        sys.stderr.write(MEMORY_MARKER + '\n')
        sys.stderr.flush()
        return EXIT_MEMORY
    except BaseException:  # noqa: BLE001 -- everything is reported to the parent
        traceback.print_exc()
        sys.stderr.flush()
        return EXIT_ERROR
    return EXIT_OK
