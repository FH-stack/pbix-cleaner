"""Command line interface.

    pbicleaner analyze <path> [--report other.Report ...] [--json out.json] [--no-rls]
    pbicleaner why <path> "measure:Sales[Total Sales]"
    pbicleaner clear-data <path> [--no-backup]
    pbicleaner organize <path> [--all] [--domain auto|always|never] [--no-numbers] [--apply]
    pbicleaner doc <path> [--html doc.html] [--md doc.md] [--vpax tailles.vpax]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analysis.analyzer import AnalysisOptions, analyze


def _print_summary(res, show_all: bool) -> None:
    s = res.summary()
    h = s["health"]
    print(f"Model   : {s['model']} ({s['model_format']})")
    for r in s["reports"]:
        thin = " [thin]" if r["thin"] else ""
        print(f"Report  : {r['name']} ({r['format']}{thin}) - {r['pages']} pages, "
              f"{r['visuals']} visuals, {r['bookmarks']} bookmarks")
    print(f"Health  : {h['score']}/100 (grade {h['grade']})")
    print("\nObjects (unused / total)")
    for k, v in s["objects"].items():
        if v["total"]:
            print(f"  {k:<13} {v['unused']:>4} / {v['total']}")
    print(f"\nFindings: {s['findings']['error']} errors, {s['findings']['warning']} warnings, "
          f"{s['findings']['info']} infos")
    for f in res.findings:
        if f.severity == "info" and not show_all:
            continue
        print(f"  [{f.severity.upper():7}] {f.rule:<28} {f.message}")
    for w in s["warnings"]:
        print(f"\n! {w}")


def _fmt_size(n: int) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit == "o" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return str(n)


def _clear_data(path: str, backup: bool) -> int:
    from .cleanup.data import DataError, clear_project_data, data_status, pbit_from_pbix

    st = data_status(path)
    if not st["supported"]:
        print(st.get("message") or "Suppression des données impossible pour ce fichier.", file=sys.stderr)
        return 0 if not st["has_data"] else 2
    if not st["has_data"]:
        print("Le projet ne contient déjà plus de données (pas de cache.abf).")
        return 0
    if st["kind"] == "pbix":
        try:
            res = pbit_from_pbix(path)
        except DataError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Copie sans données : {res['pbit']} ({_fmt_size(res['size'])}, le .pbix fait "
              f"{_fmt_size(res['pbix_size'])}). Le .pbix d'origine n'a pas été modifié.")
        return 0
    try:
        res = clear_project_data(path, backup=backup)
    except DataError as exc:
        print(exc, file=sys.stderr)
        return 2
    for f in res["removed"]:
        print(f"Supprimé : {f}")
    print(f"Données retirées : {_fmt_size(res['freed'])}. Elles reviendront à la prochaine actualisation "
          "dans Power BI Desktop.")
    if res["backup"]:
        print(f"Copie gardée pour annuler : {res['backup']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pbicleaner", description="Audit Power BI PBIP/TMDL projects locally.")
    p.add_argument("--version", action="version", version=f"pbicleaner {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="analyse a .pbip / folder / .SemanticModel / .Report / .pbit")
    a.add_argument("path")
    a.add_argument("--report", action="append", default=[], help="extra *.Report folder using the same model")
    a.add_argument("--json", dest="json_out", help="write the full analysis (graph included) to this file")
    a.add_argument("--no-rls", action="store_true", help="do not count RLS expressions as usage")
    a.add_argument("--keep", action="append", default=[], help="node id to always treat as used")
    a.add_argument("--all", action="store_true", help="also print info-level findings")
    a.add_argument("--html", dest="html_out", help="rapport HTML interactif autonome")
    a.add_argument("--xlsx", dest="xlsx_out", help="classeur Excel multi-onglets")
    a.add_argument("--vpax", help="fichier .vpax du même modèle : tailles et cardinalités réelles")
    a.add_argument("--heavy-page", type=int, default=None,
                   help="seuil « page lourde » (nombre d'objets par page, 25 par défaut)")

    dc = sub.add_parser("doc", help="documentation technique (pages, tables, mesures, relations, Power Query, journal)")
    dc.add_argument("path")
    dc.add_argument("--report", action="append", default=[])
    dc.add_argument("--html", dest="html_out", help="documentation HTML autonome")
    dc.add_argument("--md", dest="md_out", help="documentation Markdown")
    dc.add_argument("--vpax", help="fichier .vpax du même modèle (tailles des colonnes)")

    w = sub.add_parser("why", help="explain why an object is used (or that it is not)")
    w.add_argument("path")
    w.add_argument("object", help="node id, e.g. \"measure:Sales[Total Sales]\"")
    w.add_argument("--report", action="append", default=[])

    u = sub.add_parser("ui", help="ouvrir l'application visuelle dans le navigateur")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")

    sub.add_parser("desktop", help="lister les fichiers ouverts dans Power BI Desktop (Windows)")

    c = sub.add_parser("clear-data", help="supprimer les données importées (garde la structure, "
                                          "les données reviennent à l'actualisation)")
    c.add_argument("path", help=".pbip, dossier de projet, *.SemanticModel ou .pbix (copie .pbit sans données)")
    c.add_argument("--no-backup", action="store_true",
                   help="supprimer définitivement (par défaut le cache est déplacé dans _pbicleaner_backups)")
    o = sub.add_parser("organize", help="ranger les mesures dans des dossiers d'affichage (aperçu par défaut)")
    o.add_argument("path")
    o.add_argument("--report", action="append", default=[])
    o.add_argument("--all", action="store_true", help="réorganiser aussi les mesures qui ont déjà un dossier")
    o.add_argument("--domain", choices=["auto", "always", "never"], default="auto",
                   help="niveau « table de faits » dans le chemin du dossier")
    o.add_argument("--no-numbers", action="store_true", help="dossiers sans numéro d'ordre (Base au lieu de 1. Base)")
    o.add_argument("--apply", action="store_true", help="écrire les dossiers (sauvegarde + vérification)")

    args = p.parse_args(argv)
    if args.cmd == "ui":
        from .web.server import serve

        serve(args.port, not args.no_browser)
        return 0
    if args.cmd == "desktop":
        from .loaders import live

        d = live.discover()
        if not d.get("available"):
            print(d.get("message", "indisponible"))
            return 2
        if not d["instances"]:
            print("Aucun fichier ouvert dans Power BI Desktop.")
        for i in d["instances"]:
            print(f"localhost:{i['port']:<6} {i['name']}  {i.get('pbix') or ''}")
        if d.get("restricted"):
            print("\n! " + live.CLM_HELP)
        return 0
    from .loaders.project import is_live_path

    if not is_live_path(args.path) and not Path(args.path).exists():
        print(f"Chemin introuvable : {args.path}\n"
              "Indique le chemin d'un .pbip, d'un dossier de projet, d'un *.SemanticModel, "
              "d'un *.Report, d'un .pbit ou d'un .pbix.", file=sys.stderr)
        return 2
    if args.cmd == "clear-data":
        return _clear_data(args.path, not args.no_backup)
    if args.cmd == "organize":
        from .organize import FolderOptions, run

        opts = FolderOptions(scope="all" if args.all else "empty", domain=args.domain, numbered=not args.no_numbers)
        out = run(args.path, options=opts, extra_reports=args.report, dry_run=not args.apply)
        for n in out.get("notes", []):
            print(f"i {n}")
        for folder, names in (out.get("tree") or {}).items():
            print(f"[{folder or '(sans dossier)'}]")
            for name in names:
                print(f"    {name}")
        v = out["validation"]
        print(f"\n{out['count']} mesure(s) à ranger – vérification : {'OK' if v['ok'] else 'ÉCHEC'}")
        for pb in v["problems"]:
            print(f"  ! {pb}")
        for w in (out.get("log") or {}).get("warnings", []):
            print(f"  ! {w}")
        if args.apply and out.get("backup"):
            print(f"Sauvegarde : {out['backup']}")
        if out.get("rolled_back"):
            print("Projet restauré depuis la sauvegarde.")
        if not args.apply and out["count"]:
            print("Aperçu seulement : relance avec --apply pour écrire.")
        return 0 if v["ok"] else 1
    if args.cmd == "doc":
        from .export.doc import export_doc_html, export_doc_md

        res = analyze(args.path, args.report, AnalysisOptions(vpax=args.vpax))
        if not args.html_out and not args.md_out:
            args.md_out = f"documentation_{Path(args.path).stem}.md"
        if args.html_out:
            print(f"Documentation HTML : {export_doc_html(res, args.html_out, args.path)}")
        if args.md_out:
            print(f"Documentation Markdown : {export_doc_md(res, args.md_out, args.path)}")
        return 0
    if args.cmd == "analyze":
        opts = AnalysisOptions(include_rls=not args.no_rls, keep=args.keep, vpax=args.vpax)
        if args.heavy_page:
            opts.heavy_page_threshold = args.heavy_page
        res = analyze(args.path, args.report, opts)
        _print_summary(res, args.all)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(res.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nJSON written to {args.json_out}")
        if args.html_out or args.xlsx_out:
            from .export import export_html, export_xlsx

            if args.html_out:
                print(f"Rapport HTML : {export_html(res, args.html_out, args.path)}")
            if args.xlsx_out:
                print(f"Classeur Excel : {export_xlsx(res, args.xlsx_out, args.path)}")
        return 1 if res.summary()["findings"]["error"] else 0
    if args.cmd == "why":
        res = analyze(args.path, args.report)
        if args.object not in res.graph.nodes:
            print(f"unknown object {args.object}", file=sys.stderr)
            return 2
        info = res.usage.usage.get(args.object)
        if not info or not info.used:
            print(f"{args.object} is NOT used.")
        else:
            print(f"{args.object} is used by: {', '.join(info.used_by)}")
            for step in res.why(args.object):
                print(f"  {step}")
        deps = res.graph.dependents(args.object)
        if deps:
            print("Direct dependents:")
            for d in sorted(set(deps)):
                print(f"  {d}")
        return 0
    return 2
