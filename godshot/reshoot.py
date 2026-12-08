"""Omni re-shoot from an EDITED scene + conformance check against that edit.

Spec: S12 (.claude/specs/S12*.md) — owner: Prajesh.

Status: the Omni generation core (`generate_video`) and the map-exact guide video (`render_blockout`)
are built; `scripts/omni_spike.py` / `scripts/blockout_spike.py` use them.
`describe_shot`, `reshoot` and `conformance` wait on S06/S09 (and S02 for motion comparison).
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from godshot import geometry
from godshot.cache import cached
from godshot.config import get_model_client, load_config
from godshot.schema import SceneV1, mmss
from godshot.wan_vace import WanError

BACKENDS = ("omni", "wan_vace")

log = logging.getLogger(__name__)

AI_LABEL = "AI-generated re-shoot"
# Tasks whose output length + aspect come from the input video (verified for `edit`; VERIFY upscale).
_DURATION_FROM_INPUT = {"edit", "upscale"}
MAX_REFS = 6
# Omni output length. `edit` takes its length from the guide video: 12 s verified live (2026-11-21); the docs
# say ≤ 15 s per output (VERIFY above 12 s). Text→video durations are "5s"–"8s" (models.md).
OMNI_EDIT_MAX_S = 15.0
TEXT_MIN_S, TEXT_MAX_S = 5, 8
# How long to wait for one Omni generation (GODSHOT_OMNI_TIMEOUT_S). Usually 50 to 120 s, but under load
# takes ran past 300 s and then completed, so a 300 s limit threw away work that would have succeeded.
OMNI_TIMEOUT_S = 600.0
OMNI_POLL_S = 5.0

# Interaction statuses (google-genai 3.6.1, types/interactions/interaction.py).
_DONE = {"completed"}
_FAILED = {"failed", "cancelled", "incomplete", "budget_exceeded", "requires_action"}


class OmniError(RuntimeError):
    """Omni generation failed, timed out, or returned no video."""


class OmniBusy(OmniError):
    """Omni is rate limited (429 / too_many_requests / RESOURCE_EXHAUSTED); worth waiting and retrying."""


OMNI_BUSY_WAITS_S = (30.0, 60.0, 120.0)


def _is_busy(text: str) -> bool:
    t = text.lower()
    return "too_many_requests" in t or "resource_exhausted" in t or "429" in t or "resource exhausted" in t


# --------------------------------------------------------------------------- Omni core


def _image_block(jpeg: bytes) -> dict[str, Any]:
    return {"type": "image", "mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}


def _status(interaction: Any) -> str:
    return str(getattr(interaction, "status", "") or "").lower()


def omni_timeout_s() -> float:
    try:
        return float(os.environ.get("GODSHOT_OMNI_TIMEOUT_S", OMNI_TIMEOUT_S))
    except ValueError:
        return OMNI_TIMEOUT_S


def _wait(client: Any, interaction: Any, timeout_s: float, poll_s: float) -> Any:
    deadline = time.monotonic() + timeout_s
    while _status(interaction) not in _DONE:
        status = _status(interaction)
        if status in _FAILED:
            errors = [
                f"{getattr(e, 'code', '?')}: {getattr(e, 'message', e)}"
                for e in getattr(interaction, "errors", None) or []
            ]
            err = OmniBusy if _is_busy(" ".join(errors)) else OmniError
            raise err(f"Omni interaction {interaction.id} ended with status={status}: {errors}")
        if time.monotonic() > deadline:
            raise OmniError(f"Omni interaction {interaction.id} not done after {timeout_s:.0f} s ({status})")
        time.sleep(poll_s)
        interaction = client.interactions.get(id=interaction.id)
    return interaction


def _video_bytes(client: Any, interaction: Any) -> bytes:
    """Pull the first video out of the interaction's model_output steps (inline data or a URI)."""
    for step in getattr(interaction, "steps", None) or []:
        if getattr(step, "type", None) != "model_output":
            continue
        if getattr(step, "error", None):
            raise OmniError(f"Omni model_output error: {step.error}")
        for block in getattr(step, "content", None) or []:
            if getattr(block, "type", None) != "video":
                continue
            data = getattr(block, "data", None)
            if data:
                return data if isinstance(data, bytes) else base64.b64decode(data)
            uri = getattr(block, "uri", None)
            if uri:
                # VERIFY: files.download accepts a generated-video URI string.
                return client.files.download(file=uri)
    kinds = [
        (getattr(s, "type", None), [getattr(b, "type", None) for b in getattr(s, "content", None) or []])
        for s in getattr(interaction, "steps", None) or []
    ]
    raise OmniError(f"no video in Omni response (steps: {kinds})")


def _omni_call(
    refs: Sequence[bytes],
    prompt: str,
    params: dict[str, str],
    timeout_s: float,
    poll_s: float,
    guide: bytes | None = None,
    task: str | None = None,
) -> bytes:
    cfg = load_config()
    client = get_model_client()
    t0 = time.perf_counter()
    blocks: list[dict[str, Any]] = []
    if guide is not None:
        blocks.append(
            {"type": "video", "mime_type": "video/mp4", "data": base64.b64encode(guide).decode("ascii")}
        )
    blocks += [*(_image_block(r) for r in refs), {"type": "text", "text": prompt}]
    kwargs: dict[str, Any] = {}
    if task:
        kwargs["generation_config"] = {
            "video_config": {"task": task}
        }  # text_to_video|image_to_video|reference_to_video|edit|…
    interaction = client.interactions.create(
        model=cfg.MODEL_RESHOOT,
        input=blocks,
        response_format={"type": "video", "delivery": "inline", **params},
        background=True,
        **kwargs,
    )
    interaction = _wait(client, interaction, timeout_s, poll_s)
    video = _video_bytes(client, interaction)
    log.info("Omni %s: %.1f s, %d KB", cfg.MODEL_RESHOOT, time.perf_counter() - t0, len(video) // 1024)
    return video


def generate_video(
    refs: Sequence[bytes],
    prompt: str,
    out: Path,
    duration: str = "5s",
    resolution: str = "360p",
    aspect_ratio: str = "16:9",
    guide: bytes | None = None,
    task: str | None = None,
    timeout_s: float | None = None,
    poll_s: float = OMNI_POLL_S,
) -> Path:
    """Reference JPEGs (≤ 6) + text [+ guide video] → Omni video saved to `out`.

    `guide`: an mp4 whose camera motion Omni should keep (e.g. `render_blockout` output) with
    `task="edit"`. Cached by (guide + refs + model + prompt + params + task).
    Generations take ~25–90 s; never call this live on stage (use the cache / pre-rendered files).
    """
    if not refs or len(refs) > MAX_REFS:
        raise ValueError(f"need 1..{MAX_REFS} reference images, got {len(refs)}")
    params = {"duration": duration, "resolution": resolution, "aspect_ratio": aspect_ratio}
    if task in _DURATION_FROM_INPUT:
        # API 400s: "Duration / Aspect ratio cannot be set in response format for edit task."
        params.pop("duration")
        params.pop("aspect_ratio")
    key: list[bytes | str] = [*refs, load_config().MODEL_RESHOOT, prompt, json.dumps(params, sort_keys=True)]
    if guide is not None or task:  # keep old cache keys valid for plain image→video calls
        key += [guide or b"", task or ""]

    def call() -> bytes:
        for wait in (*OMNI_BUSY_WAITS_S, None):
            try:
                return _omni_call(
                    refs, prompt, params, timeout_s or omni_timeout_s(), poll_s, guide=guide, task=task
                )
            except Exception as e:
                busy = isinstance(e, OmniBusy) or (not isinstance(e, OmniError) and _is_busy(str(e)))
                if not busy or wait is None:
                    raise
                log.warning("Omni is rate limited (429); waiting %.0f s and trying again", wait)
                time.sleep(wait)
        raise AssertionError("unreachable")

    video = cached(key, call, kind="omni")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(video)
    return out


# --------------------------------------------------------------------------- blockout (guide video)

WALL_H = 2.6
CAM_H = 1.5
NEAR = 0.05
# Object heights (room units) by type: (z_bottom, z_top). Unknown types are 1 unit tall boxes.
OBJ_Z: dict[str, tuple[float, float]] = {
    "door": (0.0, 2.1), "window": (0.9, 2.1), "table": (0.0, 0.75), "desk": (0.0, 0.75),
    "chair": (0.0, 0.9), "sofa": (0.0, 0.8), "couch": (0.0, 0.8), "bed": (0.0, 0.6),
    "shelf": (0.0, 1.8), "bookshelf": (0.0, 1.8), "cabinet": (0.0, 1.6), "machine": (0.0, 2.0),
    "lamp": (0.0, 1.6), "counter": (0.0, 0.95),
}  # fmt: skip
ACTOR_BODY = (0.5, 0.35, 1.65)  # width, depth, height
ACTOR_HEAD = 0.28


def _hex(c: str, default: tuple[int, int, int] = (150, 150, 150)) -> tuple[int, int, int]:
    c = (c or "").lstrip("#")
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)) if len(c) == 6 else default
    except ValueError:
        return default


def _shade(rgb: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(v * k))) for v in rgb)  # type: ignore[return-value]


class _Cam:
    """Pinhole camera looking along yaw (same convention as geometry.py). `pose` is (x, y, yaw) for a level
    camera at eye height (CAM_H), or (x, y, yaw, height, pitch_deg) with pitch > 0 looking up."""

    def __init__(self, pose: Sequence[float], hfov: float, w: int, h: int) -> None:
        x, y, yaw = pose[0], pose[1], pose[2]
        height = float(pose[3]) if len(pose) > 3 else CAM_H
        p = math.radians(float(pose[4])) if len(pose) > 4 else 0.0
        r = math.radians(yaw)
        lx, ly = -math.sin(r), math.cos(r)
        self.pos = (x, y, height)
        self.fwd = (math.cos(p) * lx, math.cos(p) * ly, math.sin(p))
        self.up = (-math.sin(p) * lx, -math.sin(p) * ly, math.cos(p))
        self.right = (math.cos(r), math.sin(r), 0.0)
        self.w, self.h = w, h
        self.f = (w / 2) / math.tan(math.radians(hfov) / 2)

    def to_cam(self, p: tuple[float, float, float]) -> tuple[float, float, float]:
        d = (p[0] - self.pos[0], p[1] - self.pos[1], p[2] - self.pos[2])
        return (
            d[0] * self.right[0] + d[1] * self.right[1],
            d[0] * self.up[0] + d[1] * self.up[1] + d[2] * self.up[2],
            d[0] * self.fwd[0] + d[1] * self.fwd[1] + d[2] * self.fwd[2],
        )

    def project(self, c: tuple[float, float, float]) -> tuple[float, float]:
        return (self.w / 2 + self.f * c[0] / c[2], self.h / 2 - self.f * c[1] / c[2])


