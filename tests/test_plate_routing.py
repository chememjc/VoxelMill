"""Plate-first routing: multi-segment plate routes, trunk joins and the anchor policy."""
import math

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.geometry import manifold_triangles
from voxelmill.support_routing import plant_foot
from voxelmill.supports import build_column_field, explain_unroutable, route_contacts


def _levels(node):
    """A node's routing details without the zone facts every contact carries since 0.7.2."""
    details = dict(node.details or {})
    assert details.pop('zone_radius_mm', 1.0) > 0
    return details or None


def _box(low, high):
    low, high = np.asarray(low, dtype=float), np.asarray(high, dtype=float)
    return m.Manifold.cube(tuple(high - low)).translate(tuple(low))


def _dome():
    """A roof over a floor, walled on three sides and open toward +X."""
    return (_box((-10, -8, 2), (10, 8, 4)) + _box((-10, -8, 30), (10, 8, 32))
            + _box((-10, -8, 4), (-8, 8, 30)) + _box((-10, -8, 4), (10, -6, 30))
            + _box((-10, 6, 4), (10, 8, 30)))


def _cup():
    """A cup open only upward, with a shelf inside it."""
    return (_box((-10, -10, 2), (10, 10, 4)) + _box((-10, -10, 4), (-8, 10, 20))
            + _box((8, -10, 4), (10, 10, 20)) + _box((-10, -10, 4), (10, -8, 20))
            + _box((-10, 8, 4), (10, 10, 20)) + _box((-8, -8, 12), (0, 8, 14)))


def _pit():
    """A block standing on the plate with a pit in its top, under a shelf."""
    block = _box((-6, -6, 0), (6, 6, 6)) - _box((-2, -2, 2), (2, 2, 6.5))
    return block + _box((-3, -3, 20), (3, 3, 22))


def _chimney():
    """A closed chamber whose only way to the plate is one narrow shaft."""
    slab = _box((-10, -10, 2), (10, 10, 8)) - m.Manifold.cylinder(10, 1.1, 1.1, 48)
    walls = (_box((-10, -10, 8), (-8, 10, 20)) + _box((8, -10, 8), (10, 10, 20))
             + _box((-10, -10, 8), (10, -8, 20)) + _box((-10, 8, 8), (10, 10, 20))
             + _box((-10, -10, 20), (10, 10, 22)))
    return slab + walls


def _route(solid, contacts, policy, workers=2, keepouts=None, printer=None, **support):
    triangles = manifold_triangles(solid).astype(np.float32)
    flat = triangles.reshape(-1, 3)
    bounds = np.stack((flat.min(axis=0), flat.max(axis=0)))
    settings = resolve_settings(overrides={'support': {'model_anchor_policy': policy, **support},
                                           'resources': {'workers': workers},
                                           **({'printer': printer} if printer else {})})
    field = build_column_field(triangles, bounds, settings)
    plan, _raft = route_contacts(contacts, field, settings, keepouts=keepouts)
    return plan, settings


def _segments(plan, kind='branched'):
    positions = {node.id: np.asarray(node.position_mm, dtype=float) for node in plan.graph.nodes}
    return [(positions[edge.start], positions[edge.end]) for edge in plan.graph.edges
            if edge.kind == kind]


def _summary(plan):
    nodes = sorted([node.id, node.kind] + [round(float(v), 6) for v in node.position_mm]
                   for node in plan.graph.nodes)
    edges = sorted([edge.start, edge.end, edge.kind, round(float(edge.radius_mm), 6)]
                   for edge in plan.graph.edges)
    return nodes, edges, plan.metrics['routing_levels']


