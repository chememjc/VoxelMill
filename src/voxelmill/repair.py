"""Explicitly permitted volumetric repair by occupancy voxelization.

This is the ``aggressive`` repair path. It rebuilds the model as the boundary of
a well-composed occupancy volume, which is a valid, closed, orientable,
non-self-intersecting solid by construction, so Manifold accepts it. Every
supplied original fixture is rejected by Manifold without it.

Voxel pitch is a quantisation scale, not a surface-distance guarantee. Every
result is independently checked in both directions against the original
triangles using adaptive triangle coverings and nearest-surface distances. It
is never enabled implicitly; ``repair.aggressiveness`` must be ``aggressive``.
"""
from __future__ import annotations

import math
import time
from contextlib import ExitStack

import numpy as np

from .contracts import CancellationToken, VoxelMillError, ResourceBudget, no_progress

MAX_VOXEL_BYTES_FRACTION = 0.35
# Measured peak resident bytes per padded voxel of the voxel repair path
# (occupancy volume, well-composedness work arrays, surface extraction); see
# docs/performance.md. Used by the budget check and the voxel-size choice.
REPAIR_BYTES_PER_VOXEL = 24


def _grid(bounds, voxel_mm, margin=2):
    low = np.asarray(bounds, dtype=float)[0] - margin * voxel_mm
    extent = np.ptp(np.asarray(bounds, dtype=float), axis=0) + 2 * margin * voxel_mm
    dims = np.maximum(1, np.ceil(extent / voxel_mm - 1e-9)).astype(np.int64) + 1
    return low, dims


def _grid_bytes(bounds, pitch, bytes_per_voxel=1.0):
    """``(dims, bytes)`` of the padded grid at ``bytes_per_voxel`` each."""
    _, dims = _grid(bounds, pitch)
    return dims, float(np.prod(dims + 2)) * bytes_per_voxel


def _finest_fitting_pitch(bounds, fine, coarse, ceiling, bytes_per_voxel=1.0):
    """Smallest pitch in [fine, coarse] whose padded grid fits ``ceiling`` bytes.

    ``coarse`` must already fit. Returns ``(pitch, dims, needed)``.
    """
    dims, needed = _grid_bytes(bounds, fine, bytes_per_voxel)
    if needed <= ceiling:
        return fine, dims, needed
    best_dims, best_needed = _grid_bytes(bounds, coarse, bytes_per_voxel)
    lo, hi = fine, coarse
    for _ in range(48):
        mid = (lo + hi) * 0.5
        mid_dims, mid_needed = _grid_bytes(bounds, mid, bytes_per_voxel)
        if mid_needed <= ceiling:
            hi, best_dims, best_needed = mid, mid_dims, mid_needed
        else:
            lo = mid
    return hi, best_dims, best_needed


def choose_voxel_size(bounds, settings, budget):
    """Largest size within budget whose half-diagonal meets max_deviation_mm."""
    repair = settings['repair']
    ceiling = budget.memory_gib * 1024**3 * MAX_VOXEL_BYTES_FRACTION
    requested = float(repair.get('voxel_size_mm') or 0.0)
    # Half the voxel diagonal equals max_deviation with no headroom: any
    # well-composedness addition then exceeds the stated bound. Derive 10%
    # finer so the bound is a ceiling, not an equality. When the derived
    # pitch does not fit the memory budget, coarsen toward -- but never past --
    # the no-headroom deviation ceiling; an explicit voxel_size_mm never coarsens.
    deviation_ceiling = 2.0 * float(repair['max_deviation_mm']) / math.sqrt(3.0)
    derived = deviation_ceiling * 0.9
    size = requested if requested > 0 else derived
    if not math.isfinite(size) or size <= 0:
        raise VoxelMillError('invalid_repair',
                        'Voxel repair needs a positive repair.voxel_size_mm or repair.max_deviation_mm',
                        {'voxel_size_mm': repair.get('voxel_size_mm'),
                         'max_deviation_mm': repair['max_deviation_mm']})
    bpv = REPAIR_BYTES_PER_VOXEL
    dims, needed = _grid_bytes(bounds, size, bpv)
    if needed <= ceiling:
        return size, dims, needed
    fitting = size * (needed / ceiling) ** (1 / 3)
    if requested > 0:
        raise VoxelMillError('repair_budget', 'Voxel repair grid exceeds the memory budget', {
            'voxel_size_mm': size, 'voxel_bytes': needed, 'budget_bytes': ceiling,
            'smallest_affordable_voxel_size_mm': fitting,
            'implied_max_deviation_mm': fitting * math.sqrt(3.0) / 2.0,
            'remedy': 'raise repair.max_deviation_mm, set repair.voxel_size_mm, or raise resources.memory_gib'})
    # Derived pitch: coarsen just enough to fit, capped at the deviation ceiling.
    _, needed_cap = _grid_bytes(bounds, deviation_ceiling, bpv)
    if needed_cap > ceiling:
        raise VoxelMillError('repair_budget', 'Voxel repair grid exceeds the memory budget', {
            'voxel_size_mm': size, 'voxel_bytes': needed, 'budget_bytes': ceiling,
            'smallest_affordable_voxel_size_mm': fitting,
            'implied_max_deviation_mm': fitting * math.sqrt(3.0) / 2.0,
            'remedy': 'raise repair.max_deviation_mm, set repair.voxel_size_mm, or raise resources.memory_gib'})
    # The finest pitch in (derived, deviation_ceiling] that fits.
    return _finest_fitting_pitch(bounds, size, deviation_ceiling, ceiling, bpv)


