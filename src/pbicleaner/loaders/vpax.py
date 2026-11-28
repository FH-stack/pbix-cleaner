"""``.vpax`` files (VertiPaq Analyzer export from DAX Studio, Bravo or Tabular Editor).

A .vpax is a zip with ``Model.bim`` (TOM JSON, when "include TOM" was ticked,
the default), ``DaxModel.json`` (model + statistics) and ``DaxVpaView.json``
(sizes). It is the easiest way to audit a .pbix on a PC where nothing can talk
to Power BI Desktop directly.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from ..model import graph as g
from ..model.semantic import SemanticModel
from .bim import load_bim_dict


def _read_json(z: zipfile.ZipFile, name: str) -> Any:
    raw = z.read(name)
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, ValueError):
            continue
    raise ValueError(f"{name}: encodage illisible")


def _name(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get("Name") or v.get("name") or "")
    return str(v or "")


def _expr(v: Any):
    if isinstance(v, dict):
        return v.get("Expression") or v.get("expression")
    return v


def _bim_from_daxmodel(dm: dict) -> dict:
    """Best-effort conversion of DaxModel.json (when Model.bim is absent)."""
    tables = []
    for t in dm.get("Tables", []):
        tname = _name(t.get("TableName"))
        cols, measures = [], []
        for c in t.get("Columns", []):
            cname = _name(c.get("ColumnName"))
            if not cname or cname.startswith("RowNumber-"):
                continue
            col = {"name": cname, "dataType": str(c.get("DataType") or "").lower() or None,
                   "isHidden": bool(c.get("IsHidden"))}
            ex = _expr(c.get("ColumnExpression"))
            if ex:
                col["type"], col["expression"] = "calculated", ex
            cols.append({k: v for k, v in col.items() if v is not None})
        for m in t.get("Measures", []):
            measures.append({"name": _name(m.get("MeasureName")), "expression": _expr(m.get("MeasureExpression")) or "",
                             "isHidden": bool(m.get("IsHidden")), "displayFolder": m.get("DisplayFolder")})
        tj = {"name": tname, "columns": cols, "measures": measures, "isHidden": bool(t.get("IsHidden"))}
        ex = _expr(t.get("TableExpression"))
        if ex:
            tj["partitions"] = [{"name": tname, "source": {"type": "calculated", "expression": ex}}]
        tables.append(tj)
    rels = []
    for r in dm.get("Relationships", []):
        rels.append({
            "name": _name(r.get("Name")) or f"{_name(r.get('FromTableName'))}-{_name(r.get('ToTableName'))}",
            "fromTable": _name(r.get("FromTableName")), "fromColumn": _name(r.get("FromColumnName")),
            "toTable": _name(r.get("ToTableName")), "toColumn": _name(r.get("ToColumnName")),
            "isActive": r.get("IsActive", True),
            "crossFilteringBehavior": "bothDirections" if "both" in str(r.get("CrossFilteringBehavior", "")).lower() else "oneDirection",
        })
    roles = []
    for ro in dm.get("Roles", []):
        roles.append({"name": _name(ro.get("RoleName")), "tablePermissions": [
            {"name": _name(tp.get("Table")), "filterExpression": _expr(tp.get("FilterExpression"))}
            for tp in ro.get("TablePermissions", [])]})
    return {"name": _name(dm.get("ModelName")) or "Model", "model": {"tables": tables, "relationships": rels, "roles": roles}}


def _sizes(view: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in view.get("Columns", []):
        t, n = c.get("TableName"), c.get("ColumnName")
        if t and n and not str(n).startswith("RowNumber-"):
            out[g.column_id(t, n)] = int(c.get("TotalSize") or 0)
    for t in view.get("Tables", []):
        if t.get("TableName"):
            out[g.table_id(t["TableName"])] = int(t.get("TableSize") or 0)
    return out


def load_vpax(path: Path | str) -> SemanticModel:
    path = Path(path)
    with zipfile.ZipFile(path) as z:
        names = {n.lower(): n for n in z.namelist()}
        if "model.bim" in names:
            m = load_bim_dict(_read_json(z, names["model.bim"]), source_format="vpax")
        elif "daxmodel.json" in names:
            m = load_bim_dict(_bim_from_daxmodel(_read_json(z, names["daxmodel.json"])), source_format="vpax")
            m.warnings.append("VPAX sans Model.bim : modèle reconstruit depuis DaxModel.json (RLS et "
                              "propriétés avancées possiblement incomplètes)")
        else:
            raise ValueError(f"{path.name} : ni Model.bim ni DaxModel.json, ce n'est pas un .vpax valide")
        if "daxvpaview.json" in names:
            try:
                m.sizes = _sizes(_read_json(z, names["daxvpaview.json"]))
            except ValueError:
                pass
    if m.name in ("Model", "", "SemanticModel"):
        m.name = path.stem
    m.root_path = str(path)
    return m
