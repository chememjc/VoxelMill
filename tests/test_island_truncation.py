"""Island truncation: region tracking, decisions, and the replayed removal."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import Layer, VoxelMillError
from voxelmill.island_truncation import (
    IslandPolicy, IslandTracker, TruncatingLayerStream, TruncationPlan, plan_truncation,
    replay_plan, track_islands)
from voxelmill.keepout import KeepOuts, contact_blocked
from voxelmill.raster import RasterGrid
from voxelmill.validation import _RunLayer, analyze_layers

H = 0.05
PITCH = 0.05
GRID = RasterGrid(60, 24, 0.0, 0.0, PITCH, PITCH)


def settings_for(workers=1, min_overlap=1, **handling):
    settings = resolve_settings(overrides={
        'support': {'min_overlap_pixels': min_overlap},
        'resources': {'workers': workers}})
    settings['island_handling'] = {**settings.get('island_handling', {}), 'mode': 'keepout',
                                   **handling}
    return settings


def blank(layers):
    return [np.zeros((GRID.height, GRID.width), np.uint8) for _ in range(layers)]


def stream(masks):
    return [Layer(i, (i + .5) * H, m.copy()) for i, m in enumerate(masks)]


def pillar(masks, top=None):
    """A plate-supported column on the left, as tall as the build."""
    for mask in masks[:top]:
        mask[4:20, 0:8] = 1
    return masks


def plan(masks, settings, final=False, **context):
    policy = IslandPolicy.from_settings(settings, **context)
    return plan_truncation(stream(masks), settings, policy, grid=GRID, final=final)


def islands_after(masks, plan_, settings):
    report = analyze_layers(TruncatingLayerStream(stream(masks), plan_), GRID, settings,
                            track_voids=False, check_growth=False)
    return report.metrics['island_components'], report


def wavy():
    """A ceiling that joins the pillar at layer 8, with a 2-layer and a 6-layer dip."""
    masks = pillar(blank(14))
    for i in range(8, 14):
        masks[i][4:20, 8:50] = 1
    for i in range(6, 8):          # shallow dip: born at 6, joins at 8 -> 0.1 mm
        grow = i - 6
        masks[i][8:14, 18 - grow:22 + grow] = 1
    for i in range(2, 8):          # deep dip: born at 2, joins at 8 -> 0.3 mm
        grow = (i - 2) // 2
        masks[i][8:14, 38 - grow:42 + grow] = 1
    return masks


def cone(layers=12, start=3):
    """A plate-supported pillar and a cone tip pointing down that never joins it."""
    masks = pillar(blank(layers))
    for i in range(start, layers):
        r = min(5, (i - start) // 2)
        masks[i][12 - r:13 + r, 40 - r:41 + r] = 1
    return masks


def by_layer(records):
    return sorted(records, key=lambda record: record['first_layer'])


def test_wavy_surface_truncates_the_shallow_dip_and_supports_the_deep_one():
    masks = wavy()
    settings = settings_for()
    result = plan(masks, settings)
    deep, shallow = by_layer(result.records)
    assert shallow['first_layer'] == 6 and shallow['merged']
    assert shallow['depth_mm'] == pytest.approx(0.1)
    assert (shallow['action'], shallow['reason']) == ('truncate', 'threshold')
    assert deep['first_layer'] == 2 and deep['depth_mm'] == pytest.approx(0.3)
    assert deep['action'] == 'support'
    assert result.layers == {6, 7}
    # Only the supported root's birth is left as an island once the other is removed.
    count, report = islands_after(masks, result, settings)
    births = [tuple(np.round(d.position_mm, 4)) for d in report.diagnostics
              if d.code == 'raster_island']
    assert count == 1 and births == [tuple(deep['birth_positions_mm'][0])]


def test_birth_position_matches_the_raster_island_diagnostic():
    masks = wavy()
    settings = settings_for()
    report = analyze_layers(stream(masks), GRID, settings, track_voids=False)
    diagnostics = sorted(tuple(np.round(d.position_mm, 4)) for d in report.diagnostics
                         if d.code == 'raster_island')
    result = plan(masks, settings)
    assert sorted(tuple(r['birth_positions_mm'][0]) for r in result.records) == diagnostics


def test_a_cone_tip_that_never_joins_is_remaining_and_the_volume_cap_keeps_it():
    masks = cone()
    settings = settings_for()
    result = plan(masks, settings, final=True)
    (record,) = result.records
    assert record['depth_mm'] is None and not record['merged'] and record['open_at_end']
    assert (record['action'], record['reason']) == ('truncate', 'remaining')
    assert result.totals()['remaining']['count'] == 1
    assert islands_after(masks, result, settings)[0] == 0

    capped = plan(masks, settings_for(remaining_max_volume_mm3=1e-4), final=True)
    (record,) = capped.records
    assert record['action'] == 'keep' and record['flags'] == ['over_volume_cap']
    assert not capped.layers

    assert plan(masks, settings_for(remaining='fail'), final=True).records[0]['action'] == 'fail'
    assert plan(masks, settings_for(remaining='keep'), final=True).records[0]['action'] == 'keep'
    # Without the final pass it is simply a root to support.
    assert plan(masks, settings).records[0]['action'] == 'support'


def test_a_particle_that_ends_before_the_build_does_never_joins_either():
    masks = cone(layers=12)
    for mask in masks[7:]:
        mask[:, 30:] = 0
    (record,) = plan(masks, settings_for(), final=False).records
    assert record['depth_mm'] is None and not record['open_at_end'] and not record['merged']
    assert record['last_layer'] == 6


@pytest.mark.parametrize('depth_layers, action, tip', [(6, 'truncate', None),
                                                       (16, 'support', 'fine_tip')])
def test_an_island_in_a_keepout_is_truncated_only_up_to_the_keepout_depth(depth_layers, action, tip):
    masks = pillar(blank(4 + depth_layers + 2))
    join = 4 + depth_layers
    for i in range(4, join):
        masks[i][8:14, 30:36] = 1
    for i in range(join, len(masks)):
        masks[i][4:20, 8:40] = 1
    settings = settings_for()
    birth = [*GRID.xy(8, 30), 4.5 * H]
    result = plan(masks, settings, paint={'blocked': [birth], 'enforced': []}, spacing_mm=1.0)
    (record,) = result.records
    assert record['depth_mm'] == pytest.approx(depth_layers * H)
    assert record['keepout_sources'] == ['paint']
    assert record['action'] == action and record['tip'] == tip
    assert record['reason'] == 'keepout' and record['override'] == (action == 'support')
    # The same island outside the keepout: too deep for the small threshold either way.
    outside = plan(masks, settings).records[0]
    assert outside['action'] == 'support' and not outside['override']


def test_physical_mode_supports_keepout_islands_and_honours_truncate_small():
    masks = wavy()
    shallow_birth = [*GRID.xy(8, 18), 6.5 * H]
    physical = settings_for(mode='physical', truncate_small=False)
    records = by_layer(plan(masks, physical, removed_contacts=[shallow_birth],
                            spacing_mm=1.0).records)
    assert [r['action'] for r in records] == ['support', 'support']
    assert records[1]['override'] and records[1]['tip'] == 'support'
    assert records[1]['keepout_sources'] == ['removed']
    custom = settings_for(mode='physical', truncate_small=True)
    assert by_layer(plan(masks, custom).records)[1]['action'] == 'truncate'
    ignored = settings_for(removed_contacts_as_keepouts=False)
    record = by_layer(plan(masks, ignored, removed_contacts=[shallow_birth],
                           spacing_mm=1.0).records)[1]
    assert record['keepout_sources'] == [] and record['reason'] == 'threshold'


def test_two_islands_that_meet_before_joining_are_one_root():
    masks = pillar(blank(12))
    for i in range(3, 9):
        masks[i][8:12, 20:24] = 1
    for i in range(4, 9):
        masks[i][8:12, 34:38] = 1
    for i in range(6, 9):
        masks[i][9:11, 24:34] = 1      # unsupported bridge between them
    for i in range(9, 12):
        masks[i][4:20, 8:40] = 1
    result = plan(masks, settings_for(small_max_depth_mm=0.3))
    (record,) = result.records
    assert record['births'] == 2 and len(record['birth_positions_mm']) == 2
    assert record['first_layer'] == 3 and record['depth_mm'] == pytest.approx(6 * H)
    assert record['action'] == 'truncate'
    assert record['max_area_mm2'] == pytest.approx((16 + 16 + 20) * PITCH ** 2)
    assert islands_after(masks, result, settings_for())[0] == 0


def test_a_root_that_joins_on_one_side_and_continues_on_the_other():
    masks = pillar(blank(16))
    for i in range(3, 6):
        masks[i][8:12, 10:40] = 1      # island bar, not touching the pillar
    for i in range(6, 8):
        masks[i][8:12, 6:20] = 1       # left part reaches the pillar: supported
        masks[i][8:12, 30:40] = 1      # right part keeps floating
    for i in range(8, 13):
        masks[i][8:12, 30:40] = 1
    settings = settings_for(small_max_depth_mm=1.0)
    (record,) = plan(masks, settings).records
    assert record['merged'] and record['last_layer'] == 12
    assert record['depth_mm'] == pytest.approx((13 - 3) * H)
    assert record['action'] == 'truncate'
    result = plan(masks, settings)
    removed = TruncatingLayerStream(stream(masks), result)
    layers = list(removed)
    assert not layers[4].mask[8:12, 10:40].any()
    assert layers[6].mask[8:12, 8:20].all(), 'the supported part stands on the pillar'
    assert not layers[6].mask[8:12, 30:40].any()
    assert islands_after(masks, result, settings)[0] == 0


def test_min_overlap_three_makes_a_one_pixel_touch_an_island():
    masks = pillar(blank(8))
    masks[2][12, 8:11] = 1             # a spur off the pillar, part of its component
    masks[3][10:15, 10:16] = 1         # a slab over the spur's tip: one pixel of overlap
    for i in range(4, 8):
        masks[i][4:20, 8:20] = 1
    loose = plan(masks, settings_for(min_overlap=1))
    strict = plan(masks, settings_for(min_overlap=3))
    assert loose.records == []
    (record,) = strict.records
    assert record['first_layer'] == 3 and record['action'] == 'truncate'
    assert islands_after(masks, strict, settings_for(min_overlap=3))[0] == 0


def test_antialiased_fringe_is_material_and_is_removed_with_its_island():
    masks = wavy()
    for i in (6, 7):
        core = masks[i] == 1
        fringe = np.zeros_like(core)
        fringe[:, 1:] |= core[:, :-1]
        fringe[:, :-1] |= core[:, 1:]
        masks[i] = np.where(core, 255, np.where(fringe, 96, 0)).astype(np.uint8)
    masks = [np.where(m == 1, 255, m).astype(np.uint8) for m in masks]
    settings = settings_for()
    result = plan(masks, settings)
    shallow = by_layer(result.records)[1]
    lit = sum(int(np.count_nonzero(masks[i][8:14, 10:30])) for i in (6, 7))
    assert shallow['pixels'] == lit
    out = list(TruncatingLayerStream(stream(masks), result))
    assert not out[6].mask[8:14, 10:30].any() and not out[7].mask[8:14, 10:30].any()
    assert islands_after(masks, result, settings)[0] == 1


def test_dense_runs_and_worker_counts_agree(monkeypatch):
    masks = wavy()
    for i in range(3, 9):
        masks[i][16:19, 52:55] = 1      # plus a cone-like floating piece
    seen = []
    original = IslandTracker.add

    def spy(self, layer, labels, count, islands):
        seen.append(isinstance(labels, _RunLayer))
        return original(self, layer, labels, count, islands)
    monkeypatch.setattr(IslandTracker, 'add', spy)

    def run(flag, workers):
        monkeypatch.setenv('VOXELMILL_NATIVE_RUNS', flag)
        seen.clear()
        result = plan(masks, settings_for(workers=workers), final=True)
        kinds = set(seen)
        return json.dumps(result.to_dict(), sort_keys=True), {
            index: [m.tolist() for m in result._layers()[index]] for index in result.layers}, kinds

    dense = run('0', 1)
    runs = run('1', 1)
    pooled = run('1', 4)
    assert dense[2] == {False} and runs[2] == {True}
    assert dense[:2] == runs[:2] == pooled[:2]


def test_a_support_column_standing_only_on_a_truncated_island_goes_with_it():
    masks = cone(layers=14)
    for mask in masks[3:]:
        mask[:, 30:] = 0
    for i in range(3, 6):
        masks[i][10:15, 36:45] = 1     # the island
    for i in range(6, 14):
        masks[i][12, 40] = 1           # a one-pixel column standing on it
    settings = settings_for()
    result = plan(masks, settings, final=True)
    (record,) = result.records
    assert record['action'] == 'truncate' and record['last_layer'] == 13
    out = list(TruncatingLayerStream(stream(masks), result))
    assert not any(layer.mask[:, 30:].any() for layer in out)
    assert out[10].mask[4:20, 0:8].all(), 'the plate-supported pillar is untouched'


def test_width_is_the_thickest_point_and_caps_the_small_threshold():
    masks = pillar(blank(8))
    for i in range(3, 5):
        masks[i][8:15, 20:27] = 1      # 7 x 7 square
        masks[i][2, 30:58] = 1         # 1 px wide bar
    for i in range(5, 8):
        masks[i][2:20, 8:58] = 1
    settings = settings_for()
    square, bar = sorted(plan(masks, settings).records, key=lambda r: -r['width_mm'])
    assert square['width_mm'] == pytest.approx(2 * 4 * PITCH)
    assert bar['width_mm'] == pytest.approx(2 * PITCH)
    capped = plan(masks, settings_for(small_max_width_mm=0.2))
    actions = {round(r['width_mm'], 3): r['action'] for r in capped.records}
    assert actions == {0.4: 'support', 0.1: 'truncate'}
    area = plan(masks, settings_for(small_max_area_mm2=30 * PITCH ** 2))
    actions = {round(r['width_mm'], 3): r['action'] for r in area.records}
    assert actions == {0.4: 'support', 0.1: 'truncate'}


def test_plan_round_trips_through_json_and_replays_the_same_pixels():
    masks = wavy()
    settings = settings_for()
    result = plan(masks, settings)
    data = json.loads(json.dumps(result.to_dict()))
    loaded = TruncationPlan.from_dict(data)
    assert loaded.records == result.records and loaded.needs_replay
    assert loaded.apply(6, masks[6]) is masks[6]
    replayed = replay_plan(stream(masks), loaded, settings, grid=GRID)
    assert not replayed.needs_replay and replayed.metrics['unmatched_seeds'] == []
    assert [r['action'] for r in replayed.records] == [r['action'] for r in result.records]
    for index in range(len(masks)):
        assert np.array_equal(replayed.apply(index, masks[index]), result.apply(index, masks[index]))
    runs = list(result.runs_for(by_layer(result.records)[1]['id']))
    assert [entry[0] for entry in runs] == [6, 7]
    with pytest.raises(VoxelMillError):
        TruncationPlan.from_dict({'version': 99})


def test_the_tracker_does_not_change_the_validation_report():
    masks = wavy()
    settings = settings_for()

    def report(tracker):
        result = analyze_layers(stream(masks), GRID, settings, track_voids=True,
                                island_tracker=tracker)
        result.metrics.pop('seconds')
        return (result.checks, json.dumps(result.metrics, sort_keys=True, default=str),
                [(d.code, d.layer, d.position_mm, d.details) for d in result.diagnostics])
    assert report(None) == report(IslandTracker(GRID, settings))


def test_removing_every_truncated_root_leaves_no_new_island():
    """Membership does not depend on decisions, so removal never births a new island."""
    masks = wavy()
    for i in range(3, 9):
        masks[i][16:19, 52:55] = 1
    settings = settings_for()
    for final in (False, True):
        result = plan(masks, settings, final=final)
        kept = {tuple(r['birth_positions_mm'][0]) for r in result.records
                if r['action'] != 'truncate'}
        _, report = islands_after(masks, result, settings)
        left = {tuple(np.round(d.position_mm, 4)) for d in report.diagnostics
                if d.code == 'raster_island'}
        assert left <= kept
        if final:
            assert not left


def test_mode_off_is_inactive_and_reads_nothing():
    settings = settings_for(mode='off')
    policy = IslandPolicy.from_settings(settings)
    assert not policy.active

    def boom():
        raise AssertionError('the stream must not be read')
        yield
    result = plan_truncation(boom(), settings, policy, grid=GRID)
    assert result.records == [] and not result.layers
    tracker, _ = track_islands(stream(cone()), settings, grid=GRID)
    root = tracker.finish()[0]
    assert policy.classify(root).action == 'support'
    assert policy.final(root, policy.classify(root)).action == 'keep'
    assert math.isinf(root.depth_mm)


def test_pruned_runs_are_released_for_roots_that_cannot_be_truncated():
    masks = cone(layers=30)
    settings = settings_for(remaining='keep')
    policy = IslandPolicy.from_settings(settings)
    tracker, _ = track_islands(stream(masks), settings, grid=GRID,
                               can_truncate=policy.can_truncate(final=True))
    (root,) = tracker.finish()
    tracker._prune()
    assert root.runs_dropped and tracker.stored_runs == 0 and tracker.runs_by_root() == {}
    assert tracker.peak_runs > 0


def test_contact_blocked_reports_each_source():
    points = np.array([[0, 0, 0], [5, 0, 0], [10, 0, 0], [20, 0, 0]], float)
    flags = contact_blocked(points, paint={'blocked': [[0, 0, 0.2]]}, spacing_mm=1.0,
                            keepouts=KeepOuts.from_marks([[5, 0, 0]], 0.3, mode='contacts'),
                            removed_contacts=[[10.4, 0, 0]])
    assert flags['paint'].tolist() == [True, False, False, False]
    assert flags['mesh'].tolist() == [False, True, False, False]
    assert flags['removed'].tolist() == [False, False, True, False]
    assert flags['any'].tolist() == [True, True, True, False]
    assert not contact_blocked(points)['any'].any()
    assert contact_blocked(np.empty((0, 3)))['any'].shape == (0,)


@pytest.mark.parametrize('tile', [16, 256])
def test_batched_widths_match_one_transform_per_component(monkeypatch, tile):
    """One transform over many components gives each its own thickest point."""
    monkeypatch.setattr(IslandTracker, 'WIDTH_TILE', tile)
    from scipy import ndimage as ndi
    from voxelmill.validation import CROSS
    grid = RasterGrid(300, 280, 0.0, 0.0, 0.03, 0.05)
    rng = np.random.default_rng(3)
    blobs = ndi.gaussian_filter(rng.random((280, 300)), 2.5) > 0.52
    blobs[:, :20] = False
    masks = [np.zeros((280, 300), np.uint8) for _ in range(3)]
    masks[0][:, :10] = masks[1][:, :10] = masks[2][:, :10] = 1
    masks[1][blobs] = 1
    settings = settings_for()
    tracker, _ = track_islands([Layer(i, (i + .5) * H, m) for i, m in enumerate(masks)],
                               settings, grid=grid)
    labels, count = ndi.label(blobs, CROSS)
    assert count > 20 and len(tracker.finish()) == count
    expected = {}
    for component in range(1, count + 1):
        crop = np.pad(labels == component, 1)
        rows, cols = np.nonzero(labels == component)
        position = (round(grid.xy(int(rows[0]), int(cols[0]))[0], 6),
                    round(grid.xy(int(rows[0]), int(cols[0]))[1], 6))
        expected[position] = 2 * float(ndi.distance_transform_edt(
            crop, sampling=(grid.dy, grid.dx)).max())
    for root in tracker.finish():
        x, y, _ = root.births[0][3]
        assert root.width_mm == pytest.approx(expected[(round(x, 6), round(y, 6))])
