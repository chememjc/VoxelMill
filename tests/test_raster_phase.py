"""VM-144: the pixel lattice sits where CHITUBOX's does.

CHITUBOX samples every pixel at its centre, as VoxelMill always has, but lands
a part's bounding box on the pixel lattice, so a part sits on average 0.5 px
toward -x and +y of its true place. ``printer.raster_phase_px`` carries that
shift; these tests pin what it does, in both axes and on a mirrored axis, and
check the edges of a part against a real CHITUBOX 2.3.1 slice.
"""
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from voxelmill.config import DEFAULTS, resolve_settings, upgrade_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.goo import GooLayerStream, GooReader, slice_stl
from voxelmill.mesh import write_stl
from voxelmill.raster import MeshLayerStream, RasterGrid, pixel_phase, plate_origin

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = Path(__file__).parent / 'data' / 'chitubox_box_20x12.3.npz'
PITCH = 0.018


def box_triangles(x0, x1, y0, y1, z0=0.0, z1=1.0):
    points = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                       [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float64)
    faces = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))
    return points[np.asarray(faces)]


def mars_settings(phase=None, **printer):
    changes = {'printer': dict(printer)}
    if phase is not None:
        changes['printer']['raster_phase_px'] = list(phase)
    changes['process'] = {'layer_height_mm': 0.05}
    return resolve_settings(ROOT / 'profiles/mars5-ultra.ptr', ROOT / 'profiles/sunlu-abs-like-gray.res',
                            changes)


def first_layer(triangles, settings):
    bounds = np.array([triangles.reshape(-1, 3).min(axis=0), triangles.reshape(-1, 3).max(axis=0)])
    stream = MeshLayerStream(triangles, bounds, settings)
    layer = next(iter(stream))
    return stream.grid, layer.mask


def lit_window(grid, mask):
    """``(first_col, last_col, first_row, last_row)`` of the lit pixels on the full panel."""
    rows, cols = np.nonzero(mask)
    return (grid.column_offset + int(cols.min()), grid.column_offset + int(cols.max()),
            grid.row_offset + int(rows.min()), grid.row_offset + int(rows.max()))


def trimmed(mask):
    rows, cols = np.nonzero(mask)
    return mask[rows.min():rows.max() + 1, cols.min():cols.max() + 1]


def test_default_phase_is_the_chitubox_half_pixel():
    printer = resolve_settings()['printer']
    assert printer['raster_phase_px'] == [-0.5, 0.5]
    assert DEFAULTS['printer']['raster_phase_px'] == [-0.5, 0.5]
    assert pixel_phase(printer) == (-0.5, 0.5)
    # A flipped axis reads the same physical shift with the opposite sign.
    assert pixel_phase(printer, True, False) == (0.5, 0.5)
    assert pixel_phase(printer, False, True) == (-0.5, -0.5)
    assert pixel_phase({**printer, 'image_mirror_x': True, 'image_mirror_y': True}) == (0.5, -0.5)


def test_plate_origin_moves_the_lattice_by_the_opposite_of_the_part_shift():
    printer = mars_settings(phase=(0.0, 0.0))['printer']
    assert plate_origin(printer) == (-153.36 / 2, -77.76 / 2)
    printer = mars_settings()['printer']
    x0, y0 = plate_origin(printer)
    assert x0 == pytest.approx(-153.36 / 2 + 0.5 * PITCH)
    assert y0 == pytest.approx(-77.76 / 2 - 0.5 * PITCH)
    assert RasterGrid.for_bounds(np.array([[-1, -1, 0], [1, 1, 1.0]]), mars_settings(), crop=False).x0 == x0


def test_zero_phase_rasterizes_a_part_symmetrically_about_its_centre():
    # 500.25 px either side of the plate centre: no edge on a sample point.
    half = 500.25 * PITCH
    grid, mask = first_layer(box_triangles(-half, half, -half / 2, half / 2), mars_settings(phase=(0, 0)))
    assert np.array_equal(mask, mask[:, ::-1]) and np.array_equal(mask, mask[::-1, :])
    first, last, top, bottom = lit_window(grid, mask)
    assert first + last == 8520 - 1 and top + bottom == 4320 - 1
    assert last - first + 1 == 1000 and bottom - top + 1 == 500


