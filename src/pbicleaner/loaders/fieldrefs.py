"""Extract semantic-model references from report JSON (PBIR *and* legacy layout).

Both formats share the same "semantic query" expression grammar:

    {"Column":  {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Amount"}}
    {"Measure": {"Expression": {"SourceRef": {"Source": "s"}},     "Property": "Total"}}
    {"HierarchyLevel": {"Expression": {"Hierarchy": {...}}, "Level": "Year"}}
    {"Hierarchy": {"Expression": {"PropertyVariationSource": {...}}, "Hierarchy": "Date Hierarchy"}}

``SourceRef`` either names the ``Entity`` directly (PBIR fields) or uses an
alias (``Source``) declared in a sibling/ancestor ``From`` clause (filters,
legacy prototypeQuery). We walk the whole JSON generically instead of
hard-coding paths: conditional formatting, dynamic titles, reference lines,
tooltips, sort definitions, etc. are covered for free.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional

from ..model.report import FieldRef

_CONTEXT_KEYS = {
    "filterConfig": "filter",
    "filters": "filter",
    "Where": "filter",
    "sortDefinition": "sort",
    "OrderBy": "sort",
    "objects": "format",
    "vcObjects": "format",
    "visualContainerObjects": "format",
    "projections": "field",
    "queryState": "field",
    "Select": "field",
}


def _entity(expr: Any, aliases: dict[str, str]) -> Optional[str]:
    if not isinstance(expr, dict):
        return None
    sr = expr.get("SourceRef")
    if isinstance(sr, dict):
        if "Entity" in sr:
            return sr["Entity"]
        if "Source" in sr:
            return aliases.get(sr["Source"], sr["Source"])
    return None


def _maybe_json(s: str) -> Any:
    s2 = s.strip()
    if len(s2) < 2 or s2[0] not in "{[":
        return None
    try:
        return json.loads(s2)
    except json.JSONDecodeError:
        return None


def extract_field_refs(
    obj: Any,
    context: str = "field",
    parse_json_strings: bool = False,
    aliases: Optional[dict[str, str]] = None,
) -> list[FieldRef]:
    out: list[FieldRef] = []
    _walk(obj, dict(aliases or {}), context, parse_json_strings, out)
    # de-duplicate while keeping order
    seen: set[FieldRef] = set()
    uniq = []
    for r in out:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def _walk(obj: Any, aliases: dict[str, str], ctx: str, pjs: bool, out: list[FieldRef]) -> None:
    if isinstance(obj, list):
        for x in obj:
            _walk(x, aliases, ctx, pjs, out)
        return
    if isinstance(obj, str):
        if pjs:
            parsed = _maybe_json(obj)
            if parsed is not None:
                _walk(parsed, aliases, ctx, pjs, out)
        return
    if not isinstance(obj, dict):
        return

    frm = obj.get("From")
    if isinstance(frm, list):
        aliases = dict(aliases)
        for f in frm:
            if isinstance(f, dict) and "Name" in f and "Entity" in f:
                aliases[f["Name"]] = f["Entity"]

    for key in ("Column", "Measure"):
        v = obj.get(key)
        if isinstance(v, dict) and "Property" in v:
            ent = _entity(v.get("Expression"), aliases)
            if ent:
                out.append(FieldRef(key.lower(), ent, v["Property"], context=ctx))

    hl = obj.get("HierarchyLevel")
    if isinstance(hl, dict):
        ref = _hierarchy_ref(hl.get("Expression"), aliases, ctx, hl.get("Level"))
        if ref:
            out.append(ref)
    h = obj.get("Hierarchy")
    if isinstance(h, dict) and "Hierarchy" in h and not isinstance(hl, dict):
        ref = _hierarchy_ref({"Hierarchy": h}, aliases, ctx, None)
        if ref:
            out.append(ref)

    for k, v in obj.items():
        if k in ("Column", "Measure", "HierarchyLevel", "Hierarchy") and isinstance(v, dict):
            # already handled, but Aggregation/arithmetics may nest further
            if k in ("HierarchyLevel", "Hierarchy"):
                continue
        _walk(v, aliases, _CONTEXT_KEYS.get(k, ctx), pjs, out)


def _hierarchy_ref(expr: Any, aliases: dict[str, str], ctx: str, level: Optional[str]) -> Optional[FieldRef]:
    if not isinstance(expr, dict):
        return None
    hier = expr.get("Hierarchy")
    if not isinstance(hier, dict):
        return None
    hname = hier.get("Hierarchy")
    inner = hier.get("Expression") or {}
    pvs = inner.get("PropertyVariationSource") if isinstance(inner, dict) else None
    if isinstance(pvs, dict):
        ent = _entity(pvs.get("Expression"), aliases)
        if ent:
            return FieldRef("variation_level", ent, pvs.get("Property"), level=level, hierarchy=hname, context=ctx)
        return None
    ent = _entity(inner, aliases)
    if not ent:
        return None
    if level is None:
        return FieldRef("hierarchy", ent, hname, context=ctx)
    return FieldRef("hierarchy_level", ent, hname, level=level, context=ctx)


def iter_strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for x in obj:
            yield from iter_strings(x)
    elif isinstance(obj, dict):
        for x in obj.values():
            yield from iter_strings(x)
