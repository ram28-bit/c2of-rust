"""Dependency graph, SCC condensation and deterministic leaves-first schedule."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, List

import networkx as nx

from .c_parser import CProject
from .models import TranslationUnitGroup


@dataclass
class DependencyGraph:
    graph: nx.DiGraph                         # edge u -> v : u depends on v
    groups: Dict[str, TranslationUnitGroup]
    unit_to_group: Dict[str, str]
    schedule: List[TranslationUnitGroup]      # leaves first

    def group_of(self, unit_id: str) -> TranslationUnitGroup:
        return self.groups[self.unit_to_group[unit_id]]

    def direct_deps(self, unit_id: str) -> List[str]:
        return sorted(self.graph.successors(unit_id))

    def group_deps(self, group_id: str) -> List[str]:
        """Direct dependency unit ids of a group, excluding its own members."""
        g = self.groups[group_id]
        members = set(g.unit_ids)
        out = set()
        for u in g.unit_ids:
            out.update(v for v in self.graph.successors(u) if v not in members)
        return sorted(out)


def build_dependency_graph(project: CProject) -> DependencyGraph:
    G = nx.DiGraph()
    for uid in project.units:
        G.add_node(uid)
    for uid, deps in project.deps.items():
        for d in deps:
            if d != uid:
                G.add_edge(uid, d)

    order_key = {uid: (u.file_path, u.start_line) for uid, u in project.units.items()}
    sccs = [sorted(c, key=lambda x: order_key[x]) for c in nx.strongly_connected_components(G)]
    sccs.sort(key=lambda c: order_key[c[0]])

    groups: Dict[str, TranslationUnitGroup] = {}
    unit_to_group: Dict[str, str] = {}
    for comp in sccs:
        gid = comp[0] if len(comp) == 1 else "scc:" + "+".join(comp)
        groups[gid] = TranslationUnitGroup(gid, comp)
        for u in comp:
            unit_to_group[u] = gid

    C = nx.DiGraph()
    C.add_nodes_from(groups)
    for u, v in G.edges():
        gu, gv = unit_to_group[u], unit_to_group[v]
        if gu != gv:
            C.add_edge(gu, gv)
    assert nx.is_directed_acyclic_graph(C)

    depth: Dict[str, int] = {}
    # reverse topological order = dependencies before dependents
    for gid in reversed(list(nx.topological_sort(C))):
        succ = list(C.successors(gid))
        depth[gid] = 0 if not succ else 1 + max(depth[s] for s in succ)
    for gid, g in groups.items():
        g.topo_depth = depth[gid]
        for u in g.unit_ids:
            project.units[u].topo_depth = depth[gid]

    schedule = sorted(groups.values(), key=lambda g: (g.topo_depth, order_key[g.unit_ids[0]], g.group_id))
    return DependencyGraph(G, groups, unit_to_group, schedule)
