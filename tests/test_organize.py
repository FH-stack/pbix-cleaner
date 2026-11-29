"""Rangement des mesures dans des dossiers d'affichage."""
import json
import shutil

import pytest

from pbicleaner import analyze
from pbicleaner.dax.references import extract
from pbicleaner.model.semantic import Measure
from pbicleaner.organize import apply as organize_apply
from pbicleaner.organize import run
from pbicleaner.organize.folders import FolderOptions, classify, fact_tables, normalise_folder, suggest

from test_live import desktop  # noqa: F401 – fixture


@pytest.fixture()
def project(tmp_path, sales_demo):
    dst = tmp_path / "SalesDemo"
    shutil.copytree(sales_demo, dst)
    return dst


def _snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and "_pbicleaner_backups" not in p.parts}


def _cat(name, expr="SUM(T[x])", fmt=None, hidden=False, deps=()):
    m = Measure(table="T", name=name, expression=expr, format_string=fmt, is_hidden=hidden)
    return classify(m, extract(expr), list(deps))[0]


def test_classify_rules():
    assert _cat("Total Sales") == "base"
    assert _cat("Margin", "[A] - [B]", deps=["measure:T[A]", "measure:T[B]"]) == "calc"
    assert _cat("Marge", "DIVIDE([A],[B])", fmt="0.0%", deps=["measure:T[A]"]) == "ratio"
    assert _cat("Taux de marge", "DIVIDE([A],[B])", deps=["measure:T[A]"]) == "ratio"
    assert _cat("CA cumul", "TOTALYTD([CA], 'Date'[Date])", deps=["measure:T[CA]"]) == "time"
    assert _cat("CA N-1", "[CA]", deps=["measure:T[CA]"]) == "time"
    assert _cat("CA vs N-1", "[CA] - [CA N-1]", deps=["measure:T[CA]"]) == "variance"
    assert _cat("Sales YoY %", "DIVIDE([A],[B])", fmt="0%", deps=["measure:T[A]"]) == "variance"
    assert _cat("_tech", "1") == "technical"
    assert _cat("Visible", "1", hidden=True) == "technical"
    # words are matched whole: "Taux" must not trigger the "aux" helper keyword
    assert _cat("Taux", "1") == "ratio"


def test_fact_tables(demo_result):
    facts = fact_tables(demo_result)
    assert "Sales" in facts
    assert not {"Date", "Product", "Customer"} & facts


def test_suggest_keeps_existing_folders_by_default(demo_result):
    prop = suggest(demo_result)
    by = {s.name: s for s in prop.suggestions}
    assert by["Total Sales"].suggested == "KPIs" and not by["Total Sales"].selected
    assert by["Sales LY"].suggested == "Sales\\4. Intelligence temporelle"
    assert by["Helper Base"].suggested == "Sales\\9. Technique"
    assert by["Target Total"].suggested == "Old Targets\\1. Base"
    assert set(prop.mapping()) == {s.id for s in prop.suggestions if not s.current}


def test_suggest_all_without_domain_or_numbers(demo_result):
    prop = suggest(demo_result, FolderOptions(scope="all", domain="never", numbered=False))
    by = {s.name: s.suggested for s in prop.suggestions}
    assert by == {
        "Total Sales": "Base", "Total Cost": "Base", "Avg Price Legacy": "Base", "Target Total": "Base",
        "Margin": "Calculs", "Old KPI": "Calculs", "Sales by Ship Date": "Calculs",
        "Margin %": "Ratios %", "Sales LY": "Intelligence temporelle", "Helper Base": "Technique",
    }


def test_normalise_folder():
    assert normalise_folder(" Ventes / KPI \\\\ Base ") == "Ventes\\KPI\\Base"
    assert normalise_folder("") == ""


def test_preview_writes_nothing(project):
    before = _snapshot(project)
    out = run(project, options=FolderOptions(scope="all"), dry_run=True)
    assert out["validation"]["ok"] and out["count"] == 10
    assert "Sales\\2. Calculs" in out["tree"]
    assert _snapshot(project) == before


