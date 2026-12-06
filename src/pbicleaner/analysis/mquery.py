"""Small Power Query (M) scanner: which queries, parameters and columns a script uses.

It is not a full M parser: it tokenizes the script (comments and strings are
understood), then answers three questions used by the dependency graph:

* :func:`m_references` - which other queries / parameters / functions the script
  names. A name is only discarded when it is a step of the script's *outermost*
  ``let`` (that step shadows the query of the same name). Everything else counts,
  including names inside nested ``let`` blocks, function bodies, ``each`` and
  records (over-approximation on purpose: a missed reference would let pbicleaner
  call a used table "inutilisée").
* :func:`m_field_names` - every name the script may use as a column name.
* :func:`m_reads_whole_table` - does the script need *all* the columns of another
  query (append, flat join, whole-table use) or only the columns it cites
  (``Table.NestedJoin`` + expand, ``Table.SelectColumns``, ``Query[Column]``)?
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

KEYWORDS = {
    "and", "as", "each", "else", "error", "false", "if", "in", "is", "let", "meta",
    "not", "null", "or", "otherwise", "section", "shared", "then", "true", "try", "type",
}

# Functions that reach queries by *name* at run time: when a script uses one of
# them, every string literal is treated as a possible query reference.
DYNAMIC = {"Expression.Evaluate", "#shared", "#sections", "Record.Field", "Record.FieldOrDefault"}

# Calls where a query used as a direct argument only exposes the columns the
# script names (join keys + expanded columns, selected columns).
_PRECISE_CALLS = {"Table.NestedJoin", "Table.FuzzyNestedJoin", "Table.AddJoinColumn",
                  "Table.SelectColumns", "Table.Column"}
# ...unless the script also reads a table wholesale somewhere (e.g. the nested
# join column expanded with Table.ColumnNames(...)).
_WHOLE_FUNCS = {"Table.ColumnNames", "Table.ToRecords", "Table.ToRows", "Table.ToColumns",
                "Table.ToList", "Table.Schema", "Table.Profile", "Table.Combine",
                "Table.ExpandRecordColumn", "Table.ColumnsOfType", "Value.Type", "Table.Transpose",
                "Table.DemoteHeaders", "Table.UnpivotOtherColumns"}


@dataclass(frozen=True)
class Tok:
    kind: str   # id (regular identifier), qid (#"..."), hash (#table, #shared...), str, num, op
    text: str   # identifier / string value (unescaped) / operator
    start: int

    @property
    def is_name(self) -> bool:
        return self.kind in ("id", "qid")


def _id_start(ch: str) -> bool:
    return ch == "_" or ch.isalpha()


def _id_part(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _read_string(source: str, i: int) -> tuple[str, int]:
    """String starting at the opening quote ``source[i]``; returns (value, end)."""
    j, buf, n = i + 1, [], len(source)
    while j < n:
        if source[j] == '"':
            if j + 1 < n and source[j + 1] == '"':
                buf.append('"')
                j += 2
                continue
            return "".join(buf), j + 1
        buf.append(source[j])
        j += 1
    return "".join(buf), n


def tokenize(source: Optional[str]) -> list[Tok]:
    """Tokens of an M script (comments dropped). Identifiers follow the M spec,
    Unicode letters included (``Région``, ``Libellé``), dots joining parts
    (``Table.NestedJoin``)."""
    if not source:
        return []
    out: list[Tok] = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        if ch.isspace():
            i += 1
            continue
        if source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j < 0 else j
            continue
        if source.startswith("/*", i):
            j = source.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == '"':
            val, j = _read_string(source, i)
            out.append(Tok("str", val, i))
            i = j
            continue
        if ch == "#":
            if i + 1 < n and source[i + 1] == '"':
                val, j = _read_string(source, i + 1)
                out.append(Tok("qid", val, i))
                i = j
                continue
            j = i + 1
            while j < n and _id_part(source[j]):
                j += 1
            out.append(Tok("hash", source[i:j], i))
            i = max(j, i + 1)
            continue
        if _id_start(ch):
            j = i + 1
            while j < n:
                if _id_part(source[j]):
                    j += 1
                elif source[j] == "." and j + 1 < n and _id_start(source[j + 1]):
                    j += 2
                else:
                    break
            out.append(Tok("id", source[i:j], i))
            i = j
            continue
        if ch.isdigit():
            j = i + 1
            while j < n and (source[j].isalnum() or (source[j] == "." and source[j + 1:j + 2].isdigit())):
                j += 1
            out.append(Tok("num", source[i:j], i))
            i = j
            continue
        for op in ("=>", "<>", "<=", ">=", "...", "..", "??"):
            if source.startswith(op, i):
                out.append(Tok("op", op, i))
                i += len(op)
                break
        else:
            out.append(Tok("op", ch, i))
            i += 1
    return out


def _is_kw(t: Tok, word: str) -> bool:
    return t.kind == "id" and t.text == word


@dataclass
class _Step:
    name: str
    lo: int   # token index of the first RHS token
    hi: int   # token index past the last RHS token


def _outer_steps(toks: list[Tok]) -> list[_Step]:
    """Steps of the script's outermost ``let`` (bracket depth 0, first let level).

    Steps of a ``let`` nested in a call, a record, an ``each``, a function or an
    ``if`` are *not* returned: they only shadow a query inside that expression.
    """
    start = None
    depth = 0
    for k, t in enumerate(toks):
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and _is_kw(t, "let"):
            start = k
            break
    if start is None:
        return []
    steps: list[_Step] = []
    depth, level = 0, 1
    expect_name = True
    cur: Optional[_Step] = None
    k = start + 1
    while k < len(toks):
        t = toks[k]
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            depth = max(0, depth - 1)
        elif _is_kw(t, "let"):
            level += 1
        elif _is_kw(t, "in"):
            level -= 1
            if level == 0:
                if cur:
                    cur.hi = k
                break
        top = depth == 0 and level == 1
        if top and expect_name and t.is_name and k + 1 < len(toks) \
                and toks[k + 1].kind == "op" and toks[k + 1].text == "=":
            if cur:
                cur.hi = k - 1
            cur = _Step(t.text, k + 2, len(toks))
            steps.append(cur)
            expect_name = False
            k += 2
            continue
        if top and t.kind == "op" and t.text == ",":
            expect_name = True
        elif top:
            expect_name = False
        k += 1
    return steps


def _dynamic(toks: list[Tok]) -> bool:
    return any(t.text in DYNAMIC for t in toks if t.kind in ("id", "hash"))


def m_identifiers(source: Optional[str]) -> set[str]:
    """Names used in an M script (comments and plain string literals skipped)."""
    return {t.text for t in tokenize(source) if t.is_name}


def local_steps(source: Optional[str]) -> set[str]:
    """Steps of the outermost ``let`` that really shadow a query of the same name.

    A step whose own definition names it (``Annexe1 = Table.Buffer(Annexe1)``,
    das2: ``Annexe1 = Annexe1``) reads the query: it is not returned.
    """
    toks = tokenize(source)
    out = set()
    for s in _outer_steps(toks):
        if not any(t.is_name and t.text == s.name for t in toks[s.lo:s.hi]):
            out.add(s.name)
    return out


def m_references(source: Optional[str], expressions: Iterable[str], exclude: Optional[str] = None) -> list[str]:
    """Queries / parameters / functions among ``expressions`` that the script reads."""
    if not source:
        return []
    toks = tokenize(source)
    ids = {t.text for t in toks if t.is_name} - local_steps(source)
    if _dynamic(toks):  # Expression.Evaluate("Query", #shared), Record.Field(#shared, "Query")
        ids |= {t.text for t in toks if t.kind == "str"}
    return [e for e in expressions if e != exclude and e in ids]


_FIELD = re.compile(r'\[\s*(?:#"((?:[^"]|"")*)"|([^\[\]"=,]+?))\s*\]')
_RECORD_KEY = re.compile(r'[\[,]\s*(?:#"((?:[^"]|"")*)"|([^\[\]"=,{}()]+?))\s*=(?![=>])')


def m_field_names(source: Optional[str]) -> set[str]:
    """Every name an M script may use as a column name.

    Union of the plain string literals (``{"Key"}``, ``"Col"``), the field
    accesses (``[Key]``, ``each [Amount]``, ``[#"Order ID"]``, ``[Nature de voie]``),
    the record keys (``Taux{[Code="FR"]}`` looks rows up by the column ``Code``)
    and the identifiers. Over-approximate on purpose: it *protects* columns.
    """
    if not source:
        return set()
    toks = tokenize(source)
    out = {t.text for t in toks if t.kind in ("str", "qid", "id")}
    for rx in (_FIELD, _RECORD_KEY):
        for m in rx.finditer(source):
            name = m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2).strip()
            if name:
                out.add(name)
    return out


def m_reads_whole_table(source: Optional[str], name: str) -> bool:
    """True when the script may need every column of the query ``name``.

    Precise (False) only when each use of the query - or of a step that is just
    an alias of it (``Src = Sales``) - is a column/row access (``Q[Col]``,
    ``Q{[Key=..]}[Col]``) or a direct argument of a join that nests the table
    (``Table.NestedJoin``) or of ``Table.SelectColumns``/``Table.Column``, and the
    script never reads a table wholesale (``Table.ColumnNames``, ``Table.Combine``,
    ``Table.ToRecords``...). Everything else (append, ``Table.Join``, a step that
    starts from the query, a function argument...) reads the whole table.
    """
    toks = tokenize(source)
    if not toks:
        return False
    steps = _outer_steps(toks)
    shadowed = local_steps(source)
    names = {name}
    alias_rhs: set[int] = set()
    changed = True
    while changed:
        changed = False
        for s in steps:
            rhs = [t for t in toks[s.lo:s.hi] if not (t.kind == "op" and t.text in "()")]
            if len(rhs) == 1 and rhs[0].is_name and rhs[0].text in names:
                alias_rhs.update(range(s.lo, s.hi))
                if s.name not in names:
                    names.add(s.name)
                    changed = True
    if name in shadowed:
        # the query is hidden by a step of the same name: only aliases count
        names.discard(name)
        if not names:
            return False
    if _dynamic(toks):
        return True
    whole_funcs = any(t.kind == "id" and t.text in _WHOLE_FUNCS for t in toks)
    stack: list[Optional[str]] = []   # function name for "(", None for "[" / "{" / plain "("
    step_names = {s.name: s for s in steps}
    for k, t in enumerate(toks):
        if t.kind == "op" and t.text in "([{":
            fn = toks[k - 1].text if t.text == "(" and k > 0 and toks[k - 1].kind == "id" else None
            stack.append(fn)
            continue
        if t.kind == "op" and t.text in ")]}":
            if stack:
                stack.pop()
            continue
        if not (t.is_name and t.text in names) or k in alias_rhs:
            continue
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        prv = toks[k - 1] if k > 0 else None
        if prv is not None and nxt is not None and prv.text == "[" and nxt.text == "]" \
                and prv.kind == nxt.kind == "op":
            continue  # [Name]: a field access (column of the current row), not the query
        if nxt is not None and nxt.kind == "op" and nxt.text == "=" and t.text in step_names \
                and step_names[t.text].lo == k + 2:
            continue  # the step definition itself, not a use
        if nxt is not None and nxt.kind == "op" and nxt.text == "[":
            continue  # Q[Col]
        if nxt is not None and nxt.kind == "op" and nxt.text == "{":
            close = _matching(toks, k + 1)
            after = toks[close + 1] if close is not None and close + 1 < len(toks) else None
            if after is not None and after.kind == "op" and after.text == "[":
                continue  # Q{[Key=..]}[Col] / Q{0}[Col]
            return True
        if stack and stack[-1] in _PRECISE_CALLS and not whole_funcs:
            continue
        return True
    return False


def _matching(toks: list[Tok], k: int) -> Optional[int]:
    depth = 0
    for j in range(k, len(toks)):
        t = toks[j]
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            depth -= 1
            if depth == 0:
                return j
    return None
