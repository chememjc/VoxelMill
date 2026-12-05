"""FootEnvelopeCache must give the bounding box a real build_base would, cheaply."""
import numpy as np
import pytest

from voxelmill.bases import FootEnvelopeCache, build_base
from voxelmill.config import BASE_TYPES, resolve_settings

POSITIONS = [(0., 0.), (13.7, -22.1), (-40.3, 31.9), (70.5, 12.2), (5.5, -61.0)]


def settings_for(kind, **extra):
    support = {'base_type': kind, **extra}
    if kind not in ('plate', 'none'):
        support.setdefault('base_touch_diameter_mm', 3.0)
        support.setdefault('base_thickness_mm', 1.0)
    return resolve_settings(overrides={'support': support})


def real_bounds(settings, xy, radius):
    solid = build_base([xy], settings, .5, foot_radii=[radius])['solid']
    return None if solid is None else np.asarray(solid.bounding_box()).reshape(2, 3)


@pytest.mark.parametrize('kind', list(BASE_TYPES))
@pytest.mark.parametrize('rotation', [0., 17.])
@pytest.mark.parametrize('slope', [-30., 0., 20.])
def test_cached_bounds_match_a_real_build(kind, slope, rotation):
    settings = settings_for(kind, base_edge_slope_deg=slope, base_rotation_deg=rotation)
    cache = FootEnvelopeCache(settings, .5)
    for xy in POSITIONS:
        for radius in (.3, .4):
            expected = real_bounds(settings, xy, radius)
            got = cache.bounds(xy, radius)
            if expected is None:
                assert got is None
            else:
                assert got == pytest.approx(expected, abs=1e-6)


def test_many_feet_build_the_base_once_per_radius():
    cache = FootEnvelopeCache(settings_for('grid'), .5)
    for index in range(30):
        cache.bounds((index * 1.3 - 20, 7.), .4)
    assert cache.builds == 1 and cache.reuses == 30


def test_a_foot_at_the_autofit_limit_is_built_for_real():
    settings = settings_for('plate')
    limit = np.asarray(settings['printer']['build_mm'][:2]) / 2 - settings['printer']['edge_clearance_mm']
    xy = (float(limit[0]) - .2, 0.)
    cache = FootEnvelopeCache(settings, .5)
    got = cache.bounds(xy, .4)
    assert got == pytest.approx(real_bounds(settings, xy, .4), abs=1e-6)
    assert cache.builds == 2
