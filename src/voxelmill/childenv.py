"""Environment for external child processes (FreeCAD, post-slice hooks).

VoxelMill's own launchers override the dynamic-loader and Python search paths
so the bundled interpreter finds its bundled libraries: the AppImage's AppRun
exports ``LD_LIBRARY_PATH``, ``PYTHONHOME``, ``PYTHONPATH`` and friends, and a
frozen PyInstaller build prepends its ``_MEIPASS`` directory to the library
path. A child that inherits those loads VoxelMill's libstdc++ or Python
instead of its own. The 0.7.0 AppImage could not start the FreeCAD 26.3
AppImage for exactly that reason ("version GLIBCXX_3.4.31 not found").

:func:`clean_env` hands a child the environment the user's shell had.

Windows: PyInstaller's bootloader calls ``SetDllDirectoryW`` on the
application directory. That is state of the VoxelMill process (the loader's
search list), not an environment variable or an inheritable handle, and
``CreateProcess`` does not copy it to a child, so no reset is needed around a
launch. The bootloader's ``_MEIPASS2`` / ``_PYI_*`` variables are inherited,
though; they only matter to another PyInstaller program, and are dropped.
"""
from __future__ import annotations

import os
import sys
from typing import Mapping

#: Marker AppRun stores for "this variable was not set before AppRun ran".
UNSET = '__VOXELMILL_UNSET__'
#: Prefix of the saved originals AppRun exports.
ORIG_PREFIX = 'VOXELMILL_ORIG_'
#: Variables AppRun overrides (keep in step with packaging/appimage/AppRun).
APPRUN_VARS = ('LD_LIBRARY_PATH', 'PYTHONHOME', 'PYTHONPATH', 'PYTHONNOUSERSITE',
               'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH')
#: Loader search variables a PyInstaller bootloader may extend; it keeps the
#: user's value in ``<NAME>_ORIG``.
_LOADER_VARS = ('LD_LIBRARY_PATH', 'LIBPATH', 'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH')
_PYTHON_VARS = ('PYTHONHOME', 'PYTHONPATH', 'PYTHONNOUSERSITE', 'QT_PLUGIN_PATH',
                'QT_QPA_PLATFORM_PLUGIN_PATH')


def _under(entry: str, root: str) -> bool:
    if not entry or not root:
        return False
    entry = os.path.normpath(entry)
    root = os.path.normpath(root)
    return entry == root or entry.startswith(root.rstrip(os.sep) + os.sep)


def _strip_entries(value: str, root: str) -> str:
    return os.pathsep.join(item for item in value.split(os.pathsep) if not _under(item, root))


def _set_or_drop(env: dict, name: str, value: str) -> None:
    if value:
        env[name] = value
    else:
        env.pop(name, None)


def _in_appimage(env: Mapping[str, str]) -> bool:
    return bool(env.get('APPIMAGE') or env.get('APPDIR'))


def _is_frozen() -> bool:
    return bool(getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'))


def clean_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """A copy of ``base`` (default ``os.environ``) safe for an external program.

    * Saved originals (``VOXELMILL_ORIG_<VAR>`` from AppRun) are restored, or
      the variable is dropped when it was unset; the bookkeeping is removed.
    * In an AppImage without them (an older AppRun), the Python and Qt
      overrides are dropped and ``$APPDIR`` entries are removed from
      ``LD_LIBRARY_PATH``.
    * In a frozen PyInstaller build, ``<LOADER VAR>_ORIG`` is restored (or the
      ``_MEIPASS`` entries are removed) and the bootloader's own variables go.
    * Anywhere else the copy equals ``base``.
    """
    env = dict(os.environ if base is None else base)
    had_originals = False
    for name in APPRUN_VARS:
        key = ORIG_PREFIX + name
        if key not in env:
            continue
        had_originals = True
        saved = env.pop(key)
        if saved == UNSET:
            env.pop(name, None)
        else:
            env[name] = saved
    for key in [k for k in env if k.startswith(ORIG_PREFIX)]:
        env.pop(key)
        had_originals = True
    if not had_originals and _in_appimage(env):
        for name in _PYTHON_VARS:
            env.pop(name, None)
        root = env.get('APPDIR', '')
        if root and env.get('LD_LIBRARY_PATH'):
            _set_or_drop(env, 'LD_LIBRARY_PATH', _strip_entries(env['LD_LIBRARY_PATH'], root))
    if _is_frozen():
        bundle = getattr(sys, '_MEIPASS', '')
        for name in _LOADER_VARS:
            saved = name + '_ORIG'
            if saved in env:
                _set_or_drop(env, name, env.pop(saved))
            elif bundle and env.get(name):
                _set_or_drop(env, name, _strip_entries(env[name], bundle))
        if bundle and env.get('PATH'):
            env['PATH'] = _strip_entries(env['PATH'], bundle)
        for key in [k for k in env if k == '_MEIPASS2' or k.startswith('_PYI_')]:
            env.pop(key)
    return env
