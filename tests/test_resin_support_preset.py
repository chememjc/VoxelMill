"""A resin profile names its support preset; CHITUBOX Light bracing density.

The Sunlu ABS-like resin selects ``chitubox-mars5`` on the Mars 5 Ultra, so
choosing that resin gives the Light-matched supports with no preset flag. An
explicit preset replaces it and an explicit ``--set`` beats both.
"""
import json
from pathlib import Path

import manifold3d as m
import numpy as np
import pytest

from voxelmill import profiles as library
from voxelmill.cli import main
from voxelmill.config import DEFAULTS, resolve_settings
from voxelmill.contracts import VoxelMillError
from voxelmill.presets import apply_preset, load_preset

ROOT = Path(__file__).resolve().parents[1]
PRINTER = ROOT / 'profiles/mars5-ultra.ptr'
RESIN = ROOT / 'profiles/sunlu-abs-like-gray.res'

#: CHITUBOX Light on a 20 mm cube lifted 25 mm (reports/beta/chitubox-light.md,
#: 2026-11-29): 31 pillars of 24.3 mm, 4.55 cross joints each, 1.89 per 10 mm.
LIGHT_JOINTS_PER_PILLAR_PER_10MM = 1.89


def _resin(tmp_path, process_table):
    path = tmp_path / 'named.res'
    path.write_text(
        'schema_version = 1\n'
        '[resin]\nid = "named"\nname = "Named"\n'
        f'{process_table}'
        '[processes.mars5-ultra.process]\nnormal_exposure_s = 3.5\n'
        '[processes.mars5-ultra.support]\nspacing_mm = 3.0\n')
    return path


def test_both_resin_copies_name_the_light_matched_preset():
    builtin = library.builtin_directory() / 'sunlu-abs-like-gray.res'
    assert builtin.read_text() == RESIN.read_text()
    assert 'support_preset = "chitubox-mars5"' in RESIN.read_text()


def test_the_resin_applies_its_preset_after_its_own_support_table():
    settings = resolve_settings(PRINTER, RESIN)
    expected = apply_preset(resolve_settings(PRINTER, RESIN, support_preset='medium'), 'chitubox-mars5')
    preset = load_preset('chitubox-mars5')['support']
    for key, value in preset.items():
        assert settings['support'][key] == value, key
    # The preset sits in the preset slot: what it does not set comes from the resin.
    assert settings['support']['spacing_mm'] == 3.0
    assert settings['support']['raft_expansion_mm'] == 2.0
    assert settings['support']['brace_spacing_mm'] == 7.0
    assert settings['support']['brace_min_height_mm'] == 6.0
    assert settings['support']['brace_diameter_mm'] == 0.8
    assert settings['support']['base_type'] == 'skate'
    assert 'support_preset' not in settings['support']
    assert set(expected['support']) == set(settings['support'])


def test_an_explicit_preset_replaces_the_resin_preset():
    settings = resolve_settings(PRINTER, RESIN, support_preset='medium')
    assert settings['support']['brace_spacing_mm'] == DEFAULTS['support']['brace_spacing_mm']
    assert settings['support']['brace_min_height_mm'] == DEFAULTS['support']['brace_min_height_mm']
    assert settings['support']['base_type'] == DEFAULTS['support']['base_type']
    # A partial preset is not stacked on the resin's: the resin's preset is not applied at all.
    light = resolve_settings(PRINTER, RESIN, support_preset='light')
    assert light['support']['pillar_diameter_mm'] == 0.7
    assert light['support']['brace_spacing_mm'] == DEFAULTS['support']['brace_spacing_mm']
    assert light['support']['base_type'] == DEFAULTS['support']['base_type']


