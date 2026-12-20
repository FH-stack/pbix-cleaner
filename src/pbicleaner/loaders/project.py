"""Entry point: detect the input type and load model + report(s).

Supported inputs
  * ``X.pbip`` file, or a folder containing one (or *.Report / *.SemanticModel)
  * a ``*.SemanticModel`` folder (TMDL ``definition/`` or ``model.bim``)
  * a ``*.Report`` folder (PBIR or legacy ``report.json``); its
    ``definition.pbir`` ``byPath`` reference is followed to find the model
  * ``.pbit``: Report/Layout + DataModelSchema (full offline analysis)
  * ``.pbix``: report layout + model, read from Power BI Desktop when the file
    is open there (see ``live.py``), otherwise from the file itself
    (``pbix_model.py``: XPress9 + metadata.sqlitedb, read-only)
  * ``localhost:<port>``: model of an open Power BI Desktop instance
  * ``.vpax`` (DAX Studio / Bravo / Tabular Editor export): model + sizes
"""
from __future__ import annotations

import json
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..model.report import Report
from ..model.semantic import SemanticModel
from .bim import load_bim_dict, load_bim_file
from .report import load_legacy_layout, load_pbir, load_report_dir
from .tmdl import load_tmdl_folder


@dataclass
class Project:
    source: str
    model: Optional[SemanticModel] = None
    reports: list[Report] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    live: Optional[dict] = None  # {port, pbix, exe_dir, bim} when read from Power BI Desktop
    pbix_bim: Optional[dict] = None  # TMSL rebuilt from the .pbix file (offline read)
    vpax: Optional[str] = None  # .vpax whose sizes were attached to the model


LIVE_PREFIXES = ("localhost:", "pbidesktop:")
CARD_PREFIX = "#card:"  # cardinalities travel in the sizes dict of the .pbix reader


def is_live_path(path) -> bool:
    return str(path).strip().lower().startswith(LIVE_PREFIXES)


def load_semantic_model_dir(sm_dir: Path) -> SemanticModel:
    if (sm_dir / "definition").is_dir():
        m = load_tmdl_folder(sm_dir / "definition")
    elif (sm_dir / "model.bim").exists():
        m = load_bim_file(sm_dir / "model.bim")
    else:
        raise FileNotFoundError(f"{sm_dir}: no definition/ folder nor model.bim")
    if m.name in ("Model", ""):
        m.name = sm_dir.name.removesuffix(".SemanticModel").removesuffix(".Dataset")
    return m


def _is_report_dir(p: Path) -> bool:
    return p.is_dir() and ((p / "definition.pbir").exists() or (p / "report.json").exists() or (p / "definition" / "pages").exists())


def _is_model_dir(p: Path) -> bool:
    return p.is_dir() and ((p / "definition.pbism").exists() or (p / "model.bim").exists() or (p / "definition" / "model.tmdl").exists())


def load_project(path: Path | str, extra_reports: Optional[list[Path | str]] = None) -> Project:
    if is_live_path(path):
        return _load_live_input(str(path).strip(), extra_reports)
    path = Path(path).resolve()
    proj = Project(source=str(path))
    report_dirs: list[Path] = []
    model_dir: Optional[Path] = None

    if path.is_file() and path.suffix.lower() in (".pbix", ".pbit"):
        _load_pbix(path, proj)
    elif path.is_file() and path.suffix.lower() == ".vpax":
        from .vpax import load_vpax

        proj.model = load_vpax(path)
    elif path.is_file() and path.suffix.lower() == ".pbip":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for art in data.get("artifacts", []):
            rp = (art.get("report") or {}).get("path")
            if rp:
                report_dirs.append((path.parent / rp).resolve())
    elif path.is_dir() and _is_report_dir(path):
        report_dirs.append(path)
    elif path.is_dir() and _is_model_dir(path):
        model_dir = path
    elif path.is_dir():
        pbips = sorted(path.glob("*.pbip"))
        if len(pbips) == 1:
            return load_project(pbips[0], extra_reports)
        report_dirs += sorted(p for p in path.glob("*.Report") if p.is_dir())
        models = sorted(p for p in path.glob("*.SemanticModel") if p.is_dir())
        if len(models) > 1:
            proj.warnings.append(f"plusieurs modèles trouvés, utilisation de {models[0].name}")
        model_dir = models[0] if models else None
    else:
        raise FileNotFoundError(f"unsupported input: {path}")

    for p in extra_reports or []:
        if Path(p).suffix.lower() in (".pbix", ".pbit"):
            _load_pbix_report(Path(p).resolve(), proj)
        else:
            report_dirs.append(Path(p).resolve())
    for rd in report_dirs:
        rep = load_report_dir(rd)
        proj.reports.append(rep)
        if model_dir is None and rep.dataset and rep.dataset.kind == "byPath" and rep.dataset.path:
            candidate = (rd / rep.dataset.path).resolve()
            if candidate.exists():
                model_dir = candidate
        if rep.is_thin:
            proj.warnings.append(
                f"le rapport '{rep.name}' est connecté en direct (thin report) : fournir le dossier "
                "du modèle sémantique pour analyser ses objets"
            )

    if model_dir is not None and proj.model is None:
        proj.model = load_semantic_model_dir(model_dir)
    if proj.model is None:
        proj.warnings.append("aucun modèle sémantique chargé : seule l'analyse du rapport est possible")
    if not proj.reports:
        proj.warnings.append(
            "aucun rapport chargé : tous les objets du modèle paraîtront inutilisés. Ajouter les "
            "rapports qui utilisent ce modèle (--report) avant de se fier à la liste des inutilisés"
        )
    return proj


