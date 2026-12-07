"""Routes of the web version (webapp/pbicleaner_web.py), run here with regular CPython."""
import importlib.util
import json
import shutil
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "SalesDemo"


@pytest.fixture()
def web(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("pbicleaner_web", ROOT / "webapp" / "pbicleaner_web.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "WORK", tmp_path / "work")
    monkeypatch.setattr(mod, "OUT", tmp_path / "out")
    return mod


def call(web, route, body=None):
    out = json.loads(web.handle(route, json.dumps(body or {})))
    assert "error" not in out, out
    return out


def drop_zip(web, tmp_path):
    z = tmp_path / "SalesDemo.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for f in FIXTURE.rglob("*"):
            if f.is_file():
                zf.write(f, f"SalesDemo/{f.relative_to(FIXTURE).as_posix()}")
    root = Path(web.new_session())
    shutil.copy(z, root / z.name)
    return call(web, "/api/_prepare", {"display": z.name})["path"]


def test_zip_is_found_and_analysed(web, tmp_path):
    path = drop_zip(web, tmp_path)
    assert path.endswith("SalesDemo.pbip")
    payload = call(web, "/api/analyze", {"path": path})
    assert payload["display"] == "SalesDemo.zip"
    assert payload["summary"]["objects"]["measure"]["unused"] == 4


def test_export_returns_a_file(web, tmp_path):
    path = drop_zip(web, tmp_path)
    call(web, "/api/analyze", {"path": path})
    out = call(web, "/api/export", {"path": path, "format": "xlsx"})
    assert out["name"].endswith(".xlsx") and Path(out["__file__"]).stat().st_size > 1000


def test_optimise_then_download_without_backups(web, tmp_path):
    path = drop_zip(web, tmp_path)
    payload = call(web, "/api/analyze", {"path": path})
    sel = payload["default_selection"]
    res = call(web, "/api/execute", {"path": path, "delete": sel["delete"], "hide": sel["hide"]})
    assert res["validation"]["ok"] and not res.get("rolled_back")
    out = call(web, "/api/download", {"path": path})
    names = zipfile.ZipFile(out["__file__"]).namelist()
    assert "SalesDemo/SalesDemo.pbip" in names
    assert not any("_pbicleaner_backups" in n for n in names)
    assert call(web, "/api/analyze", {"path": path})["backups"]


def test_zip_slip_is_refused(web, tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../../evil.pbip", "{}")
    root = Path(web.new_session())
    shutil.copy(z, root / z.name)
    out = json.loads(web.handle("/api/_prepare", json.dumps({"display": "evil.zip"})))
    assert "refusé" in out["error"]
    assert not (tmp_path / "evil.pbip").exists()


def test_nothing_to_analyse(web, tmp_path):
    root = Path(web.new_session())
    (root / "notes.txt").write_text("x")
    out = json.loads(web.handle("/api/_prepare", "{}"))
    assert "Aucun rapport Power BI" in out["error"]
