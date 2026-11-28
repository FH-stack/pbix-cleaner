"""Entry point: detect the input type and load model + report(s).

Supported inputs
  * ``X.pbip`` file, or a folder containing one (or *.Report / *.SemanticModel)
  * a ``*.SemanticModel`` folder (TMDL ``definition/`` or ``model.bim``)
  * a ``*.Report`` folder (PBIR or legacy ``report.json``); its
    ``definition.pbir`` ``byPath`` reference is followed to find the model
  * ``.pbit``: Report/Layout + DataModelSchema (full offline analysis)
  * ``.pbix``: report layout only (the model is an XPress9-compressed
    VertiPaq backup, not readable offline -> see docs/ARCHITECTURE.md)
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
    path = Path(path).resolve()
    proj = Project(source=str(path))
    report_dirs: list[Path] = []
    model_dir: Optional[Path] = None

    if path.is_file() and path.suffix.lower() in (".pbix", ".pbit"):
        _load_pbix(path, proj)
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

    report_dirs += [Path(p).resolve() for p in (extra_reports or [])]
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


def _load_pbix(path: Path, proj: Project) -> None:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "Report/Layout" in names:
            data = json.loads(z.read("Report/Layout").decode("utf-16-le").lstrip("﻿"))
            proj.reports.append(load_legacy_layout(data, path.stem, str(path)))
        elif any(n.startswith("Report/definition/") for n in names):
            tmp = Path(tempfile.mkdtemp(prefix="pbicleaner_"))
            for n in names:
                if n.startswith("Report/"):
                    z.extract(n, tmp)
            proj.reports.append(load_pbir(tmp / "Report"))
        if "DataModelSchema" in names:
            schema = json.loads(z.read("DataModelSchema").decode("utf-16-le").lstrip("﻿"))
            proj.model = load_bim_dict(schema, source_format="pbit")
            proj.model.name = path.stem
        elif "DataModel" in names:
            proj.warnings.append(
                "le modèle d'un .pbix (DataModel) est une sauvegarde VertiPaq compressée, illisible "
                "hors ligne. Enregistrer le fichier au format PBIP dans Power BI Desktop "
                "(recommandé) pour une analyse complète."
            )
