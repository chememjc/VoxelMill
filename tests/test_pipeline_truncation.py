"""Island truncation through prepare, slice --truncation-plan, reslice, islands and the editor."""
from __future__ import annotations

import copy
import json

import manifold3d as m
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill import pipeline as P
from voxelmill.cli import _truncation_plan, build_parser, main
from voxelmill.config import resolve_settings
from voxelmill.contracts import CancellationToken, VoxelMillError, no_progress
from voxelmill.goo import GooReader, verify_goo
from voxelmill.island_truncation import TruncationPlan
from voxelmill.mesh import open_stl, write_stl
from voxelmill.pipeline import prepare
from voxelmill.project import load_project
from voxelmill.reslice import reslice

# The fixture's edges sit on pixel boundaries, so it keeps the exact lattice (the VM-144 phase is
# covered in test_raster_phase.py) and its removed volume stays 1.2 mm3.
PANEL = {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1], 'build_mm': [100., 80., 165.],
         'raster_phase_px': [0.0, 0.0]}
SET = ['--set', 'printer.pixels=[1000,800]', '--set', 'printer.pixel_pitch_mm=[0.1,0.1]',
       '--set', 'printer.build_mm=[100,80,165]', '--set', 'printer.raster_phase_px=[0,0]',
       '--layer-height-mm', '0.05',
       '--set', 'island_handling.mode="keepout"']


def block(size, position):
    return m.Manifold.cube(size).translate(position)


def settings(mode='keepout', layer=.05, **handling):
    s = resolve_settings(overrides={'process': {'layer_height_mm': layer}, 'printer': dict(PANEL)})
    s['island_handling'] = {**s['island_handling'], 'mode': mode, **handling}
    return s


def write_part(directory):
    """A ceiling on a grounded wall with a 0.3 mm dip hanging under it, and a keep-out
    box around the dip so no contact may land there: the dip is a keepout island."""
    solid = (block((3, 6, 6), (-10, -3, 0)) + block((20, 6, 1), (-10, -3, 5))
             + block((2, 2, 0.3), (-1, -1, 4.7)))
    write_stl(directory / 'part.stl', geometry.manifold_triangles(solid).astype(np.float32))
    write_stl(directory / 'keepout.stl',
              geometry.manifold_triangles(block((3, 3, 1), (-1.5, -1.5, 3.6))).astype(np.float32))
    return directory / 'part.stl', [{'path': str(directory / 'keepout.stl'), 'margin_mm': 0.5,
                                     'mode': 'contacts'}]


@pytest.fixture(scope='module')
def prepared(tmp_path_factory):
    directory = tmp_path_factory.mktemp('truncation')
    source, keepouts = write_part(directory)
    report = prepare(source, settings(), output=directory / 'plate.stl', keepouts=keepouts,
                     project=directory / 'plate.voxmil',
                     truncation_stl=directory / 'removed.stl', truncation_stl_per_reason=True,
                     truncated_mesh=directory / 'cut.stl')
    (directory / 'prepare.json').write_text(json.dumps(report, default=str))
    return directory, report


def test_prepare_truncates_the_keepout_island_and_validates_the_printed_raster(prepared):
    _, report = prepared
    section = report['islands']['truncation']
    assert section['mode'] == 'keepout' and section['truncated'] == 1
    assert set(section['totals']) == {'keepout'}
    record = section['records'][0]
    assert record['action'] == 'truncate' and record['keepout_sources'] == ['mesh']
    assert record['depth_mm'] == pytest.approx(0.3)
    assert section['policy']['in_keepout_resolved'] == 'truncate'
    assert section['model_scan']['roots'] >= 1 and 'contacts_withheld' in section
    assert TruncationPlan.from_dict(section['plan']).truncated
    assert report['islands']['handling']['mode'] == 'keepout'
    validation = report['validation']
    assert validation['passed'] and validation['checks']['raster_connectivity'] == 'pass'
    warning = [d for d in validation['diagnostics'] if d['code'] == 'islands_truncated']
    assert warning and warning[0]['severity'] == 'warning'
    assert validation['metrics']['island_truncation']['truncated'] == 1


