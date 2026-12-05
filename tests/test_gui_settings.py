"""Headless coverage for settings descriptors, tiers, history, theme and docks."""

import pytest


pytest.importorskip('PySide6')
pytest.importorskip('vtkmodules')

from PySide6 import QtWidgets

from voxelmill.config import DEFAULTS
from voxelmill.gui.settings_table import SETTINGS_DESCRIPTORS, build_descriptors
from voxelmill.gui.window import MainWindow
from voxelmill.config import resolve_settings


def small_settings():
    return resolve_settings(overrides={
        'process': {'layer_height_mm': 0.2},
        'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1],
                    'build_mm': [100., 80., 165.]},
        'resources': {'workers': 2}})


def _leaf_paths(obj, prefix=''):
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f'{prefix}.{key}' if prefix else key
            yield from _leaf_paths(value, path)
    else:
        yield prefix


def test_descriptor_table_covers_every_defaults_key():
    paths = {descriptor.path for descriptor in SETTINGS_DESCRIPTORS}
    expected = set(_leaf_paths(DEFAULTS))
    assert paths == expected
    rebuilt = {descriptor.path for descriptor in build_descriptors()}
    assert rebuilt == expected
    motion = [d for d in SETTINGS_DESCRIPTORS if d.path.startswith('printer.motion.')]
    assert motion
    assert all(d.tier == 'expert' and d.risk == 'uncalibrated' for d in motion)
    assert all('--set ' in d.tooltip and d.path in d.tooltip for d in SETTINGS_DESCRIPTORS)


def test_expert_mode_reveals_motion_and_simple_hides_it(application):
    window = MainWindow(small_settings(), None, headless=True)
    assert window.visibility_tier == 'simple'
    assert window.motion_table.isHidden()
    motion_field = window.motion_table._widgets.get('printer.motion.lift_height')
    assert motion_field is not None
    assert window.settings_json.isHidden()
    assert window.orientation_weights.isHidden()

    window._apply_visibility_tier('advanced')
    assert not window.settings_table.isHidden()
    assert window.motion_table.isHidden()
    assert window.settings_json.isHidden()

    window._apply_visibility_tier('expert')
    assert not window.motion_table.isHidden()
    assert not motion_field.isHidden()
    assert not window.settings_json.isHidden()
    assert not window.orientation_weights.isHidden()
    tip = motion_field.toolTip()
    assert 'printer.motion.lift_height' in tip
    assert 'Uncalibrated' in tip
    window.close()


def test_history_menu_lists_undo_label_after_add_contact(application):
    window = MainWindow(small_settings(), None, headless=True)
    window.document.add_contact([1.0, 2.0, 3.0])
    window._refresh_undo()
    window._rebuild_history_menu()
    labels = [action.text() for action in window.history_menu.actions()]
    assert 'add support' in labels
    window.jump_history(1)
    assert window.document.manual_contacts == []
    window.close()


def test_theme_and_shortcuts_dialog(application):
    window = MainWindow(small_settings(), None, headless=True)
    window.set_theme('dark')
    assert window.theme_name == 'dark'
    dialog = window.shortcuts_dialog()
    table = dialog.findChild(QtWidgets.QTableWidget, 'shortcuts_table')
    assert table is not None and table.rowCount() > 0
    texts = [table.item(row, 1).text() for row in range(table.rowCount())]
    assert any(text for text in texts)
    window.set_theme('system')
    window.close()


