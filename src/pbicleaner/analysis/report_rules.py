"""Report-side findings: report weight (custom visuals, heavy pages) and bookmark consistency."""
from __future__ import annotations

from ..model import graph as g
from ..model.report import Report
from .rules import INFO, WARNING, Finding
from .weight import CATEGORY_FR, KB_PER_INSTANCE, ReportWeight


def _kb(kb: int) -> str:
    return f"{kb / 1024:.1f} Mo".replace(".", ",") if kb >= 1024 else f"{kb} Ko"


def weight_rules(weight: ReportWeight) -> list[Finding]:
    out: list[Finding] = []
    for cv in weight.custom_visuals:
        if cv.declared and not cv.instances:
            public = cv.source == "public"
            out.append(Finding(
                "UNUSED_CUSTOM_VISUAL", WARNING if public else INFO, "unused", cv.node_id,
                f"Le visuel personnalisé « {cv.friendly} » ({cv.name}) est déclaré dans le rapport "
                f"'{cv.report}' mais aucun visuel ne l'utilise.",
                "Le retirer de la liste des visuels personnalisés du rapport (publicCustomVisuals)." if public else
                "Visuel privé (importé dans le fichier) : le supprimer dans Power BI Desktop, volet Visualisations › "
                "clic droit › Supprimer le visuel personnalisé.",
                "delete" if public else "review",
                {"report": cv.report, "name": cv.name, "source": cv.source},
            ))
        elif cv.instances:
            pages = ", ".join(f"{p} ({n})" for p, n in sorted(cv.pages.items(), key=lambda kv: -kv[1]))
            reco = cv.replacement or ("Vérifier si un visuel natif peut le remplacer : chaque instance charge "
                                      "ses propres scripts dans un cadre isolé, sans profiter du cache.")
            undeclared = "" if cv.declared else " (non déclaré dans le rapport)"
            out.append(Finding(
                "CUSTOM_VISUAL_INSTANCES", WARNING if cv.instances >= 3 else INFO, "performance", cv.node_id,
                f"« {cv.friendly} »{undeclared} : {cv.instances} instance(s) sur {len(cv.pages)} page(s) – {pages}. "
                f"Environ {_kb(cv.estimated_kb)} de scripts téléchargés à l'affichage "
                f"(≈ {KB_PER_INSTANCE} Ko par instance : customVisualsHost.js + visualSandbox.minimal.externals.js).",
                reco, "review",
                {"report": cv.report, "name": cv.name, "pages": cv.pages, "instances": cv.instances,
                 "estimated_kb": cv.estimated_kb},
            ))
    for p in weight.pages:
        if not p.heavy:
            continue
        parts = ", ".join(f"{n} {CATEGORY_FR[k]}" for k, n in p.counts.items() if n)
        tips = []
        if p.cards >= 4:
            tips.append(f"fusionner les {p.cards} cartes en une matrice (ou une carte « nouvelle » à plusieurs valeurs)")
        if p.counts["shapes"] >= 3:
            tips.append(f"remplacer les {p.counts['shapes']} formes décoratives par une image d'arrière-plan de page")
        if p.counts["textboxes"] + p.counts["images"] >= 4:
            tips.append("intégrer titres et logos fixes dans l'image d'arrière-plan")
        if p.custom_instances:
            tips.append(f"remplacer les {p.custom_instances} visuel(s) personnalisé(s) par des visuels natifs")
        if not tips:
            tips.append("répartir le contenu sur plusieurs pages ou utiliser des infobulles / l'extraction")
        out.append(Finding(
            "HEAVY_PAGE", WARNING, "performance", p.node_id,
            f"La page « {p.page} » contient {p.total} objets (seuil {weight.threshold}) : {parts}.",
            "Alléger la page : " + " ; ".join(tips) + ".", "review",
            {"report": p.report, "page": p.page, "counts": p.counts, "total": p.total},
        ))
    return out


def bookmark_rules(reports: list[Report]) -> list[Finding]:
    """BOOKMARK_STALE_VISUAL: the bookmark recorded another visual type than the current visual."""
    out: list[Finding] = []
    for rep in reports:
        current = {(p.id, v.id): v.visual_type for p in rep.pages for v in p.visuals if not v.is_group}
        pages = {p.id: p.display_name for p in rep.pages}
        for b in rep.bookmarks:
            stale = []
            for st in b.visual_states:
                cur = current.get((st["page"], st["visual"]))
                if cur and st["visual_type"] and cur != st["visual_type"]:
                    stale.append({"page": st["page"], "page_name": pages.get(st["page"], st["page"]),
                                  "visual": st["visual"], "recorded": st["visual_type"], "current": cur,
                                  "order_by": st["order_by"]})
            if not stale:
                continue
            desc = "; ".join(f"{s['visual']} ({s['page_name']}) : {s['recorded']} → {s['current']}" for s in stale)
            out.append(Finding(
                "BOOKMARK_STALE_VISUAL", WARNING, "broken", f"{g.BOOKMARK}:{rep.name}/{b.id}",
                f"Le signet « {b.display_name} » a enregistré un autre type de visuel que celui de la page : {desc}.",
                "Mettre à jour le type de visuel dans le signet et retirer le tri (orderBy) enregistré pour l'ancien "
                "visuel, sinon le signet peut réafficher un état invalide.",
                "fix", {"report": rep.name, "bookmark": b.id, "visuals": stale},
            ))
    return out
