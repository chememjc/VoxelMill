"""Scalar kernels of the support bracing loops, native with a Python reference.

``supports._brace_clear`` and the segment loops of ``supports._brace`` spent most
of their time in per-call numpy overhead on tiny arrays (115 000 calls, 100 us
each). The loops are ported to ``_native`` (``native/supports_kernels.cpp``);
this module holds the numpy/Python originals beside them, with the same
signatures, so that

* a build without the new functions still works (``native_enabled`` is false),
* ``VOXELMILL_PURE_PYTHON_KERNELS=1`` selects the reference path, and
* tests compare the two paths bit for bit on randomized inputs.

Production uses the native path. The reference path computes vector norms as a
plain left-to-right sum of squares, as the native code does: ``np.linalg.norm``
on a short vector calls a BLAS dot whose last bit depends on the CPU kernel and
on the array's alignment, which no port can reproduce.
"""
from __future__ import annotations

import importlib
import math
import os

import numpy as np

_loaded: list = []


_NATIVE_NAMES = ('brace_clear_scan', 'cone_candidates', 'cone_crossing', 'owners_disjoint')

#: Set to False (or export ``VOXELMILL_PURE_PYTHON_KERNELS=1``) to run the
#: Python reference. Only tests and debugging need it.
USE_NATIVE = os.environ.get('VOXELMILL_PURE_PYTHON_KERNELS', '') not in ('1', 'true', 'yes')


def _module():
    """The extension, imported on first use (the GUI cold start must not load it)."""
    if not _loaded:
        try:
            _loaded.append(importlib.import_module(__package__ + '._native'))
        except ImportError:  # pragma: no cover - the extension is required elsewhere
            _loaded.append(None)
    return _loaded[0]


_available: list = []


def native_available():
    if not _available:
        module = _module()
        _available.append(module is not None and all(hasattr(module, name) for name in _NATIVE_NAMES))
    return _available[0]


def native_enabled():
    return USE_NATIVE and native_available()


def _norm2(x, y):
    return math.sqrt(x * x + y * y)


def _norm3(x, y, z):
    return math.sqrt((x * x + y * y) + z * z)


# ---------------------------------------------------------------------------
# brace_clear_scan

