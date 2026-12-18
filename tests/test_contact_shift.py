"""A contact no tip clears slides along the surface; a ball that does not fit fails.

Slides are tried on rings at 0.25, 0.5, 0.75 and 1.0 x
contact_shift_radius_mm, 8 then 16 azimuths, each landing on the underside
of the material nearest the contact's height; the contact node records
``shifted_from``. Candidates where a straight tip clears are routed first
(screened by that cheap test), then the rest with tilts. Also: break_point_does_not_fit, determinism across runs and
hash seeds, and IncrementalPlanner.reroute.
"""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.supports import SLIDE_AZIMUTHS, SLIDE_RINGS, plan_supports, route_contacts
from test_support_clearance import CLEARANCE, box, field_of, fin_scene, slab, worst_gap


def no_tilt(**support):
    return resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none',
                                                   'tip_tilt_max_deg': 0.0, **support}})


def test_a_contact_beside_a_fin_slides_away_from_it():
    settings = no_tilt()
    solid = fin_scene(0.0)
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field_of(solid, settings), settings)
    assert plan.metrics['contacts_failed'] == 0
    assert plan.metrics['contacts_shifted'] == 1
    contact = next(node for node in plan.graph.nodes if node.kind == 'contact')
    assert contact.details['shifted_from'] == [0.0, 0.0, 9.0]
    moved = np.asarray(contact.position_mm)
    distance = float(np.linalg.norm(moved - [0.0, 0.0, 9.0]))
    radius = settings['support']['contact_shift_radius_mm']
    # On a ring, on the slab underside, away from the fin.
    assert any(distance == pytest.approx(ring * radius, abs=1e-6) for ring in SLIDE_RINGS)
    assert moved[2] == pytest.approx(9.0, abs=0.06)
    assert moved[0] < 0.0
    assert plan.metrics['shift_mm_max'] == pytest.approx(distance, abs=1e-4)
    assert worst_gap(plan, solid, settings, ((-3, -3, 0), (3, 3, 9.0))) >= CLEARANCE - 0.04


def test_the_slide_rings_and_azimuths_are_the_documented_ones():
    assert SLIDE_RINGS == (0.25, 0.5, 0.75, 1.0)
    assert SLIDE_AZIMUTHS == (8, 16)


def test_without_a_slide_radius_the_contact_fails():
    settings = no_tilt(contact_shift_radius_mm=0.0)
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field_of(fin_scene(0.0), settings), settings)
    assert plan.metrics['contacts_shifted'] == 0
    assert plan.metrics['unroutable_reasons'] == {'support_clearance': 1}


def test_a_contact_that_cannot_slide_far_enough_explains_the_search():
    # A fin on every side within the slide radius: nothing routes.
    settings = no_tilt(contact_shift_radius_mm=0.5)
    cage = slab()
    for low, high in (((0.45, -2, 4), (1.0, 2, 9)), ((-1.0, -2, 4), (-0.45, 2, 9)),
                      ((-2, 0.45, 4), (2, 1.0, 9)), ((-2, -1.0, 4), (2, -0.45, 9))):
        cage = cage + box(low, high)
    plan, _ = route_contacts([[0.0, 0.0, 9.0]], field_of(cage, settings), settings)
    assert plan.metrics['unroutable_reasons'] == {'support_clearance': 1}
    details = next(d for d in plan.diagnostics if d.code == 'support_unroutable').details
    assert details['shift']['radius_mm'] == 0.5
    assert details['shift']['candidates_tried'] > 0
    # Every candidate was first screened by the cheap straight-tip test (no
    # straight tip clears inside the cage), then routed in full.
    assert details['shift']['candidates_screened'] == details['shift']['candidates_tried'] \
        + details['shift']['candidates_near_rejected']
    assert 'contact_shift_radius_mm' in details['suggest']


def test_coverage_is_measured_from_where_the_contacts_ended_up():
    settings = no_tilt()
    triangles_solid = fin_scene(0.0)
    from voxelmill.geometry import manifold_triangles
    triangles = manifold_triangles(triangles_solid).astype(np.float32)
    bounds = np.asarray(triangles_solid.bounding_box(), dtype=float).reshape(2, 3)
    plan, _ = plan_supports(triangles, bounds, settings)
    shifted = [node for node in plan.graph.nodes
               if node.kind == 'contact' and (node.details or {}).get('shifted_from')]
    assert plan.metrics['contacts_shifted'] == len(shifted)
    for node in shifted:
        assert math.dist(node.details['shifted_from'], node.position_mm) <= \
            settings['support']['contact_shift_radius_mm'] + 1e-9
    assert plan.metrics['contacts_failed'] == 0


def test_a_break_point_ball_that_does_not_fit_fails_with_its_own_reason():
    # A 2 mm ball fits the stock 2.25 mm tip, but a contact 1.2 mm over the
    # plate only gets a 1.45 mm tip (1.2 mm plus 0.25 mm penetration).
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none',
                                                       'break_point_diameter_mm': 2.0}})
    low = box((-3, -3, 1.2), (3, 3, 2.2))
    plan, _ = route_contacts([[0.0, 0.0, 1.2]], field_of(low, settings), settings)
    assert plan.metrics['unroutable_reasons'] == {'break_point_does_not_fit': 1}
    details = next(d for d in plan.diagnostics if d.code == 'support_unroutable').details
    assert details['ball'] == {'diameter_mm': 2.0, 'tip_span_mm': pytest.approx(1.45)}
    assert 'break_point_diameter_mm' in details['suggest']
    assert plan.metrics['contacts_shifted'] == 0
    # The same contact routes without the ball.
    settings['support']['break_point_diameter_mm'] = 0.0
    plain, _ = route_contacts([[0.0, 0.0, 1.2]], field_of(low, settings), settings)
    assert plain.metrics['contacts_failed'] == 0


