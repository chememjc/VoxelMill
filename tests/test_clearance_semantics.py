"""The zone the router excuses is the zone it records, and the lattice never makes a test optimistic.

Three ways a support came within support_clearance_mm of the model outside
its zone on the 0.7.2 ear slab, each pinned by one geometry here:

* a tip leaving its contact zone past a recess rim the zone holds (the
  router excused model material inside the zone, whatever part of the
  support came close to it; the audit and a direct check excuse only the
  part of the support inside the zone);
* a model anchor's bottom connector beside a step that rises no steeper
  than 60 degrees from its foot (a slope allowance excused it beyond the
  landing zone the graph records);
* a shaft passing a wall the column lattice samples one cell late (the
  capsule scan padded the cells by half a diagonal, less than the lattice
  can hide).

And the other way: the lattice margin on top of the cell boxes made the
tests refuse vertical tips under a smooth sphere (6 of 13 tilted on a
0.2 mm-layer field), so a lattice refusal of a zoned element is decided by
the model's triangles.
"""
import math

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.geometry import manifold_triangles
from voxelmill.supports import (_brace_clear, _contact_spec, _model_anchor_candidate, _shaft_clear,
                                _tip_clear, build_column_field, lattice_margin_mm,
                                route_contacts, segment_triangle_distances)
from voxelmill.tip_zone import zones_from_graph

CLEARANCE = 0.3


def box(low, high):
    low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
    return m.Manifold.cube(tuple(high - low)).translate(tuple(low))


def field_of(solid, settings=None, pitch=0.05):
    settings = settings or resolve_settings()
    triangles = manifold_triangles(solid).astype(np.float32)
    bounds = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    bounds[0][2] = 0.0
    return build_column_field(triangles, bounds, settings, pitch_mm=pitch)


def surface_points(solid, spacing=0.03):
    mesh = solid.to_mesh()
    vertices = np.asarray(mesh.vert_properties, dtype=float)[:, :3]
    points = []
    for a, b, c in vertices[np.asarray(mesh.tri_verts)]:
        longest = max(np.linalg.norm(b - a), np.linalg.norm(c - b), np.linalg.norm(a - c))
        n = max(1, int(math.ceil(longest / spacing)))
        u, v = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing='ij')
        keep = u + v <= n
        u, v = u[keep] / n, v[keep] / n
        points.append(a + u[:, None] * (b - a) + v[:, None] * (c - a))
    return np.concatenate(points)


def worst_axis_gap(plan, solid, settings):
    """Smallest clearance of any support point outside the zones that own its edge.

    The direct check: each edge sampled every 0.02 mm (a tip as its cone),
    a sample inside a zone of a contact or anchor whose edges it touches
    (or one non-brace joint further) excused, the rest measured against the
    whole model surface -- inside the zones too.
    """
    support = settings['support']
    base_r = float(support['tip_base_diameter_mm']) / 2
    nodes = {node.id: np.asarray(node.position_mm, dtype=float) for node in plan.graph.nodes}
    kinds = {node.id: node.kind for node in plan.graph.nodes}
    edges = plan.graph.edges
    touching = {}
    for index, edge in enumerate(edges):
        if edge.kind != 'brace':
            for name in (edge.start, edge.end):
                touching.setdefault(name, set()).add(index)
    owners = {}
    for zone in zones_from_graph(plan.graph, support):
        name = zone.ids[0]
        own = set(touching.get(name, ()))
        for index in list(own):
            for other in (edges[index].start, edges[index].end):
                if other != name:
                    own |= touching.get(other, set())
        for index in own:
            owners.setdefault(index, []).append((np.asarray(zone.center), zone.radius))
    points = surface_points(solid)
    worst = math.inf
    for index, edge in enumerate(edges):
        start, end = nodes[edge.start], nodes[edge.end]
        count = max(2, int(math.ceil(np.linalg.norm(end - start) / 0.02)) + 1)
        t = np.linspace(0.0, 1.0, count)[:, None]
        samples = start + t * (end - start)
        radius = np.full(count, float(edge.radius_mm))
        if edge.kind == 'tip':
            toward_contact = t[:, 0] if kinds[edge.end] == 'contact' else 1 - t[:, 0]
            radius = base_r + (float(edge.radius_mm) - base_r) * toward_contact
        keep = np.ones(count, dtype=bool)
        for centre, zone_r in owners.get(index, ()):
            keep &= np.linalg.norm(samples - centre, axis=1) > zone_r
        for sample, r in zip(samples[keep], radius[keep]):
            worst = min(worst, float(np.min(np.linalg.norm(points - sample, axis=1))) - r)
    return worst