def test_apply_tmdl_surgical_and_idempotent(project):
    sales = project / "SalesDemo.SemanticModel/definition/tables/Sales.tmdl"
    old = sales.read_text(encoding="utf-8").splitlines()
    out = run(project, options=FolderOptions(scope="all"), dry_run=False)
    assert out["validation"]["ok"] and not out["rolled_back"]
    assert (project / "_pbicleaner_backups").is_dir()
    new = sales.read_text(encoding="utf-8").splitlines()
    # only displayFolder lines changed or were added
    removed = [ln for ln in old if ln not in new]
    added = [ln for ln in new if ln not in old]
    assert all("displayFolder" in ln for ln in removed + added)
    # canonical position: right after formatString
    i = new.index("\tmeasure 'Sales LY' = CALCULATE([Total Sales], SAMEPERIODLASTYEAR('Date'[Date]))")
    assert new[i + 1].strip() == "formatString: #,0.00"
    assert new[i + 2].strip() == "displayFolder: Sales\\4. Intelligence temporelle"
    res = analyze(project)
    assert res.project.model.find_measure("Margin %", "Sales").display_folder == "Sales\\3. Ratios %"
    assert run(project, options=FolderOptions(scope="all"), dry_run=True)["count"] == 0


def test_explicit_mapping_and_folder_removal(project):
    out = run(project, folders={"measure:Sales[Margin]": "Ventes / Marges", "measure:Sales[Total Cost]": ""},
              dry_run=False)
    assert out["validation"]["ok"] and out["count"] == 2
    m = analyze(project).project.model
    assert m.find_measure("Margin", "Sales").display_folder == "Ventes\\Marges"
    assert m.find_measure("Total Cost", "Sales").display_folder is None


def test_rollback_when_check_fails(project, monkeypatch):
    before = _snapshot(project)
    monkeypatch.setattr(organize_apply, "check", lambda *a, **k: {"ok": False, "problems": ["simulé"]})
    out = run(project, options=FolderOptions(scope="all"), dry_run=False)
    assert out["rolled_back"]
    assert _snapshot(project) == before


def test_apply_on_model_bim(tmp_path):
    sm = tmp_path / "Demo.SemanticModel"
    sm.mkdir()
    (sm / "definition.pbism").write_text('{"version": "1.0"}', encoding="utf-8")
    bim = {"name": "Demo", "compatibilityLevel": 1567, "model": {"tables": [
        {"name": "Sales", "columns": [{"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"}],
         "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"},
                      {"name": "Total LY", "expression": "CALCULATE([Total], SAMEPERIODLASTYEAR('Sales'[Amount]))"}]}]}}
    (sm / "model.bim").write_text(json.dumps(bim, indent=2), encoding="utf-8")
    out = run(sm, dry_run=False)
    assert out["validation"]["ok"], out["validation"]
    data = json.loads((sm / "model.bim").read_text(encoding="utf-8"))
    folders = {m["name"]: m.get("displayFolder") for m in data["model"]["tables"][0]["measures"]}
    assert folders == {"Total": "1. Base", "Total LY": "4. Intelligence temporelle"}


def test_live_desktop(desktop):  # noqa: F811
    pbix, state = desktop
    prev = run(pbix, options=FolderOptions(scope="all"), dry_run=True)
    assert prev["validation"]["ok"] and not state["applied"]
    out = run(pbix, options=FolderOptions(scope="all"), dry_run=False)
    assert out["validation"]["ok"], out["validation"]
    ops = state["applied"][0]
    assert {o["action"] for o in ops} == {"folder"}
    folders = {m["name"]: m.get("displayFolder") for m in state["bim"]["model"]["tables"][0]["measures"]}
    assert folders["Total"] == "1. Base"


def test_unsupported_format_is_reported(tmp_path, sales_demo):
    from test_pbix import _write_zip

    pbit = tmp_path / "demo.pbit"
    _write_zip(pbit, with_schema=True)
    out = run(pbit, dry_run=True)
    assert not out["validation"]["ok"] and "lecture seule" in out["notes"][0]
