"""TMDL (Tabular Model Definition Language) loader.

Two stages:

1. ``parse_tmdl`` – a *generic*, indentation-based parser that turns a .tmdl
   file into a tree of ``TmdlNode`` (keyword, name, default expression,
   properties, children, line span). It knows nothing about tables or
   measures, so new TMDL object types never break it.
2. ``load_tmdl_folder`` – interprets the trees of every file under
   ``definition/`` into a ``SemanticModel``.

TMDL rules handled:
  * indentation by tabs (4 spaces accepted as one level);
  * ``keyword Name`` / ``keyword 'Quoted ''Name'''`` / ``ref table X``;
  * ``prop: value`` properties and bare boolean flags (``isHidden``);
  * default expressions ``= expr`` on the same line and/or on following
    lines indented two levels deeper than the declaration;
  * ``` fenced expressions;
  * ``///`` descriptions attached to the next object.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..model.semantic import (
    CalculationItem,
    Column,
    DaxFunction,
    Hierarchy,
    HierarchyLevel,
    Measure,
    NamedExpression,
    Partition,
    Perspective,
    Relationship,
    Role,
    SemanticModel,
    SourceSpan,
    Table,
    TablePermission,
)


@dataclass
class TmdlNode:
    keyword: str
    name: Optional[str]
    expression: Optional[str] = None
    properties: dict[str, str] = field(default_factory=dict)
    # properties whose value is an expression (``source = ...``)
    expr_properties: dict[str, str] = field(default_factory=dict)
    children: list["TmdlNode"] = field(default_factory=list)
    description: Optional[str] = None
    is_ref: bool = False
    file: str = ""
    start_line: int = 0
    end_line: int = 0

    def child(self, keyword: str) -> Optional["TmdlNode"]:
        return next((c for c in self.children if c.keyword == keyword), None)

    def children_of(self, keyword: str) -> list["TmdlNode"]:
        return [c for c in self.children if c.keyword == keyword]

    def flag(self, name: str) -> bool:
        v = self.properties.get(name)
        if v is None:
            return False
        return v == "" or v.lower() == "true"

    @property
    def span(self) -> SourceSpan:
        return SourceSpan(self.file, self.start_line, self.end_line)


class TmdlParseError(ValueError):
    pass


_PROP_RE = re.compile(r"^([A-Za-z_][\w]*)\s*:\s*(.*)$")
_EXPR_PROP_RE = re.compile(r"^([A-Za-z_][\w]*)\s*=\s*(.*)$")
_FLAG_RE = re.compile(r"^([A-Za-z_][\w]*)$")
_OBJ_RE = re.compile(r"^(ref\s+)?([A-Za-z_][\w]*)\s+(.+)$")


def _indent_of(line: str) -> int:
    level, spaces = 0, 0
    for ch in line:
        if ch == "\t":
            level += 1
            spaces = 0
        elif ch == " ":
            spaces += 1
            if spaces == 4:
                level += 1
                spaces = 0
        else:
            break
    return level


def parse_name(text: str) -> tuple[str, str]:
    """Parse a (possibly quoted) TMDL name; return (name, rest_of_text)."""
    text = text.lstrip()
    if text.startswith("'"):
        i, buf = 1, []
        while i < len(text):
            if text[i] == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                return "".join(buf), text[i + 1 :]
            buf.append(text[i])
            i += 1
        raise TmdlParseError(f"unterminated quoted name: {text!r}")
    m = re.match(r"^([^=:]*?)(\s*(=.*|:.*))?$", text)
    name = (m.group(1) if m else text).strip()
    return name, text[len(m.group(1)) if m else len(text) :]


def split_qualified(ref: str) -> tuple[str, str]:
    """``'Sales Table'.'Order Date'`` / ``Sales.Amount`` -> (table, column)."""
    ref = ref.strip()
    table, rest = parse_name(ref) if ref.startswith("'") else (None, None)
    if table is None:
        # unquoted table: split on the first dot (table names cannot contain one unquoted)
        dot = ref.find(".")
        if dot < 0:
            return ref, ""
        table, rest = ref[:dot], ref[dot:]
    rest = rest.lstrip()
    if rest.startswith("."):
        rest = rest[1:]
    col, _ = parse_name(rest)
    return table, col


def _unquote_value(v: str) -> str:
    v = v.strip()
    if v.startswith("'"):
        name, rest = parse_name(v)
        return name if not rest.strip() else v
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('""', '"')
    return v


def _dedent(lines: list[str]) -> str:
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return ""
    expanded = [ln.replace("\t", "    ") for ln in lines]
    pad = min(len(ln) - len(ln.lstrip()) for ln in expanded if ln.strip())
    return "\n".join(ln[pad:] if ln.strip() else "" for ln in expanded)


def parse_tmdl(text: str, file: str = "<memory>") -> list[TmdlNode]:
    """Parse TMDL text into a list of top-level nodes."""
    lines = text.splitlines()
    root = TmdlNode("<root>", None, file=file)
    # stack of (indent, node)
    stack: list[tuple[int, TmdlNode]] = [(-1, root)]
    pending_desc: list[str] = []
    pending_desc_line: Optional[int] = None
    i = 0
    n = len(lines)

    def read_expression(first: str, decl_indent: int, start: int) -> tuple[str, int]:
        """Read a default expression that starts after '=' on line index ``start``.

        Returns (expression, index_of_next_line). The returned index is also the
        1-based number of the last line consumed.
        """
        first = first.strip()
        j = start + 1
        if first.startswith("```"):
            body: list[str] = []
            rest = first[3:]
            if rest.strip():
                body.append(rest)
            while j < n and lines[j].strip() != "```":
                body.append(lines[j])
                j += 1
            return _dedent(body), min(j + 1, n)
        last = start
        while j < n:
            ln = lines[j]
            if not ln.strip():
                j += 1
                continue
            if _indent_of(ln) >= decl_indent + 2:
                last = j
                j += 1
                continue
            break
        parts = [first] if first else []
        body_lines = lines[start + 1 : last + 1]
        if body_lines:
            parts.append(_dedent(list(body_lines)))
        return "\n".join(parts), last + 1

    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue
        indent = _indent_of(raw)
        if stripped.startswith("///"):
            if pending_desc_line is None:
                pending_desc_line = i + 1
            pending_desc.append(stripped[3:].strip())
            i += 1
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        line_no = i + 1

        pm = _PROP_RE.match(stripped)
        if pm:
            key, value = pm.group(1), pm.group(2)
            parent.properties[key] = _unquote_value(value)
            parent.end_line = max(parent.end_line, line_no)
            i += 1
            pending_desc, pending_desc_line = [], None
            continue

        em = _EXPR_PROP_RE.match(stripped)
        if em:
            key = em.group(1)
            expr, nxt = read_expression(em.group(2), indent, i)
            parent.expr_properties[key] = expr
            parent.end_line = max(parent.end_line, nxt)
            i = nxt
            pending_desc, pending_desc_line = [], None
            continue

        fm = _FLAG_RE.match(stripped)
        if fm:
            node = TmdlNode(fm.group(1), None, file=file, start_line=line_no, end_line=line_no)
            parent.properties.setdefault(fm.group(1), "")
            parent.children.append(node)
            stack.append((indent, node))
            parent.end_line = max(parent.end_line, line_no)
            i += 1
            pending_desc, pending_desc_line = [], None
            continue

        om = _OBJ_RE.match(stripped)
        if not om:
            raise TmdlParseError(f"{file}:{line_no}: cannot parse line: {stripped!r}")
        is_ref, keyword, rest = bool(om.group(1)), om.group(2), om.group(3)
        name, after = parse_name(rest)
        node = TmdlNode(
            keyword,
            name,
            is_ref=is_ref,
            file=file,
            start_line=pending_desc_line or line_no,
            end_line=line_no,
            description="\n".join(pending_desc) or None,
        )
        pending_desc, pending_desc_line = [], None
        after = after.strip()
        i += 1
        if after.startswith("="):
            expr, nxt = read_expression(after[1:], indent, i - 1)
            node.expression = expr
            node.end_line = max(node.end_line, nxt)
            i = nxt
        elif after.startswith(":"):
            # e.g. "column Name: value" is not valid TMDL; keep as property
            node.properties["value"] = _unquote_value(after[1:])
        parent.children.append(node)
        stack.append((indent, node))

    _fix_end_lines(root, lines)
    return root.children


def _fix_end_lines(node: TmdlNode, lines: list[str]) -> int:
    end = node.end_line
    for c in node.children:
        end = max(end, _fix_end_lines(c, lines))
    # trim trailing blank lines
    while end > node.start_line and end - 1 < len(lines) and not lines[end - 1].strip():
        end -= 1
    node.end_line = end
    return end


# --------------------------------------------------------------------------- #
# Interpretation into the semantic model
# --------------------------------------------------------------------------- #


def load_tmdl_folder(definition_dir: Path | str) -> SemanticModel:
    definition_dir = Path(definition_dir)
    model = SemanticModel(source_format="tmdl", root_path=str(definition_dir))
    files = sorted(definition_dir.rglob("*.tmdl"))
    if not files:
        raise FileNotFoundError(f"no .tmdl file under {definition_dir}")
    for f in files:
        rel = str(f.relative_to(definition_dir.parent))
        try:
            nodes = parse_tmdl(f.read_text(encoding="utf-8-sig"), rel)
        except TmdlParseError as exc:
            model.warnings.append(str(exc))
            continue
        for node in nodes:
            _interpret_top(node, model)
    return model


def _interpret_top(node: TmdlNode, model: SemanticModel) -> None:
    k = node.keyword
    if k == "model":
        model.name = node.name or model.name
        model.discourage_implicit_measures = node.flag("discourageImplicitMeasures")
        for c in node.children:
            if c.keyword == "ref" or c.is_ref:
                continue
            _interpret_top(c, model)
    elif k == "database":
        cl = node.properties.get("compatibilityLevel")
        if cl and cl.isdigit():
            model.compatibility_level = int(cl)
        for c in node.children:
            _interpret_top(c, model)
    elif k == "table" and not node.is_ref:
        t = _interpret_table(node)
        model.tables[t.name] = t
    elif k == "relationship":
        model.relationships.append(_interpret_relationship(node))
    elif k == "role":
        model.roles.append(_interpret_role(node))
    elif k == "perspective":
        model.perspectives.append(_interpret_perspective(node))
    elif k in ("culture", "cultureInfo") and not node.is_ref:
        model.cultures.append(node.name or "")
    elif k == "expression":
        meta = node.expression or ""
        model.expressions[node.name] = NamedExpression(
            name=node.name,
            expression=meta,
            is_parameter="IsParameterQuery" in meta and "true" in meta.split("IsParameterQuery", 1)[1][:30],
            query_group=node.properties.get("queryGroup"),
            span=node.span,
        )
    elif k == "function":
        model.functions[node.name] = DaxFunction(node.name, node.expression or "", node.span)


def _interpret_table(node: TmdlNode) -> Table:
    t = Table(
        name=node.name,
        is_hidden=node.flag("isHidden"),
        is_private=node.flag("isPrivate"),
        data_category=node.properties.get("dataCategory"),
        description=node.description,
        span=node.span,
    )
    for c in node.children:
        if c.keyword == "column":
            col = Column(
                table=t.name,
                name=c.name,
                data_type=c.properties.get("dataType"),
                expression=c.expression,
                source_column=c.properties.get("sourceColumn"),
                is_hidden=c.flag("isHidden"),
                is_key=c.flag("isKey"),
                sort_by_column=c.properties.get("sortByColumn"),
                summarize_by=c.properties.get("summarizeBy"),
                display_folder=c.properties.get("displayFolder"),
                data_category=c.properties.get("dataCategory"),
                is_name_inferred=c.flag("isNameInferred"),
                span=c.span,
            )
            for ext in c.children_of("extendedProperty"):
                if ext.name == "ParameterMetadata":
                    t.has_parameter_metadata = True
            rcd = c.child("relatedColumnDetails")
            if rcd:
                for g in rcd.children_of("groupByColumn"):
                    col.group_by_columns.append(g.name)
                gb = rcd.properties.get("groupByColumn")
                if gb:
                    col.group_by_columns.append(gb)
            var = c.child("variation")
            if var:
                dh = var.properties.get("defaultHierarchy")
                if dh:
                    col.variation_hierarchy = split_qualified(dh)
                col.variation_relationship = var.properties.get("relationship")
            alt = c.child("alternateOf")
            if alt:
                if alt.properties.get("baseColumn"):
                    col.alternate_of = split_qualified(alt.properties["baseColumn"])
                elif alt.properties.get("baseTable"):
                    col.alternate_of = (_unquote_value(alt.properties["baseTable"]), None)
            t.columns[col.name] = col
        elif c.keyword == "refreshPolicy":
            for key in ("sourceExpression", "pollingExpression"):
                if c.expr_properties.get(key):
                    t.m_sources.append(c.expr_properties[key])
        elif c.keyword == "measure":
            kpi = c.child("kpi")
            kpi_exprs = list(kpi.expr_properties.values()) if kpi else []
            t.measures[c.name] = Measure(
                table=t.name,
                name=c.name,
                expression=c.expression or "",
                format_string=c.properties.get("formatString"),
                format_string_expression=c.expr_properties.get("formatStringDefinition"),
                detail_rows_expression=c.expr_properties.get("detailRowsDefinition"),
                kpi_expressions=kpi_exprs,
                display_folder=c.properties.get("displayFolder"),
                description=c.description,
                is_hidden=c.flag("isHidden"),
                span=c.span,
            )
        elif c.keyword == "hierarchy":
            h = Hierarchy(table=t.name, name=c.name, is_hidden=c.flag("isHidden"), span=c.span)
            for lv in c.children_of("level"):
                h.levels.append(HierarchyLevel(lv.name, lv.properties.get("column", lv.name)))
            t.hierarchies[h.name] = h
        elif c.keyword == "partition":
            # "partition Sales = m" -> expression holds the kind
            kind = (c.expression or "").strip().split()[0] if c.expression else "m"
            t.partitions.append(
                Partition(
                    name=c.name,
                    kind=kind,
                    mode=c.properties.get("mode"),
                    source=c.expr_properties.get("source"),
                    expression_source=_partition_expression_source(c),
                    span=c.span,
                )
            )
        elif c.keyword == "calculationGroup":
            t.is_calculation_group = True
            for item in c.children_of("calculationItem"):
                t.calculation_items[item.name] = CalculationItem(
                    table=t.name,
                    name=item.name,
                    expression=item.expression or "",
                    format_string_expression=item.expr_properties.get("formatStringDefinition"),
                    ordinal=int(item.properties["ordinal"]) if item.properties.get("ordinal", "").isdigit() else None,
                )
    return t


def _partition_expression_source(node: TmdlNode) -> Optional[str]:
    src = node.child("source")
    val = (src.properties.get("expressionSource") if src else None) or node.properties.get("expressionSource")
    return _unquote_value(val) if val else None


def _interpret_relationship(node: TmdlNode) -> Relationship:
    ft, fc = split_qualified(node.properties.get("fromColumn", ""))
    tt, tc = split_qualified(node.properties.get("toColumn", ""))
    active = node.properties.get("isActive", "true").lower() != "false"
    return Relationship(
        name=node.name,
        from_table=ft,
        from_column=fc,
        to_table=tt,
        to_column=tc,
        is_active=active,
        cross_filtering=node.properties.get("crossFilteringBehavior", "oneDirection"),
        from_cardinality=node.properties.get("fromCardinality", "many"),
        to_cardinality=node.properties.get("toCardinality", "one"),
        security_filtering=node.properties.get("securityFilteringBehavior"),
        span=node.span,
    )


def _interpret_role(node: TmdlNode) -> Role:
    r = Role(name=node.name, model_permission=node.properties.get("modelPermission"), span=node.span)
    for tp in node.children_of("tablePermission"):
        perm = TablePermission(
            table=tp.name,
            filter_expression=tp.expression,
            metadata_permission=tp.properties.get("metadataPermission"),
        )
        for cp in tp.children_of("columnPermission"):
            perm.column_permissions[cp.name] = cp.properties.get("metadataPermission", "")
        r.table_permissions.append(perm)
    for m in node.children_of("member"):
        r.members.append(m.name)
    return r


def _interpret_perspective(node: TmdlNode) -> Perspective:
    p = Perspective(name=node.name)
    for pt in node.children_of("perspectiveTable"):
        p.tables[pt.name] = {
            "columns": [c.name for c in pt.children_of("perspectiveColumn")],
            "measures": [c.name for c in pt.children_of("perspectiveMeasure")],
            "hierarchies": [c.name for c in pt.children_of("perspectiveHierarchy")],
        }
    return p


def tree_to_json(nodes: list[TmdlNode]) -> str:  # debugging helper
    def conv(n: TmdlNode) -> dict:
        return {
            "keyword": n.keyword,
            "name": n.name,
            "expression": n.expression,
            "properties": n.properties,
            "expr_properties": n.expr_properties,
            "lines": [n.start_line, n.end_line],
            "children": [conv(c) for c in n.children],
        }

    return json.dumps([conv(n) for n in nodes], indent=2)
