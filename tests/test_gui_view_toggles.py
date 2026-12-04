"""Tool strip style, Supports/Base toggles, the tips (attachment) view, theme persistence, VM-149."""
import json
import os
import sys

import numpy as np
import pytest

pytest.importorskip('PySide6')
pytest.importorskip('vtkmodules')
m = pytest.importorskip('manifold3d')

sys.path.insert(0, os.path.dirname(__file__))

from voxelmill import project  # noqa: E402
from voxelmill.geometry import manifold_triangles  # noqa: E402
from voxelmill.gui import appprefs, services  # noqa: E402
from voxelmill.gui.document import Document  # noqa: E402
from voxelmill.gui.window import MainWindow  # noqa: E402
from voxelmill.island_truncation import TruncationPlan  # noqa: E402
from test_gui import drain, small_settings, write_stl  # noqa: E402
from test_gui_truncation_action import record, settle  # noqa: E402

pytestmark = pytest.mark.gui


@pytest.fixture
def prefs_home(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    return tmp_path / 'xdg'


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'sphere.stl'
    write_stl(path, manifold_triangles(m.Manifold.sphere(6, 48).translate((0, 0, 6))))
    return path


@pytest.fixture
def window(application, source, prefs_home):
    editor = MainWindow(small_settings(), source, headless=True)
    drain(editor, application)
    editor.compute_attachments()
    drain(editor, application, stages=('attachments',))
    yield editor
    editor.close()


# ---- tool strip style -----------------------------------------------------

@pytest.mark.parametrize('theme', ['light', 'dark', 'system'])
def test_tool_strip_keeps_its_checked_style_across_theme_switches(window, theme):
    window.set_theme(theme)
    sheet = window.tools.styleSheet()
    assert 'QToolButton:checked' in sheet
    assert '#2a82da' in sheet and '#1c5fa3' in sheet and '#ffffff' in sheet
    assert 'border-radius' in sheet and 'QToolButton:hover' in sheet
    assert 'border: 1px solid' in sheet.split('QToolButton:hover')[0]


def test_tool_strip_outline_follows_the_theme_but_the_blue_does_not(window):
    window.set_theme('dark')
    dark = window.tools.styleSheet()
    window.set_theme('light')
    light = window.tools.styleSheet()
    assert dark != light
    assert '#2a82da' in dark and '#2a82da' in light


def test_toggles_are_checkable_and_outside_the_exclusive_group(window):
    tools = window.tools
    for name in ('supports', 'base'):
        button = tools.toggles[name]
        assert button.isCheckable() and button.isChecked()
        assert button not in tools.group.buttons()
    tools.toggles['supports'].setChecked(False)
    assert tools.tool == 'select'


# ---- toggle / checkbox / menu sync ---------------------------------------

def test_supports_and_base_controls_stay_in_step(window):
    supports = (window.tools.toggles['supports'], window.visibility['supports'],
                window.actions_map['show_supports'])
    base = (window.tools.toggles['base'], window.visibility['raft'], window.actions_map['show_base'])
    for controls, role in ((supports, 'supports'), (base, 'raft')):
        for origin in controls:
            for state in (False, True):
                origin.setChecked(state)
                assert [c.isChecked() for c in controls] == [state] * 3
                assert window.scene.is_visible(role) is state


def test_shortcuts_exist_and_are_unique(window):
    texts = {name: action.shortcut().toString() for name, action in window.actions_map.items()
             if action.shortcut().toString()}
    assert texts['show_supports'] == 'Ctrl+Shift+U' and texts['show_base'] == 'Ctrl+Shift+B'
    assert list(texts.values()).count('Ctrl+Shift+U') == 1
    assert list(texts.values()).count('Ctrl+Shift+B') == 1


# ---- the tips role -------------------------------------------------------

def test_tips_actor_has_one_cone_per_tip_edge_and_follows_the_supports_toggle(window):
    plan = window.document.derived.plan
    tips = [edge for edge in plan.graph.edges if edge.kind == 'tip']
    assert tips, 'the sphere should have tip edges'
    assert window.scene.tip_count == len(tips)
    actor = window.scene.actors['tips']
    assert not actor.GetVisibility()
    window.tools.toggles['supports'].setChecked(False)
    assert actor.GetVisibility() and not window.scene.actors['supports'].GetVisibility()
    assert window.scene.actors['raft'].GetVisibility()
    window.tools.toggles['supports'].setChecked(True)
    assert not actor.GetVisibility() and window.scene.actors['supports'].GetVisibility()


def test_tips_geometry_matches_contact_size_and_cone_base(window):
    from vtkmodules.util import numpy_support
    plan = window.document.derived.plan
    support = window.document.settings['support']
    pts = numpy_support.vtk_to_numpy(
        window.scene.actors['tips'].GetMapper().GetInput().GetPoints().GetData())
    edge = next(e for e in plan.graph.edges if e.kind == 'tip')
    where = {n.id: np.asarray(n.position_mm) for n in plan.graph.nodes}
    top = where[edge.end]
    near = pts[np.abs(pts[:, 2] - top[2]) < 1e-3]
    radii = np.hypot(near[:, 0] - top[0], near[:, 1] - top[1])
    # The ball is centred on the contact node and has the real contact radius.
    assert np.isclose(radii.max(), support['contact_diameter_mm'] / 2, atol=1e-3)


def test_tips_are_z_clipped_with_the_rest(window):
    window.scene.set_z_clip(0.0, 3.0)
    assert window.scene.actors['tips'].GetMapper().GetNumberOfClippingPlanes() == 2
    window.scene.set_z_clip(None, None)
    assert window.scene.actors['tips'].GetMapper().GetNumberOfClippingPlanes() == 0


def test_visibility_survives_a_rebuild_and_remove_hit_testing_still_works(window, application):
    window.tools.toggles['supports'].setChecked(False)
    window.tools.toggles['base'].setChecked(False)
    window.document.derived.plan = None
    window.rebuild()
    drain(window, application, stages=('supports',))
    assert window.scene.actors['tips'].GetVisibility()
    assert not window.scene.is_visible('supports') and not window.scene.is_visible('raft')
    contact = window.scene.contact_points[0]
    assert window.scene.nearest_contact(contact + 0.01, 1.0) is not None
    window.tools.set_tool('remove')
    window.handle_pick(contact, 'model')
    assert window.document.removed_contacts


def test_empty_graph_clears_the_role(window):
    window.scene.set_tips(None, window.document.settings)
    assert 'tips' not in window.scene.actors and window.scene.tip_count == 0


# ---- persistence ---------------------------------------------------------

def test_theme_and_toggles_round_trip_through_editor_json(application, source, prefs_home):
    first = MainWindow(small_settings(), None, headless=True)
    first.set_theme('dark')
    first.tools.toggles['supports'].setChecked(False)
    first.actions_map['show_base'].setChecked(False)
    stored = json.loads((prefs_home / 'voxelmill' / 'editor.json').read_text())
    assert stored['theme'] == 'dark' and stored['show_supports'] is False
    assert stored['show_base'] is False
    first.close()
    second = MainWindow(small_settings(), None, headless=True)
    assert second.theme_name == 'dark'
    assert second._theme_actions['dark'].isChecked()
    assert not second.tools.toggles['supports'].isChecked()
    assert not second.visibility['raft'].isChecked()
    assert not second.actions_map['show_base'].isChecked()
    second.set_theme('system')
    second.close()


def test_preferences_validate_the_new_keys(prefs_home):
    path = appprefs.preferences_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'theme': 'neon', 'show_supports': 'no', 'show_base': False}))
    values = appprefs.load_preferences()
    assert values['theme'] == 'system' and values['show_supports'] is True
    assert values['show_base'] is False