# --- a tip leaving its zone past a rim the zone holds ------------------------------------

def rim_scene(with_rim=True):
    """A contact on a slab underside at Z 9 and a rim block hanging beside its tip.

    The block lies wholly inside a 1 mm zone around the contact (its far
    corner 0.92 mm away), but within 0.15 mm of the tip cone just below
    where the cone's axis leaves that zone (Z 8).
    """
    solid = box((-3, -3, 9), (3, 3, 10))
    if with_rim:
        solid = solid + box((0.36, -0.3, 8.2), (0.46, 0.3, 9.0))
    return solid


def test_a_tip_leaving_its_zone_past_a_rim_inside_it_is_refused():
    contact, base, zone = (0.0, 0.0, 9.0), (0.0, 0.0, 7.0), 1.0
    exclude = [(np.asarray(contact), zone)]
    clear = field_of(rim_scene(with_rim=False))
    assert _tip_clear(clear, base, contact, 0.4, 0.15, CLEARANCE, exclude)
    field = field_of(rim_scene())
    # All of the rim's material is inside the zone, so it is excused as
    # material; the cone below Z 8 is outside the zone and comes within
    # the clearance of it, so the cone is refused.
    assert _tip_clear(field, base, contact, 0.4, 0.15, CLEARANCE, exclude) is False
    hits = []
    _tip_clear(field, base, contact, 0.4, 0.15, CLEARANCE, exclude, hits=hits)
    assert hits and all(x > 0.3 for x, _y in hits)   # the tilt leans away from the rim


def test_a_routed_contact_beside_a_rim_keeps_the_clearance_outside_its_zone():
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none'}})
    solid = rim_scene()
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field_of(solid, settings), settings)
    assert plan.metrics['contacts_failed'] == 0
    contact = next(node for node in plan.graph.nodes if node.kind == 'contact')
    details = contact.details or {}
    assert 'tilt_deg' in details or 'shifted_from' in details
    assert worst_axis_gap(plan, solid, settings) >= CLEARANCE - 0.03


# --- a bottom connector beside a step its slope allowance excused --------------------------

def step_scene(offset):
    """A floor (top at Z 5) under a slab (underside at Z 10), and a 1 mm step ``offset`` from X 0."""
    return (box((-6, -6, 0), (6, 6, 5)) + box((-6, -6, 10), (6, 6, 12))
            + box((offset, -2, 5), (offset + 2, 2, 6)))


@pytest.mark.parametrize('offset, accepted', [(0.6, False), (1.6, True)])
def test_a_bottom_connector_beside_a_step_outside_its_landing_zone(offset, accepted):
    # The anchor of a contact at (0, 0, 10) lands on the floor at Z 5 with
    # a 2 mm connector. A step 0.6 mm away rises 1 mm: no steeper than 60
    # degrees from the foot, which the old allowance excused, but it lies
    # outside the 0.8 mm landing zone and within the clearance of the
    # connector's upper part. 1.6 mm away it is clear.
    settings = resolve_settings(overrides={'support': {'allow_part_to_part': True}})
    field = field_of(step_scene(offset), settings, pitch=0.05)
    spec = _contact_spec(settings['support'], field)
    point = (0.0, 0.0, 10.0)
    grid_pad = math.hypot(field.grid.dx, field.grid.dy) / 2
    info = {}
    anchor, _small, rejected = _model_anchor_candidate(
        field, field.index_of(0.0, 0.0), field.layer_of(10.0), point, spec, settings['support'],
        CLEARANCE, grid_pad, [(point, 1.0)], None, info=info)
    if accepted:
        assert anchor is not None and not rejected
        assert info['landing_zone_mm'] < offset
    else:
        assert anchor is None and rejected
        assert info['why'] == 'connector_blocked'


# --- a shaft passing a wall the lattice samples late ----------------------------------------

def wall_scene(face, pitch):
    """A slab over a wall whose face is at ``face``, the scene shifted so a cell centre sits just before it."""
    solid = box((-3, -3, 9), (3, 3, 10)) + box((face, -1.5, 0.0), (face + 1.0, 1.5, 6.0))
    field = field_of(solid, pitch=pitch)
    centre = field.grid.x0 + (math.floor((face - field.grid.x0) / pitch) + 0.5) * pitch
    shift = face - 0.001 - centre
    return box((-3 + shift, -3, 9), (3 + shift, 3, 10)) + box((face, -1.5, 0.0), (face + 1.0, 1.5, 6.0))