def test_a_dome_open_on_one_side_routes_to_the_plate_instead_of_anchoring():
    anchored, _ = _route(_dome(), [(-6, 0, 30)], 'allow')
    assert anchored.metrics['routing']['model_anchor'] == 1
    assert anchored.metrics['model_anchor']['reasons'] == {'policy_allow': 1}

    plan, settings = _route(_dome(), [(-6, 0, 30)], 'last_resort')
    levels = plan.metrics['routing_levels']
    assert levels['multi_segment'] == 1 and levels['model_anchor'] == 0
    assert plan.metrics['routing']['model_anchor'] == 0
    assert plan.metrics['plate_reachable_but_anchored'] == 0
    segments = _segments(plan)
    assert 2 <= len(segments) <= 3  # at most two bends
    tangent = math.tan(math.radians(settings['support']['pillar_angle_deg']))
    for low, high in segments:
        lateral = math.hypot(*(high - low)[:2])
        assert high[2] - low[2] >= lateral * tangent - 1e-6
    feet = [node for node in plan.graph.nodes if node.kind == 'foot']
    assert len(feet) == 1 and feet[0].position_mm[2] == 0.0
    # The foot stands outside the floor, about 15 mm from the contact.
    assert feet[0].position_mm[0] > 10.0
    contact = next(node for node in plan.graph.nodes if node.kind == 'contact')
    assert _levels(contact) == {'routing_level': 'multi_segment'}
    assert len(plan.feet) == 1


def test_an_anchor_with_a_plate_route_past_the_model_counts_as_plate_reachable():
    # The dome's plate route exists, but a one-node budget cannot find it.
    plan, _ = _route(_dome(), [(-6, 0, 30)], 'last_resort', route_node_budget=1)
    assert plan.metrics['model_anchor']['reasons'] == {'budget': 1}
    assert plan.metrics['plate_reachable_but_anchored'] == 1


def test_a_plate_route_keeps_its_pillar_inside_the_edge_clearance():
    # The dome opens toward +X near the plate edge. A foot whose centre is
    # inside the usable area but whose pillar crosses it fails the plate fit,
    # because raft autofit never trims a foot circle.
    clearance = 4.6
    plan, settings = _route(_dome().translate((60, 0, 0)), [(54, 0, 30)], 'last_resort',
                            printer={'edge_clearance_mm': clearance})
    assert plan.metrics['routing_levels']['multi_segment'] == 1
    limit = settings['printer']['build_mm'][0] / 2 - clearance
    radius = settings['support']['pillar_diameter_mm'] / 2
    foot, = [node.position_mm for node in plan.graph.nodes if node.kind == 'foot']
    assert foot[0] + radius <= limit
    # Elbows too: the plate fit refuses the band at every height.
    assert max(node.position_mm[0] for node in plan.graph.nodes) + radius <= limit


def test_an_inclined_last_leg_gets_a_vertical_foot():
    points = plant_foot([(0, 0, 10), (4, 0, 6), (10, 0, 0)], 0.5)
    assert points[-1] == (9.5, 0.0, 0.0)
    assert points[-2] == pytest.approx((9.5, 0.0, 0.5))
    assert points[:2] == [(0.0, 0.0, 10.0), (4.0, 0.0, 6.0)]
    # A leg whose upper end is already that low drops straight from it.
    assert plant_foot([(0, 0, 3), (1, 0, 0.3), (1.3, 0, 0)], 0.5)[-1] == (1.0, 0.0, 0.0)
    vertical = [(0, 0, 10), (2, 0, 8), (2, 0, 0)]
    assert plant_foot(vertical, 0.5) == [tuple(map(float, p)) for p in vertical]


def test_plate_routes_stand_on_vertical_feet_that_stay_above_the_plate():
    # A tilted end disc on the plate dips below z=0, and the union then no
    # longer fits the build volume (no_feasible_placement).
    contacts = [(-6, 0, 30), (-6, 4, 30), (-6, -4, 30), (0, 0, 30), (4, 3, 30)]
    plan, _ = _route(_dome(), contacts, 'last_resort')
    assert plan.metrics['routing_levels']['multi_segment'] >= 4
    positions = {node.id: node.position_mm for node in plan.graph.nodes}
    for node in plan.graph.nodes:
        if node.kind != 'foot':
            continue
        for edge in plan.graph.edges:
            if node.id in (edge.start, edge.end):
                other = positions[edge.end if edge.start == node.id else edge.start]
                assert math.hypot(other[0] - node.position_mm[0],
                                  other[1] - node.position_mm[1]) < 1e-9
    assert min(np.asarray(solid.bounding_box()).reshape(2, 3)[0, 2] for solid in plan.solids) > -1e-6