def test_prepare_writes_the_truncation_stl_and_a_truncated_mesh_that_matches(prepared):
    directory, report = prepared
    section = report['islands']['truncation']
    assert section['stl']['status'] == 'written'
    assert set(section['stl']['paths']) == {'combined', 'keepout'}
    assert (directory / 'removed.stl').stat().st_size > 84
    assert (directory / 'removed.keepout.stl').stat().st_size > 84
    cut = section['truncated_mesh']
    assert cut['written'] and cut['status'] == 'subtracted'
    assert cut['parity']['differing_pixels'] == 0 and cut['parity']['layers'] > 0
    assert cut['volume_removed_mm3'] == pytest.approx(1.2, rel=1e-3)
    with open_stl(directory / 'cut.stl') as mesh:
        assert mesh.asset.triangle_count > 0


def test_the_project_stores_the_plan(prepared):
    directory, report = prepared
    stored = load_project(directory / 'plate.voxmil')['island_truncation']
    assert stored == report['islands']['truncation']['plan']


@pytest.mark.parametrize('plan_file', ['prepare.json', 'plate.voxmil'])
def test_slice_replays_the_prepare_plan(prepared, plan_file):
    directory, _ = prepared
    goo = directory / f'replay-{plan_file}.goo'
    out = directory / f'slice-{plan_file}.json'
    code = main(['slice', str(directory / 'plate.stl'), *SET, '--output', str(goo),
                 '--truncation-plan', str(directory / plan_file), '--report', str(out),
                 '--truncated-mesh', str(directory / f'slice-cut-{plan_file}.stl')])
    assert code == 0
    report = json.loads(out.read_text())
    section = report['island_truncation']
    assert section['counts'] == {'truncate': 1} and not section['unmatched_seeds']
    assert section['plan_source'] == str(directory / plan_file)
    assert section['truncated_mesh']['parity']['differing_pixels'] == 0
    check = verify_goo(goo, settings())
    assert not [d for d in check['report']['diagnostics'] if d['code'] == 'raster_island']
    assert check['report']['metrics']['island_components'] == 0


def test_the_plan_loader_refuses_a_report_without_a_plan(tmp_path):
    path = tmp_path / 'r.json'
    path.write_text(json.dumps({'schema_version': 1, 'validation': {}}))
    with pytest.raises(VoxelMillError) as caught:
        _truncation_plan(path)
    assert caught.value.code == 'truncation_plan'


def test_reslice_at_another_layer_height_decides_again(prepared):
    directory, _ = prepared
    report = reslice(directory / 'plate.voxmil', settings(layer=.04), output=directory / 'r.goo',
                     save_project=directory / 'r.voxmil', truncation_stl=directory / 'r-removed.stl',
                     truncated_mesh=directory / 'r-cut.stl')
    assert report['written'] and not report['warned']
    section = report['island_truncation']
    assert section['counts'] == {'truncate': 1} and set(section['totals']) == {'keepout'}
    assert section['plan']['metrics']['layer_height_mm'] == pytest.approx(.04)
    assert section['stl']['status'] == 'written'
    assert section['truncated_mesh']['parity']['differing_pixels'] == 0
    assert report['reslice']['island_truncation']['truncated'] == 1
    assert report['reslice']['islands']['handling']['mode'] == 'keepout'
    assert report['validation']['checks']['raster_connectivity'] == 'pass'
    saved = load_project(directory / 'r.voxmil')['island_truncation']
    assert saved['metrics']['layer_height_mm'] == pytest.approx(.04)
    check = verify_goo(directory / 'r.goo', settings(layer=.04))
    assert check['report']['metrics']['island_components'] == 0


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items()
                if k not in ('seconds', 'timing', 'peak_rss_bytes', 'scratch_bytes', 'routing',
                             'path')
                and 'second' not in k}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def test_mode_off_prepares_exactly_as_without_the_keepout_context(tmp_path, monkeypatch):
    source, keepouts = write_part(tmp_path)
    s = settings('off')

    def run(name):
        report = prepare(source, copy.deepcopy(s), output=tmp_path / f'{name}.stl',
                         keepouts=keepouts, removed_contacts=[[5.5, 0.0, 9.0]])
        return report, (tmp_path / f'{name}.stl').read_bytes()
    new_report, new_stl = run('new')
    original = P.route_without_islands

    def legacy(*args, **kwargs):
        for key in ('paint', 'keepouts', 'removed_contacts'):
            kwargs.pop(key, None)
        return original(*args, **kwargs)

    def forbidden(*args, **kwargs):
        raise AssertionError('mode off must not plan a truncation')
    monkeypatch.setattr(P, 'route_without_islands', legacy)
    monkeypatch.setattr(P, '_final_plan', forbidden)
    old_report, old_stl = run('old')
    assert new_stl == old_stl
    assert 'truncation' not in new_report['islands'] and 'handling' not in new_report['islands']
    assert 'island_truncation' not in new_report['validation']['metrics']
    keys = {'export', 'validation', 'passes', 'support_graph', 'islands'}
    assert (json.dumps(_strip({k: new_report[k] for k in keys}), sort_keys=True, default=str)
            == json.dumps(_strip({k: old_report[k] for k in keys}), sort_keys=True, default=str))


