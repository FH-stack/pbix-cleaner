"""Build the dependency graph from a loaded project (model + reports)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..dax.references import extract, resolve
from ..loaders.project import Project
from ..model import graph as g
from ..model.graph import DependencyGraph, Node
from ..model.report import FieldRef, Report, ReportFilter
from ..model.semantic import SemanticModel
from .mquery import m_field_names, m_reads_whole_table, m_references


@dataclass
class Diagnostic:
    """A reference that could not be resolved (potentially broken object)."""

    severity: str  # error | warning
    source: str  # node id that holds the reference
    reference: str
    message: str


@dataclass
class DaxStyleIssue:
    source: str
    issue: str
    reference: str


@dataclass
class BuildResult:
    graph: DependencyGraph
    diagnostics: list[Diagnostic] = field(default_factory=list)
    style_issues: list[DaxStyleIssue] = field(default_factory=list)
    report_roots: list[str] = field(default_factory=list)
    rls_roots: list[str] = field(default_factory=list)


class GraphBuilder:
    def __init__(self, project: Project):
        self.project = project
        self.model: SemanticModel = project.model or SemanticModel(name="<none>")
        self.g = DependencyGraph()
        self.res = BuildResult(self.g)
        self._report_measures: dict[str, str] = {}

    # ------------------------------------------------------------------ #
    def build(self) -> BuildResult:
        for rep in self.project.reports:
            for rm in rep.report_measures:
                self._report_measures[rm.name.lower()] = rm.table
        self._model_nodes()
        self._model_edges()
        for rep in self.project.reports:
            self._report(rep)
        return self.res

    # ---- nodes ---------------------------------------------------------- #
    def _model_nodes(self) -> None:
        m = self.model
        for t in m.tables.values():
            storage = sorted({p.mode for p in t.partitions if p.mode}) or None
            self.g.add_node(Node(g.table_id(t.name), g.TABLE, t.name, t.name, {
                "hidden": t.is_hidden,
                "calculated": t.is_calculated,
                "calculation_group": t.is_calculation_group,
                "auto_date": t.is_auto_date_table,
                "field_parameter": t.is_field_parameter,
                "storage_mode": storage,
                "span": t.span.to_dict() if t.span else None,
            }))
            for c in t.columns.values():
                self.g.add_node(Node(g.column_id(t.name, c.name), g.COLUMN, c.name, t.name, {
                    "hidden": c.is_hidden,
                    "calculated": c.is_calculated,
                    "data_type": c.data_type,
                    "summarize_by": c.summarize_by,
                    "span": c.span.to_dict() if c.span else None,
                }))
            for ms in t.measures.values():
                self.g.add_node(Node(g.measure_id(t.name, ms.name), g.MEASURE, ms.name, t.name, {
                    "hidden": ms.is_hidden,
                    "display_folder": ms.display_folder,
                    "origin": "model",
                    "span": ms.span.to_dict() if ms.span else None,
                }))
            for h in t.hierarchies.values():
                self.g.add_node(Node(g.hierarchy_id(t.name, h.name), g.HIERARCHY, h.name, t.name, {
                    "hidden": h.is_hidden, "levels": [lv.name for lv in h.levels],
                }))
            for ci in t.calculation_items.values():
                self.g.add_node(Node(g.calcitem_id(t.name, ci.name), g.CALC_ITEM, ci.name, t.name))
        for r in m.relationships:
            self.g.add_node(Node(f"{g.RELATIONSHIP}:{r.name}", g.RELATIONSHIP, r.name, None, {
                "from": f"'{r.from_table}'[{r.from_column}]",
                "to": f"'{r.to_table}'[{r.to_column}]",
                "active": r.is_active,
                "cross_filtering": r.cross_filtering,
                "cardinality": f"{r.from_cardinality}:{r.to_cardinality}",
            }))
        for role in m.roles:
            self.g.add_node(Node(f"{g.ROLE}:{role.name}", g.ROLE, role.name))
        for e in m.expressions.values():
            self.g.add_node(Node(f"{g.EXPRESSION}:{e.name}", g.EXPRESSION, e.name, None, {
                "parameter": e.is_parameter, "query_group": e.query_group,
            }))
        for f in m.functions.values():
            self.g.add_node(Node(f"{g.FUNCTION}:{f.name}", g.FUNCTION, f.name))
        # report-level measures (thin reports)
        for rep in self.project.reports:
            for rm in rep.report_measures:
                self.g.add_node(Node(g.measure_id(rm.table, rm.name), g.MEASURE, rm.name, rm.table, {
                    "origin": "report", "report": rep.name,
                }))

    # ---- model edges ---------------------------------------------------- #
    def _dax(self, owner: str, expr: Optional[str], host_table: Optional[str] = None,
             kind: str = g.E_DAX) -> None:
        if not expr:
            return
        raw = extract(expr)
        r = resolve(raw, self.model, host_table, set(self.model.functions), self._report_measures)
        for ref in r.refs:
            target = {
                "column": lambda: g.column_id(ref.table, ref.name),
                "measure": lambda: g.measure_id(ref.table, ref.name),
                "table": lambda: g.table_id(ref.table),
                "function": lambda: f"{g.FUNCTION}:{self._function_name(ref.name)}",
            }[ref.kind]()
            self.g.add_edge(owner, target, kind, ref.raw)
            if ref.style_issue and not owner.startswith(g.TABLE + ":"):  # NAMEOF('T'[M]) is idiomatic
                self.res.style_issues.append(DaxStyleIssue(owner, ref.style_issue, ref.raw))
        for u in r.unresolved:
            self.res.diagnostics.append(Diagnostic(
                "warning", owner, u,
                "référence DAX introuvable dans le modèle (référence cassée ou colonne virtuelle)",
            ))
        for (t1, c1), (t2, c2) in r.userelationship:
            rel = self._find_relationship(t1, c1, t2, c2)
            if rel:
                self.g.add_edge(owner, f"{g.RELATIONSHIP}:{rel}", g.E_USERELATIONSHIP)
            else:
                self.res.diagnostics.append(Diagnostic(
                    "error", owner, f"USERELATIONSHIP('{t1}'[{c1}], '{t2}'[{c2}])",
                    "aucune relation n'existe entre ces colonnes",
                ))

    def _function_name(self, name: str) -> str:
        low = name.lower()
        return next((f for f in self.model.functions if f.lower() == low), name)

    def _find_relationship(self, t1: str, c1: str, t2: str, c2: str) -> Optional[str]:
        a = (t1.lower(), c1.lower())
        b = (t2.lower(), c2.lower())
        for r in self.model.relationships:
            f = (r.from_table.lower(), r.from_column.lower())
            t = (r.to_table.lower(), r.to_column.lower())
            if {a, b} == {f, t}:
                return r.name
        return None

    def _calc_table_columns(self, t) -> None:
        """Calculated table copying whole tables (``= Sales``, ``FILTER(Sales, ...)``,
        ``UNION(A, B)``): each of its columns comes from the same-named column of the
        tables its DAX reads, which therefore must not be deleted while it is used."""
        m = self.model
        r = resolve(extract(t.calculated_source), m, None, set(m.functions), self._report_measures)
        sources = {ref.table for ref in r.refs if ref.kind == "table" and ref.table != t.name}
        for c in t.columns.values():
            if c.is_calculated:
                continue
            raw = (c.source_column or c.name).strip()
            name = raw[raw.find("[") + 1:-1] if raw.endswith("]") and "[" in raw else raw
            for st in sorted(sources):
                target = m.find_column(st, name)
                if target:
                    self.g.add_edge(g.column_id(t.name, c.name), g.column_id(target.table, target.name),
                                    g.E_DAX, "colonne copiée par la table calculée")

    def _m_table_refs(self, src: str, source: Optional[str], exclude: Optional[str] = None) -> None:
        """M query ``src`` uses another loaded table's query (join, append, merge...).

        Power Query sees the *query output* of that table, so the columns the
        referring script names (join keys, expanded/selected fields) must stay in
        that query: they are linked with an E_M_REF edge, like the table itself.
        """
        m = self.model
        names = [t.name for t in m.tables.values()
                 if any(p.kind != "calculated" for p in t.partitions)]
        refs = m_references(source, names, exclude=exclude)
        if not refs:
            return
        fields = m_field_names(source)
        for tname in refs:
            t = m.tables[tname]
            self.g.add_edge(src, g.table_id(t.name), g.E_M_REF)
            whole = m_reads_whole_table(source, tname)
            for c in t.columns.values():
                if c.is_calculated:
                    continue
                if whole:
                    self.g.add_edge(src, g.column_id(t.name, c.name), g.E_M_REF,
                                    "table lue en entier par la requête M (ajout, fusion, étape...)")
                elif (c.source_column or c.name) in fields or c.name in fields:
                    self.g.add_edge(src, g.column_id(t.name, c.name), g.E_M_REF, "colonne citée dans la requête M")

    def _model_edges(self) -> None:
        m = self.model
        for t in m.tables.values():
            tid = g.table_id(t.name)
            if t.calculated_source:
                self._dax(tid, t.calculated_source, t.name)
            m_scripts = [p.source for p in t.partitions if p.kind != "calculated" and p.source] + t.m_sources
            for src in m_scripts:
                for ename in m_references(src, m.expressions):
                    self.g.add_edge(tid, f"{g.EXPRESSION}:{ename}", g.E_M_REF)
                self._m_table_refs(tid, src, exclude=t.name)
            for p in t.partitions:
                if p.expression_source:
                    ename = next((e for e in m.expressions if e.lower() == p.expression_source.lower()), None)
                    if ename:
                        self.g.add_edge(tid, f"{g.EXPRESSION}:{ename}", g.E_M_REF, "expressionSource")
                    else:
                        self.res.diagnostics.append(Diagnostic(
                            "error", tid, p.expression_source, "l'expression source de la partition n'existe pas"))
            if t.calculated_source:
                self._calc_table_columns(t)
            for c in t.columns.values():
                cid = g.column_id(t.name, c.name)
                self.g.add_edge(cid, tid, g.E_MEMBER_OF)
                if c.expression:
                    self._dax(cid, c.expression, t.name)
                if c.alternate_of:
                    bt, bc = c.alternate_of
                    target = m.find_column(bt, bc) if bc else None
                    if target:
                        self.g.add_edge(cid, g.column_id(target.table, target.name), g.E_AGGREGATION)
                    elif not bc and m.find_table(bt):
                        self.g.add_edge(cid, g.table_id(m.find_table(bt).name), g.E_AGGREGATION)
                    else:
                        self.res.diagnostics.append(Diagnostic(
                            "error", cid, f"{bt}[{bc or ''}]", "la colonne de base de l'agrégation n'existe pas"))
                if c.sort_by_column:
                    target = m.find_column(t.name, c.sort_by_column)
                    if target:
                        self.g.add_edge(cid, g.column_id(t.name, target.name), g.E_SORT_BY)
                    else:
                        self.res.diagnostics.append(Diagnostic(
                            "error", cid, c.sort_by_column, "la colonne de tri (sortByColumn) n'existe pas"))
                for gb in c.group_by_columns:
                    target = m.find_column(t.name, gb)
                    if target:
                        self.g.add_edge(cid, g.column_id(t.name, target.name), g.E_GROUP_BY)
                if c.variation_hierarchy:
                    vt, vh = c.variation_hierarchy
                    hier = m.find_hierarchy(vt, vh)
                    if hier:
                        self.g.add_edge(cid, g.hierarchy_id(hier.table, hier.name), g.E_VARIATION)
                if c.variation_relationship:
                    self.g.add_edge(cid, f"{g.RELATIONSHIP}:{c.variation_relationship}", g.E_VARIATION)
                if t.is_calculation_group:
                    for ci in t.calculation_items.values():
                        self.g.add_edge(cid, g.calcitem_id(t.name, ci.name), g.E_CALC_GROUP)
            for ms in t.measures.values():
                mid = g.measure_id(t.name, ms.name)
                self.g.add_edge(mid, tid, g.E_MEMBER_OF)
                for expr in (ms.expression, ms.format_string_expression, ms.detail_rows_expression, *ms.kpi_expressions):
                    self._dax(mid, expr, None)
            for h in t.hierarchies.values():
                hid = g.hierarchy_id(t.name, h.name)
                self.g.add_edge(hid, tid, g.E_MEMBER_OF)
                for lv in h.levels:
                    col = m.find_column(t.name, lv.column)
                    if col:
                        self.g.add_edge(hid, g.column_id(t.name, col.name), g.E_HIERARCHY_LEVEL, lv.name)
                    else:
                        self.res.diagnostics.append(Diagnostic(
                            "error", hid, lv.column, f"le niveau de hiérarchie '{lv.name}' pointe vers une colonne absente"))
            for ci in t.calculation_items.values():
                ciid = g.calcitem_id(t.name, ci.name)
                self._dax(ciid, ci.expression)
                self._dax(ciid, ci.format_string_expression)

        for r in m.relationships:
            rid = f"{g.RELATIONSHIP}:{r.name}"
            for tbl, col in ((r.from_table, r.from_column), (r.to_table, r.to_column)):
                c = m.find_column(tbl, col)
                if c:
                    self.g.add_edge(rid, g.column_id(c.table, c.name), g.E_RELATIONSHIP_KEY)
                else:
                    self.res.diagnostics.append(Diagnostic(
                        "error", rid, f"'{tbl}'[{col}]", "la colonne clé de la relation n'existe pas"))

        for role in m.roles:
            rid = f"{g.ROLE}:{role.name}"
            self.res.rls_roots.append(rid)
            for tp in role.table_permissions:
                t = m.find_table(tp.table)
                if not t:
                    self.res.diagnostics.append(Diagnostic("error", rid, tp.table, "la table du rôle RLS n'existe pas"))
                    continue
                self.g.add_edge(rid, g.table_id(t.name), g.E_RLS)
                self._dax(rid, tp.filter_expression, t.name, kind=g.E_RLS)
                for cname in tp.column_permissions:
                    c = m.find_column(t.name, cname)
                    if c:
                        self.g.add_edge(rid, g.column_id(t.name, c.name), g.E_RLS, "OLS")

        for e in m.expressions.values():
            for ename in m_references(e.expression, m.expressions, exclude=e.name):
                self.g.add_edge(f"{g.EXPRESSION}:{e.name}", f"{g.EXPRESSION}:{ename}", g.E_M_REF)
            self._m_table_refs(f"{g.EXPRESSION}:{e.name}", e.expression)

        for f in m.functions.values():
            self._dax(f"{g.FUNCTION}:{f.name}", f.expression)

        for rep in self.project.reports:
            for rm in rep.report_measures:
                mid = g.measure_id(rm.table, rm.name)
                if m.find_table(rm.table):
                    self.g.add_edge(mid, g.table_id(m.find_table(rm.table).name), g.E_MEMBER_OF)
                self._dax(mid, rm.expression)

    # ---- report --------------------------------------------------------- #
    def _resolve_field(self, ref: FieldRef) -> list[str]:
        m = self.model
        if ref.kind == "column":
            c = m.find_column(ref.table, ref.name)
            if c:
                return [g.column_id(c.table, c.name)]
            # a measure dragged as "Column" never happens, but report measures do
        if ref.kind in ("measure", "column"):
            ms = m.find_measure(ref.name, ref.table)
            if ms:
                return [g.measure_id(ms.table, ms.name)]
            if ref.name.lower() in self._report_measures:
                return [g.measure_id(self._report_measures[ref.name.lower()], ref.name)]
            return []
        if ref.kind in ("hierarchy", "hierarchy_level"):
            h = m.find_hierarchy(ref.table, ref.name)
            if not h:
                return []
            out = [g.hierarchy_id(h.table, h.name)]
            if ref.level:
                lv = next((x for x in h.levels if x.name.lower() == ref.level.lower()), None)
                c = m.find_column(h.table, lv.column) if lv else None
                if c:
                    out.append(g.column_id(c.table, c.name))
                elif lv is None:
                    return []
            return out
        if ref.kind == "variation_level":
            c = m.find_column(ref.table, ref.name)
            return [g.column_id(c.table, c.name)] if c else []
        if ref.kind == "table":
            t = m.find_table(ref.table)
            return [g.table_id(t.name)] if t else []
        return []

    def _link_refs(self, owner: str, refs: list[FieldRef], kind: str) -> None:
        for ref in refs:
            targets = self._resolve_field(ref)
            if not targets and self.project.model is not None:
                self.res.diagnostics.append(Diagnostic(
                    "error", owner, ref.label(),
                    f"champ du rapport introuvable dans le modèle ({ref.kind}) : le visuel est cassé",
                ))
            for t in targets:
                self.g.add_edge(owner, t, kind, ref.context)

    def _filter_nodes(self, filters: list[ReportFilter], prefix: str) -> None:
        for i, f in enumerate(filters):
            fid = f"{g.FILTER}:{prefix}/{f.name or i}"
            self.g.add_node(Node(fid, g.FILTER, f.name or str(i), None, {
                "scope": f.scope, "type": f.filter_type, "hidden": f.is_hidden,
            }))
            self.res.report_roots.append(fid)
            self._link_refs(fid, f.refs, g.E_FILTER)

    def _report(self, rep: Report) -> None:
        rp = rep.name
        self._filter_nodes(rep.filters, f"{rp}/report")
        for page in rep.pages:
            pid = f"{g.PAGE}:{rp}/{page.id}"
            self.g.add_node(Node(pid, g.PAGE, page.display_name, None, {
                "hidden": page.is_hidden, "page_type": page.page_type, "report": rp,
                "visuals": len([v for v in page.visuals if not v.is_group]),
            }))
            self._filter_nodes(page.filters, f"{rp}/{page.id}")
            for v in page.visuals:
                if v.is_group:
                    continue
                vid = f"{g.VISUAL}:{rp}/{page.id}/{v.id}"
                self.g.add_node(Node(vid, g.VISUAL, v.title or v.visual_type or v.id, None, {
                    "visual_type": v.visual_type, "page": page.display_name, "report": rp,
                    "hidden": v.is_hidden, "source_file": v.source_file,
                }))
                self.g.add_edge(pid, vid, g.E_CONTAINS)
                self.res.report_roots.append(vid)
                self._link_refs(vid, v.refs, g.E_VISUAL_FIELD)
                self._filter_nodes(v.filters, f"{rp}/{page.id}/{v.id}")
        for b in rep.bookmarks:
            bid = f"{g.BOOKMARK}:{rp}/{b.id}"
            self.g.add_node(Node(bid, g.BOOKMARK, b.display_name, None, {"group": b.group, "report": rp}))
            self.res.report_roots.append(bid)
            self._link_refs(bid, b.refs, g.E_BOOKMARK)


def build_graph(project: Project) -> BuildResult:
    return GraphBuilder(project).build()
