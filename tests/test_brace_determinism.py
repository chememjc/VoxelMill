"""Bracing must not depend on the last bit of a support coordinate.

Pillars on one lattice tie in brace level, in X or Y and in distance. A
coordinate one ulp off, from a different BLAS kernel or SIMD path upstream,
used to reorder those ties and change the braces (VM-137).
"""
import numpy as np
import pytest

from voxelmill.config import resolve_settings
from voxelmill.contracts import SupportEdge, SupportGraph, SupportNode
from voxelmill.supports import _brace, _cone_intersections


def _lattice(nudge):
    settings = resolve_settings(overrides={'support': {'base_type': 'none'}})
    graph = SupportGraph()
    index = 0
    for row in range(4):
        for col in range(4):
            x, y, height = nudge(3.0 * col - 4.5), nudge(3.0 * row - 4.5), nudge(20.0 + 0.5 * ((row + col) % 2))
            graph.nodes.extend([SupportNode(f'f{index}', [x, y, 0.], 'foot'),
                                SupportNode(f'j{index}', [x, y, height], 'junction')])
            graph.edges.append(SupportEdge(f'f{index}', f'j{index}', .45))
            index += 1
    return settings, graph


def _run(nudge):
    settings, graph = _lattice(nudge)
    evidence = {}
    _brace([], settings, [], graph=graph, evidence=evidence)
    nodes = {node.id: np.array(node.position_mm) for node in graph.nodes}
    ends = sorted((tuple(np.round(nodes[e.start], 6)), tuple(np.round(nodes[e.end], 6)))
                  for e in graph.edges if e.kind == 'brace')
    return evidence, ends


@pytest.mark.parametrize('seed', range(6))
def test_one_ulp_does_not_change_the_braces(seed):
    rng = np.random.default_rng(seed)
    table = {}

    def nudge(value):
        if value not in table:
            table[value] = float(np.nextafter(value, np.inf if rng.random() < .5 else -np.inf))
        return table[value]

    reference = _run(float)
    assert reference[1], 'the lattice should brace'
    assert _run(nudge) == reference


def test_cone_intersections_use_plain_float_sums():
    # c cancels for a point on the cone; the result must be the plain
    # left-to-right float sum, whatever BLAS kernel numpy loaded.
    origin = np.array([0.1, 0.2, 10.0])
    start, end = np.array([3.1, 0.2, 0.0]), np.array([3.1, 0.2, 20.0])
    points = _cone_intersections(origin, start, end, np.tan(np.radians(45.0)))
    assert len(points) == 1
    assert points[0][2] == pytest.approx(7.0, abs=1e-12)
