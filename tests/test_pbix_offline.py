"""Model of a .pbix read from the file itself (no Power BI Desktop)."""
import os
import random
import zipfile
from pathlib import Path

import pytest

from pbix_fixture import make_pbix, xpress9_stream
from pbicleaner.loaders.pbix_model import _decompress, read_pbix_model
from pbicleaner.loaders.xpress9 import Decoder, Xpress9Error


def _roundtrip(payload: bytes) -> bytes:
    import io

    out = io.BytesIO()
    _decompress(memoryview(xpress9_stream(payload)), out)
    return out.getvalue()


def test_xpress9_literals_pointers_and_history():
    rnd = random.Random(7)
    words = [bytes(rnd.choice(b"abcdefgh") for _ in range(rnd.randint(3, 9))) for _ in range(40)]
    payload = b"".join(rnd.choice(words) for _ in range(2500))  # many back-references
    payload += b"z" * 1500 + bytes(rnd.randrange(256) for _ in range(600)) + b"xy" * 400  # long + overlapping runs
    assert _roundtrip(payload) == payload  # several chunks: history shared across them


def test_xpress9_rejects_corrupted_stream():
    raw = bytearray(xpress9_stream(b"hello hello hello hello"))
    raw[102 + 8] ^= 0xFF  # block magic
    with pytest.raises(Xpress9Error):
        Decoder().decompress(bytes(raw[102 + 8:]))


@pytest.fixture
def pbix(tmp_path):
    return make_pbix(tmp_path / "Ventes.pbix")


@pytest.mark.parametrize("compressed", [True, False])
def test_read_model(tmp_path, compressed):
    bim, sizes = read_pbix_model(make_pbix(tmp_path / f"m{compressed}.pbix", compressed))
    assert bim["compatibilityLevel"] == 1567
    model = bim["model"]
    assert model["culture"] == "fr-FR" and model["defaultPowerBIDataSourceVersion"] == "powerBI_V3"
    tables = {t["name"]: t for t in model["tables"]}
    assert set(tables) == {"Sales", "Product"}  # engine-internal H$ tables are left out
    sales = tables["Sales"]
    assert [c["name"] for c in sales["columns"]] == ["Amount", "ProductKey", "Old Col"]  # no RowNumber
    amount = sales["columns"][0]
    assert amount["dataType"] == "double" and amount["summarizeBy"] == "sum" and amount["formatString"] == "#,0.00"
    assert amount["annotations"] == [{"name": "SummarizationSetBy", "value": "Automatic"}]
    assert sales["partitions"][0]["source"] == {"type": "m", "expression": sales["partitions"][0]["source"]["expression"]}
    assert "Csv.Document" in sales["partitions"][0]["source"]["expression"]
    assert sales["partitions"][0]["mode"] == "import"
    assert [m["name"] for m in sales["measures"]] == ["Total", "Dead"]
    prod = {c["name"]: c for c in tables["Product"]["columns"]}
    assert prod["Name"]["sortByColumn"] == "Sort" and prod["Name"]["displayFolder"] == "Libellés"
    assert prod["Upper"] == {"name": "Upper", "type": "calculated", "isDataTypeInferred": True, "dataType": "string",
                             "expression": "UPPER([Name])", "summarizeBy": "none"}
    assert tables["Product"]["hierarchies"][0]["levels"] == [{"name": "Name", "ordinal": 0, "column": "Name"}]
    rel = model["relationships"][0]
    assert (rel["fromTable"], rel["fromColumn"], rel["toTable"], rel["toColumn"]) == ("Sales", "ProductKey", "Product", "ProductKey")
    assert model["roles"][0]["tablePermissions"][0]["filterExpression"] == '[Name] <> "X"'
    assert model["expressions"][0]["name"] == "Folder"
    assert model["annotations"][0]["name"] == "PBI_QueryOrder"
    assert sizes["column:Sales[Amount]"] == 1000 and sizes["table:Sales"] == 1000


def test_analyze_pbix_without_desktop(pbix):
    from pbicleaner import analyze

    res = analyze(pbix)
    assert res.project.model.source_format == "pbix"
    assert res.unused("measure") == ["measure:Sales[Dead]"]
    # Product's query is `Source = Sales` (whole table read): since the M analyzer
    # rewrite, every Sales column is protected, so Old Col is kept.
    assert "column:Sales[Old Col]" not in res.unused("column")
    assert "column:Product[Upper]" in res.unused("column")
    assert "column:Product[Sort]" not in res.unused("column")  # sort-by column of a used column
    assert not any(f.rule == "BROKEN_REFERENCE" for f in res.findings)
    assert not res.summary()["warnings"]


def test_unreadable_model_falls_back_to_report(tmp_path):
    from pbicleaner import analyze

    p = tmp_path / "bad.pbix"
    with zipfile.ZipFile(make_pbix(tmp_path / "ok.pbix")) as src, zipfile.ZipFile(p, "w") as dst:
        for n in src.namelist():
            dst.writestr(n, b"garbage" if n == "DataModel" else src.read(n))
    res = analyze(p)
    assert res.project.model is None and len(res.project.reports) == 1
    assert any("illisible" in w for w in res.summary()["warnings"])


def test_pbit_from_closed_pbix(pbix):
    from pbicleaner import analyze
    from pbicleaner.cleanup.data import data_status, pbit_from_pbix

    st = data_status(pbix)
    assert st["supported"] and st["has_data"] and st["size"] > 0
    before = pbix.read_bytes()
    res = pbit_from_pbix(pbix)
    out = Path(res["pbit"])
    assert out.name == "Ventes (sans données).pbit" and res["source"] == "fichier"
    assert pbix.read_bytes() == before
    with zipfile.ZipFile(out) as z:
        assert "DataModel" not in z.namelist() and "DataModelSchema" in z.namelist()
    r = analyze(out)
    assert r.project.model.source_format == "pbit" and r.unused("measure") == ["measure:Sales[Dead]"]


def test_live_failure_falls_back_to_file(pbix):
    from pbicleaner.cleanup.data import pbit_from_pbix
    from pbicleaner.loaders.live import LiveError

    def boom(port, exe):
        raise LiveError("PowerShell restreint")

    res = pbit_from_pbix(pbix, {"port": 1, "pbix": str(pbix)}, fetch=boom)
    assert res["source"] == "fichier" and Path(res["pbit"]).is_file()


@pytest.mark.skipif(not os.environ.get("PBICLEANER_REAL_PBIX"), reason="set PBICLEANER_REAL_PBIX=a.pbix;b.pbix")
def test_real_pbix_files():
    from pbicleaner import analyze

    for p in os.environ["PBICLEANER_REAL_PBIX"].split(os.pathsep):
        res = analyze(p)
        assert res.project.model is not None and res.project.model.tables, p
