"""Findings: unused objects, broken references and optimisation hints."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from ..model import graph as g
from ..model.semantic import SemanticModel
from .builder import BuildResult
from .usage import UsageResult

ERROR, WARNING, INFO = "error", "warning", "info"


@dataclass
class Finding:
    rule: str
    severity: str
    category: str  # unused | broken | performance | modeling | dax | security
    object_id: Optional[str]
    message: str
    recommendation: Optional[str] = None
    cleanup_action: Optional[str] = None  # delete | hide | review (consumed by the cleanup step)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


_NUMERIC = {"int64", "decimal", "double", "currency"}


def run_rules(model: SemanticModel, build: BuildResult, usage: UsageResult) -> list[Finding]:
    f: list[Finding] = []
    graph = build.graph
    used = usage.is_used

    # ---- broken references ---------------------------------------------
    for d in build.diagnostics:
        f.append(Finding(
            "BROKEN_REFERENCE" if d.severity == ERROR else "UNRESOLVED_DAX_REFERENCE",
            d.severity, "broken", d.source, f"{d.reference}: {d.message}",
            "Fix or remove the reference; the object will fail at query time."
            if d.severity == ERROR else "Check whether this is a virtual column or a typo.",
        ))

    # ---- unused objects ----------------------------------------------------
    unused_tables = set()
    for t in model.tables.values():
        tid = g.table_id(t.name)
        if not used(tid):
            unused_tables.add(t.name)
            if t.is_auto_date_table:
                continue  # covered by AUTO_DATE_TIME (cannot be deleted individually)
            f.append(Finding(
                "UNUSED_TABLE", WARNING, "unused", tid,
                f"Table '{t.name}' is not used by any visual, filter, bookmark, measure, RLS or needed relationship.",
                "Delete the table (and its relationships) after checking other reports on this model.",
                "delete",
            ))
    for t in model.tables.values():
        if t.name in unused_tables:
            continue  # reported at table level
        for ms in t.measures.values():
            mid = g.measure_id(t.name, ms.name)
            if not used(mid):
                f.append(Finding("UNUSED_MEASURE", WARNING, "unused", mid,
                                 f"Measure [{ms.name}] is never used.",
                                 "Delete the measure.", "delete"))
        for c in t.columns.values():
            cid = g.column_id(t.name, c.name)
            if not used(cid):
                kind = "calculated column" if c.is_calculated else "column"
                f.append(Finding("UNUSED_COLUMN", WARNING, "unused", cid,
                                 f"{kind.capitalize()} '{t.name}'[{c.name}] is never used.",
                                 "Delete it (for imported columns, remove it in Power Query to save memory and refresh time).",
                                 "delete"))
        for h in t.hierarchies.values():
            hid = g.hierarchy_id(t.name, h.name)
            if not used(hid):
                f.append(Finding("UNUSED_HIERARCHY", INFO, "unused", hid,
                                 f"Hierarchy '{t.name}'[{h.name}] is never used.", "Delete the hierarchy.", "delete"))
    for r in model.relationships:
        rid = f"{g.RELATIONSHIP}:{r.name}"
        if rid not in usage.needed_relationships:
            why = "inactive and never activated with USERELATIONSHIP" if not r.is_active else "links an unused table"
            f.append(Finding("UNUSED_RELATIONSHIP", WARNING if not r.is_active else INFO, "unused", rid,
                             f"Relationship {graph.nodes[rid].attrs['from']} -> {graph.nodes[rid].attrs['to']} is {why}.",
                             "Delete the relationship.", "delete"))
    for e in model.expressions.values():
        eid = f"{g.EXPRESSION}:{e.name}"
        if not used(eid):
            label = "Parameter" if e.is_parameter else "Power Query query"
            f.append(Finding("UNUSED_QUERY", INFO, "unused", eid,
                             f"{label} '{e.name}' is not referenced by any loaded table.",
                             "Delete it, or keep it if it is used for refresh configuration / deployment pipelines.",
                             "review" if e.is_parameter else "delete"))
    # queries that only feed unused tables become unused once those tables are removed
    from_used = graph.reachable([g.table_id(t) for t in model.tables if used(g.table_id(t))], follow={g.E_M_REF})
    for e in model.expressions.values():
        eid = f"{g.EXPRESSION}:{e.name}"
        if used(eid) and eid not in from_used:
            f.append(Finding("QUERY_FEEDS_UNUSED_TABLES", INFO, "unused", eid,
                             f"Power Query query '{e.name}' only feeds unused tables.",
                             "It can be removed together with those tables.", "delete"))
    for fn in model.functions.values():
        fid = f"{g.FUNCTION}:{fn.name}"
        if not used(fid):
            f.append(Finding("UNUSED_FUNCTION", INFO, "unused", fid,
                             f"DAX function '{fn.name}' is never called.", "Delete it.", "delete"))

    # ---- modeling / performance -------------------------------------------
    autodates = [t.name for t in model.tables.values() if t.is_auto_date_table]
    if autodates:
        f.append(Finding("AUTO_DATE_TIME", WARNING, "performance", None,
                         f"Auto date/time is enabled ({len(autodates)} hidden date tables).",
                         "Disable 'Auto date/time' and use a dedicated, marked date table."))
    for r in model.relationships:
        rid = f"{g.RELATIONSHIP}:{r.name}"
        if r.cross_filtering == "bothDirections":
            f.append(Finding("BIDIRECTIONAL_RELATIONSHIP", WARNING, "modeling", rid,
                             f"Relationship '{r.from_table}' <-> '{r.to_table}' filters in both directions.",
                             "Prefer single direction; use CROSSFILTER() inside the measures that need it."))
        if r.is_many_to_many:
            f.append(Finding("MANY_TO_MANY_RELATIONSHIP", INFO, "modeling", rid,
                             f"Many-to-many relationship between '{r.from_table}' and '{r.to_table}'.",
                             "Check that it is intended; a bridge table is often clearer."))
        fc = model.find_column(r.from_table, r.from_column)
        if fc and not fc.is_hidden and used(g.column_id(fc.table, fc.name)) and not model.find_table(r.from_table).is_hidden and r.from_cardinality == "many":
            f.append(Finding("VISIBLE_FOREIGN_KEY", INFO, "modeling", g.column_id(fc.table, fc.name),
                             f"Foreign key '{fc.table}'[{fc.name}] is visible.",
                             "Hide foreign keys so report authors use the dimension columns.", cleanup_action="hide"))
    for t in model.tables.values():
        for c in t.columns.values():
            cid = g.column_id(t.name, c.name)
            if c.is_calculated and used(cid) and not t.is_calculated:
                f.append(Finding("CALCULATED_COLUMN", INFO, "performance", cid,
                                 f"'{t.name}'[{c.name}] is a calculated column.",
                                 "Consider computing it in Power Query / the source for better compression."))
            if (not model.discourage_implicit_measures and not c.is_hidden
                    and (c.data_type or "").lower() in _NUMERIC
                    and (c.summarize_by or "sum").lower() not in ("none",)
                    and used(cid) and any(e.kind == g.E_VISUAL_FIELD for e in graph.in_edges(cid))):
                f.append(Finding("IMPLICIT_MEASURE", INFO, "modeling", cid,
                                 f"Numeric column '{t.name}'[{c.name}] is used directly in visuals (implicit measure).",
                                 "Create an explicit measure and set summarizeBy to none."))
        for ms in t.measures.values():
            mid = g.measure_id(t.name, ms.name)
            if not ms.format_string and not ms.format_string_expression and used(mid):
                f.append(Finding("MEASURE_WITHOUT_FORMAT", INFO, "modeling", mid,
                                 f"Measure [{ms.name}] has no format string.", "Set a format string."))
            if re.search(r"\bIFERROR\s*\(|\bISERROR\s*\(", ms.expression, re.I):
                f.append(Finding("DAX_IFERROR", INFO, "dax", mid,
                                 f"Measure [{ms.name}] uses IFERROR/ISERROR.",
                                 "Prefer DIVIDE() or explicit checks; error handling disables optimisations."))

    # ---- DAX style ---------------------------------------------------------
    grouped: dict[tuple[str, str], list[str]] = {}
    for s in build.style_issues:
        grouped.setdefault((s.source, s.issue), []).append(s.reference)
    for (src, issue), refs in grouped.items():
        if issue == "column_reference_unqualified":
            f.append(Finding("DAX_UNQUALIFIED_COLUMN", INFO, "dax", src,
                             f"Column references without table name: {', '.join(sorted(set(refs)))}.",
                             "Always write 'Table'[Column] for columns."))
        elif issue == "measure_reference_qualified":
            f.append(Finding("DAX_QUALIFIED_MEASURE", INFO, "dax", src,
                             f"Measure references prefixed with a table: {', '.join(sorted(set(refs)))}.",
                             "Write [Measure] without the table name."))

    # ---- security ------------------------------------------------------------
    for role in model.roles:
        if not role.table_permissions:
            f.append(Finding("EMPTY_ROLE", INFO, "security", f"{g.ROLE}:{role.name}",
                             f"Role '{role.name}' has no table permission.", "Remove it or add a filter."))
    return f


def health_score(model: SemanticModel, usage: UsageResult, findings: list[Finding]) -> dict:
    """0-100 score. Transparent formula so it can be explained in the export.

    100
      - up to 40 pts  : share of unused measures + columns
      - up to 30 pts  : errors (broken references)  -> 6 pts each
      - up to 20 pts  : warnings (other than "unused")  -> 2 pts each
      - up to 10 pts  : infos -> 0.25 pt each
    """
    objs = [g.measure_id(m.table, m.name) for m in model.all_measures()]
    objs += [g.column_id(c.table, c.name) for c in model.all_columns()
             if not model.tables[c.table].is_auto_date_table]
    unused = sum(1 for o in objs if not usage.is_used(o))
    ratio = unused / len(objs) if objs else 0.0
    errors = sum(1 for x in findings if x.severity == ERROR)
    warnings = sum(1 for x in findings if x.severity == WARNING and x.category != "unused")
    infos = sum(1 for x in findings if x.severity == INFO)
    p_unused = round(40 * ratio, 1)
    p_err = min(30, 6 * errors)
    p_warn = min(20, 2 * warnings)
    p_info = min(10, 0.25 * infos)
    score = max(0.0, round(100 - p_unused - p_err - p_warn - p_info, 1))
    grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "E"
    return {
        "score": score,
        "grade": grade,
        "unused_ratio": round(ratio, 3),
        "penalties": {"unused": p_unused, "errors": p_err, "warnings": p_warn, "infos": p_info},
    }
