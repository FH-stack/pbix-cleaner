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


def _cardinality(view: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in view.get("Columns", []):
        t, n = c.get("TableName"), c.get("ColumnName")
        card = c.get("ColumnCardinality")
        if t and n and card is not None and not str(n).startswith("RowNumber-"):
            try:
                out[g.column_id(t, n)] = int(card)
            except (TypeError, ValueError):
                pass
    return out


def read_vpax_stats(path: Path | str) -> tuple[dict[str, int], dict[str, int]]:
    """(sizes, cardinalities) of a .vpax, keyed by node id."""
    with zipfile.ZipFile(path) as z:
        names = {n.lower(): n for n in z.namelist()}
        if "daxvpaview.json" not in names:
            raise ValueError(f"{Path(path).name} : pas de DaxVpaView.json (statistiques absentes du .vpax)")
        view = _read_json(z, names["daxvpaview.json"])
    return _sizes(view), _cardinality(view)


def attach_vpax_sizes(project, vpax: Path | str) -> None:
    """Combine an offline analysis (.pbip) with the sizes of a .vpax exported from the same model."""
    if project.model is None:
        project.warnings.append("fichier .vpax ignoré : aucun modèle chargé")
        return
    try:
        sizes, cards = read_vpax_stats(vpax)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        project.warnings.append(f"fichier .vpax illisible : {exc}")
        return
    model = project.model
    matched_sizes: dict[str, int] = {}
    matched_cards: dict[str, int] = {}
    cols = 0
    missing = 0
    for nid, size in sizes.items():
        kind, rest = nid.split(":", 1)
        if kind == g.COLUMN:
            cols += 1
            tname, cname = rest[:-1].rsplit("[", 1)
            c = model.find_column(tname, cname)
            if c is None:
                missing += 1
                continue
            key = g.column_id(c.table, c.name)
            matched_sizes[key] = size
            if nid in cards:
                matched_cards[key] = cards[nid]
        elif kind == g.TABLE:
            t = model.find_table(rest)
            if t is not None:
                matched_sizes[g.table_id(t.name)] = size
    model.sizes = matched_sizes
    model.cardinality = matched_cards
    project.vpax = str(vpax)
    if cols and missing:
        project.warnings.append(
            f"fichier .vpax : {missing} colonne(s) sur {cols} absentes du projet (export d'une autre version du "
            "modèle ?). Leurs tailles sont ignorées.")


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
                view = _read_json(z, names["daxvpaview.json"])
                m.sizes = _sizes(view)
                m.cardinality = _cardinality(view)
            except ValueError:
                pass
    if m.name in ("Model", "", "SemanticModel"):
        m.name = path.stem
    m.root_path = str(path)
    return m
