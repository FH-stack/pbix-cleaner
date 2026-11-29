"""Remove the imported data of a Power BI project, keeping its definition.

A project without data is light (to share, archive or version) and gets its data
back at the next refresh in Power BI Desktop.

* ``.pbip`` / ``*.SemanticModel``: the data lives in ``.pbi/cache.abf`` (a
  VertiPaq backup written by Power BI Desktop). Removing it is enough: Desktop
  opens the model empty and asks for a refresh. The file is moved to
  ``_pbicleaner_backups`` (so the change can be undone) unless ``backup=False``.
* ``.pbit``: a template never contains data.
* ``.pbix``: the data is the XPress9-compressed ``DataModel`` entry; it is only
  reachable through Power BI Desktop (see ``loaders/live.py``).

Nothing else is touched: "Enter data" tables keep their rows (they are part of
the M definition, not of the cache), and calculated tables/columns are
recomputed by the refresh.
"""
from __future__ import annotations

import json
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..loaders.project import is_live_path

CACHE_FILES = ("cache.abf",)
MARKER = "pbicleaner-donnees.json"


class DataError(RuntimeError):
    """Raised with a user-facing French message."""


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def _is_model_dir(p: Path) -> bool:
    return p.is_dir() and ((p / "definition.pbism").exists() or (p / "model.bim").exists()
                           or (p / "definition" / "model.tmdl").exists() or p.name.endswith(".SemanticModel"))


def _model_of_report(report_dir: Path) -> Optional[Path]:
    ref = (_read_json(report_dir / "definition.pbir").get("datasetReference") or {}).get("byPath") or {}
    if ref.get("path"):
        cand = (report_dir / ref["path"]).resolve()
        if cand.is_dir():
            return cand
    return None


def semantic_model_dirs(path: Path | str) -> list[Path]:
    """The *.SemanticModel folders that belong to a .pbip / project folder / model / report."""
    p = Path(path).resolve()
    if p.is_file() and p.suffix.lower() == ".pbip":
        found: list[Path] = []
        for art in _read_json(p).get("artifacts", []):
            rp = (art.get("report") or {}).get("path")
            if rp:
                m = _model_of_report((p.parent / rp).resolve())
                if m and m not in found:
                    found.append(m)
        same_name = p.parent / f"{p.stem}.SemanticModel"
        if not found and same_name.is_dir():
            found.append(same_name.resolve())
        return found
    if p.is_dir() and (p.name.endswith(".Report") or (p / "definition.pbir").exists()):
        m = _model_of_report(p)
        return [m] if m else []
    if _is_model_dir(p):
        return [p]
    if p.is_dir():
        pbips = sorted(p.glob("*.pbip"))
        if len(pbips) == 1:
            return semantic_model_dirs(pbips[0])
        return sorted(d.resolve() for d in p.glob("*.SemanticModel") if d.is_dir())
    return []


def _caches(sm_dir: Path) -> list[Path]:
    return [sm_dir / ".pbi" / n for n in CACHE_FILES if (sm_dir / ".pbi" / n).is_file()]


def data_status(path: str | Path, live_info: Optional[dict] = None) -> dict:
    """What data the input holds and whether pbicleaner can remove it."""
    spath = str(path).strip()
    if is_live_path(spath) or (live_info and spath.lower().endswith(".pbix")):
        pbix = (live_info or {}).get("pbix")
        size = _pbix_data_size(Path(pbix)) if pbix and Path(pbix).is_file() else None
        return {"kind": "pbix", "has_data": True, "size": size, "supported": bool(live_info),
                "pbix": pbix, "files": []}
    p = Path(spath)
    suffix = p.suffix.lower() if p.is_file() else ""
    if suffix == ".pbit":
        return {"kind": "pbit", "has_data": False, "size": 0, "supported": False, "files": [],
                "message": "Un modèle .pbit ne contient jamais de données : rien à supprimer."}
    if suffix == ".pbix":
        return {"kind": "pbix", "has_data": True, "size": _pbix_data_size(p), "supported": False, "pbix": str(p),
                "files": [], "message": (
                    "Les données d'un .pbix sont compressées dans le fichier : ouvre-le dans Power BI Desktop "
                    "pour que pbicleaner puisse les supprimer, ou enregistre-le en projet (.pbip).")}
    if suffix in (".vpax", ".bim"):
        return {"kind": suffix[1:], "has_data": False, "size": 0, "supported": False, "files": [],
                "message": "Ce fichier ne contient que la structure du modèle, pas de données."}
    models = semantic_model_dirs(p)
    files = [{"path": str(c), "size": c.stat().st_size, "model": sm.name} for sm in models for c in _caches(sm)]
    return {"kind": "pbip", "has_data": bool(files), "size": sum(f["size"] for f in files),
            "supported": bool(models), "files": files, "models": [str(m) for m in models],
            "message": None if models else "Aucun modèle sémantique (*.SemanticModel) trouvé pour ce chemin."}


