"""Contact-only touching: every support element keeps support_clearance_mm from the model.

Only a contact's own zone (tip_zone.py) may touch the part. A wall 0.2 mm
from an element (inside the default 0.3 mm clearance) refuses it, or the
router moves it; a wall 0.4 mm away is accepted. (The tests add the
lattice margin, 0.032 mm on these 0.05 mm fields, and a wall's face can
fall just short of a cell centre, so 0.35 mm is accepted only where the
face happens to sit well on the lattice.) Each element kind is checked at
the clearance test it is built with, and whole plans are checked afterwards
by an independent exact distance test against the model surface.
"""
import math

import manifold3d as m
import numpy as np
import pytest

from voxelmill import kernels
from voxelmill.config import resolve_settings
from voxelmill.geometry import manifold_triangles
from voxelmill.supports import (_brace_clear, _model_stub, _shaft_clear, _tip_clear, _weld_zones,
                                build_column_field, route_contacts, stub_reach_mm)
from voxelmill.tip_zone import zones_from_graph

CLEARANCE = 0.3
REFUSED, ACCEPTED = 0.2, 0.4
PITCH = 0.05


def box(low, high):
    low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
    return m.Manifold.cube(tuple(high - low)).translate(tuple(low))


def field_of(solid, settings=None, pitch=PITCH):
    settings = settings or resolve_settings()
    triangles = manifold_triangles(solid).astype(np.float32)
    bounds = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    bounds[0][2] = 0.0
    return build_column_field(triangles, bounds, settings, pitch_mm=pitch)


def slab():
    """A slab whose underside is at Z 9."""
    return box((-3, -3, 9), (3, 3, 10))


# --- each element kind at its own clearance test -------------------------------------------

@pytest.mark.parametrize('gap, clear', [(REFUSED, False), (ACCEPTED, True)])
def test_tip_cone(gap, clear):
    # The default cone (0.8 mm base, 0.3 mm contact, 2 mm) hanging from
    # (0, 0, 9) is tested as four stepped capsules, each at its wider end:
    # 0.4, 0.3375, 0.275, 0.2125 mm. A wall from Z 8 up to the slab, outside
    # the 0.654 mm contact zone, ``gap`` from the second capsule (Z 7.5-8).
    contact, base = (0.0, 0.0, 9.0), (0.0, 0.0, 7.0)
    face = 0.3375 + gap
    field = field_of(slab() + box((face, -1.5, 8.0), (face + 0.5, 1.5, 9.0)))
    exclude = [(np.asarray(contact), 0.654)]
    assert _tip_clear(field, base, contact, 0.4, 0.15, CLEARANCE, exclude) is clear


@pytest.mark.parametrize('gap, clear', [(REFUSED, False), (ACCEPTED, True)])
def test_pillar(gap, clear):
    field = field_of(slab() + box((0.45 + gap, -1.5, 0.0), (1.5, 1.5, 6.0)))
    assert _shaft_clear(field, (0.0, 0.0, 0.0), (0.0, 0.0, 7.0), 0.45, CLEARANCE) is clear


@pytest.mark.parametrize('gap, clear', [(REFUSED, False), (ACCEPTED, True)])
def test_shaft_or_branch(gap, clear):
    # A 45 degree branch in the XZ plane and a wall parallel to it in Y.
    field = field_of(slab() + box((0.5, 0.45 + gap, 2.0), (2.5, 2.0, 6.0)))
    assert _shaft_clear(field, (0.0, 0.0, 6.0), (3.0, 0.0, 3.0), 0.45, CLEARANCE) is clear


@pytest.mark.parametrize('gap, clear', [(REFUSED, False), (ACCEPTED, True)])
def test_brace(gap, clear):
    # Braces are tested with _brace_clear and no exclusion (supports._brace).
    radius = 0.225
    field = field_of(slab() + box((0.5, radius + gap, 2.0), (2.5, 2.0, 6.0)))
    assert _brace_clear(field, (0.0, 0.0, 3.0), (3.0, 0.0, 5.5), radius, CLEARANCE) is clear


@pytest.mark.parametrize('gap, clear', [(REFUSED, False), (ACCEPTED, True)])
def test_trunk(gap, clear):
    # Tree trunks are vertical capsules tested with _brace_clear (trunk_blocked).
    radius = 0.6
    field = field_of(slab() + box((radius + gap, -1.5, 0.0), (2.0, 1.5, 5.0)))
    assert _brace_clear(field, (0.0, 0.0, 0.0), (0.0, 0.0, 6.0), radius, CLEARANCE) is clear


