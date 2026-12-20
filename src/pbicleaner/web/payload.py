"""Shape an AnalysisResult into the JSON consumed by the web UI."""
from __future__ import annotations

from ..analysis.analyzer import AnalysisResult
from ..cleanup.planner import default_selection, label_of
from ..model import graph as g

KIND_FR = {
    g.TABLE: "Table", g.COLUMN: "Colonne", g.MEASURE: "Mesure", g.HIERARCHY: "Hiérarchie",
    g.CALC_ITEM: "Élément de calcul", g.RELATIONSHIP: "Relation", g.ROLE: "Rôle",
    g.EXPRESSION: "Requête PQ", g.FUNCTION: "Fonction DAX", g.VISUAL: "Visuel", g.FILTER: "Filtre",
    g.BOOKMARK: "Signet", g.PAGE: "Page",
}
EDGE_FR = {
    g.E_DAX: "DAX", g.E_VISUAL_FIELD: "champ de visuel", g.E_FILTER: "filtre", g.E_BOOKMARK: "signet",
    g.E_SORT_BY: "trier par", g.E_HIERARCHY_LEVEL: "niveau de hiérarchie", g.E_RELATIONSHIP_KEY: "clé de relation",
    g.E_RLS: "sécurité RLS", g.E_MEMBER_OF: "appartient à", g.E_CALC_GROUP: "groupe de calcul",
    g.E_VARIATION: "date auto", g.E_GROUP_BY: "regroupement", g.E_M_REF: "Power Query",
    g.E_USERELATIONSHIP: "USERELATIONSHIP / CROSSFILTER", g.E_CONTAINS: "contient",
    g.E_AGGREGATION: "agrégation", g.E_DATE_KEY: "clé de table de dates",
}


def _expression(result: AnalysisResult, nid: str):
    m = result.project.model
    n = result.graph.nodes[nid]
    if m is None:
        return None
    if n.kind == g.MEASURE:
        ms = m.find_measure(n.name, n.table)
        if ms:
            return ms.expression
        for rep in result.project.reports:
            for rm in rep.report_measures:
                if rm.name == n.name:
                    return rm.expression
    if n.kind == g.COLUMN:
        c = m.find_column(n.table, n.name)
        return c.expression if c else None
    if n.kind == g.TABLE:
        t = m.find_table(n.name)
        return t.calculated_source if t else None
    if n.kind == g.EXPRESSION:
        e = m.expressions.get(n.name)
        return e.expression if e else None
    return None


