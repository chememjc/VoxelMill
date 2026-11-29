"""Freeze the default (mechanical) support output at its 0.6.1 behaviour.

Each case plans supports for a small scene with the default settings and with the
``chitubox-mars5`` preset, and compares a canonical summary (routing counts, node and
edge counts by kind, a hash of the rounded support graph, the base bounding box)
with ``tests/data/mechanical_baseline.json``. Cases with model anchors and
part-to-part supports are included so a routing-rule change cannot pass unnoticed.

An intentional change to mechanical output means re-running
``.venv/bin/python scripts/record_mechanical_baseline.py`` and recording why in the
commit message. An unintended difference here is a regression: fix the code instead.
The summary function is shared with the script, so the two cannot disagree.
"""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('record_mechanical_baseline',
                                               ROOT / 'scripts' / 'record_mechanical_baseline.py')
baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(baseline)

RECORDED = json.loads((ROOT / 'tests' / 'data' / 'mechanical_baseline.json').read_text())
CASES = {case_id: (scene, variant, extra) for case_id, scene, variant, extra in baseline.cases()}


def test_recorded_cases_match_the_case_list():
    assert sorted(RECORDED) == sorted(CASES)


def test_baseline_covers_model_anchors_in_both_variants():
    for variant in ('default', 'mars5'):
        assert RECORDED[f'pedestal:{variant}:part_to_part']['routing']['model_anchor'] > 0
    assert RECORDED['overhang_bracket:default']['routing']['model_anchor'] > 0


@pytest.mark.parametrize('case_id', sorted(CASES))
def test_mechanical_output_is_unchanged(case_id):
    assert baseline.compute_case(*CASES[case_id]) == RECORDED[case_id]


def test_output_is_repeatable_and_independent_of_worker_count(monkeypatch):
    # Not pinned in the cases: the recorder uses two workers, and results must not depend on it.
    case = CASES['pedestal:default:part_to_part']
    results = []
    for workers in (1, 8, 8):
        monkeypatch.setattr(baseline, 'WORKERS', workers)
        results.append(baseline.compute_case(*case))
    assert results[0] == results[1] == results[2] == RECORDED['pedestal:default:part_to_part']
