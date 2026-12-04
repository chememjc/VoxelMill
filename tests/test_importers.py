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
    parse_freecad_version, resolve_freecad, run_freecad_helper, tessellate_step,
    write_box_step,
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
    assert report['linear_deflection_mm'] == pytest.approx(0.1)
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
