"""Model classes and the preset command on top of the layered preset store."""
import json

import pytest

from voxelmill import preset_store
from voxelmill.cli import build_parser, main
from voxelmill.config import (MODEL_CLASS_OVERLAYS, apply_model_class_overlay,
                              resolve_settings, validate_settings)
from voxelmill.contracts import VoxelMillError
from voxelmill.project import load_project, save_project


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    monkeypatch.delenv('VOXELMILL_PROFILE_PATH', raising=False)
    preset_store.clear_project_presets()
    yield
    preset_store.clear_project_presets()


def run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def make_class(name='stiff'):
    preset_store.create('model_class', name, {'support.spacing_mm': 3.5,
                                              'island_handling.mode': 'physical'})


def test_user_class_overlay_applies_and_explicit_wins():
    make_class()
    settings = resolve_settings(overrides={'assembly': {'model_class': 'stiff'}})
    assert settings['support']['spacing_mm'] == 3.5
    assert settings['island_handling']['mode'] == 'physical'
    again = resolve_settings(overrides={'assembly': {'model_class': 'stiff'},
                                        'support': {'spacing_mm': 2.0}})
    assert again['support']['spacing_mm'] == 2.0


def test_unknown_class_lists_known_classes():
    make_class()
    with pytest.raises(VoxelMillError) as info:
        resolve_settings(overrides={'assembly': {'model_class': 'nope'}})
    message = str(info.value)
    assert 'nope' in message and 'mechanical' in message and 'stiff' in message


def test_anatomical_sets_keepout_island_mode():
    assert MODEL_CLASS_OVERLAYS['anatomical']['island_handling.mode'] == 'keepout'
    settings = resolve_settings(overrides={'assembly': {'model_class': 'anatomical'}})
    assert settings['island_handling']['mode'] == 'keepout'
    assert resolve_settings()['island_handling']['mode'] == 'off'
    applied = apply_model_class_overlay(settings)
    assert applied['island_handling.mode'] == 'keepout'


def test_project_embeds_user_class_and_loads_without_store(tmp_path):
    make_class()
    settings = resolve_settings(overrides={'assembly': {'model_class': 'stiff'}})
    path = tmp_path / 'p.voxmil'
    saved = save_project(path, {'settings': settings})
    assert saved['embedded_presets']['model_class'].keys() == {'stiff'}
    builtin = save_project(tmp_path / 'b.voxmil', {'settings': resolve_settings()})
    assert 'embedded_presets' not in builtin

    preset_store.delete('model_class', 'stiff')
    preset_store.clear_project_presets()
    with pytest.raises(VoxelMillError):
        validate_settings(json.loads(json.dumps(settings)))
    state = load_project(path)
    assert validate_settings(state['settings'])['assembly']['model_class'] == 'stiff'
    entry = next(e for e in preset_store.list_presets('model_class') if e.id == 'stiff')
    assert entry.layer == 'project' and entry.read_only
    # Saving again from the loaded project keeps the class embedded.
    again = save_project(tmp_path / 'c.voxmil', state)
    assert again['embedded_presets']['model_class'].keys() == {'stiff'}


def test_cli_model_class_is_validated_at_use(capsys):
    make_class()
    args = build_parser().parse_args(['prepare', 'x.stl', '--model-class', 'stiff'])
    assert args.model_class == 'stiff'
    code, _, err = run(capsys, 'preset', 'list', '--kind', 'model-class')
    assert code == 0


@pytest.mark.parametrize('command', ['prepare', 'slice', 'reslice'])
def test_island_preset_flag_parses(command):
    argv = [command, 'a.stl', '--island-preset', 'keepout', '--output', 'out.goo']
    assert build_parser().parse_args(argv).island_preset == 'keepout'


def test_island_preset_resolves_after_class_before_set():
    base = dict(overrides={'assembly': {'model_class': 'anatomical'}})
    assert resolve_settings(island_preset='physical', **base)['island_handling']['mode'] == 'physical'
    over = resolve_settings(island_preset='physical',
                            overrides={'assembly': {'model_class': 'anatomical'},
                                       'island_handling': {'mode': 'off'}})
    assert over['island_handling']['mode'] == 'off'


KINDS = [('support', 'spacing_mm=3.5', 'spacing_mm', 3.5),
         ('process', 'layer_height_mm=0.05', 'layer_height_mm', 0.05),
         ('island', 'small_max_depth_mm=0.3', 'small_max_depth_mm', 0.3),
         ('model-class', 'support.spacing_mm=3.5', 'support.spacing_mm', 3.5)]


