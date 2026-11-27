from pbicleaner.loaders.fieldrefs import extract_field_refs
from pbicleaner.loaders.report import load_report_dir
from pbicleaner.model.report import FieldRef


def test_pbir_report(sales_demo):
    rep = load_report_dir(sales_demo / "SalesDemo.Report")
    assert rep.format == "pbir" and not rep.is_thin
    assert rep.dataset.path == "../SalesDemo.SemanticModel"
    assert [p.id for p in rep.pages] == ["overview", "details"]
    assert rep.pages[1].is_hidden
    overview = rep.pages[0]
    chart = next(v for v in overview.visuals if v.id == "chart1")
    assert chart.title == "Margin by category"
    assert FieldRef("hierarchy_level", "Product", "Product Hierarchy", level="Category") in chart.refs
    contexts = {(r.name, r.context) for r in chart.refs}
    assert ("Line Margin", "format") in contexts  # conditional formatting
    assert ("Margin", "sort") in contexts or ("Margin", "field") in contexts
    group = next(v for v in overview.visuals if v.id == "group1")
    assert group.is_group and group.refs == []
    line = next(v for v in overview.visuals if v.id == "line1")
    assert line.filters[0].refs[0].name == "Year"
    assert rep.filters[0].refs[0] .table == "Date"
    assert rep.bookmarks[0].group == "Focus"
    assert rep.bookmarks[0].refs[0].name == "Customer Name"
    assert rep.report_measures[0].name == "Report Only Measure"


def test_legacy_report(legacy_report):
    rep = load_report_dir(legacy_report)
    assert rep.format == "legacy"
    v = rep.pages[0].visuals[0]
    names = {(r.kind, r.table, r.name) for r in v.refs}
    assert ("column", "Product", "Color") in names  # alias "p" resolved via From
    assert ("measure", "Sales", "Old KPI") in names
    assert rep.filters[0].refs[0].name == "Fiscal Week"  # stringified JSON parsed
    assert rep.bookmarks[0].group == "Group" and rep.bookmarks[0].refs[0].name == "Segment"


def test_auto_datetime_variation_reference():
    field = {"HierarchyLevel": {"Expression": {"Hierarchy": {"Expression": {"PropertyVariationSource": {
        "Expression": {"SourceRef": {"Entity": "Sales"}}, "Name": "Variation", "Property": "OrderDate"}},
        "Hierarchy": "Date Hierarchy"}}, "Level": "Year"}}
    (ref,) = extract_field_refs({"field": field})
    assert ref.kind == "variation_level" and ref.table == "Sales" and ref.name == "OrderDate"
    assert ref.level == "Year"
