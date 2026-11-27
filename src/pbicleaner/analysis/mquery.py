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


def local_steps(source: str) -> set[str]:
    """Names of ``let`` steps defined in the script (they shadow shared queries)."""
    out = set()
    for m in _STEP.finditer(source):
        out.add((m.group(1) or "").replace('""', '"') or m.group(2))
    return out