SCENE = '''
import json, sys
sys.path.insert(0, {tests!r})
from test_contact_shift import summary
print(json.dumps(summary()))
'''


def summary():
    """A routed plate with tilts and slides, as plain data."""
    settings = resolve_settings(overrides={'support': {'auto_bracing': False, 'base_type': 'none',
                                                       'tip_tilt_max_deg': 10.0}})
    solid = fin_scene(0.0) + box((-2.0, -1.0, 4.0), (-1.4, 1.0, 9.0))
    contacts = [[x, y, 9.0] for x in (-0.9, 0.0, 1.8) for y in (-1.2, 0.0, 1.2)]
    plan, _ = route_contacts(contacts, field_of(solid, settings), settings)
    nodes = sorted([node.id, node.kind, [round(float(v), 9) for v in node.position_mm],
                    node.details or {}] for node in plan.graph.nodes)
    edges = sorted([edge.start, edge.end, edge.kind, round(edge.radius_mm, 9)]
                   for edge in plan.graph.edges)
    metrics = {key: plan.metrics[key] for key in ('contacts_tilted', 'contacts_shifted',
                                                  'shift_mm_max', 'clearance_refusals_by_kind',
                                                  'contacts_failed')}
    return {'nodes': nodes, 'edges': edges, 'metrics': metrics}


def test_routing_with_tilts_and_slides_is_deterministic():
    first, second = summary(), summary()
    assert first == second
    assert first['metrics']['contacts_tilted'] + first['metrics']['contacts_shifted'] > 0
    tests = str(Path(__file__).parent)
    outputs = []
    for seed in ('1', '2'):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        done = subprocess.run([sys.executable, '-c', SCENE.format(tests=tests)], env=env,
                              capture_output=True, text=True, check=True, timeout=600)
        outputs.append(json.loads(done.stdout.strip().splitlines()[-1]))
    assert outputs[0] == outputs[1] == json.loads(json.dumps(first))


def test_reroute_moves_a_support_off_an_obstacle():
    settings = resolve_settings(overrides={'support': {'auto_bracing': False},
                                           'resources': {'workers': 2}})
    from voxelmill.geometry import manifold_triangles
    solid = box((-4, -4, 6), (4, 4, 7))
    triangles = manifold_triangles(solid).astype(np.float32)
    bounds = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    out = []
    plan, _raft = plan_supports(triangles, bounds, settings, planner_out=out)
    planner = out[0]
    contact = min((node for node in plan.graph.nodes if node.kind == 'contact'),
                  key=lambda node: math.hypot(*node.position_mm[:2]))
    x, y, _z = contact.position_mm
    # An obstacle capsule along that contact's pillar, and a box beside it.
    obstacles = [((x, y, 0.5), (x, y, 3.5), 0.6), ((x + 2.0, y - 0.5, 0.0), (x + 2.5, y + 0.5, 1.0))]
    new_plan, _raft, report = planner.reroute([contact.position_mm], obstacles)
    assert report['requested'] == 1 and report['obstacles'] == 2 and not report['not_found']
    assert report['consistent']
    assert len(report['rerouted']) + len(report['dropped']) >= 1
    # Whatever routes now keeps the clearance from the obstacle capsule.
    nodes = {node.id: np.asarray(node.position_mm, dtype=float) for node in new_plan.graph.nodes}
    axis_low, axis_high = np.array([x, y, 0.5]), np.array([x, y, 3.5])
    for edge in new_plan.graph.edges:
        if edge.kind in ('brace', 'brace_foot'):
            continue
        start, end = nodes[edge.start], nodes[edge.end]
        for t in np.linspace(0, 1, 41):
            point = start + (end - start) * t
            s = np.clip(np.dot(point - axis_low, axis_high - axis_low) / 9.0, 0.0, 1.0)
            gap = np.linalg.norm(point - (axis_low + s * (axis_high - axis_low)))
            assert gap >= 0.6 + edge.radius_mm - 1e-6
    still_there = any(np.allclose(node.position_mm, [x, y, _z], atol=1e-6)
                      for node in new_plan.graph.nodes if node.kind == 'contact')
    reported = any(np.allclose(point, [x, y, _z], atol=1e-3) for point in report['rerouted'])
    assert still_there == reported or report['dropped']


def test_reroute_reports_unknown_positions():
    settings = resolve_settings(overrides={'support': {'auto_bracing': False}})
    from voxelmill.geometry import manifold_triangles
    solid = box((-2, -2, 6), (2, 2, 7))
    triangles = manifold_triangles(solid).astype(np.float32)
    bounds = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
    out = []
    plan_supports(triangles, bounds, settings, planner_out=out)
    _plan, _raft, report = out[0].reroute([(50.0, 50.0, 6.0)])
    assert report['not_found'] == [[50.0, 50.0, 6.0]]
    assert report['rerouted'] == [] and report['dropped'] == []
