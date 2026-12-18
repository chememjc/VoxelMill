"""OBJ and PLY readers: every face form, every PLY encoding, bad files."""
from __future__ import annotations

import struct

import numpy as np
import pytest

from voxelmill.contracts import VoxelMillError
from voxelmill.importers import read_mesh_triangles, read_obj, read_ply
from voxelmill.mesh import inspect_mesh, open_stl

# A unit cube: 8 vertices, 6 quads.
CUBE_VERTS = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
                       [0, 0, 2], [1, 0, 2], [1, 1, 2], [0, 1, 2]], dtype=np.float64)
CUBE_QUADS = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def _fan(faces):
    return [(f[0], f[i], f[i + 1]) for f in faces for i in range(1, len(f) - 1)]


CUBE_TRIS = _fan(CUBE_QUADS)


def _expected():
    return CUBE_VERTS[np.array(CUBE_TRIS)].astype(np.float32)


def _same(a, b):
    assert a.shape == b.shape
    np.testing.assert_allclose(a, b)


# ---- OBJ ---------------------------------------------------------------

def _obj(tmp_path, face_lines, name='m.obj', extra=''):
    lines = ['# a comment', 'mtllib x.mtl', 'o thing', 'vn 0 0 1', 'vt 0 0']
    lines += [f'v {x} {y} {z}' for x, y, z in CUBE_VERTS]
    lines.append(extra)
    lines += face_lines
    path = tmp_path / name
    path.write_text('\n'.join(lines) + '\n')
    return path


@pytest.mark.parametrize('template', ['{a}', '{a}/{a}', '{a}//{a}', '{a}/{a}/{a}'])
def test_obj_face_forms_with_quads_fan_triangulated(tmp_path, template):
    faces = ['f ' + ' '.join(template.format(a=i + 1) for i in quad) for quad in CUBE_QUADS]
    path = _obj(tmp_path, ['g one'] + faces[:3] + ['g two', 's off', 'usemtl m'] + faces[3:])
    _same(read_obj(path), _expected())


def test_obj_negative_indices_are_relative(tmp_path):
    # Faces written right after the 8 vertices: -8 is the first vertex.
    faces = ['f ' + ' '.join(str(i - 8) for i in quad) for quad in CUBE_QUADS]
    _same(read_obj(_obj(tmp_path, faces)), _expected())


def test_obj_polygons_and_mixed_sizes_fan_triangulate(tmp_path):
    path = tmp_path / 'p.obj'
    path.write_text('v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv 0.5 2 0\n'
                    'f 1 2 3 4 5\nf 1 2 3\n')
    tris = read_obj(path)
    assert len(tris) == 3 + 1
    _same(tris[:1], np.array([[[0, 0, 0], [1, 0, 0], [1, 1, 0]]], dtype=np.float32))


def test_obj_opens_through_open_stl_and_is_a_closed_solid(tmp_path):
    path = _obj(tmp_path, ['f ' + ' '.join(str(i + 1) for i in quad) for quad in CUBE_QUADS])
    with open_stl(path) as mesh:
        assert mesh.asset.triangle_count == 12
        assert mesh.asset.source_format == 'obj'
        _same(np.asarray(mesh.triangles), _expected())
        inventory = inspect_mesh(mesh, self_intersections=False)
    assert inventory['boundary_edges'] == 0


