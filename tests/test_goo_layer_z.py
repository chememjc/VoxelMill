"""GOO layer z is the top of the layer, as CHITUBOX writes it."""
import os
from pathlib import Path

import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.goo import (GooReader, GooWriter, layer_top_z, slice_stl, verify_goo,
                           z_convention)
from voxelmill.mesh import write_stl

ROOT = Path(__file__).resolve().parents[1]
# A CHITUBOX-written Mars 5 Ultra GOO, given by path; not shipped with the repo.
CHITUBOX_SAMPLE = Path(os.environ.get('VOXELMILL_CHITUBOX_GOO', '/nonexistent'))
PREVIEWS = {'small': np.zeros((116, 116, 3), np.uint8), 'big': np.zeros((290, 290, 3), np.uint8)}


def _settings(height):
    return resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'printer': {'build_mm': [3.2, 2.4, 10.0], 'pixels': [32, 24],
                     'pixel_pitch_mm': [0.1, 0.1], 'edge_clearance_mm': 0.0,
                     'name': 'Small test panel'},
         'process': {'layer_height_mm': height, 'bottom_layers': 1, 'transition_layers': 2,
                     'bottom_exposure_s': 8.0, 'normal_exposure_s': 2.0}})


def _cube(path, size):
    h = size / 2
    p = np.array([[-h, -h, 0], [h, -h, 0], [h, h, 0], [-h, h, 0],
                  [-h, -h, size], [h, -h, size], [h, h, size], [-h, h, size]], dtype=float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    write_stl(path, np.array([[p[a], p[b], p[c]] for a, b, c in faces]))


@pytest.mark.parametrize('height', [0.05, 0.03])
def test_exported_layers_use_top_of_layer_z(tmp_path, height):
    settings = _settings(height)
    source = tmp_path / 'cube.stl'
    _cube(source, 0.4)
    output = tmp_path / 'cube.goo'
    result = slice_stl(source, output, settings)
    assert result['verification']['layer_timing_motion'] == 'pass'
    with GooReader(output) as reader:
        for index in range(3):
            values = reader.layers[index].values
            assert values['position_z'] == pytest.approx((index + 1) * height, abs=1e-5)
            assert values['pause_position_z'] == values['position_z']
        assert z_convention(reader) == 'top'
    assert verify_goo(output, settings)['report']['metrics']['goo']['z_convention'] == 'top'


def test_old_mid_plane_file_still_reads_and_verifies(tmp_path):
    settings = _settings(0.1)
    path = tmp_path / 'old.goo'
    frame = np.zeros((24, 32), dtype=np.uint8)
    frame[3:9, 4:14] = 255
    with GooWriter(path, settings, 3, previews=PREVIEWS) as writer:
        for index in range(3):
            writer.add_layer(frame, (index + 0.5) * 0.1)
    with GooReader(path) as reader:
        assert z_convention(reader) == 'mid'
    payload = verify_goo(path, settings)
    assert payload['report']['metrics']['goo']['z_convention'] == 'mid'


def test_layer_top_z():
    assert layer_top_z(0, 0.05) == pytest.approx(0.05)
    assert layer_top_z(2, 0.05) == pytest.approx(0.15)


@pytest.mark.skipif(not CHITUBOX_SAMPLE.exists(), reason='CHITUBOX reference file not present')
def test_chitubox_reference_is_top_of_layer():
    with GooReader(CHITUBOX_SAMPLE) as reader:
        assert z_convention(reader) == 'top'
        for index in range(3):
            values = reader.layers[index].values
            assert values['position_z'] == pytest.approx((index + 1) * 0.05, abs=1e-5)
            assert values['pause_position_z'] == pytest.approx(values['position_z'], abs=1e-5)
