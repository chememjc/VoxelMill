"""VM-123: the editor carries a project's support store and drops it when stale."""
import numpy as np
import pytest

from voxelmill import geometry
from voxelmill.config import resolve_settings
from voxelmill.gui.document import Document
from voxelmill.mesh import write_stl
from voxelmill.pipeline import prepare
from voxelmill.project import load_project, load_support_store
from voxelmill.reslice import reslice

from tests.test_reslice import block, overrides


@pytest.fixture(scope='module')
def project(tmp_path_factory):
    directory = tmp_path_factory.mktemp('docstore')
    solid = block((4, 4, 1), (-2, -2, 0))
    for index in range(2):
        solid = solid + block((2, 2, 2), (index * 12, 0, 6))
    write_stl(directory / 'model.stl', geometry.manifold_triangles(solid).astype(np.float32))
    path = directory / 'plate.voxmil'
    prepare(directory / 'model.stl', resolve_settings(overrides=overrides(.05)),
            output=directory / 'plate.stl', project=path, allow_unresolved=True)
    assert load_support_store(path) is not None
    return path


def test_unchanged_resave_keeps_the_store_and_reslice_reuses_it(project, tmp_path):
    document = Document.load(project, scratch_dir=tmp_path)
    saved = tmp_path / 'resaved.voxmil'
    document.save(saved)
    original = load_support_store(project)
    kept = load_support_store(saved)
    assert kept is not None
    assert set(kept) == set(original)
    assert all(np.array_equal(kept[key], original[key]) for key in original)
    assert load_project(saved, tmp_path / 'x')['support_graph'] == load_project(
        project, tmp_path / 'y')['support_graph']
    report = reslice(saved, resolve_settings(overrides=overrides(.03)),
                     output=tmp_path / 'out.goo', allow_unresolved=True)
    assert report['reslice']['mode'] == 'stored_supports'
    document.reset_for_new_project()


@pytest.mark.parametrize('edit', [
    lambda d: d.add_contact([0.0, 0.0, 1.0]),
    lambda d: d.set_orientation([0.0, 0.0, 90.0]),
    lambda d: d.set_transform(scale=[1.1, 1.1, 1.1]),
    lambda d: d.set_settings({**d.settings, 'support': {**d.settings['support'], 'pillar_diameter_mm': 1.5}}),
])
def test_support_invalidating_edit_drops_the_store(project, tmp_path, edit):
    document = Document.load(project, scratch_dir=tmp_path)
    assert document.derived.support_store is not None
    edit(document)
    assert document.derived.support_store is None
    saved = tmp_path / 'edited.voxmil'
    document.save(saved)
    assert load_support_store(saved) is None
    assert 'support_store' not in load_project(saved, tmp_path / 'x')
    document.reset_for_new_project()


def test_project_without_a_store_still_saves(project, tmp_path):
    state = load_project(project, tmp_path / 'e')
    from voxelmill.project import save_project
    state.pop('support_store')
    legacy = tmp_path / 'legacy.voxmil'
    save_project(legacy, state, state['source']['extracted_path'])
    document = Document.load(legacy, scratch_dir=tmp_path)
    assert document.derived.support_store is None
    document.save(tmp_path / 'again.voxmil')
    assert load_support_store(tmp_path / 'again.voxmil') is None
    document.reset_for_new_project()
