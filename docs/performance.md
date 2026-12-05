# Performance record

Measured performance history, profiling method, and the optimization ideas that
were **tried and refuted**. This is reference material, not a task list: open
performance work lives in [ISSUES.md](../ISSUES.md). Read this before you start any
optimization, so you don't repeat an experiment that was already measured.

The canonical benchmark is:

```sh
voxelmill prepare fixtures/shapes/overhang_bracket.stl --max-passes 1 --allow-unresolved
```

It converges on the first island pass, so it exercises neither the island-guard
retry loop, hollowing, nor support KD-tree reuse. Benchmark those on a shape that
actually retries or hollows before you claim a win there.

## Headline number

`prepare fixtures/shapes/overhang_bracket.stl --max-passes 1 --allow-unresolved`

| Stage | Wall | Peak RSS | Note |
| --- | --- | --- | --- |
| v0.1.0 baseline | 73.7 s | 636 MB | measured 2026-09-17 |
| + CPU pinning fix (workers=2) | 61.3 s | 656 MB | -17%, affinity change only |
| + workers=4 | 61.2 s | 731 MB | no gain; consumer loop is serial |
| + workers=8 / 16 / 24 | 61.6 / 61.0 / 60.5 s | 0.9-1.1 GB | flat; only RSS grows |
| + parallel `_analyze_layer`, w=2 | 52.1 s | 609 MB | serial path, np.unique removed |
| + parallel `_analyze_layer`, w=8 | **27.8 s** | 782 MB | **2.65x vs v0.1.0**, less RSS than v0.1.0 at w=8 |
| + parallel `_analyze_layer`, w=24 | 28.4 s | 1.95 GB | past the knee; 2.5x RSS for nothing |
| + `workers=0` derives 8 (shipping default) | **26.9 s** | 784 MB | **2.74x vs v0.1.0**, no flags needed |
| + scatter dedup in `VoidForest.merge` | **18.3 s** | 780 MB | **4.02x vs v0.1.0**, 1.38x on top of the above
| + island counts computed per diagnostic | **12.9 s** | 824 MB | **5.71x vs v0.1.0**, 1.43x on top of the above
| + RLE per-layer analysis in `validation.py` | **3.45 s** | 545 MB | **21.4x vs v0.1.0**, 3.7x on top of 12.9 s; validation 0.93 s |
| + UnionLayerStream `slice_into` OR | **2.84 s** | -- | island_guard 1.24 → 0.83 s |
| + native 3D EDT | **2.32 s** | 350 MB | **31.8x vs v0.1.0**; drainage 0.75 → 0.23 s |
| `78cb860` re-measured 2026-09-23 (wall, best of 2) | 3.15 s | -- | Same commit as the row above, timed as process wall time on today's machine state; use this as the comparable baseline |
| + default grounded bracing (`ad1186c`, 0.5.3) | 4.25 s | 477 MB | **+35 %, bisected.** 186 → 394 support edges and +21 % triangles, but island_guard +62 %. With `support.auto_bracing=false` HEAD runs 3.23 s. See ISSUES.md VM-029 |

Record a new row after every performance change so the curve stays visible.

## Slicing (2026-09-23)

`slice` of the benchmark sphere at 9K (`voxelmill slice small.stl`), wall seconds:

| Configuration | Before | After | What changed |
| --- | --- | --- | --- |
| default | 24.6 | 1.3 | layers encoded and verified from the part's crop, not the 36.8 Mpx panel |
| `image_mirror_x` | 37.7 | 1.6 | mirroring moves the crop's offset instead of copying a flipped frame |
| elephant-foot 0.1 mm | 26.6 | 3.5 | same |
| `antialias_levels=4` | 151 | 13.2 | box average via strided integer adds; tolerant verify in run space |

Written layer bytes (`layer_blob_sha256`) are identical before and after in all six measured configurations. The remaining AA time is the 16× supersampled raster itself. A native box-average kernel was tried and measured no faster than NumPy (4.9 against 4.7 ms per 15.8 Mpx layer), because the pass is bound by memory reads.

## 16K panels (2026-09-23)

Saturn 4 Ultra 16K geometry (15120×6230, 0.014 mm), 8 workers, a plate-filling 190×78×6 mm slab (about 1,500 contacts, 84 Mpx crop):

