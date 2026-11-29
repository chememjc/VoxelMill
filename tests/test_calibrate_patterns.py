"""Orientation glyph and anti-aliasing wedge calibration files."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from voxelmill.calibrate import antialias_wedge, mirror_glyph
from voxelmill.cli import main
from voxelmill.config import resolve_settings
from voxelmill.goo import GooReader

ROOT = Path(__file__).resolve().parents[1]


def mid_settings(**printer):
    base = {'build_mm': [80.0, 40.0, 50.0], 'pixels': [1600, 800],
            'pixel_pitch_mm': [0.05, 0.05], 'edge_clearance_mm': 1.0}
    base.update(printer)
    return resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'printer': base,
         'process': {'layer_height_mm': 0.1, 'bottom_layers': 1, 'transition_layers': 0,
                     'bottom_exposure_s': 8.0, 'normal_exposure_s': 2.0}})


def test_mirror_glyph_decodes_with_profile_header_flags(tmp_path):
    out = tmp_path / 'glyph.goo'
    report = mirror_glyph(mid_settings(), out)
    assert report['header_mirror'] == {'x': 1, 'y': 0}
    assert [p['dots'] for p in report['positions']] == [1, 2, 3, 4, 5]
    assert report['positions'][-1]['label'] == 'centre'
    text = out.with_suffix('.txt').read_text()
    assert 'mirror_x=1, mirror_y=0' in text and 'SatelLite' in text
    with GooReader(out) as reader:
        assert reader.header['mirror_x'] == 1 and reader.header['mirror_y'] == 0
        assert reader.header['layer_count'] == report['layers']
        top = reader.decode(reader.header['layer_count'] - 1)
        first = reader.decode(0)
    assert set(np.unique(top)) <= {0, 255}
    # The raised glyph removes area from the top layer relative to the tab-only first layer.
    assert 0 < np.count_nonzero(top) < np.count_nonzero(first)


def test_mirror_glyph_follows_header_flags_and_is_asymmetric(tmp_path):
    out = tmp_path / 'satellite.goo'
    settings = mid_settings(goo_header_mirror_x='off', goo_header_mirror_y='on')
    report = mirror_glyph(settings, out)
    assert report['header_mirror'] == {'x': 0, 'y': 1}
    with GooReader(out) as reader:
        assert (reader.header['mirror_x'], reader.header['mirror_y']) == (0, 1)
        top = reader.decode(reader.header['layer_count'] - 1) > 0
    # F and R carry no mirror symmetry in either axis.
    centre = report['positions'][-1]['center_mm']
    cx = int(round((centre[0] + 40.0) / 0.05))
    cy = int(round((centre[1] + 20.0) / 0.05))
    window = top[cy - 200:cy + 200, cx - 200:cx + 200]
    assert not np.array_equal(window, window[:, ::-1])
    assert not np.array_equal(window, window[::-1, :])


def test_image_mirror_flips_pixels_not_header(tmp_path):
    plain, flipped = tmp_path / 'a.goo', tmp_path / 'b.goo'
    mirror_glyph(mid_settings(), plain)
    mirror_glyph(mid_settings(image_mirror_x=True), flipped)
    with GooReader(plain) as a, GooReader(flipped) as b:
        assert a.header['mirror_x'] == b.header['mirror_x'] == 1
        assert np.array_equal(a.decode(a.header['layer_count'] - 1)[:, ::-1],
                              b.decode(b.header['layer_count'] - 1))


def test_antialias_wedge_zones_and_header(tmp_path):
    out = tmp_path / 'wedge.goo'
    report = antialias_wedge(mid_settings(), out)
    assert [z['level'] for z in report['zones']] == [1, 2, 4, 8]
    assert report['header_antialias_level'] == 8
    assert out.with_suffix('.txt').read_text().startswith('HOW TO READ THIS PRINT')
    with GooReader(out) as reader:
        header = reader.header
        assert header['anti_aliasing_level'] == 8 and header['grayscale_level'] == 1
        top = reader.decode(header['layer_count'] - 1)
    x0 = -40.0
    for zone in report['zones']:
        a = int((zone['x_mm'][0] - x0) / 0.05)
        b = int((zone['x_mm'][1] - x0) / 0.05)
        values = np.unique(top[:, a:b])
        if zone['level'] == 1:
            assert set(values) <= {0, 255}
        else:
            assert len(values) > 2, zone


def test_calibrate_cli_writes_glyph_and_text(tmp_path, capsys):
    out = tmp_path / 'g.goo'
    code = main(['calibrate', 'mirror-glyph', '-o', str(out),
                 '--printer', str(ROOT / 'profiles/mars5-ultra.ptr'),
                 '--set', 'printer.build_mm=[80,40,50]', '--set', 'printer.pixels=[1600,800]',
                 '--set', 'printer.pixel_pitch_mm=[0.05,0.05]',
                 '--set', 'process.layer_height_mm=0.1', '--set', 'process.bottom_layers=1',
                 '--set', 'process.transition_layers=0',
                 '--report', str(tmp_path / 'r.json')])
    assert code == 0
    assert out.is_file() and out.with_suffix('.txt').is_file()