def test_a_closed_cup_anchors_only_as_a_last_resort_and_forbid_reports_it():
    plan, _ = _route(_cup(), [(-4, 0, 12)], 'last_resort')
    assert plan.metrics['routing']['model_anchor'] == 1
    assert plan.metrics['model_anchor']['reasons'] == {'blocked_by_model': 1}
    record, = plan.metrics['model_anchors']
    assert record['reason'] == 'blocked_by_model'
    assert record['contact_mm'] == [-4.0, 0.0, 12.0]
    assert record['anchor_mm'][2] == pytest.approx(4.0, abs=0.06)
    assert record['level_failures'] == {'multi_segment': 'blocked_by_model'}
    assert plan.metrics['plate_reachable_but_anchored'] == 0
    contact = next(node for node in plan.graph.nodes if node.kind == 'contact')
    assert _levels(contact) == {'routing_level': 'model_anchor', 'anchor_reason': 'blocked_by_model'}

    forbidden, _ = _route(_cup(), [(-4, 0, 12)], 'forbid')
    assert forbidden.metrics['routing']['model_anchor'] == 0
    assert forbidden.metrics['unroutable_reasons'] == {'model_anchor_forbidden': 1}
    diagnostic, = [d for d in forbidden.diagnostics if d.code == 'support_unroutable']
    assert diagnostic.details['reason'] == 'model_anchor_forbidden'
    assert diagnostic.details['routing'] == {'multi_segment': 'blocked_by_model'}
    assert 'model_anchor_policy' in diagnostic.details['suggest']


def test_a_route_from_a_shelf_over_a_pit_goes_around_the_pit():
    plan, _ = _route(_pit(), [(0, 0, 20)], 'last_resort')
    assert plan.metrics['routing_levels']['multi_segment'] == 1
    for low, high in _segments(plan):
        for t in np.linspace(0, 1, 200):
            x, y, z = low + (high - low) * t
            # Never down into the pit, nor through the block around it.
            assert not (abs(x) < 6.5 and abs(y) < 6.5 and z < 6.5)


def test_a_contact_with_no_route_of_its_own_joins_a_plate_trunk():
    contacts = [(0, 0, 20), (2, 0, 20)]
    joined, _ = _route(_chimney(), contacts, 'last_resort', join_trunks=True)
    levels = joined.metrics['routing_levels']
    assert levels['vertical'] == 1 and levels['trunk_join'] == 1 and levels['model_anchor'] == 0
    nodes = {node.id: node for node in joined.graph.nodes}
    link, = [edge for edge in joined.graph.edges if edge.end == 'joint1']
    assert link.kind == 'branched' and link.details == {'routing_level': 'trunk_join'}
    # The trunk edge is split at the joint, so the link is plate-rooted in the graph.
    neighbours = {}
    for edge in joined.graph.edges:
        if edge.kind != 'tip':
            neighbours.setdefault(edge.start, set()).add(edge.end)
            neighbours.setdefault(edge.end, set()).add(edge.start)
    seen, frontier = set(), [link.end]
    while frontier:
        name = frontier.pop()
        if name in seen:
            continue
        seen.add(name)
        frontier.extend(neighbours.get(name, ()))
    assert any(nodes[name].kind == 'foot' and nodes[name].position_mm[2] == 0 for name in seen)

    without, _ = _route(_chimney(), contacts, 'last_resort')
    assert without.metrics['routing_levels']['model_anchor'] == 1
    loaded, _ = _route(_chimney(), contacts, 'last_resort', join_trunks=True,
                       max_contacts_per_trunk=1)
    assert loaded.metrics['routing_levels']['trunk_join'] == 0
    assert loaded.metrics['model_anchors'][0]['level_failures']['trunk_join'] == 'trunk_overloaded'


def test_plate_routes_do_not_depend_on_the_worker_count():
    contacts = [(-6, y, 30) for y in (-3, 0, 3)] + [(-3, y, 30) for y in (-3, 0, 3)]
    one, _ = _route(_dome(), contacts, 'last_resort', workers=1)
    eight, _ = _route(_dome(), contacts, 'last_resort', workers=8)
    assert one.metrics['routing_levels']['multi_segment'] >= 3
    assert _summary(one) == _summary(eight)


