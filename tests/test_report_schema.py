"""H3: the published report JSON Schema accepts a real report envelope."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from voxelmill.contracts import Diagnostic, SCHEMA_VERSION, ValidationReport


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / 'schemas' / 'voxelmill-report.schema.json'


def _tiny_validate_report():
    validation = ValidationReport()
    validation.checks['closed_surface'] = 'pass'
    validation.metrics['layers'] = 3
    validation.diagnostics.append(Diagnostic(
        'example_warning', 'synthetic diagnostic for schema coverage', severity='warning'))
    return {
        'schema_version': SCHEMA_VERSION,
        'settings': {'schema_version': SCHEMA_VERSION, 'process': {'layer_height_mm': 0.05}},
        'diagnostics': [
            {'code': 'prepare_note', 'message': 'top-level note', 'severity': 'info'},
        ],
        'command': 'validate',
        'validation': validation.to_dict(),
        'passed': validation.passed,
    }


def test_report_schema_file_exists_and_is_draft07():
    assert SCHEMA_PATH.is_file()
    schema = json.loads(SCHEMA_PATH.read_text())
    assert 'draft-07' in schema['$schema']
    assert schema['required'] == ['schema_version']
    assert 'settings' in schema['properties']
    assert 'diagnostics' in schema['properties']
    assert schema.get('additionalProperties') is True


def test_tiny_validate_report_matches_schema():
    jsonschema = pytest.importorskip(
        'jsonschema', reason='jsonschema is not installed; schema file is still published')
    schema = json.loads(SCHEMA_PATH.read_text())
    report = _tiny_validate_report()
    jsonschema.Draft7Validator(schema).validate(report)
    assert report['schema_version'] == SCHEMA_VERSION
    assert report['diagnostics'][0]['code'] == 'prepare_note'


def test_schema_is_frozen_at_version_one():
    schema = json.loads(SCHEMA_PATH.read_text())
    assert schema['$id'] == 'https://voxelmill.local/schemas/voxelmill-report.schema.json'
    assert schema['properties']['schema_version']['const'] == 1
    assert SCHEMA_VERSION == 1


@pytest.fixture(scope='module')
def real_reports(tmp_path_factory):
    """Reports written by the command line for the small cube fixture."""
    from voxelmill.cli import main
    work = tmp_path_factory.mktemp('reports')
    cube = ROOT / 'fixtures' / 'shapes' / 'cube.stl'
    supported, goo = work / 'supported.stl', work / 'out.goo'
    runs = {
        'prepare': ['prepare', str(cube), '--output', str(supported)],
        'inspect': ['inspect', str(cube)],
        'slice': ['slice', str(supported), '--output', str(goo)],
        'validate': ['validate', str(supported)],
        'islands': ['islands', str(supported)],
        'verify': ['verify', str(goo)],
        'info': ['info', str(goo)],
    }
    reports = {}
    for name, argv in runs.items():
        path = work / f'{name}.json'
        main(argv + ['--report', str(path)])
        reports[name] = json.loads(path.read_text())
    return reports


def test_real_reports_validate_against_the_schema(real_reports):
    jsonschema = pytest.importorskip('jsonschema')
    schema = json.loads(SCHEMA_PATH.read_text())
    validator = jsonschema.Draft7Validator(schema)
    for name, report in real_reports.items():
        validator.validate(report)
        assert report['schema_version'] == 1, name


def test_every_top_level_field_a_real_report_writes_is_described(real_reports):
    described = set(json.loads(SCHEMA_PATH.read_text())['properties'])
    for name, report in real_reports.items():
        assert set(report) <= described, (name, sorted(set(report) - described))
