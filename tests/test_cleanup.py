import shutil

import pytest

from pbicleaner import analyze
from pbicleaner.cleanup import runner
from pbicleaner.cleanup.planner import build_plan, default_selection
from pbicleaner.cleanup.runner import execute, preview, restore_backup


@pytest.fixture()
def project(tmp_path, sales_demo):
    dst = tmp_path / "SalesDemo"
    shutil.copytree(sales_demo, dst)
    return dst


def _snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and "_pbicleaner_backups" not in p.parts}


def test_plan_cascades_and_blocks(demo_result):
    plan = build_plan(demo_result, ["column:Sales[Quantity]", "column:Customer[Region]",
                                    "table:Old Targets", "expression:Old Staging"], [])
    deleted = plan.ids("delete")
    # Quantity is only used by unused measures -> they are deleted in cascade
    assert {"measure:Sales[Helper Base]", "measure:Sales[Old KPI]"} <= deleted
    # members of a deleted table are not listed separately
    assert "measure:Old Targets[Target Total]" not in deleted
    # the query is deletable because the only table it feeds is deleted too
    assert "expression:Old Staging" in deleted
    assert [b["object_id"] for b in plan.blocked] == ["column:Customer[Region]"]  # used by RLS


def test_expression_feeding_kept_table_is_blocked(demo_result):
    plan = build_plan(demo_result, ["expression:Old Staging"], [])
    assert not plan.actions and "alimente" in plan.blocked[0]["reason"]


def test_preview_writes_nothing(project):
    before = _snapshot(project)
    sel = default_selection(analyze(project))
    out = preview(project / "SalesDemo.pbip", sel["delete"], sel["hide"])
    assert out["validation"]["ok"], out["validation"]
    assert out["after"]["health"]["score"] > out["before"]["health"]["score"]
    assert out["after"]["objects"]["measure"] == {"total": 7, "unused": 0}
    assert _snapshot(project) == before


def test_execute_edits_files_and_restore(project):
    pbip = project / "SalesDemo.pbip"
    before = _snapshot(project)
    sel = default_selection(analyze(pbip))
    out = execute(pbip, sel["delete"], sel["hide"])
    assert out["validation"]["ok"] and not out["rolled_back"]

    d = project / "SalesDemo.SemanticModel" / "definition"
    sales = (d / "tables" / "Sales.tmdl").read_text(encoding="utf-8")
    assert "measure 'Old KPI'" not in sales and "column Quantity" not in sales
    assert "measure 'Total Sales'" in sales
    assert 'Table.RemoveColumns(Sales, {"DueDate", "LegacyFlag", "OrderID", "Quantity", "UnitPrice"}' in sales
    assert "\tcolumn ProductKey\n\t\tisHidden\n" in sales
    assert not (d / "tables" / "Old Targets.tmdl").exists()
    assert "Old Targets" not in (d / "model.tmdl").read_text(encoding="utf-8")
    culture = (d / "cultures" / "en-US.tmdl").read_text(encoding="utf-8")
    assert "Old KPI" not in culture and "Former targets" not in culture and "Sales amount" in culture
    persp = (d / "perspectives" / "Sales View.tmdl").read_text(encoding="utf-8")
    assert "Color" not in persp and "Category" in persp
    assert "a1b2c3d4-0000-4000-8000-000000000005" not in (d / "relationships.tmdl").read_text(encoding="utf-8")

    after = analyze(pbip)
    assert after.unused() == [] and not after.project.model.warnings
    # a second run on the cleaned project is a no-op
    assert default_selection(after) == {"delete": [], "hide": []}

    restore_backup(__import__("pathlib").Path(out["backup"]), project)
    assert _snapshot(project) == before


def test_execute_rolls_back_when_validation_fails(project, monkeypatch):
    pbip = project / "SalesDemo.pbip"
    before = _snapshot(project)
    monkeypatch.setattr(runner, "validate", lambda *a, **k: {"ok": False, "problems": ["simulé"]})
    out = execute(pbip, ["measure:Sales[Old KPI]"], [])
    assert out["rolled_back"] is True
    assert _snapshot(project) == before


def test_second_power_query_pass_extends_existing_step(project):
    pbip = project / "SalesDemo.pbip"
    execute(pbip, ["column:Sales[LegacyFlag]"], [])
    execute(pbip, ["column:Sales[OrderID]"], [])
    sales = (project / "SalesDemo.SemanticModel/definition/tables/Sales.tmdl").read_text(encoding="utf-8")
    assert sales.count("Table.RemoveColumns") == 1
    assert '{"LegacyFlag", "OrderID"}' in sales
    assert not analyze(pbip).project.model.warnings
