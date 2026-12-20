# pbicleaner : périmètre, architecture et modèle de données

Version 0.1 : module d'analyse et de détection des dépendances (PBIP / TMDL). Les ajouts de la v0.4 (poids du rapport, signets, audit Power Query, tables de dates, poids mémoire, documentation) sont décrits au § 8.

---

## 1. Périmètre fonctionnel : validation et angles morts

Le périmètre initial (analyse → export → nettoyage) est le bon. Voici ce qu'il faut y ajouter pour que les résultats soient **justes** sur de vrais projets.

### 1.1 Formats d'entrée

| Sujet | Angle mort | Décision |
|---|---|---|
| **PBIR vs report.json** | Un PBIP peut contenir le rapport au format *PBIR* (`definition/pages/*/visuals/*/visual.json`, un fichier par objet) **ou** au format legacy (`report.json` unique, avec des blobs JSON *sérialisés en chaîne* : `config`, `filters`, `query`, `dataTransforms`). | Les deux sont supportés. Un *walker* générique extrait les références des deux formats (même grammaire « semantic query »). |
| **TMDL vs model.bim** | Un `.SemanticModel` peut être en TMDL (`definition/`) ou en TMSL JSON (`model.bim`). | Deux loaders vers le **même** modèle interne. |
| **Rapports « thin »** (`byConnection`) | Le rapport ne contient pas le modèle. Il peut contenir des **mesures de rapport** (`reportExtensions.json`). | Les mesures de rapport deviennent des nœuds du graphe. On avertit si le modèle manque. |
| **Un modèle, plusieurs rapports** | Un objet inutilisé dans *ce* rapport peut servir à un autre rapport, à Analyze in Excel, à un rapport paginé ou à un modèle composite. | `--report` permet d'agréger N rapports. Le nettoyage devra afficher cet avertissement et offrir une liste « à conserver » (`--keep`). |
| **.pbix** | `DataModel` est une sauvegarde VertiPaq compressée en XPress9 : elle n'est **pas lisible hors ligne** en Python. `Report/Layout` est du JSON legacy en UTF‑16. | `.pbix` : analyse du rapport seul, avec un message guidant vers « Enregistrer sous PBIP ». `.pbit` : analyse complète (`DataModelSchema` = TMSL). Depuis la v0.3 : **.pbix ouvert dans Power BI Desktop** → instance AS locale (port dans `msmdsrv.port.txt`) → TOM/ADOMD chargés par Windows PowerShell (voir § 6). Depuis la v0.4 : **.pbix lu hors ligne** (`loaders/xpress9.py` = portage Python du décodeur XPress9 publié par Microsoft sous licence MIT ; `loaders/pbix_model.py` = sauvegarde ABF → `metadata.sqlitedb` → TMSL), en lecture seule, utilisé quand Desktop n'est pas joignable. `.vpax` : `Model.bim` + tailles. |
| **Encodages** | BOM UTF‑8, UTF‑16 (Layout, DataModelSchema), indentation TMDL par tabulations. | Gérés (4 espaces tolérés comme un niveau). |

### 1.2 Objets du modèle qui créent des dépendances cachées

Ce sont les cas qui produisent des faux « inutilisés » dans les outils naïfs. Tous sont pris en compte dans la v0.1 :