def _taubin(vertices, faces, iterations, lam, mu, max_displacement):
    """Volume-preserving smoothing, hard-capped against the blocky surface."""
    from scipy import sparse
    n = len(vertices)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges = np.concatenate([edges, edges[:, ::-1]])
    weights = np.ones(len(edges))
    adjacency = sparse.csr_matrix((weights, (edges[:, 0], edges[:, 1])), shape=(n, n))
    adjacency.data[:] = 1.0
    degree = np.asarray(adjacency.sum(axis=1)).ravel()
    degree[degree == 0] = 1.0
    original = vertices
    current = vertices.copy()
    for _ in range(iterations):
        for factor in (lam, mu):
            current += factor * ((adjacency @ current) / degree[:, None] - current)
    delta = current - original
    length = np.linalg.norm(delta, axis=1)
    scale = np.ones_like(length)
    over = length > max_displacement
    scale[over] = max_displacement / length[over]
    moved = original + delta * scale[:, None]
    return moved, float(np.linalg.norm(moved - original, axis=1).max(initial=0.0))


def voxel_repair(triangles, bounds, settings, *, budget=None, cancel=None, progress=no_progress,
                 source_volume_mm3=None):
    """Return ``(manifold_solid, report)`` for an explicitly requested repair."""
    with ExitStack() as held:
        return _voxel_repair(triangles, bounds, settings, budget, cancel, progress,
                             source_volume_mm3, held)


