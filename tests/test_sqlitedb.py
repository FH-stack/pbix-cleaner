"""Reading a .pbix open in Power BI Desktop from its workspace metadata.sqlitedb (no PowerShell)."""
import sqlite3

import pytest

from pbicleaner import analyze
from pbicleaner.loaders import live, sqlitedb

from test_pbix import _write_zip

SCHEMA = """
CREATE TABLE Model (ID, Name, Culture, DiscourageImplicitMeasures);
CREATE TABLE [Table] (ID, ModelID, Name, DataCategory, Description, IsHidden, SystemFlags, ShowAsVariationsOnly,
                      IsPrivate, LineageTag);
CREATE TABLE [Column] (ID, TableID, ExplicitName, InferredName, ExplicitDataType, InferredDataType, DataCategory,
                       Description, IsHidden, IsUnique, IsKey, IsNullable, SummarizeBy, Type, SourceColumn,
                       Expression, FormatString, SortByColumnID, DisplayFolder, LineageTag);
CREATE TABLE Measure (ID, TableID, Name, Description, DataType, Expression, FormatString, IsHidden, KPIID,
                      DisplayFolder, DetailRowsDefinitionID, DataCategory, LineageTag);
CREATE TABLE Relationship (ID, ModelID, Name, IsActive, CrossFilteringBehavior, JoinOnDateBehavior,
                           RelyOnReferentialIntegrity, FromTableID, FromColumnID, FromCardinality, ToTableID,
                           ToColumnID, ToCardinality, SecurityFilteringBehavior);
CREATE TABLE Partition (ID, TableID, Name, QueryDefinition, Type, Mode, QueryGroupID, ExpressionSourceID);
CREATE TABLE Expression (ID, ModelID, Name, Description, Kind, Expression, QueryGroupID, LineageTag);
CREATE TABLE Annotation (ID, ObjectID, ObjectType, Name, Value);
CREATE TABLE ColumnStorage (ID, ColumnID, DictionaryStorageID);
CREATE TABLE DictionaryStorage (ID, Size);
CREATE TABLE Role (ID, ModelID, Name, Description, ModelPermission);
CREATE TABLE TablePermission (ID, RoleID, TableID, FilterExpression, MetadataPermission);
"""
ROWS = {
    "Model": [(1, "Model", "fr-FR", 0)],
    "Table": [(10, 1, "Sales", None, None, 0, 0, 0, 0, "t1"),
              (11, 1, "Product", None, None, 0, 0, 0, 0, "t2"),
              (12, 1, "H$Sales (10)$Amount", None, None, 1, 1, 0, 0, None)],  # internal: skipped
    "Column": [(100, 10, None, "RowNumber-2662979B", 6, 6, None, None, 1, 1, 1, 0, 2, 3, None, None, None, None,
                None, None),
               (101, 10, "Amount", None, 10, 10, None, None, 0, 0, 0, 1, 3, 1, "Amount", None, "#,0", None,
                None, "c1"),
               (102, 10, "ProductKey", None, 6, 6, None, None, 1, 0, 0, 1, 2, 1, "ProductKey", None, None, None,
                None, "c2"),
               (103, 10, "Unused", None, 2, 2, None, None, 0, 0, 0, 1, 1, 1, "Unused", None, None, None, None,
                "c3"),
               (104, 10, "Double", None, 1, 10, None, None, 0, 0, 0, 1, 1, 2, None, "[Amount] * 2", None, None,
                None, "c4"),
               (110, 11, "ProductKey", None, 6, 6, None, None, 0, 0, 1, 0, 1, 1, "ProductKey", None, None, None,
                None, "c5"),
               (111, 11, "Name", None, 2, 2, None, None, 0, 0, 0, 1, 1, 1, "Name", None, None, 112, None, "c6"),
               (112, 11, "Sort", None, 6, 6, None, None, 1, 0, 0, 1, 1, 1, "Sort", None, None, None, None, "c7")],
    "Measure": [(200, 10, "Total", None, 10, "SUM(Sales[Amount])", None, 0, None, "KPI", None, None, "m1"),
                (201, 10, "Dead", None, 10, "[Total] * 2", None, 0, None, None, None, None, "m2")],
    "Relationship": [(300, 1, "rel1", 1, 1, 1, 0, 10, 102, 2, 11, 110, 1, 1)],
    "Partition": [(400, 10, "Sales", "let Source = Sql.Database(Srv, \"db\") in Source", 4, 0, None, None),
                  (401, 11, "Product", "let Source = #\"Base\" in Source", 4, 0, None, None)],
    "Expression": [(500, 1, "Srv", None, 0, "\"srv\" meta [IsParameterQuery=true]", None, "e1"),
                   (501, 1, "Base", None, 0, "let x = 1 in x", None, "e2")],
    "Annotation": [(600, 1, 1, "PBI_QueryOrder", "[]"), (601, 101, 4, "SummarizationSetBy", "Automatic")],
    "ColumnStorage": [(700, 101, 800), (701, 103, 801)],
    "DictionaryStorage": [(800, 1000), (801, 5000)],
    "Role": [(900, 1, "Nord", None, 2)],
    "TablePermission": [(901, 900, 11, "[Name] = \"A\"", 1)],
}