| Step | prepare | slice |
| --- | --- | --- |
| before | 96.5 s, 2.7 GB | 46.0 s |
| drainage bisections share labelings (46.4 → 4.2 s of drainage, single-threaded) | -- | -- |
| capsule XY index (VM-013) | -- | -- |
| exact growth tiles sized to their halo | 36.0 s | 40.5 s |
| codec applies binary intensity; vectorized exact verify | -- | 34.4 s, 1.9 GB |

Reports are identical at every step. Drainage's per-pocket bisection was the single worst cost at this size: 386 whole-volume labelings for 48 pockets.

## Large anatomical meshes (0.6.2)

Measured on the 32-thread development machine (62 GiB RAM) while another large
job was running, so wall times are noisy; read them as ranges.

### Production pilot (CT temporal-bone and half-skull models)

A 17.4 M face model, run through `prepare` then `slice`:

| step | time | peak RSS |
| --- | --- | --- |
| `prepare` | 695 to 1319 s | about 4.4 GiB |
| `slice` (1481 layers at 0.05 mm) | 118 to 271 s | about 3.7 GiB |

The half-skull models are 20 to 24 M faces, larger than anything in
`fixtures/manifest.json`. They take the raster union path. A 23.9 M-triangle
half skull with about 8500 contacts and 10 island passes (`last_resort`,
`chitubox-mars5`, `--components`, `--project`):

| version | `prepare` | of which `island_guard` | peak RSS |
| --- | --- | --- | --- |
| 0.6.2 | 5 h 21 min | 18,004 s | 21.5 GiB |
| 0.6.4 | 2 h 20 min | 7594 s | 24.6 GiB |

Plan for 32 GiB of RAM for jobs of this size. The project file was 1.2 GB.

### Post-union cleanup (`union_cleanup.clean_union`)

Fold detection and local repair on the triangle arrays (VM-096), measured on a dense
sphere unioned with 60 thin cylinders plus a 0.3 um plate that folds in float32,
timed from `clean_union` entry (the union itself is 2 to 4 times longer to build):

| faces | `clean_union` | peak RSS incl. the union | result |
| --- | --- | --- | --- |
| 3.9 M | 18 s | 6.1 GiB | 8 zero-area triangles removed |
| 10.1 M | 47 s | 13.1 GiB | 8 zero-area triangles removed |

About 4.5 microseconds per triangle (the exact intersection scan is most of it: 32 s
for the 6 M face skull slab input), 24 M faces extrapolates to about 110 s and 2.5
to 3 GiB of arrays beyond the union. The old `Manifold.simplify` cleanup took 61 s
and 12.2 GiB at 10 M. A union with no fold costs the weld, one edge sort and the
scan, no repair. Default shapes: torus 2.5 s, overhang bracket 60 to 80 s (the
bracket has many long thin support triangles whose boxes overlap, which slows the
scan; 207 k faces). Not run at 24 M: the machine was shared and the union alone
needs about 30 GiB.

### A 20 M face valid solid, end to end

`tests/test_samples.py::test_twenty_million_face_anatomical_model_prepares_and_slices`
(opt-in, `VOXELMILL_SAMPLES=1`) generates a 19.9 M face relief ellipsoid
(32 x 26 x 22 mm), runs `prepare` with `--model-class anatomical` at
`support.spacing_mm = 8` (reduced contact density), then slices:

| step | time |
| --- | --- |
| `prepare` | 547 s |
| `prepare` plus `slice` | 622 s |
| peak RSS | 22.7 GiB |

Because this model is a valid solid, `prepare` builds and writes the exact
union, which costs several times the memory of the raster path. A 20 M face
valid solid needs about 23 GiB; plan for that on a 32 GiB machine.

### Capping the exact union

`assembly.exact_union_max_faces` (default 0, no limit) sends an assembly with
more triangles than the limit (model plus supports plus raft) to the raster
union. Measured with the 20 M face generator above at smaller sizes: a relief
ellipsoid, `--model-class anatomical`, `support.spacing_mm = 8`, whole
`prepare` with an output STL, one run per cell, each under a 3.7 GiB watchdog.
Peak RSS is `/usr/bin/time -v` maximum resident set size. The machine was
shared with a production job, so the times are noisy (the 2 M raster run was
slower than the 2 M exact run) and are not fitted.

