from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def sales_demo() -> Path:
    return FIXTURES / "SalesDemo"


@pytest.fixture(scope="session")
def legacy_report() -> Path:
    return FIXTURES / "LegacyDemo.Report"


@pytest.fixture(scope="session")
def demo_result(sales_demo):
    from pbicleaner import analyze

    return analyze(sales_demo)
