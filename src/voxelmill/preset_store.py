"""Layered, editable library of named presets.

Kinds: ``support``, ``process``, ``island`` (settings sections) and
``model_class`` (a bundle of ``section.key`` overlay values).  A preset is a
JSON document whose identifier is its file stem; the ``name`` field is only a
display name.  Layers, highest priority first:

    VOXELMILL_PROFILE_PATH  each directory, as ``<dir>/presets/<kind>/``
    user                    ``<config root>/voxelmill/presets/<kind>/``
    project                 read-only presets registered at runtime
    builtin                 presets shipped in code

The config root is the same one ``profiles.py`` uses (``$XDG_CONFIG_HOME``,
else ``~/.config``) on every platform.  Only the user layer is written.
Editing a built-in writes a user copy that shadows it; deleting that copy
resets to the built-in.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import NoReturn

from . import presets as _presets
from .contracts import VoxelMillError
from .profiles import PATH_VARIABLE, user_config_root

KINDS = ('support', 'process', 'island', 'model_class')
SECTION_KINDS = ('support', 'process', 'island')
_SECTION = {'support': 'support', 'process': 'process', 'island': 'island_handling',
            'model_class': 'model_class'}
ISLAND_FALLBACK_KEYS = (
    'mode', 'truncate_small', 'small_max_depth_mm', 'small_max_area_mm2',
    'small_max_width_mm', 'in_keepout', 'keepout_max_depth_mm',
    'keepout_override_tip', 'keepout_override_anchors', 'removed_contacts_as_keepouts', 'remaining',
    'remaining_max_volume_mm3', 'keepout_fallback_passes', 'keepout_fallback_max_volume_mm3')
FORBIDDEN_OVERLAY_SECTIONS = frozenset({'printer', 'resin', 'resources'})
FORBIDDEN_OVERLAY_KEYS = frozenset({'assembly.model_class'})
USER, PROJECT, BUILTIN = 'user', 'project', 'builtin'
_ID = re.compile(r'^[a-z0-9][a-z0-9._-]*$')

_project: dict[str, dict[str, dict]] = {}


@dataclass(frozen=True)
class PresetEntry:
    id: str
    name: str | None
    layer: str
    path: Path | None
    read_only: bool
    shadows: bool        # this entry hides a lower-layer entry with the same id
    notes: tuple[str, ...] = ()
    kind: str = ''
    shadowed: bool = False   # (all_layers listings) a higher entry hides this one
    error: str | None = None


def _fail(code, message) -> NoReturn:
    raise VoxelMillError(code, message)


def _check_kind(kind):
    if kind not in KINDS:
        _fail('invalid_preset', f'Preset kind must be one of {KINDS}, not {kind!r}')


def _check_id(identifier):
    if not isinstance(identifier, str) or not _ID.match(identifier):
        _fail('invalid_preset', f'Preset id {identifier!r} must match [a-z0-9][a-z0-9._-]*')
    return identifier


def island_keys() -> tuple[str, ...]:
    from .config import DEFAULTS
    table = DEFAULTS.get('island_handling')
    return tuple(table) if isinstance(table, dict) else ISLAND_FALLBACK_KEYS


# ---------------------------------------------------------------- model class

def validate_model_class(table) -> dict:
    """Check a ``{description, overlay}`` table; return a normalized copy."""
    from .settings_schema import FIELDS, check_field
    if not isinstance(table, dict) or set(table) - {'description', 'overlay'}:
        _fail('invalid_preset', 'model_class must be an object with description and overlay')
    description = table.get('description', '')
    overlay = table.get('overlay')
    if not isinstance(description, str):
        _fail('invalid_preset', 'model_class description must be a string')
    if not isinstance(overlay, dict):
        _fail('invalid_preset', 'model_class overlay must be an object')
    for path, value in overlay.items():
        section = path.split('.', 1)[0] if isinstance(path, str) else ''
        if section in FORBIDDEN_OVERLAY_SECTIONS or path in FORBIDDEN_OVERLAY_KEYS:
            _fail('invalid_preset', f'Model class overlay may not set {path}')
        if not isinstance(path, str) or path not in FIELDS:
            _fail('invalid_preset', f'Unknown model class overlay key: {path!r}')
        try:
            check_field(path, value, FIELDS[path])
        except VoxelMillError as exc:
            _fail('invalid_preset', f'Model class overlay {path}: {exc}')
    return {'description': description, 'overlay': deepcopy(overlay)}


_MODEL_DESCRIPTIONS = {
    'mechanical': 'The historical behaviour: every default, nothing overlaid.',
    'anatomical': 'Organic or CT-derived display models: island and validation values suited to anatomy.',
}


def _builtin_model_classes() -> dict:
    from .config import MODEL_CLASS_OVERLAYS
    return {name: {'description': _MODEL_DESCRIPTIONS.get(name, ''),
                   'overlay': deepcopy(overlay)}
            for name, overlay in MODEL_CLASS_OVERLAYS.items()}


# ------------------------------------------------------------------- builtins

def _builtin_island() -> dict:
    keepout = {'mode': 'keepout', 'truncate_small': True, 'small_max_depth_mm': 0.2,
               'in_keepout': 'auto', 'keepout_max_depth_mm': 0.5,
               'keepout_override_tip': 'fine_tip', 'keepout_override_anchors': True,
               'removed_contacts_as_keepouts': True,
               'remaining': 'truncate', 'remaining_max_volume_mm3': 2.0}
    return {
        'off': ({'mode': 'off'}, ['No island handling.']),
        'physical': ({'mode': 'physical', 'truncate_small': False, 'in_keepout': 'auto',
                      'keepout_override_anchors': True, 'remaining': 'truncate'},
                     ['Physical islands only; an island inside a keepout is supported.']),
        'keepout': (keepout, ['Keepout-aware handling: small islands are truncated, '
                              'islands in a keepout are truncated, removed contacts '
                              'become keepouts.']),
        'ct-anatomical': (dict(keepout), ['The anatomical model class default. Equal to '
                                          'keepout; kept as its own id so it can be '
                                          'tuned for CT parts without touching keepout.']),
    }


def _builtin_tables(kind: str) -> dict:
    """``{id: (values, notes)}`` in display order."""
    if kind == 'support':
        return {name: (deepcopy(v), None) for name, v in _presets._BUILTIN_SUPPORT.items()}
    if kind == 'process':
        return {name: (v, None) for name, v in _presets._builtin_process_tables().items()}
    if kind == 'island':
        return _builtin_island()
    return {name: (v, None) for name, v in _builtin_model_classes().items()}


def _builtin_document(kind: str, identifier: str):
    if kind == 'support':
        return _presets._builtin_support(identifier)
    if kind == 'process':
        return _presets._builtin_process(identifier)
    tables = _builtin_tables(kind)
    if identifier not in tables:
        return None
    values, notes = tables[identifier]
    document = {'schema_version': _presets.PRESET_SCHEMA_VERSION, 'name': identifier,
                _SECTION[kind]: deepcopy(values)}
    if notes:
        document['notes'] = list(notes)
    return _presets._validate_document(document, _SECTION[kind])


# --------------------------------------------------------------------- layers

def user_dir(kind: str) -> Path:
    _check_kind(kind)
    return user_config_root() / 'presets' / kind


def _file_layers(kind: str):
    raw = os.environ.get(PATH_VARIABLE) or ''
    out = []
    for index, part in enumerate(raw.split(os.pathsep)):
        if part.strip():
            out.append((f'{PATH_VARIABLE}[{index}]', Path(part).expanduser() / 'presets' / kind))
    out.append((USER, user_dir(kind)))
    return out


def register_project_presets(kind: str, presets: dict) -> None:
    """Install read-only project presets ``{id: document}`` (validated now)."""
    _check_kind(kind)
    loaded = {}
    for identifier, document in presets.items():
        _check_id(identifier)
        loaded[identifier] = _presets._validate_document(document, _SECTION[kind])
    _project[kind] = loaded


def clear_project_presets(kind: str | None = None) -> None:
    if kind is None:
        _project.clear()
    else:
        _project.pop(kind, None)


def _scan(kind: str) -> dict[str, list[PresetEntry]]:
    """Every entry per id, highest layer first (unshadowed flags not yet set)."""
    found: dict[str, list[PresetEntry]] = {}
    section = _SECTION[kind]
    for layer, directory in _file_layers(kind):
        try:
            paths = sorted(p for p in directory.iterdir()
                           if p.is_file() and p.suffix == '.json' and _ID.match(p.stem))
        except OSError:
            continue
        for path in paths:
            try:
                document = _presets._read_json(path, section)
                name, notes, error = document['name'], tuple(document.get('notes', ())), None
            except VoxelMillError as exc:
                name, notes, error = None, (), str(exc)
            found.setdefault(path.stem, []).append(PresetEntry(
                path.stem, name, layer, path, layer != USER, False, notes, kind, error=error))
    for identifier, document in _project.get(kind, {}).items():
        found.setdefault(identifier, []).append(PresetEntry(
            identifier, document['name'], PROJECT, None, True, False,
            tuple(document.get('notes', ())), kind))
    for identifier in _builtin_tables(kind):
        document = _builtin_document(kind, identifier)
        found.setdefault(identifier, []).append(PresetEntry(
            identifier, document['name'], BUILTIN, None, True, False,
            tuple(document.get('notes', ())), kind))
    return found


def _order(kind, ids):
    builtin = list(_builtin_tables(kind))
    return builtin + sorted(i for i in ids if i not in builtin)


def list_presets(kind: str, *, all_layers: bool = False) -> list[PresetEntry]:
    """One entry per id (the effective one), or every layer's entry."""
    _check_kind(kind)
    found = _scan(kind)
    out = []
    for identifier in _order(kind, found):
        entries = found.get(identifier)
        if not entries:
            continue
        if all_layers:
            out.append(replace_flags(entries[0], shadows=len(entries) > 1))
            out.extend(replace_flags(e, shadowed=True) for e in entries[1:])
        else:
            out.append(replace_flags(entries[0], shadows=len(entries) > 1))
    return out