| input faces | exact: RSS | exact: time | raster: RSS | raster: time |
| --- | --- | --- | --- | --- |
| 0.5 M | 1.75 GiB | 105 s | 1.05 GiB | 88 s |
| 1 M | 2.04 GiB | 164 s | 1.23 GiB | 188 s |
| 2 M | 3.15 GiB | 307 s | 1.58 GiB | 396 s |
| 3 M | not run (over 4 GiB) | | 1.93 GiB | 334 s |
| 4 M | not run (over 4 GiB) | | 2.27 GiB | 673 s |

Memory is linear above 1 M faces. Least-squares fits of the cells at 1 M and
above (exact) and at 0.5 M and above (raster):

- exact: RSS = 0.9 GiB + 1.11 GiB per M faces;
- raster: RSS = 0.88 GiB + 0.345 GiB per M faces.

Extrapolated to 19.9 M faces: exact 23 GiB, raster 7.7 GiB. The measured
22.7 GiB of the 20 M run sits on the exact curve (2 % below it), so that figure
is the cost of the union, not an outlier. The raster path needs about a third of
the memory at 20 M. Its remaining memory is the model solid conversion in
`prepare`, which both paths pay.

Confirmation run (2026-11-30): the raster path on a 20.3 M face assembly (the
same relief ellipsoid, 20 M faces before supports) peaked at 9.23 GiB and took
374 s for `prepare` on a loaded machine (repair 144 s, island guard 67 s,
reslice 50 s). That is 20 % above the 7.7 GiB the small runs predict, so plan
on about 0.45 GiB per M faces for the raster path at this size.

What the raster path gives up: `supported.stl` is a triangle soup of the model
and the supports, which overlap, not a boolean-resolved solid; the report's
`stages.assembly.exact_union_skipped` says so. `support_void_policy = fill` and
the post-union cleanup do not run. `repair.seal_voids` still runs, because it
acts on the model solid before the union. The export is re-read and checked
against a fresh grouped raster (`union_raster_parity`), as for any raster
union. The `--components` STLs (model, supports, trees, raft) are written from
their own solids and are the same on both paths.

Recommended value for a 32 GiB machine: `assembly.exact_union_max_faces =
12000000`. On the fit that keeps the exact union at or below about 14 GiB, so
the slice process, the GUI and other work still fit; above it `prepare` uses
about 9 GiB (9.23 GiB measured at 20 M). A 16 GiB machine wants about 6 000 000. The anatomical model class
does not set it.

The 20 M face exact and raster runs were not repeated with this setting; the
fit above is an extrapolation from 4 M faces and below.

### Support routing cost

The anatomical `last_resort` routing hierarchy (vertical, elbow,
multi-segment, trunk join, then a model anchor) costs more than `allow` at the
same contact count. On a 131 k face model with 1752 contacts, `last_resort`
took 82 to 89 s against 47 s for `allow`. The coarse grid search took 3 to 4 s;
the commit of routes with full-resolution checks took about 30 s. The A* is
bound by the GIL, so extra threads do not speed it up, but results are
deterministic regardless of thread count.

## Dock-separator drags (2026-09-28)

`scripts/resize_benchmark.py` replays 80 separator steps (`resizeDocks`, 8 ms
apart) with a model loaded and counts VTK renders. Linux, Xvfb (Mesa software
GL), Setup tab showing; `--defer on` forces the macOS path:

| Model | Path | Renders | Step mean |
| --- | --- | --- | --- |
| latch, 2,550 tri | synchronous paint (Linux, unchanged) | 158 | 24.3 ms |
| latch | deferred, coalesced to 40 ms | 23 + 1 after | 9.0 ms |
| left temporal bone, 6 M tri | synchronous paint | 158 | 247 ms |
| left temporal bone | deferred, coalesced to 40 ms | 22 + 1 after | 26 ms |

Before the fix, the macOS path never drew the scene from a paint at all: the
deferred flush called QVTK's widget `Render()`, which is `update()`, so it queued
another paint and repainted forever (about 470 paints/s on an idle offscreen
widget) while only explicit `viewport.render()` calls reached VTK. Linux keeps
its synchronous render per paint; it is only slow under software GL.

The Layers canvas rebuilt its image on every paint. It now caches the image,
and while only its size changes it repaints the old image re-centred and
rebuilds once the size has held 80 ms: 79 → 3 layer images per 80-step drag
with the Layers tab showing. A fitted full-panel frame costs 40-90 ms to build.

## Where the time actually goes -- re-measured 2026-09-17 after the 2.74x

