"""Contact and anchor zones (tip_zone.py): the geometry, the cap, the slope fit."""
import math
import types

import numpy as np
import pytest

from voxelmill.supports import SupportEdge, SupportGraph, SupportNode
from voxelmill.tip_zone import (SurfaceFit, anchor_zone_radius_mm, cone_half_angle_deg, contact_zone,
                                contact_zone_depth_mm, contact_zone_radius_mm, sunk_mm, surface_fit,
                                surface_slope_deg, zone_cap_mm, zones_from_graph)

# The 0.7.2 defaults: 0.30 mm contact, 0.8 mm tip base, 2 mm tip,
# 0.25 mm penetration, 0.3 mm clearance.
R0, RB, TIP, PEN, C = 0.15, 0.4, 2.0, 0.25, 0.3
HALF = cone_half_angle_deg(R0, RB, TIP)


def _zone(slope, **kw):
    return contact_zone(R0, HALF, C, slope, penetration_mm=PEN, tip_length_mm=TIP, **kw)


def test_half_angle_of_the_default_cone():
    assert HALF == pytest.approx(math.degrees(math.atan(0.25 / 2.0)))
    assert cone_half_angle_deg(0.3, 0.3, 2.0) == 0.0
    assert cone_half_angle_deg(0.4, 0.2, 2.0) == 0.0   # wider at the contact: a cylinder
    assert cone_half_angle_deg(0.1, 0.4, 0.0) == 0.0


def test_flat_surface_zone_matches_the_closed_form():
    # Flat: h* = c (the cone side is c below the surface at depth c), the
    # rim there is r0 + c tan a, and the zone is hypot(h*, rim) + c.
    zone = _zone(0.0)
    rim = R0 + C * math.tan(math.radians(HALF))
    assert zone.depth_mm == pytest.approx(C)
    assert zone.radius_mm == pytest.approx(math.hypot(C, rim) + C)
    assert zone.radius_mm == pytest.approx(0.654, abs=1e-3)
    assert not zone.capped


@pytest.mark.parametrize('slope, expected', [(45.0, 0.996), (55.0, 1.235)])
def test_sloped_zone_grows_with_the_slope(slope, expected):
    s, a = math.radians(slope), math.radians(HALF)
    depth = (C / math.cos(s) + R0 * math.tan(s)) / (1 - math.tan(a) * math.tan(s))
    zone = _zone(slope)
    assert zone.depth_mm == pytest.approx(depth)
    assert zone.radius_mm == pytest.approx(math.hypot(depth, R0 + depth * math.tan(a)) + C)
    assert zone.radius_mm == pytest.approx(expected, abs=1e-3)
    assert not zone.capped


def test_steep_surface_caps_the_zone():
    cap = zone_cap_mm(PEN, TIP)
    assert cap == pytest.approx(1.25)
    for slope in (60.0, 75.0, 90.0 - HALF, 89.0):
        zone = _zone(slope)
        assert zone.radius_mm == pytest.approx(cap)
        assert zone.capped
    assert math.isinf(contact_zone_depth_mm(R0, HALF, C, 90.0 - HALF))
    assert contact_zone_radius_mm(R0, HALF, C, 89.0, penetration_mm=PEN,
                                  tip_length_mm=TIP) == pytest.approx(cap)


def test_zone_is_monotonic_in_slope_and_clearance():
    radii = [_zone(float(s)).radius_mm for s in range(0, 90, 5)]
    assert radii == sorted(radii)
    wider = contact_zone(R0, HALF, 0.5, 0.0, penetration_mm=PEN, tip_length_mm=TIP)
    assert wider.radius_mm > _zone(0.0).radius_mm


def test_grid_pad_is_added_to_the_zone_and_its_cap_alike():
    assert _zone(0.0, grid_pad_mm=0.1).radius_mm == pytest.approx(_zone(0.0).radius_mm + 0.1)
    assert _zone(80.0, grid_pad_mm=0.1).radius_mm == pytest.approx(zone_cap_mm(PEN, TIP) + 0.1)
    # Whether the cap binds is a property of the geometry, not of the grid.
    for slope in (0.0, 45.0, 55.0, 58.0, 60.0, 80.0):
        assert _zone(slope, grid_pad_mm=0.4).capped == _zone(slope).capped