def replace_flags(entry: PresetEntry, **changes) -> PresetEntry:
    from dataclasses import replace
    return replace(entry, **changes)


def _effective(kind: str, identifier: str) -> PresetEntry:
    _check_kind(kind)
    _check_id(identifier)
    entries = _scan(kind).get(identifier)
    if not entries:
        _fail('preset_not_found', f'No {kind} preset named {identifier!r}')
    return entries[0]


def _entry_document(entry: PresetEntry) -> dict:
    section = _SECTION[entry.kind]
    if entry.layer == BUILTIN:
        return _builtin_document(entry.kind, entry.id)
    if entry.layer == PROJECT:
        return deepcopy(_project[entry.kind][entry.id])
    if entry.path is None:
        raise VoxelMillError('preset_not_found', f'{entry.kind} preset {entry.id!r} has no file')
    return _presets._read_json(entry.path, section)


def load(kind: str, identifier: str) -> dict:
    """The effective validated document (an independent copy)."""
    return _entry_document(_effective(kind, identifier))


def _table(kind: str, document: dict) -> dict:
    table = document[_SECTION[kind]]
    return deepcopy(table['overlay'] if kind == 'model_class' else table)


def _values_of(kind, identifier):
    return _table(kind, load(kind, identifier))


def values(kind: str, identifier: str) -> dict:
    """The section table (or model-class overlay) of the effective preset."""
    return _values_of(kind, identifier)


