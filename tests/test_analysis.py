import json

from pbicleaner import AnalysisOptions, analyze
from pbicleaner.analysis.mquery import m_references
from pbicleaner.cli import main


def _unused(res):
    return set(res.unused())


def test_unused_objects(demo_result):
    unused = _unused(demo_result)
    expected = {
        "table:Old Targets", "column:Old Targets[Target]", "measure:Old Targets[Target Total]",
        "measure:Sales[Helper Base]", "measure:Sales[Old KPI]", "measure:Sales[Avg Price Legacy]",
        "column:Sales[Quantity]", "column:Sales[UnitPrice]",  # only used by unused measures
        "column:Sales[LegacyFlag]", "column:Sales[OrderID]", "column:Sales[DueDate]",
        "column:Product[Color]", "column:Customer[Segment]", "column:Date[Fiscal Week]",
        "relationship:a1b2c3d4-0000-4000-8000-000000000005",  # inactive, never activated
    }
    assert unused == expected


def test_usage_reasons(demo_result):
    u = demo_result.usage.usage
    # sort-by column, hierarchy levels, calc group items, field parameter targets
    assert u["column:Date[Month Number]"].used
    assert u["column:Product[Product Sort]"].used
    assert u["column:Product[Subcategory]"].used
    assert u["calcitem:Time Intelligence[YTD]"].used
    assert u["measure:Sales[Margin %]"].used
    # conditional formatting keeps the calculated column alive
    assert u["column:Sales[Line Margin]"].used
    # RLS only
    assert u["column:Customer[Region]"].used_by == ["rls"]
    # relationship keys are kept by the model, inactive one by USERELATIONSHIP
    assert "model" in u["column:Sales[ProductKey]"].used_by
    assert u["relationship:a1b2c3d4-0000-4000-8000-000000000004"].used
    # report-level measure of a thin report extension
    assert u["measure:Sales[Report Only Measure]"].used
    assert demo_result.why("measure:Sales[Margin %]") == [
        "visual:SalesDemo/overview/table1 --visual_field--> column:Metric Selector[Metric Selector]",
        "column:Metric Selector[Metric Selector] --member_of--> table:Metric Selector",
        "table:Metric Selector --dax--> measure:Sales[Margin %]",
    ]


def test_findings_and_score(demo_result):
    rules = {(f.rule, f.object_id) for f in demo_result.findings}
    assert ("BROKEN_REFERENCE", "visual:SalesDemo/details/broken1") in rules
    assert ("BIDIRECTIONAL_RELATIONSHIP", "relationship:a1b2c3d4-0000-4000-8000-000000000002") in rules
    assert ("DAX_IFERROR", "measure:Sales[Old KPI]") in rules
    assert ("QUERY_FEEDS_UNUSED_TABLES", "expression:Old Staging") in rules
    assert ("VISIBLE_FOREIGN_KEY", "column:Sales[ProductKey]") in rules
    # NAMEOF('Sales'[Margin %]) in a field parameter is idiomatic, not a style issue
    assert ("DAX_QUALIFIED_MEASURE", "table:Metric Selector") not in rules
    # "[Ghost Measure]" in a comment and "[Not A Reference]" in a string are ignored
    assert not any("Ghost" in f.message or "Not A Reference" in f.message for f in demo_result.findings)
    h = demo_result.score
    assert 0 <= h["score"] <= 100 and h["grade"] in "ABCDE"


def test_multi_report_union(sales_demo, legacy_report):
    res = analyze(sales_demo, [legacy_report])
    unused = _unused(res)
    for now_used in ("column:Product[Color]", "measure:Sales[Old KPI]", "measure:Sales[Helper Base]",
                     "column:Sales[Quantity]", "column:Customer[Segment]", "column:Date[Fiscal Week]"):
        assert now_used not in unused


def test_options_disable_rls_and_keep(sales_demo):
    res = analyze(sales_demo, options=AnalysisOptions(include_rls=False, keep=["measure:Sales[Old KPI]"]))
    unused = _unused(res)
    assert "column:Customer[Region]" in unused
    assert "measure:Sales[Old KPI]" not in unused and "measure:Sales[Helper Base]" not in unused


def test_model_only_input_warns(sales_demo):
    res = analyze(sales_demo / "SalesDemo.SemanticModel")
    assert any("aucun rapport chargé" in w for w in res.summary()["warnings"])


def test_m_references_ignore_strings_and_local_steps():
    src = 'let Source = Sql.Database(Server, "Old Staging"), Staging = #"Old Staging" in Staging'
    assert m_references(src, ["Server", "Old Staging", "Staging"]) == ["Server", "Old Staging"]


def test_cli_json_export(sales_demo, tmp_path, capsys):
    out = tmp_path / "a.json"
    code = main(["analyze", str(sales_demo), "--json", str(out)])
    assert code == 1  # a broken visual exists -> non-zero exit (CI friendly)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["summary"]["objects"]["measure"] == {"total": 11, "unused": 4}
    assert any(e["kind"] == "sort_by" for e in data["graph"]["edges"])
    assert "Health" in capsys.readouterr().out


def test_m_reference_kept_when_a_nested_let_reuses_the_query_name():
    # das2 V9: Annexe1 read inside Table.AddColumn(... each let Annexe1 = Annexe1, ... in ...)
    src = '''let
    Source = Sql.Databases(DATAMART),
    Nom = Table.AddColumn(Source, "nom", each
        let
            Annexe1 = Annexe1,
            L = List.Transform(Table.ToRecords(Annexe1), each _[Nature de voie])
        in L),
    // Staging = 1 (comment)
    Fin = Table.AddColumn(Nom, "x", each "Annexe1 (texte)")
in
    Fin'''
    assert m_references(src, ["Annexe1", "DATAMART", "Nom", "Staging"]) == ["Annexe1", "DATAMART"]
