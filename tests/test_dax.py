from pbicleaner.dax.lexer import BRACKET, QUOTED, STRING, tokenize
from pbicleaner.dax.references import extract, resolve
from pbicleaner.loaders.tmdl import load_tmdl_folder


def test_lexer_ignores_comments_and_strings():
    dax = '-- [A]\n/* [B] */ "x [C] ""y""" // [D]\n' + "'T ''q'[E ]]x]"
    toks = list(tokenize(dax))
    assert [(t.kind, t.value) for t in toks] == [
        (STRING, 'x [C] "y"'), (QUOTED, "T 'q"), (BRACKET, "E ]x")]


def test_extract_references():
    r = extract("""
        VAR _t = FILTER ( Sales, Sales[Amount] > 0 )
        VAR _x = [Total Sales]
        RETURN
            SUMX ( ADDCOLUMNS ( _t, "@v", [Margin] ), [@v] + 'Date'[Year] + _x )
            + CALCULATE ( [M], USERELATIONSHIP ( Sales[ShipDate], 'Date'[Date] ) )
    """)
    assert ("Sales", "Amount") in r.qualified and ("Date", "Year") in r.qualified
    assert set(r.unqualified) >= {"Total Sales", "Margin", "@v", "M"}
    assert "Sales" in r.tables and "_t" not in r.tables and "_x" not in r.tables
    assert r.userelationship == [(("Sales", "ShipDate"), ("Date", "Date"))]
    assert {"_t", "_x"} <= r.variables


def test_resolve_against_model(sales_demo):
    m = load_tmdl_folder(sales_demo / "SalesDemo.SemanticModel" / "definition")
    raw = extract("SUMX(Sales, [UnitPrice]) + 'Sales'[Total Sales] + [Nope] + COUNTROWS('Product')")
    res = resolve(raw, m)
    kinds = {(x.kind, x.table, x.name, x.style_issue) for x in res.refs}
    assert ("column", "Sales", "UnitPrice", "column_reference_unqualified") in kinds
    assert ("measure", "Sales", "Total Sales", "measure_reference_qualified") in kinds
    assert ("table", "Sales", None, None) in kinds and ("table", "Product", None, None) in kinds
    assert res.unresolved == ["[Nope]"]


def test_virtual_columns_are_not_reported_as_broken(sales_demo):
    m = load_tmdl_folder(sales_demo / "SalesDemo.SemanticModel" / "definition")
    raw = extract('SUMX(SUMMARIZE(Sales, Product[Category], "Qty", [Total Sales]), [Qty])')
    assert resolve(raw, m).unresolved == []
