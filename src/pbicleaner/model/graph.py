"""Typed dependency graph.

Nodes are identified by a stable, human-readable id:

    table:Sales                     column:Sales[Amount]
    measure:Sales[Total Sales]      hierarchy:Date[Calendar]
    calcitem:Time Calc[YTD]         relationship:<name>
    role:Manager                    expression:Server   (M query / parameter)
    function:MyUdf                  page:<pageId>
    visual:<pageId>/<visualId>      filter:report/<n> | filter:page/<p>/<n> ...
    bookmark:<id>

An edge ``A -> B`` always means **A depends on / uses B**. Usage analysis is
therefore a reachability problem from *root* nodes (visuals, filters,
bookmarks, RLS roles ...).
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

# Node kinds
TABLE = "table"
COLUMN = "column"
MEASURE = "measure"
HIERARCHY = "hierarchy"
CALC_ITEM = "calcitem"
RELATIONSHIP = "relationship"
ROLE = "role"
EXPRESSION = "expression"
FUNCTION = "function"
PAGE = "page"
VISUAL = "visual"
FILTER = "filter"
BOOKMARK = "bookmark"

MODEL_KINDS = {TABLE, COLUMN, MEASURE, HIERARCHY, CALC_ITEM, RELATIONSHIP, ROLE, EXPRESSION, FUNCTION}
REPORT_KINDS = {PAGE, VISUAL, FILTER, BOOKMARK}

# Edge kinds
E_DAX = "dax"  # DAX expression reference
E_VISUAL_FIELD = "visual_field"
E_FILTER = "filter"
E_BOOKMARK = "bookmark"
E_SORT_BY = "sort_by"
E_HIERARCHY_LEVEL = "hierarchy_level"
E_RELATIONSHIP_KEY = "relationship_key"
E_RLS = "rls"
E_MEMBER_OF = "member_of"  # column/measure -> its table
E_CALC_GROUP = "calc_group"  # calc group column -> calc items
E_VARIATION = "variation"  # column -> auto date/time hierarchy / relationship
E_GROUP_BY = "group_by"
E_M_REF = "m_ref"  # table partition / expression -> M expression
E_USERELATIONSHIP = "userelationship"  # also CROSSFILTER
E_AGGREGATION = "aggregation"  # aggregation column (alternateOf) -> base column / table
E_DATE_KEY = "date_table_key"  # marked date table -> its key column (usage only)
E_CONTAINS = "contains"  # page -> visual (report structure, not usage)


def column_id(table: str, column: str) -> str:
    return f"{COLUMN}:{table}[{column}]"


def measure_id(table: str, measure: str) -> str:
    return f"{MEASURE}:{table}[{measure}]"


def table_id(table: str) -> str:
    return f"{TABLE}:{table}"


def hierarchy_id(table: str, name: str) -> str:
    return f"{HIERARCHY}:{table}[{name}]"


def calcitem_id(table: str, name: str) -> str:
    return f"{CALC_ITEM}:{table}[{name}]"


@dataclass
class Node:
    id: str
    kind: str
    name: str
    table: Optional[str] = None
    attrs: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {"id": self.id, "kind": self.kind, "name": self.name}
        if self.table is not None:
            d["table"] = self.table
        if self.attrs:
            d["attrs"] = self.attrs
        return d


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    kind: str
    detail: Optional[str] = None

    def to_dict(self) -> dict:
        d = {"source": self.source, "target": self.target, "kind": self.kind}
        if self.detail:
            d["detail"] = self.detail
        return d


class DependencyGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self._out: dict[str, list[Edge]] = defaultdict(list)
        self._in: dict[str, list[Edge]] = defaultdict(list)
        self._edge_set: set[tuple[str, str, str]] = set()

    # ---- construction ------------------------------------------------------
    def add_node(self, node: Node) -> Node:
        existing = self.nodes.get(node.id)
        if existing:
            existing.attrs.update(node.attrs)
            return existing
        self.nodes[node.id] = node
        return node

    def add_edge(self, source: str, target: str, kind: str, detail: Optional[str] = None) -> None:
        if source == target:
            return
        key = (source, target, kind)
        if key in self._edge_set:
            return
        self._edge_set.add(key)
        e = Edge(source, target, kind, detail)
        self._out[source].append(e)
        self._in[target].append(e)

    # ---- queries -----------------------------------------------------------
    @property
    def edges(self) -> list[Edge]:
        return [e for lst in self._out.values() for e in lst]

    def out_edges(self, node_id: str) -> list[Edge]:
        return list(self._out.get(node_id, ()))

    def in_edges(self, node_id: str) -> list[Edge]:
        return list(self._in.get(node_id, ()))

    def dependencies(self, node_id: str) -> list[str]:
        """Direct objects used by ``node_id``."""
        return [e.target for e in self._out.get(node_id, ())]

    def dependents(self, node_id: str) -> list[str]:
        """Direct objects using ``node_id``."""
        return [e.source for e in self._in.get(node_id, ())]

    def nodes_of_kind(self, *kinds: str) -> list[Node]:
        return [n for n in self.nodes.values() if n.kind in kinds]

    def reachable(
        self,
        roots: Iterable[str],
        follow: Optional[set[str]] = None,
    ) -> dict[str, Optional[Edge]]:
        """BFS from ``roots``. Returns {node_id: edge_that_reached_it} (None for roots).

        The predecessor map lets us explain *why* an object is used.
        """
        seen: dict[str, Optional[Edge]] = {}
        q: deque[str] = deque()
        for r in roots:
            if r in self.nodes and r not in seen:
                seen[r] = None
                q.append(r)
        while q:
            cur = q.popleft()
            for e in self._out.get(cur, ()):
                if follow is not None and e.kind not in follow:
                    continue
                if e.target not in seen:
                    seen[e.target] = e
                    q.append(e.target)
        return seen

    def transitive_dependents(self, node_id: str) -> set[str]:
        """Every object that (directly or indirectly) uses ``node_id``.

        This is the *impact set* used by the dry-run of the cleanup step.
        """
        seen: set[str] = set()
        q = deque([node_id])
        while q:
            cur = q.popleft()
            for e in self._in.get(cur, ()):
                if e.kind == E_MEMBER_OF:
                    # a table is not "using" its columns
                    continue
                if e.source not in seen:
                    seen.add(e.source)
                    q.append(e.source)
        return seen

    def to_dict(self) -> dict:
        return {
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }
