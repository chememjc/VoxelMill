"""Support trees: ids, graph file, per-tree shells, exclusion, and the post-union cleanup."""
import json
from pathlib import Path

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import (SupportEdge, SupportGraph, SupportNode, VoxelMillError,
                                 graph_dict)
from voxelmill.geometry import cylinder_between
from voxelmill.pipeline import prepare
from voxelmill.supports import SupportPlan
from voxelmill.support_export import (assign_trees, exclude_trees, graph_json, solid_owners,
                                      tree_shells)
from voxelmill.union_cleanup import clean_union, zero_area_after_float32

SHAPES = Path(__file__).resolve().parents[1] / 'fixtures' / 'shapes'


def _plan():
    """Two pillars joined by a brace, plus a third pillar that has no brace."""
    nodes, edges, solids = [], [], []
    for index, x in enumerate((0.0, 10.0, 30.0)):
        nodes += [SupportNode(f'f{index}', [x, 0, 0], 'foot'),
                  SupportNode(f'c{index}', [x, 0, 8], 'contact')]
        edges.append(SupportEdge(f'f{index}', f'c{index}', 0.5, 'vertical'))
        solids.append(cylinder_between((x, 0, 0), (x, 0, 8), 0.5))
    nodes += [SupportNode('j0', [0, 0, 4], 'junction'), SupportNode('j1', [10, 0, 4], 'junction')]
    # The brace ends split the two pillars' shafts, as the planner does.
    for index in (0, 1):
        at = next(i for i, e in enumerate(edges) if e.start == f'f{index}')
        edges[at:at + 1] = [SupportEdge(f'f{index}', f'j{index}', 0.5, 'vertical'),
                            SupportEdge(f'j{index}', f'c{index}', 0.5, 'vertical')]
    edges.append(SupportEdge('j0', 'j1', 0.3, 'brace'))
    solids.append(cylinder_between((0, 0, 4), (10, 0, 4), 0.3))
    graph = SupportGraph(nodes, edges)
    return SupportPlan(graph, np.zeros((3, 2)), solids, [], {})


