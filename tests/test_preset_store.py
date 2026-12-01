import json

import pytest

from voxelmill import preset_store as store
from voxelmill import presets
from voxelmill.contracts import VoxelMillError


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    monkeypatch.delenv('VOXELMILL_PROFILE_PATH', raising=False)
    store.clear_project_presets()
    yield tmp_path
    store.clear_project_presets()


def code(fn, *a, **k):
    with pytest.raises(VoxelMillError) as info:
        fn(*a, **k)
    return info.value.code


def test_builtin_listing():
    assert [e.id for e in store.list_presets('support')][:4] == ['light', 'medium', 'heavy', 'chitubox-mars5']
    assert [e.id for e in store.list_presets('island')] == ['off', 'physical', 'keepout', 'ct-anatomical']
    assert store.list_model_classes()[:2] == ('mechanical', 'anatomical')
    assert all(e.read_only and e.layer == 'builtin' for e in store.list_presets('process'))
    assert store.user_dir('island').parts[-2:] == ('presets', 'island')


def test_island_builtins_load():
    for name in presets.list_island_presets():
        doc = presets.load_island_preset(name)
        assert 'island_handling' in doc
    assert presets.load_island_preset('keepout')['island_handling']['mode'] == 'keepout'
    out = presets.apply_island_preset(presets.DEFAULTS, 'physical')
    assert out['island_handling']['mode'] == 'physical'


def test_model_class_builtins():
    assert store.model_class_overlay('mechanical') == {}
    assert store.model_class_overlay('anatomical')['support.join_trunks'] is True
    assert store.model_class_overlay('nope') is None


def test_create_shadow_reset():
    store.create('support', 'mine', {'spacing_mm': 5.0}, name='Mine', notes=['x'])
    entry = [e for e in store.list_presets('support') if e.id == 'mine'][0]
    assert entry.layer == 'user' and not entry.read_only and entry.notes == ('x',)
    assert code(store.create, 'support', 'mine', {}) == 'preset_exists'
    store.create('support', 'mine', {'spacing_mm': 6.0}, overwrite=True)
    assert store.values('support', 'mine') == {'spacing_mm': 6.0}
    assert 'mine' in presets.list_presets()
    # edit a built-in -> shadowing user copy
    store.update('support', 'light', {'spacing_mm': 4.5})
    light = [e for e in store.list_presets('support') if e.id == 'light'][0]
    assert light.layer == 'user' and light.shadows
    assert presets.load_preset('light')['support']['spacing_mm'] == 4.5
    assert presets.load_preset('LIGHT')['support']['pillar_diameter_mm'] == 0.7
    both = [e for e in store.list_presets('support', all_layers=True) if e.id == 'light']
    assert [e.layer for e in both] == ['user', 'builtin'] and both[1].shadowed
    assert store.reset('support', 'light') is True
    assert presets.load_preset('light')['support']['spacing_mm'] == 4.0
    assert store.reset('support', 'light') is False
    assert code(store.reset, 'support', 'mine') == 'preset_not_found'


def test_process_fine_copy_not_overridden():
    store.update('process', 'fine', {'layer_height_mm': 0.07})
    out = presets.apply_process_preset(presets.DEFAULTS, 'fine')
    assert out['process']['layer_height_mm'] == 0.07


def test_rename_duplicate_delete_rules():
    store.create('process', 'a', {'layer_height_mm': 0.05})
    store.duplicate('process', 'a', 'b')
    assert code(store.duplicate, 'process', 'a', 'b') == 'preset_exists'
    store.duplicate('process', 'fast', 'fast2')
    assert store.values('process', 'fast2')['layer_height_mm'] == 0.1
    assert code(store.rename, 'process', 'a', 'b') == 'preset_exists'
    store.rename('process', 'a', 'c')
    assert code(store.load, 'process', 'a') == 'preset_not_found'
    assert store.load('process', 'c')['name'] == 'c'
    assert code(store.rename, 'process', 'fast', 'zz') == 'preset_read_only'
    assert code(store.delete, 'process', 'fast') == 'preset_read_only'
    assert code(store.delete, 'process', 'ghost') == 'preset_not_found'
    store.delete('process', 'c')
    assert code(store.load, 'process', 'c') == 'preset_not_found'
    assert code(store.create, 'process', 'Bad Id', {}) == 'invalid_preset'