def test_allow_is_unchanged_by_an_empty_keepout_and_routes_every_level_it_did():
    from voxelmill.keepout import KeepOuts
    contacts = [(-6, 0, 30), (-3, 0, 30)]
    plain, _ = _route(_dome(), contacts, 'allow')
    empty, _ = _route(_dome(), contacts, 'allow', keepouts=KeepOuts())
    assert _summary(plain) == _summary(empty)
    # Under 'allow' no routing level is recorded; contacts carry only their zone.
    assert all(_levels(node) is None for node in plain.graph.nodes)
    assert all('zone_radius_mm' in node.details for node in plain.graph.nodes
               if node.kind == 'contact')
    assert 'plate_reachable_but_anchored' not in plain.metrics
    assert plain.metrics['plate_routing']['deferred'] == 0


class _NoAnchors:
    """A keep-out stand-in that forbids every anchor and has no route test."""

    def blocks_anchor(self, points):
        return np.ones(len(points), dtype=bool)

    def __bool__(self):
        return True


def test_a_keepout_rejects_a_model_anchor_landing():
    plan, _ = _route(_cup(), [(-4, 0, 12)], 'allow', keepouts=_NoAnchors())
    assert plan.metrics['routing']['model_anchor'] == 0
    assert plan.metrics['model_anchor']['rejections'] == {'keepout': 1}
    assert plan.metrics['unroutable_reasons'] == {'anchor_rejected:keepout': 1}


def test_a_gap_too_short_for_two_tips_gets_one_solid_pillar():
    settings = resolve_settings()
    assert 2 * settings['support']['min_tip_length_mm'] > 0.4
    lower = _box((-5, -5, 0), (5, 5, 3))
    for gap in (0.4, 0.05):  # the second is a single layer
        upper = _box((-5, -5, 3 + gap), (5, 5, 7))
        plan, settings = _route(lower + upper, [(0, 0, 3 + gap)], 'allow', allow_part_to_part=True,
                                short_gap_pillars=True)
        assert plan.metrics['model_anchor']['short_gap_pillars'] == 1
        assert plan.metrics['contacts_failed'] == 0
        edge, = plan.graph.edges
        assert edge.kind == 'model_anchor'
        assert edge.radius_mm == pytest.approx(settings['support']['pillar_diameter_mm'] / 2)
    # Two minimum tips fit in 1 mm: the documented thin point-to-point stays.
    upper = _box((-5, -5, 4), (5, 5, 7))
    plan, _ = _route(lower + upper, [(0, 0, 4)], 'allow', allow_part_to_part=True,
                     short_gap_pillars=True)
    assert plan.metrics['model_anchor']['short_gap_pillars'] == 0
    assert {edge.kind for edge in plan.graph.edges} == {'bottom', 'model_anchor', 'tip'}


def test_short_gap_pillars_are_off_for_mechanical_parts_and_on_for_anatomical():
    from voxelmill.config import apply_model_class_overlay
    lower = _box((-5, -5, 0), (5, 5, 3))
    upper = _box((-5, -5, 3.4), (5, 5, 7))
    assert resolve_settings()['support']['short_gap_pillars'] is False
    plan, _ = _route(lower + upper, [(0, 0, 3.4)], 'allow', allow_part_to_part=True)
    assert plan.metrics['model_anchor']['short_gap_pillars'] == 0
    assert plan.metrics['contacts_failed'] == 1
    settings = resolve_settings()
    settings['assembly']['model_class'] = 'anatomical'
    apply_model_class_overlay(settings)
    assert settings['support']['short_gap_pillars'] is True


def test_the_forbidden_reason_names_the_failed_plate_level():
    reason, message, details = explain_unroutable(
        {'routing': {'multi_segment': 'too_long'}}, {'model_anchor_policy': 'forbid'},
        anchor_forbidden=True)
    assert reason == 'model_anchor_forbidden'
    assert 'max_route_length_factor' in message
    assert details['routing'] == {'multi_segment': 'too_long'}


def _shelves():
    """Two shelves 1 mm apart, too wide for any elbow to get past."""
    return _box((-8, -8, 10), (8, 8, 12)) + _box((-8, -8, 8.5), (8, 8, 9))


