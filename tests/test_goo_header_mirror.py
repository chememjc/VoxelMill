"""GOO header mirror bytes are independent of pixel mirroring.

The Mars 5 Ultra prints correctly from UNMIRRORED pixels with mirror_x=1,
mirror_y=0 in the header (hardware-verified 2026-11), so the profile must not
flip pixels and must still write those bytes.
"""
from pathlib import Path

import numpy as np
import pytest

from voxelmill.config import resolve_settings, validate_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.goo import GooReader, header_mirror_flags, slice_stl
from voxelmill.mesh import write_stl

ROOT = Path(__file__).resolve().parents[1]
MIRROR_X_OFFSET = 195318


def _settings(**printer):
    # The L's edges sit on pixel boundaries; the exact lattice keeps them off the sample points
    # (the phase of VM-144 is covered in test_raster_phase.py).
    base = {'build_mm': [3.2, 2.4, 10.0], 'pixels': [32, 24],
            'pixel_pitch_mm': [0.1, 0.1], 'edge_clearance_mm': 0.0, 'raster_phase_px': [0.0, 0.0]}
    base.update(printer)
    return resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'printer': base,
         'process': {'layer_height_mm': 0.1, 'bottom_layers': 1, 'transition_layers': 2,
                     'bottom_exposure_s': 8.0, 'normal_exposure_s': 2.0}})


def _box(lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float32)
    faces = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))
    return p[np.asarray(faces)]


def _l_shape_stl(path):
    """An L (tall bar on the left, foot to the right at the bottom): no mirror symmetry."""
    write_stl(path, np.concatenate([_box((-0.8, -0.8, 0.0), (0.0, 0.8, 0.5)),
                                    _box((0.0, -0.8, 0.0), (0.8, -0.4, 0.5))]))
    return path


def _expected_mask(settings):
    """The L rasterized at pixel centres, in plate orientation (row = +Y, col = +X)."""
    (w, h), (dx, dy) = settings['printer']['pixels'], settings['printer']['pixel_pitch_mm']
    x = -w * dx / 2 + (np.arange(w) + 0.5) * dx
    y = -h * dy / 2 + (np.arange(h) + 0.5) * dy
    xx, yy = np.meshgrid(x, y)
    bar = (xx > -0.8) & (xx < 0.0) & (yy > -0.8) & (yy < 0.8)
    foot = (xx > 0.0) & (xx < 0.8) & (yy > -0.8) & (yy < -0.4)
    return bar | foot


def _iou(a, b):
    return np.count_nonzero(a & b) / max(1, np.count_nonzero(a | b))


def _export(tmp_path, settings):
    source = _l_shape_stl(tmp_path / 'l.stl')
    out = tmp_path / 'l.goo'
    report = slice_stl(source, out, settings)
    assert report['written'], report
    return out, report


def test_mars5_ultra_writes_unmirrored_pixels_with_header_mirror_x(tmp_path):
    settings = _settings()
    assert settings['printer']['image_mirror_x'] is False
    assert settings['printer']['image_mirror_y'] is False
    assert settings['printer']['image_mirror_verified'] is True
    out, report = _export(tmp_path, settings)
    # The slice's own decode-verify compares pixels and must not see a mirror.
    assert report['verification']['decoded_pixels'] == 'pass'
    assert report['validation']['checks']['image_orientation'] == 'pass'
    codes = {d['code'] for d in report['validation']['diagnostics']}
    assert 'goo_orientation_unverified' not in codes

    raw = out.read_bytes()
    assert raw[MIRROR_X_OFFSET:MIRROR_X_OFFSET + 2] == b'\x01\x00'
    expected = _expected_mask(settings)
    with GooReader(out) as reader:
        assert (reader.header['mirror_x'], reader.header['mirror_y']) == (1, 0)
        layer = reader.decode(2) > 0
    assert _iou(layer, expected) > 0.95
    assert _iou(layer, expected[:, ::-1]) < 0.5
    # Readers must not flip these frames just because the header says mirror_x=1.
    from voxelmill.goo import verify_goo
    payload = verify_goo(out, settings)
    assert payload['report']['metrics']['goo']['unmirrored_for_analysis'] == {'x': False, 'y': False}


def test_profile_without_the_new_keys_keeps_pixel_and_header_coupling(tmp_path):
    settings = _settings(image_mirror_x=True, goo_header_mirror_x='auto',
                         goo_header_mirror_y='auto', name='Small test panel')
    assert header_mirror_flags(settings['printer']) == (1, 0)
    out, report = _export(tmp_path, settings)
    assert report['verification']['decoded_pixels'] == 'pass'
    raw = out.read_bytes()
    assert raw[MIRROR_X_OFFSET:MIRROR_X_OFFSET + 2] == b'\x01\x00'
    with GooReader(out) as reader:
        layer = reader.decode(2) > 0
    expected = _expected_mask(settings)
    assert _iou(layer, expected[:, ::-1]) > 0.95
    assert _iou(layer, expected) < 0.5
    # A settings dict from before the keys existed behaves the same way.
    legacy = {'image_mirror_x': False, 'image_mirror_y': True}
    assert header_mirror_flags(legacy) == (0, 1)


def test_header_mirror_can_be_forced_independently_of_the_pixels():
    printer = {'image_mirror_x': True, 'image_mirror_y': False,
               'goo_header_mirror_x': 'off', 'goo_header_mirror_y': 'on'}
    assert header_mirror_flags(printer) == (0, 1)


@pytest.mark.parametrize('value', [True, 1, 'yes', None])
def test_header_mirror_settings_are_validated(value):
    settings = _settings()
    settings['printer']['goo_header_mirror_x'] = value
    with pytest.raises(VoxelMillError, match='goo_header_mirror_x'):
        validate_settings(settings)
