# pbicleaner

Outil local d'audit (puis d'export et de nettoyage) de projets Power BI, inspiré de Measure Killer. La priorité va aux projets **PBIP / TMDL**.

> Statut : **v0.4** = analyse des dépendances, **application visuelle**, **optimisation sécurisée** (sauvegarde, aperçu sans écriture, vérification et restauration automatique), **.pbix ouverts dans Power BI Desktop**, **exports HTML / Excel**, **poids du rapport**, **signets**, **audit Power Query**, **tables de dates**, **poids mémoire** et **documentation technique** (voir [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## Application visuelle (recommandé)

Sous Windows, double-clique sur **`Lancer pbicleaner.bat`**. La première fois, il installe l'outil. Ensuite, il ouvre l'application dans le navigateur (http://127.0.0.1:8765). Garde la fenêtre noire ouverte pendant l'utilisation.

Équivalent en ligne de commande : `python -m pbicleaner ui`.

L'application permet de :
1. choisir un fichier `.pbip` (ou un dossier) ;
2. voir le score de santé, les objets inutilisés, les constats et la matrice d'utilisation des visuels, et cliquer sur un objet pour savoir **pourquoi** il est conservé ;
3. cocher ce qu'il faut supprimer ou masquer, lancer un **aperçu sans écriture**, puis **optimiser**.

Avant toute écriture, une sauvegarde est créée dans `_pbicleaner_backups`. Si la vérification échoue, le projet est restauré automatiquement. Le bouton « Restaurer » permet aussi d'annuler à la main. **Ferme le projet dans Power BI Desktop avant d'optimiser.**

L'application n'utilise que la bibliothèque standard de Python (aucun exécutable tiers), ce qui la rend compatible avec les postes verrouillés (Device Guard). Si la commande `pbicleaner` est bloquée, utilise `python -m pbicleaner`.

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

## Poids du rapport (v0.4)

Onglet **Poids du rapport** : ce que le navigateur télécharge et affiche à l'ouverture des pages, la cause la plus fréquente d'un rapport lent en VPN.

- **Visuels personnalisés** : liste déclarée (`publicCustomVisuals`, visuels importés) et instances réellement affichées par page. Chaque instance recharge ses propres scripts dans un cadre isolé, sans cache (environ 450 Ko : `customVisualsHost.js` + `visualSandbox.minimal.externals.js`, mesuré sur Power BI Report Server). Constats `CUSTOM_VISUAL_INSTANCES` (poids estimé, remplacement natif : Advance Card → carte native + mesure texte « libellé : valeur », Chiclet Slicer → segment natif en vignettes) et `UNUSED_CUSTOM_VISUAL` (visuel déclaré mais jamais utilisé, retiré de la liste par l'optimisation).
- **Objets par page** (`HEAVY_PAGE`) : visuels avec requête, formes, boutons, images, zones de texte, groupes. Seuil réglable dans l'onglet ou `--heavy-page 30` (25 par défaut).
- **Mémoire du modèle** : les 20 colonnes les plus lourdes avec leur cardinalité, quand les tailles sont connues.

## Signets, Power Query et tables de dates (v0.4)

| Constat | Ce qui est détecté | Action |
|---|---|---|
| `BOOKMARK_STALE_VISUAL` | un signet a enregistré un autre type de visuel que celui de la page (ex. Advance Card remplacée par une carte native) | correction automatique : `visualType` mis à jour, `orderBy` retiré |
| `BOOKMARK_STALE_FIELD` | un signet référence une table ou un champ absent du modèle | à revoir (réenregistrer le signet) |
| `DUPLICATE_SOURCE_READ` | la même table source (`Schema/Item` ou `Name/Kind="Table"`) lue par plusieurs requêtes chargées | à revoir : table de clés distinctes ou dimension partagée |
| `HARDCODED_CONNECTION` | `Odbc.DataSource("dsn=…")`, `Sql.Database("serveur", …)` écrit en dur alors qu'un paramètre a la même valeur | correction automatique : remplacé par le paramètre, avec un commentaire daté dans le code M |
| `MERGE_WITH_QUERY` | nombre de `Table.NestedJoin` vers d'autres requêtes chargées | à revoir : candidat au SQL natif si les diagnostics de requête le confirment |
| `MERGEABLE_TYPE_STEPS` | deux étapes `Table.TransformColumnTypes` consécutives sans colonne commune | correction proposée (non cochée par défaut) : une seule étape |
| `MULTIPLE_DATE_TABLES` | plusieurs tables de dates (marquées, `CALENDAR`, `CALENDARAUTO`, `List.Dates`) et leurs plages | aperçu seulement : calendrier maître masqué + `SELECTCOLUMNS(FILTER(maître, plage d'origine), …)` en gardant noms et relations |

Les corrections passent par l'onglet **Optimisation** (groupe « Corrections automatiques »), avec la même sauvegarde, le même aperçu sans écriture, la même vérification et la même restauration automatique que le nettoyage. Elles demandent un projet `.pbip` (modèle TMDL) ; le rapport peut être en PBIR ou en `report.json` legacy.

## Poids mémoire dans le score (v0.4)

Quand les tailles sont disponibles (.pbix, .vpax, ou un **.vpax chargé à côté d'un .pbip**), la pénalité « objets inutilisés » du score est la moyenne de la part des mesures et colonnes inutilisées et de la part de la mémoire qu'occupent les colonnes inutilisées. Les listes d'inutilisés (Optimisation, Excel) sont triées de la plus lourde à la plus légère.

```bash
python -m pbicleaner analyze Ventes.pbip --vpax Ventes.vpax
```

Dans l'application : onglet **Poids du rapport** › **Ajouter un .vpax** (export DAX Studio › Advanced › Export Metrics, ou Bravo).

## Exports

Depuis l'application : menu **Exporter** → rapport **HTML interactif** (fichier autonome à partager, imprimable en PDF), classeur **Excel** (Synthèse, Poids du rapport, Inutilisés, Objets, Mesures, Constats, Visuels, Dépendances), **Documentation** (HTML ou Markdown) ou JSON.

La **documentation technique** contient les pages et visuels, les tables et colonnes, les mesures avec leur DAX et leur dossier, les relations, les requêtes Power Query avec leurs commentaires, et le **journal des optimisations** appliquées par pbicleaner (`_pbicleaner_backups/journal.json`, écrit après chaque optimisation vérifiée).

```bash
python -m pbicleaner analyze Ventes.pbip --html audit.html --xlsx audit.xlsx
python -m pbicleaner doc Ventes.pbip --html documentation.html --md documentation.md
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

`tests/fixtures/PerfDemo` (généré par `tests/make_perf_fixture.py`) reprend les cas de la v0.4 rencontrés sur un vrai rapport : visuels personnalisés (Advance Card, Chiclet Slicer, un visuel déclaré inutilisé), page lourde, signets périmés, tables sources lues plusieurs fois, connexions en dur, fusions, étapes de types, trois tables de dates ; `PerfLegacy.Report` est la variante `report.json` legacy.

```bash
pbicleaner analyze tests/fixtures/SalesDemo --all
pbicleaner analyze tests/fixtures/PerfDemo --all
pytest
```
