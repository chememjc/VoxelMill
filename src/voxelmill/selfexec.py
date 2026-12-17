"""How to start another VoxelMill process from this one.

The isolated boolean worker (``geomworker``) re-launches VoxelMill itself, so
it runs with exactly the manifold3d and NumPy this process bundles:

* A frozen PyInstaller build (Windows, macOS) runs its own executable; the
  entry script is ``voxelmill/__main__.py``, which dispatches ``--geomworker``
  before the normal command line.
* The Linux AppImage starts ``$APPDIR/usr/bin/python3.10`` through AppRun,
  which exports ``PYTHONHOME``, ``PYTHONPATH`` and ``LD_LIBRARY_PATH``.
  ``sys.executable`` is that bundled interpreter, and a child that inherits
  this process's environment finds the same site-packages, so
  ``python3.10 -m voxelmill`` is used. Re-running ``$APPIMAGE`` would mount
  the image a second time (slower), and AppRun would turn a single existing
  path argument into ``gui``.
* Anywhere else (a virtualenv, a source checkout) it is
  ``sys.executable -m voxelmill``.

The child must inherit this environment unchanged (not ``childenv.clean_env``,
which is for external programs).
"""
from __future__ import annotations

import sys


def is_frozen() -> bool:
    """True inside a PyInstaller (or similar) frozen build."""
    return bool(getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'))


def self_command() -> list[str]:
    """argv prefix that starts VoxelMill again; append the subcommand arguments."""
    if is_frozen():
        return [sys.executable]
    return [sys.executable, '-m', 'voxelmill']
