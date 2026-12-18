"""Find the FFmpeg libraries that the printer camera decodes with.

VoxelMill ships no FFmpeg of its own. PySide6 (6.8 and later) bundles
FFmpeg 7.1 for Qt Multimedia, and ``_native.video`` loads those libraries at
run time, by absolute path, only while live video is on. This module finds
them; ``ensure_loaded()`` hands the paths to the native loader.

Search order (the first directory holding a complete set wins):

1. ``$VOXELMILL_FFMPEG_DIR``
2. the PySide6 package directory and its ``Qt/lib`` (located without
   importing PySide6)
3. ``sys._MEIPASS`` (PyInstaller bundles): the root, ``PySide6`` and
   ``PySide6/Qt/lib``
4. ``$APPDIR`` (AppImage): the root and ``usr/lib``

A complete set is avutil, avcodec and swscale of one FFmpeg major
(swresample too when present: avcodec links it). File names follow the
platform: ``libavcodec.so.61`` on Linux, ``libavcodec.61.dylib`` on macOS,
``avcodec-61.dll`` on Windows. FFmpeg 7.x is preferred over 6.x; the native
loader re-checks the versions (avcodec 60/61, avutil 58/59, swscale 7/8).

The simulator's test stream ``data/sim_video.h264`` (64x48, 15 fps, 6 s,
90 frames, an IDR every second, about 18 KB, constrained baseline, no SEI)
was generated once with FFmpeg 4.4.2 and libx264::

    ffmpeg -f lavfi -i testsrc2=size=64x48:rate=15:duration=6 \\
        -c:v libx264 -profile:v baseline -preset veryslow -tune zerolatency \\
        -crf 14 -g 15 -keyint_min 15 -sc_threshold 0 -pix_fmt yuv420p \\
        -bsf:v filter_units=remove_types=6 -f h264 sim_video.h264
"""
from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# FFmpeg release -> library majors, newest first.
FFMPEG_SETS: tuple[tuple[str, dict[str, int]], ...] = (
    ("7", {"avutil": 59, "avcodec": 61, "swscale": 8, "swresample": 5}),
    ("6", {"avutil": 58, "avcodec": 60, "swscale": 7, "swresample": 4}),
)
REQUIRED = ("avutil", "avcodec", "swscale")
OPTIONAL = ("swresample",)

SIM_VIDEO = Path(__file__).resolve().parent / "data" / "sim_video.h264"


@dataclass(frozen=True)
class FfmpegLibraries:
    """One complete set of FFmpeg libraries in one directory."""

    directory: str
    release: str                                   # "7" or "6"
    paths: dict[str, str] = field(default_factory=dict)   # name -> absolute path


def library_name(name: str, major: int, platform: str | None = None) -> str:
    """Platform file name of one FFmpeg library, e.g. libavcodec.so.61."""
    platform = platform or sys.platform
    if platform.startswith("win"):
        return f"{name}-{major}.dll"
    if platform == "darwin":
        return f"lib{name}.{major}.dylib"
    return f"lib{name}.so.{major}"


def _pyside6_dir() -> Path | None:
    # find_spec does not import the package (PySide6 is heavy and may be
    # broken in a headless environment); it only locates it.
    try:
        spec = importlib.util.find_spec("PySide6")
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    if spec.submodule_search_locations:
        for location in spec.submodule_search_locations:
            return Path(location)
    if spec.origin:
        return Path(spec.origin).parent
    return None


def candidate_dirs() -> list[Path]:
    """Directories searched, in order, without duplicates."""
    dirs: list[Path] = []
    env = os.environ.get("VOXELMILL_FFMPEG_DIR")
    if env:
        dirs.append(Path(env))
    pyside = _pyside6_dir()
    if pyside is not None:
        dirs += [pyside, pyside / "Qt" / "lib"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        root = Path(meipass)
        dirs += [root, root / "PySide6", root / "PySide6" / "Qt" / "lib"]
    appdir = os.environ.get("APPDIR")
    if appdir:
        dirs += [Path(appdir), Path(appdir) / "usr" / "lib"]
    seen: set[str] = set()
    unique: list[Path] = []
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen:
            seen.add(key)
            unique.append(Path(os.path.abspath(d)))
    return unique


def find_in(directory: Path, platform: str | None = None) -> FfmpegLibraries | None:
    """The newest complete FFmpeg set in ``directory``, or None."""
    if not directory.is_dir():
        return None
    for release, majors in FFMPEG_SETS:
        paths: dict[str, str] = {}
        for name in REQUIRED + OPTIONAL:
            candidate = directory / library_name(name, majors[name], platform)
            if candidate.is_file():
                paths[name] = str(candidate)
        if all(name in paths for name in REQUIRED):
            return FfmpegLibraries(str(directory), release, paths)
    return None


def locate() -> FfmpegLibraries | None:
    """The first complete set along the search order, or None."""
    for directory in candidate_dirs():
        found = find_in(directory)
        if found is not None:
            return found
    return None


def _video_module() -> Any:
    native = importlib.import_module(f"{__package__}._native")
    video = getattr(native, "video", None)
    if video is None:
        raise ImportError("this build of voxelmill._native has no video support")
    return video


def ensure_loaded() -> dict[str, Any]:
    """Locate FFmpeg and load it into ``_native.video``; never raises.

    Returns the native probe dict (``available``, ``reason``, ``versions``,
    ``paths``, ``attempted``) plus ``searched``: the directories tried.
    """
    searched = [str(d) for d in candidate_dirs()]
    try:
        video = _video_module()
    except ImportError as exc:
        return {"available": False, "reason": str(exc), "versions": {}, "paths": {},
                "attempted": False, "searched": searched}
    probe = dict(video.ffmpeg_probe())
    if not probe.get("available"):
        found = locate()
        if found is None:
            names = ", ".join(library_name(n, FFMPEG_SETS[0][1][n]) for n in REQUIRED)
            probe = dict(probe)
            probe["reason"] = (f"FFmpeg libraries ({names}) not found; install PySide6 6.8 or later "
                               "or set VOXELMILL_FFMPEG_DIR")
        else:
            probe = dict(video.ffmpeg_load(found.paths))
    probe["searched"] = searched
    return probe


def sim_video_path() -> Path:
    """The simulator's packaged H.264 test stream."""
    return SIM_VIDEO
