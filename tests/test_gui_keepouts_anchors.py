"""Editor keep-outs, anchor-reason colouring, model-class overlay and the island badge label."""
from __future__ import annotations

import json
import os
import sys
import zipfile

import pytest

pytestmark = pytest.mark.gui

sys.path.insert(0, os.path.dirname(__file__))

import manifold3d as m  # noqa: E402
import numpy as np  # noqa: E402

from voxelmill.config import MODEL_CLASS_OVERLAYS  # noqa: E402
from voxelmill.contracts import SupportEdge, SupportGraph, SupportNode  # noqa: E402
from voxelmill.geometry import manifold_triangles  # noqa: E402
from voxelmill.gui import services  # noqa: E402
from voxelmill.gui.document import Document  # noqa: E402
from voxelmill.gui.viewport import (ANCHOR_REASON_COLORS, Scene, anchor_reason_points,
                                    anchor_records, anchor_tooltip_text)  # noqa: E402
from voxelmill.gui.window import MainWindow  # noqa: E402
from test_gui import drain, small_settings, write_stl  # noqa: E402


@pytest.fixture
def isolated_prefs(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    return tmp_path


@pytest.fixture
def cube(tmp_path):
    path = tmp_path / 'cube.stl'
    write_stl(path, manifold_triangles(m.Manifold.cube((10, 10, 10), True).translate((0, 0, 6))))
    return path


@pytest.fixture
def keepout_stl(tmp_path):
    path = tmp_path / 'keep.stl'
    write_stl(path, manifold_triangles(m.Manifold.cube((3, 3, 3), True).translate((0, 0, 4))))
    return path


def _document(cube):
    document = Document(small_settings(), cube)
    return document


def test_keepouts_survive_save_and_reopen_and_resave(cube, keepout_stl, tmp_path):
    document = _document(cube)
    document.add_keepout(keepout_stl, 0.75, 'anchors')
    project = tmp_path / 'a.voxmil'
    document.save(project)
    with zipfile.ZipFile(project) as archive:
        assert 'source/keepouts/0.stl' in archive.namelist()
        rows = json.loads(archive.read('manifest.json'))['edits']['keepouts']
    assert rows[0]['margin_mm'] == 0.75 and rows[0]['mode'] == 'anchors'

    reopened = Document.load(project, extract_dir=str(tmp_path / 'x1'))
    assert [(r['margin_mm'], r['mode']) for r in reopened.keepout_set] == [(0.75, 'anchors')]
    again = tmp_path / 'b.voxmil'
    reopened.save(again)
    third = Document.load(again, extract_dir=str(tmp_path / 'x2'))
    assert len(third.keepout_set) == 1 and third.keepout_set[0]['mode'] == 'anchors'


def test_keepout_undo_and_invalid_input(cube, keepout_stl):
    document = _document(cube)
    document.add_keepout(keepout_stl)
    assert len(document.keepout_set) == 1
    document.undo()
    assert document.keepout_set == []
    with pytest.raises(Exception, match='mode'):
        document.add_keepout(keepout_stl, 0.5, 'sideways')
    with pytest.raises(Exception, match='margin'):
        document.add_keepout(keepout_stl, -1.0, 'both')


def test_services_hand_the_router_loaded_keepouts_in_the_plate_frame(cube, keepout_stl):
    from voxelmill.keepout import KeepOuts
    from voxelmill import geometry
    from voxelmill.mesh import open_stl
    document = _document(cube)
    assert services.load_keepouts(document) is None
    document.add_keepout(keepout_stl, 0.5, 'both')
    with open_stl(cube) as mesh:
        document.placement = geometry.auto_placement(mesh.triangles, document.settings)
    loaded = services.load_keepouts(document)
    assert isinstance(loaded, KeepOuts) and len(loaded) == 1
    matrix = np.asarray(document.placement.matrix, dtype=float)
    with open_stl(keepout_stl) as mesh:
        source = np.array(mesh.triangles, dtype=float).reshape(-1, 3)
    expected = source @ matrix[:3, :3].T + matrix[:3, 3]
    got = loaded.regions[0].triangles.reshape(-1, 3)
    assert np.allclose(got.min(axis=0), expected.min(axis=0), atol=1e-4)
    assert np.allclose(got.max(axis=0), expected.max(axis=0), atol=1e-4)


def test_manifest_graph_omits_unset_tree_and_details(cube):
    document = _document(cube)

    class Plan:
        graph = SupportGraph(nodes=[SupportNode('a', [0, 0, 0], 'foot'),
                                    SupportNode('b', [0, 0, 1], 'contact',
                                                details={'anchor_reason': 'blocked_by_model'})],
                             edges=[SupportEdge('a', 'b', 0.3)])
    document.derived.plan = Plan()
    graph = document.manifest()['support_graph']
    assert 'tree_id' not in graph['nodes'][0] and 'details' not in graph['nodes'][0]
    assert graph['nodes'][1]['details'] == {'anchor_reason': 'blocked_by_model'}
    assert 'tree_id' not in graph['edges'][0] and 'details' not in graph['edges'][0]


def test_anchor_reason_points_and_scene_overlay():
    graph = SupportGraph(
        nodes=[SupportNode('c0', [1, 2, 3], 'contact',
                           details={'routing_level': 'model_anchor', 'anchor_reason': 'blocked_by_model'}),
               SupportNode('c1', [4, 5, 6], 'contact'),
               SupportNode('c2', [7, 8, 9], 'contact')],
        edges=[SupportEdge('c2', 'c1', 0.3, details={'anchor_reason': 'collides_supports'})])
    points, reasons = anchor_reason_points(graph)
    assert sorted(reasons) == ['blocked_by_model', 'collides_supports', 'collides_supports']
    assert anchor_reason_points(None)[1] == []
    scene = Scene()
    assert 'anchor_reasons' not in scene.actors
    scene.set_anchor_reasons(points, reasons)
    assert 'anchor_reasons' in scene.actors
    assert scene.anchor_reason_at([1, 2, 3.2]) == 'blocked_by_model'
    assert scene.anchor_reason_at([50, 50, 50]) is None
    assert ANCHOR_REASON_COLORS['blocked_by_model'] != ANCHOR_REASON_COLORS['collides_supports']
    scene.clear('anchor_reasons')
    assert 'anchor_reasons' not in scene.actors


def test_scene_keepout_overlay_is_translucent_and_clearable(keepout_stl):
    scene = Scene()
    tri = manifold_triangles(m.Manifold.cube((3, 3, 3), True))
    scene.set_keepouts([tri, tri])
    names = [n for n in scene.actors if n.startswith('keepout:')]
    assert len(names) == 2
    assert scene.actors[names[0]].GetProperty().GetOpacity() < 1.0
    scene.set_keepouts([])
    assert not [n for n in scene.actors if n.startswith('keepout')]


def test_window_keepout_list_and_default_anchor_view(application, cube, keepout_stl, isolated_prefs):
    window = MainWindow(small_settings(), cube, headless=True)
    drain(window, application)
    assert window.show_anchor_reasons is False
    assert 'anchor_reasons' not in window.scene.actors
    assert 'add_keepout' in window.actions_map
    assert window.add_keepout(keepout_stl, 0.5, 'both') is True
    assert window.keepout_list.count() == 1
    assert any(n.startswith('keepout:') for n in window.scene.actors)
    window.keepout_list.setCurrentRow(0)
    window.remove_selected_keepout()
    assert window.keepout_list.count() == 0
    assert not any(n.startswith('keepout:') for n in window.scene.actors)
    window.actions_map['show_anchor_reasons'].setChecked(True)
    assert 'none recorded' in window.anchor_legend.text()
    window.close()


def test_changing_model_class_applies_overlay_and_explicit_edits_win(application, cube, isolated_prefs):
    window = MainWindow(small_settings(), None, headless=True)
    overlay = MODEL_CLASS_OVERLAYS['anatomical']
    path = next(p for p in overlay if p.startswith('support.'))
    section, key = path.split('.', 1)
    assert window.document.settings['assembly']['model_class'] == 'mechanical'
    assert window.document.settings[section][key] != overlay[path]

    settings = json.loads(json.dumps(window.document.settings))
    settings['assembly']['model_class'] = 'anatomical'
    applied = window._apply_model_class_change(settings)
    assert settings[section][key] == overlay[path] and path in applied

    # A value changed in the same edit is kept.
    settings = json.loads(json.dumps(window.document.settings))
    settings['assembly']['model_class'] = 'anatomical'
    edited = settings[section][key] + 0.01 if isinstance(settings[section][key], float) else settings[section][key]
    if isinstance(edited, (int, float)) and not isinstance(edited, bool):
        settings[section][key] = edited
        window._apply_model_class_change(settings)
        assert settings[section][key] == edited

    # Same class: nothing is applied.
    settings = json.loads(json.dumps(window.document.settings))
    assert window._apply_model_class_change(settings) == {}
    window.close()


def test_setup_page_has_model_class_dropdown_and_validation_table(application, isolated_prefs):
    from PySide6 import QtWidgets
    window = MainWindow(small_settings(), None, headless=True)
    assert window.validation_table is not None
    widget = window.assembly_table.widget_for('assembly.model_class')
    assert isinstance(widget, QtWidgets.QComboBox)
    assert {widget.itemText(i) for i in range(widget.count())} == {'mechanical', 'anatomical'}
    window.close()


def test_island_badge_says_before_supports_until_attachments_exist(application, isolated_prefs):
    window = MainWindow(small_settings(), None, headless=True)
    summary = {'island_count': 3, 'layers': 10, 'min_overlap_pixels': 1, 'not_examined': []}
    window.set_attachment_state('none')
    window._set_island_badge(summary)
    assert 'before supports' in window.island_badge.text()
    assert 'Compute attachments' in window.island_badge.toolTip()
    window.set_attachment_state('routed')
    assert 'before supports' not in window.island_badge.text()
    assert window.island_badge.text() == 'islands: 3 islands'
    window.close()


def _anchor_graph():
    return SupportGraph(
        nodes=[SupportNode('contact7', [1.0, 2.0, 3.0], 'contact',
                           details={'routing_level': 'model_anchor', 'anchor_reason': 'collides_supports'}),
               SupportNode('contact8', [20.0, 2.0, 3.0], 'contact',
                           details={'anchor_reason': 'blocked_by_model'})],
        edges=[])


_ANCHOR_ENTRIES = [{'contact_mm': [1.0, 2.0, 3.0], 'reason': 'collides_supports',
                    'level_failures': {'multi_segment': 'collides_supports', 'trunk_join': 'no_trunk'}}]


def test_anchor_tooltip_text_names_reason_contact_and_failed_levels():
    records = anchor_records(_anchor_graph(), _ANCHOR_ENTRIES)
    assert [r['id'] for r in records] == ['contact7', 'contact8']
    assert anchor_tooltip_text(records[0]) == (
        'collides supports: a route exists but crosses other supports\n'
        'Contact contact7 at X 1.00  Y 2.00  Z 3.00 mm\n'
        'Routing level multi-segment route failed: collides supports\n'
        'Routing level trunk join failed: no trunk')
    assert 'No routing-level failure recorded' in anchor_tooltip_text(records[1])
    assert anchor_tooltip_text({'id': 'c', 'position_mm': [0, 0, 0], 'reason': 'odd_thing',
                                'level_failures': {}}).startswith('odd thing\n')


def test_viewport_hover_shows_and_hides_anchor_tooltip(application):
    """Drive Viewport.hover_anchor on a stand-in; a real Viewport needs a native render window."""
    import types
    import vtkmodules.all as vtk
    from voxelmill.gui.viewport import Viewport
    from PySide6 import QtCore
    scene = Scene()
    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.SetSize(400, 300)
    window.AddRenderer(scene.renderer)
    graph = _anchor_graph()
    points, reasons = anchor_reason_points(graph)
    scene.set_anchor_reasons(points, reasons, records=anchor_records(graph, _ANCHOR_ENTRIES))
    scene.renderer.ResetCamera()
    scene.renderer.SetWorldPoint(1.0, 2.0, 3.0, 1.0)
    scene.renderer.WorldToDisplay()
    sx, sy, _ = scene.renderer.GetDisplayPoint()
    viewport = types.SimpleNamespace(scene=scene, _hover_clock=0.0, _hover_record=None,
                                     interactor=None, hover_interval=60.0)
    viewport._hide_anchor_tip = types.MethodType(Viewport._hide_anchor_tip, viewport)
    pos = QtCore.QPoint(5, 5)
    text = Viewport.hover_anchor(viewport, sx + 2, sy, global_pos=pos, force=True)
    assert text is not None and text.startswith('collides supports') and 'contact7' in text
    assert viewport._hover_record is not None
    # Throttled: an immediate second call without force does nothing.
    assert Viewport.hover_anchor(viewport, sx + 150, sy + 100, global_pos=pos) is None
    assert viewport._hover_record is not None
    assert Viewport.hover_anchor(viewport, sx + 150, sy + 100, global_pos=pos, force=True) is None
    assert viewport._hover_record is None
    Viewport.hover_anchor(viewport, sx, sy, global_pos=pos, force=True)
    scene.clear('anchor_reasons')
    assert Viewport.hover_anchor(viewport, sx, sy, global_pos=pos, force=True) is None
    assert viewport._hover_record is None
