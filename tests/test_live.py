"""Power BI Desktop bridge: PowerShell/TOM calls are mocked (they only run on Windows)."""
import json
import zipfile

import pytest

from pbicleaner import analyze
from pbicleaner.cleanup.runner import execute, preview, simulate_bim
from pbicleaner.export import export_html, export_xlsx
from pbicleaner.loaders import live
from pbicleaner.loaders.vpax import load_vpax

from test_pbix import _write_zip

BIM = {"name": "Demo", "model": {"tables": [{"name": "Sales",
       "columns": [{"name": "Amount", "dataType": "decimal"}, {"name": "Unused", "dataType": "string"}],
       "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"},
                    {"name": "Dead", "expression": "[Helper] * 2"},
                    {"name": "Helper", "expression": "1"}]}]}}


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    pbix = tmp_path / "demo.pbix"
    _write_zip(pbix, with_schema=False)
    state = {"bim": json.loads(json.dumps(BIM)), "applied": []}
    inst = {"port": 51234, "name": "demo", "pbix": str(pbix), "exe_dir": None, "title": "demo - Power BI Desktop"}
    monkeypatch.setattr(live, "IS_WINDOWS", True)
    monkeypatch.setattr(live, "discover", lambda: {"available": True, "instances": [inst]})
    monkeypatch.setattr(live, "fetch_model", lambda port, exe_dir=None, use_cache=True, workspace=None: (
        state["bim"], {"column:Sales[Amount]": 2048, "column:Sales[Unused]": 4096, "table:Sales": 6144}))

    def apply(port, ops, exe_dir=None):
        state["applied"].append(ops)
        state["bim"] = simulate_bim(state["bim"], ops)
        return len(ops)

    monkeypatch.setattr(live, "apply_changes", apply)
    return pbix, state


def test_pbix_open_in_desktop_reads_full_model(desktop):
    pbix, _ = desktop
    res = analyze(pbix)
    assert res.project.model.source_format == "live"
    assert res.project.live["port"] == 51234
    assert res.unused("measure") == ["measure:Sales[Dead]", "measure:Sales[Helper]"]
    assert res.graph.nodes["column:Sales[Unused]"].attrs["size"] == 4096


def test_live_spec_with_port(desktop):
    res = analyze("localhost:51234")
    assert res.project.reports and res.project.reports[0].name == "demo"
    assert "measure:Sales[Total]" not in res.unused("measure")


def test_live_preview_then_execute(desktop):
    pbix, state = desktop
    pv = preview(pbix, ["measure:Sales[Dead]", "column:Sales[Unused]"], ["column:Sales[Unused]"])
    assert pv["live"] and pv["dry_run"] and pv["validation"]["ok"]
    assert not state["applied"]
    blocked = {b["object_id"] for b in pv["plan"]["blocked"]}
    assert "column:Sales[Unused]" in blocked  # columns cannot be deleted live, only hidden
    kinds = {(a["action"], a["object_id"]) for a in pv["plan"]["actions"]}
    assert ("delete", "measure:Sales[Dead]") in kinds
    assert ("hide", "column:Sales[Unused]") in kinds

    ex = execute(pbix, ["measure:Sales[Dead]"], ["column:Sales[Unused]"])
    assert ex["validation"]["ok"], ex
    assert len(state["applied"]) == 1
    assert ex["backup"] and ex["backup"].endswith(".pbix")
    res = analyze(pbix)
    assert "measure:Sales[Dead]" not in res.graph.nodes
    assert res.graph.nodes["column:Sales[Unused]"].attrs["hidden"]


def test_pbix_not_open(tmp_path, monkeypatch):
    p = tmp_path / "other.pbix"
    _write_zip(p, with_schema=False)
    monkeypatch.setattr(live, "IS_WINDOWS", True)
    monkeypatch.setattr(live, "discover", lambda: {"available": True, "instances": []})
    res = analyze(p)
    # not open in Desktop: the model is read from the file itself (unreadable here: fake DataModel)
    assert res.project.model is None
    assert any("modèle du .pbix illisible" in w for w in res.summary()["warnings"])


def test_vpax(tmp_path):
    p = tmp_path / "model.vpax"
    view = {"Columns": [{"TableName": "Sales", "ColumnName": "Amount", "TotalSize": 123}],
            "Tables": [{"TableName": "Sales", "TableSize": 456}]}
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("Model.bim", json.dumps(BIM).encode("utf-8-sig"))
        z.writestr("DaxVpaView.json", json.dumps(view))
    m = load_vpax(p)
    assert m.source_format == "vpax" and m.sizes["table:Sales"] == 456
    res = analyze(p)
    assert len(res.unused("measure")) == 3  # no report attached


def test_vpax_from_daxmodel(tmp_path):
    p = tmp_path / "m.vpax"
    dm = {"ModelName": {"Name": "X"}, "Tables": [{"TableName": {"Name": "T"},
          "Columns": [{"ColumnName": {"Name": "C"}, "DataType": "Int64"}],
          "Measures": [{"MeasureName": {"Name": "M"}, "MeasureExpression": {"Expression": "SUM(T[C])"}}]}]}
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("DaxModel.json", json.dumps(dm))
    m = load_vpax(p)
    assert m.find_measure("M", "T").expression == "SUM(T[C])"


def test_sizes_from_dmv():
    raw = {"columns": [["Sales", "Amount", "Amount (12)", 100], ["Sales", "RowNumber-2662", "x", 5]],
           "segments": [["Sales", "Sales (10)", "Amount (12)", 50], ["Sales", "H$Sales (10)$Amount (12)", "POS_TO_ID", 99]]}
    s = live.sizes_from_dmv(raw)
    assert s["column:Sales[Amount]"] == 150 and s["table:Sales"] == 150


def test_exports(sales_demo, tmp_path):
    res = analyze(sales_demo)
    h = export_html(res, tmp_path / "a.html")
    txt = h.read_text(encoding="utf-8")
    assert "Audit Power BI" in txt and "__PBICLEANER_DATA__" not in txt and "Old KPI" in txt
    x = export_xlsx(res, tmp_path / "a.xlsx")
    with zipfile.ZipFile(x) as z:
        names = z.namelist()
        assert "xl/worksheets/sheet7.xml" in names
        wb = z.read("xl/workbook.xml").decode()
        for sheet in ("Synthèse", "Inutilisés", "Objets", "Mesures", "Constats", "Visuels", "Dépendances"):
            assert sheet in wb
