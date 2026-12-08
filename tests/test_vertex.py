"""Omni on Vertex AI: client selection from config (S12). Offline: no network, no credentials."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from godshot import config
from godshot.config import get_client, get_model_client, load_config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    for k in ("GODSHOT_VERTEX_PROJECT", "GODSHOT_VERTEX_LOCATION"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)  # ignore a developer's .env
    for f in (load_config, get_client, get_model_client):
        f.cache_clear()
    yield
    for f in (load_config, get_client, get_model_client):
        f.cache_clear()


def test_defaults_keep_api_key_path(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    assert cfg.VERTEX_PROJECT == "" and cfg.VERTEX_LOCATION == "global"
    sentinel = object()
    monkeypatch.setattr(config, "get_client", lambda: sentinel)
    assert get_model_client() is sentinel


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
    client = get_model_client()
    assert client.kind == "vertex"
    assert seen == {
        "vertexai": True,
        "project": "my-course-project",
        "location": "global",
        "http_options": {"timeout": 600_000},
    }


def test_vertex_location_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GODSHOT_VERTEX_PROJECT", "p")
    monkeypatch.setenv("GODSHOT_VERTEX_LOCATION", "us-central1")
    seen: dict = {}
    from google import genai

    monkeypatch.setattr(genai, "Client", lambda **kw: seen.update(kw) or SimpleNamespace())
    get_model_client()
    assert seen["location"] == "us-central1"


def test_upload_on_vertex_is_inline_and_skips_files_api(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from godshot import ingest

    monkeypatch.setenv("GODSHOT_VERTEX_PROJECT", "p")
    monkeypatch.setattr(ingest, "get_client", lambda: pytest.fail("Files API must not be used on Vertex"))
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"\x00\x01video")
    uri = ingest.upload(clip)
    assert uri == f"{ingest.INLINE_PREFIX}{clip.resolve()}"
    part = ingest.video_part(uri, 4)
    assert part.inline_data.data == b"\x00\x01video" and part.inline_data.mime_type == "video/mp4"
    assert part.file_data is None and part.video_metadata.fps == 4


def test_inline_video_size_cap(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from godshot import ingest

    monkeypatch.setenv("GODSHOT_VERTEX_PROJECT", "p")
    monkeypatch.setattr(ingest, "INLINE_MAX_BYTES", 4)
    clip = tmp_path / "big.mp4"
    clip.write_bytes(b"0123456789")
    with pytest.raises(ingest.IngestError, match="20 MB"):
        ingest.upload(clip)


def test_video_part_keeps_files_api_uri() -> None:
    from godshot import ingest

    part = ingest.video_part("https://generativelanguage.googleapis.com/v1beta/files/abc", 2)
    assert part.file_data.file_uri.endswith("/files/abc") and part.inline_data is None