def _voxel_repair(triangles, bounds, settings, budget, cancel, progress, source_volume_mm3, held):
    """Body of ``voxel_repair``; ``held`` keeps the voxel arrays in the ledger."""
    from . import _native
    from .geometry import _manifold

    budget = budget or ResourceBudget(**settings['resources'])
    cancel = cancel or CancellationToken()
    repair = settings['repair']
    if repair['aggressiveness'] != 'aggressive':
        raise VoxelMillError('repair_not_permitted',
                        'Volumetric voxel repair requires repair.aggressiveness = "aggressive"',
                        {'aggressiveness': repair['aggressiveness']})
    started = time.monotonic()
    deviation_ceiling = 2.0 * float(repair['max_deviation_mm']) / math.sqrt(3.0)
    derived = deviation_ceiling * 0.9
    requested = float(repair.get('voxel_size_mm') or 0.0)
    size, dims, voxel_bytes = choose_voxel_size(bounds, settings, budget)
    coarsened = bool(requested <= 0 and size > derived + 1e-15)
    low, dims = _grid(bounds, size)
    nx, ny, nz = (int(v) for v in dims)
    held.enter_context(budget.reserve(int(voxel_bytes) + len(triangles) * 96, 'voxel repair volume'))
    volume = _native.VoxelVolume(nx, ny, nz, float(low[0]), float(low[1]), float(low[2]), size, size, size)
    raster = _native.Rasterizer(np.asarray(triangles), cancel.check)
    odd_rows = negative = filled = 0
    for k in range(nz):
        cancel.check()
        result = raster.slice(float(low[2] + (k + 0.5) * size), nx, ny,
                              float(low[0]), float(low[1]), size, size, cancel.check, 'nonzero')
        odd_rows += result['odd_rows']
        negative += result['negative_winding_crossings']
        filled += result['filled_pixels']
        volume.set_slice(k, result['mask'])
        progress('voxelize', k + 1, nz)
    voxel_volume_mm3 = filled * size ** 3
    composed = volume.make_well_composed(64, lambda stage, done, total: cancel.check())
    if composed['boundary_blocked']:
        raise VoxelMillError('repair_boundary', 'Well-composedness repair reached the volume border',
                        {'boundary_blocked': composed['boundary_blocked']})
    if not composed['converged']:
        raise VoxelMillError('repair_not_converged', 'Well-composedness repair did not converge', dict(composed))
    vertices, faces = volume.extract_surface(lambda stage, done, total: cancel.check())
    if not len(faces):
        raise VoxelMillError('repair_empty', 'Voxel repair produced no surface; the model rasterized empty')
    del volume, raster  # release dense occupancy before constructing distance trees
    held.close()  # ... and its ledger reservation
    half_diagonal = size * math.sqrt(3.0) / 2.0
    smoothing = int(repair.get('smooth_iterations', 0) or 0)
    displacement = 0.0
    allowance = float(repair['max_deviation_mm']) - half_diagonal
    if smoothing:
        if allowance <= 0:
            raise VoxelMillError('repair_deviation',
                            'Smoothing needs deviation headroom; lower repair.voxel_size_mm',
                            {'half_voxel_diagonal_mm': half_diagonal,
                             'max_deviation_mm': repair['max_deviation_mm']})
        vertices, displacement = _taubin(vertices, faces, smoothing, 0.5, -0.53, allowance)
    m = _manifold()
    solid = m.Manifold(m.Mesh64(np.ascontiguousarray(vertices, dtype=np.float64),
                                np.ascontiguousarray(faces, dtype=np.uint64)))
    if solid.status() != m.Error.NoError or solid.is_empty() or not solid.volume() > 0:
        raise VoxelMillError('repair_invalid_solid', 'Voxel repair did not produce a valid solid',
                        {'manifold_status': str(solid.status())})
    # Filling missing contours and composing voxels can move surfaces much
    # farther than half a voxel diagonal. Verify the actual output geometry.
    budget.require(len(triangles) * 240 + len(faces) * 240 + int(voxel_bytes),
                   'bidirectional repair deviation verification')
    surface = _native.verify_surface_deviation(
        np.asarray(triangles), np.ascontiguousarray(vertices[faces]),
        float(repair['max_deviation_mm']),
        lambda done, total: (cancel.check(), progress('repair_deviation', done, total)))
    if smoothing:
        # float32 on purpose: check the geometry the STL will actually store.
        intersection = _native.inspect_intersections(np.asarray(vertices[faces], dtype=np.float32))
        if intersection['self_intersections']:
            raise VoxelMillError('repair_self_intersection', 'Smoothing introduced surface intersections', dict(intersection))
    deviation = surface['certified_upper_bound_mm']
    report = {
        'operation': 'occupancy_voxel_repair',
        'aggressiveness': 'aggressive',
        'voxel_size_mm': size,
        'voxel_size_derived_mm': derived,
        'voxel_size_coarsened': coarsened,
        'voxel_grid': [nx, ny, nz],
        'voxel_grid_bytes': int(voxel_bytes),
        'rasterized_volume_mm3': voxel_volume_mm3,
        'well_composed_added_voxels': composed['added_voxels'],
        'well_composed_added_volume_mm3': composed['added_voxels'] * size ** 3,
        'well_composed_passes': composed['passes'],
        'open_contour_rows': odd_rows,
        'negative_winding_crossings': negative,
        'smoothing_iterations': smoothing,
        'smoothing_max_displacement_mm': displacement,
        'quantisation_half_diagonal_mm': half_diagonal,
        'surface_deviation': surface,
        'max_deviation_bound_mm': deviation,
        'max_deviation_mm': float(repair['max_deviation_mm']),
        'deviation_within_limit': bool(surface['passed']),
        'vertices': int(len(vertices)),
        'triangles': int(len(faces)),
        'volume_after_mm3': float(solid.volume()),
        'genus': int(solid.genus()),
        'seconds': time.monotonic() - started,
        'self_intersections': 'checked_none' if smoothing else 'none_by_construction',
        'volumetric_repair': 'occupancy_voxel_boundary',
    }
    if source_volume_mm3 is not None:
        report['source_signed_volume_mm3'] = float(source_volume_mm3)
        report['volume_comparison_note'] = 'Net signed-volume difference; invalid or open source volume is not physical resin volume'
        report['volume_before_mm3'] = float(source_volume_mm3)
        report['added_volume_mm3'] = max(0.0, report['volume_after_mm3'] - float(source_volume_mm3))
        report['removed_volume_mm3'] = max(0.0, float(source_volume_mm3) - report['volume_after_mm3'])
    if not report['deviation_within_limit']:
        raise VoxelMillError('repair_deviation', 'Voxel repair deviation bound exceeds repair.max_deviation_mm', report)
    return solid, report


