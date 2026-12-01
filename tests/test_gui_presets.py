"""Preset manager dialog, preset menus and the Islands group (offscreen)."""
import pytest

pytest.importorskip('PySide6')
pytest.importorskip('vtkmodules')

from PySide6 import QtWidgets  # noqa: E402

from voxelmill import preset_store  # noqa: E402
from voxelmill.config import resolve_settings  # noqa: E402
from voxelmill.gui.window import MainWindow  # noqa: E402


def small_settings():
    return resolve_settings(overrides={
        'process': {'layer_height_mm': 0.2},
        'printer': {'pixels': [1000, 800], 'pixel_pitch_mm': [0.1, 0.1],
                    'build_mm': [100., 80., 165.]},
        'resources': {'workers': 2}})


@pytest.fixture
def window(application, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    monkeypatch.delenv('VOXELMILL_PROFILE_PATH', raising=False)
    win = MainWindow(small_settings(), None, headless=True)
    yield win
    win.close()


@pytest.fixture
def dialog(window, monkeypatch):
    dlg = window.presets_dialog()
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning',
                        lambda *a, **k: warnings.append(a[2]) or 0)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question',
                        lambda *a, **k: QtWidgets.QMessageBox.Yes)
    warnings.clear()
    return dlg


warnings: list = []


def ids(tab):
    return [tab.tree.topLevelItem(i).data(0, 256) for i in range(tab.tree.topLevelItemCount())]


def select(tab, identifier):
    tab.refresh(identifier)
    assert tab.current_id() == identifier


def answer_text(monkeypatch, text):
    monkeypatch.setattr(QtWidgets.QInputDialog, 'getText',
                        lambda *a, **k: (text, True))


def test_lists_builtins_per_kind(dialog):
    for kind, tab in dialog.tab_for.items():
        expected = [e.id for e in preset_store.list_presets(kind)]
        assert ids(tab) == expected and expected
    assert 'keepout' in ids(dialog.tab_for['island'])
    assert 'anatomical' in ids(dialog.tab_for['model_class'])


def test_new_edit_builtin_rename_delete_reset(dialog, monkeypatch):
    tab = dialog.tab_for['island']
    answer_text(monkeypatch, 'mine')
    tab.new_from_current()
    assert 'mine' in ids(tab)
    select(tab, 'mine')
    tab.edit()
    tab.table.widget_for('island_handling.small_max_depth_mm').setValue(0.7)
    tab.save()
    assert preset_store.values('island', 'mine')['small_max_depth_mm'] == 0.7
    answer_text(monkeypatch, 'mine2')
    tab.rename()
    assert 'mine2' in ids(tab) and 'mine' not in ids(tab)
    tab.delete_or_reset()
    assert 'mine2' not in ids(tab)

    # editing a built-in writes a shadowing user copy; reset removes it
    select(tab, 'keepout')
    tab.edit()
    assert 'overrides' in tab.save_button.text()
    tab.table.widget_for('island_handling.keepout_max_depth_mm').setValue(0.9)
    tab.save()
    entry = [e for e in preset_store.list_presets('island') if e.id == 'keepout'][0]
    assert entry.layer == 'user' and entry.shadows
    assert preset_store.values('island', 'keepout')['keepout_max_depth_mm'] == 0.9
    assert tab.buttons['delete'].text() == 'Reset to built-in'
    tab.delete_or_reset()
    entry = [e for e in preset_store.list_presets('island') if e.id == 'keepout'][0]
    assert entry.layer == 'builtin'
    assert not warnings


def test_duplicate_import_export(dialog, monkeypatch, tmp_path):
    tab = dialog.tab_for['support']
    select(tab, tab.current_id() or ids(tab)[0])
    first = ids(tab)[0]
    answer_text(monkeypatch, 'copy-one')
    tab.duplicate()
    assert 'copy-one' in ids(tab)
    target = tmp_path / 'out.json'
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getSaveFileName',
                        lambda *a, **k: (str(target), ''))
    select(tab, first)
    tab.export_preset()
    assert target.is_file()
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileName',
                        lambda *a, **k: (str(target), ''))
    tab.import_preset()
    assert 'out' in ids(tab)