def test_a_deferred_contact_reserves_only_its_anchor_tip():
    # The upper contact has no plate route and anchors on the lower shelf
    # 1 mm below, with a 0.3 mm top tip. Its 2 mm plate tip would reach
    # through the shelf into the tip of the contact under it (VM-130).
    contacts = [(0, 0, 10), (0, 0.25, 8.5)]
    allowed, _ = _route(_shelves(), contacts, 'allow')
    plan, _ = _route(_shelves(), contacts, 'last_resort')
    for routed in (allowed, plan):
        levels = routed.metrics['routing_levels']
        assert levels['vertical'] == 1 and levels['model_anchor'] == 1 and levels['unroutable'] == 0
    # The plate route fails at full resolution on its own, so the tip is never checked.
    assert plan.metrics['plate_routing']['plate_tip_blocked'] == 0
    assert plan.metrics['model_anchor']['reasons'] == {'blocked_by_model': 1}
    assert 'plate_tip_blocked' not in allowed.metrics['plate_routing']
    # forbid has no anchor to fall back on. Since 0.7.2 a plate tip that
    # cannot clear the model (it would pass through the lower shelf) is never
    # reserved, so it no longer costs the contact under it its vertical.
    forbidden, _ = _route(_shelves(), contacts, 'forbid')
    assert forbidden.metrics['unroutable_reasons'] == {'model_anchor_forbidden': 1}
    assert forbidden.metrics['routing_levels']['vertical'] == 1


def test_a_deferred_contact_with_no_anchor_reserves_no_tip():
    # Every anchor is forbidden, so the upper contact can only be unroutable
    # here; its tip must not cost the contact below its vertical.
    contacts = [(0, 0, 10), (0, 0.25, 8.5)]
    allowed, _ = _route(_shelves(), contacts, 'allow', keepouts=_NoAnchors())
    plan, _ = _route(_shelves(), contacts, 'last_resort', keepouts=_NoAnchors())
    for routed in (allowed, plan):
        assert routed.metrics['routing_levels']['vertical'] == 1
        assert routed.metrics['unroutable_reasons'] == {'anchor_rejected:keepout': 1}


def test_a_short_anchor_reservation_leaves_room_for_the_tip_under_it():
    # A pin 1 mm under the first contact: it reserves only its 0.3 mm anchor
    # tip, not the 2 mm plate tip through the pin. The second contact, on the
    # pin's underside, can then reserve its own tip and take the plate route
    # out of the dome; the first, whose route would cross that tip, anchors
    # on the pin. With the full reservation the second was unroutable.
    pin = _box((-6.5, -0.5, 28.0), (-5.5, 0.5, 29.0))
    plan, _ = _route(_dome() + pin, [(-6, 0, 30), (-6, 0.25, 28.0)], 'last_resort')
    levels = plan.metrics['routing_levels']
    assert levels['multi_segment'] == 1 and levels['model_anchor'] == 1 and levels['unroutable'] == 0
    anchor, = plan.metrics['model_anchors']
    assert anchor['contact_mm'] == [-6.0, 0.0, 30.0]
    contact = next(node for node in plan.graph.nodes if node.id == 'contact1')
    assert _levels(contact) == {'routing_level': 'multi_segment'}


