"""Protected regions given as meshes, with a margin and a mode.

A keep-out is a closed or open mesh (a lumen, the middle-ear air) authored in
the input STL's own frame. It is moved onto the plate with the same matrix the
model got, then answers one question for any point: is it inside the mesh or
within ``margin_mm`` of its surface? What that means for a support depends on
the mode:

* ``contacts``: no contact tip lands there.
* ``anchors``: no model anchor lands there, and no route passes through it.
* ``both``: both of the above.
* ``fine_tip``: contacts are allowed, but only smallest-tip ones.

Distance is a KD-tree over a dense sampling of the surface, not a list of face
centroids, so a thin triangle or a large flat face cannot hide a point that is
a fraction of a millimetre from it. The sampling is a lattice no coarser than
``margin / 2``; the query radius grows by the lattice's own reach so the
answer errs toward blocking, never toward leaving a gap. Points inside a
closed mesh are found by slicing it, which is why an open mesh only blocks
its surface.
"""
from __future__ import annotations

import math

import numpy as np

from .contracts import CancellationToken, VoxelMillError

MODES = ('contacts', 'anchors', 'both', 'fine_tip')
#: Modes that keep a model anchor, or a route, out of the region.
ANCHOR_MODES = frozenset({'anchors', 'both'})
CONTACT_MODES = frozenset({'contacts', 'both'})
#: Surface sample cap; past it the lattice coarsens and the report says so.
MAX_SAMPLES = 6_000_000
#: Finest lattice used for a zero or tiny margin.
MIN_SPACING_MM = 0.1
#: Most pixels per side in the slice used for the inside test.
MAX_SLICE_SIDE = 3072


