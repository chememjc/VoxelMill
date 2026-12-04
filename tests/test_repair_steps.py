"""VM-152: tiny-shell removal, automatic drain/vent holes, output_formats."""
from __future__ import annotations

import manifold3d as m
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.formats import require_output_format
from voxelmill.geometry import manifold_triangles, triangle_bounds
from voxelmill.repair import (drain_diameters, prepare_repaired_model, remove_tiny_shells,
                              shell_components)
from voxelmill.validation import analyze_drainage, drainage_check


def settings(**repair):
    base = {'aggressiveness': 'conservative', 'seal_voids': False, 'min_orifice_area_mm2': 1.0}
    base.update(repair)
    return resolve_settings(overrides={
        'printer': {'build_mm': [60.0, 60.0, 60.0], 'pixels': [60, 60],
                    'pixel_pitch_mm': [1.0, 1.0], 'edge_clearance_mm': 0.0},
        'process': {'layer_height_mm': 0.1},
        'repair': base,
        'resources': {'memory_gib': 1.0},
    })


def tris(solid):
    return manifold_triangles(solid).astype(np.float32)


def cube(size, at):
    return m.Manifold.cube([size] * 3, True).translate(at)


def scene():
    big = cube(10.0, (0, 0, 5))
    tiny_a = cube(0.5, (20, 0, 5))      # 0.125 mm3
    tiny_b = cube(0.6, (-20, 0, 5))     # 0.216 mm3
    sliver = m.Manifold.cube([8.0, 0.2, 0.05], True).translate((0, 20, 5))  # 0.08 mm3
    mid = cube(2.0, (0, -20, 5))        # 8 mm3, above the threshold
    return big + tiny_a + tiny_b + sliver + mid


# -- tiny features -------------------------------------------------------------

def test_tiny_removal_drops_small_shells_and_reports_them():
    s = settings(remove_tiny_features=True, tiny_feature_max_volume_mm3=0.5)
    out, report = remove_tiny_shells(tris(scene()), s)
    assert report['removed_count'] == 3
    assert report['shells'] == 5
    assert len(report['removed_shells']) == 3
    volumes = sorted(r['volume_mm3'] for r in report['removed_shells'])
    assert volumes == pytest.approx([0.08, 0.125, 0.216], rel=1e-3)
    centroids = sorted(tuple(round(c) for c in r['centroid_mm']) for r in report['removed_shells'])
    assert centroids == [(-20, 0, 5), (0, 20, 5), (20, 0, 5)]
    assert all(r['triangles'] > 0 for r in report['removed_shells'])
    _, info = shell_components(out)
    assert sorted(round(i['volume_mm3'], 3) for i in info) == [8.0, 1000.0]
    assert report['removed_volume_mm3'] == pytest.approx(0.421, rel=1e-3)


def test_tiny_removal_never_removes_largest_shell():
    s = settings(remove_tiny_features=True, tiny_feature_max_volume_mm3=1e6)
    out, report = remove_tiny_shells(tris(scene()), s)
    _, info = shell_components(out)
    assert [round(i['volume_mm3']) for i in info] == [1000]
    assert report['removed_count'] == 4


def test_tiny_removal_extent_limit_keeps_long_slivers():
    s = settings(remove_tiny_features=True, tiny_feature_max_volume_mm3=0.5,
                 tiny_feature_max_extent_mm=1.0)
    _, report = remove_tiny_shells(tris(scene()), s)
    assert report['removed_count'] == 2   # the 8 mm long sliver stays


def test_tiny_removal_keeps_chamber_shells():
    body = m.Manifold.cube([20, 20, 20], True) - m.Manifold.cube([2, 2, 2], True)
    s = settings(remove_tiny_features=True, tiny_feature_max_volume_mm3=50.0)
    out, report = remove_tiny_shells(tris(body), s)
    assert report['removed_count'] == 0
    assert len(out) == len(tris(body))


def test_prepare_off_by_default_and_on_via_setting():
    triangles = tris(scene())
    off = prepare_repaired_model(triangles, settings())
    assert 'tiny_features' not in off.repair
    assert len(shell_components(off.triangles)[1]) == 5
    on = prepare_repaired_model(triangles, settings(remove_tiny_features=True))
    assert on.repair['tiny_features']['removed_count'] == 3
    assert len(shell_components(on.triangles)[1]) == 2
    assert on.solid is not None and on.solid.num_tri() == len(on.triangles)


