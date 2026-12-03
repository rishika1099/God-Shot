"""Continuity sheet, take checks, check-and-retry, rate-limit fallback, look transfer (no network)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from godshot import continuity as cont
from godshot import llm, lookmatch, reshoot
from godshot.config import load_config
from godshot.schema import SceneV1

MOCK = Path(__file__).resolve().parent.parent / "mocks" / "scene_mock.json"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

SHEET = {
    "people": [
        {
            "who": "the man in the red hoodie",
            "design": "long hooked nose, narrow skull, gaunt and stooped",
            "face_and_hair": "short grey hair",
            "wardrobe": [{"item": "red hoodie", "how_worn": "hood up"}],
            "holds": "a mug",
        }
    ],
    "setting": "a small kitchen",
    "weather": "steam drifting from a kettle",
    "visibility": "light haze",
    "atmosphere_over_time": [
        {"t0": 4.0, "t1": 99.0, "description": "steam thickens"},
        {"t0": 0.0, "t1": 4.0, "description": "air clear"},
        {"t0": 1.0, "t1": 2.0, "description": "  "},
    ],
    "lighting": "soft window light",
    "palette": "warm, low contrast",
    "texture": "light film grain",
    "must_keep": ["his hood is up", "steam in the air", " ", "he holds a mug", "warm light"],
}


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GODSHOT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("GODSHOT_MODEL_FALLBACKS", "fb-1,fb-2")
    monkeypatch.delenv("GODSHOT_OFFLINE", raising=False)
    load_config.cache_clear()
    yield tmp_path / "cache"
    load_config.cache_clear()


def _client(fn):
    return SimpleNamespace(models=SimpleNamespace(generate_content=fn))


class RateLimited(Exception):
    code = 429


# --------------------------------------------------------------------------- llm fallback


def test_generate_json_falls_back_on_429(cache: Path) -> None:
    tried = []

    def gen(model, contents, config):
        tried.append(model)
        if model != "fb-2":
            raise RateLimited("429 RESOURCE_EXHAUSTED")
        return SimpleNamespace(text='{"ok": 1}')

    data, used = llm.generate_json("main", ["x"], {"type": "object"}, client=_client(gen))
    assert data == {"ok": 1} and used == "fb-2" and tried == ["main", "fb-1", "fb-2"]


def test_generate_json_raises_other_errors_at_once(cache: Path) -> None:
    tried = []

    def gen(model, contents, config):
        tried.append(model)
        raise ValueError("400 INVALID_ARGUMENT")

    with pytest.raises(ValueError):
        llm.generate_json("main", ["x"], {}, client=_client(gen))
    assert tried == ["main"]


def test_generate_json_all_busy(cache: Path) -> None:
    def gen(model, contents, config):
        raise RuntimeError("RESOURCE_EXHAUSTED: quota")

    with pytest.raises(llm.AllModelsBusy):
        llm.generate_json("main", ["x"], {}, client=_client(gen))
    assert llm.model_chain("fb-1") == ["fb-1", "fb-2"]  # no duplicates


def test_unreadable_reply_moves_on_and_text_calls_fall_back(cache: Path) -> None:
    def gen(model, contents, config):
        if model == "main":
            return SimpleNamespace(text='{"version": "1.0", "visib')  # cut off mid-string
        return SimpleNamespace(text='{"ok": 2}')

    assert llm.generate_json("main", ["x"], {}, client=_client(gen)) == ({"ok": 2}, "fb-1")

    def gen_text(model, contents, config):
        if model == "main":
            raise RateLimited("429")
        return SimpleNamespace(text="" if model == "fb-1" else "  the view  ")

    assert llm.generate_text("main", ["x"], client=_client(gen_text)) == ("the view", "fb-2")


# --------------------------------------------------------------------------- the sheet


@pytest.fixture
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("clip")
    return reshoot.render_blockout(SceneV1.load(MOCK), d / "mock_001.mp4", fps=8, size=(320, 180))


@needs_ffmpeg
def test_extract_sheet_cleans_and_caches(clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from godshot import ingest

    calls = {"gen": 0}

    def gen(model, contents, config):
        calls["gen"] += 1
        assert config.response_mime_type == "application/json"
        return SimpleNamespace(text=json.dumps(SHEET))

    monkeypatch.setattr(ingest, "upload", lambda c: f"inline:{c}")
    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    scene = SceneV1.load(MOCK)
    sheet = cont.extract_sheet(clip, scene)
    assert sheet is not None and sheet.version == cont.SHEET_VERSION
    spans = sheet.atmosphere_over_time
    assert [s.description for s in spans] == ["air clear", "steam thickens"]  # sorted, blank dropped
    assert spans[-1].t1 == scene.clip.duration_s  # clamped to the clip
    assert sheet.must_keep == ["his hood is up", "steam in the air", "he holds a mug", "warm light"]
    assert cont.extract_sheet(clip, scene) == sheet and calls["gen"] == 1  # cached


@needs_ffmpeg
def test_extract_sheet_skips_an_incomplete_reply(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from godshot import ingest

    tried = []

    def gen(model, contents, config):
        tried.append(model)
        if model == "fb-1":
            return SimpleNamespace(text=json.dumps(SHEET))
        return SimpleNamespace(text=json.dumps({"weather": "a very long ramble", "must_keep": []}))

    monkeypatch.setattr(ingest, "upload", lambda c: f"inline:{c}")
    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    sheet = cont.extract_sheet(clip, SceneV1.load(MOCK))
    assert sheet is not None and sheet.visibility == "light haze" and tried[-1] == "fb-1"


@needs_ffmpeg
def test_extract_sheet_failure_returns_none(clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from godshot import ingest

    def gen(model, contents, config):
        raise RateLimited("429")

    monkeypatch.setattr(ingest, "upload", lambda c: f"inline:{c}")
    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    assert cont.extract_sheet(clip, SceneV1.load(MOCK)) is None


def test_sheet_prompt_and_round_trip(tmp_path: Path) -> None:
    sheet = cont.ContinuitySheet.model_validate(
        {**SHEET, "atmosphere_over_time": [{"t0": 2.0, "t1": 4.0, "description": "steam thickens"}]}
    )
    text = cont.sheet_prompt(sheet, time_scale=2.0, identity_refs=True)
    assert "hood up" in text and "Holds: a mug" in text and "FACE and HAIR" in text
    assert "ATMOSPHERE AND LOOK" in text and "1.0s to 2.0s: steam thickens" in text  # times scaled
    assert "- steam in the air" in text
    own = cont.sheet_prompt(sheet, people_text="the man: bald, no hoodie")
    assert "bald, no hoodie" in own and "hood up" not in own.split("ATMOSPHERE")[0]
    assert cont.ContinuitySheet.load(sheet.save(tmp_path / "s.json")) == sheet


@needs_ffmpeg
def test_check_take_scores_items(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = {}

    def gen(model, contents, config):
        seen["n_images"] = sum(1 for c in contents if not isinstance(c, str))
        return SimpleNamespace(
            text=json.dumps(
                {
                    "items": [
                        {"item": "his hood is up", "kept": True},
                        {"item": "steam in the air", "kept": False, "seen": "clear air"},
                    ],
                    "fix": "Fill the air with steam.",
                }
            )
        )

    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    res = cont.check_take(clip, clip, sheet, tmp_path / "chk", k=4)
    assert res["score"] == 0.5 and res["kept"] == 1 and res["fix"] == "Fill the air with steam."
    assert seen["n_images"] == 5 + 4  # original frames + take frames
    assert (tmp_path / "chk" / "continuity_check.json").exists()
    assert cont.check_take(clip, clip, cont.ContinuitySheet(), tmp_path / "c2") is None  # nothing to check


def test_check_take_adds_extra_items(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = {}

    def gen(model, contents, config):
        seen["prompt"] = next(c for c in contents if isinstance(c, str))
        return SimpleNamespace(text=json.dumps({"items": [], "fix": ""}))

    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    res = cont.check_take(clip, clip, sheet, tmp_path / "chk", k=2, extra_items=["Camera angle: X"])
    assert "- Camera angle: X" in seen["prompt"] and "not a lookalike" in seen["prompt"]
    assert res["n"] == len(sheet.must_keep) + len(cont.identity_items(sheet)) + 1


def test_identity_items_and_design_in_prompt() -> None:
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    items = cont.identity_items(sheet)
    assert items[0].startswith("Same character as the original, not a lookalike: the man in the red hoodie")
    assert "long hooked nose" in items[0] and "light film grain" in items[1]
    assert "Character design: long hooked nose" in cont.sheet_prompt(sheet)
    old = cont.ContinuitySheet.model_validate({**SHEET, "people": [{"who": "x"}], "texture": ""})
    assert cont.identity_items(old) == []  # sheets written before `design` still load and check


def _solo(cam: tuple[float, float, float], facing: float) -> SceneV1:
    d = json.loads(Path(MOCK).read_text())
    a = d["actors"][0]
    a["track"] = [{"t": 0.0, "mmss": "00:00.000", "x": 0.0, "y": 3.0, "facing_deg": facing, "visible": True}]
    d["actors"] = [a]
    d["camera"]["track"] = [{"t": 0.0, "mmss": "00:00.000", "x": cam[0], "y": cam[1], "yaw_deg": cam[2]}]
    return SceneV1.model_validate(d)


def test_camera_items_name_the_new_side() -> None:
    orig = _solo((0.0, 0.0, 0.0), 180.0)  # facing the camera
    assert cont.camera_items(orig, orig) == []  # same view: nothing to check
    left = _solo((-2.0, 3.0, -90.0), 180.0)  # camera at x=-2 looking +x: their right when they face -y
    items = [i for i in cont.camera_items(orig, left) if "NOT in the shot" not in i]
    assert len(items) == 1 and "profile from their right side" in items[0] and "showed them front" in items[0]
    assert "the the" not in " ".join(cont.camera_items(orig, left))
    back = _solo((0.0, 6.0, 180.0), 180.0)
    assert "from behind" in cont.camera_items(orig, back)[0]
    away = _solo((0.0, 0.0, 180.0), 180.0)  # camera turned away: no view line, but the person is named
    assert all("NOT in the shot" in i for i in cont.camera_items(orig, away))
    assert any("red hoodie is NOT in the shot" in i for i in cont.camera_items(orig, away))


# --------------------------------------------------------------------------- re-shoot wiring


def _fake_gen(clip: Path, prompts: list[str]):
    def fake(ref_bytes, prompt, out, **kw):
        prompts.append(prompt)
        Path(out).write_bytes(clip.read_bytes())
        return Path(out)

    return fake


@needs_ffmpeg
def test_reshoot_uses_sheet_in_prompt(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, prompts))
    scene = SceneV1.load(MOCK)
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    out = reshoot.reshoot(clip, scene, scene, tmp_path / "r.mp4", duration="2s", continuity=sheet)
    meta = json.loads((reshoot.work_dir_for(out) / "reshoot.json").read_text())
    assert "ATMOSPHERE AND LOOK" in prompts[0] and "hood up" in prompts[0]
    assert meta["continuity"]["visibility"] == "light haze" and meta["look_match"] is None
    path = sheet.save(tmp_path / "sheet.json")  # a path works too
    reshoot.reshoot(clip, scene, scene, tmp_path / "r2.mp4", duration="2s", continuity=str(path))
    assert "steam in the air" in prompts[1]


@needs_ffmpeg
def test_reshoot_checked_retries_with_fix(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, prompts))
    scores = iter([0.5, 1.0])

    def fake_check(orig, take, sheet, work_dir, **kw):
        s = next(scores)
        return {
            "score": s,
            "kept": int(s * 2),
            "n": 2,
            "items": [],
            "fix": "" if s == 1.0 else "ADD STEAM NOW",
        }

    monkeypatch.setattr(cont, "check_take", fake_check)
    scene = SceneV1.load(MOCK)
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    r = reshoot.reshoot_checked(
        clip, scene, scene, tmp_path / "out", continuity=sheet, retries=3, duration="2s"
    )
    assert [t["score"] for t in r["takes"]] == [0.5, 1.0]  # stopped once it passed
    assert r["best_take"] == 2 and Path(r["video"]).exists()
    assert "ADD STEAM NOW" not in prompts[0] and "ADD STEAM NOW" in prompts[1]
    assert (tmp_path / "out" / "continuity.json").exists()
    assert json.loads((tmp_path / "out" / "reshoot_checked.json").read_text())["best_take"] == 2


@needs_ffmpeg
def test_reshoot_checked_retries_any_failed_item_without_checker_fix(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, prompts))
    items = [{"item": "fog fills the air.", "kept": False}, {"item": "hood down", "kept": True}]
    monkeypatch.setattr(
        cont, "check_take", lambda *a, **k: {"score": 0.9, "kept": 9, "n": 10, "items": items, "fix": ""}
    )
    scene = SceneV1.load(MOCK)
    sheet = cont.ContinuitySheet.model_validate(SHEET)
    r = reshoot.reshoot_checked(
        clip, scene, scene, tmp_path / "o", continuity=sheet, retries=1, duration="2s"
    )
    assert len(r["takes"]) == 2  # 0.9 is not enough: an item failed
    assert "Make each one true from the first frame to the last: fog fills the air." in prompts[1]
    assert r["best_take"] == 1  # same score: the first take wins


@needs_ffmpeg
def test_reshoot_checked_without_sheet_makes_one_take(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, prompts))
    monkeypatch.setattr(cont, "extract_sheet", lambda *a, **k: None)
    scene = SceneV1.load(MOCK)
    r = reshoot.reshoot_checked(clip, scene, scene, tmp_path / "out", retries=2, duration="2s")
    assert len(r["takes"]) == 1 and r["score"] is None and r["continuity"] is None


# --------------------------------------------------------------------------- look transfer


def _video(path: Path, frames: list[np.ndarray], fps: int = 8) -> Path:
    h, w = frames[0].shape[:2]
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for f in frames:
        vw.write(cv2.cvtColor(f, cv2.COLOR_RGB2BGR))
    vw.release()
    return path


def _scene_frame(contrast: float, bars: int = 0, w: int = 320, h: int = 180) -> np.ndarray:
    x = np.linspace(0, 1, w)[None, :, None]
    y = np.linspace(0, 1, h)[:, None, None]
    pattern = 0.5 + contrast * (np.sin(x * 20) * np.cos(y * 12))
    rgb = np.clip(np.repeat(pattern, 3, axis=2) * 255, 0, 255).astype(np.uint8)
    if bars:
        rgb[:bars] = 0
        rgb[-bars:] = 0
    return rgb


def test_active_box_finds_letterbox() -> None:
    frames = [_scene_frame(0.3, bars=20)]
    y0, y1, x0, x1 = lookmatch.active_box(frames)
    assert (y0, y1, x0, x1) == (20, 160, 0, 320)
    assert lookmatch.active_box([np.zeros((50, 50, 3), np.uint8)]) == (0, 50, 0, 50)  # all black: keep all


def test_keep_factors_only_add_haze() -> None:
    k = lookmatch.keep_factors(np.array([0.2, 0.2, 0.2]), np.array([0.1, 0.3, 0.0]))
    assert k.tolist() == pytest.approx([0.5, 1.0, lookmatch.MIN_KEEP])
    img = np.full((4, 4, 3), 0.2, np.float32)
    air = np.array([1.0, 1.0, 1.0], np.float32)
    assert lookmatch.add_haze(img, 1.0, air) is img
    out = lookmatch.add_haze(img, 0.5, air)
    assert out[0, 0, 0] == pytest.approx(0.6)
    depth = np.zeros((4, 4), np.float32)
    depth[:, 2:] = 1.0  # right half far
    hazed = lookmatch.add_haze(img, 0.5, air, depth)
    assert hazed[0, 3, 0] > hazed[0, 0, 0] > 0.2  # far gets more haze, near still some


@needs_ffmpeg
def test_match_look_adds_haze_to_a_clear_take(tmp_path: Path) -> None:
    orig = _video(tmp_path / "orig.mp4", [_scene_frame(0.08, bars=20) for _ in range(12)])
    take = _video(tmp_path / "take.mp4", [_scene_frame(0.35) for _ in range(12)])
    stats = lookmatch.match_look(orig, take, tmp_path / "out.mp4", use_depth=False)
    assert stats["haze"]["added"] and stats["letterbox"][0] > 0
    o = lookmatch.read_frames(tmp_path / "out.mp4")[0]
    before = lookmatch.contrast(lookmatch.read_frames(take)[0][0].astype(np.float32) / 255)
    after = lookmatch.contrast(o[0].astype(np.float32) / 255)
    assert after < 0.6 * before


@needs_ffmpeg
def test_match_look_leaves_a_hazier_take_alone(tmp_path: Path) -> None:
    orig = _video(tmp_path / "orig.mp4", [_scene_frame(0.35) for _ in range(12)])
    take = _video(tmp_path / "take.mp4", [_scene_frame(0.08) for _ in range(12)])
    stats = lookmatch.match_look(orig, take, tmp_path / "out.mp4", use_depth=False, color=False, grain=False)
    assert not stats["haze"]["added"] and min(stats["haze"]["keep"]) == 1.0


@needs_ffmpeg
def test_reshoot_look_match_failure_keeps_raw(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, []))

    def boom(*a, **k):
        raise RuntimeError("bad video")

    monkeypatch.setattr(lookmatch, "match_look", boom)
    scene = SceneV1.load(MOCK)
    out = reshoot.reshoot(clip, scene, scene, tmp_path / "r.mp4", duration="2s", look_match=True)
    assert out.exists()
    assert json.loads((reshoot.work_dir_for(out) / "reshoot.json").read_text())["look_match"] is None


def _textured(sigma: float, glow: float = 0.0, w: int = 320, h: int = 180) -> np.ndarray:
    rng = np.random.default_rng(1)
    img = np.full((h, w, 3), 0.2, np.float32)
    img[40:140, 60:260] = rng.uniform(0.1, 0.5, (100, 200, 1))  # detail
    img[70:110, 140:180] = 1.0  # a light
    img = lookmatch.soften(img, sigma)
    return lookmatch.add_bloom(img, glow)


def test_softness_blurs_a_crisper_take_only() -> None:
    orig, take = [_textured(2.0)], [_textured(0.0)]
    sg, so, st = lookmatch.pick_softness(orig, take)
    assert st > so and sg > 0
    assert lookmatch.sharpness(lookmatch.soften(take[0], sg)) <= so * 1.1
    assert lookmatch.pick_softness(take, orig)[0] == 0.0  # never sharpens


def test_bloom_adds_glow_only_when_original_glows_more() -> None:
    orig, take = [_textured(0.0, glow=0.5)], [_textured(0.0)]
    bs, go, gt = lookmatch.pick_bloom(orig, take)
    assert go > gt and bs > 0
    assert lookmatch.pick_bloom(take, orig)[0] == 0.0


def test_guide_real_footage_and_warning(tmp_path: Path) -> None:
    from godshot import reproject

    g = tmp_path / "reprojected.mp4"
    assert reproject.guide_real_footage(g) is None  # no stats: unknown, no warning
    g.with_suffix(".stats.json").write_text(json.dumps({"real_footage": 0.04, "frames": 10}))
    assert reproject.guide_real_footage(g) == 0.04
    assert "only 4% of the guide" in reshoot.invented_warning(0.04)
    assert reshoot.invented_warning(0.6) == "" and reshoot.invented_warning(None) == ""


def test_omni_waits_and_retries_when_rate_limited(
    cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = []

    def fake_call(*a, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise reshoot.OmniBusy("ended with status=failed: ['too_many_requests: Resource exhausted']")
        return b"video"

    monkeypatch.setattr(reshoot, "_omni_call", fake_call)
    monkeypatch.setattr(reshoot.time, "sleep", lambda s: None)
    out = reshoot.generate_video([b"x"], "p", tmp_path / "v.mp4")
    assert out.read_bytes() == b"video" and len(calls) == 3

    def other(*a, **kw):
        raise reshoot.OmniError("prohibited_content")

    monkeypatch.setattr(reshoot, "_omni_call", other)
    with pytest.raises(reshoot.OmniError, match="prohibited"):
        reshoot.generate_video([b"y"], "p2", tmp_path / "w.mp4")


def test_camera_items_name_what_a_reverse_leaves_out() -> None:
    orig = _solo((0.0, 0.0, 0.0), 180.0)
    obj = orig.objects[0].model_copy(update={"center": (0.0, 5.0), "visual_description": "The service door"})
    orig.objects = [obj]
    rev = _solo((0.0, 4.5, 180.0), 180.0)  # between the person and the door, looking back
    rev.objects = [obj]
    items = cont.camera_items(orig, rev)
    assert "Camera angle: the service door is NOT in the shot (it is behind or beside the new camera)." in (
        items
    )
    assert not any("person" in i and "NOT in the shot" in i for i in items)  # the person is still in view
    name = cont._short_name("The slender young man with short dark hair and light beige long-sleeved shirt")
    assert not name.lower().startswith("the ") and not name.endswith(" and") and len(name) <= 60


def test_face_refs_crop_each_person(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scene = SceneV1.load(MOCK)
    reply = {
        "faces": [
            {"person": 0, "frame": 2, "box": [100, 200, 600, 500]},
            {"person": 0, "frame": 3, "box": [0, 0, 900, 900]},  # second box for the same person: ignored
            {"person": 9, "frame": 1, "box": [0, 0, 500, 500]},  # no such person
        ]
    }

    def gen(model, contents, config):
        return SimpleNamespace(text=json.dumps(reply))

    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    faces = cont.face_refs(clip, scene, tmp_path / "faces")
    assert [f.name for f in faces] == [f"face_{scene.actors[0].id}.jpg"]
    from PIL import Image

    assert max(Image.open(faces[0]).size) == 768  # small crops are scaled up for the generator

    def boom(model, contents, config):
        raise RuntimeError("down")

    monkeypatch.setattr(cont, "get_model_client", lambda: _client(boom))
    assert cont.face_refs(clip, scene, tmp_path / "f2", model="other") == []  # never blocks a re-shoot


@needs_ffmpeg
def test_reshoot_checked_uses_face_refs(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(reshoot, "generate_video", _fake_gen(clip, prompts))
    face = tmp_path / "face.jpg"
    shutil.copyfile(reshoot.reference_images(clip, SceneV1.load(MOCK), tmp_path / "r")[0], face)
    monkeypatch.setattr(cont, "face_refs", lambda *a, **k: [face])
    seen = {}

    def fake_check(orig, take, sheet, work_dir, **kw):
        seen["faces"] = kw.get("faces")
        return {"score": 1.0, "kept": 1, "n": 1, "items": [], "fix": ""}

    monkeypatch.setattr(cont, "check_take", fake_check)
    scene = SceneV1.load(MOCK)
    r = reshoot.reshoot_checked(
        clip, scene, scene, tmp_path / "out", continuity=cont.ContinuitySheet.model_validate(SHEET),
        duration="2s",
    )  # fmt: skip
    assert seen["faces"] == [face] and r["faces"] == [str(face)]
    meta = json.loads((reshoot.work_dir_for(Path(r["takes"][0]["video"])) / "reshoot.json").read_text())
    assert meta["identity_refs"] == [str(face)] and "close-ups for the FACE" in prompts[0]


def test_extract_sheet_trusts_shot_closeups_for_clothes(
    clip: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from godshot import ingest

    prompts = []

    def gen(model, contents, config):
        prompts.append(next(c for c in contents if isinstance(c, str)))
        return SimpleNamespace(text=json.dumps(SHEET))

    monkeypatch.setattr(ingest, "upload", lambda c: f"inline:{c}")
    monkeypatch.setattr(cont, "get_model_client", lambda: _client(gen))
    scene = SceneV1.load(MOCK)
    still = reshoot.reference_images(clip, scene, tmp_path / "r")[0]
    cont.extract_sheet(clip, scene, shot_closeups=[still])
    assert "cut from THIS shot" in prompts[-1] and "trust them over the labels" in prompts[-1]
    assert "be wrong about clothes" in prompts[-1]
    cont.extract_sheet(clip, scene, identity_refs=[still])
    assert "face and hair only" in prompts[-1] and "THIS shot show" not in prompts[-1]
    assert "this wins over any other description" in cont.sheet_prompt(
        cont.ContinuitySheet.model_validate(SHEET)
    )