def test_a_plate_route_whose_full_tip_is_blocked_falls_back_to_the_anchor(monkeypatch):
    import voxelmill.supports as supports
    # 5 mm under the contact: the 2 mm plate tip ends well above the pin
    # (one 1 mm under it would be in the tip's own column, VM-139).
    pin = _box((-6.5, -0.5, 24.0), (-5.5, 0.5, 25.0))
    alone, _ = _route(_dome() + pin, [(-6, 0, 30)], 'last_resort', join_trunks=True)
    assert alone.metrics['routing_levels']['multi_segment'] == 1
    tip_blocked = supports._tip_blocked
    checks = []

    def plate_tip_taken(field, start, end, radius):
        # Free when the contact is deferred and when its anchor's tip (as
        # long as the plate tip here) is placed; by the time its plate route
        # is emitted, something stands in the plate tip.
        if abs(start[2] - 28.0) < 1e-9 and end[2] == 30:
            checks.append(start)
            return len(checks) > 2
        return tip_blocked(field, start, end, radius)

    monkeypatch.setattr(supports, '_tip_blocked', plate_tip_taken)
    plan, _ = _route(_dome() + pin, [(-6, 0, 30)], 'last_resort', join_trunks=True)
    assert plan.metrics['routing_levels']['model_anchor'] == 1
    assert plan.metrics['plate_routing']['plate_tip_blocked'] == 1
    anchor, = plan.metrics['model_anchors']
    assert anchor['reason'] == 'collides_supports'
    assert anchor['anchor_mm'] == [-6.0, 0.0, 25.0]
    assert anchor['level_failures']['tip'] == 'plate_tip_blocked'
    assert plan.metrics['plate_reachable_but_anchored'] == 1


#: Seven single elbows out of the dome's opening fence it off for a contact
#: deeper inside, whose plate route has to leave the same way.
_FENCE = [(8, y, 30) for y in (-4.5, -3, -1.5, 0, 1.5, 3, 4.5)] + [(-6, 0, 30)]


def _integrity(plan):
    from voxelmill.collisions import support_overlaps
    ids = [node.id for node in plan.graph.nodes]
    assert len(ids) == len(set(ids))
    used = {edge.start for edge in plan.graph.edges} | {edge.end for edge in plan.graph.edges}
    assert used == set(ids)
    assert support_overlaps(plan.graph)['overlaps'] == 0
    assert all(solid is not None for solid in plan.solids)
    assert len(plan.feet) == sum(node.kind == 'foot' for node in plan.graph.nodes)


def test_unfencing_moves_a_single_elbow_out_of_the_way_of_a_plate_route():
    settings = resolve_settings()
    assert settings['support']['unfence_plate_routes'] is True  # on by default since 0.7.0
    fenced, _ = _route(_dome(), _FENCE, 'last_resort', unfence_plate_routes=False)
    assert fenced.metrics['routing_levels']['branched'] == 7
    assert fenced.metrics['model_anchor']['reasons'] == {'collides_supports': 1}
    assert 'unfence' not in fenced.metrics['plate_routing']
    off, _ = _route(_dome(), _FENCE, 'last_resort', unfence_plate_routes=False)
    assert _summary(off) == _summary(fenced)

    plan, _ = _route(_dome(), _FENCE, 'last_resort', unfence_plate_routes=True)
    levels = plan.metrics['routing_levels']
    assert levels['model_anchor'] == 0 and levels['unroutable'] == 0
    assert levels['branched'] + levels['multi_segment'] == 8 and levels['multi_segment'] >= 1
    stats = plan.metrics['plate_routing']['unfence']
    assert stats['attempts'] == 1 and stats['kept'] == 1 and stats['anchors_recovered'] == 1
    assert 1 <= stats['neighbours_moved'] <= 3
    deep = next(node for node in plan.graph.nodes if node.id == 'contact7')
    assert _levels(deep) == {'routing_level': 'multi_segment'}
    feet = [node for node in plan.graph.nodes if node.kind == 'foot']
    assert len(feet) == 8 and all(node.position_mm[2] == 0.0 for node in feet)
    _integrity(plan)
    _integrity(fenced)


def test_unfencing_restores_everything_when_a_neighbour_cannot_be_routed_again(monkeypatch):
    import voxelmill.supports as supports
    from voxelmill.support_routing import RouteLattice
    fenced, _ = _route(_dome(), _FENCE, 'last_resort', unfence_plate_routes=False)
    calls = {'n': 0}
    plate_route = supports._plate_route

    def first_pass_only(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] > len(_FENCE):  # only a reroute calls it again
            return None, None, None, False
        return plate_route(*args, **kwargs)

    search = RouteLattice.search

    def no_released_route(self, *args, released=None, **kwargs):
        if released is not None:
            return {'status': 'failed', 'reason': 'collides_supports', 'expansions': 0}
        return search(self, *args, **kwargs)

    monkeypatch.setattr(supports, '_plate_route', first_pass_only)
    monkeypatch.setattr(RouteLattice, 'search', no_released_route)
    plan, _ = _route(_dome(), _FENCE, 'last_resort', unfence_plate_routes=True)
    stats = plan.metrics['plate_routing']['unfence']
    assert stats['attempts'] == 1 and stats['kept'] == 0 and stats['restored'] == 1
    assert _summary(plan) == _summary(fenced)
    assert len(plan.solids) == len(fenced.solids)
    _integrity(plan)


