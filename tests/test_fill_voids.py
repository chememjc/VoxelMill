"""repair.fill_voids_max_mm3: small sealed voids filled solid in the sliced file."""
from __future__ import annotations

import hashlib

import numpy as np
import pytest

from voxelmill.config import DEFAULTS, MODEL_CLASS_OVERLAYS, fill_legacy_settings
from voxelmill.contracts import CancellationToken, Layer
from voxelmill.goo import GooReader, slice_stl, verify_goo
from voxelmill.mesh import write_stl
from voxelmill.raster import RasterGrid
from voxelmill.validation import VoidFill, analyze_layers

from test_plate_validation_profile import box, settings_for


def cavity(lo, hi):
    """A box with its faces turned inward: an empty cell inside a solid."""
    return box(lo, hi)[:, ::-1]


# Faces between pixel centres and slice planes: 3 x 3 x 3 and 10 x 10 x 10 voxels.
SMALL = ((-2.02, -0.12, 1.02), (-1.72, 0.18, 1.32))   # 0.027 mm3
LARGE = ((0.52, -0.48, 2.02), (1.52, 0.52, 3.02))     # 1 mm3


@pytest.fixture(scope='module')
def cube(tmp_path_factory):
    path = tmp_path_factory.mktemp('voids') / 'cube.stl'
    triangles = np.concatenate([box((-3, -3, 0), (3, 3, 6)), cavity(*SMALL), cavity(*LARGE)])
    write_stl(path, (triangles.astype(np.float32),), CancellationToken(), lambda *a: None)
    return path


def _slice(cube, tmp_path, name, **repair):
    settings = settings_for(repair=repair) if repair else settings_for()
    output = tmp_path / f'{name}.goo'
    report = slice_stl(cube, output, settings, allow_unresolved=True)
    assert report['written']
    return report, output, settings


def _lit(path):
    with GooReader(path) as reader:
        return sum(int(np.count_nonzero(reader.decode(i))) for i in range(len(reader.layers)))


def test_fill_is_off_by_default_and_not_in_any_class():
    assert DEFAULTS['repair']['fill_voids_max_mm3'] == 0.0
    assert all('repair.fill_voids_max_mm3' not in overlay
               for overlay in MODEL_CLASS_OVERLAYS.values())
    legacy = {'repair': {key: value for key, value in DEFAULTS['repair'].items()
                         if key != 'fill_voids_max_mm3'}}
    assert fill_legacy_settings(legacy)['repair']['fill_voids_max_mm3'] == 0.0


def test_the_small_void_is_filled_and_the_large_one_stays(cube, tmp_path):
    plain, plain_goo, _ = _slice(cube, tmp_path, 'plain')
    filled, filled_goo, settings = _slice(cube, tmp_path, 'filled', fill_voids_max_mm3=0.1)
    before = plain['validation']['metrics']['enclosed_voids']
    assert before['count'] == 2
    record = filled['validation']['metrics']['void_fill']
    assert record['status'] == 'applied'
    assert record['filled_count'] == 1
    assert record['filled_volume_mm3'] == pytest.approx(0.027)
    assert record['left_count'] == 1 and record['left_volume_mm3'] == pytest.approx(1.0)
    assert record['enclosed_voids_before']['count'] == 2
    x, y, z = record['filled'][0]['position_mm']
    assert SMALL[0][0] < x < SMALL[1][0] and SMALL[0][1] < y < SMALL[1][1]
    assert SMALL[0][2] < z < SMALL[1][2]
    # The written pixels are lit exactly where the void was.
    assert _lit(filled_goo) - _lit(plain_goo) == record['filled_pixels'] > 0
    # The report's own validation and a re-read of the written file agree:
    # only the large void is left.
    after = filled['validation']['metrics']['enclosed_voids']
    assert after['count'] == 1 and after['volume_mm3'] == pytest.approx(1.0, rel=0.05)
    reread = verify_goo(filled_goo, settings)['report']['metrics']['enclosed_voids']
    assert reread['count'] == 1 and reread['volume_mm3'] == pytest.approx(1.0, rel=0.05)
    assert any(d['code'] == 'voids_filled' and d['severity'] == 'warning'
               for d in filled['validation']['diagnostics'])


def test_zero_changes_nothing(cube, tmp_path, monkeypatch):
    import time
    fixed = time.localtime(0)
    monkeypatch.setattr(time, 'localtime', lambda *a: fixed)  # header file_create_time
    default, default_goo, _ = _slice(cube, tmp_path, 'default')
    zero, zero_goo, _ = _slice(cube, tmp_path, 'zero', fill_voids_max_mm3=0.0)
    below, below_goo, _ = _slice(cube, tmp_path, 'below', fill_voids_max_mm3=0.001)
    digest = hashlib.sha256(default_goo.read_bytes()).hexdigest()
    assert hashlib.sha256(zero_goo.read_bytes()).hexdigest() == digest
    # A limit under both voids runs the collector and still writes the same file.
    assert hashlib.sha256(below_goo.read_bytes()).hexdigest() == digest
    assert 'void_fill' not in default['validation']['metrics']
    assert 'void_fill' not in zero['validation']['metrics']
    assert below['validation']['metrics']['void_fill']['status'] == 'nothing_to_fill'
    assert below['validation']['metrics']['void_fill']['left_count'] == 2


def test_no_void_analysis_means_no_fill(cube, tmp_path):
    settings = settings_for(repair={'fill_voids_max_mm3': 0.1})
    report = slice_stl(cube, tmp_path / 'off.goo', settings, allow_unresolved=True,
                       track_voids=False)
    assert report['validation']['metrics']['void_fill']['status'] == 'not_run'


@pytest.mark.parametrize('native_runs', ['1', '0'])
def test_run_and_dense_layers_collect_the_same_runs(monkeypatch, native_runs):
    """A sealed 2 x 2 x 2 px cell, an open notch and a cell too big for the limit."""
    monkeypatch.setenv('VOXELMILL_NATIVE_RUNS', native_runs)
    settings = settings_for()
    grid = RasterGrid.for_bounds(np.array([[-2.0, -2.0, 0.0], [2.0, 2.0, 1.0]]), settings)
    layers = []
    for index in range(8):
        mask = np.ones((grid.height, grid.width), dtype=np.uint8)
        if 2 <= index <= 3:
            mask[5:7, 5:7] = 0          # sealed: 8 voxels
            mask[20:22, 0:3] = 0        # notch open to the side
        if 2 <= index <= 5:
            mask[10:20, 25:35] = 0      # sealed: 400 voxels
        layers.append(Layer(index, (index + 0.5) * 0.1, mask))
    voxel = 0.1 * 0.1 * 0.1
    fill = VoidFill(10 * voxel, grid)
    report = analyze_layers(layers, grid, settings, void_fill=fill, check_growth=False)
    record = report.metrics['void_fill']
    assert record['filled_count'] == 1 and record['filled_pixels'] == 8
    assert record['left_count'] == 1 and record['left_volume_mm3'] == pytest.approx(400 * voxel)
    assert sorted(fill.fill) == [2, 3]
    lit = fill.apply(2, layers[2].mask)
    assert lit[5:7, 5:7].all() and not lit[20:22, 0:3].any() and not lit[10:20, 25:35].any()
    assert fill.apply(4, layers[4].mask) is layers[4].mask
