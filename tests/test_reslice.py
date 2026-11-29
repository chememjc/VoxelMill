"""Reslicing a stored project at another layer height."""
import json
from pathlib import Path

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.cli import main
from voxelmill.config import resolve_settings
from voxelmill.mesh import write_stl
from voxelmill.pipeline import prepare
from voxelmill.project import load_project, load_support_store, save_project
from voxelmill.reslice import reslice, snap_to_grid

GAP = 3.0


def overrides(layer):
    return {'process': {'layer_height_mm': layer, 'lift_above_raft_mm': GAP},
            'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1],
                        'build_mm': [100., 80., 165.]}}


def block(size, position):
    return m.Manifold.cube(size).translate(position)


@pytest.fixture(scope='module')
def prepared(tmp_path_factory):
    """A plinth with three separate cubes floating above it, prepared at 0.05 mm."""
    directory = tmp_path_factory.mktemp('reslice')
    solid = block((4, 4, 1), (-2, -2, 0))
    for index in range(3):
        solid = solid + block((2, 2, 2), (index * 12, 0, 6))
    write_stl(directory / 'model.stl', geometry.manifold_triangles(solid).astype(np.float32))
    project = directory / 'plate.voxmil'
    report = prepare(directory / 'model.stl', resolve_settings(overrides=overrides(.05)),
                     output=directory / 'plate.stl', project=project, allow_unresolved=True)
    assert report['validation']['passed']
    return directory, project


def run(prepared, name, layer=.03, **kwargs):
    directory, project = prepared
    settings = resolve_settings(overrides=overrides(layer))
    return reslice(project, settings, output=directory / f'{name}.goo', allow_unresolved=True, **kwargs)


def test_snap_rounds_the_raft_up_to_whole_layers():
    assert snap_to_grid(1.0, .03)[1] == 34 and snap_to_grid(1.0, .05)[1] == 20
    assert snap_to_grid(1.0, .05)[0] == pytest.approx(1.0)
    assert snap_to_grid(0.0, .03) == (0.0, 0)


def test_round_trip_keeps_the_raft_gap_on_the_new_grid(prepared):
    directory, project = prepared
    stored = load_project(project)['support_store']
    assert stored['raft']['top_mm'] == pytest.approx(1.0)
    report = run(prepared, 'round', save_project=directory / 'round.voxmil')
    assert report['written'] and not report['warned']
    detail = report['reslice']
    assert detail['mode'] == 'stored_supports'
    assert detail['layer_height_mm'] == {'stored': .05, 'now': .03}
    raft = detail['raft']
    assert raft['top_mm'] == pytest.approx(raft['top_layers'] * .03, abs=1e-9)
    assert raft['top_layers'] == 34 and raft['snap_delta_mm'] == pytest.approx(.02)
    assert detail['gap']['mm'] == pytest.approx(GAP, abs=1e-6)
    assert detail['gap']['layers'] == pytest.approx(GAP / .03)
    assert (directory / 'round.goo').stat().st_size > 0
    # The saved project holds the same numbers, and reslices again from them.
    saved = load_project(directory / 'round.voxmil')
    meta = saved['support_store']
    assert meta['raft']['top_mm'] / .03 == pytest.approx(round(meta['raft']['top_mm'] / .03), abs=1e-9)
    assert meta['model_bottom_mm'] - meta['raft']['top_mm'] == pytest.approx(GAP, abs=1e-6)
    assert saved['placement']['bounds'][0][2] == pytest.approx(meta['model_bottom_mm'], abs=1e-6)
    again = reslice(directory / 'round.voxmil', resolve_settings(overrides=overrides(.04)),
                    output=directory / 'again.goo', allow_unresolved=True)
    assert again['reslice']['gap']['mm'] == pytest.approx(GAP, abs=1e-6)
    assert again['reslice']['raft']['top_mm'] == pytest.approx(25 * .04)


def test_stored_supports_exclude_a_tree(prepared):
    directory, project = prepared
    state = load_project(project)
    arrays = load_support_store(project, state)
    assert len(arrays['solid_owner']) == state['support_store']['solids'] > 0
    victim = int(state['support_store']['trees'][0])
    report = run(prepared, 'cut', exclude_trees=(victim,), save_project=directory / 'cut.voxmil')
    removed = report['reslice']['excluded_trees']
    assert removed['excluded_trees'] == [victim] and removed['solids_removed'] > 0
    kept = load_project(directory / 'cut.voxmil')['support_store']['solids']
    assert kept < state['support_store']['solids'] + report['reslice']['correction_solids_added']