def test_explicit_settings_beat_the_resin_preset_and_the_class_overlay_still_applies():
    settings = resolve_settings(PRINTER, RESIN, {'support': {'brace_spacing_mm': 7.0}})
    assert settings['support']['brace_spacing_mm'] == 7.0
    assert settings['support']['base_type'] == 'skate'
    anatomical = resolve_settings(PRINTER, RESIN, {'assembly': {'model_class': 'anatomical'}})
    assert anatomical['support']['model_anchor_policy'] == 'last_resort'
    assert anatomical['support']['brace_spacing_mm'] == 7.0


def test_the_cli_applies_the_resin_preset_unless_a_preset_flag_is_given(capsys):
    def resolved(*extra):
        assert main(['profile', '--printer', str(PRINTER), '--resin', str(RESIN), *extra]) == 0
        return json.loads(capsys.readouterr().out)['settings']['support']
    assert resolved()['brace_spacing_mm'] == 7.0
    assert resolved('--support-preset', 'medium')['brace_spacing_mm'] == 5.0
    assert resolved('--set', 'support.brace_spacing_mm=6')['brace_spacing_mm'] == 6.0


def test_a_resin_may_name_one_of_its_embedded_presets(tmp_path):
    resin = _resin(tmp_path, '[processes.mars5-ultra]\nsupport_preset = "house"\n'
                             '[processes.mars5-ultra.support_presets.house]\nbrace_spacing_mm = 4.5\n')
    assert resolve_settings(PRINTER, resin)['support']['brace_spacing_mm'] == 4.5
    assert resolve_settings(PRINTER, resin, support_preset='heavy')['support']['brace_spacing_mm'] == 5.0


@pytest.mark.parametrize('value', ['"no-such-preset"', '""', '3', '"presets/custom.json"'])
def test_a_resin_preset_name_must_be_a_builtin_or_embedded_name(tmp_path, value):
    resin = _resin(tmp_path, f'[processes.mars5-ultra]\nsupport_preset = {value}\n')
    with pytest.raises(VoxelMillError):
        resolve_settings(PRINTER, resin)


def test_bind_keeps_the_resin_preset(tmp_path):
    output = tmp_path / 'bound.res'
    library.bind_resin_process(RESIN, output, target_printer='mars5-clone')
    document = library.resin_document(output)
    assert document['processes']['mars5-clone']['support_preset'] == 'chitubox-mars5'
    assert document['processes']['mars5-ultra'] == library.resin_document(RESIN)['processes']['mars5-ultra']


def test_the_gui_profile_dialog_applies_the_resin_preset(tmp_path, monkeypatch):
    pytest.importorskip('PySide6')
    from PySide6 import QtWidgets
    from voxelmill.gui.document import Document
    from voxelmill.gui.profiles import ProfileLibraryDialog
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    top = tmp_path / 'library'
    top.mkdir()
    monkeypatch.setenv(library.PATH_VARIABLE, str(top))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    dialog = ProfileLibraryDialog(Document())
    dialog.printer.setCurrentIndex(dialog.printer.findData(str(library.resolve_profile_path('mars5-ultra', 'printer'))))
    dialog.resin.setCurrentIndex(dialog.resin.findData(str(library.resolve_profile_path('sunlu-abs-like-gray', 'resin'))))
    applied = dialog.apply_selection()
    dialog.close()
    assert applied['support']['brace_spacing_mm'] == 7.0
    assert applied['support']['base_type'] == 'skate'


def _raised_slab_plan(settings, size_mm=12.0, lift_mm=25.0):
    from voxelmill.geometry import manifold_triangles
    from voxelmill.supports import plan_supports
    solid = m.Manifold.cube((size_mm, size_mm, 4), True).translate((0, 0, lift_mm + 2))
    triangles = manifold_triangles(solid).astype(np.float32)
    flat = triangles.reshape(-1, 3)
    plan, _raft = plan_supports(triangles, np.stack((flat.min(axis=0), flat.max(axis=0))), settings)
    return plan


