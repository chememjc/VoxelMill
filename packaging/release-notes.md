Beta {version}: portable Linux / macOS / Windows builds. Unsigned. This page lists only the changes since 0.7.1; earlier releases are in [CHANGELOG.md](https://github.com/chememjc/VoxelMill/blob/master/CHANGELOG.md).

## New in 0.7.2

### Behaviour changes

- **New support defaults: a CHITUBOX-Light-like contact with no break-point ball.** `support.contact_diameter_mm` 0.30 (was 0.35), `support.penetration_mm` 0.25 (was 0.2), `support.tip_base_diameter_mm` 0.8 (was 0), `support.break_point_diameter_mm` 0 (was 0.8) and `support.min_tip_length_mm` 0.5 (was 0.3). The `chitubox-mars5` preset turns the ball off explicitly, `light` keeps its 0.7 mm tip base and `heavy` keeps its derived neck. A ball you switch on that does not fit now fails its contact (`break_point_does_not_fit`) instead of disappearing. Files and projects keep the values they stored; set the old numbers to reproduce 0.7.1 geometry.
- **Settings schema 4.** Older files gain `support.tip_tilt_max_deg` (30), `support.contact_shift_radius_mm` (1.0), `support.intrusion_repair` (true) and `assembly.isolate_booleans` (`auto`) on load, keeping every stored value. Files written by 0.7.2 cannot be read by 0.7.1.
- **Supports never touch the model outside the contact tip.** Every part of a support other than its tip contact zone now keeps `support.support_clearance_mm` (0.3 mm) from the model, where 0.7.1 let supports fuse into the half skull. A contact whose support collides first tilts its tip away (10, 20, then up to `support.tip_tilt_max_deg` degrees); an automatic or island contact that still fails slides along the surface up to `support.contact_shift_radius_mm`. What still fails is reported as `support_clearance`, and a weld refused for clearance as `stub_refused_clearance`. A mandatory contact beside an existing pillar no longer gets a second, overlapping pillar. The support report adds `contacts_tilted`, `contacts_shifted`, `shift_mm_max` and `clearance_refusals_by_kind`. On the half skull (left), 2870 of 3247 contacts route (0.6.6: 2363) and the audit finds 0 intrusions.
- **Every layer is audited for supports inside the model, and what it finds is repaired.** The collision audit always runs, so `support_collisions` is never `not_run`, and it ties each intrusion to its edge, tree and contact. With `support.intrusion_repair` on, `prepare` re-routes the offending contacts (or drops their trees, also with `--exclude-trees`), reslices and audits once more, and a `support_intrusion_repaired` warning lists what changed. What remains fails as `support_model_intrusion`. The editor's export validation runs the same audit and reports without repairing.
- **The 256-solid cap is gone: large unions are chunked and crash-safe.** Large assembly unions are split into spatial chunks. With `assembly.isolate_booleans` = `auto` (default) the union runs in a child process with a memory cap and watchdog; `always` and `never` force the choice. A crash or out-of-memory kill falls back to the raster union with an `exact_union_unavailable` warning, and `assembly.union = exact` raises instead.
- **Memory checks use free memory.** A native probe (Linux, macOS and Windows) makes a request fail when reserved plus requested memory exceeds 0.8 of `resources.memory_gib`, or the request exceeds 0.9 of the memory actually free. Hollow and repair are now priced at 36 and 24 bytes per voxel, for the budget check and the automatic voxel size. Layer analysis that runs out of memory halves its workers and resumes with identical results (`analysis_workers_reduced`). `validate`, `verify` and `batch` now apply the execution limits too, and every limited command takes `--no-memory-limit`.
- **Crash logs and partial reports.** A run that dies leaves a log under `voxelmill-faults/` in the user cache folder. A command that fails with `native_crash` or `memory_budget` prints its path, and the editor offers to open the folder. Long commands write `<report>.partial.json` before each risky stage and remove it when the real report is written.
- **The editor runs export, verification and inspection in a child process.** A segfault or out-of-memory kill comes back as a `native_crash` or `memory_budget` result instead of closing the editor. The editor also no longer unions supports on the UI thread to draw them.
- **Hidden `voxelmill selftest [--json]`.** Checks the memory probe, a union in the isolated worker, video decoding and a simulated printer connection. The release workflow runs it on every frozen build.

### Supports

- **Slides are screened cheaply.** A slide prefers a straight tip anywhere within the radius over a nearer tilted one. The support stage is slower (drained cup 0.92 s against 0.37 s, overhang bracket 2.84 s against 0.95 s); the whole `prepare` takes 1.22x and 1.18x as long.
- **A leaning tip is buried along its own axis**, so it reaches the contact on its own layer and leaves no floating cone point.

### Printer

- **A new printer window and command line replace the monitor.** Tasks > Printer... opens a non-modal window (`voxelmill monitor` opens the same one), and a finished GOO export offers "Send to printer". From a terminal, `voxelmill printer discover|status|ls|upload|download|delete|start|pause|resume|stop|history|timelapse|video|rename|saved|monitor` does the same. The link is native and the `websocket-client` dependency is removed. Saved printers, history and thumbnails are kept between sessions. Connecting, reconnecting and closing never send a print command, and `start` and `delete` need explicit confirmation (`--yes` on the command line).
- `voxelmill monitor --screenshot PNG` (and `printer monitor`) writes a PNG of the printer window once it has settled, then closes it; it captures the window itself, so it works over SSH.
- **The window.** Connection bar with saved printers and Discover, machine and print status, a release-film bar (amber at 90 %, red past 100 %), a `/local/` and `/usb/` file browser with upload progress and a skip/overwrite/rename choice, a start dialog with pre-flight checks, an always-visible pause/resume/stop bar, history with thumbnails, time-lapse download, rename and live video (off by default, paused while the window is hidden). Closing it never pauses or stops a print. Reconnect, video, chunk and verification values are editable under Printer > Settings.
- **Live video works, and no longer needs a system FFmpeg.** The Mars 5 Ultra refuses RTSP over TCP, so a native RTSP-over-UDP client decodes the video with the FFmpeg libraries PySide6 already ships. The Windows and macOS builds and the AppImage carry them.
- **Firmware V1.4.3 behaviour is followed.** After an upload the printer reports "file transferring" for about 10 s and refuses a start, delete or another upload; `upload()` waits for that to clear, and the window offers the start only once the printer is idle.
- **`printer history --limit N` keeps the newest tasks.**
- **macOS.** The app declares its local network use, so the system asks once for permission.

### Fixes

- **Two near pillars were never tested against each other.** A mandatory contact 0.6-0.9 mm from an existing pillar got its own overlapping pillar.
- Component export goes through the crash-safe union and always writes tree shells.
- The exported STL is the same file on every machine: faces are written in a canonical order, where an Intel AVX-512 CPU could reorder them before.

### Measured

Wall time and peak resident memory. Peak memory is higher than 0.6.6 on every run; the time is lower.

| Run | 0.6.6 | 0.7.2 |
| --- | --- | --- |
| Ear slab `prepare` | 24:56.78, 8.62 GB | 7:57.70, 11.32 GB |
| Ear slab `reslice` | 9:33.30, 10.94 GB | 6:14.04, 13.56 GB |
| Half skull (left) `prepare` | 41:38.80, 11.86 GB | 12:56.47, 13.14 GB |
| Half skull (left) `reslice` | 20:11.08, 14.37 GB | 10:13.39, 15.91 GB |

## Known limitations

- Projects saved by 0.6.2 or later hold extra members (stored supports, keep-out meshes), and 0.6.1 refuses to open them.
- The union cleanup does not always remove every fold, and two bodies that touch along an edge after the float32 snap stay a non-manifold edge (VM-096). The exact union differs slightly between platforms, as it did in 0.6.6, and the cleanup now repairs it locally instead of evening it out. So the exported STL's triangle count can differ by a few between Linux, macOS and Windows: the overhang bracket exports fold-free on Linux and with 9 crossing triangles on macOS and Windows, with a `union_folds_left` warning. The layer images are unaffected; one pixel of one layer of a 600-layer test print differs on macOS.
- On enclosed anatomy most model anchors have no plate route past the part. Few routes found by the coarse plate search pass the full-resolution check (VM-139). A 23.9 M-triangle half skull needs a 32 GiB machine.
- The header mirror flags and gray-level output still need a calibration print to confirm them on hardware.
- Support clearance is checked on a 0.15 mm analysis grid (tips and connectors also exactly against the triangles); a model sliver narrower than that can come closer to a pillar or branch than `support.support_clearance_mm` (0.196 mm at worst on the half skull, nothing touching).
- A contact tilts or slides only when its straight tip is blocked, not when the route below a clear tip fails (VM-180).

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

If macOS still refuses: **System Settings > Privacy & Security > Open Anyway**.

### Windows x64

Unzip `VoxelMill-{version}-windows-x64.zip` and run `VoxelMill\VoxelMill.exe`. The exe is a console program, so `VoxelMill.exe prepare ...` and other CLI subcommands work. SmartScreen may warn on an unsigned zip; choose **Open anyway**.
