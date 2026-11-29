"""Usage analysis = reachability over the dependency graph.

Three families of roots, computed separately so the UI (and the future
cleanup step) can tell *why* an object is kept:

  * ``report`` – visuals, filters (report/page/visual/drillthrough), bookmarks
  * ``rls``    – security roles (row filters and object-level security)
  * ``model``  – relationships that are structurally needed (both ends are
                 used tables, or a bridge between used tables), plus
                 relationships activated by USERELATIONSHIP

An object reached from none of them is *unused*.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..model import graph as g
from ..model.graph import DependencyGraph, Edge
from ..model.semantic import SemanticModel


@dataclass
class UsageInfo:
    node_id: str
    used: bool
    used_by: list[str] = field(default_factory=list)  # report | rls | model
    reason: Optional[Edge] = None  # first edge that reached the node
    direct_dependents: int = 0

    def to_dict(self) -> dict:
        return {
            "used": self.used,
            "used_by": self.used_by,
            "reason": self.reason.to_dict() if self.reason else None,
            "direct_dependents": self.direct_dependents,
        }


@dataclass
class UsageResult:
    usage: dict[str, UsageInfo]
    needed_relationships: set[str]
    alive_tables: set[str]

    def is_used(self, node_id: str) -> bool:
        u = self.usage.get(node_id)
        return bool(u and u.used)


def compute_usage(
    graph: DependencyGraph,
    model: SemanticModel,
    report_roots: list[str],
    rls_roots: list[str],
    include_rls: bool = True,
    keep: Optional[list[str]] = None,
) -> UsageResult:
    roots_report = list(report_roots) + list(keep or [])
    r_report = graph.reachable(roots_report)
    r_rls = graph.reachable(rls_roots) if include_rls else {}

    used_now = set(r_report) | set(r_rls)

    # --- columns the model itself needs while their table / detail data is used
    r_struct: dict[str, Optional[Edge]] = {}
    struct_reason: dict[str, Edge] = {}
    changed = True
    while changed:
        changed = False
        for t in model.tables.values():
            tid = g.table_id(t.name)
            for c in t.columns.values():
                cid = g.column_id(t.name, c.name)
                if cid in used_now:
                    continue
                reason = None
                # key column of a table marked as date table: time intelligence needs it
                if c.is_key and (t.data_category or "").lower() == "time" and tid in used_now:
                    reason = Edge(tid, cid, g.E_DATE_KEY)
                # aggregation column (alternateOf): keep it while the detail it replaces is used
                for e in graph.out_edges(cid):
                    if e.kind == g.E_AGGREGATION and e.target in used_now:
                        reason = Edge(e.target, cid, g.E_AGGREGATION)
                if reason:
                    struct_reason[cid] = reason
                    reached = graph.reachable([cid])
                    r_struct.update({k: v for k, v in reached.items() if k not in r_struct})
                    used_now |= set(reached)
                    changed = True
    for cid, e in struct_reason.items():
        r_struct[cid] = e

    # --- tables kept alive by usage --------------------------------------
    alive = {n for n in used_now if n.startswith(g.TABLE + ":")}
    rel_ends = {}
    for r in model.relationships:
        rel_ends[f"{g.RELATIONSHIP}:{r.name}"] = (g.table_id(r.from_table), g.table_id(r.to_table), r.is_active)

    # bridge tables: an unused table connected to >= 2 alive tables
    changed = True
    while changed:
        changed = False
        for t in [n for n in graph.nodes if n.startswith(g.TABLE + ":") and n not in alive]:
            neighbours = set()
            for a, b, active in rel_ends.values():
                if not active:
                    continue
                if a == t and b in alive:
                    neighbours.add(b)
                elif b == t and a in alive:
                    neighbours.add(a)
            if len(neighbours) >= 2:
                alive.add(t)
                changed = True

    needed_rel = set()
    for rid, (a, b, active) in rel_ends.items():
        if rid in used_now:  # USERELATIONSHIP / variation
            needed_rel.add(rid)
        elif active and a in alive and b in alive:
            needed_rel.add(rid)
    r_model = graph.reachable(sorted(needed_rel))
    for k, v in r_struct.items():
        r_model.setdefault(k, v)
    # bridge tables themselves
    for t in alive:
        r_model.setdefault(t, None)

    usage: dict[str, UsageInfo] = {}
    for nid, node in graph.nodes.items():
        if node.kind in g.REPORT_KINDS:
            continue
        by = []
        reason = None
        if nid in r_report:
            by.append("report")
            reason = r_report[nid]
        if nid in r_rls:
            by.append("rls")
            reason = reason or r_rls[nid]
        if nid in r_model:
            by.append("model")
            reason = reason or r_model[nid]
        usage[nid] = UsageInfo(
            nid,
            used=bool(by),
            used_by=by,
            reason=reason,
            direct_dependents=len([e for e in graph.in_edges(nid) if e.kind != g.E_MEMBER_OF]),
        )

    # Power Query expressions: every loaded table evaluates its M script,
    # whatever its DAX usage, so evaluate them from all tables.
    r_m = graph.reachable([n for n in graph.nodes if n.startswith(g.TABLE + ":")], follow={g.E_M_REF})
    for nid, info in usage.items():
        if nid.startswith(g.EXPRESSION + ":"):
            info.used = nid in r_m
            info.used_by = ["model"] if info.used else []
            info.reason = r_m.get(nid)

    # Loaded tables (and their columns) read by *another* table's M query, directly
    # or through shared queries: the referring query runs at every refresh, so
    # removing them would break it (e.g. the key of a Table.NestedJoin).
    seeds: dict[str, Edge] = {}
    for t in graph.nodes:
        if t.startswith(g.TABLE + ":"):
            for e in graph.out_edges(t):
                if e.kind == g.E_M_REF:
                    seeds.setdefault(e.target, e)
    r_mt = graph.reachable(list(seeds), follow={g.E_M_REF})
    for nid, edge in r_mt.items():
        info = usage.get(nid)
        if info is None or not (nid.startswith(g.TABLE + ":") or nid.startswith(g.COLUMN + ":")):
            continue
        if "model" not in info.used_by:
            info.used_by.append("model")
        if not info.used:
            info.used = True
            info.reason = edge or seeds.get(nid)

    return UsageResult(usage, needed_rel, alive)


def explain(graph: DependencyGraph, usage: UsageResult, node_id: str) -> list[Edge]:
    """Chain of edges from a root down to ``node_id`` (why is it used?)."""
    chain: list[Edge] = []
    seen = set()
    cur = node_id
    while cur and cur not in seen:
        seen.add(cur)
        info = usage.usage.get(cur)
        e = info.reason if info else None
        if e is None:
            break
        chain.append(e)
        cur = e.source
    return list(reversed(chain))
