Beta {version}: portable Linux / macOS / Windows builds. Unsigned. This page lists only the changes since 0.6.6; earlier releases are in [CHANGELOG.md](https://github.com/chememjc/VoxelMill/blob/master/CHANGELOG.md).

## New in 0.7.0

### Behaviour changes

- **Undercut base by default.** `support.base_edge_slope_deg` is one signed angle from vertical for every base, `plate` included. The default `-30` pulls the bottom in by thickness × tan 30° (0.577 mm on a 1 mm base) so a scraper gets under the base; the top keeps its footprint. Positive values chamfer and `0` is a vertical wall. `support.raft_slope_deg` is removed, and older files convert on load with the same geometry. The new `support.base_min_foot_mm` widens the outer edge where the undercut would make a perimeter foot too thin.
- **CTB export needs a profile that lists `ctb`.** `printer.output_formats` is enforced by `slice`, `reslice`, `convert`, calibration files and the editor. The Mars 5 Ultra profile lists `goo` only; use `--set printer.output_formats='["goo","ctb"]'` for CTB.
- **Unfencing is on by default.** `support.unfence_plate_routes` moves up to three blocking routes so a plate route can pass, leaving fewer model anchors. The `anatomical` class keeps it off.
- **CHITUBOX pixel placement.** Layer images land on the pixels CHITUBOX lights (`printer.raster_phase_px`, default `[-0.5, 0.5]`). A 20 × 12.3 mm box lit 1112 × 684 pixels before and now lights 1111 × 683, as CHITUBOX does. `[0, 0]` reproduces 0.6.6, and older projects keep it.
- **One layer shorter at times.** A slice or reslice no longer ends with a blank last layer, so a GOO can have one layer fewer.
- **Settings schema 2.** Older projects, profiles and settings upgrade automatically on load; files from a newer VoxelMill are refused.
- **FreeCAD 26.3 or later for STEP import.** An older or unreadable FreeCAD warns and still imports.

### Editor

- The tool strip is high contrast: the active tool is solid blue with white text, in the light, dark and system themes.
- **Supports** and **Base** toggles at the right of the strip (View > Show Supports, Ctrl+Shift+U, and Show Base, Ctrl+Shift+B). With supports off, only the attachments show: tip cones, contact balls at the real contact diameter and model-anchor touch points. The theme and both toggles are remembered.
- Reopening a project restores its island truncation plan, and Show Island Truncations replays it.

### Repair

- `repair.remove_tiny_features` drops disconnected shells below `repair.tiny_feature_max_volume_mm3` (0.5 mm³), keeping the largest.
- `repair.auto_drain_holes` drills a drain at the lowest point and a vent at the highest point of each sealed model chamber, avoiding keep-outs and blocked paint. Both report every change.

### Islands and slicing

- `prepare` records the keep-out context; `slice --island-context REPORT.json` decides islands with it, and a plain `slice` warns `island_context_missing`.
- A keep-out island with no route is retried at its other birth pixels, then truncated if it is at most 4 mm³ (`island_handling.keepout_fallback_max_volume_mm3`), or kept and reported as `island_keepout_unroutable`.
- Island passes skip cross bracing and brace the plate once before the final scan, with the same output.

### Union cleanup

- The exported-STL fold cleanup is rewritten: an exact scan and local repairs, run at any size and about 3 s on the overhang bracket. The torus exports fold-free and the overhang bracket went from 349 crossing pairs to 7. `prepare` warns `union_folds_left` when folds remain; layer images are unaffected.

### Other

- Brace searches against the base reuse one built base per foot radius: a cube `prepare` takes 2.0 s instead of 4.3 s and the overhang bracket 23 s instead of 74 s, with identical output.
- STEP import runs a FreeCAD AppImage through its headless `freecadcmd`, and the report adds the FreeCAD version and `warnings`.
- The report JSON schema is frozen at version 1, and the help of every setting flag is generated from the settings table.
- `voxelmill verify` on a CTB file no longer stops with an error after writing its report.
- `scripts/goo_diff.py --images` reports the position of one GOO against another.

## Known limitations

- Projects saved by 0.6.2 or later hold extra members (stored supports, keep-out meshes), and 0.6.1 refuses to open them.
- The union cleanup does not always remove every fold, and two bodies that touch along an edge after the float32 snap stay a non-manifold edge (VM-096). The exact union differs slightly between platforms, as it did in 0.6.6, and the cleanup now repairs it locally instead of evening it out. So the exported STL's triangle count can differ by a few between Linux, macOS and Windows: the overhang bracket exports fold-free on Linux and with 9 crossing triangles on macOS and Windows, with a `union_folds_left` warning. The layer images are unaffected; one pixel of one layer of a 600-layer test print differs on macOS.
- On enclosed anatomy most model anchors have no plate route past the part. Few routes found by the coarse plate search pass the full-resolution check (VM-139). A 23.9 M-triangle half skull needs a 32 GiB machine.
- The header mirror flags and gray-level output still need a calibration print to confirm them on hardware.

This is a beta. The GUI editor, CLI (`prepare`, `slice`, ...), and CPU-only native kernels are bundled. CUDA is not. Qt is used via PySide6 under LGPL v3; see `licenses/THIRD-PARTY.md`. Physical print strength has not been validated.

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

Unzip `VoxelMill-{version}-windows-x64.zip` and run `VoxelMill\VoxelMill.exe`. The exe is a console program, so `VoxelMill.exe prepare ...` and other CLI subcommands work. SmartScreen may warn on an unsigned zip; choose **Open anyway**.