def test_a_slanted_strut_scan_is_still_conservative():
    # brace_clear_scan narrows each cell's Z span to where the vertical line
    # through its centre meets the capsule grown by half a cell diagonal.
    # Every material point of a cell within reach must still be reported.
    rng = np.random.default_rng(7)
    solid = slab()
    for _ in range(12):
        low = rng.uniform((-2.5, -2.5, 1.0), (2.0, 2.0, 7.5))
        solid = solid + box(low, low + rng.uniform(0.1, 0.8, 3))
    field = field_of(solid, pitch=0.1)
    grid = field.grid
    for _trial in range(300):
        start = rng.uniform((-2.5, -2.5, 0.5), (2.5, 2.5, 8.5))
        end = start + rng.normal(size=3) * rng.uniform(0.1, 3.0)
        radius = float(rng.uniform(0.05, 0.5))
        reach = radius + CLEARANCE
        status = _brace_clear(field, start, end, radius, CLEARANCE)
        if not status:
            continue
        # Clear: no material sample (cell corners and centres, every layer
        # boundary) may lie within reach of the strut.
        lo_x = max(0, int((min(start[0], end[0]) - reach - grid.x0) / grid.dx) - 1)
        hi_x = min(grid.width, int((max(start[0], end[0]) + reach - grid.x0) / grid.dx) + 2)
        lo_y = max(0, int((min(start[1], end[1]) - reach - grid.y0) / grid.dy) - 1)
        hi_y = min(grid.height, int((max(start[1], end[1]) + reach - grid.y0) / grid.dy) + 2)
        axis = end - start
        length2 = float(np.sum(axis * axis))
        for row in range(lo_y, hi_y):
            for col in range(lo_x, hi_x):
                lows, highs = field.runs(row * grid.width + col)
                for low, high in zip(lows.tolist(), highs.tolist()):
                    zs = field.z0 + np.arange(low, high + 1) * field.dz
                    for fx in (0.0, 0.5, 1.0):
                        for fy in (0.0, 0.5, 1.0):
                            px = grid.x0 + (col + fx) * grid.dx
                            py = grid.y0 + (row + fy) * grid.dy
                            points = np.stack((np.full(len(zs), px), np.full(len(zs), py), zs), 1)
                            rel = points - start
                            t = np.clip(np.sum(rel * axis, 1) / max(length2, 1e-20), 0.0, 1.0)
                            gap = np.linalg.norm(rel - t[:, None] * axis, axis=1)
                            assert gap.min() > reach - 1e-9


def test_python_and_native_scans_agree_on_slanted_struts():
    if not kernels.native_enabled():
        pytest.skip('native kernels not built')
    rng = np.random.default_rng(11)
    field = field_of(slab() + box((-1, -1, 3), (1.2, 0.4, 5.5)), pitch=0.1)
    grid = field.grid
    for _ in range(200):
        start = rng.uniform((-2, -2, 1), (2, 2, 8))
        end = start + rng.normal(size=3) * 2
        reach = float(rng.uniform(0.2, 0.9))
        hdiag = math.hypot(grid.dx, grid.dy) / 2
        direction = end[:2] - start[:2]
        length2 = float(direction[0] * direction[0] + direction[1] * direction[1])
        args = (field.ptr, field.lo, field.hi, grid.x0, grid.y0, grid.dx, grid.dy, grid.width,
                grid.height, field.z0, field.dz, start, end, reach, reach ** 2, reach + hdiag,
                (reach + hdiag) ** 2, hdiag, length2, True)
        got, want = kernels.brace_clear_scan(*args), kernels.brace_clear_scan_python(*args)
        assert got[0] == want[0]
        for a, b in zip(got[1:], want[1:]):
            assert np.array_equal(np.asarray(a), np.asarray(b))