def _build(kind, identifier, table, name, notes, description=None) -> dict:
    if kind == 'model_class':
        table = {'description': description or '', 'overlay': dict(table)}
    document = {'schema_version': _presets.PRESET_SCHEMA_VERSION,
                'name': name or identifier, _SECTION[kind]: table}
    if notes:
        document['notes'] = list(notes)
    return _presets._validate_document(document, _SECTION[kind])


def _user_path(kind, identifier) -> Path:
    return user_dir(kind) / f'{identifier}.json'


def _write(kind, identifier, document):
    return _presets._atomic_write(_user_path(kind, identifier), document)


def create(kind, identifier, values, *, name=None, notes=None, base=None,
           overwrite=False, description=None) -> dict:
    """Write a new user preset; ``base`` is an id whose values are extended."""
    _check_kind(kind)
    _check_id(identifier)
    if _user_path(kind, identifier).exists() and not overwrite:
        _fail('preset_exists', f'User {kind} preset {identifier!r} already exists')
    table = {}
    if base is not None:
        table = _values_of(kind, base)
    table.update(deepcopy(dict(values)))
    return _write(kind, identifier, _build(kind, identifier, table, name, notes, description))


def update(kind, identifier, values, *, merge=True) -> dict:
    """Change a preset in the user layer; a built-in/project one gets a user copy."""
    entry = _effective(kind, identifier)
    if entry.layer.startswith(PATH_VARIABLE):
        _fail('preset_read_only', f'{kind} preset {identifier!r} lives in {entry.path}, '
              'outside the user layer; edit that file directly')
    document = _entry_document(entry)
    table = _table(kind, document) if merge else {}
    table.update(deepcopy(dict(values)))
    description = document[_SECTION[kind]].get('description') if kind == 'model_class' else None
    return _write(kind, identifier, _build(kind, identifier, table, document['name'],
                                           document.get('notes'), description))


