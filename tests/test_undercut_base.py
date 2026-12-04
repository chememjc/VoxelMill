"""The signed base edge slope: a -30 degree undercut pry lip, chamfers, and the minimum foot."""
import math
import pathlib

import numpy as np
import pytest
import manifold3d as m

from voxelmill.bases import _outer_regions, build_base
from voxelmill.config import BASE_TYPES, resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.geometry import _reserve, undercut_growth_mm

ROOT = pathlib.Path(__file__).resolve().parents[1]
FEET = np.array([[-10, -10], [-10, 10], [10, -10], [10, 10], [0, 3]], dtype=float)
ADDED = [kind for kind in BASE_TYPES if kind != 'none']
LATTICES = ('grid', 'hex', 'triangle')


def settings_for(kind, **parameters):
    support = {'base_type': kind, 'base_touch_diameter_mm': 3.0, 'base_thickness_mm': 1.0}
    if kind in ('plate', 'none'):
        del support['base_touch_diameter_mm'], support['base_thickness_mm']
    support.update(parameters)
    return resolve_settings(overrides={'support': support})


def make(kind, feet=FEET, radius=.6, **parameters):
    return build_base(feet, settings_for(kind, **parameters), radius)


def bounds(section):
    x0, y0, x1, y1 = section.bounds()
    return np.array([x0, y0, x1, y1])


def difference(a, b):
    """Area of the symmetric difference of two cross sections."""
    return (a - b).area() + (b - a).area()


def band(solid, layer, height=.05):
    return solid.slice((layer + .5) * height)


@pytest.mark.parametrize('kind', ADDED)
def test_the_default_is_a_30_degree_undercut_with_the_lip_thickness_times_tangent(kind):
    result = make(kind)
    record, solid = result['record'], result['solid']
    lip = 1.0 * math.tan(math.radians(30))
    assert record['edge_slope_deg'] == -30 and record['edge_lip_mm'] == pytest.approx(lip)
    assert lip == pytest.approx(.5774, abs=1e-4)
    assert solid.status() == m.Error.NoError and record['connected_components'] == (
        len(solid.decompose()))
    # The top keeps the footprint's extent and the plate contact is smaller.
    first, last = band(solid, 0), band(solid, 19)
    expected = lip
    assert last.area() > first.area()
    assert record['top_area_mm2'] == pytest.approx(solid.slice(1 - 1e-6).area(), rel=1e-6)
    assert record['contact_area_mm2'] == pytest.approx(solid.slice(1e-6).area(), rel=1e-6)
    assert record['contact_area_mm2'] < record['top_area_mm2']
    if kind in LATTICES + ('plate',):
        # One outer outline, so each side of the bounding box moves by the lip
        # (a rim or the plate hull is not grown by the minimum foot here).
        assert record['min_foot_expansion_mm'] == 0
        np.testing.assert_allclose(bounds(first)[:2] - bounds(last)[:2], expected, atol=1e-6)
        np.testing.assert_allclose(bounds(last)[2:] - bounds(first)[2:], expected, atol=1e-6)


@pytest.mark.parametrize('kind', ADDED)
@pytest.mark.parametrize('slope', [-30.0, 30.0, 0.0])
def test_every_base_type_builds_one_clean_solid_at_each_sign(kind, slope):
    result = make(kind, base_edge_slope_deg=slope)
    solid, record = result['solid'], result['record']
    assert solid.status() == m.Error.NoError and not solid.is_empty()
    assert solid.volume() == pytest.approx(record['volume_mm3'])
    box = np.asarray(solid.bounding_box()).reshape(2, 3)
    assert box[0, 2] == pytest.approx(0) and box[1, 2] == pytest.approx(1.0)
    if kind in ('skeleton', 'triangle', 'grid', 'hex'):
        assert record['connected_components'] == 1
    if slope > 0:
        assert record['edge_setback_mm'] == pytest.approx(math.tan(math.radians(30)))
        assert record['contact_area_mm2'] > solid.slice(1 - 1e-6).area()
    elif slope == 0:
        assert 'edge_lip_mm' not in record
    flat = make(kind, base_edge_slope_deg=0.0)['solid']
    assert (solid.volume() < flat.volume()) == (slope != 0)


