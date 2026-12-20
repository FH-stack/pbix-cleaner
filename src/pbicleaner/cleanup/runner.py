"""Orchestration: backup -> plan -> (dry-run | execute) -> validation -> rollback if needed."""
from __future__ import annotations

import copy
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..analysis.analyzer import AnalysisOptions, AnalysisResult, analyze
from ..model import graph as g
from .executor import Executor
from .planner import Plan, build_plan

_SKIP = {"cache.abf"}  # Power BI Desktop data cache: large and regenerated


def _project_dirs(result: AnalysisResult) -> tuple[Path, dict[str, Path]]:
    model = result.project.model
    sm_dir = Path(model.root_path).parent
    reports = {r.name: Path(r.root_path) for r in result.project.reports if r.root_path and Path(r.root_path).is_dir()}
    return sm_dir, reports


def _common_root(paths: list[Path]) -> Path:
    return Path(os.path.commonpath([str(p.resolve()) for p in paths]))


def _copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=lambda d, names: [n for n in names if n in _SKIP], dirs_exist_ok=True)


def create_backup(result: AnalysisResult, input_path: Path) -> Path:
    sm_dir, reports = _project_dirs(result)
    dirs = [sm_dir, *reports.values()]
    root = _common_root(dirs + ([input_path] if input_path.is_file() else []))
    if root in dirs:
        root = root.parent
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = root / "_pbicleaner_backups" / f"{sm_dir.name.removesuffix('.SemanticModel')}_{stamp}"
    for d in dirs:
        _copy_tree(d, dest / d.resolve().relative_to(root))
    if input_path.is_file():
        shutil.copy2(input_path, dest / input_path.resolve().relative_to(root))
    (dest / "LISEZMOI.txt").write_text(
        "Sauvegarde automatique créée par pbicleaner avant optimisation.\n"
        f"Date : {stamp}\nDossier d'origine : {root}\n"
        "Pour restaurer : utiliser le bouton « Restaurer » de l'application, ou recopier ces dossiers "
        "à leur emplacement d'origine.\n",
        encoding="utf-8",
    )
    return dest


def restore_backup(backup: Path, root: Path) -> list[str]:
    """Put back every file of the backup; remove files created since (except Desktop cache)."""
    from .data import is_data_backup, restore_data_backup

    if is_data_backup(backup):  # data removal: only the cache files go back
        return restore_data_backup(backup, root)
    restored = []
    for top in [p for p in backup.iterdir() if p.is_dir()]:
        target = root / top.name
        if target.exists():
            for f in target.rglob("*"):
                if f.is_file() and f.name not in _SKIP and not (backup / f.relative_to(root)).exists():
                    f.unlink()
        _copy_tree(top, target)
        restored.append(str(target))
    for f in backup.iterdir():
        if f.is_file() and f.name != "LISEZMOI.txt":
            shutil.copy2(f, root / f.name)
    return restored


def _key(f) -> tuple:
    return (f.rule, f.object_id or "", f.message)


def validate(before: AnalysisResult, after: AnalysisResult, plan: Plan) -> dict:
    """Checks that nothing that worked before is broken after the cleanup."""
    problems: list[str] = []
    bad_rules = {"BROKEN_REFERENCE", "UNRESOLVED_DAX_REFERENCE", "BOOKMARK_STALE_FIELD", "BOOKMARK_STALE_VISUAL"}
    before_bad = {_key(f) for f in before.findings if f.rule in bad_rules}
    for f in after.findings:
        if f.rule in bad_rules and _key(f) not in before_bad:
            problems.append(f"nouvelle référence cassée : {f.object_id} – {f.message}")
    model_after = after.project.model
    if model_after is None:
        problems.append("le modèle ne se charge plus")
    else:
        known = set(before.project.model.warnings) if before.project.model else set()
        for w in model_after.warnings:
            if w not in known:
                problems.append(f"modèle invalide : {w}")
    # report weight: removed custom visuals are gone, and no visual lost its declaration
    cv_before = {c.node_id: c for c in before.weight.custom_visuals}
    cv_after = {c.node_id: c for c in after.weight.custom_visuals}
    for nid, c in cv_after.items():
        b = cv_before.get(nid)
        if c.instances and not c.declared and b is not None and b.declared:
            problems.append(f"visuel personnalisé utilisé mais plus déclaré : {c.friendly}")
    for a in plan.actions:
        if a.kind == "customvisual" and a.object_id in cv_after and cv_after[a.object_id].declared:
            problems.append(f"visuel personnalisé non retiré : {a.label}")
    fixed_after = {(f.rule, f.object_id or "") for f in after.findings if f.cleanup_action == "fix"}
    for a in plan.actions:
        if a.action == "fix" and (a.rule, a.object_id) in fixed_after:
            problems.append(f"correction non appliquée : {a.label}")
    deleted = plan.ids("delete")
    for nid, info in before.usage.usage.items():
        if info.used and nid not in deleted and nid not in after.graph.nodes:
            problems.append(f"objet utilisé disparu : {nid}")
    for nid in deleted:
        if nid in after.graph.nodes:
            problems.append(f"objet non supprimé : {nid}")
    return {"ok": not problems, "problems": problems}


