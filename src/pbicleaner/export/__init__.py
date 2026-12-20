"""Audit exports: standalone interactive HTML report and Excel workbook.

Both are built from the same payload as the web UI (``web.payload.build_payload``)
and only use the standard library.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .. import __version__
from ..analysis.analyzer import AnalysisResult
from . import xlsx as X

SEV_FR = {"error": "Erreur", "warning": "Avertissement", "info": "Info"}
CAT_FR = {"unused": "Inutilisé", "broken": "Référence cassée", "performance": "Performance",
          "modeling": "Modélisation", "dax": "DAX", "security": "Sécurité"}
ACTION_FR = {"delete": "Supprimer", "hide": "Masquer", "review": "À revoir"}
USED_BY_FR = {"report": "rapport", "rls": "RLS", "model": "modèle", "keep": "conservé"}
KIND_ORDER = ["table", "column", "measure", "hierarchy", "relationship", "expression", "function"]


def _payload(result: AnalysisResult, path: str) -> dict:
    from ..web.payload import build_payload

    p = build_payload(result, path)
    p["generated"] = datetime.now().strftime("%d/%m/%Y %H:%M")
    p["version"] = __version__
    return p


def _fmt_size(b) -> str:
    if not b:
        return ""
    for unit in ("o", "Ko", "Mo", "Go"):
        if b < 1024:
            return f"{b:.0f} {unit}" if unit == "o" else f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} To"


# ---------------------------------------------------------------------------
def export_xlsx(result: AnalysisResult, out: str | Path, path: str = "") -> Path:
    p = _payload(result, path or result.project.source)
    s = p["summary"]
    h = s["health"]
    labels = p["labels"]
    wb = X.Workbook()

    # -- Synthèse ------------------------------------------------------------
    sh = wb.sheet("Synthèse")
    sh.widths = [34, 16, 16, 16, 40]
    sh.add(["Audit pbicleaner"], X.TITLE)
    sh.add(["Source", p["path"]])
    sh.add(["Modèle", f"{s['model'] or '—'} ({s['model_format'] or 'aucun'})"])
    for r in s["reports"]:
        sh.add(["Rapport", f"{r['name']} ({r['format']}) : {r['pages']} pages, {r['visuals']} visuels, "
                           f"{r['bookmarks']} signets" + (" — connecté en direct" if r["thin"] else "")])
    sh.add(["Généré le", f"{p['generated']} (pbicleaner {p['version']})"])
    sh.add([])
    style = X.OK if h["score"] >= 75 else X.WARN if h["score"] >= 50 else X.ERR
    sh.add(["Score de santé", h["score"], f"note {h['grade']}"], style)
    pen = h["penalties"]
    if h.get("weighted_by_size"):
        sh.add(["  pénalité objets inutilisés", -pen["unused"],
                f"{round(h['count_ratio'] * 100, 1)} % des mesures et colonnes, {round(h['size_ratio'] * 100, 1)} % "
                f"de la mémoire des colonnes ({_fmt_size(h['unused_size'])} sur {_fmt_size(h['total_size'])}) : moyenne des deux"])
    else:
        sh.add(["  pénalité objets inutilisés", -pen["unused"], f"{round(h['unused_ratio'] * 100, 1)} % des mesures et colonnes"])
    sh.add(["  pénalité erreurs", -pen["errors"], f"{s['findings']['error']} erreur(s) × 6 (max 30)"])
    sh.add(["  pénalité avertissements", -pen["warnings"], "2 par avertissement hors inutilisés (max 20)"])
    sh.add(["  pénalité infos", -pen["infos"], "0,25 par info (max 10)"])
    sh.add([])
    sh.header(["Objets", "Total", "Inutilisés", "% inutilisés", "Gain potentiel"])
    for k in KIND_ORDER:
        v = s["objects"].get(k)
        if not v or not v["total"]:
            continue
        pct = round(100 * v["unused"] / v["total"], 1)
        sh.add([p["kinds"].get(k, k), v["total"], v["unused"], pct,
                f"{v['unused']} à supprimer ou masquer" if v["unused"] else ""],
               X.WARN if pct >= 25 else X.NORMAL)
    sh.header_row = None  # header used as a section title only (no freeze on the summary)
    sh.add([])
    sh.add(["Constats", "Erreurs", "Avertissements", "Infos"], X.BOLD)
    sh.add(["", s["findings"]["error"], s["findings"]["warning"], s["findings"]["info"]])
    if s["warnings"]:
        sh.add([])
        sh.add(["Remarques de chargement"], X.BOLD)
        for w in s["warnings"]:
            sh.add([w], X.WARN)

    _weight_sheet(wb, p)

    # -- Inutilisés ------------------------------------------------------------
    sel = p["default_selection"]
    action = {i: "Supprimer" for i in sel["delete"]} | {i: "Masquer" for i in sel["hide"]}
    sh = wb.sheet("Inutilisés")
    sh.header(["Type", "Table", "Nom", "Action proposée", "Masqué", "Calculé", "Taille", "Constats"])
    unused_objs = [o for o in p["objects"] if not o["used"]]
    if s.get("sizes"):  # heaviest first: that is where the memory is
        unused_objs.sort(key=lambda o: -(o.get("size") or 0))
    for o in unused_objs:
        sh.add([o["kind_label"], o["table"] or "", o["name"], action.get(o["id"], "À revoir"),
                o["hidden"], o["calculated"], _fmt_size(o.get("size")), ", ".join(o["findings"])],
               X.WARN)

    # -- Objets ----------------------------------------------------------------
    sh = wb.sheet("Objets")
    sh.header(["Type", "Table", "Nom", "Utilisé", "Utilisé par", "Masqué", "Calculé", "Type de données",
               "Dossier", "Taille", "Nb dépendants", "Constats", "Expression"])
    for o in p["objects"]:
        sh.add([o["kind_label"], o["table"] or "", o["name"], o["used"],
                ", ".join(USED_BY_FR.get(u, u) for u in o["used_by"]), o["hidden"], o["calculated"],
                o["data_type"] or "", o["display_folder"] or "", _fmt_size(o.get("size")),
                len(o["dependents"]), ", ".join(o["findings"]), (o["expression"] or "")[:2000]],
               X.NORMAL if o["used"] else X.WARN)
    sh.widths = [14, 18, 28, 9, 16, 9, 9, 14, 16, 10, 12, 26, 70]

    # -- Mesures ----------------------------------------------------------------
    sh = wb.sheet("Mesures")
    sh.header(["Table", "Mesure", "Utilisée", "Dossier", "Origine", "Utilise", "Utilisée par", "DAX"])
    for o in p["objects"]:
        if o["kind"] != "measure":
            continue
        sh.add([o["table"] or "", o["name"], o["used"], o["display_folder"] or "",
                "rapport" if o["origin"] == "report" else "modèle",
                "\n".join(labels.get(d, d) for d in o["dependencies"]),
                "\n".join(labels.get(d, d) for d in o["dependents"]),
                o["expression"] or ""],
               X.NORMAL if o["used"] else X.WARN)
    sh.widths = [16, 28, 9, 16, 10, 36, 36, 80]

    # -- Constats ----------------------------------------------------------------
    sh = wb.sheet("Constats")
    sh.header(["Sévérité", "Catégorie", "Règle", "Objet", "Message", "Recommandation", "Action"])
    for f in p["findings"]:
        st = X.ERR if f["severity"] == "error" else X.WARN if f["severity"] == "warning" else X.NORMAL
        sh.add([SEV_FR.get(f["severity"], f["severity"]), CAT_FR.get(f["category"], f["category"]), f["rule"],
                labels.get(f.get("object_id"), f.get("object_id") or ""), f["message"],
                f.get("recommendation", ""), ACTION_FR.get(f.get("cleanup_action"), "")], st)
    sh.widths = [14, 16, 28, 34, 70, 60, 12]

    # -- Visuels ---------------------------------------------------------------
    sh = wb.sheet("Visuels")
    sh.header(["Rapport", "Page", "Page masquée", "Visuel", "Type", "Cassé", "Nb champs", "Champs utilisés"])
    for v in p["visuals"]:
        sh.add([v["report"], v["page"], v["page_hidden"], v["title"], v["type"] or "", v["broken"], len(v["uses"]),
                "\n".join(labels.get(u, u) for u in v["uses"])], X.ERR if v["broken"] else X.NORMAL)
    sh.widths = [18, 22, 12, 30, 18, 8, 10, 70]

    # -- Dépendances ---------------------------------------------------------------
    sh = wb.sheet("Dépendances")
    sh.header(["Objet", "Type de lien", "Utilise", "Objet (id)", "Cible (id)"])
    from ..web.payload import EDGE_FR

    for e in result.graph.edges:
        if e.kind in ("member_of", "contains"):
            continue
        sh.add([labels.get(e.source, e.source), EDGE_FR.get(e.kind, e.kind), labels.get(e.target, e.target),
                e.source, e.target])
    sh.widths = [44, 18, 44, 40, 40]

    out = Path(out)
    wb.save(out)
    return out


def _weight_sheet(wb, p: dict) -> None:
    """« Poids du rapport » : visuels personnalisés, objets par page, colonnes les plus lourdes."""
    w = p["weight"]
    sh = wb.sheet("Poids du rapport")
    sh.widths = [30, 24, 12, 12, 14, 70]
    sh.add(["Poids du rapport"], X.TITLE)
    sh.add([f"Estimation : {w['kb_per_instance']} Ko de scripts par instance de visuel personnalisé affichée "
            "(customVisualsHost.js + visualSandbox.minimal.externals.js, rechargés dans un cadre isolé)."])
    sh.add([])
    sh.add(["Visuels personnalisés"], X.BOLD)
    sh.add(["Visuel", "Rapport", "Déclaré", "Instances", "Poids estimé", "Pages / remplacement natif"], X.HEADER)
    for c in w["custom_visuals"]:
        pages = ", ".join(f"{k} ({v})" for k, v in c["pages"].items())
        sh.add([f"{c['friendly']} ({c['name']})", c["report"],
                "oui" if c["declared"] else "non", c["instances"], _fmt_size(c["estimated_kb"] * 1024),
                (pages or "inutilisé : à retirer") + (f" — {c['replacement']}" if c["replacement"] else "")],
               X.WARN if not c["instances"] or c["instances"] >= 3 else X.NORMAL)
    if not w["custom_visuals"]:
        sh.add(["Aucun visuel personnalisé."])
    sh.add([])
    sh.add([f"Objets par page (seuil « page lourde » : {w['threshold']})"], X.BOLD)
    cats = ["query", "shapes", "buttons", "images", "textboxes", "groups", "other"]
    head = ["Page", "Rapport", "Total", "Avec requête", "Formes", "Boutons", "Images", "Zones de texte", "Groupes",
            "Autres", "Visuels perso.", "Poids estimé"]
    sh.add(head, X.HEADER)
    for pg in w["pages"]:
        sh.add([pg["page"] + (" (masquée)" if pg["hidden"] else ""), pg["report"], pg["total"]]
               + [pg["counts"].get(k, 0) for k in cats]
               + [pg["custom_instances"], _fmt_size(pg["estimated_kb"] * 1024)],
               X.WARN if pg["heavy"] else X.NORMAL)
    mem = p.get("memory") or {}
    sh.add([])
    sh.add(["Colonnes les plus lourdes (top 20)"], X.BOLD)
    if not mem.get("available"):
        sh.add(["Tailles inconnues : analyser un .pbix, un .vpax, ou ajouter un .vpax à côté du .pbip."])
    else:
        sh.add(["Colonne", "Table", "Taille", "% du modèle", "Cardinalité", "Utilisée"], X.HEADER)
        for c in mem["columns"]:
            sh.add([c["name"], c["table"], _fmt_size(c["size"]), round(c["share"] * 100, 1),
                    c["cardinality"] if c["cardinality"] is not None else "", c["used"]],
                   X.NORMAL if c["used"] else X.WARN)


# ---------------------------------------------------------------------------
def export_html(result: AnalysisResult, out: str | Path, path: str = "") -> Path:
    p = _payload(result, path or result.project.source)
    p.pop("default_selection", None)
    tpl = (Path(__file__).parent / "report_template.html").read_text(encoding="utf-8")
    data = json.dumps(p, ensure_ascii=False).replace("</", "<\\/")
    html = tpl.replace("__PBICLEANER_DATA__", data).replace("__TITLE__", _esc(s_title(p)))
    out = Path(out)
    out.write_text(html, encoding="utf-8")
    return out


def s_title(p: dict) -> str:
    return f"Audit Power BI – {p['summary']['model'] or Path(p['path']).stem}"


def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def default_name(result: AnalysisResult, ext: str, doc: bool = False) -> str:
    name = result.project.model.name if result.project.model else Path(result.project.source).stem
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip() or "audit"
    return f"{'documentation' if doc else 'audit'}_{safe}_{datetime.now():%Y%m%d_%H%M}.{ext}"