@pytest.mark.parametrize('body, message', [
    ('f 1 2 3\n', 'no vertices'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\n', 'no faces'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2\n', 'at least 3'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 9\n', 'outside'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 0 1 2\n', 'index 0'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 x\n', 'bad face index'),
    ('v 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n', 'bad vertex'),
    ('v 0 0 nan\nv 1 0 0\nv 0 1 0\nf 1 2 3\n', 'non-finite'),
    ('v 0 0 0\nv 1 0 0\nv 0 1 0\nf -4 1 2\n', 'outside'),
])
def test_malformed_obj_is_a_mesh_import_error(tmp_path, body, message):
    path = tmp_path / 'bad.obj'
    path.write_text(body)
    with pytest.raises(VoxelMillError, match=message) as caught:
        read_obj(path)
    assert caught.value.code == 'mesh_import'


# ---- PLY ---------------------------------------------------------------

def _ply_header(fmt, vertex_props, face_prop, extra_elements='', faces=6):
    lines = ['ply', f'format {fmt} 1.0', 'comment made by the test', 'obj_info anything',
             'element vertex 8']
    lines += [f'property {t} {n}' for t, n in vertex_props]
    lines += [f'element face {faces}', face_prop]
    if extra_elements:
        lines.append(extra_elements)
    lines.append('end_header')
    return ('\n'.join(lines) + '\n').encode('ascii')


VERTEX_LAYOUTS = [
    [('float', 'x'), ('float', 'y'), ('float', 'z')],
    [('double', 'x'), ('double', 'y'), ('double', 'z')],
    # extra properties of other sizes before, between and after the coordinates
    [('uchar', 'flags'), ('float', 'x'), ('short', 'tag'), ('float', 'y'), ('float32', 'z'),
     ('double', 'q'), ('uint8', 'red'), ('uchar', 'green')],
    [('float64', 'z0'), ('float', 'y'), ('float', 'z'), ('float', 'x')],
]
FACE_TYPES = [('uchar', 'int'), ('uint8', 'uint32'), ('uchar', 'uchar'), ('ushort', 'short'),
              ('int', 'int32'), ('uchar', 'ushort')]


def _vertex_row(props, point, endian):
    out = b''
    for kind, name in props:
        code = {'float': 'f', 'float32': 'f', 'double': 'd', 'float64': 'd', 'uchar': 'B',
                'uint8': 'B', 'short': 'h'}[kind]
        value = {'x': point[0], 'y': point[1], 'z': point[2]}.get(name, 7)
        out += struct.pack(endian + code, value)
    return out


def _ply_bytes(fmt, vertex_props, count_t, item_t, faces, *, extra_face_scalar=False,
               extra_element=False):
    face_prop = f'property list {count_t} {item_t} vertex_indices'
    if extra_face_scalar:
        face_prop += '\nproperty uchar material'
    extra = 'element edge 2\nproperty int vertex1\nproperty int vertex2' if extra_element else ''
    header = _ply_header(fmt, vertex_props, face_prop, extra, len(faces))
    if fmt == 'ascii':
        lines = []
        for point in CUBE_VERTS:
            # float() first: under numpy 2 the repr of a numpy scalar is
            # 'np.float64(0.0)', which is not a PLY number.
            x, y, z = (repr(float(v)) for v in point)
            lines.append(' '.join({'x': x, 'y': y, 'z': z}.get(name, '7')
                                  for _, name in vertex_props))
        for face in faces:
            row = f'{len(face)} ' + ' '.join(map(str, face))
            lines.append(row + (' 3' if extra_face_scalar else ''))
        if extra_element:
            lines += ['0 1', '1 2']
        return header + ('\n'.join(lines) + '\n').encode('ascii')
    endian = '<' if fmt == 'binary_little_endian' else '>'
    code = {'char': 'b', 'uchar': 'B', 'uint8': 'B', 'short': 'h', 'ushort': 'H', 'int': 'i',
            'int32': 'i', 'uint32': 'I'}
    data = b''.join(_vertex_row(vertex_props, point, endian) for point in CUBE_VERTS)
    for face in faces:
        data += struct.pack(endian + code[count_t], len(face))
        data += b''.join(struct.pack(endian + code[item_t], i) for i in face)
        if extra_face_scalar:
            data += struct.pack(endian + 'B', 3)
    if extra_element:
        data += struct.pack(endian + 'iiii', 0, 1, 1, 2)
    return header + data


@pytest.mark.parametrize('fmt', ['ascii', 'binary_little_endian', 'binary_big_endian'])
@pytest.mark.parametrize('layout', range(len(VERTEX_LAYOUTS)))
@pytest.mark.parametrize('types', range(len(FACE_TYPES)))
def test_ply_round_trip_all_encodings(tmp_path, fmt, layout, types):
    count_t, item_t = FACE_TYPES[types]
    path = tmp_path / 'm.ply'
    path.write_bytes(_ply_bytes(fmt, VERTEX_LAYOUTS[layout], count_t, item_t, CUBE_QUADS))
    _same(read_ply(path), _expected())


@pytest.mark.parametrize('fmt', ['ascii', 'binary_little_endian', 'binary_big_endian'])
def test_ply_triangles_extra_face_property_and_trailing_element(tmp_path, fmt):
    path = tmp_path / 'm.ply'
    path.write_bytes(_ply_bytes(fmt, VERTEX_LAYOUTS[2], 'uchar', 'int',
                                [list(t) for t in CUBE_TRIS], extra_face_scalar=True,
                                extra_element=True))
    _same(read_ply(path), _expected())


@pytest.mark.parametrize('fmt', ['ascii', 'binary_little_endian', 'binary_big_endian'])
def test_ply_mixed_polygon_sizes_use_the_slow_path(tmp_path, fmt):
    faces = [CUBE_QUADS[0], list(CUBE_TRIS[2]), CUBE_QUADS[2], CUBE_QUADS[3], CUBE_QUADS[4],
             CUBE_QUADS[5]]
    path = tmp_path / 'm.ply'
    path.write_bytes(_ply_bytes(fmt, VERTEX_LAYOUTS[0], 'uchar', 'int', faces))
    expected = CUBE_VERTS[np.array(_fan(faces))].astype(np.float32)
    _same(read_ply(path), expected)


def test_ply_vertex_index_alias_and_crlf_header(tmp_path):
    data = _ply_bytes('ascii', VERTEX_LAYOUTS[0], 'uchar', 'int', CUBE_QUADS)
    data = data.replace(b'vertex_indices', b'vertex_index').replace(b'\n', b'\r\n', 20)
    path = tmp_path / 'm.ply'
    path.write_bytes(data)
    # The header is CRLF; the ASCII body mixes endings. Both read.
    _same(read_ply(path), _expected())


def test_ply_opens_through_open_stl_even_with_an_stl_suffix(tmp_path):
    data = _ply_bytes('binary_little_endian', VERTEX_LAYOUTS[0], 'uchar', 'int', CUBE_QUADS)
    path = tmp_path / 'm.ply'
    path.write_bytes(data)
    with open_stl(path) as mesh:
        assert mesh.asset.source_format == 'ply' and mesh.asset.triangle_count == 12
    # A project stores the source under an .stl member name; the magic still wins.
    renamed = tmp_path / 'original.stl'
    renamed.write_bytes(data)
    with open_stl(renamed) as mesh:
        assert mesh.asset.source_format == 'ply'
        _same(np.asarray(mesh.triangles), _expected())
    obj = tmp_path / 'embedded.stl'
    obj.write_text('v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n')
    with open_stl(obj) as mesh:
        assert mesh.asset.source_format == 'obj' and mesh.asset.triangle_count == 1
    assert len(read_mesh_triangles(path)) == 12


def _bad(tmp_path, data):
    path = tmp_path / 'bad.ply'
    path.write_bytes(data)
    return path


@pytest.mark.parametrize('fmt', ['ascii', 'binary_little_endian'])
def test_truncated_ply_is_a_mesh_import_error(tmp_path, fmt):
    data = _ply_bytes(fmt, VERTEX_LAYOUTS[0], 'uchar', 'int', CUBE_QUADS)
    for cut in (len(data) - 3, len(data) // 2 + 40):
        with pytest.raises(VoxelMillError) as caught:
            read_ply(_bad(tmp_path, data[:cut]))
        assert caught.value.code == 'mesh_import'


def test_malformed_ply_headers_and_indices(tmp_path):
    good = _ply_bytes('ascii', VERTEX_LAYOUTS[0], 'uchar', 'int', CUBE_QUADS)
    cases = {
        'not a PLY': b'hello\nend_header\n',
        'no end_header': b'ply\nformat ascii 1.0\n',
        'not supported': good.replace(b'format ascii', b'format binary_pdp_endian'),
        'bad property': good.replace(b'property float x', b'property blob x'),
        'lacks x': good.replace(b'property float x', b'property float xx'),
        'outside': good.replace(b'4 0 3 2 1', b'4 0 3 2 99'),
        'malformed': good.replace(b'4 0 3 2 1', b'4 0 3 2'),
        'fewer than 3': good.replace(b'4 0 3 2 1', b'2 0 3'),
        'not numeric': good.replace(b'\n0.0 0.0 0.0\n', b'\nzero 0.0 0.0\n', 1),
    }
    for message, data in cases.items():
        with pytest.raises(VoxelMillError, match=message) as caught:
            read_ply(_bad(tmp_path, data))
        assert caught.value.code == 'mesh_import', message


def test_ply_without_faces_or_vertices(tmp_path):
    header = b'ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nproperty float y\n' \
             b'property float z\nend_header\n0 0 0\n'
    with pytest.raises(VoxelMillError, match='no faces'):
        read_ply(_bad(tmp_path, header))
    only_faces = b'ply\nformat ascii 1.0\nelement face 1\nproperty list uchar int vertex_indices\n' \
                 b'end_header\n3 0 1 2\n'
    with pytest.raises(VoxelMillError, match='no vertex'):
        read_ply(_bad(tmp_path, only_faces))


def test_unreadable_path_is_mesh_io(tmp_path):
    with pytest.raises(VoxelMillError) as caught:
        read_obj(tmp_path / 'missing.obj')
    assert caught.value.code == 'mesh_io'