# ---------------------------------------------------------------------------
# Tiny-shell removal and automatic drain/vent holes (VM-152)
# ---------------------------------------------------------------------------

#: Hole direction search step, in degrees from the straight drain/vent axis.
_ANGLE_STEP_DEG = 15.0
_AZIMUTHS = 8
#: Triangles per ray-casting chunk; bounds the temporary arrays.
_RAY_CHUNK = 20000


def shell_components(triangles):
    """Connected shells of a triangle soup, welded by exact vertex coordinates.

    Returns ``(labels, info)``. ``labels`` gives each triangle its shell index;
    ``info`` is one dict per shell with ``volume_mm3`` (signed: an inward-facing
    chamber shell is negative), ``centroid_mm``, ``triangles`` and ``bounds``.
    """
    from scipy import sparse
    from scipy.sparse.csgraph import connected_components

    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    count = len(tris)
    if not count:
        return np.zeros(0, dtype=np.int64), []
    flat = np.asarray(triangles, dtype=np.float32).reshape(-1, 3)
    _unique, inverse = np.unique(flat, axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    n = int(inverse.max()) + 1
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]]])
    graph = sparse.coo_matrix((np.ones(len(edges), dtype=np.int8), (edges[:, 0], edges[:, 1])), shape=(n, n))
    _, vertex_label = connected_components(graph, directed=False)
    labels = vertex_label[faces[:, 0]]
    shells = int(labels.max()) + 1
    cross = np.cross(tris[:, 1], tris[:, 2])
    signed = np.einsum('ij,ij->i', tris[:, 0], cross) / 6.0
    volume = np.bincount(labels, weights=signed, minlength=shells)
    weight = signed[:, None] * tris.sum(axis=1) / 4.0
    moment = np.stack([np.bincount(labels, weights=weight[:, axis], minlength=shells) for axis in range(3)], axis=1)
    counts = np.bincount(labels, minlength=shells)
    lows = np.full((shells, 3), np.inf)
    highs = np.full((shells, 3), -np.inf)
    for axis in range(3):
        np.minimum.at(lows[:, axis], labels, tris[:, :, axis].min(axis=1))
        np.maximum.at(highs[:, axis], labels, tris[:, :, axis].max(axis=1))
    info = []
    for index in range(shells):
        if abs(volume[index]) > 1e-12:
            centroid = moment[index] / volume[index]
        else:
            centroid = (lows[index] + highs[index]) / 2.0
        info.append({'volume_mm3': float(volume[index]),
                     'centroid_mm': [float(v) for v in centroid],
                     'triangles': int(counts[index]),
                     'bounds': [[float(v) for v in lows[index]], [float(v) for v in highs[index]]]})
    return labels, info


def _rebuild_solid(triangles, settings, budget, cancel):
    from . import geometry
    solid, _ = geometry.mesh_to_manifold(triangles, budget, settings['repair'], cancel)
    return solid


