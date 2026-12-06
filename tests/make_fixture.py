"""Generate tests/fixtures/SalesDemo (a realistic PBIP project, TMDL + PBIR).

Kept as a script so the fixture is reviewable and regenerable:
    python tests/make_fixture.py
Indentation is written with 4 spaces here and converted to tabs (TMDL standard).
"""
import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).parent / "fixtures" / "SalesDemo"
SM = ROOT / "SalesDemo.SemanticModel"
RP = ROOT / "SalesDemo.Report"


def tabs(text: str) -> str:
    out = []
    for line in text.strip("\n").splitlines():
        m = re.match(r"^( *)", line)
        n = len(m.group(1)) // 4
        out.append("\t" * n + line[n * 4:])
    return "\n".join(out) + "\n"


def w(path: Path, content: str, tmdl: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tabs(content) if tmdl else content, encoding="utf-8")


def wj(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def col(entity, prop):
    return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def meas(entity, prop):
    return {"Measure": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def hlevel(entity, hier, level):
    return {"HierarchyLevel": {"Expression": {"Hierarchy": {
        "Expression": {"SourceRef": {"Entity": entity}}, "Hierarchy": hier}}, "Level": level}}


def proj(field, ref):
    return {"field": field, "queryRef": ref, "nativeQueryRef": ref.split(".")[-1]}


def categorical_filter(name, entity, prop, values):
    return {
        "name": name,
        "field": col(entity, prop),
        "type": "Categorical",
        "filter": {
            "Version": 2,
            "From": [{"Name": "x", "Entity": entity, "Type": 0}],
            "Where": [{"Condition": {"In": {
                "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "x"}}, "Property": prop}}],
                "Values": [[{"Literal": {"Value": f"'{v}'"}}] for v in values]}}}],
        },
    }


def build():
    if ROOT.exists():
        shutil.rmtree(ROOT)

    wj(ROOT / "SalesDemo.pbip", {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json",
        "version": "1.0", "artifacts": [{"report": {"path": "SalesDemo.Report"}}],
        "settings": {"enableAutoRecovery": True}})

    # ------------------------------------------------------------------ model
    wj(SM / "definition.pbism", {"version": "4.0", "settings": {}})
    d = SM / "definition"
    w(d / "database.tmdl", """
database
    compatibilityLevel: 1601
""")
    w(d / "model.tmdl", """
model Model
    culture: en-US
    defaultPowerBIDataSourceVersion: powerBI_V3
    sourceQueryCulture: fr-FR
    dataAccessOptions
        legacyRedirects
        returnErrorValuesAsNull

    annotation PBI_QueryOrder = ["Server","Sales","Product","Customer","Date","Old Staging"]

ref table Sales
ref table Product
ref table Customer
ref table Date
ref table 'Old Targets'
ref table 'Time Intelligence'
ref table 'Metric Selector'

ref culture en-US
""")
    w(d / "expressions.tmdl", """
expression Server = "sql-prod.contoso.local" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]
    lineageTag: 0b6f2c1e-0000-4000-8000-000000000001
    queryGroup: Parameters

expression 'Old Staging' =
        let
            Source = Sql.Database(Server, "staging"),
            Data = Source{[Schema="dbo",Item="old_sales"]}[Data]
        in
            Data
    lineageTag: 0b6f2c1e-0000-4000-8000-000000000002
""")
    w(d / "tables" / "Sales.tmdl", """
/// Fact table – one row per order line
table Sales
    lineageTag: 1d0c3d5e-0000-4000-8000-000000000010

    /// Main KPI
    measure 'Total Sales' = SUM(Sales[Amount])
        formatString: #,0.00
        displayFolder: KPIs
        lineageTag: 1d0c3d5e-0000-4000-8000-000000000011

    measure 'Total Cost' = SUM(Sales[Cost])
        formatString: #,0.00
        displayFolder: KPIs

    measure Margin = [Total Sales] - [Total Cost]
        formatString: #,0.00
        displayFolder: KPIs

    measure 'Margin %' =
            // comment mentioning [Ghost Measure] must be ignored
            VAR _sales = [Total Sales]
            VAR _label = "[Not A Reference]"
            RETURN
                DIVIDE ( [Margin], _sales )
        formatString: 0.0%
        displayFolder: KPIs

    measure 'Sales LY' = CALCULATE([Total Sales], SAMEPERIODLASTYEAR('Date'[Date]))
        formatString: #,0.00

    measure 'Sales by Ship Date' = ```
            CALCULATE (
                [Total Sales],
                USERELATIONSHIP ( Sales[ShipDate], 'Date'[Date] )
            )
            ```
        formatString: #,0.00

    measure 'Helper Base' = SUM(Sales[Quantity])

    measure 'Old KPI' = IFERROR([Helper Base] * 2 / Sales[UnitPrice], 0)

    measure 'Avg Price Legacy' = AVERAGEX(Sales, [UnitPrice])

    column OrderID
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: OrderID

    column OrderDate
        dataType: dateTime
        formatString: Long Date
        summarizeBy: none
        sourceColumn: OrderDate

    column ShipDate
        dataType: dateTime
        summarizeBy: none
        sourceColumn: ShipDate

    column DueDate
        dataType: dateTime
        summarizeBy: none
        sourceColumn: DueDate

    column ProductKey
        dataType: int64
        summarizeBy: none
        sourceColumn: ProductKey

    column CustomerKey
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: CustomerKey

    column Quantity
        dataType: int64
        summarizeBy: sum
        sourceColumn: Quantity

    column UnitPrice
        dataType: decimal
        summarizeBy: sum
        sourceColumn: UnitPrice

    column Amount
        dataType: decimal
        isHidden
        summarizeBy: sum
        sourceColumn: Amount

    column Cost
        dataType: decimal
        isHidden
        summarizeBy: sum
        sourceColumn: Cost

    column 'Line Margin' = Sales[Amount] - Sales[Cost]
        dataType: decimal
        summarizeBy: sum

    column LegacyFlag
        dataType: string
        summarizeBy: none
        sourceColumn: LegacyFlag

    partition Sales = m
        mode: import
        source =
                let
                    Source = Sql.Database(Server, "dwh"),
                    Sales = Source{[Schema="dbo",Item="fact_sales"]}[Data]
                in
                    Sales

    annotation PBI_ResultType = Table
""")
    w(d / "tables" / "Product.tmdl", """
table Product
    lineageTag: 2d0c3d5e-0000-4000-8000-000000000020

    column ProductKey
        dataType: int64
        isHidden
        isKey
        summarizeBy: none
        sourceColumn: ProductKey

    column 'Product Name'
        dataType: string
        summarizeBy: none
        sourceColumn: Product Name
        sortByColumn: 'Product Sort'

    column 'Product Sort'
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: Product Sort

    column Category
        dataType: string
        summarizeBy: none
        sourceColumn: Category

    column Subcategory
        dataType: string
        summarizeBy: none
        sourceColumn: Subcategory

    column Color
        dataType: string
        summarizeBy: none
        sourceColumn: Color

    hierarchy 'Product Hierarchy'
        lineageTag: 2d0c3d5e-0000-4000-8000-000000000029

        level Category
            column: Category

        level Subcategory
            column: Subcategory

    partition Product = m
        mode: import
        source = Sql.Database(Server, "dwh"){[Schema="dbo",Item="dim_product"]}[Data]
""")
    w(d / "tables" / "Customer.tmdl", """
table Customer

    column CustomerKey
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: CustomerKey

    column 'Customer Name'
        dataType: string
        summarizeBy: none
        sourceColumn: Customer Name

    column Region
        dataType: string
        summarizeBy: none
        sourceColumn: Region

    column Segment
        dataType: string
        summarizeBy: none
        sourceColumn: Segment

    partition Customer = m
        mode: import
        source = Sql.Database(Server, "dwh"){[Schema="dbo",Item="dim_customer"]}[Data]
""")
    w(d / "tables" / "Date.tmdl", """
table Date
    dataCategory: Time

    column Date
        dataType: dateTime
        isKey
        summarizeBy: none
        sourceColumn: Date

    column Year
        dataType: int64
        summarizeBy: none
        sourceColumn: Year

    column 'Month Name'
        dataType: string
        summarizeBy: none
        sourceColumn: Month Name
        sortByColumn: 'Month Number'

    column 'Month Number'
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: Month Number

    column 'Fiscal Week'
        dataType: int64
        summarizeBy: none
        sourceColumn: Fiscal Week

    partition Date = m
        mode: import
        source = Sql.Database(Server, "dwh"){[Schema="dbo",Item="dim_date"]}[Data]
""")
    w(d / "tables" / "Old Targets.tmdl", """
table 'Old Targets'

    measure 'Target Total' = SUM('Old Targets'[Target])

    column Target
        dataType: decimal
        sourceColumn: Target

    partition 'Old Targets' = m
        mode: import
        source = #"Old Staging"
""")
    w(d / "tables" / "Time Intelligence.tmdl", """
table 'Time Intelligence'

    calculationGroup
        precedence: 1

        calculationItem Current = SELECTEDMEASURE()

        calculationItem PY = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date]))

        calculationItem YTD =
                CALCULATE (
                    SELECTEDMEASURE (),
                    DATESYTD ( 'Date'[Date] )
                )
            formatStringDefinition = "#,0"

    column 'Time Calculation'
        dataType: string
        summarizeBy: none
        sourceColumn: Name
        sortByColumn: Ordinal

    column Ordinal
        dataType: int64
        isHidden
        summarizeBy: none
        sourceColumn: Ordinal
""")
    w(d / "tables" / "Metric Selector.tmdl", """
table 'Metric Selector'

    column 'Metric Selector'
        dataType: string
        summarizeBy: none
        sourceColumn: [Value1]
        sortByColumn: 'Metric Selector Order'

        relatedColumnDetails
            groupByColumn: 'Metric Selector Fields'

        extendedProperty ParameterMetadata =
                {
                  "version": 3,
                  "kind": 2
                }

    column 'Metric Selector Fields'
        dataType: string
        isHidden
        summarizeBy: none
        sourceColumn: [Value2]

    column 'Metric Selector Order'
        dataType: int64
        isHidden
        summarizeBy: sum
        sourceColumn: [Value3]

    partition 'Metric Selector' = calculated
        mode: import
        source =
                {
                    ("Total Sales", NAMEOF('Sales'[Total Sales]), 0),
                    ("Margin %", NAMEOF('Sales'[Margin %]), 1)
                }
""")
    w(d / "relationships.tmdl", """
relationship a1b2c3d4-0000-4000-8000-000000000001
    fromColumn: Sales.ProductKey
    toColumn: Product.ProductKey

relationship a1b2c3d4-0000-4000-8000-000000000002
    crossFilteringBehavior: bothDirections
    fromColumn: Sales.CustomerKey
    toColumn: Customer.CustomerKey

relationship a1b2c3d4-0000-4000-8000-000000000003
    fromColumn: Sales.OrderDate
    toColumn: Date.Date

relationship a1b2c3d4-0000-4000-8000-000000000004
    isActive: false
    fromColumn: Sales.ShipDate
    toColumn: Date.Date

relationship a1b2c3d4-0000-4000-8000-000000000005
    isActive: false
    fromColumn: Sales.DueDate
    toColumn: Date.Date
""")
    w(d / "roles" / "Regional Manager.tmdl", """
role 'Regional Manager'
    modelPermission: read

    tablePermission Customer = [Region] = "West"
""")
    w(d / "perspectives" / "Sales View.tmdl", """
perspective 'Sales View'

    perspectiveTable Sales
        perspectiveMeasure 'Total Sales'
        perspectiveColumn OrderDate

    perspectiveTable Product
        perspectiveColumn Category
        perspectiveColumn Color
""")
    w(d / "cultures" / "en-US.tmdl", """
cultureInfo en-US

    linguisticMetadata =
            {
              "Version": "1.0.0",
              "Language": "en-US"
            }
        contentType: json

    translations
        model Model
            table 'Old Targets'
                caption: Former targets
            table Sales
                measure 'Old KPI'
                    caption: Former KPI
                measure 'Total Sales'
                    caption: Sales amount
""")

    # ----------------------------------------------------------------- report
    wj(RP / "definition.pbir", {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
        "version": "4.0", "datasetReference": {"byPath": {"path": "../SalesDemo.SemanticModel"}}})
    rd = RP / "definition"
    wj(rd / "version.json", {"version": "2.0.0"})
    wj(rd / "report.json", {
        "themeCollection": {"baseTheme": {"name": "CY24SU10"}},
        "filterConfig": {"filters": [categorical_filter("rf1", "Date", "Year", [2023, 2024])]},
    })
    wj(rd / "pages" / "pages.json", {"pageOrder": ["overview", "details"], "activePageName": "overview"})

    wj(rd / "pages" / "overview" / "page.json", {
        "name": "overview", "displayName": "Overview", "displayOption": "FitToPage",
        "filterConfig": {"filters": [categorical_filter("pf1", "Product", "Category", ["Bikes"])]},
    })
    v = rd / "pages" / "overview" / "visuals"
    wj(v / "card1" / "visual.json", {
        "name": "card1", "position": {"x": 0, "y": 0, "width": 200, "height": 100},
        "visual": {"visualType": "card", "query": {"queryState": {"Values": {"projections": [
            proj(meas("Sales", "Total Sales"), "Sales.Total Sales")]}}}}})
    wj(v / "chart1" / "visual.json", {
        "name": "chart1", "position": {"x": 0, "y": 120, "width": 400, "height": 300},
        "visual": {
            "visualType": "clusteredBarChart",
            "query": {
                "queryState": {
                    "Category": {"projections": [
                        proj(hlevel("Product", "Product Hierarchy", "Category"), "Product.Product Hierarchy.Category")]},
                    "Y": {"projections": [proj(meas("Sales", "Margin"), "Sales.Margin")]},
                },
                "sortDefinition": {"sort": [{"field": meas("Sales", "Margin"), "direction": "Descending"}]},
            },
            "objects": {"dataPoint": [{"properties": {"fill": {"solid": {"color": {"expr": {
                "FillRule": {"Input": {"Aggregation": {"Expression": col("Sales", "Line Margin"), "Function": 0}},
                             "FillRule": {"linearGradient2": {}}}}}}}}}]},
            "visualContainerObjects": {"title": [{"properties": {"text": {"expr": {"Literal": {"Value": "'Margin by category'"}}}}}]},
        }})
    wj(v / "slicer1" / "visual.json", {
        "name": "slicer1", "position": {"x": 420, "y": 0, "width": 200, "height": 100},
        "visual": {"visualType": "slicer", "query": {"queryState": {"Values": {"projections": [
            proj(col("Time Intelligence", "Time Calculation"), "Time Intelligence.Time Calculation")]}}}}})
    wj(v / "table1" / "visual.json", {
        "name": "table1", "position": {"x": 420, "y": 120, "width": 400, "height": 300},
        "visual": {"visualType": "tableEx", "query": {"queryState": {"Values": {"projections": [
            proj(col("Product", "Product Name"), "Product.Product Name"),
            proj(col("Metric Selector", "Metric Selector"), "Metric Selector.Metric Selector")]}}}}})
    wj(v / "line1" / "visual.json", {
        "name": "line1", "position": {"x": 0, "y": 440, "width": 800, "height": 300},
        "visual": {"visualType": "lineChart", "query": {"queryState": {
            "Category": {"projections": [proj(col("Date", "Year"), "Date.Year"),
                                         proj(col("Date", "Month Name"), "Date.Month Name")]},
            "Y": {"projections": [proj(meas("Sales", "Sales LY"), "Sales.Sales LY"),
                                  proj(meas("Sales", "Sales by Ship Date"), "Sales.Sales by Ship Date")]}}}},
        "filterConfig": {"filters": [categorical_filter("vf1", "Date", "Year", [2024])]}})
    wj(v / "group1" / "visual.json", {
        "name": "group1", "position": {"x": 0, "y": 0, "width": 10, "height": 10},
        "visualGroup": {"displayName": "Header", "groupMode": "ScaleMode"}})

    wj(rd / "pages" / "details" / "page.json", {
        "name": "details", "displayName": "Details", "displayOption": "FitToPage",
        "visibility": "HiddenInViewMode"})
    v = rd / "pages" / "details" / "visuals"
    wj(v / "card2" / "visual.json", {
        "name": "card2", "position": {"x": 0, "y": 0, "width": 200, "height": 100},
        "visual": {"visualType": "card", "query": {"queryState": {"Values": {"projections": [
            proj(meas("Sales", "Report Only Measure"), "Sales.Report Only Measure")]}}}}})
    wj(v / "broken1" / "visual.json", {
        "name": "broken1", "position": {"x": 0, "y": 120, "width": 200, "height": 100},
        "visual": {"visualType": "card", "query": {"queryState": {"Values": {"projections": [
            proj(meas("Sales", "Deleted Measure"), "Sales.Deleted Measure")]}}}}})

    wj(rd / "bookmarks" / "bookmarks.json", {"items": [{"name": "grp1", "displayName": "Focus", "children": ["bm1"]}]})
    wj(rd / "bookmarks" / "bm1.bookmark.json", {
        "name": "bm1", "displayName": "Top customers",
        "explorationState": {
            "version": "1.3", "activeSection": "overview",
            "sections": {"overview": {"visualContainers": {"table1": {"filters": {"byExpr": [
                categorical_filter("bf1", "Customer", "Customer Name", ["Contoso"])]}}}}},
        },
        "options": {"targetVisualNames": ["table1"]},
    })
    wj(rd / "reportExtensions.json", {"name": "extension", "entities": [{"name": "Sales", "measures": [
        {"name": "Report Only Measure", "dataType": "Double", "expression": "[Total Sales] * 1.1"}]}]})


def build_legacy():
    """Legacy single-file report.json (stringified JSON blobs) on the same model."""
    root = ROOT.parent / "LegacyDemo.Report"
    if root.exists():
        shutil.rmtree(root)
    wj(root / "definition.pbir", {"version": "1.0", "datasetReference": {
        "byPath": {"path": "../SalesDemo/SalesDemo.SemanticModel"}}})
    visual_config = {
        "name": "v1",
        "singleVisual": {
            "visualType": "barChart",
            "projections": {"Category": [{"queryRef": "p.Color"}], "Y": [{"queryRef": "Sales.Old KPI"}]},
            "prototypeQuery": {
                "Version": 2,
                "From": [{"Name": "p", "Entity": "Product", "Type": 0},
                         {"Name": "s", "Entity": "Sales", "Type": 0}],
                "Select": [
                    {"Column": {"Expression": {"SourceRef": {"Source": "p"}}, "Property": "Color"}, "Name": "Product.Color"},
                    {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Old KPI"}, "Name": "Sales.Old KPI"},
                ],
            },
        },
    }
    bookmark_cfg = {"bookmarks": [{"displayName": "Group", "name": "g1", "children": [
        {"name": "b1", "displayName": "By segment", "explorationState": {
            "activeSection": "s1",
            "filters": {"byExpr": [{"expression": {"Column": {"Expression": {"SourceRef": {"Entity": "Customer"}},
                                                               "Property": "Segment"}}}]}}}]}]}
    report = {
        "config": json.dumps(bookmark_cfg),
        "filters": json.dumps([{"name": "f1", "expression": col("Date", "Fiscal Week"), "type": "Advanced"}]),
        "sections": [{
            "name": "s1", "displayName": "Legacy page", "ordinal": 0,
            "filters": "[]", "config": "{}",
            "visualContainers": [{"x": 0, "y": 0, "z": 0, "width": 100, "height": 100,
                                  "config": json.dumps(visual_config), "filters": "[]"}],
        }],
    }
    wj(root / "report.json", report)


# ---------------------------------------------------------------- Power Query
PQ = Path(__file__).parent / "fixtures" / "PowerQueryDemo" / "PowerQueryDemo.SemanticModel"


def _pq_table(name: str, columns: list[str], m: str) -> str:
    q = f"'{name}'" if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else name
    out = [f"table {q}", ""]
    for c in columns:
        cq = f"'{c}'" if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c) else c
        out += [f"    column {cq}", "        dataType: string", f"        sourceColumn: {c}", ""]
    out += [f"    partition {q} = m", "        mode: import", "        source ="]
    out += ["                " + line for line in m.strip("\n").splitlines()]
    return "\n".join(out) + "\n"


# Real-world Power Query shapes (model only, no report): every table below is
# read by another query in a different way, except the "control" ones
# (Archive, Calendrier) that are only named in a comment, a string or a
# step of the same name - those must stay "inutilisée".
PQ_TABLES = {
    # das2 V9: Annexe1 read in a nested let of an added column (Annexe1 = Annexe1)
    "FACTURES_IMPUTATIONS": (["Facture", "Voie", "Nature"], """
let
    Source = Sql.Database(Serveur, "DATAMART"),
    Factures = Source{[Schema="dbo",Item="FACTURES_IMPUTATIONS"]}[Data],
    #"Nature ajoutée" = Table.AddColumn(Factures, "Nature", each
        let
            Annexe1 = Annexe1,
            Natures = List.Transform(Table.ToRecords(Annexe1), each _[Nature de voie]),
            Trouvée = List.First(List.Select(Natures, (n) => Text.Contains([Voie], n)), null)
        in
            Trouvée, type text)
in
    #"Nature ajoutée"
"""),
    "Annexe1": (["Nature de voie", "Code voie"], """
let
    Source = Excel.Workbook(File.Contents(CheminFichiers & "Annexe1.xlsx"), null, true),
    Feuille = Source{[Item="Annexe1",Kind="Sheet"]}[Data]
in
    Feuille
"""),
    # Unicode identifier without #"..." + nested join on a key, one column expanded
    "Région": (["Code région", "Libellé région", "Commentaire"], """
let
    Source = Excel.Workbook(File.Contents(CheminFichiers & "Regions.xlsx"), null, true),
    Feuille = Source{[Item="Regions",Kind="Sheet"]}[Data]
in
    Feuille
"""),
    "Clients": (["Client", "Code région", "Libellé région", "Actif"], """
let
    Source = Excel.Workbook(File.Contents(CheminFichiers & "Clients.xlsx"), null, true),
    Brut = Source{[Item="Clients",Kind="Sheet"]}[Data],
    Nettoyé = fnNettoyer(Brut),
    Fusion = Table.NestedJoin(Nettoyé, {"Code région"}, Région, {"Code région"}, "R", JoinKind.LeftOuter),
    Développé = Table.ExpandTableColumn(Fusion, "R", {"Libellé région"}, {"Libellé région"})
in
    Développé
"""),
    # append of two loaded queries (#"..." names)
    "Ventes 2023": (["Date", "Montant", "Canal"], """
let
    Source = Csv.Document(File.Contents(CheminFichiers & "ventes2023.csv"))
in
    Source
"""),
    "Ventes 2024": (["Date", "Montant", "Canal"], """
let
    Source = Csv.Document(File.Contents(CheminFichiers & "ventes2024.csv"))
in
    Source
"""),
    "Ventes": (["Date", "Montant", "Canal"], """
let
    Source = Table.Combine({#"Ventes 2023", #"Ventes 2024"})
in
    Source
"""),
    "Commandes": (["Commande", "CodePays", "Pays", "TVA", "Client"], """
let
    // Archive : ancienne source, plus utilisée (AncienServeur)
    Source = Sql.Database(Serveur, "DATAMART"){[Schema="dbo",Item="Commandes"]}[Data],
    Calendrier = List.Dates(#date(2024, 1, 1), 366, #duration(1, 0, 0, 0)),
    Note = "Archive",
    Seuil = Paramètres[Valeur]{0},
    Filtrées = Table.SelectRows(Source, each [Montant] >= Seuil),
    AvecPays = Table.Join(Filtrées, "CodePays", Pays, "Code"),
    AvecTVA = Table.AddColumn(AvecPays, "TVA", each Taux{[Code=[CodePays]]}[Taux]),
    Taux2 = (r) => let Pays = Pays in Table.RowCount(Pays),
    Actifs = Table.NestedJoin(AvecTVA, {"Client"}, #"Clients actifs", {"Client"}, "A", JoinKind.Inner),
    Fin = Table.RemoveColumns(Actifs, {"A"})
in
    Fin
"""),
    "Pays": (["Code", "Nom", "Continent"], """
let
    Source = #table({"Code", "Nom", "Continent"}, {{"FR", "France", "Europe"}})
in
    Source
"""),
    "Taux": (["Code", "Taux", "Ancien taux"], """
let
    Source = #table({"Code", "Taux", "Ancien taux"}, {{"FR", 0.2, 0.196}})
in
    Source
"""),
    "Paramètres": (["Valeur", "Description"], """
let
    Source = #table({"Valeur", "Description"}, {{100, "Seuil"}})
in
    Source
"""),
    # read by name at run time
    "Taux TVA": (["Taux"], """
let
    Source = #table({"Taux"}, {{0.2}})
in
    Source
"""),
    "Dynamique": (["Taux"], """
let
    Source = Record.Field(#shared, "Taux TVA")
in
    Source
"""),
    # controls: never really read
    "Archive": (["Ligne"], """
let
    Source = #table({"Ligne"}, {{1}})
in
    Source
"""),
    "Calendrier": (["Date"], """
let
    Source = #table({"Date"}, {{#date(2024, 1, 1)}})
in
    Source
"""),
}

PQ_EXPRESSIONS = """
expression Serveur = "sql-prod.contoso.local" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]

expression CheminFichiers = "C:\\Data\\" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]

expression AncienServeur = "sql-old" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]

expression fnNettoyer =
        (t as table) as table =>
        let
            Typée = Table.TransformColumnTypes(t, {{"Client", type text}}),
            Sans = Table.SelectRows(Typée, each [Client] <> null)
        in
            Sans

expression fnObsolete =
        (t as table) => Table.FirstN(t, 10)

expression 'Clients actifs' =
        let
            Source = Clients,
            Actifs = Table.SelectRows(Source, each [Actif] = "Oui")
        in
            Actifs
"""


def build_powerquery():
    root = PQ.parent
    if root.exists():
        shutil.rmtree(root)
    wj(PQ / "definition.pbism", {"version": "4.0", "settings": {}})
    d = PQ / "definition"
    w(d / "database.tmdl", "database\n    compatibilityLevel: 1601\n")
    refs = "\n".join(f"ref table '{n}'" for n in PQ_TABLES)
    w(d / "model.tmdl", f"model Model\n    culture: fr-FR\n\n{refs}\n")
    w(d / "expressions.tmdl", PQ_EXPRESSIONS)
    for name, (columns, m) in PQ_TABLES.items():
        w(d / "tables" / f"{name}.tmdl", _pq_table(name, columns, m))


if __name__ == "__main__":
    build()
    build_legacy()
    build_powerquery()
    print(f"fixture written to {ROOT}")
