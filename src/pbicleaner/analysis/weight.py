"""Report weight: what the browser downloads and renders when a page opens.

Two costs that the semantic model does not show:

* **custom visuals** - every *instance* displayed runs in its own sandboxed
  iframe that reloads the visual host scripts (customVisualsHost.js about
  264 KB + visualSandbox.minimal.externals.js about 184 KB, measured on Power
  BI Report Server, May 2026), so the cost grows with the number of
  instances, not the number of visual types;
* **objects per page** - each visual with a query sends a DAX query, and
  shapes, buttons, images, text boxes and groups are still rendered.

Everything here is computed from the report files only (PBIR or legacy).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..model.report import Report

# Size downloaded per custom visual instance (KB): host + sandbox scripts.
KB_PER_INSTANCE = 450
DEFAULT_HEAVY_PAGE = 25

NATIVE_VISUALS = {
    "actionButton", "areaChart", "barChart", "basicShape", "bookmarkNavigator", "card", "cardVisual",
    "clusteredBarChart", "clusteredColumnChart", "columnChart", "decompositionTreeVisual", "donutChart",
    "filledMap", "funnel", "gauge", "hundredPercentStackedAreaChart", "hundredPercentStackedBarChart",
    "hundredPercentStackedColumnChart", "image", "keyDriversVisual", "kpi", "lineChart",
    "lineClusteredColumnComboChart", "lineStackedColumnComboChart", "map", "azureMap", "multiRowCard",
    "pageNavigator", "pieChart", "pivotTable", "qnaVisual", "ribbonChart", "scatterChart", "scriptVisual",
    "pythonVisual", "shape", "shapeMap", "slicer", "advancedSlicerVisual", "listSlicer", "textSlicer",
    "stackedAreaChart", "tableEx", "textbox", "treemap", "waterfallChart", "aiNarratives",
    "rdlVisual", "paginatedReportVisual", "esriVisual", "PowerApps_PowerAppsVisual", "group",
}
CARD_TYPES = {"card", "cardVisual", "multiRowCard", "kpi"}
SHAPE_TYPES = {"shape", "basicShape"}

# Known AppSource visuals: friendly name + native replacement (prefix of the visual id, lower case)
REPLACEMENTS = {
    "advancecard": ("Advance Card",
                    "Remplacer par une carte native (« Carte » ou « Carte (nouvelle) ») et une mesure texte "
                    "« libellé : valeur » pour garder le libellé, l'unité et la mise en forme conditionnelle."),
    "chicletslicer": ("Chiclet Slicer",
                      "Remplacer par un segment natif en style « Vignettes » (Format › Paramètres du segment › "
                      "Style), avec images si besoin via une colonne d'URL."),
    "hierarchyslicer": ("Hierarchy Slicer", "Remplacer par un segment natif en liste sur une hiérarchie."),
    "textfilter": ("Text Filter", "Remplacer par le segment natif « Texte » (segment de type texte)."),
    "wordcloud": ("Word Cloud", "Remplacer par un histogramme trié ou un treemap natif."),
    "sankey": ("Sankey", "Garder seulement si le flux est indispensable ; sinon une matrice ou un graphique natif."),
}


def _known(name: str) -> tuple[Optional[str], Optional[str]]:
    low = name.lower()
    for prefix, (friendly, reco) in REPLACEMENTS.items():
        if low.startswith(prefix):
            return friendly, reco
    return None, None


def friendly_name(name: str) -> str:
    known, _ = _known(name)
    if known:
        return known
    # AppSource ids end with a GUID (32 hex) or a 13-digit timestamp
    base = re.sub(r"([0-9A-F]{32}|[0-9]{10,})$", "", name) or name
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()


def looks_custom(visual_type: Optional[str]) -> bool:
    if not visual_type or visual_type in NATIVE_VISUALS:
        return False
    return bool(re.search(r"([0-9A-Fa-f]{32}|[0-9]{10,})$", visual_type))


def page_category(visual) -> str:
    vt = visual.visual_type or ""
    if visual.is_group:
        return "groups"
    if vt in SHAPE_TYPES:
        return "shapes"
    if vt == "actionButton":
        return "buttons"
    if vt == "image":
        return "images"
    if vt == "textbox":
        return "textboxes"
    if visual.has_query:
        return "query"
    return "other"


CATEGORY_FR = {"query": "visuels avec requête", "shapes": "formes", "buttons": "boutons", "images": "images",
               "textboxes": "zones de texte", "groups": "groupes", "other": "autres"}


@dataclass
class CustomVisualUsage:
    report: str
    name: str
    friendly: str
    declared: bool
    source: Optional[str]  # public | private | None (not declared)
    pages: dict[str, int] = field(default_factory=dict)  # page display name -> instances
    replacement: Optional[str] = None

    @property
    def instances(self) -> int:
        return sum(self.pages.values())

    @property
    def node_id(self) -> str:
        return f"customvisual:{self.report}/{self.name}"

    @property
    def estimated_kb(self) -> int:
        return self.instances * KB_PER_INSTANCE

    def to_dict(self) -> dict:
        return {"id": self.node_id, "report": self.report, "name": self.name, "friendly": self.friendly,
                "declared": self.declared, "source": self.source, "pages": self.pages,
                "instances": self.instances, "estimated_kb": self.estimated_kb, "replacement": self.replacement}


@dataclass
class PageWeight:
    report: str
    page_id: str
    page: str
    hidden: bool
    counts: dict[str, int]
    cards: int
    custom_instances: int
    heavy: bool = False

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def node_id(self) -> str:
        return f"page:{self.report}/{self.page_id}"

    def to_dict(self) -> dict:
        return {"id": self.node_id, "report": self.report, "page": self.page, "hidden": self.hidden,
                "counts": self.counts, "total": self.total, "cards": self.cards,
                "custom_instances": self.custom_instances,
                "estimated_kb": self.custom_instances * KB_PER_INSTANCE, "heavy": self.heavy}


@dataclass
class ReportWeight:
    custom_visuals: list[CustomVisualUsage] = field(default_factory=list)
    pages: list[PageWeight] = field(default_factory=list)
    threshold: int = DEFAULT_HEAVY_PAGE

    def to_dict(self) -> dict:
        return {"custom_visuals": [c.to_dict() for c in self.custom_visuals],
                "pages": [p.to_dict() for p in self.pages], "threshold": self.threshold,
                "kb_per_instance": KB_PER_INSTANCE,
                "estimated_kb": sum(c.estimated_kb for c in self.custom_visuals)}


def report_weight(reports: list[Report], threshold: int = DEFAULT_HEAVY_PAGE) -> ReportWeight:
    out = ReportWeight(threshold=threshold)
    for rep in reports:
        declared = {cv.name: cv for cv in rep.custom_visuals}
        usages: dict[str, CustomVisualUsage] = {}
        for name, cv in declared.items():
            friendly, reco = _known(name)
            usages[name] = CustomVisualUsage(rep.name, name, friendly or friendly_name(name), True, cv.source,
                                             replacement=reco)
        for page in rep.pages:
            counts = {k: 0 for k in CATEGORY_FR}
            cards = custom = 0
            for v in page.visuals:
                counts[page_category(v)] += 1
                vt = v.visual_type or ""
                if vt in declared or looks_custom(vt):
                    custom += 1
                    u = usages.get(vt)
                    if u is None:
                        friendly, reco = _known(vt)
                        u = usages[vt] = CustomVisualUsage(rep.name, vt, friendly or friendly_name(vt), False,
                                                           None, replacement=reco)
                    u.pages[page.display_name] = u.pages.get(page.display_name, 0) + 1
                    if _known(vt)[0] == "Advance Card":
                        cards += 1
                elif vt in CARD_TYPES:
                    cards += 1
            pw = PageWeight(rep.name, page.id, page.display_name, page.is_hidden, counts, cards, custom)
            pw.heavy = pw.total > threshold
            out.pages.append(pw)
        out.custom_visuals += sorted(usages.values(), key=lambda u: (-u.instances, u.name.lower()))
    return out
