import json
import shutil
import threading
import urllib.request
import zipfile
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest

from pbicleaner.cleanup.data import (DataError, clear_project_data, data_status, is_data_backup,
                                     semantic_model_dirs)
from pbicleaner.cleanup.runner import restore_backup
from pbicleaner.cli import main


@pytest.fixture
def project(sales_demo, tmp_path):
    dst = tmp_path / "SalesDemo"
    shutil.copytree(sales_demo, dst)
    pbi = dst / "SalesDemo.SemanticModel" / ".pbi"
    pbi.mkdir(exist_ok=True)
    (pbi / "cache.abf").write_bytes(b"x" * 5000)
    (pbi / "localSettings.json").write_text("{}", encoding="utf-8")
    return dst


def _model_files(project):
    sm = project / "SalesDemo.SemanticModel"
    return sorted(str(p.relative_to(sm)) for p in sm.rglob("*") if p.is_file() and p.name != "cache.abf")


def test_model_dirs_from_every_entry_point(project):
    sm = (project / "SalesDemo.SemanticModel").resolve()
    for entry in (project, project / "SalesDemo.pbip", sm, project / "SalesDemo.Report"):
        assert semantic_model_dirs(entry) == [sm]


def test_status(project):
    st = data_status(project / "SalesDemo.pbip")
    assert st["kind"] == "pbip" and st["has_data"] and st["supported"]
    assert st["size"] == 5000 and st["files"][0]["path"].endswith("cache.abf")


def test_clear_with_backup_then_restore(project):
    before = _model_files(project)
    res = clear_project_data(project / "SalesDemo.pbip")
    cache = project / "SalesDemo.SemanticModel" / ".pbi" / "cache.abf"
    assert not cache.exists() and res["freed"] == 5000
    assert _model_files(project) == before  # definition, settings and report untouched
    assert not data_status(project)["has_data"]
    backup = res["backup"]
    assert backup and is_data_backup(Path(backup))
    # the generic restore of the app only puts the cache back
    restored = restore_backup(Path(backup), project)
    assert restored == [str(cache)] and cache.read_bytes() == b"x" * 5000
    assert _model_files(project) == before


def test_clear_without_backup(project):
    res = clear_project_data(project, backup=False)
    assert res["backup"] is None and res["removed"]
    assert not (project / "_pbicleaner_backups").exists()
    # nothing left: second run is a no-op
    assert clear_project_data(project)["removed"] == []


def test_model_still_analyses_after_clear(project):
    from pbicleaner import analyze

    before = analyze(project).summary()
    clear_project_data(project, backup=False)
    after = analyze(project).summary()
    assert after["objects"] == before["objects"]


def test_unknown_path(tmp_path):
    with pytest.raises(DataError):
        clear_project_data(tmp_path)


def test_pbit_and_pbix_status(tmp_path):
    pbit = tmp_path / "a.pbit"
    with zipfile.ZipFile(pbit, "w") as z:
        z.writestr("DataModelSchema", "{}")
    assert data_status(pbit)["has_data"] is False
    pbix = tmp_path / "b.pbix"
    with zipfile.ZipFile(pbix, "w") as z:
        z.writestr("DataModel", b"y" * 1234)
    st = data_status(pbix)
    # a closed .pbix is supported too: its model is read from the file (copy .pbit)
    assert st["kind"] == "pbix" and st["size"] == 1234 and st["supported"] and st["has_data"]
    live_only = tmp_path / "c.pbix"
    with zipfile.ZipFile(live_only, "w") as z:
        z.writestr("Report/Layout", "{}")
    st = data_status(live_only)
    assert not st["supported"] and not st["has_data"] and st["message"]


def test_cli(project, capsys):
    assert main(["clear-data", str(project / "SalesDemo.pbip"), "--no-backup"]) == 0
    out = capsys.readouterr().out
    assert "cache.abf" in out and "actualisation" in out
    assert main(["clear-data", str(project)]) == 0
    assert "déjà" in capsys.readouterr().out


def test_server_clear_data(project, tmp_path, monkeypatch):
    from pbicleaner.web.server import Handler

    monkeypatch.setattr("pbicleaner.web.server.STATE_DIR", tmp_path / "state")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(route, body):
        req = urllib.request.Request(base + route, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        d = post("/api/analyze", {"path": str(project)})
        assert d["data"]["has_data"] and d["data"]["size"] == 5000
        r = post("/api/clear-data", {"path": str(project), "backup": True})
        assert r["freed"] == 5000 and not r["status"]["has_data"]
        assert [b["kind"] for b in r["backups"]] == ["data"]
        post("/api/restore", {"backup": r["backup"]})
        assert post("/api/analyze", {"path": str(project)})["data"]["has_data"]
    finally:
        httpd.shutdown()


CT = ('<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="json" ContentType="" /><Override PartName="/Version" ContentType="" />'
      '<Override PartName="/DataModel" ContentType="" /><Override PartName="/SecurityBindings" ContentType="" />'
      '<Override PartName="/Report/Layout" ContentType="" /></Types>')
SCHEMA = {"name": "x", "compatibilityLevel": 1567, "model": {"tables": [{"name": "Sales",
          "columns": [{"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"}],
          "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"}, {"name": "Dead", "expression": "1"}]}]}}


def _fake_pbix(path):
    from test_pbix import _write_zip

    _write_zip(path, with_schema=False)
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("[Content_Types].xml", CT)
        z.writestr("Version", "1.28".encode("utf-16-le"))
        z.writestr("SecurityBindings", b"secret")
    return path


def test_pbit_from_open_pbix(tmp_path):
    from pbicleaner import analyze
    from pbicleaner.cleanup.data import pbit_from_live

    pbix = _fake_pbix(tmp_path / "Ventes.pbix")
    before = pbix.read_bytes()
    info = {"port": 51234, "pbix": str(pbix), "exe_dir": None}
    st = data_status(str(pbix), info)
    assert st["supported"] and st["size"] == len(b"\x00binary-xpress9")
    calls = []
    res = pbit_from_live(info, fetch=lambda port, exe: calls.append(port) or SCHEMA)
    out = Path(res["pbit"])
    assert calls == [51234] and out.name == "Ventes (sans données).pbit"
    assert pbix.read_bytes() == before  # the .pbix is never modified
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        ct = z.read("[Content_Types].xml").decode()
    assert {"DataModelSchema", "Report/Layout", "Version"} <= names
    assert not names & {"DataModel", "SecurityBindings"}
    assert 'PartName="/DataModelSchema"' in ct and "/SecurityBindings" not in ct and '"/DataModel"' not in ct
    # the template is a complete, analysable model + report
    res_pbit = analyze(out)
    assert res_pbit.project.model.source_format == "pbit"
    assert res_pbit.unused("measure") == ["measure:Sales[Dead]"]
    # a second export never overwrites the first
    again = pbit_from_live(info, fetch=lambda port, exe: SCHEMA)
    assert Path(again["pbit"]).name == "Ventes (sans données) 2.pbit" and out.exists()


def test_pbit_needs_the_pbix_file():
    from pbicleaner.cleanup.data import pbit_from_live

    with pytest.raises(DataError):
        pbit_from_live({"port": 1, "pbix": None}, fetch=lambda p, e: SCHEMA)
