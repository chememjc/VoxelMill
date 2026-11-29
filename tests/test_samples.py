"""Opt-in evidence over every immutable full-resolution original.

Run VOXELMILL_SAMPLES=1 .venv/bin/python -m pytest -m samples -q.
This does not invent printable repairs for the original invalid solids.
"""
import json
import os
from pathlib import Path
import numpy as np
import pytest
from voxelmill import _native
from voxelmill.mesh import open_stl
from voxelmill.geometry import auto_placement, envelope_fits
from voxelmill.config import resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.ops import cap_open_cuts

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / 'fixtures/manifest.json').read_text())
# The manifest is the acceptance boundary for this opt-in suite.  Additional
# inputstl files are handled separately until their full-resolution evidence is
# recorded there; they must not be tested with fabricated hashes or pose claims.
ORIGINALS = tuple(ROOT / item['path'] for item in MANIFEST['meshes'])
pytestmark = [pytest.mark.samples, pytest.mark.skipif(os.getenv('VOXELMILL_SAMPLES') != '1', reason='opt-in original fixture suite')]


@pytest.mark.parametrize('path', ORIGINALS, ids=lambda path: path.stem)
def test_full_original_hash_placement_and_native_scanlines(path):
    expected = next(item for item in MANIFEST['meshes'] if Path(item['path']).name == path.name)
    settings = resolve_settings()
    with open_stl(path) as mesh:
        assert mesh.asset.sha256 == expected['sha256']
        assert mesh.asset.triangle_count == expected['triangle_count']
        try:
            placement = auto_placement(mesh.triangles, settings)
        except VoxelMillError as error:
            assert error.code == 'no_feasible_placement'
            assert path.name.startswith('skull_slab')
        else:
            assert path.name.startswith(('left_temporal', 'right_temporal'))
            assert envelope_fits(placement.bounds, settings)
            assert placement.search['full_resolution_bounds']
        # Full original triangles and native XY pitch, a source-space crop.
        bounds = np.asarray(mesh.asset.bounds)
        dx, dy = settings['printer']['pixel_pitch_mm']
        nx, ny = np.ceil((bounds[1,:2] - bounds[0,:2]) / [dx,dy]).astype(int) + 2
        native = _native.Rasterizer(mesh.triangles)
        for fraction in (.25, .5, .75):
            z = bounds[0,2] + fraction * (bounds[1,2]-bounds[0,2])
            result = native.slice(float(z), int(nx), int(ny), float(bounds[0,0]-dx),
                                  float(bounds[0,1]-dy), dx, dy, None, 'nonzero')
            assert result['mask'].shape == (ny, nx)
            assert result['mask'].dtype == np.uint8


@pytest.mark.parametrize('filename', ['skull_slab_q00_mars5_oriented.stl'])
def test_real_skull_cap_refuses_non_loop_boundary_honestly(filename):
    """The real cut surface must report cap_incomplete, never fake a cap."""
    path = ROOT / 'inputstl' / filename
    settings = resolve_settings()
    with open_stl(path) as mesh:
        with pytest.raises(VoxelMillError) as error:
            cap_open_cuts(mesh.triangles, settings)
    assert error.value.code == 'cap_incomplete'
    assert error.value.details['boundary_edges'] > 0
    assert error.value.details['boundary_loops'] == 0
    assert error.value.details['leftover_boundary_edges'] > 0


# ---- large anatomical mesh --------------------------------------------------
# A procedurally generated closed ellipsoid with a low relief, about 20 M faces,
# written in bands so the generator itself stays small.  It stands in for the
# 20-24 M face half-skulls without storing one.  Measured on the 32-core
# development machine (62 GiB, another heavy process running); the measured
# values sit beside the limits below.
LARGE_FACES = 20_000_000
# Measured once: 19.9 M faces, prepare 547 s, prepare plus slice 622 s, peak RSS
# 22.7 GiB.  The model is a valid solid, so prepare takes the exact union, which
# is far heavier than the 4.4 GiB the invalid half-skull pilot needed.  The
# limits leave about 4x on time and 1.6x on memory.
LARGE_MAX_SECONDS = 2400
LARGE_MAX_PEAK_RSS_GIB = 36.0


