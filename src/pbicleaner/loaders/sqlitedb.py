"""Read the model of a .pbix open in Power BI Desktop straight from its workspace files.

Power BI Desktop's local engine keeps the model definition of the open file in a
SQLite database, ``metadata.sqlitedb``, inside its workspace folder::

    %LOCALAPPDATA%\\Microsoft\\Power BI Desktop\\AnalysisServicesWorkspaces\\<ws>\\Data\\<guid>.<n>.db\\
    %USERPROFILE%\\Microsoft\\Power BI Desktop Store App\\AnalysisServicesWorkspaces\\<ws>\\Data\\<guid>.<n>.db\\

Reading it needs neither PowerShell nor the TOM DLLs, only Python's ``sqlite3``,
so it works where PowerShell is restricted (Device Guard / WDAC
ConstrainedLanguage) and with the Microsoft Store version of Desktop, whose
program folder cannot be read. We copy the file first (the engine keeps it
open) and rebuild a TMSL database dict (same shape as ``model.bim``) from the
engine's tables. It is read-only: changes still go through TOM (``live.py``).
"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Optional

# TOM enum values as stored in metadata.sqlitedb
DATA_TYPES = {1: "automatic", 2: "string", 6: "int64", 8: "double", 9: "dateTime", 10: "decimal",
              11: "boolean", 17: "binary", 19: "unknown", 20: "variant"}
SUMMARIZE = {1: "default", 2: "none", 3: "sum", 4: "min", 5: "max", 6: "count", 7: "average", 8: "distinctCount"}
CROSS_FILTER = {1: "oneDirection", 2: "bothDirections", 3: "automatic"}
SECURITY_FILTER = {1: "oneDirection", 2: "bothDirections", 3: "none"}
CARDINALITY = {0: "none", 1: "one", 2: "many"}
PARTITION_TYPES = {1: "query", 2: "calculated", 3: "none", 4: "m", 5: "entity", 6: "policyRange",
                   7: "calculationGroup", 8: "inferred", 9: "parquet"}
PARTITION_MODES = {0: "import", 1: "directQuery", 2: "default", 3: "push", 4: "dual", 5: "directLake"}
MODEL_PERMISSION = {1: "none", 2: "read", 3: "readRefresh", 4: "refresh", 5: "administrator"}
METADATA_PERMISSION = {1: "default", 2: "none", 3: "read"}
EXPRESSION_KINDS = {0: "m", 1: "dax"}
COLUMN_TYPES = {1: "data", 2: "calculated", 3: "rowNumber", 4: "calculatedTableColumn"}
# Annotation.ObjectType
OBJ_MODEL, OBJ_TABLE, OBJ_COLUMN, OBJ_MEASURE, OBJ_HIERARCHY, OBJ_EXPRESSION = 1, 3, 4, 8, 9, 41
SYSTEM_TABLE_FLAG = 1  # H$ / R$ / U$ internal tables


def find_metadata(data_dir: Path | str) -> Optional[Path]:
    """Return the metadata.sqlitedb of the (single) model database in a workspace ``Data`` folder."""
    data_dir = Path(data_dir)
    if data_dir.name.lower() != "data" and (data_dir / "Data").is_dir():
        data_dir = data_dir / "Data"
    try:
        cands = [p / "metadata.sqlitedb" for p in data_dir.iterdir()
                 if p.is_dir() and p.name.lower().endswith(".db")]
    except OSError:
        return None
    cands = [c for c in cands if c.is_file()]
    if not cands:
        return None
    return max(cands, key=lambda c: c.stat().st_mtime)


def read_metadata(path: Path | str) -> tuple[dict, dict[str, int]]:
    """Copy and read a metadata.sqlitedb -> (TMSL database dict, {node_id: dictionary size})."""
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix="pbicleaner_sqlite_") as tmp:
        copy = Path(tmp) / "metadata.sqlitedb"
        shutil.copyfile(path, copy)
        for suffix in ("-journal", "-wal"):
            side = path.with_name(path.name + suffix)
            if side.is_file():
                shutil.copyfile(side, copy.with_name(copy.name + suffix))
        con = sqlite3.connect(str(copy))
        try:
            con.row_factory = sqlite3.Row
            return _convert(con)
        finally:
            con.close()


def _rows(con: sqlite3.Connection, sql: str, *args) -> list[sqlite3.Row]:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # table/column absent in an older engine
        return []


def _set(d: dict, key: str, value) -> None:
    if value not in (None, ""):
        d[key] = value


def _convert(con: sqlite3.Connection) -> tuple[dict, dict[str, int]]:
    from ..model import graph as g

    model_row = (_rows(con, "SELECT * FROM Model") or [None])[0]
    ann: dict[tuple[int, int], list[dict]] = {}
    for r in _rows(con, "SELECT ObjectID, ObjectType, Name, Value FROM Annotation ORDER BY ID"):
        ann.setdefault((r["ObjectType"], r["ObjectID"]), []).append({"name": r["Name"], "value": r["Value"] or ""})

    def annotate(d: dict, otype: int, oid: int) -> None:
        if (otype, oid) in ann:
            d["annotations"] = ann[(otype, oid)]

    tables: dict[int, dict] = {}
    table_names: dict[int, str] = {}
    for r in _rows(con, "SELECT * FROM [Table] ORDER BY ID"):
        if (r["SystemFlags"] or 0) & SYSTEM_TABLE_FLAG:
            continue
        t = {"name": r["Name"], "columns": [], "measures": [], "hierarchies": [], "partitions": []}
        if r["IsHidden"]:
            t["isHidden"] = True
        if r["IsPrivate"]:
            t["isPrivate"] = True
        if "ShowAsVariationsOnly" in r.keys() and r["ShowAsVariationsOnly"]:
            t["showAsVariationsOnly"] = True
        _set(t, "dataCategory", r["DataCategory"])
        _set(t, "description", r["Description"])
        if "LineageTag" in r.keys():
            _set(t, "lineageTag", r["LineageTag"])
        annotate(t, OBJ_TABLE, r["ID"])
        tables[r["ID"]] = t
        table_names[r["ID"]] = r["Name"]

    col_names: dict[int, tuple[int, str]] = {}
    col_dicts: dict[int, dict] = {}
    col_rows = _rows(con, "SELECT * FROM [Column] ORDER BY TableID, ID")
    for r in col_rows:
        name = r["ExplicitName"] or r["InferredName"]
        if r["TableID"] in tables and name:
            col_names[r["ID"]] = (r["TableID"], name)
    for r in col_rows:
        if r["ID"] not in col_names:
            continue
        ctype = COLUMN_TYPES.get(r["Type"], "data")
        if ctype == "rowNumber":
            continue
        tid, name = col_names[r["ID"]]
        c: dict = {"name": name}
        if ctype != "data":
            c["type"] = ctype
        if not r["ExplicitName"]:
            c["isNameInferred"] = True
        dt = r["ExplicitDataType"]
        if dt in (None, 1, 19):
            dt = r["InferredDataType"] or dt
        _set(c, "dataType", DATA_TYPES.get(dt))
        if ctype == "calculated":
            c["expression"] = r["Expression"] or ""
        _set(c, "sourceColumn", r["SourceColumn"])
        for key, col in (("isHidden", "IsHidden"), ("isKey", "IsKey"), ("isUnique", "IsUnique")):
            if r[col]:
                c[key] = True
        if r["IsNullable"] == 0:
            c["isNullable"] = False
        _set(c, "dataCategory", r["DataCategory"])
        _set(c, "description", r["Description"])
        _set(c, "formatString", r["FormatString"])
        _set(c, "displayFolder", r["DisplayFolder"])
        if r["SummarizeBy"] not in (None, 1):
            c["summarizeBy"] = SUMMARIZE.get(r["SummarizeBy"], "default")
        if r["SortByColumnID"] in col_names:
            c["sortByColumn"] = col_names[r["SortByColumnID"]][1]
        if "LineageTag" in r.keys():
            _set(c, "lineageTag", r["LineageTag"])
        annotate(c, OBJ_COLUMN, r["ID"])
        tables[tid]["columns"].append(c)
        col_dicts[r["ID"]] = c

    for r in _rows(con, "SELECT * FROM Measure ORDER BY TableID, ID"):
        if r["TableID"] not in tables:
            continue
        m: dict = {"name": r["Name"], "expression": r["Expression"] or ""}
        _set(m, "formatString", r["FormatString"])
        _set(m, "displayFolder", r["DisplayFolder"])
        _set(m, "description", r["Description"])
        _set(m, "dataCategory", r["DataCategory"])
        if r["IsHidden"]:
            m["isHidden"] = True
        if "LineageTag" in r.keys():
            _set(m, "lineageTag", r["LineageTag"])
        for fs in _rows(con, "SELECT Expression FROM FormatStringDefinition WHERE ObjectType = ? AND ObjectID = ?",
                        OBJ_MEASURE, r["ID"]):
            m["formatStringDefinition"] = {"expression": fs["Expression"] or ""}
        if "DetailRowsDefinitionID" in r.keys() and r["DetailRowsDefinitionID"]:
            for dr in _rows(con, "SELECT Expression FROM DetailRowsDefinition WHERE ID = ?", r["DetailRowsDefinitionID"]):
                m["detailRowsDefinition"] = {"expression": dr["Expression"] or ""}
        if r["KPIID"]:
            for k in _rows(con, "SELECT * FROM KPI WHERE ID = ?", r["KPIID"]):
                kpi = {}
                for key, col in (("targetExpression", "TargetExpression"), ("statusExpression", "StatusExpression"),
                                 ("trendExpression", "TrendExpression")):
                    _set(kpi, key, k[col])
                m["kpi"] = kpi
        annotate(m, OBJ_MEASURE, r["ID"])
        tables[r["TableID"]]["measures"].append(m)

    hier_names: dict[int, tuple[int, str]] = {}
    for r in _rows(con, "SELECT * FROM Hierarchy ORDER BY TableID, ID"):
        if r["TableID"] not in tables:
            continue
        h: dict = {"name": r["Name"], "levels": []}
        if r["IsHidden"]:
            h["isHidden"] = True
        _set(h, "displayFolder", r["DisplayFolder"])
        if "LineageTag" in r.keys():
            _set(h, "lineageTag", r["LineageTag"])
        for lv in _rows(con, "SELECT * FROM Level WHERE HierarchyID = ? ORDER BY Ordinal", r["ID"]):
            level = {"name": lv["Name"], "ordinal": lv["Ordinal"]}
            if lv["ColumnID"] in col_names:
                level["column"] = col_names[lv["ColumnID"]][1]
            if "LineageTag" in lv.keys():
                _set(level, "lineageTag", lv["LineageTag"])
            h["levels"].append(level)
        annotate(h, OBJ_HIERARCHY, r["ID"])
        tables[r["TableID"]]["hierarchies"].append(h)
        hier_names[r["ID"]] = (r["TableID"], r["Name"])

    query_groups = {r["ID"]: r["Folder"] for r in _rows(con, "SELECT ID, Folder FROM QueryGroup")}
    expr_names = {r["ID"]: r["Name"] for r in _rows(con, "SELECT ID, Name FROM Expression")}
    for r in _rows(con, "SELECT * FROM Partition ORDER BY TableID, ID"):
        if r["TableID"] not in tables:
            continue
        kind = PARTITION_TYPES.get(r["Type"], "m")
        src: dict = {"type": kind}
        if kind in ("m", "calculated", "policyRange"):
            src["expression"] = r["QueryDefinition"] or ""
        elif kind == "query":
            src["query"] = r["QueryDefinition"] or ""
        elif kind == "entity":
            _set(src, "entityName", r["QueryDefinition"])
            if "ExpressionSourceID" in r.keys() and r["ExpressionSourceID"] in expr_names:
                src["expressionSource"] = expr_names[r["ExpressionSourceID"]]
        p: dict = {"name": r["Name"], "mode": PARTITION_MODES.get(r["Mode"], "import"), "source": src}
        if "QueryGroupID" in r.keys() and r["QueryGroupID"] in query_groups:
            p["queryGroup"] = query_groups[r["QueryGroupID"]]
        tables[r["TableID"]]["partitions"].append(p)

    for r in _rows(con, "SELECT * FROM CalculationGroup"):
        if r["TableID"] not in tables:
            continue
        cg: dict = {"precedence": r["Precedence"] or 0, "calculationItems": []}
        for it in _rows(con, "SELECT * FROM CalculationItem WHERE CalculationGroupID = ? ORDER BY Ordinal, ID", r["ID"]):
            item: dict = {"name": it["Name"], "expression": it["Expression"] or ""}
            if it["Ordinal"] is not None and it["Ordinal"] >= 0:
                item["ordinal"] = it["Ordinal"]
            if it["FormatStringDefinitionID"]:
                for fs in _rows(con, "SELECT Expression FROM FormatStringDefinition WHERE ID = ?",
                                it["FormatStringDefinitionID"]):
                    item["formatStringDefinition"] = {"expression": fs["Expression"] or ""}
            cg["calculationItems"].append(item)
        tables[r["TableID"]]["calculationGroup"] = cg

    rels = []
    rel_names: dict[int, str] = {}
    for r in _rows(con, "SELECT * FROM Relationship ORDER BY ID"):
        if r["FromColumnID"] not in col_names or r["ToColumnID"] not in col_names:
            continue
        rel: dict = {
            "name": r["Name"],
            "fromTable": table_names[r["FromTableID"]], "fromColumn": col_names[r["FromColumnID"]][1],
            "toTable": table_names[r["ToTableID"]], "toColumn": col_names[r["ToColumnID"]][1],
        }
        if not r["IsActive"]:
            rel["isActive"] = False
        cf = CROSS_FILTER.get(r["CrossFilteringBehavior"], "oneDirection")
        if cf != "oneDirection":
            rel["crossFilteringBehavior"] = cf
        if CARDINALITY.get(r["FromCardinality"]) == "one":
            rel["fromCardinality"] = "one"
        if CARDINALITY.get(r["ToCardinality"]) == "many":
            rel["toCardinality"] = "many"
        sf = SECURITY_FILTER.get(r["SecurityFilteringBehavior"])
        if sf and sf != "oneDirection":
            rel["securityFilteringBehavior"] = sf
        if r["JoinOnDateBehavior"] == 2:
            rel["joinOnDateBehavior"] = "datePartOnly"
        if r["RelyOnReferentialIntegrity"]:
            rel["relyOnReferentialIntegrity"] = True
        rels.append(rel)
        rel_names[r["ID"]] = r["Name"]

    for r in _rows(con, "SELECT * FROM Variation ORDER BY ID"):
        c = col_dicts.get(r["ColumnID"])
        if c is None:
            continue
        v: dict = {"name": r["Name"]}
        if r["RelationshipID"] in rel_names:
            v["relationship"] = rel_names[r["RelationshipID"]]
        if r["DefaultHierarchyID"] in hier_names:
            tid, hname = hier_names[r["DefaultHierarchyID"]]
            v["defaultHierarchy"] = {"table": table_names[tid], "hierarchy": hname}
        if r["IsDefault"]:
            v["isDefault"] = True
        c.setdefault("variations", []).append(v)

    for r in _rows(con, "SELECT * FROM ExtendedProperty"):
        if r["ObjectType"] == OBJ_COLUMN and r["ObjectID"] in col_dicts:
            col_dicts[r["ObjectID"]].setdefault("extendedProperties", []).append(
                {"type": "json", "name": r["Name"], "value": r["Value"]})

    roles = []
    for r in _rows(con, "SELECT * FROM Role ORDER BY ID"):
        role: dict = {"name": r["Name"], "modelPermission": MODEL_PERMISSION.get(r["ModelPermission"], "read")}
        perms = []
        for tp in _rows(con, "SELECT * FROM TablePermission WHERE RoleID = ?", r["ID"]):
            if tp["TableID"] not in table_names:
                continue
            perm: dict = {"name": table_names[tp["TableID"]]}
            _set(perm, "filterExpression", tp["FilterExpression"])
            mp = METADATA_PERMISSION.get(tp["MetadataPermission"])
            if mp and mp != "default":
                perm["metadataPermission"] = mp
            cps = []
            for cp in _rows(con, "SELECT * FROM ColumnPermission WHERE TablePermissionID = ?", tp["ID"]):
                if cp["ColumnID"] in col_names:
                    cps.append({"name": col_names[cp["ColumnID"]][1],
                                "metadataPermission": METADATA_PERMISSION.get(cp["MetadataPermission"], "default")})
            if cps:
                perm["columnPermissions"] = cps
            perms.append(perm)
        if perms:
            role["tablePermissions"] = perms
        members = [{"memberName": m["MemberName"]}
                   for m in _rows(con, "SELECT MemberName FROM RoleMembership WHERE RoleID = ?", r["ID"])]
        if members:
            role["members"] = members
        roles.append(role)

    measure_names = {r["ID"]: r["Name"] for r in _rows(con, "SELECT ID, Name FROM Measure")}
    perspectives = []
    for r in _rows(con, "SELECT * FROM Perspective ORDER BY ID"):
        ptables = []
        for pt in _rows(con, "SELECT * FROM PerspectiveTable WHERE PerspectiveID = ?", r["ID"]):
            if pt["TableID"] not in table_names:
                continue
            ptables.append({
                "name": table_names[pt["TableID"]],
                "columns": [{"name": col_names[x["ColumnID"]][1]} for x in _rows(
                    con, "SELECT ColumnID FROM PerspectiveColumn WHERE PerspectiveTableID = ?", pt["ID"])
                    if x["ColumnID"] in col_names],
                "measures": [{"name": measure_names[x["MeasureID"]]} for x in _rows(
                    con, "SELECT MeasureID FROM PerspectiveMeasure WHERE PerspectiveTableID = ?", pt["ID"])
                    if x["MeasureID"] in measure_names],
                "hierarchies": [{"name": hier_names[x["HierarchyID"]][1]} for x in _rows(
                    con, "SELECT HierarchyID FROM PerspectiveHierarchy WHERE PerspectiveTableID = ?", pt["ID"])
                    if x["HierarchyID"] in hier_names],
            })
        perspectives.append({"name": r["Name"], "tables": ptables})

    expressions = []
    for r in _rows(con, "SELECT * FROM Expression ORDER BY ID"):
        e: dict = {"name": r["Name"], "kind": EXPRESSION_KINDS.get(r["Kind"], "m"), "expression": r["Expression"] or ""}
        _set(e, "description", r["Description"])
        if r["QueryGroupID"] in query_groups:
            e["queryGroup"] = query_groups[r["QueryGroupID"]]
        if "LineageTag" in r.keys():
            _set(e, "lineageTag", r["LineageTag"])
        annotate(e, OBJ_EXPRESSION, r["ID"])
        expressions.append(e)

    functions = [{"name": r["Name"], "expression": r["Expression"] or ""}
                 for r in _rows(con, "SELECT Name, Expression FROM Function ORDER BY ID")]

    model: dict = {"tables": list(tables.values())}
    if model_row is not None:
        _set(model, "culture", model_row["Culture"])
        if "DiscourageImplicitMeasures" in model_row.keys() and model_row["DiscourageImplicitMeasures"]:
            model["discourageImplicitMeasures"] = True
        annotate(model, OBJ_MODEL, model_row["ID"])
    for key, val in (("relationships", rels), ("roles", roles), ("perspectives", perspectives),
                     ("expressions", expressions), ("functions", functions)):
        if val:
            model[key] = val
    cultures = [{"name": r["Name"]} for r in _rows(con, "SELECT Name FROM Culture ORDER BY ID")]
    if cultures:
        model["cultures"] = cultures
    if query_groups:
        model["queryGroups"] = [{"folder": f} for f in query_groups.values()]
    compat = None
    for r in _rows(con, "SELECT * FROM DBPROPERTIES"):
        keys = r.keys()
        if len(keys) >= 2 and str(r[keys[0]]).lower() == "compatibilitylevel":
            try:
                compat = int(r[keys[1]])
            except (TypeError, ValueError):
                pass
    db: dict = {"name": (model_row["Name"] if model_row is not None else None) or "Model", "model": model}
    if compat:
        db["compatibilityLevel"] = compat

    # Sizes: dictionaries are in the metadata; data segments are not (in memory only).
    sizes: dict[str, int] = {}
    for r in _rows(con, "SELECT cs.ColumnID AS cid, ds.Size AS size FROM ColumnStorage cs "
                        "JOIN DictionaryStorage ds ON ds.ID = cs.DictionaryStorageID"):
        if r["cid"] not in col_names or not r["size"]:
            continue
        tid, cname = col_names[r["cid"]]
        sizes[g.column_id(table_names[tid], cname)] = int(r["size"])
    for nid, sz in list(sizes.items()):
        tname = nid[len(g.COLUMN) + 1:].rsplit("[", 1)[0]
        tid_key = g.table_id(tname)
        sizes[tid_key] = sizes.get(tid_key, 0) + sz
    return db, sizes
