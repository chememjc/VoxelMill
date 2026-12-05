"""STEP import via FreeCAD headless tessellation (N5)."""
from __future__ import annotations

import json
from pathlib import Path
import os
import shutil
import warnings

import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.importers import (
    FreeCADVersionWarning, apply_step_weld, find_freecad, format_freecad_version,
    freecad_command, freecad_version_warnings, interpret_freecad_path,
    parse_freecad_version, resolve_freecad, run_freecad_helper, step_geometry_warnings,
    tessellate_step, write_box_step,
)
from voxelmill.mesh import open_stl, inspect_mesh, write_stl


def _freecad_or_skip():
    """Skip when FreeCAD is not configured (CI without VOXELMILL_FREECAD/PATH)."""
    try:
        return resolve_freecad()
    except VoxelMillError as exc:
        pytest.skip(str(exc))


def _settings(**repair):
    overrides = {'repair': repair} if repair else None
    return resolve_settings(None, None, overrides)


def test_resolve_freecad_finds_engine():
    engine = _freecad_or_skip()
    assert engine.is_file()
    assert 'FreeCAD' in engine.name or 'freecad' in engine.name.lower()


def test_find_freecad_returns_none_when_unavailable(monkeypatch, tmp_path):
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)
    monkeypatch.setattr('voxelmill.importers._repo_root', lambda: tmp_path / 'repo')
    (tmp_path / 'repo').mkdir()
    monkeypatch.chdir(tmp_path)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    assert find_freecad() is None
    assert find_freecad(preferred='') is None
    assert find_freecad(preferred=str(tmp_path / 'missing')) is None


def test_find_freecad_uses_preferred(monkeypatch, tmp_path):
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)
    monkeypatch.setattr('voxelmill.importers._repo_root', lambda: tmp_path / 'repo')
    (tmp_path / 'repo').mkdir()
    monkeypatch.chdir(tmp_path)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    exe = tmp_path / 'FreeCAD.AppImage'
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    assert find_freecad(preferred=str(exe)) == exe
    assert resolve_freecad(preferred=str(exe)) == exe


def _fake_app_bundle(root, name='FreeCAD.app', binary='FreeCADCmd'):
    bundle = root / name
    exe = bundle / 'Contents' / 'MacOS' / binary
    exe.parent.mkdir(parents=True)
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    return bundle, exe


def test_interpret_freecad_path_resolves_macos_app_bundle(tmp_path):
    bundle, cmd = _fake_app_bundle(tmp_path)
    # The .app is a directory; the inner FreeCADCmd is what subprocess can exec.
    assert bundle.is_dir()
    assert not bundle.is_file()
    assert interpret_freecad_path(bundle) == cmd
    assert interpret_freecad_path(str(bundle)) == cmd
    assert interpret_freecad_path(cmd) == cmd


def test_interpret_freecad_path_prefers_freecadcmd_inside_bundle(tmp_path):
    bundle, cmd = _fake_app_bundle(tmp_path, binary='FreeCADCmd')
    gui = bundle / 'Contents' / 'MacOS' / 'FreeCAD'
    gui.write_text('#!/bin/sh\n')
    gui.chmod(0o755)
    assert interpret_freecad_path(bundle) == cmd


def test_interpret_freecad_path_falls_back_to_freecad_gui_binary(tmp_path):
    bundle, gui = _fake_app_bundle(tmp_path, binary='FreeCAD')
    assert interpret_freecad_path(bundle) == gui


def test_interpret_freecad_path_resolves_windows_install_dir(tmp_path):
    install = tmp_path / 'FreeCAD 1.0'
    exe = install / 'bin' / 'FreeCADCmd.exe'
    exe.parent.mkdir(parents=True)
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    assert interpret_freecad_path(install) == exe
    assert interpret_freecad_path(exe) == exe


def test_interpret_freecad_path_rejects_empty_bundle(tmp_path):
    empty = tmp_path / 'FreeCAD.app'
    empty.mkdir()
    assert interpret_freecad_path(empty) is None
    assert interpret_freecad_path(tmp_path / 'missing.app') is None
    assert interpret_freecad_path('') is None
    assert interpret_freecad_path(None) is None