def test_unfencing_does_not_depend_on_the_worker_count():
    contacts = _FENCE + [(-6, 3, 30), (-3, -3, 30)]
    one, _ = _route(_dome(), contacts, 'last_resort', workers=1, unfence_plate_routes=True)
    four, _ = _route(_dome(), contacts, 'last_resort', workers=4, unfence_plate_routes=True)
    assert one.metrics['plate_routing']['unfence']['kept'] >= 1
    assert _summary(one) == _summary(four)
    for key in ('attempts', 'kept', 'neighbours_moved', 'anchors_recovered'):
        assert (one.metrics['plate_routing']['unfence'][key]
                == four.metrics['plate_routing']['unfence'][key])


def test_the_anatomical_class_leaves_unfencing_off():
    from voxelmill.config import apply_model_class_overlay
    settings = resolve_settings()
    settings['assembly']['model_class'] = 'anatomical'
    apply_model_class_overlay(settings)
    assert settings['support']['unfence_plate_routes'] is False


def _unroutable(plan):
    return {tuple(round(float(v), 4) for v in point) for point in plan.metrics['unroutable_positions']}


@pytest.mark.parametrize('scene, contacts', [
    (_shelves, [(0, 0, 10), (0, 0.0, 8.5)]),
    (_shelves, [(0, 0, 10), (0, 0.1, 8.5)]),
    (_dome, _FENCE + [(-6, 3, 30), (-3, -3, 30), (-6, -4, 30)]),
    (_cup, [(-4, 0, 12), (-2, 3, 12), (4, 4, 20), (-6, -2, 12)]),
])
def test_last_resort_never_leaves_unroutable_a_contact_allow_anchors(scene, contacts):
    allowed, _ = _route(scene(), contacts, 'allow')
    plan, _ = _route(scene(), contacts, 'last_resort')
    # Every contact allow anchors holds that anchor until a plate level
    # replaces it, so last_resort fails only contacts allow fails too.
    assert _unroutable(plan) <= _unroutable(allowed)
    assert plan.metrics['anchorable_but_unroutable'] == 0
    stats = plan.metrics['plate_routing']
    assert stats['anchors_reserved'] == stats['anchors_released'] + stats['anchors_kept']
    assert stats['anchors_kept'] == plan.metrics['routing_levels']['model_anchor']
    assert 'anchorable_but_unroutable' not in allowed.metrics
    _integrity(plan)


def test_branch_to_neighbours_hangs_contacts_from_neighbouring_pillars():
    slab = _box((-6, -6, 25), (6, 6, 29))
    contacts = [(x, y, 25) for x in (-4.5, -1.5, 1.5, 4.5) for y in (-4.5, -1.5, 1.5, 4.5)]
    own, _ = _route(slab, contacts, 'allow')
    assert 'neighbour_branch' not in own.metrics['routing_levels']
    plan, settings = _route(slab, contacts, 'allow', branch_to_neighbours=True,
                            branch_post_length_mm=2.0)
    levels = plan.metrics['routing_levels']
    branches = levels['neighbour_branch']
    assert branches >= 4 and levels['unroutable'] == 0
    feet = [node for node in plan.graph.nodes if node.kind == 'foot']
    assert len(feet) == len(contacts) - branches
    nodes = {node.id: node for node in plan.graph.nodes}
    loads = {}
    for node in plan.graph.nodes:
        if not node.id.startswith('post'):
            continue
        order = node.id[4:]
        post, joint = np.asarray(node.position_mm), np.asarray(nodes[f'trunk_joint{order}'].position_mm)
        tip_base = np.asarray(nodes[f'joint{order}'].position_mm)
        assert tip_base[2] - post[2] == pytest.approx(2.0)
        lateral = math.hypot(*(post - joint)[:2])
        assert post[2] - joint[2] >= lateral * math.tan(math.radians(45.0)) - 1e-6
        assert lateral <= 1.5 * settings['support']['spacing_mm'] + 1e-6
        key = tuple(np.round(joint[:2], 6))
        loads[key] = loads.get(key, 1) + 1
    assert max(loads.values()) <= settings['support']['max_contacts_per_trunk']
    assert all(node.position_mm[2] == 0.0 for node in feet)
    _integrity(plan)


