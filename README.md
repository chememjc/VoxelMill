# VoxelMill

A staged Linux application for single-part resin-print preparation. Open work before the first stable release (bugs, performance, architecture and the feature backlog) is tracked in [ISSUES.md](ISSUES.md).

v0.7.2 (beta) keeps a Python CLI and optional GUI, with hot geometry and raster
work in the C++ `_native` kernels. Portable builds: Linux x86_64 AppImage, two
thin macOS DMGs (Intel and Apple Silicon), and a Windows x64 zip. See
[docs/packaging.md](docs/packaging.md) and [docs/platforms.md](docs/platforms.md).
What will stay stable from 1.0 on is in [docs/stability.md](docs/stability.md).
Changes by release are in [CHANGELOG.md](CHANGELOG.md).

An island (a patch of a layer with nothing under it) cannot print in resin, so
each one must be supported or removed. `island_handling` decides which: the
`keepout` mode (the anatomical class's default) removes islands that would join
the part within 0.2 mm and islands in keep-outs, and supports the rest; the
`physical` mode supports every island it can reach; `off` supports only.
`--truncation-stl` writes what was removed, and the editor shows it under
Verification > Show Island Truncations.... See
[anatomical-models.md](docs/anatomical-models.md) and
[configuration.md](docs/configuration.md#island-handling).

## Install (beta binaries)

Download the matching asset from the [GitHub Releases](https://github.com/chememjc/VoxelMill/releases) page.
The latest [verification record](reports/releases/v0.7.2.md) (0.7.2) documents artifact
provenance, per-platform acceptance and coverage limits; earlier releases are
under [reports/releases/](reports/releases/).

**Linux x86_64**

```sh
chmod +x VoxelMill-0.7.2-linux-x86_64.AppImage
./VoxelMill-0.7.2-linux-x86_64.AppImage --help
./VoxelMill-0.7.2-linux-x86_64.AppImage gui
```

The editor needs host OpenGL and X11 or Wayland.

**macOS** -- Intel (`VoxelMill-0.7.2-macos-x86_64.dmg`) or Apple Silicon (`VoxelMill-0.7.2-macos-arm64.dmg`). Copy `VoxelMill.app` to Applications. The build is unsigned, so clear quarantine once:

```sh
xattr -dr com.apple.quarantine /Applications/VoxelMill.app
open /Applications/VoxelMill.app
```

If macOS still blocks it: System Settings → Privacy & Security → Open Anyway.

**Windows x64** -- unzip `VoxelMill-0.7.2-windows-x64.zip` and run `VoxelMill\VoxelMill.exe` (CLI subcommands work from that same exe). SmartScreen may warn; Open anyway.

The editor's **Configuration** menu includes dedicated **Printer**, **Resin**,
and **Support** editors with portable configuration saves. The support editor
renders an example attachment array as dimensions change. Primary part-to-part
supports are on by default and have an adjustable routing preference.
Braces descend at 45° by default from each support shoulder, with independent diameter,
vertical spacing (5 mm), neighbour reach, and maximum diagonal length (30 mm).
They connect only to grounded supports or new plate feet, never model parts;
the Setup checkbox `brace_model_pillars` also lets them join pillars that stand
on the model.
Since 0.5.4, brace destinations (`supports`, `base`, or `both`), branch angle,
single/alternating/X patterns, per-node connection limits, minimum origin
height, and azimuth are configurable. The Support editor puts these controls
on its Bracing tab and includes a separate Part-to-part tab with an explicit
model-gap example action.
Supports land on a selectable base --
default porous `grid`, the original convex `plate`, bare `none` feet, per-foot
`pad` or `skate` shapes, a spanning-tree `skeleton`, or a `hex` lattice,
with an undercut pry lip on the outer edge by default (`support.base_edge_slope_deg`, a signed angle from vertical for every base including `plate`: -30 by default, so the top keeps its footprint and the bottom is pulled in; positive chamfers, 0 is vertical; `support.base_min_foot_mm` keeps thin perimeter feet) -- and each reports its own measured
contact area, open area and resin volume. Tree supports can stand on a trunk
thicker than their branches (`support.trunk_diameter_mm`, 1.2 mm by default).
The `prepare` report splits cured resin into model, supports and total, in mL,
and in grams when the resin profile sets a density (`slice` gives the total).
The tool strip has **Supports** and **Base** toggles (also View > Show Supports,
Ctrl+Shift+U, and Show Base, Ctrl+Shift+B); with supports hidden, the view shows
only the attachments: tip cones, contact balls at the real contact diameter and
model-anchor touch points. The active tool is a solid blue button, in the light,
dark and system themes, and the theme and both toggles are remembered.
Layer images land on the same pixels as CHITUBOX (`printer.raster_phase_px`;
`[0, 0]` reproduces 0.6.6), and the last layer of a slice is always lit.
`printer.output_formats` is enforced: CTB export needs a printer profile that
lists `ctb`, and the Mars 5 Ultra profile lists `goo` only. STEP import
(`import-step`, File > Import STEP) needs FreeCAD 26.3 or later.
`repair.remove_tiny_features` and `repair.auto_drain_holes` drop stray shells
and drill a drain and vent into each sealed chamber of the model. Settings
files are schema version 4 and older files upgrade on load.
Since 0.7.2 supports default to a 0.30 mm contact with no break-point ball, touch the model
only at their contact (a colliding support tilts or slides first), and every layer is audited
for supports inside the model. Tasks > Printer... (or `voxelmill printer ...`) discovers and
controls a Mars 5 Ultra over a native network link with live video, and large exact unions and
the editor's exports run in crash-safe child processes.
All settings and file operations are also available from the CLI;
`voxelmill support-example --output example.stl` exports the same illustrative
array. See [GUI workflows](docs/gui.md) and
[CLI options](docs/cli.md).

Development setup (Python 3.10+, CMake, C++17 compiler):

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install pybind11==3.0.4 scikit-build-core==0.11.6 manifold3d==3.3.2 tomli==2.2.1
.venv/bin/python -m pip install --no-build-isolation -e '.[test]'
.venv/bin/python -m pytest
.venv/bin/voxelmill --help
```

Original files in `inputstl/` and the reference GOO are immutable. Generated files belong under `output/` and are excluded from source control. Small generic test shapes live in `fixtures/shapes/` and are committed; `scripts/make_test_shapes.py` regenerates them reproducibly and `fixtures/shapes/README.md` says what each one is for. The default printer is Mars 5 Ultra; the resin defaults are the user's Sunlu ABS-like gray process, not the reference GOO's settings.

The optional editor needs the GUI extras, for example `pip install -e
'.[gui,test]'`. Its real-render test additionally needs `xvfb-run`, and skips
cleanly without it.

## License

VoxelMill is [MIT licensed](LICENSE). Every file in this repository is original
work; no third-party source is vendored in.

The libraries VoxelMill depends on, links against and bundles into an AppImage
keep their own licenses. All of them are permissive or dynamically linked, and
none conflicts with MIT. [`licenses/THIRD-PARTY.md`](licenses/THIRD-PARTY.md)
inventories every one with its license text and the obligations it places on a
redistributor; [`docs/packaging.md`](docs/packaging.md) has the checklist for
shipping a binary image.

## Documentation

| Page | What it covers |
| --- | --- |
| [cli.md](docs/cli.md) | Every command, option and exit code. |
| [examples.md](docs/examples.md) | Worked runs, including how to read a failing report. |
| [configuration.md](docs/configuration.md) | Profiles, resolved settings and `.voxmil` projects. |
| [profiles.md](docs/profiles.md) | Profile discovery, provenance, comparison and resin binding. |
| [support-presets.md](docs/support-presets.md) | Named presets of every kind (support, process, island handling, model class) and the user preset store. |
| [anatomical-models.md](docs/anatomical-models.md) | CT and anatomical prints: the model class, plate-first routing, keep-outs, island support and truncation, the validation profile, reslice and tree export. |
| [geometry.md](docs/geometry.md) | Coordinates, placement, orientation ranking, repair and support primitives. |
| [algorithms.md](docs/algorithms.md) | What each analysis computes, assumes and cannot conclude. |
| [performance.md](docs/performance.md) | Benchmarks, large-mesh timings and refuted optimization ideas. |
| [calibration.md](docs/calibration.md) | Which numbers are measured and which await a real print. |
| [troubleshooting.md](docs/troubleshooting.md) | Named failures and what to do about them. |
| [architecture.md](docs/architecture.md) | File layout and per-function reference. |
| [gui.md](docs/gui.md) | Editor controls, manual workflows and export behavior. |
| [packaging.md](docs/packaging.md) | AppImage staging and a relocatable CPython bundle. |
| [goo-format.md](docs/goo-format.md), [sdcp.md](docs/sdcp.md) | Format and protocol references. |
| [goo-header-fix.md](docs/goo-header-fix.md) | Repair a GOO from 0.6.4 or older whose plate does not lift. |

`gotchas.md` is the verified lessons log: read it before changing the
rasterizer, the drainage analysis, the GUI tests or the native build.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the style, the tests, and why the
Python and C++ split falls where it does. [SECURITY.md](SECURITY.md) explains
what to do about a vulnerability, and what the real attack surface is, which
for a desktop tool is the files it parses. The
[code of conduct](CODE_OF_CONDUCT.md) is one sentence long.

## Measurement scripts

These answer questions about the program rather than doing work for a print.
None of them exports anything, changes a setting or contacts a printer.

| Script | Question it answers |
| --- | --- |
| `scripts/benchmark.py` | Runtime and peak RSS per scenario, each in a fresh process; `--baseline` is the regression gate. |
| `scripts/routing_probe.py` | Why `route_contacts` rejected each contact, and what a candidate fix would recover. Takes an STL or a `.voxmil` project. |
| `scripts/resize_benchmark.py` | How long a dock-separator drag takes in the real editor and how many VTK renders it costs; see [performance.md](docs/performance.md#dock-separator-drags-2026-09-28). |
| `scripts/ingestion_probe.py` | Tier 0 ingestion prerequisites on a real part, with no repair or export. |
| `scripts/goo_diff.py` | Categorised, streaming diff of two GOO files: header, records, blobs, optional image IoU; `--images` also reports the pixel position of one file against the other. |
| `scripts/goo_orientation_check.py` | Which axis flip of our own raster matches a reference GOO's stored pixels. |
| `scripts/inventory.py`, `scripts/sample_placements.py` | Mesh inventory and placement results over the immutable originals. |

Their reports live under `reports/`, which is committed, unlike `output/`.

Run the tests with `.venv/bin/python -m pytest -q`. The full-resolution suite
over the immutable originals is opt-in:
`VOXELMILL_SAMPLES=1 .venv/bin/python -m pytest -q -m samples`.

For a release or performance change, run the tests and the isolated-process
benchmark gate together:

```sh
.venv/bin/python scripts/check.py
```

A relocatable AppImage (CLI or editor) is built by
`scripts/build_appimage.py` (or the thin wrapper `scripts/make_appimage.sh`);
see [packaging.md](docs/packaging.md).

This compares against `reports/bench/baseline.json` and writes the measurement to
`output/benchmark-check.json`. `--samples` opts into full original fixtures and
sample benchmarks; `--skip-benchmark` performs only the tests. See
[portable support presets](docs/support-presets.md) and
[complete CLI/GUI operation options](docs/gui.md#complete-operation-options)
for the new workflows. A saved GUI project can be prepared headlessly with
`voxelmill prepare edited.voxmil --output supported.stl`.
