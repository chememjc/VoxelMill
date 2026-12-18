# Packaging

## AppImage

`scripts/build_appimage.py` stages a relocatable AppDir and, with
`appimagetool`, packs `output/appimage/VoxelMill-x86_64.AppImage`.
`scripts/make_appimage.sh` is a thin wrapper that picks the project venv
Python when present and forwards every argument to `build_appimage.py`.

The project virtualenv is not relocatable: `/.venv/bin/python3` is a symlink
to `/usr/bin/python3`. The stager therefore copies CPython, the stdlib,
VoxelMill, and the runtime site-packages into `AppDir/usr`. `AppRun` sets
`PYTHONHOME` and `PYTHONNOUSERSITE` so a host venv cannot leak in. It first
saves the caller's `LD_LIBRARY_PATH`, `PYTHONHOME`, `PYTHONPATH`,
`PYTHONNOUSERSITE`, `QT_PLUGIN_PATH` and `QT_QPA_PLATFORM_PLUGIN_PATH` as
`VOXELMILL_ORIG_<VAR>` (`__VOXELMILL_UNSET__` means it was unset; the guard
`VOXELMILL_ORIG_SAVED` keeps nested launches from saving the overrides), and
`voxelmill.childenv.clean_env` gives them back to FreeCAD and post-slice
hooks. Without that, FreeCAD's `freecadcmd` loaded the bundled libstdc++ and
failed with `GLIBCXX_3.4.31 not found` (0.7.0). Keep the variable list in
`AppRun` in step with `childenv.APPRUN_VARS`.

### FFmpeg for the printer camera

Live video decodes with the FFmpeg libraries that PySide6 ships for Qt Multimedia (7.1 in PySide6
6.8-6.11, 9.0 in 6.12); VoxelMill builds no FFmpeg and `_native.video` loads the libraries at run
time, by absolute path, behind a version gate (avcodec 60-63, avutil 58-61, swscale 7-10).
`voxelmill.ffmpeg_locate` finds them: `$VOXELMILL_FFMPEG_DIR`, the PySide6 package directory,
`sys._MEIPASS` (PyInstaller) and `$APPDIR` (AppImage).

- **AppImage.** `build_appimage.py` copies PySide6 whole, so the libraries come with it. On Linux
  PySide6 6.12's FFmpeg also loads Qt Multimedia, which needs `libEGL`, `libva2`, `libva-drm2` and
  `libpulse0` from the host.
- **Windows and macOS (PyInstaller).** The Qt hooks collect PySide6's FFmpeg only for an app that
  imports QtMultimedia, so `packaging/pyinstaller.spec` runs the same `ffmpeg_locate.locate()` the
  app uses, adds the set at the bundle root (`.`), and stops the build when none is found.
- **The simulator's test stream.** `src/voxelmill/data/sim_video.h264` (64x48, 15 fps, 6 s, about
  18 KB, constrained baseline) is a packaged data file; the exact `ffmpeg ... libx264` command that
  generated it is in the docstring of `ffmpeg_locate.py`. It is not regenerated at build time.
- **macOS local network.** The spec's `info_plist` declares `NSLocalNetworkUsageDescription`, so
  the system asks once before VoxelMill talks to the printer.

### The release smoke and `selftest`

The release workflow runs, on the frozen AppImage, macOS app and Windows build: `--version`,
`inspect`, `prepare`, `slice` and `verify` on the cube, and then the hidden `selftest --json`. It
checks the memory probe, a union in the isolated boolean worker (the bundle re-launching itself),
FFmpeg decoding of the packaged stream through the printer simulator, and a simulator connection;
exit 1 fails the build. Only the headless Linux runner may retry with `--allow-missing-ffmpeg`,
and only when the FFmpeg libraries were found but cannot load (no libGL); a bundle with no FFmpeg at
all fails. The Linux runner installs the GL, EGL, VA-API and PulseAudio runtime so the decode check
normally runs for real.