def test_a_plate_tip_through_a_shelf_is_not_searched_and_the_contact_anchors():
    # The contact at Z 30 has a 2 mm plate tip; a pin 1 mm under it sits in
    # that tip. No plate level can build the tip through it (VM-139).
    pin = _box((-6.5, -0.5, 28.0), (-5.5, 0.5, 29.0))
    plan, _ = _route(_dome() + pin, [(-6, 0, 30)], 'last_resort', join_trunks=True)
    routing = plan.metrics['plate_routing']
    assert routing['plate_tip_in_model'] == 1 and routing['searched'] == 0
    assert plan.metrics['routing_levels']['multi_segment'] == 0
    anchor, = plan.metrics['model_anchors']
    assert anchor['level_failures']['tip'] == 'plate_tip_in_model'
    assert anchor['level_failures']['trunk_join'] == 'plate_tip_in_model'


def test_the_first_segment_may_leave_a_wall_its_tip_base_stands_beside():
    from voxelmill.supports import _leaves_tip_clear, _shaft_clear
    wall = _box((0.0, -5.0, 0.0), (2.0, 5.0, 20.0))
    triangles = manifold_triangles(wall).astype(np.float32)
    flat = triangles.reshape(-1, 3)
    settings = resolve_settings()
    field = build_column_field(triangles, np.stack((flat.min(axis=0), flat.max(axis=0))), settings)
    base = (-0.5, 0.0, 10.0)
    # Away from the wall: the base already touches it, the segment does not get closer.
    assert _leaves_tip_clear(field, base, (-4.0, 0.0, 7.0), 0.45, 0.3)
    assert not _shaft_clear(field, (-4.0, 0.0, 7.0), base, 0.45, 0.3)
    # Along the wall, or into it, the segment approaches what the base does not touch.
    assert not _leaves_tip_clear(field, base, (-0.5, 0.0, 4.0), 0.45, 0.3)
    assert not _leaves_tip_clear(field, base, (1.0, 0.0, 6.0), 0.45, 0.3)


def test_a_route_lattice_that_does_not_fit_is_built_once_at_a_coarser_cell(monkeypatch):
    from voxelmill.contracts import ResourceBudget, VoxelMillError
    calls = []

    def require(self, estimated_bytes, operation):
        if operation != 'route lattice':
            return
        calls.append((operation, estimated_bytes))
        if len(calls) == 1:
            raise VoxelMillError('memory_budget', f'{operation} exceeds working memory budget')

    monkeypatch.setattr(ResourceBudget, 'require', require)
    plan, settings = _route(_dome(), [(-6, 0, 30)], 'last_resort')
    lattice = plan.metrics['plate_routing']['lattice']
    assert lattice['coarsened'] is True
    assert lattice['cell_mm'] == pytest.approx(1.5 * settings['support']['route_grid_mm'])
    assert [name for name, _bytes in calls] == ['route lattice', 'route lattice']
    assert calls[1][1] < calls[0][1] / 2
    assert plan.metrics['routing_levels']['multi_segment'] == 1


def test_a_route_lattice_that_still_does_not_fit_fails_memory_budget(monkeypatch):
    from voxelmill.contracts import ResourceBudget, VoxelMillError

    calls = []

    def require(self, estimated_bytes, operation):
        if operation == 'route lattice':
            calls.append(estimated_bytes)
            raise VoxelMillError('memory_budget', f'{operation} exceeds working memory budget')

    monkeypatch.setattr(ResourceBudget, 'require', require)
    with pytest.raises(VoxelMillError) as error:
        _route(_dome(), [(-6, 0, 30)], 'last_resort')
    assert error.value.code == 'memory_budget'
    assert len(calls) == 2
