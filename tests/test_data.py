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
    assert st["kind"] == "pbix" and st["size"] == 1234 and not st["supported"] and st["message"]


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


def test_clear_live_pbix(tmp_path):
    from pbicleaner.cleanup.data import clear_live_data

    pbix = tmp_path / "Ventes.pbix"
    with zipfile.ZipFile(pbix, "w") as z:
        z.writestr("DataModel", b"y" * 777)
    calls = []
    info = {"port": 51234, "pbix": str(pbix), "exe_dir": None}
    st = data_status(str(pbix), info)
    assert st["supported"] and st["size"] == 777
    res = clear_live_data(info, clear=lambda port, exe: calls.append(port))
    assert calls == [51234] and res["freed"] == 777 and res["live"]
    assert Path(res["backup"]).is_file() and Path(res["backup"]).parent.name == "_pbicleaner_backups"
    assert pbix.is_file()  # the .pbix itself only changes when the user saves in Desktop
    res = clear_live_data(info, backup=False, clear=lambda port, exe: None)
    assert res["backup"] is None


def test_live_clear_script_uses_clearvalues():
    from pbicleaner.loaders import live

    assert "RefreshType]::ClearValues" in live._PS_CLEAR and "SaveChanges" in live._PS_CLEAR
