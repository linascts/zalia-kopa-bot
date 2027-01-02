from datetime import date

import pytest


@pytest.fixture(autouse=True)
def cleanings_marked_from(monkeypatch, request):
    """Most tests are about something else than marking cleanings as done: there every stay's cleaning is
    charged, as it was before. `test_cleanings` has the real rule."""
    if "test_cleanings" not in request.node.nodeid:
        monkeypatch.setattr("zkbot.cleanings.FROM", date(2100, 1, 1))