- **Sort by column** : `Month Name` → `Month Number`. Supprimer la colonne de tri casse le visuel.
- **Hiérarchies** : un visuel qui utilise un niveau rend la hiérarchie et les colonnes de ses niveaux utilisées.
- **Groupes de calcul** : les *calculation items* ne sont « vivants » que si la colonne du groupe est utilisée (segment, filtre, DAX).
- **Paramètres de champ** : table calculée avec `NAMEOF('T'[Mesure])`. Si le paramètre est utilisé, les mesures et colonnes qu'il liste le sont aussi.
- **Relations** : les clés sont conservées si la relation relie deux tables utilisées. Les tables *pont* (≥ 2 relations actives vers des tables utilisées) sont conservées. Une relation **inactive** n'est utile que si `USERELATIONSHIP` l'active.
- **RLS / OLS** : les expressions de filtre des rôles utilisent des colonnes. C'est configurable (`--no-rls`), mais activé par défaut.
- **Auto date/time** (`LocalDateTable_*`, `variation`) : la table cachée suit sa colonne date. Ce cas est signalé comme point d'optimisation.
- **groupByColumn** (`relatedColumnDetails`), format string dynamique, `detailRowsDefinition`, KPI, **fonctions DAX (UDF)**.
- **Power Query** : les requêtes et paramètres (`expressions.tmdl`) référencés par les partitions M (`#"Nom"` ou `Nom`), en ignorant les chaînes, les commentaires et les étapes locales du `let` (seulement celles du `let` le plus externe : un `let` imbriqué dans une colonne ajoutée, un `each`, une fonction ou un `if` ne masque pas la requête). Identifiants Unicode (`Région`), noms lus dynamiquement (`Expression.Evaluate`, `#shared`), tables chargées lues par une autre requête : colonnes citées seulement pour `Table.NestedJoin` + développement, `Table.SelectColumns`, `Q[Col]`, `Q{[Clé=..]}[Col]` ; toutes les colonnes sinon (`Table.Combine`, `Table.Join`, étape qui part de la table…). Dans le doute, l'objet est compté comme utilisé. Formes couvertes : fixture `tests/fixtures/PowerQueryDemo` (`tests/test_mquery.py`).

### 1.3 Côté rapport

- Références dans **la mise en forme conditionnelle**, les **titres dynamiques**, les **tris**, les **filtres** (rapport, page, visuel), l'**extraction (drillthrough)** et les infobulles (`pageBinding`), les **signets** (`explorationState`) et les groupes de visuels.
- **Pages masquées** : elles restent des racines d'usage (infobulles, drillthrough).
- **Références cassées** : un champ de visuel absent du modèle est une **erreur**. C'est aussi la base de la *passe de validation* après nettoyage.

### 1.4 Limites connues (à afficher dans l'UI)

1. **DAX** : ce n'est pas un parseur grammatical complet. Le lexer gère correctement les chaînes, les commentaires, `'Table'`, `[Nom]` et `]]`. Une référence `[X]` non qualifiée est résolue ainsi : mesure, puis colonne de la table hôte, puis colonne unique dans le modèle. Sinon, elle est classée « non résolue » (colonne virtuelle d'`ADDCOLUMNS`, etc.). Une référence de table nue (`COUNTROWS(Sales)`) marque la **table** utilisée, pas toutes ses colonnes.
2. **Dépendances dynamiques invisibles** : `SELECTEDVALUE` sur un paramètre de champ, des noms de mesures construits par chaîne, Q&A, *personalize visuals*, visuels personnalisés qui stockent des champs hors des projections, calculs de visuel (`NativeVisualCalculation`).
3. **Consommateurs externes** : autres rapports, Excel, rapports paginés, modèles composites. Ils sont invisibles hors ligne, d'où l'option `--keep` et une future liste blanche persistée.
4. **Taille mémoire** : sans connexion au moteur (VPAX/DMV), on ne connaît ni la cardinalité ni la taille des colonnes. Depuis la v0.4, un `.vpax` peut être chargé à côté d'un `.pbip` (§ 8.5) pour pondérer le score par le poids réel.
5. **Perspectives et traductions** : elles sont inventoriées mais ne comptent **pas** comme un usage. Le nettoyage devra aussi les mettre à jour (sinon le TMDL devient invalide).

---

## 2. Architecture

### 2.1 Choix techniques

**Python 3.10+**, avec un **cœur d'analyse 100 % bibliothèque standard**. On y ajoute ensuite :

- une **CLI** : scriptable, utilisable en CI (code retour ≠ 0 si un visuel est cassé) ;
- une **interface web locale** servie sur `127.0.0.1` par `http.server` (bibliothèque standard). FastAPI a été écarté au profit de la stdlib pour fonctionner sur les postes verrouillés (Device Guard bloque les exécutables et binaires non signés installés par pip). Le front est une page unique en HTML/JS natif ;
- **openpyxl + Jinja2** pour l'export Excel / HTML interactif ;
- **pythonnet** (option `live`, Windows) pour TOM/ADOMD vers Power BI Desktop.