@pytest.mark.parametrize('kind', LATTICES)
def test_only_the_outer_perimeter_is_undercut_so_interior_holes_stay_vertical(kind):
    solid = make(kind)['solid']
    holes = []
    for layer in (0, 7, 13, 19):
        _simple, holey = _outer_regions(band(solid, layer))
        assert len(holey) == 1
        holes.append(holey[0][1])
    assert holes[0].area() > 0
    for other in holes[1:]:
        assert difference(holes[0], other) == pytest.approx(0, abs=1e-6)


def test_the_inner_side_of_a_perimeter_strut_is_vertical_while_the_outer_side_recedes():
    solid = make('grid')['solid']
    outer_first, _ = _outer_regions(band(solid, 0))[1][0]
    outer_last, _ = _outer_regions(band(solid, 19))[1][0]
    assert outer_last.area() - outer_first.area() > 20
    inner = [(region - band(solid, i)) for i, region in ((0, outer_first), (19, outer_last))]
    assert difference(inner[0], inner[1]) < 1e-6


def test_every_pad_gets_its_own_undercut_outline():
    solid = make('pad')['solid']
    first, last = band(solid, 0), band(solid, 19)
    assert len(first.decompose()) == len(last.decompose()) == 5
    for small, large in zip(sorted(first.decompose(), key=lambda s: tuple(bounds(s)[:2])),
                            sorted(last.decompose(), key=lambda s: tuple(bounds(s)[:2]))):
        assert (large.bounds()[2] - large.bounds()[0]) - (small.bounds()[2] - small.bounds()[0]) == (
            pytest.approx(2 * 0.5774, abs=1.5e-2))


def test_the_staircase_is_one_printed_layer_per_step():
    result = make('pad')
    record = result['record']
    assert record['edge_steps'] == 20 and record['edge_step_mm'] == pytest.approx(.05)
    widths = [band(result['solid'], i).bounds()[2] - band(result['solid'], i).bounds()[0]
              for i in range(20)]
    # Wider every layer up to the top, never narrower, and constant within a layer.
    assert all(b >= a - 1e-9 for a, b in zip(widths, widths[1:]))
    low, high = result['solid'].slice(.051).bounds(), result['solid'].slice(.099).bounds()
    np.testing.assert_allclose(low, high)


# ---- minimum foot ------------------------------------------------------------

def test_a_pad_the_undercut_would_thin_below_the_minimum_grows_outward_to_keep_it():
    # 1.6 mm pad, 1 mm thick: the bottom would be 1.6 - 2 * 0.577 = 0.445 mm wide.
    result = make('pad', feet=[[0, 0]], base_touch_diameter_mm=1.6)
    record = result['record']
    assert record['min_foot_mm'] == pytest.approx(.8)
    assert record['min_foot_basis'] == 'half the pad touch diameter'
    assert record['min_foot_expansion_mm'] == pytest.approx(
        (.8 + 2 * .5774 - 1.6 * math.cos(math.pi / 24)) / 2, abs=1e-3)
    assert record['min_foot_satisfied'] is True
    bottom, top = result['solid'].slice(1e-6).bounds(), result['solid'].slice(1 - 1e-6).bounds()
    assert bottom[2] - bottom[0] >= .8 - 2e-3
    assert top[2] - top[0] == pytest.approx(1.6 + 2 * record['min_foot_expansion_mm'], abs=2e-3)


