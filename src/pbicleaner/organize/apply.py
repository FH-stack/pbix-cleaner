"""Write measure display folders: TMDL (surgical line edit), model.bim (JSON) or
a .pbix open in Power BI Desktop (TOM). Same safety net as the cleanup:
backup -> apply -> re-analyse -> validation -> automatic rollback.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from ..analysis.analyzer import AnalysisOptions, AnalysisResult, analyze
from ..cleanup.planner import Plan
from ..cleanup.runner import (_common_root, _copy_tree, _live_backup, _project_dirs, create_backup,
                              restore_backup, simulate_bim, validate)
from ..loaders.tmdl import _indent_of
from ..model import graph as g
from .folders import FolderOptions, FolderProposal, normalise_folder, suggest

SUPPORTED = ("tmdl", "bim", "live")
UNSUPPORTED_NOTE = (
    "Le rangement des mesures s'applique à un projet PBIP (TMDL ou model.bim) ou à un .pbix ouvert dans "
    "Power BI Desktop. Un .pbit ou un .vpax est en lecture seule : ouvre le rapport dans Power BI Desktop, "
    "puis relance pbicleaner sur le fichier ouvert ou enregistre-le en projet .pbip."
)


def _tmdl_value(folder: str) -> str:
    if folder != folder.strip() or folder[:1] in ("'", '"'):
        return '"' + folder.replace('"', '""') + '"'
    return folder


def _measure_nodes(result: AnalysisResult, mapping: dict[str, str]):
    model = result.project.model
    for mid, folder in mapping.items():
        n = result.graph.nodes.get(mid)
        if n is None or n.kind != g.MEASURE or n.attrs.get("origin") == "report":
            continue
        m = model.find_measure(n.name, n.table)
        if m is not None:
            yield m, folder


def resolve_mapping(result: AnalysisResult, folders: Optional[dict] = None,
                    options: Optional[FolderOptions] = None) -> tuple[dict[str, str], FolderProposal]:
    """Explicit {measure id: folder} (edited in the UI) or the automatic suggestion."""
    proposal = suggest(result, options)
    if folders is None:
        mapping = proposal.mapping()
    else:
        mapping = {mid: normalise_folder(f) for mid, f in folders.items()}
    model = result.project.model
    out = {}
    for mid, f in mapping.items():
        n = result.graph.nodes.get(mid)
        if n is None or n.kind != g.MEASURE:
            continue
        m = model.find_measure(n.name, n.table)
        if m is not None and (m.display_folder or "") != f:
            out[mid] = f
    return out, proposal


# ---------------------------------------------------------------------------
def write_tmdl(result: AnalysisResult, mapping: dict[str, str], sm_dir: Path) -> dict:
    changes, warnings, files = [], [], set()
    edits: dict[Path, list[tuple[int, int, list[str]]]] = {}
    cache: dict[Path, list[str]] = {}
    for m, folder in _measure_nodes(result, mapping):
        if m.span is None:
            warnings.append(f"position inconnue pour [{m.name}] : dossier non modifié")
            continue
        path = sm_dir / m.span.file
        lines = cache.setdefault(path, path.read_text(encoding="utf-8-sig").splitlines())
        i = m.span.start_line - 1
        while i < m.span.end_line and lines[i].strip().startswith("///"):
            i += 1
        d = _indent_of(lines[i])
        j = i + 1
        if "```" in lines[i]:
            while j < len(lines) and lines[j].strip() != "```":
                j += 1
            j += 1
        while j < m.span.end_line and (not lines[j].strip() or _indent_of(lines[j]) >= d + 2):
            j += 1
        existing = next((k for k in range(j, m.span.end_line)
                         if _indent_of(lines[k]) == d + 1 and lines[k].strip().startswith("displayFolder")
                         and lines[k].strip()[len("displayFolder"):].lstrip().startswith(":")), None)
        prefix = "\t" * (d + 1)
        fmt = next((k for k in range(j, m.span.end_line)
                    if _indent_of(lines[k]) == d + 1 and lines[k].strip().startswith("formatString:")), None)
        if fmt is not None:  # canonical order: formatString, displayFolder, lineageTag
            j = fmt + 1
        if folder:
            new = [f"{prefix}displayFolder: {_tmdl_value(folder)}"]
            op = (existing + 1, existing + 1, new) if existing is not None else (j + 1, j, new)
        elif existing is not None:
            op = (existing + 1, existing + 1, [])
        else:
            continue
        edits.setdefault(path, []).append(op)
        changes.append(f"[{m.name}] ({m.table}) : {m.display_folder or '—'} → {folder or '—'}")
    for path, ops in edits.items():
        lines = list(cache[path])
        for s, e, repl in sorted(ops, key=lambda o: (o[0], o[1]), reverse=True):
            lines[s - 1:e] = repl
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files.add(str(path))
    # translated folders would still show the old layout in that language
    cultures = sm_dir / "definition" / "cultures"
    if mapping and cultures.is_dir():
        for f in sorted(cultures.glob("*.tmdl")):
            if "translatedDisplayFolder" in f.read_text(encoding="utf-8-sig"):
                warnings.append(f"La culture {f.stem} traduit des dossiers d'affichage : vérifie ses traductions.")
    return {"changes": changes, "warnings": warnings, "files_modified": sorted(files), "files_deleted": []}


def set_folders_in_bim(bim: dict, ops: list[dict]) -> dict:
    return simulate_bim(bim, ops)


def _ops(result: AnalysisResult, mapping: dict[str, str]) -> list[dict]:
    return [{"action": "folder", "kind": g.MEASURE, "table": m.table, "name": m.name, "folder": f,
             "label": f"[{m.name}] ({m.table}) : {m.display_folder or '—'} → {f or '—'}"}
            for m, f in _measure_nodes(result, mapping)]


def write_bim(result: AnalysisResult, mapping: dict[str, str], bim_path: Path) -> dict:
    raw = bim_path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    data = json.loads(raw.decode("utf-8-sig"))
    ops = _ops(result, mapping)
    new = set_folders_in_bim(data, ops)
    text = json.dumps(new, indent=2, ensure_ascii=False) + "\n"
    bim_path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return {"changes": [o["label"] for o in ops], "warnings": [], "files_modified": [str(bim_path)],
            "files_deleted": []}


# ---------------------------------------------------------------------------
def check(before: AnalysisResult, after: AnalysisResult, mapping: dict[str, str]) -> dict:
    v = validate(before, after, Plan())
    model = after.project.model
    if model is not None:
        for mid, folder in mapping.items():
            n = before.graph.nodes[mid]
            m = model.find_measure(n.name, n.table)
            if m is None:
                v["problems"].append(f"mesure disparue : {mid}")
            elif (m.display_folder or "") != folder:
                v["problems"].append(f"dossier non appliqué : {mid} ({m.display_folder!r} au lieu de {folder!r})")
        nb = lambda r: sum(1 for _ in r.project.model.all_measures())  # noqa: E731
        if nb(before) != nb(after):
            v["problems"].append("le nombre de mesures a changé")
    v["ok"] = not v["problems"]
    return v


def _write(result: AnalysisResult, mapping: dict[str, str], sm_dir: Path) -> dict:
    model = result.project.model
    if model.source_format == "tmdl":
        return write_tmdl(result, mapping, sm_dir)
    bim = sm_dir / Path(model.root_path).name
    return write_bim(result, mapping, bim)


def _tree_after(proposal: FolderProposal, mapping: dict[str, str]) -> dict:
    tree: dict[str, list[str]] = {}
    for s in proposal.suggestions:
        f = mapping.get(s.id, s.current or "")
        tree.setdefault(f, []).append(s.name)
    return {k: sorted(v, key=str.lower) for k, v in sorted(tree.items(), key=lambda kv: kv[0].lower())}


def _base(result: AnalysisResult, mapping, proposal, dry_run: bool) -> dict:
    return {"dry_run": dry_run, "count": len(mapping), "mapping": mapping, "tree": _tree_after(proposal, mapping),
            "notes": proposal.notes}


def run(path: str | Path, folders: Optional[dict] = None, options: Optional[FolderOptions] = None,
        extra_reports: Optional[list] = None, analysis_options: Optional[AnalysisOptions] = None,
        dry_run: bool = True) -> dict:
    """Preview (dry_run=True: applied on a temporary copy) or apply the folder layout."""
    before = analyze(path, extra_reports, analysis_options)
    model = before.project.model
    if model is None or model.source_format not in SUPPORTED:
        return {"dry_run": dry_run, "count": 0, "mapping": {}, "notes": [UNSUPPORTED_NOTE],
                "validation": {"ok": False, "problems": [UNSUPPORTED_NOTE]}}
    mapping, proposal = resolve_mapping(before, folders, options)
    out = _base(before, mapping, proposal, dry_run)
    if not mapping:
        out.update({"validation": {"ok": True, "problems": []}, "log": None, "backup": None})
        return out
    if model.source_format == "live":
        return _live(before, mapping, out, analysis_options, dry_run, path, extra_reports)
    path = Path(path).resolve()
    sm_dir, reports = _project_dirs(before)
    if dry_run:
        with tempfile.TemporaryDirectory(prefix="pbicleaner_folders_") as tmp:
            tmp = Path(tmp)
            dirs = [sm_dir, *reports.values()]
            root = _common_root(dirs + ([path] if path.is_file() else []))
            if root in dirs:
                root = root.parent
            for d in dirs:
                _copy_tree(d, tmp / d.resolve().relative_to(root))
            if path.is_file():
                shutil.copy2(path, tmp / path.relative_to(root))
            log = _write(before, mapping, tmp / sm_dir.resolve().relative_to(root))
            t_extra = [tmp / Path(r).resolve().relative_to(root) for r in (extra_reports or [])]
            after = analyze(tmp / path.relative_to(root), t_extra, analysis_options)
            log["files_modified"] = [str(Path(f).relative_to(tmp)) for f in log["files_modified"]]
            out.update({"validation": check(before, after, mapping), "log": log, "backup": None})
        return out
    backup = create_backup(before, path)
    out["backup"] = str(backup)
    try:
        log = _write(before, mapping, sm_dir)
        after = analyze(path, extra_reports, analysis_options)
        validation = check(before, after, mapping)
    except Exception as exc:  # noqa: BLE001 – any failure triggers the rollback
        log, validation = None, {"ok": False, "problems": [f"erreur pendant l'écriture : {exc}"]}
    out.update({"validation": validation, "log": log, "rolled_back": False})
    if not validation["ok"]:
        restore_backup(backup, backup.parent.parent)
        out["rolled_back"] = True
    else:
        from ..cleanup.journal import append_entry

        changes = (log or {}).get("changes") if isinstance(log, dict) else getattr(log, "changes", None)
        append_entry(backup.parent.parent, "dossiers de mesures", str(path),
                     list(changes or [f"{len(mapping)} mesure(s) rangée(s) dans des dossiers"]), str(backup))
    return out


def _live(before: AnalysisResult, mapping, out: dict, options, dry_run: bool, path, extra_reports) -> dict:
    from ..cleanup.runner import _analyze_bim
    from ..loaders import live

    info = before.project.live
    ops = _ops(before, mapping)
    simulated = _analyze_bim(before, set_folders_in_bim(info["bim"], ops), options)
    validation = check(before, simulated, mapping)
    log = {"operations": ops, "changes": [o["label"] for o in ops], "warnings": [], "files_modified": []}
    out.update({"live": True, "log": log, "backup": None, "rolled_back": False})
    if dry_run or not validation["ok"]:
        if not validation["ok"] and not dry_run:
            validation["problems"].insert(0, "simulation refusée : rien n'a été envoyé à Power BI Desktop")
        out["validation"] = validation
        return out
    if info.get("read_only"):
        from ..cleanup.runner import READ_ONLY_MSG

        out["validation"] = {"ok": False, "problems": [READ_ONLY_MSG]}
        return out
    backup = _live_backup(info.get("pbix"))
    out["backup"] = str(backup) if backup else None
    try:
        log["applied"] = live.apply_changes(info["port"], ops, info.get("exe_dir"))
        validation = check(before, analyze(path, extra_reports, options), mapping)
    except Exception as exc:  # noqa: BLE001
        validation = {"ok": False, "problems": [str(exc)]}
    if not validation["ok"]:
        validation["problems"].append(
            "Pour annuler : ferme Power BI Desktop SANS enregistrer, le fichier .pbix reste intact.")
    out["validation"] = validation
    return out
