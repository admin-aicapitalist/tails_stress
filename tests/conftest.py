import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def mock_report_path() -> Path:
    return FIXTURES / "benchmarks.mock.json"


@pytest.fixture
def mock_report(mock_report_path) -> dict:
    return json.loads(mock_report_path.read_text())


@pytest.fixture
def raw_report_path() -> Path:
    """An untrimmed report, for cross-checking against GuideLLM's own loader.

    The main fixture is trimmed to the fields the reader declares, which makes
    it unparseable by GuideLLM's strict pydantic model — so the cross-check
    needs a small complete report of its own.
    """
    return FIXTURES / "benchmarks.raw-small.json"


@pytest.fixture
def repo_scenario():
    root = Path(__file__).resolve().parents[1] / "scenarios"

    def _get(name: str) -> Path:
        return root / name

    return _get