def remove_tiny_shells(triangles, settings):
    """Drop disconnected shells whose volume is below the configured limit.

    A shell goes when its volume is under ``repair.tiny_feature_max_volume_mm3``
    and, if ``repair.tiny_feature_max_extent_mm`` is positive, its longest
    bounding-box side is within that extent. The shell with the largest volume
    is never removed, and chamber shells (negative volume) belong to their
    outer shell and are never removed on their own.

    Returns ``(kept_triangles, report)``.
    """
    repair = settings['repair']
    limit = float(repair['tiny_feature_max_volume_mm3'])
    extent_limit = float(repair['tiny_feature_max_extent_mm'])
    triangles = np.asarray(triangles)
    labels, info = shell_components(triangles)
    report = {'operation': 'remove_tiny_features', 'enabled': True,
              'max_volume_mm3': limit, 'max_extent_mm': extent_limit,
              'shells': sum(1 for s in info if s['volume_mm3'] > 0),
              'removed_shells': [], 'removed_count': 0, 'removed_volume_mm3': 0.0,
              'removed_triangles': 0}
    solids = [i for i, s in enumerate(info) if s['volume_mm3'] > 0]
    if len(solids) < 2:
        return triangles, report
    largest = max(solids, key=lambda i: info[i]['volume_mm3'])
    drop = []
    for index in solids:
        if index == largest:
            continue
        shell = info[index]
        extent = max(b - a for a, b in zip(*shell['bounds']))
        if shell['volume_mm3'] < limit and (extent_limit <= 0 or extent <= extent_limit):
            drop.append(index)
            report['removed_shells'].append({
                'centroid_mm': shell['centroid_mm'], 'volume_mm3': shell['volume_mm3'],
                'triangles': shell['triangles'], 'extent_mm': float(extent)})
    if not drop:
        return triangles, report
    keep = ~np.isin(labels, drop)
    report['removed_count'] = len(drop)
    report['removed_volume_mm3'] = float(sum(info[i]['volume_mm3'] for i in drop))
    report['removed_triangles'] = int((~keep).sum())
    return triangles[keep], report


def _hit_table(origin, directions, tris, normals, bmin, bmax, reach):
    """Ray hits from ``origin`` along each of ``directions``.

    Returns ``(ray, triangle, t, facing)`` arrays for every hit with
    ``t > 1e-7`` within the triangles whose box lies within ``reach`` of the
    origin; ``facing`` is the sign of normal . direction.
    """
    near = np.maximum(np.maximum(bmin - origin, origin - bmax), 0.0)
    candidates = np.flatnonzero(np.einsum('ij,ij->i', near, near) <= reach * reach)
    rays, hits, ts, faces = [], [], [], []
    d = np.asarray(directions, dtype=np.float64)
    for start in range(0, len(candidates), _RAY_CHUNK):
        idx = candidates[start:start + _RAY_CHUNK]
        v0 = tris[idx, 0]
        e1 = tris[idx, 1] - v0
        e2 = tris[idx, 2] - v0
        # (R, T, 3) broadcasting; Moller-Trumbore.
        p = np.cross(d[:, None, :], e2[None, :, :])
        det = np.einsum('tj,rtj->rt', e1, p)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = origin - v0
        u = np.einsum('tj,rtj->rt', s, p) * inv
        q = np.cross(s, e1)
        v = np.einsum('rj,tj->rt', d, q) * inv
        t = np.einsum('tj,tj->t', e2, q)[None, :] * inv
        eps = 1e-9
        good = ok & (u >= -eps) & (v >= -eps) & (u + v <= 1 + eps) & (t > 1e-7)
        r, c = np.nonzero(good)
        if len(r):
            rays.append(r)
            hits.append(idx[c])
            ts.append(t[r, c])
            faces.append(np.sign(np.einsum('tj,rj->rt', normals[idx], d)[r, c]))
    if not rays:
        empty = np.zeros(0)
        return empty.astype(int), empty.astype(int), empty, empty
    return np.concatenate(rays), np.concatenate(hits), np.concatenate(ts), np.concatenate(faces)