Linux x86_64 AppImage, macOS DMGs, and the Windows zip are built on GitHub
Actions from tag `v0.*` (workflow
[`.github/workflows/release.yml`](../.github/workflows/release.yml); see
also [`platforms.md`](platforms.md)). Rehearse with `workflow_dispatch`
before tagging.

## macOS and Windows portables (PyInstaller)

Linux stays on the AppImage path above. macOS and Windows use
`packaging/pyinstaller.spec` via `scripts/build_pyinstaller.py` (no
Homebrew). Output is under `output/portable/`.

- **Two thin Mac DMGs**, not a universal2 binary: VTK and PySide6 wheels are
  architecture-specific, so Actions builds arm64 on `macos-15` and x86_64 on
  `macos-15-intel`, each producing its own `.app` then `hdiutil` DMG.
- **Unsigned.** After download, clear Gatekeeper quarantine before first open:

  ```sh
  xattr -dr com.apple.quarantine /path/to/VoxelMill.app
  # or on the DMG mount / copied app
  ```

- **Windows:** unzip `VoxelMill-windows-x64.zip` and run `VoxelMill.exe`
  (`console=True` so `VoxelMill.exe prepare ...` and other CLI subcommands work).

### Icons

The SVG artwork in `icons/` is canonical. Run
`.venv/bin/python scripts/generate_icons.py` after changing it; the script uses
QtSvg to render dark full-color, light, and symbolic variants at the distributed
hicolor sizes (16 through 512 px plus 1024 px) and copies the dark 256 px image
to the AppImage desktop fallback and package data, and writes
`packaging/voxelmill.icns` (macOS `.app` / Finder / Dock) plus
`packaging/voxelmill.ico` (Windows exe). The dark full-color variant
is the application default; symbolic artwork is intended for small or visually
busy contexts. `scripts/generate_icons.py --check` verifies that generated files
match the canonical SVGs without rewriting them.

`build_appimage.py` stages the dark icon as the AppImage root icon and copies
the complete hicolor tree, including scalable SVGs, under
`usr/share/icons/hicolor`. This lets desktop environments select a native
resolution while retaining the 256 px fallback.

```sh
# Fast CLI-only image for tests and headless machines
.venv/bin/python scripts/build_appimage.py --cli-only --stage-only \
  --appdir output/appimage/VoxelMill.AppDir
# Same via the wrapper:
# scripts/make_appimage.sh --cli-only --stage-only --appdir output/appimage/VoxelMill.AppDir

# Full editor (includes PySide6 and VTK; ~406 MiB packed). The gui extra
# excludes PySide6 6.12.0, whose Signal.emit corrupts the heap; a build venv
# that holds 6.12.0 must move to 6.12.1 or later (see VM-126 in ISSUES.md).
curl -L -o packaging/appimage/appimagetool \
  https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
chmod +x packaging/appimage/appimagetool
.venv/bin/python scripts/build_appimage.py
./output/appimage/VoxelMill-x86_64.AppImage --help
./output/appimage/VoxelMill-x86_64.AppImage gui part.stl
```

All path arguments are resolved before the stager runs its verification child
from `/tmp`. Relative `--appdir`, `--output`, `--tool`, and
`--native-extension` paths are interpreted relative to the directory where
`build_appimage.py` was invoked, rather than a later subprocess directory.

### CPU-only release build

The active development extension may have CUDA enabled. Do not replace it just
to build a portable release: a running Python process can still have that file
mapped. Build a separate CPU extension and select it explicitly when staging:

```sh
cmake -S . -B build/appimage-cpu -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -Dpybind11_DIR="$(.venv/bin/python -c 'import pybind11; print(pybind11.get_cmake_dir())')" \
  -DCMAKE_CUDA_COMPILER=
cmake --build build/appimage-cpu -j2

APPIMAGE_EXTRACT_AND_RUN=1 .venv/bin/python scripts/build_appimage.py \
  --appdir output/appimage-071/VoxelMill.AppDir \
  --output output/appimage-071/VoxelMill-0.7.1-linux-x86_64.AppImage \
  --tool packaging/appimage/appimagetool \
  --native-extension build/appimage-cpu/_native.cpython-310-x86_64-linux-gnu.so
```

