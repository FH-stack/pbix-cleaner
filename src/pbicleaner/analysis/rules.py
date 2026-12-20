"""Findings: unused objects, broken references and optimisation hints."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from ..model import graph as g
from ..model.semantic import SemanticModel
from .builder import BuildResult
from .usage import UsageResult

ERROR, WARNING, INFO = "error", "warning", "info"


@dataclass
class Finding:
    rule: str
    severity: str
    category: str  # unused | broken | performance | modeling | dax | security
    object_id: Optional[str]
    message: str
    recommendation: Optional[str] = None
    cleanup_action: Optional[str] = None  # delete | hide | fix | review (consumed by the cleanup step)
    details: Optional[dict] = None  # structured data for the UI / exports (pages, queries, proposal...)

    @property
    def fix_key(self) -> Optional[str]:
        """Selection key of an automatic correction (cleanup_action == "fix")."""
        return f"{self.rule}@{self.object_id or ''}" if self.cleanup_action == "fix" else None

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if v is not None}
        if self.fix_key:
            d["fix_key"] = self.fix_key
        return d


_NUMERIC = {"int64", "decimal", "double", "currency"}


def run_rules(model: SemanticModel, build: BuildResult, usage: UsageResult) -> list[Finding]:
    f: list[Finding] = []
    graph = build.graph
    used = usage.is_used

    # ---- broken references ---------------------------------------------
    for d in build.diagnostics:
        if d.source.startswith(g.BOOKMARK + ":") and d.severity == ERROR:
            node = graph.nodes.get(d.source)
            name = node.name if node else d.source
            f.append(Finding(
                "BOOKMARK_STALE_FIELD", WARNING, "broken", d.source,
                f"Le signet « {name} » référence {d.reference}, absent du modèle.",
                "Réenregistrer le signet dans Power BI Desktop (Mettre à jour) après avoir remis la page dans "
                "l'état voulu : sinon il échoue ou réapplique un filtre fantôme.",
                "review", {"reference": d.reference},
            ))
            continue
        f.append(Finding(
            "BROKEN_REFERENCE" if d.severity == ERROR else "UNRESOLVED_DAX_REFERENCE",
            d.severity, "broken", d.source, f"{d.reference}: {d.message}",
            "Corriger ou supprimer la référence : l'objet échouera à l'exécution."
            if d.severity == ERROR else "Vérifier s'il s'agit d'une colonne virtuelle ou d'une faute de frappe.",
        ))

    # ---- unused objects ----------------------------------------------------
    unused_tables = set()
    for t in model.tables.values():
        tid = g.table_id(t.name)
        if not used(tid):
            unused_tables.add(t.name)
            if t.is_auto_date_table:
                continue  # covered by AUTO_DATE_TIME (cannot be deleted individually)
            f.append(Finding(
                "UNUSED_TABLE", WARNING, "unused", tid,
                f"La table '{t.name}' n'est utilisée par aucun visuel, filtre, signet, mesure, rôle RLS ni relation nécessaire.",
                "Supprimer la table (et ses relations) après avoir vérifié les autres rapports branchés sur ce modèle.",
                "delete",
            ))
    for t in model.tables.values():
        if t.name in unused_tables:
            continue  # reported at table level
        for ms in t.measures.values():
            mid = g.measure_id(t.name, ms.name)
            if not used(mid):
                f.append(Finding("UNUSED_MEASURE", WARNING, "unused", mid,
                                 f"La mesure [{ms.name}] n'est jamais utilisée.",
                                 "Supprimer la mesure.", "delete"))
        for c in t.columns.values():
            cid = g.column_id(t.name, c.name)
            if not used(cid):
                kind = "colonne calculée" if c.is_calculated else "colonne"
                f.append(Finding("UNUSED_COLUMN", WARNING, "unused", cid,
                                 f"{kind.capitalize()} '{t.name}'[{c.name}] jamais utilisée.",
                                 "La supprimer (pour une colonne importée, la retirer aussi dans Power Query pour gagner mémoire et temps d'actualisation).",
                                 "delete"))
        for h in t.hierarchies.values():
            hid = g.hierarchy_id(t.name, h.name)
            if not used(hid):
                f.append(Finding("UNUSED_HIERARCHY", INFO, "unused", hid,
                                 f"La hiérarchie '{t.name}'[{h.name}] n'est jamais utilisée.", "Supprimer la hiérarchie.", "delete"))
    for r in model.relationships:
        rid = f"{g.RELATIONSHIP}:{r.name}"
        if rid not in usage.needed_relationships:
            why = "inactive et jamais activée par USERELATIONSHIP" if not r.is_active else "relie une table inutilisée"
            f.append(Finding("UNUSED_RELATIONSHIP", WARNING if not r.is_active else INFO, "unused", rid,
                             f"La relation {graph.nodes[rid].attrs['from']} -> {graph.nodes[rid].attrs['to']} est {why}.",
                             "Supprimer la relation.", "delete"))
    for e in model.expressions.values():
        eid = f"{g.EXPRESSION}:{e.name}"
        if not used(eid):
            label = "Le paramètre" if e.is_parameter else "La requête Power Query"
            f.append(Finding("UNUSED_QUERY", INFO, "unused", eid,
                             f"{label} '{e.name}' n'est référencé(e) par aucune table chargée.",
                             "La supprimer, ou la conserver si elle sert à la configuration d'actualisation ou aux pipelines de déploiement.",
                             "review" if e.is_parameter else "delete"))
    # queries that only feed unused tables become unused once those tables are removed
    from_used = graph.reachable([g.table_id(t) for t in model.tables if used(g.table_id(t))], follow={g.E_M_REF})
    for e in model.expressions.values():
        eid = f"{g.EXPRESSION}:{e.name}"
        if used(eid) and eid not in from_used:
            f.append(Finding("QUERY_FEEDS_UNUSED_TABLES", INFO, "unused", eid,
                             f"La requête Power Query '{e.name}' n'alimente que des tables inutilisées.",
                             "Elle peut être supprimée avec ces tables.", "delete"))
    for fn in model.functions.values():
        fid = f"{g.FUNCTION}:{fn.name}"
        if not used(fid):
            f.append(Finding("UNUSED_FUNCTION", INFO, "unused", fid,
                             f"La fonction DAX '{fn.name}' n'est jamais appelée.", "La supprimer.", "delete"))

    # ---- modeling / performance -------------------------------------------
    autodates = [t.name for t in model.tables.values() if t.is_auto_date_table]
    if autodates:
        f.append(Finding("AUTO_DATE_TIME", WARNING, "performance", None,
                         f"L'option Date/heure automatique est activée ({len(autodates)} tables de dates cachées).",
                         "Désactiver « Date/heure automatique » et utiliser une table de dates dédiée et marquée."))
    for r in model.relationships:
        rid = f"{g.RELATIONSHIP}:{r.name}"
        if r.cross_filtering == "bothDirections":
            f.append(Finding("BIDIRECTIONAL_RELATIONSHIP", WARNING, "modeling", rid,
                             f"La relation '{r.from_table}' <-> '{r.to_table}' filtre dans les deux sens.",
                             "Préférer un seul sens ; utiliser CROSSFILTER() dans les mesures qui en ont besoin."))
        if r.is_many_to_many:
            f.append(Finding("MANY_TO_MANY_RELATIONSHIP", INFO, "modeling", rid,
                             f"Relation plusieurs-à-plusieurs entre '{r.from_table}' et '{r.to_table}'.",
                             "Vérifier qu'elle est voulue ; une table pont est souvent plus claire."))
        fc = model.find_column(r.from_table, r.from_column)
        if fc and not fc.is_hidden and used(g.column_id(fc.table, fc.name)) and not model.find_table(r.from_table).is_hidden and r.from_cardinality == "many":
            f.append(Finding("VISIBLE_FOREIGN_KEY", INFO, "modeling", g.column_id(fc.table, fc.name),
                             f"La clé étrangère '{fc.table}'[{fc.name}] est visible.",
                             "Masquer les clés étrangères pour que les auteurs utilisent les colonnes des dimensions.", cleanup_action="hide"))
    for t in model.tables.values():
        for c in t.columns.values():
            cid = g.column_id(t.name, c.name)
            if c.is_calculated and used(cid) and not t.is_calculated:
                f.append(Finding("CALCULATED_COLUMN", INFO, "performance", cid,
                                 f"'{t.name}'[{c.name}] est une colonne calculée.",
                                 "Envisager de la calculer dans Power Query ou à la source pour une meilleure compression."))
            if (not model.discourage_implicit_measures and not c.is_hidden
                    and (c.data_type or "").lower() in _NUMERIC
                    and (c.summarize_by or "sum").lower() not in ("none",)
                    and used(cid) and any(e.kind == g.E_VISUAL_FIELD for e in graph.in_edges(cid))):
                f.append(Finding("IMPLICIT_MEASURE", INFO, "modeling", cid,
                                 f"La colonne numérique '{t.name}'[{c.name}] est utilisée directement dans des visuels (mesure implicite).",
                                 "Créer une mesure explicite et régler la synthèse par défaut sur « Ne pas synthétiser »."))
        for ms in t.measures.values():
            mid = g.measure_id(t.name, ms.name)
            if not ms.format_string and not ms.format_string_expression and used(mid):
                f.append(Finding("MEASURE_WITHOUT_FORMAT", INFO, "modeling", mid,
                                 f"La mesure [{ms.name}] n'a pas de format.", "Définir un format d'affichage."))
            if re.search(r"\bIFERROR\s*\(|\bISERROR\s*\(", ms.expression, re.I):
                f.append(Finding("DAX_IFERROR", INFO, "dax", mid,
                                 f"La mesure [{ms.name}] utilise IFERROR/ISERROR.",
                                 "Préférer DIVIDE() ou des tests explicites : la gestion d'erreur désactive des optimisations du moteur."))

    # ---- DAX style ---------------------------------------------------------
    grouped: dict[tuple[str, str], list[str]] = {}
    for s in build.style_issues:
        grouped.setdefault((s.source, s.issue), []).append(s.reference)
    for (src, issue), refs in grouped.items():
        if issue == "column_reference_unqualified":
            f.append(Finding("DAX_UNQUALIFIED_COLUMN", INFO, "dax", src,
                             f"Références de colonnes sans nom de table : {', '.join(sorted(set(refs)))}.",
                             "Toujours écrire 'Table'[Colonne] pour les colonnes."))
        elif issue == "measure_reference_qualified":
            f.append(Finding("DAX_QUALIFIED_MEASURE", INFO, "dax", src,
                             f"Références de mesures préfixées par une table : {', '.join(sorted(set(refs)))}.",
                             "Écrire [Mesure] sans nom de table."))

    # ---- security ------------------------------------------------------------
    for role in model.roles:
        if not role.table_permissions:
            f.append(Finding("EMPTY_ROLE", INFO, "security", f"{g.ROLE}:{role.name}",
                             f"Le rôle '{role.name}' n'a aucune permission de table.", "Le supprimer ou lui ajouter un filtre."))
    return f


def health_score(model: SemanticModel, usage: UsageResult, findings: list[Finding]) -> dict:
    """0-100 score. Transparent formula so it can be explained in the export.

    100
      - up to 40 pts  : share of unused measures + columns; when real sizes are known
                        (.pbix, .vpax), the average of the share in number and the
                        share in memory of the unused columns
      - up to 30 pts  : errors (broken references)  -> 6 pts each
      - up to 20 pts  : warnings (other than "unused")  -> 2 pts each
      - up to 10 pts  : infos -> 0.25 pt each
    """
    objs = [g.measure_id(m.table, m.name) for m in model.all_measures()]
    cols = [g.column_id(c.table, c.name) for c in model.all_columns()
            if not model.tables[c.table].is_auto_date_table]
    objs += cols
    unused = sum(1 for o in objs if not usage.is_used(o))
    count_ratio = unused / len(objs) if objs else 0.0
    sizes = model.sizes or {}
    total_size = sum(sizes.get(c, 0) for c in cols)
    unused_size = sum(sizes.get(c, 0) for c in cols if not usage.is_used(c))
    weighted = total_size > 0
    size_ratio = unused_size / total_size if weighted else 0.0
    ratio = (count_ratio + size_ratio) / 2 if weighted else count_ratio
    errors = sum(1 for x in findings if x.severity == ERROR)
    warnings = sum(1 for x in findings if x.severity == WARNING and x.category != "unused")
    infos = sum(1 for x in findings if x.severity == INFO)
    p_unused = round(40 * ratio, 1)
    p_err = min(30, 6 * errors)
    p_warn = min(20, 2 * warnings)
    p_info = min(10, 0.25 * infos)
    score = max(0.0, round(100 - p_unused - p_err - p_warn - p_info, 1))
    grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "E"
    out = {
        "score": score,
        "grade": grade,
        "unused_ratio": round(ratio, 3),
        "penalties": {"unused": p_unused, "errors": p_err, "warnings": p_warn, "infos": p_info},
        "weighted_by_size": weighted,
    }
    if weighted:
        out.update({"count_ratio": round(count_ratio, 3), "size_ratio": round(size_ratio, 3),
                    "unused_size": unused_size, "total_size": total_size})
    return out
