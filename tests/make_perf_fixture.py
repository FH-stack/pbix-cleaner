"""Generate tests/fixtures/PerfDemo: the v0.4 cases met while optimising a real report.

    python tests/make_perf_fixture.py

* report weight: Advance Card x4 and Chiclet Slicer x1 (custom visuals), one
  custom visual declared but unused, a page with many objects (shapes, text
  boxes, images, buttons, cards, a group);
* bookmarks: one recorded an Advance Card where there is now a native card
  (visualType + orderBy stale), one references a column that no longer exists;
* Power Query: demap_commandes read by 3 loaded queries, gafi_compta by 2
  (one hard-coded, one with the parameter), hard-coded DSN equal to a
  parameter, 2 merges with other loaded queries, two consecutive
  TransformColumnTypes steps;
* date tables: 2 DAX calendars (2011, 2017) and 1 Power Query calendar (2020);
* PerfLegacy.Report: same model, legacy report.json (custom visuals + stale bookmark).
"""
import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).parent / "fixtures" / "PerfDemo"
SM = ROOT / "PerfDemo.SemanticModel"
RP = ROOT / "PerfDemo.Report"
LEGACY = ROOT / "PerfLegacy.Report"

ADVANCE = "AdvanceCardE03760C5AB684758B56AA29F9E6C257B"
CHICLET = "ChicletSlicer1448559807354"
WORDCLOUD = "WordCloud1447959067750"


def tabs(text: str) -> str:
    out = []
    for line in text.strip("\n").splitlines():
        n = len(re.match(r"^( *)", line).group(1)) // 4
        out.append("\t" * n + line[n * 4:])
    return "\n".join(out) + "\n"


def w(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tabs(content), encoding="utf-8")