def build_payload(result: AnalysisResult, path: str) -> dict:
    graph = result.graph
    findings_by_obj: dict[str, list[str]] = {}
    for f in result.findings:
        if f.object_id:
            findings_by_obj.setdefault(f.object_id, []).append(f.rule)

    model = result.project.model
    card = model.cardinality if model else {}
    order = {g.TABLE: 0, g.MEASURE: 1, g.COLUMN: 2, g.HIERARCHY: 3, g.CALC_ITEM: 4, g.RELATIONSHIP: 5,
             g.EXPRESSION: 6, g.FUNCTION: 7, g.ROLE: 8}
    objects = []
    for nid, info in sorted(result.usage.usage.items(),
                            key=lambda kv: (order.get(graph.nodes[kv[0]].kind, 9),
                                            (graph.nodes[kv[0]].table or "").lower(),
                                            graph.nodes[kv[0]].name.lower())):
        n = graph.nodes[nid]
        objects.append({
            "id": nid,
            "kind": n.kind,
            "kind_label": KIND_FR.get(n.kind, n.kind),
            "name": n.name,
            "label": label_of(result, nid),
            "table": n.table,
            "used": info.used,
            "used_by": info.used_by,
            "hidden": bool(n.attrs.get("hidden")),
            "calculated": bool(n.attrs.get("calculated")),
            "origin": n.attrs.get("origin"),
            "data_type": n.attrs.get("data_type"),
            "display_folder": n.attrs.get("display_folder"),
            "size": n.attrs.get("size"),
            "cardinality": card.get(nid),
            "dependents": sorted({e.source for e in graph.in_edges(nid) if e.kind != g.E_MEMBER_OF}),
            "dependencies": sorted({e.target for e in graph.out_edges(nid) if e.kind != g.E_MEMBER_OF}),
            "why": [
                {"source": e.source, "source_label": _node_label(result, e.source),
                 "target": e.target, "target_label": _node_label(result, e.target),
                 "kind": EDGE_FR.get(e.kind, e.kind)}
                for e in _why(result, nid)
            ],
            "findings": findings_by_obj.get(nid, []),
            "expression": _expression(result, nid),
        })

    visuals = []
    for rep in result.project.reports:
        for page in rep.pages:
            for v in page.visuals:
                if v.is_group:
                    continue
                vid = f"{g.VISUAL}:{rep.name}/{page.id}/{v.id}"
                uses = sorted({e.target for e in graph.out_edges(vid)})
                for flt in v.filters:
                    fid = f"{g.FILTER}:{rep.name}/{page.id}/{v.id}/{flt.name or 0}"
                    uses += [e.target for e in graph.out_edges(fid)]
                visuals.append({
                    "id": vid, "report": rep.name, "page": page.display_name,
                    "page_hidden": page.is_hidden, "type": v.visual_type, "title": v.title or v.id,
                    "uses": sorted(set(uses)),
                    "broken": any(f.object_id == vid and f.rule == "BROKEN_REFERENCE" for f in result.findings),
                })

    labels = {nid: _node_label(result, nid) for nid in graph.nodes}
    for cv in result.weight.custom_visuals:
        labels[cv.node_id] = f"Visuel personnalisé « {cv.friendly} »"
    from ..cleanup.planner import FIX_LABEL, OPTIONAL_FIXES

    fixes = [{"key": f.fix_key, "rule": f.rule, "object_id": f.object_id, "label": FIX_LABEL.get(f.rule, f.rule),
              "message": f.message, "optional": f.rule in OPTIONAL_FIXES}
             for f in result.findings if f.fix_key]
    return {
        "path": path,
        "summary": result.summary(),
        "objects": objects,
        "findings": [f.to_dict() for f in result.findings],
        "visuals": visuals,
        "labels": labels,
        "kinds": KIND_FR,
        "default_selection": default_selection(result),
        "cleanup_supported": bool(result.project.model and result.project.model.source_format in ("tmdl", "live")),
        "folders_supported": bool(result.project.model and result.project.model.source_format in ("tmdl", "bim", "live")),
        "cleanup_mode": result.project.model.source_format if result.project.model else None,
        "weight": result.weight.to_dict(),
        "memory": memory_summary(result),
        "date_tables": result.date_tables,
        "fixes": fixes,
        "vpax": result.project.vpax,
    }


def memory_summary(result: AnalysisResult, top: int = 20) -> dict:
    """Heaviest columns (size + cardinality) when sizes are known (.pbix, .vpax)."""
    model = result.project.model
    if model is None or not model.sizes:
        return {"available": False, "columns": []}
    cols = []
    total = 0
    unused_total = 0
    for c in model.all_columns():
        nid = g.column_id(c.table, c.name)
        size = model.sizes.get(nid, 0)
        total += size
        used = result.usage.is_used(nid)
        if not used:
            unused_total += size
        if size:
            cols.append({"id": nid, "table": c.table, "name": c.name, "size": size,
                         "cardinality": model.cardinality.get(nid), "used": used, "hidden": c.is_hidden,
                         "calculated": c.is_calculated, "data_type": c.data_type})
    cols.sort(key=lambda x: -x["size"])
    for x in cols:
        x["share"] = round(x["size"] / total, 4) if total else 0
    return {"available": True, "total": total, "unused": unused_total, "columns": cols[:top],
            "source": "vpax" if result.project.vpax else model.source_format}


def _node_label(result: AnalysisResult, nid: str) -> str:
    n = result.graph.nodes.get(nid)
    if not n:
        return nid
    prefix = KIND_FR.get(n.kind, n.kind)
    if n.kind in (g.VISUAL,):
        return f"{prefix} « {n.name} » ({n.attrs.get('page')})"
    if n.kind == g.FILTER:
        return f"Filtre de {n.attrs.get('scope')}"
    if n.kind == g.BOOKMARK:
        return f"Signet « {n.name} »"
    return f"{prefix} {label_of(result, nid)}"


def _why(result: AnalysisResult, nid: str):
    from ..analysis.usage import explain

    return explain(result.graph, result.usage, nid)
