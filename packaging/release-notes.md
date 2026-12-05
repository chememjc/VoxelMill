Beta {version}: portable Linux / macOS / Windows builds. Unsigned. This page lists only the changes since 0.6.5; earlier releases are in [CHANGELOG.md](https://github.com/chememjc/VoxelMill/blob/master/CHANGELOG.md).

## New in 0.6.6

### Island support or truncation

An island, a patch of a layer with nothing under it, cannot print in resin. 0.6.6 decides for each island whether to support it or remove it (truncate it), and shows what was removed.

- **`island_handling` settings.** `mode` is `off` (support only, as before), `physical` (support every island it can reach, even in keep-outs) or `keepout`. In `keepout` mode an island that joins the part within `small_max_depth_mm` (0.2 mm) is removed instead of supported, with optional area and width caps (`small_max_area_mm2`, `small_max_width_mm`, off by default). An island in a keep-out is removed if it is at most `keepout_max_depth_mm` (0.5 mm) deep; a deeper one is supported anyway with the finest tip, and with `keepout_override_anchors` its support may anchor on painted surfaces. Removed contacts count as keep-outs (`removed_contacts_as_keepouts`). Islands still unsupported after correction are removed, kept or fail the job (`remaining`), and an island larger than `remaining_max_volume_mm3` (2 mm³) is never removed.
- **Model class default.** The `anatomical` class selects `keepout`; `mechanical` stays `off`, so mechanical parts and their goldens are unchanged.
- **What was removed.** `--truncation-stl` writes the removed volume as exact pixel blocks (or `--truncation-stl-style smoothed`), `--truncation-stl-per-reason` one file per reason, and `--truncated-mesh` a copy of the supported mesh with the removed volume cut out. Reports list every island with its reason, depth, volume and width. `slice --truncation-plan` replays a prepare report or project exactly; `reslice` decides again on its own layer height.
- **Editor.** Verification > Show Island Truncations... opens a 3D view of the removed volumes on the build plate, coloured by reason, over the original part (75 % transparent by default, adjustable). It is enabled after Validate or Export. The Setup dock has an Islands group.
- **Half skull.** On a CT half skull at 0.05 mm with its job's paint and removed contacts, the anatomical defaults removed 910 islands (11.97 mm³: 661 under the depth threshold, 231 in keep-outs, 18 left after correction, the largest 1.6 mm³), supported the deeper keep-out islands, and left no island in the file, against 33 in 0.6.5. Model anchors fell from 1018 to 897, and `prepare` passed every check.

### Presets

- **A preset store for every kind.** Support, process and island presets and model classes are listed, created, edited, duplicated, renamed, deleted and reset from `voxelmill preset ... --kind` and from Configuration > Presets... in the editor. User presets live in `~/.config/voxelmill/presets/<kind>/` and override built-ins of the same name; deleting the copy restores the built-in. `--island-preset` selects an island preset, and `--model-class` accepts user classes. A project embeds the user model class it uses.

### Fixes

- An edited user copy of the `fine` process preset kept the printer's layer height instead of its own.

## Known limitations

- Projects saved by 0.6.2 or later hold extra members (stored supports, keep-out meshes), and 0.6.1 refuses to open them.
- On enclosed anatomy most model anchors have no plate route past the part; plate-first routing removes only some of them. Few routes found by the coarse plate search pass the full-resolution check (VM-139).
- Each island pass still braces the whole plate again (VM-143). A 23.9 M-triangle half skull needs a 32 GiB machine.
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