def test_tiny_removal_needs_positive_volume():
    with pytest.raises(VoxelMillError):
        settings(remove_tiny_features=True, tiny_feature_max_volume_mm3=0.0)


# -- automatic drain holes -----------------------------------------------------

def box_with(cavity, size=20.0, centre=(0, 0, 10)):
    return cube(size, centre) - cavity


def void_count(triangles):
    return sum(1 for i in shell_components(triangles)[1] if i['volume_mm3'] < 0)


def drain_check(triangles, s):
    bounds = triangle_bounds(triangles)
    return drainage_check(analyze_drainage(triangles, bounds, s))


@pytest.mark.parametrize('name,cavity,low,high', [
    ('cube', m.Manifold.cube([6, 6, 6], True).translate((0, 0, 10)), 7.0, 13.0),
    ('sphere', m.Manifold.sphere(4.0, 48).translate((1, -1, 10)), 6.0, 14.0),
])
def test_auto_drain_opens_chamber_at_lowest_and_highest_point(name, cavity, low, high):
    triangles = tris(box_with(cavity))
    off = settings()
    assert void_count(triangles) == 1
    assert drain_check(triangles, off) == 'fail'
    s = settings(auto_drain_holes=True)
    model = prepare_repaired_model(triangles, s)
    report = model.repair['auto_drain']
    assert report['chambers'] == 1
    assert void_count(model.triangles) == 0
    assert drain_check(model.triangles, s) == 'pass'
    drain, vent = report['holes']
    assert (drain['kind'], vent['kind']) == ('drain', 'vent')
    assert drain['position_mm'][2] == pytest.approx(low, abs=0.01)
    assert vent['position_mm'][2] == pytest.approx(high, abs=0.01)
    assert drain['diameter_mm'] == 2.0 and vent['diameter_mm'] == 2.0
    assert drain['chamber_volume_mm3'] > 50
    # Shortest wall path: straight down through a 7 mm floor beats any tilt.
    assert drain['straight'] and drain['length_mm'] == pytest.approx(low, abs=0.05)
    assert vent['length_mm'] == pytest.approx(20.0 - high, abs=0.05)
    assert model.solid is not None and model.solid.volume() < box_with(cavity).volume()


def test_auto_drain_off_leaves_chamber():
    triangles = tris(box_with(m.Manifold.cube([6, 6, 6], True).translate((0, 0, 10))))
    model = prepare_repaired_model(triangles, settings())
    assert 'auto_drain' not in model.repair
    assert void_count(model.triangles) == 1


def test_auto_drain_prefers_shorter_slanted_wall_path():
    # Cavity close to a side wall near the bottom: a tilted drain is shorter
    # than straight down through a thick floor.
    cavity = m.Manifold.cube([6, 6, 6], True).translate((-5.5, 0, 13))
    body = cube(20.0, (0, 0, 10)) - cavity
    model = prepare_repaired_model(tris(body), settings(auto_drain_holes=True, drain_max_angle_deg=90.0))
    drain = model.repair['auto_drain']['holes'][0]
    assert not drain['straight']
    assert drain['length_mm'] < 10.0
    assert drain['direction'][0] < -0.5
    assert void_count(model.triangles) == 0


def test_auto_drain_max_angle_zero_forces_straight():
    cavity = m.Manifold.cube([6, 6, 6], True).translate((-5.5, 0, 13))
    body = cube(20.0, (0, 0, 10)) - cavity
    model = prepare_repaired_model(tris(body), settings(auto_drain_holes=True, drain_max_angle_deg=0.0))
    for hole in model.repair['auto_drain']['holes']:
        assert hole['straight']