def test_a_short_wide_tip_is_never_capped_on_a_flat_surface():
    # The fine tip: 0.5 mm long, 0.25 mm contact, 0.8 mm base. Its flat zone
    # is larger than penetration + tip/2, so that is where the cap sits.
    half = cone_half_angle_deg(0.125, 0.4, 0.5)
    flat = contact_zone(0.125, half, C, 0.0, penetration_mm=PEN, tip_length_mm=0.5)
    rim = 0.125 + C * math.tan(math.radians(half))
    assert flat.radius_mm == pytest.approx(math.hypot(C, rim) + C)
    assert flat.radius_mm > zone_cap_mm(PEN, 0.5)
    assert not flat.capped
    steep = contact_zone(0.125, half, C, 70.0, penetration_mm=PEN, tip_length_mm=0.5)
    assert steep.capped and steep.radius_mm == pytest.approx(flat.radius_mm)


def test_buried_penetration_is_always_inside_the_zone():
    deep = contact_zone(R0, HALF, 0.0, 0.0, penetration_mm=2.0, tip_length_mm=0.5)
    assert deep.radius_mm >= math.hypot(2.0, R0) - 1e-12


def test_anchor_zone_covers_a_direct_foot_but_not_the_pillar_above():
    # A 0.9 mm pillar standing straight on the model, 0.25 mm deep, no
    # connector: the zone holds the foot and its clearance ring.
    radius = anchor_zone_radius_mm(0.45, 0.25, C)
    assert radius == pytest.approx(math.hypot(C, 0.45) + C, abs=1e-9)
    assert radius <= 0.25 + (0.45 + C) + 1e-9
    # A connector cone widening upwards needs a little more.
    connector = anchor_zone_radius_mm(0.2, 0.25, C, connector_half_angle_deg=5.0,
                                      connector_length_mm=1.5)
    assert connector > anchor_zone_radius_mm(0.2, 0.25, C, connector_length_mm=1.5)


def test_a_sunk_contact_gets_the_zone_of_its_surface_crossing_plus_the_depth():
    # A contact 0.1 mm inside the material along its axis: the cone leaves
    # the surface 0.1 mm lower, that much wider, and the zone is measured
    # from the contact point.
    sunk = 0.1
    wider = R0 + sunk * math.tan(math.radians(HALF))
    plain = contact_zone(wider, HALF, C, 30.0, penetration_mm=PEN, tip_length_mm=TIP)
    zone = _zone(30.0, sunk_mm=sunk)
    assert zone.raw_mm == pytest.approx(plain.raw_mm + sunk)
    assert zone.cap_mm == pytest.approx(_zone(30.0).cap_mm + sunk)
    assert zone.radius_mm > _zone(30.0).radius_mm
    # Sunk along an axis nearly parallel to the surface: no finite zone,
    # so the capped one (grown by at most the penetration).
    lost = _zone(30.0, sunk_mm=math.inf)
    assert lost.capped and lost.radius_mm == pytest.approx(_zone(30.0).cap_mm + PEN)


def test_sunk_depth_from_the_surface_fit():
    below = SurfaceFit(30.0, (1.0, 0.0), 12, offset_mm=-0.1)   # plane 0.1 mm under the point
    above = SurfaceFit(30.0, (1.0, 0.0), 12, offset_mm=0.1)
    s = math.radians(30.0)
    assert sunk_mm(below, 'down') == pytest.approx(0.1)            # vertical axis
    assert sunk_mm(below, 'down', 0.0) == pytest.approx(0.1 * math.cos(s))   # along the normal
    assert sunk_mm(below, 'up') == 0.0 and sunk_mm(above, 'down') == 0.0
    assert sunk_mm(above, 'up') == pytest.approx(0.1)
    assert math.isinf(sunk_mm(below, 'down', 90.0))


def test_the_slope_fit_reports_how_far_the_point_lies_off_the_plane():
    field = _plane_field(20.0)
    on = surface_fit(field, (0.0, 0.0, 5.0), facing='down')
    off = surface_fit(field, (0.0, 0.0, 4.9), facing='down')
    assert abs(on.offset_mm) < 0.03
    assert off.offset_mm == pytest.approx(on.offset_mm + 0.1, abs=0.03)


def _field(columns, *, dx=0.1, dz=0.05, width=21, height=21):
    """A ColumnField-like object: ``columns[(col, row)] = [(lo_z, hi_z), ...]`` in mm."""
    grid = types.SimpleNamespace(x0=-dx * width / 2, y0=-dx * height / 2, dx=dx, dy=dx,
                                 width=width, height=height)
    ptr, lo, hi = [0], [], []
    for row in range(height):
        for col in range(width):
            for low, high in columns.get((col, row), ()):
                lo.append(int(round(low / dz)))
                hi.append(int(round(high / dz)))
            ptr.append(len(lo))
    return types.SimpleNamespace(grid=grid, ptr=np.asarray(ptr), lo=np.asarray(lo),
                                 hi=np.asarray(hi), z0=0.0, dz=dz)


