"""External CAD importers.

STEP arrives through a FreeCAD headless tessellation subprocess today. The
public ``tessellate_step`` entry point is the seam a native reader (OCP/gmsh)
can replace without touching callers. Optional ``repair.weld_tolerance_mm``
welds near-duplicate tessellation vertices before the STL is finalized.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Iterable
import warnings

import numpy as np

from .childenv import clean_env
from .contracts import Canceled, CancellationToken, VoxelMillError

ANGULAR_DEFLECTION_DEG = 15.0
#: Fraction of the smaller printer pixel pitch used as the automatic linear
#: deflection: a chord error of half a pixel cannot move a sliced edge by
#: more than one pixel.
AUTO_DEFLECTION_PIXEL_FRACTION = 0.5
#: Oldest FreeCAD VoxelMill is tested against. FreeCAD moved from 1.x to
#: year-based numbering (26.3 follows 1.1.3), so versions compare as integer
#: tuples, never as strings. Older or unknown versions only warn.
MIN_FREECAD_VERSION = (26, 3)
REPORT_PREFIX = 'VOXELMILL_STEP_REPORT '
_PATH_NAMES = ('freecad', 'FreeCAD', 'freecadcmd', 'FreeCADCmd')
_APPIMAGE_GLOBS = ('tools/FreeCAD*.AppImage', 'FreeCAD*.AppImage')
_BUNDLE_BINARIES = ('FreeCADCmd', 'FreeCAD', 'freecadcmd', 'freecad')
_WIN_BINARIES = ('FreeCADCmd.exe', 'FreeCAD.exe', 'freecadcmd.exe', 'freecad.exe')
# QFileDialog name filter: macOS treats FreeCAD.app as a file (a bundle).
FREECAD_FILE_FILTER = (
    'FreeCAD (FreeCAD.app FreeCADCmd FreeCAD freecadcmd freecad *.AppImage '
    'FreeCADCmd.exe FreeCAD.exe);;Applications (*.app);;All files (*)'
)


class FreeCADVersionWarning(UserWarning):
    """The FreeCAD in use is older than :data:`MIN_FREECAD_VERSION` or unreadable."""


def is_appimage(path: str | Path) -> bool:
    """True for a FreeCAD AppImage (the name ends in ``.AppImage``, any case)."""
    return Path(path).name.lower().endswith('.appimage')


def freecad_command(freecad: str | Path) -> list[str]:
    """Argv prefix that starts FreeCAD's console interpreter.

    An AppImage's AppRun launches ``usr/bin/<first argument>`` when that names a
    bundled binary, so ``AppImage freecadcmd`` is the real headless binary.
    Other executables (PATH ``freecadcmd``, a macOS bundle's ``FreeCADCmd``,
    Windows ``FreeCADCmd.exe``) are started directly.
    """
    if is_appimage(freecad):
        return [str(freecad), 'freecadcmd']
    return [str(freecad)]


def parse_freecad_version(raw: Any) -> tuple[int, ...] | None:
    """Turn ``FreeCAD.Version()`` (``['26', '3', '0', ...]``) into ``(26, 3, 0)``.

    Returns ``None`` when the major or minor part is missing or not numeric.
    """
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    numbers: list[int] = []
    for part in list(raw)[:3]:
        match = re.match(r'\s*(\d+)', str(part))
        if match is None:
            break
        numbers.append(int(match.group(1)))
    if len(numbers) < 2:
        return None
    return tuple(numbers)


def format_freecad_version(version: tuple[int, ...] | None) -> str | None:
    return None if version is None else '.'.join(str(v) for v in version)


def freecad_version_warnings(raw: Any) -> list[dict[str, str]]:
    """Structured warnings for a FreeCAD older than the supported minimum."""
    minimum = '.'.join(str(v) for v in MIN_FREECAD_VERSION)
    version = parse_freecad_version(raw)
    if version is None:
        return [{
            'code': 'freecad_version_unknown',
            'message': f'could not read the FreeCAD version; VoxelMill is tested '
                       f'with FreeCAD {minimum} and later',
        }]
    if version[:len(MIN_FREECAD_VERSION)] < MIN_FREECAD_VERSION:
        return [{
            'code': 'freecad_version_old',
            'message': f'FreeCAD {format_freecad_version(version)} is older than '
                       f'the supported minimum {minimum}; STEP import may fail '
                       f'or give different results',
        }]
    return []


def step_geometry_warnings(raw: dict, linear_mm: float) -> list[dict[str, str]]:
    """A warning when FreeCAD finds the STEP solid invalid.

    ``raw`` is the helper's report: ``shape_valid`` and ``invalid_faces``
    (face index, surface type, area, and the largest distance from a
    triangle of that face to the face). Missing keys (an older helper) mean
    nothing to report.
    """
    if raw.get('shape_valid', True) is not False:
        return []
    faces = [face for face in raw.get('invalid_faces') or () if face.get('face') is not None]
    if not faces:
        return [{
            'code': 'step_invalid_shape',
            'message': 'FreeCAD reports the STEP solid as invalid (its faces pass the check on '
                       'their own); the mesh may have holes or self-intersections. Check the '
                       'model in CAD and export it again',
        }]
    worst = max((face.get('max_deviation_mm') or 0.0 for face in faces), default=0.0)
    names = ', '.join(f"{face['face']} ({face.get('surface') or 'surface'})" for face in faces[:5])
    if len(faces) > 5:
        names += f' and {len(faces) - 5} more'
    stray = (f'; triangles there stray up to {worst:.3g} mm from the CAD surface '
             f'(limit {linear_mm:.3g} mm)' if worst > linear_mm else '')
    return [{
        'code': 'step_invalid_faces',
        'message': f'FreeCAD reports {len(faces)} invalid face(s) in the STEP file, face '
                   f'{names}, usually a self-intersecting trim curve from the CAD export{stray}. '
                   f'The mesh may self-intersect there. Repair the model in CAD and export again',
    }]


def helper_script() -> Path:
    return Path(__file__).resolve().parent / 'data' / 'step_tessellate.py'


def _repo_root() -> Path:
    # src/voxelmill/importers.py -> parents[2] is the repository root.
    return Path(__file__).resolve().parents[2]


def _is_runnable_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.access(path, os.X_OK):
        return True
    return sys.platform == 'win32' and path.suffix.lower() in {'.exe', '.bat', '.cmd', '.com'}


def _binaries_in(folder: Path, extra_names: tuple[str, ...] = ()) -> Iterable[Path]:
    seen: set[str] = set()
    for name in _BUNDLE_BINARIES + _WIN_BINARIES + extra_names:
        if name in seen:
            continue
        seen.add(name)
        yield folder / name


def _absolute(path: Path) -> Path:
    """Absolute but not symlink-resolved: ``FreeCAD.AppImage`` stays that name.

    A symlink such as ``FreeCAD.AppImage -> FreeCAD_26.3-...AppImage`` lets the
    user upgrade by repointing it; the stored path must not pin the target.
    """
    return Path(os.path.abspath(path))


def _prefer_cmd_sibling(path: Path) -> Path:
    """Swap a GUI binary for the console binary next to it when one exists."""
    names = {'freecad': ('FreeCADCmd', 'freecadcmd'), 'freecad.exe': ('FreeCADCmd.exe', 'freecadcmd.exe')}
    for sibling in names.get(path.name.lower(), ()):
        candidate = path.with_name(sibling)
        if candidate != path and _is_runnable_file(candidate):
            return candidate
    return path


def interpret_freecad_path(path: str | Path | None) -> Path | None:
    """Turn a user path (binary, ``.app`` bundle, or install dir) into an executable.

    ``FreeCAD.app`` is a directory on macOS; the binary lives at
    ``Contents/MacOS/FreeCADCmd`` (preferred, headless) or ``FreeCAD``.
    Windows installers put ``FreeCADCmd.exe`` under ``bin``. A regular
    executable file is returned as-is (made absolute, symlinks kept), except
    that a GUI ``FreeCAD`` / ``FreeCAD.exe`` is swapped for the console binary
    beside it when there is one.
    """
    if path in (None, ''):
        return None
    candidate = Path(path).expanduser()
    if not candidate.exists():
        return None
    if _is_runnable_file(candidate):
        return _prefer_cmd_sibling(_absolute(candidate))
    if not candidate.is_dir():
        return None
    extra_names: tuple[str, ...] = ()
    if candidate.suffix.lower() == '.app':
        extra_names = (candidate.stem,)
    search = []
    if extra_names:
        search.append(candidate / 'Contents' / 'MacOS')
    search.extend((candidate, candidate / 'bin', candidate / 'Contents' / 'MacOS'))
    seen: set[Path] = set()
    for folder in search:
        if folder in seen or not folder.is_dir():
            continue
        seen.add(folder)
        for binary in _binaries_in(folder, extra_names):
            if _is_runnable_file(binary):
                return _absolute(binary)
        if folder.name == 'MacOS':
            for extra in sorted(folder.iterdir()):
                if extra.name.startswith('.') or extra.suffix.lower() == '.dylib':
                    continue
                if _is_runnable_file(extra):
                    return _absolute(extra)
    return None


def _appimages_under(root: Path) -> Iterable[Path]:
    for pattern in _APPIMAGE_GLOBS:
        yield from sorted(root.glob(pattern))


def _installed_freecad_candidates() -> Iterable[Path]:
    if sys.platform == 'darwin':
        for root in (Path('/Applications'), Path.home() / 'Applications'):
            if root.is_dir():
                yield from sorted(root.glob('FreeCAD*.app'))
        return
    if sys.platform == 'win32':
        for key in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
            raw = os.environ.get(key)
            if not raw:
                continue
            root = Path(raw)
            if root.is_dir():
                yield from sorted(root.glob('FreeCAD*'))


def stored_freecad_path() -> str | None:
    """The editor's saved ``freecad_path`` (``editor.json``), read without Qt.

    Read only: the command line never writes the editor preferences. Mirrors
    ``gui.notifications.config_dir`` (``$XDG_CONFIG_HOME`` or ``~/.config``).
    """
    base = os.environ.get('XDG_CONFIG_HOME') or ''
    root = Path(base) if base.strip() else Path.home() / '.config'
    try:
        data = json.loads((root / 'voxelmill' / 'editor.json').read_text())
    except (OSError, ValueError):
        return None
    value = data.get('freecad_path') if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def find_freecad(preferred: str | Path | None = None) -> Path | None:
    """Return an executable FreeCAD binary, or ``None`` if none is available.

    Never raises. Search order matches :func:`resolve_freecad`, except a set but
    invalid ``VOXELMILL_FREECAD`` / ``FREECAD`` yields ``None`` instead of an
    error (callers that need the CI contract should use ``resolve_freecad``).
    ``preferred`` is typically the editor ``freecad_path`` preference and may
    be a macOS ``.app`` bundle or a Windows install directory.
    """
    for key in ('VOXELMILL_FREECAD', 'FREECAD'):
        raw = os.environ.get(key)
        if raw:
            return interpret_freecad_path(raw)

    found = interpret_freecad_path(preferred or stored_freecad_path())
    if found is not None:
        return found

    for name in _PATH_NAMES:
        found_on_path = shutil.which(name)
        if found_on_path:
            resolved = interpret_freecad_path(found_on_path)
            if resolved is not None:
                return resolved

    for candidate in _installed_freecad_candidates():
        resolved = interpret_freecad_path(candidate)
        if resolved is not None:
            return resolved

    for root in (_repo_root(), Path.cwd()):
        for candidate in _appimages_under(root):
            resolved = interpret_freecad_path(candidate)
            if resolved is not None:
                return resolved

    for candidate in sorted(Path.home().glob('FreeCAD*.AppImage')):
        resolved = interpret_freecad_path(candidate)
        if resolved is not None:
            return resolved
    return None


def resolve_freecad(preferred: str | Path | None = None) -> Path:
    """Return an executable FreeCAD binary, or raise ``VoxelMillError('step_import')``.

    Search order: ``VOXELMILL_FREECAD`` / ``FREECAD`` (if set, an invalid path
    still errors -- CI contract), then ``preferred`` (editor prefs path, which
    may be a ``.app`` bundle), then PATH (``freecad`` / ``FreeCAD`` /
    ``freecadcmd`` / ``FreeCADCmd``), then platform install locations
    (``/Applications/FreeCAD*.app``, Windows ``FreeCAD*`` under Program Files),
    then ``tools/FreeCAD*.AppImage`` and ``FreeCAD*.AppImage`` under the repo
    root and cwd, then ``~/FreeCAD*.AppImage``.
    """
    for key in ('VOXELMILL_FREECAD', 'FREECAD'):
        raw = os.environ.get(key)
        if raw:
            found = interpret_freecad_path(raw)
            if found is not None:
                return found
            raise VoxelMillError(
                'step_import',
                f'{key}={raw!r} is not an executable FreeCAD binary',
            )

    found = find_freecad(preferred=preferred)
    if found is not None:
        return found

    searched: list[str] = []
    searched.extend(str(candidate) for candidate in _installed_freecad_candidates())
    for root in (_repo_root(), Path.cwd()):
        searched.extend(str(candidate) for candidate in _appimages_under(root))
    searched.extend(str(candidate) for candidate in sorted(Path.home().glob('FreeCAD*.AppImage')))
    raise VoxelMillError(
        'step_import',
        'FreeCAD not found; set VOXELMILL_FREECAD to an executable, a macOS '
        'FreeCAD.app bundle, or put freecad, FreeCAD, or freecadcmd on PATH',
        {'searched': searched},
    )


def _pack_args(argv: list[str]) -> str:
    return '\x1f'.join(argv) + '\x1f'


def _parse_reports(stdout: str) -> list[dict[str, Any]]:
    reports = []
    for line in stdout.splitlines():
        text = line.strip()
        if not text.startswith(REPORT_PREFIX):
            continue
        payload = text[len(REPORT_PREFIX):]
        try:
            reports.append(json.loads(payload))
        except json.JSONDecodeError as exc:
            raise VoxelMillError('step_import', 'FreeCAD report was not valid JSON',
                            {'line': text, 'error': str(exc)}) from exc
    return reports


def run_freecad_helper(argv: list[str], *, cancel: CancellationToken | None = None,
                       timeout_s: float | None = 600.0,
                       preferred: str | Path | None = None) -> dict[str, Any]:
    """Run ``step_tessellate.py`` under FreeCAD ``-c`` with stdin closed."""
    freecad = resolve_freecad(preferred=preferred)
    script = helper_script()
    if not script.is_file():
        raise VoxelMillError('step_import', f'FreeCAD helper script missing: {script}')
    if cancel is not None:
        cancel.check()

    # FreeCAD must not inherit the loader and Python paths of VoxelMill's own
    # launcher (AppRun, PyInstaller): it would load our libstdc++.
    env = clean_env()
    env['FC_SCRIPT_ARGS'] = _pack_args(argv)
    # Hosts without a display must not make FreeCAD try to open one. FreeCAD
    # AppImages ignore QT_QPA_PLATFORM and warn about it; they read
    # FREECAD_QT_QPA_PLATFORM instead.
    if is_appimage(freecad):
        env.pop('QT_QPA_PLATFORM', None)
        env.setdefault('FREECAD_QT_QPA_PLATFORM', 'offscreen')
    else:
        env.setdefault('QT_QPA_PLATFORM', 'offscreen')

    try:
        proc = subprocess.Popen(
            [*freecad_command(freecad), '-c', str(script)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
    except OSError as exc:
        raise VoxelMillError('step_import', f'failed to launch FreeCAD: {exc}',
                        {'engine': str(freecad)}) from exc

    deadline = None if timeout_s is None else time.monotonic() + timeout_s
    buckets: dict[str, list[Any]] = {'out': [], 'err': []}

    def _pump(stream, key):
        try:
            buckets[key].append(stream.read())
        finally:
            stream.close()

    assert proc.stdout is not None and proc.stderr is not None
    readers = (
        threading.Thread(target=_pump, args=(proc.stdout, 'out'), daemon=True),
        threading.Thread(target=_pump, args=(proc.stderr, 'err'), daemon=True),
    )
    for thread in readers:
        thread.start()
    try:
        while proc.poll() is None:
            if cancel is not None:
                try:
                    cancel.check()
                except Canceled:
                    proc.kill()
                    proc.wait()
                    raise
            if deadline is not None and time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                raise VoxelMillError('step_import', 'FreeCAD tessellation timed out',
                                {'engine': str(freecad), 'timeout_s': timeout_s})
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for thread in readers:
            thread.join(timeout=5.0)

    stdout = ''.join(buckets['out'])
    stderr = ''.join(buckets['err'])
    reports = _parse_reports(stdout)
    if proc.returncode != 0 or not reports:
        detail = (stderr or stdout).strip()
        raise VoxelMillError(
            'step_import',
            f'FreeCAD STEP helper failed (exit {proc.returncode})',
            {
                'engine': str(freecad),
                'returncode': proc.returncode,
                'stderr_tail': detail[-4000:],
                'argv': argv,
            },
        )
    # FreeCAD -c can execute the script twice; the last report wins.
    report = dict(reports[-1])
    report['engine'] = str(freecad)
    return report


def _positive_finite(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise VoxelMillError('step_import', f'{name} must be a positive number') from exc
    if isinstance(value, bool) or not math.isfinite(number) or not number > 0:
        raise VoxelMillError('step_import', f'{name} must be a positive number')
    return number


def effective_step_deflection(settings: dict, linear_mm: Any = None,
                              angular_deg: Any = None) -> dict[str, Any]:
    """The tessellation limits a STEP import will use, and where they came from.

    ``linear_mm`` (a number, or ``'auto'``) / ``angular_deg`` (a command-line
    flag or the import dialog) win over ``settings['repair']``; the text ``auto`` (or an unset linear
    value) means ``AUTO_DEFLECTION_PIXEL_FRACTION`` times the smaller printer
    pixel pitch. Returns ``linear_deflection_mm``, ``linear_source`` (``auto``
    or ``explicit``), ``angular_deflection_deg``, ``angular_source`` and
    ``pixel_pitch_mm`` (the smaller pitch, or ``None`` without a printer).
    """
    repair = (settings or {}).get('repair') or {}
    pitch = None
    try:
        values = [float(v) for v in (settings or {}).get('printer', {}).get('pixel_pitch_mm') or ()]
        if values and all(math.isfinite(v) and v > 0 for v in values):
            pitch = min(values)
    except (TypeError, ValueError):
        pitch = None
    linear = linear_mm if linear_mm is not None else repair.get('step_linear_deflection_mm', 'auto')
    explicit_linear = not (isinstance(linear, str) and linear.strip().lower() == 'auto')
    if explicit_linear:
        linear_value = _positive_finite(linear, 'STEP linear deflection')
    else:
        if pitch is None:
            raise VoxelMillError(
                'step_import', 'repair.step_linear_deflection_mm is auto but the printer '
                'has no usable pixel pitch; give a number of millimeters')
        linear_value = AUTO_DEFLECTION_PIXEL_FRACTION * pitch
    angular = angular_deg if angular_deg is not None else repair.get(
        'step_angular_deflection_deg', ANGULAR_DEFLECTION_DEG)
    angular_value = _positive_finite(angular, 'STEP angular deflection')
    if angular_value > 90:
        raise VoxelMillError('step_import', 'STEP angular deflection must be at most 90 degrees')
    default_angle = angular_deg is None and angular_value == ANGULAR_DEFLECTION_DEG
    return {
        'linear_deflection_mm': linear_value,
        'linear_source': 'explicit' if explicit_linear else 'auto',
        'angular_deflection_deg': angular_value,
        'angular_source': 'default' if default_angle else 'explicit',
        'pixel_pitch_mm': pitch,
    }


def write_box_step(output_step: str | Path, size_mm=(10.0, 20.0, 30.0),
                   *, cancel: CancellationToken | None = None) -> dict[str, Any]:
    """Write a rectangular solid STEP via FreeCAD (used by tests and fixtures)."""
    out = Path(output_step).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    sx, sy, sz = (float(v) for v in size_mm)
    return run_freecad_helper(
        ['box', str(out), '0.1', '15', '--box-size', str(sx), str(sy), str(sz)],
        cancel=cancel,
    )


def write_cylinder_step(output_step: str | Path, radius_mm: float = 5.0, height_mm: float = 20.0,
                        *, cancel: CancellationToken | None = None) -> dict[str, Any]:
    """Write a cylinder (axis Z, base at the origin) STEP via FreeCAD (tests, fixtures)."""
    out = Path(output_step).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    return run_freecad_helper(
        ['cylinder', str(out), '0.1', '15',
         '--cylinder-size', str(float(radius_mm)), str(float(height_mm))],
        cancel=cancel,
    )


def _repair_weld_tolerance_mm(repair: dict) -> float:
    """Return validated ``repair.weld_tolerance_mm`` (0 = exact / skip rewrite)."""
    try:
        tol = float(repair.get('weld_tolerance_mm', 0.0) or 0.0)
    except (TypeError, ValueError) as exc:
        raise VoxelMillError('step_import',
                        'repair.weld_tolerance_mm must be a finite number') from exc
    if not math.isfinite(tol) or tol < 0:
        raise VoxelMillError('step_import',
                        'repair.weld_tolerance_mm must be a finite non-negative number')
    if tol > 0.05:
        raise VoxelMillError('step_import',
                        'repair.weld_tolerance_mm must be <= 0.05')
    return tol


def apply_step_weld(stl_path: str | Path, weld_tolerance_mm: float,
                    cancel: CancellationToken | None = None) -> dict[str, Any]:
    """Rewrite ``stl_path`` with tolerant welding when ``weld_tolerance_mm`` > 0.

    Tolerance 0 leaves the file unchanged and reports the on-disk triangle count.
    """
    from .mesh import open_stl, weld_mesh, write_stl

    path = Path(stl_path)
    tol = float(weld_tolerance_mm)
    with open_stl(path, cancel=cancel) as mesh:
        triangles = np.asarray(mesh.triangles, dtype=np.float64)
        count = int(mesh.asset.triangle_count)
    if tol == 0:
        return {'triangle_count': count, 'weld_tolerance_mm': 0.0, 'rewrote': False}
    vertices, faces = weld_mesh(triangles, cancel=cancel, weld_tolerance_mm=tol)
    write_stl(path, vertices[faces], cancel=cancel)
    return {
        'triangle_count': int(len(faces)),
        'unique_vertices': int(len(vertices)),
        'weld_tolerance_mm': tol,
        'rewrote': True,
    }


def tessellate_step(path: str | Path, settings: dict, output_stl: str | Path,
                    cancel: CancellationToken | None = None,
                    preferred: str | Path | None = None, *,
                    linear_deflection_mm: float | None = None,
                    angular_deflection_deg: float | None = None) -> dict[str, Any]:
    """Tessellate ``path`` (STEP) to ``output_stl`` using FreeCAD headlessly.

    The limits come from :func:`effective_step_deflection`:
    ``repair.step_linear_deflection_mm`` (``auto`` = half the smaller printer
    pixel pitch, or a positive number of mm) and
    ``repair.step_angular_deflection_deg`` (default 15), unless the keyword
    arguments override them for this import. When ``repair.weld_tolerance_mm``
    is positive, near-duplicate vertices are welded before the STL is
    finalized. Returns a report with engine path (as given, symlinks kept),
    FreeCAD version (``freecad_version`` as FreeCAD reports it,
    ``freecad_version_string`` such as ``26.3.0``), ``warnings`` (structured
    dicts, non-empty when FreeCAD is older than :data:`MIN_FREECAD_VERSION` or
    its version is unreadable; also raised as :class:`FreeCADVersionWarning`
    so the CLI shows them on stderr), the effective deflections with their
    sources and the pixel pitch, weld tolerance, triangle count and
    axis-aligned bounds in millimeters. ``preferred`` is forwarded to
    :func:`resolve_freecad` (editor ``freecad_path``).
    """
    source = Path(path)
    if not source.is_file():
        raise VoxelMillError('step_import', f'STEP file not found: {source}')
    suffix = source.suffix.lower()
    if suffix not in ('.step', '.stp'):
        raise VoxelMillError('step_import',
                        f'STEP import expects a .step/.stp file, got {source.suffix!r}')

    repair = settings.get('repair') or {}
    limits = effective_step_deflection(settings, linear_deflection_mm, angular_deflection_deg)
    linear = limits['linear_deflection_mm']
    angular = limits['angular_deflection_deg']
    weld_tol = _repair_weld_tolerance_mm(repair)

    destination = Path(output_stl).resolve()
    if destination.resolve() == source.resolve():
        raise VoxelMillError('step_import', 'STEP input and STL output must be different paths')
    destination.parent.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    raw = run_freecad_helper(
        [str(source.resolve()), str(destination), repr(linear), repr(angular)],
        cancel=cancel,
        preferred=preferred,
    )
    if raw.get('mode') != 'tessellate':
        raise VoxelMillError('step_import', 'FreeCAD helper returned an unexpected report',
                        {'report': raw})
    if not destination.is_file() or destination.stat().st_size <= 0:
        raise VoxelMillError('step_import', f'STL was not written: {destination}')

    triangle_count = int(raw['triangle_count'])
    if weld_tol > 0:
        triangle_count = int(apply_step_weld(destination, weld_tol, cancel=cancel)['triangle_count'])

    version = parse_freecad_version(raw.get('freecad_version'))
    version_warnings = freecad_version_warnings(raw.get('freecad_version'))
    for item in version_warnings:
        warnings.warn(item['message'], FreeCADVersionWarning, stacklevel=2)
    geometry_warnings = step_geometry_warnings(raw, linear)

    return {
        'input': str(source.resolve()),
        'output': str(destination),
        'engine': raw['engine'],
        'freecad_version': raw.get('freecad_version'),
        'freecad_version_string': format_freecad_version(version),
        'freecad_python_version': raw.get('python_version'),
        'warnings': version_warnings + geometry_warnings,
        'shape_valid': raw.get('shape_valid'),
        'invalid_faces': raw.get('invalid_faces') or [],
        'linear_deflection_mm': float(raw.get('linear_deflection_mm', linear)),
        'linear_deflection_source': limits['linear_source'],
        'angular_deflection_deg': float(raw.get('angular_deflection_deg', angular)),
        'angular_deflection_source': limits['angular_source'],
        'pixel_pitch_mm': limits['pixel_pitch_mm'],
        'weld_tolerance_mm': weld_tol,
        'triangle_count': triangle_count,
        'bounds': raw['bounds'],
        'elapsed_s': round(time.monotonic() - started, 3),
        'source_format': 'step',
    }


# ---------------------------------------------------------------------------
# OBJ and PLY triangle meshes (numpy and the standard library only)
# ---------------------------------------------------------------------------

#: Suffixes the mesh loader reads besides ``.stl``.
MESH_IMPORT_SUFFIXES = ('.obj', '.ply')
_PLY_TYPES = {
    'char': 'i1', 'int8': 'i1', 'uchar': 'u1', 'uint8': 'u1',
    'short': 'i2', 'int16': 'i2', 'ushort': 'u2', 'uint16': 'u2',
    'int': 'i4', 'int32': 'i4', 'uint': 'u4', 'uint32': 'u4',
    'float': 'f4', 'float32': 'f4', 'double': 'f8', 'float64': 'f8',
}
_PLY_FACE_NAMES = ('vertex_indices', 'vertex_index')


def _mesh_error(message: str, **details: Any) -> VoxelMillError:
    return VoxelMillError('mesh_import', message, details)


def _fan(polygons: list[list[int]]) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    for ring in polygons:
        first = ring[0]
        for index in range(1, len(ring) - 1):
            out.append((first, ring[index], ring[index + 1]))
    return out


def _finish_triangles(vertices: np.ndarray, faces: np.ndarray, label: str) -> np.ndarray:
    if len(vertices) == 0:
        raise _mesh_error(f'{label} has no vertices')
    if len(faces) == 0:
        raise _mesh_error(f'{label} has no faces')
    if faces.min() < 0 or faces.max() >= len(vertices):
        raise _mesh_error(f'{label} has a face index outside its {len(vertices)} vertices')
    if not np.all(np.isfinite(vertices)):
        raise _mesh_error(f'{label} has a non-finite vertex coordinate')
    return np.ascontiguousarray(vertices[faces], dtype=np.float32)


def read_obj(path: str | Path, cancel: CancellationToken | None = None) -> np.ndarray:
    """Triangles ``(n, 3, 3)`` of a Wavefront OBJ file.

    Reads ``v`` and ``f`` lines only: ``f`` accepts ``i``, ``i/t``, ``i//n``
    and ``i/t/n``, negative (relative) indices, and polygons (fan-triangulated).
    Groups, objects, normals, texture coordinates, materials and every other
    line are ignored, and all groups become one mesh.
    """
    source = Path(path)
    vertices: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    try:
        handle = source.open('r', encoding='utf-8', errors='replace')
    except OSError as exc:
        raise VoxelMillError('mesh_io', str(exc), {'path': str(source)}) from exc
    with handle:
        for number, line in enumerate(handle, 1):
            if number % 65536 == 0 and cancel is not None:
                cancel.check()
            text = line.strip()
            if not text or text[0] == '#':
                continue
            parts = text.split()
            keyword = parts[0]
            if keyword == 'v':
                try:
                    vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
                except (IndexError, ValueError) as exc:
                    raise _mesh_error(f'OBJ line {number}: bad vertex', path=str(source)) from exc
            elif keyword == 'f':
                if len(parts) < 4:
                    raise _mesh_error(f'OBJ line {number}: a face needs at least 3 vertices',
                                      path=str(source))
                ring = []
                for token in parts[1:]:
                    try:
                        index = int(token.split('/', 1)[0])
                    except ValueError as exc:
                        raise _mesh_error(f'OBJ line {number}: bad face index {token!r}',
                                          path=str(source)) from exc
                    if index == 0:
                        raise _mesh_error(f'OBJ line {number}: face index 0 is not valid',
                                          path=str(source))
                    ring.append(index - 1 if index > 0 else len(vertices) + index)
                first = ring[0]
                for position in range(1, len(ring) - 1):
                    triangles.append((first, ring[position], ring[position + 1]))
    if not vertices:
        raise _mesh_error('OBJ has no vertices', path=str(source))
    if not triangles:
        raise _mesh_error('OBJ has no faces', path=str(source))
    return _finish_triangles(np.asarray(vertices, dtype=np.float64),
                             np.asarray(triangles, dtype=np.int64), 'OBJ')


def _ply_header(data: bytes) -> tuple[str, list[dict[str, Any]], int]:
    """``(format, elements, data_offset)``; elements carry ordered properties."""
    marker = data.find(b'end_header')
    if marker < 0 or not data.startswith(b'ply'):
        raise _mesh_error('not a PLY file (no ply magic or no end_header)')
    end = data.find(b'\n', marker)
    if end < 0:
        raise _mesh_error('PLY header is not terminated')
    lines = data[:marker].decode('ascii', errors='replace').replace('\r', '').split('\n')
    if lines[0].strip() != 'ply':
        raise _mesh_error('not a PLY file (first line must be "ply")')
    fmt = None
    elements: list[dict[str, Any]] = []
    for raw in lines[1:]:
        fields = raw.split()
        if not fields or fields[0] in ('comment', 'obj_info'):
            continue
        if fields[0] == 'format':
            fmt = fields[1] if len(fields) > 1 else None
        elif fields[0] == 'element':
            try:
                elements.append({'name': fields[1], 'count': int(fields[2]), 'props': []})
            except (IndexError, ValueError) as exc:
                raise _mesh_error(f'PLY header: bad element line {raw!r}') from exc
        elif fields[0] == 'property':
            if not elements:
                raise _mesh_error('PLY header: property before any element')
            try:
                if fields[1] == 'list':
                    count_type, item_type = _PLY_TYPES[fields[2]], _PLY_TYPES[fields[3]]
                    elements[-1]['props'].append(
                        {'name': fields[4], 'list': True, 'count': count_type, 'item': item_type})
                else:
                    elements[-1]['props'].append(
                        {'name': fields[2], 'list': False, 'type': _PLY_TYPES[fields[1]]})
            except (IndexError, KeyError) as exc:
                raise _mesh_error(f'PLY header: bad property line {raw!r}') from exc
    if fmt not in ('ascii', 'binary_little_endian', 'binary_big_endian'):
        raise _mesh_error(f'PLY format {fmt!r} is not supported')
    return fmt, elements, end + 1


def _ply_vertices(columns: dict[str, np.ndarray]) -> np.ndarray:
    try:
        return np.column_stack([columns[axis].astype(np.float64) for axis in 'xyz'])
    except KeyError as exc:
        raise _mesh_error('PLY vertex element lacks x, y or z') from exc


def _ply_ascii(text: str, elements: list[dict[str, Any]]) -> tuple[np.ndarray, list[list[int]]]:
    lines = text.splitlines()
    position = 0
    vertices = None
    faces: list[list[int]] = []
    for element in elements:
        count = element['count']
        chunk = lines[position:position + count]
        if len(chunk) < count:
            raise _mesh_error(f'PLY ended inside element {element["name"]!r}')
        position += count
        props = element['props']
        scalar_only = not any(prop['list'] for prop in props)
        if element['name'] == 'vertex':
            if not scalar_only:
                raise _mesh_error('PLY vertex element has a list property')
            try:
                table = np.array(' '.join(chunk).split(), dtype=np.float64)
            except ValueError as exc:
                raise _mesh_error('PLY vertex data is not numeric') from exc
            if table.size != count * len(props):
                raise _mesh_error('PLY vertex rows do not match their property count')
            table = table.reshape(count, len(props))
            vertices = _ply_vertices({prop['name']: table[:, i] for i, prop in enumerate(props)})
        elif element['name'] == 'face':
            for line in chunk:
                tokens = line.split()
                cursor = 0
                try:
                    for prop in props:
                        if prop['list']:
                            size = int(tokens[cursor])
                            items = [int(token) for token in tokens[cursor + 1:cursor + 1 + size]]
                            if len(items) != size:
                                raise IndexError
                            cursor += 1 + size
                            if prop['name'] in _PLY_FACE_NAMES:
                                if size < 3:
                                    raise _mesh_error('PLY face with fewer than 3 vertices')
                                faces.append(items)
                        else:
                            cursor += 1
                except (IndexError, ValueError) as exc:
                    raise _mesh_error(f'PLY face row {line!r} is malformed') from exc
    if vertices is None:
        raise _mesh_error('PLY has no vertex element')
    return vertices, faces


def _ply_binary(data: bytes, offset: int, elements: list[dict[str, Any]],
                endian: str) -> tuple[np.ndarray, list[list[int]] | np.ndarray]:
    vertices = None
    faces: Any = []
    view = memoryview(data)
    pos = offset
    for element in elements:
        count = element['count']
        props = element['props']
        if not any(prop['list'] for prop in props):
            dtype = np.dtype([(prop['name'], endian + prop['type']) for prop in props])
            end = pos + dtype.itemsize * count
            if end > len(data):
                raise _mesh_error(f'PLY ended inside element {element["name"]!r}')
            if element['name'] == 'vertex':
                table = np.frombuffer(data, dtype=dtype, count=count, offset=pos)
                vertices = _ply_vertices({name: table[name] for name in dtype.names})
            pos = end
            continue
        wanted = element['name'] == 'face'
        fast = None
        first = props[0]
        if (wanted and count and first['list']
                and not any(prop['list'] for prop in props[1:])):
            # Faces of one size (all triangles, all quads) read as one array.
            count_dtype = np.dtype(endian + first['count'])
            if pos + count_dtype.itemsize > len(data):
                raise _mesh_error('PLY ended inside the face element')
            size = int(np.frombuffer(data, dtype=count_dtype, count=1, offset=pos)[0])
            if size >= 3:
                dtype = np.dtype([(first['name'] + '#n', count_dtype),
                                  (first['name'], endian + first['item'], (size,))]
                                 + [(prop['name'], endian + prop['type']) for prop in props[1:]])
                end = pos + dtype.itemsize * count
                if end <= len(data):
                    table = np.frombuffer(data, dtype=dtype, count=count, offset=pos)
                    if np.all(table[first['name'] + '#n'] == size):
                        fast = (table, first['name'], end)
        if fast is not None:
            table, name, end = fast
            if name in _PLY_FACE_NAMES:
                faces = np.asarray(table[name], dtype=np.int64)
            pos = end
            continue
        for _ in range(count):
            for prop in props:
                if prop['list']:
                    count_dtype = np.dtype(endian + prop['count'])
                    item_dtype = np.dtype(endian + prop['item'])
                    if pos + count_dtype.itemsize > len(data):
                        raise _mesh_error(f'PLY ended inside element {element["name"]!r}')
                    size = int(np.frombuffer(view, dtype=count_dtype, count=1, offset=pos)[0])
                    pos += count_dtype.itemsize
                    end = pos + size * item_dtype.itemsize
                    if size < 0 or end > len(data):
                        raise _mesh_error(f'PLY ended inside element {element["name"]!r}')
                    if wanted and prop['name'] in _PLY_FACE_NAMES:
                        if size < 3:
                            raise _mesh_error('PLY face with fewer than 3 vertices')
                        faces.append(np.frombuffer(view, dtype=item_dtype, count=size,
                                                   offset=pos).astype(np.int64).tolist())
                    pos = end
                else:
                    width = np.dtype(prop['type']).itemsize
                    pos += width
                    if pos > len(data):
                        raise _mesh_error(f'PLY ended inside element {element["name"]!r}')
    if vertices is None:
        raise _mesh_error('PLY has no vertex element')
    return vertices, faces


def read_ply(path: str | Path, cancel: CancellationToken | None = None) -> np.ndarray:
    """Triangles ``(n, 3, 3)`` of an ASCII or binary PLY file.

    Vertices need ``x``, ``y``, ``z`` (any scalar types, other properties are
    skipped); faces need a list property ``vertex_indices`` or ``vertex_index``
    of any integer types. Polygons are fan-triangulated; other elements are
    skipped.
    """
    source = Path(path)
    try:
        data = source.read_bytes()
    except OSError as exc:
        raise VoxelMillError('mesh_io', str(exc), {'path': str(source)}) from exc
    if cancel is not None:
        cancel.check()
    try:
        fmt, elements, offset = _ply_header(data)
        if fmt == 'ascii':
            vertices, faces = _ply_ascii(data[offset:].decode('ascii', errors='replace'), elements)
        else:
            vertices, faces = _ply_binary(
                data, offset, elements, '<' if fmt == 'binary_little_endian' else '>')
    except VoxelMillError as exc:
        exc.details.setdefault('path', str(source))
        raise
    if isinstance(faces, np.ndarray):
        array = faces
        if array.ndim != 2 or array.shape[0] == 0:
            raise _mesh_error('PLY has no faces', path=str(source))
        # Face-major order, the same as the polygon-by-polygon fan.
        indices = np.stack([array[:, [0, j, j + 1]] for j in range(1, array.shape[1] - 1)],
                           axis=1).reshape(-1, 3)
    else:
        indices = np.asarray(_fan(faces), dtype=np.int64).reshape(-1, 3)
    return _finish_triangles(vertices, indices, 'PLY')


def read_mesh_triangles(path: str | Path, cancel: CancellationToken | None = None) -> np.ndarray:
    """Triangles of an OBJ or PLY file, chosen by suffix and then by content."""
    source = Path(path)
    kind = sniff_mesh_format(source, content=True)
    if kind == 'obj':
        return read_obj(source, cancel)
    if kind == 'ply':
        return read_ply(source, cancel)
    raise _mesh_error(f'{source.name} is not an OBJ or PLY mesh', path=str(source))


def sniff_mesh_format(path: str | Path, content: bool = False) -> str | None:
    """``'obj'``, ``'ply'`` or ``None`` (STL or unknown) for ``path``.

    The suffix decides ``.obj`` / ``.ply``; otherwise the PLY magic is
    recognized, and with ``content`` an OBJ-looking first line too (only for
    a file that is not an STL), so a project that embedded such a file under
    an ``.stl`` member name still opens.
    """
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix == '.obj':
        return 'obj'
    if suffix == '.ply':
        return 'ply'
    try:
        with source.open('rb') as handle:
            head = handle.read(4096)
    except OSError:
        return None
    if head.startswith(b'ply\n') or head.startswith(b'ply\r\n'):
        return 'ply'
    if not content or head.startswith(b'solid'):
        return None
    try:
        text = head.decode('ascii')
    except UnicodeDecodeError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        return 'obj' if line.split()[0] in ('v', 'o', 'g', 'mtllib', 'vn', 'vt', 'f') else None
    return None
