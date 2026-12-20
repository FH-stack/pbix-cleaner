"""Technical documentation of a Power BI project (Markdown and standalone HTML).

Contents: pages and visuals, tables and columns, measures (DAX, display folder),
relationships, Power Query queries with their comments, and the journal of the
optimisations applied by pbicleaner (``_pbicleaner_backups/journal.json``).
"""
from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .. import __version__
from ..analysis.analyzer import AnalysisResult
from ..analysis.weight import friendly_name, looks_custom
from ..cleanup.journal import read_journal
from ..model import graph as g


def m_comments(source: Optional[str]) -> list[str]:
    """``//`` and ``/* */`` comments of an M script (strings skipped)."""
    out, i, n = [], 0, len(source or "")
    src = source or ""
    while i < n:
        ch = src[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if src[j] == '"' and src[j + 1:j + 2] == '"':
                    j += 2
                    continue
                if src[j] == '"':
                    break
                j += 1
            i = j + 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(src[i + 2:j].strip())
            i = j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j
            out.append(re.sub(r"\s+", " ", src[i + 2:j]).strip())
            i = j + 2
        else:
            i += 1
    return [c for c in out if c]


def build_doc(result: AnalysisResult, path: str = "") -> dict:
    proj = result.project
    model = proj.model
    graph = result.graph
    used = result.usage.is_used
    labels = {}
    for nid, n in graph.nodes.items():
        labels[nid] = f"'{n.table}'[{n.name}]" if n.table and n.kind != g.TABLE else n.name
    pages = []
    for rep in proj.reports:
        for page in rep.pages:
            visuals = []
            for v in page.visuals:
                if v.is_group:
                    continue
                vid = f"{g.VISUAL}:{rep.name}/{page.id}/{v.id}"
                fields = sorted({labels.get(e.target, e.target) for e in graph.out_edges(vid)})
                vt = v.visual_type or "?"
                if looks_custom(vt) or vt in {c.name for c in rep.custom_visuals}:
                    vt = f"{friendly_name(vt)} (visuel personnalisé)"
                visuals.append({"title": v.title or v.id, "type": vt, "hidden": v.is_hidden,
                                "fields": fields})
            pages.append({"report": rep.name, "name": page.display_name, "hidden": page.is_hidden,
                          "type": page.page_type, "visuals": visuals})
    tables, measures, queries = [], [], []
    if model is not None:
        for t in sorted(model.tables.values(), key=lambda t: t.name.lower()):
            if t.is_auto_date_table:
                continue
            kind = ("table calculée" if t.is_calculated else "groupe de calcul" if t.is_calculation_group
                    else "Power Query" if any(p.kind == "m" for p in t.partitions) else "autre")
            tables.append({
                "name": t.name, "kind": kind, "hidden": t.is_hidden, "description": t.description,
                "used": used(g.table_id(t.name)), "dax": t.calculated_source,
                "columns": [{"name": c.name, "type": c.data_type or "", "hidden": c.is_hidden,
                             "calculated": c.is_calculated, "expression": c.expression,
                             "folder": c.display_folder, "used": used(g.column_id(t.name, c.name)),
                             "size": model.sizes.get(g.column_id(t.name, c.name))}
                            for c in t.columns.values()],
            })
            for ms in t.measures.values():
                measures.append({"table": t.name, "name": ms.name, "folder": ms.display_folder or "",
                                 "format": ms.format_string or "", "dax": ms.expression,
                                 "description": ms.description, "hidden": ms.is_hidden,
                                 "used": used(g.measure_id(t.name, ms.name))})
            m_src = "\n".join(p.source or "" for p in t.partitions if p.kind == "m")
            if m_src:
                queries.append({"name": t.name, "loaded": True, "m": m_src, "comments": m_comments(m_src)})
        for e in sorted(model.expressions.values(), key=lambda e: e.name.lower()):
            queries.append({"name": e.name, "loaded": False, "parameter": e.is_parameter, "m": e.expression,
                            "comments": m_comments(e.expression), "group": e.query_group})
    measures.sort(key=lambda m: (m["folder"].lower(), m["name"].lower()))
    rels = [{"from": f"'{r.from_table}'[{r.from_column}]", "to": f"'{r.to_table}'[{r.to_column}]",
             "active": r.is_active, "cross": "les deux sens" if r.cross_filtering == "bothDirections" else "un sens",
             "card": f"{r.from_cardinality}-{r.to_cardinality}"}
            for r in (model.relationships if model else [])]
    return {
        "title": model.name if model else Path(proj.source).stem,
        "source": path or proj.source, "generated": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "version": __version__, "health": result.score, "pages": pages, "tables": tables,
        "measures": measures, "relationships": rels, "queries": queries,
        "journal": read_journal(path or proj.source),
    }


# --------------------------------------------------------------------------- #
def _md_code(text: str, lang: str) -> str:
    fence = "````" if "```" in (text or "") else "```"
    return f"{fence}{lang}\n{(text or '').strip()}\n{fence}"


def _md_cell(t) -> str:
    return str(t if t is not None else "").replace("|", "\\|").replace("\n", " ")


def to_markdown(d: dict) -> str:
    L = [f"# Documentation technique : {d['title']}", "",
         f"Source : `{d['source']}`  ", f"Générée le {d['generated']} par pbicleaner {d['version']}  ",
         f"Score de santé : {d['health']['score']}/100 (note {d['health']['grade']})", "",
         "## Sommaire", "", "1. [Pages et visuels](#pages-et-visuels)", "2. [Tables et colonnes](#tables-et-colonnes)",
         "3. [Mesures](#mesures)", "4. [Relations](#relations)", "5. [Requêtes Power Query](#requêtes-power-query)",
         "6. [Journal des optimisations](#journal-des-optimisations)", "", "## Pages et visuels", ""]
    for p in d["pages"]:
        flags = " (masquée)" if p["hidden"] else ""
        L += [f"### {p['name']}{flags}", "", f"Rapport {p['report']} · {len(p['visuals'])} visuel(s)", "",
              "| Visuel | Type | Champs |", "|---|---|---|"]
        L += [f"| {_md_cell(v['title'])} | {_md_cell(v['type'])} | {_md_cell(', '.join(v['fields']))} |" for v in p["visuals"]]
        L.append("")
    if not d["pages"]:
        L += ["Aucun rapport chargé.", ""]
    L += ["## Tables et colonnes", ""]
    for t in d["tables"]:
        L += [f"### {t['name']}", "", f"{t['kind'].capitalize()}" + (" · masquée" if t["hidden"] else "")
              + ("" if t["used"] else " · **inutilisée**"), ""]
        if t["description"]:
            L += [t["description"], ""]
        if t["dax"]:
            L += [_md_code(t["dax"], "dax"), ""]
        L += ["| Colonne | Type | Masquée | Calculée | Dossier | Utilisée |", "|---|---|---|---|---|---|"]
        L += [f"| {_md_cell(c['name'])} | {_md_cell(c['type'])} | {'oui' if c['hidden'] else ''} | "
              f"{'oui' if c['calculated'] else ''} | {_md_cell(c['folder'])} | {'oui' if c['used'] else 'non'} |"
              for c in t["columns"]]
        for c in t["columns"]:
            if c["expression"]:
                L += ["", f"`{c['name']}` :", "", _md_code(c["expression"], "dax")]
        L.append("")
    L += ["## Mesures", ""]
    folder = None
    for m in d["measures"]:
        if m["folder"] != folder:
            folder = m["folder"]
            L += [f"### {folder or '(sans dossier)'}", ""]
        L += [f"#### [{m['name']}]", "", f"Table {m['table']}" + (f" · format `{m['format']}`" if m["format"] else "")
              + (" · masquée" if m["hidden"] else "") + ("" if m["used"] else " · **inutilisée**"), ""]
        if m["description"]:
            L += [m["description"], ""]
        L += [_md_code(m["dax"], "dax"), ""]
    L += ["## Relations", "", "| De | Vers | Cardinalité | Filtrage | Active |", "|---|---|---|---|---|"]
    L += [f"| {_md_cell(r['from'])} | {_md_cell(r['to'])} | {r['card']} | {r['cross']} | {'oui' if r['active'] else 'non'} |"
          for r in d["relationships"]]
    L += ["", "## Requêtes Power Query", ""]
    for q in d["queries"]:
        kind = "table chargée" if q["loaded"] else "paramètre" if q.get("parameter") else "requête non chargée"
        L += [f"### {q['name']}", "", kind.capitalize(), ""]
        if q["comments"]:
            L += ["Commentaires :", ""] + [f"- {c}" for c in q["comments"]] + [""]
        L += [_md_code(q["m"], "powerquery"), ""]
    L += ["## Journal des optimisations", ""]
    if not d["journal"]:
        L += ["Aucune optimisation appliquée par pbicleaner sur ce projet.", ""]
    for e in d["journal"]:
        score = (f" · score {e['score_before']} → {e['score_after']}"
                 if e.get("score_before") is not None and e.get("score_after") is not None else "")
        L += [f"### {e['date']} : {e['kind']}{score}", ""] + [f"- {c}" for c in e["changes"]]
        if e.get("backup"):
            L += ["", f"Sauvegarde : `{e['backup']}`"]
        L.append("")
    return "\n".join(L).rstrip() + "\n"


CSS = """
:root{--bg:#f6f4ef;--card:#fff;--ink:#16161a;--muted:#6b6b73;--line:#ebe7de;--accent:#ee6a2c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 "Segoe UI",system-ui,sans-serif}
main{max-width:1040px;margin:0 auto;padding:40px 24px 80px}
h1{font-weight:300;font-size:38px;letter-spacing:-.02em;margin:0 0 6px}
h2{font-weight:400;font-size:26px;margin:44px 0 14px;letter-spacing:-.01em}
h3{font-size:17px;margin:22px 0 8px}h4{font-size:15px;margin:16px 0 6px}
.meta{color:var(--muted);font-size:13.5px}.card{background:var(--card);border-radius:20px;padding:20px 22px;margin:12px 0}
nav a{display:inline-block;margin:0 14px 6px 0;color:var(--ink);text-decoration:none;border-bottom:2px solid var(--accent)}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
pre{background:#16161a;color:#f3f1ec;border-radius:12px;padding:12px 14px;overflow:auto;font:12.5px/1.5 Consolas,monospace;white-space:pre-wrap}
.tag{display:inline-block;font-size:11.5px;padding:1px 8px;border-radius:99px;background:#f1ede4;margin-left:6px}
.tag.warn{background:#fde7db;color:#a6400f}ul{margin:6px 0 6px 18px;padding:0}
@media print{body{background:#fff}.card{padding:0}pre{background:#f6f4ef;color:#000}}
"""


def to_html(d: dict) -> str:
    e = html.escape
    tag = lambda t, cls="": f'<span class="tag {cls}">{e(t)}</span>'  # noqa: E731
    P = [f"<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Documentation – {e(d['title'])}</title>"
         f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><style>{CSS}</style></head><body><main>",
         f"<h1>{e(d['title'])}</h1><div class=\"meta\">Documentation technique · source <code>{e(d['source'])}</code> · "
         f"générée le {e(d['generated'])} par pbicleaner {e(d['version'])} · score de santé {d['health']['score']}/100</div>",
         "<nav style=\"margin-top:18px\"><a href=\"#pages\">Pages et visuels</a><a href=\"#tables\">Tables et colonnes</a>"
         "<a href=\"#mesures\">Mesures</a><a href=\"#relations\">Relations</a><a href=\"#pq\">Power Query</a>"
         "<a href=\"#journal\">Journal des optimisations</a></nav>", "<h2 id=\"pages\">Pages et visuels</h2>"]
    for p in d["pages"]:
        P.append(f"<div class=\"card\"><h3>{e(p['name'])}{tag('masquée') if p['hidden'] else ''}</h3>"
                 f"<div class=\"meta\">Rapport {e(p['report'])} · {len(p['visuals'])} visuel(s)</div>"
                 "<table><tr><th>Visuel</th><th>Type</th><th>Champs</th></tr>"
                 + "".join(f"<tr><td>{e(v['title'])}</td><td>{e(v['type'])}</td><td>{e(', '.join(v['fields']))}</td></tr>"
                           for v in p["visuals"]) + "</table></div>")
    if not d["pages"]:
        P.append("<p class=\"meta\">Aucun rapport chargé.</p>")
    P.append("<h2 id=\"tables\">Tables et colonnes</h2>")
    for t in d["tables"]:
        P.append(f"<div class=\"card\"><h3>{e(t['name'])}{tag(t['kind'])}{tag('masquée') if t['hidden'] else ''}"
                 f"{'' if t['used'] else tag('inutilisée', 'warn')}</h3>"
                 + (f"<p>{e(t['description'])}</p>" if t["description"] else "")
                 + (f"<pre>{e(t['dax'])}</pre>" if t["dax"] else "")
                 + "<table><tr><th>Colonne</th><th>Type</th><th>Propriétés</th><th>Dossier</th></tr>"
                 + "".join(f"<tr><td>{e(c['name'])}</td><td>{e(c['type'])}</td><td>"
                           + ("masquée " if c["hidden"] else "") + ("calculée " if c["calculated"] else "")
                           + ("" if c["used"] else "<b>inutilisée</b>")
                           + (f"<pre>{e(c['expression'])}</pre>" if c["expression"] else "")
                           + f"</td><td>{e(c['folder'] or '')}</td></tr>" for c in t["columns"])
                 + "</table></div>")
    P.append("<h2 id=\"mesures\">Mesures</h2>")
    folder = None
    for m in d["measures"]:
        if m["folder"] != folder:
            if folder is not None:
                P.append("</div>")
            folder = m["folder"]
            P.append(f"<div class=\"card\"><h3>{e(folder or '(sans dossier)')}</h3>")
        P.append(f"<h4>[{e(m['name'])}]{tag(m['table'])}{tag(m['format']) if m['format'] else ''}"
                 f"{'' if m['used'] else tag('inutilisée', 'warn')}</h4>"
                 + (f"<p>{e(m['description'])}</p>" if m["description"] else "") + f"<pre>{e(m['dax'])}</pre>")
    if folder is not None:
        P.append("</div>")
    P.append("<h2 id=\"relations\">Relations</h2><div class=\"card\"><table><tr><th>De</th><th>Vers</th>"
             "<th>Cardinalité</th><th>Filtrage</th><th>Active</th></tr>"
             + "".join(f"<tr><td>{e(r['from'])}</td><td>{e(r['to'])}</td><td>{e(r['card'])}</td><td>{e(r['cross'])}</td>"
                       f"<td>{'oui' if r['active'] else 'non'}</td></tr>" for r in d["relationships"]) + "</table></div>")
    P.append("<h2 id=\"pq\">Requêtes Power Query</h2>")
    for q in d["queries"]:
        kind = "table chargée" if q["loaded"] else "paramètre" if q.get("parameter") else "requête non chargée"
        P.append(f"<div class=\"card\"><h3>{e(q['name'])}{tag(kind)}</h3>"
                 + (("<div class=\"meta\">Commentaires</div><ul>" + "".join(f"<li>{e(c)}</li>" for c in q["comments"])
                     + "</ul>") if q["comments"] else "") + f"<pre>{e(q['m'] or '')}</pre></div>")
    P.append("<h2 id=\"journal\">Journal des optimisations</h2>")
    if not d["journal"]:
        P.append("<p class=\"meta\">Aucune optimisation appliquée par pbicleaner sur ce projet.</p>")
    for j in d["journal"]:
        score = (f" · score {j['score_before']} → {j['score_after']}"
                 if j.get("score_before") is not None and j.get("score_after") is not None else "")
        P.append(f"<div class=\"card\"><h3>{e(j['date'])} : {e(j['kind'])}{e(score)}</h3><ul>"
                 + "".join(f"<li>{e(c)}</li>" for c in j["changes"]) + "</ul>"
                 + (f"<div class=\"meta\">Sauvegarde : <code>{e(j['backup'])}</code></div>" if j.get("backup") else "")
                 + "</div>")
    P.append("</main></body></html>")
    return "\n".join(P)


def export_doc_md(result: AnalysisResult, out: str | Path, path: str = "") -> Path:
    out = Path(out)
    out.write_text(to_markdown(build_doc(result, path)), encoding="utf-8")
    return out


def export_doc_html(result: AnalysisResult, out: str | Path, path: str = "") -> Path:
    out = Path(out)
    out.write_text(to_html(build_doc(result, path)), encoding="utf-8")
    return out