def make_metadata(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    for table, rows in ROWS.items():
        for r in rows:
            con.execute(f"INSERT INTO [{table}] VALUES ({','.join('?' * len(r))})", r)
    con.commit()
    con.close()
    return path


def make_workspace(root, port=51234):
    data = root / "AnalysisServicesWorkspace_abc" / "Data"
    make_metadata(data / "bde84525-3c90-42f9-9a32-3bb76de47562.2.db" / "metadata.sqlitedb")
    (data / "msmdsrv.port.txt").write_bytes(str(port).encode("utf-16-le"))
    return data.parent


def test_metadata_to_tmsl(tmp_path):
    meta = make_metadata(tmp_path / "x.db" / "metadata.sqlitedb")
    assert sqlitedb.find_metadata(tmp_path) == meta
    db, sizes = sqlitedb.read_metadata(meta)
    model = db["model"]
    assert [t["name"] for t in model["tables"]] == ["Sales", "Product"]
    sales = model["tables"][0]
    cols = {c["name"]: c for c in sales["columns"]}
    assert set(cols) == {"Amount", "ProductKey", "Unused", "Double"}  # RowNumber skipped
    assert cols["Amount"]["dataType"] == "decimal" and cols["Amount"]["summarizeBy"] == "sum"
    assert cols["Amount"]["annotations"] == [{"name": "SummarizationSetBy", "value": "Automatic"}]
    assert cols["Double"]["type"] == "calculated" and cols["Double"]["expression"] == "[Amount] * 2"
    assert cols["Double"]["dataType"] == "decimal"  # automatic -> inferred type
    assert cols["ProductKey"]["isHidden"] is True
    product = {c["name"]: c for c in model["tables"][1]["columns"]}
    assert product["Name"]["sortByColumn"] == "Sort"
    assert {m["name"] for m in sales["measures"]} == {"Total", "Dead"}
    assert sales["partitions"][0]["source"]["type"] == "m"
    rel = model["relationships"][0]
    assert (rel["fromTable"], rel["fromColumn"], rel["toTable"], rel["toColumn"]) == \
        ("Sales", "ProductKey", "Product", "ProductKey")
    assert model["roles"][0]["tablePermissions"][0] == {"name": "Product", "filterExpression": '[Name] = "A"'}
    assert {e["name"] for e in model["expressions"]} == {"Srv", "Base"}
    assert sizes["column:Sales[Unused]"] == 5000 and sizes["table:Sales"] == 6000


@pytest.fixture
def clm_desktop(tmp_path, monkeypatch):
    """Windows PC where PowerShell is in ConstrainedLanguage (Device Guard), Store version of Desktop."""
    pbix = tmp_path / "Suivi CA.pbix"
    _write_zip(pbix, with_schema=False)
    root = tmp_path / "Microsoft" / "Power BI Desktop Store App" / "AnalysisServicesWorkspaces"
    ws = make_workspace(root)
    monkeypatch.setattr(live, "IS_WINDOWS", True)
    monkeypatch.setattr(live, "_workspace_roots", lambda: [root])
    monkeypatch.setattr(live, "_TOM_BLOCKED", None)
    calls = []

    def fake_ps(script, timeout=180):
        calls.append(script)
        return 3, "PBIC_CLM:ConstrainedLanguage\n", ""

    monkeypatch.setattr(live, "_run_ps", fake_ps)
    # discovery through PowerShell still works in ConstrainedLanguage: the window title gives the name
    inst = {"port": 51234, "name": "Suivi CA", "pbix": None, "title": "Suivi CA", "workspace": str(ws),
            "exe_dir": None}
    monkeypatch.setattr(live, "discover", lambda: {"available": True, "instances": [inst]})
    live.invalidate()
    yield pbix, calls
    live.invalidate()
    live._TOM_ERROR.clear()


def test_open_pbix_analysed_without_powershell(clm_desktop):
    pbix, calls = clm_desktop
    res = analyze(pbix)
    model = res.project.model
    assert model is not None and set(model.tables) == {"Sales", "Product"}
    assert res.project.live["read_only"] is True
    assert any("lecture seule" in w for w in res.project.warnings)
    assert model.sizes["column:Sales[Unused]"] == 5000
    # second analysis: TOM is not retried once PowerShell is known to be restricted
    live.invalidate()
    analyze(pbix)
    assert len(calls) == 1


def test_apply_refused_when_read_only(clm_desktop):
    pbix, _ = clm_desktop
    analyze(pbix)
    with pytest.raises(live.LiveError, match="lecture seule"):
        live.apply_changes(51234, [{"action": "hide", "kind": "measure", "table": "Sales", "name": "Dead"}])


def test_workspace_found_from_port_only(clm_desktop, monkeypatch):
    pbix, _ = clm_desktop
    # PowerShell totally unavailable: only the workspace scan finds the engine, with no file name
    inst = {"port": 51234, "name": "Power BI Desktop (51234)", "pbix": None, "title": "", "workspace": None,
            "exe_dir": None, "desktop": True}
    monkeypatch.setattr(live, "discover", lambda: {"available": True, "instances": [inst]})
    res = analyze(pbix)
    assert res.project.model is not None and "Sales" in res.project.model.tables


def test_find_instance_by_window_title(monkeypatch):
    insts = [{"port": 1, "name": "Autre", "pbix": None, "title": "Autre - Power BI Desktop"},
             {"port": 2, "name": "x", "pbix": None, "title": "Suivi CA - Power BI Desktop"}]
    monkeypatch.setattr(live, "discover", lambda: {"available": True, "instances": insts})
    assert live.find_instance_for("C:/dossier/Suivi CA.pbix")["port"] == 2
    assert live.find_instance_for("C:/dossier/Inconnu.pbix") is None


def test_live_cleanup_stops_before_sending_when_read_only(clm_desktop):
    from pbicleaner.cleanup.runner import execute

    pbix, _ = clm_desktop
    before = analyze(pbix)
    out = execute(pbix, delete=["measure:Sales[Dead]"])
    assert out["validation"]["ok"] is False and "lecture seule" in out["validation"]["problems"][0]
    assert out["backup"] is None and not list(pbix.parent.glob("_pbicleaner_backups*"))
    assert before.project.live["read_only"]
