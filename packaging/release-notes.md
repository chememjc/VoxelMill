Beta {version}: portable Linux / macOS / Windows builds. Unsigned. The 0.6.4, 0.6.3 and 0.6.2 changes are listed below the 0.6.5 ones.

## New in 0.6.5

### Fixes

- **The plate lifts clear on the Mars 5 Ultra.** 0.6.4 and older wrote `per_layer_settings = 1` in the GOO header, which makes the printer obey each layer's lift and retract. Those values were CHITUBOX's placeholders, a 0.05 mm lift at 0.05 mm/min. The vat tilted, but the plate rose only one layer height, and larger cross-sections bound to the film. Files now write 0, as CHITUBOX does, and the printer drives its own tilt release in the fast or slow mode chosen on its touchscreen. Grayscale is now 1, as CHITUBOX writes.
- **Repair old files.** `voxelmill goo-fix OLD.goo -o NEW.goo` copies a file and sets those header fields. Image data, exposures and layer heights stay byte-identical. It refuses to write over its input, because files may be hard links. See `docs/goo-header-fix.md`.
- **`verify` catches it.** A new `goo_motion` check fails a file that asks for per-layer motion with a lift under 1 mm or a speed under 10 mm/min.
- **CHITUBOX transition exposures.** `process.transition_curve = chitubox` steps exposures down as CHITUBOX does. The Mars 5 Ultra profile selects it, so its GOO files match a CHITUBOX slice in every motion, wait and exposure field.
- `printer.goo_motion_mode = per_layer` keeps the old behaviour for a printer profile that sets real lift values.

### Supports

- **Faster island passes.** Passes after the first add their contacts to the routed plate. Automatic contacts within half a spacing of a new one are dropped, and only supports in the way of a new one are routed again. On an ear slab, island correction took 732 s instead of 1043 s. `support.island_incremental = false` routes every contact again, as before.
- **Plate routes that verify.** Lattice routes no longer start inside model material in the tip column. On the ear slab, 50 lattice routes pass the full-resolution check instead of 33, and model anchors fell from 584 to 575.

### Tools

- `scripts/goo_diff.py A.goo B.goo` compares two GOO files field by field and layer by layer.

## New in 0.6.4

### Fixes

- **Saving projects on Windows.** Saving a project failed on Windows with `Bad file descriptor`. This affected `prepare --project`, `reslice --save-project` and saving from the editor. It now works.
- **GOO layer heights.** Each layer now records the top of the layer, (n+1) × layer height, as CHITUBOX does, and the pause height equals it. Earlier versions wrote the middle of the layer, half a layer low. Pixels are unchanged, and older files still read and verify.
- **Large projects.** A project manifest larger than 16 MiB (a CT part with thousands of contacts) failed to save and lost the whole `prepare` report. Manifests are now compact and may be up to 256 MiB, and a project that cannot be saved still leaves its report (exit 3).
- **Editor re-save keeps stored supports.** Saving a project from the editor dropped its stored supports, so `reslice` routed the plate again. They are now kept until an edit changes the supports.
- **`reslice` checks.** `reslice` runs the same advisory checks as `prepare` (overhangs, drainage, support routes and voids) and takes `--no-drainage`, `--no-void-analysis` and `--no-overhang-check`.
- **Same results on every machine.** Brace ordering and one cone-intersection formula depended on which BLAS kernel numpy loaded, so CI runners and desktops could differ by a brace. They no longer do, and the golden-report check in CI now blocks.

### Supports

- **`last_resort` never loses an anchor `allow` would place.** Each contact waiting for a plate route keeps the model anchor `allow` would give it until a plate route passes the full-resolution check. On a 23.9 M-triangle half skull, 0.6.2 left 1059 contacts unroutable against 100 for `allow`.
- **Faster island passes.** A correction pass that adds no contact reuses the previous plan instead of routing the plate again.
- **Branching to neighbours.** `support.branch_to_neighbours` hangs a contact from a neighbouring pillar through a short post and a 45° link, as CHITUBOX Light does. Off by default.
- **Bracing matched to CHITUBOX Light.** The `chitubox-mars5` preset branches to neighbours and braces in an X pattern. A cube gets 2.3 cross joints per pillar per 10 mm when lifted 10 mm and 2.5 when lifted 25 mm (Light: 1.9 at 25 mm). The preset used to brace only every 15 mm. A pillar that receives a branch is now braced along its whole height, so parts lifted only about 10 mm are braced too.
- **The resin picks its support preset.** A resin profile can name a support preset per printer. The Sunlu ABS-like resin selects `chitubox-mars5` on the Mars 5 Ultra. `--support-preset` and `--set` still override it.
- **Unfencing (opt-in).** `support.unfence_plate_routes` reroutes up to three neighbouring pillars that block a plate route. It rarely helps on CT parts; off by default.
- **Anchor tooltip.** With the anchor overlay on, hovering a model anchor shows why it anchors and which routing levels failed.

### Anatomical models

- **Exit 0 when nothing needs action.** Under `--model-class anatomical`, enclosed voids, drainage openings, the unroutable count and support coverage are listed as warnings. Islands fail only at 0.03 mm² or more (0.02 mm² within 0.6 mm of the base) outside blocked paint, keep-outs and removed contacts, or where routing was refused only by a protected region. Every island is listed with its reason.
- **Filling small voids.** `--fill-voids-max-mm3` fills sealed voids up to that volume while slicing. Off by default and never set by a model class, because it changes the part.
- **Large parts.** `assembly.exact_union_max_faces` sends assemblies above that face count to the raster union, which needs about 9 GiB at 20 M faces instead of 23 GiB.

Mechanical (default) exports with no resin preset route as in 0.6.3, except where an exact tie between braces now resolves the same way on every machine.

## Changes in 0.6.3

- **Plate routes stay inside the usable plate.** A route that went around the part could stand its pillar in the edge-clearance band, which then failed the plate fit with `no_feasible_placement` on anatomical exports. Routes now keep the whole pillar inside the band.
- **Plate routes land vertically.** A route whose last leg reached the plate at an angle left part of its cylinder below the plate, which also failed the plate fit. Each plate route now ends in a short vertical foot.
- **Clearing paint.** `prepare --clear-paint all` (or `blocked`, `enforced`) drops the paint stored in an input project or given by `--paint`; with `--project` the cleared project is saved. The editor has a **Clear all paint on the plate** button beside the per-part buttons, and each clear is one undo step.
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
- On enclosed anatomy most model anchors have no plate route past the part; plate-first routing removes only some of them. Few routes found by the coarse plate search pass the full-resolution check (VM-139).
- Island correction still routes the whole plate again on each pass that adds contacts. A 23.9 M-triangle half skull with 10 passes took 2 h 20 min (5 h 21 min on 0.6.2) and peaked at 24.6 GiB RSS, so it needs a 32 GiB machine.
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