def wj(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def col(entity, prop):
    return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def meas(entity, prop):
    return {"Measure": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def proj(field, ref):
    return {"field": field, "queryRef": ref, "nativeQueryRef": ref.split(".")[-1]}


def visual(name, vtype, fields=(), x=0, parent=None):
    v = {"name": name, "position": {"x": x, "y": 0, "width": 100, "height": 80}, "visual": {"visualType": vtype}}
    if fields:
        v["visual"]["query"] = {"queryState": {"Values": {"projections": [proj(f, r) for f, r in fields]}}}
    if parent:
        v["parentGroupName"] = parent
    return v


MONTANT = (meas("Commandes", "Montant total"), "Commandes.Montant total")
NB = (meas("Commandes", "Nb commandes"), "Commandes.Nb commandes")
MARCHE = (col("Marchés", "Libellé"), "Marchés.Libellé")


def model() -> None:
    w(SM / "definition.pbism", "{\"version\": \"4.0\"}")
    w(SM / "definition" / "database.tmdl", "database PerfDemo\n    compatibilityLevel: 1600")
    w(SM / "definition" / "model.tmdl", """
model Model
    culture: fr-FR

ref table Commandes
ref table 'Commandes détail'
ref table 'Synthèse marchés'
ref table Marchés
ref table Compta
ref table 'Compta budget'
ref table Calendrier
ref table 'Calendrier 2017'
ref table 'Dates PQ'
""")
    w(SM / "definition" / "expressions.tmdl", """
expression DSN = "dsn=GAFI_PROD" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]
    lineageTag: 00000000-0000-4000-8000-0000000000d1
    queryGroup: Paramètres

expression Serveur = "srv-sql01" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]
    lineageTag: 00000000-0000-4000-8000-0000000000d2
    queryGroup: Paramètres
""")
    t = SM / "definition" / "tables"
    w(t / "Commandes.tmdl", """
table Commandes

    measure 'Montant total' = SUM(Commandes[Montant])
        formatString: #,0

    measure 'Nb commandes' = COUNTROWS(Commandes)
        formatString: 0

    column Id
        dataType: int64
        sourceColumn: Id

    column Montant
        dataType: decimal
        sourceColumn: Montant

    column Date
        dataType: dateTime
        sourceColumn: Date

    column Marché
        dataType: string
        sourceColumn: Marché

    partition Commandes = m
        mode: import
        source =
                let
                    Source = Odbc.DataSource("dsn=GAFI_PROD", [HierarchicalNavigation=true]),
                    Data = Source{[Schema="dbo",Item="demap_commandes"]}[Data],
                    #"Type modifié" = Table.TransformColumnTypes(Data,{{"Id", Int64.Type}, {"Montant", type number}}),
                    #"Type modifié1" = Table.TransformColumnTypes(#"Type modifié",{{"Date", type date}, {"Marché", type text}})
                in
                    #"Type modifié1"
""")
    w(t / "Commandes détail.tmdl", """
table 'Commandes détail'

    column Id
        dataType: int64
        sourceColumn: Id

    column Ligne
        dataType: int64
        sourceColumn: Ligne

    partition 'Commandes détail' = m
        mode: import
        source =
                let
                    Source = Odbc.DataSource(DSN, [HierarchicalNavigation=true]),
                    Lignes = Source{[Schema="dbo",Item="demap_commandes"]}[Data],
                    AvecCommande = Table.NestedJoin(Lignes, {"Id"}, Commandes, {"Id"}, "C", JoinKind.Inner),
                    AvecMarché = Table.NestedJoin(AvecCommande, {"Marché"}, Marchés, {"Code"}, "M", JoinKind.LeftOuter),
                    Fin = Table.SelectColumns(AvecMarché, {"Id", "Ligne"})
                in
                    Fin
""")
    w(t / "Synthèse marchés.tmdl", """
table 'Synthèse marchés'

    column Marché
        dataType: string
        sourceColumn: Marché

    partition 'Synthèse marchés' = m
        mode: import
        source =
                let
                    Source = Odbc.DataSource(DSN, [HierarchicalNavigation=true]),
                    Cmd = Source{[Schema="dbo",Item="demap_commandes"]}[Data],
                    Groupé = Table.Group(Cmd, {"Marché"}, {{"Nb", each Table.RowCount(_), Int64.Type}})
                in
                    Groupé
""")
    w(t / "Marchés.tmdl", """
table Marchés

    column Code
        dataType: string
        sourceColumn: Code

    column Libellé
        dataType: string
        sourceColumn: Libellé

    partition Marchés = m
        mode: import
        source =
                let
                    Source = Odbc.DataSource(DSN, [HierarchicalNavigation=true]),
                    Data = Source{[Schema="dbo",Item="dma_marches"]}[Data]
                in
                    Data
""")
    w(t / "Compta.tmdl", """
table Compta

    column Compte
        dataType: string
        sourceColumn: Compte

    partition Compta = m
        mode: import
        source = Sql.Database("srv-sql01", "gafi"){[Name="gafi_compta",Kind="Table"]}[Data]
""")
    w(t / "Compta budget.tmdl", """
table 'Compta budget'

    column Compte
        dataType: string
        sourceColumn: Compte

    partition 'Compta budget' = m
        mode: import
        source =
                let
                    Source = Sql.Database(Serveur, "gafi"),
                    Compta = Source{[Name="gafi_compta",Kind="Table"]}[Data]
                in
                    Compta
""")
    w(t / "Calendrier.tmdl", """
table Calendrier
    dataCategory: Time

    column Date
        dataType: dateTime
        isKey
        sourceColumn: [Date]

    column Année
        dataType: int64
        sourceColumn: [Année]

    partition Calendrier = calculated
        mode: import
        source = ADDCOLUMNS(CALENDAR(DATE(2011, 1, 1), DATE(2026, 12, 31)), "Année", YEAR([Date]))
""")
    w(t / "Calendrier 2017.tmdl", """
table 'Calendrier 2017'

    column Date
        dataType: dateTime
        sourceColumn: [Date]

    column Année
        dataType: int64
        sourceColumn: [Année]

    partition 'Calendrier 2017' = calculated
        mode: import
        source = ADDCOLUMNS(CALENDAR(DATE(2017, 1, 1), DATE(2026, 12, 31)), "Année", YEAR([Date]))
""")
    w(t / "Dates PQ.tmdl", """
table 'Dates PQ'

    column Jour
        dataType: dateTime
        sourceColumn: Jour

    partition 'Dates PQ' = m
        mode: import
        source =
                let
                    Source = List.Dates(#date(2020, 1, 1), 366, #duration(1, 0, 0, 0)),
                    Table = Table.FromList(Source, Splitter.SplitByNothing(), {"Jour"})
                in
                    Table
""")
    w(SM / "definition" / "relationships.tmdl", """
relationship r_cmd_date
    fromColumn: Commandes.Date
    toColumn: Calendrier.Date

relationship r_cmd_marche
    fromColumn: Commandes.Marché
    toColumn: Marchés.Code

relationship r_detail_cmd
    fromColumn: 'Commandes détail'.Id
    toColumn: Commandes.Id
""")


def report() -> None:
    d = RP / "definition"
    wj(RP / "definition.pbir", {"version": "4.0", "datasetReference": {"byPath": {"path": "../PerfDemo.SemanticModel"}}})
    wj(d / "version.json", {"version": "2.0.0"})
    wj(d / "report.json", {"themeCollection": {"baseTheme": {"name": "CY24SU10"}},
                           "publicCustomVisuals": [ADVANCE, CHICLET, WORDCLOUD]})
    wj(d / "pages" / "pages.json", {"pageOrder": ["synthese", "detail"]})
    # page 1: heavy (27 objects)
    p = d / "pages" / "synthese"
    wj(p / "page.json", {"name": "synthese", "displayName": "Synthèse"})
    vis = [visual(f"adv{i}", ADVANCE, [MONTANT], x=i) for i in range(1, 4)]
    vis.append(visual("chiclet1", CHICLET, [MARCHE]))
    vis += [visual(f"card{i}", "card", [NB]) for i in range(1, 5)]
    vis.append(visual("table1", "tableEx", [MARCHE, MONTANT]))
    vis += [visual(f"shape{i}", "shape") for i in range(1, 11)]
    vis += [visual(f"text{i}", "textbox") for i in range(1, 4)]
    vis += [visual(f"img{i}", "image") for i in range(1, 3)]
    vis.append(visual("btn1", "actionButton"))
    grp = {"name": "grp1", "position": {"x": 0, "y": 0, "width": 300, "height": 100}, "visualGroup": {"displayName": "Bandeau"}}
    for v in vis:
        wj(p / "visuals" / v["name"] / "visual.json", v)
    wj(p / "visuals" / "grp1" / "visual.json", grp)
    # page 2: Advance Card replaced by a native card (kpi1), one Advance Card left
    p = d / "pages" / "detail"
    wj(p / "page.json", {"name": "detail", "displayName": "Détail"})
    for v in (visual("kpi1", "card", [MONTANT]), visual("adv9", ADVANCE, [NB]), visual("t2", "tableEx", [MARCHE, NB])):
        wj(p / "visuals" / v["name"] / "visual.json", v)
    b = d / "bookmarks"
    wj(b / "bookmarks.json", {"items": [{"name": "bm_detail"}, {"name": "bm_old"}]})
    wj(b / "bm_detail.bookmark.json", {
        "name": "bm_detail", "displayName": "Vue détail",
        "explorationState": {"version": "1.3", "activeSection": "detail", "sections": {"detail": {"visualContainers": {
            "kpi1": {"singleVisual": {"visualType": ADVANCE, "objects": {},
                                       "orderBy": [{"Direction": 2, "Expression": meas("Commandes", "Montant total")}]}},
            "t2": {"singleVisual": {"visualType": "tableEx"}}}}}},
        "options": {"targetVisualNames": ["kpi1", "t2"]}})
    wj(b / "bm_old.bookmark.json", {
        "name": "bm_old", "displayName": "Ancien filtre",
        "explorationState": {"version": "1.3", "activeSection": "synthese", "sections": {"synthese": {
            "filters": {"byExpr": [{"name": "f1", "type": "Categorical", "field": col("Commandes", "Ancienne colonne")}]}}}}})


def legacy() -> None:
    wj(LEGACY / "definition.pbir", {"version": "1.0", "datasetReference": {"byPath": {"path": "../PerfDemo.SemanticModel"}}})

    def vc(name, vtype, refs=()):
        sv = {"visualType": vtype}
        if refs:
            sv["projections"] = {"Values": [{"queryRef": r} for r in refs]}
            sv["prototypeQuery"] = {"Version": 2, "From": [{"Name": "c", "Entity": "Commandes", "Type": 0}],
                                    "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "c"}},
                                                            "Property": "Montant total"}, "Name": r} for r in refs]}
        return {"x": 0, "y": 0, "width": 100, "height": 80, "config": json.dumps({"name": name, "singleVisual": sv})}

    bm_cfg = {"bookmarks": [{"name": "lbm1", "displayName": "Signet legacy", "explorationState": {
        "version": "1.3", "activeSection": "s1", "sections": {"s1": {"visualContainers": {
            "lkpi": {"singleVisual": {"visualType": ADVANCE, "orderBy": [{"Direction": 2}]}}}}}}}]}
    data = {
        "config": json.dumps(bm_cfg),
        "publicCustomVisuals": [ADVANCE, WORDCLOUD],
        "sections": [{"name": "s1", "displayName": "Page legacy", "ordinal": 0, "config": "{}", "filters": "[]",
                      "visualContainers": [vc("lkpi", "card", ["Commandes.Montant total"]),
                                           vc("ladv", ADVANCE, ["Commandes.Montant total"])]}],
    }
    LEGACY.mkdir(parents=True, exist_ok=True)
    (LEGACY / "report.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    model()
    report()
    legacy()
    wj(ROOT / "PerfDemo.pbip", {"version": "1.0", "artifacts": [{"report": {"path": "PerfDemo.Report"}}]})


if __name__ == "__main__":
    build()
    print(f"written {ROOT}")
