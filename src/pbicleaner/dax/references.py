"""Extraction and resolution of object references inside DAX expressions."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol

from .lexer import BRACKET, IDENT, OP, QUOTED, STRING, Token, tokenize

KEYWORDS = {
    "VAR", "RETURN", "DEFINE", "EVALUATE", "MEASURE", "COLUMN", "TABLE", "FUNCTION",
    "ORDER", "BY", "ASC", "DESC", "START", "AT", "TRUE", "FALSE", "NOT", "IN", "AND", "OR",
    # DATATABLE types
    "INTEGER", "STRING", "DOUBLE", "CURRENCY", "DATETIME", "BOOLEAN",
    # enum-like arguments
    "SKIP", "DENSE", "BOTH", "ONEWAY", "NONE", "ONEWAY_LEFTFILTERSRIGHT",
    "ONEWAY_RIGHTFILTERSLEFT", "REL", "ABS", "KEEP", "PARTITIONBY", "MATCHBY",
    "SECOND", "MINUTE", "HOUR", "DAY", "WEEK", "MONTH", "QUARTER", "YEAR",
    "SCALAR", "ANYVAL", "ANYREF", "ANYTABLE", "VAL", "EXPR", "NUMERIC", "INT64",
    "DECIMAL",
}


@dataclass
class RawRefs:
    """Syntactic references found in one DAX expression (before resolution)."""

    qualified: list[tuple[str, str]] = field(default_factory=list)  # Table[Name]
    unqualified: list[str] = field(default_factory=list)  # [Name]
    tables: list[str] = field(default_factory=list)  # Sales / 'Sales Table'
    functions: list[str] = field(default_factory=list)  # called functions (upper-cased)
    userelationship: list[tuple[tuple[str, str], tuple[str, str]]] = field(default_factory=list)
    variables: set[str] = field(default_factory=set)
    string_literals: set[str] = field(default_factory=set)


def extract(expression: Optional[str]) -> RawRefs:
    refs = RawRefs()
    if not expression:
        return refs
    toks = list(tokenize(expression))
    n = len(toks)

    def nxt(i: int) -> Optional[Token]:
        return toks[i + 1] if i + 1 < n else None

    # pass 1: variables, UDF parameters and string literals (virtual column names)
    for i, t in enumerate(toks):
        if t.kind == IDENT and t.value.upper() == "VAR":
            nt = nxt(i)
            if nt and nt.kind == IDENT:
                refs.variables.add(nt.value.lower())
        elif t.kind == STRING:
            refs.string_literals.add(t.value.lower())
    # UDF signature "(a, b : SCALAR) =>"
    if "=>" in expression:
        depth = 0
        for i, t in enumerate(toks):
            if t.kind == OP and t.value == "(":
                depth += 1
            elif t.kind == OP and t.value == ")":
                depth -= 1
                if depth == 0:
                    break
            elif depth == 1 and t.kind == IDENT:
                prev = toks[i - 1] if i else None
                if prev and prev.kind == OP and prev.value in "(,":
                    refs.variables.add(t.value.lower())

    # pass 2: references
    i = 0
    while i < n:
        t = toks[i]
        nt = nxt(i)
        if t.kind in (QUOTED, IDENT) and nt and nt.kind == BRACKET:
            if t.kind == IDENT and t.value.lower() in refs.variables:
                # table variable column: _t[Col] -> keep column name only
                refs.unqualified.append(nt.value)
            else:
                refs.qualified.append((t.value, nt.value))
            i += 2
            continue
        if t.kind == IDENT and nt and nt.kind == OP and nt.value == "(":
            fname = t.value.upper()
            refs.functions.append(t.value)
            if fname in ("USERELATIONSHIP", "CROSSFILTER"):
                cols = _collect_column_args(toks, i + 2, 2)
                if len(cols) == 2:
                    refs.userelationship.append((cols[0], cols[1]))
            i += 1
            continue
        if t.kind == BRACKET:
            refs.unqualified.append(t.value)
        elif t.kind == QUOTED:
            refs.tables.append(t.value)
        elif t.kind == IDENT:
            v = t.value
            if v.upper() not in KEYWORDS and v.lower() not in refs.variables:
                refs.tables.append(v)  # candidate; resolver keeps only real tables
        i += 1
    return refs


def _collect_column_args(toks: list[Token], start: int, count: int) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    depth = 0
    i = start
    while i < len(toks) and len(out) < count:
        t = toks[i]
        if t.kind == OP and t.value == "(":
            depth += 1
        elif t.kind == OP and t.value == ")":
            if depth == 0:
                break
            depth -= 1
        elif t.kind in (QUOTED, IDENT) and i + 1 < len(toks) and toks[i + 1].kind == BRACKET:
            out.append((t.value, toks[i + 1].value))
            i += 1
        i += 1
    return out


# --------------------------------------------------------------------------- #
# Resolution against a model
# --------------------------------------------------------------------------- #


class Catalog(Protocol):
    def find_table(self, name: str): ...
    def find_column(self, table: str, column: str): ...
    def find_measure(self, name: str, table: Optional[str] = None): ...


@dataclass
class ResolvedRef:
    kind: str  # column | measure | table | function | relationship_pair
    table: Optional[str]
    name: Optional[str]
    raw: str
    style_issue: Optional[str] = None  # best-practice warning about the syntax


@dataclass
class Resolution:
    refs: list[ResolvedRef] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)  # probably broken references
    userelationship: list[tuple[tuple[str, str], tuple[str, str]]] = field(default_factory=list)


def resolve(
    raw: RawRefs,
    model,
    host_table: Optional[str] = None,
    functions: Optional[set[str]] = None,
    extra_measures: Optional[dict[str, str]] = None,
) -> Resolution:
    """Turn syntactic references into model objects.

    ``host_table``: table providing the row context (calculated column, RLS
    filter, calculated table) – used to resolve unqualified column refs.
    ``extra_measures``: {lower(name): table} for report-level measures.
    """
    res = Resolution()
    funcs = {f.lower() for f in (functions or set())}
    extra_measures = extra_measures or {}

    for table, name in raw.qualified:
        col = model.find_column(table, name)
        if col is not None:
            res.refs.append(ResolvedRef("column", col.table, col.name, f"'{table}'[{name}]"))
            continue
        m = model.find_measure(name, table)
        if m is not None:
            res.refs.append(
                ResolvedRef("measure", m.table, m.name, f"'{table}'[{name}]",
                            style_issue="measure_reference_qualified")
            )
            continue
        if name.lower() in extra_measures:
            res.refs.append(ResolvedRef("measure", extra_measures[name.lower()], name, name))
            continue
        res.unresolved.append(f"'{table}'[{name}]")

    for name in raw.unqualified:
        m = model.find_measure(name)
        if m is not None:
            res.refs.append(ResolvedRef("measure", m.table, m.name, f"[{name}]"))
            continue
        if name.lower() in extra_measures:
            res.refs.append(ResolvedRef("measure", extra_measures[name.lower()], name, f"[{name}]"))
            continue
        if name.lower() in raw.string_literals or name.startswith("@"):
            continue  # virtual column created by ADDCOLUMNS / SUMMARIZECOLUMNS ...
        col = model.find_column(host_table, name) if host_table else None
        cols = [col] if col is not None else [
            c for c in (model.find_column(t.name, name) for t in model.tables.values()) if c is not None]
        if cols:
            # ambiguous [Col] (row context of an iterator): every candidate is kept,
            # deleting the wrong one would break the expression
            for k, c in enumerate(cols):
                res.refs.append(
                    ResolvedRef("column", c.table, c.name, f"[{name}]",
                                style_issue=None if k else "column_reference_unqualified")
                )
            continue
        res.unresolved.append(f"[{name}]")

    for name in raw.tables:
        t = model.find_table(name)
        if t is not None:
            res.refs.append(ResolvedRef("table", t.name, None, name))

    for f in raw.functions:
        if f.lower() in funcs:
            res.refs.append(ResolvedRef("function", None, f, f))

    res.userelationship = raw.userelationship
    return res
