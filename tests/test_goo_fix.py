"""GOO motion mode, the CHITUBOX regression, the goo_motion check and goo-fix."""
from __future__ import annotations

import json
import os
import struct
from pathlib import Path

import numpy as np
import pytest

from voxelmill.cli import main
from voxelmill.config import resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.goo import (GooReader, GooWriter, goo_motion_check, header_from_settings,
                           layer_top_z, verify_goo)
from voxelmill.goo_fix import fix_goo

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / 'tests/data/chitubox_mars5_ultra_fields.json').read_text())
PER_LAYER_OFFSET, GRAYSCALE_OFFSET = 195445, 195474
BLANK_PREVIEWS = {'small': np.zeros((116, 116, 3), np.uint8), 'big': np.zeros((290, 290, 3), np.uint8)}


def small_settings(**printer):
    return resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'printer': {'build_mm': [3.2, 2.4, 10.0], 'pixels': [32, 24],
                     'pixel_pitch_mm': [0.1, 0.1], 'edge_clearance_mm': 0.0,
                     'name': 'Small test panel', 'image_mirror_verified': False, **printer},
         'process': {'layer_height_mm': 0.1, 'bottom_layers': 1, 'transition_layers': 2,
                     'bottom_exposure_s': 8.0, 'normal_exposure_s': 2.0}})


def write_goo(path, settings=None, layers=4):
    settings = settings or small_settings()
    rng = np.random.default_rng(3)
    with GooWriter(path, settings, layers, previews=BLANK_PREVIEWS) as writer:
        for index in range(layers):
            frame = np.zeros((24, 32), np.uint8)
            frame[2:10, 3:12] = 255
            frame[index + 2, 14:20] = rng.integers(1, 255)
            writer.add_layer(frame, layer_top_z(index, 0.1))
    return path


def make_old_style(path):
    """Rewrite a fresh file the way VoxelMill 0.6.4 and older wrote it."""
    write_goo(path)
    with GooReader(path) as reader:
        records = [(layer.offset, layer.values['position_z']) for layer in reader.layers]
    data = bytearray(path.read_bytes())
    data[PER_LAYER_OFFSET] = 1
    data[GRAYSCALE_OFFSET] = 0
    for header_offset, position in records:
        # lift = retract = 0.05 mm at 0.05 mm/min, the old placeholders
        for field in (30, 34, 46, 50):
            struct.pack_into('>f', data, header_offset + field, 0.05)
        struct.pack_into('>f', data, header_offset + 2, position - 0.05)
    for field in (195377, 195381, 195385, 195389, 195401, 195405, 195393, 195397):
        struct.pack_into('>f', data, field, 0.05)
    path.write_bytes(bytes(data))
    return path


def image_bytes(path):
    with GooReader(path) as reader:
        return [reader.blob(layer.index) for layer in reader.layers]


# ---- motion mode and the CHITUBOX regression --------------------------------

def test_default_and_profile_write_printer_motion_mode_and_grayscale_one():
    for settings in (resolve_settings(), resolve_settings(ROOT / 'profiles/mars5-ultra.ptr')):
        header = header_from_settings(settings, 3)
        assert header['per_layer_settings'] == 0
        assert header['grayscale_level'] == 1


def test_per_layer_mode_writes_one_when_the_motion_is_real():
    motion = {name: (3.0 if name.endswith('height') else 60.0)
              for name in ('bottom_lift_height', 'bottom_lift_speed', 'lift_height', 'lift_speed',
                           'bottom_retract_height', 'bottom_retract_speed', 'retract_height',
                           'retract_speed')}
    settings = small_settings(goo_motion_mode='per_layer', motion=motion)
    assert header_from_settings(settings, 3)['per_layer_settings'] == 1


@pytest.mark.parametrize('name,value', [('lift_height', 0.99), ('bottom_lift_height', 0.05),
                                        ('lift_speed', 9.9), ('bottom_lift_speed', 0.05),
                                        ('retract_speed', 5.0), ('bottom_retract_speed', 0.05)])
def test_per_layer_mode_refuses_motion_that_cannot_lift_the_plate(name, value):
    motion = {key: (3.0 if key.endswith('height') else 60.0)
              for key in ('bottom_lift_height', 'bottom_lift_speed', 'lift_height', 'lift_speed',
                          'bottom_retract_height', 'bottom_retract_speed', 'retract_height',
                          'retract_speed')}
    motion[name] = value
    if name.endswith('lift_height'):
        motion[name.replace('lift', 'retract')] = value
    settings = small_settings(goo_motion_mode='per_layer', motion=motion)
    with pytest.raises(VoxelMillError) as error:
        header_from_settings(settings, 3)
    assert error.value.code == 'goo_motion' and name in str(error.value)