def _plane_field(slope_deg, *, z_centre=5.0, facing='down'):
    """Material above an underside z = z_centre + x tan(slope) (or below a top surface)."""
    columns = {}
    width = height = 21
    for row in range(height):
        for col in range(width):
            x = -1.05 + (col + .5) * 0.1
            z = z_centre + x * math.tan(math.radians(slope_deg))
            columns[(col, row)] = [(z, 20.0)] if facing == 'down' else [(0.0, z)]
    return _field(columns, width=width, height=height)


@pytest.mark.parametrize('slope', [0.0, 20.0, 45.0, 60.0])
def test_slope_fit_reads_an_inclined_underside(slope):
    field = _plane_field(slope)
    fit = surface_fit(field, (0.0, 0.0, 5.0), facing='down')
    assert fit.slope_deg == pytest.approx(slope, abs=2.0)
    if slope:
        assert fit.uphill[0] > 0.99   # material rises towards +x
    else:
        assert fit.uphill is None or fit.slope_deg < 0.5


def test_slope_fit_reads_a_top_surface_and_ignores_a_wall_beside_it():
    field = _plane_field(30.0, facing='up')
    assert surface_slope_deg(field, (0.0, 0.0, 5.0), facing='up') == pytest.approx(30.0, abs=2.0)
    # A flat underside with a tall wall a little to one side: the wall's
    # columns are steeper than FIT_MAX_SLOPE_DEG from the point and are skipped.
    columns = {(col, row): [(5.0, 9.0)] if col < 15 else [(0.0, 9.0)]
               for row in range(21) for col in range(21)}
    assert surface_slope_deg(_field(columns), (0.0, 0.0, 5.0)) < 1.0


def test_slope_fit_is_flat_without_neighbours_and_is_deterministic():
    empty = _field({})
    assert surface_fit(empty, (0.0, 0.0, 1.0)).slope_deg == 0.0
    field = _plane_field(37.0)
    first = surface_fit(field, (0.013, -0.021, 5.0))
    assert all(surface_fit(field, (0.013, -0.021, 5.0)) == first for _ in range(5))


def test_zones_from_graph_reads_recorded_radii_and_falls_back_to_settings():
    nodes = [SupportNode('foot0', [0, 0, 0], 'foot'),
             SupportNode('junction0', [0, 0, 8], 'junction'),
             SupportNode('contact0', [0, 0, 10], 'contact', details={'zone_radius_mm': 0.81}),
             SupportNode('junction1', [3, 0, 8], 'junction'),
             SupportNode('contact1', [3, 0, 10], 'contact'),
             SupportNode('foot2', [6, 0, 4], 'model_anchor', details={'zone_radius_mm': 0.7}),
             SupportNode('contact2', [6, 0, 10], 'contact')]
    edges = [SupportEdge('foot0', 'junction0', 0.45, 'vertical'),
             SupportEdge('junction0', 'contact0', 0.15, 'tip'),
             SupportEdge('junction1', 'contact1', 0.15, 'tip'),
             SupportEdge('foot2', 'contact2', 0.45, 'model_anchor')]
    graph = SupportGraph(nodes, edges)
    support = {'contact_diameter_mm': 0.3, 'tip_length_mm': 2.0, 'tip_base_diameter_mm': 0.8,
               'pillar_diameter_mm': 0.9, 'support_clearance_mm': 0.3, 'penetration_mm': 0.25,
               'model_anchor_diameter_mm': 0.9, 'model_anchor_penetration_mm': 0.25,
               'model_anchor_length_mm': 0.0}
    zones = zones_from_graph(graph, support)
    assert [zone.ids[0] for zone in zones] == ['contact0', 'contact1', 'foot2', 'contact2']
    assert zones[0].radius == pytest.approx(0.81)
    assert zones[1].radius == pytest.approx(0.654, abs=1e-3)
    assert zones[1].kind == 'contact' and zones[2].kind == 'anchor'
    assert zones[2].radius == pytest.approx(0.7)
    assert ('junction0', 'contact0') in zones[0].ids
    # Without settings, an unrecorded zone excuses nothing.
    assert zones_from_graph(graph)[1].radius == 0.0