def test_remaining_fail_is_an_error_and_withholds_the_exports(tmp_path):
    source, _ = write_part(tmp_path)
    s = settings(remaining='fail')
    s['support']['automatic'] = False
    report = prepare(source, s, output=tmp_path / 'out.stl', truncated_mesh=tmp_path / 'cut.stl')
    errors = [d for d in report['validation']['diagnostics'] if d['code'] == 'islands_remaining']
    assert errors and errors[0]['severity'] == 'error'
    assert not report['validation']['passed']
    assert report['export']['written'] is False and not (tmp_path / 'out.stl').exists()
    assert report['islands']['truncation']['counts'].get('fail', 0) >= 1
    assert report['islands']['truncation']['truncated_mesh']['written'] is False
    assert not (tmp_path / 'cut.stl').exists()


def test_a_remaining_island_over_the_volume_cap_is_kept_with_a_warning(tmp_path):
    source, _ = write_part(tmp_path)
    s = settings(remaining='truncate', remaining_max_volume_mm3=1.0)
    s['support']['automatic'] = False
    report = prepare(source, s, allow_unresolved=True)
    codes = {d['code']: d['severity'] for d in report['validation']['diagnostics']}
    assert codes.get('island_over_volume_cap') == 'warning'
    assert report['validation']['metrics']['island_truncation']['over_volume_cap'] >= 1
    assert report['validation']['checks']['raster_connectivity'] == 'fail'


def test_truncation_flags_parse_on_prepare_slice_and_reslice():
    parser = build_parser()
    flags = ['--truncation-stl', 'a.stl', '--truncation-stl-style', 'smoothed',
             '--truncation-stl-per-reason', '--truncated-mesh', 'b.stl']
    for argv in (['prepare', 'in.stl'], ['slice', 'in.stl', '--output', 'o.goo',
                                          '--truncation-plan', 'r.json'],
                 ['reslice', 'p.voxmil', '-o', 'o.goo']):
        args = parser.parse_args([*argv, *flags])
        assert (args.truncation_stl, args.truncation_stl_style, args.truncation_stl_per_reason,
                args.truncated_mesh) == ('a.stl', 'smoothed', True, 'b.stl')
    assert parser.parse_args(['slice', 'in.stl', '--output', 'o.goo']).truncation_plan is None
    assert parser.parse_args(['prepare', 'in.stl']).truncation_stl_style == 'blocks'


def test_islands_classifies_each_island(prepared, tmp_path, capsys):
    directory, _ = prepared
    out = tmp_path / 'islands.json'
    main(['islands', str(directory / 'plate.stl'), *SET, '--report', str(out)])
    report = json.loads(out.read_text())
    handling = report['island_handling']
    assert handling['mode'] == 'keepout' and handling['counts'] == {'truncate': 1}
    assert handling['islands_left'] == 0 and handling['truncated_volume_mm3'] > 0
    assert report['islands'] and all(item['classification']['action'] == 'truncate'
                                     for item in report['islands'])
    assert report['islands'][0]['classification']['depth_mm'] == pytest.approx(0.3)
    assert 'would be truncated' in capsys.readouterr().err


def test_islands_mode_off_adds_nothing(prepared, tmp_path):
    directory, _ = prepared
    out = tmp_path / 'islands.json'
    main(['islands', str(directory / 'plate.stl'), *SET[:-2], '--report', str(out)])
    report = json.loads(out.read_text())
    assert 'island_handling' not in report
    assert all('classification' not in item for item in report['islands'])


