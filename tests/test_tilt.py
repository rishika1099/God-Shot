"""Camera height and tilt: edit ops, interpolation, saved JSON, the guide camera and the prompt."""

from __future__ import annotations

import json
import math
from pathlib import Path

from godshot import geometry
from godshot.continuity import camera_items
from godshot.edit import apply_edit
from godshot.reshoot import _Cam, describe_shot, tilt_phrase
from godshot.schema import SceneV1


def test_level_maps_save_without_tilt_fields(scene_mock: SceneV1, tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    scene_mock.save(out)
    key = json.loads(out.read_text())["camera"]["track"][0]
    assert "height_m" not in key and "pitch_deg" not in key
    assert geometry.interp_tilt(scene_mock, 0.0) == (geometry.EYE_H, 0.0)


def test_set_tilt_applies_to_every_key_and_survives_save(scene_mock: SceneV1, tmp_path: Path) -> None:
    low = apply_edit(scene_mock, {"op": "set_tilt", "height_m": 0.4, "pitch_deg": 20})
    assert all(k.height_m == 0.4 and k.pitch_deg == 20 for k in low.camera.track)
    out = tmp_path / "s.json"
    low.save(out)
    assert SceneV1.load(out).camera.track[0].height_m == 0.4
    assert geometry.interp_camera_full(low, 1.0)[3:] == (0.4, 20.0)


def test_presets_keep_the_tilt(scene_mock: SceneV1) -> None:
    high = apply_edit(scene_mock, {"op": "set_tilt", "height_m": 2.4, "pitch_deg": -35})
    moved = apply_edit(high, {"op": "preset", "t0": 0, "t1": 2, "move": "arc_right", "amount": 40})
    assert all(k.height_m == 2.4 and k.pitch_deg == -35 for k in moved.camera.track)


def test_rotate_view_swings_camera_around_the_actor(scene_mock: SceneV1) -> None:
    rev = apply_edit(scene_mock, {"op": "rotate_view", "deg": 180})
    ax, ay, _, _ = geometry.interp_actor(scene_mock.actors[0], 0.0)
    c0, c1 = geometry.interp_camera(scene_mock, 0.0), geometry.interp_camera(rev, 0.0)
    assert math.isclose(geometry.distance(c0, (ax, ay)), geometry.distance(c1, (ax, ay)), abs_tol=1e-3)
    assert abs(abs(geometry.wrap180(c1[2] - c0[2])) - 180) < 1e-3
    # the actor is still in front of the reversed camera
    assert abs(geometry.bearing_deg(c1, (ax, ay)) - geometry.bearing_deg(c0, (ax, ay))) < 1e-3


def test_tilted_camera_projects_floor_lower_or_higher() -> None:
    floor_point = (0.0, 4.0, 0.0)
    level = _Cam((0.0, 0.0, 0.0), 60, 640, 360)
    down = _Cam((0.0, 0.0, 0.0, 1.5, -30.0), 60, 640, 360)
    up = _Cam((0.0, 0.0, 0.0, 1.5, 30.0), 60, 640, 360)
    v = lambda cam: cam.project(cam.to_cam(floor_point))[1]  # noqa: E731
    assert v(down) < v(level) < v(up)  # looking down brings the floor up the frame


def test_prompt_and_check_name_the_angle(scene_mock: SceneV1) -> None:
    assert tilt_phrase(1.5, 0) is None
    low = apply_edit(scene_mock, {"op": "set_tilt", "height_m": 0.4, "pitch_deg": 20})
    text = describe_shot(low, scene_orig=scene_mock)
    assert "low-angle" in text
    assert any("low-angle" in i for i in camera_items(scene_mock, low))
    assert "Camera height" not in describe_shot(scene_mock, scene_orig=scene_mock)