def test_auto_drain_avoids_keepout_and_falls_back_when_all_blocked():
    from voxelmill.keepout import KeepOuts
    cavity = m.Manifold.cube([6, 6, 6], True).translate((0, 0, 10))
    triangles = tris(box_with(cavity))
    s = settings(auto_drain_holes=True)
    # Blocked paint under the straight drain exit: the drain tilts away.
    paint = {'blocked': [[0.0, 0.0, 0.0]], 'enforced': []}
    model = prepare_repaired_model(triangles, s, paint=paint)
    drain = model.repair['auto_drain']['holes'][0]
    assert not drain['straight'] and not drain['blocked_fallback']
    assert void_count(model.triangles) == 0
    # Everything blocked: still drilled, and the record says so.
    wall = KeepOuts.from_marks(np.array([[x, y, z] for x in range(-12, 13, 4) for y in range(-12, 13, 4)
                                         for z in range(-2, 24, 4)], dtype=float), 5.0, mode='both')
    everything = prepare_repaired_model(triangles, s, keepouts=wall)
    holes = everything.repair['auto_drain']['holes']
    assert all(h['blocked_fallback'] for h in holes)
    assert everything.repair['auto_drain']['fallbacks'] == 2
    assert void_count(everything.triangles) == 0


def test_auto_drain_replaces_seal_voids_and_seals_leftovers():
    cavity = m.Manifold.cube([6, 6, 6], True).translate((0, 0, 10))
    tiny = m.Manifold.cube([0.3, 0.3, 0.3], True).translate((5, 5, 10))
    triangles = tris(box_with(cavity + tiny))
    s = settings(auto_drain_holes=True, seal_voids=True, min_void_volume_mm3=1.0)
    model = prepare_repaired_model(triangles, s)
    report = model.repair['auto_drain']
    assert report['chambers'] == 2 and len(report['skipped_chambers']) == 1
    assert len(report['holes']) == 2            # the big chamber was drilled, not filled
    assert void_count(model.triangles) == 0     # the tiny one was sealed
    assert model.cavity_fill['filled_shell_count'] == 1


def test_auto_drain_diameter_settings_and_orifice_rule():
    s = settings(auto_drain_holes=True, drain_diameter_mm=3.0)
    assert drain_diameters(s) == (3.0, s['hollow']['vent_diameter_mm'])
    with pytest.raises(VoxelMillError):
        settings(auto_drain_holes=True, drain_diameter_mm=0.5)


def test_auto_drain_without_exact_solid_is_structured_error():
    cavity = m.Manifold.cube([6, 6, 6], True).translate((0, 0, 10))
    triangles = tris(box_with(cavity))
    triangles[0] = triangles[0] * 0   # degenerate triangle: no exact solid, no silent skip
    with pytest.raises(VoxelMillError):
        prepare_repaired_model(triangles, settings(auto_drain_holes=True, aggressiveness='none'))


def test_no_chambers_is_a_reported_noop():
    model = prepare_repaired_model(tris(cube(10.0, (0, 0, 5))), settings(auto_drain_holes=True))
    assert model.repair['auto_drain']['chambers'] == 0 and model.repair['auto_drain']['holes'] == []


def test_hollow_afterwards_does_not_double_drill():
    from voxelmill.hollow import apply_hollow
    s = settings(auto_drain_holes=True)
    s['hollow'].update(enabled=True, wall_thickness_mm=1.5, voxel_size_mm=0.5,
                       min_wall_thickness_mm=0.2, mode='inner', infill='none')
    cavity = m.Manifold.cube([4, 4, 4], True).translate((0, 0, 10))
    model = prepare_repaired_model(tris(box_with(cavity)), s)
    out, hollow_report = apply_hollow(model, s)
    assert hollow_report['drainage_check'] == 'pass'
    assert void_count(out.triangles) == 0


# -- output_formats ------------------------------------------------------------

def test_output_formats_default_allows_goo_refuses_ctb():
    s = resolve_settings()
    assert require_output_format(s, 'part.goo') == 'goo'
    with pytest.raises(VoxelMillError) as caught:
        require_output_format(s, 'part.ctb')
    error = caught.value
    assert error.code == 'output_format_unsupported'
    assert 'Elegoo Mars 5 Ultra' in str(error) and 'goo' in str(error)
    assert error.details['allowed'] == ['goo']


def test_output_formats_listing_ctb_allows_it():
    s = resolve_settings(overrides={'printer': {'output_formats': ['goo', 'ctb']}})
    assert require_output_format(s, '.ctb') == 'ctb'
    assert require_output_format(s, 'ctb') == 'ctb'


