from pbicleaner.analysis.analyzer import analyze_project
from pbicleaner.loaders.bim import load_bim_dict
from pbicleaner.loaders.project import Project
from pbicleaner.loaders.report import load_report_dir


def test_bim_model_equivalent(sales_demo):
    bim = {
        "compatibilityLevel": 1567,
        "model": {
            "tables": [
                {"name": "Sales",
                 "columns": [{"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"},
                             {"name": "Unused", "dataType": "string", "sourceColumn": "Unused"},
                             {"name": "RowNumber-2662979B", "type": "rowNumber"}],
                 "measures": [{"name": "Total Sales", "expression": ["SUM(", "  Sales[Amount])"]}],
                 "partitions": [{"name": "p", "source": {"type": "m", "expression": "let x = 1 in x"}}]},
            ],
            "relationships": [],
        },
    }
    model = load_bim_dict(bim)
    assert "RowNumber-2662979B" not in model.tables["Sales"].columns
    assert model.tables["Sales"].measures["Total Sales"].expression == "SUM(\n  Sales[Amount])"
    rep = load_report_dir(sales_demo / "SalesDemo.Report")
    res = analyze_project(Project("mem", model, [rep]))
    assert "column:Sales[Unused]" in res.unused()
    assert "column:Sales[Amount]" not in res.unused()