def test_a_configured_minimum_foot_overrides_the_derived_one():
    derived = make('pad', feet=[[0, 0]], base_touch_diameter_mm=3.0)['record']
    wide = make('pad', feet=[[0, 0]], base_touch_diameter_mm=3.0, base_min_foot_mm=2.4)
    assert derived['min_foot_expansion_mm'] == 0
    assert wide['record']['min_foot_basis'] == 'support.base_min_foot_mm'
    assert wide['record']['min_foot_expansion_mm'] == pytest.approx(
        (2.4 + 2 * .5774 - 3.0 * math.cos(math.pi / 24)) / 2, abs=1e-3)
    bottom = wide['solid'].slice(1e-6).bounds()
    assert bottom[2] - bottom[0] >= 2.4 - 2e-3


@pytest.mark.parametrize('kind', LATTICES)
def test_a_lattice_rim_is_never_narrower_than_the_minimum_at_the_plate(kind):
    minimum = 1.4
    result = make(kind, base_strut_width_mm=1.0, base_cell_size_mm=6.0, base_min_foot_mm=minimum)
    record = result['record']
    assert record['min_foot_expansion_mm'] == pytest.approx(minimum + .5774 - 1.0, abs=1e-3)
    assert record['min_foot_satisfied'] is True
    plate = result['solid'].slice(1e-6)
    _simple, holey = _outer_regions(plate)
    (outline, holes), = holey
    # Every opening stays at least `minimum` from the outer edge: the rim is that wide.
    assert (holes - outline.offset(-(minimum - 2e-3))).area() < 1e-6
    # Without the growth the same base's rim would be 1.0 - 0.577 wide.
    bare = make(kind, base_strut_width_mm=1.0, base_cell_size_mm=6.0,
                base_min_foot_mm=.01)['solid'].slice(1e-6)
    (bare_outline, bare_holes), = _outer_regions(bare)[1]
    assert (bare_holes - bare_outline.offset(-(1.0 - .5774 - 2e-3))).area() < 1e-6
    if kind != 'triangle':      # its outline strut sits half outside the hull frame
        assert (bare_holes - bare_outline.offset(-(1.0 - .5774 + 0.05))).area() > .5


def test_skeleton_struts_are_never_narrower_than_the_minimum_at_the_plate():
    minimum = 1.4
    result = make('skeleton', feet=[[-8, 0], [8, 0]], base_touch_diameter_mm=3.0,
                  base_strut_width_mm=1.0, base_min_foot_mm=minimum)
    assert result['record']['min_foot_satisfied'] is True
    plate = result['solid'].slice(1e-6)
    # Width of the strut midway between the pads, along its normal.
    strip = plate ^ m.CrossSection.square((1.0, 20.0), True)
    x0, y0, x1, y1 = strip.bounds()
    assert y1 - y0 >= minimum - 2e-3
    bare = make('skeleton', feet=[[-8, 0], [8, 0]], base_touch_diameter_mm=3.0,
                base_strut_width_mm=1.0, base_min_foot_mm=0.2)['solid'].slice(1e-6)
    x0, y0, x1, y1 = (bare ^ m.CrossSection.square((1.0, 20.0), True)).bounds()
    assert y1 - y0 < minimum


def test_without_enough_undercut_the_minimum_foot_does_nothing():
    result = make('grid', base_edge_slope_deg=0.0)
    assert 'min_foot_expansion_mm' not in result['record']


def test_the_default_minimum_for_strut_bases_is_half_the_strut_width():
    record = make('skeleton', base_strut_width_mm=1.2)['record']
    assert record['min_foot_mm'] == pytest.approx(.6) and record['min_foot_basis'] == 'half the strut width'
    assert record['min_foot_expansion_mm'] == pytest.approx(
        (.6 + 2 * .5774 - 1.2 * math.cos(math.pi / 32)) / 2, abs=1e-3)


# ---- plate fit, trimming and reserve ------------------------------------------

def printer(**extra):
    return {'build_mm': [60., 40., 165.], 'pixels': [1200, 800], 'pixel_pitch_mm': [.05, .05],
            'edge_clearance_mm': 2.0, **extra}


