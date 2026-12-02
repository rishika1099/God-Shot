"""Omni on Vertex AI: client selection from config (S12). Offline: no network, no credentials."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from godshot import config
from godshot.config import get_client, get_reshoot_client, load_config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    for k in ("GODSHOT_VERTEX_PROJECT", "GODSHOT_VERTEX_LOCATION"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)  # ignore a developer's .env
    for f in (load_config, get_client, get_reshoot_client):
        f.cache_clear()
    yield
    for f in (load_config, get_client, get_reshoot_client):
        f.cache_clear()


def test_defaults_keep_api_key_path(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    assert cfg.VERTEX_PROJECT == "" and cfg.VERTEX_LOCATION == "global"
    sentinel = object()
    monkeypatch.setattr(config, "get_client", lambda: sentinel)
    assert get_reshoot_client() is sentinel


def test_vertex_project_builds_vertex_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_VERTEX_PROJECT", "my-course-project")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    seen: dict = {}

    def fake_client(**kw):
        seen.update(kw)
        return SimpleNamespace(kind="vertex")

    from google import genai

    monkeypatch.setattr(genai, "Client", fake_client)
    client = get_reshoot_client()
    assert client.kind == "vertex"
    assert seen == {"vertexai": True, "project": "my-course-project", "location": "global"}


def test_vertex_location_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_VERTEX_PROJECT", "p")
    monkeypatch.setenv("GODSHOT_VERTEX_LOCATION", "us-central1")
    seen: dict = {}
    from google import genai

    monkeypatch.setattr(genai, "Client", lambda **kw: seen.update(kw) or SimpleNamespace())
    get_reshoot_client()
    assert seen["location"] == "us-central1"
