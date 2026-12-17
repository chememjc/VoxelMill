"""Support trees: ids, a graph file, per-tree shells and tree exclusion.

A *tree* is a connected component of the support graph taken **without** the
brace edges (``brace`` and ``brace_foot``). Braces join otherwise independent
routes, so counting them would fuse a whole plate into one component and no
route could be removed on its own. Each brace edge instead records every tree
it touches in ``details['trees']``, and its ``tree_id`` is the lowest of them.

Removing a tree therefore removes its own solids and every brace that touches
it. Braces between two kept trees stay, so the result is a union of closed
solids, never a brace dangling in the air.

The planner does not tag solids with edges, so a solid is assigned to the graph
edge whose axis passes closest to the solid's bounding-box centre. Every solid
the planner emits is a body of revolution about an edge axis (or a sphere at a
node), so that centre lies on the axis. Ties at a node go to a non-brace edge.
A solid farther than ``_REACH`` from every axis is "loose": it belongs to no
tree and is always kept.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np

from .contracts import SupportGraph, VoxelMillError

BRACE_KINDS = ('brace', 'brace_foot')
GRAPH_SCHEMA_VERSION = 1
_REACH_MM = 1.0
_TIE_MM = 1e-6


def _find(parent, item):
    while parent[item] != item:
        parent[item] = parent[parent[item]]
        item = parent[item]
    return item


def assign_trees(graph, force=False):
    """Number the trees of ``graph`` in node order and tag nodes and edges.

    Idempotent: a graph that already carries ids keeps them unless ``force``.
    Returns ``{tree_id: {'nodes': n, 'edges': n, 'feet': [node ids]}}``.
    """
    if not force and any(node.tree_id >= 0 for node in graph.nodes):
        return summarize_trees(graph)
    index = {node.id: i for i, node in enumerate(graph.nodes)}
    parent = list(range(len(graph.nodes)))
    shaft = [edge for edge in graph.edges
             if edge.kind not in BRACE_KINDS and edge.start in index and edge.end in index]
    for edge in shaft:
        parent[_find(parent, index[edge.start])] = _find(parent, index[edge.end])
    has_shaft = {index[name] for edge in shaft for name in (edge.start, edge.end)}
    roots = {}
    for i, node in enumerate(graph.nodes):
        node.tree_id = -1
        if i in has_shaft:
            root = _find(parent, i)
            node.tree_id = roots.setdefault(root, len(roots))
    by_id = {node.id: node for node in graph.nodes}
    # Nodes reached only by braces (a brace foot) are no tree. Group them so a
    # chain of brace edges still reports the trees it ends in.
    loose_parent = {node.id: node.id for node in graph.nodes if node.tree_id < 0}
    braces = [edge for edge in graph.edges if edge.kind in BRACE_KINDS
              and edge.start in by_id and edge.end in by_id]
    for edge in braces:
        if edge.start in loose_parent and edge.end in loose_parent:
            loose_parent[_find(loose_parent, edge.start)] = _find(loose_parent, edge.end)
    reach = {}
    for edge in braces:
        for here, there in ((edge.start, edge.end), (edge.end, edge.start)):
            if here in loose_parent and by_id[there].tree_id >= 0:
                reach.setdefault(_find(loose_parent, here), set()).add(by_id[there].tree_id)
    for edge in graph.edges:
        if edge.kind in BRACE_KINDS:
            continue
        edge.tree_id = by_id[edge.start].tree_id if edge.start in by_id else -1
    for edge in braces:
        found = set()
        for name in (edge.start, edge.end):
            if by_id[name].tree_id >= 0:
                found.add(by_id[name].tree_id)
            else:
                found |= reach.get(_find(loose_parent, name), set())
        edge.tree_id = min(found) if found else -1
        edge.details = {**(edge.details or {}), 'trees': sorted(found)}
    return summarize_trees(graph)


def summarize_trees(graph):
    trees = {}
    for node in graph.nodes:
        if node.tree_id >= 0:
            entry = trees.setdefault(node.tree_id, {'nodes': 0, 'edges': 0, 'feet': []})
            entry['nodes'] += 1
            if node.kind == 'foot':
                entry['feet'].append(node.id)
    for edge in graph.edges:
        if edge.kind not in BRACE_KINDS and edge.tree_id >= 0:
            trees.setdefault(edge.tree_id, {'nodes': 0, 'edges': 0, 'feet': []})['edges'] += 1
    return dict(sorted(trees.items()))


def graph_json(graph, excluded=()):
    """The support graph as a JSON-ready dict: kinds, coordinates, radii, tree ids."""
    trees = assign_trees(graph)
    edges = []
    for edge in graph.edges:
        item = {'start': edge.start, 'end': edge.end, 'kind': edge.kind,
                'radius_mm': edge.radius_mm, 'tree_id': edge.tree_id}
        if edge.kind in BRACE_KINDS:
            item['trees'] = list((edge.details or {}).get('trees', []))
        extra = {k: v for k, v in (edge.details or {}).items() if k != 'trees'}
        if extra:
            item['details'] = extra
        edges.append(item)
    nodes = []
    for node in graph.nodes:
        item = {'id': node.id, 'kind': node.kind, 'position_mm': list(node.position_mm),
                'tree_id': node.tree_id}
        if node.details:
            item['details'] = node.details
        nodes.append(item)
    return {'schema_version': GRAPH_SCHEMA_VERSION,
            'trees': [{'id': key, **value} for key, value in trees.items()],
            'excluded_trees': sorted(excluded),
            'nodes': nodes, 'edges': edges}


def write_graph_json(graph, path, excluded=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(graph_json(graph, excluded), indent=2) + '\n', encoding='utf-8')
    return str(path)


def solid_owners(graph, solids):
    """Per solid: ``('tree', id)``, ``('brace', (ids...))`` or ``('loose', ())``."""
    assign_trees(graph)
    nodes = {node.id: np.asarray(node.position_mm, dtype=float) for node in graph.nodes}
    edges = [edge for edge in graph.edges if edge.start in nodes and edge.end in nodes]
    if not edges or not solids:
        return [('loose', ())] * len(solids)
    a = np.array([nodes[e.start] for e in edges])
    d = np.array([nodes[e.end] for e in edges]) - a
    length2 = np.maximum((d * d).sum(axis=1), 1e-18)
    brace = np.array([e.kind in BRACE_KINDS for e in edges])
    owners = []
    for solid in solids:
        box = np.asarray(solid.bounding_box(), dtype=float).reshape(2, 3)
        centre = box.mean(axis=0)
        t = np.clip(((centre - a) * d).sum(axis=1) / length2, 0.0, 1.0)
        distance = np.linalg.norm(a + d * t[:, None] - centre, axis=1)
        best = distance.min()
        if best > _REACH_MM:
            owners.append(('loose', ()))
            continue
        near = np.flatnonzero(distance <= best + _TIE_MM)
        pick = near[~brace[near]]
        edge = edges[int((pick if len(pick) else near)[0])]
        if edge.kind in BRACE_KINDS:
            owners.append(('brace', tuple((edge.details or {}).get('trees', ()))))
        else:
            owners.append(('tree', edge.tree_id))
    return owners


def check_tree_ids(graph, ids):
    """Reject ids that are not trees of this graph; the message lists the real ones."""
    known = set(assign_trees(graph))
    unknown = sorted(set(ids) - known)
    if unknown:
        raise VoxelMillError(
            'unknown_tree',
            f'--exclude-trees names tree {", ".join(map(str, unknown))}, but this plate has trees '
            f'{", ".join(map(str, sorted(known))) or "(none)"}', {'unknown': unknown, 'trees': sorted(known)})


def exclude_trees(plan, ids):
    """A copy of ``plan`` without the given trees' solids, graph parts and braces.

    Returns ``(plan, summary)``. A brace is dropped when it touches any
    excluded tree. Loose solids are kept.
    """
    ids = set(int(i) for i in ids)
    if not ids:
        return plan, {'excluded_trees': [], 'solids_removed': 0}
    graph = plan.graph
    check_tree_ids(graph, ids)
    owners = solid_owners(graph, plan.solids)

    def dropped(owner):
        kind, value = owner
        return (kind == 'tree' and value in ids) or (kind == 'brace' and bool(ids & set(value)))

    kept = [solid for solid, owner in zip(plan.solids, owners) if not dropped(owner)]
    edges = [e for e in graph.edges
             if not (e.tree_id in ids if e.kind not in BRACE_KINDS
                     else bool(ids & set((e.details or {}).get('trees', ()))))]
    used = {name for e in edges for name in (e.start, e.end)}
    nodes = [n for n in graph.nodes if n.tree_id not in ids and (n.tree_id >= 0 or n.id in used)]
    pruned = SupportGraph(nodes, edges, graph.overrides, graph.diagnostics)
    summary = {'excluded_trees': sorted(ids), 'solids_removed': len(plan.solids) - len(kept),
               'edges_removed': len(graph.edges) - len(edges)}
    return replace(plan, graph=pruned, solids=kept), summary


def batch_boolean_solids(solids, *, settings=None, budget=None, cancel=None, warnings=None):
    """Union ``solids``; None when there are none or the exact union is unavailable.

    A thin wrapper over :func:`geomsafe.safe_union`: a small plate is one
    ``batch_boolean`` call as before, a large one is chunked and isolated in a
    child process, so a manifold3d segfault (3.3.2 faults once a plate holds a
    few hundred separate solids) or an OOM kill returns None instead of
    killing the caller. ``settings`` supplies ``assembly.isolate_booleans``;
    the caller always gets None rather than an exception on failure, and the
    ``exact_union_unavailable`` warning is appended to ``warnings`` when given.
    """
    solids = [solid for solid in solids if solid is not None]
    if not solids:
        return None
    from .geomsafe import safe_union
    outcome = safe_union(solids, settings=settings, union='auto', budget=budget, cancel=cancel)
    if outcome.warning is not None and warnings is not None:
        warnings.append(outcome.warning)
    return outcome.solid


def tree_shells(graph, solids, cancel=None, *, settings=None, budget=None, warnings=None):
    """Return ``({tree_id: Manifold}, braces)`` with each group unioned on its own.

    ``braces`` is the union of every brace solid (or ``None``). Loose solids
    are returned under the key ``-1`` when there are any. Every group gets a
    shell: if its exact union is unavailable (see :func:`batch_boolean_solids`)
    the shell is its solids composed without a boolean, which carries the same
    triangles a shell splitter or a slicer needs.
    """
    owners = solid_owners(graph, solids)
    groups, braces = {}, []
    for solid, (kind, value) in zip(solids, owners):
        if kind == 'brace':
            braces.append(solid)
        else:
            groups.setdefault(value if kind == 'tree' else -1, []).append(solid)

    def shell(group):
        joined = batch_boolean_solids(group, settings=settings, budget=budget, cancel=cancel,
                                      warnings=warnings)
        if joined is None and group:
            import manifold3d as m
            joined = m.Manifold.compose([s for s in group if s is not None])
        return joined

    shells = {}
    for key in sorted(groups):
        if cancel:
            cancel.check()
        shells[key] = shell(groups[key])
    return shells, (shell(braces) if braces else None)
