"""Automatic corrections applied by the cleanup flow (backup, preview, validation, rollback).

* report files (PBIR ``definition/`` or legacy ``report.json``):
  - remove an unused custom visual from ``publicCustomVisuals``;
  - bookmark that recorded an old visual type: set the current ``visualType`` and
    drop the ``orderBy`` saved for the old visual;
* Power Query (TMDL, in place, the line count never changes so the other line
  edits of the same run stay valid):
  - hard-coded connection string -> the parameter that holds the same value,
    with a dated comment;
  - two consecutive ``Table.TransformColumnTypes`` steps -> one step.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Optional

from ..analysis.pq_audit import merged_type_step, type_step_pairs
from ..model.report import Report


def _dump_like(original: str, data) -> str:
    """Re-serialise JSON keeping the file's style (indented or compact)."""
    if "\n " in original or "\n\t" in original:
        text = json.dumps(data, indent=2, ensure_ascii=False)
    else:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text + ("\n" if original.endswith("\n") else "")


def _report_json(report: Report, rdir: Path) -> Path:
    return rdir / ("report.json" if report.format == "legacy" else "definition/report.json")


def remove_custom_visual(report: Report, rdir: Path, name: str) -> Optional[Path]:
    f = _report_json(report, rdir)
    if not f.exists():
        return None
    raw = f.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    lst = data.get("publicCustomVisuals") or []
    if name not in lst:
        return None
    data["publicCustomVisuals"] = [x for x in lst if x != name]
    if not data["publicCustomVisuals"]:
        del data["publicCustomVisuals"]
    f.write_text(_dump_like(raw, data), encoding="utf-8")
    return f


def _fix_state(es: dict, visuals: list[dict]) -> int:
    n = 0
    sections = (es or {}).get("sections") or {}
    for v in visuals:
        sv = (((sections.get(v["page"]) or {}).get("visualContainers") or {}).get(v["visual"]) or {}).get("singleVisual")
        if isinstance(sv, dict) and sv.get("visualType") == v["recorded"]:
            sv["visualType"] = v["current"]
            sv.pop("orderBy", None)
            n += 1
    return n


def fix_bookmark(report: Report, rdir: Path, bookmark_id: str, visuals: list[dict]) -> Optional[Path]:
    """Update the stale visual states of one bookmark. Returns the modified file."""
    bm = next((b for b in report.bookmarks if b.id == bookmark_id), None)
    if bm is None:
        return None
    if report.format != "legacy":
        f = rdir / bm.source_file if bm.source_file else None
        if not f or not f.exists():
            return None
        raw = f.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        if not _fix_state(data.get("explorationState"), visuals):
            return None
        f.write_text(_dump_like(raw, data), encoding="utf-8")
        return f
    f = rdir / "report.json"
    raw = f.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    cfg_raw = data.get("config")
    cfg = json.loads(cfg_raw) if isinstance(cfg_raw, str) else (cfg_raw or {})
    done = 0

    def walk(items):
        nonlocal done
        for b in items or []:
            if b.get("children"):
                walk(b["children"])
            elif b.get("name") == bookmark_id:
                es = b.get("explorationState")
                if isinstance(es, str):
                    es_obj = json.loads(es)
                    done += _fix_state(es_obj, visuals)
                    b["explorationState"] = json.dumps(es_obj, ensure_ascii=False, separators=(",", ":"))
                else:
                    done += _fix_state(es, visuals)

    walk(cfg.get("bookmarks"))
    if not done:
        return None
    data["config"] = json.dumps(cfg, ensure_ascii=False, separators=(",", ":")) if isinstance(cfg_raw, str) else cfg
    f.write_text(_dump_like(raw, data), encoding="utf-8")
    return f


# --------------------------------------------------------------------------- #
# Power Query, in place on the TMDL lines (same number of lines)
# --------------------------------------------------------------------------- #
def _m_literal(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _m_name(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else '#"' + name.replace('"', '""') + '"'


def replace_hardcoded(lines: list[str], lo: int, hi: int, hits: list[dict], today: Optional[str] = None) -> list[str]:
    """Replace each hard-coded value by its parameter in ``lines[lo:hi]`` (0-based, end excluded)."""
    today = today or date.today().isoformat()
    done = []
    for h in hits:
        lit = _m_literal(h["value"])
        comment = f' /* pbicleaner {today} : {lit.replace("*/", "* /")} remplacé par le paramètre {h["parameter"]} */'
        repl = _m_name(h["parameter"]) + comment
        pat = re.compile(re.escape(h["function"]) + r"\s*\(([^()]*?)" + re.escape(lit))
        for i in range(lo, hi):
            m = pat.search(lines[i])
            if m:
                a = m.end() - len(lit)
                lines[i] = lines[i][:a] + repl + lines[i][m.end():]
                done.append(f'{h["function"]}({lit}) → {h["parameter"]}')
                break
        else:
            found = [i for i in range(lo, hi) if lit in lines[i]]
            if len(found) == 1:
                i = found[0]
                lines[i] = lines[i].replace(lit, repl, 1)
                done.append(f'{h["function"]}({lit}) → {h["parameter"]}')
    return done


def merge_type_steps(lines: list[str], lo: int, hi: int, today: Optional[str] = None) -> list[str]:
    today = today or date.today().isoformat()
    block = lines[lo:hi]
    done = []
    for pair in type_step_pairs("\n".join(block)):
        try:
            ia = next(i for i in range(lo, hi) if lines[i] == pair["line_a"])
            ib = next(i for i in range(ia + 1, hi) if lines[i] == pair["line_b"])
        except StopIteration:
            continue
        indent = re.match(r"^\s*", lines[ib]).group(0)
        lines[ib] = merged_type_step(lines[ia], lines[ib])
        lines[ia] = f"{indent}// pbicleaner {today} : étapes « {pair['first']} » et « {pair['second']} » fusionnées"
        done.append(f"{pair['first']} + {pair['second']}")
    return done
