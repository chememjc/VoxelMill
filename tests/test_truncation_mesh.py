"""Truncation meshes: exact block geometry, style, files, subtraction."""
from __future__ import annotations

import manifold3d as m
import numpy as np

from voxelmill.contracts import ResourceBudget
from voxelmill.geometry import manifold_triangles, mesh_to_manifold
from voxelmill.mesh import read_stl
from voxelmill.raster import RasterGrid
from voxelmill.truncation_mesh import (island_meshes, subtract_truncations,
                                       write_truncation_stl)

GRID = RasterGrid(width=40, height=40, x0=1.0, y0=-2.0, dx=0.05, dy=0.04)
H = 0.1
I32 = np.int32


def run(layer, rows, starts, ends):
    return (layer, np.array(rows, I32), np.array(starts, I32), np.array(ends, I32))


def island(i, reason, *runs):
    return ({'id': i, 'reason': reason}, list(runs))


def volume(tri):
    t = tri.astype(np.float64)
    return float(np.einsum('ij,ij->i', t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6.0)


def edges_closed(tri):
    pts = tri.astype(np.float64).reshape(-1, 3)
    _, inv = np.unique(np.round(pts, 6), axis=0, return_inverse=True)
    f = inv.reshape(-1, 3)
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    d = {}
    for a, b in e.tolist():
        d[(a, b)] = d.get((a, b), 0) + 1
    return all(d.get((b, a), 0) == c == 1 for (a, b), c in d.items())


def test_single_pixel_box():
    out = island_meshes([island(1, 'threshold', run(2, [3], [4], [5]))], GRID, H)
    tri = out['threshold']
    pts = tri.reshape(-1, 3)
    assert np.allclose(pts.min(0), [1.0 + 4 * .05, -2.0 + 3 * .04, 0.2], atol=1e-6)
    assert np.allclose(pts.max(0), [1.0 + 5 * .05, -2.0 + 4 * .04, 0.3], atol=1e-6)
    assert len(tri) == 12 and edges_closed(tri)
    assert abs(volume(tri) - .05 * .04 * .1) < 1e-7
    assert out.stats[0]['downsampled'] is False


def test_l_shape_three_layers():
    runs = [run(k, [0, 1, 2], [0, 0, 0], [3, 1, 1]) for k in range(3)]
    out = island_meshes([island(1, 'keepout', *runs)], GRID, H)
    tri = out['keepout']
    assert edges_closed(tri)
    assert abs(volume(tri) - 15 * .05 * .04 * .1) < 1e-7
    pts = tri.reshape(-1, 3)
    assert np.allclose(pts.min(0), [1.0, -2.0, 0.0], atol=1e-6)
    assert np.allclose(pts.max(0), [1.0 + .15, -2.0 + .12, 0.3], atol=1e-6)
    assert out.stats[0]['well_composed_added_voxels'] == 0


def test_diagonal_only_is_well_composed_and_reported():
    isl = island(1, 'remaining', run(0, [0, 1], [0, 1], [1, 2]))
    out = island_meshes([isl], GRID, H)
    stat = out.stats[0]
    assert stat['well_composed_added_voxels'] > 0
    assert edges_closed(out['remaining'])
    assert volume(out['remaining']) > 2 * .05 * .04 * .1 - 1e-12


def test_smoothed_bounded_and_watertight():
    runs = [run(k, [0, 1, 2], [0, 0, 0], [3, 3, 1]) for k in range(3)]
    smooth = island_meshes([island(1, 'threshold', *runs)], GRID, H, style='smoothed')
    tri = smooth['threshold']
    assert edges_closed(tri)
    assert smooth.stats[0]['max_displacement_mm'] <= .5 * max(.05, .04, H) + 1e-9
    assert smooth.stats[0]['max_displacement_mm'] > 0


def test_per_reason_files_and_readback(tmp_path):
    isl = [island(1, 'threshold', run(0, [0], [0], [2])), island(2, 'keepout', run(1, [5], [5], [6]))]
    rep = write_truncation_stl(isl, GRID, H, tmp_path / 'trunc.stl', per_reason=True)
    assert rep['status'] == 'written'
    assert set(rep['paths']) == {'combined', 'threshold', 'keepout'}
    assert rep['reasons']['threshold']['islands'] == 1
    assert abs(rep['volume_mm3'] - 3 * .05 * .04 * .1) < 1e-9
    with read_stl(rep['paths']['combined']) as a:
        assert a.asset.triangle_count == 32
    with read_stl(tmp_path / 'trunc.keepout.stl') as b:
        assert b.asset.triangle_count == 12
    assert not (tmp_path / 'trunc.remaining.stl').exists()


def test_empty(tmp_path):
    assert write_truncation_stl([], GRID, H, tmp_path / 'x.stl') == {'status': 'empty'}
    assert not (tmp_path / 'x.stl').exists()


def test_subtract_box():
    box = m.Manifold.cube((4.0, 4.0, 2.0)).translate((0.0, -3.0, 0.0))
    isl = [island(1, 'threshold', run(0, [3], [4], [8]), run(1, [3], [4], [8])),
           island(2, 'keepout', run(1, [4], [4], [6]))]
    tri, rep = subtract_truncations(manifold_triangles(box), isl, GRID, H)
    expect = (4 * 2 + 2) * .05 * .04 * .1
    assert abs(rep['volume_removed_mm3'] - expect) < 1e-6
    assert rep['triangles_after'] != rep['triangles_before']
    solid, _ = mesh_to_manifold(tri.astype(np.float64))
    assert solid.status() == m.Error.NoError
    assert abs(solid.volume() - (box.volume() - expect)) < 1e-4


def _checkerboard():
    """400 one-pixel boxes, more than the single-batch_boolean path takes."""
    runs = [run(0, [r], [c], [c + 1]) for r in range(20) for c in range(r % 2, 40, 2)]
    return [island(1, 'threshold', *runs)], len(runs)


def test_subtract_many_boxes_goes_through_the_safe_boolean():
    box = m.Manifold.cube((4.0, 4.0, 2.0)).translate((0.0, -3.0, 0.0))
    isl, count = _checkerboard()
    assert count > 256
    tri, rep = subtract_truncations(manifold_triangles(box), isl, GRID, H)
    expect = count * .05 * .04 * .1
    assert rep['boxes'] == count
    assert abs(rep['volume_removed_mm3'] - expect) < 1e-6
    assert abs(rep['cutter_volume_mm3'] - expect) < 1e-6


def test_a_crashed_subtraction_is_an_error_not_a_dead_process(monkeypatch):
    import pytest
    from voxelmill.contracts import VoxelMillError
    monkeypatch.setenv('VOXELMILL_TEST_HOOKS', '1')
    monkeypatch.setenv('VOXELMILL_TEST_GEOMWORKER_CRASH', 'segv')
    box = m.Manifold.cube((4.0, 4.0, 2.0)).translate((0.0, -3.0, 0.0))
    isl, _ = _checkerboard()
    with pytest.raises(VoxelMillError) as error:
        subtract_truncations(manifold_triangles(box), isl, GRID, H)
    assert error.value.code == 'truncation_subtract_failed'
    assert error.value.details['reason'] == 'native_crash'


def test_budget_downsamples():
    runs = [run(k, [0, 20], [0, 20], [30, 40]) for k in range(6)]
    small = ResourceBudget(memory_gib=0.25)
    out = island_meshes([island(1, 'threshold', *runs)], GRID, H, budget=small, max_voxels=500)
    assert out.stats[0]['downsampled'] is True
    assert len(out['threshold']) > 0
    full = island_meshes([island(1, 'threshold', *runs)], GRID, H)
    assert full.stats[0]['downsampled'] is False