# ---- VM-149 --------------------------------------------------------------

def test_open_restores_the_saved_truncation_plan_and_resave_keeps_it(application, window, tmp_path):
    saved = TruncationPlan([record(0, 'threshold'), record(1, 'remaining', 'keep')])
    window.document.derived.truncation = {'plan': saved, 'grid': object()}
    path = tmp_path / 'part.voxmil'
    window.document.save(path)

    document = Document.load(path, tmp_path / 'x1')
    held = document.derived.truncation
    assert held is not None and held['grid'] is None
    assert [r['id'] for r in held['plan'].records] == [0, 1]
    resaved = tmp_path / 'again.voxmil'
    document.save(resaved)
    assert project.load_project(resaved, tmp_path / 'x2')['island_truncation']['records'][0]['id'] == 0

    reopened = MainWindow(small_settings(), None, headless=True)
    reopened.open_project(path, extract_dir=tmp_path / 'x3')
    assert reopened.actions_map['show_truncations'].isEnabled()
    assert 'Islands truncated: 1' in reopened.truncation_summary.text()
    settle(reopened, application, lambda: reopened.document.derived.union is not None)
    assert reopened.document.derived.truncation is not None
    reopened.close()


def test_an_unreadable_saved_plan_is_dropped_on_open(window, tmp_path):
    path = tmp_path / 'bad.voxmil'
    window.document.save(path)
    manifest = window.document.manifest()
    manifest['island_truncation'] = {'version': -1, 'records': []}
    project.save_project(path, manifest, window.document.source)
    assert Document.load(path, tmp_path / 'x').derived.truncation is None


def test_show_truncations_replays_a_restored_plan_before_drawing(application, window, tmp_path,
                                                                  monkeypatch):
    live = TruncationPlan([record(0, 'threshold')])
    seen = {}

    def fake_replay(document, union, plan, path, token, progress):
        seen['plan'] = plan
        return {'plan': live, 'grid': object(),
                'view': {'meshes': {}, 'records': live.records, 'stats': [], 'totals': live.totals()}}

    monkeypatch.setattr(services, 'replay_truncation', fake_replay)
    window.document.derived.truncation = {'plan': TruncationPlan([record(0, 'threshold')]),
                                          'grid': None}
    window._refresh_truncation_action()
    assert window.actions_map['show_truncations'].isEnabled()
    window.show_truncations()
    settle(window, application, lambda: window.document.derived.truncation['grid'] is not None)
    assert seen['plan'] is not live
    assert window.document.derived.truncation['plan'] is live
    if window._truncation_window is not None:
        window._truncation_window.close()