def test_whitelist_rejection():
    assert code(store.create, 'support', 'x', {'bogus': 1}) == 'invalid_preset'
    assert code(store.create, 'support', 'x', {'spacing_mm': -1}) == 'invalid_preset'
    assert code(store.create, 'island', 'x', {'bogus': 1}) == 'invalid_preset'
    for key in ('printer.layer_height_range_mm', 'resin.name', 'resources.threads',
                'assembly.model_class', 'nope.key'):
        assert code(store.create, 'model_class', 'x', {key: 1}) == 'invalid_preset'
    assert code(store.create, 'model_class', 'x', {'support.join_trunks': 'yes'}) == 'invalid_preset'
    store.create('model_class', 'x', {'support.join_trunks': True})
    assert store.model_class_overlay('x') == {'support.join_trunks': True}
    assert 'x' in store.list_model_classes()
    assert not list((store.user_dir('support')).glob('*')) if store.user_dir('support').exists() else True


def test_import_export(tmp_path):
    out = tmp_path / 'out' / 'e.json'
    store.export('support', 'heavy', out)
    imported = store.import_file('support', out, id='heavy2')
    assert imported['support']['spacing_mm'] == 2.5
    store.import_file('support', out)  # stem 'e'
    assert 'e' in presets.list_presets()
    assert code(store.import_file, 'support', out, id='heavy2') == 'preset_exists'
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'schema_version': 1, 'name': 'b', 'support': {'zzz': 1}}))
    assert code(store.import_file, 'support', bad) == 'invalid_preset'


def test_profile_path_layer_and_project(tmp_path, monkeypatch):
    lib = tmp_path / 'lib'
    d = lib / 'presets' / 'support'
    d.mkdir(parents=True)
    (d / 'light.json').write_text(json.dumps(
        {'schema_version': 1, 'name': 'L', 'support': {'spacing_mm': 3.3}}))
    (d / 'broken.json').write_text('{')
    monkeypatch.setenv('VOXELMILL_PROFILE_PATH', str(lib))
    store.create('support', 'light', {'spacing_mm': 9.0})
    assert store.values('support', 'light') == {'spacing_mm': 3.3}
    entries = {e.id: e for e in store.list_presets('support')}
    assert entries['light'].read_only and entries['light'].shadows
    assert entries['broken'].error
    assert code(store.update, 'support', 'light', {'spacing_mm': 2.0}) == 'preset_read_only'
    assert code(store.load, 'support', 'broken') == 'invalid_preset'

    store.register_project_presets('island', {'proj': {
        'schema_version': 1, 'name': 'P', 'island_handling': {'mode': 'off'}}})
    e = [e for e in store.list_presets('island') if e.id == 'proj'][0]
    assert e.layer == 'project' and e.read_only
    assert code(store.delete, 'island', 'proj') == 'preset_read_only'
    store.update('island', 'proj', {'mode': 'physical'})  # user copy shadows project
    assert store.values('island', 'proj')['mode'] == 'physical'
    store.clear_project_presets('island')
    assert code(store.register_project_presets, 'island',
                {'p': {'schema_version': 1, 'name': 'n', 'island_handling': {'x': 1}}}) == 'invalid_preset'


def test_load_preset_path_and_name(tmp_path):
    path = tmp_path / 'p.json'
    presets.save_preset(path, 'zzz', {'spacing_mm': 3.5})
    assert presets.load_preset(str(path))['name'] == 'zzz'
    assert presets.load_preset(path)['support']['spacing_mm'] == 3.5
    assert code(presets.load_preset, 'no-such-name') == 'invalid_preset'
    store.create('support', 'custom', {'spacing_mm': 3.1})
    assert presets.apply_preset(presets.DEFAULTS, 'custom')['support']['spacing_mm'] == 3.1