def _pbix_data_size(p: Path) -> Optional[int]:
    try:
        with zipfile.ZipFile(p) as z:
            return sum(i.file_size for i in z.infolist() if i.filename == "DataModel")
    except (OSError, zipfile.BadZipFile):
        return None


def clear_project_data(path: str | Path, backup: bool = True) -> dict:
    """Remove ``.pbi/cache.abf`` from the project's semantic model(s).

    Returns {removed: [paths], freed: bytes, backup: folder or None}. Power BI
    Desktop must not have the project open (it would write the cache back).
    """
    models = semantic_model_dirs(path)
    if not models:
        raise DataError(f"Aucun modèle sémantique (*.SemanticModel) trouvé pour : {path}")
    caches = [(sm, c) for sm in models for c in _caches(sm)]
    out = {"removed": [], "freed": 0, "backup": None, "models": [str(m) for m in models]}
    if not caches:
        return out
    dest = None
    if backup:
        root = models[0].parent
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = root / "_pbicleaner_backups" / f"{models[0].name.removesuffix('.SemanticModel')}_donnees_{stamp}"
        dest.mkdir(parents=True)
    moved: list[str] = []
    try:
        for sm, cache in caches:
            size = cache.stat().st_size
            if dest is not None:
                rel = cache.relative_to(sm.parent)
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(cache), str(target))
                moved.append(rel.as_posix())
            else:
                cache.unlink()
            out["removed"].append(str(cache))
            out["freed"] += size
    except PermissionError as exc:
        raise DataError(
            f"Impossible de supprimer {exc.filename or 'le cache'} : le fichier est utilisé. "
            "Ferme le projet dans Power BI Desktop puis recommence.") from exc
    finally:
        if dest is not None:
            (dest / MARKER).write_text(json.dumps({"root": str(models[0].parent), "files": moved},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
            (dest / "LISEZMOI.txt").write_text(
                "Données (cache.abf) retirées du projet par pbicleaner.\n"
                f"Dossier d'origine : {models[0].parent}\n"
                "Pour les remettre : bouton « Restaurer » de l'application, ou recopier le dossier "
                "*.SemanticModel/.pbi/cache.abf à son emplacement d'origine.\n"
                "Si tu n'en as plus besoin, tu peux supprimer ce dossier.\n", encoding="utf-8")
    if dest is not None:
        out["backup"] = str(dest)
    return out


def clear_live_data(live_info: dict, backup: bool = True, clear=None) -> dict:
    """Empty the model of a .pbix opened in Power BI Desktop. The .pbix on disk only changes
    when the user saves in Desktop (Save as keeps the original); closing without saving undoes it."""
    from ..loaders import live
    from .runner import _live_backup

    pbix = live_info.get("pbix")
    size = _pbix_data_size(Path(pbix)) if pbix and Path(pbix).is_file() else None
    copy = _live_backup(pbix) if backup else None
    (clear or live.clear_data)(live_info["port"], live_info.get("exe_dir"))
    return {"removed": [pbix] if pbix else [], "freed": size or 0, "backup": str(copy) if copy else None,
            "live": True}


def is_data_backup(backup: Path) -> bool:
    return (backup / MARKER).is_file()


def restore_data_backup(backup: Path, root: Path) -> list[str]:
    """Put the cache files of a data backup back in place (nothing else is touched)."""
    files = _read_json(backup / MARKER).get("files", [])
    restored = []
    for rel in files:
        src = backup / rel
        if src.is_file():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            restored.append(str(target))
    return restored