def _pillars(count):
    """``count`` thin pillars on a 1 mm grid; neighbours in a row overlap."""
    side = int(np.ceil(np.sqrt(count)))
    return [m.Manifold.cylinder(3, 0.6, 0.6, 12).translate((k % side, (k // side) * 2.0, 0))
            for k in range(count)]


def test_batch_boolean_unions_a_plate_past_the_old_256_solid_cap():
    from voxelmill.support_export import batch_boolean_solids
    assert batch_boolean_solids([]) is None
    assert batch_boolean_solids([None]) is None
    solids = _pillars(300)
    reference = m.Manifold.batch_boolean(solids, m.OpType.Add)
    settings = {'assembly': {'isolate_booleans': 'never'}}
    joined = batch_boolean_solids(solids, settings=settings)
    assert joined is not None and joined.status() == m.Error.NoError
    assert joined.volume() == pytest.approx(reference.volume(), rel=1e-9)
    assert len(joined.decompose()) == len(reference.decompose())


def test_batch_boolean_returns_none_and_warns_when_the_worker_crashes(monkeypatch):
    from voxelmill.support_export import batch_boolean_solids
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_TEST_GEOMWORKER_CRASH', 'segv')
    warnings = []
    joined = batch_boolean_solids(_pillars(300), warnings=warnings)
    assert joined is None
    assert warnings and warnings[0]['code'] == 'exact_union_unavailable'
    assert warnings[0]['reason'] == 'native_crash'


def test_tree_shells_keep_a_group_past_the_old_cap():
    """A tree of more than 256 solids still gets its own exact shell."""
    # Short overlapping segments stacked on one edge axis: all one tree.
    solids = [m.Manifold.cylinder(0.5, 0.4 + 0.1 * (k % 3), -1, 12).translate((0, 0, 0.1 * k))
              for k in range(300)]
    nodes = [SupportNode('f', [0, 0, 0], 'foot'), SupportNode('c', [0, 0, 30.5], 'contact')]
    graph = SupportGraph(nodes, [SupportEdge('f', 'c', 0.5, 'vertical')])
    assign_trees(graph)
    shells, braces = tree_shells(graph, solids, settings={'assembly': {'isolate_booleans': 'never'}})
    assert braces is None and sorted(shells) == [0]
    whole = m.Manifold.batch_boolean(solids, m.OpType.Add)
    assert shells[0].volume() == pytest.approx(whole.volume(), rel=1e-9)
    assert len(shells[0].decompose()) == 1


def test_trees_exclude_braces_and_braces_record_both_trees():
    plan = _plan()
    trees = assign_trees(plan.graph)
    assert sorted(trees) == [0, 1, 2]
    brace = next(e for e in plan.graph.edges if e.kind == 'brace')
    assert brace.details['trees'] == [0, 1] and brace.tree_id == 0
    # An isolated brace end does not become a tree of its own.
    assert all(n.tree_id in (0, 1, 2) for n in plan.graph.nodes)


def test_unset_tree_fields_stay_out_of_serialised_graph():
    plan = _plan()
    text = json.dumps(graph_dict(plan.graph))
    assert 'tree_id' not in text and 'details' not in text
    assign_trees(plan.graph)
    assert 'tree_id' in json.dumps(graph_dict(plan.graph))


def test_graph_json_schema():
    plan = _plan()
    data = graph_json(plan.graph)
    assert data['schema_version'] == 1
    assert [t['id'] for t in data['trees']] == [0, 1, 2]
    assert {'id', 'kind', 'position_mm', 'tree_id'} <= set(data['nodes'][0])
    assert {'start', 'end', 'kind', 'radius_mm', 'tree_id'} <= set(data['edges'][0])
    brace = next(e for e in data['edges'] if e['kind'] == 'brace')
    assert brace['trees'] == [0, 1]
    json.dumps(data)


def test_solids_follow_their_edges():
    plan = _plan()
    owners = solid_owners(plan.graph, plan.solids)
    assert [o[0] for o in owners] == ['tree', 'tree', 'tree', 'brace']
    assert [o[1] for o in owners[:3]] == [0, 1, 2]


def test_tree_shells_are_closed_manifolds():
    plan = _plan()
    shells, braces = tree_shells(plan.graph, plan.solids)
    assert sorted(shells) == [0, 1, 2]
    for shell in (*shells.values(), braces):
        assert shell.status() == m.Error.NoError and shell.volume() > 0
        assert len(shell.decompose()) == 1
    whole = m.Manifold.batch_boolean(plan.solids, m.OpType.Add).volume()
    assert whole <= sum(s.volume() for s in shells.values()) + braces.volume() + 1e-9


def test_exclude_trees_drops_tree_and_touching_braces():
    plan = _plan()
    kept, summary = exclude_trees(plan, [1])
    assert summary['solids_removed'] == 2
    assert not any(e.kind == 'brace' for e in kept.graph.edges)
    assert {n.tree_id for n in kept.graph.nodes} == {0, 2}
    kept, _ = exclude_trees(_plan(), [2])
    assert any(e.kind == 'brace' for e in kept.graph.edges) and len(kept.solids) == 3


def test_exclude_unknown_tree_is_rejected():
    with pytest.raises(VoxelMillError) as error:
        exclude_trees(_plan(), [9])
    assert error.value.code == 'unknown_tree'


def test_prepare_exclude_trees_removes_those_solids(tmp_path):
    settings = resolve_settings()
    graph = tmp_path / 'graph.json'
    full = prepare(SHAPES / 'cone.stl', settings, output=tmp_path / 'full.stl',
                   components=True, graph_out=graph)
    data = json.loads(graph.read_text())
    ids = [t['id'] for t in data['trees']]
    assert ids and Path(full['export']['components']['graph']).exists()
    assert Path(full['export']['components']['trees'][str(ids[0])]).exists()
    cut = prepare(SHAPES / 'cone.stl', settings, output=tmp_path / 'cut.stl',
                  exclude_trees=(ids[0],), allow_unresolved=True)
    stage = cut['stages']['support_trees']
    assert stage['excluded_trees'] == [ids[0]] and stage['solids_removed'] > 0
    assert cut['export']['triangles'] < full['export']['triangles']


def test_cli_rejects_exclude_trees_for_stl_commands(tmp_path):
    from voxelmill.cli import main
    out = str(tmp_path / 'x.goo')
    for command in ('slice', 'validate'):
        extra = ['--output', out] if command == 'slice' else []
        code = main([command, str(SHAPES / 'cube.stl'), '--exclude-trees', '1', *extra])
        assert code != 0


def _sliver_solid():
    """A cube with a 0.3 micron plate on top.

    The plate is valid in float64, but its side walls are thinner than the
    float32 step at z = 10, so they become zero-area triangles on export.
    """
    base = m.Manifold.cube((10, 10, 10))
    plate = m.Manifold.cube((4, 4, 3e-7)).translate((3, 3, 10 - 1e-7))
    return base + plate


def test_clean_union_removes_float32_zero_area_slivers():
    solid = _sliver_solid()
    assert zero_area_after_float32(solid) > 0
    cleaned, info = clean_union(solid)
    assert info['status'] == 'cleaned'
    assert cleaned.status() == m.Error.NoError and len(cleaned.decompose()) == 1
    assert zero_area_after_float32(cleaned) == 0
    assert cleaned.volume() == pytest.approx(solid.volume(), rel=1e-6)


def test_clean_union_skips_the_simplify_when_nothing_is_degenerate():
    import manifold3d as m
    solid = m.Manifold.cube((5.0, 5.0, 5.0)) + m.Manifold.cylinder(8.0, 1.0, 1.0, 32)
    cleaned, info = clean_union(solid)
    assert cleaned is solid
    assert info['status'] == 'unchanged' and info['reason'] == 'no_folds'


def test_union_cleanup_is_skipped_above_the_face_limit_and_for_old_projects():
    from voxelmill.config import DEFAULTS, fill_legacy_settings
    assert DEFAULTS['assembly']['union_cleanup_max_faces'] == 100_000_000
    legacy = {'assembly': {'union': 'auto'}}
    fill_legacy_settings(legacy)
    assert legacy['assembly']['union_cleanup_max_faces'] == 0