def test_find_freecad_accepts_app_bundle_as_preferred(monkeypatch, tmp_path):
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)
    monkeypatch.setattr('voxelmill.importers._repo_root', lambda: tmp_path / 'repo')
    (tmp_path / 'repo').mkdir()
    monkeypatch.chdir(tmp_path)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    bundle, cmd = _fake_app_bundle(tmp_path)
    assert find_freecad(preferred=str(bundle)) == cmd
    assert resolve_freecad(preferred=str(bundle)) == cmd
    monkeypatch.setenv('VOXELMILL_FREECAD', str(bundle))
    assert find_freecad() == cmd


def test_tessellate_box_step(tmp_path):
    engine = _freecad_or_skip()
    step = tmp_path / 'box.step'
    stl = tmp_path / 'box.stl'
    write_box_step(step, (10.0, 20.0, 30.0))
    assert step.is_file() and step.stat().st_size > 0

    report = tessellate_step(step, _settings(), stl)
    assert report['engine'] == str(engine)
    assert report['freecad_version_string'] is not None
    assert report['warnings'] == []
    # Default is auto: half the smaller pixel pitch of the default printer.
    pitch = min(_settings()['printer']['pixel_pitch_mm'])
    assert report['linear_deflection_mm'] == pytest.approx(0.5 * pitch)
    assert report['linear_deflection_source'] == 'auto'
    assert report['pixel_pitch_mm'] == pytest.approx(pitch)
    assert report['angular_deflection_deg'] == pytest.approx(15.0)
    assert report['triangle_count'] == 12
    assert report['bounds'][0] == pytest.approx([0.0, 0.0, 0.0])
    assert report['bounds'][1] == pytest.approx([10.0, 20.0, 30.0])
    assert isinstance(report['freecad_version'], list)
    assert stl.is_file()

    with open_stl(stl) as mesh:
        inventory = inspect_mesh(mesh)
    assert inventory['triangle_count'] == 12
    assert inventory['boundary_edges'] == 0


def test_tessellate_respects_linear_deflection_override(tmp_path):
    _freecad_or_skip()
    step = tmp_path / 'box.step'
    stl = tmp_path / 'box.stl'
    write_box_step(step, (10.0, 20.0, 30.0))
    report = tessellate_step(step, _settings(step_linear_deflection_mm=0.05), stl)
    assert report['linear_deflection_mm'] == pytest.approx(0.05)
    assert report['linear_deflection_source'] == 'explicit'
    assert report['triangle_count'] >= 12


def test_tessellate_rejects_missing_and_wrong_suffix(tmp_path):
    _freecad_or_skip()
    settings = _settings()
    with pytest.raises(VoxelMillError, match='not found') as missing:
        tessellate_step(tmp_path / 'absent.step', settings, tmp_path / 'out.stl')
    assert missing.value.code == 'step_import'
    stl = tmp_path / 'cube.stl'
    stl.write_bytes(b'not-a-step')
    with pytest.raises(VoxelMillError, match='expects a .step') as bad:
        tessellate_step(stl, settings, tmp_path / 'out.stl')
    assert bad.value.code == 'step_import'


def test_cli_import_step(tmp_path):
    _freecad_or_skip()
    from voxelmill.cli import main

    step = tmp_path / 'box.stp'
    stl = tmp_path / 'out.stl'
    report_path = tmp_path / 'report.json'
    write_box_step(step, (5.0, 5.0, 5.0))
    code = main(['import-step', str(step), '--output', str(stl), '--report', str(report_path)])
    assert code == 0
    payload = json.loads(report_path.read_text())
    assert payload['command'] == 'import-step'
    assert payload['triangle_count'] == 12
    assert payload['weld_tolerance_mm'] == 0.0
    assert Path(payload['output']) == stl.resolve()
    assert stl.is_file()