def _summary_diff(before: AnalysisResult, after: AnalysisResult) -> dict:
    b, a = before.summary(), after.summary()
    return {
        "before": {"objects": b["objects"], "health": b["health"], "findings": b["findings"]},
        "after": {"objects": a["objects"], "health": a["health"], "findings": a["findings"]},
    }


def _run_on(result: AnalysisResult, plan: Plan, sm_dir: Path, reports: dict[str, Path], remove_pq: bool):
    return Executor(result, plan, sm_dir, reports, remove_pq).run()


def preview(path: str | Path, delete: list[str], hide: Optional[list[str]] = None,
            extra_reports: Optional[list] = None, options: Optional[AnalysisOptions] = None,
            remove_in_power_query: bool = True, fix: Optional[list[str]] = None) -> dict:
    """Dry-run: apply the plan on a temporary copy and analyse the result. Nothing is written."""
    before = analyze(path, extra_reports, options)
    if before.project.live:
        return _live_run(before, delete, hide, options, dry_run=True, fix=fix)
    path = Path(path).resolve()
    plan = build_plan(before, delete, hide, fix)
    out = {"plan": plan.to_dict(), "dry_run": True}
    if not plan.actions:
        out.update({"validation": {"ok": True, "problems": []}, "log": None})
        return out
    sm_dir, reports = _project_dirs(before)
    dirs = [sm_dir, *reports.values()]
    root = _common_root(dirs + ([path] if path.is_file() else []))
    if root in dirs:
        root = root.parent
    with tempfile.TemporaryDirectory(prefix="pbicleaner_preview_") as tmp:
        tmp = Path(tmp)
        for d in dirs:
            _copy_tree(d, tmp / d.resolve().relative_to(root))
        if path.is_file():
            shutil.copy2(path, tmp / path.relative_to(root))
        t_sm = tmp / sm_dir.resolve().relative_to(root)
        t_reports = {k: tmp / v.resolve().relative_to(root) for k, v in reports.items()}
        # the analysis spans refer to sm_dir: re-root them on the copy
        log = _run_on(before, plan, t_sm, t_reports, remove_in_power_query)
        t_input = tmp / path.relative_to(root)
        t_extra = [tmp / Path(r).resolve().relative_to(root) for r in (extra_reports or [])]
        after = analyze(t_input, t_extra, options)
        out["validation"] = validate(before, after, plan)
        out["log"] = log.to_dict()
        out["log"]["files_modified"] = [str(Path(f).relative_to(tmp)) for f in log.files_modified]
        out["log"]["files_deleted"] = [str(Path(f).relative_to(tmp)) for f in log.files_deleted]
        out.update(_summary_diff(before, after))
    return out


def execute(path: str | Path, delete: list[str], hide: Optional[list[str]] = None,
            extra_reports: Optional[list] = None, options: Optional[AnalysisOptions] = None,
            remove_in_power_query: bool = True, fix: Optional[list[str]] = None) -> dict:
    """Real run: backup, apply, validate; automatic rollback if validation fails."""
    before = analyze(path, extra_reports, options)
    if before.project.live:
        return _live_run(before, delete, hide, options, dry_run=False, path=path, extra_reports=extra_reports,
                         fix=fix)
    path = Path(path).resolve()
    plan = build_plan(before, delete, hide, fix)
    out = {"plan": plan.to_dict(), "dry_run": False}
    if not plan.actions:
        out.update({"validation": {"ok": True, "problems": []}, "backup": None, "log": None})
        return out
    backup = create_backup(before, path)
    out["backup"] = str(backup)
    sm_dir, reports = _project_dirs(before)
    try:
        log = _run_on(before, plan, sm_dir, reports, remove_in_power_query)
        after = analyze(path, extra_reports, options)
        validation = validate(before, after, plan)
    except Exception as exc:  # noqa: BLE001 – any failure must trigger the rollback
        log, after, validation = None, None, {"ok": False, "problems": [f"erreur pendant l'exécution : {exc}"]}
    out["validation"] = validation
    out["log"] = log.to_dict() if log else None
    if not validation["ok"]:
        root = backup.parent.parent
        restore_backup(backup, root)
        out["rolled_back"] = True
        return out
    out["rolled_back"] = False
    out.update(_summary_diff(before, after))
    from .journal import append_entry

    append_entry(backup.parent.parent, "optimisation", str(path), log.changes, str(backup),
                 before.score.get("score"), after.score.get("score"))
    return out


