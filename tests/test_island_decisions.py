"""Island correction yields to the user's removals, paint and keep-outs."""
import json

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.island_guard import (is_actionable, island_thresholds, route_without_islands,
                                    scan_assembly_islands)
from voxelmill.assembly import assemble, prepare_model
from voxelmill.keepout import KeepOuts
from voxelmill.supports import (build_column_field, fine_tip_parameters, plan_supports,
                                select_contacts)

from test_island_guard import block, floating_disc_model, pillar_replan, settings as guard_settings
from test_supports import placed


def slab_over_plinth():
    return (m.Manifold.cube((6, 6, 2), True).translate((0, 0, 1))
            + m.Manifold.cube((6, 6, 1), True).translate((0, 0, 5.5)))


@pytest.fixture(scope='module')
def scene():
    triangles, bounds = placed(slab_over_plinth())
    settings = resolve_settings()
    field = build_column_field(triangles, bounds, settings)
    birth = [field.islands[1]['position_mm'][0], field.islands[1]['position_mm'][1],
             field.islands[1]['z_mm']]
    return triangles, bounds, settings, field, birth


def with_policy(settings, policy):
    changed = json.loads(json.dumps(settings))
    changed['support']['island_policy_in_blocked'] = policy
    return changed


def has_contact_near(contacts, point, radius=0.05):
    return bool(len(contacts) and (np.linalg.norm(np.asarray(contacts) - point, axis=1) < radius).any())


def test_a_removed_contact_on_an_island_birth_is_not_re_added_and_is_listed(scene):
    triangles, _bounds, settings, field, birth = scene
    contacts, _ = select_contacts(triangles, field, settings)
    assert has_contact_near(contacts, birth)
    contacts, metrics = select_contacts(triangles, field, settings, removed_contacts=[birth])
    assert not has_contact_near(contacts, birth)
    left = metrics['islands_left_by_removal']
    assert len(left) == 1 and left[0]['position_mm'] == pytest.approx(birth)
    assert left[0]['area_mm2'] == pytest.approx(36.0)


def test_a_removal_also_vetoes_a_correction_contact_but_not_a_manual_one(scene):
    triangles, _bounds, settings, field, _birth = scene
    spot = [0.0, 3.0, 5.0]
    contacts, metrics = select_contacts(
        triangles, field, settings, extra_contacts=[spot], correction_contacts=[spot],
        removed_contacts=[spot])
    assert not has_contact_near(contacts, spot)
    assert metrics['islands_left_by_removal'][0]['source'] == 'correction'
    contacts, metrics = select_contacts(
        triangles, field, settings, extra_contacts=[spot], removed_contacts=[spot])
    assert has_contact_near(contacts, spot)
    assert not metrics['islands_left_by_removal']


@pytest.mark.parametrize('policy', ['support', 'fine_tip', 'skip'])
def test_an_island_birth_in_painted_blocker_follows_the_policy(scene, policy):
    triangles, _bounds, settings, field, birth = scene
    paint = {'blocked': [birth], 'enforced': []}
    contacts, metrics = select_contacts(triangles, field, with_policy(settings, policy), paint=paint)
    assert len(metrics['islands_in_blocked']) == 1
    assert has_contact_near(contacts, birth) is (policy != 'skip')
    assert bool(metrics['islands_skipped_in_blocked']) is (policy == 'skip')
    assert bool(metrics['fine_tip_contacts']) is (policy == 'fine_tip')


def test_a_fine_tip_birth_gets_the_smallest_tip_overrides(scene):
    triangles, bounds, settings, field, birth = scene
    settings = with_policy(settings, 'fine_tip')
    plan, _raft = plan_supports(triangles, bounds, settings, field=field,
                                paint={'blocked': [birth], 'enforced': []})
    assert plan.metrics['fine_tip_contacts']
    fine = fine_tip_parameters(settings)
    assert fine['tip_length_mm'] == settings['support']['min_tip_length_mm']
    assert fine['contact_diameter_mm'] < settings['support']['contact_diameter_mm']
    assert plan.metrics['object_override_contacts'] == 0


def test_a_break_point_ball_shrinks_to_fit_the_fine_tip():
    settings = resolve_settings(overrides={'support': {'break_point_diameter_mm': 0.8}})
    fine = fine_tip_parameters(settings)
    support = settings['support']
    assert fine['break_point_diameter_mm'] <= fine['tip_length_mm'] + support['penetration_mm']
    assert fine['break_point_diameter_mm'] >= fine['contact_diameter_mm']
    from voxelmill.contact_parameters import normalize_contact_parameters
    normalize_contact_parameters([{'position_mm': [0, 0, 1], 'parameters': fine}], settings)


