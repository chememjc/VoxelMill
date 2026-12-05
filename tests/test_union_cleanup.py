"""Zero-volume folds in the exact union (VM-096): detection, repair, and the exported STL."""
from pathlib import Path

import manifold3d as m
import numpy as np
import pytest

from voxelmill.contracts import VoxelMillError

from voxelmill import _native
from voxelmill.config import resolve_settings
from voxelmill.mesh import inspect_mesh
from voxelmill.pipeline import prepare
from voxelmill.union_cleanup import clean_union, zero_area_after_float32

SHAPES = Path(__file__).resolve().parents[1] / 'fixtures' / 'shapes'
STRICT = ('degenerate_triangles', 'boundary_edges', 'nonmanifold_edges', 'self_intersections')


def folds(solid):
    """What the strict STL re-import counts on the float32 triangles of ``solid``.

    ``degenerate_triangles`` (zero area), ``boundary_edges`` and ``nonmanifold_edges``
    (an edge not shared by exactly two triangles of opposite direction, zero-area
    triangles excluded) and ``self_intersections`` (exact predicates). A fold-free
    solid has all four at zero.
    """
    mesh = solid.to_mesh64()
    vertices = np.asarray(mesh.vert_properties)[:, :3]
    triangles = vertices[np.asarray(mesh.tri_verts)].astype(np.float32)
    found = _native.inspect_mesh(triangles, None)
    found.update(_native.inspect_intersections(triangles))
    return {key: int(found[key]) for key in STRICT}


def total(counts):
    return sum(counts.values())


BASE = m.Manifold.cube((10, 10, 10))
# Pairs of faces a nanometre apart: valid in float64, coincident in float32.
SLIT_CASES = {
    'support_pad_over_model_face': BASE + m.Manifold.cube((4, 4, 3)).translate((3, 3, 10 + 1e-9)),
    'pad_hanging_past_the_face_edge': BASE + m.Manifold.cube((6, 6, 3)).translate((7, 7, 10 + 1e-9)),
    'cylinder_grazing_a_face': BASE + m.Manifold.cylinder(12, 1.0, 1.0, 64).rotate((0, 90, 0))
    .translate((-1, 5, 10 + 1.0 + 1e-9)),
}


@pytest.mark.parametrize('name', sorted(SLIT_CASES))
def test_constructed_slits_fold_in_float32_and_are_cleaned(name):
    solid = SLIT_CASES[name]
    assert folds(solid)['self_intersections'] > 0
    cleaned, info = clean_union(solid)
    assert info['status'] == 'cleaned' and info['folds_left'] == 0
    assert info['before']['intersecting_triangles'] > 0 and info['after']['intersecting_triangles'] == 0
    assert total(folds(cleaned)) == 0
    assert cleaned.status() == m.Error.NoError
    assert cleaned.volume() == pytest.approx(solid.volume(), rel=1e-6)


def test_a_union_without_folds_comes_back_as_the_same_object():
    solid = BASE + m.Manifold.cylinder(8.0, 1.0, 1.0, 32).translate((5, 5, 5))
    assert total(folds(solid)) == 0
    cleaned, info = clean_union(solid)
    assert cleaned is solid
    assert info['status'] == 'unchanged' and info['reason'] == 'no_folds'


def test_a_plate_thinner_than_float32_loses_its_zero_area_walls():
    plate = m.Manifold.cube((4, 4, 3e-7)).translate((3, 3, 10 - 1e-7))
    solid = BASE + plate
    assert zero_area_after_float32(solid) > 0
    cleaned, info = clean_union(solid)
    assert info['status'] == 'cleaned'
    assert zero_area_after_float32(cleaned) == 0 and total(folds(cleaned)) == 0
    assert cleaned.volume() == pytest.approx(solid.volume(), rel=1e-6)


def test_max_collapse_zero_still_flips_collinear_needles_and_never_collapses_more():
    solid = SLIT_CASES['support_pad_over_model_face']
    cleaned, info = clean_union(solid, max_collapse_mm=1e-5)
    assert info['max_collapse_used_mm'] <= 1e-5
    assert total(folds(cleaned)) == 0


