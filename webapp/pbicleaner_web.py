"""pbicleaner in the browser (Pyodide): the routes of ``pbicleaner.web.server`` without a server.

Runs inside a Web Worker. The files the user picks are copied into the worker's
in-memory file system (``/work``); nothing is sent over the network and
everything disappears when the tab is closed. Routes mirror the local server so
the same interface (``index.html``) can be reused unchanged.
"""
from __future__ import annotations

import json
import shutil
import traceback
import zipfile
from pathlib import Path, PurePosixPath

from pbicleaner import __version__
from pbicleaner.analysis.analyzer import AnalysisOptions, analyze
from pbicleaner.cleanup.data import DataError, clear_project_data, data_status, is_data_backup, pbit_from_pbix
from pbicleaner.cleanup.runner import execute, preview, restore_backup
from pbicleaner.export import default_name, export_html, export_xlsx
from pbicleaner.organize.apply import SUPPORTED as FOLDER_FORMATS
from pbicleaner.organize.apply import run as organize_run
from pbicleaner.organize.folders import FolderOptions
from pbicleaner.organize.folders import suggest as suggest_folders
from pbicleaner.web.payload import build_payload

WORK = Path("/work")
OUT = Path("/out")
BACKUPS = "_pbicleaner_backups"
SINGLE = (".pbix", ".pbit", ".vpax", ".bim")
_last: dict = {}
_session = {"n": 0, "root": None, "display": ""}


class UserError(Exception):
    pass


# --------------------------------------------------------------------------- files
def _safe_rel(name: str) -> PurePosixPath:
    rel = PurePosixPath(name.replace("\\", "/").lstrip("/"))
    if any(part in ("..", "") for part in rel.parts):
        raise UserError(f"Nom de fichier refusé : {name}")
    return rel


def new_session() -> str:
    """Forget the previous file and return a fresh, empty folder."""
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    _last.clear()
    _session["n"] += 1
    root = WORK / f"s{_session['n']}"
    root.mkdir(parents=True)
    _session["root"] = root
    return str(root)


def _extract_zip(zpath: Path, dest: Path) -> None:
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            rel = _safe_rel(info.filename)
            target = dest / rel
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)


def _find_target(root: Path) -> Path:
    """The path to analyse inside what the user dropped (file, zip or folder)."""
    files = [p for p in root.rglob("*") if p.is_file()]
    pbips = sorted((p for p in files if p.suffix.lower() == ".pbip"), key=lambda p: (len(p.parts), str(p)))
    if pbips:
        return pbips[0]
    models = sorted((p for p in root.rglob("*.SemanticModel") if p.is_dir()), key=lambda p: (len(p.parts), str(p)))
    if models:
        return models[0].parent
    reports = sorted((p for p in root.rglob("*.Report") if p.is_dir()), key=lambda p: (len(p.parts), str(p)))
    if reports:
        return reports[0]
    singles = sorted((p for p in files if p.suffix.lower() in SINGLE), key=lambda p: (len(p.parts), str(p)))
    if singles:
        return singles[0]
    raise UserError("Aucun rapport Power BI trouvé. Dépose un .pbix, .pbit, .vpax, .bim, un dossier de projet "
                    ".pbip ou un .zip de ce dossier.")


def prepare(display: str) -> str:
    """Called once the dropped files are written under the session root."""
    root: Path = _session["root"]
    zips = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".zip"]
    for z in zips:
        dest = z.with_suffix("")
        try:
            _extract_zip(z, dest)
        except zipfile.BadZipFile as exc:
            raise UserError(f"Archive .zip illisible : {z.name}") from exc
        z.unlink()
    target = _find_target(root)
    _session["display"] = display
    _session["target"] = target
    return str(target)


def _project_root(path: str) -> Path:
    """Folder holding everything that can be modified (what « Télécharger » zips)."""
    p = Path(path)
    root: Path = _session["root"]
    if p.is_file():
        return p.parent
    # a project folder: keep the dropped folder itself (it may hold the .pbip)
    try:
        rel = p.relative_to(root)
        return root / rel.parts[0] if rel.parts else root
    except ValueError:
        return p


def _backups_for(path: str) -> list[dict]:
    p = Path(path)
    base = p.parent if p.is_file() else p
    out = []
    for r in {base, base.parent}:
        bdir = r / BACKUPS
        if bdir.is_dir():
            for b in sorted(bdir.iterdir(), reverse=True):
                if b.is_dir():
                    out.append({"path": str(b), "name": b.name, "kind": "data" if is_data_backup(b) else "folder"})
    return out


def _options(body: dict) -> AnalysisOptions:
    return AnalysisOptions(include_rls=body.get("include_rls", True), keep=body.get("keep", []))


def _cached(body: dict):
    path, reports = body["path"], body.get("reports") or []
    key = json.dumps([path, reports])
    return _last["result"] if _last.get("key") == key else analyze(path, reports, _options(body))


