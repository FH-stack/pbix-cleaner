"""Apply a cleanup plan to TMDL / PBIR files with surgical line edits.

We never re-serialise the model: every object carries the file + line range
it was parsed from, so deleting a measure removes exactly its lines and the
rest of the file (comments, ordering, lineage tags) is untouched and the Git
diff stays readable.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..analysis.analyzer import AnalysisResult
from ..loaders.tmdl import TmdlNode, _indent_of, parse_tmdl
from ..model import graph as g
from ..model.semantic import SemanticModel, SourceSpan
from . import fixes
from .planner import CUSTOM_VISUAL, Plan

STEP_NAME = '#"pbicleaner - colonnes supprimées"'


@dataclass
class FileEdits:
    # (start, end, replacement) with 1-based inclusive line numbers on the ORIGINAL file.
    # start == end + 1 means "insert before line start".
    ops: list[tuple[int, int, list[str]]] = field(default_factory=list)
    delete_file: bool = False


@dataclass
class ExecutionLog:
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_modified: set[str] = field(default_factory=set)
    files_deleted: set[str] = field(default_factory=set)

    def to_dict(self) -> dict:
        return {
            "changes": self.changes,
            "warnings": self.warnings,
            "files_modified": sorted(self.files_modified),
            "files_deleted": sorted(self.files_deleted),
        }


def graph_name(object_id: str) -> str:
    return object_id.split(":", 1)[-1]


class Executor:
    def __init__(self, result: AnalysisResult, plan: Plan, sm_dir: Path, report_dirs: dict[str, Path],
                 remove_in_power_query: bool = True):
        self.result = result
        self.model: SemanticModel = result.project.model
        self.plan = plan
        self.sm_dir = sm_dir
        self.report_dirs = report_dirs
        self.remove_in_pq = remove_in_power_query
        self.edits: dict[Path, FileEdits] = defaultdict(FileEdits)
        self.lines_cache: dict[Path, list[str]] = {}
        self.log = ExecutionLog()

    # ---- helpers -----------------------------------------------------------
    def _lines(self, path: Path) -> list[str]:
        if path not in self.lines_cache:
            self.lines_cache[path] = path.read_text(encoding="utf-8-sig").splitlines()
        return self.lines_cache[path]

    def _abs(self, span: SourceSpan) -> Path:
        return self.sm_dir / span.file

    def _delete_span(self, span: Optional[SourceSpan], what: str) -> None:
        if span is None:
            self.log.warnings.append(f"position inconnue pour {what} : ignoré")
            return
        path = self._abs(span)
        lines = self._lines(path)
        s, e = span.start_line, span.end_line
        # whole file = this object only -> delete the file
        before = [ln for ln in lines[: s - 1] if ln.strip()]
        after = [ln for ln in lines[e:] if ln.strip()]
        if not before and not after:
            self.edits[path].delete_file = True
            return
        # swallow one surrounding blank line to avoid double blank lines
        if e < len(lines) and not lines[e].strip() and (s == 1 or not lines[s - 2].strip()):
            e += 1
        self.edits[path].ops.append((s, e, []))

    # ---- main --------------------------------------------------------------
    def run(self) -> ExecutionLog:
        graph = self.result.graph
        deleted_tables: set[str] = set()
        deleted_cols: set[tuple[str, str]] = set()
        deleted_measures: set[tuple[str, str]] = set()
        deleted_hier: set[tuple[str, str]] = set()
        removed_source_cols: dict[str, list[str]] = defaultdict(list)

        # report files and in-place Power Query corrections first: they keep the
        # line count, so the line edits registered below stay valid
        for a in self.plan.actions:
            if a.action == "fix":
                self._fix(a)
            elif a.kind == CUSTOM_VISUAL:
                self._remove_custom_visual(a)

        for a in self.plan.actions:
            if a.action == "fix" or a.kind == CUSTOM_VISUAL:
                continue
            node = graph.nodes[a.object_id]
            if a.action == "delete":
                if node.kind == g.TABLE:
                    t = self.model.find_table(node.name)
                    self._delete_span(t.span, a.label)
                    deleted_tables.add(t.name)
                elif node.kind == g.COLUMN:
                    c = self.model.find_column(node.table, node.name)
                    self._delete_span(c.span, a.label)
                    deleted_cols.add((c.table, c.name))
                    if not c.is_calculated and c.source_column:
                        removed_source_cols[c.table].append(c.source_column)
                elif node.kind == g.MEASURE:
                    if node.attrs.get("origin") == "report":
                        self._delete_report_measure(node)
                        continue
                    m = self.model.find_measure(node.name, node.table)
                    self._delete_span(m.span, a.label)
                    deleted_measures.add((m.table, m.name))
                elif node.kind == g.HIERARCHY:
                    h = self.model.find_hierarchy(node.table, node.name)
                    self._delete_span(h.span, a.label)
                    deleted_hier.add((h.table, h.name))
                elif node.kind == g.RELATIONSHIP:
                    r = next(r for r in self.model.relationships if r.name == node.name)
                    self._delete_span(r.span, a.label)
                elif node.kind == g.EXPRESSION:
                    self._delete_span(self.model.expressions[node.name].span, a.label)
                elif node.kind == g.FUNCTION:
                    self._delete_span(self.model.functions[node.name].span, a.label)
                self.log.changes.append(f"Supprimé : {a.label} ({node.kind})")
            elif a.action == "hide":
                self._hide(node, a.label)

        self._clean_references(deleted_tables, deleted_cols, deleted_measures, deleted_hier)
        if self.remove_in_pq:
            for table, cols in removed_source_cols.items():
                if table in deleted_tables:
                    continue
                readers = self._m_readers(table)
                if readers:
                    # another query reads this table's output (join, append...): which
                    # columns it needs cannot be known for sure, so keep them all.
                    self.log.warnings.append(
                        f"Power Query '{table}' : colonnes conservées dans la requête car elle est lue par "
                        + ", ".join(readers) + " (" + ", ".join(cols) + ")")
                    continue
                t = self.model.find_table(table)
                # a source column still bound to a kept model column must stay in the query
                kept = {(c.source_column or "") for c in t.columns.values()
                        if (t.name, c.name) not in deleted_cols and not c.is_calculated}
                cols = [c for c in cols if c not in kept]
                if not cols:
                    continue
                m_parts = [p for p in t.partitions if p.kind == "m"]
                if t.m_sources or len(m_parts) != 1 or any(p.kind != "m" for p in t.partitions):
                    self.log.warnings.append(
                        f"Power Query '{table}' : table à plusieurs partitions ou à actualisation incrémentielle, "
                        "colonnes à retirer manuellement de sa requête si besoin : " + ", ".join(cols))
                    continue
                self._remove_in_power_query(table, cols)
        self._write()
        return self.log

    # ---- report files / automatic corrections ----------------------------------
    def _report(self, name: str):
        rep = next((r for r in self.result.project.reports if r.name == name), None)
        return rep, self.report_dirs.get(name)

    def _remove_custom_visual(self, a) -> None:
        cv = next((c for c in self.result.weight.custom_visuals if c.node_id == a.object_id), None)
        rep, rdir = self._report(cv.report) if cv else (None, None)
        f = fixes.remove_custom_visual(rep, rdir, cv.name) if rep and rdir else None
        if f is None:
            self.log.warnings.append(f"{a.label} : déclaration introuvable dans le rapport, ignoré")
            return
        self.log.files_modified.add(str(f))
        self.log.changes.append(f"Retiré de publicCustomVisuals : {cv.friendly} ({cv.name})")

    def _finding(self, a):
        return next((f for f in self.result.findings if f.rule == a.rule and (f.object_id or "") == a.object_id), None)

    def _fix(self, a) -> None:
        f = self._finding(a)
        if f is None:
            self.log.warnings.append(f"{a.label} : constat introuvable, ignoré")
            return
        d = f.details or {}
        if a.rule == "BOOKMARK_STALE_VISUAL":
            rep, rdir = self._report(d.get("report"))
            path = fixes.fix_bookmark(rep, rdir, d["bookmark"], d["visuals"]) if rep and rdir else None
            if path is None:
                self.log.warnings.append(f"{a.label} : signet introuvable ou déjà à jour")
                return
            self.log.files_modified.add(str(path))
            for v in d["visuals"]:
                self.log.changes.append(
                    f"Signet {d['bookmark']} : visuel {v['visual']} {v['recorded']} → {v['current']}"
                    + (" (tri enregistré retiré)" if v.get("order_by") else ""))
            return
        spans = self._m_spans(a.object_id)
        if not spans:
            self.log.warnings.append(f"{a.label} : position du code M inconnue, non corrigé")
            return
        done = []
        for span in spans:
            path = self._abs(span)
            lines = self._lines(path)
            if a.rule == "HARDCODED_CONNECTION":
                done += fixes.replace_hardcoded(lines, span.start_line - 1, span.end_line, d.get("hits", []))
            else:
                done += fixes.merge_type_steps(lines, span.start_line - 1, span.end_line)
            if done:
                self.edits[path]  # noqa: B018 - registers the file for writing
        if not done:
            self.log.warnings.append(f"{a.label} : code M non reconnu, non corrigé")
            return
        what = "connexion remplacée par le paramètre" if a.rule == "HARDCODED_CONNECTION" else "étapes fusionnées"
        self.log.changes.append(f"Power Query '{graph_name(a.object_id)}' : {what} ({'; '.join(done)})")

    def _m_spans(self, object_id: str) -> list[SourceSpan]:
        kind, name = object_id.split(":", 1)
        if kind == g.TABLE:
            t = self.model.find_table(name)
            return [p.span for p in (t.partitions if t else []) if p.kind == "m" and p.span]
        if kind == g.EXPRESSION and name in self.model.expressions:
            sp = self.model.expressions[name].span
            return [sp] if sp else []
        return []

    # ---- hide ----------------------------------------------------------------
    def _hide(self, node, label: str) -> None:
        if node.kind == g.TABLE:
            obj = self.model.find_table(node.name)
        elif node.kind == g.COLUMN:
            obj = self.model.find_column(node.table, node.name)
        else:
            obj = self.model.find_measure(node.name, node.table)
        span = obj.span if obj else None
        if span is None:
            self.log.warnings.append(f"position inconnue pour {label} : non masqué")
            return
        path = self._abs(span)
        lines = self._lines(path)
        i = span.start_line - 1
        while i < span.end_line and lines[i].strip().startswith("///"):
            i += 1
        decl = lines[i]
        d = _indent_of(decl)
        j = i + 1
        if "```" in decl:
            while j < len(lines) and lines[j].strip() != "```":
                j += 1
            j += 1
        while j < span.end_line and (not lines[j].strip() or _indent_of(lines[j]) >= d + 2):
            j += 1
        # insert before line j (0-based) -> 1-based j+1
        self.edits[path].ops.append((j + 1, j, ["\t" * (d + 1) + "isHidden"]))
        self.log.changes.append(f"Masqué : {label}")

    # ---- references in model.tmdl / perspectives / cultures -------------------
    def _clean_references(self, tables, cols, measures, hiers) -> None:
        if not (tables or cols or measures or hiers):
            return
        definition = self.sm_dir / "definition"
        targets = [definition / "model.tmdl"]
        for sub in ("perspectives", "cultures"):
            targets += sorted((definition / sub).glob("*.tmdl"))
        low_tables = {t.lower() for t in tables}
        low = lambda pairs: {(a.lower(), b.lower()) for a, b in pairs}  # noqa: E731
        lcols, lmeas, lhier = low(cols), low(measures), low(hiers)

        for path in targets:
            if not path.exists():
                continue
            rel = str(path.relative_to(self.sm_dir))
            nodes = parse_tmdl("\n".join(self._lines(path)), rel)

            def walk(node: TmdlNode, table: Optional[str]) -> None:
                kw = node.keyword
                name = (node.name or "").lower()
                if kw in ("table", "perspectiveTable"):
                    if name in low_tables:
                        self._delete_span(node.span, f"référence à la table {node.name}")
                        return
                    table = name
                elif table and (
                    (kw in ("column", "perspectiveColumn") and (table, name) in lcols)
                    or (kw in ("measure", "perspectiveMeasure") and (table, name) in lmeas)
                    or (kw in ("hierarchy", "perspectiveHierarchy") and (table, name) in lhier)
                ):
                    self._delete_span(node.span, f"référence à {node.name}")
                    return
                for c in node.children:
                    walk(c, table)

            for n in nodes:
                if n.keyword == "table" and n.is_ref:  # model.tmdl: "ref table X"
                    if (n.name or "").lower() in low_tables:
                        self._delete_span(n.span, f"ref table {n.name}")
                    continue
                walk(n, None)

    # ---- Power Query ---------------------------------------------------------
    def _m_readers(self, table: str) -> list[str]:
        """Other tables / shared queries whose M script reads ``table``'s query."""
        tid = g.table_id(table)
        out = []
        for e in self.result.graph.in_edges(tid):
            if e.kind == g.E_M_REF and e.source != tid:
                n = self.result.graph.nodes.get(e.source)
                label = n.name if n else e.source
                if label not in out:
                    out.append(label)
        return out

    def _remove_in_power_query(self, table: str, source_cols: list[str]) -> None:
        t = self.model.find_table(table)
        part = next((p for p in t.partitions if p.kind == "m" and p.span), None)
        if part is None:
            return
        path = self._abs(part.span)
        lines = self._lines(path)
        s, e = part.span.start_line - 1, part.span.end_line - 1
        idx_in = None
        for i in range(e, s, -1):
            st = lines[i].strip()
            if st == "in" or st.startswith("in "):
                idx_in = i
                break
        cols = ", ".join('"' + c.replace('"', '""') + '"' for c in source_cols)
        # a previous run already added our step (or wrapped the source): extend its column list
        for i in range(s, e + 1):
            m = re.search(r"Table\.RemoveColumns\((.*), \{(.*)\}, MissingField\.Ignore\)", lines[i])
            if m and (STEP_NAME in lines[i] or re.match(r"^\s*source\s*=", lines[i])):
                new = lines[i][: m.start(2)] + m.group(2) + ", " + cols + lines[i][m.end(2):]
                self.edits[path].ops.append((i + 1, i + 1, [new]))
                self.log.changes.append(
                    f"Power Query '{table}' : colonnes retirées de la requête ({', '.join(source_cols)})")
                return
        if idx_in is None:
            # single-line source: "source = <expr>" -> wrap the expression
            for i in range(s, e + 1):
                m = re.match(r"^(\s*source\s*=\s*)(\S.*)$", lines[i])
                if m and (i == e or not lines[i + 1].strip() or _indent_of(lines[i + 1]) <= _indent_of(lines[i])):
                    new = f"{m.group(1)}Table.RemoveColumns({m.group(2)}, {{{cols}}}, MissingField.Ignore)"
                    self.edits[path].ops.append((i + 1, i + 1, [new]))
                    self.log.changes.append(
                        f"Power Query '{table}' : colonnes retirées de la requête ({', '.join(source_cols)})")
                    return
            self.log.warnings.append(
                f"Table '{table}' : requête Power Query sans let/in, colonnes à retirer manuellement : "
                + ", ".join(source_cols))
            return
        inline = lines[idx_in].strip()
        if inline.startswith("in "):
            res_idx, result_expr = idx_in, inline[3:].strip()
        else:
            res_idx = next((i for i in range(idx_in + 1, e + 1) if lines[i].strip()), None)
            if res_idx is None:
                return
            result_expr = lines[res_idx].strip()
        prev_idx = next((i for i in range(idx_in - 1, s, -1) if lines[i].strip()), None)
        let_idx = next((i for i in range(s, idx_in) if lines[i].strip() == "let" or lines[i].strip().endswith(" let")), None)
        if prev_idx is None or let_idx is None:
            return
        step_indent = re.match(r"^\s*", lines[let_idx + 1]).group(0)
        new_step = f"{step_indent}{STEP_NAME} = Table.RemoveColumns({result_expr}, {{{cols}}}, MissingField.Ignore)"
        repl = [lines[prev_idx] + ","]
        repl += lines[prev_idx + 1: idx_in]  # blank lines kept
        repl.append(new_step)
        in_indent = re.match(r"^\s*", lines[idx_in]).group(0)
        if res_idx == idx_in:
            repl.append(f"{in_indent}in {STEP_NAME}")
        else:
            repl += lines[idx_in:res_idx]
            res_indent = re.match(r"^\s*", lines[res_idx]).group(0)
            repl.append(f"{res_indent}{STEP_NAME}")
        self.edits[path].ops.append((prev_idx + 1, res_idx + 1, repl))
        self.log.changes.append(f"Power Query '{table}' : colonnes retirées de la requête ({', '.join(source_cols)})")

    # ---- report-level measures ---------------------------------------------------
    def _delete_report_measure(self, node) -> None:
        rep_name = node.attrs.get("report")
        rdir = self.report_dirs.get(rep_name)
        f = rdir / "definition" / "reportExtensions.json" if rdir else None
        if not f or not f.exists():
            self.log.warnings.append(f"mesure de rapport {node.name} : fichier introuvable, ignorée")
            return
        data = json.loads(f.read_text(encoding="utf-8-sig"))
        for ent in data.get("entities", []):
            if ent.get("name") == node.table:
                ent["measures"] = [m for m in ent.get("measures", []) if m.get("name") != node.name]
        data["entities"] = [e for e in data.get("entities", []) if e.get("measures")]
        f.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self.log.files_modified.add(str(f))
        self.log.changes.append(f"Supprimé : mesure de rapport [{node.name}]")

    # ---- write -------------------------------------------------------------------
    def _write(self) -> None:
        for path, fe in self.edits.items():
            if fe.delete_file:
                path.unlink()
                self.log.files_deleted.add(str(path))
                continue
            lines = list(self._lines(path))
            ops = list(dict.fromkeys((s, e, tuple(r)) for s, e, r in fe.ops))
            # drop operations nested inside a larger deletion/replacement
            ops = [o for o in ops if not any(
                p is not o and p[1] >= p[0] and p[0] <= o[0] and o[1] <= p[1] and (p[0], p[1]) != (o[0], o[1])
                for p in ops)]
            for s, e, repl in sorted(ops, key=lambda o: (o[0], o[1]), reverse=True):
                lines[s - 1:e] = list(repl)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.log.files_modified.add(str(path))