The v0.1.0 profile that used to sit here was stale and was steering decisions
wrong. Fresh numbers, machine otherwise idle:

| Configuration | Wall (3 runs) | Peak RSS |
| --- | --- | --- |
| default 8 workers, `--max-passes 1` | 25.21 / 25.04 / 25.13 s | 810 MB |
| `--workers 1`, `--max-passes 1` | 72.53 / 73.03 / 72.80 s | 513 MB |
| default `--max-passes` (5) | 24.90 s | -- |

**The parallel speedup is 2.90x on 8 workers, not 8x.** That gap is the finding.
Default `--max-passes` measures the same as `--max-passes 1` because the island
guard converges on the first pass for this fixture, so the benchmark is not
exercising the retry loop at all.

Measuring this needed care: `cProfile` installs only on the calling thread, so a
naive profile of the 8-worker run undercounts the pool badly. The numbers below
come from `--workers 1` for honest CPU attribution plus a per-thread harness
that gives each pool thread its own profiler and merges the stats.

| Cost | Where | Note |
| --- | --- | --- |
| **~61 % of wall** | `VoidForest.merge` (validation.py:131-166) | **100 % serial, main thread** |
| 8.455 s tottime | └ `{ndarray.sort}` via `np.unique` per 64-row chunk | the single biggest lever |
| 6.934 s tottime | └ merge's own masking/indexing bookkeeping | |
| 22.1 s CPU / 2700 calls | `ndi.label` (occupancy + void) | parallel, hidden by the pool |
| 110.9 s of 190.2 thread-seconds | `_queue.SimpleQueue.get` -- pool **idle** | starved, not the constraint |
| 9.35 s (workers=1) | `_growth_pixels` | |
| 1.888 s | `raster.slice_coverage` | still ~2 % |

Gone since v0.1.0: the 8.2 s border-label `np.unique` sort. Shrunk and now
parallel: `ndi.label`, the dense `.any()` reductions, `block_any`,
`distance_transform_edt`. Renamed and now dominant: the old `VoidTracker.add`
split into a cheap parallel `void_components` and a serial `VoidForest.merge`,
and the merge is where the time went.

**Refuted:** the ledger's `block_any` / `np.pad` concern. Its allocation is
0.4-0.7 s total, under 1 %, and it is called about twice per layer now, not 18.

**Done since:** `VoidForest.merge` no longer sorts (commit `36fd699`), which
took the benchmark to 18.3 s. `merge` is still the serial bottleneck at roughly
9-10 s of that 18.3 s: about 4.4 s in the dedup loop itself, now close to
memory-bandwidth-bound, and about 5 s elsewhere in `merge` that nobody has
chased yet. Going further probably means restructuring rather than
micro-optimizing.

### Second re-measure, after the scatter fix (18.4 s run)

Line-by-line `perf_counter` fences inside `merge`, verified non-perturbing
(they reproduced the baseline report exactly, `2.0886070650760757e-15` residue
included):

| statement | `--workers 1` | 8 workers |
| --- | --- | --- |
| `np.multiply` / `np.add` / `seen[chunk] = True` | **4.504 s** | **9.871 s (97.6 % of merge)** |
| everything else in `merge` | 0.19 s | 0.19 s |

**There was no "~5 s elsewhere in `merge`" -- that guess was wrong.** Outside the
three dedup passes `merge` is 1.9 % of itself. The 4.4-vs-9.9 s gap is
*environmental*: the identical loop costs 4.50 s solo and 9.87 s while eight
pool threads compete for memory. Reproduced standalone at 4.40 s idle, 5.20 s
under compute-only load, 9.68 s under memory streamers.

**The union-find is free.** 24,234 `union` calls, 104,010 `find` calls,
0.053 s -- 0.5 % of `merge`, 0.3 % of the run. The cost here was always bytes,
never the algorithm. Do not "optimize" the union-find.

**The dedup loop is saturated for the bytes it touches.** 41 B/px touched, 8 of
which must leave cache; 29.0 GB/s solo against this machine's measured
single-core ceilings (copy 54.4, scale 27.3, add 34.4, pure read 26.1,
int32->int64 widen 18.5 GB/s). Reshaping the NumPy passes is pointless -- int32
keys measured 18 % *slower*, 2-D scatter and bincount dedup worse. Only a fused
native kernel that reads 8 B/px once beats it (measured 21.8 GB/s, 84 % of the
read ceiling, 3.8x, byte-identical keys on 18 dumped layers).

