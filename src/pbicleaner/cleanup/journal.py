"""Journal of the optimisations applied to a project (read by the "Documentation" export).

One JSON file per project folder: ``_pbicleaner_backups/journal.json``, next to the
backups it points to. Only successful (validated) runs are recorded.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

FILE = "journal.json"


def journal_path(root: Path) -> Path:
    return Path(root) / "_pbicleaner_backups" / FILE


def read_journal_at(root: Path) -> list[dict]:
    p = journal_path(root)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def append_entry(root: Path, kind: str, source: str, changes: list[str], backup: Optional[str] = None,
                 score_before: Optional[float] = None, score_after: Optional[float] = None) -> None:
    try:
        entries = read_journal_at(root)
        entries.append({
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"), "kind": kind, "source": source,
            "changes": list(changes), "backup": backup, "score_before": score_before, "score_after": score_after,
        })
        p = journal_path(root)
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass  # the journal is informative: never fail an optimisation because of it


def read_journal(source: str) -> list[dict]:
    """Entries for the project at ``source`` (file or folder): looks in its folder and the parent."""
    p = Path(source)
    base = p.parent if p.is_file() else p
    seen, out = set(), []
    for root in (base, base.parent):
        jp = journal_path(root)
        if jp in seen:
            continue
        seen.add(jp)
        out += read_journal_at(root)
    return sorted(out, key=lambda e: e.get("date", ""))