def test_an_unblocked_island_is_untouched_by_the_policy(scene):
    triangles, _bounds, settings, field, birth = scene
    contacts, metrics = select_contacts(triangles, field, with_policy(settings, 'skip'),
                                        paint={'blocked': [[40.0, 40.0, 0.0]], 'enforced': []})
    assert has_contact_near(contacts, birth)
    assert not metrics['islands_in_blocked']


def box_mesh(path, size=10.0, center=(0.0, 0.0, 0.0)):
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    box = m.Manifold.cube((size, size, size), True).translate(center)
    write_stl(path, manifold_triangles(box))
    return path


def test_keepout_modes_on_a_closed_box(tmp_path):
    path = box_mesh(tmp_path / 'box.stl')
    points = np.array([[0, 0, 0], [5.5, 0, 0], [6.4, 0, 0], [0, 0, 20.0]], dtype=float)
    expected = {'contacts': ([1, 1, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]),
                'anchors': ([0, 0, 0, 0], [1, 1, 0, 0], [0, 0, 0, 0]),
                'both': ([1, 1, 0, 0], [1, 1, 0, 0], [0, 0, 0, 0]),
                'fine_tip': ([0, 0, 0, 0], [0, 0, 0, 0], [1, 1, 0, 0])}
    for mode, (contact, anchor, fine) in expected.items():
        keepouts = KeepOuts.load([{'path': str(path), 'margin_mm': 1.0, 'mode': mode}])
        assert keepouts.blocks_contact(points).tolist() == [bool(v) for v in contact], mode
        assert keepouts.blocks_anchor(points).tolist() == [bool(v) for v in anchor], mode
        assert keepouts.blocks_route(points).tolist() == [bool(v) for v in anchor], mode
        assert keepouts.fine_tip_only(points).tolist() == [bool(v) for v in fine], mode


def test_a_keepout_is_moved_by_the_models_placement_matrix(tmp_path):
    path = box_mesh(tmp_path / 'box.stl', size=2.0)
    matrix = np.eye(4)
    matrix[:3, 3] = (30.0, 0.0, 5.0)
    keepouts = KeepOuts.load([{'path': str(path), 'margin_mm': 0.5, 'mode': 'both'}], matrix)
    assert keepouts.blocks_contact(np.array([[30.0, 0.0, 5.0], [0.0, 0.0, 0.0]])).tolist() == [True, False]


def test_a_missing_or_malformed_keepout_is_refused(tmp_path):
    with pytest.raises(VoxelMillError):
        KeepOuts.load([{'path': str(tmp_path / 'nope.stl'), 'margin_mm': 1.0, 'mode': 'both'}])
    path = box_mesh(tmp_path / 'box.stl')
    with pytest.raises(VoxelMillError):
        KeepOuts.load([{'path': str(path), 'margin_mm': 1.0, 'mode': 'sideways'}])


def test_a_contacts_keepout_removes_samples_and_island_births(scene, tmp_path):
    triangles, _bounds, settings, field, birth = scene
    path = box_mesh(tmp_path / 'region.stl', size=4.0, center=(birth[0], birth[1], birth[2]))
    keepouts = KeepOuts.load([{'path': str(path), 'margin_mm': 0.5, 'mode': 'contacts'}])
    contacts, metrics = select_contacts(triangles, field, with_policy(settings, 'skip'),
                                        keepouts=keepouts)
    assert metrics['keepout_samples_blocked'] > 0
    assert metrics['islands_skipped_in_blocked']
    assert not keepouts.blocks_contact(contacts).any()


def test_painted_blockers_keep_anchors_off_their_marks(scene):
    triangles, bounds, settings, field, _birth = scene
    seen = {}

    def spy(contacts, field, settings, **kwargs):
        seen.update(kwargs)
        raise RuntimeError('stop')

    import voxelmill.supports as supports
    original = supports.route_contacts
    supports.route_contacts = spy
    try:
        with pytest.raises(RuntimeError):
            plan_supports(triangles, bounds, settings, field=field,
                          paint={'blocked': [[0.0, 0.0, 3.0]], 'enforced': []})
    finally:
        supports.route_contacts = original
    assert seen['keepouts'].blocks_anchor(np.array([[0.0, 0.0, 3.0], [9.0, 9.0, 3.0]])).tolist() == [True, False]


def test_actionable_thresholds_combine_area_and_nearness_to_the_base():
    assert island_thresholds(resolve_settings()) == (0.0, 0.0, 0.0)
    assert is_actionable(0.0001, 50.0, (0.0, 0.0, 0.0), 0.0)
    anatomical = (0.03, 0.02, 0.6)
    assert is_actionable(0.04, 50.0, anatomical, 0.0)
    assert not is_actionable(0.025, 50.0, anatomical, 0.0)
    assert is_actionable(0.025, 0.5, anatomical, 0.0)
    assert not is_actionable(0.01, 0.5, anatomical, 0.0)


def island_settings(**support):
    return guard_settings(support=support)