**Whole-run split at 18.2 s:** `merge` 10.15 s (55.8 %, serial),
`slice_coverage` 2.59 s (14.2 %, serial), main blocked on the pool 1.32 s,
`UnionLayerStream` 1.10 s, `occupancy_mask` 0.86 s, drainage 0.71 s. Pool: 88.8
thread-seconds of compute against 44.7 idle.

**More threads do not pay, and this retires layer-parallel `tbb::parallel_for`.** Parallel speedup
is 3.52x (64.76 s at `--workers 1`), up from 2.90x. Worker sweep: 22.61 / 19.06
/ **18.38** / 19.44 / 19.60 / 19.33 s at 4 / 6 / 8 / 12 / 16 / 24 -- and still
flat at 8 even with `merge` made nearly free (11.63 / 11.88 / 11.67 at 8 / 12 /
16). **The pool is bandwidth-limited, not thread-limited**, so
`tbb::parallel_for` across layers has nothing left to win. Touch fewer pixels
instead.

**A cProfile line number is not a diagnosis.** The profile put
`{ndarray.sort}` at the top and it was the right line, but three different
sort-free rewrites of it measured 4.40 s, 7.94 s and 20.80 s on the same real
data. The compaction approach that looked obviously right on paper was 33 %
slower end to end than the code it replaced, and only benchmarking the variants
against dumped label arrays found that. Benchmark the candidate, not the theory.

**Not exercised by this fixture at all**, so unmeasurable here: Rasterizer
Z-interval persistence across passes, the `hollow.py` loops, and support KD-tree
caching -- this fixture runs one pass and never hollows. Benchmark those on a
shape that actually retries or hollows before spending effort on them.


## Support routing costs (0.7.0)