def _directions(axis, max_angle_deg):
    """Unit directions within ``max_angle_deg`` of ``axis``, straight axis first."""
    axis = np.asarray(axis, dtype=float)
    reference = np.array([1.0, 0.0, 0.0])
    a = np.cross(axis, reference)
    a /= np.linalg.norm(a)
    b = np.cross(axis, a)
    result = [(0.0, axis)]
    angle = _ANGLE_STEP_DEG
    angles = []
    while angle < max_angle_deg - 1e-9:
        angles.append(angle)
        angle += _ANGLE_STEP_DEG
    if max_angle_deg > 0:
        angles.append(float(max_angle_deg))
    for angle in angles:
        radians = math.radians(angle)
        for k in range(_AZIMUTHS):
            phi = 2 * math.pi * k / _AZIMUTHS
            ring = math.cos(phi) * a + math.sin(phi) * b
            result.append((angle, math.cos(radians) * axis + math.sin(radians) * ring))
    return result


def _extreme_point(vertices, z_sign):
    """Mean of the chamber vertices at its lowest (or highest) z."""
    z = vertices[:, 2] * z_sign
    best = z.min()
    tol = max(1e-6, 1e-6 * float(np.ptp(vertices[:, 2])))
    return vertices[z <= best + tol].mean(axis=0)


def _plan_hole(origin, axis, max_angle_deg, diameter, tris, normals, bmin, bmax, labels,
               own, sign, keepouts, paint):
    """Choose the shortest wall path from ``origin`` to the exterior.

    Candidates are ranked by (blocked by a keep-out or blocked paint, crosses
    another chamber, wall length, angle). Returns the ranked list of dicts.
    """
    dirs = _directions(axis, max_angle_deg)
    unit = [d for _, d in dirs]
    # Straight-line exit first: it bounds how far any useful candidate reaches.
    ray, tri, t, facing = _hit_table(origin, unit[:1], tris, normals, bmin, bmax, np.inf)
    straight = _first_exit(ray, tri, t, facing, labels, own, sign, 1)
    reach = (straight[0][0] if straight[0][0] is not None else float(np.linalg.norm(bmax.max(axis=0) - bmin.min(axis=0))))
    reach = reach * 3.0 + 2.0 * diameter
    ray, tri, t, facing = _hit_table(origin, unit, tris, normals, bmin, bmax, reach)
    exits = _first_exit(ray, tri, t, facing, labels, own, sign, len(unit))
    out = []
    for index, (angle, direction) in enumerate(dirs):
        length, crossed = exits[index]
        if length is None:
            continue
        samples = origin + direction[None, :] * np.linspace(0.0, length, max(2, int(length / max(diameter / 2, 0.25)) + 1))[:, None]
        blocked = False
        if keepouts:
            blocked = bool(np.any(keepouts.blocks_contact(samples)) or np.any(keepouts.blocks_route(samples)))
        if not blocked and paint and paint.get('blocked'):
            from .paint import blocked_by_paint
            blocked = bool(np.any(blocked_by_paint(samples[-1:], paint, 2.0 * diameter)))
        out.append({'angle_deg': float(angle), 'direction': direction, 'length_mm': float(length),
                    'blocked': blocked, 'crosses_chamber': bool(crossed)})
    out.sort(key=lambda c: (c['blocked'], c['crosses_chamber'], round(c['length_mm'], 6), c['angle_deg']))
    return out


def _first_exit(ray, tri, t, facing, labels, own, sign, count):
    """Per ray ``(length, crossed_chamber)`` to the first exterior exit.

    The exterior exit is the nearest hit on an outer (positive-volume) shell
    from inside its material; a hit on a different chamber shell on the way is
    recorded as ``crossed_chamber``. ``own`` is the chamber's own shell and is
    ignored.
    """
    result = [(None, False)] * count
    if not len(ray):
        return result
    shell = labels[tri]
    keep = shell != own
    ray, t, facing, shell = ray[keep], t[keep], facing[keep], shell[keep]
    order = np.lexsort((t, ray))
    ray, t, facing, shell = ray[order], t[order], facing[order], shell[order]
    for index in range(count):
        mask = ray == index
        if not mask.any():
            continue
        tt, ff, ss = t[mask], facing[mask], shell[mask]
        outer = (sign[ss] > 0) & (ff > 0)
        if not outer.any():
            continue
        first = int(np.argmax(outer))
        crossed = bool(np.any(sign[ss[:first]] < 0))
        result[index] = (float(tt[first]), crossed)
    return result


