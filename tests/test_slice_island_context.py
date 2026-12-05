# ruff: noqa: F811  (pytest fixtures imported from test_pipeline_truncation)
"""VM-148: slice decides islands with prepare's keep-out context, or says it could not."""
from __future__ import annotations

import json

import pytest

from voxelmill.cli import main
from voxelmill.contracts import VoxelMillError
from voxelmill.island_truncation import IslandPolicy, context_dict

from test_pipeline_truncation import SET, prepared, settings  # noqa: F401, F811  (fixture)


def run_slice(directory, name, *extra):
    out = directory / f'{name}.json'
    code = main(['slice', str(directory / 'plate.stl'), *SET, '--output', str(directory / f'{name}.goo'),
                 '--report', str(out), *extra])
    return code, json.loads(out.read_text())


def test_prepare_records_the_context(prepared):
    _, report = prepared
    context = report['islands']['context']
    assert context['version'] == 1 and context['frame'] == 'plate'
    assert [k['mode'] for k in context['keepouts']] == ['contacts']
    assert len(context['matrix']) == 4 and context['spacing_mm'] > 0
    json.dumps(context)


def test_plain_slice_warns_when_the_missing_context_matters(prepared, capsys):
    directory, _ = prepared
    code, report = run_slice(directory, 'plain')
    assert code == 0
    section = report['island_truncation']
    assert section['keepout_context'] is False
    # No keep-out here, so the 0.3 mm island is a remaining one and not a keepout one.
    assert section['totals'].keys() == {'remaining'}
    warned = [d for d in report['validation']['diagnostics'] if d['code'] == 'island_context_missing']
    assert len(warned) == 1 and '--island-context' in warned[0]['message']
    assert 'decided without the keep-out context' in capsys.readouterr().err
    assert report['validation']['metrics']['island_context'] == {'supplied': False, 'islands_affected': 1}


def test_island_context_decides_as_prepare_did(prepared, capsys):
    directory, _ = prepared
    (directory / 'prepare.json').exists() or pytest.fail('fixture report missing')
    code, report = run_slice(directory, 'context', '--island-context', str(directory / 'prepare.json'))
    assert code == 0
    section = report['island_truncation']
    assert section['keepout_context'] is True
    assert section['totals'].keys() == {'keepout'}
    assert section['context_source'] == str(directory / 'prepare.json')
    assert not [d for d in report['validation']['diagnostics'] if d['code'] == 'island_context_missing']
    assert 'island_context_missing' not in capsys.readouterr().err


def test_a_replayed_plan_does_not_warn(prepared):
    directory, _ = prepared
    code, report = run_slice(directory, 'replayed', '--truncation-plan', str(directory / 'prepare.json'))
    assert code == 0
    assert not [d for d in report['validation']['diagnostics'] if d['code'] == 'island_context_missing']


def test_both_options_together_are_refused(prepared, capsys):
    directory, _ = prepared
    code = main(['slice', str(directory / 'plate.stl'), *SET, '--output', str(directory / 'x.goo'),
                 '--truncation-plan', str(directory / 'prepare.json'),
                 '--island-context', str(directory / 'prepare.json')])
    assert code != 0
    assert 'give only one' in capsys.readouterr().err


def test_a_report_without_a_context_is_refused(tmp_path, capsys):
    bare = tmp_path / 'r.json'
    bare.write_text(json.dumps({'schema_version': 1, 'islands': {}}))
    code = main(['slice', str(tmp_path / 'none.stl'), '--output', str(tmp_path / 'o.goo'),
                 '--island-context', str(bare)])
    assert code != 0
    assert 'holds no island context' in capsys.readouterr().err


def test_context_round_trips_through_the_policy():
    policy = IslandPolicy.from_settings(settings(), paint={'blocked': [[1.0, 2.0, 3.0]], 'enforced': []},
                                        removed_contacts=[(4.0, 5.0, 6.0)], spacing_mm=2.5)
    context = context_dict(policy, (), None)
    again = IslandPolicy.from_context(settings(), json.loads(json.dumps(context)))
    assert again.has_context and again.spacing_mm == 2.5
    assert again.paint['blocked'] == [[1.0, 2.0, 3.0]]
    assert again.removed_contacts.tolist() == [[4.0, 5.0, 6.0]]
    with pytest.raises(VoxelMillError):
        IslandPolicy.from_context(settings(), {'version': 99})