- **Brace feet and the base (undercut).** A negative `support.base_edge_slope_deg`
  (default -30) stacks about 20 slabs, 20 to 30 ms per `build_base` against 0.4 ms
  for a vertical wall. A brace search with `brace_destination=base` asks for the
  base under a candidate foot many times (151 on `cube.stl`).
  `bases.FootEnvelopeCache` builds the base under one foot once per radius and
  moves its bounding box (the real undercut solid's, to float32 rounding); a foot
  near the autofit limit and a lattice rotated off the axes still build for real.
  `cube.stl` `prepare` 4.3 s -> 2.0 s, `overhang_bracket.stl` 73.8 s -> 22.5 s,
  output STL byte-identical.
- **Bracing in island passes (VM-143).** A brace pass is greedy over every pillar
  (130 s on a 1990-brace plate), so with `support.island_incremental` the passes
  after the first leave it out (`support.island_defer_bracing`, default on) and
  the final routed state is braced once before the last scan.

## Standing findings (do not re-derive)


- Support "bridging" is called **bracing** here: `support.auto_bracing` plus
  `brace_spacing_mm`, `brace_max_length_mm`, `brace_diameter_mm`,
  `brace_max_distance_mm` (`config.DEFAULTS` and `supports._brace`).
  Version 0.5.3 removes the former bottom-up start-height setting.
  The GUI exposes all five by construction -- both
  `settings_table.build_descriptors()` and `ConfigurationEditor` are generated
  from `config.DEFAULTS`, and tests assert 1:1 coverage. The CLI has dedicated
  flags for the toggle and all four dimensions, as well as generic `--set`.
- Python startup is not a bottleneck: `import voxelmill.cli` is 0.10 s,
  `numpy+scipy+manifold3d` 0.20 s. A standalone binary saves ~0.3 s per run.
- The hot kernels are already C++ (native/raster.cpp, mesh.cpp, voxel.cpp,
  goo.cpp, ctb.cpp, distance.cpp, intersections.cpp). Rewriting them in C gains
  nothing; the win is architectural.
- `_native.WorkerLimit` is a worker *ceiling* and creates no work of its own.
  Only `native/edt.cpp` runs a parallel loop (`parallel_n` in
  `native/parallel.hpp`); the other native files are still serial.
- Release builds did not find TBB, so until 2026-09-23 the shipped EDT ran on one
  core. `parallel.hpp` now falls back to `std::thread`. On a 160×300×300
  volume without TBB, that took the EDT from 0.81 s at one worker to 0.18 s at
  eight, with output bit-identical to scipy at every worker count.
  `_native.HAS_TBB` says which build is loaded.

- **Per-layer validation cost follows the crop's area, not the triangle count.** The crop is the whole assembly's bounding box, so one outlying brace or foot widens every layer. Default bracing widened the bracket's crop by 39 % and cost 35–46 % in each dense pass (VM-029). When a change moves the headline, compare `reopened.grid` before blaming the geometry code.

## Retired ideas (measured, do not redo)

- **Layer-parallel `tbb::parallel_for` over validation.** The pool is limited by
  bandwidth, not by thread count. The worker sweep is flat past 8 (22.61 / 19.06
  / 18.38 / 19.44 / 19.60 / 19.33 s at 4 / 6 / 8 / 12 / 16 / 24 workers), and a third
  of pool thread-time already sits idle. Revisit this only if per-layer data
  becomes small enough to fit in cache.
- **Trimming `block_any` / `np.pad` allocation.** It costs 0.4–0.7 s in total, under
  1 % of the run, and the RLE path supersedes it.
- **Optimizing the `VoidForest` union-find.** It is 0.5 % of `merge` and 0.3 % of
  the run.
- **Reshaping the dense NumPy dedup passes** (int32 keys, 2-D scatter, bincount
  dedup). Each measured slower. `native/runs.cpp` `run_pairs` replaced the whole
  path.
- **End-to-end RLE through `Rasterizer`, union and GOO encode.** That covers most of
  the files for about a tenth of the win (~0.5 s of a ~7 s prize), and it changes the
  `Layer` contract at 8 call sites. The shipped RLE work is scoped to
  `validation.py` internals.
- **Merging the island-guard scan with the post-export reslice.** They analyze
  different data (the in-memory grouped OR versus the reopened STL under the
  nonzero rule), and they ask for different work (`track_voids`). Make each call
  cheaper instead. The third `analyze_layers` call, gated on
  `repair.support_void_policy != 'fail'`, shares its data source with the island
  guard and is the plausible sharing candidate.
- **A standalone C CLI or a `libvoxelmill_core` extraction.** Python startup is
  about 0.3 s per run, and the hot kernels are already C++.
- **A cProfile line number is not a diagnosis.** Three sort-free rewrites of the
  top `np.unique` line measured 4.40 s, 7.94 s and 20.80 s on the same data.
  Benchmark the candidate, not the theory.

## Research: where the speed comes from

Compiled 2026-09-07 from competitor and open-source slicer research (see
[competitor-research.md](competitor-research.md) for sources and caveats).

### The headline finding, and it is not what was expected

**GPU acceleration is not the big win here. CPU architecture is.**

The evidence, in order of weight:

1. **No production slicer uses the GPU for slicing math.** CHITUBOX lets you
   pick Direct3D/OpenGL/Metal -- for the *viewport*. PrusaSlicer's SLA
   rasterizer is the AGG software scanline rasterizer, CPU-only. Lychee is
   closed but community reports are consistently CPU/RAM-bound.
2. **Every GPU slicer found is a research prototype**, all using the same
   3-pass OpenGL stencil-buffer trick (Matt Keeter's, Formlabs' WebGL one,
   brettlajzer's, a PySLM prototype). The best documented number -- 5 M
   triangles into ~4,000 layers in ~3 minutes on a GTX 1080 -- is measured
   against unspecified "previous software," not a tuned CPU baseline.
3. **The fastest actively maintained open-source MSLA slicer uses no GPU at
   all.** `mslicer` (Rust, 2026) claims 20–120× over competing slicers from
   three CPU-side choices: multithreading, spatial acceleration structures, and
   **slicing directly into RLE-compressed output** instead of materializing
   dense bitmaps.
4. `OpenSLAice` (2026) is CPU-only and gets its wins from adaptive slicing --
   doing less work, not doing the same work faster.

So: **parallelize, then restructure the representation, then prune, and only
then consider offloading.** The one workload where the GPU is clearly the right
answer is orientation search (F7), because it is embarrassingly parallel across
candidates and multiplies a per-candidate cost by tens of trials.

CUDA is permitted here with a mandatory CPU fallback, which is the right policy --
but note that on this machine (i9-13900HX, 24 cores / 32 threads, AVX2 + VNNI,
62 GB RAM) the CPU items below will likely deliver more than the GPU items, for
less risk, and will benefit every user rather than only NVIDIA ones.
