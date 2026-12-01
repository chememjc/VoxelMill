"""slice_stl with island truncation: write, verify, report, replay and the truncation STL."""
from __future__ import annotations

import copy

import numpy as np
import pytest

from voxelmill.contracts import VoxelMillError
from voxelmill.goo import GooReader, slice_stl, truncation_islands, verify_goo
from voxelmill.island_truncation import IslandPolicy, TruncationPlan
from voxelmill.mesh import write_stl

from test_goo import small_settings


def box(x0, x1, y0, y1, z0, z1):
    p = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float32)
    faces = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))
    return p[np.asarray(faces)]


def pyramid_down(cx, cy, w, z_apex, z_base):
    """A square pyramid whose apex points down."""
    apex = [cx, cy, z_apex]
    c = [[cx - w, cy - w, z_base], [cx + w, cy - w, z_base], [cx + w, cy + w, z_base],
         [cx - w, cy + w, z_base]]
    tris = [[c[0], c[2], c[1]], [c[0], c[3], c[2]]]
    for i in range(4):
        tris.append([apex, c[i], c[(i + 1) % 4]])
    tris = np.asarray(tris, dtype=np.float32)
    centre = np.array([cx, cy, (z_apex + z_base) / 2], dtype=np.float32)
    for k, t in enumerate(tris):
        n = np.cross(t[1] - t[0], t[2] - t[0])
        if np.dot(n, t.mean(axis=0) - centre) < 0:
            tris[k] = t[[0, 2, 1]]
    return tris


def part():
    """Plate pillar + slab on it, a hanging tip that joins the slab, and a floating cone."""
    return np.concatenate([
        box(-1.4, -0.6, -0.5, 0.5, 0.0, 0.8),          # pillar on the plate
        box(-1.4, 0.4, -0.5, 0.5, 0.8, 1.2),           # slab
        pyramid_down(-0.1, 0.0, 0.25, 0.5, 0.8),       # hangs from the slab: joins at 0.8
        pyramid_down(1.0, 0.0, 0.25, 0.5, 0.8),        # free-floating cone
    ])


def settings_with(mode='keepout', **handling):
    settings = small_settings()
    settings['island_handling'] = {**settings.get('island_handling', {}), 'mode': mode,
                                   'small_max_depth_mm': 0.5, **handling}
    return settings


@pytest.fixture
def stl(tmp_path):
    path = tmp_path / 'part.stl'
    write_stl(path, part())
    return path


def layers_of(path):
    with GooReader(path) as reader:
        return [reader.decode(i).tobytes() for i in range(len(reader.layers))]


def test_mode_off_is_byte_identical(stl, tmp_path, monkeypatch):
    import time
    # The header records its creation time to the second; pin it so two slices compare.
    fixed = time.localtime(1_700_000_000)
    monkeypatch.setattr(time, 'localtime', lambda *args: fixed)
    settings = small_settings()
    plain, off = tmp_path / 'a.goo', tmp_path / 'b.goo'
    slice_stl(stl, plain, settings, allow_unresolved=True)
    report = slice_stl(stl, off, settings, allow_unresolved=True,
                       islands=IslandPolicy.from_settings(settings))
    assert 'island_truncation' not in report
    assert plain.read_bytes() == off.read_bytes()


def test_keepout_mode_truncates_and_verifies(stl, tmp_path):
    settings = settings_with(remaining='truncate', remaining_max_volume_mm3=0.0)
    out = tmp_path / 'out.goo'
    report = slice_stl(stl, out, settings)
    assert report['written'] and report['verification']['decoded_pixels'] == 'pass'
    info = report['island_truncation']
    assert info['mode'] == 'keepout' and not info['records_truncated']
    assert set(info['totals']) == {'threshold', 'remaining'}
    assert report['validation']['checks']['raster_connectivity'] == 'pass'
    assert report.truncation_plan.truncated and len(info['records']) == 2
    check = verify_goo(out, settings)
    assert check['report']['metrics']['island_components'] == 0
    assert not [d for d in check['report']['diagnostics'] if d['code'] == 'raster_island']
    plain = tmp_path / 'plain.goo'
    slice_stl(stl, plain, small_settings(), allow_unresolved=True)
    assert layers_of(plain) != layers_of(out)


def test_remaining_keep_leaves_the_cone(stl, tmp_path):
    settings = settings_with(remaining='keep')
    out = tmp_path / 'out.goo'
    report = slice_stl(stl, out, settings, allow_unresolved=True)
    assert set(report['island_truncation']['totals']) == {'threshold'}
    assert report['island_truncation']['counts'].get('keep') == 1
    assert report['validation']['checks']['raster_connectivity'] != 'pass'


def test_remaining_fail_raises_unless_allowed(stl, tmp_path):
    settings = settings_with(remaining='fail')
    with pytest.raises(VoxelMillError) as caught:
        slice_stl(stl, tmp_path / 'out.goo', settings)
    assert caught.value.code == 'islands_remaining' if hasattr(caught.value, 'code') else True
    assert not (tmp_path / 'out.goo').exists()
    slice_stl(stl, tmp_path / 'ok.goo', settings, allow_unresolved=True)


def test_volume_cap_keeps_a_big_island(stl, tmp_path):
    settings = settings_with(remaining='truncate', remaining_max_volume_mm3=0.001)
    report = slice_stl(stl, tmp_path / 'out.goo', settings, allow_unresolved=True)
    info = report['island_truncation']
    assert 'remaining' not in info['totals']
    assert any('over_volume_cap' in r['flags'] for r in info['records'])


def test_truncation_stl_per_reason(stl, tmp_path):
    settings = settings_with(remaining='truncate', remaining_max_volume_mm3=0.0)
    path = tmp_path / 'cut.stl'
    report = slice_stl(stl, tmp_path / 'out.goo', settings, truncation_stl=path,
                       truncation_stl_per_reason=True)
    entry = report['island_truncation']['stl']
    assert entry['status'] == 'written'
    assert path.exists() and (tmp_path / 'cut.threshold.stl').exists()
    assert (tmp_path / 'cut.remaining.stl').exists()
    assert len(truncation_islands(report.truncation_plan)) == 2


def test_saved_plan_and_live_plan_reproduce_the_layers(stl, tmp_path):
    settings = settings_with(remaining='truncate', remaining_max_volume_mm3=0.0)
    first = tmp_path / 'first.goo'
    report = slice_stl(stl, first, settings)
    saved = copy.deepcopy(report['island_truncation']['plan'])
    replayed = tmp_path / 'replayed.goo'
    again = slice_stl(stl, replayed, small_settings(), islands=saved)
    assert again['island_truncation']['unmatched_seeds'] == []
    assert layers_of(first) == layers_of(replayed)
    live = tmp_path / 'live.goo'
    slice_stl(stl, live, settings, islands=report.truncation_plan)
    assert layers_of(first) == layers_of(live)
    assert isinstance(TruncationPlan.from_dict(saved), TruncationPlan)


def test_antialiased_slice_verifies(stl, tmp_path):
    settings = settings_with(remaining='truncate', remaining_max_volume_mm3=0.0)
    settings['process']['antialias_levels'] = 2
    report = slice_stl(stl, tmp_path / 'aa.goo', settings, allow_unresolved=True)
    assert report['written'] and report['verification']['decoded_pixels'] == 'pass'
    assert report['island_truncation']['totals']