@pytest.mark.parametrize('mirror_x,mirror_y', [(False, False), (True, False), (False, True), (True, True)])
def test_default_phase_shifts_the_part_by_exactly_the_phase_in_every_mirror_case(mirror_x, mirror_y):
    """The raster equals the exact-lattice raster of the part moved by the phase, in mask axes.

    The phase is given in image axes, so a mirrored axis reads it with the opposite sign: in the
    written image the part still lands where CHITUBOX would put it.
    """
    half = 500.25 * PITCH
    mesh = box_triangles(-half, half, -half / 2, half / 2)
    grid, mask = first_layer(mesh, mars_settings(image_mirror_x=mirror_x, image_mirror_y=mirror_y))
    sx, sy = (-0.5 * (-1 if mirror_x else 1), 0.5 * (-1 if mirror_y else 1))
    moved = mesh.copy()
    moved[:, :, 0] += sx * PITCH
    moved[:, :, 1] += sy * PITCH
    moved_grid, moved_mask = first_layer(moved, mars_settings(phase=(0, 0), image_mirror_x=mirror_x,
                                                              image_mirror_y=mirror_y))
    assert lit_window(grid, mask) == lit_window(moved_grid, moved_mask)
    assert np.array_equal(trimmed(mask), trimmed(moved_mask))
    # The exact lattice puts 1000 x 500 pixels on the box, so the phase really moved something:
    # its 500.25 px wide edges meet the shifted sample points on 1001 columns and 501 rows.
    _, exact = first_layer(mesh, mars_settings(phase=(0, 0)))
    assert trimmed(exact).shape == (500, 1000)
    assert trimmed(mask).shape == (501, 1001)


def test_part_at_its_true_centre_is_symmetric_under_the_default_phase():
    """The lattice offset cancels when the part is placed on it: symmetric coverage both sides."""
    half = 500.25 * PITCH
    mesh = box_triangles(-half, half, -half / 2, half / 2)
    mesh[:, :, 0] += -0.5 * PITCH   # where CHITUBOX would have put it
    mesh[:, :, 1] += 0.5 * PITCH
    # The lattice is moved the opposite way; a part moved by the phase meets the unmoved lattice.
    grid, mask = first_layer(mesh, mars_settings())
    assert trimmed(mask).shape == (500, 1000)
    assert np.array_equal(trimmed(mask), trimmed(mask)[:, ::-1])
    assert np.array_equal(trimmed(mask), trimmed(mask)[::-1, :])


def test_edges_match_a_chitubox_2_3_1_slice_of_a_20_by_12_3_mm_box():
    """A real CHITUBOX slice (Mars 5 Ultra, 0.05 mm, no anti-aliasing) of a box centred on the origin.

    The box is 20 x 12.3 mm, so its edges fall 555.56 and 341.67 px from the panel centre. Before
    VM-144 VoxelMill lit 1112 x 684 pixels where CHITUBOX lit 1111 x 683, half a pixel off in each axis.
    """
    reference = np.load(REFERENCE)
    expected = np.zeros((int(reference['height']), int(reference['width'])), dtype=bool)
    r0, c0 = int(reference['row0']), int(reference['col0'])
    expected[r0:r0 + reference['mask'].shape[0], c0:c0 + reference['mask'].shape[1]] = reference['mask'] > 0
    mesh = box_triangles(-10.0, 10.0, -6.15, 6.15, 0.0, 3.0)
    grid, mask = first_layer(mesh, mars_settings())
    got = np.zeros_like(expected)
    got[grid.row_offset:grid.row_offset + mask.shape[0], grid.column_offset:grid.column_offset + mask.shape[1]] = mask > 0
    assert lit_window(grid, mask) == (3704, 4814, 1819, 2501)
    assert int(expected.sum()) == 1111 * 683 == int(got.sum())
    assert np.array_equal(got, expected)
    # The 0.6.6 lattice was a half pixel off in both axes.
    old_grid, old = first_layer(mesh, mars_settings(phase=(0, 0)))
    assert lit_window(old_grid, old) == (3704, 4815, 1818, 2501)


def test_older_settings_keep_the_exact_lattice_and_new_ones_the_chitubox_phase():
    settings = resolve_settings()
    old = deepcopy(settings)
    del old['printer']['raster_phase_px']
    old['schema_version'] = 1
    assert upgrade_settings(old)['printer']['raster_phase_px'] == [0.0, 0.0]
    assert upgrade_settings(old)['schema_version'] == settings['schema_version']
    # A current tree keeps whatever it stores, and the default stays the CHITUBOX phase.
    explicit = deepcopy(settings)
    explicit['printer']['raster_phase_px'] = [0.25, -0.25]
    assert upgrade_settings(explicit)['printer']['raster_phase_px'] == [0.25, -0.25]


@pytest.mark.parametrize('value', [[1.5, 0.0], [0.0, -1.01], [0.0], [0.0, 0.0, 0.0], 'chitubox', ['a', 0.0]])
def test_phase_setting_is_validated(value):
    with pytest.raises(VoxelMillError):
        mars_settings(phase=None, raster_phase_px=value)


