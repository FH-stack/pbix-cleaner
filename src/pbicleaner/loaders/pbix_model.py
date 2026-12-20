"""Read the semantic model stored inside a .pbix, offline (no Power BI Desktop, no PowerShell).

``DataModel`` (in the .pbix zip) is an Analysis Services backup (ABF), most of the
time compressed with XPress9 (see ``xpress9.py``). The ABF holds the engine files;
the model definition is the ``metadata.sqlitedb`` SQLite database (one row per
table, column, measure, ...). We rebuild a TMSL database (same shape as
``model.bim`` / the ``DataModelSchema`` of a .pbit) from it, so the regular
analysis applies, and column/table sizes from the size of the engine files.
"""
from __future__ import annotations

import json
import mmap
import re
import sqlite3
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, Optional

from .xpress9 import Decoder, Xpress9Error

SIG_SINGLE = "This backup was created using XPress9 compression."
SIG_MULTI = "This backup was created using multithreaded XPrs9."
SIG_PLAIN = "STREAM_STORAGE_SIGNATURE_)!@#$%^&*("


class PbixModelError(RuntimeError):
    """Raised with a user-facing French message."""


# ---------------------------------------------------------------------------
# DataModel -> ABF -> files
# ---------------------------------------------------------------------------
def _decompress(raw: memoryview, out, progress: Optional[Callable[[float], None]] = None) -> None:
    head = bytes(raw[:102]).decode("utf-16-le", "ignore")
    if SIG_PLAIN in bytes(raw[:72]).decode("utf-16-le", "ignore"):
        out.write(raw)
        return
    total = len(raw)
    if SIG_SINGLE in head:
        dec = Decoder()  # one stream: the LZ77 history spans all chunks
        pos = 102
        while pos + 8 <= total:
            u, c = struct.unpack_from("<II", raw, pos)
            out.write(dec.decompress(raw[pos + 8:pos + 8 + c], u))
            pos += 8 + c
            if progress:
                progress(pos / total)
    elif SIG_MULTI in head:
        main_per, prefix_per, prefix_threads, main_threads, _chunk = struct.unpack_from("<5Q", raw, 102)
        pos = 102 + 40
        for threads, per in ((prefix_threads, prefix_per), (main_threads, main_per)):
            for _ in range(threads):
                dec = Decoder()  # each thread group is an independent stream
                for _ in range(per):
                    u, c = struct.unpack_from("<II", raw, pos)
                    out.write(dec.decompress(raw[pos + 8:pos + 8 + c], u))
                    pos += 8 + c
                if progress:
                    progress(pos / total)
    else:
        raise PbixModelError("Format du modèle .pbix inconnu (ni XPress9 ni sauvegarde non compressée).")


def _xml(data: bytes, enc: str = "utf-16") -> ET.Element:
    txt = data.decode(enc, "ignore").rstrip("\x00").lstrip("﻿")
    return ET.fromstring(txt)