def test_tall_pillars_get_at_least_the_light_cross_density():
    """Measured Light: 1.89 cross joints per pillar per 10 mm on 24 mm pillars.

    Branching merges contacts into their neighbours' pillars, so the number
    of feet is not the measure; the density per pillar length is. The old
    chitubox-mars5 spacing (15 mm) gave 0.86, and the alternating pattern with
    branching on gave 1.0.
    """
    settings = resolve_settings(PRINTER, RESIN, {'resources': {'workers': 2}})
    assert settings['support']['branch_to_neighbours'] is True
    plan = _raised_slab_plan(settings, size_mm=20.0)
    nodes = {node.id: node for node in plan.graph.nodes}
    shafts = [edge for edge in plan.graph.edges if edge.kind == 'vertical']
    feet = [node for node in nodes.values() if node.kind == 'foot' and abs(node.position_mm[2]) < 1e-9]
    assert len(feet) >= 5
    length = sum(abs(nodes[e.end].position_mm[2] - nodes[e.start].position_mm[2]) for e in shafts)
    assert length / len(feet) > 20.0
    joints = {name for edge in shafts for name in (edge.start, edge.end)
              if nodes[name].kind == 'brace_junction'}
    assert 10 * len(joints) / length >= LIGHT_JOINTS_PER_PILLAR_PER_10MM
    # No cross lands below 1 mm, and most pillars carry at least two crosses.
    braced = {}
    for edge in shafts:
        for name in (edge.start, edge.end):
            if nodes[name].kind == 'brace_junction':
                braced.setdefault(tuple(np.round(nodes[edge.start].position_mm[:2], 4)), set()).add(name)
    assert sum(len(v) >= 2 for v in braced.values()) >= 0.8 * len(feet)
    assert min(nodes[name].position_mm[2] for name in joints) >= 1.0
    # Branching is present: contacts hang from neighbouring pillars.
    branched = [edge for edge in plan.graph.edges if edge.kind == 'branched']
    assert len(branched) >= len(feet)
    depth = [nodes['contact' + node.id[len('trunk_joint'):]].position_mm[2] - node.position_mm[2]
             for node in nodes.values()
             if node.id.startswith('trunk_joint')
             and (node.details or {}).get('routing_level') == 'neighbour_branch']
    assert len(depth) >= len(feet)
    # Light joins the neighbour about 6.2 mm under the contact; the 2 mm post gave 7.8 mm.
    assert float(np.median(depth)) <= 7.0


@pytest.mark.parametrize('lift_mm, minimum_share', [(10.0, 0.7), (25.0, 0.9)])
def test_branched_pillars_are_braced_at_a_low_lift(lift_mm, minimum_share):
    """With branching on, a pillar split at a branch joint is still one pillar.

    At a 10 mm lift the pillars are 8 mm tall and every one is split by the
    joint of a neighbour's branch. Measured from the lower half alone, no
    pillar was tall enough for a brace, and a brace beside the pillar's own
    branch link counted as a collision: 0 braces on the cube (66 without
    branching). Light braces pillars taller than 3 mm.
    """
    settings = resolve_settings(PRINTER, RESIN, {'resources': {'workers': 2}})
    plan = _raised_slab_plan(settings, size_mm=20.0, lift_mm=lift_mm)
    graph = plan.graph
    parent = {node.id: node.id for node in graph.nodes}

    def find(name):
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for edge in graph.edges:
        if edge.kind not in ('brace', 'brace_foot', 'tip'):
            parent[find(edge.start)] = find(edge.end)
    pillars = {find(node.id) for node in graph.nodes
               if node.kind == 'foot' and abs(node.position_mm[2]) < 1e-9}
    braced = {find(name) for edge in graph.edges if edge.kind == 'brace'
              for name in (edge.start, edge.end)} & pillars
    assert len(pillars) >= 5
    assert len(braced) >= minimum_share * len(pillars)
    braces = sum(edge.kind == 'brace' for edge in graph.edges)
    assert braces >= len(pillars) // 2