def test_apply_step_weld_merges_near_duplicates(tmp_path):
    a = [0.0, 0.0, 0.0]
    b = [1.0, 0.0, 0.0]
    c = [0.0, 1.0, 0.0]
    b2 = [1.0 + 1e-6, 0.0, 0.0]
    d = [1.0, 1.0, 0.0]
    tris = np.array([[a, b, c], [b2, d, c]], dtype=np.float64)
    stl = tmp_path / 'near.stl'
    write_stl(stl, tris.astype(np.float32))
    with open_stl(stl) as mesh:
        before = inspect_mesh(mesh, self_intersections=False)
    assert before['unique_vertices'] == 5
    assert before['boundary_edges'] > 0

    report = apply_step_weld(stl, 1e-5)
    assert report['rewrote'] is True
    assert report['unique_vertices'] == 4
    with open_stl(stl) as mesh:
        after = inspect_mesh(mesh, self_intersections=False)
    assert after['unique_vertices'] == 4


def test_tessellate_applies_weld_tolerance_setting(tmp_path, monkeypatch):
    step = tmp_path / 'box.step'
    step.write_text('ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n')
    stl = tmp_path / 'box.stl'
    a = [0.0, 0.0, 0.0]
    b = [1.0, 0.0, 0.0]
    c = [0.0, 1.0, 0.0]
    b2 = [1.0 + 1e-6, 0.0, 0.0]
    d = [1.0, 1.0, 0.0]
    tris = np.array([[a, b, c], [b2, d, c]], dtype=np.float64)

    def fake_helper(argv, *, cancel=None, timeout_s=600.0, preferred=None):
        write_stl(Path(argv[1]), tris.astype(np.float32))
        return {
            'mode': 'tessellate',
            'engine': '/fake/FreeCAD.AppImage',
            'freecad_version': ['26', '3', '0'],
            'linear_deflection_mm': float(argv[2]),
            'angular_deflection_deg': float(argv[3]),
            'triangle_count': 2,
            'bounds': [[0.0, 0.0, 0.0], [1.0, 1.0, 0.0]],
        }

    monkeypatch.setattr('voxelmill.importers.run_freecad_helper', fake_helper)
    report = tessellate_step(step, _settings(weld_tolerance_mm=1e-5), stl)
    assert report['weld_tolerance_mm'] == pytest.approx(1e-5)
    assert report['triangle_count'] == 2
    with open_stl(stl) as mesh:
        inventory = inspect_mesh(mesh, self_intersections=False)
    assert inventory['unique_vertices'] == 4


def test_interpret_freecad_path_keeps_symlinks(tmp_path):
    real = tmp_path / 'FreeCAD_26.3-Linux-x86_64.AppImage'
    real.write_text('#!/bin/sh\n')
    real.chmod(0o755)
    link = tmp_path / 'FreeCAD.AppImage'
    link.symlink_to(real.name)
    assert interpret_freecad_path(link) == link
    assert interpret_freecad_path(str(link)) == link


def test_interpret_freecad_path_prefers_cmd_sibling_of_gui_binary(tmp_path):
    bundle, cmd = _fake_app_bundle(tmp_path)
    gui = bundle / 'Contents' / 'MacOS' / 'FreeCAD'
    gui.write_text('#!/bin/sh\n')
    gui.chmod(0o755)
    assert interpret_freecad_path(gui) == cmd
    win = tmp_path / 'FreeCAD 26.3' / 'bin'
    win.mkdir(parents=True)
    for name in ('FreeCAD.exe', 'FreeCADCmd.exe'):
        (win / name).write_text('x')
        (win / name).chmod(0o755)
    assert interpret_freecad_path(win / 'FreeCAD.exe') == win / 'FreeCADCmd.exe'


