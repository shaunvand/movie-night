"""The tests run on the real IMDb table (python picks.py refresh) with an empty scratch ledger, never on your own."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import picks


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch, request):
    monkeypatch.setattr(picks, "LEDGER", tmp_path / "ledger.sqlite")
    monkeypatch.setattr(picks, "EPS_FILE", tmp_path / "episodes.json")
    picks.EPS_FILE.write_text("{}")
    if request.module.__name__ not in ("test_provider", "test_credits_find") and not picks.DB.exists():
        pytest.skip("no IMDb data: run python picks.py refresh")
