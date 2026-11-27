from pbicleaner.loaders.tmdl import load_tmdl_folder, parse_name, parse_tmdl, split_qualified

SAMPLE = (
    "/// doc line\n"
    "table 'My ''Quoted'' Table'\n"
    "\tlineageTag: abc\n"
    "\n"
    "\tmeasure 'A: B' = SUM('My ''Quoted'' Table'[x])\n"
    "\t\tformatString: 0.0\n"
    "\n"
    "\tmeasure Multi =\n"
    "\t\t\tVAR a = 1\n"
    "\n"
    "\t\t\tRETURN a\n"
    "\t\tdisplayFolder: F\n"
    "\n"
    "\tmeasure Fenced = ```\n"
    "\t\t\tCALCULATE(\n"
    "\t\t\t  [A: B]\n"
    "\t\t\t)\n"
    "\t\t\t```\n"
    "\t\tisHidden\n"
    "\n"
    "\tcolumn x\n"
    "\t\tdataType: int64\n"
    "\t\tsortByColumn: 'Sort Col'\n"
)


def test_generic_tree_and_spans():
    (table,) = parse_tmdl(SAMPLE, "t.tmdl")
    assert table.keyword == "table"
    assert table.name == "My 'Quoted' Table"
    assert table.description == "doc line"
    assert table.start_line == 1  # description lines belong to the object
    measures = table.children_of("measure")
    assert [m.name for m in measures] == ["A: B", "Multi", "Fenced"]
    assert measures[0].expression == "SUM('My ''Quoted'' Table'[x])"
    assert measures[0].properties["formatString"] == "0.0"
    assert measures[1].expression == "VAR a = 1\n\nRETURN a"
    assert measures[1].properties["displayFolder"] == "F"
    assert measures[1].start_line == 8 and measures[1].end_line == 12
    assert measures[2].expression == "CALCULATE(\n  [A: B]\n)"
    assert measures[2].flag("isHidden")
    col = table.child("column")
    assert col.properties["sortByColumn"] == "Sort Col"
    assert table.end_line == 23


def test_names_and_qualified_refs():
    assert parse_name("'a ''b'' c' = 1") == ("a 'b' c", " = 1")
    assert parse_name("Sales = m")[0] == "Sales"
    assert split_qualified("Sales.ProductKey") == ("Sales", "ProductKey")
    assert split_qualified("'Sales Fact'.'Order Date'") == ("Sales Fact", "Order Date")
    assert split_qualified("LocalDateTable_1.'Date Hierarchy'") == ("LocalDateTable_1", "Date Hierarchy")


def test_load_fixture_model(sales_demo):
    m = load_tmdl_folder(sales_demo / "SalesDemo.SemanticModel" / "definition")
    assert m.warnings == []
    assert m.compatibility_level == 1601
    assert set(m.tables) == {"Sales", "Product", "Customer", "Date", "Old Targets",
                             "Time Intelligence", "Metric Selector"}
    sales = m.tables["Sales"]
    assert len(sales.measures) == 9
    assert sales.columns["Line Margin"].is_calculated
    assert "USERELATIONSHIP" in sales.measures["Sales by Ship Date"].expression
    assert sales.partitions[0].kind == "m" and "Sql.Database(Server" in sales.partitions[0].source
    assert m.tables["Product"].columns["Product Name"].sort_by_column == "Product Sort"
    h = m.tables["Product"].hierarchies["Product Hierarchy"]
    assert [lv.column for lv in h.levels] == ["Category", "Subcategory"]
    tic = m.tables["Time Intelligence"]
    assert tic.is_calculation_group and set(tic.calculation_items) == {"Current", "PY", "YTD"}
    assert tic.calculation_items["YTD"].format_string_expression == '"#,0"'
    fp = m.tables["Metric Selector"]
    assert fp.is_field_parameter and fp.is_calculated
    assert fp.columns["Metric Selector"].group_by_columns == ["Metric Selector Fields"]
    rels = {(r.from_column, r.is_active, r.cross_filtering) for r in m.relationships}
    assert ("ShipDate", False, "oneDirection") in rels
    assert ("CustomerKey", True, "bothDirections") in rels
    assert m.roles[0].table_permissions[0].filter_expression == '[Region] = "West"'
    assert m.expressions["Server"].is_parameter
    assert not m.expressions["Old Staging"].is_parameter
    assert m.perspectives[0].tables["Sales"]["measures"] == ["Total Sales"]
    assert m.cultures == ["en-US"]
    # spans are ready for surgical edits by the cleanup module
    span = sales.measures["Total Sales"].span
    assert span.file.endswith("Sales.tmdl") and span.end_line - span.start_line == 4


def test_udf_and_spaces_indentation():
    text = "function 'Pct' = (num : NUMERIC, den : NUMERIC) => DIVIDE(num, den)\n" \
           "    description: four-space indentation is tolerated\n"
    (fn,) = parse_tmdl(text)
    assert fn.keyword == "function" and fn.expression.startswith("(num")
    assert fn.properties["description"].startswith("four-space")