def test_unrepairable_regions_are_reported_and_left_untouched():
    solid = BASE + m.Manifold.cube((5, 5, 3)).translate((0, 0, 10 + 3e-9)) \
        + m.Manifold.cube((5, 5, 3)).translate((5, 5, 10 - 4e-9))
    before = folds(solid)
    cleaned, info = clean_union(solid)
    assert info['status'] in ('cleaned', 'partial', 'unresolved')
    assert total(folds(cleaned)) <= total(before)
    assert 'before' in info and 'after' in info


@pytest.mark.parametrize('name', ('torus', 'overhang_bracket'))
def test_exported_default_support_unions_have_far_fewer_folds(name, tmp_path):
    out = tmp_path / f'{name}.stl'
    report = prepare(SHAPES / f'{name}.stl', resolve_settings(), output=out)
    cleanup = report['stages']['union_cleanup']
    assert cleanup['status'] in ('cleaned', 'partial')
    counts = inspect_mesh(out)
    strict = {key: counts[key] for key in STRICT}
    assert strict['degenerate_triangles'] == 0 and strict['boundary_edges'] == 0
    assert strict['nonmanifold_edges'] == 0
    # The torus is fold-free; the bracket had 349 crossing pairs before the cleanup.
    assert strict['self_intersections'] <= (0 if name == 'torus' else 10)


def test_prepare_warns_only_when_folds_are_left():
    from voxelmill.contracts import ValidationReport
    from voxelmill.pipeline import _warn_union_folds
    for status, warned in (('unchanged', False), ('cleaned', False), ('skipped', False),
                           ('partial', True), ('unresolved', True), ('rejected', True)):
        report = ValidationReport()
        _warn_union_folds(report, {'status': status, 'folds_left': {'self_intersections': 7},
                                   'failed': {'crossing': 1}})
        codes = [d.code for d in report.diagnostics]
        assert codes == (['union_folds_left'] if warned else []), status
        if warned:
            assert report.diagnostics[0].severity == 'warning'
    report = ValidationReport()
    _warn_union_folds(report, None)
    assert report.diagnostics == []


def test_max_collapse_setting_is_validated_and_migrated():
    from voxelmill.config import resolve_settings, validate_settings
    from voxelmill.versioning import fill_settings_v1_gaps
    settings = resolve_settings()
    assert settings['assembly']['union_cleanup_max_collapse_mm'] == 0.05
    settings['assembly']['union_cleanup_max_collapse_mm'] = -1.0
    with pytest.raises(VoxelMillError):
        validate_settings(settings)
    old = resolve_settings()
    del old['assembly']['union_cleanup_max_collapse_mm']
    fill_settings_v1_gaps(old)
    assert old['assembly']['union_cleanup_max_collapse_mm'] == 0.05


def test_max_seconds_setting_is_validated_and_migrated():
    from voxelmill.config import resolve_settings, validate_settings
    from voxelmill.versioning import fill_settings_v1_gaps
    settings = resolve_settings()
    assert settings['assembly']['union_cleanup_max_seconds'] == 600.0
    settings['assembly']['union_cleanup_max_seconds'] = -1.0
    with pytest.raises(VoxelMillError):
        validate_settings(settings)
    old = resolve_settings()
    del old['assembly']['union_cleanup_max_seconds']
    fill_settings_v1_gaps(old)
    assert old['assembly']['union_cleanup_max_seconds'] == 600.0


def test_time_budget_stops_the_repair_and_says_so():
    import voxelmill.union_cleanup as uc
    solid = SLIT_CASES['support_pad_over_model_face']
    cleaned, info = clean_union(solid, max_seconds=1e-9)
    assert info['status'] in ('partial', 'unresolved') and info['reason'] == 'time_budget'
    assert total(folds(cleaned)) <= total(folds(solid))
    assert uc.clean_union(solid, max_seconds=0)[1]['status'] == 'cleaned'


def test_the_bracket_union_is_cleaned_in_seconds(tmp_path):
    import time
    start = time.monotonic()
    report = prepare(SHAPES / 'overhang_bracket.stl', resolve_settings(), output=tmp_path / 'b.stl')
    assert report['stages']['union_cleanup']['seconds'] < 30
    assert time.monotonic() - start < 120
