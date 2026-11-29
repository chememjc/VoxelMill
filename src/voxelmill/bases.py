"""Support base strategies built from explicit planar footprints.

Extruded footprints have open vertical holes, never roofed cavities. Geometry
and material measurements are exact for the emitted polygons; adhesion,
removal force, and peel stability still require printed calibration artifacts.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .contracts import CancellationToken, VoxelMillError
from .geometry import raft_from_feet

CIRCLE_SEGMENTS = 32
MAX_BASE_FEET = 8192
MAX_GRID_LINES = 2048
MAX_HEX_CELLS = 20000
MAX_TRIANGLE_CELLS = 20000


def minimum_spanning_edges(points, *, cancel=None):
    """Deterministic Euclidean Prim tree using O(n) memory, O(n²) work.

    Caller supplies lexicographically sorted unique points. No distance matrix,
    Qhull perturbation, or nearest-neighbour approximation is needed, including
    for collinear and two-point inputs. Ties retain the first sorted parent.
    """
    cancel = cancel or CancellationToken()
    points = np.unique(np.asarray(points, dtype=float).reshape(-1, 2), axis=0)
    count = len(points)
    if count > MAX_BASE_FEET:
        raise VoxelMillError('base_complexity', f'Base exceeds {MAX_BASE_FEET} unique feet')
    if count < 2:
        return []
    best = np.full(count, np.inf)
    parent = np.full(count, -1, dtype=int)
    used = np.zeros(count, dtype=bool)
    best[0] = 0
    edges = []
    for _ in range(count):
        cancel.check()
        node = int(np.argmin(best))
        if parent[node] >= 0:
            edges.append((int(parent[node]), node))
        used[node] = True
        delta = points - points[node]
        distance2 = np.einsum('ij,ij->i', delta, delta)
        better = (~used) & (distance2 < best)
        best[better], parent[better] = distance2[better], node
        best[used] = np.inf
    return edges


def triangulation_edges(points, *, cancel=None):
    """Return deterministic Delaunay edges, with an MST fallback for degeneracy.

    Delaunay triangles provide the open triangular bays of the ``triangle``
    base.  Qhull deliberately receives sorted points and no joggling option,
    so ordinary inputs produce repeatable edges.  A one-dimensional foot set
    has no triangles; its MST is the useful, connected geometry in that case.
    """
    from scipy.spatial import Delaunay, QhullError

    cancel = cancel or CancellationToken()
    points = np.unique(np.asarray(points, dtype=float).reshape(-1, 2), axis=0)
    count = len(points)
    if count > MAX_BASE_FEET:
        raise VoxelMillError('base_complexity', f'Base exceeds {MAX_BASE_FEET} unique feet')
    if count < 3:
        return minimum_spanning_edges(points, cancel=cancel), 0
    cancel.check()
    try:
        mesh = Delaunay(points, qhull_options='Qbb Qc Qz')
    except QhullError:
        # Collinear and otherwise rank-deficient foot layouts still need a
        # valid base.  The tree has no open triangular cells but joins every
        # pad with bounded O(n²) work.
        return minimum_spanning_edges(points, cancel=cancel), 0
    simplices = np.asarray(mesh.simplices, dtype=int)
    if len(simplices) > MAX_TRIANGLE_CELLS:
        raise VoxelMillError('base_complexity',
                        f'Triangle base exceeds {MAX_TRIANGLE_CELLS} cells',
                        {'candidate_cells': int(len(simplices))})
    edges = set()
    for face in simplices:
        cancel.check()
        for first, second in ((face[0], face[1]), (face[1], face[2]), (face[2], face[0])):
            edges.add(tuple(sorted((int(first), int(second)))))
    return sorted(edges), len(simplices)


def _circle(radius, position=(0, 0), segments=CIRCLE_SEGMENTS):
    import manifold3d as m
    return m.CrossSection.circle(radius, segments).translate(tuple(position))


def _capsule(start, end, radius):
    # Hull of two polygonal discs: the total length includes both end radii.
    return (_circle(radius, start) + _circle(radius, end)).hull()


def _union(shapes):
    import manifold3d as m
    return m.CrossSection.batch_boolean(shapes, m.OpType.Add)


def _record_footprint(record, footprint, solid):
    area = float(footprint.area())
    envelope_area = float(footprint.hull().area())
    open_area = max(0., envelope_area - area)
    record.update(contact_area_mm2=area, convex_envelope_area_mm2=envelope_area,
                  open_area_mm2=open_area,
                  open_area_fraction=open_area / envelope_area if envelope_area else 0.,
                  connected_components=len(solid.decompose()) if solid is not None else len(footprint.decompose()),
                  footprint_basis='union of emitted polygon sections at the plate')


def _grid(footprint, pitch, width, angle, cancel):
    """Square grid clipped to a convex frame, with a connected perimeter rim."""
    import manifold3d as m
    frame = footprint.hull().rotate(-angle)
    x0, y0, x1, y1 = frame.bounds()
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    extents = [(x1 - x0) / (2 * pitch), (y1 - y0) / (2 * pitch)]
    if any(not math.isfinite(value) or value > MAX_GRID_LINES for value in extents):
        raise VoxelMillError('base_complexity', f'Grid exceeds {MAX_GRID_LINES} candidate lines; '
                        'increase base_cell_size_mm')
    counts = [math.ceil(value) for value in extents]
    line_count = 2 * sum(counts) + 2
    if line_count > MAX_GRID_LINES:
        raise VoxelMillError('base_complexity', f'Grid exceeds {MAX_GRID_LINES} candidate lines; '
                        'increase base_cell_size_mm', {'candidate_lines': line_count})
    strips = []
    for index in range(-counts[0], counts[0] + 1):
        cancel.check()
        strips.append(m.CrossSection.square((width, y1 - y0 + 2 * width), True).translate(
            (cx + index * pitch, cy)))
    for index in range(-counts[1], counts[1] + 1):
        cancel.check()
        strips.append(m.CrossSection.square((x1 - x0 + 2 * width, width), True).translate(
            (cx, cy + index * pitch)))
    # Every clipped strip meets this rim. The foot tree joins the rim through
    # hull-extreme foot pads, so a foot between grid lines is never isolated.
    rim = frame - frame.offset(-width, circular_segments=CIRCLE_SEGMENTS)
    result = ((_union(strips) ^ frame) + rim).rotate(angle)
    return result, line_count


def _hexagons(footprint, pitch, width, angle, cancel):
    """Honeycomb: hexagonal openings with `width` walls, clipped to a convex frame.

    Cell centers sit on the triangular lattice whose six neighbours are all
    `pitch` apart, so `base_cell_size_mm` means the same center-to-center
    distance it means for the square grid. Every opening is `width` clear of
    every other, so the walls are connected before the rim is added.
    """
    frame = footprint.hull().rotate(-angle)
    x0, y0, x1, y1 = frame.bounds()
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    column, row = pitch * math.sqrt(3) / 2, pitch
    extents = [(x1 - x0) / (2 * column), (y1 - y0) / (2 * row) + 1]
    if any(not math.isfinite(value) or value > MAX_HEX_CELLS for value in extents):
        raise VoxelMillError('base_complexity', f'Honeycomb exceeds {MAX_HEX_CELLS} candidate cells; '
                        'increase base_cell_size_mm')
    columns, rows = (math.ceil(value) for value in extents)
    cells = (2 * columns + 1) * (2 * rows + 1)
    if cells > MAX_HEX_CELLS:
        raise VoxelMillError('base_complexity', f'Honeycomb exceeds {MAX_HEX_CELLS} candidate cells; '
                        'increase base_cell_size_mm', {'candidate_cells': cells})
    # circle(r, 6) puts a vertex on +x, so flat-to-flat is sqrt(3) r vertically.
    opening = _circle((pitch - width) / math.sqrt(3), segments=6)
    shapes = []
    for index in range(-columns, columns + 1):
        cancel.check()
        offset = row / 2 if index % 2 else 0.
        for line in range(-rows, rows + 1):
            shapes.append(opening.translate((cx + index * column, cy + line * row + offset)))
    rim = frame - frame.offset(-width, circular_segments=CIRCLE_SEGMENTS)
    return ((frame - _union(shapes)) + rim).rotate(angle), cells


def _extrude(footprint, thickness, slope, step, record, cancel):
    """Extrude a footprint, tapering the wall inward from the plate if asked.

    The taper is a stack of whole printed layers rather than a smooth ramp,
    because a printed layer band is what the machine makes; a smooth cone in
    the STL would only be resampled to the same steps at slice time. The
    footprint at the plate is the untouched one, so the measured contact area
    is still the contact area.
    """
    if not slope:
        return footprint.extrude(thickness)
    import manifold3d as m
    setback = 1 / math.tan(math.radians(slope))
    steps = max(1, round(thickness / step))
    height = thickness / steps
    bands = []
    for index in range(steps):
        cancel.check()
        section = footprint if not index else footprint.offset(
            -index * height * setback, circular_segments=CIRCLE_SEGMENTS)
        if section.is_empty() or section.area() <= 0:
            raise VoxelMillError('invalid_support',
                            'support.base_edge_slope_deg consumes the base before its thickness; '
                            'use a steeper slope, a thinner base, or wider base geometry',
                            {'steps': steps, 'exhausted_at_step': index,
                             'height_reached_mm': index * height, 'thickness_mm': thickness})
        # Each band starts at the plate, not at its own step, so successive
        # bands overlap in volume. Stacking them face-to-face instead unions
        # into a solid decompose() splits into several bodies once the bands
        # are thin, which the caller's connectivity gate then rejects.
        bands.append(section.extrude((index + 1) * height))
    record.update(edge_slope_deg=slope, edge_steps=steps, edge_step_mm=height,
                  edge_setback_mm=thickness * setback,
                  edge_basis='taper quantised to whole printed layers, widest at the plate')
    return m.Manifold.batch_boolean(bands, m.OpType.Add)


def build_base(feet, settings, pillar_radius, *, foot_radii=None, cancel=None):
    """Return the base solid (or None) and measured geometry evidence.

    ``support.base_type`` selects the strategy; each lands every foot in
    ``feet`` (plate XY) on something:

    - ``none``: no added solid; the record measures bare 24-sided foot sections.
    - ``plate``: one convex slab over every foot (``raft_from_feet``), expanded
      by ``raft_expansion_mm``, outer rim sloped at ``raft_slope_deg``.
    - ``pad`` / ``skate``: a disc or capsule under each unique foot.
    - ``skeleton``: pads joined by a Euclidean minimum spanning tree.
    - ``grid`` / ``hex``: the skeleton plus a clipped square or honeycomb
      lattice and a perimeter rim, rotated by ``base_rotation_deg``.
    - ``triangle``: pads joined by Delaunay edges and a rim; degenerate foot
      sets fall back to the spanning tree.

    Every added base except ``plate`` tapers inward by ``base_edge_slope_deg``,
    quantised to whole layers. The record states what the geometry
    establishes and, explicitly, what it does not (adhesion, removal force).

    ``foot_radii`` carries actual plate-touch radii, including short-pillar
    classes and cones that start at the plate. It only affects bare-foot area;
    explicit pad geometry always uses its configured dimensions.
    """
    import manifold3d as m
    cancel = cancel or CancellationToken()
    cancel.check()
    support = settings['support']
    kind = support['base_type']
    feet = np.asarray(feet, dtype=float).reshape(-1, 2)
    if not np.isfinite(feet).all() or not math.isfinite(pillar_radius) or pillar_radius <= 0:
        raise VoxelMillError('invalid_support', 'Base needs finite feet and a positive pillar radius')
    record = {'type': kind, 'feet': int(len(feet)), 'solid': False,
              'volume_mm3': None, 'contact_area_mm2': None,
              'removal': None, 'establishes': 'the shape and size of the base',
              'does_not_establish': 'plate adhesion, removal force, or print stability'}
    if not len(feet):
        record['reason'] = 'no support anchored on the plate'
        return {'solid': None, 'record': record}
    unique = np.unique(feet, axis=0)
    record['unique_feet'] = len(unique)
    builder = BASE_BUILDERS.get(kind)
    if builder is None:
        raise VoxelMillError('invalid_support', f'Unknown base type {kind!r}')
    if kind in COMPLEXITY_CAPPED and len(unique) > MAX_BASE_FEET:
        raise VoxelMillError('base_complexity', f'Base exceeds {MAX_BASE_FEET} unique feet')
    context = BaseContext(kind, feet, unique, settings, support, float(pillar_radius),
                          foot_radii, record, cancel)
    solid, footprint = builder(context)
    if solid is None:
        return {'solid': None, 'record': record}
    cancel.check()
    solid, footprint = _autofit_to_envelope(solid, footprint, context)
    if kind in EXPORT_SIMPLIFIED:
        # Intersecting grid strips can leave near-coincident vertices along a
        # pad boundary. Their double-precision triangles have positive area,
        # but collapse when STL stores float32 coordinates. Simplify the solid
        # topology before export, within one float32 coordinate step; dropping
        # faces from the serialized soup could instead leave an open boundary.
        scale = max(abs(value) for value in solid.bounding_box())
        tolerance = max(1e-8, float(np.spacing(np.float32(scale))))
        solid = solid.simplify(tolerance)
        record.update(export_simplification_mm=tolerance,
                      export_simplification_basis='one float32 coordinate step; redundant grid edges')
    if solid.status() != m.Error.NoError or solid.is_empty():
        raise VoxelMillError('invalid_support', 'Base construction did not produce valid geometry')
    _record_footprint(record, footprint, solid)
    if kind in MUST_CONNECT and record['connected_components'] != 1:
        raise VoxelMillError('invalid_support', 'Base connections are below geometry precision; '
                        'increase base_strut_width_mm')
    record.update(solid=True, volume_mm3=float(solid.volume()))
    return {'solid': solid, 'record': record}


#: Clip inset below the usable edge: STL stores float32, so a clip exactly on the
#: limit can round past it and fail the envelope check it was meant to satisfy.
AUTOFIT_INSET_MM = 2e-5
#: Overshoots at or below this are the envelope check's own tolerance, not a flare.
AUTOFIT_TOLERANCE_MM = 1e-8


def _autofit_to_envelope(solid, footprint, c):
    """Trim the base per side where it alone overshoots the usable plate.

    The flare, skirt and rim are expendable; the pad under each pillar foot is
    not. Where the base crosses the edge-clearance limit it is cut back to it,
    so a raft that overshoots by a fraction of a millimetre no longer forces
    clipping the whole export. If a foot itself lies outside the limit the base
    is left alone (trimming would lose that pad) and ``fitted`` is false, which
    the plate-fit check then reports as ``no_feasible_placement``. A base that
    fits is returned untouched.
    """
    record = c.record
    enabled = bool(c.support.get('raft_autofit', True))
    build = np.asarray(c.settings['printer']['build_mm'], dtype=float)
    clearance = float(c.settings['printer'].get('edge_clearance_mm', 2.0))
    limit = build[:2] / 2 - clearance
    fit = record.pop('_pad_fit', None)
    if fit is not None:
        # Pads were already cut one by one while they were built (_fit_pad).
        clipped = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
        result = {'enabled': enabled, 'applied': fit['trimmed'] > 0,
                  'fitted': bool(np.all(clipped[0, :2] >= -limit - AUTOFIT_TOLERANCE_MM)
                                 and np.all(clipped[1, :2] <= limit + AUTOFIT_TOLERANCE_MM)),
                  'shrink_mm': {k: round(v, 6) for k, v in fit['shrink'].items()},
                  'pads_trimmed': fit['trimmed'],
                  'max_shrink_mm': round(max(fit['shrink'].values()), 6),
                  'basis': 'each overshooting pad cut flat at the edge-clearance limit; '
                           'pillar foot circles kept'}
        if fit['lost']:
            result.update(lost_foot_count=len(fit['lost']), lost_feet=fit['lost'][:8])
        record['raft_autofit'] = result
        return solid, footprint
    bounds = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    over = {'x_min': max(0.0, -limit[0] - bounds[0, 0]), 'x_max': max(0.0, bounds[1, 0] - limit[0]),
            'y_min': max(0.0, -limit[1] - bounds[0, 1]), 'y_max': max(0.0, bounds[1, 1] - limit[1])}
    if max(over.values()) <= AUTOFIT_TOLERANCE_MM:
        record['raft_autofit'] = {'enabled': enabled, 'applied': False, 'fitted': True,
                                  'shrink_mm': {key: 0.0 for key in over}}
        return solid, footprint
    result = {'enabled': enabled, 'applied': False, 'fitted': False,
              'shrink_mm': {key: round(value, 6) for key, value in over.items()}}
    record['raft_autofit'] = result
    if not enabled:
        return solid, footprint
    safe = limit - AUTOFIT_INSET_MM
    radii = (np.full(len(c.feet), c.pillar_radius) if c.foot_radii is None
             else np.asarray(c.foot_radii, dtype=float))
    reach = np.abs(c.feet) + radii[:, None]
    lost = np.flatnonzero((reach > safe).any(axis=1))
    if len(lost):
        result['lost_feet'] = [[float(v) for v in c.feet[i]] for i in lost[:8]]
        result['lost_foot_count'] = int(len(lost))
        return solid, footprint
    import manifold3d as m
    for axis in (0, 1):
        for sign in (1.0, -1.0):
            normal = [0.0, 0.0, 0.0]
            normal[axis] = -sign
            # Keep the side where sign * coordinate <= safe.
            solid = solid.trim_by_plane(normal, -safe[axis])
    x, y = safe
    footprint = footprint ^ m.CrossSection([[(-x, -y), (x, -y), (x, y), (-x, y)]])
    clipped = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    result.update(applied=True, fitted=bool(np.all(clipped[0, :2] >= -limit - AUTOFIT_TOLERANCE_MM)
                                            and np.all(clipped[1, :2] <= limit + AUTOFIT_TOLERANCE_MM)),
                  basis='base cut back per side at the edge-clearance limit; foot pads kept')
    return solid, footprint


@dataclass
class BaseContext:
    """What every base builder receives; ``record`` is filled in place."""
    kind: str
    feet: np.ndarray
    unique: np.ndarray
    settings: dict
    support: dict
    pillar_radius: float
    foot_radii: object
    record: dict
    cancel: object


def _base_none(c):
    """Bare feet: no added solid, only the measured plate-touch sections."""
    radii = (np.full(len(c.feet), c.pillar_radius) if c.foot_radii is None
             else np.asarray(c.foot_radii, dtype=float))
    if radii.shape != (len(c.feet),) or not np.isfinite(radii).all() or (radii <= 0).any():
        raise VoxelMillError('invalid_support', 'Every plate foot requires a positive finite radius')
    shapes = []
    for point, radius in zip(c.feet, radii):
        c.cancel.check()
        # Pillars/tips use 24-sided rings; count overlaps only once.
        shapes.append(_circle(float(radius), point, segments=24))
    footprint = _union(shapes)
    _record_footprint(c.record, footprint, None)
    c.record.update(volume_mm3=0., removal='no added base; individual support feet',
                    nominal_disc_area_mm2=float(np.sum(math.pi * radii ** 2)))
    return None, footprint


def _base_plate(c):
    """One convex slab over every foot, rim sloped at raft_slope_deg."""
    thickness = float(c.support['raft_thickness_mm'])
    slope = float(c.support.get('raft_slope_deg', 30.0))
    solid = raft_from_feet(c.feet, c.pillar_radius, float(c.support['raft_expansion_mm']),
                           thickness, min(.25, thickness / 4), slope)
    c.record.update(thickness_mm=thickness, expansion_mm=float(c.support['raft_expansion_mm']),
                    raft_slope_deg=slope,
                    removal='one connected convex slab covering every foot; outer rim sloped for a putty knife')
    return solid, solid.project()


def _envelope_limit(c):
    printer = c.settings['printer']
    return np.asarray(printer['build_mm'][:2], dtype=float) / 2 - float(
        printer.get('edge_clearance_mm', 2.0))


def _fit_pad(c, shape, point, diameter):
    """Cut one pad flat at the usable edge, keeping the pillar's own foot circle.

    Only a pad that crosses the limit is touched, so a base that fits is built
    exactly as before. A pad wider than the usable plate is a configuration
    error, not a flare, and is left for the plate-fit check to refuse. If the
    foot circle itself crosses the limit nothing is cut and the foot is
    counted as lost.
    """
    if not c.support.get('raft_autofit', True):
        return shape
    limit = _envelope_limit(c)
    x0, y0, x1, y1 = shape.bounds()
    over = {'x_min': max(0.0, -limit[0] - x0), 'x_max': max(0.0, x1 - limit[0]),
            'y_min': max(0.0, -limit[1] - y0), 'y_max': max(0.0, y1 - limit[1])}
    if max(over.values()) <= AUTOFIT_TOLERANCE_MM:
        return shape
    fit = c.record.setdefault('_pad_fit', {'trimmed': 0, 'lost': [], 'shrink': dict.fromkeys(over, 0.0)})
    for side, value in over.items():
        fit['shrink'][side] = max(fit['shrink'][side], value)
    if diameter > 2 * limit.min():
        fit['lost'].append([float(v) for v in point])
        return shape
    radius = float(c.pillar_radius if c.foot_radii is None else np.max(c.foot_radii))
    safe = limit - AUTOFIT_INSET_MM
    if np.any(np.abs(point) + radius > safe):
        fit['lost'].append([float(v) for v in point])
        return shape
    import manifold3d as m
    x, y = safe
    fit['trimmed'] += 1
    return shape ^ m.CrossSection([[(-x, -y), (x, -y), (x, y), (-x, y)]])


def _foot_pads(c):
    """A pad (disc, or capsule for skate) under each unique foot; returns the shapes."""
    support, record = c.support, c.record
    thickness = float(support['base_thickness_mm']) or float(support['raft_thickness_mm'])
    diameter = float(support['base_touch_diameter_mm']) or 2 * (
        c.pillar_radius + float(support['raft_expansion_mm']))
    radius = diameter / 2
    if radius <= c.pillar_radius:
        raise VoxelMillError('invalid_support', 'support.base_touch_diameter_mm must exceed the pillar diameter')
    record.update(pad_diameter_mm=diameter, pad_thickness_mm=thickness)
    shapes = []
    for point in c.unique:
        c.cancel.check()
        if c.kind == 'skate':
            length = float(support['base_skate_length_mm']) or diameter
            if length < diameter:
                raise VoxelMillError('invalid_support', 'Skate length must be at least the touch diameter')
            half = (length - diameter) / 2
            shape = _capsule((-half, 0), (half, 0), radius).rotate(
                float(support['base_rotation_deg'])).translate(tuple(point))
        else:
            shape = _circle(radius, point, segments=24 if c.kind == 'pad' else CIRCLE_SEGMENTS)
        shapes.append(_fit_pad(c, shape, point, diameter))
    if c.kind == 'skate':
        record['skate_length_mm'] = length
    return thickness, shapes


def _extruded(c, footprint, thickness):
    c.cancel.check()
    return _extrude(footprint, thickness, float(c.support['base_edge_slope_deg']),
                    float(c.settings['process']['layer_height_mm']), c.record, c.cancel)


def _base_pads(c):
    """``pad``: round pads; ``skate``: capsule feet. Overlapping feet merge."""
    thickness, shapes = _foot_pads(c)
    footprint = _union(shapes)
    if c.kind == 'pad':
        c.record.update(removal='individual round pads; overlapping pads merge',
                        note='circular foot pads, not an inferred CHITUBOX skate shape')
    else:
        # With base_edge_slope_deg the shared extrude turns this capsule into
        # a frustum (wider at the plate); slope 0 keeps the vertical wall.
        length = c.record.pop('skate_length_mm')
        c.record.update(skate_length_mm=length, rotation_deg=float(c.support['base_rotation_deg']),
                        removal='individual skate feet; overlapping feet merge',
                        note='circular or elongated frustum when sloped, vertical capsule when not; '
                             'CHITUBOX elongation is not known')
    return _extruded(c, footprint, thickness), footprint


def _base_network(c):
    """Pads joined by struts: a spanning tree (``skeleton``), Delaunay edges and a
    rim (``triangle``), or the tree plus a clipped square/honeycomb lattice and
    rim (``grid``/``hex``)."""
    kind, support, record, unique = c.kind, c.support, c.record, c.unique
    thickness, shapes = _foot_pads(c)
    footprint = _union(shapes)
    width = float(support['base_strut_width_mm']) or 2 * c.pillar_radius
    if kind == 'triangle':
        edges, triangle_cells = triangulation_edges(unique, cancel=c.cancel)
    else:
        edges = minimum_spanning_edges(unique, cancel=c.cancel)
    tethers = []
    for a, b in edges:
        c.cancel.check()
        tethers.append(_capsule(unique[a], unique[b], width / 2))
    record.update(strut_width_mm=width, skeleton_edges=len(edges),
                  skeleton_length_mm=sum(float(np.linalg.norm(unique[a] - unique[b]))
                                         for a, b in edges))
    if kind == 'triangle':
        frame = footprint.hull()
        rim = frame - frame.offset(-width, circular_segments=CIRCLE_SEGMENTS)
        shapes.append(rim)
        record.update(triangle_edges=len(edges), triangle_cells=triangle_cells,
                      removal='connected Delaunay triangle struts, perimeter rim and foot pads; '
                              'vertical triangular openings',
                      triangle_basis='sorted-point Delaunay edges; MST fallback for degenerate feet')
    else:
        record['tree_basis'] = 'Euclidean minimum spanning tree; sorted ties'
    if kind in LATTICES:
        pitch = float(support['base_cell_size_mm'])
        if width >= pitch:
            raise VoxelMillError('invalid_support', 'Lattice strut width must be less than cell size')
        rotation = float(support['base_rotation_deg'])
        lattice, count = LATTICES[kind](footprint, pitch, width, rotation, c.cancel)
        shapes.append(lattice)
        record.update(cell_size_mm=pitch, rotation_deg=rotation, perimeter_width_mm=width,
                      cell_basis='center-to-center spacing of adjacent cells')
        if kind == 'grid':
            record.update(grid_candidate_lines=count,
                          removal='connected grid, perimeter rim and foot tree; vertical openings')
        else:
            record.update(hex_candidate_cells=count,
                          removal='connected honeycomb, perimeter rim and foot tree; '
                                  'vertical openings')
    elif kind == 'skeleton':
        record.update(removal='connected foot tree; open space between its branches')
    footprint = _union([*shapes, *tethers])
    return _extruded(c, footprint, thickness), footprint


#: One builder per ``support.base_type``. A builder returns ``(solid, footprint)``
#: and records its own evidence; ``solid`` is None when nothing is added. To add
#: a base type, write its builder, register it here, and add the name to
#: ``config.BASE_TYPES`` (a test keeps the two in step).
BASE_BUILDERS = {
    'none': _base_none,
    'plate': _base_plate,
    'pad': _base_pads,
    'skate': _base_pads,
    'skeleton': _base_network,
    'triangle': _base_network,
    'grid': _base_network,
    'hex': _base_network,
}
#: Lattice generators for the network bases that carry one.
LATTICES = {'grid': _grid, 'hex': _hexagons}
#: Bases whose cost grows with every pair of feet, so ``MAX_BASE_FEET`` applies.
COMPLEXITY_CAPPED = frozenset({'skate', 'skeleton', 'triangle', 'grid', 'hex'})
#: Bases that promise one connected piece.
MUST_CONNECT = frozenset({'skeleton', 'triangle', 'grid', 'hex'})
#: Bases simplified within one float32 step before export.
EXPORT_SIMPLIFIED = frozenset({'grid'})