def test_a_shaft_beside_a_wall_the_lattice_samples_late_is_refused():
    # The wall's face is 0.27 mm from a 0.4 mm pillar and lands 0.001 mm
    # past a cell centre, so the first material sample is a whole cell
    # (0.15 mm) further out. Padding the cells by half a diagonal (0.106 mm)
    # saw the wall 0.33 mm away; the lattice margin covers the rest.
    pitch, radius = 0.15, 0.4
    face = radius + CLEARANCE - 0.03
    field = field_of(wall_scene(face, pitch), pitch=pitch)
    first = field.grid.x0 + (math.floor((face - field.grid.x0) / pitch) + 1.5) * pitch
    assert first - face > pitch - 0.002          # the scene is aligned as intended
    assert first > radius + CLEARANCE + math.hypot(pitch, pitch) / 2   # what the padding alone saw
    assert lattice_margin_mm(field) == pytest.approx(
        math.hypot(math.hypot(pitch, pitch / 2) - math.hypot(pitch, pitch) / 2, field.dz / 2))
    assert _shaft_clear(field, (0.0, 0.0, 0.0), (0.0, 0.0, 7.0), radius, CLEARANCE) is False
    # A wall one cell beyond the clearance plus the margin is still accepted.
    far = radius + CLEARANCE + lattice_margin_mm(field) + pitch
    field = field_of(wall_scene(far, pitch), pitch=pitch)
    assert _shaft_clear(field, (0.0, 0.0, 0.0), (0.0, 0.0, 7.0), radius, CLEARANCE)


def test_the_lattice_margin_applies_to_braces_too():
    pitch, radius = 0.15, 0.225
    face = radius + CLEARANCE - 0.03
    field = field_of(wall_scene(face, pitch), pitch=pitch)
    assert _brace_clear(field, (0.0, 0.0, 1.0), (0.0, 0.0, 5.0), radius, CLEARANCE) is False


# --- a vertical tip under a sphere the lattice refused --------------------------------------

def test_a_vertical_tip_under_a_sphere_curving_away_is_clear():
    # A 6 mm sphere on a 0.15 mm, 0.2 mm-layer field; a contact 45 degrees
    # round its underside with the router's capped zone (penetration + half
    # the tip + half a cell diagonal). The cone leaves the zone 0.449 mm
    # from the sphere, 0.149 mm more than the clearance: less than the
    # lattice margin (0.118 mm) plus the stepped radius (0.049 mm) and the
    # cell boxes, so the lattice alone refuses it.
    settings = resolve_settings(overrides={'process': {'layer_height_mm': 0.2}})
    field = field_of(m.Manifold.sphere(6.0, 48).translate((0.0, 0.0, 11.0)), settings, pitch=0.15)
    s45 = math.sqrt(0.5) * 6.0
    contact, base = (0.0, -s45, 11.0 - s45), (0.0, -s45, 9.0 - s45)
    zone = [(contact, 0.15 + 1.0 + math.hypot(0.15, 0.15) / 2)]
    assert _tip_clear(field, base, contact, 0.6, 0.2, CLEARANCE, zone)
    # A zone that ends 0.6 mm down the tip leaves the cone 0.12 mm from the
    # sphere outside it: the exact test still refuses that.
    assert not _tip_clear(field, base, contact, 0.6, 0.2, CLEARANCE, [(contact, 0.6)])
    field.triangles = None
    assert not _tip_clear(field, base, contact, 0.6, 0.2, CLEARANCE, zone)


def test_segment_triangle_distances_are_exact():
    tri = np.array([[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]] * 4)
    tri[1] += (0.0, 0.0, 2.0)
    tri[2] += (3.0, 0.0, 0.0)
    tri[3] = tri[3][::-1]                                         # winding does not matter
    got = segment_triangle_distances((0.2, 0.2, -1.0), (0.2, 0.2, 1.0), tri)
    assert got.tolist() == pytest.approx([0.0, 1.0, 3.0 - 0.2, 0.0])
    got = segment_triangle_distances((2.0, 2.0, 0.5), (3.0, 3.0, 0.5), tri[:1])
    assert got[0] == pytest.approx(math.hypot(math.hypot(1.5, 1.5), 0.5))   # to the hypotenuse