def _clip_near(poly: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Sutherland–Hodgman against the plane z_cam = NEAR (keep the part in front of the camera)."""
    out: list[tuple[float, float, float]] = []
    for i, cur in enumerate(poly):
        prev = poly[i - 1]
        cin, pin = cur[2] >= NEAR, prev[2] >= NEAR
        if cin != pin:
            f = (NEAR - prev[2]) / (cur[2] - prev[2])
            out.append(tuple(prev[k] + f * (cur[k] - prev[k]) for k in range(3)))  # type: ignore[arg-type]
        if cin:
            out.append(cur)
    return out


def _box_faces(cx: float, cy: float, w: float, d: float, rot_deg: float, z0: float, z1: float):
    r = math.radians(rot_deg)
    ux, uy = math.cos(r), math.sin(r)  # local x axis
    vx, vy = -math.sin(r), math.cos(r)  # local y axis
    corners = [
        (cx + sx * w / 2 * ux + sy * d / 2 * vx, cy + sx * w / 2 * uy + sy * d / 2 * vy)
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    faces = [
        [(*corners[i], z0), (*corners[(i + 1) % 4], z0), (*corners[(i + 1) % 4], z1), (*corners[i], z1)]
        for i in range(4)
    ]
    faces.append([(*c, z1) for c in corners])  # top
    return faces


def _limb_faces(
    p0: tuple[float, float, float], p1: tuple[float, float, float], half: float = 0.055
) -> list[list[tuple[float, float, float]]]:
    """3D prism faces connecting two 3D points (e.g. shoulder → elbow or elbow → fist)."""
    dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    ln = math.sqrt(dx * dx + dy * dy + dz * dz)
    if ln < 1e-4:
        return []
    ax, ay, az = dx / ln, dy / ln, dz / ln
    ref = (0.0, 0.0, 1.0) if abs(az) < 0.9 else (1.0, 0.0, 0.0)
    ux, uy, uz = ay * ref[2] - az * ref[1], az * ref[0] - ax * ref[2], ax * ref[1] - ay * ref[0]
    ul = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
    ux, uy, uz = ux / ul * half, uy / ul * half, uz / ul * half
    vx, vy, vz = (ay * uz - az * uy) / half, (az * ux - ax * uz) / half, (ax * uy - ay * ux) / half
    vx, vy, vz = vx * half, vy * half, vz * half

    def ring(p: tuple[float, float, float]) -> list[tuple[float, float, float]]:
        return [
            (p[0] - ux - vx, p[1] - uy - vy, p[2] - uz - vz),
            (p[0] + ux - vx, p[1] + uy - vy, p[2] + uz - vz),
            (p[0] + ux + vx, p[1] + uy + vy, p[2] + uz + vz),
            (p[0] - ux + vx, p[1] - uy + vy, p[2] - uz + vz),
        ]

    r0, r1 = ring(p0), ring(p1)
    faces = [[r0[i], r0[(i + 1) % 4], r1[(i + 1) % 4], r1[i]] for i in range(4)]
    faces.append(r1)
    return faces


def _lerp3(
    a: tuple[float, float, float], b: tuple[float, float, float], f: float
) -> tuple[float, float, float]:
    f = max(0.0, min(1.0, f))
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


def _actor_arm_pose(
    actor_desc: str, t: float, beats: Sequence[dict[str, Any]] | None
) -> (
    tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
    ]
    | None
):
    """Return (r_elbow, r_hand, l_elbow, l_hand) in actor-local (right, forward, up) offsets from the
    actor's center at shoulder height, driven by timestamped performance beats."""
    if not beats:
        return None
    ad = actor_desc.lower()
    words = {w for w in ad.split() if len(w) >= 4}
    active: dict[str, Any] | None = None
    for b in beats:
        t0, t1 = float(b.get("t0", 0.0)), float(b.get("t1", 0.0))
        if t0 - 0.15 <= t <= t1 + 0.15:
            who = str(b.get("who", "")).lower()
            if not words or who in ad or ad in who or any(w in who for w in words):
                active = b
                break
    re, rh = (0.31, 0.04, -0.26), (0.31, 0.08, -0.52)
    le, lh = (-0.31, 0.04, -0.26), (-0.31, 0.08, -0.52)
    if active is None:
        return re, rh, le, lh
    t0, t1 = float(active.get("t0", 0.0)), float(active.get("t1", 0.0))
    u = max(0.0, min(1.0, (t - t0) / max(0.1, t1 - t0)))
    act = str(active.get("action", "")).lower()
    if any(k in act for k in ("punch", "slam", "smash", "hit", "strike", "bang", "fist")):
        le, lh = (-0.30, 0.24, -0.18), (-0.22, 0.48, -0.34)
        up_e, up_h = (0.44, -0.08, 0.26), (0.36, -0.02, 0.62)
        down_e, down_h = (0.28, 0.34, -0.08), (0.14, 0.64, -0.44)
        rec_e, rec_h = (0.34, 0.26, 0.02), (0.22, 0.50, -0.28)
        if u < 0.45:
            f = u / 0.45
            re, rh = _lerp3((0.32, 0.16, -0.16), up_e, f), _lerp3((0.26, 0.34, -0.28), up_h, f)
        elif u < 0.78:
            f = (u - 0.45) / 0.33
            re, rh = _lerp3(up_e, down_e, f), _lerp3(up_h, down_h, f)
        else:
            f = (u - 0.78) / 0.22
            re, rh = _lerp3(down_e, rec_e, f), _lerp3(down_h, rec_h, f)
    elif any(k in act for k in ("cover", "forehead", "eyes", "face")):
        re, rh = (0.32, 0.22, 0.04), (0.06, 0.26, 0.28)
    elif any(k in act for k in ("recoil", "raise", "lift", "wave", "upward")):
        re, rh = (0.38, 0.24, 0.14), (0.28, 0.36, 0.42)
    elif any(k in act for k in ("lean", "hold", "rest", "reach", "grab", "point", "type", "laptop")):
        re, rh = (0.30, 0.24, -0.18), (0.20, 0.48, -0.34)
        le, lh = (-0.30, 0.24, -0.18), (-0.20, 0.48, -0.34)
    return re, rh, le, lh


def _blockout_frame(
    scene: SceneV1,
    t: float,
    w: int,
    h: int,
    colors: dict[str, str] | None = None,
    beats: Sequence[dict[str, Any]] | None = None,
) -> Image.Image:
    cam = _Cam(geometry.interp_camera_full(scene, t), scene.camera.hfov_deg, w, h)
    img = Image.new("RGB", (w, h), (28, 30, 34))
    draw = ImageDraw.Draw(img)
    polys: list[tuple[float, list[tuple[float, float]], tuple[int, int, int], tuple[int, int, int]]] = []

    walls: list[tuple[float, list[tuple[float, float]], tuple[int, int, int], tuple[int, int, int]]] = []

    def add(world_poly, fill, outline=None, layer=None) -> None:
        cpoly = _clip_near([cam.to_cam(p) for p in world_poly])
        if len(cpoly) >= 3:
            depth = sum(c[2] for c in cpoly) / len(cpoly)
            target = polys if layer is None else layer
            target.append((depth, [cam.project(c) for c in cpoly], fill, outline or _shade(fill, 0.6)))

    outline = [tuple(p) for p in scene.room.outline] or [(-5, -1), (5, -1), (5, 10), (-5, 10)]
    # floor + 1-unit grid (drawn first, always behind everything else)
    floor = _clip_near([cam.to_cam((x, y, 0.0)) for x, y in outline])
    if len(floor) >= 3:
        draw.polygon([cam.project(c) for c in floor], fill=(70, 72, 78))
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    for gx in range(math.floor(min(xs)), math.ceil(max(xs)) + 1):
        seg = _clip_near([cam.to_cam((gx, min(ys), 0.0)), cam.to_cam((gx, max(ys), 0.0))])
        if len(seg) == 2:
            draw.line([cam.project(c) for c in seg], fill=(92, 95, 102), width=1)
    for gy in range(math.floor(min(ys)), math.ceil(max(ys)) + 1):
        seg = _clip_near([cam.to_cam((min(xs), gy, 0.0)), cam.to_cam((max(xs), gy, 0.0))])
        if len(seg) == 2:
            draw.line([cam.project(c) for c in seg], fill=(92, 95, 102), width=1)
    # walls: split into ~1.2m vertical bays with alternating subtle grey shades so Omni sees clear
    # background parallax and optical flow during orbits/pans instead of a blank flat wall
    for w_idx, ((x0, y0), (x1, y1)) in enumerate(zip(outline, outline[1:] + outline[:1], strict=True)):
        seg_len = math.hypot(x1 - x0, y1 - y0)
        bays = max(1, min(12, round(seg_len / 1.2)))
        for b in range(bays):
            f0, f1 = b / bays, (b + 1) / bays
            bx0, by0 = x0 + (x1 - x0) * f0, y0 + (y1 - y0) * f0
            bx1, by1 = x0 + (x1 - x0) * f1, y0 + (y1 - y0) * f1
            tone = (176, 178, 184) if (w_idx + b) % 2 == 0 else (154, 158, 166)
            add(
                [(bx0, by0, 0.0), (bx1, by1, 0.0), (bx1, by1, WALL_H), (bx0, by0, WALL_H)],
                tone,
                (118, 122, 130),
                layer=walls,
            )
    # objects
    for o in scene.objects:
        z0, z1 = OBJ_Z.get(o.type.lower(), (0.0, 1.0))
        base = _hex((colors or {}).get(o.id, o.color))
        for k, face in enumerate(
            _box_faces(
                o.center[0], o.center[1], max(o.size[0], 0.1), max(o.size[1], 0.1), o.rotation_deg, z0, z1
            )
        ):
            add(face, _shade(base, 1.15 if k == 4 else 0.85 + 0.05 * k))
    # actors: body box + head box, oriented by facing_deg (distinct front face vs dark back-of-head hair)
    for a in scene.actors:
        ax, ay, facing, visible = geometry.interp_actor(a, t)
        if not visible:
            continue
        base = _hex((colors or {}).get(a.id, a.color), (231, 76, 60))
        bw, bd, bh = ACTOR_BODY
        body_shade = (0.62, 0.85, 1.05, 0.85, 1.1)  # back, right, front, left, top
        for k, face in enumerate(_box_faces(ax, ay, bw, bd, facing, 0.0, bh)):
            add(face, _shade(base, body_shade[k]))
        head_cols = (
            (52, 40, 32),  # k=0 back (hair)
            (210, 176, 146),  # k=1 right side
            (238, 206, 174),  # k=2 front (face)
            (210, 176, 146),  # k=3 left side
            (52, 40, 32),  # k=4 top (hair)
        )
        for k, face in enumerate(_box_faces(ax, ay, ACTOR_HEAD, ACTOR_HEAD, facing, bh, bh + ACTOR_HEAD)):
            add(face, head_cols[k])
        # Small dark eyes/visor patch slightly proud of the front (+y) head face so Omni reads front vs back
        r = math.radians(facing)
        ux, uy = math.cos(r), math.sin(r)
        vx, vy = -math.sin(r), math.cos(r)
        hw, fd = ACTOR_HEAD * 0.32, ACTOR_HEAD * 0.5 + 0.008
        z0, z1 = bh + ACTOR_HEAD * 0.48, bh + ACTOR_HEAD * 0.72
        p_l = (ax - hw * ux + fd * vx, ay - hw * uy + fd * vy)
        p_r = (ax + hw * ux + fd * vx, ay + hw * uy + fd * vy)
        add([(*p_r, z0), (*p_l, z0), (*p_l, z1), (*p_r, z1)], (36, 36, 42), (36, 36, 42))
        # Articulated 3D arms + fists driven by timestamped performance beats (shows punches, gestures)
        arm_pose = _actor_arm_pose(a.visual_description, t, beats)
        if arm_pose is not None:
            re, rh, le, lh = arm_pose
            sz = bh - 0.12
            for sx, e_off, h_off in ((bw * 0.52, re, rh), (-bw * 0.52, le, lh)):
                p_sh = (ax + sx * ux, ay + sx * uy, sz)
                p_el = (ax + e_off[0] * ux + e_off[1] * vx, ay + e_off[0] * uy + e_off[1] * vy, sz + e_off[2])
                p_ha = (ax + h_off[0] * ux + h_off[1] * vx, ay + h_off[0] * uy + h_off[1] * vy, sz + h_off[2])
                for f_poly in _limb_faces(p_sh, p_el, half=0.06):
                    add(f_poly, _shade(base, 0.92))
                for f_poly in _limb_faces(p_el, p_ha, half=0.052):
                    add(f_poly, (220, 184, 150))
                for f_poly in _box_faces(
                    p_ha[0], p_ha[1], 0.13, 0.13, facing, p_ha[2] - 0.065, p_ha[2] + 0.065
                ):
                    add(f_poly, (236, 200, 168))

    # The camera is inside the room, so every wall is behind every object: walls first, then objects
    # and actors by depth (painter's algorithm, far → near).
    for _, pts, fill, line in [*sorted(walls, key=lambda p: -p[0]), *sorted(polys, key=lambda p: -p[0])]:
        draw.polygon(pts, fill=fill, outline=line)
    return img


def render_blockout(
    scene: SceneV1,
    out: Path,
    fps: int = 24,
    size: tuple[int, int] = (640, 360),
    t0: float = 0.0,
    t1: float | None = None,
    colors: dict[str, str] | None = None,
    time_scale: float = 1.0,
    beats: Sequence[dict[str, Any]] | None = None,
) -> Path:
    """Grey-box previs of `scene` filmed along its EXACT camera track (x, y, yaw, hfov), as an mp4.

    Every frame comes straight from the scene numbers via the same pinhole convention as geometry.py,
    so this is the guide video that makes an Omni re-shoot follow the edited map.
    """
    t1 = scene.clip.duration_s if t1 is None else t1
    if t1 <= t0:
        raise ValueError(f"need t1 > t0, got {t0}..{t1}")
    w, h = size
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, round((t1 - t0) / time_scale * fps))  # time_scale > 1 plays the scene faster to fit
    proc = subprocess.Popen(
        [
            shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )  # fmt: skip
    assert proc.stdin is not None
    try:
        for i in range(n):
            frame = _blockout_frame(scene, t0 + i / fps * time_scale, w, h, colors, beats=beats)
            proc.stdin.write(frame.tobytes())
    finally:
        proc.stdin.close()
        err = proc.stderr.read().decode() if proc.stderr else ""
        if proc.wait() != 0:
            raise OmniError(f"ffmpeg failed writing blockout: {err.strip()[-300:]}")
    return out


# --------------------------------------------------------------------------- shot description (map → words)

# Named colours for the blockout ↔ prompt mapping ("the green box is the green wooden door").
_PALETTE: dict[str, str] = {
    "red": "#d62828", "orange": "#f77f00", "yellow": "#f6d02f", "green": "#2a9d3a", "blue": "#2364aa",
    "purple": "#7b2cbf", "pink": "#ff70a6", "cyan": "#1fb5c9", "brown": "#7f5539", "white": "#f1f1f1",
}  # fmt: skip
_NAMED: dict[str, tuple[int, int, int]] = {
    **{k: _hex(v) for k, v in _PALETTE.items()},
    "gold": (201, 162, 39), "grey": (128, 128, 128), "black": (25, 25, 25),
}  # fmt: skip


def color_name(hex_color: str) -> str:
    """Nearest plain colour name for a hex colour (used to tell Omni which box is which thing)."""
    rgb = _hex(hex_color)
    return min(_NAMED, key=lambda n: sum((a - b) ** 2 for a, b in zip(_NAMED[n], rgb, strict=True)))


def blockout_palette(scene: SceneV1) -> dict[str, str]:
    """entity id → blockout colour, keeping each entity's own colour unless two share a colour name."""
    used: set[str] = set()
    out: dict[str, str] = {}
    for e in [*scene.actors, *scene.objects]:
        name = color_name(e.color)
        if name in used or name in ("grey", "black"):  # grey/black vanish against the grey-box room
            name = next(n for n in _PALETTE if n not in used)
            out[e.id] = _PALETTE[name]
        else:
            out[e.id] = e.color
        used.add(name)
    return out


def _third(sx: float) -> str:
    return "on the left" if sx < 0.36 else "on the right" if sx > 0.64 else "in the centre"


def _lens(hfov: float) -> str:
    return "a wide-angle lens" if hfov >= 75 else "a long lens" if hfov < 45 else "a normal lens"


def _metres(d: float) -> str:
    return f"about {max(0.5, round(abs(d) * 2) / 2):g} m"


def _entities(scene: SceneV1, t: float) -> list[tuple[str, tuple[float, float], bool]]:
    rows = []
    for a in scene.actors:
        x, y, _, vis = geometry.interp_actor(a, t)
        rows.append((a.visual_description, (x, y), vis))
    rows += [(o.visual_description, (o.center[0], o.center[1]), True) for o in scene.objects]
    return rows


def _framing(scene: SceneV1, t: float, limit: int = 3) -> str:
    cam = geometry.interp_camera(scene, t)
    hfov = scene.camera.hfov_deg
    seen = [
        (
            abs(geometry.screen_x(cam, p, hfov) - 0.5),
            desc,
            geometry.screen_x(cam, p, hfov),
            geometry.distance(cam, p),
        )
        for desc, p, vis in _entities(scene, t)
        if vis and geometry.in_view(cam, p, hfov)
    ]
    if not seen:
        return "none of the named things are in frame"
    seen.sort()
    return "; ".join(f"{d} {_third(sx)}, {_metres(dist)} away" for _, d, sx, dist in seen[:limit])


def _subject(scene: SceneV1, t: float) -> str:
    cam = geometry.interp_camera(scene, t)
    best = min(
        _entities(scene, t)[: max(1, len(scene.actors))] if scene.actors else _entities(scene, t),
        key=lambda e: abs(geometry.bearing_deg(cam, e[1])),
    )
    return best[0]


def _segments(scene: SceneV1, dur: float) -> list[tuple[float, float, str, str]]:
    segs = [
        (m.t0, min(m.t1, dur), m.translation, m.rotation) for m in scene.camera.motion_segments if m.t0 < dur
    ]
    if not segs:  # no labelled segments: infer one from the track
        mo = geometry.camera_motion(scene, 0.0, dur)
        tr = "dolly_in" if mo["forward"] > 0.3 else "dolly_out" if mo["forward"] < -0.3 else "static"
        rot = "pan_left" if mo["dyaw"] > 8 else "pan_right" if mo["dyaw"] < -8 else "none"
        segs = [(0.0, dur, tr, rot)]
    return segs


def _move(scene: SceneV1, t0: float, t1: float, tr: str, rot: str) -> str:
    mo = geometry.camera_motion(scene, t0, t1)
    dyaw = mo["dyaw"]
    if tr in ("arc_left", "arc_right"):
        side = "left" if tr == "arc_left" else "right"
        who = _subject(scene, (t0 + t1) / 2)
        return f"orbits about {abs(dyaw):.0f}° to the {side} around {who}, keeping them centred"
    parts = []
    if tr in ("dolly_in", "dolly_out") or abs(mo["forward"]) > 0.3:
        parts.append(f"moves {'forward' if mo['forward'] >= 0 else 'backward'} {_metres(mo['forward'])}")
    if tr in ("truck_left", "truck_right") or abs(mo["lateral"]) > 0.3:
        parts.append(f"slides to the {'right' if mo['lateral'] >= 0 else 'left'} {_metres(mo['lateral'])}")
    if tr == "handheld_drift":
        parts.append("drifts gently, handheld")
    if rot != "none" or abs(dyaw) > 8:
        parts.append(f"pans {'left' if dyaw >= 0 else 'right'} about {abs(dyaw):.0f}°")
    return " and ".join(parts) if parts else "holds still"


def _enter_leave(scene: SceneV1, t0: float, t1: float) -> list[str]:
    hfov = scene.camera.hfov_deg
    c0, c1 = geometry.interp_camera(scene, t0), geometry.interp_camera(scene, t1)
    notes = []
    for (desc, p0, v0), (_, p1, v1) in zip(_entities(scene, t0), _entities(scene, t1), strict=True):
        was, now = v0 and geometry.in_view(c0, p0, hfov), v1 and geometry.in_view(c1, p1, hfov)
        if not was and now:
            edge = "left" if geometry.bearing_deg(c0, p0) > 0 else "right"
            notes.append(f"{desc} comes into view from the {edge} edge")
        elif was and not now:
            edge = "left" if geometry.bearing_deg(c1, p1) > 0 else "right"
            notes.append(f"{desc} leaves the frame on the {edge}")
    return notes


def _actor_motion(scene: SceneV1, dur: float) -> list[str]:
    _, _, yaw = geometry.interp_camera(scene, 0.0)
    th = math.radians(yaw)
    fwd, right = (-math.sin(th), math.cos(th)), (math.cos(th), math.sin(th))
    lines = []
    for a in scene.actors:
        x0, y0, _, _ = geometry.interp_actor(a, 0.0)
        x1, y1, _, _ = geometry.interp_actor(a, dur)
        dx, dy = x1 - x0, y1 - y0
        lat, fw = dx * right[0] + dy * right[1], dx * fwd[0] + dy * fwd[1]
        if math.hypot(lat, fw) < 0.4:
            lines.append(f"{a.visual_description} keeps the same spot on the floor")
        elif abs(lat) >= abs(fw):
            lines.append(
                f"{a.visual_description} walks from {'left to right' if lat > 0 else 'right to left'}"
            )
        else:
            lines.append(f"{a.visual_description} walks {'away from' if fw > 0 else 'toward'} the camera")
    return lines


def shot_facts(scene: SceneV1, duration_s: float | None = None) -> dict[str, Any]:
    """Deterministic, geometry-derived facts about the shot (the source for every prompt)."""
    dur = min(duration_s or scene.clip.duration_s, scene.clip.duration_s)
    segs = [
        {"t0": a, "t1": b, "mmss0": mmss(a)[:5], "mmss1": mmss(b)[:5], "move": _move(scene, a, b, tr, rot),
         "events": _enter_leave(scene, a, b)}
        for a, b, tr, rot in _segments(scene, dur)
        if b > a
    ]  # fmt: skip
    return {
        "duration_s": round(dur, 2),
        "lens": _lens(scene.camera.hfov_deg),
        "start": _framing(scene, 0.0),
        "end": _framing(scene, dur),
        "segments": segs,
        "actors": _actor_motion(scene, dur),
    }


SHOT_RULES = (
    "One continuous, fluid 24fps Steadicam shot, no cuts or slideshow transitions. Keep each person's "
    "identity, hair, and outfit strictly separate (never transfer props, gauntlets, or clothing between "
    "people), following every camera angle, move, and pose in the input video."
)


# With S14 directing, the base prompt carries only camera + positions; the director owns the performance
# (and may change it on request), so the base must not insist the acting stays identical.
SHOT_RULES_DIRECTED = (
    "One continuous shot, no cuts. Keep the room and the people's faces identical to the reference images."
)


def _fov_line(hfov: float, orig_hfov: float | None) -> str | None:
    if orig_hfov is None or abs(hfov - orig_hfov) < 2:
        return None
    feel = "tighter framing, like zooming in" if hfov < orig_hfov else "wider framing, like zooming out"
    return f"Lens: a {hfov:.0f}° horizontal field of view instead of the original {orig_hfov:.0f}° ({feel})."


def tilt_phrase(height: float, pitch: float) -> str | None:
    """Plain words for a camera height and tilt, or None for a level camera at about eye height."""
    if abs(pitch) < 8 and abs(height - geometry.EYE_H) < 0.5:
        return None
    if height >= 2.0 and pitch <= -55:
        return "a top-down overhead shot looking straight down at the floor"
    if pitch <= -8 or height >= 2.0:
        return f"a high-angle shot from about {height:.1f} m up, tilted down about {abs(pitch):.0f}°"
    if pitch >= 8 or height <= 1.0:
        return f"a low-angle shot from about {height:.1f} m off the floor, tilted up about {abs(pitch):.0f}°"
    return f"the camera at about {height:.1f} m, tilted {'up' if pitch > 0 else 'down'} {abs(pitch):.0f}°"


def _tilt_line(scene: SceneV1, scene_orig: SceneV1 | None) -> str | None:
    """Camera height/tilt instruction when the edited map raises, lowers or tilts the camera."""
    dur = scene.clip.duration_s
    hs = [geometry.interp_tilt(scene, dur * i / 4) for i in range(5)]
    height, pitch = hs[2]
    phrase = tilt_phrase(height, pitch)
    if phrase is None:
        return None
    if scene_orig is not None:
        oh, op = geometry.interp_tilt(scene_orig, min(dur / 2, scene_orig.clip.duration_s))
        if abs(oh - height) < 0.3 and abs(op - pitch) < 5:
            return None
    look = (
        "people loom above the lens, the ceiling or sky shows behind their heads"
        if pitch > 0
        else ("we look down on the people's heads and shoulders and see much more of the floor")
    )
    return f"Camera height: {phrase} ({look}). Hold this height and tilt for the whole shot."


def _beat_lines(beats: list[dict[str, Any]], time_scale: float) -> list[str]:
    return [
        f"{mmss(b['t0'] / time_scale)[:8]}–{mmss(b['t1'] / time_scale)[:8]}: {b['who']} {b['action']}"
        for b in beats
    ]


def _actor_view_side(cam: tuple[float, float, float], ax: float, ay: float, facing_deg: float) -> str:
    """Is the camera looking at the actor's front, back, or side profile?"""
    dx, dy = cam[0] - ax, cam[1] - ay
    dist = math.hypot(dx, dy)
    if dist < 1e-4:
        return "front"
    r = math.radians(facing_deg)
    fwd = (-math.sin(r), math.cos(r))
    dot = (dx * fwd[0] + dy * fwd[1]) / dist
    if dot < -0.35:
        return "back"
    if dot > 0.35:
        return "front"
    return "side"


def _visible_object_ids(scene: SceneV1, dur: float) -> set[str]:
    """Object IDs that appear inside the edited camera's FOV at least once during the shot."""
    if not scene.objects or dur <= 0:
        return {o.id for o in scene.objects}
    samples = [dur * i / 8 for i in range(9)]
    hfov = scene.camera.hfov_deg
    vis: set[str] = set()
    for t in samples:
        cam = geometry.interp_camera(scene, t)
        for o in scene.objects:
            if geometry.in_view(cam, (o.center[0], o.center[1]), hfov):
                vis.add(o.id)
    return vis


def _camera_angle_shift_notes(
    scene: SceneV1, scene_orig: SceneV1 | None, dur: float
) -> tuple[list[str], bool]:
    """Detect large camera angle shifts (e.g. Side 90° / Reverse 180°) vs scene_orig and list
    original background objects that are now BEHIND THE CAMERA so Omni rotates the room instead of
    just moving the actor in front of the old background."""
    if scene_orig is None or dur <= 0:
        return [], False
    samples = [dur * i / 8 for i in range(9)]
    diffs = sorted(
        abs(
            geometry.wrap180(
                geometry.interp_camera(scene, t)[2]
                - geometry.interp_camera(scene_orig, min(t, scene_orig.clip.duration_s))[2]
            )
        )
        for t in samples
    )
    med_diff = diffs[len(diffs) // 2]
    if med_diff < 70.0:
        return [], False
    vis_ids = _visible_object_ids(scene, dur)
    hidden = [o.visual_description for o in scene.objects if o.id not in vis_ids]
    kind = "180° REVERSE ANGLE" if med_diff >= 135.0 else f"NEW {med_diff:.0f}° ANGLE"
    msg = (
        f"{kind}: Camera moved ~{med_diff:.0f}° to a new side of the room. Rotate the ENTIRE room "
        "background — never reuse the original background or just reposition the person."
    )
    if hidden:
        msg += f" BEHIND CAMERA (DO NOT DRAW): {'; '.join(hidden)}."
    if med_diff >= 110.0:
        msg += (
            " FROM FRAME 0 (00:00.0), props already face the person (only the dark outer back lid of an "
            "open laptop faces the camera — NEVER start with the green screen facing camera or flip it!)."
        )
    return [msg], True


def _viewpoint_notes(
    scene: SceneV1, dur: float, time_scale: float = 1.0, scene_orig: SceneV1 | None = None
) -> tuple[list[str], bool]:
    """Explicitly state whether the camera sees each actor's front, back, or side — ALWAYS matching
    the 2D map & 3D blockout orientation (`facing_deg`) so text never contradicts the blockout."""
    if not scene.actors or dur <= 0:
        return [], False
    ts = lambda t: mmss(t / time_scale)[:5]  # noqa: E731
    samples = [dur * i / 8 for i in range(9)]
    notes: list[str] = []
    has_back = False
    cam_shifted = False
    if scene_orig is not None:
        diffs = [
            abs(
                geometry.wrap180(
                    geometry.interp_camera(scene, t)[2]
                    - geometry.interp_camera(scene_orig, min(t, scene_orig.clip.duration_s))[2]
                )
            )
            for t in samples
        ]
        cam_shifted = max(diffs) >= 70.0
    for a in scene.actors:
        runs: list[tuple[str, float, float]] = []
        for t in samples:
            cam = geometry.interp_camera(scene, t)
            ax, ay, facing, vis = geometry.interp_actor(a, t)
            if not vis or not geometry.in_view(cam, (ax, ay), scene.camera.hfov_deg):
                continue
            side = _actor_view_side(cam, ax, ay, facing)
            if runs and runs[-1][0] == side:
                runs[-1] = (side, runs[-1][1], t)
            else:
                runs.append((side, t, t))
        for side, t0, t1 in runs:
            span = f"{ts(t0)}–{ts(t1)}" if t1 > t0 else f"around {ts(t0)}"
            if side == "back":
                has_back = True
                notes.append(f"{span}: camera behind {a.visual_description} (show back of head/shoulders)")
            elif side == "front" and cam_shifted:
                notes.append(f"{span}: {a.visual_description} faces camera (show face/front)")
            elif side == "side" and t1 - t0 >= dur * 0.25:
                notes.append(f"{span}: {a.visual_description} in side profile")
    return notes, has_back


def _actor_facing_changes(scene: SceneV1, scene_orig: SceneV1 | None, dur: float) -> list[str]:
    """Note when the user intentionally rotated an actor's facing_deg relative to scene_orig."""
    if scene_orig is None or dur <= 0:
        return []
    orig_by_id = {a.id: a for a in scene_orig.actors}
    notes: list[str] = []
    t_mid = dur * 0.5
    cam = geometry.interp_camera(scene, t_mid)
    for a in scene.actors:
        oa = orig_by_id.get(a.id)
        if oa is None:
            continue
        ax, ay, f_new, vis = geometry.interp_actor(a, t_mid)
        _, _, f_old, _ = geometry.interp_actor(oa, min(t_mid, scene_orig.clip.duration_s))
        if not vis or abs(geometry.wrap180(f_new - f_old)) < 35.0:
            continue
        side = _actor_view_side(cam, ax, ay, f_new)
        label = (
            "facing toward the camera"
            if side == "front"
            else "turned away with their back to the camera"
            if side == "back"
            else "turned in side profile"
        )
        notes.append(f"{a.visual_description} is intentionally {label} (following the blockout orientation)")
    return notes


def describe_shot(
    scene_edited: SceneV1,
    duration_s: float | None = None,
    polish: bool = False,
    beats: list[dict[str, Any]] | None = None,
    orig_hfov: float | None = None,
    time_scale: float = 1.0,
    directed: bool = False,
    scene_orig: SceneV1 | None = None,
) -> str:
    """Edited map → concrete shot description. Deterministic template from geometry (same map, same text).

    `beats`: the original performance (`performance_beats`), kept exactly. `orig_hfov`: describes an FOV edit.
    `time_scale` > 1: the shot is played faster to fit Omni's maximum length; all times are rescaled.
    `directed=True` (S14): camera + positions only; the director's sections describe the performance.
    `polish=True` asks Hydrogen (MODEL_CHEAP) to smooth the wording without changing any fact (cached).
    """
    f = shot_facts(scene_edited, duration_s)
    dur = f["duration_s"]
    ts = lambda t: mmss(t / time_scale)[:5]  # noqa: E731
    out_len = dur / time_scale
    lines = [f"A {out_len:g}-second shot on {f['lens']}.", f"At the start: {f['start']}."]
    fov = _fov_line(scene_edited.camera.hfov_deg, orig_hfov)
    if fov:
        lines.insert(1, fov)
    tilt = _tilt_line(scene_edited, scene_orig)
    if tilt:
        lines.insert(1, tilt)
    for seg in f["segments"]:
        ev = f"; {'; '.join(seg['events'])}" if seg["events"] else ""
        lines.append(f"{ts(seg['t0'])}–{ts(seg['t1'])}: the camera {seg['move']}{ev}.")
    lines.append(f"At the end: {f['end']}.")
    if f["actors"]:
        lines.append(f"Floor positions: {'; '.join(f['actors'])}.")
    shift_notes, angle_shifted = _camera_angle_shift_notes(scene_edited, scene_orig, dur)
    vp_notes, has_back = _viewpoint_notes(scene_edited, dur, time_scale, scene_orig=scene_orig)
    face_notes = _actor_facing_changes(scene_edited, scene_orig, dur)
    if shift_notes:
        lines += shift_notes
    if vp_notes or face_notes:
        lines.append("Actor facing:")
        lines += vp_notes + face_notes
    if beats:
        if has_back or angle_shifted:
            lines.append("Performance (enact these EXACT physical actions & timing from the new angle):")
        else:
            lines.append("Performance (keep EXACTLY as in the original clip; only the camera changes):")
        lines += _beat_lines(beats, time_scale)
    rules = SHOT_RULES_DIRECTED if directed else SHOT_RULES
    if scene_edited.actors:
        n_act = len(scene_edited.actors)
        rules += (
            f" STRICT CAST COUNT: EXACTLY {n_act} {'person' if n_act == 1 else 'people'} total — ONLY "
            "draw a person where a colored figure appears; NEVER clone or paste extra people into the "
            "background."
        )
    if has_back:
        rules += " Behind a person, show ONLY the back of their head/clothing, never a duplicate front."
    lines.append(rules)
    text = "\n".join(lines)
    return _polish(text) if polish else text


def _polish(text: str) -> str:
    cfg = load_config()
    rules = (Path(__file__).parent / "prompts" / "shot_description.md").read_text(encoding="utf-8")
    prompt = f"{rules}\n\nSHOT DESCRIPTION:\n{text}"

    def call() -> str:
        from godshot import llm

        try:
            out, _ = llm.generate_text(cfg.MODEL_CHEAP, [prompt], client=get_model_client())
        except llm.AllModelsBusy:
            return text
        return out or text

    return cached([cfg.MODEL_CHEAP, prompt], call, kind="shot_description")


def edit_prompt(
    scene_edited: SceneV1,
    colors: dict[str, str],
    duration_s: float | None = None,
    beats: list[dict[str, Any]] | None = None,
    orig_hfov: float | None = None,
    time_scale: float = 1.0,
    directed: bool = False,
    scene_orig: SceneV1 | None = None,
    reproject_mode: bool = False,
    novel_view_brief: str = "",
) -> str:
    """Prompt for Omni `edit`: the blockout gives ONLY the camera + positions.

    Default: the people perform exactly as in the original (`beats`), and only the camera changes.
    `directed=True` (S14): the director's PERFORMANCE / REQUESTED CHANGES sections (appended by
    `direct.compose`) say what the people do, so this base does not insist the acting is unchanged.
    """
    dur = duration_s or scene_edited.clip.duration_s
    _, angle_shifted = _camera_angle_shift_notes(scene_edited, scene_orig, dur)
    _, has_back = _viewpoint_notes(scene_edited, dur, time_scale, scene_orig=scene_orig)
    vis_obj_ids = _visible_object_ids(scene_edited, dur) if angle_shifted else None
    objs_for_legend = (
        [o for o in scene_edited.objects if o.id in vis_obj_ids] or list(scene_edited.objects)
        if vis_obj_ids is not None
        else list(scene_edited.objects)
    )
    actor_ids = {a.id for a in scene_edited.actors}
    legend = [
        f"the {color_name(colors.get(e.id, e.color))} {'figure' if e.id in actor_ids else 'box'}"
        f" is {e.visual_description}"
        for e in [*scene_edited.actors, *objs_for_legend]
    ]
    only = "Change ONLY the camera position, angle, point of view and field of view."
    if directed:
        keep, only = "What the people do is described in the PERFORMANCE section below.", ""
    elif beats and (has_back or angle_shifted):
        keep = (
            "Enact ALL physical performance beats below at exact timing from the NEW camera angle; "
            "rotate the room background to match."
        )
    elif beats:
        keep = (
            "The people must perform exactly as in the original clip (performance beats below): the same "
            "actions, gestures, expressions, head turns and timing."
        )
    else:
        keep = (
            "Keep the room and the people's visual identities and outfits consistent with the reference "
            "images, while letting them naturally be viewed from any new angle (including from behind) "
            "to match the blockout video."
        )
    if reproject_mode:
        nv = f"\nNOVEL-VIEW ANALYSIS: {novel_view_brief.strip()}" if novel_view_brief.strip() else ""
        header = (
            "Re-render this 3D-reprojected novel-view video into photorealistic footage matching the "
            "reference images. Follow EVERY camera angle, body pose, arm swing, fist strike, hinged prop "
            "motion, and timing frame-for-frame; inpaint any gaps as real room surfaces. "
            f"Previs legend: {'; '.join(legend)}. {keep} {only}".rstrip()
            + nv
        )
    else:
        header = (
            "Re-render this grey-box previsualization as the real, photographic scene shown in the reference "
            "images. The grey boxes only give the CAMERA (position, angle, movement, field of view) and "
            "where people and things are; they do NOT show the performance beyond the animated arm/fist "
            f"motion. In the previs: {'; '.join(legend)}. "
            f"Keep the camera motion, timing, framing, and arm/fist movements EXACTLY as in the input video "
            f"(dark hair side = back of head, dark visor side = front face). {keep} {only}".rstrip()
        )
    return (
        header
        + "\n"
        + describe_shot(
            scene_edited,
            duration_s,
            beats=beats,
            orig_hfov=orig_hfov,
            time_scale=time_scale,
            directed=directed,
            scene_orig=scene_orig,
        )
    )


# --------------------------------------------------------------------------- performance beats


class Beat(BaseModel):
    t0: float = Field(ge=0)
    t1: float = Field(ge=0)
    who: str
    action: str


class _Beats(BaseModel):
    beats: list[Beat] = Field(default_factory=list)


PERFORMANCE_PROMPT = """You are watching one continuous film shot, {dur:.1f} seconds long.
List what the people do in it, in time order, as vivid, physically exact beats so a video generator can
re-enact the EXACT same body performance from a completely different camera angle.

Name people and things with these exact descriptions where they apply:
{names}

Rules:
- 4 to {max_beats} beats. Each beat: t0 and t1 in seconds from the start, who, and what they do.
- Describe EXACT body mechanics, limb/arm/hand motion, wind-up, force/intensity, speed, facial emotion,
  and physical impact on objects — NOT vague summaries.
  Example: instead of "closes or flattens the laptop", write "raises his right arm high in anger and
  violently punches straight down with a clenched fist directly onto the open laptop, smashing it hard".
- Break fast peak actions (like a punch, throw, grab, jump, or sudden turn) into their own short beat
  with exact timestamps (e.g. wind-up + impact).
- NEVER use camera-relative words like "foreground", "background", "left of frame", "right of frame", or
  "toward/away from camera" — describe motion relative to the person's own body and physical objects
  (e.g. "his right fist", "steps back from the counter", "turns away from the laptop").
"""


def performance_beats(
    clip: Path, scene_orig: SceneV1, max_beats: int = 12, model: str | None = None
) -> list[dict[str, Any]]:
    """Timestamped action beats of the ORIGINAL clip (cached Gemini video call), so a re-shoot keeps the
    performance and only the camera changes. Returns [] (with a warning) if the call fails."""
    from godshot import ingest, llm

    cfg = load_config()
    model = model or cfg.MODEL_CHEAP
    clip = Path(clip)
    dur = scene_orig.clip.duration_s
    names = (
        "\n".join(f"- {e.visual_description}" for e in [*scene_orig.actors, *scene_orig.objects])
        or "- (none)"
    )
    prompt = PERFORMANCE_PROMPT.format(dur=dur, names=names, max_beats=max_beats)

    def call() -> dict[str, Any]:
        uri = ingest.upload(clip)
        data, _ = llm.generate_json(
            model,
            [ingest.video_part(uri, max(cfg.FPS, 4)), prompt],
            _Beats.model_json_schema(),
            client=get_model_client(),
        )
        return data

    try:
        data = cached([ingest.sha256_file(clip), model, prompt, "beats.v2"], call, kind="performance")
        beats = _Beats.model_validate(data).beats
    except Exception as e:  # never block a re-shoot on this: fall back to "behave as in the references"
        log.warning("performance beats unavailable for %s (%s: %s)", clip.name, type(e).__name__, e)
        return []
    out = []
    for b in sorted(beats, key=lambda b: b.t0)[:max_beats]:
        t0, t1 = min(b.t0, dur), min(max(b.t1, b.t0), dur)
        if b.action.strip():
            out.append(
                {"t0": round(t0, 2), "t1": round(t1, 2), "who": b.who.strip(), "action": b.action.strip()}
            )
    return out


# --------------------------------------------------------------------------- appearance lock


class Look(BaseModel):
    who: str
    face_and_hair: str
    outfit: str


class _Looks(BaseModel):
    people: list[Look] = Field(default_factory=list)


APPEARANCE_PROMPT = """You are looking at one film shot and maybe extra close-up stills of the same people.
Describe each person so a video generator keeps them IDENTICAL in a re-shoot from a new angle.

Name people with these exact descriptions:
{names}

For each person give:
- face_and_hair: face shape, eyes, skin tone, hair colour, length and style, any marks or accessories.
- outfit: every garment AND exactly how it is worn (hood up or down, scarf over nose and mouth or around
  the neck, sleeves, what each hand holds), with colours and materials.
The close-up stills may show other scenes and clothes: use them for the face and hair only, and take the
outfit from the shot itself. Only describe what is visible. Be concrete and short; no camera words.
"""


def _jpeg(path: Path, max_side: int = 1024) -> bytes:
    """Any image → JPEG bytes (≤ max_side px), for reference images and model inputs."""
    import io

    from PIL import Image

    im = Image.open(path).convert("RGB")
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def appearance_notes(
    clip: Path, scene_orig: SceneV1, identity_refs: Sequence[Path] = (), model: str | None = None
) -> str:
    """One cached model call: how each person looks and wears their outfit, from the clip plus optional
    close-up stills. Returns prompt text ("" if it fails, with a warning; it never blocks a re-shoot)."""
    from google.genai import types

    from godshot import ingest, llm

    cfg = load_config()
    model = model or cfg.MODEL_CHEAP
    clip = Path(clip)
    names = "\n".join(f"- {a.visual_description}" for a in scene_orig.actors) or "- (none)"
    prompt = APPEARANCE_PROMPT.format(names=names)
    stills = [_jpeg(Path(r)) for r in identity_refs]

    def call() -> dict[str, Any]:
        uri = ingest.upload(clip)
        contents: list[Any] = [ingest.video_part(uri, max(cfg.FPS, 4))]
        contents += [types.Part.from_bytes(data=s, mime_type="image/jpeg") for s in stills]
        data, _ = llm.generate_json(
            model, [*contents, prompt], _Looks.model_json_schema(), client=get_model_client()
        )
        return data

    try:
        key = [ingest.sha256_file(clip), *stills, model, prompt, "looks.v2"]
        people = _Looks.model_validate(cached(key, call, kind="appearance")).people
    except Exception as e:
        log.warning("appearance notes unavailable for %s (%s: %s)", clip.name, type(e).__name__, e)
        return ""
    lines = [f"- {p.who.strip()}: {p.face_and_hair.strip()} Outfit: {p.outfit.strip()}" for p in people]
    if not lines:
        return ""
    return (
        "APPEARANCE (keep EXACTLY the same in every frame and from every angle; the first reference "
        "images are close-ups for the FACE and HAIR only, the clothes come from the shot):\n"
        + "\n".join(lines)
    )


# --------------------------------------------------------------------------- reference images + label


def reference_images(
    clip: Path,
    scene_orig: SceneV1,
    out_dir: Path,
    max_refs: int = MAX_REFS,
    scene_edited: SceneV1 | None = None,
    include_crops: bool = True,
) -> list[Path]:
    """≤ 6 refs: keyframes from the ORIGINAL clip + crops around entities (actors first, then objects
    visible in `scene_edited` when provided).

    Crops are bounding-box guesses from geometry: a vertical strip centred on the entity's screen_x at a
    time when it is clearly in frame.
    """
    from godshot import ingest

    out_dir = Path(out_dir)
    info = ingest.probe(clip, check_length=False)
    dur = info.duration_s
    last = dur - 1.2 / info.fps
    # Multi-actor scenes: 1 full frame + tight crop per actor (avoids Omni cloning people into the
    # background on orbits). Single/zero-actor scenes: 2 keyframes + actor/object crops (≥ 3 refs total).
    fracs = (0.5,) if len(scene_orig.actors) >= 2 else (0.2, 0.8)
    keys = [ingest.frame_at(clip, min(f * dur, last), out_dir / "frames") for f in fracs]
    refs = list(keys)
    hfov = scene_orig.camera.hfov_deg
    span = min(dur, scene_orig.clip.duration_s)
    actor_ids = {a.id for a in scene_orig.actors}
    objs = list(scene_orig.objects)
    vis_obj_ids: set[str] | None = None
    is_reverse_cam = False
    if scene_edited is not None:
        vis_obj_ids = _visible_object_ids(scene_edited, scene_edited.clip.duration_s)
        objs.sort(key=lambda o: 0 if o.id in vis_obj_ids else 1)
        _, is_reverse_cam = _camera_angle_shift_notes(scene_edited, scene_orig, scene_edited.clip.duration_s)
    entities_for_crops = (
        list(scene_orig.actors) if len(scene_orig.actors) >= 2 else [*scene_orig.actors, *objs]
    )
    if not include_crops:
        return refs[:max_refs]
    for e in entities_for_crops:
        if len(refs) >= max_refs:
            break
        if vis_obj_ids is not None and e.id not in actor_ids and e.id not in vis_obj_ids and len(refs) >= 3:
            continue  # don't feed crops of background objects that are behind the edited camera
        if (
            is_reverse_cam
            and e.id not in actor_ids
            and any(k in f"{e.type} {e.visual_description}".lower() for k in ("laptop", "screen", "monitor"))
            and len(refs) >= 3
        ):
            continue  # avoid blasting Omni with a front-facing green-screen crop on a 180° reverse shot!
        for f in (0.5, 0.3, 0.7, 0.1, 0.9):
            t = f * span
            cam = geometry.interp_camera(scene_orig, t)
            if e.id in actor_ids:
                x, y, _, vis = geometry.interp_actor(e, t)
            else:
                x, y, vis = e.center[0], e.center[1], True
            sx = geometry.screen_x(cam, (x, y), hfov)
            if vis and 0.12 < sx < 0.88:
                frame = Image.open(ingest.frame_at(clip, min(t * dur / span, last), out_dir / "frames"))
                w, h = frame.size
                left_f, right_f = max(0.0, sx - 0.26), min(1.0, sx + 0.26)
                if e.id in actor_ids and len(scene_orig.actors) >= 2:
                    # Generous crop for full face + outfit, clamped before midpoint to neighboring actors
                    for oa in scene_orig.actors:
                        if oa.id == e.id:
                            continue
                        ox, oy, _, ovis = geometry.interp_actor(oa, t)
                        if not ovis:
                            continue
                        osx = geometry.screen_x(cam, (ox, oy), hfov)
                        mid = 0.5 * (sx + osx)
                        if osx > sx:
                            right_f = min(right_f, max(sx + 0.12, mid - 0.02))
                        else:
                            left_f = max(left_f, min(sx - 0.12, mid + 0.02))
                else:
                    left_f, right_f = max(0.0, sx - 0.16), min(1.0, sx + 0.16)
                crop = frame.crop((int(left_f * w), 0, int(right_f * w), h)).convert("RGB")
                path = out_dir / f"crop_{e.id}.jpg"
                path.parent.mkdir(parents=True, exist_ok=True)
                crop.save(path, quality=92)
                refs.append(path)
                break
    return refs[:max_refs]


def _label_png(text: str, out: Path, height: int) -> Path:
    from PIL import ImageFont

    size = max(12, height // 22)
    font = ImageFont.load_default(size=size)
    pad = size // 2
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    left, top, right, bottom = probe.textbbox((0, 0), text, font=font)
    img = Image.new("RGBA", (right - left + 2 * pad, bottom - top + 2 * pad), (0, 0, 0, 160))
    ImageDraw.Draw(img).text((pad - left, pad - top), text, font=font, fill=(255, 255, 255, 255))
    img.save(out)
    return out


def burn_label(video: Path, out: Path, text: str = AI_LABEL) -> Path:
    """Overlay a visible "AI-generated re-shoot" badge (top-left). Pillow draws it; ffmpeg overlays it
    (this ffmpeg build has no drawtext)."""
    from godshot import ingest

    info = ingest.probe(video, check_length=False)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    png = _label_png(text, out.with_suffix(".label.png"), info.height)
    try:
        subprocess.run(
            [
                shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(video), "-i", str(png), "-filter_complex", "[0:v][1:v]overlay=10:10",
                "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "copy", str(out),
            ],
            check=True, capture_output=True,
        )  # fmt: skip
    finally:
        png.unlink(missing_ok=True)
    return out


# --------------------------------------------------------------------------- re-shoot


def _seconds(duration: str) -> float:
    return float(str(duration).rstrip("s"))


def work_dir_for(out: Path) -> Path:
    out = Path(out)
    return out.parent / f"{out.stem}_work"


def reshoot(
    clip: Path,
    scene_orig: SceneV1,
    scene_edited: SceneV1,
    out: Path,
    resolution: str = "360p",
    duration: str | None = None,
    mode: str = "blockout",
    polish: bool = False,
    take: int = 0,
    direction: tuple[Any, Any] | None = None,
    action_fix: str = "",
    guide_override: Path | None = None,
    novel_view_brief: str = "",
    minimal_refs: bool = False,
    backend: str | None = None,
    identity_refs: Sequence[Path] = (),
    lock_appearance: bool = False,
    appearance: str = "",
    continuity: Any = None,
    look_match: bool = False,
) -> Path:
    """Edited map → new AI-generated shot that follows it. Returns the LABELLED mp4 at `out`.

    Length: the ORIGINAL clip's length by default (`duration` caps it, e.g. "6s"). If that exceeds what Omni
    can return (OMNI_EDIT_MAX_S; text mode 5–8 s), the shot is played faster to fit instead of losing its end
    (`time_scale` in reshoot.json).
    The people keep their original performance: `performance_beats` (cached) goes into the prompt.
    mode="blockout" (default): map-exact grey-box guide + refs → Omni `edit` (motion comes from the map).
    mode="reproject": hybrid 3D RGB-D point-cloud + real 3D MediaPipe pose guide + novel-view analysis.
    mode="text": refs + the geometry-derived description → Omni image/reference→video (fallback).
    `take` > 0 asks for a different sample of the same request (used by `reshoot_best`).
    `identity_refs`: extra stills (e.g. sharp close-ups of the people from elsewhere in the film) sent FIRST
    as reference images, so faces and outfits survive a blurry or distant shot. `lock_appearance=True`
    adds an APPEARANCE section (`appearance_notes`) saying how each person looks and wears their outfit.
    `appearance`: your own APPEARANCE text (e.g. "hood up, scarf over nose and mouth"); it replaces the
    generated notes, so nothing that matters can be left out or guessed wrong.
    `continuity`: a `continuity.ContinuitySheet`, a path to one (JSON), or "auto" to extract it from the clip.
    Its people, atmosphere, light, palette and must-keep list go into the prompt (hand-written `appearance`
    still replaces its people). `look_match=True` moves the take's haze, grade and grain toward the original
    (`lookmatch.match_look`) before the label is burned in.
    `direction` = (SceneBrief, Direction) from S14 `direct.prepare`: the geometric prompt is kept verbatim and
    the director's performance notes + must-keep list are appended (S14, Akash; opt-in).
    Artifacts go to `<out stem>_work/` (refs, blockout.mp4, raw.mp4 = unlabelled, reshoot.json).
    """
    if mode not in ("blockout", "reproject", "text"):
        raise ValueError(f"mode must be 'blockout', 'reproject', or 'text', got {mode!r}")
    backend = (backend or load_config().RESHOOT_BACKEND).lower()
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}, got {backend!r}")
    if backend == "wan_vace" and mode == "text":
        log.warning("wan_vace needs a guide video; text mode uses Omni")
        backend = "omni"
    work = work_dir_for(out)
    work.mkdir(parents=True, exist_ok=True)
    full = scene_edited.clip.duration_s
    want = full if duration is None else min(full, _seconds(duration))
    if mode in ("blockout", "reproject"):
        out_len = min(want, OMNI_EDIT_MAX_S)
    else:
        out_len = float(max(TEXT_MIN_S, min(TEXT_MAX_S, round(want))))
    time_scale = want / out_len
    if time_scale > 1.001:
        log.warning(
            "re-shoot: %.1f s shot played %.2fx faster to fit Omni's %.0f s", want, time_scale, out_len
        )
    refs = reference_images(
        Path(clip),
        scene_orig,
        work / "refs",
        max_refs=MAX_REFS,
        scene_edited=scene_edited,
        include_crops=not minimal_refs,
    )
    if identity_refs:
        ident_dir = work / "refs" / "identity"
        ident_dir.mkdir(parents=True, exist_ok=True)
        ident = []
        keep = min(2, len(refs))  # keep up to 2 full frames of the shot itself (they carry its look)
        for i, r in enumerate(list(identity_refs)[: MAX_REFS - keep]):
            dst = ident_dir / f"identity_{i}.jpg"
            dst.write_bytes(_jpeg(Path(r)))
            ident.append(dst)
        refs = [*ident, *refs][:MAX_REFS]
    ref_bytes = [r.read_bytes() for r in refs]
    sheet = _load_sheet(continuity, Path(clip), scene_orig, identity_refs)
    if sheet is not None:
        from godshot import continuity as cont

        looks = cont.sheet_prompt(
            sheet, time_scale=time_scale, people_text=appearance, identity_refs=bool(identity_refs)
        )
        angle = [c.removeprefix("Camera angle: ") for c in cont.camera_items(scene_orig, scene_edited)]
        if angle:
            looks += (
                "\nTHE NEW CAMERA ANGLE (this overrides anything above about what is behind or around the "
                "people; the setting notes describe the ORIGINAL view):\n"
                + "\n".join(f"- {c}" for c in angle)
            )
    elif appearance.strip():
        face_note = "; the first reference images are close-ups for the FACE and HAIR only"
        looks = (
            "APPEARANCE (keep EXACTLY the same in every frame and from every angle"
            + (face_note if identity_refs else "")
            + f"):\n{appearance.strip()}"
        )
    elif lock_appearance:
        looks = appearance_notes(Path(clip), scene_orig, identity_refs)
    else:
        looks = ""
    looks_line = f"\n{looks}" if looks else ""
    directed = direction is not None
    beats = [] if directed else performance_beats(Path(clip), scene_orig)  # S14 director covers it
    orig_hfov = scene_orig.camera.hfov_deg
    fix_line = f"\nCRITICAL FRAME-BY-FRAME ACTION FIX: {action_fix.strip()}" if action_fix.strip() else ""
    fix_line = looks_line + fix_line
    suffix = f"\n(Alternative take {take + 1}.)" if take else ""
    raw = work / "raw.mp4"
    effective_mode = mode
    nv_brief = ""
    guide: Path | None = None
    if mode == "reproject":
        from godshot import reproject

        colors = blockout_palette(scene_edited)
        if guide_override is not None and Path(guide_override).exists():
            guide = Path(guide_override)
            nv_brief = novel_view_brief
        elif reproject.available():
            try:
                guide = reproject.render_reprojected_guide(
                    Path(clip), scene_orig, scene_edited, work / "reprojected.mp4",
                    t1=want, colors=colors, time_scale=time_scale, beats=beats,
                )  # fmt: skip
                nv_brief = novel_view_brief or reproject.analyze_novel_view(
                    Path(clip), guide, work / "novel_view", beats=beats
                )
            except Exception as e:
                log.warning("3D reprojection failed (%s: %s); falling back to blockout", type(e).__name__, e)
                effective_mode = "blockout"
                guide = render_blockout(
                    scene_edited, work / "blockout.mp4", t1=want, colors=colors,
                    time_scale=time_scale, beats=beats,
                )  # fmt: skip
                nv_brief = ""
        else:
            log.warning("reproject optional deps not installed; falling back to blockout")
            effective_mode = "blockout"
            guide = render_blockout(
                scene_edited, work / "blockout.mp4", t1=want, colors=colors,
                time_scale=time_scale, beats=beats,
            )  # fmt: skip
            nv_brief = ""
        base = edit_prompt(
            scene_edited, colors, want, beats=beats, orig_hfov=orig_hfov, time_scale=time_scale,
            directed=directed, scene_orig=scene_orig,
            reproject_mode=(effective_mode == "reproject"), novel_view_brief=nv_brief,
        )  # fmt: skip
        prompt = _directed(base, direction) + fix_line + suffix
        _generate_guided(backend, refs, ref_bytes, prompt, raw, guide, resolution)
    elif mode == "blockout":
        colors = blockout_palette(scene_edited)
        guide = render_blockout(
            scene_edited, work / "blockout.mp4", t1=want, colors=colors, time_scale=time_scale, beats=beats
        )
        base = edit_prompt(
            scene_edited, colors, want, beats=beats, orig_hfov=orig_hfov, time_scale=time_scale,
            directed=directed, scene_orig=scene_orig,
        )  # fmt: skip
        prompt = _directed(base, direction) + fix_line + suffix
        _generate_guided(backend, refs, ref_bytes, prompt, raw, guide, resolution)
    else:
        base = describe_shot(
            scene_edited, want, polish=polish, beats=beats, orig_hfov=orig_hfov, time_scale=time_scale,
            directed=directed, scene_orig=scene_orig,
        )  # fmt: skip
        prompt = _directed(base, direction) + fix_line + suffix
        generate_video(ref_bytes, prompt, raw, duration=f"{round(out_len):d}s", resolution=resolution)
    look_stats = None
    labelled_src = raw
    if look_match:
        from godshot import lookmatch

        try:
            look_stats = lookmatch.match_look(Path(clip), raw, work / "look_matched.mp4", seed=take)
            labelled_src = work / "look_matched.mp4"
        except Exception as e:  # never lose a paid take to the post pass
            log.warning("look transfer failed (%s: %s); keeping the raw take", type(e).__name__, e)
    out = burn_label(labelled_src, Path(out))
    meta = {
        "label": AI_LABEL,
        "backend": backend,
        "model": load_config().MODEL_WAN if backend == "wan_vace" else load_config().MODEL_RESHOOT,
        "mode": effective_mode,
        "take": take,
        "directed": directed,
        "source_duration_s": full,
        "shot_duration_s": round(want, 3),
        "duration_s": round(out_len, 3),
        "time_scale": round(time_scale, 4),
        "resolution": resolution,
        "beats": beats,
        "appearance": looks,
        "identity_refs": [str(r) for r in identity_refs],
        "continuity": sheet.model_dump() if sheet is not None else None,
        "look_match": look_stats,
        "guide": str(guide) if guide is not None else None,
        "guide_real_footage": _guide_real(guide),
        "novel_view_brief": nv_brief,
        "prompt": prompt,
        "refs": [str(r) for r in refs],
        "raw": str(raw),
        "out": str(out),
    }
    (work / "reshoot.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return out


def _load_sheet(
    continuity: Any,
    clip: Path,
    scene_orig: SceneV1,
    identity_refs: Sequence[Path],
    shot_closeups: Sequence[Path] = (),
) -> Any:
    """`continuity` argument → ContinuitySheet or None. "auto" extracts (cached); a str/Path loads JSON."""
    if continuity is None or continuity == "":
        return None
    from godshot import continuity as cont

    if isinstance(continuity, cont.ContinuitySheet):
        return continuity
    if str(continuity) == "auto":
        return cont.extract_sheet(clip, scene_orig, identity_refs, shot_closeups=shot_closeups)
    return cont.ContinuitySheet.load(Path(continuity))


def _generate_guided(
    backend: str,
    refs: Sequence[Path],
    ref_bytes: Sequence[bytes],
    prompt: str,
    raw: Path,
    guide: Path,
    resolution: str,
) -> Path:
    """Guide video + refs + prompt → raw take, on the chosen backend (Omni `edit` or Wan VACE depth)."""
    if backend == "wan_vace":
        from godshot import wan_vace

        return wan_vace.generate_video(refs, prompt, raw, guide=guide, resolution=resolution)
    guide_bytes = guide.read_bytes()
    return generate_video(ref_bytes, prompt, raw, resolution=resolution, guide=guide_bytes, task="edit")


def _directed(prompt: str, direction: Any | None) -> str:
    """S14 (opt-in): geometric prompt + director's notes. `direction`: `direct.Pack` or (brief, dir)."""
    if direction is None:
        return prompt
    from godshot import direct  # S14 (lazy: direct imports shot_facts from here)

    return direct.compose(prompt, direction)


def reshoot_best(
    clip: Path,
    scene_orig: SceneV1,
    scene_edited: SceneV1,
    out_dir: Path,
    n: int = 3,
    workers: int = 3,
    direct: bool = False,
    score_preservation: bool = False,
    w_preserve: float = 0.4,
    request: str = "",
    critic_rounds: int = 0,
    verify_actions: bool = False,
    action_retries: int = 1,
    **kwargs: Any,
) -> dict[str, Any]:
    """Generate `n` takes in parallel, score each with `conformance` vs the edited map, keep the best.

    S14 (opt-in; `request` or `critic_rounds` imply `direct`):
    - `direct=True`: scene analyst → edit interpreter (map diff + free-text `request`) → director, once
      (out_dir/direct/*.json); every take uses the directed prompt.
    - each take also gets preservation (LOCKED must-preserve items still visible) and, with a request,
      fulfilment (the requested changes happened); takes rank by (1 - w)·conformance + w·mean(scene scores).
    - `critic_rounds` > 0: the critic watches the best take; on "revise" one corrected take is generated and
      scored, up to that many rounds (out_dir/direct/critique_<r>.json).
    - `score_preservation=True` without `direct`: plain S12 takes, scored for preservation (for A/B).
    A take whose Omni call fails is retried once. Writes out_dir/reshoot_best.mp4 (labelled) + .json.
    """
    from concurrent.futures import ThreadPoolExecutor

    out_dir = Path(out_dir)
    direct = direct or bool(request.strip()) or critic_rounds > 0
    pack = brief = spec = None
    if direct or score_preservation:
        from godshot import direct as direct_mod  # S14

        cap = kwargs.get("duration")
        dur = (
            scene_edited.clip.duration_s if cap is None else min(scene_edited.clip.duration_s, _seconds(cap))
        )
        if direct:
            pack = direct_mod.prepare(clip, scene_orig, scene_edited, out_dir, duration_s=dur,
                                      request=request)  # fmt: skip
            brief, spec = pack.brief, pack.spec
        else:
            brief = direct_mod.analyze_scene(clip, scene_orig)

    action_beats = performance_beats(Path(clip), scene_orig) if verify_actions else None
    # A `duration` cap re-shoots only the start of the scene: score takes against that span, not all of it.
    full_s = scene_edited.clip.duration_s
    span_s = full_s if kwargs.get("duration") is None else min(full_s, _seconds(kwargs["duration"]))
    span_kw: dict[str, float] = {} if span_s >= full_s else {"scene_t1": span_s}
    shared_extra: dict[str, Any] = {}
    if kwargs.get("mode") == "reproject" and "guide_override" not in kwargs:
        from godshot import reproject

        if reproject.available():
            try:
                cap = kwargs.get("duration")
                full = scene_edited.clip.duration_s
                want = full if cap is None else min(full, _seconds(cap))
                out_len = min(want, OMNI_EDIT_MAX_S)
                ts = want / out_len
                b = action_beats if action_beats is not None else performance_beats(Path(clip), scene_orig)
                colors = blockout_palette(scene_edited)
                guide_path = reproject.render_reprojected_guide(
                    Path(clip), scene_orig, scene_edited, out_dir / "reprojected_guide.mp4",
                    t1=want, colors=colors, time_scale=ts, beats=b,
                )  # fmt: skip
                nv_brief = reproject.analyze_novel_view(
                    Path(clip), guide_path, out_dir / "novel_view", beats=b
                )
                shared_extra = {"guide_override": guide_path, "novel_view_brief": nv_brief}
            except Exception as e:
                log.warning(
                    "shared 3D reprojection failed (%s: %s); falling back to blockout", type(e).__name__, e
                )

    def make(k: int, take_pack: Any, action_fix: str = "") -> Path:
        out = out_dir / f"take_{k + 1}.mp4"
        extra = {**shared_extra, **({"action_fix": action_fix} if action_fix else {})}
        try:
            return reshoot(
                clip, scene_orig, scene_edited, out, take=k, direction=take_pack, **extra, **kwargs
            )
        except (OmniError, WanError) as e:  # e.g. INVALID_ARGUMENT on long prompts: retry once, compact
            log.warning("take %d failed (%s); retrying once with a compact prompt", k + 1, e)
            if take_pack is not None:
                from dataclasses import replace

                from godshot import direct as direct_mod  # S14

                take_pack = replace(take_pack, budget=direct_mod.COMPACT_PROMPT_CHARS)
            retry_extra = {**extra, "novel_view_brief": "", "minimal_refs": True}
            retry_kw = {**kwargs, "resolution": "360p"}
            return reshoot(
                clip, scene_orig, scene_edited, out, take=k, direction=take_pack, **retry_extra, **retry_kw
            )

    def score(k: int, path: Path) -> dict[str, Any]:
        # score the UNLABELLED video (the badge could confuse the verifier)
        raw = work_dir_for(path) / "raw.mp4"
        conf = conformance(raw, scene_edited, work_dir=work_dir_for(path) / "conformance", **span_kw)
        row = {"take": k + 1, "video": str(path), "score": conf["score"], "hits": conf["hits"],
               "usable": conf["usable"], "conformance": conf}  # fmt: skip
        if verify_actions:
            act = compare_action_frames(
                clip, raw, beats=action_beats, work_dir=work_dir_for(path) / "action_compare",
                **({"orig_t1": span_s} if span_kw else {}),
            )  # fmt: skip
            if act is not None:
                row |= {
                    "action_score": act["action_score"],
                    "action_frames": act["frames"],
                    "action_correction": act["correction"],
                    "combined": round(0.55 * conf["score"] + 0.45 * act["action_score"], 3),
                }
        if brief is not None:
            from godshot import direct as direct_mod  # S14

            work = work_dir_for(path)
            pres = direct_mod.preservation(raw, brief, work_dir=work / "preservation", spec=spec)
            ful = direct_mod.fulfilment(raw, spec, work_dir=work / "fulfilment") if spec is not None else None
            row |= {
                "preservation": pres["score"], "kept": f"{pres['kept']}/{pres['n']}",
                "fulfilment": ful["score"] if ful else None,
                "done": f"{ful['kept']}/{ful['n']}" if ful else None,
                "combined": direct_mod.combined_score(conf["score"], pres["score"], w_preserve,
                                                      ful["score"] if ful else None),
                "preservation_items": pres["items"], "fulfilment_items": ful["items"] if ful else [],
                "_pres": pres, "_ful": ful,
            }  # fmt: skip
        return row

    def rank(r: dict[str, Any]) -> tuple[bool, float, int]:
        # With action verification on, a take whose action check failed to run must not outrank a verified
        # one just because its conformance-only score sits on a different (higher) scale.
        verified = not verify_actions or "action_score" in r
        return (verified, r.get("combined", r["score"]), r["usable"])

    with ThreadPoolExecutor(max_workers=max(1, min(workers, n))) as pool:
        takes = list(pool.map(lambda k: score(k, make(k, pack)), range(n)))

    if verify_actions and action_retries > 0:
        for _r in range(action_retries):
            best_so_far = max(takes, key=rank)
            fix_text = best_so_far.get("action_correction", "")
            if best_so_far.get("action_score", 1.0) >= 0.82 or not fix_text:
                break
            k = len(takes)
            log.info(
                "frame-by-frame action score %.2f < 0.82 on take %d; generating corrective take %d: %s",
                best_so_far["action_score"],
                best_so_far["take"],
                k + 1,
                fix_text,
            )
            takes.append(score(k, make(k, pack, action_fix=fix_text)))

    critiques = []
    if pack is not None and critic_rounds > 0:
        from dataclasses import replace

        from godshot import direct as direct_mod  # S14

        corrections: list[str] = []
        for r in range(critic_rounds):
            best = max(takes, key=rank)
            crit = direct_mod.critique(
                Path(best["video"]),
                replace(pack, corrections=list(corrections)),
                direct_mod.score_summary(best["conformance"], best.get("_pres"), best.get("_ful")),
            )
            (out_dir / "direct").mkdir(parents=True, exist_ok=True)
            (out_dir / "direct" / f"critique_{r + 1}.json").write_text(
                json.dumps({"take": best["take"], **crit.model_dump()}, indent=2) + "\n", encoding="utf-8"
            )
            critiques.append({"round": r + 1, "on_take": best["take"], "verdict": crit.verdict,
                              "issues": [i.model_dump() for i in crit.issues]})  # fmt: skip
            if crit.verdict == "accept" or not crit.corrections.strip():
                break
            corrections.append(crit.corrections.strip())
            k = len(takes)
            takes.append(score(k, make(k, replace(pack, corrections=list(corrections)))))

    best = max(takes, key=rank)
    final = out_dir / "reshoot_best.mp4"
    shutil.copyfile(best["video"], final)
    hidden = ("conformance", "preservation_items", "fulfilment_items", "action_frames", "_pres", "_ful")
    summary = {
        "label": AI_LABEL,
        "video": str(final),
        "best_take": best["take"],
        "score": best["score"],
        "hits": best["hits"],
        "usable": best["usable"],
        "takes": [{k: v for k, v in r.items() if k not in hidden} for r in takes],
        "checks": best["conformance"]["checks"],
    }
    summary["guide_real_footage"], summary["warning"] = _take_warning(best["video"])
    if "action_score" in best:
        summary |= {
            "action_score": best["action_score"],
            "action_frames": best.get("action_frames", []),
            "action_correction": best.get("action_correction", ""),
            "combined": best.get("combined", best["score"]),
        }
    if brief is not None:  # S14
        summary |= {"directed": direct, "request": request, "preservation": best["preservation"],
                    "kept": best["kept"], "fulfilment": best.get("fulfilment"), "done": best.get("done"),
                    "combined": best["combined"], "w_preserve": w_preserve,
                    "preservation_items": best["preservation_items"],
                    "fulfilment_items": best.get("fulfilment_items", []), "critiques": critiques}  # fmt: skip
    (out_dir / "reshoot_best.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return summary


def reshoot_checked(
    clip: Path,
    scene_orig: SceneV1,
    scene_edited: SceneV1,
    out_dir: Path,
    continuity: Any = "auto",
    retries: int = 1,
    threshold: float = 1.0,
    auto_faces: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Re-shoot, check the take against the continuity sheet's must-keep list (plus the new camera angle,
    from `continuity.camera_items`), and retry with fix lines while
    it scores under `threshold` (default: any failed item; at most `retries` extra takes). Keeps the best.
    The fix lines are the checker's own, or, if it gave none, the failed items restated as instructions.

    Needs no Decisions API, so it works with Vertex alone. The sheet is saved to out_dir/continuity.json
    (edit it and pass the path to re-run). In reproject or blockout mode the guide video from the first take
    is reused. With `auto_faces` (and no hand-given identity_refs) a close-up of each person's face is cut
    from the original (`continuity.face_refs`) and used as identity references and in the check.
    Writes out_dir/reshoot_checked.mp4 (labelled) + reshoot_checked.json.
    """
    from godshot import continuity as cont

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Close-ups of each person from this shot: the generator keeps faces far better with them, the sheet reads
    # the real clothes from them, and the check needs them to tell a lookalike from the same character.
    # Hand-given identity stills win.
    given = list(kwargs.get("identity_refs") or ())
    faces = given
    if not given and continuity not in (None, "") and auto_faces:
        faces = cont.face_refs(Path(clip), scene_orig, out_dir / "faces")
    sheet = _load_sheet(continuity, Path(clip), scene_orig, given, shot_closeups=[] if given else faces)
    if sheet is not None:
        sheet.save(out_dir / "continuity.json")
    if faces and not given and sheet is not None:
        kwargs["identity_refs"] = faces
    kwargs.pop("action_fix", None)
    cam_items = cont.camera_items(scene_orig, scene_edited)
    takes: list[dict[str, Any]] = []
    fix = ""
    for k in range(max(0, retries) + 1):
        path = reshoot(
            clip, scene_orig, scene_edited, out_dir / f"take_{k + 1}.mp4",
            take=k, continuity=sheet, action_fix=fix, **kwargs,
        )  # fmt: skip
        work = work_dir_for(path)
        meta = json.loads((work / "reshoot.json").read_text(encoding="utf-8"))
        reuse = meta.get("mode") == "reproject" and meta.get("guide") and "guide_override" not in kwargs
        if k == 0 and reuse:
            kwargs["guide_override"] = Path(meta["guide"])  # the 3D guide is the slow part: render it once
            kwargs.setdefault("novel_view_brief", meta.get("novel_view_brief", ""))
        unlabelled = work / "look_matched.mp4" if meta.get("look_match") else work / "raw.mp4"
        chk = (
            cont.check_take(
                Path(clip), unlabelled, sheet, work / "continuity", extra_items=cam_items, faces=faces
            )
            if sheet
            else None
        )
        takes.append({"take": k + 1, "video": str(path), "fix_used": fix,
                      "score": chk["score"] if chk else None, "check": chk})  # fmt: skip
        if chk is None or chk["score"] >= threshold:
            break
        fix = chk["fix"] or _fix_from_items(chk["items"])
        if not fix:
            break
        log.info("continuity %.2f < %.2f on take %d; retrying with: %s", chk["score"], threshold, k + 1, fix)
    best = max(takes, key=lambda r: (r["score"] is not None, r["score"] or 0.0, -r["take"]))
    final = out_dir / "reshoot_checked.mp4"
    shutil.copyfile(best["video"], final)
    summary = {
        "label": AI_LABEL,
        "video": str(final),
        "best_take": best["take"],
        "score": best["score"],
        "threshold": threshold,
        "continuity": str(out_dir / "continuity.json") if sheet is not None else None,
        "takes": takes,
        "faces": [str(f) for f in faces],
    }
    summary["guide_real_footage"], summary["warning"] = _take_warning(best["video"])
    if summary["warning"]:
        log.warning(summary["warning"])
    (out_dir / "reshoot_checked.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


INVENTED_BELOW = 0.25


def _guide_real(guide: Path | None) -> float | None:
    if guide is None:
        return None
    from godshot import reproject as rp  # optional 3D module; its stats reader needs no heavy deps

    return rp.guide_real_footage(guide)


def invented_warning(real_footage: float | None) -> str:
    """Plain warning when little of the guide is the original's footage, else ""."""
    if real_footage is None or real_footage >= INVENTED_BELOW:
        return ""
    return (
        f"Most of this shot is invented: only {round(real_footage * 100)}% of the guide comes from the "
        "original footage, because the new angle sees what the original camera never did. Expect faces, "
        "clothes and the set to drift from the film; a smaller camera move keeps more of it."
    )


def _take_warning(video: str | Path) -> tuple[float | None, str]:
    try:
        meta = json.loads((work_dir_for(Path(video)) / "reshoot.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ""
    real = meta.get("guide_real_footage")
    return real, invented_warning(real)


def _fix_from_items(items: Sequence[dict[str, Any]]) -> str:
    """Failed must-keep items → one instruction line for the next take."""
    failed = [i["item"].strip().rstrip(".") for i in items if not i.get("kept") and i.get("item", "").strip()]
    if not failed:
        return ""
    return (
        "The last take got these wrong. Make each one true from the first frame to the last: "
        + "; ".join(failed)
        + "."
    )


def conformance(
    generated_clip: Path,
    scene_edited: SceneV1,
    work_dir: Path | None = None,
    scene_t1: float | None = None,
) -> dict[str, Any]:
    """How well a generated clip follows the EDITED map, scored on the shared-bank rule.

    `scene_t1`: the scene time the generated clip covers (a `--duration` cap re-shoots only [0, scene_t1]).
    Default: the whole edited scene. Checks after it are dropped and times map onto [0, scene_t1].

    checks = S04 make_checks(scene_edited) → frames from the generated clip (check times rescaled to its
    duration) → S05 verify (raw answers) → hit when S04 predict(scene_edited, c) == S05 observed(raw).
    Uncertain answers are not usable; an abstention (predict None) on a usable question is a miss.
    Given a labelled `reshoot()` output, it scores the sibling unlabelled `<stem>_work/raw.mp4`.
    """
    from godshot import checks as checks_mod  # S04
    from godshot import ingest  # S01
    from godshot import verify as verify_mod  # S05
    from godshot.schema import qkey

    generated_clip = Path(generated_clip)
    raw = work_dir_for(generated_clip) / "raw.mp4"
    if (
        raw.exists()
    ):  # a labelled reshoot() output: score the unlabelled video (the badge could confuse the verifier)
        generated_clip = raw
    work_dir = Path(work_dir) if work_dir else generated_clip.parent / f"{generated_clip.stem}_conformance"
    frames_dir = work_dir / "frames"
    gen = ingest.probe(generated_clip, check_length=False)
    span = scene_edited.clip.duration_s if scene_t1 is None else min(scene_t1, scene_edited.clip.duration_s)
    scale = gen.duration_s / span

    bank = [
        c
        for c in checks_mod.make_checks(scene_edited, frames_dir=frames_dir)
        if c.t <= span + 1e-6 and (c.t_end is None or c.t_end <= span + 1e-6)
    ]
    raw_dir = work_dir / "raw_frames"
    for t in checks_mod.frames_needed(bank):  # extract at the rescaled time, store under the scene time
        target = frames_dir / ingest.frame_name(t)
        if not target.exists():
            src = ingest.frame_at(generated_clip, min(t * scale, gen.duration_s - 1.2 / gen.fps), raw_dir)
            frames_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)

    answers = verify_mod.verify(bank, frames_dir)
    rows, by_template = [], {}
    for c in bank:
        raw = answers.get(qkey(c))
        obs = verify_mod.observed(raw)
        pred = checks_mod.predict(scene_edited, c)
        usable, hit = obs is not None, obs is not None and pred == obs
        t = by_template.setdefault(c.template, {"usable": 0, "hits": 0})
        t["usable"] += usable
        t["hits"] += hit
        rows.append(
            {
                "check_id": c.check_id,
                "template": c.template,
                "mmss": c.mmss,
                "question": c.question.instructions,
                "predicted": pred,
                "observed": obs,
                "usable": usable,
                "hit": hit,
                "p_yes": getattr(raw, "p_yes", None),
                "choice_probs": getattr(raw, "choice_probs", None),
            }
        )
    usable_n = sum(r["usable"] for r in rows)
    hits_n = sum(r["hit"] for r in rows)
    result = {
        "score": round(hits_n / max(usable_n, 1), 3),
        "hits": hits_n,
        "usable": usable_n,
        "n_checks": len(rows),
        "by_template": by_template,
        "time_scale": round(scale, 4),
        "scene_t1": round(span, 3),
        "source": str(generated_clip),
        "checks": rows,
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "conformance.json").write_text(
        json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return result


# --------------------------------------------------------------------------- frame-by-frame action comparison


class ActionFrameCheck(BaseModel):
    t_label: str
    orig_action: str
    gen_action: str
    match: bool
    fix: str = ""


class ActionComparison(BaseModel):
    action_score: float = Field(ge=0.0, le=1.0)
    frames: list[ActionFrameCheck] = Field(default_factory=list)
    correction: str = ""


ACTION_COMPARE_PROMPT = """Top row = ORIGINAL video frames at timestamps {labels}.
Bottom row = AI RE-SHOOT of the same scene filmed from a DIFFERENT camera angle at the exact same timestamps.

Compare frame-by-frame (IGNORING the intentional change in camera angle or framing):
1. Physical action & prop reactions: is each person doing the same action/pose and do props react properly
   (NEVER starting a prop backwards at 00:00 and randomly flipping/turning it around mid-shot)?
2. Wardrobe & identity separation: does each person keep ONLY their own face, hair, clothing, pants/leggings,
   and props (NEVER swapping or copying pants/leggings, robotic arm, hair, or face onto the wrong person)?

For each timestamp column, report:
- orig_action: what the person(s) + key props are physically doing in the TOP frame
- gen_action: what the person(s) + key props are doing in the BOTTOM frame (note any outfit/identity swap)
- match: true ONLY if actions/props match AND no person wears another person's clothing/props or face
- fix: if match is false, a brief concrete fix (e.g. "give the man dark jeans instead of pink/black leggings")

Then compute:
- action_score: fraction of matched frames (0.0 to 1.0)
- correction: 1–2 concrete sentences telling the video generator EXACTLY what physical action, prop, or
  wardrobe/identity bug to fix (with timestamps) on the next take. Leave empty string if action_score >= 0.85.
"""


def action_score_from(parsed: ActionComparison) -> float:
    """Fraction of matched frames, counted in code (the model's arithmetic can disagree with its flags)."""
    if parsed.frames:
        return round(sum(f.match for f in parsed.frames) / len(parsed.frames), 3)
    return round(parsed.action_score, 3)


def _pick_action_times(dur: float, beats: Sequence[dict[str, Any]] | None = None, k: int = 6) -> list[float]:
    """Pick `k` matched timestamps across [0, dur], always checking frame 0 (0.2s) + peak action & impact."""
    base = [0.2, dur * 0.28, dur * 0.48, dur * 0.68, dur * 0.86]
    extra: list[float] = []
    if beats:
        # Highlight shortest / highest-intensity action beats (mid-swing + immediate aftermath)
        ranked = sorted(
            beats,
            key=lambda b: (
                0
                if any(
                    w in str(b.get("action", "")).lower()
                    for w in (
                        "punch",
                        "hit",
                        "slam",
                        "smash",
                        "strike",
                        "fist",
                        "throw",
                        "grab",
                        "kick",
                        "jump",
                    )
                )
                else 1,
                max(0.05, float(b.get("t1", 0)) - float(b.get("t0", 0))),
            ),
        )
        top = ranked[0]
        t0, t1 = float(top.get("t0", 0.0)), float(top.get("t1", 0.0))
        extra.extend([t0 + 0.55 * (t1 - t0), min(dur * 0.95, t1 + 0.15)])
    pts = sorted(max(0.1, min(dur - 0.1, t)) for t in [*base, *extra])
    # Deduplicate points that are too close, prioritizing `extra` peak times
    merged: list[float] = []
    for t in pts:
        if not merged or abs(t - merged[-1]) >= max(0.35, dur / (k * 3)):
            merged.append(t)
        elif any(abs(t - e) < 0.05 for e in extra):
            merged[-1] = t
    while len(merged) > k:
        # Drop the least-unique non-peak timestamp
        idx = min(
            range(len(merged)),
            key=lambda i: (
                1 if any(abs(merged[i] - e) < 0.15 for e in extra) else 0,
                min(
                    merged[i] - merged[i - 1] if i > 0 else 999.0,
                    merged[i + 1] - merged[i] if i + 1 < len(merged) else 999.0,
                ),
            ),
        )
        merged.pop(idx)
    return merged


def compare_action_frames(
    orig_clip: Path,
    gen_clip: Path,
    beats: Sequence[dict[str, Any]] | None = None,
    work_dir: Path | None = None,
    model: str | None = None,
    orig_t1: float | None = None,
) -> dict[str, Any] | None:
    """Compare original vs generated video frame-by-frame on a Before/After contact sheet using Gemini.

    Scores whether the actor performs the SAME physical actions & prop interactions (ignoring the
    camera angle change) and returns a targeted correction string if anything is missed.
    `orig_t1`: the original-clip time the generated clip covers (a `--duration` cap); default: all of it.
    `action_score` is recomputed from the per-frame `match` flags whenever the model returns them.
    """
    from google.genai import types

    from godshot import ingest

    orig_clip, gen_clip = Path(orig_clip), Path(gen_clip)
    raw = work_dir_for(gen_clip) / "raw.mp4"
    if raw.exists():
        gen_clip = raw
    try:
        o_info = ingest.probe(orig_clip, check_length=False)
        g_info = ingest.probe(gen_clip, check_length=False)
    except Exception as e:
        log.warning("action compare probe failed: %s", e)
        return None
    out_dir = Path(work_dir) if work_dir else gen_clip.parent / "action_compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    span = o_info.duration_s if orig_t1 is None else min(orig_t1, o_info.duration_s)
    in_span = [b for b in beats or [] if float(b.get("t0", 0.0)) < span]
    times = _pick_action_times(span, beats=in_span, k=6)
    o_last = o_info.duration_s - 1.2 / o_info.fps
    g_last = g_info.duration_s - 1.2 / g_info.fps
    scale = g_info.duration_s / max(span, 0.1)

    tw, th, hdr = 320, 180, 22
    sheet = Image.new("RGB", (tw * len(times), th * 2 + hdr), (18, 20, 24))
    draw = ImageDraw.Draw(sheet)
    labels: list[str] = []
    for i, t in enumerate(times):
        lbl = mmss(t)[:7]
        labels.append(lbl)
        of = Image.open(ingest.frame_at(orig_clip, min(t, o_last), out_dir / "orig")).resize((tw, th))
        gf = Image.open(ingest.frame_at(gen_clip, min(t * scale, g_last), out_dir / "gen")).resize((tw, th))
        sheet.paste(of.convert("RGB"), (i * tw, hdr))
        sheet.paste(gf.convert("RGB"), (i * tw, hdr + th))
        draw.text((i * tw + 8, 4), f"{lbl}  (top=ORIG, bot=NEW)", fill=(230, 234, 240))
    sheet_path = out_dir / "action_compare.jpg"
    sheet.save(sheet_path, quality=88)

    cfg = load_config()
    model = model or cfg.MODEL_CHEAP
    prompt = ACTION_COMPARE_PROMPT.format(labels=", ".join(labels))

    def call() -> dict[str, Any]:
        from godshot import llm

        data, _ = llm.generate_json(
            model,
            [types.Part.from_bytes(data=sheet_path.read_bytes(), mime_type="image/jpeg"), prompt],
            ActionComparison.model_json_schema(),
            client=get_model_client(),
        )
        return data

    try:
        data = cached(
            [ingest.sha256_file(orig_clip), ingest.sha256_file(gen_clip), model, "action_compare.v3"],
            call,
            kind="action_compare",
        )
        parsed = ActionComparison.model_validate(data)
    except Exception as e:
        log.warning("action compare unavailable (%s: %s)", type(e).__name__, e)
        return None
    res = {
        "action_score": action_score_from(parsed),
        "frames": [f.model_dump() for f in parsed.frames],
        "correction": parsed.correction.strip(),
        "sheet": str(sheet_path),
    }
    (out_dir / "action_compare.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    return res
