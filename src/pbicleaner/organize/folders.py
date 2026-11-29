"""Suggest a clean display-folder layout for the measures of a model.

Two levels, both derived from the DAX and the dependency graph (no renaming,
measures stay in their table):

    <domain>\\<calculation type>        e.g.  Sales\\4. Intelligence temporelle

* **domain** = the fact table the measure aggregates, found by following its
  DAX references (through other measures) down to columns. When the whole
  model has a single domain the level is dropped (``domain="auto"``).
* **calculation type** = Base, Calculs, Ratios %, Intelligence temporelle,
  Écarts et évolutions, Technique – detected from the functions called, the
  format string and a few name keywords.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Optional

from ..analysis.analyzer import AnalysisResult
from ..dax.references import extract
from ..model import graph as g

# category key -> (order, French label)
CATEGORIES: dict[str, tuple[int, str]] = {
    "base": (1, "Base"),
    "calc": (2, "Calculs"),
    "ratio": (3, "Ratios %"),
    "time": (4, "Intelligence temporelle"),
    "variance": (5, "Écarts et évolutions"),
    "technical": (9, "Technique"),
}

TIME_FUNCTIONS = {
    "SAMEPERIODLASTYEAR", "DATEADD", "PARALLELPERIOD", "DATESYTD", "DATESMTD", "DATESQTD",
    "TOTALYTD", "TOTALMTD", "TOTALQTD", "PREVIOUSYEAR", "PREVIOUSQUARTER", "PREVIOUSMONTH",
    "PREVIOUSDAY", "NEXTYEAR", "NEXTQUARTER", "NEXTMONTH", "NEXTDAY", "DATESINPERIOD",
    "DATESBETWEEN", "OPENINGBALANCEYEAR", "OPENINGBALANCEQUARTER", "OPENINGBALANCEMONTH",
    "CLOSINGBALANCEYEAR", "CLOSINGBALANCEQUARTER", "CLOSINGBALANCEMONTH", "STARTOFYEAR",
    "STARTOFQUARTER", "STARTOFMONTH", "ENDOFYEAR", "ENDOFQUARTER", "ENDOFMONTH",
    "FIRSTDATE", "LASTDATE", "FIRSTNONBLANK", "LASTNONBLANK",
    # calendar-based time intelligence (2025+)
    "TOTALWTD", "DATESWTD", "PREVIOUSWEEK", "NEXTWEEK", "STARTOFWEEK", "ENDOFWEEK",
}

_WORD = r"(?:^|[^0-9A-Za-zÀ-ÿ])({})(?:$|[^0-9A-Za-zÀ-ÿ])"


def _kw(*words: str) -> re.Pattern:
    return re.compile(_WORD.format("|".join(words)), re.IGNORECASE)


TIME_NAME = _kw("YTD", "MTD", "QTD", "WTD", "LY", "PY", "N-1", "N–1", "A-1", "LYTD", "PYTD",
                "last year", "previous year", "prior year", "année précédente", "an dernier",
                "mois précédent", "cumul", "cumulé", "cumulative", "rolling", "glissant", "MMT", "R12")
VARIANCE_NAME = _kw("vs", "versus", "var", "variance", "écart", "ecart", "delta", "diff", "difference",
                    "différence", "growth", "croissance", "évolution", "evolution", "évol", "evol",
                    "YoY", "MoM", "QoQ", "WoW", "progression", "gap")
RATIO_NAME = _kw("ratio", "taux", "rate", "pct", "percent", "pourcentage", "part", "share", "mix",
                 "rapport", "proportion")
TECH_NAME = _kw("helper", "helpers", "tech", "technique", "tmp", "aux", "debug", "dummy")

FACT_PREFIX = re.compile(r"^(?:fact|fct|fait|faits|f|ft)[ _\-.]+", re.IGNORECASE)


@dataclass
class FolderOptions:
    scope: str = "empty"  # "empty": only measures without folder | "all": reorganise everything
    domain: str = "auto"  # "auto" | "always" | "never"
    numbered: bool = True  # "1. Base", "2. Calculs"... to force the display order
    include_hidden: bool = True

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "FolderOptions":
        d = d or {}
        o = cls()
        for k in ("scope", "domain", "numbered", "include_hidden"):
            if k in d and d[k] is not None:
                setattr(o, k, d[k])
        return o


@dataclass
class FolderSuggestion:
    id: str
    table: str
    name: str
    current: Optional[str]
    suggested: str
    domain: Optional[str]
    category: str
    reason: str
    hidden: bool = False
    used: bool = True
    selected: bool = True  # proposed for change by default

    @property
    def changed(self) -> bool:
        return (self.current or "") != self.suggested

    def to_dict(self) -> dict:
        d = asdict(self)
        d["changed"] = self.changed
        return d


@dataclass
class FolderProposal:
    suggestions: list[FolderSuggestion] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)

    def mapping(self) -> dict[str, str]:
        return {s.id: s.suggested for s in self.suggestions if s.selected and s.changed}

    def to_dict(self) -> dict:
        return {
            "suggestions": [s.to_dict() for s in self.suggestions],
            "notes": self.notes,
            "options": self.options,
            "tree": folder_tree(self.suggestions),
        }


def folder_tree(suggestions: list[FolderSuggestion]) -> dict:
    """{folder: [measure names]} of the layout after applying the selected suggestions."""
    tree: dict[str, list[str]] = {}
    for s in suggestions:
        f = s.suggested if s.selected else (s.current or "")
        tree.setdefault(f, []).append(s.name)
    return {k: sorted(v, key=str.lower) for k, v in sorted(tree.items(), key=lambda kv: kv[0].lower())}


# ---------------------------------------------------------------------------
def fact_tables(result: AnalysisResult) -> set[str]:
    """Tables on the 'many' side of a relationship and never on the 'one' side."""
    model = result.project.model
    many, one = set(), set()
    for r in model.relationships:
        if r.from_cardinality == "many":
            many.add(r.from_table)
        if r.to_cardinality == "one":
            one.add(r.to_table)
        if r.from_cardinality == "one":
            one.add(r.from_table)
    return many - one


def _base_tables(result: AnalysisResult, mid: str, cache: dict, stack: set) -> Counter:
    """Tables whose columns are (transitively) aggregated by the measure."""
    if mid in cache:
        return cache[mid]
    if mid in stack:
        return Counter()
    stack.add(mid)
    c: Counter = Counter()
    graph = result.graph
    for e in graph.out_edges(mid):
        if e.kind not in (g.E_DAX, g.E_USERELATIONSHIP):
            continue
        t = graph.nodes.get(e.target)
        if t is None:
            continue
        if t.kind == g.COLUMN:
            c[t.table] += 1
        elif t.kind == g.TABLE:
            c[t.name] += 1
        elif t.kind == g.MEASURE:
            c.update(_base_tables(result, e.target, cache, stack))
    stack.discard(mid)
    cache[mid] = c
    return c


def _domain_label(table: str) -> str:
    label = FACT_PREFIX.sub("", table).strip() or table
    return label.replace("\\", " ").strip()


def classify(measure, refs, graph_deps: list[str]) -> tuple[str, str]:
    """-> (category key, human reason)."""
    name = measure.name
    funcs = set(refs.functions)
    measure_refs = [d for d in graph_deps if d.startswith(g.MEASURE + ":")]
    fmt = (measure.format_string or "")
    if measure.is_hidden or name.startswith("_") or TECH_NAME.search(name):
        return "technical", "mesure masquée ou technique (préfixe _ / helper)"
    if VARIANCE_NAME.search(name):
        return "variance", "nom de comparaison (vs, écart, YoY…)"
    ti = sorted(funcs & TIME_FUNCTIONS)
    if ti:
        return "time", "fonction temporelle " + ", ".join(ti[:2])
    if TIME_NAME.search(name):
        return "time", "nom de période (YTD, LY, N-1…)"
    if "%" in fmt.replace("\\%", "") or "%" in name or RATIO_NAME.search(name):
        return "ratio", "format ou nom en pourcentage"
    if not measure_refs:
        return "base", "agrège directement des colonnes"
    return "calc", "combine d'autres mesures"


def folder_label(category: str, numbered: bool) -> str:
    order, label = CATEGORIES[category]
    return f"{order}. {label}" if numbered else label


def suggest(result: AnalysisResult, options: Optional[FolderOptions] = None) -> FolderProposal:
    options = options or FolderOptions()
    model = result.project.model
    prop = FolderProposal(options=asdict(options))
    if model is None:
        prop.notes.append("Aucun modèle chargé.")
        return prop
    facts = fact_tables(result)
    cache: dict = {}
    raw: list[tuple] = []
    for m in model.all_measures():
        if m.origin != "model":
            continue
        mid = g.measure_id(m.table, m.name)
        if mid not in result.graph.nodes:
            continue
        if m.is_hidden and not options.include_hidden:
            continue
        refs = extract(m.expression)
        deps = [e.target for e in result.graph.out_edges(mid) if e.kind == g.E_DAX]
        cat, reason = classify(m, refs, deps)
        bases = _base_tables(result, mid, cache, set())
        fact_hits = Counter({t: n for t, n in bases.items() if t in facts})
        pool = fact_hits or bases
        if pool:
            best = max(pool.items(), key=lambda kv: (kv[1], kv[0] == m.table, kv[0]))[0]
        else:
            best = m.table
        raw.append((m, mid, cat, reason, best))

    domains = {r[4] for r in raw}
    use_domain = options.domain == "always" or (options.domain == "auto" and len(domains) > 1)
    if options.domain == "auto" and len(domains) <= 1 and raw:
        prop.notes.append("Une seule table de faits : pas de niveau « domaine » dans les dossiers.")
    for m, mid, cat, reason, dom in raw:
        sub = folder_label(cat, options.numbered)
        folder = f"{_domain_label(dom)}\\{sub}" if use_domain else sub
        info = result.usage.usage.get(mid)
        s = FolderSuggestion(
            id=mid, table=m.table, name=m.name, current=m.display_folder or None, suggested=folder,
            domain=_domain_label(dom) if use_domain else None, category=cat, reason=reason,
            hidden=m.is_hidden, used=bool(info and info.used),
        )
        if options.scope != "all" and s.current:
            s.suggested = s.current
            s.selected = False
            s.reason = "dossier existant conservé"
        prop.suggestions.append(s)
    prop.suggestions.sort(key=lambda s: (s.suggested.lower(), s.name.lower()))
    if not prop.suggestions:
        prop.notes.append("Aucune mesure à ranger.")
    return prop


def normalise_folder(folder: str) -> str:
    """Clean a user-typed folder: '/' or '\\' separators, no empty / padded levels."""
    parts = [p.strip() for p in re.split(r"[\\/]", folder or "")]
    return "\\".join(p for p in parts if p)
