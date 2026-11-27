# pbicleaner

Outil local d'audit (puis d'export et de nettoyage) de projets Power BI, inspiré de Measure Killer. La priorité va aux projets **PBIP / TMDL**.

> Statut : **v0.1 = module d'analyse et de dépendances**. L'export HTML/Excel et le nettoyage arrivent aux étapes suivantes (voir [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Installation

```bash
python -m venv .venv && . .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
```

Le cœur n'a **aucune dépendance** (Python ≥ 3.10).

## Utilisation

```bash
# un .pbip, un dossier de projet, un *.SemanticModel, un *.Report, un .pbit ou un .pbix
pbicleaner analyze "C:\BI\Ventes\Ventes.pbip" --all --json analyse.json

# agréger plusieurs rapports branchés sur le même modèle
pbicleaner analyze Ventes.SemanticModel --report Ventes.Report --report Direction.Report

# pourquoi un objet est-il conservé ?
pbicleaner why Ventes.pbip "column:Date[Month Number]"
```

Options : `--no-rls` (les rôles ne comptent pas comme usage) et `--keep <id>` (objet à toujours considérer comme utilisé, par exemple une mesure utilisée depuis Excel).

Code retour `1` si un visuel référence un champ inexistant, ce qui est pratique en CI.

En Python :

```python
from pbicleaner import analyze
res = analyze("Ventes.pbip")
res.summary()            # compteurs, score de santé, avertissements
res.unused("measure")    # ['measure:Sales[Old KPI]', ...]
res.why("measure:Sales[Margin %]")
res.to_dict()            # inventaire + usage + constats + graphe (JSON)
```

## Exemple fourni

`tests/fixtures/SalesDemo` est un PBIP complet (TMDL + PBIR). Il couvre un groupe de calcul, un paramètre de champ, une hiérarchie, des colonnes de tri, un rôle RLS, une relation inactive activée par `USERELATIONSHIP`, une mesure de rapport, un signet, de la mise en forme conditionnelle et un visuel cassé.

```bash
pbicleaner analyze tests/fixtures/SalesDemo --all
pytest
```
