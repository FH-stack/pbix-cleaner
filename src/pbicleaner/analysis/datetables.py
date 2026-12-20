"""Date tables: inventory, date ranges and a "master calendar" proposal (preview only)."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from ..model import graph as g
from ..model.semantic import SemanticModel, Table
from .rules import INFO, WARNING, Finding

MASTER = "Calendrier maître"
_DAX_DATE = re.compile(r"\bDATE\s*\(\s*(\d{4})\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\s*\)", re.I)
_M_DATE = re.compile(r"#date\s*\(\s*(\d{4})\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\s*\)")
_LIST_DATES = re.compile(r"List\.Dates\s*\(\s*#date\s*\(\s*(\d{4})\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\s*\)\s*,\s*(\d+)\s*,")


def _d(m) -> Optional[date]:
    try:
        return date(int(m[0]), int(m[1]), int(m[2]))
    except ValueError:
        return None


def _calendar_call(src: str) -> Optional[tuple[int, int]]:
    """(start, end) offsets of the CALENDAR(...) call in a DAX expression."""
    m = re.search(r"\bCALENDAR\s*\(", src, re.I)
    if not m:
        return None
    depth = 0
    for i in range(m.end() - 1, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return m.start(), i + 1
    return None


def _date_column(t: Table) -> Optional[str]:
    cols = [c for c in t.columns.values() if (c.data_type or "").lower() in ("datetime", "date")]
    for c in cols:
        if c.is_key:
            return c.name
    for c in cols:
        if c.name.lower() in ("date", "jour"):
            return c.name
    return cols[0].name if cols else None


def date_tables(model: Optional[SemanticModel]) -> list[dict]:
    out = []
    if model is None:
        return out
    for t in model.tables.values():
        if t.is_auto_date_table:
            continue
        dax = t.calculated_source or ""
        m_src = "\n".join(p.source or "" for p in t.partitions if p.kind == "m")
        marked = (t.data_category or "").lower() == "time"
        is_dax = bool(re.search(r"\bCALENDAR(AUTO)?\s*\(", dax, re.I))
        is_m = "List.Dates" in m_src
        if not (marked or is_dax or is_m):
            continue
        start = end = None
        dynamic = False
        kind = "dax" if dax else "m" if m_src else "autre"
        if re.search(r"\bCALENDARAUTO\s*\(", dax, re.I):
            dynamic = True
        elif dax:
            call = _calendar_call(dax)
            dates = [_d(m) for m in _DAX_DATE.findall(dax[call[0]:call[1]] if call else dax)]
            dates = [x for x in dates if x]
            start = dates[0] if dates else None
            end = dates[1] if len(dates) > 1 else None
            dynamic = end is None
        elif m_src:
            ld = _LIST_DATES.search(m_src)
            if ld:
                start = _d(ld.groups()[:3])
                end = start + timedelta(days=int(ld[4]) - 1) if start else None
            else:
                dates = [x for x in (_d(m) for m in _M_DATE.findall(m_src)) if x]
                start = dates[0] if dates else None
                end = dates[1] if len(dates) > 1 else None
            dynamic = end is None
        out.append({
            "table": t.name, "kind": kind, "marked": marked, "hidden": t.is_hidden,
            "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
            "dynamic": dynamic, "date_column": _date_column(t),
            "columns": [c.name for c in t.columns.values() if not c.is_calculated],
            "calculated_columns": [c.name for c in t.columns.values() if c.is_calculated],
        })
    return out


def _dax_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"DATE({int(y)}, {int(m)}, {int(d)})"


def _q(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def master_proposal(tables: list[dict], model: SemanticModel) -> dict:
    """Master calendar + each date table rebuilt as SELECTCOLUMNS(FILTER(master, range), ...)."""
    starts = [t["start"] for t in tables if t["start"]]
    ends = [t["end"] for t in tables if t["end"]]
    lo = min(starts) if starts else None
    hi = max(ends) if ends else None
    master_name = MASTER
    while model.find_table(master_name):
        master_name += " 2"
    # template: the DAX table with the most columns (its added columns are kept)
    dax_tables = [t for t in tables if t["kind"] == "dax" and _calendar_call(model.find_table(t["table"]).calculated_source or "")]
    template = max(dax_tables, key=lambda t: len(t["columns"]), default=None)
    bounds = f"{_dax_date(lo) if lo else 'DATE(2000, 1, 1)'}, " + (_dax_date(hi) if hi else "DATE(YEAR(TODAY()), 12, 31)")
    if template:
        src = model.find_table(template["table"]).calculated_source
        a, b = _calendar_call(src)
        master_dax = src[:a] + f"CALENDAR({bounds})" + src[b:]
        master_cols = list(template["columns"])
        master_date = template["date_column"] or "Date"
    else:
        master_dax = (f'ADDCOLUMNS(CALENDAR({bounds}), "Année", YEAR([Date]), "Mois", MONTH([Date]), '
                      f'"Nom du mois", FORMAT([Date], "mmmm"))')
        master_cols = ["Date", "Année", "Mois", "Nom du mois"]
        master_date = "Date"
    mq = _q(master_name)
    lowered = {c.lower(): c for c in master_cols}
    per_table = []
    for t in tables:
        mapping, missing = [], []
        for c in t["columns"]:
            if c == t["date_column"]:
                mapping.append(f'"{c}", {mq}[{master_date}]')
            elif c.lower() in lowered:
                mapping.append(f'"{c}", {mq}[{lowered[c.lower()]}]')
            else:
                missing.append(c)
        rng = ""
        if t["start"] or t["end"]:
            conds = []
            if t["start"]:
                conds.append(f"{mq}[{master_date}] >= {_dax_date(t['start'])}")
            if t["end"]:
                conds.append(f"{mq}[{master_date}] <= {_dax_date(t['end'])}")
            rng = " && ".join(conds)
        base = f"FILTER({mq}, {rng})" if rng else mq
        dax = f"SELECTCOLUMNS(\n    {base},\n    " + ",\n    ".join(mapping) + "\n)" if mapping else None
        notes = []
        if missing:
            notes.append("colonnes à ajouter d'abord au calendrier maître : " + ", ".join(missing))
        if t["calculated_columns"]:
            notes.append("colonnes calculées conservées telles quelles : " + ", ".join(t["calculated_columns"]))
        if t["kind"] == "m":
            notes.append("la table passe de Power Query à une table calculée DAX (supprimer sa requête)")
        if t["dynamic"] and not t["end"]:
            notes.append("plage dynamique : la fin suit le calendrier maître")
        per_table.append({"table": t["table"], "dax": dax, "notes": notes})
    return {
        "master": {"name": master_name, "dax": master_dax, "hidden": True, "range": [lo, hi]},
        "tables": per_table,
        "notes": ["Aperçu seulement : rien n'est écrit automatiquement.",
                  "Les noms de tables et de colonnes sont gardés, donc les relations, mesures et visuels "
                  "continuent de fonctionner. Marquer le calendrier maître comme table de dates s'il remplace "
                  "la table marquée, puis le masquer."],
    }


def date_table_rules(model: Optional[SemanticModel]) -> tuple[list[Finding], list[dict]]:
    tables = date_tables(model)
    if len(tables) < 2:
        return [], tables
    ranges = {(t["start"], t["end"]) for t in tables}
    desc = "; ".join(
        f"{t['table']} : " + (f"{t['start'] or '?'} → {t['end'] or ('dynamique' if t['dynamic'] else '?')}"
                              if not (t["dynamic"] and not t["start"]) else "automatique (CALENDARAUTO)")
        for t in tables)
    proposal = master_proposal(tables, model)
    differ = len(ranges) > 1
    return [Finding(
        "MULTIPLE_DATE_TABLES", WARNING if differ else INFO, "modeling", None,
        f"{len(tables)} tables de dates" + (" aux plages différentes" if differ else "") + f" : {desc}.",
        f"Garder un seul calendrier maître masqué (« {proposal['master']['name']} ») et recalculer les autres "
        "tables en SELECTCOLUMNS(FILTER(maître, plage d'origine), …) : mêmes noms de tables et de colonnes, "
        "relations inchangées, une seule source de vérité pour les jours fériés, exercices, etc.",
        "review", {"tables": tables, "proposal": proposal},
    )], tables