@pytest.mark.parametrize('kind', ['pad', 'grid', 'plate'])
def test_edge_trimming_acts_on_the_widest_outline_and_the_lip_survives_it(kind):
    overrides = {'support': {'base_type': kind}, 'printer': printer()}
    if kind != 'plate':
        overrides['support'].update(base_touch_diameter_mm=4.0, base_thickness_mm=1.0)
    settings = resolve_settings(overrides=overrides)
    limit = 30 - 2.0
    feet = [[limit - 1.0, 0.0], [0.0, 0.0], [-8.0, 3.0]]
    result = build_base(feet, settings, .45)
    solid, record = result['solid'], result['record']
    top = solid.slice(1 - 1e-6).bounds()
    plate = solid.slice(1e-6).bounds()
    assert top[2] <= limit + 1e-9
    assert record['raft_autofit']['fitted'] and record['raft_autofit']['applied']
    # The cut edge is itself undercut: the plate contact stops short of the limit.
    assert plate[2] < top[2] - .5
    assert record['top_area_mm2'] == pytest.approx(solid.slice(1 - 1e-6).area(), rel=1e-6)


def test_a_minimum_foot_growth_stopped_by_the_plate_edge_is_reported_not_hidden():
    settings = resolve_settings(overrides={
        'support': {'base_type': 'pad', 'base_touch_diameter_mm': 1.6, 'base_thickness_mm': 1.0},
        'printer': printer()})
    limit = 28.0
    result = build_base([[limit - .85, 0.0]], settings, .4)
    record = result['record']
    assert record['min_foot_expansion_mm'] > 0 and record['min_foot_satisfied'] is False
    assert result['solid'].bounding_box()[3] <= limit + 1e-9


def test_the_placement_reserve_includes_the_growth_a_thin_pad_needs():
    thin = settings_for('pad', base_touch_diameter_mm=1.6)
    flat = settings_for('pad', base_touch_diameter_mm=1.6, base_edge_slope_deg=0.0)
    wide = settings_for('pad', base_touch_diameter_mm=6.0)
    assert undercut_growth_mm(flat) == 0 and undercut_growth_mm(wide) == 0
    assert undercut_growth_mm(thin) == pytest.approx(
        make('pad', feet=[[0, 0]], base_touch_diameter_mm=1.6)['record']['min_foot_expansion_mm'], abs=1e-9)
    assert _reserve(thin) == pytest.approx(.8 + undercut_growth_mm(thin))
    assert _reserve(flat) == .8 and _reserve(wide) == 3.0


def test_the_slope_is_validated_from_minus_60_to_below_90():
    for good in (-60, -30, 0, 45, 89.9):
        assert resolve_settings(overrides={'support': {'base_edge_slope_deg': good}})
    for bad in (-60.1, -90, 90, 120, float('nan')):
        with pytest.raises(VoxelMillError, match='base_edge_slope_deg'):
            resolve_settings(overrides={'support': {'base_edge_slope_deg': bad}})
    with pytest.raises(VoxelMillError):
        resolve_settings(overrides={'support': {'base_min_foot_mm': -1}})
    # Every base type accepts it, including plate; none simply has no base to shape.
    for kind in BASE_TYPES:
        assert resolve_settings(overrides={'support': {'base_type': kind, 'base_edge_slope_deg': -45}})


def test_an_undercut_that_removes_the_base_is_refused_with_the_height_it_reached():
    with pytest.raises(VoxelMillError, match='undercuts the base away'):
        make('pad', feet=[[0, 0]], base_touch_diameter_mm=1.6, base_thickness_mm=3.0,
             base_edge_slope_deg=-60.0, base_min_foot_mm=0.01)


def test_a_one_layer_base_has_no_room_for_an_undercut_and_says_so():
    record = make('pad', base_thickness_mm=.05)['record']
    assert record['edge_undercut'] is False and record['edge_lip_mm'] == 0
    assert 'no room' in record['edge_note']