def test_a_stub_is_shorter_than_its_zones_so_no_wall_can_sit_beside_it():
    # A stub is fused at both ends and at most stub_reach_mm long: every point
    # within its radius plus the clearance lies inside one of its two end
    # zones, so the clearance test along its body can never find a wall the
    # zones do not excuse. Checked for the longest vertical and the longest
    # sideways stub.
    settings = resolve_settings()
    field = field_of(slab() + box((-3, -3, 0), (3, 3, 7.8)), settings)
    from voxelmill.supports import _contact_spec
    spec = _contact_spec(settings['support'], field)
    reach = stub_reach_mm(spec, field)
    pad = math.hypot(field.grid.dx, field.grid.dy) / 2
    rng = np.random.default_rng(3)
    for surface in ((0.0, 0.0, 9.0 - reach), (reach * 0.9, 0.0, 9.0 - reach * 0.4)):
        zones = _weld_zones(field, (0.0, 0.0, 9.0), surface, spec.contact_r, spec.penetration,
                            max(spec.anchor_depth, spec.penetration), CLEARANCE, pad, spec.tip)
        start, end = np.asarray(surface), np.array([0.0, 0.0, 9.0])
        for t in np.linspace(0, 1, 21):
            for _ in range(40):
                offset = rng.normal(size=3)
                offset *= (spec.contact_r + CLEARANCE) * rng.uniform() / np.linalg.norm(offset)
                point = start + (end - start) * t + offset
                assert any(np.linalg.norm(point - centre) <= radius for centre, radius in zones)


def test_a_stub_body_is_tested_against_the_model():
    # The same stub with clearance 0 is accepted where clearance refuses it
    # only through its zones: with no zones a wall beside it refuses it.
    settings = resolve_settings()
    field = field_of(slab() + box((-3, -3, 0), (3, 3, 8.4)), settings)
    from voxelmill.supports import _contact_spec
    spec = _contact_spec(settings['support'], field)
    column = field.index_of(0.0, 0.0)
    contact_index = field.layer_of(9.0)
    stub, why = _model_stub(field, column, contact_index, (0.0, 0.0, 9.0), spec,
                            clearance_mm=CLEARANCE, grid_pad=0.0)
    assert why is None and stub is not None
    assert len(stub['zones_mm']) == 2 and min(stub['zones_mm']) > spec.contact_r + CLEARANCE


# --- whole plans, checked by an independent exact distance test ---------------------------

def surface_points(solid, spacing=0.04, window=None):
    """Points on the solid's surface no farther apart than ``spacing``."""
    mesh = solid.to_mesh()
    vertices = np.asarray(mesh.vert_properties, dtype=float)[:, :3]
    points = []
    for a, b, c in vertices[np.asarray(mesh.tri_verts)]:
        longest = max(np.linalg.norm(b - a), np.linalg.norm(c - b), np.linalg.norm(a - c))
        n = max(1, int(math.ceil(longest / spacing)))
        u, v = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing='ij')
        keep = u + v <= n
        u, v = u[keep] / n, v[keep] / n
        pts = a + u[:, None] * (b - a) + v[:, None] * (c - a)
        if window is not None:
            (x0, y0, z0), (x1, y1, z1) = window
            pts = pts[(pts[:, 0] >= x0) & (pts[:, 0] <= x1) & (pts[:, 1] >= y0) & (pts[:, 1] <= y1)
                      & (pts[:, 2] >= z0) & (pts[:, 2] <= z1)]
        points.append(pts)
    return np.concatenate(points)


def worst_gap(plan, solid, settings, window):
    """Smallest model-to-support distance outside every zone, over the plan's capsules."""
    support = settings['support']
    nodes = {node.id: np.asarray(node.position_mm, dtype=float) for node in plan.graph.nodes}
    points = surface_points(solid, window=window)
    zones = zones_from_graph(plan.graph, support)
    outside = np.ones(len(points), dtype=bool)
    for zone in zones:
        outside &= np.linalg.norm(points - np.asarray(zone.center), axis=1) > zone.radius
    points = points[outside]
    tip_base_r = float(support['tip_base_diameter_mm']) / 2 or float(support['pillar_diameter_mm']) / 2
    worst = math.inf
    for edge in plan.graph.edges:
        if edge.kind in ('model_anchor', 'model_stub', 'small_model', 'bottom'):
            continue  # fused by design; their zones are excluded above
        start, end = nodes[edge.start], nodes[edge.end]
        axis = end - start
        length2 = float(np.sum(axis * axis))
        rel = points - start
        t = np.clip(np.sum(rel * axis, 1) / max(length2, 1e-20), 0.0, 1.0)
        distance = np.linalg.norm(rel - t[:, None] * axis, axis=1)
        if edge.kind == 'tip':
            radius = tip_base_r + (edge.radius_mm - tip_base_r) * t
        else:
            radius = edge.radius_mm
        if len(distance):
            worst = min(worst, float(np.min(distance - radius)))
    return worst


def fin_scene(gap):
    """A contact on the slab underside beside a fin, ``gap`` from its pillar's surface."""
    return slab() + box((0.45 + gap, -1.5, 4.0), (0.45 + gap + 0.5, 1.5, 9.0))


