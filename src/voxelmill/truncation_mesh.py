"""Meshes of the volume removed by island truncation.

Input islands are ``(record, runs)`` pairs.  ``record`` is a dict with at least
``id`` and ``reason`` ('threshold', 'keepout', 'remaining'); ``runs`` yields
``(layer_index, rows, starts, ends)`` with half-open ``[start, end)`` column runs
in the raster grid's crop coordinates.  Pixel (row, col) of layer k covers
``x in [x0+col*dx, x0+(col+1)*dx]``, ``y in [y0+row*dy, ...]`` and
``z in [k*h, (k+1)*h]``.

``VoxelVolume`` semantics (native/voxel.cpp): the origin ``(x0, y0, z0)`` is the
low *corner* of voxel (0,0,0), vertices are ``origin + index*pitch``, and the
volume already keeps an internal empty border, so surface extraction never
touches the edge.  We still add one voxel of explicit padding so that
well-composedness repair can grow in every direction without being blocked.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .contracts import CancellationToken, ResourceBudget, VoxelMillError, no_progress

DEFAULT_MAX_VOXELS = 200_000_000
SMOOTH_DEFAULTS = {'iterations': 10, 'lam': 0.5, 'mu': -0.53}
REASONS = ('threshold', 'keepout', 'remaining')


class IslandMeshes(dict):
    """``{reason: (n,3,3) float32}`` with per-island ``stats`` attached."""
    stats: list


def _runs_list(runs):
    out = []
    for layer, rows, starts, ends in runs:
        rows = np.asarray(rows, dtype=np.int64)
        if not len(rows):
            continue
        out.append((int(layer), rows, np.asarray(starts, dtype=np.int64), np.asarray(ends, dtype=np.int64)))
    return out


def _fits(n, budget, max_voxels):
    if n > max_voxels:
        return False
    if budget is not None:
        try:
            budget.require(int(n) + 1024**2, 'truncation volume')
        except VoxelMillError:
            return False
    return True


def _layer_mask(entry, r0, c0, ny, nx):
    _, rows, starts, ends = entry
    diff = np.zeros((ny, nx + 1), dtype=np.int16)
    np.add.at(diff, (rows - r0, starts - c0), 1)
    np.add.at(diff, (rows - r0, ends - c0), -1)
    return np.cumsum(diff[:, :nx], axis=1) > 0


def _island_mesh(record, runs, grid, h, style, budget, cancel, max_voxels, smooth):
    from . import _native
    from .repair import _taubin
    entries = _runs_list(runs)
    if not entries:
        return None
    r0 = min(int(e[1].min()) for e in entries)
    r1 = max(int(e[1].max()) for e in entries) + 1
    c0 = min(int(e[2].min()) for e in entries)
    c1 = max(int(e[3].max()) for e in entries)
    k0 = min(e[0] for e in entries)
    k1 = max(e[0] for e in entries) + 1
    pixels = sum(int((e[3] - e[2]).sum()) for e in entries)
    w, hh, d = c1 - c0, r1 - r0, k1 - k0
    f = [1, 1, 1]
    dims = lambda: [math.ceil(v / s) for v, s in zip((w, hh, d), f)]  # noqa: E731
    while True:
        nx, ny, nz = dims()
        if _fits((nx + 2) * (ny + 2) * (nz + 2), budget, max_voxels):
            break
        largest = max(range(3), key=lambda i: dims()[i])
        if dims()[largest] <= 1:
            raise VoxelMillError('memory_budget', 'Truncation island cannot fit the working memory budget',
                                 {'island': record.get('id')})
        f[largest] += 1
    downsampled = f != [1, 1, 1]
    nx, ny, nz = dims()
    # One explicit voxel of empty padding on every side.
    PX, PY, PZ = nx + 2, ny + 2, nz + 2
    px, py, pz = grid.dx * f[0], grid.dy * f[1], h * f[2]
    ox = grid.x0 + c0 * grid.dx - px
    oy = grid.y0 + r0 * grid.dy - py
    oz = k0 * h - pz
    volume = _native.VoxelVolume(PX, PY, PZ, float(ox), float(oy), float(oz), float(px), float(py), float(pz))
    by_layer = {}
    for e in entries:
        by_layer.setdefault(e[0], []).append(e)
    slices = {}
    for k, group in by_layer.items():
        cancel.check()
        mask = np.zeros((hh, w), dtype=bool)
        for e in group:
            mask |= _layer_mask(e, r0, c0, hh, w)
        py_, px_ = ny * f[1] - hh, nx * f[0] - w
        padded = np.pad(mask, ((0, py_), (0, px_)))
        pooled = padded.reshape(ny, f[1], nx, f[0]).any(axis=(1, 3))
        zi = (k - k0) // f[2]
        slices[zi] = slices.get(zi, np.zeros((ny, nx), dtype=bool)) | pooled
    for zi, mask in slices.items():
        full = np.zeros((PY, PX), dtype=np.uint8)
        full[1:ny + 1, 1:nx + 1] = mask
        volume.set_slice(zi + 1, full)
    original = volume.occupied()
    composed = volume.make_well_composed(64, lambda *a: cancel.check())
    if composed['boundary_blocked']:
        raise VoxelMillError('truncation_boundary', 'Well-composedness repair reached the volume border',
                             {'island': record.get('id')})
    added = int(composed['added_voxels'])
    vertices, faces = volume.extract_surface(lambda *a: cancel.check())
    if not len(faces):
        return None
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    displacement = 0.0
    if style == 'smoothed':
        limit = smooth.get('max_displacement', 0.5 * max(grid.dx, grid.dy, h))
        vertices, displacement = _taubin(vertices, faces, int(smooth['iterations']),
                                         float(smooth['lam']), float(smooth['mu']), float(limit))
    triangles = vertices[faces].astype(np.float32)
    return triangles, {
        'id': record.get('id'), 'reason': record.get('reason'), 'triangles': int(len(triangles)),
        'bbox': [triangles.reshape(-1, 3).min(axis=0).tolist(), triangles.reshape(-1, 3).max(axis=0).tolist()],
        'downsampled': downsampled, 'pool_factors': list(f), 'pixels': pixels,
        'volume_mm3': pixels * grid.dx * grid.dy * h, 'voxels': int(original),
        'well_composed_added_voxels': added, 'max_displacement_mm': displacement,
    }


def island_meshes(islands, grid, layer_height, *, style='blocks', budget=None, cancel=None,
                  progress=no_progress, max_voxels=DEFAULT_MAX_VOXELS, smoothing=None):
    """Return ``IslandMeshes``: ``{reason: (n,3,3) float32}`` plus ``.stats``.

    ``style='blocks'`` is the raw voxel boundary; ``'smoothed'`` applies Taubin
    smoothing capped at ``max_displacement`` (default 0.5 x the largest pitch).
    Islands whose crop exceeds ``max_voxels`` or the budget are OR-pooled by an
    integer factor (``downsampled=True``, the mesh then only covers a superset).
    Well-composedness additions are reported per island, never fatal.
    """
    if style not in ('blocks', 'smoothed'):
        raise VoxelMillError('invalid_style', f'Unknown truncation mesh style {style!r}')
    cancel = cancel or CancellationToken()
    smooth = {**SMOOTH_DEFAULTS, **(smoothing or {})}
    groups, stats = {}, []
    islands = list(islands)
    for n, (record, runs) in enumerate(islands):
        cancel.check()
        result = _island_mesh(record, runs, grid, float(layer_height), style, budget, cancel, max_voxels, smooth)
        progress('truncation_mesh', n + 1, len(islands))
        if result is None:
            continue
        triangles, stat = result
        groups.setdefault(record.get('reason', 'remaining'), []).append(triangles)
        stats.append(stat)
    out = IslandMeshes({reason: np.concatenate(parts) for reason, parts in groups.items()})
    out.stats = stats
    return out


def write_truncation_stl(islands, grid, layer_height, path, *, style='blocks', per_reason=False,
                         budget=None, cancel=None, progress=no_progress, **kwargs):
    """Write the removed volume as one binary STL (and optionally per reason).

    With no islands (or none producing geometry) nothing is written and
    ``{'status': 'empty'}`` is returned.  Otherwise the report has ``status``
    'written', ``paths`` ({'combined': ..., reason: ...}), per-reason island
    counts, triangles and ``volume_mm3`` (from pixel counts), the downsampled
    island ids, ``well_composed_added_voxels`` and ``style``.
    """
    from .mesh import write_stl
    cancel = cancel or CancellationToken()
    meshes = island_meshes(islands, grid, layer_height, style=style, budget=budget, cancel=cancel,
                           progress=progress, **kwargs)
    if not meshes:
        return {'status': 'empty'}
    path = Path(path)
    write_stl(path, [meshes[r] for r in sorted(meshes)], cancel, progress)
    paths = {'combined': str(path)}
    if per_reason:
        for reason, tri in sorted(meshes.items()):
            target = path.with_name(f'{path.stem}.{reason}.stl')
            write_stl(target, tri, cancel, progress)
            paths[reason] = str(target)
    reasons = {}
    for s in meshes.stats:
        r = reasons.setdefault(s['reason'], {'islands': 0, 'triangles': 0, 'volume_mm3': 0.0})
        r['islands'] += 1
        r['triangles'] += s['triangles']
        r['volume_mm3'] += s['volume_mm3']
    return {
        'status': 'written', 'style': style, 'paths': paths, 'reasons': reasons,
        'triangles': int(sum(len(t) for t in meshes.values())),
        'volume_mm3': float(sum(r['volume_mm3'] for r in reasons.values())),
        'downsampled_islands': [s['id'] for s in meshes.stats if s['downsampled']],
        'well_composed_added_voxels': int(sum(s['well_composed_added_voxels'] for s in meshes.stats)),
        'islands': meshes.stats,
    }


def _boxes(islands, grid, h):
    """Merge runs into boxes: identical (row, start, end) in consecutive layers join."""
    spans = {}
    for _, runs in islands:
        for layer, rows, starts, ends in runs:
            for r, s, e in zip(np.asarray(rows).tolist(), np.asarray(starts).tolist(), np.asarray(ends).tolist()):
                spans.setdefault((r, s, e), set()).add(int(layer))
    boxes = []
    for (r, s, e), layers in spans.items():
        ordered = sorted(layers)
        start = prev = ordered[0]
        for k in ordered[1:] + [None]:
            if k is not None and k == prev + 1:
                prev = k
                continue
            boxes.append((r, s, e, start, prev + 1))
            if k is not None:
                start = prev = k
    return boxes


def subtract_truncations(solid_or_triangles, islands, grid, layer_height, *, budget=None, cancel=None):
    """Return ``(triangles, report)``: the supported mesh minus the removed blocks.

    The subtrahend is the exact pixel boxes (one box per run, merged across
    layers, unioned by Manifold) with no well-composed additions, so kept
    neighbouring pixels are never shaved.  Accepts a Manifold or an (n,3,3)
    triangle array (welded strictly via ``mesh_to_manifold``).  The reslice
    parity check is the caller's responsibility.
    """
    from . import geometry
    m = geometry._manifold()
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget()
    solid = solid_or_triangles
    if not hasattr(solid, 'to_mesh64'):
        solid, _ = geometry.mesh_to_manifold(np.asarray(solid), budget=budget, cancel=cancel)
    before = geometry.manifold_triangles(solid)
    volume_before = float(solid.volume())
    boxes = _boxes(list(islands), grid, float(layer_height))
    if not boxes:
        return before.astype(np.float32), {'status': 'empty', 'triangles_before': len(before),
                                           'triangles_after': len(before), 'volume_removed_mm3': 0.0}
    budget.require(len(boxes) * 2000, 'truncation subtrahend')
    cubes = []
    for r, s, e, k0, k1 in boxes:
        cancel.check()
        cube = m.Manifold.cube((((e - s) * grid.dx), grid.dy, (k1 - k0) * layer_height))
        cubes.append(cube.translate((grid.x0 + s * grid.dx, grid.y0 + r * grid.dy, k0 * layer_height)))
    # Thousands of boxes are a large boolean: geomsafe chunks it and runs it
    # in a child, so a manifold3d crash is an error here, not a dead process.
    from .geomsafe import safe_boolean, safe_union
    try:
        cutter = safe_union(cubes, union='exact', budget=budget, cancel=cancel).solid
        result = safe_boolean(solid, cutter, 'subtract', union='exact', budget=budget,
                              cancel=cancel).solid
    except VoxelMillError as error:
        if error.code != 'exact_union_unavailable':
            raise
        raise VoxelMillError('truncation_subtract_failed', f'Manifold subtraction failed: {error}',
                             error.details) from error
    cancel.check()
    if result.status() != m.Error.NoError:
        raise VoxelMillError('truncation_subtract_failed', 'Manifold subtraction failed',
                             {'manifold_status': str(result.status())})
    after = geometry.manifold_triangles(result) if not result.is_empty() else np.zeros((0, 3, 3))
    return after.astype(np.float32), {
        'status': 'subtracted', 'boxes': len(boxes), 'triangles_before': int(len(before)),
        'triangles_after': int(len(after)), 'volume_before_mm3': volume_before,
        'volume_after_mm3': float(result.volume()),
        'volume_removed_mm3': volume_before - float(result.volume()),
        'cutter_volume_mm3': float(cutter.volume()),
    }
