import json
import zipfile

from pbicleaner import analyze


def _write_zip(path, with_schema: bool):
    layout = {"sections": [{"name": "s1", "displayName": "P1", "visualContainers": [{"config": json.dumps({
        "name": "v1", "singleVisual": {"visualType": "card", "prototypeQuery": {
            "From": [{"Name": "s", "Entity": "Sales"}],
            "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Total"}}]}}})}]}]}
    schema = {"model": {"tables": [{"name": "Sales",
                                    "columns": [{"name": "Amount", "dataType": "decimal"}],
                                    "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"},
                                                 {"name": "Dead", "expression": "1"}]}]}}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Report/Layout", json.dumps(layout).encode("utf-16-le"))
        if with_schema:
            z.writestr("DataModelSchema", json.dumps(schema).encode("utf-16-le"))
        else:
            z.writestr("DataModel", b"\x00binary-xpress9")


def test_pbit_full_offline_analysis(tmp_path):
    p = tmp_path / "demo.pbit"
    _write_zip(p, with_schema=True)
    res = analyze(p)
    assert res.project.model.source_format == "pbit"
    assert res.unused("measure") == ["measure:Sales[Dead]"]


def test_pbix_report_only_with_guidance(tmp_path):
    p = tmp_path / "demo.pbix"
    _write_zip(p, with_schema=False)
    res = analyze(p)
    assert res.project.model is None
    assert any("save the file as PBIP" in w for w in res.summary()["warnings"])
    # without a model, report fields cannot be checked: no false "broken" errors
    assert not any(f.rule == "BROKEN_REFERENCE" for f in res.findings)
