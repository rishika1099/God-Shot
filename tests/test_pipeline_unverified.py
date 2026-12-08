"""Without an API key the pipeline keeps the round 0 map and skips the Decisions verify loop."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from godshot import config, extract, ingest, pipeline
from godshot.schema import SceneV1


def test_no_key_saves_round0_unverified(
    scene_mock: SceneV1, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)
    config.load_config.cache_clear()
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not really a video")
    monkeypatch.setattr(ingest, "upload", lambda c: "inline:" + str(c))
    monkeypatch.setattr(extract, "extract", lambda c: scene_mock)
    monkeypatch.setattr(pipeline, "run_loop", lambda *a, **k: pytest.fail("verify loop must not run"))
    out = tmp_path / "run"
    try:
        scene = pipeline.run(clip, out, render_reel=False)
    finally:
        config.load_config.cache_clear()
    assert "Not verified" in scene.model_notes
    assert SceneV1.load(out / "scene_r0.json") == SceneV1.load(out / "scene_final.json")
    assert json.loads((out / "loop_log.json").read_text()) == []