def _load_pbix_report(path: Path, proj: Project) -> None:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "Report/Layout" in names:
            data = json.loads(z.read("Report/Layout").decode("utf-16-le").lstrip("\ufeff"))
            proj.reports.append(load_legacy_layout(data, path.stem, str(path)))
        elif any(n.startswith("Report/definition/") for n in names):
            tmp = Path(tempfile.mkdtemp(prefix="pbicleaner_"))
            for n in names:
                if n.startswith("Report/"):
                    z.extract(n, tmp)
            rep = load_pbir(tmp / "Report")
            rep.name = path.stem
            proj.reports.append(rep)


def _load_pbix(path: Path, proj: Project) -> None:
    _load_pbix_report(path, proj)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        schema = z.read("DataModelSchema") if "DataModelSchema" in names else None
        has_datamodel = "DataModel" in names
    if schema is not None:
        proj.model = load_bim_dict(json.loads(schema.decode("utf-16-le").lstrip("\ufeff")), source_format="pbit")
        proj.model.name = path.stem
        return
    if not has_datamodel:
        return
    from . import live

    if live.IS_WINDOWS:
        inst = live.find_instance_for(path)
        if inst:
            n = len(proj.warnings)
            _attach_live(proj, inst, pbix=path)
            if proj.model is not None:
                return
            # Desktop unreachable (e.g. PowerShell restricted): read the file instead
            del proj.warnings[n:]
    _load_pbix_offline(path, proj)


def _load_pbix_offline(path: Path, proj: Project) -> None:
    """Model read from the .pbix file itself (no Power BI Desktop needed): read-only analysis."""
    from .pbix_model import PbixModelError, read_pbix_model

    try:
        bim, sizes = read_pbix_model(path)
    except (PbixModelError, OSError, zipfile.BadZipFile) as exc:
        proj.warnings.append(
            f"modèle du .pbix illisible : {exc} Seul le rapport a été analysé. Ouvre le fichier dans "
            "Power BI Desktop puis relance l'analyse, ou enregistre-le en projet (.pbip).")
        return
    proj.model = load_bim_dict(bim, source_format="pbix")
    proj.model.name = path.stem
    proj.model.sizes = {k: v for k, v in sizes.items() if not k.startswith(CARD_PREFIX)}
    proj.model.cardinality = {k[len(CARD_PREFIX):]: v for k, v in sizes.items() if k.startswith(CARD_PREFIX)}
    proj.pbix_bim = bim


def _attach_live(proj: Project, inst: dict, pbix: Optional[Path] = None) -> None:
    from . import live

    try:
        bim, sizes = live.fetch_model(inst["port"], inst.get("exe_dir"), workspace=inst.get("workspace"))
    except live.LiveError as exc:
        proj.warnings.append(str(exc))
        return
    read_only = live.tom_error(inst["port"])
    if read_only:
        proj.warnings.append(
            "Modèle lu directement dans les fichiers de travail de Power BI Desktop (lecture seule) : "
            "l'analyse est complète, mais les tailles ne comptent que les dictionnaires de colonnes et "
            "pbicleaner ne peut pas modifier le modèle ouvert sur ce PC. Pour optimiser, enregistre le "
            "fichier en .pbip (Fichier > Enregistrer sous) et analyse le .pbip."
        )
    proj.model = load_bim_dict(bim, source_format="live")
    proj.model.name = (pbix.stem if pbix else inst.get("name")) or proj.model.name
    proj.model.sizes = sizes
    proj.live = {"port": inst["port"], "pbix": str(pbix) if pbix else inst.get("pbix"),
                 "exe_dir": inst.get("exe_dir"), "workspace": inst.get("workspace"),
                 "read_only": bool(read_only), "name": proj.model.name, "bim": bim}


def _load_live_input(spec: str, extra_reports: Optional[list] = None) -> Project:
    from . import live

    port = int(spec.split(":", 1)[1].strip().strip("/"))
    inst = next((i for i in live.discover().get("instances", []) if i["port"] == port), None) \
        or {"port": port, "name": f"Power BI Desktop ({port})", "pbix": None, "exe_dir": None}
    proj = Project(source=spec)
    pbix = Path(inst["pbix"]) if inst.get("pbix") else None
    extra = [Path(p) for p in (extra_reports or [])]
    if pbix and pbix.exists() and not any(p.suffix.lower() == ".pbix" for p in extra):
        _load_pbix_report(pbix, proj)
    for p in extra:
        if p.suffix.lower() in (".pbix", ".pbit"):
            _load_pbix_report(p.resolve(), proj)
            pbix = pbix or p.resolve()
        else:
            proj.reports.append(load_report_dir(p.resolve()))
    _attach_live(proj, inst, pbix)
    if proj.model is None:
        raise RuntimeError(proj.warnings[-1] if proj.warnings else "lecture du modèle impossible")
    if not proj.reports:
        proj.warnings.append(
            "fichier .pbix du rapport inconnu : choisis-le pour que l'usage dans les visuels soit pris en "
            "compte. Sans lui, tous les objets paraissent inutilisés."
        )
    return proj
