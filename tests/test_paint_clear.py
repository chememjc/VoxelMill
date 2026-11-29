"""Paint stored in a project or given on the command line can be cleared."""
import json

import manifold3d as m
import pytest

from voxelmill.contracts import VoxelMillError
from voxelmill.paint import without_paint

PRINTER = ['--set', 'printer.pixels=[1000,800]', '--set', 'printer.pixel_pitch_mm=[0.1,0.1]',
           '--set', 'printer.build_mm=[100,80,165]', '--set', 'process.layer_height_mm=0.2']


def test_without_paint_keeps_the_form_it_was_given():
    table = {'blocked': [[1.0, 2.0, 3.0]], 'enforced': [[4.0, 5.0, 6.0]]}
    assert without_paint(table) == {'blocked': [], 'enforced': []}
    assert without_paint(table, 'blocked') == {'blocked': [], 'enforced': [[4.0, 5.0, 6.0]]}
    assert without_paint([table, table], 'enforced') == [
        {'blocked': [[1.0, 2.0, 3.0]], 'enforced': []}] * 2
    assert without_paint(None) is None
    with pytest.raises(VoxelMillError):
        without_paint(table, 'everything')


def _prepare(main, source, project, report, *extra):
    main(['prepare', str(source), '--project', str(project), '--report', str(report),
          '--model-lift-mm', '0', '--no-drainage', *PRINTER, *extra])
    return json.loads(report.read_text())


def test_prepare_clears_paint_stored_in_a_project(tmp_path):
    from voxelmill.cli import main
    from voxelmill.geometry import manifold_triangles
    from voxelmill.mesh import write_stl
    from voxelmill.project import load_project
    source = tmp_path / 'part.stl'
    write_stl(source, manifold_triangles(m.Manifold.sphere(4, 32)))
    paint = tmp_path / 'paint.json'
    paint.write_text(json.dumps({'blocked': [[0.0, 0.0, 0.05], [0.5, 0.0, 0.1]], 'enforced': []}))
    painted = tmp_path / 'painted.voxmil'
    _prepare(main, source, painted, tmp_path / 'r1.json', '--paint', str(paint))
    stored = load_project(painted, tmp_path / 'x1')['edits']['paint']
    assert any(record['blocked'] for record in stored)

    cleared = tmp_path / 'cleared.voxmil'
    _prepare(main, painted, cleared, tmp_path / 'r2.json', '--clear-paint', 'all')
    stored = load_project(cleared, tmp_path / 'x2')['edits']['paint']
    assert all(not record['blocked'] and not record['enforced'] for record in stored)


def test_clear_paint_takes_one_kind():
    from voxelmill.cli import build_parser
    parser = build_parser()
    parse = lambda *extra: parser.parse_args(['prepare', 'a.stl', '--output', 'b.stl', *extra])
    assert parse('--clear-paint', 'all').clear_paint == 'all'
    assert parse('--clear-paint', 'blocked').clear_paint == 'blocked'
    assert parse().clear_paint is None
    # The kind is required, so a flag written before the input cannot take the
    # input path as its value.
    with pytest.raises(SystemExit):
        parser.parse_args(['prepare', '--clear-paint', 'a.stl'])