def test_goo_reader_grid_follows_the_phase_the_slicer_used(tmp_path):
    """A pixel read back from a VoxelMill GOO maps to the mm the part's edge was sliced at."""
    half = 500.25 * PITCH
    mesh = box_triangles(-half, half, -half / 2, half / 2)
    settings = mars_settings()
    source = tmp_path / 'box.stl'
    write_stl(source, mesh.astype(np.float32))
    output = tmp_path / 'box.goo'
    assert slice_stl(source, output, settings)['written']
    with GooReader(output) as reader:
        stream = GooLayerStream(reader, raster_phase_px=settings['printer']['raster_phase_px'])
        layer = next(iter(stream))
        rows, cols = np.nonzero(layer.mask)
        centre_x = np.mean([stream.grid.xy(r, c)[0] for r, c in ((rows.min(), cols.min()), (rows.max(), cols.max()))])
        centre_y = np.mean([stream.grid.xy(r, c)[1] for r, c in ((rows.min(), cols.min()), (rows.max(), cols.max()))])
        # Lit pixel centres straddle the part's true centre (0, 0) to within half a pixel.
        assert abs(centre_x) <= 0.5 * PITCH + 1e-9 and abs(centre_y) <= 0.5 * PITCH + 1e-9
        flat = GooLayerStream(reader, raster_phase_px=[0.0, 0.0])
        assert flat.grid.x0 == pytest.approx(-153.36 / 2) and flat.grid.y0 == pytest.approx(-77.76 / 2)


def _plan_fixture(phase):
    from test_island_truncation import GRID, IslandPolicy, plan_truncation, settings_for, stream, wavy
    settings = settings_for()
    settings['printer']['raster_phase_px'] = list(phase)
    masks = wavy()
    result = plan_truncation(stream(masks), settings, IslandPolicy.from_settings(settings), grid=GRID, final=False)
    return settings, masks, result, GRID, stream


def test_truncation_plan_records_the_lattice_its_seeds_are_pixels_of():
    _, _, result, _, _ = _plan_fixture((-0.5, 0.5))
    assert result.metrics['raster_phase_px'] == [-0.5, 0.5]


def test_replay_on_the_same_phase_matches_every_seed_and_is_silent():
    from voxelmill.island_truncation import TruncationPlan, replay_plan
    settings, masks, result, grid, stream = _plan_fixture((-0.5, 0.5))
    loaded = TruncationPlan.from_dict(result.to_dict())
    replayed = replay_plan(stream(masks), loaded, settings, grid=grid)
    assert replayed.metrics['unmatched_seeds'] == []
    assert replayed.metrics['raster_phase_mismatch'] is False
    assert 'raster_phase_note' not in replayed.metrics


def test_replay_of_a_plan_from_before_the_phase_says_which_lattice_it_was_saved_on():
    """A plan saved by 0.6.x has no phase key; it replays on [0, 0] silently and warns elsewhere."""
    from voxelmill.island_truncation import TruncationPlan, replay_plan
    settings, masks, result, grid, stream = _plan_fixture((0.0, 0.0))
    old = result.to_dict()
    del old['metrics']['raster_phase_px']
    loaded = TruncationPlan.from_dict(old)
    exact = replay_plan(stream(masks), loaded, settings, grid=grid)
    assert exact.metrics['raster_phase_mismatch'] is False and exact.metrics['unmatched_seeds'] == []
    settings['printer']['raster_phase_px'] = [-0.5, 0.5]
    moved = replay_plan(stream(masks), loaded, settings, grid=grid)
    assert moved.metrics['raster_phase_mismatch'] is True
    assert moved.metrics['saved_raster_phase_px'] == [0.0, 0.0]
    assert 'printer.raster_phase_px' in moved.metrics['raster_phase_note']


@pytest.mark.parametrize('mirror_x,mirror_y', [(True, False), (False, True), (True, True)])
def test_a_centred_box_is_written_to_the_same_pixels_whatever_the_image_mirror(tmp_path, mirror_x, mirror_y):
    """The phase is in image axes: flipping an axis of a symmetric part must not move it in the image."""
    half = 500.25 * PITCH
    source = tmp_path / 'box.stl'
    write_stl(source, box_triangles(-half, half, -half / 2, half / 2, 0.0, 0.1).astype(np.float32))
    images = {}
    for flags in ((False, False), (mirror_x, mirror_y)):
        settings = mars_settings(image_mirror_x=flags[0], image_mirror_y=flags[1],
                                 goo_header_mirror_x='auto', goo_header_mirror_y='auto',
                                 goo_reader_header_mirror='auto', image_mirror_verified=True,
                                 name='Mirror test panel')
        output = tmp_path / f'box-{int(flags[0])}{int(flags[1])}.goo'
        assert slice_stl(source, output, settings)['written']
        with GooReader(output) as reader:
            images[flags] = reader.decode(0) > 0
    plain, mirrored = images[(False, False)], images[(mirror_x, mirror_y)]
    assert plain.sum() == 1001 * 501
    assert np.array_equal(plain, mirrored)
