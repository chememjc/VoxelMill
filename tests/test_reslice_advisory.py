"""reslice runs the advisory checks prepare runs, and reports them the same way (VM-124)."""
import json

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.cli import main
from voxelmill.config import resolve_settings
from voxelmill.mesh import write_stl
from voxelmill.pipeline import prepare
from voxelmill.project import load_project, load_support_store, save_project
from voxelmill.reslice import reslice

GAP = 3.0
# Checks that exist because of the plan and the assembly, not the written file.
ADVISORY_CHECKS = ('support_routes', 'support_slenderness', 'support_coverage',
                   'support_anchor_load', 'unsupported_overhangs', 'drainage_bottlenecks',
                   'support_collisions', 'peel_risk', 'enclosed_voids', 'transient_traps')


def overrides(layer):
    # A vertical base wall: the advisory this fixture needs (a support-made
    # bottleneck that is ignored) comes from the grid base's footprint, which the
    # default -30 degree undercut grows slightly.
    # Pinned to the 0.7.1 tip, whose footprint makes the bottleneck this
    # fixture needs; the check under test is reslice's advisories, not the tip.
    return {'support': {'base_edge_slope_deg': 0.0, 'contact_diameter_mm': 0.35,
                        'penetration_mm': 0.2, 'tip_base_diameter_mm': 0.0,
                        'break_point_diameter_mm': 0.8, 'min_tip_length_mm': 0.3},
            'process': {'layer_height_mm': layer, 'lift_above_raft_mm': GAP},
            'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1],
                        'build_mm': [100., 80., 165.]}}


@pytest.fixture(scope='module')
def plate(tmp_path_factory):
    """Three cubes floating over a plinth. Its prepare report carries advisory warnings."""
    directory = tmp_path_factory.mktemp('advisory')
    solid = m.Manifold.cube((4, 4, 1)).translate((-2, -2, 0))
    for index in range(3):
        solid = solid + m.Manifold.cube((2, 2, 2)).translate((index * 12, 0, 6))
    write_stl(directory / 'model.stl', geometry.manifold_triangles(solid).astype(np.float32))
    project = directory / 'plate.voxmil'
    report = prepare(directory / 'model.stl', resolve_settings(overrides=overrides(.05)),
                     output=directory / 'plate.stl', project=project, allow_unresolved=True)
    return directory, project, report


def codes(validation):
    return {item['code'] for item in validation['diagnostics']}


def check_same_advisories(prepared, resliced):
    before, after = prepared['validation'], resliced['validation']
    for name in ADVISORY_CHECKS:
        assert name in after['checks'], name
        assert after['checks'][name] == before['checks'][name], name
    # Every diagnostic prepare gave comes back; the GOO header adds its own.
    assert codes(before) <= codes(after)
    assert 'support_graph' in resliced and resliced['support_graph']['nodes']
    assert {'supports', 'unsupported_overhangs', 'support_collisions'} <= set(after['metrics'])


def test_fixture_has_an_advisory_warning(plate):
    _directory, _project, prepared = plate
    assert 'ignored_support_bottlenecks' in codes(prepared['validation'])


def test_stored_supports_reslice_reports_the_prepare_advisories(plate, tmp_path):
    _directory, project, prepared = plate
    report = reslice(project, resolve_settings(overrides=overrides(.03)),
                     output=tmp_path / 'stored.goo', allow_unresolved=True)
    assert report['reslice']['mode'] == 'stored_supports'
    check_same_advisories(prepared, report)
    assert report['validation']['passed'] and report['written'] and not report['warned']


def test_rerouted_reslice_reports_the_prepare_advisories(plate, tmp_path):
    _directory, project, prepared = plate
    state = load_project(project, tmp_path / 'extract')
    state.pop('support_store')
    legacy = tmp_path / 'legacy.voxmil'
    save_project(legacy, state, state['source']['extracted_path'])
    assert load_support_store(legacy) is None
    report = reslice(legacy, resolve_settings(overrides=overrides(.03)),
                     output=tmp_path / 'rerouted.goo', allow_unresolved=True)
    assert report['reslice']['mode'] == 'rerouted'
    check_same_advisories(prepared, report)


def test_flags_skip_checks_as_they_do_for_prepare(plate, tmp_path):
    _directory, project, _prepared = plate
    report = reslice(project, resolve_settings(overrides=overrides(.03)),
                     output=tmp_path / 'skipped.goo', allow_unresolved=True,
                     overhang_check=False, drainage=False)
    checks = report['validation']['checks']
    assert checks['unsupported_overhangs'] == 'not_run'
    assert checks['drainage_bottlenecks'] == 'not_run'
    assert 'drainage' not in report['validation']['metrics']


def test_cli_flags_and_exit_codes_follow_prepare(plate, tmp_path):
    _directory, project, _prepared = plate
    out, path = tmp_path / 'cli.goo', tmp_path / 'cli.json'
    args = ['reslice', str(project), '--layer-height-mm', '0.03', '-o', str(out),
            '--report', str(path), '--no-overhang-check']
    # A check that did not run is not a pass, for prepare and reslice alike: the
    # file is withheld, and kept (exit 2, warned) only with --allow-unresolved.
    assert main(args) == 2 and not out.exists()
    assert main([*args, '--allow-unresolved']) == 2 and out.exists()
    checks = json.loads(path.read_text())['validation']['checks']
    assert checks['unsupported_overhangs'] == 'not_run' and checks['support_routes'] == 'pass'


def test_an_advisory_failure_withholds_the_file_like_prepare(plate, tmp_path):
    _directory, project, _prepared = plate
    # An unroutable contact in the stored plan fails support_routes in prepare, so it must here.
    state = load_project(project, tmp_path / 'extract')
    state['validation']['metrics']['supports']['contacts_failed'] = 1
    arrays = load_support_store(project)
    broken = tmp_path / 'broken.voxmil'
    save_project(broken, state, state['source']['extracted_path'], supports=arrays)
    out = tmp_path / 'broken.goo'
    code = main(['reslice', str(broken), '--layer-height-mm', '0.03', '-o', str(out)])
    assert code == 2 and not out.exists()