def test_freecad_command_uses_bundled_freecadcmd_for_appimages(tmp_path):
    assert freecad_command('/x/FreeCAD.AppImage') == ['/x/FreeCAD.AppImage', 'freecadcmd']
    assert freecad_command('/x/FreeCAD_26.3-Linux-x86_64.appimage')[1:] == ['freecadcmd']
    assert freecad_command('/usr/bin/freecadcmd') == ['/usr/bin/freecadcmd']
    assert freecad_command('/x/FreeCAD.app/Contents/MacOS/FreeCADCmd') == [
        '/x/FreeCAD.app/Contents/MacOS/FreeCADCmd']
    assert freecad_command('C:/FreeCAD/bin/FreeCADCmd.exe') == ['C:/FreeCAD/bin/FreeCADCmd.exe']


def test_parse_freecad_version_compares_year_numbering():
    assert parse_freecad_version(['26', '3', '0', '20261203 (Git shallow)']) == (26, 3, 0)
    assert parse_freecad_version(['1', '1', '3', '']) == (1, 1, 3)
    assert parse_freecad_version(['1', '1']) == (1, 1)
    assert parse_freecad_version(['26', '3rc1', '0']) == (26, 3, 0)
    for bad in (None, [], ['26'], ['x', 'y'], '26.3', 26):
        assert parse_freecad_version(bad) is None
    assert format_freecad_version((26, 3, 0)) == '26.3.0'
    assert format_freecad_version(None) is None


def test_freecad_version_warnings():
    assert freecad_version_warnings(['26', '3', '0']) == []
    assert freecad_version_warnings(['26', '4', '1']) == []
    assert freecad_version_warnings(['27', '0', '0']) == []
    old = freecad_version_warnings(['1', '1', '3'])
    assert [w['code'] for w in old] == ['freecad_version_old']
    assert '1.1.3' in old[0]['message'] and '26.3' in old[0]['message']
    assert [w['code'] for w in freecad_version_warnings(['26', '2', '9'])] == ['freecad_version_old']
    for raw in (None, ['junk'], []):
        assert [w['code'] for w in freecad_version_warnings(raw)] == ['freecad_version_unknown']


