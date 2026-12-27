"""Most tests make agents with short made-up handles. Naming itself is tested in test_agent_names.py."""

import pytest


@pytest.fixture(autouse=True)
def _free_agent_names(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_AGENT_NAMES", "free")


@pytest.fixture(autouse=True)
def _full_answers(monkeypatch: pytest.MonkeyPatch):
    """Tools answer in full JSON here; how the answers read is tested in test_agent_view.py."""
    monkeypatch.setenv("KAM_TOOL_VIEW", "json")


@pytest.fixture(autouse=True)
def _blocked_sources(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """An invented dictionary that findings may not cite."""
    names = tmp_path_factory.mktemp("blocked") / "names.txt"
    names.write_text("# not to be cited\nÇınarşi\n", encoding="utf-8")
    monkeypatch.setenv("KAM_BLOCKED_SOURCES", str(names))
