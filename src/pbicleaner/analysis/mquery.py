"""Very small Power Query (M) scanner: find references to shared expressions/parameters."""
from __future__ import annotations

import re
from typing import Iterable, Optional

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")


def m_identifiers(source: str) -> set[str]:
    """Identifiers used in an M script (comments and plain string literals skipped)."""
    out: set[str] = set()
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        if source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j < 0 else j
            continue
        if source.startswith("/*", i):
            j = source.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "#" and i + 1 < n and source[i + 1] == '"':
            j, buf = i + 2, []
            while j < n:
                if source[j] == '"':
                    if j + 1 < n and source[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(source[j])
                j += 1
            out.add("".join(buf))
            i = j + 1
            continue
        if ch == '"':
            j = i + 1
            while j < n:
                if source[j] == '"':
                    if j + 1 < n and source[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
            continue
        m = _IDENT.match(source, i)
        if m and (i == 0 or not (source[i - 1].isalnum() or source[i - 1] in "_#")):
            out.add(m.group(0))
            i = m.end()
            continue
        i += 1
    return out


def m_references(source: Optional[str], expressions: Iterable[str], exclude: Optional[str] = None) -> list[str]:
    if not source:
        return []
    ids = m_identifiers(source) - local_steps(source)
    return [e for e in expressions if e != exclude and e in ids]


_STEP = re.compile(r'(?:\blet\b|,)\s*(?:#"((?:[^"]|"")+)"|([A-Za-z_][A-Za-z0-9_]*))\s*=(?!=|>)')


def _nesting_depths(source: str) -> list[int]:
    """Bracket depth ( ( [ { ) at each position, strings and comments ignored."""
    depths = [0] * (len(source) + 1)
    depth, i, n = 0, 0, len(source)
    while i < n:
        depths[i] = depth
        if source.startswith("//", i) or source.startswith("/*", i):
            j = source.find("\n" if source[i + 1] == "/" else "*/", i + 2)
            j = n if j < 0 else (j if source[i + 1] == "/" else j + 2)
            for k in range(i, j):
                depths[k] = depth
            i = j
            continue
        ch = source[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if source[j] == '"':
                    if j + 1 < n and source[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            for k in range(i, min(j + 1, n)):
                depths[k] = depth
            i = j + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        i += 1
    depths[n] = depth
    return depths


def local_steps(source: str) -> set[str]:
    """Names of the top-level ``let`` steps of the script (they shadow shared queries).

    Steps of a ``let`` nested inside a call, a list or a record (e.g. in
    ``Table.AddColumn(..., each let Annexe1 = Annexe1, ... in ...)``) only shadow
    the query inside that expression: they are not removed, so the shared query
    still counts as used (over-approximation on purpose: it protects).
    """
    depths = _nesting_depths(source)
    out = set()
    for m in _STEP.finditer(source):
        name_start = m.start(1) if m.group(1) is not None else m.start(2)
        if depths[name_start] != 0:
            continue
        out.add((m.group(1) or "").replace('""', '"') or m.group(2))
    return out


_FIELD = re.compile(r'\[\s*(?:#"((?:[^"]|"")*)"|([^\[\]"=,]+?))\s*\]')


def m_field_names(source: Optional[str]) -> set[str]:
    """Every name an M script may use as a column name.

    Union of the plain string literals (``{"Key"}``, ``"Col"``) and of the
    record/row field accesses (``[Key]``, ``each [Amount]``, ``[#"Order ID"]``).
    Over-approximate on purpose: it is used to *protect* columns.
    """
    if not source:
        return set()
    out: set[str] = set()
    i, n = 0, len(source)
    while i < n:
        if source.startswith("//", i):
            j = source.find("\n", i)
            i = n if j < 0 else j
            continue
        if source.startswith("/*", i):
            j = source.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if source[i] == '"':
            j, buf = i + 1, []
            while j < n:
                if source[j] == '"':
                    if j + 1 < n and source[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(source[j])
                j += 1
            if i == 0 or source[i - 1] != "#":
                out.add("".join(buf))
            i = j + 1
            continue
        i += 1
    for m in _FIELD.finditer(source):
        name = m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2).strip()
        if name:
            out.add(name)
    return out