def test_notifications_support_category_suppression(application, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    from voxelmill.gui.notifications import NotificationCenter, load_suppressed
    center = NotificationCenter()
    seen = []
    center.notified.connect(seen.append)
    center.notify('first', category='islands', level='warning')
    assert len(seen) == 1
    center.suppress('islands')
    center.notify('second', category='islands', level='warning')
    assert len(seen) == 1
    assert 'islands' in load_suppressed()


def test_docks_exist_and_can_be_hidden_shown(application):
    window = MainWindow(small_settings(), None, headless=True)
    assert set(window.panel_docks) == {'setup', 'layers', 'faults', 'report'}
    assert window.tabs.tabText(window.faults_tab_index) == 'Faults'
    window.layers_dock.hide()
    assert window.layers_dock.isHidden()
    window.layers_dock.show()
    assert not window.layers_dock.isHidden()
    window.tabs.setCurrentIndex(window.layers_tab_index)
    assert window.tabs.currentIndex() == window.layers_tab_index
    window.close()


def test_every_generated_row_explains_itself():
    """Hover text is the editor's field documentation, so no row may lack it.

    The generated fallback used to be the row's own label plus its config key,
    which told a reader nothing they could not already see on screen. That is
    how the part-to-part and thin-pillar keys ended up undocumented in both
    GUI surfaces at once.
    """
    from voxelmill.gui.helptext import help_for
    from voxelmill.gui.settings_table import SETTINGS_DESCRIPTORS

    missing = [d.path for d in SETTINGS_DESCRIPTORS if not help_for(d.path)]
    assert not missing, missing
    for descriptor in SETTINGS_DESCRIPTORS:
        explanation = help_for(descriptor.path)
        assert explanation in descriptor.tooltip, descriptor.path
        # The explanation has to be more than the label said already.
        assert len(explanation) > len(descriptor.label) + 10, descriptor.path


def test_repeated_field_names_are_explained_per_section():
    """One sentence covering two meanings serves neither.

    ``id``, ``name``, ``enabled`` and ``voxel_size_mm`` each appear in two
    sections, so they are keyed by ``section.field`` and must not collapse
    back onto a single shared sentence.
    """
    from voxelmill.gui.helptext import help_for

    for first, second in (('printer.id', 'resin.id'),
                          ('printer.name', 'resin.name'),
                          ('hollow.enabled', 'peel.enabled'),
                          ('hollow.voxel_size_mm', 'repair.voxel_size_mm')):
        assert help_for(first) and help_for(second)
        assert help_for(first) != help_for(second), (first, second)


def test_support_anchor_fields_say_what_they_measure():
    """The complaint that started this: the anchor fields explained nothing."""
    from voxelmill.gui.helptext import help_for

    for key in ('model_anchor_length_mm', 'model_anchor_diameter_mm',
                'model_anchor_penetration_mm', 'small_pillar_diameter_mm',
                'small_pillar_max_length_mm'):
        explanation = help_for(f'support.{key}')
        assert explanation and len(explanation) > 40, key
        assert 'surface' in explanation or 'length' in explanation or 'diameter' in explanation


def test_every_generated_control_offers_only_values_validation_accepts():
    from voxelmill.gui.settings_table import SETTINGS_DESCRIPTORS
    from voxelmill.settings_schema import FIELDS
    for descriptor in SETTINGS_DESCRIPTORS:
        field = FIELDS.get(descriptor.path)
        if field is None or descriptor.range is None or field.kind not in ('number', 'int') or field.count:
            continue
        low, high = descriptor.range
        assert (low > field.minimum) if field.positive else (low >= field.minimum), descriptor.path
        assert field.maximum is None or high <= field.maximum, descriptor.path
        assert field.below is None or high < field.below, descriptor.path


# ---------------------------------------------------------------------------
# G3: typed pages for hollow, peel, assembly and resources
# ---------------------------------------------------------------------------

NEW_TYPED_PAGES = {
    'hollow_table': ('hollow', 'wall_thickness_mm', 3.5),
    'peel_table': ('peel', 'area_threshold_mm2', 12.5),
    'assembly_table': ('assembly', 'max_parity_examples', 9),
    'resources_table': ('resources', 'memory_gib', 3.5),
}


@pytest.mark.parametrize('table_name', sorted(NEW_TYPED_PAGES))
def test_each_new_typed_page_exists(application, table_name):
    window = MainWindow(small_settings(), None, headless=True)
    table = getattr(window, table_name, None)
    assert table is not None
    section, key, _value = NEW_TYPED_PAGES[table_name]
    assert table.widget_for(f'{section}.{key}') is not None
    window.close()


@pytest.mark.parametrize('table_name', sorted(NEW_TYPED_PAGES))
def test_a_value_edit_on_each_new_page_reaches_document_settings(application, table_name):
    window = MainWindow(small_settings(), None, headless=True)
    window._apply_visibility_tier('advanced')
    section, key, value = NEW_TYPED_PAGES[table_name]
    table = getattr(window, table_name)
    widget = table.widget_for(f'{section}.{key}')
    if isinstance(widget, QtWidgets.QSpinBox):
        widget.setValue(int(value))
    else:
        widget.setValue(float(value))
    window.apply_settings()
    assert window.document.settings[section][key] == pytest.approx(value)
    window.close()


@pytest.mark.parametrize('table_name,expert_path', [
    ('hollow_table', 'hollow.voxel_size_mm'),
    ('peel_table', 'peel.reference_lift_speed'),
    ('assembly_table', 'assembly.require_raster_parity'),
    ('resources_table', 'resources.scratch_dir'),
])
def test_new_typed_pages_tier_filter_expert_fields(application, table_name, expert_path):
    window = MainWindow(small_settings(), None, headless=True)
    table = getattr(window, table_name)
    widget = table.widget_for(expert_path)
    assert widget is not None

    window._apply_visibility_tier('simple')
    assert table.isHidden()
    assert widget.isHidden()

    window._apply_visibility_tier('advanced')
    assert not table.isHidden()
    assert widget.isHidden(), 'an expert-tier field must stay hidden in Advanced'

    window._apply_visibility_tier('expert')
    assert not table.isHidden()
    assert not widget.isHidden()
    window.close()


def test_new_typed_pages_round_trip_without_the_json_box_as_source_of_truth(application):
    """Editing a typed row must win even though the JSON box is the apply-time base.

    ``apply_settings`` starts from ``json.loads(settings_json)``, but the box
    is kept in sync with the document on every ``_sync_widgets_from_document``
    call, and each generated table overlays its own *current* widget values on
    top of that base -- so a typed edit always reaches the document, not
    whatever the JSON text happened to say.
    """
    window = MainWindow(small_settings(), None, headless=True)
    window._apply_visibility_tier('advanced')
    widget = window.hollow_table.widget_for('hollow.wall_thickness_mm')
    widget.setValue(4.25)
    # The JSON box still shows the old value; apply_settings must not defer to it.
    assert '4.25' not in window.settings_json.toPlainText()
    window.apply_settings()
    assert window.document.settings['hollow']['wall_thickness_mm'] == pytest.approx(4.25)
    window.close()


# ---------------------------------------------------------------------------
# G2: fuzzy, mode-aware settings search
# ---------------------------------------------------------------------------

def test_search_box_is_usable_outside_expert_tier(application):
    """The old substring filter only ever touched the JSON box, invisible
    outside Expert; the ranked search must work in every tier."""
    window = MainWindow(small_settings(), None, headless=True)
    assert window.visibility_tier == 'simple'
    assert not window.settings_search.isHidden()
    assert window.settings_json.isHidden()
    window.close()


def test_search_filters_rows_and_reports_a_match_count(application):
    window = MainWindow(small_settings(), None, headless=True)
    window._apply_visibility_tier('advanced')
    window.settings_search.setText('overhang')
    assert 'match' in window.settings_match_label.text()
    assert not window.settings_match_label.isHidden()
    overhang = window.settings_table.widget_for('support.overhang_angle_deg')
    assert not overhang.isHidden()
    other = window.settings_table.widget_for('support.spacing_mm')
    assert other.isHidden(), 'a non-matching row must be filtered out'

    window.settings_search.setText('')
    assert window.settings_match_label.isHidden()
    assert not other.isHidden(), 'clearing the query restores every row'
    window.close()


def test_search_tolerates_a_typo_and_highlights_the_best_match(application):
    window = MainWindow(small_settings(), None, headless=True)
    window._apply_visibility_tier('advanced')
    window.settings_search.setText('brase spacing')
    widget = window.settings_table.widget_for('support.brace_spacing_mm')
    assert not widget.isHidden()
    label = window.settings_table._labels['support.brace_spacing_mm']
    assert 'font-weight: bold' in label.styleSheet()
    window.close()


def test_search_offers_a_tier_switch_instead_of_finding_nothing(application):
    """A match that exists only above the current tier is not a silent miss:
    the count label still counts it, and a clickable note offers to switch."""
    window = MainWindow(small_settings(), None, headless=True)
    assert window.visibility_tier == 'simple'
    window.settings_search.setText('--scratch-dir')  # resources.scratch_dir, expert-tier, unique
    assert not window.settings_match_label.isHidden()
    assert '1 setting' in window.settings_match_label.text()
    assert not window.settings_tier_note.isHidden()
    assert 'href="expert"' in window.settings_tier_note.text()

    window._on_settings_tier_note_clicked('expert')
    assert window.visibility_tier == 'expert'
    assert window.settings_tier_note.isHidden()
    widget = window.resources_table.widget_for('resources.scratch_dir')
    assert not widget.isHidden()
    window.close()


@pytest.mark.parametrize('path,typed,expected', [
    ('assembly.exact_union_max_faces', '8000000', 8_000_000),
    ('assembly.exact_union_max_faces', 'auto', 'auto'),
    ('assembly.exact_union_max_faces', '0', 0),
    ('assembly.exact_union_max_faces', 'lots', 'lots'),
    ('repair.step_linear_deflection_mm', '0.02', 0.02),
    ('repair.step_linear_deflection_mm', 'AUTO', 'auto'),
    ('repair.step_linear_deflection_mm', 'fine', 'fine'),
])
def test_auto_or_number_fields_accept_typed_numbers(application, path, typed, expected):
    from voxelmill.gui.settings_table import SettingsTableWidget
    from voxelmill.contracts import VoxelMillError
    from voxelmill.settings_schema import FIELDS, check_field
    descriptor = next(d for d in SETTINGS_DESCRIPTORS if d.path == path)
    assert descriptor.value_type in ('auto_int', 'auto_float')
    edit = QtWidgets.QLineEdit()
    edit.setText(typed)
    value = SettingsTableWidget._get_widget(edit, descriptor)
    assert value == expected and type(value) is type(expected)
    if not isinstance(expected, str) or expected == 'auto':
        check_field(path, value, FIELDS[path])
    else:
        with pytest.raises(VoxelMillError):
            check_field(path, value, FIELDS[path])