def test_unknown_tree_is_rejected(prepared):
    from voxelmill.contracts import VoxelMillError
    with pytest.raises(VoxelMillError) as error:
        run(prepared, 'bad', exclude_trees=(9999,))
    assert error.value.code == 'unknown_tree'


def test_island_correction_adds_pillars_on_the_new_grid(prepared):
    directory, project = prepared
    state = load_project(project)
    graph = state['support_graph']
    ids = {node['tree_id'] for node in graph['nodes']
           if node['kind'] == 'contact' and node['position_mm'][0] > 6 and node.get('tree_id', -1) >= 0}
    assert ids
    report = run(prepared, 'island', exclude_trees=tuple(sorted(ids)),
                 save_project=directory / 'island.voxmil')
    detail = report['reslice']
    assert detail['correction_contacts_added'] > 0 and detail['correction_solids_added'] > 0
    assert detail['residual_islands'] == 0 and report['written'] and not report['warned']
    for point in detail['islands']['correction_contacts']:
        # Contacts sit on the shifted model, above the new raft.
        assert point[2] > detail['raft']['top_mm']
    saved = load_project(directory / 'island.voxmil')
    assert max(n.get('tree_id', -1) for n in saved['support_graph']['nodes']) > max(state['support_store']['trees'])


def test_project_without_stored_supports_is_prepared_again(prepared, tmp_path, capsys):
    directory, project = prepared
    with_source = load_project(project, tmp_path / 'extract')
    old = dict(with_source)
    old.pop('support_store')
    legacy = tmp_path / 'legacy.voxmil'
    save_project(legacy, old, with_source['source']['extracted_path'])
    assert load_support_store(legacy) is None
    report = reslice(legacy, resolve_settings(overrides=overrides(.03)),
                     output=tmp_path / 'legacy.goo', allow_unresolved=True)
    assert report['reslice']['mode'] == 'rerouted'
    assert 'stores no support solids' in report['reslice']['message']
    assert 'stores no support solids' in capsys.readouterr().err
    assert report['written']


def test_cli_reslice_exit_code_and_report(prepared, tmp_path):
    directory, project = prepared
    out, report = tmp_path / 'cli.goo', tmp_path / 'cli.json'
    code = main(['reslice', str(project), '--layer-height-mm', '0.03', '-o', str(out),
                 '--report', str(report), '--allow-unresolved'])
    assert code == 0 and out.exists()
    detail = json.loads(report.read_text())['reslice']
    assert detail['raft']['top_layers'] == 34
    assert main(['reslice', str(directory / 'model.stl'), '-o', str(tmp_path / 'x.goo')]) == 3
    # A project cannot be replaced by its own reslice.
    assert main(['reslice', str(project), '-o', str(project)]) == 3


@pytest.mark.parametrize('preset', [None, 'chitubox-mars5'])
@pytest.mark.parametrize('layer', [.03, .035])
def test_reslice_thickens_the_raft_for_every_base(tmp_path, preset, layer):
    """Skate and pad feet embed below z=0; a positive snap must never be refused."""
    shapes = Path(__file__).resolve().parents[1] / 'fixtures' / 'shapes'
    base = overrides(.05)
    settings = resolve_settings(overrides=base, support_preset=preset) if preset else resolve_settings(overrides=base)
    project = tmp_path / 'p.voxmil'
    prepare(shapes / 'overhang_bracket.stl', settings, output=tmp_path / 'p.stl', project=project,
            allow_unresolved=True)
    report = reslice(project, resolve_settings(overrides=overrides(layer), support_preset=preset)
                     if preset else resolve_settings(overrides=overrides(layer)),
                     output=tmp_path / 'o.goo', allow_unresolved=True)
    detail = report['reslice']
    assert detail['raft']['snap_delta_mm'] >= -1e-9
    assert detail['gap']['mm'] == pytest.approx(GAP, abs=1e-6)
    assert detail['raft']['top_mm'] / layer == pytest.approx(round(detail['raft']['top_mm'] / layer), abs=1e-9)