def test_editor_services_validate_and_export_the_same_truncated_pixels(tmp_path):
    from voxelmill.assembly import prepare_model, assemble
    from voxelmill.gui import services
    from voxelmill.gui.document import Document
    s = settings(remaining='truncate')
    # A grounded plinth and a small cube floating beside it: a remaining island.
    solid = block((4, 4, 2), (-2, -2, 0)) + block((1, 1, 1), (6, 0, 4))
    model = prepare_model(geometry.manifold_triangles(solid).astype(np.float32), s)
    union = assemble(model, [], None)
    document = Document(s)
    token = CancellationToken()
    staging = tmp_path / 'stage.stl'
    report = services.export_and_validate(document, union, staging, token, no_progress,
                                          drainage=False)
    plan = report.truncation_plan
    assert plan is not None and len(plan.truncated) == 1 and report.truncation_grid is not None
    assert report.checks['raster_connectivity'] == 'pass'
    assert any(d.code == 'islands_truncated' for d in report.diagnostics)
    view = services.truncation_view_data(plan, report.truncation_grid, s, token)
    assert set(view['meshes']) == {'remaining'} and len(view['records']) == 1
    goo = tmp_path / 'out.goo'
    sliced = services.export_goo(document, staging, goo, token, no_progress,
                                 allow_unresolved=True, islands=plan)
    assert sliced['written'] and sliced.truncation_plan is plan
    check = verify_goo(goo, s)
    assert check['report']['metrics']['island_components'] == 0
    with GooReader(goo) as reader:
        assert len(reader.layers) > 0


def test_editor_services_change_nothing_in_mode_off(tmp_path):
    from voxelmill.assembly import prepare_model, assemble
    from voxelmill.gui import services
    from voxelmill.gui.document import Document
    s = settings('off')
    solid = block((4, 4, 2), (-2, -2, 0)) + block((1, 1, 1), (6, 0, 4))
    model = prepare_model(geometry.manifold_triangles(solid).astype(np.float32), s)
    union = assemble(model, [], None)
    report = services.export_and_validate(Document(s), union, tmp_path / 'stage.stl',
                                          CancellationToken(), no_progress, drainage=False)
    assert report.truncation_plan is None and report.truncation_grid is None
    assert report.checks['raster_connectivity'] == 'fail'
    assert 'island_truncation' not in report.metrics
    assert services.island_context(Document(s)) == {'paint': None, 'keepouts': None,
                                                     'removed_contacts': None}


def test_reports_with_truncation_match_the_published_schema(prepared, tmp_path):
    jsonschema = pytest.importorskip('jsonschema')
    from pathlib import Path
    schema = json.loads((Path(__file__).resolve().parents[1] / 'schemas'
                         / 'voxelmill-report.schema.json').read_text())
    validator = jsonschema.Draft7Validator(schema)
    directory, report = prepared
    validator.validate(json.loads(json.dumps(report, default=str)))
    out = tmp_path / 'slice.json'
    main(['slice', str(directory / 'plate.stl'), *SET, '--output', str(tmp_path / 'o.goo'),
          '--truncation-stl', str(tmp_path / 'removed.stl'), '--report', str(out)])
    sliced = json.loads(out.read_text())
    assert sliced['island_truncation']['stl']['status'] == 'written'
    validator.validate(sliced)
    islands = tmp_path / 'islands.json'
    main(['islands', str(directory / 'plate.stl'), *SET, '--report', str(islands)])
    validator.validate(json.loads(islands.read_text()))
    broken = json.loads(json.dumps(report, default=str))
    broken['islands']['truncation']['records'][0]['action'] = 'erase'
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(broken)


def test_route_attachments_gives_the_guard_the_keepout_context(monkeypatch):
    from types import SimpleNamespace
    from voxelmill import island_guard
    from voxelmill.gui import services
    from voxelmill.gui.document import Document
    seen = {}

    def fake(model, s, **kwargs):
        seen.update(kwargs)
        plan = SimpleNamespace(graph=SimpleNamespace(nodes=[]))
        return {'plan': plan, 'raft': None, 'union': None}
    monkeypatch.setattr(island_guard, 'route_without_islands', fake)
    document = Document(settings())
    document.removed_contacts = [[1.0, 2.0, 3.0]]
    services.route_attachments(document, np.zeros((0, 3, 3), np.float32), None, object(),
                               CancellationToken(), no_progress)
    assert seen['removed_contacts'] == [[1.0, 2.0, 3.0]]
    assert 'paint' in seen and 'keepouts' in seen
    policy = services.island_policy(document)
    assert policy.active and policy.removed_contacts.tolist() == [[1.0, 2.0, 3.0]]
