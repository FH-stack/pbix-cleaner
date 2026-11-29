"""TMSL JSON loader: ``model.bim`` (PBIP without TMDL) and ``DataModelSchema`` (.pbit)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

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
    Table,
    TablePermission,
)


def _expr(v: Any) -> Optional[str]:
    """TMSL expressions are either a string or a list of lines."""
    if v is None:
        return None
    if isinstance(v, list):
        return "\n".join(str(x) for x in v)
    return str(v)


def load_bim_file(path: Path | str) -> SemanticModel:
    path = Path(path)
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            data = json.loads(raw.decode(enc))
            break
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    else:
        raise ValueError(f"cannot decode {path}")
    m = load_bim_dict(data)
    m.root_path = str(path)
    return m


def load_bim_dict(data: dict, source_format: str = "bim") -> SemanticModel:
    model_json = data.get("model", data)
    model = SemanticModel(
        name=data.get("name") or model_json.get("name") or "Model",
        source_format=source_format,
        compatibility_level=data.get("compatibilityLevel"),
        discourage_implicit_measures=bool(model_json.get("discourageImplicitMeasures")),
    )
    for tj in model_json.get("tables", []):
        t = Table(
            name=tj["name"],
            is_hidden=bool(tj.get("isHidden")),
            is_private=bool(tj.get("isPrivate")),
            data_category=tj.get("dataCategory"),
            description=_expr(tj.get("description")),
        )
        for cj in tj.get("columns", []):
            is_calc = cj.get("type") == "calculated" or "expression" in cj
            col = Column(
                table=t.name,
                name=cj["name"],
                data_type=cj.get("dataType"),
                expression=_expr(cj.get("expression")) if is_calc else None,
                source_column=cj.get("sourceColumn"),
                is_hidden=bool(cj.get("isHidden")),
                is_key=bool(cj.get("isKey")),
                sort_by_column=cj.get("sortByColumn"),
                summarize_by=cj.get("summarizeBy"),
                display_folder=cj.get("displayFolder"),
                data_category=cj.get("dataCategory"),
                is_name_inferred=bool(cj.get("isNameInferred")),
                is_row_number=cj.get("type") == "rowNumber",
            )
            if col.is_row_number:
                continue
            alt = cj.get("alternateOf") or {}
            if alt.get("baseColumn"):
                bc = alt["baseColumn"]
                if isinstance(bc, dict):
                    col.alternate_of = (bc.get("table"), bc.get("column"))
                else:  # "'Sales'[Amount]" / "Sales.Amount"
                    m = re.match(r"^\s*'?(.+?)'?\s*(?:\[(.+)\]|\.(.+))\s*$", str(bc))
                    if m:
                        col.alternate_of = (m.group(1), m.group(2) or m.group(3))
            elif alt.get("baseTable"):
                col.alternate_of = (alt["baseTable"], None)
            for g in (cj.get("relatedColumnDetails") or {}).get("groupByColumns", []):
                col.group_by_columns.append(g.get("groupingColumn"))
            for v in cj.get("variations", []):
                dh = v.get("defaultHierarchy") or {}
                if dh.get("table") and dh.get("hierarchy"):
                    col.variation_hierarchy = (dh["table"], dh["hierarchy"])
                col.variation_relationship = v.get("relationship")
            if any(ep.get("name") == "ParameterMetadata" for ep in cj.get("extendedProperties", [])):
                t.has_parameter_metadata = True
            t.columns[col.name] = col
        for mj in tj.get("measures", []):
            kpi = mj.get("kpi") or {}
            t.measures[mj["name"]] = Measure(
                table=t.name,
                name=mj["name"],
                expression=_expr(mj.get("expression")) or "",
                format_string=mj.get("formatString"),
                format_string_expression=_expr((mj.get("formatStringDefinition") or {}).get("expression")),
                detail_rows_expression=_expr((mj.get("detailRowsDefinition") or {}).get("expression")),
                kpi_expressions=[
                    e for e in (_expr(kpi.get(k)) for k in ("targetExpression", "statusExpression", "trendExpression")) if e
                ],
                display_folder=mj.get("displayFolder"),
                description=_expr(mj.get("description")),
                is_hidden=bool(mj.get("isHidden")),
            )
        for hj in tj.get("hierarchies", []):
            h = Hierarchy(table=t.name, name=hj["name"], is_hidden=bool(hj.get("isHidden")))
            for lv in sorted(hj.get("levels", []), key=lambda x: x.get("ordinal", 0)):
                h.levels.append(HierarchyLevel(lv["name"], lv.get("column", lv["name"])))
            t.hierarchies[h.name] = h
        for pj in tj.get("partitions", []):
            src = pj.get("source") or {}
            t.partitions.append(
                Partition(
                    name=pj.get("name", t.name),
                    kind=src.get("type", "m"),
                    mode=pj.get("mode"),
                    source=_expr(src.get("expression") or src.get("query")),
                    expression_source=src.get("expressionSource"),
                )
            )
        rp = tj.get("refreshPolicy") or {}
        for key in ("sourceExpression", "pollingExpression"):
            if rp.get(key):
                t.m_sources.append(_expr(rp[key]))
        cg = tj.get("calculationGroup")
        if cg:
            t.is_calculation_group = True
            for ij in cg.get("calculationItems", []):
                t.calculation_items[ij["name"]] = CalculationItem(
                    table=t.name,
                    name=ij["name"],
                    expression=_expr(ij.get("expression")) or "",
                    format_string_expression=_expr((ij.get("formatStringDefinition") or {}).get("expression")),
                    ordinal=ij.get("ordinal"),
                )
        model.tables[t.name] = t

    for rj in model_json.get("relationships", []):
        model.relationships.append(
            Relationship(
                name=rj.get("name", ""),
                from_table=rj["fromTable"],
                from_column=rj["fromColumn"],
                to_table=rj["toTable"],
                to_column=rj["toColumn"],
                is_active=rj.get("isActive", True),
                cross_filtering=rj.get("crossFilteringBehavior", "oneDirection"),
                from_cardinality=rj.get("fromCardinality", "many"),
                to_cardinality=rj.get("toCardinality", "one"),
                security_filtering=rj.get("securityFilteringBehavior"),
            )
        )
    for rj in model_json.get("roles", []):
        role = Role(name=rj["name"], model_permission=rj.get("modelPermission"))
        for tp in rj.get("tablePermissions", []):
            perm = TablePermission(
                table=tp["name"],
                filter_expression=_expr(tp.get("filterExpression")),
                metadata_permission=tp.get("metadataPermission"),
            )
            for cp in tp.get("columnPermissions", []):
                perm.column_permissions[cp["name"]] = cp.get("metadataPermission", "")
            role.table_permissions.append(perm)
        role.members = [m.get("memberName", "") for m in rj.get("members", [])]
        model.roles.append(role)
    for pj in model_json.get("perspectives", []):
        p = Perspective(name=pj["name"])
        for pt in pj.get("tables", []):
            p.tables[pt["name"]] = {
                "columns": [c["name"] for c in pt.get("columns", [])],
                "measures": [c["name"] for c in pt.get("measures", [])],
                "hierarchies": [c["name"] for c in pt.get("hierarchies", [])],
            }
        model.perspectives.append(p)
    for ej in model_json.get("expressions", []):
        expr = _expr(ej.get("expression")) or ""
        model.expressions[ej["name"]] = NamedExpression(
            name=ej["name"],
            kind=ej.get("kind", "m"),
            expression=expr,
            is_parameter="IsParameterQuery=true" in expr.replace(" ", ""),
            query_group=ej.get("queryGroup"),
        )
    for fj in model_json.get("functions", []):
        model.functions[fj["name"]] = DaxFunction(fj["name"], _expr(fj.get("expression")) or "")
    model.cultures = [c.get("name", "") for c in model_json.get("cultures", [])]
    return model
