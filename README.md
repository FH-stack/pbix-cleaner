# pbicleaner

Outil local d'audit (puis d'export et de nettoyage) de projets Power BI, inspiré de Measure Killer. La priorité va aux projets **PBIP / TMDL**.

> Statut : **v0.3** = analyse des dépendances, **application visuelle**, **optimisation sécurisée** (sauvegarde, aperçu sans écriture, vérification et restauration automatique), **.pbix ouverts dans Power BI Desktop** et **exports HTML / Excel** (voir [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Application visuelle (recommandé)

Sous Windows, double-clique sur **`Lancer pbicleaner.bat`**. La première fois, il installe l'outil. Ensuite, il ouvre l'application dans le navigateur (http://127.0.0.1:8765). Garde la fenêtre noire ouverte pendant l'utilisation.

Équivalent en ligne de commande : `python -m pbicleaner ui`.

L'application permet de :
1. choisir un fichier `.pbip` (ou un dossier) ;
2. voir le score de santé, les objets inutilisés, les constats et la matrice d'utilisation des visuels, et cliquer sur un objet pour savoir **pourquoi** il est conservé ;
3. cocher ce qu'il faut supprimer ou masquer, lancer un **aperçu sans écriture**, puis **optimiser**.

Avant toute écriture, une sauvegarde est créée dans `_pbicleaner_backups`. Si la vérification échoue, le projet est restauré automatiquement. Le bouton « Restaurer » permet aussi d'annuler à la main. **Ferme le projet dans Power BI Desktop avant d'optimiser.**

L'application n'utilise que la bibliothèque standard de Python (aucun exécutable tiers), ce qui la rend compatible avec les postes verrouillés (Device Guard). Si la commande `pbicleaner` est bloquée, utilise `python -m pbicleaner`.

## Version web (en ligne)

Le dossier [`webapp/`](webapp/README.md) contient une version en ligne, publiable sur Vercel : on y dépose un .pbix, .pbit, .vpax ou un dossier .pbip, et l'analyse se fait **dans le navigateur** (le fichier n'est envoyé nulle part). Elle réutilise le même code et la même interface ; la version locale ci-dessus reste inchangée.

## Fichiers .pbix (comme Measure Killer)

pbicleaner lit le modèle **directement dans le fichier .pbix**, sans Power BI Desktop ni PowerShell (décompression XPress9 en Python pur, puis lecture de la définition du modèle `metadata.sqlitedb`). Il suffit de choisir le fichier : mesures, colonnes, relations, RLS, **tailles**, visuels. Cela marche aussi sur un PC protégé par Device Guard.

Si le .pbix est **ouvert dans Power BI Desktop** et que PowerShell est utilisable, pbicleaner lit plutôt le modèle ouvert (version non enregistrée comprise) ; sinon il lit le fichier, sans message d'erreur.

Optimisation d'un .pbix ouvert : Power BI Desktop n'autorise les outils externes qu'à **supprimer des mesures** et **masquer** tables et colonnes. Une simulation en mémoire est faite d'abord, puis les changements sont envoyés à Power BI Desktop : **Fichier › Enregistrer** pour les garder, ou ferme sans enregistrer pour tout annuler. Pour supprimer aussi colonnes et tables, enregistre le rapport en .pbip.

La lecture passe d'abord par Windows PowerShell (composants Microsoft TOM). Si PowerShell est en mode restreint (« ConstrainedLanguage », fréquent avec Device Guard) ou si Power BI Desktop est la version Microsoft Store, pbicleaner lit le modèle directement dans le dossier de travail de Power BI Desktop (`metadata.sqlitedb`) : l'analyse est complète mais en **lecture seule** (pas d'optimisation directe, tailles limitées aux dictionnaires de colonnes). Pour optimiser, enregistre le fichier en .pbip.

Un .pbix lu depuis le fichier est analysé en **lecture seule** : pour supprimer des objets, ouvre-le dans Power BI Desktop (si PowerShell n'est pas restreint) ou enregistre-le en .pbip. Durée de lecture : environ 1 s par 5 à 10 Mo de modèle décompressé.

En ligne de commande : `python -m pbicleaner desktop` liste les fichiers ouverts, puis `python -m pbicleaner analyze "C:\BI\Ventes.pbix"`.

## Supprimer les données

Onglet **Données** de l'application : retire les données importées d'un projet et garde tout le reste (requêtes Power Query, tables, mesures, relations, rapport). Le projet devient léger, à partager ou à archiver ; à la prochaine ouverture dans Power BI Desktop le modèle est vide, **Actualiser** recharge les données depuis les sources.

- **.pbip** : le fichier `*.SemanticModel/.pbi/cache.abf` est retiré. Par défaut il est déplacé dans `_pbicleaner_backups` (bouton « Restaurer » pour annuler) ; décoche l'option pour le supprimer définitivement. Ferme le projet dans Power BI Desktop avant.
- **.pbix** (ouvert dans Power BI Desktop ou non) : pbicleaner écrit à côté une copie `Ventes (sans données).pbit` (modèle Power BI : rapport + définition du modèle, sans données). Le .pbix d'origine n'est pas modifié. `python -m pbicleaner clear-data Ventes.pbix` fait la même chose.
- **.pbit** : un modèle ne contient jamais de données.
- Les tables saisies à la main (« Entrer des données ») gardent leurs lignes : elles font partie de la définition du modèle.

```bash
python -m pbicleaner clear-data Ventes.pbip              # copie gardée dans _pbicleaner_backups
python -m pbicleaner clear-data Ventes.pbip --no-backup  # suppression définitive
```

## Exports

Depuis l'application : menu **Exporter** → rapport **HTML interactif** (fichier autonome à partager, imprimable en PDF), classeur **Excel** (Synthèse, Inutilisés, Objets, Mesures, Constats, Visuels, Dépendances) ou JSON.

```bash
python -m pbicleaner analyze Ventes.pbip --html audit.html --xlsx audit.xlsx
```

## Ranger les mesures dans des dossiers

Onglet **Dossiers de mesures** de l'application (ou `python -m pbicleaner organize`). Chaque mesure reçoit un dossier d'affichage à deux niveaux, déduit de son DAX :

- **table de faits** agrégée (niveau omis s'il n'y en a qu'une) ;
- **type de calcul** : `1. Base`, `2. Calculs`, `3. Ratios %`, `4. Intelligence temporelle`, `5. Écarts et évolutions`, `9. Technique` (mesures masquées ou d'aide).

Seul le dossier d'affichage change : noms, formules et visuels restent identiques. Par défaut, seules les mesures sans dossier sont rangées (`--all` pour tout réorganiser). Chaque dossier proposé peut être corrigé dans l'interface. Fonctionne sur PBIP (TMDL ou model.bim) et sur un .pbix ouvert dans Power BI Desktop, avec la même sauvegarde, vérification et restauration automatique que le nettoyage.

```bash
python -m pbicleaner organize Ventes.pbip            # aperçu
python -m pbicleaner organize Ventes.pbip --apply    # écriture
```

## Installation

```bash
python -m venv .venv && . .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
```

Le cœur n'a **aucune dépendance** (Python ≥ 3.10).

## Utilisation

```bash
# un .pbip, un dossier de projet, un *.SemanticModel, un *.Report, un .pbit, un .vpax ou un .pbix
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