Set `CMAKE_BUILD_TYPE=Release` as shown: without it CMake compiles with no
optimisation, while the wheel builds take `Release` from `pyproject.toml`.

`--native-extension` validates the extension filename, removes any native
module copied from the active environment, and stages the named file before
the isolated import check. Use the extension suffix produced by the build's
Python when it differs from the example. Acceptance also requires the bundled
runtime to report `CUDA compiled=false`.

### Linux artifact acceptance

Run the reusable acceptance test against the packed artifact, outside a
development environment. Actual rendering uses Xvfb and may need to run
outside a restricted execution sandbox:

```sh
.venv/bin/python scripts/appimage_acceptance.py \
  output/appimage-071/VoxelMill-0.7.1-linux-x86_64.AppImage \
  --output-dir output/appimage-071/acceptance-final \
  --expected-version 0.7.1 --support-options
```

For an artifact downloaded from the tagged release, use a new evidence
directory and record the workflow run that produced it:

```sh
mkdir -p /tmp/voxelmill-v0.7.1
gh release download v0.7.1 \
  --pattern 'VoxelMill-0.7.1-linux-x86_64.AppImage' \
  --dir /tmp/voxelmill-v0.7.1
.venv/bin/python scripts/appimage_acceptance.py \
  /tmp/voxelmill-v0.7.1/VoxelMill-0.7.1-linux-x86_64.AppImage \
  --output-dir output/appimage-071/published-acceptance \
  --expected-version 0.7.1 --support-options \
  --workflow-url https://github.com/OWNER/REPOSITORY/actions/runs/RUN_ID
```

`--freecad PATH` (default `$VOXELMILL_FREECAD`) names a FreeCAD binary or
AppImage for the STEP case, which imports a STEP, an OBJ and a PLY through the
built image; without one the case is skipped with a note in `acceptance.json`.

The runner clears only files it owns in the selected output directory, so
stale outputs cannot satisfy a rerun. It records the artifact SHA-256 and
verifies:

- version, startup, model inspection, configuration defaults, preparation,
  support regeneration, project save/reopen, slicing, and standalone decoded
  validation;
- that imports and the CPU native extension come from the extracted AppImage,
  never the checkout or active virtualenv;
- downward braces and grounded support routes, zero raster islands, layer
  connectivity and overlap, and decoded-pixel parity;
- exact reopening of the prepared STL as one manifold component wholly at or
  above the plate; and
- a real Qt/VTK framebuffer, a nonempty layer preview, and settings preserved
  after the GUI project is reopened.

Preparation deliberately skips its expensive drainage and void analyses and
uses an explicitly warned export so the harness can inspect the resulting
artifact. That warning is retained in `prepare.json`; it does not relax the
route, island, exact-mesh, render, or pixel checks. Slicing and standalone
verification run their own checks, and warning diagnostics remain in their
reports. `--skip-gui` exists only to record unavailable render coverage; it is
not sufficient for release acceptance.

The concrete v0.5.4 commands, checksum, results, warnings, and unavailable
platform or physical-print coverage are recorded in
[`reports/releases/v0.5.4.md`](../reports/releases/v0.5.4.md).

`--cli-only` omits VTK and PySide6. The editor then fails at import with a
missing-module error rather than a missing system package. A CLI-only image
was smoke-tested at v0.3.0 (`--version` reports the package version; the staged
`voxelmill._native` exposes `extract_runs` and `distance_transform_edt`).

A full editor image (the default, without `--cli-only`) opens the GUI when
double-clicked or when given a single existing file: empty argv (and a single
existing file path) rewrites to `gui` when the binary is frozen or PySide6
imports. `--help`, `prepare`, `slice` and the other subcommands stay CLI. A
CLI-only image has no PySide6 tree, so AppRun does not rewrite the argument
list.

On Windows VirtualBox guests, launching the editor sets `QT_OPENGL=software`
(and `LIBGL_ALWAYS_SOFTWARE`) before `QApplication` when the `VBoxGuest`
service is present. Real GPUs and an already-set `QT_OPENGL` are unchanged.