def _hole_tool(origin, direction, length, diameter):
    from . import geometry
    tail = 0.5 * diameter
    start = origin - direction * tail
    end = origin + direction * (length + 2.0 * diameter)
    radius = diameter / 2.0
    return geometry.cylinder_between(start, end, radius, radius, segments=24)


def drain_diameters(settings):
    """Effective drain and vent diameters: repair.* when set, else hollow.*."""
    repair, hollow = settings['repair'], settings['hollow']
    drain = float(repair.get('drain_diameter_mm') or 0.0) or float(hollow['drain_diameter_mm'])
    vent = float(repair.get('vent_diameter_mm') or 0.0) or float(hollow['vent_diameter_mm'])
    return drain, vent


def drain_enclosed_chambers(triangles, solid, settings, *, budget=None, cancel=None,
                            keepouts=None, paint=None):
    """Drill a drain (lowest point) and a vent (highest point) into every sealed chamber.

    ``triangles`` are in print orientation. Each hole follows the shortest
    wall path to the outside within ``repair.drain_max_angle_deg`` of straight
    down (drain) or straight up (vent), preferring paths that avoid keep-outs
    and blocked paint, then paths that do not cross another chamber. When every
    candidate is blocked the shortest is used and the record says so. Every
    drain is verified by re-analysing the result, and a candidate that leaves
    the chamber sealed is rejected.

    Returns ``(triangles, solid, report)``.
    """
    from . import geometry
    from .contracts import ResourceBudget
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    repair = settings['repair']
    started = time.monotonic()
    drain_d, vent_d = drain_diameters(settings)
    max_angle = float(repair['drain_max_angle_deg'])
    min_void = float(repair['min_void_volume_mm3'])
    report = {'operation': 'auto_drain_holes', 'enabled': True, 'chambers': 0, 'holes': [],
              'skipped_chambers': [], 'drain_diameter_mm': drain_d, 'vent_diameter_mm': vent_d,
              'max_angle_deg': max_angle, 'fallbacks': 0}
    triangles = np.asarray(triangles, dtype=np.float64)
    labels, info = shell_components(triangles)
    sign = np.array([1 if s['volume_mm3'] > 0 else -1 for s in info])
    chambers = [i for i, s in enumerate(info) if s['volume_mm3'] < 0]
    report['chambers'] = len(chambers)
    if not chambers:
        report['seconds'] = time.monotonic() - started
        return triangles, solid, report
    if solid is None:
        solid = _rebuild_solid(triangles, settings, budget, cancel)
    m = geometry._manifold()
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    norm = np.linalg.norm(normals, axis=1)
    normals = normals / np.where(norm > 0, norm, 1.0)[:, None]
    bmin, bmax = triangles.min(axis=1), triangles.max(axis=1)
    sealed_now = len(chambers)
    current = solid
    for number, chamber in enumerate(chambers):
        cancel.check()
        shell = info[chamber]
        volume = -shell['volume_mm3']
        if min_void > 0 and volume < min_void:
            report['skipped_chambers'].append({
                'centroid_mm': shell['centroid_mm'], 'volume_mm3': volume,
                'reason': 'below repair.min_void_volume_mm3'})
            continue
        points = triangles[labels == chamber].reshape(-1, 3)
        low = _extreme_point(points, 1.0)
        high = _extreme_point(points, -1.0)
        plans = {
            'drain': (low, np.array([0.0, 0.0, -1.0]), drain_d),
            'vent': (high, np.array([0.0, 0.0, 1.0]), vent_d),
        }
        for kind in ('drain', 'vent'):
            origin, axis, diameter = plans[kind]
            candidates = _plan_hole(origin, axis, max_angle, diameter, triangles, normals,
                                    bmin, bmax, labels, chamber, sign, keepouts, paint)
            done = None
            for candidate in candidates:
                tool = _hole_tool(origin, candidate['direction'], candidate['length_mm'], diameter)
                result = m.Manifold.batch_boolean([current, tool], m.OpType.Subtract)
                if result.status() != m.Error.NoError or result.is_empty() or not result.volume() > 0:
                    continue
                if kind == 'drain':
                    _, after = shell_components(geometry.manifold_triangles(result))
                    left = sum(1 for s in after if s['volume_mm3'] < 0)
                    if left >= sealed_now:
                        continue
                    sealed_now = left
                done = (candidate, result)
                break
            if done is None:
                raise VoxelMillError(
                    'auto_drain_failed',
                    f'Could not drill a {kind} hole for the chamber near '
                    f'{[round(v, 3) for v in shell["centroid_mm"]]}',
                    {'chamber_centroid_mm': shell['centroid_mm'], 'chamber_volume_mm3': volume,
                     'candidates_tried': len(candidates), 'kind': kind})
            candidate, current = done
            fallback = candidate['blocked'] or candidate['crosses_chamber']
            report['fallbacks'] += int(fallback)
            report['holes'].append({
                'kind': kind, 'chamber': number, 'chamber_volume_mm3': volume,
                'position_mm': [float(v) for v in origin],
                'direction': [float(v) for v in candidate['direction']],
                'angle_deg': candidate['angle_deg'], 'diameter_mm': diameter,
                'length_mm': candidate['length_mm'],
                'straight': candidate['angle_deg'] == 0.0,
                'blocked_fallback': bool(candidate['blocked']),
                'crosses_other_chamber': bool(candidate['crosses_chamber']),
                'candidates': len(candidates)})
    out = geometry.manifold_triangles(current, np.float32)
    report['volume_removed_mm3'] = max(0.0, float(solid.volume()) - float(current.volume()))
    report['seconds'] = time.monotonic() - started
    return out, current, report