def test_output_formats_validated():
    for bad in (['stl'], ['goo', 'goo'], [], 'goo'):
        with pytest.raises(VoxelMillError):
            resolve_settings(overrides={'printer': {'output_formats': bad}})


def _cube_stl(path):
    from voxelmill.mesh import write_stl
    write_stl(path, manifold_triangles(m.Manifold.cube([8, 8, 8], True).translate((0, 0, 4))))
    return path


def test_cli_slice_and_convert_refuse_unlisted_format(tmp_path, capsys):
    import json
    from voxelmill.cli import main
    source = _cube_stl(tmp_path / 'cube.stl')
    out = tmp_path / 'cube.ctb'
    assert main(['slice', str(source), '--output', str(out)]) == 3
    error = json.loads(capsys.readouterr().err)['error']
    assert error['code'] == 'output_format_unsupported' and 'Mars 5 Ultra' in error['message']
    assert not out.exists()
    assert main(['convert', str(tmp_path / 'a.goo'), str(tmp_path / 'b.ctb')]) == 3
    assert json.loads(capsys.readouterr().err)['error']['code'] == 'output_format_unsupported'


def test_gui_export_refuses_unlisted_format(tmp_path):
    pytest.importorskip('PySide6')
    from PySide6 import QtWidgets
    from voxelmill.gui.window import MainWindow
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow(headless=True)
    window.export(tmp_path / 'part.ctb', format_name='ctb')
    assert window.last_error['code'] == 'output_format_unsupported'
    assert window._pending_export is None
    window.close()


def test_new_settings_are_in_the_schema_and_not_rejected():
    from voxelmill.settings_schema import FIELDS
    for key in ('repair.remove_tiny_features', 'repair.auto_drain_holes',
                'repair.tiny_feature_max_volume_mm3', 'repair.tiny_feature_max_extent_mm',
                'repair.drain_diameter_mm', 'repair.vent_diameter_mm', 'repair.drain_max_angle_deg'):
        assert key in FIELDS and 'Reserved' not in FIELDS[key].help
    s = resolve_settings(overrides={'repair': {'remove_tiny_features': True, 'auto_drain_holes': True}})
    assert s['repair']['tiny_feature_max_volume_mm3'] == 0.5
    assert resolve_settings()['repair']['remove_tiny_features'] is False
    assert resolve_settings()['repair']['auto_drain_holes'] is False


def test_prepare_drains_a_sealed_chamber_end_to_end(tmp_path):
    from voxelmill.mesh import write_stl
    from voxelmill.pipeline import prepare
    body = cube(16.0, (0, 0, 8)) - m.Manifold.cube([6, 6, 6], True).translate((0, 0, 8))
    path = tmp_path / 'chamber.stl'
    write_stl(path, tris(body))
    printer = {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1], 'build_mm': [100.0, 80.0, 165.0]}
    common = {'printer': printer, 'process': {'layer_height_mm': 0.2}}

    def run(**repair):
        s = resolve_settings(overrides={**common, 'repair': {'seal_voids': False, **repair}})
        return prepare(path, s, rotate=(0.0, 0.0, 0.0), allow_unresolved=True)

    off = run()
    assert off['validation']['checks']['enclosed_voids'] == 'fail'
    on = run(auto_drain_holes=True)
    repair = on['stages']['repair']['auto_drain']
    assert repair['chambers'] == 1 and len(repair['holes']) == 2
    assert on['validation']['checks']['enclosed_voids'] == 'pass'
    assert on['validation']['passed'], on['validation']['checks']
    tiny = run(remove_tiny_features=True, auto_drain_holes=True)
    assert tiny['stages']['repair']['tiny_features']['removed_count'] == 0


def test_gui_settings_table_lists_the_new_settings():
    pytest.importorskip('PySide6')
    from voxelmill.gui.settings_table import SETTINGS_DESCRIPTORS
    paths = {d.path for d in SETTINGS_DESCRIPTORS}
    for key in ('printer.output_formats', 'repair.remove_tiny_features', 'repair.auto_drain_holes',
                'repair.tiny_feature_max_volume_mm3', 'repair.tiny_feature_max_extent_mm',
                'repair.drain_diameter_mm', 'repair.vent_diameter_mm', 'repair.drain_max_angle_deg'):
        assert key in paths