def brace_clear_scan_python(ptr, lo, hi, x0, y0, dx, dy, width, height, z0, dz, start, end,
                            reach, reach2, allowance, allowance2, hdiag, length2, want_hits):
    """Reference of :func:`brace_clear_scan`; the array part of ``_brace_clear``."""
    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)
    bx0, bx1 = min(start[0], end[0]) - reach, max(start[0], end[0]) + reach
    by0, by1 = min(start[1], end[1]) - reach, max(start[1], end[1]) + reach
    c0 = max(0, int(math.floor((bx0 - x0) / dx)))
    c1 = min(width, int(math.ceil((bx1 - x0) / dx)))
    r0 = max(0, int(math.floor((by0 - y0) / dy)))
    r1 = min(height, int(math.ceil((by1 - y0) / dy)))
    empty = (np.empty(0, np.int64), np.empty(0), np.empty(0), np.empty(0), np.empty(0))
    if c1 <= c0 or r1 <= r0:
        return (0, *empty)
    rows, cols = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
    rows, cols = rows.ravel(), cols.ravel()
    px = x0 + (cols + .5) * dx
    py = y0 + (rows + .5) * dy
    direction = end[:2] - start[:2]
    pad = np.full(len(px), reach)
    if length2 <= 1e-20:
        lateral = np.hypot(px - start[0], py - start[1])
        keep = lateral <= allowance
        t0 = np.zeros(len(px))
        t1 = np.ones(len(px))
        nearest = np.maximum(0.0, lateral - hdiag)
        pad = np.sqrt(np.maximum(0.0, reach2 - np.minimum(nearest, reach) ** 2))
    else:
        t = ((px - start[0]) * direction[0] + (py - start[1]) * direction[1]) / length2
        distance2 = (px - (start[0] + t * direction[0])) ** 2 + (py - (start[1] + t * direction[1])) ** 2
        keep = distance2 <= allowance2
        span = np.sqrt(np.maximum(0.0, allowance2 - distance2) / length2)
        t0, t1 = np.maximum(0.0, t - span), np.minimum(1.0, t + span)
        keep &= t0 <= t1
    if not keep.any():
        return (0, *empty)
    rows, cols, px, py, t0, t1 = rows[keep], cols[keep], px[keep], py[keep], t0[keep], t1[keep]
    pad = pad[keep]
    z_a = start[2] + t0 * (end[2] - start[2])
    z_b = start[2] + t1 * (end[2] - start[2])
    z_lo, z_hi = np.minimum(z_a, z_b) - pad, np.maximum(z_a, z_b) + pad
    if length2 > 1e-20:
        # A slanted strut: the heights at which the vertical line through a
        # cell centre comes within ``allowance`` (reach plus the half cell
        # diagonal) of the strut. The capsule is convex, so that is one
        # interval: its cylinder part and its two end spheres.
        d0, d1 = float(direction[0]), float(direction[1])
        d2 = float(end[2] - start[2])
        dd = (d0 * d0 + d1 * d1) + d2 * d2
        wx, wy = px - start[0], py - start[1]
        k = wx * d0 + wy * d1
        c_lo = np.full(len(px), np.inf)
        c_hi = np.full(len(px), -np.inf)
        qa = length2 / dd
        qb = -2.0 * k * d2 / dd
        qc = ((wx * wx + wy * wy) - k * k / dd) - allowance2
        disc = qb * qb - 4.0 * qa * qc
        real = disc >= 0.0
        root = np.sqrt(np.where(real, disc, 0.0))
        u_lo, u_hi = (-qb - root) / (2.0 * qa), (-qb + root) / (2.0 * qa)
        if d2 > 0.0:
            u_lo, u_hi = np.maximum(u_lo, -k / d2), np.minimum(u_hi, (dd - k) / d2)
            inside = real
        elif d2 < 0.0:
            u_lo, u_hi = np.maximum(u_lo, (dd - k) / d2), np.minimum(u_hi, -k / d2)
            inside = real
        else:
            inside = real & (k >= 0.0) & (k <= dd)
        inside &= u_lo <= u_hi
        c_lo = np.where(inside, start[2] + u_lo, c_lo)
        c_hi = np.where(inside, start[2] + u_hi, c_hi)
        for cx, cy, cz in ((start[0], start[1], start[2]), (end[0], end[1], end[2])):
            ex, ey = px - cx, py - cy
            h = ex * ex + ey * ey
            near = h <= allowance2
            half = np.sqrt(np.where(near, allowance2 - h, 0.0))
            c_lo = np.where(near, np.minimum(c_lo, cz - half), c_lo)
            c_hi = np.where(near, np.maximum(c_hi, cz + half), c_hi)
        z_lo = np.maximum(z_lo, c_lo)
        z_hi = np.minimum(z_hi, c_hi)
        inside = z_lo <= z_hi
        rows, cols, px, py, z_lo, z_hi = (rows[inside], cols[inside], px[inside], py[inside],
                                          z_lo[inside], z_hi[inside])
    lo_q = np.maximum(0, np.floor((z_lo - z0) / dz).astype(np.int64))
    hi_q = np.floor((z_hi - z0) / dz).astype(np.int64) + 1
    columns = rows * width + cols
    first, stop = ptr[columns].astype(np.int64), ptr[columns + 1].astype(np.int64)
    counts = stop - first
    hit = np.zeros(len(columns), dtype=bool)
    live = (hi_q > lo_q) & (counts > 0)
    for step in range(int(counts[live].max()) if live.any() else 0):
        index = first + step
        valid = live & (index < stop)
        safe = np.where(valid, index, 0)
        hit |= valid & (lo[safe] < hi_q) & (hi[safe] > lo_q)
    if not hit.any():
        return (0, *empty)
    if not want_hits:
        return (1, *empty)
    where = np.flatnonzero(hit)
    return (2, columns[where].astype(np.int64), px[where], py[where], z_lo[where], z_hi[where])


def brace_clear_scan(ptr, lo, hi, x0, y0, dx, dy, width, height, z0, dz, start, end,
                     reach, reach2, allowance, allowance2, hdiag, length2, want_hits):
    """Scan the column cells a strut touches against the occupancy runs.

    Returns ``(status, columns, px, py, z_lo, z_hi)``: status 0 when no cell
    holds material in the strut's Z span, 1 when one does and ``want_hits`` is
    false, 2 with every such cell (row-major order) when ``want_hits`` is true.
    """
    args = (ptr, lo, hi, x0, y0, dx, dy, width, height, z0, dz, start, end,
            reach, reach2, allowance, allowance2, hdiag, length2, want_hits)
    if native_enabled():
        return _module().brace_clear_scan(*args)
    return brace_clear_scan_python(*args)