Pourquoi pas .NET (qui aurait TOM et le `TmdlSerializer` officiel) ?

- PBIP/TMDL est du **texte** : on n'a pas besoin du moteur pour analyser, et Python rend le parsing, l'export Excel/HTML et l'UI web bien plus rapides à écrire.
- Pour le nettoyage, on fait des **éditions chirurgicales** du TMDL (chaque objet garde fichier + lignes). Elles préservent commentaires, ordre et *diff* Git, ce qu'une resérialisation TOM ne garantit pas.
- Le seul besoin .NET réel (un `.pbix` via l'instance locale) passe par **Windows PowerShell** et les DLL TOM signées Microsoft livrées avec Power BI Desktop : aucun exécutable ni dépendance native à installer (compatible Device Guard, sauf PowerShell en mode ConstrainedLanguage).

### 2.2 Couches

```
             entrées                      cœur (stdlib)                         sorties
 ┌─────────────────────────┐   ┌──────────────────────────────────┐   ┌──────────────────────┐
 │ .pbip / dossier          │   │ model/semantic.py  (modèle neutre)│   │ CLI  (v0.1)          │
 │ *.SemanticModel (TMDL,   │──▶│ model/report.py    (rapport neutre)──▶│ JSON (v0.1)          │
 │   model.bim)             │   │ dax/  lexer + résolution          │   │ HTML / XLSX (étape 2)│
 │ *.Report (PBIR, legacy)  │   │ analysis/builder → graphe typé    │   │ UI FastAPI  (étape 2)│
 │ .pbit / .pbix            │   │ analysis/usage   → accessibilité  │   │ cleanup     (étape 3)│
 │ live AS (plus tard)      │   │ analysis/rules   → constats+score │   └──────────────────────┘
 └─────────────────────────┘   └──────────────────────────────────┘
       loaders/*                  aucune dépendance au format disque
```

Chaque loader produit le même `SemanticModel` / `Report`. L'analyse ne connaît pas le format, donc ajouter la passerelle *live* ne touche qu'un loader.

---

## 3. Modèle de données interne : le graphe de dépendances

### 3.1 Nœuds (identifiants stables et lisibles)

| Type | Exemple d'id |
|---|---|
| table | `table:Sales` |
| column | `column:Sales[Amount]` |
| measure | `measure:Sales[Total Sales]` (y compris les mesures de rapport, `attrs.origin = "report"`) |
| hierarchy | `hierarchy:Product[Product Hierarchy]` |
| calcitem | `calcitem:Time Intelligence[YTD]` |
| relationship | `relationship:<nom/guid>` |
| role | `role:Regional Manager` |
| expression | `expression:Server` (requête M / paramètre) |
| function | `function:Pct` (UDF DAX) |
| page / visual | `page:<rapport>/<page>`, `visual:<rapport>/<page>/<visuel>` |
| filter | `filter:<rapport>/report/<n>`, `filter:<rapport>/<page>/<n>`, `filter:<rapport>/<page>/<visuel>/<n>` |
| bookmark | `bookmark:<rapport>/<id>` |

Chaque nœud du modèle porte `attrs.span = {file, start_line, end_line}`. C'est ce qui permettra le nettoyage chirurgical.

### 3.2 Arêtes : `A → B` signifie « A utilise B »

`dax`, `visual_field`, `filter`, `bookmark`, `sort_by`, `hierarchy_level`, `relationship_key`, `rls`, `member_of` (colonne/mesure → sa table), `calc_group`, `variation`, `group_by`, `m_ref`, `userelationship`, `contains` (page → visuel).

### 3.3 Calcul d'usage

L'usage est calculé par **accessibilité (BFS) depuis trois familles de racines**, gardées séparées pour expliquer le *pourquoi* :

1. `report` : visuels, filtres (rapport, page, visuel, drillthrough) et signets ;
2. `rls` : rôles (filtres de lignes et OLS) ;
3. `model` : relations nécessaires, c'est-à-dire actives entre tables vivantes, entre tables pont, ou activées par `USERELATIONSHIP`.

Un objet atteint par aucune famille est **inutilisé**. L'utilisation est transitive : une mesure utilisée seulement par une mesure inutilisée est inutilisée. Pour chaque objet, on garde l'arête qui l'a atteint, ce qui donne `pbicleaner why` :

```
measure:Sales[Margin %] is used by: report
  visual:SalesDemo/overview/table1 --visual_field--> column:Metric Selector[Metric Selector]
  column:Metric Selector[Metric Selector] --member_of--> table:Metric Selector
  table:Metric Selector --dax--> measure:Sales[Margin %]
```

`graph.transitive_dependents(id)` donne l'**ensemble d'impact** d'une suppression : ce sera la base du *dry-run*.

### 3.4 Constats et score

Chaque `Finding` contient : règle, sévérité (`error|warning|info`), catégorie, objet, message, recommandation et **`cleanup_action`** (`delete|hide|review`), qui sera consommée directement par l'étape 3.

Règles v0.1 : `BROKEN_REFERENCE`, `UNRESOLVED_DAX_REFERENCE`, `UNUSED_TABLE/COLUMN/MEASURE/HIERARCHY/RELATIONSHIP/QUERY/FUNCTION`, `QUERY_FEEDS_UNUSED_TABLES`, `AUTO_DATE_TIME`, `BIDIRECTIONAL_RELATIONSHIP`, `MANY_TO_MANY_RELATIONSHIP`, `VISIBLE_FOREIGN_KEY`, `CALCULATED_COLUMN`, `IMPLICIT_MEASURE`, `MEASURE_WITHOUT_FORMAT`, `DAX_IFERROR`, `DAX_UNQUALIFIED_COLUMN`, `DAX_QUALIFIED_MEASURE`, `EMPTY_ROLE`.

Le **score de santé** (sur 100) est transparent : on part de 100 et on retire jusqu'à 40 points pour la part de mesures et colonnes inutilisées, jusqu'à 30 points pour les erreurs (6 chacune), jusqu'à 20 points pour les avertissements hors « inutilisé » (2 chacun) et jusqu'à 10 points pour les infos (0,25 chacune). Note de A (≥ 90) à E (< 40).

---

## 4. Structure des dossiers

```
pbix-cleaner/
├── pyproject.toml              # cœur sans dépendance ; extras: dev, export, ui, live
├── README.md
├── docs/ARCHITECTURE.md        # ce document
├── src/pbicleaner/
│   ├── cli.py, __main__.py     # pbicleaner analyze | why
│   ├── model/
│   │   ├── semantic.py         # SemanticModel, Table, Column, Measure, Relationship, Role… + SourceSpan
│   │   ├── report.py           # Report, Page, Visual, ReportFilter, Bookmark, FieldRef
│   │   └── graph.py            # Node, Edge, DependencyGraph (reachable, dependents, impact)
│   ├── loaders/
│   │   ├── tmdl.py             # parseur TMDL générique (arbre + spans) + interprétation
│   │   ├── bim.py              # model.bim / DataModelSchema (.pbit)
│   │   ├── fieldrefs.py        # extraction des références (PBIR + legacy, alias From)
│   │   ├── report.py           # PBIR, report.json legacy, Report/Layout
│   │   └── project.py          # détection .pbip / dossiers / .pbix / .pbit
│   ├── dax/
│   │   ├── lexer.py            # tokens DAX (chaînes, commentaires, 'T', [x])
│   │   └── references.py       # extraction + résolution contre le modèle
│   ├── analysis/
│   │   ├── builder.py          # modèle + rapports → graphe + diagnostics
│   │   ├── mquery.py           # références Power Query
│   │   ├── usage.py            # accessibilité, tables pont, explication
│   │   ├── rules.py            # constats + score
│   │   ├── analyzer.py         # façade analyze() / AnalysisResult
│   │   ├── weight.py, report_rules.py  # v0.4 : poids du rapport, signets
│   │   ├── pq_audit.py         # v0.4 : audit Power Query
│   │   └── datetables.py       # v0.4 : tables de dates
│   ├── export/                 # HTML interactif, xlsx.py (Excel stdlib), doc.py (documentation HTML/Markdown)
│   ├── cleanup/                # planner.py (cascade/blocage), executor.py (éditions TMDL/M/PBIR), runner.py (sauvegarde, dry-run, validation, rollback), fixes.py (corrections v0.4), journal.py
│   └── web/                    # server.py (http.server stdlib, 127.0.0.1), payload.py, static/index.html (UI)
└── tests/
    ├── make_fixture.py         # génère le PBIP d'exemple (relisible, régénérable)
    ├── fixtures/SalesDemo/     # PBIP TMDL + PBIR réaliste
    ├── fixtures/LegacyDemo.Report/  # report.json legacy sur le même modèle
    ├── make_perf_fixture.py    # génère fixtures/PerfDemo (cas v0.4, PBIR + PerfLegacy.Report)
    └── test_*.py               # 22 tests
```

---

## 5. Nettoyage (implémenté en v0.2 : `src/pbicleaner/cleanup/`)

1. **Sauvegarde** : copie horodatée du dossier PBIP (ou `git stash`/commit si le dossier est un dépôt Git).
2. **Plan (dry-run)** : on sélectionne des `Finding` ayant `cleanup_action=delete|hide`. Pour chaque objet, on calcule `transitive_dependents` et on **refuse** toute suppression dont l'impact touche un objet utilisé. On ajoute les effets de bord : les perspectives, les traductions (cultures), les `sortByColumn`, les niveaux de hiérarchie, les relations et le `ref table` de `model.tmdl`.
3. **Exécution** : on supprime les blocs TMDL par `SourceSpan` (de bas en haut dans chaque fichier), on édite les fichiers PBIR concernés, et on ne resérialise jamais l'ensemble.
4. **Validation** : on relance `analyze()` sur le résultat. On exige **0 nouveau `BROKEN_REFERENCE`**, un TMDL re-parsable et des relations cohérentes, puis on produit un bilan avant / après (compteurs, score, liste des objets supprimés).


## 6. Fichiers .pbix ouverts dans Power BI Desktop (v0.3 : `loaders/live.py`)

Même principe que Measure Killer ou DAX Studio : Power BI Desktop héberge un moteur Analysis Services local (`msmdsrv.exe`) sur un port aléatoire.

1. **Découverte** : requête CIM `Win32_Process` (msmdsrv + processus parent PBIDesktop, ligne de commande → dossier `-s` → `msmdsrv.port.txt` en UTF‑16, chemin du .pbix, titre de fenêtre). Complément sans PowerShell : parcours de `%LOCALAPPDATA%\Microsoft\Power BI Desktop\AnalysisServicesWorkspaces` (et variante Store) + test du port.
2. **Lecture** : script PowerShell (`-EncodedCommand`) qui charge `Microsoft.AnalysisServices.Tabular.dll` depuis le dossier de Power BI Desktop (ou DAX Studio / Tabular Editor / GAC), puis `JsonSerializer.SerializeDatabase` → TMSL → `load_bim_dict(source_format="live")`. Les tailles viennent de `DISCOVER_STORAGE_TABLE_COLUMNS` + `_SEGMENTS` (ADOMD) : dictionnaire + données, hors hiérarchies/relations (approximation). Le rapport vient du `Report/Layout` du .pbix. Résultat mis en cache par port pendant la session (invalidé à chaque analyse et après écriture).
3. **Optimisation** : limitée aux opérations autorisées aux outils externes : supprimer des **mesures** du modèle, **masquer** tables, colonnes, mesures. Dry-run = application des opérations sur une copie du TMSL en mémoire puis ré-analyse et `validate()`. Exécution = copie de sécurité du .pbix (dernière version enregistrée), envoi TOM `SaveChanges()`, relecture et validation. Annulation = fermer Power BI Desktop sans enregistrer.
4. **Mode ConstrainedLanguage** (WDAC/Device Guard), version Microsoft Store, DLL TOM absentes : `Add-Type` est impossible → repli sur `loaders/sqlitedb.py`, qui copie le `metadata.sqlitedb` du dossier de travail (`AnalysisServicesWorkspaces/<ws>/Data/<guid>.<n>.db/`, retrouvé par le port de `msmdsrv.port.txt`) et reconstruit le TMSL à partir des tables du moteur (Table, Column, Measure, Relationship, Partition, Expression, Role…, tables internes H$/R$/U$ exclues). Analyse complète, tailles = dictionnaires seulement, `project.live.read_only = True` : l'optimisation s'arrête avant tout envoi et renvoie vers le .pbip. L'échec CLM est mémorisé pour ne pas relancer PowerShell à chaque analyse. Entrées acceptées : chemin du .pbix (instance retrouvée par chemin ou par nom), ou `localhost:<port>` (+ `--report fichier.pbix`).

## 7. Exports (v0.3 : `export/`)

- **HTML interactif** autonome (`report_template.html` + données JSON intégrées) : synthèse avec jauge et pénalités, inutilisés, objets (recherche, filtres, tri, détail « pourquoi »), tables, constats, visuels par page ; thème clair/sombre ; impression PDF.
- **Excel** écrit avec la bibliothèque standard (`export/xlsx.py`, OOXML minimal) : Synthèse, Inutilisés (action proposée), Objets, Mesures (DAX, dépendances), Constats, Visuels, Dépendances ; en-têtes figés, filtres, mise en couleur.
- CLI : `pbicleaner analyze X --html audit.html --xlsx audit.xlsx` ; UI : menu « Exporter ».


## 8. v0.4 : évolutions issues de l'optimisation du rapport « Perf V2.5 »

Toutes les détections restent en bibliothèque standard et produisent des `Finding` (règle, sévérité, catégorie, message, recommandation, `cleanup_action`). Deux champs s'ajoutent : `details` (données structurées pour l'UI et les exports) et `fix_key = "RÈGLE@objet"` quand `cleanup_action = "fix"` (correction automatique). Fixture : `tests/fixtures/PerfDemo` (+ `PerfLegacy.Report`), générée par `tests/make_perf_fixture.py`, tests dans `tests/test_v04.py`.

