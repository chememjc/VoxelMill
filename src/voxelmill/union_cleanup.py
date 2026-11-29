"""Post-union cleanup of slivers and folds that only a strict re-import notices (VM-096).

The exact union is valid in float64, but where a brace or tip grazes a surface
it leaves triangles a few nanometres across. The STL stores float32, and the
rounding turns those slivers into zero-area triangles and tiny folds that the
strict importer rejects. Snapping every vertex to float32 *before* the topology
is judged, then collapsing the edges shorter than 10 nm, removes the faces that
would collapse on export while the solid stays closed and manifold.
"""
from __future__ import annotations

import numpy as np

#: Edges shorter than this are collapsed. Far below one voxel and below float32
#: resolution at plate coordinates, so no printed feature can change.
COLLAPSE_MM = 1e-5
_PASSES = 3
_MAX_VOLUME_DRIFT = 1e-6


def _arrays(solid):
    mesh = solid.to_mesh64()
    return (np.asarray(mesh.vert_properties)[:, :3].copy(),
            np.asarray(mesh.tri_verts).astype(np.int64))


def zero_area_after_float32(solid):
    """Triangles that would be zero-area once written as float32 STL."""
    vertices, faces = _arrays(solid)
    t = vertices.astype(np.float32)[faces].astype(np.float64)
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    return int(np.all(cross == 0, axis=1).sum())


def _snap(solid):
    import manifold3d as m
    vertices, faces = _arrays(solid)
    vertices = vertices.astype(np.float32).astype(np.float64)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return m.Manifold(m.Mesh64(np.ascontiguousarray(vertices),
                               np.ascontiguousarray(faces[keep], dtype=np.uint64)))


def clean_union(solid):
    """Return ``(solid, info)``; the input comes back unchanged if cleanup is unsafe."""
    import manifold3d as m
    before = {'triangles': int(solid.num_tri()), 'zero_area': zero_area_after_float32(solid)}
    volume = float(solid.volume())
    current = solid
    for _ in range(_PASSES):
        triangles = current.num_tri()
        try:
            candidate = _snap(current.simplify(COLLAPSE_MM))
        except ValueError:
            break
        if (candidate.status() != m.Error.NoError or candidate.is_empty()
                or abs(candidate.volume() - volume) > _MAX_VOLUME_DRIFT * volume):
            break
        current = candidate
        if current.num_tri() == triangles:
            break
    if current is solid:
        return solid, {'status': 'unchanged', **before}
    after = {'triangles': int(current.num_tri()), 'zero_area': zero_area_after_float32(current)}
    if after['zero_area'] > before['zero_area']:
        return solid, {'status': 'rejected', **before}
    return current, {'status': 'cleaned', 'before': before, 'after': after,
                     'volume_change_mm3': float(current.volume()) - volume}
