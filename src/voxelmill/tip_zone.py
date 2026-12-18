"""The contact zone: the only place a support may touch the model.

A support is fused to the part at its contact and nowhere else. Everything
else it is made of -- the tip cone below the contact, pillars, shafts, braces,
anchor connectors -- must keep ``support.support_clearance_mm`` from the model.
Near the contact that is impossible by construction: the cone narrows to the
contact point, and the surface around the point is within the clearance of the
cone's upper part. The *contact zone* is a sphere around the contact that
holds exactly that part. Model material inside it is the contact's own
business; material outside it that a support element comes within the
clearance of is a collision.

The router and the per-layer intrusion audit use the same zones, so the
router never emits a support the audit reports, and the audit never excuses
material the router did not intend to touch.

The radius comes from the tip geometry and the local surface slope:

* A tip of contact radius ``r0`` and cone half-angle ``a`` hangs below a
  surface sloped at ``s`` from horizontal (material above it). At depth ``h``
  below the contact the cone's radius is ``r(h) = r0 + h tan a``, and on the
  side where the surface comes down the cone's side lies
  ``(h (1 - tan a tan s) - r0 tan s) cos s`` from the surface. It reaches the
  clearance ``c`` at the zone depth
  ``h* = (c / cos s + r0 tan s) / (1 - tan a tan s)``; above that depth the
  cone is necessarily closer than ``c``.
* Every model point within ``c`` of the cone above ``h*`` lies within
  ``hypot(h*, r(h*)) + c`` of the contact, and the buried penetration within
  ``hypot(penetration, r0)``. The radius is the larger of the two, plus half
  an analysis-cell diagonal for the lattice the router samples the model on.
* It is capped at ``penetration + tip_length / 2`` (plus the same pad), or
  at the tip's flat-surface zone where that is larger (a short, wide tip).
  A cone whose zone would need more -- a surface steeper than about
  ``90 - a`` degrees, where the cone side runs parallel to the surface or
  into it, or a little less steep than that -- is still tested straight
  against the capped zone, which excuses less; on a wall that test fails and
  the router tilts the tip away from the surface or moves the contact.

Contacts carry no surface normals, so the slope is estimated from the model's
column runs around the contact: a least-squares plane through the run
boundaries nearest the contact height (run bottoms for a contact on an
underside, run tops for an anchor landing on a top surface).

Everything here is plain float arithmetic with fixed summation order (no BLAS
dot, gotchas VM-137), so a zone is the same on every machine that rounds
``math`` functions the same way.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, NamedTuple

import numpy as np

__all__ = [
    'ContactZone', 'SurfaceFit', 'Zone', 'anchor_zone_radius_mm', 'cone_half_angle_deg',
    'contact_zone', 'contact_zone_depth_mm', 'contact_zone_radius_mm', 'sunk_mm', 'surface_fit',
    'surface_slope_deg', 'zone_cap_mm', 'zone_spheres', 'zones_from_graph',
]

#: Slope reported for a surface whose fit fails (fewer than three usable
#: columns, or collinear ones): horizontal, the common case for a contact.
DEFAULT_SLOPE_DEG = 0.0
#: A neighbouring column's run boundary counts as the same surface only
#: within this steepness of the contact; anything steeper is a wall beside it.
FIT_MAX_SLOPE_DEG = 75.0
#: Smallest radius, in mm, the slope fit samples around a point.
FIT_MIN_RADIUS_MM = 0.5
#: Fit radius in analysis cells; the larger of this and FIT_MIN_RADIUS_MM.
FIT_RADIUS_CELLS = 2.5
#: Slopes are rounded to this many degrees before they feed a decision, so a
#: last-bit difference in a libm call cannot move a zone across a sample.
SLOPE_ROUND_DEG = 1e-3
#: Fitted plane offsets (mm) are rounded the same way, for the same reason.
OFFSET_ROUND_MM = 1e-5


def cone_half_angle_deg(contact_r: float, base_r: float, length_mm: float) -> float:
    """Half-angle of a tip cone from ``base_r`` at its base to ``contact_r`` at the contact.

    A cylinder tip (or a cone narrowing upwards no faster than a cylinder)
    has half-angle 0; a cone wider at the contact than at its base is treated
    as a cylinder of the contact radius.
    """
    length = float(length_mm)
    if length <= 1e-12:
        return 0.0
    return math.degrees(math.atan(max(0.0, float(base_r) - float(contact_r)) / length))


def zone_cap_mm(penetration_mm: float, tip_length_mm: float) -> float:
    """The largest contact zone: ``penetration + tip_length / 2``."""
    return float(penetration_mm) + float(tip_length_mm) / 2


def contact_zone_depth_mm(contact_r: float, half_angle_deg: float, clearance_mm: float,
                          slope_deg: float) -> float:
    """Depth below the contact above which the cone is within the clearance of the surface.

    ``inf`` when the cone side runs parallel to the surface or into it
    (``half_angle + slope >= 90``): no depth clears it.
    """
    a = math.radians(max(0.0, float(half_angle_deg)))
    s = math.radians(min(90.0, max(0.0, float(slope_deg))))
    tan_a, tan_s, cos_s = math.tan(a), math.tan(s), math.cos(s)
    denominator = 1.0 - tan_a * tan_s
    if cos_s <= 1e-12 or denominator <= 1e-9:
        return math.inf
    return (float(clearance_mm) / cos_s + float(contact_r) * tan_s) / denominator


@dataclass(frozen=True)
class ContactZone:
    """A contact zone: its radius, the uncapped radius and whether the cap binds."""
    radius_mm: float
    raw_mm: float
    cap_mm: float
    depth_mm: float

    @property
    def capped(self) -> bool:
        """The cap binds: a straight tip clears only if it keeps the clearance outside the cap."""
        return self.raw_mm > self.cap_mm + 1e-12


def contact_zone(contact_r: float, half_angle_deg: float, clearance_mm: float, slope_deg: float,
                 *, penetration_mm: float, tip_length_mm: float,
                 grid_pad_mm: float = 0.0, sunk_mm: float = 0.0) -> ContactZone:
    """The contact zone of one tip; see the module docstring for the derivation.

    ``grid_pad_mm`` is added for the lattice the model is sampled on (half an
    analysis-cell diagonal in the router), to the cap as well: whether the
    cap binds depends on the geometry only.

    ``sunk_mm`` is how far along the tip axis the contact point lies inside
    the material (a point placed on a run boundary of the lattice rather
    than on the surface): the cone then crosses the surface that much lower
    and wider, so the zone is the one of that crossing, measured from the
    contact point (both raw and cap grow by it). The cap grows by at most
    the penetration: a point sunk deeper along its axis (an axis nearly
    parallel to the surface) is a capped zone.
    """
    sunk = max(0.0, float(sunk_mm))
    clearance = max(0.0, float(clearance_mm))
    contact_r = max(0.0, float(contact_r))
    buried = math.hypot(float(penetration_mm), contact_r)
    tan_a = math.tan(math.radians(max(0.0, float(half_angle_deg))))

    def geometric(slope, inside):
        if not math.isfinite(inside):
            return math.inf, math.inf
        surface_r = contact_r + inside * tan_a  # the cone's radius where it leaves the surface
        depth = contact_zone_depth_mm(surface_r, half_angle_deg, clearance, slope)
        if math.isinf(depth):
            return depth, math.inf
        return depth, max(buried, math.hypot(depth, surface_r + depth * tan_a) + clearance + inside)

    depth, raw = geometric(slope_deg, sunk)
    raw += float(grid_pad_mm)
    # The cap bounds the geometric zone, but never below what the tip needs
    # on a flat surface (a short, wide tip -- a fine tip -- needs more than
    # half its length there); the grid pad is sampling slack on top of
    # whatever the geometry needs, capped or not.
    cap_sunk = min(sunk, max(0.0, float(penetration_mm)))
    cap = (max(zone_cap_mm(penetration_mm, tip_length_mm) + cap_sunk, geometric(0.0, cap_sunk)[1])
           + float(grid_pad_mm))
    return ContactZone(radius_mm=min(raw, cap), raw_mm=raw, cap_mm=cap, depth_mm=depth)


def contact_zone_radius_mm(contact_r: float, half_angle_deg: float, clearance_mm: float,
                           slope_deg: float, *, penetration_mm: float, tip_length_mm: float,
                           grid_pad_mm: float = 0.0, sunk_mm: float = 0.0) -> float:
    """Radius of the contact zone, capped at ``penetration + tip_length / 2``.

    Use :func:`contact_zone` to learn whether the cap binds.
    """
    return contact_zone(contact_r, half_angle_deg, clearance_mm, slope_deg,
                        penetration_mm=penetration_mm, tip_length_mm=tip_length_mm,
                        grid_pad_mm=grid_pad_mm, sunk_mm=sunk_mm).radius_mm


def anchor_zone_radius_mm(anchor_r: float, depth_mm: float, clearance_mm: float,
                          slope_deg: float = 0.0, *, connector_half_angle_deg: float = 0.0,
                          connector_length_mm: float = 0.0, grid_pad_mm: float = 0.0,
                          sunk_mm: float = 0.0) -> float:
    """Zone where a support standing on the model (a model anchor's foot) may touch it.

    The same geometry as a contact turned upside down: the connector of
    radius ``anchor_r`` at the surface widens upward at
    ``connector_half_angle_deg`` and is sunk ``depth_mm`` into a top surface
    sloped at ``slope_deg``. Capped at ``depth`` plus the larger of half the
    connector length and the connector radius plus the clearance, so a
    pillar standing straight on the model (no connector) is excused only
    around its foot. ``sunk_mm`` as :func:`contact_zone`.
    """
    length = max(0.0, float(connector_length_mm))
    reach = max(length, 2 * (float(anchor_r) + max(0.0, float(clearance_mm))))
    return contact_zone(anchor_r, connector_half_angle_deg, clearance_mm, slope_deg,
                        penetration_mm=depth_mm, tip_length_mm=reach, grid_pad_mm=grid_pad_mm,
                        sunk_mm=sunk_mm).radius_mm


# --- slope -------------------------------------------------------------------

class SurfaceFit(NamedTuple):
    """A local plane fit: slope from horizontal and the uphill direction in XY.

    ``uphill`` is the unit XY direction in which the surface rises, or None
    when the fit is flat or failed. For a contact on an underside the
    outward surface normal leans that way, so a tilted tip's base moves
    uphill. ``samples`` is the number of columns the fit used.
    ``offset_mm`` is the fitted plane's height above the point itself
    (rounded like the slope): how far the point, set on a run boundary of
    the lattice, lies below the surface the neighbouring columns describe.
    """
    slope_deg: float
    uphill: tuple[float, float] | None
    samples: int
    offset_mm: float = 0.0


def _solve3(m, v):
    """Cramer's rule for a 3x3 system in plain floats; None when singular."""
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        return None
    x = (v[0] * (e * i - f * h) - b * (v[1] * i - f * v[2]) + c * (v[1] * h - e * v[2])) / det
    y = (a * (v[1] * i - f * v[2]) - v[0] * (d * i - f * g) + c * (d * v[2] - v[1] * g)) / det
    z = (a * (e * v[2] - v[1] * h) - b * (d * v[2] - v[1] * g) + v[0] * (d * h - e * g)) / det
    return x, y, z


def surface_fit(field: Any, point, *, facing: str = 'down', radius_mm: float | None = None) -> SurfaceFit:
    """Fit the model surface at ``point`` from the column field's runs.

    ``facing='down'`` fits an underside (the bottoms of runs: a contact),
    ``'up'`` a top surface (the tops of runs: an anchor landing). Every
    analysis column whose centre lies within ``radius_mm`` (default the
    larger of :data:`FIT_MIN_RADIUS_MM` and :data:`FIT_RADIUS_CELLS` cells)
    contributes the run boundary of that kind nearest the point's height,
    when it is no steeper than :data:`FIT_MAX_SLOPE_DEG` from the point; the
    point itself is a sample too. A least-squares plane through them gives
    the slope. Fewer than three samples or a singular fit gives a flat
    surface.
    """
    if facing not in ('down', 'up'):
        raise ValueError("facing must be 'down' or 'up'")
    grid = field.grid
    x, y, z = (float(v) for v in point)
    cell = max(float(grid.dx), float(grid.dy))
    radius = float(radius_mm) if radius_mm else max(FIT_MIN_RADIUS_MM, FIT_RADIUS_CELLS * cell)
    c0 = max(0, int(math.floor((x - radius - grid.x0) / grid.dx)))
    c1 = min(grid.width, int(math.ceil((x + radius - grid.x0) / grid.dx)))
    r0 = max(0, int(math.floor((y - radius - grid.y0) / grid.dy)))
    r1 = min(grid.height, int(math.ceil((y + radius - grid.y0) / grid.dy)))
    steep = math.tan(math.radians(FIT_MAX_SLOPE_DEG))
    xs, ys, zs = [0.0], [0.0], [0.0]
    ptr, lo, hi = field.ptr, field.lo, field.hi
    boundary = lo if facing == 'down' else hi
    for row in range(r0, r1):
        cy = float(grid.y0) + (row + .5) * float(grid.dy) - y
        for col in range(c0, c1):
            cx = float(grid.x0) + (col + .5) * float(grid.dx) - x
            lateral = math.hypot(cx, cy)
            if lateral > radius or lateral < 1e-12:
                continue
            column = row * int(grid.width) + col
            start, stop = int(ptr[column]), int(ptr[column + 1])
            if stop <= start:
                continue
            best = None
            for index in range(start, stop):
                height = float(field.z0) + int(boundary[index]) * float(field.dz) - z
                if best is None or abs(height) < abs(best) - 1e-12:
                    best = height
            if best is None or abs(best) > lateral * steep + float(field.dz):
                continue
            xs.append(cx)
            ys.append(cy)
            zs.append(best)
    count = len(xs)
    if count < 3:
        return SurfaceFit(DEFAULT_SLOPE_DEG, None, count)
    sx = sy = sz = sxx = syy = sxy = sxz = syz = 0.0
    for px, py, pz in zip(xs, ys, zs):
        sx += px
        sy += py
        sz += pz
        sxx += px * px
        syy += py * py
        sxy += px * py
        sxz += px * pz
        syz += py * pz
    solved = _solve3(((float(count), sx, sy), (sx, sxx, sxy), (sy, sxy, syy)), (sz, sxz, syz))
    if solved is None:
        return SurfaceFit(DEFAULT_SLOPE_DEG, None, count)
    height, gx, gy = solved
    gradient = math.hypot(gx, gy)
    slope = round(math.degrees(math.atan(gradient)) / SLOPE_ROUND_DEG) * SLOPE_ROUND_DEG
    uphill = (gx / gradient, gy / gradient) if gradient > 1e-9 else None
    offset = round(height / OFFSET_ROUND_MM) * OFFSET_ROUND_MM
    return SurfaceFit(float(slope), uphill, count, float(offset))


def sunk_mm(fit: SurfaceFit, facing: str = 'down', relative_slope_deg: float | None = None) -> float:
    """How far along a support axis a point lies inside the material, from its surface fit.

    ``facing='down'`` (a contact on an underside): the point is inside when
    the fitted plane lies below it; ``'up'`` (a foot on a top surface): when
    the plane lies above it. The vertical offset is turned into the
    distance to the plane and then into the distance along an axis at
    ``relative_slope_deg`` to the surface normal (default the surface's own
    slope: a vertical axis). Zero for a point on or outside the surface.
    """
    offset = float(fit.offset_mm) if facing == 'up' else -float(fit.offset_mm)
    if offset <= 0.0:
        return 0.0
    slope = math.radians(min(90.0, max(0.0, float(fit.slope_deg))))
    relative = slope if relative_slope_deg is None else math.radians(
        min(90.0, max(0.0, float(relative_slope_deg))))
    along = math.cos(relative)
    if along <= 1e-6:
        return math.inf
    return offset * math.cos(slope) / along


def surface_slope_deg(field: Any, point, *, facing: str = 'down',
                      radius_mm: float | None = None) -> float:
    """Slope from horizontal, in degrees, of the model surface at ``point``; see :func:`surface_fit`."""
    return surface_fit(field, point, facing=facing, radius_mm=radius_mm).slope_deg


# --- zones of a routed plan ----------------------------------------------------

class Zone(NamedTuple):
    """One zone of a routed plan, as the intrusion audit reads it.

    ``ids`` holds the node id first, then the ``(start, end)`` keys of the
    graph edges that end in the zone (a contact's tip, an anchor's
    connector or stub). ``kind`` is ``'contact'`` or ``'anchor'``.
    """
    center: tuple[float, float, float]
    radius: float
    ids: tuple
    kind: str


#: Node kinds whose position is a contact zone, and those that are anchor zones.
CONTACT_NODE_KINDS = ('contact',)
ANCHOR_NODE_KINDS = ('model_anchor',)


def _default_contact_radius(edge, nodes, support):
    """A contact zone from the tip edge and settings when the graph did not record one."""
    if support is None:
        return 0.0
    contact_r = float(edge.radius_mm) if edge is not None else float(support['contact_diameter_mm']) / 2
    length = float(support['tip_length_mm'])
    if edge is not None and edge.start in nodes and edge.end in nodes:
        start, end = nodes[edge.start].position_mm, nodes[edge.end].position_mm
        length = math.dist(start, end) or length
    base_r = (float(support['tip_base_diameter_mm']) / 2 if support.get('tip_base_diameter_mm')
              else float(support['pillar_diameter_mm']) / 2)
    return contact_zone_radius_mm(
        contact_r, cone_half_angle_deg(contact_r, base_r, length),
        float(support['support_clearance_mm']), DEFAULT_SLOPE_DEG,
        penetration_mm=float(support['penetration_mm']), tip_length_mm=length)


def _default_anchor_radius(edge, support):
    if support is None:
        return 0.0
    anchor_r = (float(edge.radius_mm) if edge is not None
                else float(support['model_anchor_diameter_mm']) / 2)
    depth = max(float(support['model_anchor_penetration_mm']), float(support['penetration_mm']))
    return anchor_zone_radius_mm(anchor_r, depth, float(support['support_clearance_mm']),
                                 connector_length_mm=float(support['model_anchor_length_mm']))


def zones_from_graph(graph, support: dict | None = None) -> list[Zone]:
    """Every contact zone and anchor zone of a routed support graph.

    The router records each zone's radius on its node
    (``details['zone_radius_mm']``). A node without one (a graph from before
    0.7.2) gets the flat-surface zone of its edge and ``support`` (the
    ``support`` settings table); without ``support`` such a node gets radius
    0, which excuses nothing. Zones come in node order.
    """
    nodes = {node.id: node for node in graph.nodes}
    touching: dict[str, list] = {}
    for edge in graph.edges:
        for name in (edge.start, edge.end):
            touching.setdefault(name, []).append(edge)
    zones = []
    for node in graph.nodes:
        if node.kind not in CONTACT_NODE_KINDS + ANCHOR_NODE_KINDS:
            continue
        edges = touching.get(node.id, [])
        kind = 'contact' if node.kind in CONTACT_NODE_KINDS else 'anchor'
        recorded = (node.details or {}).get('zone_radius_mm')
        if recorded is not None:
            radius = float(recorded)
        elif kind == 'contact':
            tip = next((edge for edge in edges if edge.kind == 'tip' and edge.end == node.id), None)
            radius = _default_contact_radius(tip, nodes, support)
        else:
            radius = _default_anchor_radius(edges[0] if edges else None, support)
        px, py, pz = (float(v) for v in node.position_mm)
        center = (px, py, pz)
        ids = (node.id, *((edge.start, edge.end) for edge in edges))
        zones.append(Zone(center, radius, ids, kind))
    return zones


def zone_spheres(zones) -> list:
    """``(center, radius)`` pairs, the exclusion format the router's clearance tests read."""
    return [(np.asarray(zone.center, dtype=float), float(zone.radius)) for zone in zones]