def _write_relief_ellipsoid(path, faces):
    """Binary STL of a closed ellipsoid (32 x 26 x 22 mm) with about ``faces`` triangles."""
    rings = int(round((faces / 4) ** 0.5))
    columns = 2 * rings
    theta = np.linspace(0.0, np.pi, rings + 1)
    phi = np.linspace(0.0, 2 * np.pi, columns, endpoint=False)
    axes = np.array([32.0, 26.0, 22.0])

    def ring(index):
        t = theta[index]
        scale = 1.0 + 0.04 * np.sin(2 * phi) * np.sin(2 * t)
        points = np.stack([np.sin(t) * np.cos(phi), np.sin(t) * np.sin(phi),
                           np.full(columns, np.cos(t))], axis=1)
        return (points * (scale[:, None] * axes)).astype(np.float32)

    record = np.dtype([('normal', '<f4', 3), ('v', '<f4', (3, 3)), ('attr', '<u2')])
    with open(path, 'wb') as handle:
        handle.write(b'relief ellipsoid'.ljust(80, b' '))
        handle.write(np.uint32(2 * columns * (rings - 1)).tobytes())
        previous = ring(0)
        top = np.zeros(3, np.float32)
        top[2] = axes[2]
        bottom = -top
        for index in range(1, rings + 1):
            current = ring(index) if index < rings else None
            nxt = np.roll(np.arange(columns), -1)
            if index == 1:
                block = np.zeros(columns, record)
                block['v'][:, 0] = top
                block['v'][:, 1] = current[nxt]
                block['v'][:, 2] = current
            elif current is None:
                block = np.zeros(columns, record)
                block['v'][:, 0] = bottom
                block['v'][:, 1] = previous
                block['v'][:, 2] = previous[nxt]
            else:
                block = np.zeros(2 * columns, record)
                block['v'][:columns, 0] = previous
                block['v'][:columns, 1] = previous[nxt]
                block['v'][:columns, 2] = current
                block['v'][columns:, 0] = previous[nxt]
                block['v'][columns:, 1] = current[nxt]
                block['v'][columns:, 2] = current
            block['v'] = block['v'][:, ::-1]
            handle.write(block.tobytes())
            if current is not None:
                previous = current
    return path


def test_twenty_million_face_anatomical_model_prepares_and_slices(tmp_path):
    import resource
    import sys
    import time
    from voxelmill.goo import slice_stl
    from voxelmill.pipeline import prepare
    source = _write_relief_ellipsoid(tmp_path / 'relief.stl', LARGE_FACES)
    settings = resolve_settings(
        ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
        {'assembly': {'model_class': 'anatomical'},
         # A reduced contact density: the routing cost grows with contacts, and
         # this test is about mesh size, not about routing a skull.
         'support': {'spacing_mm': 8.0},
         'resources': {'memory_gib': 48.0}})
    started = time.monotonic()
    prepared = tmp_path / 'prepared.stl'
    report = prepare(source, settings, output=prepared, allow_unresolved=True)
    prepare_seconds = time.monotonic() - started
    assert prepared.exists()
    assert report['stages']['assembly']['union'] == 'exact'
    sliced = slice_stl(prepared, tmp_path / 'out.goo', settings, allow_unresolved=True)
    total = time.monotonic() - started
    assert sliced['written']
    peak_gib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 ** 2
    print(f'large mesh: prepare {prepare_seconds:.0f} s, total {total:.0f} s, peak {peak_gib:.1f} GiB',
          file=sys.stderr)
    assert total < LARGE_MAX_SECONDS
    assert peak_gib < LARGE_MAX_PEAK_RSS_GIB