def test_per_layer_mode_refuses_the_placeholder_motion_of_the_profile():
    with pytest.raises(VoxelMillError, match='plate|lift'):
        header_from_settings(small_settings(goo_motion_mode='per_layer'), 3)


def test_invalid_motion_mode_and_curve_are_rejected():
    for printer in ({'goo_motion_mode': 'both'}, {'transition_curve': 'cubic'}):
        with pytest.raises(VoxelMillError):
            small_settings(**printer)


def test_mars5_ultra_output_matches_the_chitubox_reference_fields(tmp_path):
    process = FIXTURE['process']
    settings = resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'process': {**process, 'bottom_rest_after_exposure_s': 0.5, 'normal_rest_after_exposure_s': 0.5,
                     'bottom_settle_before_exposure_s': 0.5, 'normal_settle_before_exposure_s': 0.5,
                     'bottom_wait_after_lift_s': 0.0, 'normal_wait_after_lift_s': 0.0}})
    path = tmp_path / 'mars.goo'
    blank = np.zeros((4320, 8520), np.uint8)
    with GooWriter(path, settings, 13, previews=BLANK_PREVIEWS) as writer:
        for index in range(13):
            writer.add_layer(blank, layer_top_z(index, process['layer_height_mm']))
    with GooReader(path) as reader:
        for name, expected in FIXTURE['header'].items():
            if name == 'machine_name':
                # CHITUBOX writes the vendor in capitals; VoxelMill writes the profile name.
                assert reader.header[name].lower() == expected.lower()
            elif isinstance(expected, float):
                assert reader.header[name] == pytest.approx(expected, rel=1e-6), name
            else:
                assert reader.header[name] == expected, name
        for key, expected in FIXTURE['layers'].items():
            values = reader.layers[int(key)].values
            for name, wanted in expected.items():
                assert values[name] == pytest.approx(wanted, rel=1e-6, abs=1e-6), (key, name)


# ---- the goo_motion check ----------------------------------------------------

def test_a_current_file_passes_the_goo_motion_check(tmp_path):
    path = write_goo(tmp_path / 'new.goo')
    with GooReader(path) as reader:
        assert goo_motion_check(reader.header, reader.layers) == ('pass', [])


def test_an_old_style_file_fails_the_goo_motion_check_and_names_goo_fix(tmp_path):
    path = make_old_style(tmp_path / 'old.goo')
    with GooReader(path) as reader:
        status, diagnostics = goo_motion_check(reader.header, reader.layers)
    assert status == 'fail'
    assert diagnostics[0].severity == 'error' and diagnostics[0].code == 'goo_motion'
    assert 'goo-fix' in diagnostics[0].message and 'not lift' in diagnostics[0].message
    payload = verify_goo(path, small_settings())
    assert payload['report']['checks']['goo_motion'] == 'fail'
    assert payload['report']['passed'] is False


def test_verify_passes_the_motion_check_on_a_fixed_file(tmp_path):
    fixed = tmp_path / 'fixed.goo'
    fix_goo(make_old_style(tmp_path / 'old.goo'), fixed)
    payload = verify_goo(fixed, small_settings())
    assert payload['report']['checks']['goo_motion'] == 'pass'


def test_good_per_layer_motion_passes_and_grayscale_zero_warns(tmp_path):
    path = make_old_style(tmp_path / 'old.goo')
    with GooReader(path) as reader:
        header, layers = dict(reader.header), reader.layers
    header['per_layer_settings'] = 0
    status, diagnostics = goo_motion_check(header, layers)
    assert status == 'warn' and diagnostics[0].severity == 'warning'
    header['grayscale_level'] = 1
    assert goo_motion_check(header, layers)[0] == 'pass'


# ---- goo-fix -----------------------------------------------------------------