That variable redirects **Qt's** rendering to the Mesa `opengl32sw.dll`
PySide6 ships; VTK still builds its own context against the system
`opengl32`, which in a guest without 3D acceleration is Microsoft's GDI
generic OpenGL 1.1. Triangles, text and 2D glyphs render there, but a
polydata holding several line cells renders only its first, so anything drawn
with lines gives each cell its own actor. See `gotchas.md`.

The desktop file uses `Exec=voxelmill %F` and `Terminal=false`. Host OpenGL /
X11 or Wayland libraries are still required for the editor; they are not
bundled. Qt WebEngine and QML are omitted from the image.

CUDA is not bundled. The image uses the CPU morphology fallback unless the
host has a compatible driver and the native extension was built with CUDA.
Release configures should leave `nvcc` out of the link line so the artifact
does not carry the CUDA Toolkit EULA.

A clean CMake reconfigure needs the venv pybind11:

```sh
cmake -S . -B build/check -Dpybind11_DIR="$(.venv/bin/python -c 'import pybind11; print(pybind11.get_cmake_dir())')"
```

System pybind11 2.9 is rejected; without this path CUDA detection never runs.

## Licensing obligations of a distributed image

VoxelMill is MIT licensed ([`../LICENSE`](../LICENSE)). The AppImage, unlike the
source tree, also carries third-party binaries, and two of them are LGPL. The
full inventory and the reasoning behind each obligation is
[`../licenses/THIRD-PARTY.md`](../licenses/THIRD-PARTY.md); this section is the
operational checklist.

`stage_appdir()` calls `stage_licenses()`, which copies `LICENSE` and the whole
`licenses/` tree to `usr/share/doc/voxelmill/` in the AppDir. Each bundled
package's own `*.dist-info` directory, carrying its upstream notice, is copied
next to the package by `_copy_imported()`. Between them, every permissive
component's "reproduce the notice" requirement is met with no manual step.

FFmpeg (the build Qt ships inside PySide6, LGPL-2.1-or-later) is loaded at run time and bundled
unmodified in the Windows and macOS builds and the AppImage; see
[`../licenses/THIRD-PARTY.md`](../licenses/THIRD-PARTY.md). It adds a notice and a source pointer
but no build step.

Qt, reached through PySide6, is LGPL v3 and needs three things the build cannot
do on its own:

- **Say so.** The About dialog and the release notes must state that the
  application uses Qt via PySide6 under the LGPL v3, naming the bundled Qt
  version, and note that Qt is a trademark of The Qt Company.
- **Offer the source.** Point recipients at <https://download.qt.io/archive/qt/>
  with the bundled version number. Mirroring it yourself is not required.
- **Preserve relinking.** LGPL §4(d) requires that a user be able to substitute
  their own build of the library. This works today because PySide6 and Qt are
  loaded dynamically by the Python import system, and it must stay that way:
  do not statically link Qt, and do not strip the bundled Qt libraries beyond
  what upstream ships. The supported procedure is

  ```sh
  ./VoxelMill-x86_64.AppImage --appimage-extract
  # replace the Qt libraries under squashfs-root/usr/lib/python3.10/site-packages/PySide6/
  ./squashfs-root/AppRun
  ```

One build-time caution. When CMake finds `nvcc`, the CUDA runtime is linked
**statically** into `_native.so`, which puts NVIDIA object code inside the
image under the CUDA Toolkit EULA rather than under the MIT license. For a
release artifact that carries no NVIDIA terms at all, build on a machine
without CUDA or configure with `-DCMAKE_CUDA_COMPILER=`; the CPU morphology
fallback covers the loss.


For the configurable support controls in 0.5.4, add `--support-options` to
`scripts/appimage_acceptance.py`. This exercises all three brace destination
modes, density and angle edits, alternating and X patterns, the tree-junction
preview, and enabled/disabled model anchors using the extracted application's
Python, Qt, and VTK. It also checks support preset/project round trips and saves
rendered PNGs beside `acceptance.json`. See the
[local support-update verification](../reports/support-options-local.md).
