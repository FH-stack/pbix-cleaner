"""Power Query audit: duplicate source reads, hard-coded connections, merges, type steps.

All detections work on the M text (tokenizer of ``mquery``); none of them needs
the data source. The automatic corrections (``cleanup_action = "fix"``) are
applied by ``cleanup.fixes`` through the normal cleanup flow.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..model import graph as g
from ..model.semantic import SemanticModel
from .mquery import Tok, local_steps, m_references, tokenize
from .rules import INFO, WARNING, Finding

CONNECTORS = {
    "Odbc.DataSource", "Odbc.Query", "OleDb.DataSource", "OleDb.Query", "Sql.Database", "Sql.Databases",
    "Oracle.Database", "PostgreSQL.Database", "MySQL.Database", "Teradata.Database", "Sybase.Database",
    "DB2.Database", "Informix.Database", "SapHana.Database", "Snowflake.Databases", "AmazonRedshift.Database",
    "GoogleBigQuery.Database", "Databricks.Catalogs", "AnalysisServices.Database", "AnalysisServices.Databases",
    "Web.Contents", "File.Contents", "Folder.Files", "Folder.Contents", "SharePoint.Files", "SharePoint.Contents",
    "SharePoint.Tables", "OData.Feed", "Exchange.Contents",
}
JOINS = {"Table.NestedJoin", "Table.FuzzyNestedJoin"}


@dataclass
class MQuery:
    """One M script: a loaded table's partition or a shared expression."""

    name: str
    object_id: str
    source: str
    loaded: bool
    toks: list[Tok] = field(default_factory=list)


def _queries(model: SemanticModel) -> list[MQuery]:
    out = []
    for t in model.tables.values():
        if t.is_auto_date_table:
            continue
        srcs = [p.source for p in t.partitions if p.kind == "m" and p.source]
        if srcs:
            src = "\n".join(srcs)
            out.append(MQuery(t.name, g.table_id(t.name), src, True, tokenize(src)))
    for e in model.expressions.values():
        if e.kind == "m" and not e.is_parameter and e.expression:
            out.append(MQuery(e.name, f"{g.EXPRESSION}:{e.name}", e.expression, False, tokenize(e.expression)))
    return out


def parameter_values(model: SemanticModel) -> dict[str, str]:
    """M parameters with a text value: name -> value."""
    out = {}
    for e in model.expressions.values():
        if e.is_parameter:
            toks = tokenize(e.expression)
            if toks and toks[0].kind == "str":
                out[e.name] = toks[0].text
    return out


def _call_args(toks: list[Tok], k: int) -> Optional[list[list[Tok]]]:
    """Positional arguments of the call whose name is ``toks[k]`` (``toks[k+1]`` must be ``(``)."""
    if k + 1 >= len(toks) or toks[k + 1].text != "(" or toks[k + 1].kind != "op":
        return None
    args: list[list[Tok]] = [[]]
    depth = 0
    for t in toks[k + 2:]:
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            if depth == 0:
                return [a for a in args if a] if any(args) else []
            depth -= 1
        elif t.kind == "op" and t.text == "," and depth == 0:
            args.append([])
            continue
        args[-1].append(t)
    return None


def connector_calls(toks: list[Tok]) -> list[tuple[str, list[list[Tok]], int]]:
    out = []
    for k, t in enumerate(toks):
        if t.kind == "id" and t.text in CONNECTORS:
            args = _call_args(toks, k)
            if args is not None:
                out.append((t.text, args, k))
    return out


def _navigations(toks: list[Tok]) -> list[dict]:
    """``{[Schema="dbo",Item="x"]}`` / ``{[Name="x",Kind="Table"]}`` navigation records."""
    out = []
    n = len(toks)
    for k in range(n - 1):
        if not (toks[k].text == "{" and toks[k + 1].text == "[" and toks[k].kind == "op"):
            continue
        rec: dict[str, str] = {}
        j = k + 2
        ok = True
        while j + 2 < n:
            a, eq, v = toks[j], toks[j + 1], toks[j + 2]
            if not (a.is_name and eq.text == "=" and v.kind == "str"):
                ok = False
                break
            rec[a.text.lower()] = v.text
            j += 3
            if toks[j].text == ",":
                j += 1
                continue
            break
        if not ok or j >= n or toks[j].text != "]":
            continue
        if "item" in rec:
            out.append({"schema": rec.get("schema"), "item": rec["item"]})
        elif "name" in rec and rec.get("kind", "").lower() in ("table", "view"):
            out.append({"schema": rec.get("schema"), "item": rec["name"]})
    return out


