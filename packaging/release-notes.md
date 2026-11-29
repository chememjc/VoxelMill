Beta {version}: portable Linux / macOS / Windows builds. Unsigned. A bug-fix update to 0.6.2. The 0.6.2 changes are listed below it.

## New in 0.6.3

- **Plate routes stay inside the usable plate.** A route that went around the part could stand its pillar in the edge-clearance band, which then failed the plate fit with `no_feasible_placement` on anatomical exports. Routes now keep the whole pillar inside the band.
- **Plate routes land vertically.** A route whose last leg reached the plate at an angle left part of its cylinder below the plate, which also failed the plate fit. Each plate route now ends in a short vertical foot.
- **Clearing paint.** `prepare --clear-paint all` (or `blocked`, `enforced`) drops the paint stored in an input project or given by `--paint`; with `--project` the cleared project is saved. The editor has a **Clear all paint on the plate** button beside the per-part buttons, and each clear is one undo step.
- **Saving projects on Windows.** Saving a project failed on Windows with `Bad file descriptor`. This affected `prepare --project`, `reslice --save-project` and saving from the editor. It now works.
- **Paint applies in every model class.** Blocked paint keeps contacts and model anchors off the painted faces for `mechanical` and `anatomical` parts alike, as in 0.6.2.

Mechanical (default) exports route exactly as in 0.6.2.

## Changes in 0.6.2

### Anatomical models

- **Model class.** `--model-class anatomical` (a dropdown on the Setup page) sets the support, island and validation values suited to CT and sculpted parts: plate-first routing, shared trunks, island thresholds with up to 10 convergent passes, short-gap pillars and the display-model validation profile. Settings you give yourself still win, and the report lists what the class applied. `mechanical` (the default) changes nothing. See `docs/anatomical-models.md`.
- **Process shortcuts.** `--exposure-s`, `--bottom-exposure-s`, `--bottom-layers`, `--transition-layers` and `--rest-s` set the matching process keys.

### Supports

- **Plate-first routing.** `--model-anchor-policy last_resort` tries a vertical pillar, an elbow, a multi-segment route around the part and a link to an existing trunk before standing a support on the model; `forbid` never anchors on the model and reports the contact unroutable. The report counts contacts per routing level and anchors by reason, and the editor can colour model anchors by reason.
- **Keep-out meshes.** `--keepout-mesh PATH[:margin_mm[:mode]]` keeps contacts, anchors or both out of a mesh such as a lumen, with a margin. Add and remove them from the editor's new Supports menu. They are saved in projects.
- **Short-gap pillars.** Where a gap is too short for two tips, one solid pillar fused into both surfaces holds the island. Off by default, because it welds narrow gaps in mechanical parts.

### Islands

- **Fewer islands survive to the print.** Island correction fed back at most 128 islands per pass however many there were; it now handles thousands. A contact you removed or a region you painted is no longer undone by island correction, and the islands it leaves are reported. Small islands can be left alone below an area threshold, except near the base, and a run can stop as soon as the count converges.
- **Badge wording.** Before any supports exist the editor's island badge reads "islands before supports: N" instead of a misleading defect count.

### Raft and plate fit

- **Lift above raft.** `--lift-above-raft-mm` sets the gap between the top of the raft or base and the lowest model point, for any base type and thickness.
- **Raft autofit.** A base that overshoots the usable plate edge by a fraction of a millimetre is trimmed to it instead of forcing the whole export to be clipped. Feet are never trimmed.
- **Clipped pixels by class.** When a part is clipped, the report splits the lost pixels into model, supports and raft.

### Validation

- **Display-model profile.** `--validation-profile display_model` turns single-pixel voids, narrow drainage openings, a few unroutable contacts and low coverage into warnings while they stay inside thresholds you can set, and records what was measured. Beyond a threshold the check still fails.
- **Drainage chambers.** The drainage report lists each trapped chamber with its position, volume and opening.
- **Exact-union cleanup.** Slivers that float32 STL storage turned into zero-area folds are removed after the union, so a strict re-import of our own output no longer fails on them. Unions above 3 million faces skip the cleanup.

### Export and reslice

- **`reslice`.** Slice a project's stored supports again at another layer height without routing them again; the raft top snaps to the new layers and the model gap is kept. Projects saved by `prepare --project` store their supports.
- **Support trees.** `--components` writes one STL per support tree, the braces and a graph file; `--graph-out` writes the graph alone; `--exclude-trees` leaves trees out of an export.
- **Reader mirror key.** `printer.goo_reader_header_mirror` (`auto`, `ignore`, `apply`) controls whether reading a GOO flips frames by their header mirror bytes. The Mars 5 Ultra profile uses `ignore`.
- **Calibration prints.** `calibrate mirror-glyph` and `calibrate antialias` write test files for reading the header mirror flags and checking gray values on a real print.

### Editor

- **Supports menu.** Add and remove keep-out meshes, and colour model anchors by reason.
- **Model class and validation.** Model class applies on Apply; the Setup page has a validation table.

### Build

- **PySide6 below 6.12.** PySide6 6.12.0 corrupts memory on any signal emit, which crashes the editor, so the `gui` extra is capped below it. CI prints the resolved GUI versions.

## Known limitations

- Projects saved by 0.6.2 or later hold extra members (stored supports, keep-out meshes), and 0.6.1 refuses to open them.
- On enclosed anatomy most model anchors have no plate route past the part; plate-first routing removes only some of them. The report's `plate_reachable_but_anchored` counts the anchors that neighbouring supports fenced in.
- The header mirror flags and gray-level output still need a calibration print to confirm them on hardware.

This is a beta. The GUI editor, CLI (`prepare`, `slice`, …), and CPU-only native kernels are bundled. CUDA is not. Qt is used via PySide6 under LGPL v3; see `licenses/THIRD-PARTY.md`. Physical print strength has not been validated.

## Install

### Linux x86_64

```sh
chmod +x VoxelMill-{version}-linux-x86_64.AppImage
./VoxelMill-{version}-linux-x86_64.AppImage --help
./VoxelMill-{version}-linux-x86_64.AppImage gui
```

Host OpenGL and X11 or Wayland are required for the editor. They are not bundled.

### macOS (Intel or Apple Silicon)

Open the matching DMG (`macos-x86_64` for Intel, `macos-arm64` for Apple Silicon) and copy `VoxelMill.app` to Applications. The build is unsigned, so clear Gatekeeper quarantine before the first launch:

```sh
xattr -dr com.apple.quarantine /Applications/VoxelMill.app
open /Applications/VoxelMill.app
/Applications/VoxelMill.app/Contents/MacOS/VoxelMill --help
```

If macOS still refuses: **System Settings → Privacy & Security → Open Anyway**.

### Windows x64

Unzip `VoxelMill-{version}-windows-x64.zip` and run `VoxelMill\VoxelMill.exe`. The exe is a console program, so `VoxelMill.exe prepare …` and other CLI subcommands work. SmartScreen may warn on an unsigned zip; choose **Open anyway**.