def test_the_scan_counts_only_actionable_islands_and_reports_the_rest():
    everything = island_settings()
    model = floating_disc_model(everything)
    union = assemble(model, [], None, exact=False)
    plain = scan_assembly_islands(union, everything)
    assert plain['islands'] >= 1 and plain['islands_non_actionable'] == 0
    large_only = island_settings(island_min_area_mm2=1000.0)
    filtered = scan_assembly_islands(union, large_only)
    assert filtered['islands'] == 0 and filtered['positions'] == []
    assert filtered['islands_non_actionable'] == plain['islands']
    assert filtered['residual']['examples'][0]['actionable'] is False


def test_the_scan_names_every_island_not_just_the_first_128():
    s = island_settings()
    solid = block((4, 4, 1), (-2, -2, 0))
    for index in range(140):
        solid = solid + block((0.4, 0.4, 0.4), ((index % 14) * 1.2 - 8, (index // 14) * 1.2 - 6, 5))
    from test_island_guard import triangles
    model = prepare_model(triangles(solid), s)
    union = assemble(model, [], None, exact=False)
    scan = scan_assembly_islands(union, s)
    assert scan['islands'] >= 140 and len(scan['positions']) == scan['islands']


def test_a_non_actionable_island_is_not_corrected():
    s = island_settings(island_min_area_mm2=1000.0)
    model = floating_disc_model(s)
    replan = pillar_replan()
    result = route_without_islands(model, s, replan=replan, max_passes=4)
    assert result['resolved'] and replan.calls['n'] == 1
    assert result['residual']['non_actionable'] >= 1 and result['residual']['actionable'] == 0


def test_converged_mode_waits_a_second_stalled_pass_before_giving_up():
    # A router that never builds what it is asked for cannot make progress.
    def run(converged):
        s = island_settings(island_until_converged=converged, max_island_passes=8)
        model = floating_disc_model(s)
        result = route_without_islands(model, s, replan=pillar_replan(limit=lambda n: 0),
                                       max_passes=8)
        return result
    legacy, patient = run(False), run(True)
    assert not legacy['resolved'] and not patient['resolved']
    assert len(patient['passes']) > len(legacy['passes'])
    assert patient['passes'][-1]['stopped'] in ('no_progress', 'confirmation')


def test_converged_mode_stops_as_soon_as_nothing_actionable_is_left():
    s = island_settings(island_until_converged=True, max_island_passes=8)
    model = floating_disc_model(s)
    result = route_without_islands(model, s, replan=pillar_replan(), max_passes=8)
    assert result['resolved'] and len(result['passes']) <= 3
    assert result['passes'][-1]['stopped'] in ('no_islands_found', 'confirmation')


def test_removed_contacts_vetoed_by_the_guard_come_back_in_its_result(scene):
    triangles, bounds, settings, field, birth = scene

    def replan(extra):
        plan, raft = plan_supports(triangles, bounds, settings, field=field, removed_contacts=[birth],
                                   extra_contacts=extra, correction_contacts=extra)
        return plan, raft

    settings_run = resolve_settings()
    from voxelmill.assembly import prepare_model as prepare
    model = prepare(triangles, settings_run)
    result = route_without_islands(model, settings_run, replan=replan, max_passes=2)
    assert result['islands_left_by_removal']
    assert result['islands_left_by_removal'][0]['area_mm2'] is not None


def test_paint_and_contact_files_accept_npz_and_more_than_one_mebibyte(tmp_path):
    from voxelmill import cli
    contacts = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
    removed = np.array([[7.0, 8.0, 9.0]])
    path = tmp_path / 'c.npz'
    np.savez_compressed(path, points=contacts, removed=removed)
    assert cli._contacts(str(path)) == contacts.tolist()
    assert cli._contacts(str(path), 'removed') == removed.tolist()
    only_points = tmp_path / 'p.npz'
    np.savez(only_points, points=contacts)
    assert cli._contacts(str(only_points), 'removed') == contacts.tolist()
    # A file well over the old 1 MiB cap still reads.
    big = tmp_path / 'big.json'
    big.write_text(json.dumps(np.random.default_rng(1).random((60000, 3)).tolist()))
    assert big.stat().st_size > 1024 * 1024
    assert len(cli._contacts(str(big))) == 60000
    bad = tmp_path / 'bad.npz'
    np.savez(bad, other=contacts)
    with pytest.raises(VoxelMillError):
        cli._contacts(str(bad))


def test_paint_npz_takes_plate_positions_or_face_ids_of_the_input_mesh(tmp_path):
    from voxelmill import cli
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    from voxelmill.paint import normalize_object_paint
    positions = tmp_path / 'positions.npz'
    np.savez_compressed(positions, blocked=np.array([[0.0, 0.0, 1.0]]), enforced=np.zeros((0, 3)))
    assert cli._paint_file(str(positions), {})['blocked'] == [[0.0, 0.0, 1.0]]
    source = tmp_path / 'cube.stl'
    triangles = manifold_triangles(m.Manifold.cube((2, 2, 2), True))
    write_stl(source, triangles)
    faces = tmp_path / 'faces.npz'
    np.savez_compressed(faces, blocked=np.array([0, 1, 1], dtype=np.int64))
    records = cli._paint_file(str(faces), {}, str(source))
    assert len(records) == 1 and len(records[0]['blocked']) == 2
    assert records[0]['blocked'][0] == pytest.approx(triangles[0].astype(float).mean(axis=0).tolist(), abs=1e-5)
    assert normalize_object_paint(records, 1)
    with pytest.raises(VoxelMillError):
        cli._paint_file(str(faces), {})
    out_of_range = tmp_path / 'range.npz'
    np.savez(out_of_range, blocked=np.array([99], dtype=np.int64))
    with pytest.raises(VoxelMillError):
        cli._paint_file(str(out_of_range), {}, str(source))
    unknown = tmp_path / 'unknown.npz'
    np.savez(unknown, blocked=np.zeros((0, 3)), extra=np.zeros(1))
    with pytest.raises(VoxelMillError):
        cli._paint_file(str(unknown), {})


def test_keepouts_survive_a_project_round_trip(tmp_path):
    from voxelmill.project import SCHEMA_VERSION, load_project, save_project
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    source = tmp_path / 'part.stl'
    write_stl(source, manifold_triangles(m.Manifold.sphere(3, 24)))
    region = box_mesh(tmp_path / 'region.stl')
    project = tmp_path / 'p.voxmil'
    saved = save_project(project, {
        'schema_version': SCHEMA_VERSION, 'settings': resolve_settings(),
        'edits': {'keepouts': [{'path': str(region), 'margin_mm': 0.75, 'mode': 'anchors'}]}}, source)
    row = saved['edits']['keepouts'][0]
    assert row['archive_member'] == 'source/keepouts/0.stl'
    region.unlink()
    state = load_project(project, tmp_path / 'extract')
    restored = state['edits']['keepouts'][0]
    assert restored['margin_mm'] == 0.75 and restored['mode'] == 'anchors'
    keepouts = KeepOuts.load([restored])
    assert keepouts.blocks_anchor(np.array([[0.0, 0.0, 0.0]])).tolist() == [True]
    assert keepouts.blocks_contact(np.array([[0.0, 0.0, 0.0]])).tolist() == [False]


def test_a_tampered_keepout_in_a_project_is_refused(tmp_path):
    import zipfile
    from voxelmill.project import SCHEMA_VERSION, load_project, save_project
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    source = tmp_path / 'part.stl'
    write_stl(source, manifold_triangles(m.Manifold.sphere(3, 24)))
    region = box_mesh(tmp_path / 'region.stl')
    project = tmp_path / 'p.voxmil'
    save_project(project, {'schema_version': SCHEMA_VERSION, 'settings': resolve_settings(),
                           'edits': {'keepouts': [{'path': str(region), 'margin_mm': 0.5, 'mode': 'both'}]}},
                 source)
    forged = tmp_path / 'forged.voxmil'
    with zipfile.ZipFile(project) as old, zipfile.ZipFile(forged, 'w') as new:
        for item in old.infolist():
            data = old.read(item.filename)
            if item.filename == 'source/keepouts/0.stl':
                data = data[:-1] + bytes([data[-1] ^ 1])
            new.writestr(item.filename, data)
    with pytest.raises(VoxelMillError):
        load_project(forged, tmp_path / 'extract2')


def test_prepare_threads_a_keepout_and_stores_it_in_the_project(tmp_path):
    from voxelmill.cli import main
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    from voxelmill.project import load_project
    source = tmp_path / 'part.stl'
    write_stl(source, manifold_triangles(m.Manifold.sphere(4, 32)))
    region = box_mesh(tmp_path / 'region.stl', size=1.0, center=(0.0, 0.0, 0.5))
    project = tmp_path / 'p.voxmil'
    report = tmp_path / 'r.json'
    main(['prepare', str(source), '--project', str(project), '--report', str(report),
          '--model-lift-mm', '0', '--no-drainage',
          '--set', 'printer.pixels=[1000,800]', '--set', 'printer.pixel_pitch_mm=[0.1,0.1]',
          '--set', 'printer.build_mm=[100,80,165]', '--set', 'process.layer_height_mm=0.2',
          '--keepout-mesh', f'{region}:0.3:contacts'])
    data = json.loads(report.read_text())
    assert data['stages']['keepouts'][0]['mode'] == 'contacts'
    state = load_project(project, tmp_path / 'x')
    assert state['edits']['keepouts'][0]['mode'] == 'contacts'