@pytest.mark.parametrize('gap', [REFUSED, ACCEPTED])
def test_a_routed_plan_keeps_the_clearance_from_a_fin(gap):
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none'}})
    solid = fin_scene(gap)
    field = field_of(solid, settings)
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field, settings)
    assert plan.metrics['contacts_failed'] == 0
    contact = next(node for node in plan.graph.nodes if node.kind == 'contact')
    details = contact.details or {}
    if gap == ACCEPTED:
        # Accepted where it is: a straight vertical, no tilt, no slide.
        assert plan.metrics['routing']['vertical'] == 1
        assert 'tilt_deg' not in details and 'shifted_from' not in details
    else:
        # Refused where it is: it leans, slides or branches away.
        assert ('tilt_deg' in details or 'shifted_from' in details
                or plan.metrics['routing']['vertical'] == 0)
        assert plan.metrics['clearance_refusals_by_kind']
    gap_found = worst_gap(plan, solid, settings, ((-3, -3, 0), (3, 3, 9.0)))
    assert gap_found >= CLEARANCE - 0.04


@pytest.mark.parametrize('gap', [REFUSED, ACCEPTED])
def test_a_model_anchor_keeps_the_clearance_from_a_post(gap):
    # A pedestal under a wide slab: the contact anchors on the pedestal top
    # at Z 8. A post standing on the pedestal beside the anchor pillar.
    pedestal = box((-5, -5, 0), (5, 5, 8)) + box((-10, -10, 14), (10, 10, 16))
    post = box((0.45 + gap, -0.5, 8.0), (0.45 + gap + 1.0, 0.5, 11.5))
    settings = resolve_settings(overrides={'support': {
        'allow_part_to_part': True, 'auto_bracing': False, 'contact_shift_radius_mm': 0.0,
        'tip_tilt_max_deg': 0.0}})
    solid = pedestal + post
    field = field_of(solid, settings, pitch=0.1)
    plan, _ = route_contacts([[0.0, 0.0, 14.0]], field, settings)
    anchors = plan.metrics['routing']['model_anchor']
    if gap == ACCEPTED:
        assert anchors == 1 and plan.metrics['contacts_failed'] == 0
    else:
        anchored_here = any(node.kind == 'model_anchor' and abs(node.position_mm[0]) < 1e-6
                            and abs(node.position_mm[1]) < 1e-6 for node in plan.graph.nodes)
        assert not anchored_here
        assert plan.metrics['clearance_refusals_by_kind'].get('anchor_shaft', 0) \
            + plan.metrics['clearance_refusals_by_kind'].get('anchor_tip', 0) \
            + plan.metrics['model_anchor']['candidates_rejected'] > 0
    if plan.metrics['contacts_routed']:
        assert worst_gap(plan, solid, settings, ((-3, -3, 7.9), (3, 3, 14.0))) >= CLEARANCE - 0.06


@pytest.mark.parametrize('gap', [REFUSED, ACCEPTED])
def test_a_small_model_weld_keeps_the_clearance_from_a_fin(gap):
    # A small-model pillar (a weld at both ends) across a 5 mm gap, and a fin
    # standing on the lower part beside its middle, outside both end zones.
    settings = resolve_settings(overrides={'support': {
        'allow_part_to_part': True, 'small_pillar_mode': 'model', 'small_pillar_diameter_mm': .4,
        'small_pillar_max_length_mm': 5, 'small_pillar_upper_depth_mm': .25,
        'small_pillar_lower_depth_mm': .25, 'part_to_part_avoidance': 0,
        'contact_shift_radius_mm': 0.0, 'tip_tilt_max_deg': 0.0}})
    lower = box((-20, -20, 0), (20, 20, 5))
    upper = box((-10, -10, 10), (10, 10, 12))
    fin = box((0.2 + gap, -1.0, 6.5), (0.2 + gap + 1.0, 1.0, 8.5)) + box(
        (0.2 + gap + 0.5, -1.0, 5.0), (0.2 + gap + 1.0, 1.0, 6.5))
    solid = lower + upper + fin
    field = field_of(solid, settings, pitch=0.1)
    plan, _ = route_contacts([[0.0, 0.0, 10.0]], field, settings)
    if gap == ACCEPTED:
        assert plan.metrics['small_model_pillars'] == 1
    else:
        assert plan.metrics['small_model_pillars'] == 0
        assert plan.metrics['clearance_refusals_by_kind'].get('weld', 0) >= 1