def test_errors_shown_and_bad_file_greyed(dialog, monkeypatch):
    tab = dialog.tab_for['process']
    bad = preset_store.user_dir('process')
    bad.mkdir(parents=True)
    (bad / 'broken.json').write_text('{not json')
    tab.refresh()
    item = [tab.tree.topLevelItem(i) for i in range(tab.tree.topLevelItemCount())
            if ids(tab)[i] == 'broken'][0]
    assert item.toolTip(0) and 'unreadable' in item.text(3)
    tab.refresh('broken')
    assert not tab.buttons['apply'].isEnabled()
    answer_text(monkeypatch, 'broken-copy')
    tab.duplicate()  # a malformed source is reported, never raised
    assert warnings and 'broken-copy' not in ids(tab)
    tab._fail(Exception('boom'))
    assert warnings[-1] == 'boom'


def test_apply_changes_document_settings(window, dialog):
    tab = dialog.tab_for['island']
    select(tab, 'off')
    tab.apply()
    assert window.document.settings['island_handling']['mode'] == 'off'
    select(tab, 'keepout')
    tab.apply()
    assert window.document.settings['island_handling']['mode'] == 'keepout'
    assert window.island_table.widget_for('island_handling.mode').currentText() == 'keepout'
    sup = dialog.tab_for['support']
    name = ids(sup)[0]
    select(sup, name)
    sup.apply()


def test_support_menu_shows_user_preset(window):
    preset_store.create('support', 'my-tough', {'spacing_mm': 2.5})
    window.support_presets_menu.aboutToShow.emit()
    assert 'preset_my-tough' in window.actions_map
    assert any('my-tough' in a.text() for a in window.support_presets_menu.actions())
    preset_store.create('island', 'my-island', {'mode': 'physical'})
    window.island_presets_menu.aboutToShow.emit()
    window.actions_map['island_preset_my-island'].trigger()
    assert window.document.settings['island_handling']['mode'] == 'physical'
    assert 'presets' in window.actions_map


def test_islands_group_combo_and_table_invalidate_supports(window):
    assert window.island_group.title() == 'Islands'
    combo = window.island_preset_combo
    items = [combo.itemText(i) for i in range(combo.count())]
    assert 'keepout' in items
    combo.setCurrentIndex(items.index('off'))
    combo.activated.emit(items.index('off'))
    assert window.document.settings['island_handling']['mode'] == 'off'

    derived = window.document.derived
    derived.plan = object()
    derived.solid = object()
    window.island_table.widget_for('island_handling.mode').setCurrentText('physical')
    assert window.document.settings['island_handling']['mode'] == 'physical'
    assert derived.plan is None
    window.document.undo()
    assert window.document.settings['island_handling']['mode'] == 'off'


def test_model_class_overlay_round_trip(dialog, monkeypatch):
    tab = dialog.tab_for['model_class']
    answer_text(monkeypatch, 'organic-x')
    tab.new_from_current()
    select(tab, 'organic-x')
    tab.edit()
    tab.description.setText('my class')
    tab.add_overlay_row('island_handling.mode', 'keepout')
    tab.save()
    assert preset_store.values('model_class', 'organic-x') == {'island_handling.mode': 'keepout'}
    assert preset_store.load('model_class', 'organic-x')['model_class']['description'] == 'my class'
    tab.edit()
    assert tab.overlay.item(0, 0).text() == 'island_handling.mode'
    tab.add_overlay_row('printer.name', 'x')
    n = len(warnings)
    tab.save()
    assert len(warnings) == n + 1
    tab.overlay.setCurrentCell(1, 0)
    tab.remove_overlay_row()
    assert tab.overlay.rowCount() == 1
    assert 'organic-x' in preset_store.list_model_classes()
