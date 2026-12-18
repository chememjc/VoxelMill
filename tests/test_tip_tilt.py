"""A tip that would come within support_clearance_mm of the model tilts away from it.

Tilts are tried at 10, 20, then tip_tilt_max_deg degrees, away from the
centroid of the model cells the straight tip hit; the base moves to the
contact minus the tilted axis times the tip length, and the contact node
records ``tilt_deg``.
"""
import math
import types

import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.supports import _relative_slope_deg, _tilt_angles, _tilted_base, route_contacts
from test_support_clearance import CLEARANCE, field_of, fin_scene, worst_gap


def routed(gap, **support):
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none',
                                                       **support}})
    solid = fin_scene(gap)
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field_of(solid, settings), settings)
    return plan, settings, solid


def contact_and_base(plan):
    nodes = {node.id: node for node in plan.graph.nodes}
    tip = next(edge for edge in plan.graph.edges if edge.kind == 'tip')
    return nodes[tip.end], nodes[tip.start]


def test_tilt_angles_are_10_20_then_the_limit():
    assert _tilt_angles({'tip_tilt_max_deg': 30.0}) == [10.0, 20.0, 30.0]
    assert _tilt_angles({'tip_tilt_max_deg': 15.0}) == [10.0, 15.0]
    assert _tilt_angles({'tip_tilt_max_deg': 10.0}) == [10.0]
    assert _tilt_angles({'tip_tilt_max_deg': 0.0}) == []


def test_tilted_base_is_the_contact_minus_the_tilted_axis():
    base = _tilted_base((1.0, 2.0, 9.0), 2.0, (-1.0, 0.0), 20.0)
    assert base[0] == pytest.approx(1.0 - 2.0 * math.sin(math.radians(20)))
    assert base[1] == pytest.approx(2.0)
    assert base[2] == pytest.approx(9.0 - 2.0 * math.cos(math.radians(20)))


def test_relative_slope_of_a_tilted_tip():
    flat = types.SimpleNamespace(slope_deg=0.0, uphill=None)
    sloped = types.SimpleNamespace(slope_deg=30.0, uphill=(1.0, 0.0))
    assert _relative_slope_deg(flat, (1.0, 0.0), 20.0) == pytest.approx(20.0)
    assert _relative_slope_deg(sloped, None, 0.0) == pytest.approx(30.0)
    # Leaning uphill (towards the surface normal) by the slope aligns them.
    assert _relative_slope_deg(sloped, (1.0, 0.0), 30.0) == pytest.approx(0.0, abs=1e-3)
    assert _relative_slope_deg(sloped, (-1.0, 0.0), 30.0) == pytest.approx(60.0)


# The exact test (the model's triangles) decides what the lattice refuses: at
# 0 mm a 10 degree lean already clears the fin by 0.336 mm.
@pytest.mark.parametrize('gap, tilt', [(0.0, 10.0), (0.1, 10.0), (0.2, 10.0), (0.35, None)])
def test_a_tip_beside_a_fin_leans_away_from_it(gap, tilt):
    plan, settings, solid = routed(gap)
    assert plan.metrics['contacts_failed'] == 0
    contact, base = contact_and_base(plan)
    details = contact.details or {}
    assert details.get('tilt_deg') == tilt
    assert plan.metrics['contacts_tilted'] == (0 if tilt is None else 1)
    if tilt is not None:
        # Away from the fin (+x), by the tip length at that angle.
        tip = settings['support']['tip_length_mm']
        assert base.position_mm[0] == pytest.approx(-tip * math.sin(math.radians(tilt)))
        assert base.position_mm[2] == pytest.approx(9.0 - tip * math.cos(math.radians(tilt)))
        # A leaning tip meets the surface at an angle: its zone is larger.
        assert details['zone_radius_mm'] > 0.654
    assert worst_gap(plan, solid, settings, ((-3, -3, 0), (3, 3, 9.0))) >= CLEARANCE - 0.04


def test_tilt_respects_the_limit():
    # Capped at 10 degrees, the contact leans no further (or slides instead).
    plan, _settings, _solid = routed(0.0, tip_tilt_max_deg=10.0)
    contact, _base = contact_and_base(plan)
    assert 'tilt_deg' not in (contact.details or {}) or contact.details['tilt_deg'] <= 10.0
    assert plan.metrics['contacts_failed'] == 0


def test_without_tilt_or_slide_the_contact_fails_support_clearance():
    plan, _settings, _solid = routed(0.0, tip_tilt_max_deg=0.0, contact_shift_radius_mm=0.0)
    assert plan.metrics['contacts_failed'] == 1
    assert plan.metrics['unroutable_reasons'] == {'support_clearance': 1}
    diagnostic = next(d for d in plan.diagnostics if d.code == 'support_unroutable')
    assert 'tip_tilt_max_deg' in diagnostic.details['suggest']
    assert diagnostic.details['tip_clearance']['zone_radius_mm'] > 0
    assert diagnostic.message.startswith('No route: no tip, straight or tilted')


def test_a_manual_contact_tilts_but_never_slides():
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none',
                                                       'tip_tilt_max_deg': 0.0}})
    solid = fin_scene(0.0)
    contact = [0.0, 0.0, 9.0]
    plan, _ = route_contacts([contact], field_of(solid, settings), settings, pinned=[contact])
    assert plan.metrics['contacts_shifted'] == 0
    assert plan.metrics['unroutable_reasons'] == {'support_clearance': 1}
    automatic, _ = route_contacts([contact], field_of(solid, settings), settings)
    assert automatic.metrics['contacts_shifted'] == 1


def test_a_joined_tip_is_buried_along_its_own_axis():
    # A tip hanging from a shaft leans; its buried end continues along its
    # axis. Ending straight above the contact instead, a 45 degree tip missed
    # the contact by penetration x tan(lean) at the contact's own layer and
    # left a tiny island (a cone's point) floating.
    from voxelmill.contracts import SupportEdge, SupportGraph, SupportNode
    from voxelmill.supports import _contact_spec, _emit_joined_tip, _tip_top
    settings = resolve_settings()
    field = field_of(fin_scene(1.0), settings)
    spec = _contact_spec(settings['support'], field)
    contact = (0.0, 0.0, 9.0)
    junction = (1.0, 0.0, 8.0)
    graph = SupportGraph(nodes=[SupportNode('a', [1.0, 0.0, 6.0], 'junction'),
                                SupportNode('b', [1.0, 0.0, 9.5], 'junction')])
    edge = SupportEdge('a', 'b', 0.4, 'vertical')
    graph.edges.append(edge)
    record = {'pieces': [((1.0, 0.0, 6.0), (1.0, 0.0, 9.5), edge)], 'radius': 0.4, 'group': []}
    joint = {'junction': junction, 'record': record, 'piece': 0, 'length_mm': math.sqrt(2.0),
             'base_r': 0.4, 'zone_mm': 0.8}
    solids, records = [], []
    _emit_joined_tip(joint, 7, contact, spec, settings['support'], graph, solids, field, records, {})
    tip = solids[-1]
    top = _tip_top(junction, contact, spec.penetration)
    assert top[0] < 0.0 and top[2] < 9.0 + spec.penetration
    # The solid covers the contact at its own height and the buried end.
    section = tip.slice(9.0)
    assert section.area() > 0
    low, high = (np.asarray(v) for v in np.asarray(tip.bounding_box()).reshape(2, 3))
    assert low[0] <= top[0] - spec.contact_r * 0.5
    assert high[2] <= top[2] + spec.contact_r + 1e-6