class Abf:
    """Files of a decompressed Analysis Services backup."""

    def __init__(self, buf):
        self.buf = buf
        hdr = _xml(bytes(buf[72:0x1000]))
        off, size = int(hdr.findtext("m_cbOffsetHeader")), int(hdr.findtext("DataSize"))
        vd = ET.fromstring(bytes(buf[off:off + size]))
        stored = {}
        for e in vd.findall("BackupFile"):
            stored[e.findtext("Path")] = (int(e.findtext("m_cbOffsetHeader")), int(e.findtext("Size")))
        log_off, log_size = list(stored.values())[-1]
        log = bytes(buf[log_off:log_off + log_size])
        if hdr.findtext("ErrorCode") == "true":
            log = log[:-4]
        self.files: dict[str, tuple[int, int]] = {}
        for fg in _xml(log).findall("FileGroups/FileGroup"):
            for f in fg.findall("FileList/BackupFile"):
                sp = f.findtext("StoragePath")
                if sp in stored:
                    self.files[f.findtext("Path")] = stored[sp]

    def find(self, suffix: str) -> Optional[str]:
        return next((p for p in self.files if p.lower().endswith(suffix.lower())), None)

    def read(self, path: str) -> bytes:
        off, size = self.files[path]
        return bytes(self.buf[off:off + size])

    def size_by_name(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for p, (_, size) in self.files.items():
            out[p.rsplit("\\", 1)[-1]] = size
        return out


# ---------------------------------------------------------------------------
# metadata.sqlitedb -> TMSL
# ---------------------------------------------------------------------------
DATA_TYPES = {1: "automatic", 2: "string", 6: "int64", 8: "double", 9: "dateTime", 10: "decimal",
              11: "boolean", 17: "binary", 19: "unknown", 20: "variant"}
SUMMARIZE = {2: "none", 3: "sum", 4: "min", 5: "max", 6: "count", 7: "average", 8: "distinctCount"}
MODES = {0: "import", 1: "directQuery", 2: "default", 3: "push", 4: "dual", 5: "directLake"}
CROSS = {1: "oneDirection", 2: "bothDirections", 3: "automatic"}
CARD = {1: "one", 2: "many"}
SECURITY = {1: "oneDirection", 2: "bothDirections", 3: "none"}
MODEL_PERM = {1: "none", 2: "read", 3: "readRefresh", 4: "refresh", 5: "administrator"}
META_PERM = {1: "default", 2: "none", 3: "read"}
PBI_DS_VERSION = {0: "powerBI_V1", 1: "powerBI_V2", 2: "powerBI_V3"}
# Annotation.ObjectType
OT_MODEL, OT_TABLE, OT_COLUMN, OT_PARTITION, OT_RELATIONSHIP, OT_MEASURE, OT_HIERARCHY, OT_LEVEL = 1, 3, 4, 6, 7, 8, 9, 10
OT_EXPRESSION, OT_CALCITEM = 41, 47


class _Db:
    def __init__(self, path: str):
        self.cn = sqlite3.connect(path)
        self.cn.row_factory = sqlite3.Row
        self.tables = {r[0] for r in self.cn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def rows(self, table: str, where: str = "", args=()) -> list[sqlite3.Row]:
        if table not in self.tables:
            return []
        return self.cn.execute(f"SELECT * FROM [{table}] {where}", args).fetchall()


def _g(row: sqlite3.Row, key: str, default=None):
    try:
        v = row[key]
    except (IndexError, KeyError):
        return default
    return default if v is None else v


def tmsl_from_sqlite(path: str, name: str = "Model", compatibility_level: int = 1550) -> dict:
    db = _Db(path)
    ann: dict[tuple[int, int], list] = {}
    for a in db.rows("Annotation"):
        ann.setdefault((a["ObjectType"], a["ObjectID"]), []).append({"name": a["Name"], "value": a["Value"] or ""})

    def annotate(d: dict, ot: int, oid: int) -> dict:
        if (ot, oid) in ann:
            d["annotations"] = ann[(ot, oid)]
        return d

    tables = {t["ID"]: t for t in db.rows("Table") if _g(t, "SystemFlags", 0) != 1}
    cols = {c["ID"]: c for c in db.rows("Column")}
    col_name = {cid: _g(c, "ExplicitName") or _g(c, "InferredName") or "" for cid, c in cols.items()}
    hiers = {h["ID"]: h for h in db.rows("Hierarchy")}
    rels = {r["ID"]: r for r in db.rows("Relationship")}
    groups = {g["ID"]: g["Folder"] for g in db.rows("QueryGroup")}
    tname = {tid: t["Name"] for tid, t in tables.items()}
    for t in db.rows("Table"):
        tname.setdefault(t["ID"], t["Name"])

    def ref_col(cid) -> Optional[str]:
        return col_name.get(cid)

    model_row = (db.rows("Model") or [None])[0]
    model: dict = {}
    if model_row is not None:
        if _g(model_row, "Culture"):
            model["culture"] = model_row["Culture"]
        if _g(model_row, "DiscourageImplicitMeasures"):
            model["discourageImplicitMeasures"] = True
        if _g(model_row, "DefaultPowerBIDataSourceVersion") in PBI_DS_VERSION:
            model["defaultPowerBIDataSourceVersion"] = PBI_DS_VERSION[model_row["DefaultPowerBIDataSourceVersion"]]
        if _g(model_row, "SourceQueryCulture"):
            model["sourceQueryCulture"] = model_row["SourceQueryCulture"]
        try:
            dao = json.loads(_g(model_row, "DataAccessOptions") or "null")
            if dao:
                model["dataAccessOptions"] = dao
        except ValueError:
            pass

    by_table: dict[int, dict] = {}
    for tid, t in sorted(tables.items(), key=lambda kv: kv[0]):
        tj: dict = {"name": t["Name"]}
        for key, src in (("description", "Description"), ("dataCategory", "DataCategory"), ("lineageTag", "LineageTag"),
                         ("sourceLineageTag", "SourceLineageTag")):
            if _g(t, src):
                tj[key] = t[src]
        for key, src in (("isHidden", "IsHidden"), ("isPrivate", "IsPrivate"), ("showAsVariationsOnly", "ShowAsVariationsOnly"),
                         ("excludeFromModelRefresh", "ExcludeFromModelRefresh")):
            if _g(t, src):
                tj[key] = True
        tj["columns"], tj["partitions"], tj["measures"], tj["hierarchies"] = [], [], [], []
        by_table[tid] = annotate(tj, OT_TABLE, tid)

    variations: dict[int, list] = {}
    for v in db.rows("Variation"):
        vj = {"name": v["Name"]}
        r = rels.get(_g(v, "RelationshipID"))
        if r is not None:
            vj["relationship"] = r["Name"]
        h = hiers.get(_g(v, "DefaultHierarchyID"))
        if h is not None:
            vj["defaultHierarchy"] = {"table": tname.get(h["TableID"], ""), "hierarchy": h["Name"]}
        if _g(v, "DefaultColumnID"):
            c = cols.get(v["DefaultColumnID"])
            if c is not None:
                vj["defaultColumn"] = {"table": tname.get(c["TableID"], ""), "column": col_name[c["ID"]]}
        if _g(v, "IsDefault"):
            vj["isDefault"] = True
        variations.setdefault(v["ColumnID"], []).append(vj)
    group_by: dict[int, list] = {}
    rcd = {r["ID"]: r["ColumnID"] for r in db.rows("RelatedColumnDetails")}
    for gb in db.rows("GroupByColumn"):
        owner = rcd.get(gb["RelatedColumnDetailsID"])
        if owner is not None and ref_col(gb["GroupingColumnID"]):
            group_by.setdefault(owner, []).append({"groupingColumn": ref_col(gb["GroupingColumnID"])})

    for cid, c in sorted(cols.items(), key=lambda kv: (_g(kv[1], "DisplayOrdinal", 0), kv[0])):
        tj = by_table.get(c["TableID"])
        ctype = _g(c, "Type", 1)
        if tj is None or ctype == 3:  # RowNumber
            continue
        cj: dict = {"name": col_name[cid]}
        if ctype == 2:
            cj["type"] = "calculated"
        elif ctype == 4:
            cj["type"] = "calculatedTableColumn"
        dtype = _g(c, "ExplicitDataType", 1)
        if dtype in (1, None):
            dtype = _g(c, "InferredDataType", 1)
            if ctype in (2, 4):
                cj["isDataTypeInferred"] = True
        cj["dataType"] = DATA_TYPES.get(dtype, "string")
        if not _g(c, "ExplicitName") and _g(c, "InferredName"):
            cj["isNameInferred"] = True
        if ctype == 2:
            cj["expression"] = _g(c, "Expression", "")
        elif _g(c, "SourceColumn"):
            cj["sourceColumn"] = c["SourceColumn"]
        for key, src in (("formatString", "FormatString"), ("dataCategory", "DataCategory"), ("description", "Description"),
                         ("displayFolder", "DisplayFolder"), ("lineageTag", "LineageTag"),
                         ("sourceLineageTag", "SourceLineageTag"), ("sourceProviderType", "SourceProviderType")):
            if _g(c, src):
                cj[key] = c[src]
        for key, src in (("isHidden", "IsHidden"), ("isKey", "IsKey"), ("isUnique", "IsUnique")):
            if _g(c, src):
                cj[key] = True
        if _g(c, "IsNullable", 1) == 0:
            cj["isNullable"] = False
        if _g(c, "IsAvailableInMDX", 1) == 0:
            cj["isAvailableInMdx"] = False
        if _g(c, "SummarizeBy") in SUMMARIZE:
            cj["summarizeBy"] = SUMMARIZE[c["SummarizeBy"]]
        if _g(c, "SortByColumnID") and ref_col(c["SortByColumnID"]):
            cj["sortByColumn"] = ref_col(c["SortByColumnID"])
        if _g(c, "EncodingHint") in (1, 2):
            cj["encodingHint"] = {1: "hash", 2: "value"}[c["EncodingHint"]]
        if cid in variations:
            cj["variations"] = variations[cid]
        if cid in group_by:
            cj["relatedColumnDetails"] = {"groupByColumns": group_by[cid]}
        tj["columns"].append(annotate(cj, OT_COLUMN, cid))

    detail = {(d["ObjectType"], d["ObjectID"]): d["Expression"] for d in db.rows("DetailRowsDefinition")}
    fmt_def = {(d["ObjectType"], d["ObjectID"]): d["Expression"] for d in db.rows("FormatStringDefinition")}
    kpis = {k["MeasureID"]: k for k in db.rows("KPI")}
    for m in sorted(db.rows("Measure"), key=lambda r: r["ID"]):
        tj = by_table.get(m["TableID"])
        if tj is None:
            continue
        mj: dict = {"name": m["Name"], "expression": _g(m, "Expression", "")}
        for key, src in (("formatString", "FormatString"), ("description", "Description"), ("displayFolder", "DisplayFolder"),
                         ("dataCategory", "DataCategory"), ("lineageTag", "LineageTag"), ("sourceLineageTag", "SourceLineageTag")):
            if _g(m, src):
                mj[key] = m[src]
        if _g(m, "IsHidden"):
            mj["isHidden"] = True
        if (OT_MEASURE, m["ID"]) in detail:
            mj["detailRowsDefinition"] = {"expression": detail[(OT_MEASURE, m["ID"])]}
        if (OT_MEASURE, m["ID"]) in fmt_def:
            mj["formatStringDefinition"] = {"expression": fmt_def[(OT_MEASURE, m["ID"])]}
        k = kpis.get(m["ID"])
        if k is not None:
            kj = {}
            for key, src in (("targetExpression", "TargetExpression"), ("targetFormatString", "TargetFormatString"),
                             ("statusGraphic", "StatusGraphic"), ("statusExpression", "StatusExpression"),
                             ("trendGraphic", "TrendGraphic"), ("trendExpression", "TrendExpression"),
                             ("description", "Description")):
                if _g(k, src):
                    kj[key] = k[src]
            mj["kpi"] = kj
        tj["measures"].append(annotate(mj, OT_MEASURE, m["ID"]))

    levels: dict[int, list] = {}
    for lv in db.rows("Level"):
        lj = {"name": lv["Name"], "ordinal": lv["Ordinal"], "column": ref_col(lv["ColumnID"]) or lv["Name"]}
        if _g(lv, "LineageTag"):
            lj["lineageTag"] = lv["LineageTag"]
        levels.setdefault(lv["HierarchyID"], []).append(annotate(lj, OT_LEVEL, lv["ID"]))
    for hid, h in sorted(hiers.items()):
        tj = by_table.get(h["TableID"])
        if tj is None:
            continue
        hj: dict = {"name": h["Name"]}
        for key, src in (("description", "Description"), ("displayFolder", "DisplayFolder"), ("lineageTag", "LineageTag")):
            if _g(h, src):
                hj[key] = h[src]
        if _g(h, "IsHidden"):
            hj["isHidden"] = True
        hj["levels"] = sorted(levels.get(hid, []), key=lambda x: x["ordinal"])
        tj["hierarchies"].append(annotate(hj, OT_HIERARCHY, hid))

    for p in sorted(db.rows("Partition"), key=lambda r: r["ID"]):
        tj = by_table.get(p["TableID"])
        if tj is None:
            continue
        ptype = _g(p, "Type", 4)
        query = _g(p, "QueryDefinition", "")
        if ptype == 2:
            src = {"type": "calculated", "expression": query}
        elif ptype == 7:
            src = {"type": "calculationGroup"}
        elif ptype == 6:
            src = {"type": "policyRange", "start": _g(p, "RangeStart"), "end": _g(p, "RangeEnd")}
        elif ptype == 5:
            src = {"type": "entity", "entityName": query}
        elif ptype == 1:
            src = {"type": "query", "query": query}
        else:
            src = {"type": "m", "expression": query}
        pj: dict = {"name": p["Name"]}
        if _g(p, "Mode") in MODES and _g(p, "Mode") != 2:
            pj["mode"] = MODES[p["Mode"]]
        if _g(p, "QueryGroupID") in groups:
            pj["queryGroup"] = groups[p["QueryGroupID"]]
        pj["source"] = src
        tj["partitions"].append(annotate(pj, OT_PARTITION, p["ID"]))

    calc_groups = {g["TableID"]: g for g in db.rows("CalculationGroup")}
    items: dict[int, list] = {}
    for it in db.rows("CalculationItem"):
        ij: dict = {"name": it["Name"], "expression": _g(it, "Expression", "")}
        if _g(it, "Ordinal") is not None:
            ij["ordinal"] = it["Ordinal"]
        if (OT_CALCITEM, it["ID"]) in fmt_def:
            ij["formatStringDefinition"] = {"expression": fmt_def[(OT_CALCITEM, it["ID"])]}
        items.setdefault(it["CalculationGroupID"], []).append(ij)
    for tid, g in calc_groups.items():
        if tid in by_table:
            cg = {"calculationItems": sorted(items.get(g["ID"], []), key=lambda x: x.get("ordinal", 0))}
            if _g(g, "Precedence"):
                cg["precedence"] = g["Precedence"]
            by_table[tid]["calculationGroup"] = cg

    for tj in by_table.values():
        for key in ("measures", "hierarchies"):
            if not tj[key]:
                del tj[key]
    model["tables"] = list(by_table.values())

    relationships = []
    for rid, r in sorted(rels.items()):
        if r["FromTableID"] not in tables or r["ToTableID"] not in tables:
            continue
        rj: dict = {"name": r["Name"]}
        if not _g(r, "IsActive", 1):
            rj["isActive"] = False
        if _g(r, "CrossFilteringBehavior") == 2:
            rj["crossFilteringBehavior"] = "bothDirections"
        elif _g(r, "CrossFilteringBehavior") == 3:
            rj["crossFilteringBehavior"] = "automatic"
        rj.update({"fromTable": tname[r["FromTableID"]], "fromColumn": ref_col(r["FromColumnID"]),
                   "toTable": tname[r["ToTableID"]], "toColumn": ref_col(r["ToColumnID"])})
        if _g(r, "FromCardinality") == 1:
            rj["fromCardinality"] = "one"
        if _g(r, "ToCardinality") == 2:
            rj["toCardinality"] = "many"
        if _g(r, "JoinOnDateBehavior") == 2:
            rj["joinOnDateBehavior"] = "datePartOnly"
        if _g(r, "RelyOnReferentialIntegrity"):
            rj["relyOnReferentialIntegrity"] = True
        if _g(r, "SecurityFilteringBehavior") in (2, 3):
            rj["securityFilteringBehavior"] = SECURITY[r["SecurityFilteringBehavior"]]
        relationships.append(annotate(rj, OT_RELATIONSHIP, rid))
    if relationships:
        model["relationships"] = relationships

    roles = []
    tperms: dict[int, list] = {}
    cperms: dict[int, list] = {}
    for cp in db.rows("ColumnPermission"):
        cperms.setdefault(cp["TablePermissionID"], []).append(
            {"name": ref_col(cp["ColumnID"]), "metadataPermission": META_PERM.get(_g(cp, "MetadataPermission", 1), "default")})
    for tp in db.rows("TablePermission"):
        tpj: dict = {"name": tname.get(tp["TableID"], "")}
        if _g(tp, "FilterExpression"):
            tpj["filterExpression"] = tp["FilterExpression"]
        if _g(tp, "MetadataPermission") == 2:
            tpj["metadataPermission"] = "none"
        if tp["ID"] in cperms:
            tpj["columnPermissions"] = cperms[tp["ID"]]
        tperms.setdefault(tp["RoleID"], []).append(tpj)
    members: dict[int, list] = {}
    for m in db.rows("RoleMembership"):
        mj = {"memberName": m["MemberName"]}
        if _g(m, "IdentityProvider"):
            mj["identityProvider"] = m["IdentityProvider"]
        members.setdefault(m["RoleID"], []).append(mj)
    for r in db.rows("Role"):
        rj = {"name": r["Name"], "modelPermission": MODEL_PERM.get(_g(r, "ModelPermission", 2), "read")}
        if _g(r, "Description"):
            rj["description"] = r["Description"]
        if r["ID"] in members:
            rj["members"] = members[r["ID"]]
        if r["ID"] in tperms:
            rj["tablePermissions"] = tperms[r["ID"]]
        roles.append(rj)
    if roles:
        model["roles"] = roles

    expressions = []
    for e in sorted(db.rows("Expression"), key=lambda r: r["ID"]):
        ej: dict = {"name": e["Name"], "kind": "m", "expression": _g(e, "Expression", "")}
        for key, src in (("description", "Description"), ("lineageTag", "LineageTag")):
            if _g(e, src):
                ej[key] = e[src]
        if _g(e, "QueryGroupID") in groups:
            ej["queryGroup"] = groups[e["QueryGroupID"]]
        expressions.append(annotate(ej, OT_EXPRESSION, e["ID"]))
    if expressions:
        model["expressions"] = expressions
    if groups:
        model["queryGroups"] = [{"folder": f} for f in groups.values()]

    persp_tables: dict[int, dict] = {}
    pt_rows = {pt["ID"]: pt for pt in db.rows("PerspectiveTable")}
    for pt in pt_rows.values():
        persp_tables[pt["ID"]] = {"name": tname.get(pt["TableID"], "")}
    for kind, table, idcol, namef in (("columns", "PerspectiveColumn", "ColumnID", ref_col),
                                      ("measures", "PerspectiveMeasure", "MeasureID", None),
                                      ("hierarchies", "PerspectiveHierarchy", "HierarchyID", None)):
        names = {}
        if kind == "measures":
            names = {m["ID"]: m["Name"] for m in db.rows("Measure")}
        elif kind == "hierarchies":
            names = {h: hiers[h]["Name"] for h in hiers}
        for r in db.rows(table):
            n = namef(r[idcol]) if namef else names.get(r[idcol])
            if n and r["PerspectiveTableID"] in persp_tables:
                persp_tables[r["PerspectiveTableID"]].setdefault(kind, []).append({"name": n})
    perspectives = []
    for p in db.rows("Perspective"):
        perspectives.append({"name": p["Name"], "tables": [persp_tables[k] for k, pt in pt_rows.items()
                                                           if pt["PerspectiveID"] == p["ID"]]})
    if perspectives:
        model["perspectives"] = perspectives
    cultures = [{"name": c["Name"]} for c in db.rows("Culture")]
    if cultures:
        model["cultures"] = cultures
    if model_row is not None:
        annotate(model, OT_MODEL, model_row["ID"])
    db.cn.close()
    return {"name": name, "compatibilityLevel": compatibility_level, "model": model}


def _sizes(db_path: str, file_sizes: dict[str, int]) -> dict[str, int]:
    """Column/table sizes (bytes) from the engine files: data (.idf), dictionary, hierarchy (.hidx)."""
    from ..model import graph as g

    cn = sqlite3.connect(db_path)
    out: dict[str, int] = {}
    try:
        files = {r[0]: r[1] for r in cn.execute("SELECT ID, FileName FROM StorageFile")}
        size = lambda fid: file_sizes.get(files.get(fid, ""), 0)  # noqa: E731
        q = """SELECT t.Name, COALESCE(c.ExplicitName, c.InferredName), cs.ID, ds.StorageFileID
               FROM [Column] c JOIN [Table] t ON t.ID = c.TableID
               JOIN ColumnStorage cs ON cs.ID = c.ColumnStorageID
               LEFT JOIN DictionaryStorage ds ON ds.ID = cs.DictionaryStorageID
               WHERE t.SystemFlags != 1 AND c.Type != 3"""
        parts: dict[int, int] = {}
        for csid, fid in cn.execute("SELECT ColumnStorageID, StorageFileID FROM ColumnPartitionStorage"):
            parts[csid] = parts.get(csid, 0) + size(fid)
        hidx: dict[int, int] = {}
        for colid, fid in cn.execute("""SELECT ah.ColumnID, ahs.StorageFileID FROM AttributeHierarchy ah
                                        JOIN AttributeHierarchyStorage ahs ON ahs.ID = ah.AttributeHierarchyStorageID"""):
            hidx[colid] = hidx.get(colid, 0) + size(fid)
        col_ids = {}
        for cid, t, c in cn.execute("SELECT c.ID, t.Name, COALESCE(c.ExplicitName, c.InferredName) FROM [Column] c "
                                    "JOIN [Table] t ON t.ID = c.TableID"):
            col_ids[(t, c)] = cid
        for t, c, csid, dfid in cn.execute(q):
            total = size(dfid) + parts.get(csid, 0) + hidx.get(col_ids.get((t, c)), 0)
            if total:
                nid = g.column_id(t, c)
                out[nid] = total
                out[g.table_id(t)] = out.get(g.table_id(t), 0) + total
        try:  # distinct values per column (cardinality), when the engine recorded it
            for t, c, n in cn.execute("""SELECT t.Name, COALESCE(c.ExplicitName, c.InferredName), cs.Statistics_DistinctStates
                                          FROM [Column] c JOIN [Table] t ON t.ID = c.TableID
                                          JOIN ColumnStorage cs ON cs.ID = c.ColumnStorageID
                                          WHERE t.SystemFlags != 1 AND c.Type != 3"""):
                if n:
                    out["#card:" + g.column_id(t, c)] = int(n)
        except (sqlite3.Error, TypeError, ValueError):
            pass
    except sqlite3.Error:
        return out
    finally:
        cn.close()
    return out


_CACHE: dict[tuple, tuple[dict, dict]] = {}


def read_pbix_model(pbix: Path | str, progress: Optional[Callable[[float], None]] = None) -> tuple[dict, dict]:
    """Return (TMSL database dict, {node_id: size}) of the model stored in a .pbix."""
    pbix = Path(pbix)
    st = pbix.stat()
    key = (str(pbix.resolve()), st.st_mtime_ns, st.st_size)
    if key in _CACHE:
        return _CACHE[key]
    with zipfile.ZipFile(pbix) as z:
        if "DataModel" not in z.namelist():
            raise PbixModelError("Ce .pbix ne contient pas de modèle importé (rapport connecté en direct).")
        raw = z.read("DataModel")
    with tempfile.TemporaryDirectory(prefix="pbicleaner_pbix_") as tmp:
        abf_path = Path(tmp) / "model.abf"
        try:
            with open(abf_path, "wb") as out:
                _decompress(memoryview(raw), out, progress)
        except Xpress9Error as exc:
            raise PbixModelError(f"Décompression du modèle impossible ({exc}).") from exc
        del raw
        with open(abf_path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            try:
                abf = Abf(mm)
            except (ET.ParseError, ValueError, TypeError) as exc:
                raise PbixModelError("Structure du modèle .pbix non reconnue.") from exc
            meta = abf.find("metadata.sqlitedb")
            if meta is None:
                raise PbixModelError("Ce .pbix est trop ancien : sa définition de modèle n'est pas lisible "
                                     "(enregistre-le avec une version récente de Power BI Desktop).")
            db_path = Path(tmp) / "metadata.sqlitedb"
            db_path.write_bytes(abf.read(meta))
            level = 1550
            dbxml = next((p for p in abf.files if p.lower().endswith(".db.xml")), None)
            if dbxml:
                m = re.search(rb"<(?:\w+:)?CompatibilityLevel>(\d+)<", abf.read(dbxml))
                if m:
                    level = int(m.group(1))
            file_sizes = abf.size_by_name()
        bim = tmsl_from_sqlite(str(db_path), pbix.stem, level)
        sizes = _sizes(str(db_path), file_sizes)
    _CACHE.clear()
    _CACHE[key] = (bim, sizes)
    return bim, sizes