def _sample_surface(triangles, spacing, cancel):
    """Lattice points over every triangle, at most ``spacing`` apart along an edge.

    Returns ``(points, spacing_used)``. The lattice is deterministic, so two
    runs on one mesh give the same blocks.
    """
    triangles = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    edges = np.stack([np.linalg.norm(triangles[:, (i + 1) % 3] - triangles[:, i], axis=1)
                      for i in range(3)], axis=1)
    longest = edges.max(axis=1)
    while True:
        divisions = np.maximum(1, np.ceil(longest / spacing)).astype(np.int64)
        total = int(((divisions + 1) * (divisions + 2) // 2).sum())
        if total <= MAX_SAMPLES:
            break
        spacing *= 1.5
    blocks = []
    for count in np.unique(divisions):
        cancel.check()
        chosen = triangles[divisions == count]
        i, j = np.meshgrid(np.arange(count + 1), np.arange(count + 1), indexing='ij')
        keep = i + j <= count
        u, v = i[keep] / count, j[keep] / count
        weights = np.stack([1.0 - u - v, u, v], axis=1)
        blocks.append(np.einsum('kb,tbc->tkc', weights, chosen).reshape(-1, 3))
    return np.concatenate(blocks), float(spacing)


class _Region:
    """One transformed keep-out mesh: a surface tree plus an inside test."""

    def __init__(self, triangles, margin_mm, mode, *, path=None, cancel=None):
        from scipy.spatial import cKDTree
        cancel = cancel or CancellationToken()
        self.path, self.margin, self.mode = path, float(margin_mm), mode
        spacing = self.margin / 2 if self.margin > 2 * MIN_SPACING_MM else MIN_SPACING_MM
        triangles = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        self.triangles = triangles
        points, self.spacing = _sample_surface(triangles, spacing, cancel)
        self.tree = cKDTree(points)
        # The nearest sample is never closer than the surface, and can be this
        # much farther: the circumradius of the lattice's triangle.
        self.reach = self.margin + self.spacing / math.sqrt(3)
        flat = triangles.reshape(-1, 3)
        self.low, self.high = flat.min(axis=0), flat.max(axis=0)
        self._native = None
        self.cancel = cancel

    def near(self, points):
        distance = self.tree.query(points, distance_upper_bound=self.reach)[0]
        near = np.isfinite(distance)
        remaining = np.flatnonzero(~near)
        if len(remaining):
            near[remaining] = self._inside(points[remaining])
        return near

    def _inside(self, points):
        """Closed-mesh containment by slicing, only for points in the bounding box."""
        result = np.zeros(len(points), dtype=bool)
        box = (points >= self.low).all(axis=1) & (points <= self.high).all(axis=1)
        candidates = np.flatnonzero(box)
        if not len(candidates):
            return result
        if self._native is None:
            from . import _native
            self._native = _native.Rasterizer(
                np.ascontiguousarray(self.triangles, dtype=np.float32), self.cancel.check)
        pitch = max(self.spacing, MIN_SPACING_MM)
        size = self.high[:2] - self.low[:2]
        pitch = max(pitch, float(size.max()) / MAX_SLICE_SIDE)
        width, height = (int(math.ceil(v / pitch)) + 2 for v in size)
        x0, y0 = float(self.low[0]) - pitch, float(self.low[1]) - pitch
        slab = np.floor(points[candidates, 2] / pitch).astype(np.int64)
        for level in np.unique(slab):
            self.cancel.check()
            chosen = candidates[slab == level]
            z = float(np.clip((level + 0.5) * pitch, self.low[2], self.high[2]))
            mask = self._native.slice(z, width, height, x0, y0, pitch, pitch,
                                      self.cancel.check, 'nonzero')['mask']
            col = np.floor((points[chosen, 0] - x0) / pitch).astype(np.int64)
            row = np.floor((points[chosen, 1] - y0) / pitch).astype(np.int64)
            valid = (col >= 0) & (col < width) & (row >= 0) & (row < height)
            hit = np.zeros(len(chosen), dtype=bool)
            hit[valid] = mask[row[valid], col[valid]] != 0
            result[chosen] = hit
        return result


def _as_points(points):
    points = np.asarray(points, dtype=float)
    if points.size == 0:
        return points.reshape(0, 3)
    return points.reshape(-1, 3)


class KeepOuts:
    """A set of keep-out regions, queried as masks over an ``(n, 3)`` point array."""

    def __init__(self, regions=()):
        self.regions = list(regions)

    def __bool__(self):
        return bool(self.regions)

    def __len__(self):
        return len(self.regions)

    @classmethod
    def load(cls, specs, transform=None, *, budget=None, cancel=None):
        """Read each ``{'path', 'margin_mm', 'mode'}`` and move it onto the plate.

        ``transform`` is the 4x4 placement matrix of the primary part
        (rotation, scale, mirror, centring and lift), so a keep-out authored
        in the input STL's frame lines up with the placed model.
        """
        from .mesh import open_stl
        cancel = cancel or CancellationToken()
        matrix = None if transform is None else np.asarray(transform, dtype=float)
        if matrix is not None and matrix.shape != (4, 4):
            raise VoxelMillError('invalid_keepout', 'A keep-out transform needs a 4x4 matrix')
        regions = []
        for spec in specs or ():
            mode = spec.get('mode', 'both')
            margin = float(spec.get('margin_mm', 0.5))
            if mode not in MODES:
                raise VoxelMillError('invalid_keepout', f'Keep-out mode must be one of {MODES}, got {mode!r}')
            if not math.isfinite(margin) or margin < 0:
                raise VoxelMillError('invalid_keepout', 'Keep-out margin must be a finite number of mm, 0 or more')
            try:
                with open_stl(spec['path'], budget, cancel) as mesh:
                    triangles = np.array(mesh.triangles, dtype=np.float64).reshape(-1, 3, 3)
            except VoxelMillError:
                raise
            except OSError as error:
                raise VoxelMillError('invalid_keepout', f"Cannot read keep-out mesh {spec['path']}: {error}") from error
            if not len(triangles):
                raise VoxelMillError('invalid_keepout', f"Keep-out mesh {spec['path']} has no triangles")
            if matrix is not None:
                flat = triangles.reshape(-1, 3)
                flat = flat @ matrix[:3, :3].T + matrix[:3, 3]
                triangles = flat.reshape(-1, 3, 3)
            regions.append(_Region(triangles, margin, mode, path=str(spec['path']), cancel=cancel))
        return cls(regions)

    @classmethod
    def from_marks(cls, points, radius_mm, mode='anchors'):
        """Painted marks as a keep-out: each is a ball of ``radius_mm``."""
        points = _as_points(points)
        if not len(points):
            return cls()
        region = _Region.__new__(_Region)
        from scipy.spatial import cKDTree
        region.path, region.margin, region.mode = None, float(radius_mm), mode
        region.spacing, region.reach = 0.0, float(radius_mm)
        region.tree = cKDTree(points)
        region.triangles = None
        region.low = region.high = None
        region._native, region.cancel = None, CancellationToken()
        region._inside = lambda pts: np.zeros(len(pts), dtype=bool)
        return cls([region])

    def merged(self, other):
        """These regions followed by ``other``'s; either may be ``None``."""
        if not other:
            return self
        if not self:
            return other
        return KeepOuts(self.regions + other.regions)

    def _any(self, points, modes):
        points = _as_points(points)
        result = np.zeros(len(points), dtype=bool)
        if not len(points):
            return result
        for region in self.regions:
            if region.mode in modes:
                pending = np.flatnonzero(~result)
                if len(pending):
                    result[pending] = region.near(points[pending])
        return result

    def blocks_contact(self, points):
        """True where no contact tip may land."""
        return self._any(points, CONTACT_MODES)

    def blocks_anchor(self, points):
        """True where no model anchor may land."""
        return self._any(points, ANCHOR_MODES)

    def blocks_route(self, points):
        """True where a support shaft may not pass: the anchor-covering modes."""
        return self._any(points, ANCHOR_MODES)

    def blocking_region(self, point, modes=ANCHOR_MODES):
        """Which region blocks ``point`` under ``modes``, as report data, or None.

        Painted marks (a region without a path, see :meth:`from_marks`) are
        ``{'kind': 'blocked paint', 'nearest_mark_mm'}``; a mesh is
        ``{'kind': 'keep-out', 'index', 'path', 'mode'}``, where ``index``
        counts mesh keep-outs only, in the order they were given.
        """
        points = _as_points(point)[:1]
        mesh_index = 0
        for region in self.regions:
            painted = region.path is None
            if region.mode in modes and bool(region.near(points)[0]):
                if painted:
                    _, nearest = region.tree.query(points[0])
                    mark = region.tree.data[int(nearest)]
                    return {'kind': 'blocked paint',
                            'nearest_mark_mm': [round(float(v), 4) for v in mark]}
                return {'kind': 'keep-out', 'index': mesh_index, 'path': region.path,
                        'mode': region.mode}
            mesh_index += 0 if painted else 1
        return None

    def fine_tip_only(self, points):
        """True where a contact is allowed but only with the smallest tip."""
        return self._any(points, frozenset({'fine_tip'}))

    def describe(self):
        return [{'path': region.path, 'margin_mm': region.margin, 'mode': region.mode,
                 'surface_spacing_mm': region.spacing,
                 'triangles': None if region.triangles is None else int(len(region.triangles))}
                for region in self.regions]


def contact_blocked(points, *, paint=None, spacing_mm=None, keepouts=None,
                    removed_contacts=None, removal_radius_mm=None):
    """Which ``points`` a keepout of each kind covers, as ``{paint, mesh, removed, any}``.

    The same tests island correction and the display_model exemptions apply
    to an island birth: within half a support spacing of a blocked paint mark,
    where a keep-out forbids contacts, or within the removal radius (half a
    spacing unless given) of a contact the user removed. Each value is a bool
    array over ``points``; a context that is not given blocks nothing.
    """
    points = _as_points(points)
    count = len(points)
    result = {key: np.zeros(count, dtype=bool) for key in ('paint', 'mesh', 'removed')}
    if count:
        if paint is not None and spacing_mm:
            from .paint import blocked_by_paint, normalize_paint
            paint = normalize_paint(paint)
            if paint['blocked']:
                result['paint'] = np.asarray(
                    blocked_by_paint(points, paint, float(spacing_mm)), dtype=bool)
        if keepouts:
            result['mesh'] = np.asarray(keepouts.blocks_contact(points), dtype=bool)
        removed = _as_points(removed_contacts if removed_contacts is not None else ())
        radius = (float(removal_radius_mm) if removal_radius_mm is not None
                  else (float(spacing_mm) / 2 if spacing_mm else 0.0))
        if len(removed) and radius > 0:
            from scipy.spatial import cKDTree
            distance = cKDTree(removed).query(points, distance_upper_bound=radius)[0]
            result['removed'] = np.isfinite(distance)
    result['any'] = result['paint'] | result['mesh'] | result['removed']
    return result