def _file_result(data_path: Path, name: str, mime: str) -> dict:
    return {"__file__": str(data_path), "name": name, "mime": mime}


def _write_out(name: str) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    return OUT / name


# --------------------------------------------------------------------------- routes
def _route(route: str, body: dict):
    if route == "/api/_prepare":
        return {"path": prepare(body.get("display") or "")}
    if route == "/api/state":
        return {"version": __version__, "recent": [], "dialogs": False, "windows": False, "web": True}
    if route == "/api/desktop":
        return {"available": False, "instances": []}
    if route == "/api/analyze":
        path = body["path"]
        if not Path(path).exists():
            raise UserError("Fichier introuvable : dépose-le à nouveau.")
        reports = body.get("reports") or []
        res = analyze(path, reports, _options(body))
        payload = build_payload(res, path)
        info = res.project.live
        payload["live"] = {k: v for k, v in info.items() if k != "bim"} if info else None
        payload["reports_extra"] = reports
        payload["backups"] = _backups_for(path)
        payload["data"] = data_status(path, payload["live"])
        payload["display"] = _session.get("display") or Path(path).name
        _last.update({"key": json.dumps([path, reports]), "result": res})
        return payload
    if route == "/api/export":
        res = _cached(body)
        fmt = body.get("format", "html")
        suffix = "xlsx" if fmt == "xlsx" else "html"
        out = _write_out(f"export.{suffix}")
        (export_xlsx if fmt == "xlsx" else export_html)(res, out, _session.get("display") or body["path"])
        mime = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if fmt == "xlsx"
                else "text/html;charset=utf-8")
        return _file_result(out, default_name(res, suffix), mime)
    if route == "/api/preview":
        return preview(body["path"], body.get("delete", []), body.get("hide", []), body.get("reports") or [],
                       _options(body), body.get("remove_pq", True))
    if route == "/api/execute":
        return execute(body["path"], body.get("delete", []), body.get("hide", []), body.get("reports") or [],
                       _options(body), body.get("remove_pq", True))
    if route == "/api/clear-data":
        path = body["path"]
        try:
            if path.lower().endswith(".pbix"):
                res = pbit_from_pbix(path, None)
            else:
                res = clear_project_data(path, backup=body.get("backup", True))
        except DataError as exc:
            raise UserError(str(exc)) from exc
        res["status"] = dict(data_status(path), pbit=res["pbit"]) if res.get("pbit") else data_status(path)
        res["backups"] = _backups_for(path)
        return res
    if route == "/api/folders/suggest":
        res = _cached(body)
        prop = suggest_folders(res, FolderOptions.from_dict(body.get("options")))
        out = prop.to_dict()
        out["supported"] = res.project.model is not None and res.project.model.source_format in FOLDER_FORMATS
        return out
    if route in ("/api/folders/preview", "/api/folders/apply"):
        return organize_run(body["path"], body.get("folders"), FolderOptions.from_dict(body.get("options")),
                            body.get("reports") or [], _options(body), dry_run=route.endswith("preview"))
    if route == "/api/restore":
        b = Path(body["backup"])
        if b.parent.name != BACKUPS or not b.is_dir():
            raise UserError("sauvegarde invalide")
        return {"restored": restore_backup(b, b.parent.parent)}
    if route == "/api/download":
        return download(body["path"])
    if route == "/api/file":  # a file written by pbicleaner (e.g. the .pbit copy)
        p = Path(body["file"])
        if not str(p).startswith(str(WORK) + "/") or not p.is_file():
            raise UserError("fichier introuvable")
        return _file_result(p, p.name, "application/octet-stream")
    raise UserError("route inconnue")


def download(path: str) -> dict:
    """Zip of the (modified) project, without pbicleaner's backups."""
    root = _project_root(path)
    if root.is_file():
        root = root.parent
    name = (Path(_session.get("display") or root.name).stem or "projet") + " (optimisé).zip"
    out = _write_out("projet.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(root.rglob("*")):
            rel = f.relative_to(root)
            if BACKUPS in rel.parts or not f.is_file():
                continue
            arc = PurePosixPath(root.name) / PurePosixPath(*rel.parts) if root != _session["root"] else PurePosixPath(*rel.parts)
            z.write(f, str(arc))
    return _file_result(out, name, "application/zip")


def handle(route: str, body_json: str) -> str:
    """Entry point called from the worker. Always returns JSON."""
    try:
        body = json.loads(body_json or "{}")
        return json.dumps(_route(route, body), ensure_ascii=False, default=str)
    except UserError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)
    except MemoryError:
        return json.dumps({"error": "Fichier trop volumineux pour le navigateur. Essaie avec un .pbit, un .vpax, "
                                    "ou utilise la version locale de pbicleaner."}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return json.dumps({"error": f"{type(exc).__name__} : {exc}"}, ensure_ascii=False)
