"""High-level facade: path -> AnalysisResult (inventory, graph, usage, findings, score)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..loaders.project import Project, load_project
from ..model import graph as g
from ..model.graph import DependencyGraph
from .builder import BuildResult, build_graph
from .datetables import date_table_rules
from .pq_audit import pq_rules
from .report_rules import bookmark_rules, weight_rules
from .rules import Finding, health_score, run_rules
from .usage import UsageResult, compute_usage, explain
from .weight import DEFAULT_HEAVY_PAGE, ReportWeight, report_weight


@dataclass
class AnalysisOptions:
    include_rls: bool = True  # RLS/OLS expressions keep objects alive
    keep: list[str] = field(default_factory=list)  # node ids to always treat as used
    heavy_page_threshold: int = DEFAULT_HEAVY_PAGE  # HEAVY_PAGE: more objects than this on a page
    vpax: Optional[str] = None  # .vpax read next to a .pbip / folder: real sizes and cardinalities


@dataclass
class AnalysisResult:
    project: Project
    build: BuildResult
    usage: UsageResult
    findings: list[Finding]
    score: dict
    weight: ReportWeight = field(default_factory=ReportWeight)
    date_tables: list[dict] = field(default_factory=list)

    @property
    def graph(self) -> DependencyGraph:
        return self.build.graph

    def unused(self, kind: Optional[str] = None) -> list[str]:
        return sorted(
            nid for nid, u in self.usage.usage.items()
            if not u.used and (kind is None or self.graph.nodes[nid].kind == kind)
        )

    def why(self, node_id: str) -> list[str]:
        return [f"{e.source} --{e.kind}--> {e.target}" for e in explain(self.graph, self.usage, node_id)]

    def summary(self) -> dict:
        model = self.project.model
        kinds = [g.TABLE, g.COLUMN, g.MEASURE, g.HIERARCHY, g.RELATIONSHIP, g.EXPRESSION, g.FUNCTION]
        counts = {}
        for k in kinds:
            ids = [n.id for n in self.graph.nodes_of_kind(k)]
            unused = [i for i in ids if not self.usage.is_used(i)]
            counts[k] = {"total": len(ids), "unused": len(unused)}
        sev = {s: sum(1 for f in self.findings if f.severity == s) for s in ("error", "warning", "info")}
        return {
            "model": model.name if model else None,
            "model_format": model.source_format if model else None,
            "reports": [
                {"name": r.name, "format": r.format, "pages": len(r.pages),
                 "visuals": sum(1 for v in r.all_visuals() if not v.is_group),
                 "bookmarks": len(r.bookmarks), "thin": r.is_thin}
                for r in self.project.reports
            ],
            "objects": counts,
            "findings": sev,
            "health": self.score,
            "warnings": self.project.warnings + (model.warnings if model else []),
            "sizes": bool(model and model.sizes),
            "vpax": self.project.vpax,
        }

    def to_dict(self) -> dict:
        return {
            "summary": self.summary(),
            "usage": {k: v.to_dict() for k, v in sorted(self.usage.usage.items())},
            "findings": [f.to_dict() for f in self.findings],
            "graph": self.graph.to_dict(),
        }


def analyze_project(project: Project, options: Optional[AnalysisOptions] = None) -> AnalysisResult:
    options = options or AnalysisOptions()
    build = build_graph(project)
    model = project.model
    if model is not None and model.sizes:
        for nid, size in model.sizes.items():
            node = build.graph.nodes.get(nid)
            if node is not None:
                node.attrs["size"] = size
    if model is None:
        from ..model.semantic import SemanticModel
        model = SemanticModel(name="<none>")
    usage = compute_usage(
        build.graph, model, build.report_roots, build.rls_roots,
        include_rls=options.include_rls, keep=options.keep,
    )
    findings = run_rules(model, build, usage)
    weight = report_weight(project.reports, options.heavy_page_threshold)
    findings += weight_rules(weight) + bookmark_rules(project.reports)
    findings += pq_rules(project.model)
    date_findings, dates = date_table_rules(project.model)
    findings += date_findings
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda x: (order[x.severity], x.category, x.rule, x.object_id or ""))
    return AnalysisResult(project, build, usage, findings, health_score(model, usage, findings), weight, dates)


def analyze(path: str | Path, extra_reports: Optional[list] = None,
            options: Optional[AnalysisOptions] = None) -> AnalysisResult:
    project = load_project(path, extra_reports)
    if options and options.vpax:
        from ..loaders.vpax import attach_vpax_sizes

        attach_vpax_sizes(project, options.vpax)
    return analyze_project(project, options)
