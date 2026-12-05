"""The environment handed to FreeCAD and hooks (the 0.7.0 AppImage STEP failure)."""
from __future__ import annotations

import os
import sys

from voxelmill import childenv
from voxelmill.childenv import ORIG_PREFIX, UNSET, clean_env


def _saved(name, value):
    return {ORIG_PREFIX + name: UNSET if value is None else value}


def test_a_plain_environment_is_copied_untouched(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.delattr(sys, '_MEIPASS', raising=False)
    base = {'PATH': '/usr/bin', 'LD_LIBRARY_PATH': '/opt/lib', 'PYTHONPATH': '/mine', 'HOME': '/h'}
    result = clean_env(base)
    assert result == base
    assert result is not base


def test_default_base_is_the_process_environment(monkeypatch):
    monkeypatch.setenv('VOXELMILL_TEST_MARK', '1')
    assert clean_env()['VOXELMILL_TEST_MARK'] == '1'


def test_appimage_with_saved_originals_restores_them(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    base = {
        'APPIMAGE': '/x/VoxelMill.AppImage', 'APPDIR': '/tmp/.mount_x',
        'LD_LIBRARY_PATH': '/tmp/.mount_x/usr/lib:/host/lib',
        'PYTHONHOME': '/tmp/.mount_x/usr', 'PYTHONNOUSERSITE': '1',
        'PYTHONPATH': '/tmp/.mount_x/usr/lib/python3.10/site-packages',
        'QT_PLUGIN_PATH': '/tmp/.mount_x/qt', 'QT_QPA_PLATFORM_PLUGIN_PATH': '/tmp/.mount_x/qt/p',
        'VOXELMILL_ORIG_SAVED': '1', 'PATH': '/usr/bin',
        **_saved('LD_LIBRARY_PATH', '/host/lib'), **_saved('PYTHONHOME', None),
        **_saved('PYTHONNOUSERSITE', None), **_saved('PYTHONPATH', '/user/py'),
        **_saved('QT_PLUGIN_PATH', None), **_saved('QT_QPA_PLATFORM_PLUGIN_PATH', None),
    }
    result = clean_env(base)
    assert result['LD_LIBRARY_PATH'] == '/host/lib'
    assert result['PYTHONPATH'] == '/user/py'
    for gone in ('PYTHONHOME', 'PYTHONNOUSERSITE', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'):
        assert gone not in result
    assert not [key for key in result if key.startswith(ORIG_PREFIX)]
    assert result['PATH'] == '/usr/bin'


def test_an_empty_saved_original_is_restored_as_empty(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    result = clean_env({'PYTHONHOME': '/bundle', **_saved('PYTHONHOME', '')})
    assert result['PYTHONHOME'] == ''


def test_appimage_without_originals_strips_the_overrides(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    base = {
        'APPIMAGE': '/x/VoxelMill.AppImage', 'APPDIR': '/tmp/.mount_x',
        'LD_LIBRARY_PATH': '/tmp/.mount_x/usr/lib:/tmp/.mount_x/usr/lib/python3.10/lib-dynload:/host/lib',
        'PYTHONHOME': '/tmp/.mount_x/usr', 'PYTHONNOUSERSITE': '1',
        'PYTHONPATH': '/tmp/.mount_x/usr/lib/python3.10/site-packages',
        'QT_PLUGIN_PATH': '/q', 'QT_QPA_PLATFORM_PLUGIN_PATH': '/q/p', 'KEEP': 'yes',
    }
    result = clean_env(base)
    assert result['LD_LIBRARY_PATH'] == '/host/lib'
    for gone in ('PYTHONHOME', 'PYTHONNOUSERSITE', 'PYTHONPATH', 'QT_PLUGIN_PATH',
                 'QT_QPA_PLATFORM_PLUGIN_PATH'):
        assert gone not in result
    assert result['KEEP'] == 'yes'


def test_appimage_without_originals_drops_an_all_appdir_library_path(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    result = clean_env({'APPDIR': '/tmp/.mount_x', 'LD_LIBRARY_PATH': '/tmp/.mount_x/usr/lib'})
    assert 'LD_LIBRARY_PATH' not in result
    # A sibling directory that merely shares the prefix is not under APPDIR.
    result = clean_env({'APPDIR': '/tmp/.mount_x', 'LD_LIBRARY_PATH': '/tmp/.mount_xy/lib'})
    assert result['LD_LIBRARY_PATH'] == '/tmp/.mount_xy/lib'


def test_frozen_build_restores_the_loader_path(monkeypatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', '/tmp/_MEIabc', raising=False)
    base = {'LD_LIBRARY_PATH': '/tmp/_MEIabc:/host/lib', 'LD_LIBRARY_PATH_ORIG': '/host/lib',
            'DYLD_LIBRARY_PATH': '/tmp/_MEIabc', 'DYLD_LIBRARY_PATH_ORIG': '',
            '_MEIPASS2': '/tmp/_MEIabc', '_PYI_APPLICATION_HOME_DIR': '/tmp/_MEIabc',
            'PATH': '/tmp/_MEIabc:/usr/bin'}
    result = clean_env(base)
    assert result['LD_LIBRARY_PATH'] == '/host/lib'
    assert 'DYLD_LIBRARY_PATH' not in result
    assert 'LD_LIBRARY_PATH_ORIG' not in result
    assert '_MEIPASS2' not in result and '_PYI_APPLICATION_HOME_DIR' not in result
    assert result['PATH'] == '/usr/bin'


def test_frozen_build_without_saved_original_drops_bundle_entries(monkeypatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', '/tmp/_MEIabc', raising=False)
    assert 'LD_LIBRARY_PATH' not in clean_env({'LD_LIBRARY_PATH': '/tmp/_MEIabc'})
    assert clean_env({'LD_LIBRARY_PATH': '/tmp/_MEIabc:/a'})['LD_LIBRARY_PATH'] == '/a'


def test_the_input_mapping_is_not_modified(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    base = {'APPDIR': '/a', 'PYTHONHOME': '/a/usr'}
    clean_env(base)
    assert base == {'APPDIR': '/a', 'PYTHONHOME': '/a/usr'}


def test_apprun_saves_every_variable_clean_env_restores():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / 'packaging' / 'appimage' / 'AppRun').read_text()
    loop = text.split('for _v in ', 1)[1].split(';', 1)[0].split()
    assert tuple(loop) == childenv.APPRUN_VARS
    assert childenv.UNSET in text and 'VOXELMILL_ORIG_SAVED' in text
    # The saving happens before the first override.
    assert text.index('VOXELMILL_ORIG_') < text.index('export PYTHONHOME=')


def test_post_slice_hook_sees_the_clean_environment(tmp_path, monkeypatch):
    from voxelmill.hooks import run_post_slice_hook
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.setenv('APPDIR', '/tmp/.mount_x')
    monkeypatch.setenv('PYTHONHOME', '/tmp/.mount_x/usr')
    monkeypatch.setenv('LD_LIBRARY_PATH', '/tmp/.mount_x/usr/lib:/host/lib')
    script = tmp_path / 'show.py'
    script.write_text('import os\nprint(os.environ.get("PYTHONHOME", "unset"))\n'
                      'print(os.environ.get("LD_LIBRARY_PATH", "unset"))\n')
    settings = {'resources': {'post_slice_hook': f'"{sys.executable}" "{script}"'}}
    record = run_post_slice_hook(settings, str(tmp_path / 'o.goo'), str(tmp_path / 'r.json'))
    assert record['ok'], record
    assert record['stdout'].split() == ['unset', '/host/lib']
    assert os.environ['PYTHONHOME'] == '/tmp/.mount_x/usr'