# ---------------------------------------------------------------------------
# cone kernels

def cone_points_python(origin, start, end, tangent):
    """Points on a segment meeting a cone below ``origin`` (plain float math)."""
    ox, oy, oz = (float(start[k]) - float(origin[k]) for k in range(3))
    dx, dy, dz = (float(end[k]) - float(start[k]) for k in range(3))
    t2 = tangent * tangent
    a = t2 * dx * dx + t2 * dy * dy - dz * dz
    b = 2 * (t2 * ox * dx + t2 * oy * dy - oz * dz)
    c = t2 * ox * ox + t2 * oy * oy - oz * oz
    if abs(a) < 1e-12:
        roots = [-c / b] if abs(b) > 1e-12 else ([0., 1.] if abs(c) < 1e-10 else [])
    else:
        discriminant = b * b - 4 * a * c
        if discriminant < -1e-10:
            return []
        root = math.sqrt(max(0., discriminant))
        roots = [(-b - root) / (2 * a), (-b + root) / (2 * a)]
    points = []
    for t in roots:
        if -1e-9 <= t <= 1 + 1e-9:
            m = min(1., max(0., t))
            point = (float(start[0]) + m * dx, float(start[1]) + m * dy, float(start[2]) + m * dz)
            if float(origin[2]) - point[2] > 1e-6:
                points.append(point)
    return points


def _npmax(a, b):
    return float(np.maximum(a, b))


def _npmin(a, b):
    return float(np.minimum(a, b))


def _owned(ptr, flat, index, owners):
    return any(int(flat[k]) in owners for k in range(int(ptr[index]), int(ptr[index + 1])))


def cone_candidates_python(start, end, owner_ptr, owner_flat, n, owner, origin, tangent, max_distance):
    distances, indices, points = [], [], []
    origin = [float(v) for v in origin]
    for i in range(n):
        if _owned(owner_ptr, owner_flat, i, {int(owner)}):
            continue
        a, b = start[i], end[i]
        gx = _npmax(_npmax(_npmin(a[0], b[0]) - origin[0], origin[0] - _npmax(a[0], b[0])), 0.0)
        gy = _npmax(_npmax(_npmin(a[1], b[1]) - origin[1], origin[1] - _npmax(a[1], b[1])), 0.0)
        if _norm2(gx, gy) > max_distance:
            continue
        for point in cone_points_python(origin, a, b, tangent):
            d = _norm3(point[0] - origin[0], point[1] - origin[1], point[2] - origin[2])
            if _norm2(point[0] - origin[0], point[1] - origin[1]) <= max_distance + 1e-8:
                distances.append(d)
                indices.append(i)
                points.append(point)
    return (np.array(distances, dtype=float), np.array(indices, dtype=np.int64),
            np.array(points, dtype=float).reshape(-1, 3))


def cone_candidates(start, end, owner_ptr, owner_flat, n, owner, origin, tangent, max_distance):
    """Cone crossings of the segments the owner does not own, near ``origin``.

    ``start`` and ``end`` are ``(capacity, 3)`` arrays whose first ``n`` rows are
    live; ``owner_ptr``/``owner_flat`` list each segment's owners CSR-style.
    Returns ``(distance, segment index, point)`` arrays in segment order.
    """
    args = (start, end, owner_ptr, owner_flat, n, owner, origin, tangent, max_distance)
    if native_enabled():
        return _module().cone_candidates(*args)
    return cone_candidates_python(*args)


def cone_crossing_python(start, end, owner_ptr, owner_flat, n, skip, apex, tangent, limit, direction):
    skip = {int(v) for v in skip}
    apex = [float(v) for v in apex]
    direction = [float(v) for v in direction]
    for i in range(n):
        if _owned(owner_ptr, owner_flat, i, skip):
            continue
        for point in cone_points_python(apex, start[i], end[i], tangent):
            delta = [point[k] - apex[k] for k in range(3)]
            length = _norm3(*delta)
            if length < limit - 1e-7:
                unit = [delta[k] / length for k in range(3)]
                if _norm3(*(unit[k] - direction[k] for k in range(3))) < 1e-7:
                    return True
    return False


