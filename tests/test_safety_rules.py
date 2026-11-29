"""Business rules that keep a cleanup from breaking the model or its refresh."""
import shutil

import pytest

from pbicleaner import analyze
from pbicleaner.cleanup.planner import build_plan, default_selection
from pbicleaner.cleanup.runner import execute


@pytest.fixture()
def project(tmp_path, sales_demo):
    dst = tmp_path / "SalesDemo"
    shutil.copytree(sales_demo, dst)
    return dst


def _defn(project):
    return project / "SalesDemo.SemanticModel" / "definition"


def _edit(path, old, new):
    txt = path.read_text(encoding="utf-8")
    assert old in txt, old
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")


def _append(path, text):
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _add_table(project, name, body):
    (_defn(project) / "tables" / f"{name}.tmdl").write_text(body, encoding="utf-8")
    _append(_defn(project) / "model.tmdl", f"\nref table '{name}'\n")


def _targets(res, nid):
    return {e.target for e in res.graph.out_edges(nid)}


def test_ambiguous_unqualified_column_keeps_every_candidate(project):
    _edit(_defn(project) / "tables" / "Customer.tmdl", "table Customer\n",
          "table Customer\n\n\tmeasure Ambiguous = SUMX(Sales, [CustomerKey])\n")
    res = analyze(project)
    assert {"column:Sales[CustomerKey]", "column:Customer[CustomerKey]"} <= _targets(res, "measure:Customer[Ambiguous]")


def test_crossfilter_protects_its_relationship(project):
    _edit(_defn(project) / "tables" / "Customer.tmdl", "table Customer\n",
          "table Customer\n\n\tmeasure CF = CALCULATE(COUNTROWS(Sales), "
          "CROSSFILTER(Sales[ShipDate], 'Date'[Date], Both))\n")
    res = analyze(project)
    assert "relationship:a1b2c3d4-0000-4000-8000-000000000004" in _targets(res, "measure:Customer[CF]")


def test_marked_date_table_key_is_kept(project):
    p = _defn(project) / "tables" / "Customer.tmdl"
    _edit(p, "table Customer\n", "table Customer\n\tdataCategory: Time\n")
    _edit(p, "\tcolumn Segment\n", "\tcolumn Segment\n\t\tisKey\n")
    res = analyze(project)
    assert res.usage.is_used("column:Customer[Segment]")
    assert "column:Customer[Segment]" not in default_selection(res)["delete"]


def test_aggregation_table_is_kept_while_detail_is_used(project):
    _add_table(project, "Sales Agg", (
        "table 'Sales Agg'\n\tisHidden\n\n"
        "\tcolumn 'Amount Sum'\n\t\tdataType: decimal\n\t\tsourceColumn: Amount Sum\n"
        "\t\talternateOf\n\t\t\tsummarization: sum\n\t\t\tbaseColumn: Sales.Amount\n\n"
        "\tpartition 'Sales Agg' = m\n\t\tmode: import\n"
        '\t\tsource = Sql.Database(Server, "dwh"){[Schema="dbo",Item="agg_sales"]}[Data]\n'))
    res = analyze(project)
    assert res.usage.is_used("column:Sales Agg[Amount Sum]")
    assert res.usage.is_used("table:Sales Agg")
    sel = default_selection(res)["delete"]
    assert "table:Sales Agg" not in sel and "column:Sales Agg[Amount Sum]" not in sel


def test_incremental_refresh_parameters_and_query(project):
    _append(_defn(project) / "expressions.tmdl",
            '\nexpression RangeStart = #datetime(2020, 1, 1, 0, 0, 0) meta [IsParameterQuery=true, Type="DateTime", '
            'IsParameterQueryRequired=true]\n\tlineageTag: 0b6f2c1e-0000-4000-8000-000000000010\n')
    _edit(_defn(project) / "tables" / "Customer.tmdl", "table Customer\n", (
        "table Customer\n\n\trefreshPolicy\n\t\tpolicyType: basic\n\t\trollingWindowGranularity: year\n"
        "\t\trollingWindowPeriods: 3\n\t\tincrementalGranularity: day\n\t\tincrementalPeriods: 10\n"
        "\t\tsourceExpression =\n\t\t\t\tlet\n\t\t\t\t\tSource = Sql.Database(Server, \"dwh\"),\n"
        "\t\t\t\t\tRows = Table.SelectRows(Source, each [Since] >= RangeStart)\n\t\t\t\tin\n\t\t\t\t\tRows\n"))
    pbip = project / "SalesDemo.pbip"
    res = analyze(pbip)
    assert res.usage.is_used("expression:RangeStart")
    plan = build_plan(res, ["expression:RangeStart"], [])
    assert not plan.actions
    # the query of an incremental-refresh table is not rewritten
    out = execute(pbip, ["column:Customer[Segment]"], [])
    assert out["validation"]["ok"], out
    cust = (_defn(project) / "tables" / "Customer.tmdl").read_text(encoding="utf-8")
    assert "column Segment" not in cust and "Table.RemoveColumns" not in cust
    assert any("incrémentielle" in w for w in out["log"]["warnings"])


def test_entity_partition_expression_source_is_kept(project):
    _add_table(project, "Lake", (
        "table Lake\n\n\tcolumn Target\n\t\tdataType: decimal\n\t\tsourceColumn: Target\n\n"
        "\tpartition Lake = entity\n\t\tmode: directLake\n\t\tsource\n"
        "\t\t\tentityName: old_sales\n\t\t\texpressionSource: 'Old Staging'\n"))
    res = analyze(project)
    assert "expression:Old Staging" in _targets(res, "table:Lake")
    plan = build_plan(res, ["table:Old Targets", "expression:Old Staging"], [])
    assert "expression:Old Staging" in [b["object_id"] for b in plan.blocked]


def test_calculated_table_copy_tracks_source_columns(project):
    _add_table(project, "Sales Copy", (
        "table 'Sales Copy'\n\n\tcolumn UnitPrice\n\t\tdataType: decimal\n\t\tisNameInferred\n"
        "\t\tsourceColumn: [UnitPrice]\n\n"
        "\tpartition 'Sales Copy' = calculated\n\t\tmode: import\n\t\tsource = FILTER(Sales, Sales[Amount] > 0)\n"))
    res = analyze(project)
    assert "column:Sales[UnitPrice]" in _targets(res, "column:Sales Copy[UnitPrice]")
