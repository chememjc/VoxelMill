"""settings_schema.FIELDS is the one declaration of every setting; keep it whole."""
from voxelmill import shellhelp
from voxelmill.cli import build_parser
from voxelmill.config import DEFAULTS
from voxelmill.settings_schema import FIELDS, check_field


def _leaves():
    for section, table in DEFAULTS.items():
        if isinstance(table, dict):
            for key in table:
                yield f'{section}.{key}'


def test_every_default_has_exactly_one_declaration():
    assert set(FIELDS) == set(_leaves())


def test_every_default_satisfies_its_own_declaration():
    for path, field in FIELDS.items():
        section, key = path.split('.', 1)
        check_field(path, DEFAULTS[section][key], field)


def test_editor_ranges_stay_inside_what_validation_accepts():
    """A slider that offers a value the validator rejects is a trap."""
    for path, field in FIELDS.items():
        if field.range is None or field.kind not in ('number', 'int'):
            continue
        low, high = field.range
        assert low > field.minimum if field.positive else low >= field.minimum, (path, field.range, field.minimum)
        if field.maximum is not None:
            assert high <= field.maximum, (path, field.range, field.maximum)
        if field.below is not None:
            assert high < field.below, (path, field.range, field.below)


def test_every_declared_flag_exists_on_the_command_line():
    flags = {flag for command in shellhelp._subparsers(build_parser()).values()
             for flag, _ in shellhelp._options(command)}
    for path, field in FIELDS.items():
        if field.flag:
            assert field.flag in flags, (path, field.flag)


def test_every_field_is_explained():
    assert [path for path, field in FIELDS.items() if not field.help] == []


def test_every_dedicated_flag_sets_its_own_setting():
    from voxelmill.cli import _overrides
    parser = build_parser()
    for path, field in FIELDS.items():
        if not field.flag:
            continue
        section, key = path.split('.', 1)
        if field.kind == 'bool':
            argv, expected = [field.flag], True
        elif field.kind == 'choice':
            argv, expected = [field.flag, str(field.choices[-1])], field.choices[-1]
        elif field.kind == 'optional_text':
            argv, expected = [field.flag, '/tmp/somewhere'], '/tmp/somewhere'
        elif field.kind == 'int':
            argv, expected = [field.flag, '3'], 3
        else:
            argv, expected = [field.flag, '1.5'], 1.5
        args = parser.parse_args(['prepare', 'part.stl', *argv])
        assert _overrides(args)[section][key] == expected, (path, argv)


def test_new_sections_and_choices_are_declared_with_the_validators_choices():
    assert DEFAULTS['assembly']['model_class'] == 'mechanical'
    assert FIELDS['assembly.model_class'].choices == ('mechanical', 'anatomical')
    assert FIELDS['support.model_anchor_policy'].choices == ('allow', 'last_resort', 'forbid')
    assert FIELDS['validation.profile'].choices == ('strict', 'display_model')
    assert FIELDS['printer.goo_reader_header_mirror'].choices == ('auto', 'ignore', 'apply')


def test_dropdown_fields_have_gui_choices():
    from voxelmill.gui import editors
    for path in ('support.model_anchor_policy', 'support.island_policy_in_blocked',
                 'printer.goo_reader_header_mirror', 'printer.goo_motion_mode',
                 'printer.transition_curve', 'process.transition_curve'):
        section, key = path.split('.')
        assert tuple(editors.ENUMS[(section, key)]) == FIELDS[path].choices
    assert 'model_anchor_policy' in editors.ANCHOR_LABELS


def test_route_and_island_bounds_are_enforced():
    import copy
    import pytest
    from voxelmill.config import validate_settings
    from voxelmill.contracts import VoxelMillError
    for path, bad in (('support.max_route_bends', 0), ('support.max_route_bends', 9),
                      ('support.max_route_length_factor', 0.5), ('support.route_grid_mm', 0.05),
                      ('support.min_route_angle_deg', 10.0), ('support.min_route_angle_deg', 95.0),
                      ('support.island_min_area_mm2', -1.0), ('support.max_contacts_per_trunk', 0),
                      ('process.lift_above_raft_mm', -1.0), ('validation.min_support_coverage', 2.0),
                      ('validation.max_unroutable', -2), ('support.model_anchor_policy', 'never')):
        settings = copy.deepcopy(DEFAULTS)
        section, key = path.split('.')
        settings[section][key] = bad
        with pytest.raises(VoxelMillError):
            validate_settings(settings)
    settings = copy.deepcopy(DEFAULTS)
    settings['support']['min_route_angle_deg'] = 30.0
    settings['process']['lift_above_raft_mm'] = 2.5
    validate_settings(settings)


def test_archives_without_the_062_keys_load_with_their_defaults():
    import copy
    from voxelmill.config import fill_legacy_settings, validate_settings
    old = copy.deepcopy(DEFAULTS)
    del old['validation']
    del old['assembly']['model_class']
    del old['printer']['goo_reader_header_mirror']
    del old['process']['lift_above_raft_mm']
    del old['printer']['goo_motion_mode'], old['printer']['transition_curve']
    del old['process']['transition_curve']
    for key in ('model_anchor_policy', 'join_trunks', 'raft_autofit', 'route_node_budget',
                'island_until_converged'):
        del old['support'][key]
    assert validate_settings(fill_legacy_settings(old)) == DEFAULTS


def test_exact_union_max_faces_is_declared_validated_and_defaults_to_auto():
    import copy
    import pytest
    from voxelmill.config import fill_legacy_settings, validate_settings
    from voxelmill.contracts import VoxelMillError
    assert DEFAULTS['assembly']['exact_union_max_faces'] == 'auto'
    assert FIELDS['assembly.exact_union_max_faces'].tier == 'advanced'
    assert not FIELDS['assembly.exact_union_max_faces'].flag
    settings = copy.deepcopy(DEFAULTS)
    settings['assembly']['exact_union_max_faces'] = 8_000_000
    validate_settings(settings)
    for good in (0, 'auto'):
        settings['assembly']['exact_union_max_faces'] = good
        validate_settings(settings)
    for bad in (-1, 1.5, '8000000', True, 'Auto', None, 1_000_000_001):
        settings['assembly']['exact_union_max_faces'] = bad
        with pytest.raises(VoxelMillError):
            validate_settings(settings)
    # Settings tables store full values, so an absent key can only come from a
    # release that never capped the union: it keeps meaning "no limit", and a
    # stored 0 is kept as 0 rather than being read as the new auto default.
    old = copy.deepcopy(DEFAULTS)
    del old['assembly']['exact_union_max_faces']
    filled = validate_settings(fill_legacy_settings(old))
    assert filled['assembly']['exact_union_max_faces'] == 0
    stored = copy.deepcopy(DEFAULTS)
    stored['assembly']['exact_union_max_faces'] = 0
    assert validate_settings(fill_legacy_settings(stored))['assembly']['exact_union_max_faces'] == 0


def test_anatomical_overlay_does_not_set_exact_union_max_faces():
    from voxelmill.config import MODEL_CLASS_OVERLAYS
    for overlay in MODEL_CLASS_OVERLAYS.values():
        assert 'exact_union_max_faces' not in overlay.get('assembly', {})