# ---------------------------------------------------------------------------
# .pbix opened in Power BI Desktop
# ---------------------------------------------------------------------------
def live_operations(result: AnalysisResult, plan: Plan) -> list[dict]:
    ops = []
    for a in plan.actions:
        n = result.graph.nodes[a.object_id]
        ops.append({"action": a.action, "kind": n.kind, "table": n.name if n.kind == g.TABLE else n.table,
                    "name": n.name, "label": a.label})
    return ops


def simulate_bim(bim: dict, ops: list[dict]) -> dict:
    """Apply live operations to a copy of the TMSL database (in-memory dry-run)."""
    data = copy.deepcopy(bim)
    tables = {t.get("name"): t for t in data.get("model", data).get("tables", [])}
    for op in ops:
        t = tables.get(op["table"])
        if t is None:
            continue
        if op["action"] == "folder":
            for ms in t.get("measures", []):
                if ms.get("name") == op["name"]:
                    if op.get("folder"):
                        ms["displayFolder"] = op["folder"]
                    else:
                        ms.pop("displayFolder", None)
        elif op["action"] == "delete" and op["kind"] == g.MEASURE:
            t["measures"] = [m for m in t.get("measures", []) if m.get("name") != op["name"]]
        elif op["action"] == "hide":
            if op["kind"] == g.TABLE:
                t["isHidden"] = True
            else:
                key = "columns" if op["kind"] == g.COLUMN else "measures"
                for o in t.get(key, []):
                    if o.get("name") == op["name"]:
                        o["isHidden"] = True
    return data


def _analyze_bim(before: AnalysisResult, bim: dict, options) -> AnalysisResult:
    from ..analysis.analyzer import analyze_project
    from ..loaders.bim import load_bim_dict
    from ..loaders.project import Project

    model = load_bim_dict(bim, source_format="live")
    model.name = before.project.model.name
    model.sizes = dict(before.project.model.sizes)
    model.cardinality = dict(before.project.model.cardinality)
    proj = Project(source=before.project.source, model=model, reports=before.project.reports)
    proj.live = dict(before.project.live, bim=bim)
    return analyze_project(proj, options)


def _live_backup(pbix: Optional[str]) -> Optional[Path]:
    if not pbix or not Path(pbix).is_file():
        return None
    src = Path(pbix)
    dest = src.parent / "_pbicleaner_backups" / f"{src.stem}_{datetime.now():%Y%m%d-%H%M%S}{src.suffix}"
    dest.parent.mkdir(exist_ok=True)
    shutil.copy2(src, dest)
    return dest


READ_ONLY_MSG = (
    "Rien n'a été envoyé : sur ce PC, pbicleaner lit le modèle ouvert en lecture seule (PowerShell restreint "
    "ou version Microsoft Store de Power BI Desktop). Enregistre le fichier en .pbip (Fichier > Enregistrer "
    "sous) puis analyse le .pbip pour appliquer l'optimisation, avec sauvegarde et vérification."
)


def _live_run(before: AnalysisResult, delete, hide, options, dry_run: bool, path=None, extra_reports=None,
              fix=None) -> dict:
    from ..loaders import live

    info = before.project.live
    plan = build_plan(before, delete, hide, fix)
    ops = live_operations(before, plan)
    out = {"plan": plan.to_dict(), "dry_run": dry_run, "live": True}
    if not ops:
        out.update({"validation": {"ok": True, "problems": []}, "log": None, "backup": None})
        return out
    simulated = _analyze_bim(before, simulate_bim(info["bim"], ops), options)
    validation = validate(before, simulated, plan)
    log = {"operations": ops, "files_modified": [], "files_deleted": []}
    if dry_run or not validation["ok"]:
        out.update({"validation": validation, "log": log, "rolled_back": False, "backup": None})
        if not validation["ok"] and not dry_run:
            validation["problems"].insert(0, "simulation refusée : aucune modification n'a été envoyée à Power BI Desktop")
        out.update(_summary_diff(before, simulated))
        return out
    if info.get("read_only"):
        out.update({"validation": {"ok": False, "problems": [READ_ONLY_MSG]}, "log": log,
                    "rolled_back": False, "backup": None})
        out.update(_summary_diff(before, simulated))
        return out
    backup = _live_backup(info.get("pbix"))
    out["backup"] = str(backup) if backup else None
    try:
        log["applied"] = live.apply_changes(info["port"], ops, info.get("exe_dir"))
        after = analyze(path, extra_reports, options)
        validation = validate(before, after, plan)
    except Exception as exc:  # noqa: BLE001
        after, validation = None, {"ok": False, "problems": [str(exc)]}
    if not validation["ok"]:
        validation["problems"].append(
            "Pour annuler : ferme Power BI Desktop SANS enregistrer, le fichier .pbix reste intact.")
    out.update({"validation": validation, "log": log, "rolled_back": False})
    if after is not None:
        out.update(_summary_diff(before, after))
    return out
