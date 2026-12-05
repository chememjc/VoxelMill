Beta {version}: portable Linux / macOS / Windows builds. Unsigned. This page lists only the changes since 0.7.0; earlier releases are in [CHANGELOG.md](https://github.com/chememjc/VoxelMill/blob/master/CHANGELOG.md).

## New in 0.7.1

### Behaviour changes

- **STEP resolution follows your printer.** The default linear deflection is half the smaller pixel pitch (0.009 mm on the Mars 5 Ultra) instead of 0.1 mm, and the angle limit is `repair.step_angular_deflection_deg` (15). Projects saved earlier keep their stored 0.1 mm; set `auto` to change it.
- **The exact-union size limit is automatic.** `assembly.exact_union_max_faces` defaults to `auto`, a cap from your memory budget (12.1 M faces at 32 GiB, 5.6 M at 16 GiB). Larger assemblies take the raster union. `0` is no limit, and earlier projects keep their stored value.
- **Removed contacts no longer fail the coverage check on their own.** When the contacts you removed explain every uncovered gap, `support_coverage` is a warning ("Accepted by user removals") and export passes. A project prepared by 0.7.0 or earlier needs `prepare` run again to get the new evidence.
- **The printer defaults are the Mars 5 Ultra profile.** Without `--printer` (or after skipping the first-run wizard) VoxelMill now writes the hardware-verified GOO header (mirror_x=1), uses CHITUBOX's transition exposure ramp, and no longer warns that the orientation is unverified. Pixels are unchanged; transition layers are exposed longer. Saved projects keep their stored values: `reslice --printer mars5-ultra` takes the profile's.
- **Settings schema 3.** Older files upgrade on load; files written by 0.7.1 cannot be read by 0.7.0.

### STEP and mesh import

- **STEP import works from the Linux AppImage again.** 0.7.0 failed with `GLIBCXX_3.4.31 not found` because the AppImage's own libraries reached FreeCAD. FreeCAD and post-slice hooks now get your shell's environment.
- **OBJ and PLY** (ASCII and binary) open wherever an STL does: command inputs, Open, Add model, drop, and the keep-out, measure, inspect and validate dialogs. 3MF is not supported yet.
- **A STEP file with a broken face is named.** When FreeCAD finds invalid faces (usually a self-intersecting trim curve from the CAD export), the import warns with the face and how far its triangles stray from the surface, instead of passing a self-intersecting mesh on silently.
- `import-step` takes `--linear-deflection-mm` and `--angular-deflection-deg`, and reports both values, where they came from, the pixel pitch and the time taken. The command line also uses the FreeCAD path set in the editor.

### Editor

- **Paint and Add point work after supports exist.** Supports, the base and contact balls no longer take the click; the paint tools pick only the model, a stroke does not orbit the camera, and a drag that starts off the model paints once it crosses it. Painting after Compute attachments marks the attachments stale. Undo and redo of paint update the colours, and the brush paints a large triangle it touches.
- **Scrolling the Setup panel no longer edits fields.** The mouse wheel over a spin box, list or slider scrolls the panel unless you clicked into that field first.
- **STEP import dialog.** Shows the pixel pitch and both deflections (with "use auto"), can apply them to the project, and can be turned off ("Don't ask again", back under Preferences > "Ask before each STEP import"). Tessellation runs in the background and Esc cancels it.

### Other

- `support_coverage` lists each uncovered region with its area and the removed contacts involved, and puts the diagnostic at the worst one.
- A missing `--scratch-dir` is created instead of failing.
- **Faster support bracing.** The bracing loops of the island guard run in native code: a whole `prepare` is about 1.4x faster (0.4 mm CT half skull 694 to 487 s), with byte-identical output.
- Less memory while loading large meshes: about 80 MiB instead of 206 MiB for the triangle gather at 2 M faces, and about a third of the memory per large display actor.
- PySide6 6.12.1 and later are supported (6.12.0 is excluded).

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