def cone_crossing(start, end, owner_ptr, owner_flat, n, skip, apex, tangent, limit, direction):
    """Whether a cone point of a segment not owned by ``skip`` lies on ``direction``.

    The point must be nearer to ``apex`` than ``limit`` and its direction from
    the apex within 1e-7 of ``direction``.
    """
    args = (start, end, owner_ptr, owner_flat, n, skip, apex, tangent, limit, direction)
    if native_enabled():
        return _module().cone_crossing(*args)
    return cone_crossing_python(*args)


def owners_disjoint_python(owner_ptr, owner_flat, n, skip):
    skip = {int(v) for v in skip}
    return np.array([i for i in range(n) if not _owned(owner_ptr, owner_flat, i, skip)], dtype=np.int64)


def owners_disjoint(owner_ptr, owner_flat, n, skip):
    """Indices of segments whose owners share nothing with ``skip``."""
    if native_enabled():
        return _module().owners_disjoint(owner_ptr, owner_flat, n, skip)
    return owners_disjoint_python(owner_ptr, owner_flat, n, skip)


# ---------------------------------------------------------------------------
# Segment table

class SegmentStore(list):
    """The brace segment list with an array mirror for the kernels.

    A list of segment dicts (``start``, ``end``, ``edge``, ``owners``) whose
    geometry, edge radius and owner sets are also kept in growable numpy
    arrays, so the kernels read them without rebuilding a list per call. Only
    ``append`` and ``pop`` are supported, which is all ``_brace`` uses.
    """

    def __init__(self):
        super().__init__()
        self._capacity = 256
        self._start = np.empty((self._capacity, 3))
        self._end = np.empty((self._capacity, 3))
        self._radius = np.empty(self._capacity)
        self._ids = np.empty(self._capacity, dtype=np.int64)
        self._ptr = np.zeros(self._capacity + 1, dtype=np.int64)
        self._flat = np.empty(1024, dtype=np.int64)

    def append(self, segment):
        n = len(self)
        super().append(segment)
        if n == self._capacity:
            self._capacity *= 2
            self._start = np.resize(self._start, (self._capacity, 3))
            self._end = np.resize(self._end, (self._capacity, 3))
            self._radius = np.resize(self._radius, self._capacity)
            self._ids = np.resize(self._ids, self._capacity)
            ptr = np.zeros(self._capacity + 1, dtype=np.int64)
            ptr[:n + 1] = self._ptr[:n + 1]
            self._ptr = ptr
        self._start[n] = segment['start']
        self._end[n] = segment['end']
        self._radius[n] = segment['edge'].radius_mm
        self._ids[n] = id(segment)
        owners = sorted(segment['owners'])
        used = int(self._ptr[n])
        if used + len(owners) > len(self._flat):
            self._flat = np.resize(self._flat, max(2 * len(self._flat), used + len(owners)))
        self._flat[used:used + len(owners)] = owners
        self._ptr[n + 1] = used + len(owners)

    def index_of(self, segment):
        """Position of ``segment`` by identity."""
        found = np.flatnonzero(self._ids[:len(self)] == id(segment))
        if not len(found):
            raise ValueError('segment is not in the store')
        return int(found[0])

    def pop(self, index=-1):
        n = len(self)
        if index < 0:
            index += n
        segment = super().pop(index)
        lo, hi = int(self._ptr[index]), int(self._ptr[index + 1])
        used = int(self._ptr[n])
        self._flat[lo:used - (hi - lo)] = self._flat[hi:used].copy()
        for array in (self._start, self._end, self._radius, self._ids):
            array[index:n - 1] = array[index + 1:n].copy()
        self._ptr[index + 1:n] = self._ptr[index + 2:n + 1] - (hi - lo)
        return segment

    @property
    def starts(self):
        return self._start

    @property
    def ends(self):
        return self._end

    @property
    def radii(self):
        return self._radius[:len(self)]

    @property
    def owner_ptr(self):
        return self._ptr

    @property
    def owner_flat(self):
        return self._flat

    def extend(self, *_):
        raise NotImplementedError

    insert = remove = clear = __delitem__ = __setitem__ = __iadd__ = extend  # type: ignore[assignment]