### 8.1 Poids du rapport (`analysis/weight.py`, `analysis/report_rules.py`)

- Loaders : `Report.custom_visuals` = `publicCustomVisuals` (PBIR `definition/report.json` ou `report.json` legacy, clé de premier niveau) + paquets de ressources de type visuel personnalisé (`resourcePackages`, privés). `Visual.has_query` = le visuel lie des champs.
- Instances : un visuel est personnalisé si son type est déclaré, ou s'il n'est pas natif et finit par un GUID / un horodatage AppSource. Coût estimé : `KB_PER_INSTANCE = 450` Ko par instance affichée (hôte + bac à sable rechargés dans un iframe, sans cache, mesuré sur Report Server mai 2026).
- `UNUSED_CUSTOM_VISUAL` (id `customvisual:<rapport>/<type>`, hors graphe) : `delete` pour un visuel public (retrait de `publicCustomVisuals`), `review` pour un visuel importé. `CUSTOM_VISUAL_INSTANCES` : instances par page, poids, remplacement natif connu (Advance Card, Chiclet Slicer, …).
- `HEAVY_PAGE` : objets par page classés en visuels avec requête, formes, boutons, images, zones de texte, groupes, autres ; seuil `AnalysisOptions.heavy_page_threshold` (25, `--heavy-page`, champ de l'onglet).
- UI : onglet « Poids du rapport » ; Excel : feuille « Poids du rapport ».

### 8.2 Signets

- `Bookmark.visual_states` : `explorationState.sections.<page>.visualContainers.<visuel>.singleVisual` (type, présence d'un `orderBy`), PBIR et legacy (`config.bookmarks`, `explorationState` objet ou chaîne).
- `BOOKMARK_STALE_VISUAL` (`fix`) : type enregistré ≠ type actuel du visuel de même nom sur la même page. Correction : `visualType` = type actuel, `orderBy` supprimé (`cleanup/fixes.py`).
- `BOOKMARK_STALE_FIELD` : les références non résolues d'un signet, auparavant `BROKEN_REFERENCE`, deviennent ce constat (avertissement, `review`).
- Validation après nettoyage : tout nouveau `BOOKMARK_STALE_*` fait échouer la vérification (donc restauration).

### 8.3 Power Query (`analysis/pq_audit.py`)

S'appuie sur le tokenizer de `mquery.py` (chaînes, commentaires, identifiants Unicode).

- `DUPLICATE_SOURCE_READ` : enregistrements de navigation `{[Schema=…, Item=…]}` / `{[Name=…, Kind="Table"|"View"]}` de chaque table chargée et des requêtes non chargées qu'elle lit ; clé = premier connecteur (paramètres remplacés par leur valeur) + schéma + objet.
- `HARDCODED_CONNECTION` (`fix`) : argument texte d'un connecteur (`Odbc.DataSource`, `Sql.Database(s)`, `OleDb`, `Oracle`, `Web.Contents`, …) égal à la valeur d'un paramètre. Correction : `Param /* pbicleaner AAAA-MM-JJ : "valeur" remplacé par le paramètre Param */`.
- `MERGE_WITH_QUERY` : `Table.NestedJoin` / `FuzzyNestedJoin` dont la 3e expression est une autre table chargée (pas une étape locale).
- `MERGEABLE_TYPE_STEPS` (`fix` optionnel, non coché par défaut) : deux étapes `Table.TransformColumnTypes` d'une ligne chacune, consécutives, sans colonne commune, même culture, la première n'étant lue que par la seconde.
- Les corrections M sont faites **sur place, à nombre de lignes constant** (commentaire à la place de l'étape fusionnée), avant les autres éditions du même passage : les `SourceSpan` restent justes et l'étape « pbicleaner - colonnes supprimées » se place toujours au bon endroit.

### 8.4 Tables de dates (`analysis/datetables.py`)

- Table de dates = `dataCategory: Time`, table calculée `CALENDAR` / `CALENDARAUTO`, ou requête M avec `List.Dates` (tables Date/heure automatique exclues). Plage : `DATE(a,m,j)` du `CALENDAR`, `#date` + nombre de jours de `List.Dates`, « dynamique » sinon.
- `MULTIPLE_DATE_TABLES` (≥ 2 tables ; avertissement si les plages diffèrent) avec une **proposition en aperçu seulement** : calendrier maître masqué (la table DAX la plus riche, bornes élargies au min/max), puis chaque table en `SELECTCOLUMNS(FILTER(maître, plage d'origine), "Col", maître[Col], …)` ; noms de tables et de colonnes gardés, donc relations, mesures et visuels intacts. Rien n'est écrit.

### 8.5 Poids mémoire

- `SemanticModel.cardinality` : `.vpax` (`ColumnCardinality`), `.pbix` hors ligne (`ColumnStorage.Statistics_DistinctStates`).
- `AnalysisOptions.vpax` / `--vpax` / bouton de l'onglet : `loaders/vpax.attach_vpax_sizes` rattache tailles et cardinalités d'un `.vpax` au modèle d'un `.pbip` (colonnes appariées par nom, avertissement pour celles qui manquent).
- Score : si des tailles existent, pénalité « inutilisés » = 40 × moyenne(part en nombre, part en mémoire des colonnes) ; `health` expose `weighted_by_size`, `count_ratio`, `size_ratio`, `unused_size`, `total_size`. Listes d'inutilisés triées par taille ; top 20 des colonnes (`payload.memory`).

### 8.6 Écritures et journal

- `build_plan(result, delete, hide, fix)` : les ids `customvisual:` et les `fix_key` sont planifiés à part (`kind = customvisual` ou `action = fix`), bloqués pour un .pbix ouvert et pour un rapport qui n'est pas un dossier. Toute écriture exige un PBIP TMDL, comme le nettoyage.
- `Executor` applique d'abord ces corrections (`cleanup/fixes.py` : JSON réécrit dans le style du fichier, indenté ou compact), puis les éditions habituelles. `validate()` vérifie en plus : visuels personnalisés retirés, aucun visuel utilisé privé de sa déclaration, constat corrigé disparu.
- `cleanup/journal.py` : chaque optimisation et chaque rangement de dossiers vérifiés ajoutent une entrée (date, changements, sauvegarde, score avant/après) à `_pbicleaner_backups/journal.json`.

### 8.7 Documentation (`export/doc.py`)

`pbicleaner doc X --html … --md …` ou menu Exporter : pages et visuels (champs utilisés), tables et colonnes, mesures (DAX, dossier, format), relations, requêtes Power Query avec leurs commentaires `//` et `/* */`, journal des optimisations.
