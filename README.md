# pbicleaner

Outil local d'audit (puis d'export et de nettoyage) de projets Power BI, inspiré de Measure Killer. La priorité va aux projets **PBIP / TMDL**.

> Statut : **v0.2** = analyse des dépendances + **application visuelle** + **optimisation sécurisée** (sauvegarde, aperçu sans écriture, vérification et restauration automatique). L'export HTML/Excel arrive ensuite (voir [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Application visuelle (recommandé)

Sous Windows, double-clique sur **`Lancer pbicleaner.bat`**. La première fois, il installe l'outil. Ensuite, il ouvre l'application dans le navigateur (http://127.0.0.1:8765). Garde la fenêtre noire ouverte pendant l'utilisation.

Équivalent en ligne de commande : `python -m pbicleaner ui`.

L'application permet de :
1. choisir un fichier `.pbip` (ou un dossier) ;
2. voir le score de santé, les objets inutilisés, les constats et la matrice d'utilisation des visuels, et cliquer sur un objet pour savoir **pourquoi** il est conservé ;
3. cocher ce qu'il faut supprimer ou masquer, lancer un **aperçu sans écriture**, puis **optimiser**.

Avant toute écriture, une sauvegarde est créée dans `_pbicleaner_backups`. Si la vérification échoue, le projet est restauré automatiquement. Le bouton « Restaurer » permet aussi d'annuler à la main. **Ferme le projet dans Power BI Desktop avant d'optimiser.**

L'application n'utilise que la bibliothèque standard de Python (aucun exécutable tiers), ce qui la rend compatible avec les postes verrouillés (Device Guard). Si la commande `pbicleaner` est bloquée, utilise `python -m pbicleaner`.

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
