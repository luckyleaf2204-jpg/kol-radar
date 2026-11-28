import pytest


@pytest.fixture(autouse=True)
def _all_paper_plans(monkeypatch):
    """Tests exercise every paper plan; live, insiders.ncbot.ACTIVE limits which ones open (NC_PLANS)."""
    from insiders import ncbot
    monkeypatch.setattr(ncbot, "ACTIVE", frozenset(ncbot.CONFIGS))
