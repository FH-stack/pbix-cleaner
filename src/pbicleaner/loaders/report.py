"""Report loaders: PBIR folder format and legacy ``report.json`` / PBIX ``Report/Layout``."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from ..model.report import (
    Bookmark,
    CustomVisualDecl,
    DatasetReference,
    Page,
    Report,
    ReportFilter,
    ReportMeasureDef,
    Visual,
)
from .fieldrefs import extract_field_refs


def _read_json(path: Path) -> Any:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"cannot decode JSON file {path}")


def _loads_maybe(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return None
    return v


def _filters(raw: Any, scope: str, owner: str, legacy: bool) -> list[ReportFilter]:
    raw = _loads_maybe(raw)
    if isinstance(raw, dict):
        raw = raw.get("filters", [])
    out = []
    for f in raw or []:
        if not isinstance(f, dict):
            continue
        out.append(
            ReportFilter(
                scope=scope,
                owner_id=owner,
                name=f.get("name"),
                filter_type=f.get("type"),
                refs=extract_field_refs(f, context="filter", parse_json_strings=legacy),
                is_hidden=bool(f.get("isHiddenInViewMode")),
                is_locked=bool(f.get("isLockedInViewMode")),
            )
        )
    return out


def _title(objects: Any) -> Optional[str]:
    try:
        title = objects["title"][0]["properties"]["text"]["expr"]["Literal"]["Value"]
        return title.strip("'")
    except (KeyError, IndexError, TypeError):
        return None


def _dataset_reference(report_dir: Path) -> Optional[DatasetReference]:
    pbir = report_dir / "definition.pbir"
    if not pbir.exists():
        return None
    data = _read_json(pbir)
    ref = data.get("datasetReference") or {}
    if ref.get("byPath"):
        return DatasetReference("byPath", path=ref["byPath"].get("path"))
    if ref.get("byConnection"):
        bc = ref["byConnection"]
        return DatasetReference("byConnection", connection=bc.get("connectionString") or json.dumps(bc))
    return None


def _custom_visuals(data: dict) -> list[CustomVisualDecl]:
    """``publicCustomVisuals`` (AppSource) + custom visual resource packages (private / organisational)."""
    out: list[CustomVisualDecl] = []
    seen: set[str] = set()
    for name in data.get("publicCustomVisuals") or []:
        if isinstance(name, str) and name not in seen:
            seen.add(name)
            out.append(CustomVisualDecl(name, "public"))
    for pkg in data.get("resourcePackages") or []:
        if not isinstance(pkg, dict):
            continue
        rp = pkg.get("resourcePackage", pkg)  # legacy wraps each package
        ptype = rp.get("type")
        is_cv = ptype == 0 if isinstance(ptype, int) else "customvisual" in str(ptype or "").lower()
        name = rp.get("name")
        if is_cv and isinstance(name, str) and name not in seen:
            seen.add(name)
            out.append(CustomVisualDecl(name, "private"))
    return out


def _visual_states(es: dict) -> list[dict]:
    """Visual states recorded by a bookmark: page, visual name, visualType, orderBy present."""
    out = []
    for pid, sec in ((es or {}).get("sections") or {}).items():
        if not isinstance(sec, dict):
            continue
        for vname, vc in (sec.get("visualContainers") or {}).items():
            sv = (vc or {}).get("singleVisual") if isinstance(vc, dict) else None
            if isinstance(sv, dict) and sv.get("visualType"):
                out.append({"page": pid, "visual": vname, "visual_type": sv["visualType"],
                            "order_by": bool(sv.get("orderBy"))})
    return out


# --------------------------------------------------------------------------- #
# PBIR (definition/ folder, one JSON file per page / visual / bookmark)
# --------------------------------------------------------------------------- #


def load_pbir(report_dir: Path | str) -> Report:
    report_dir = Path(report_dir)
    definition = report_dir / "definition"
    rep = Report(
        name=report_dir.name.removesuffix(".Report"),
        format="pbir",
        root_path=str(report_dir),
        dataset=_dataset_reference(report_dir),
    )
    rj = definition / "report.json"
    if rj.exists():
        rj_data = _read_json(rj)
        rep.filters = _filters(rj_data.get("filterConfig"), "report", "report", False)
        rep.custom_visuals = _custom_visuals(rj_data)

    order: list[str] = []
    pages_json = definition / "pages" / "pages.json"
    if pages_json.exists():
        order = _read_json(pages_json).get("pageOrder", [])

    for page_file in sorted((definition / "pages").glob("*/page.json")):
        pj = _read_json(page_file)
        pid = pj.get("name") or page_file.parent.name
        binding = (pj.get("pageBinding") or {}).get("type")
        page = Page(
            id=pid,
            display_name=pj.get("displayName", pid),
            ordinal=order.index(pid) if pid in order else len(order),
            is_hidden=pj.get("visibility") == "HiddenInViewMode",
            page_type=(binding or pj.get("type") or None),
            source_file=str(page_file.relative_to(report_dir)),
        )
        page.filters = _filters(pj.get("filterConfig"), "page", pid, False)
        # drillthrough / tooltip parameters reference fields too
        if pj.get("pageBinding"):
            refs = extract_field_refs(pj["pageBinding"], context="filter")
            if refs:
                page.filters.append(ReportFilter("page", pid, "pageBinding", binding, refs))
        for vf in sorted(page_file.parent.glob("visuals/*/visual.json")):
            vj = _read_json(vf)
            vis = vj.get("visual") or {}
            vid = vj.get("name") or vf.parent.name
            visual = Visual(
                id=vid,
                page_id=pid,
                visual_type=vis.get("visualType") or ("group" if "visualGroup" in vj else None),
                title=_title(vis.get("visualContainerObjects")),
                refs=extract_field_refs(vis, context="field"),
                is_hidden=bool(vj.get("isHidden")),
                is_group="visualGroup" in vj,
                parent_group=vj.get("parentGroupName"),
                source_file=str(vf.relative_to(report_dir)),
            )
            visual.has_query = bool(visual.refs) or bool((vis.get("query") or {}).get("queryState"))
            visual.filters = _filters(vj.get("filterConfig"), "visual", vid, False)
            page.visuals.append(visual)
        rep.pages.append(page)
    rep.pages.sort(key=lambda p: p.ordinal)

    bm_dir = definition / "bookmarks"
    groups: dict[str, str] = {}
    if (bm_dir / "bookmarks.json").exists():
        for item in _read_json(bm_dir / "bookmarks.json").get("items", []):
            for child in item.get("children", []) or []:
                groups[child] = item.get("displayName") or item.get("name")
    for bf in sorted(bm_dir.glob("*.bookmark.json")):
        bj = _read_json(bf)
        rep.bookmarks.append(_bookmark(bj, groups, str(bf.relative_to(report_dir)), legacy=False))

    ext = definition / "reportExtensions.json"
    if ext.exists():
        rep.report_measures = _report_measures(_read_json(ext))
    return rep


def _bookmark(bj: dict, groups: dict[str, str], source: Optional[str], legacy: bool) -> Bookmark:
    es = _loads_maybe(bj.get("explorationState")) or {}
    bid = bj.get("name", "")
    return Bookmark(
        id=bid,
        display_name=bj.get("displayName", bid),
        page_id=es.get("activeSection"),
        refs=extract_field_refs(es, context="bookmark", parse_json_strings=legacy),
        target_visuals=list((bj.get("options") or {}).get("targetVisualNames", []) or []),
        group=groups.get(bid),
        source_file=source,
        visual_states=_visual_states(es),
    )


def _report_measures(data: Any) -> list[ReportMeasureDef]:
    out = []
    for ent in (data or {}).get("entities", []):
        for m in ent.get("measures", []):
            out.append(
                ReportMeasureDef(
                    table=ent.get("name", ""),
                    name=m["name"],
                    expression=m.get("expression", ""),
                    format_string=m.get("formatString"),
                )
            )
    return out


# --------------------------------------------------------------------------- #
# Legacy single-file layout (report.json in PBIP, Report/Layout in .pbix)
# --------------------------------------------------------------------------- #


def load_legacy_layout(data: dict, name: str, root_path: Optional[str] = None) -> Report:
    rep = Report(name=name, format="legacy", root_path=root_path)
    rep.filters = _filters(data.get("filters"), "report", "report", True)
    rep.custom_visuals = _custom_visuals(data)
    config = _loads_maybe(data.get("config")) or {}

    for idx, sec in enumerate(data.get("sections", [])):
        pid = sec.get("name") or f"section{idx}"
        sconf = _loads_maybe(sec.get("config")) or {}
        page = Page(
            id=pid,
            display_name=sec.get("displayName", pid),
            ordinal=sec.get("ordinal", idx),
            is_hidden=sconf.get("visibility") == 1,
            page_type={1: "Tooltip"}.get(sconf.get("type")) if isinstance(sconf.get("type"), int) else None,
        )
        page.filters = _filters(sec.get("filters"), "page", pid, True)
        for vidx, vc in enumerate(sec.get("visualContainers", [])):
            vconf = _loads_maybe(vc.get("config")) or {}
            sv = vconf.get("singleVisual") or {}
            vid = vconf.get("name") or f"{pid}_visual{vidx}"
            payload = {
                "config": vconf,
                "query": _loads_maybe(vc.get("query")),
                "dataTransforms": _loads_maybe(vc.get("dataTransforms")),
            }
            visual = Visual(
                id=vid,
                page_id=pid,
                visual_type=sv.get("visualType") or ("group" if "singleVisualGroup" in vconf else None),
                title=_title(sv.get("vcObjects")),
                refs=[r for r in extract_field_refs(payload, parse_json_strings=True)],
                is_group="singleVisualGroup" in vconf,
                parent_group=vconf.get("parentGroupName"),
                is_hidden=bool(sv.get("display", {}).get("mode") == "hidden"),
            )
            visual.has_query = bool(visual.refs) or bool(payload["query"]) or bool(sv.get("prototypeQuery"))
            visual.filters = _filters(vc.get("filters"), "visual", vid, True)
            page.visuals.append(visual)
        rep.pages.append(page)

    def walk_bookmarks(items: list, group: Optional[str]) -> None:
        for b in items or []:
            if b.get("children"):
                walk_bookmarks(b["children"], b.get("displayName"))
            else:
                bm = _bookmark(b, {}, None, legacy=True)
                bm.group = group
                rep.bookmarks.append(bm)

    walk_bookmarks(config.get("bookmarks", []), None)
    rep.report_measures = _report_measures(config.get("modelExtensions", [{}])[0] if config.get("modelExtensions") else None)
    return rep


def load_legacy_report_dir(report_dir: Path | str) -> Report:
    report_dir = Path(report_dir)
    data = _read_json(report_dir / "report.json")
    rep = load_legacy_layout(data, report_dir.name.removesuffix(".Report"), str(report_dir))
    rep.dataset = _dataset_reference(report_dir)
    return rep


def load_report_dir(report_dir: Path | str) -> Report:
    """Load a ``*.Report`` folder, whatever its internal format."""
    report_dir = Path(report_dir)
    if (report_dir / "definition" / "pages").exists() or (report_dir / "definition" / "report.json").exists():
        return load_pbir(report_dir)
    if (report_dir / "report.json").exists():
        return load_legacy_report_dir(report_dir)
    raise FileNotFoundError(f"{report_dir} contains neither definition/ (PBIR) nor report.json")