def _signature(calls, params: dict[str, str]) -> str:
    if not calls:
        return ""
    fn, args, _ = calls[0]
    vals = []
    for a in args[:2]:
        if len(a) == 1 and a[0].kind == "str":
            vals.append(a[0].text)
        elif len(a) == 1 and a[0].is_name and a[0].text in params:
            vals.append(params[a[0].text])
        else:
            break
    return f"{fn}({', '.join(vals)})"


# --------------------------------------------------------------------------- #
def duplicate_source_reads(model: SemanticModel, queries: list[MQuery]) -> list[Finding]:
    params = parameter_values(model)
    shared = {q.name: q for q in queries if not q.loaded}
    reads: dict[tuple, list[str]] = {}
    labels: dict[tuple, dict] = {}
    for q in queries:
        if not q.loaded:
            continue
        # shared (non-loaded) queries the table reads are evaluated for it too
        scope = [q]
        seen = {q.name}
        todo = m_references(q.source, list(shared))
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            scope.append(shared[name])
            todo += m_references(shared[name].source, list(shared))
        sig = ""
        for s in scope:
            sig = sig or _signature(connector_calls(s.toks), params)
        for s in scope:
            for nav in _navigations(s.toks):
                key = (sig.lower(), (nav["schema"] or "").lower(), nav["item"].lower())
                labels.setdefault(key, {"source": sig, **nav})
                if q.name not in reads.setdefault(key, []):
                    reads[key].append(q.name)
    out = []
    for key, names in sorted(reads.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(names) < 2:
            continue
        lab = labels[key]
        what = f"{lab['schema']}.{lab['item']}" if lab["schema"] else lab["item"]
        src = f" ({lab['source']})" if lab["source"] else ""
        out.append(Finding(
            "DUPLICATE_SOURCE_READ", WARNING if len(names) >= 3 else INFO, "performance", None,
            f"La table source « {what} »{src} est lue {len(names)} fois par des requêtes chargées : "
            + ", ".join(sorted(names)) + ".",
            "Charger la table une seule fois : une requête de référence (table de clés distinctes ou dimension "
            "partagée) que les autres requêtes réutilisent ou rejoignent, au lieu de relire la source à chaque "
            "actualisation.",
            "review", {"source": lab["source"], "schema": lab["schema"], "item": lab["item"], "queries": sorted(names)},
        ))
    return out


def hardcoded_connections(model: SemanticModel, queries: list[MQuery]) -> list[Finding]:
    params = parameter_values(model)
    if not params:
        return []
    by_value: dict[str, list[str]] = {}
    for name, val in params.items():
        if val.strip():
            by_value.setdefault(val.strip().lower(), []).append(name)
    out = []
    for q in queries:
        hits = []
        for fn, args, _ in connector_calls(q.toks):
            for a in args:
                if len(a) == 1 and a[0].kind == "str":
                    names = by_value.get(a[0].text.strip().lower())
                    if names:
                        hits.append({"function": fn, "value": a[0].text, "parameter": sorted(names)[0]})
        if not hits:
            continue
        desc = ", ".join(f"{h['function']}(\"{h['value']}\") = paramètre {h['parameter']}" for h in hits)
        out.append(Finding(
            "HARDCODED_CONNECTION", WARNING, "modeling", q.object_id,
            f"La requête '{q.name}' écrit en dur une connexion égale à un paramètre existant : {desc}.",
            "Remplacer la valeur par le paramètre : un changement de serveur ou de DSN (recette, production) se "
            "fera alors en un seul endroit, dans Gérer les paramètres ou dans les paramètres du rapport publié.",
            "fix", {"query": q.name, "hits": hits},
        ))
    return out


def merges_with_queries(model: SemanticModel, queries: list[MQuery]) -> list[Finding]:
    loaded = {q.name for q in queries if q.loaded}
    out = []
    for q in queries:
        if not q.loaded:
            continue
        steps = local_steps(q.source)
        joined = []
        for k, t in enumerate(q.toks):
            if t.kind == "id" and t.text in JOINS:
                args = _call_args(q.toks, k)
                if args and len(args) >= 3 and len(args[2]) == 1 and args[2][0].is_name:
                    other = args[2][0].text
                    if other in loaded and other != q.name and other not in steps:
                        joined.append(other)
        if not joined:
            continue
        out.append(Finding(
            "MERGE_WITH_QUERY", WARNING if len(joined) >= 3 else INFO, "performance", q.object_id,
            f"La requête '{q.name}' fusionne {len(joined)} fois avec d'autres requêtes chargées "
            f"({', '.join(joined)}) : chaque fusion relit l'autre requête à l'actualisation.",
            "Candidat au SQL natif (Odbc.Query ou Sql.Database avec Query=) qui fait la jointure à la source, si les "
            "diagnostics de requête (Outils › Démarrer les diagnostics) confirment le gain.",
            "review", {"query": q.name, "joins": joined},
        ))
    return out


# Two consecutive single-line Table.TransformColumnTypes steps
_STEP = re.compile(
    r'^(?P<indent>\s*)(?P<name>#"(?:[^"]|"")+"|[^\W\d][\w.]*)\s*=\s*Table\.TransformColumnTypes\(\s*'
    r'(?P<input>#"(?:[^"]|"")+"|[^\W\d][\w.]*)\s*,\s*\{(?P<list>.*)\}\s*(?P<culture>,\s*"[^"]*"\s*)?\)\s*(?P<comma>,?)\s*$')
_COL = re.compile(r'\{\s*"((?:[^"]|"")*)"\s*,')


def _unq(name: str) -> str:
    return name[2:-1].replace('""', '"') if name.startswith('#"') else name


def type_step_pairs(source: str) -> list[dict]:
    """Pairs (A, B) of consecutive TransformColumnTypes steps that can be merged."""
    lines = source.splitlines()
    toks = tokenize(source)
    out = []
    i = 0
    while i < len(lines):
        ma = _STEP.match(lines[i])
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        mb = _STEP.match(lines[j]) if ma and j < len(lines) else None
        if ma and mb and _unq(mb["input"]) == _unq(ma["name"]) and ma["comma"] \
                and (ma["culture"] or "").strip() == (mb["culture"] or "").strip():
            cols_a = {c.lower() for c in _COL.findall(ma["list"])}
            cols_b = {c.lower() for c in _COL.findall(mb["list"])}
            uses = sum(1 for t in toks if t.is_name and t.text == _unq(ma["name"]))
            if cols_a and cols_b and not cols_a & cols_b and uses == 2:
                out.append({"first": _unq(ma["name"]), "second": _unq(mb["name"]), "line_a": lines[i],
                            "line_b": lines[j]})
                i = j + 1
                continue
        i += 1
    return out


def merged_type_step(line_a: str, line_b: str) -> str:
    ma, mb = _STEP.match(line_a), _STEP.match(line_b)
    return (f'{mb["indent"]}{mb["name"]} = Table.TransformColumnTypes({ma["input"]}, '
            f'{{{ma["list"].strip()}, {mb["list"].strip()}}}{(ma["culture"] or "").rstrip()}){mb["comma"]}')


def mergeable_type_steps(model: SemanticModel) -> list[Finding]:
    out = []
    for t in model.tables.values():
        pairs = []
        for p in t.partitions:
            if p.kind == "m" and p.source:
                pairs += type_step_pairs(p.source)
        if not pairs:
            continue
        desc = ", ".join(f"« {p['first']} » + « {p['second']} »" for p in pairs)
        out.append(Finding(
            "MERGEABLE_TYPE_STEPS", INFO, "performance", g.table_id(t.name),
            f"La requête '{t.name}' change les types en deux étapes consécutives sans colonne commune : {desc}.",
            "Les fusionner en une seule étape Table.TransformColumnTypes (correction proposée, non cochée par "
            "défaut) : une étape de moins à évaluer, code plus lisible.",
            "fix", {"query": t.name, "pairs": [[p["first"], p["second"]] for p in pairs]},
        ))
    return out


def pq_rules(model: Optional[SemanticModel]) -> list[Finding]:
    if model is None:
        return []
    qs = _queries(model)
    return (duplicate_source_reads(model, qs) + hardcoded_connections(model, qs)
            + merges_with_queries(model, qs) + mergeable_type_steps(model))
