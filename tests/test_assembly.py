"""Grouped occupancy must match exported bytes, including reversed contacts."""
import numpy as np
import pytest
import manifold3d as m

from voxelmill import geometry, _native
from voxelmill.assembly import PartGroup, UnionLayerStream, assemble, prepare_model
from voxelmill.config import resolve_settings
from voxelmill.contracts import CancellationToken, Canceled, VoxelMillError, ResourceBudget, no_progress
from voxelmill.mesh import write_stl
from voxelmill.pipeline import _reslice, prepare
from voxelmill.raster import MeshLayerStream, RasterGrid, slice_coverage


def settings(**overrides):
    base = {'process': {'layer_height_mm': .2},
            'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [.1, .1], 'build_mm': [100., 80., 165.]}}
    for section, values in overrides.items():
        base.setdefault(section, {}).update(values)
    return resolve_settings(overrides=base)


def triangles(solid):
    return geometry.manifold_triangles(solid).astype(np.float32)


def test_grouped_or_is_bit_identical_to_exact_supported_sphere():
    from voxelmill.supports import plan_supports
    s = settings()
    solid = m.Manifold.sphere(6, 48).translate((0, 0, 11))
    model = prepare_model(triangles(solid), s)
    plan, raft = plan_supports(model.triangles, model.bounds, s)
    assembly = assemble(model, plan.solids, raft)
    exact = MeshLayerStream(assembly.triangle_arrays[0], assembly.bounds, s)
    grouped = UnionLayerStream(assembly.groups, assembly.bounds, s,
                               grid=exact.grid, layer_count=exact.layer_count)
    for actual, reference in zip(exact, grouped):
        np.testing.assert_array_equal(actual.mask, reference.mask)
    assert exact.open_rows == grouped.open_rows == 0
    with pytest.raises(VoxelMillError, match='fresh layer stream'):
        list(grouped)


def test_antialias_model_ors_binary_supports_as_full_intensity():
    """AA model coverage stays gray; binary support tips OR in as 255."""
    s = settings(process={'antialias_levels': 2, 'antialias_supports': False},
                 printer={'pixels': [80, 80], 'pixel_pitch_mm': [.1, .1],
                          'build_mm': [8., 8., 165.], 'edge_clearance_mm': 0})
    solid = m.Manifold.cube((1.2, 1.2, 1.2)).translate((-0.6, -0.6, 0))
    tri = triangles(solid)
    # 45 deg about Z so the model edge produces partial coverage.
    c = s45 = np.float32(np.sqrt(0.5))
    x, y = tri[..., 0].copy(), tri[..., 1].copy()
    tri[..., 0] = c * x - s45 * y
    tri[..., 1] = s45 * x + c * y
    model = prepare_model(tri, s)
    # Tip outside the cube so its pixels come only from the support group.
    support = geometry.cylinder_between((2.5, 0, 0), (2.5, 0, 1.2), 0.25)
    assembly = assemble(model, [support], None)
    assert [g.name for g in assembly.groups] == ['model', 'supports_and_raft']
    budget = ResourceBudget(workers=1, memory_gib=1)
    model_only = list(UnionLayerStream((assembly.groups[0],), assembly.bounds, s,
                                       budget=budget))
    union = UnionLayerStream(assembly.groups, assembly.bounds, s, budget=budget)
    assert union.antialias_levels == 2 and union.antialias_supports is False
    assert union.antialias_supports_unseparated is False
    saw_model_gray = saw_support_tip = False
    for model_layer, union_layer in zip(model_only, union):
        model_vals = {int(v) for v in np.unique(model_layer.mask)}
        if any(0 < v < 255 for v in model_vals):
            saw_model_gray = True
        only_support = (union_layer.mask != 0) & (model_layer.mask == 0)
        if only_support.any():
            tip_vals = {int(v) for v in np.unique(union_layer.mask[only_support])}
            assert tip_vals == {255}
            saw_support_tip = True
        assert np.count_nonzero(union_layer.mask) >= np.count_nonzero(model_layer.mask)
    assert saw_model_gray and saw_support_tip


def test_parity_catches_penetrating_support_cancellation_with_position(tmp_path):
    s = settings(repair={'aggressiveness': 'none'})
    inverted = triangles(m.Manifold.cube((4, 4, 4)).translate((-2, -2, 1)))[:, ::-1].copy()
    model = prepare_model(inverted, s)
    support = geometry.cylinder_between((0, 0, 0), (0, 0, 2), .6)
    assembly = assemble(model, [support], None)
    path = tmp_path / 'canceled.stl'
    write_stl(path, assembly.triangle_arrays)
    report = _reslice(path, s, ResourceBudget(), CancellationToken(), no_progress, assembly=assembly)
    assert report.checks['closed_surface'] == 'pass'
    assert report.checks['union_raster_parity'] == 'fail'
    evidence = report.metrics['union_raster_parity']
    assert evidence['mismatched_pixels'] > 0
    assert 0 < len(evidence['examples']) <= 16
    assert len(evidence['examples'][0]['position_mm']) == 3
    assert any(d.code == 'union_raster_parity' and d.position_mm for d in report.diagnostics)
    assert not report.passed


def test_degenerate_does_not_change_occupancy_and_cavity_fill_is_honest(tmp_path):
    s = settings()
    clean = triangles(m.Manifold.cube((4, 4, 4)).translate((-2, -2, 0)))
    soup = np.concatenate((clean, clean[:1, :1].repeat(3, axis=1)))
    model = prepare_model(soup, s)
    assembly = assemble(model, [], None)
    assert assembly.report['union'] == 'raster'
    assert model.cavity_fill['status'] == 'not_run'
    assert 'seal_voids' in model.cavity_fill['reason']
    assert assembly.volume() is None
    path = tmp_path / 'degenerate.stl'
    write_stl(path, assembly.triangle_arrays)
    report = _reslice(path, s, ResourceBudget(), CancellationToken(), no_progress, assembly=assembly)
    assert report.checks['union_raster_parity'] == 'pass'
    assert report.passed, report.to_dict()
    expected = MeshLayerStream(clean, geometry.triangle_bounds(clean), s)
    actual = UnionLayerStream(assembly.groups, assembly.bounds, s, grid=expected.grid)
    for a, b in zip(actual, expected):
        np.testing.assert_array_equal(a.mask, b.mask)


def test_none_skips_conversion_and_exact_refuses_it(monkeypatch):
    monkeypatch.setattr(geometry, 'mesh_to_manifold', lambda *a, **kw: pytest.fail('solid conversion ran'))
    tri = triangles(m.Manifold.cube((4, 4, 4)))
    model = prepare_model(tri, settings(repair={'aggressiveness': 'none'}))
    assert model.solid is None and not model.exact_union_attempted
    with pytest.raises(VoxelMillError) as error:
        prepare_model(tri, settings(repair={'aggressiveness': 'none'}, assembly={'union': 'exact'}))
    assert error.value.code == 'exact_union_unavailable'


def test_cancellation_and_budget_never_fall_back(monkeypatch):
    tri = triangles(m.Manifold.cube((2, 2, 2)))
    token = CancellationToken(); token.cancel()
    with pytest.raises(Canceled):
        prepare_model(tri, settings(), cancel=token)
    def limited(*args, **kwargs):
        raise VoxelMillError('memory_budget', 'budget exhausted')
    monkeypatch.setattr(geometry, 'mesh_to_manifold', limited)
    with pytest.raises(VoxelMillError, match='budget exhausted'):
        prepare_model(tri, settings())


def test_clean_prepare_keeps_exact_check_surface_and_none_passes(tmp_path):
    source = tmp_path / 'sphere.stl'
    write_stl(source, triangles(m.Manifold.sphere(6, 48)))
    exact = prepare(source, settings())
    assert exact['validation']['passed']
    assert exact['stages']['assembly']['union'] == 'exact'
    assert 'union_raster_parity' not in exact['validation']['checks']
    raster = prepare(source, settings(repair={'aggressiveness': 'none'}), output=tmp_path / 'out.stl',
                     components=True, project=tmp_path / 'out.voxmil')
    assert raster['stages']['assembly']['union'] == 'raster'
    assert raster['validation']['checks']['union_raster_parity'] == 'pass'
    assert raster['validation']['passed'], raster['validation']
    assert raster['export']['written']
    assert raster['passes'][0]['union_volume_mm3'] is None
    assert raster['passes'][0]['raster_volume_mm3'] > 0


def test_self_intersecting_prepare_produces_passing_export(tmp_path):
    source = tmp_path / 'overlap.stl'
    # Two positively oriented overlapping shells; they must OR, not cancel.
    a = m.Manifold.cube((4, 4, 4))
    write_stl(source, (triangles(a), triangles(a.translate((1, 1, 1)))))
    report = prepare(source, settings(), output=tmp_path / 'prepared.stl', lift_mm=0)
    assert report['stages']['assembly']['union'] == 'raster'
    assert report['validation']['checks']['union_raster_parity'] == 'pass'
    assert report['validation']['passed'], report['validation']
    assert report['export']['written']


def test_open_group_is_fatal_even_when_another_group_fills_its_pixels(tmp_path):
    s = settings(repair={'aggressiveness': 'none'})
    box = triangles(m.Manifold.cube((4, 4, 4)))
    # Remove an upright side face, which opens scanline contours.
    normals = np.cross(box[:, 1] - box[:, 0], box[:, 2] - box[:, 0])
    hole = np.flatnonzero(normals[:, 0] != 0)[0]
    model = prepare_model(np.delete(box, hole, axis=0), s)
    assembly = assemble(model, [m.Manifold.cube((4, 4, 4))], None)
    path = tmp_path / 'open.stl'; write_stl(path, assembly.triangle_arrays)
    report = _reslice(path, s, ResourceBudget(), CancellationToken(), no_progress, assembly=assembly)
    assert report.checks['closed_surface'] == 'fail'
    assert not report.passed


@pytest.mark.parametrize('override', [{'union': 'magic'}, {'require_raster_parity': 1},
                                     {'max_parity_examples': True}, {'max_parity_examples': -1}])
def test_assembly_config_rejects_invalid_values(override):
    with pytest.raises(VoxelMillError):
        settings(assembly=override)


def test_boolean_exception_falls_back_but_exact_policy_refuses(monkeypatch):
    tri = triangles(m.Manifold.cube((4, 4, 4)))
    auto = prepare_model(tri, settings())
    strict = prepare_model(tri, settings(assembly={'union': 'exact'}))
    def rejected(*args):
        raise ValueError('boolean input rejected')
    monkeypatch.setattr(m.Manifold, 'batch_boolean', rejected)
    result = assemble(auto, [], None)
    assert result.report['union'] == 'raster'
    assert result.report['exact_union_blocked_by'][-1]['code'] == 'union_failed'
    with pytest.raises(VoxelMillError) as error:
        assemble(strict, [], None)
    assert error.value.code == 'exact_union_unavailable'


def test_gui_services_share_raster_model_and_export_evidence(tmp_path):
    from voxelmill.gui import services
    from voxelmill.gui.document import Document
    from voxelmill.supports import plan_supports
    s = settings()
    tri = triangles(m.Manifold.sphere(6, 48).translate((0, 0, 11)))
    soup = np.concatenate((tri, tri[:1, :1].repeat(3, axis=1)))
    doc = Document(s)
    token = CancellationToken()
    built = services.build_model(doc, soup, None, token, no_progress)
    assert built['solid'].solid is None
    plan, raft = plan_supports(built['triangles'], built['bounds'], s)
    doc.derived.plan = plan
    union = services.assemble(built['solid'], plan, raft)
    report = services.export_and_validate(doc, union, tmp_path / 'gui.stl', token, no_progress,
                                          graph=plan.graph)
    assert report.passed, report.to_dict()
    assert report.checks['union_raster_parity'] == 'pass'
    # The editor runs prepare's per-layer support-into-model audit (report only).
    collisions = report.metrics['support_collisions']
    assert report.checks['support_collisions'] == 'pass'
    assert collisions['intrusions'] == 0 and collisions['support_overlaps'] == 0
    assert 'repair' not in collisions
    assert any(d.code == 'exact_union_unavailable' and d.severity == 'warning' for d in report.diagnostics)
    payload = services.slice_layer(union, s, 10, ResourceBudget(), token)
    fresh = UnionLayerStream(union.groups, union.bounds, s)
    layer = next(layer for layer in fresh if layer.index == 10)
    np.testing.assert_array_equal(payload['mask'], layer.mask)
    doc.saved_validation = report.to_dict()
    doc.save(tmp_path / 'gui.voxmil')
    restored = Document.load(tmp_path / 'gui.voxmil')
    assert restored.saved_validation['checks']['union_raster_parity'] == 'pass'
    assert any(d['code'] == 'exact_union_unavailable' for d in restored.saved_validation['diagnostics'])
    warning = next(d for d in restored.saved_validation['diagnostics'] if d['code'] == 'exact_union_unavailable')
    assert warning['details']['cavity_fill']['status'] == 'not_run'


def test_old_schema_one_project_inherits_only_missing_assembly_defaults(tmp_path):
    from voxelmill.gui.document import Document
    from voxelmill.project import SCHEMA_VERSION, save_project
    s = settings()
    legacy = settings(); del legacy['assembly']
    legacy['schema_version'] = 1  # a schema-1 tree; the 1 -> 2 migration fills the gap
    path = tmp_path / 'legacy.voxmil'
    save_project(path, {'schema_version': SCHEMA_VERSION, 'settings': legacy})
    assert Document.load(path).settings == s
    legacy['assembly'] = {'union': 'exact'}
    save_project(path, {'schema_version': SCHEMA_VERSION, 'settings': legacy})
    with pytest.raises(VoxelMillError, match='Incomplete resolved assembly'):
        Document.load(path)


def test_parity_disabled_is_not_a_passing_validation(tmp_path):
    s = settings(repair={'aggressiveness': 'none'}, assembly={'require_raster_parity': False})
    model = prepare_model(triangles(m.Manifold.cube((4, 4, 4))), s)
    union = assemble(model, [], None)
    path = tmp_path / 'unverified.stl'; write_stl(path, union.triangle_arrays)
    report = _reslice(path, s, ResourceBudget(), CancellationToken(), no_progress, assembly=union)
    assert report.checks['union_raster_parity'] == 'not_run'
    assert not report.passed


def test_two_group_or_matches_numpy_maximum():
    s = settings()
    left = triangles(m.Manifold.cube((3, 3, 2)).translate((-3, -1.5, 0)))
    right = triangles(m.Manifold.cube((3, 3, 2)).translate((0, -1.5, 0)))
    bounds = np.array([[-3.0, -1.5, 0.0], [3.0, 1.5, 2.0]])
    grid = RasterGrid(8, 6, -4.0, -3.0, 1.0, 1.0)
    groups = (PartGroup('model', left, 'untrusted'), PartGroup('other', right, 'untrusted'))
    stream = UnionLayerStream(groups, bounds, s, grid=grid, layer_count=2)
    ra, rb = _native.Rasterizer(left), _native.Rasterizer(right)
    layers = 0
    for layer in stream:
        a = ra.slice(layer.z_mm, grid.width, grid.height, grid.x0, grid.y0, grid.dx, grid.dy)['mask']
        b = rb.slice(layer.z_mm, grid.width, grid.height, grid.x0, grid.y0, grid.dx, grid.dy)['mask']
        np.testing.assert_array_equal(layer.mask, np.maximum(a, b))
        layers += 1
    assert layers == 2
    assert stream.open_rows == 0
    assert stream.filled_pixels > 0


def test_slice_into_or_matches_maximum_and_keeps_existing():
    left = triangles(m.Manifold.cube((4, 4, 2)))
    right = triangles(m.Manifold.cube((4, 4, 2)).translate((2, 2, 0)))
    expected_a = _native.Rasterizer(left).slice(1.0, 8, 8, -1.0, -1.0, 1.0, 1.0)
    expected_b = _native.Rasterizer(right).slice(1.0, 8, 8, -1.0, -1.0, 1.0, 1.0)
    out = np.full((8, 8), 7, dtype=np.uint8)
    replaced = _native.Rasterizer(left).slice_into(1.0, out, -1.0, -1.0, 1.0, 1.0, None, 'nonzero', 'replace')
    np.testing.assert_array_equal(out, expected_a['mask'])
    assert replaced['odd_rows'] == expected_a['odd_rows']
    assert replaced['mask'] is out
    _native.Rasterizer(right).slice_into(1.0, out, -1.0, -1.0, 1.0, 1.0, None, 'nonzero', 'or')
    np.testing.assert_array_equal(out, np.maximum(expected_a['mask'], expected_b['mask']))
    sentinel = np.zeros((8, 8), dtype=np.uint8)
    sentinel[0, 0] = 1
    _native.Rasterizer(left).slice_into(1.0, sentinel, -1.0, -1.0, 1.0, 1.0, None, 'nonzero', 'or')
    assert sentinel[0, 0] == 1


def test_support_named_group_ors_and_aa_writes_full_intensity():
    left = triangles(m.Manifold.cube((3, 3, 2)).translate((-1.5, -1.5, 0)))
    support = triangles(m.Manifold.cube((1.5, 1.5, 2)).translate((1.0, -0.75, 0)))
    bounds = np.array([[-1.5, -1.5, 0.0], [2.5, 1.5, 2.0]])
    grid = RasterGrid(10, 8, -2.0, -2.0, 0.5, 0.5)
    groups = (PartGroup('model', left, 'untrusted'),
              PartGroup('supports_and_raft', support, 'closed_positive'))
    binary = settings()
    stream = UnionLayerStream(groups, bounds, binary, grid=grid, layer_count=2)
    ra, rb = _native.Rasterizer(left), _native.Rasterizer(support)
    for layer in stream:
        a = ra.slice(layer.z_mm, grid.width, grid.height, grid.x0, grid.y0, grid.dx, grid.dy)['mask']
        b = rb.slice(layer.z_mm, grid.width, grid.height, grid.x0, grid.y0, grid.dx, grid.dy)['mask']
        np.testing.assert_array_equal(layer.mask, np.maximum(a, b))
    aa = settings(process={'antialias_levels': 2, 'antialias_supports': False})
    aa_stream = UnionLayerStream(groups, bounds, aa, grid=grid, layer_count=2)
    rm, rs = _native.Rasterizer(left), _native.Rasterizer(support)
    for layer in aa_stream:
        cov = slice_coverage(rm, layer.z_mm, grid, 2, lambda: None, 'nonzero')['mask']
        piece = slice_coverage(rs, layer.z_mm, grid, 1, lambda: None, 'nonzero')['mask']
        expected = np.maximum(cov, np.where(piece != 0, np.uint8(255), np.uint8(0)))
        np.testing.assert_array_equal(layer.mask, expected)
        if np.any(piece):
            assert np.all(layer.mask[piece != 0] == 255)


def test_cli_reports_raster_banner_and_ptr_accepts_assembly(tmp_path, capsys):
    import json
    from voxelmill.cli import main
    source = tmp_path / 'sphere.stl'
    write_stl(source, triangles(m.Manifold.sphere(6, 48)))
    profile = tmp_path / 'small.ptr'
    profile.write_text('schema_version=1\n[printer]\npixels=[1000,800]\npixel_pitch_mm=[0.1,0.1]\nbuild_mm=[100.0,80.0,165.0]\n[process]\nlayer_height_mm=0.2\n[assembly]\nmax_parity_examples=2\n')
    code = main(['prepare', str(source), '--printer', str(profile), '--repair', 'none',
                 '--set', 'assembly.union=auto', '--output', str(tmp_path / 'prepared.stl')])
    captured = capsys.readouterr()
    assert code == 0
    assert 'WARNING' in captured.err and 'raster union' in captured.err
    report = json.loads(captured.out)
    assert report['stages']['assembly']['union'] == 'raster'
    assert report['validation']['checks']['union_raster_parity'] == 'pass'


def _face_limit_report(tmp_path, limit, union='auto'):
    source = tmp_path / 'sphere.stl'
    write_stl(source, triangles(m.Manifold.sphere(6, 48)))
    s = settings(assembly={'exact_union_max_faces': limit, 'union': union})
    return prepare(source, s, output=tmp_path / 'out.stl', components=True)


def test_exact_union_face_limit_below_the_face_count_takes_the_raster_path(tmp_path):
    report = _face_limit_report(tmp_path, 1000)
    stage = report['stages']['assembly']
    assert stage['union'] == 'raster'
    skipped = stage['exact_union_skipped']
    assert skipped['reason'] == 'face_limit' and skipped['max_faces'] == 1000
    assert skipped['faces'] > 1000
    assert skipped['setting'] == 'assembly.exact_union_max_faces'
    assert any(item['code'] == 'exact_union_face_limit' for item in stage['exact_union_blocked_by'])
    assert any(d['code'] == 'exact_union_unavailable' and 'exact_union_max_faces' in d['message']
               for d in report['validation']['diagnostics'])
    assert report['validation']['checks']['union_raster_parity'] == 'pass'
    assert report['export']['written']
    # The component STLs come from the model, supports and raft, not from the union.
    from pathlib import Path
    assert Path(report['export']['components']['model']).exists()


def test_exact_union_face_limit_refuses_when_the_union_must_be_exact(tmp_path):
    with pytest.raises(VoxelMillError, match='exact_union_max_faces'):
        _face_limit_report(tmp_path, 1000, union='exact')


def test_exact_union_face_limit_default_and_generous_limit_keep_the_exact_path(tmp_path):
    for limit in (0, 10_000_000):
        report = _face_limit_report(tmp_path, limit)
        stage = report['stages']['assembly']
        assert stage['union'] == 'exact'
        assert 'exact_union_skipped' not in stage


def test_manifold_triangles_dtype_is_byte_identical_to_casting_afterwards():
    solid = m.Manifold.sphere(6, 48).translate((0.1, 0.37, 11.123456789))
    after = geometry.manifold_triangles(solid).astype(np.float32)
    before = geometry.manifold_triangles(solid, np.float32)
    assert before.dtype == np.float32 and before.shape == after.shape
    assert before.tobytes() == after.tobytes()
    assert geometry.manifold_triangles(solid).dtype == np.float64
    assert geometry.manifold_triangles(solid, None).tobytes() == geometry.manifold_triangles(solid).tobytes()


def _supported_assembly(**assembly_settings):
    from voxelmill.supports import plan_supports
    s = settings(assembly=assembly_settings)
    solid = m.Manifold.sphere(6, 48).translate((0, 0, 11))
    model = prepare_model(triangles(solid), s)
    plan, raft = plan_supports(model.triangles, model.bounds, s)
    return model, plan, raft


def test_triangle_arrays_extract_once_while_held_and_not_after_release():
    model, plan, raft = _supported_assembly()
    assembly = assemble(model, plan.solids, raft)
    assert assembly.solid is not None
    free = assembly.triangle_arrays
    assert assembly.triangle_arrays[0] is not free[0]       # unheld: extracted afresh
    assert not assembly.triangles_held
    assembly.hold_triangles()
    first = assembly.triangle_arrays
    assert assembly.triangles_held
    assert assembly.triangle_arrays[0] is first[0]          # held: shared
    assert assembly.soup_triangles(ResourceBudget()) is first[0]
    np.testing.assert_array_equal(first[0], free[0])
    assembly.release_triangles()
    assert not assembly.triangles_held
    assert assembly.triangle_arrays[0] is not first[0]
    # Releasing twice, or holding a soup assembly, is harmless.
    assembly.release_triangles()
    import dataclasses
    other = dataclasses.replace(assembly, solid=None)
    other.hold_triangles()
    assert other.triangle_arrays[0] is other.groups[0].triangles


def test_held_triangles_follow_a_reassigned_solid():
    model, plan, raft = _supported_assembly()
    assembly = assemble(model, plan.solids, raft)
    assembly.hold_triangles()
    first = assembly.triangle_arrays[0]
    assembly.solid = assembly.solid.translate((1, 0, 0))
    second = assembly.triangle_arrays[0]
    assert second is not first
    np.testing.assert_allclose(second[:, :, 0], first[:, :, 0] + 1)


@pytest.mark.parametrize('budget_gib, expected', [(0.25, 100_000), (2, 100_000), (4, 800_000), (8, 2_400_000),
                                                  (16, 5_600_000), (32, 12_100_000), (64, 25_100_000)])
def test_auto_exact_union_cap_follows_the_memory_budget(budget_gib, expected):
    from voxelmill.resources import auto_exact_union_max_faces, exact_union_estimate_gib
    cap = auto_exact_union_max_faces(budget_gib)
    assert cap == expected
    if budget_gib >= 4:
        assert exact_union_estimate_gib(cap) <= 0.45 * budget_gib
        assert exact_union_estimate_gib(cap + 100_000) > 0.45 * budget_gib
    # The 32 GiB figure is the one docs/performance.md recommends.
    assert 11_000_000 <= auto_exact_union_max_faces(32) <= 13_000_000


def test_resolve_exact_union_max_faces_explicit_wins_and_zero_is_unlimited():
    from voxelmill.resources import resolve_exact_union_max_faces
    assert resolve_exact_union_max_faces('auto', 32) == (12_100_000, 'auto')
    assert resolve_exact_union_max_faces(5, 32) == (5, 'explicit')
    assert resolve_exact_union_max_faces(0, 32) == (0, 'explicit')


def test_auto_cap_sends_a_large_assembly_to_the_raster_union_and_says_why():
    model, plan, raft = _supported_assembly(exact_union_max_faces='auto')
    tight = ResourceBudget(memory_gib=1.0)                  # auto cap 100 000 faces
    faces = len(model.triangles) + sum(s.num_tri() for s in plan.solids) + (raft.num_tri() if raft else 0)
    assert faces < 100_000
    # Below the cap: exact, no skip record.
    assert assemble(model, plan.solids, raft, budget=tight).report['union'] == 'exact'
    # Shrink the budget's auto cap under the face count by lowering the model's budget share.
    from voxelmill import resources
    saved = resources.EXACT_UNION_MIN_AUTO_FACES
    resources.EXACT_UNION_MIN_AUTO_FACES = 1000
    try:
        assembly = assemble(model, plan.solids, raft, budget=tight)
    finally:
        resources.EXACT_UNION_MIN_AUTO_FACES = saved
    skipped = assembly.report['exact_union_skipped']
    assert assembly.report['union'] == 'raster'
    assert skipped['limit_source'] == 'auto' and skipped['max_faces'] == 1000
    assert skipped['memory_budget_gib'] == 1.0 and skipped['estimated_exact_gib'] > 0.9
    blocked = [b for b in assembly.report['exact_union_blocked_by'] if b['code'] == 'exact_union_face_limit']
    assert blocked and 'auto' in blocked[0]['message'] and 'GiB' in blocked[0]['message']
    text = assembly.diagnostics()[0].message
    assert 'auto' in text and 'GiB' in text


def test_explicit_cap_reports_its_source(tmp_path):
    report = _face_limit_report(tmp_path, 1000)
    skipped = report['stages']['assembly']['exact_union_skipped']
    assert skipped['limit_source'] == 'explicit' and skipped['max_faces'] == 1000
    assert skipped['estimated_exact_gib'] > 0 and skipped['memory_budget_gib'] > 0


def test_assembly_records_the_raft_top():
    model, plan, raft = _supported_assembly()
    union = assemble(model, plan.solids, raft)
    assert raft is not None
    assert union.raft_top_mm == pytest.approx(geometry.raft_top_mm(model.settings))
    assert union.raft_top_mm > 0
    assert assemble(model, [], None).raft_top_mm == 0.0


def test_model_mask_sink_sees_every_layer_without_changing_the_counts():
    from voxelmill.assembly import GroupVolumeTap, volume_tap
    from voxelmill.raster import MeshLayerStream
    model, plan, raft = _supported_assembly()
    union = assemble(model, plan.solids, raft)
    arrays = union.triangle_arrays
    s = model.settings

    def counts(sink):
        stream = MeshLayerStream(arrays[0], union.bounds, s)
        tap = volume_tap(stream, union, stream.grid, s, model_mask_sink=sink)
        assert isinstance(tap, GroupVolumeTap)
        indices = [layer.index for layer in tap]
        return tap, indices

    plain, _ = counts(None)
    seen = []
    tap, indices = counts(lambda index, z, mask: seen.append((index, z, mask)))
    assert tap.volumes() == plain.volumes()
    assert [entry[0] for entry in seen] == indices
    rows, cols = tap.window
    masks = [mask for _, _, mask in seen if mask is not None]
    assert masks and all(mask.shape == (rows.stop - rows.start, cols.stop - cols.start)
                         for mask in masks)
    # Below the model (raft and support layers) there is no model mask.
    low = model.bounds[0][2]
    assert all(mask is None for _, z, mask in seen if z < low)
    assert sum(int(np.count_nonzero(mask)) for mask in masks) >= tap.model_pixels


def test_a_large_plate_is_unioned_in_the_child_and_reported():
    s = settings()
    cube = m.Manifold.cube((20, 20, 4)).translate((0, 0, 6))
    model = prepare_model(triangles(cube), s)
    pillars = [m.Manifold.cylinder(6.5, .3, .3, 8).translate((1 + (k % 18), 1 + (k // 18), 0))
               for k in range(300)]
    union = assemble(model, pillars, None)
    assert union.solid is not None and union.report['union'] == 'exact'
    run = union.report['exact_union_run']
    assert run['path'] == 'child' and run['solids'] == 301 and run['exact']
    reference = m.Manifold.batch_boolean([model.solid, *pillars], m.OpType.Add)
    assert union.volume() == pytest.approx(reference.volume(), rel=1e-9)