def prepare_repaired_model(triangles, settings, *, budget=None, cancel=None, progress=no_progress,
                           source_volume=None, keepouts=None, paint=None):
    """``assembly.prepare_model`` plus the optional repair steps of VM-152.

    Order: ingest and repair (``repair.aggressiveness``), drop tiny shells
    (``repair.remove_tiny_features``), drill sealed chambers
    (``repair.auto_drain_holes``), then seal whatever chambers are left
    (``repair.seal_voids``). Drilling runs before hollowing and before support
    planning, so hollow caves are drained by hollowing itself and supports see
    the finished surface including the holes. With ``auto_drain_holes`` on,
    sealing is deferred until after drilling so chambers are drained, not filled.
    """
    from dataclasses import replace
    from . import geometry
    from .assembly import prepare_model
    from .contracts import ResourceBudget
    cancel = cancel or CancellationToken()
    budget = budget or ResourceBudget(**settings['resources'])
    repair = settings['repair']
    tiny, drain = bool(repair['remove_tiny_features']), bool(repair['auto_drain_holes'])
    if not (tiny or drain):
        return prepare_model(triangles, settings, budget=budget, cancel=cancel, progress=progress,
                             source_volume=source_volume)
    seal = bool(repair['seal_voids'])
    staged = settings
    if drain and seal:
        staged = {**settings, 'repair': {**repair, 'seal_voids': False}}
    model = prepare_model(triangles, staged, budget=budget, cancel=cancel, progress=progress,
                          source_volume=source_volume)
    steps = dict(model.repair)
    mesh, solid = model.triangles, model.solid
    if tiny:
        progress('remove_tiny_features', 0, 1)
        mesh, report = remove_tiny_shells(mesh, settings)
        if report['removed_count']:
            if solid is not None:
                solid = _rebuild_solid(mesh, settings, budget, cancel)
                mesh = geometry.manifold_triangles(solid, np.float32)
        steps['tiny_features'] = report
        progress('remove_tiny_features', 1, 1)
    cavity = model.cavity_fill
    if drain:
        progress('auto_drain_holes', 0, 1)
        mesh, solid, report = drain_enclosed_chambers(
            mesh, solid, settings, budget=budget, cancel=cancel, keepouts=keepouts, paint=paint)
        steps['auto_drain'] = report
        if seal and solid is not None:
            solid, cavity = geometry.fill_enclosed_cavities(solid)
            mesh = geometry.manifold_triangles(solid, np.float32)
        progress('auto_drain_holes', 1, 1)
    return replace(model, triangles=np.asarray(mesh), solid=solid, settings=settings, repair=steps,
                   cavity_fill=cavity)
