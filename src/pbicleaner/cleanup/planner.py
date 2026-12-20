"""Cleanup planning: turn a user selection into a safe, explained list of actions.

Safety rules
  * only *unused* objects can be deleted (the analysis is the source of truth);
  * deleting X also deletes every (unused) object that depends on X ("cascade"),
    otherwise the model would be left with dangling references;
  * if anything that depends on X is used, X is *blocked*;
  * auto date/time tables, calculation items and roles are never deleted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..analysis.analyzer import AnalysisResult
from ..model import graph as g

DELETABLE = {g.TABLE, g.COLUMN, g.MEASURE, g.HIERARCHY, g.RELATIONSHIP, g.EXPRESSION, g.FUNCTION}
HIDEABLE = {g.TABLE, g.COLUMN, g.MEASURE}
CUSTOM_VISUAL = "customvisual"  # report-level object (publicCustomVisuals), not a graph node
FIX_RULES = {"BOOKMARK_STALE_VISUAL", "HARDCODED_CONNECTION", "MERGEABLE_TYPE_STEPS"}
OPTIONAL_FIXES = {"MERGEABLE_TYPE_STEPS"}  # proposed, not ticked by default
FIX_LABEL = {
    "BOOKMARK_STALE_VISUAL": "Signet : type de visuel mis à jour",
    "HARDCODED_CONNECTION": "Power Query : connexion remplacée par le paramètre",
    "MERGEABLE_TYPE_STEPS": "Power Query : étapes de types fusionnées",
}


@dataclass
class PlanAction:
    action: str  # delete | hide | fix
    object_id: str
    kind: str
    label: str
    reason: str  # selected | cascade
    cascade_from: Optional[str] = None
    rule: Optional[str] = None  # fix: rule of the finding it corrects

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class Plan:
    actions: list[PlanAction] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def ids(self, action: str) -> set[str]:
        return {a.object_id for a in self.actions if a.action == action}

    def to_dict(self) -> dict:
        counts: dict[str, int] = {}
        for a in self.actions:
            key = f"{a.action}:{a.kind}"
            counts[key] = counts.get(key, 0) + 1
        return {
            "actions": [a.to_dict() for a in self.actions],
            "blocked": self.blocked,
            "notes": self.notes,
            "counts": counts,
        }


def label_of(result: AnalysisResult, nid: str) -> str:
    n = result.graph.nodes.get(nid)
    if not n:
        return nid
    if n.kind == g.RELATIONSHIP:
        return f"{n.attrs.get('from')} → {n.attrs.get('to')}"
    if n.table and n.kind != g.TABLE:
        return f"'{n.table}'[{n.name}]"
    return n.name


def default_selection(result: AnalysisResult) -> dict:
    """Everything the analysis marks as safely deletable / hideable / fixable."""
    delete, hide, fix = [], [], []
    for f in result.findings:
        if not f.object_id:
            continue
        if f.cleanup_action == "delete":
            delete.append(f.object_id)
        elif f.cleanup_action == "hide":
            hide.append(f.object_id)
        elif f.cleanup_action == "fix" and f.rule not in OPTIONAL_FIXES:
            fix.append(f.fix_key)
    model = result.project.model
    if model is not None and model.source_format == "live":
        fix = []
        # Power BI Desktop only lets external tools delete measures: hide the rest instead
        graph = result.graph
        dead_tables = {graph.nodes[i].name for i in delete if i in graph.nodes and graph.nodes[i].kind == g.TABLE}
        keep_delete = []
        for nid in delete:
            n = graph.nodes.get(nid)
            if n is None:
                continue
            if n.kind == g.MEASURE and n.attrs.get("origin") != "report":
                keep_delete.append(nid)
            elif n.kind in HIDEABLE and not n.attrs.get("hidden") and not n.attrs.get("auto_date") \
                    and not (n.kind != g.TABLE and n.table in dead_tables):
                hide.append(nid)
        delete = keep_delete
    return {"delete": sorted(set(delete)), "hide": sorted(set(hide)), "fix": sorted(set(fix))}


def _report_actions(result: AnalysisResult, delete: list[str], fix: list[str], live: bool,
                    blocked: dict[str, str]) -> list[PlanAction]:
    """Custom visuals to remove and automatic corrections (outside the dependency graph)."""
    out: list[PlanAction] = []
    cvs = {c.node_id: c for c in result.weight.custom_visuals}
    folder_reports = {r.name for r in result.project.reports if r.root_path and Path(r.root_path).is_dir()}
    for nid in delete:
        if not nid.startswith(CUSTOM_VISUAL + ":"):
            continue
        cv = cvs.get(nid)
        if cv is None:
            blocked[nid] = "visuel personnalisé introuvable"
        elif cv.instances:
            blocked[nid] = f"visuel personnalisé utilisé ({cv.instances} instance(s))"
        elif cv.source != "public":
            blocked[nid] = "visuel privé importé dans le fichier : à supprimer dans Power BI Desktop"
        elif live or cv.report not in folder_reports:
            blocked[nid] = "le rapport est dans le .pbix : enregistre-le en .pbip pour modifier ses fichiers"
        else:
            out.append(PlanAction("delete", nid, CUSTOM_VISUAL,
                                  f"Visuel personnalisé « {cv.friendly} » ({cv.report})", "selected"))
    by_key = {f.fix_key: f for f in result.findings if f.fix_key}
    for key in dict.fromkeys(fix or []):
        f = by_key.get(key)
        if f is None or f.rule not in FIX_RULES:
            blocked[key] = "correction introuvable (déjà appliquée ?)"
            continue
        if live:
            blocked[key] = "avec un .pbix ouvert, seules les mesures peuvent être modifiées : enregistre en .pbip"
            continue
        if f.rule == "BOOKMARK_STALE_VISUAL" and (f.details or {}).get("report") not in folder_reports:
            blocked[key] = "le rapport est dans le .pbix : enregistre-le en .pbip"
            continue
        node = result.graph.nodes.get(f.object_id or "")
        what = node.name if node else (f.object_id or "")
        out.append(PlanAction("fix", f.object_id or "", f.rule, f"{FIX_LABEL[f.rule]} : {what}", "selected",
                              rule=f.rule))
    return out


def build_plan(result: AnalysisResult, delete: list[str], hide: Optional[list[str]] = None,
               fix: Optional[list[str]] = None) -> Plan:
    plan = Plan()
    graph = result.graph
    model = result.project.model
    if model is None:
        plan.notes.append("Aucun modèle chargé : rien à optimiser.")
        return plan
    live = model.source_format == "live"
    if not live and model.source_format != "tmdl":
        plan.notes.append(
            "L'optimisation n'est possible que sur un projet PBIP au format TMDL, ou sur un .pbix ouvert dans "
            "Power BI Desktop. Pour un .pbit, .vpax ou model.bim : ouvre le rapport dans Power BI Desktop puis "
            "Fichier > Enregistrer sous > Projet Power BI (.pbip), avec l'option de préversion « Stocker le modèle "
            "sémantique au format TMDL » activée."
        )
        return plan

    used = result.usage.is_used
    planned: dict[str, PlanAction] = {}
    blocked: dict[str, str] = {}
    extra = _report_actions(result, delete, fix or [], live, blocked)
    delete = [d for d in delete if not d.startswith(CUSTOM_VISUAL + ":")]

    def members(nid: str) -> list[str]:
        node = graph.nodes[nid]
        if node.kind != g.TABLE:
            return []
        return [e.source for e in graph.in_edges(nid) if e.kind == g.E_MEMBER_OF]

    # Power Query expressions last: one may be deleted only when every table it feeds is deleted
    ordered = sorted(dict.fromkeys(delete), key=lambda x: x.startswith(g.EXPRESSION + ":"))
    for nid in ordered:
        node = graph.nodes.get(nid)
        if node is not None and node.kind == g.EXPRESSION:
            feeders = [d for d in graph.transitive_dependents(nid)
                       if d not in planned and graph.nodes[d].kind != g.EXPRESSION]
            if feeders:
                blocked[nid] = "alimente : " + ", ".join(label_of(result, d) for d in feeders[:5])
            else:
                planned.setdefault(nid, PlanAction("delete", nid, node.kind, label_of(result, nid), "selected"))
            continue
        if node is None:
            blocked[nid] = "objet introuvable"
            continue
        if node.kind not in DELETABLE:
            blocked[nid] = f"type '{node.kind}' non supprimable"
            continue
        if live and (node.kind != g.MEASURE or node.attrs.get("origin") == "report"):
            blocked[nid] = ("avec un .pbix ouvert, Power BI Desktop n'autorise les outils externes qu'à supprimer "
                            "des mesures du modèle : masque cet objet ou enregistre en PBIP pour le supprimer")
            continue
        if used(nid):
            blocked[nid] = "objet utilisé"
            continue
        if node.kind == g.TABLE and node.attrs.get("auto_date"):
            blocked[nid] = "table Date/heure automatique : désactiver l'option dans Power BI Desktop"
            continue
        scope = [nid] + members(nid)
        dependents: set[str] = set()
        for s in scope:
            dependents |= graph.transitive_dependents(s)
        dependents -= set(scope)
        problems = []
        cascade = []
        for d in sorted(dependents):
            dn = graph.nodes[d]
            if dn.kind in g.REPORT_KINDS or used(d):
                problems.append(label_of(result, d))
            elif dn.kind in DELETABLE and live and dn.kind != g.MEASURE:
                problems.append(f"{label_of(result, d)} (suppression non autorisée en direct)")
            elif dn.kind in DELETABLE:
                cascade.append(d)
            elif dn.kind == g.CALC_ITEM:
                problems.append(f"élément de calcul {label_of(result, d)}")
        if problems:
            blocked[nid] = "utilisé par : " + ", ".join(problems[:5])
            continue
        planned.setdefault(nid, PlanAction("delete", nid, node.kind, label_of(result, nid), "selected"))
        for d in cascade:
            if d not in planned:
                planned[d] = PlanAction("delete", d, graph.nodes[d].kind, label_of(result, d), "cascade",
                                        cascade_from=nid)

    # drop actions made redundant by a table deletion
    deleted_tables = {graph.nodes[a].table for a in planned if graph.nodes[a].kind == g.TABLE}
    for a in list(planned):
        n = graph.nodes[a]
        if n.kind in (g.COLUMN, g.MEASURE, g.HIERARCHY) and n.table in deleted_tables:
            del planned[a]

    for nid in dict.fromkeys(hide or []):
        node = graph.nodes.get(nid)
        if node is None or node.kind not in HIDEABLE:
            blocked[nid] = "seuls les tables, colonnes et mesures peuvent être masquées"
            continue
        if node.attrs.get("hidden"):
            continue
        if nid in planned or (node.table in deleted_tables and node.kind != g.TABLE):
            continue
        if node.attrs.get("origin") == "report":
            blocked[nid] = "mesure de rapport : non masquable"
            continue
        planned[nid] = PlanAction("hide", nid, node.kind, label_of(result, nid), "selected")

    order = {g.TABLE: 0, g.RELATIONSHIP: 1, g.HIERARCHY: 2, g.MEASURE: 3, g.COLUMN: 4, g.EXPRESSION: 5, g.FUNCTION: 6}
    plan.actions = sorted(list(planned.values()) + extra,
                          key=lambda a: (a.action, order.get(a.kind, 9), a.label.lower()))
    plan.blocked = [{"object_id": k, "label": label_of(result, k), "reason": v} for k, v in blocked.items()]
    if live:
        if plan.actions:
            plan.notes.append(
                "Les changements sont appliqués au modèle ouvert dans Power BI Desktop. Vérifie le résultat, puis "
                "Fichier > Enregistrer pour les garder, ou ferme sans enregistrer pour tout annuler."
            )
        return plan
    if any(a.kind == g.COLUMN and a.action == "delete" for a in plan.actions):
        plan.notes.append(
            "Les colonnes importées supprimées sont aussi retirées de la requête Power Query de leur table "
            "(étape « pbicleaner - colonnes supprimées ») pour que la suppression soit définitive."
        )
    if plan.actions:
        plan.notes.append(
            "Après l'optimisation, ouvre le .pbip dans Power BI Desktop et lance « Actualiser » pour "
            "recharger les données."
        )
    return plan