def duplicate(kind, src, dst) -> dict:
    document = load(kind, src)
    _check_id(dst)
    if dst in _scan(kind):
        _fail('preset_exists', f'{kind} preset {dst!r} already exists')
    document['name'] = dst if document['name'] == src else document['name']
    return _write(kind, dst, _presets._validate_document(document, _SECTION[kind]))


def _user_file(kind, identifier, action) -> Path:
    _check_kind(kind)
    _check_id(identifier)
    path = _user_path(kind, identifier)
    if not path.is_file():
        effective = _scan(kind).get(identifier)
        if effective:
            _fail('preset_read_only', f'Cannot {action} {effective[0].layer} {kind} preset '
                  f'{identifier!r}; only user presets can be changed')
        _fail('preset_not_found', f'No {kind} preset named {identifier!r}')
    return path


def rename(kind, old, new) -> dict:
    path = _user_file(kind, old, 'rename')
    _check_id(new)
    if new in _scan(kind):
        _fail('preset_exists', f'{kind} preset {new!r} already exists')
    document = _presets._read_json(path, _SECTION[kind])
    if document['name'] == old:
        document['name'] = new
    result = _write(kind, new, document)
    path.unlink()
    return result


def delete(kind, identifier) -> None:
    """Remove a user preset.  For a copy shadowing a built-in this is a reset."""
    _user_file(kind, identifier, 'delete').unlink()


def reset(kind, identifier) -> bool:
    """Drop the user copy so the built-in shows again; False if none existed."""
    _check_kind(kind)
    _check_id(identifier)
    if identifier not in _builtin_tables(kind):
        _fail('preset_not_found', f'{kind} preset {identifier!r} has no built-in to reset to')
    path = _user_path(kind, identifier)
    if not path.is_file():
        return False
    path.unlink()
    return True


def import_file(kind, path, *, id=None, overwrite=False) -> dict:
    _check_kind(kind)
    source = Path(path)
    document = _presets._read_json(source, _SECTION[kind])
    identifier = id or re.sub(r'[^a-z0-9._-]+', '-', source.stem.lower()).strip('-._')
    _check_id(identifier)
    if _user_path(kind, identifier).exists() and not overwrite:
        _fail('preset_exists', f'User {kind} preset {identifier!r} already exists')
    return _write(kind, identifier, document)


def export(kind, identifier, path) -> dict:
    return _presets._atomic_write(Path(path), load(kind, identifier))


# ------------------------------------------------------------ model class API

def model_class_overlay(name):
    """``{section.key: value}`` for a model class, or None when unknown."""
    if not isinstance(name, str) or not _ID.match(name):
        return None
    try:
        return values('model_class', name)
    except VoxelMillError as exc:
        if exc.code == 'preset_not_found':
            return None
        raise


def list_model_classes() -> tuple[str, ...]:
    return tuple(e.id for e in list_presets('model_class') if e.error is None)