def _fake_helper_report(version):
    def fake_helper(argv, *, cancel=None, timeout_s=600.0, preferred=None):
        a, b, c = [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
        write_stl(Path(argv[1]), np.array([[a, b, c]], dtype=np.float32))
        return {'mode': 'tessellate', 'engine': '/fake/FreeCAD.AppImage',
                'freecad_version': version, 'linear_deflection_mm': 0.1,
                'angular_deflection_deg': 15.0, 'triangle_count': 1,
                'bounds': [[0.0, 0.0, 0.0], [1.0, 1.0, 0.0]]}
    return fake_helper


@pytest.mark.parametrize('version,code', [
    (['1', '1', '3', 'x'], 'freecad_version_old'),
    (None, 'freecad_version_unknown'),
])
def test_tessellate_warns_for_old_or_unknown_freecad(tmp_path, monkeypatch, version, code):
    step = tmp_path / 'a.step'
    step.write_text('x')
    monkeypatch.setattr('voxelmill.importers.run_freecad_helper', _fake_helper_report(version))
    with pytest.warns(FreeCADVersionWarning):
        report = tessellate_step(step, _settings(), tmp_path / 'a.stl')
    assert [w['code'] for w in report['warnings']] == [code]
    assert (tmp_path / 'a.stl').is_file()   # a warning, never a refusal


def test_tessellate_current_freecad_has_no_warning(tmp_path, monkeypatch):
    step = tmp_path / 'a.step'
    step.write_text('x')
    monkeypatch.setattr('voxelmill.importers.run_freecad_helper',
                        _fake_helper_report(['26', '3', '0', 'd']))
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        report = tessellate_step(step, _settings(), tmp_path / 'a.stl')
    assert report['warnings'] == []
    assert report['freecad_version_string'] == '26.3.0'


def _spy_popen(monkeypatch, tmp_path, name):
    exe = tmp_path / name
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    seen = {}

    class Boom(OSError):
        pass

    def popen(cmd, **kwargs):
        seen['cmd'] = cmd
        seen['env'] = kwargs['env']
        raise Boom('stop')

    monkeypatch.setattr('voxelmill.importers.subprocess.Popen', popen)
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.delenv('FREECAD_QT_QPA_PLATFORM', raising=False)
    with pytest.raises(VoxelMillError, match='failed to launch'):
        run_freecad_helper(['a', 'b'], preferred=str(exe))
    return exe, seen


def test_helper_launches_appimage_with_freecadcmd_and_freecad_qpa(monkeypatch, tmp_path):
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    exe, seen = _spy_popen(monkeypatch, tmp_path, 'FreeCAD.AppImage')
    assert seen['cmd'][:3] == [str(exe), 'freecadcmd', '-c']
    assert seen['env']['FREECAD_QT_QPA_PLATFORM'] == 'offscreen'
    assert 'QT_QPA_PLATFORM' not in seen['env']


def test_helper_launches_plain_binary_directly_with_qt_qpa(monkeypatch, tmp_path):
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    exe, seen = _spy_popen(monkeypatch, tmp_path, 'freecadcmd')
    assert seen['cmd'][:2] == [str(exe), '-c']
    assert seen['env']['QT_QPA_PLATFORM'] == 'offscreen'


def test_real_freecad_stderr_has_no_qpa_warning(tmp_path, monkeypatch):
    engine = _freecad_or_skip()
    import subprocess
    from voxelmill.importers import helper_script
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')   # as under the test runner
    env = os.environ.copy()
    env['FC_SCRIPT_ARGS'] = '\x1f'.join(['box', str(tmp_path / 'c.step')]) + '\x1f'
    if engine.name.lower().endswith('.appimage'):
        env.pop('QT_QPA_PLATFORM', None)
        env['FREECAD_QT_QPA_PLATFORM'] = 'offscreen'
    proc = subprocess.run([*freecad_command(engine), '-c', str(helper_script())], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0
    assert 'has no effect' not in proc.stderr
    assert 'QT_QPA_PLATFORM' not in proc.stderr


# ---- effective deflection (no FreeCAD needed) -----------------------------

def test_effective_deflection_auto_is_half_the_smaller_pixel_pitch():
    from voxelmill.importers import effective_step_deflection
    settings = _settings()
    pitch = min(settings['printer']['pixel_pitch_mm'])
    got = effective_step_deflection(settings)
    assert got['linear_deflection_mm'] == pytest.approx(0.5 * pitch)
    assert got['linear_source'] == 'auto'
    assert got['pixel_pitch_mm'] == pytest.approx(pitch)
    assert got['angular_deflection_deg'] == 15.0 and got['angular_source'] == 'default'
    # A non-square pixel uses the smaller pitch.
    settings['printer']['pixel_pitch_mm'] = [0.05, 0.02]
    assert effective_step_deflection(settings)['linear_deflection_mm'] == pytest.approx(0.01)


def test_effective_deflection_explicit_values_and_overrides():
    from voxelmill.importers import effective_step_deflection
    settings = _settings(step_linear_deflection_mm=0.1, step_angular_deflection_deg=7.5)
    got = effective_step_deflection(settings)
    assert (got['linear_deflection_mm'], got['linear_source']) == (0.1, 'explicit')
    assert (got['angular_deflection_deg'], got['angular_source']) == (7.5, 'explicit')
    got = effective_step_deflection(settings, linear_mm='auto', angular_deg=20)
    assert got['linear_source'] == 'auto' and got['angular_deflection_deg'] == 20.0
    assert effective_step_deflection(_settings(), linear_mm=0.2)['linear_deflection_mm'] == 0.2


@pytest.mark.parametrize('linear, angular', [(0, None), (-1, None), (float('nan'), None),
                                             (True, None), ('fine', None), (None, 0),
                                             (None, 91), (None, float('inf'))])
def test_effective_deflection_rejects_bad_values(linear, angular):
    from voxelmill.importers import effective_step_deflection
    with pytest.raises(VoxelMillError) as caught:
        effective_step_deflection(_settings(), linear, angular)
    assert caught.value.code == 'step_import'


def test_settings_accept_auto_or_a_positive_number_and_reject_the_rest():
    for value in ('auto', 0.1, 2):
        assert resolve_settings(None, None, {'repair': {'step_linear_deflection_mm': value}})
    for value in (0, -0.1, 'half', None, True):
        with pytest.raises(VoxelMillError):
            resolve_settings(None, None, {'repair': {'step_linear_deflection_mm': value}})
    for value in (0, 91, 'x'):
        with pytest.raises(VoxelMillError):
            resolve_settings(None, None, {'repair': {'step_angular_deflection_deg': value}})
    assert _settings()['repair']['step_linear_deflection_mm'] == 'auto'


def test_an_old_project_keeps_its_explicit_deflection_and_gains_the_angle():
    from voxelmill.versioning import fill_settings_v1_gaps
    old = _settings()
    del old['repair']['step_angular_deflection_deg']
    old['repair']['step_linear_deflection_mm'] = 0.1
    filled = fill_settings_v1_gaps(old)
    assert filled['repair']['step_linear_deflection_mm'] == 0.1
    assert filled['repair']['step_angular_deflection_deg'] == 15.0


def test_freecad_path_is_read_from_editor_json_without_qt(monkeypatch, tmp_path):
    from voxelmill.importers import stored_freecad_path
    config = tmp_path / 'xdg'
    (config / 'voxelmill').mkdir(parents=True)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(config))
    assert stored_freecad_path() is None
    fake = tmp_path / 'freecadcmd'
    fake.write_text('#!/bin/sh\n')
    fake.chmod(0o755)
    (config / 'voxelmill' / 'editor.json').write_text(json.dumps({'freecad_path': str(fake)}))
    assert stored_freecad_path() == str(fake)
    monkeypatch.delenv('VOXELMILL_FREECAD', raising=False)
    monkeypatch.delenv('FREECAD', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda _name: None)
    assert find_freecad() == fake
    # An explicit environment variable still wins over the stored preference.
    other = tmp_path / 'other'
    other.write_text('#!/bin/sh\n')
    other.chmod(0o755)
    monkeypatch.setenv('VOXELMILL_FREECAD', str(other))
    assert find_freecad() == other
    (config / 'voxelmill' / 'editor.json').write_text('{not json')
    assert stored_freecad_path() is None


# ---- real FreeCAD under a simulated AppImage environment -------------------

def _real_freecad_or_skip(monkeypatch):
    raw = os.environ.get('VOXELMILL_FREECAD') or os.environ.get('FREECAD')
    if not raw:
        pytest.skip('no FreeCAD (set VOXELMILL_FREECAD)')
    monkeypatch.setenv('VOXELMILL_FREECAD', raw)
    return raw


def _simulate_appimage(monkeypatch, tmp_path):
    """The variables AppRun exports, pointing nowhere useful, plus the saved originals."""
    root = tmp_path / 'mount'
    (root / 'usr' / 'lib' / 'python3.10' / 'site-packages').mkdir(parents=True)
    monkeypatch.setenv('APPDIR', str(root))
    monkeypatch.setenv('APPIMAGE', str(tmp_path / 'VoxelMill.AppImage'))
    monkeypatch.setenv('PYTHONHOME', str(root / 'usr'))
    monkeypatch.setenv('PYTHONNOUSERSITE', '1')
    monkeypatch.setenv('PYTHONPATH', str(root / 'usr' / 'lib' / 'python3.10' / 'site-packages'))
    monkeypatch.setenv('LD_LIBRARY_PATH', f'{root}/usr/lib')
    monkeypatch.setenv('QT_PLUGIN_PATH', str(root / 'qt'))
    monkeypatch.setenv('QT_QPA_PLATFORM_PLUGIN_PATH', str(root / 'qt' / 'platforms'))
    from voxelmill.childenv import APPRUN_VARS, ORIG_PREFIX, UNSET
    for name in APPRUN_VARS:
        monkeypatch.setenv(ORIG_PREFIX + name, UNSET)
    monkeypatch.setenv('VOXELMILL_ORIG_SAVED', '1')


def test_step_import_survives_the_appimage_environment(tmp_path, monkeypatch):
    """The 0.7.0 failure: FreeCAD inherited AppRun's Python and library paths."""
    _real_freecad_or_skip(monkeypatch)
    folder = tmp_path / 'a folder with spaces'
    step = folder / 'box.step'
    write_box_step(step, (10.0, 20.0, 30.0))
    _simulate_appimage(monkeypatch, tmp_path)
    import subprocess
    seen = []
    real_popen = subprocess.Popen

    def spy(argv, **kwargs):
        seen.append(dict(kwargs['env']))
        return real_popen(argv, **kwargs)

    monkeypatch.setattr('voxelmill.importers.subprocess.Popen', spy)
    report = tessellate_step(step, _settings(), folder / 'out put.stl')
    assert report['triangle_count'] == 12
    # What FreeCAD was actually given: none of AppRun's overrides, no bookkeeping.
    env = seen[-1]
    for name in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONNOUSERSITE', 'LD_LIBRARY_PATH',
                 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'):
        assert name not in env, name
    assert not [key for key in env if key.startswith('VOXELMILL_ORIG_')]
    assert 'FC_SCRIPT_ARGS' in env and env.get('FREECAD_QT_QPA_PLATFORM') == 'offscreen'


def test_step_import_survives_an_appimage_without_saved_originals(tmp_path, monkeypatch):
    _real_freecad_or_skip(monkeypatch)
    step = tmp_path / 'box.step'
    write_box_step(step, (5.0, 5.0, 5.0))
    _simulate_appimage(monkeypatch, tmp_path)
    from voxelmill.childenv import APPRUN_VARS, ORIG_PREFIX
    for name in APPRUN_VARS:
        monkeypatch.delenv(ORIG_PREFIX + name)
    monkeypatch.delenv('VOXELMILL_ORIG_SAVED')
    assert tessellate_step(step, _settings(), tmp_path / 'o.stl')['triangle_count'] == 12


def _chord_deviation_of_cylinder(stl_path, radius):
    with open_stl(stl_path) as mesh:
        tri = np.asarray(mesh.triangles, dtype=np.float64)
    worst = 0.0
    # Wall triangles span both end heights; cap triangles (one height) may
    # use long chords across the disc, which are not the surface being tested.
    tri = tri[np.ptp(tri[:, :, 2], axis=1) > 1e-6]
    edges = [(0, 1), (1, 2), (2, 0)]
    for a, b in edges:
        p, q = tri[:, a, :], tri[:, b, :]
        rp, rq = np.hypot(p[:, 0], p[:, 1]), np.hypot(q[:, 0], q[:, 1])
        on_wall = (np.abs(rp - radius) < 1e-3) & (np.abs(rq - radius) < 1e-3)
        mid = (p + q) / 2
        rm = np.hypot(mid[:, 0], mid[:, 1])
        if on_wall.any():
            worst = max(worst, float((radius - rm[on_wall]).max()))
    return worst


def test_auto_deflection_keeps_a_cylinder_within_half_a_pixel(tmp_path, monkeypatch):
    from voxelmill.importers import write_cylinder_step
    _real_freecad_or_skip(monkeypatch)
    step = tmp_path / 'cyl.step'
    write_cylinder_step(step, 6.0, 12.0)
    settings = _settings()
    half_pixel = 0.5 * min(settings['printer']['pixel_pitch_mm'])
    fine = tessellate_step(step, settings, tmp_path / 'fine.stl')
    assert fine['linear_deflection_mm'] == pytest.approx(half_pixel)
    assert _chord_deviation_of_cylinder(tmp_path / 'fine.stl', 6.0) <= half_pixel * 1.001 + 1e-6
    assert fine['shape_valid'] is True and fine['invalid_faces'] == []
    assert not [w for w in fine['warnings'] if w['code'].startswith('step_invalid')]
    # The old default (0.1 mm) is far coarser than half a pixel on this printer.
    coarse = tessellate_step(step, settings, tmp_path / 'coarse.stl',
                             linear_deflection_mm=0.1)
    assert coarse['linear_deflection_source'] == 'explicit'
    assert coarse['triangle_count'] < fine['triangle_count']
    assert _chord_deviation_of_cylinder(tmp_path / 'coarse.stl', 6.0) > half_pixel


def test_cli_import_step_deflection_flags_and_report(tmp_path, monkeypatch):
    from voxelmill.cli import main
    _real_freecad_or_skip(monkeypatch)
    step = tmp_path / 'box.step'
    write_box_step(step, (5.0, 5.0, 5.0))
    report_path = tmp_path / 'r.json'
    code = main(['import-step', str(step), '--output', str(tmp_path / 'o.stl'),
                 '--linear-deflection-mm', '0.2', '--angular-deflection-deg', '30',
                 '--report', str(report_path)])
    assert code == 0
    payload = json.loads(report_path.read_text())
    assert payload['linear_deflection_mm'] == 0.2
    assert payload['linear_deflection_source'] == 'explicit'
    assert payload['angular_deflection_deg'] == 30.0
    assert payload['pixel_pitch_mm'] > 0 and payload['triangle_count'] == 12


def test_step_geometry_warnings_name_invalid_faces_and_their_deviation():
    assert step_geometry_warnings({}, 0.009) == []
    assert step_geometry_warnings({'shape_valid': True, 'invalid_faces': []}, 0.009) == []
    raw = {'shape_valid': False, 'invalid_faces': [
        {'face': 16, 'surface': 'Cylinder', 'area_mm2': 299.5, 'max_deviation_mm': 3.3}]}
    (warning,) = step_geometry_warnings(raw, 0.009)
    assert warning['code'] == 'step_invalid_faces'
    assert 'face 16 (Cylinder)' in warning['message']
    assert '3.3 mm' in warning['message'] and 'Repair the model in CAD' in warning['message']
    # Within the limit: still invalid, but no deviation claim.
    raw['invalid_faces'][0]['max_deviation_mm'] = 0.001
    (warning,) = step_geometry_warnings(raw, 0.009)
    assert 'stray' not in warning['message']
    many = {'shape_valid': False, 'invalid_faces': [
        {'face': k, 'surface': 'Plane', 'max_deviation_mm': None} for k in range(7)]}
    assert 'and 2 more' in step_geometry_warnings(many, 0.1)[0]['message']
    (shell,) = step_geometry_warnings({'shape_valid': False, 'invalid_faces': [
        {'face': None, 'surface': None, 'area_mm2': None, 'max_deviation_mm': None}]}, 0.1)
    assert shell['code'] == 'step_invalid_shape'


def test_step_report_warnings_reach_the_cli(tmp_path, monkeypatch, capsys):
    import voxelmill.importers as importers
    from voxelmill.cli import main
    step = tmp_path / 'part.step'
    step.write_text('ISO-10303-21;')

    def fake_helper(args, cancel=None, preferred=None):
        Path(args[1]).write_bytes(b'solid x\nendsolid x\n')
        return {'mode': 'tessellate', 'engine': 'freecad', 'freecad_version': ['26', '3', '0'],
                'python_version': '3.13.18', 'linear_deflection_mm': 0.009,
                'angular_deflection_deg': 15.0, 'triangle_count': 1,
                'bounds': [[0, 0, 0], [1, 1, 1]], 'shape_valid': False,
                'invalid_faces': [{'face': 3, 'surface': 'Cylinder', 'area_mm2': 1.0,
                                   'max_deviation_mm': 2.0}]}
    monkeypatch.setattr(importers, 'run_freecad_helper', fake_helper)
    report_path = tmp_path / 'r.json'
    assert main(['import-step', str(step), '--output', str(tmp_path / 'o.stl'),
                 '--report', str(report_path)]) == 0
    payload = json.loads(report_path.read_text())
    assert payload['shape_valid'] is False
    assert [w['code'] for w in payload['warnings']] == ['step_invalid_faces']
    assert 'face 3 (Cylinder)' in capsys.readouterr().err