def test_the_plate_raft_from_feet_supports_both_signs():
    from voxelmill.geometry import raft_from_feet
    under = raft_from_feet(FEET, .6, 2, 1, .25, slope_deg=-30)
    chamfer = raft_from_feet(FEET, .6, 2, 1, .25, slope_deg=30)
    assert under.slice(1e-6).area() < under.slice(1 - 1e-6).area()
    assert chamfer.slice(1e-6).area() > chamfer.slice(1 - 1e-6).area()
    assert under.slice(1 - 1e-6).area() == pytest.approx(chamfer.slice(1e-6).area(), rel=1e-6)
    with pytest.raises(VoxelMillError):
        raft_from_feet(FEET, .6, 2, 1, .25, slope_deg=-95)


# ---- the real pipeline -----------------------------------------------------------

def _prepare_and_slice(tmp_path, kind, slope, **support):
    from voxelmill.goo import GooReader, slice_stl
    from voxelmill.pipeline import prepare
    settings = resolve_settings(overrides={
        'support': {'base_type': kind, 'base_edge_slope_deg': slope, **support},
        'printer': {'pixels': [800, 600], 'pixel_pitch_mm': [0.05, 0.05], 'build_mm': [40., 30., 165.]}})
    stl = tmp_path / f'{kind}{slope:g}{len(support)}.stl'
    report = prepare(ROOT / 'fixtures/shapes/cube.stl', settings, output=stl)
    goo = stl.with_suffix('.goo')
    assert slice_stl(stl, goo, settings)['written']
    with GooReader(goo) as reader:
        layers = {index: reader.decode(index) > 127 for index in (0, 5, 10, 15, 19)}
    return settings, report, layers


def extent(mask):
    rows, cols = np.nonzero(mask)
    return np.array([cols.min(), rows.min(), cols.max(), rows.max()])


@pytest.mark.parametrize('kind', ['grid', 'plate'])
def test_prepare_and_slice_keep_the_lip_and_pass_validation_as_before(tmp_path, kind):
    settings, report, layers = _prepare_and_slice(tmp_path, kind, -30.0)
    _, flat_report, _ = _prepare_and_slice(tmp_path, kind, 0.0)
    assert report['validation']['passed'], report['validation']['checks']
    checks, flat = report['validation']['checks'], flat_report['validation']['checks']
    assert checks == flat
    for run in (report, flat_report):
        run['islands']['routing'].pop('seconds', None)
    assert report['islands'] == flat_report['islands']
    pixel = settings['printer']['pixel_pitch_mm'][0]
    first, last = extent(layers[0]), extent(layers[19])
    lip_px = 1.0 * math.tan(math.radians(30)) / pixel
    # The plate-contact outline sits inside the top base layer by the lip, on every side.
    assert np.all(np.abs((last[2:] - first[2:]) - lip_px) <= 1.0)
    assert np.all(np.abs((first[:2] - last[:2]) - lip_px) <= 1.0)
    # Nothing is smaller going up: each layer contains the one below it.
    order = sorted(layers)
    for below, above in zip(order, order[1:]):
        assert (layers[below] & ~layers[above]).sum() < 40      # pixel noise at most
    base = report['validation']['metrics']['supports']['base']
    assert base['edge_slope_deg'] == -30 and base['edge_lip_mm'] == pytest.approx(.5774, abs=1e-3)
    assert report['validation']['checks']['plate_fit'] == 'pass'


def test_the_lattice_holes_are_identical_on_every_printed_base_layer(tmp_path):
    from scipy import ndimage
    _, _, layers = _prepare_and_slice(tmp_path, 'grid', -30.0, base_touch_diameter_mm=2.4)

    def holes(mask):
        labels, count = ndimage.label(~mask)
        edge = set(np.unique(np.r_[labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
        return np.isin(labels, [i for i in range(1, count + 1) if i not in edge])

    reference = holes(layers[19])
    assert reference.sum() > 5000
    for index in (0, 5, 10, 15):
        difference = holes(layers[index]) ^ reference
        # Supports start inside the base; allow only isolated edge pixels.
        assert difference.sum() <= 0.002 * reference.sum()
