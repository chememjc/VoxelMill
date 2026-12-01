"""Preset manager: browse, create, edit, rename, delete, import and export presets.

One tab per preset kind (``support``, ``process``, ``island`` and
``model_class``).  All persistence goes through :mod:`voxelmill.preset_store`;
this module only presents it.  Every store error is shown in a message box and
a malformed user file is listed greyed out with its error as a tooltip.
"""
from __future__ import annotations

from copy import deepcopy

from PySide6 import QtCore, QtGui, QtWidgets

from .. import preset_store
from ..config import DEFAULTS
from ..contracts import VoxelMillError
from ..preset_store import BUILTIN, USER

KIND_TITLES = {'support': 'Support', 'process': 'Process',
               'island': 'Island handling', 'model_class': 'Model classes'}
KIND_SECTIONS = {'support': 'support', 'process': 'process', 'island': 'island_handling'}
LAYER_LABELS = {BUILTIN: 'built-in', USER: 'user', 'project': 'project'}


def layer_label(layer: str) -> str:
    return LAYER_LABELS.get(layer, layer)


class _KindTab(QtWidgets.QWidget):
    """The list, buttons and editor for one preset kind."""

    changed = QtCore.Signal()

    def __init__(self, kind: str, dialog: 'PresetManagerDialog'):
        super().__init__(dialog)
        self.kind = kind
        self.dialog = dialog
        self.setObjectName(f'presets_tab_{kind}')
        self._editing_id: str | None = None
        layout = QtWidgets.QVBoxLayout(self)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setObjectName(f'presets_list_{kind}')
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(['Name', 'Id', 'Layer', 'Status'])
        self.tree.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        layout.addWidget(self.tree, 2)

        row = QtWidgets.QHBoxLayout()
        self.buttons: dict[str, QtWidgets.QPushButton] = {}
        for key, label, slot in (
                ('new', 'New from current settings', self.new_from_current),
                ('duplicate', 'Duplicate', self.duplicate),
                ('rename', 'Rename', self.rename),
                ('delete', 'Delete', self.delete_or_reset),
                ('edit', 'Edit', self.edit),
                ('import', 'Import...', self.import_preset),
                ('export', 'Export...', self.export_preset),
                ('apply', 'Apply', self.apply)):
            button = QtWidgets.QPushButton(label)
            button.setObjectName(f'presets_{key}_{kind}')
            button.clicked.connect(lambda _checked=False, s=slot: s())
            self.buttons[key] = button
            row.addWidget(button)
        layout.addLayout(row)

        self.editor_box = QtWidgets.QGroupBox('Editor')
        self.editor_box.setObjectName(f'presets_editor_{kind}')
        box_layout = QtWidgets.QVBoxLayout(self.editor_box)
        self.editor_note = QtWidgets.QLabel()
        self.editor_note.setWordWrap(True)
        box_layout.addWidget(self.editor_note)
        if kind == 'model_class':
            self._build_overlay_editor(box_layout)
        else:
            self._build_section_editor(box_layout)
        self.save_button = QtWidgets.QPushButton('Save')
        self.save_button.setObjectName(f'presets_save_{kind}')
        self.save_button.clicked.connect(lambda _checked=False: self.save())
        box_layout.addWidget(self.save_button)
        self.editor_box.setEnabled(False)
        layout.addWidget(self.editor_box, 3)
        self.refresh()

    # ------------------------------------------------------------ editors
    def _build_section_editor(self, layout):
        from .settings_table import SettingsTableWidget
        self.table = SettingsTableWidget(sections=(KIND_SECTIONS[self.kind],), tier='expert')
        self.table.setObjectName(f'presets_table_{self.kind}')
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.table)
        layout.addWidget(scroll)

    def _build_overlay_editor(self, layout):
        self.description = QtWidgets.QLineEdit()
        self.description.setObjectName('presets_description')
        form = QtWidgets.QFormLayout()
        form.addRow('Description', self.description)
        layout.addLayout(form)
        self.overlay = QtWidgets.QTableWidget(0, 2)
        self.overlay.setObjectName('presets_overlay')
        self.overlay.setHorizontalHeaderLabels(['section.key', 'value (JSON)'])
        self.overlay.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.overlay)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton('Add row')
        add.setObjectName('presets_overlay_add')
        add.clicked.connect(lambda _checked=False: self.add_overlay_row())
        remove = QtWidgets.QPushButton('Remove row')
        remove.setObjectName('presets_overlay_remove')
        remove.clicked.connect(lambda _checked=False: self.remove_overlay_row())
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        layout.addLayout(row)

    def add_overlay_row(self, path='', value=''):
        import json
        row = self.overlay.rowCount()
        self.overlay.insertRow(row)
        self.overlay.setItem(row, 0, QtWidgets.QTableWidgetItem(path))
        text = value if isinstance(value, str) and path == '' else json.dumps(value)
        self.overlay.setItem(row, 1, QtWidgets.QTableWidgetItem(text))
        return row

    def remove_overlay_row(self):
        row = self.overlay.currentRow()
        if row >= 0:
            self.overlay.removeRow(row)

    def overlay_values(self) -> dict:
        """``{path: value}`` from the table; raises ``VoxelMillError`` on bad JSON."""
        import json
        out = {}
        for row in range(self.overlay.rowCount()):
            path_item, value_item = self.overlay.item(row, 0), self.overlay.item(row, 1)
            path = (path_item.text() if path_item else '').strip()
            text = (value_item.text() if value_item else '').strip()
            if not path and not text:
                continue
            try:
                out[path] = json.loads(text)
            except ValueError as exc:
                raise VoxelMillError('invalid_preset',
                                     f'Overlay value for {path or "(blank key)"} '
                                     f'is not valid JSON: {exc}') from exc
        return out

    # ------------------------------------------------------------- listing
    def entries(self):
        return preset_store.list_presets(self.kind, all_layers=False)

    def refresh(self, select: str | None = None):
        current = select or self.current_id()
        self.tree.clear()
        for entry in self.entries():
            status = []
            if entry.error:
                status.append('unreadable')
            if entry.read_only:
                status.append('read-only')
            if entry.shadows and entry.layer == USER:
                status.append('overrides built-in')
            elif entry.shadows:
                status.append('overrides lower layer')
            item = QtWidgets.QTreeWidgetItem(
                [entry.name or entry.id, entry.id, layer_label(entry.layer), ', '.join(status)])
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, entry.id)
            item.setData(1, QtCore.Qt.ItemDataRole.UserRole, entry)
            tip = entry.error or '\n'.join(entry.notes) or None
            if entry.error:
                tip = f'This file could not be read: {entry.error}'
                for column in range(4):
                    item.setForeground(column, QtGui.QBrush(QtGui.QColor('gray')))
            if tip:
                for column in range(4):
                    item.setToolTip(column, tip)
            self.tree.addTopLevelItem(item)
            if entry.id == current:
                self.tree.setCurrentItem(item)
        for column in range(4):
            self.tree.resizeColumnToContents(column)
        self._update_buttons()

    def current_entry(self):
        item = self.tree.currentItem()
        return item.data(1, QtCore.Qt.ItemDataRole.UserRole) if item is not None else None

    def current_id(self):
        entry = self.current_entry()
        return entry.id if entry is not None else None

    def _update_buttons(self):
        entry = self.current_entry()
        has = entry is not None
        ok = has and entry.error is None
        user = has and entry.layer == USER
        builtin_ids = set(preset_store._builtin_tables(self.kind))
        resettable = user and entry.id in builtin_ids
        self.buttons['duplicate'].setEnabled(ok)
        self.buttons['rename'].setEnabled(user)
        self.buttons['delete'].setEnabled(user)
        self.buttons['delete'].setText('Reset to built-in' if resettable else 'Delete')
        self.buttons['edit'].setEnabled(ok)
        self.buttons['export'].setEnabled(ok)
        self.buttons['apply'].setEnabled(ok)

    # --------------------------------------------------------------- slots
    def _fail(self, error, title='Preset error'):
        message = str(error)
        QtWidgets.QMessageBox.warning(self.dialog, title, message)

    def _after_change(self, select=None):
        self.refresh(select)
        self.changed.emit()

    def _ask_id(self, title, label, text=''):
        value, accepted = QtWidgets.QInputDialog.getText(self.dialog, title, label, text=text)
        value = (value or '').strip()
        return value if accepted and value else None

    def new_from_current(self):
        identifier = self._ask_id('New preset', 'Preset id (lowercase letters, digits, . _ -):')
        if identifier is None:
            return
        try:
            if self.kind == 'model_class':
                preset_store.create('model_class', identifier, {}, description='')
            else:
                section = KIND_SECTIONS[self.kind]
                current = self.dialog.current_settings().get(section, {})
                preset_store.create(self.kind, identifier, deepcopy(current))
        except VoxelMillError as error:
            return self._fail(error)
        self._after_change(identifier)

    def duplicate(self):
        source = self.current_id()
        if source is None:
            return
        target = self._ask_id('Duplicate preset', 'Id of the copy:', f'{source}-copy')
        if target is None:
            return
        try:
            preset_store.duplicate(self.kind, source, target)
        except VoxelMillError as error:
            return self._fail(error)
        self._after_change(target)

    def rename(self):
        source = self.current_id()
        if source is None:
            return
        target = self._ask_id('Rename preset', 'New id:', source)
        if target is None or target == source:
            return
        try:
            preset_store.rename(self.kind, source, target)
        except VoxelMillError as error:
            return self._fail(error)
        self._after_change(target)

    def delete_or_reset(self):
        entry = self.current_entry()
        if entry is None:
            return
        reset = entry.id in preset_store._builtin_tables(self.kind)
        verb = 'Reset to the built-in' if reset else 'Delete'
        answer = QtWidgets.QMessageBox.question(
            self.dialog, verb, f'{verb} {entry.id!r}? Your saved copy is removed.')
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            if reset:
                preset_store.reset(self.kind, entry.id)
            else:
                preset_store.delete(self.kind, entry.id)
        except VoxelMillError as error:
            return self._fail(error)
        self._after_change(entry.id if reset else None)

    def import_preset(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self.dialog, 'Import preset', '', 'JSON (*.json)')
        if not path:
            return
        try:
            result = preset_store.import_file(self.kind, path)
        except VoxelMillError as error:
            return self._fail(error)
        del result
        self._after_change()

    def export_preset(self):
        identifier = self.current_id()
        if identifier is None:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.dialog, 'Export preset', f'{identifier}.json', 'JSON (*.json)')
        if not path:
            return
        try:
            preset_store.export(self.kind, identifier, path)
        except VoxelMillError as error:
            self._fail(error)

    def apply(self):
        identifier = self.current_id()
        if identifier is None:
            return
        self.dialog.apply_preset(self.kind, identifier)

    # ---------------------------------------------------------------- edit
    def edit(self):
        entry = self.current_entry()
        if entry is None or entry.error:
            return
        try:
            values = preset_store.values(self.kind, entry.id)
            document = preset_store.load(self.kind, entry.id)
        except VoxelMillError as error:
            return self._fail(error)
        self._editing_id = entry.id
        self._editing_layer = entry.layer
        if self.kind == 'model_class':
            self.description.setText(document['model_class'].get('description', ''))
            self.overlay.setRowCount(0)
            for path, value in values.items():
                self.add_overlay_row(path, value)
        else:
            section = KIND_SECTIONS[self.kind]
            base = deepcopy(DEFAULTS)
            base[section].update(deepcopy(values))
            self._edit_keys = set(values)
            self._edit_defaults = deepcopy(DEFAULTS[section])
            self.table.load_settings(base)
        if entry.layer == USER:
            self.editor_note.setText(f'Editing your preset {entry.id!r}.')
            self.save_button.setText('Save')
        else:
            self.editor_note.setText(
                f'{entry.id!r} is {layer_label(entry.layer)} and read-only. Save writes your '
                'own copy that overrides it; Reset to built-in removes the copy again.')
            self.save_button.setText('Save my copy (overrides the built-in)')
        self.editor_box.setEnabled(True)

    def edited_values(self) -> dict:
        """What the editor would save: previous keys plus any changed from defaults."""
        if self.kind == 'model_class':
            return self.overlay_values()
        section = KIND_SECTIONS[self.kind]
        shown = self.table.apply_to_settings(deepcopy(DEFAULTS))[section]
        return {key: value for key, value in shown.items()
                if key in self._edit_keys or value != self._edit_defaults.get(key)}

    def save(self):
        identifier = self._editing_id
        if identifier is None:
            return
        try:
            values = self.edited_values()
            if self.kind == 'model_class':
                document = preset_store.load('model_class', identifier)
                name, notes = document['name'], document.get('notes')
                preset_store.create('model_class', identifier, values, name=name, notes=notes,
                                    overwrite=True, description=self.description.text())
            else:
                preset_store.update(self.kind, identifier, values, merge=False)
        except (VoxelMillError, ValueError) as error:
            return self._fail(error, 'Cannot save preset')
        self._after_change(identifier)
        self.edit()


class PresetManagerDialog(QtWidgets.QDialog):
    """Tabbed manager over every preset kind."""

    def __init__(self, window, parent=None):
        super().__init__(parent or window)
        self.window_ref = window
        self.setObjectName('preset_manager')
        self.setWindowTitle('Presets')
        self.resize(820, 700)
        layout = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        self.tab_for: dict[str, _KindTab] = {}
        for kind in preset_store.KINDS:
            tab = _KindTab(kind, self)
            tab.changed.connect(self._notify_changed)
            self.tab_for[kind] = tab
            self.tabs.addTab(tab, KIND_TITLES[kind])
        layout.addWidget(self.tabs)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        close.accepted.connect(self.accept)
        layout.addWidget(close)

    def current_settings(self) -> dict:
        return self.window_ref.document.settings

    def apply_preset(self, kind: str, identifier: str):
        try:
            self.window_ref.apply_store_preset(kind, identifier)
        except VoxelMillError as error:
            QtWidgets.QMessageBox.warning(self, 'Cannot apply preset', str(error))

    def _notify_changed(self):
        hook = getattr(self.window_ref, 'refresh_preset_ui', None)
        if hook is not None:
            hook()
