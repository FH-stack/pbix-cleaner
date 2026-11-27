"""Minimal DAX lexer.

It is *not* a full DAX grammar: we only need to reliably find object
references, so the lexer focuses on getting strings, comments, quoted
identifiers and bracketed names right (the usual sources of false positives
for regex-based tools).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

# token kinds
STRING = "string"  # "text"  ("" escaped)
QUOTED = "quoted"  # 'Table Name'  ('' escaped)
BRACKET = "bracket"  # [Column or Measure]  (]] escaped)
IDENT = "ident"  # Sales, CALCULATE, VAR, _var, Table.Name ...
NUMBER = "number"
OP = "op"  # ( ) , = + - etc.


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    pos: int


class DaxLexError(ValueError):
    pass


_IDENT_START = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_IDENT_CHARS = _IDENT_START | set("0123456789.")


def tokenize(text: str, strict: bool = False) -> Iterator[Token]:
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        # comments
        if text.startswith("//", i) or text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                if strict:
                    raise DaxLexError(f"unterminated block comment at {i}")
                return
            i = j + 2
            continue
        if ch == '"':
            j, buf = i + 1, []
            while j < n:
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            if j >= n and strict:
                raise DaxLexError(f"unterminated string at {i}")
            yield Token(STRING, "".join(buf), i)
            i = j + 1
            continue
        if ch == "'":
            j, buf = i + 1, []
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            if j >= n and strict:
                raise DaxLexError(f"unterminated quoted identifier at {i}")
            yield Token(QUOTED, "".join(buf), i)
            i = j + 1
            continue
        if ch == "[":
            j, buf = i + 1, []
            while j < n:
                if text[j] == "]":
                    if j + 1 < n and text[j + 1] == "]":
                        buf.append("]")
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            if j >= n and strict:
                raise DaxLexError(f"unterminated bracket at {i}")
            yield Token(BRACKET, "".join(buf).strip(), i)
            i = j + 1
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "."):
                j += 1
            yield Token(NUMBER, text[i:j], i)
            i = j
            continue
        if ch in _IDENT_START or ord(ch) > 127:
            j = i + 1
            while j < n and (text[j] in _IDENT_CHARS or ord(text[j]) > 127):
                j += 1
            yield Token(IDENT, text[i:j], i)
            i = j
            continue
        # multi-char operators
        for op in ("<=", ">=", "<>", "==", "&&", "||"):
            if text.startswith(op, i):
                yield Token(OP, op, i)
                i += 2
                break
        else:
            yield Token(OP, ch, i)
            i += 1