@pytest.mark.parametrize('kind,assignment,key,value', KINDS)
def test_preset_lifecycle(kind, assignment, key, value, capsys, tmp_path):
    store_kind = kind.replace('-', '_')
    code, out, _ = run(capsys, 'preset', 'create', 'mine', '--kind', kind, '--set', assignment,
                       '--name', 'Mine')
    assert code == 0
    created = json.loads(out)
    assert created['layer'] == 'user'

    code, out, _ = run(capsys, 'preset', 'list', '--kind', kind, '--json')
    listed = json.loads(out)
    assert 'mine' in listed['presets']
    row = next(e for e in listed['entries'] if e['id'] == 'mine')
    assert row['layer'] == 'user' and not row['read_only'] and row['name'] == 'Mine'

    code, out, _ = run(capsys, 'preset', 'list', '--kind', kind, '--text')
    assert 'mine' in out and 'LAYER' in out

    code, out, _ = run(capsys, 'preset', 'show', 'mine', '--kind', kind)
    doc = json.loads(out)
    table = doc[{'island': 'island_handling', 'model-class': 'model_class'}.get(kind, kind)]
    table = table['overlay'] if kind == 'model-class' else table
    assert table[key] == value

    assert run(capsys, 'preset', 'duplicate', 'mine', 'copy', '--kind', kind)[0] == 0
    assert run(capsys, 'preset', 'rename', 'copy', 'moved', '--kind', kind)[0] == 0
    ids = preset_store.list_presets(store_kind)
    assert {'mine', 'moved'} <= {e.id for e in ids} and 'copy' not in {e.id for e in ids}

    exported = tmp_path / 'out.json'
    assert run(capsys, 'preset', 'export', 'mine', '--kind', kind, '--output', str(exported))[0] == 0
    assert run(capsys, 'preset', 'import', str(exported), 'imported', '--kind', kind)[0] == 0
    assert preset_store.values(store_kind, 'imported') == preset_store.values(store_kind, 'mine')

    assert run(capsys, 'preset', 'edit', 'mine', '--kind', kind, '--set', assignment)[0] == 0
    assert run(capsys, 'preset', 'delete', 'moved', '--kind', kind)[0] == 0
    assert 'moved' not in {e.id for e in preset_store.list_presets(store_kind)}
    code, _, err = run(capsys, 'preset', 'delete', 'moved', '--kind', kind)
    assert code == 3 and 'preset_not_found' in err


def test_edit_builtin_shadows_and_reset_restores(capsys):
    code, out, _ = run(capsys, 'preset', 'edit', 'heavy', '--set', 'spacing_mm=2.2')
    assert code == 0
    payload = json.loads(out)
    assert payload['copied_from'] == 'builtin' and 'shadows' in payload['note']
    entry = next(e for e in preset_store.list_presets('support') if e.id == 'heavy')
    assert entry.layer == 'user' and entry.shadows
    assert preset_store.values('support', 'heavy')['spacing_mm'] == 2.2
    assert run(capsys, 'preset', 'reset', 'heavy')[0] == 0
    assert preset_store.values('support', 'heavy')['spacing_mm'] == 2.5


def test_delete_refuses_builtin_and_bad_set(capsys):
    code, _, err = run(capsys, 'preset', 'delete', 'light')
    assert code == 3 and 'preset_read_only' in err
    code, _, err = run(capsys, 'preset', 'create', 'bad', '--kind', 'model-class',
                       '--set', 'spacing_mm=3')
    assert code == 3 and 'invalid_option' in err
    code, _, err = run(capsys, 'preset', 'create', 'bad2', '--kind', 'support',
                       '--set', 'spacing_mm=-1')
    assert code == 3


def test_create_from_base_and_from_settings(capsys):
    assert run(capsys, 'preset', 'create', 'based', '--from', 'heavy',
               '--set', 'spacing_mm=2.4')[0] == 0
    values = preset_store.values('support', 'based')
    assert values['spacing_mm'] == 2.4 and values['pillar_diameter_mm'] == 1.3
    assert run(capsys, 'preset', 'create', 'snap', '--from-settings',
               '--set', 'support.spacing_mm=3.1')[0] == 0
    assert preset_store.values('support', 'snap')['spacing_mm'] == 3.1


def test_existing_list_shape_and_save_still_work(capsys, tmp_path):
    code, out, _ = run(capsys, 'preset', 'list')
    assert code == 0 and json.loads(out)['presets'][:3] == ['light', 'medium', 'heavy']
    target = tmp_path / 's.json'
    assert run(capsys, 'preset', 'save', '--output', str(target))[0] == 0
    assert run(capsys, 'preset', 'save', '--kind', 'island', '--output',
               str(tmp_path / 'i.json'))[0] == 0
    assert json.loads((tmp_path / 'i.json').read_text())['island_handling']
