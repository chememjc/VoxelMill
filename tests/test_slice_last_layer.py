"""VM-151: a slice ends at the last layer the mid-layer raster can light."""
from __future__ import annotations

import numpy as np
import pytest

from voxelmill.goo import GooReader, slice_stl, verify_goo
from voxelmill.mesh import write_stl
from voxelmill.raster import layers_for_top

from test_goo import small_settings
from test_goo_truncation import box


def _slice(tmp_path, top):
    settings = small_settings()          # 0.1 mm layers
    source = tmp_path / 'part.stl'
    write_stl(source, box(-0.4, 0.4, -0.4, 0.4, 0.0, top))
    out = tmp_path / 'out.goo'
    result = slice_stl(source, out, settings, allow_unresolved=True)
    return settings, out, result


def _lit(out):
    with GooReader(out) as reader:
        return [int(np.count_nonzero(reader.decode(i))) for i in range(len(reader.layers))]


def test_helper_rule():
    assert layers_for_top(0.0, 0.1) == 0
    assert layers_for_top(0.43, 0.1) == 4       # last mid-layer sample 0.35 is inside
    assert layers_for_top(0.46, 0.1) == 5       # sample 0.45 is inside
    assert layers_for_top(0.4, 0.1) == 4
    assert layers_for_top(0.5, 0.1) == 5        # sample exactly on the top: kept
    assert layers_for_top(0.01, 0.1) == 1       # a sliver still gets one layer


@pytest.mark.parametrize('top, layers', [(0.43, 4), (0.46, 5), (0.4, 4)])
def test_slice_ends_at_last_lit_layer(tmp_path, top, layers):
    settings, out, result = _slice(tmp_path, top)
    lit = _lit(out)
    assert len(lit) == layers
    assert lit[-1] > 0
    assert result['layers'] == layers
    verify_goo(out, settings)
