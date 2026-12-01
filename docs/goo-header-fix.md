# Repairing GOO files whose plate does not lift

Applies to every GOO written by VoxelMill 0.6.4 or older. Files from 0.6.5
are written correctly.

## Why old files bind

The GOO header has one byte, `per_layer_settings`. At 1 the printer obeys the
lift and retract values in every layer record. At 0 it uses its own motion.
VoxelMill 0.6.4 and older wrote 1, and every record held CHITUBOX's
placeholder for the Mars 5 Ultra: lift = retract = 0.05 mm at 0.05 mm/min.
The Mars 5 Ultra followed those numbers. The vat tilted, the plate stayed
down, and the part bound to the film.

CHITUBOX 2.3.1 writes 0 for this printer. The machine then runs its own
tilt-release motion. It has fast and slow release modes; you choose the mode
on its touchscreen, not in the file.

## Spot an affected file

    voxelmill info part.goo

Look for `"per_layer_settings": 1` together with `lift_height` and `lift_speed`
of 0.05. Or run the deep check:

    voxelmill verify part.goo --report part-verify.json

It fails the `goo_motion` check with a diagnostic that says the plate will
not lift and points here. `verify` reads every layer, so a 250 MB file takes
about a minute. A file with `grayscale_level` 0 gets a warning on the same
check.

## Fix one file

    voxelmill goo-fix part.goo -o part-fixed.goo

It copies the file and patches the copy: header `per_layer_settings` to 0,
header `grayscale_level` to 1, and each layer record's `pause_position_z` to
that layer's `position_z` (what CHITUBOX writes; 0.6.1 to 0.6.3 wrote the
machine height there). It reopens the copy, checks the structure and the
`goo_motion` check, and only then renames it into place. It prints the
before and after values and the number of layer records patched.

Exposures are not changed. Transition-layer exposures in old files follow
VoxelMill's linear ramp, not CHITUBOX's curve; that is a small difference and
`goo-fix` leaves it alone. Re-slice with 0.6.5 if you want the CHITUBOX curve.

## Fix a folder

Write the results to a new folder. Never fix in place.

    mkdir -p fixed
    for f in input/*.goo; do
        voxelmill goo-fix "$f" -o "fixed/$(basename "$f")" || echo "FAILED: $f"
    done

Run it again with `--force` only if you mean to replace files in `fixed/`.

## Hard links

Your inputs may be hard links, for example files collected into a print-ready
folder with `ln`. Writing into one changes every name that shares it.
`goo-fix` never writes into the input. It builds a new file next to the output
path and renames it over `OUT`, and it refuses when `OUT` is the input or a
hard link to it (checked with `os.path.samefile`), whatever `--force` says.
Use a new folder for the output.

## Why it is safe

- The image data, the per-layer checksums and the exposures are not touched.
  Only four kinds of bytes change: the two header bytes and each record's
  `pause_position_z`.
- The input is opened read only.
- The output is checked before it appears: the layer chain is rebuilt and has
  the same offsets and lengths, every record field other than
  `pause_position_z` is equal, and the header differs only in the two fields.
- To prove it on your own files, compare input and output:
  `python scripts/goo_diff.py part.goo part-fixed.goo --images`. It lists the
  two header fields and `pause_position_z`, and reports 0 differing blobs and
  an image IoU of 1.0 on every layer. It streams one layer at a time.

`goo-fix` works on any GOO file written by VoxelMill 0.6.4 or older, and on
other V3.0 files; it does not check that a file came from a Mars 5 Ultra.
If a file deliberately uses per-layer motion with real lift values, `goo-fix`
would switch that off; do not run it on such a file.

See also [goo-format.md](goo-format.md#motion-mode) and
[troubleshooting.md](troubleshooting.md#plate-does-not-lift--part-binds-to-the-film).