def test_goo_fix_patches_only_the_four_fields_and_leaves_images_alone(tmp_path):
    old = make_old_style(tmp_path / 'old.goo')
    out = tmp_path / 'fixed.goo'
    report = fix_goo(old, out)
    assert report['patched_layer_records'] == 4
    before, after = old.read_bytes(), out.read_bytes()
    assert len(before) == len(after)
    with GooReader(old) as a, GooReader(out) as b:
        assert b.header['per_layer_settings'] == 0 and b.header['grayscale_level'] == 1
        assert a.header['per_layer_settings'] == 1 and a.header['grayscale_level'] == 0
        for layer_a, layer_b in zip(a.layers, b.layers):
            assert layer_b.values['pause_position_z'] == layer_b.values['position_z']
            assert layer_a.values['pause_position_z'] != layer_a.values['position_z']
            assert {k: v for k, v in layer_a.values.items() if k != 'pause_position_z'} == \
                   {k: v for k, v in layer_b.values.items() if k != 'pause_position_z'}
    assert image_bytes(old) == image_bytes(out)
    differing = {i for i, (x, y) in enumerate(zip(before, after)) if x != y}
    allowed = {PER_LAYER_OFFSET, GRAYSCALE_OFFSET}
    with GooReader(old) as reader:
        for layer in reader.layers:
            allowed.update(range(layer.offset + 2, layer.offset + 6))
    assert differing <= allowed
    assert verify_goo(out, small_settings())['report']['checks']['goo_motion'] == 'pass'
    # the input is untouched
    assert before == old.read_bytes()


def test_goo_fix_refuses_the_input_itself_and_a_hard_link_to_it(tmp_path):
    old = make_old_style(tmp_path / 'old.goo')
    digest = old.read_bytes()
    link = tmp_path / 'link.goo'
    os.link(old, link)
    for target in (old, link):
        for force in (False, True):
            with pytest.raises(VoxelMillError, match='hard link|input'):
                fix_goo(old, target, force=force)
    assert old.read_bytes() == digest and link.read_bytes() == digest
    assert not [p for p in tmp_path.iterdir() if p.name.startswith('.')]


def test_goo_fix_refuses_an_existing_output_without_force(tmp_path):
    old = make_old_style(tmp_path / 'old.goo')
    out = tmp_path / 'out.goo'
    out.write_bytes(b'keep me')
    with pytest.raises(VoxelMillError, match='--force'):
        fix_goo(old, out)
    assert out.read_bytes() == b'keep me'
    fix_goo(old, out, force=True)
    assert GooReader(out).header['per_layer_settings'] == 0


def test_goo_fix_force_replaces_a_hard_linked_output_without_touching_the_other_name(tmp_path):
    old = make_old_style(tmp_path / 'old.goo')
    other = write_goo(tmp_path / 'other.goo')
    out = tmp_path / 'out.goo'
    os.link(other, out)
    digest = other.read_bytes()
    fix_goo(old, out, force=True)
    assert other.read_bytes() == digest
    assert GooReader(out).header['per_layer_settings'] == 0


def test_goo_fix_rejects_a_truncated_input_and_leaves_no_output(tmp_path):
    old = make_old_style(tmp_path / 'old.goo')
    bad = tmp_path / 'bad.goo'
    bad.write_bytes(old.read_bytes()[:-50])
    out = tmp_path / 'out.goo'
    with pytest.raises(VoxelMillError):
        fix_goo(bad, out)
    assert not out.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith('.')]


def test_goo_fix_cli_prints_the_table_and_exit_codes(tmp_path, capsys):
    old = make_old_style(tmp_path / 'old.goo')
    out = tmp_path / 'fixed.goo'
    assert main(['goo-fix', str(old), '-o', str(out)]) == 0
    text = capsys.readouterr().out
    assert 'per_layer_settings' in text and 'grayscale_level' in text
    assert 'patched layer records: 4 of 4' in text
    assert main(['goo-fix', str(old), '-o', str(out)]) == 3
    assert main(['goo-fix', str(old), '-o', str(old), '--force']) == 3


def test_goo_diff_script_reports_only_the_patched_fields(tmp_path, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location('goo_diff', ROOT / 'scripts/goo_diff.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    old = make_old_style(tmp_path / 'old.goo')
    out = tmp_path / 'fixed.goo'
    fix_goo(old, out)
    assert module.main([str(old), str(out), '--images']) == 1
    text = capsys.readouterr().out
    assert 'per_layer_settings: A 1  B 0' in text and 'grayscale_level: A 0  B 1' in text
    assert 'pause_position_z: 4 of 4 layers differ' in text
    assert 'blob bytes differ in 0 of 4' in text and 'below 1.0' in text
    assert 'unparsed header bytes differing: 0' in text
    assert module.main([str(old), str(old)]) == 0
