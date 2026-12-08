"""Continuity sheet: what the original shot looks like, written down once, used by every re-shoot.

A video model fills anything the prompt leaves out with its own defaults (clear sky, a hood that was never
there, a collar that drops halfway). The sheet records, from the ORIGINAL clip:

- each person's face and hair, every garment AND how it is worn, what they hold;
- the setting, weather and atmosphere (fog, snow, dust, smoke, rain) and how visibility changes over time;
- light, colour palette and image texture (grain, softness);
- `must_keep`: short yes/no statements a checker can test on a generated take.

`extract_sheet` makes it (one cached model call); people can edit the JSON before rendering.
`sheet_prompt` turns it into prompt text. `check_take` tests a generated take against `must_keep` and
writes fix lines for a retry (no Decisions API needed).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from godshot.cache import cached
from godshot.config import get_model_client, load_config
from godshot.schema import SceneV1

log = logging.getLogger(__name__)

SHEET_VERSION = "continuity.v1"
VISIBILITY = ("clear", "light haze", "fog", "dense fog or whiteout", "dark")


class WardrobeItem(BaseModel):
    item: str
    how_worn: str = ""


class PersonLook(BaseModel):
    who: str
    design: str = ""
    face_and_hair: str = ""
    wardrobe: list[WardrobeItem] = Field(default_factory=list)
    holds: str = ""


class AtmosphereSpan(BaseModel):
    t0: float = Field(ge=0)
    t1: float = Field(ge=0)
    description: str


class ContinuitySheet(BaseModel):
    version: str = SHEET_VERSION
    people: list[PersonLook] = Field(default_factory=list)
    setting: str = ""
    weather: str = ""
    visibility: str = ""
    atmosphere_over_time: list[AtmosphereSpan] = Field(default_factory=list)
    lighting: str = ""
    palette: str = ""
    texture: str = ""
    must_keep: list[str] = Field(default_factory=list)

    def save(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> ContinuitySheet:
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _short(n: int) -> Any:
    return Field(max_length=n)


class _WardrobeReply(BaseModel):
    item: str = _short(80)
    how_worn: str = _short(240)


class _PersonReply(BaseModel):
    who: str = _short(160)
    design: str = _short(240)
    face_and_hair: str = _short(300)
    wardrobe: list[_WardrobeReply] = Field(max_length=8)
    holds: str = _short(120)


class _SpanReply(BaseModel):
    t0: float
    t1: float
    description: str = _short(200)


class _SheetReply(BaseModel):
    """What the model must return: every field required, every string capped, so a reply cannot spend its
    budget on one field and leave the rest empty."""

    people: list[_PersonReply] = Field(max_length=6)
    setting: str = _short(240)
    weather: str = _short(240)
    visibility: str = _short(40)
    atmosphere_over_time: list[_SpanReply] = Field(min_length=1, max_length=6)
    lighting: str = _short(200)
    palette: str = _short(200)
    texture: str = _short(160)
    must_keep: list[str] = Field(min_length=4, max_length=12)


def _complete(data: dict[str, Any]) -> None:
    """Reject a reply that is cut short or missing the parts the re-shoot depends on."""
    try:
        reply = _SheetReply.model_validate(data)
    except Exception as e:
        raise ValueError(f"incomplete continuity sheet: {e}") from e
    if not reply.weather.strip() or not reply.visibility.strip():
        raise ValueError("continuity sheet without weather or visibility")


SHEET_PROMPT = """You are a film continuity supervisor watching one continuous shot, {dur:.1f} seconds long,
plus maybe extra close-up stills of the same people. A video generator will re-shoot this moment from a new
camera angle. Write down everything it must keep so the new shot looks like the SAME film.

Name people with these exact descriptions (labels from a quick first pass: use them as names, but they can
be wrong about clothes, so describe the clothes you actually SEE):
{names}
{closeups}
Fill in:
- people: for each person, design: what makes THIS character recognisable and different from a generic
  person of the same kind, as an artist would brief a lookalike: head and face shape, nose, jaw, eyes,
  proportions and build, age, posture, how stylised or caricatured they are, how clean or worn they look;
  face_and_hair (face, eyes, skin, hair colour, length, style, how the wind moves
  it); wardrobe: every garment and exactly how it is worn (hood up or down, collar up over the mouth or
  open, scarf, gloves, buttons) and whether that changes during the shot. For each garment give its fit
  (skin-tight, fitted, loose, baggy), its condition (clean, worn, grimy, stained, torn, patched), and any
  straps, belts, harnesses or bands over it; generators default to clean, loose, generic clothes, so these
  details matter most; holds: what each hand holds.
  {still_rule}
- setting: the place, ground and background in one or two sentences.
- weather: precipitation, wind, and particles in the air (snow, dust, smoke, rain), with direction. One
  or two sentences.
- visibility: one of {vis}.
- atmosphere_over_time: time spans (seconds) saying how visibility and atmosphere change, e.g. a person
  starting as a faint shape inside fog and becoming clear as they approach. Use one span if nothing changes.
- lighting: direction, softness, time of day, how it changes.
- palette: dominant colours, saturation and contrast.
- texture: film grain, softness, motion blur, depth of field.
- must_keep: 6 to 12 short statements a person could answer yes or no from a single frame of a new take
  (e.g. "the air is thick with blowing snow", "her collar covers her nose and mouth"). Cover the
  atmosphere, every person's look and how they wear their clothes, and the colour palette.
Describe only what is visible. Keep every field short and fill in every field. Never use camera words
like "foreground" or "left of frame".
"""


def _names(scene: SceneV1) -> str:
    return "\n".join(f"- {a.visual_description}" for a in scene.actors) or "- (no people)"


def extract_sheet(
    clip: Path,
    scene_orig: SceneV1,
    identity_refs: Sequence[Path] = (),
    model: str | None = None,
    shot_closeups: Sequence[Path] = (),
) -> ContinuitySheet | None:
    """One cached video call on the ORIGINAL clip. Returns None (with a warning) if it fails, so a re-shoot
    never blocks on it. `identity_refs` may come from elsewhere in the film (face and hair only);
    `shot_closeups` are crops of THIS shot (`face_refs`), so they are trusted for clothes too."""
    from google.genai import types

    from godshot import ingest, llm
    from godshot.reshoot import _jpeg

    cfg = load_config()
    model = model or cfg.MODEL_CHEAP
    clip = Path(clip)
    n_id, n_shot = len(identity_refs), len(shot_closeups)
    closeups = (
        f"After the video come {n_id + n_shot} still(s)"
        + (f": the first {n_id} are close-ups from elsewhere in the film" if n_id else "")
        + (f"{'; the last' if n_id else ': all'} {n_shot} are close-ups cut from THIS shot" if n_shot else "")
        + ".\n"
        if n_id + n_shot
        else ""
    )
    still_rule = (
        "Close-ups from THIS shot show the real clothes: trust them over the labels. "
        if n_shot
        else ""
    ) + ("Close-ups from elsewhere in the film may show other clothes: use those for the face and hair only."
         if n_id else "")  # fmt: skip
    prompt = SHEET_PROMPT.format(
        dur=scene_orig.clip.duration_s, names=_names(scene_orig), vis=", ".join(f'"{v}"' for v in VISIBILITY),
        closeups=closeups, still_rule=still_rule.strip(),
    )  # fmt: skip
    stills = [_jpeg(Path(r)) for r in (*identity_refs, *shot_closeups)]

    def call() -> dict[str, Any]:
        uri = ingest.upload(clip)
        contents: list[Any] = [ingest.video_part(uri, max(cfg.FPS, 4))]
        contents += [types.Part.from_bytes(data=s, mime_type="image/jpeg") for s in stills]
        data, used = llm.generate_json(
            model, [*contents, prompt], _SheetReply.model_json_schema(), client=get_model_client(),
            check=_complete,
        )  # fmt: skip
        log.info("continuity sheet written by %s", used)
        return data

    try:
        key = [ingest.sha256_file(clip), *stills, model, prompt, SHEET_VERSION, "reply.v3"]
        sheet = ContinuitySheet.model_validate(cached(key, call, kind="continuity"))
    except Exception as e:
        log.warning("continuity sheet unavailable for %s (%s: %s)", clip.name, type(e).__name__, e)
        return None
    dur = scene_orig.clip.duration_s
    spans = []
    for a in sorted(sheet.atmosphere_over_time, key=lambda a: a.t0):
        t0, t1 = min(a.t0, dur), min(max(a.t1, a.t0), dur)
        if a.description.strip():
            spans.append(AtmosphereSpan(t0=round(t0, 2), t1=round(t1, 2), description=a.description.strip()))
    sheet.atmosphere_over_time = spans
    sheet.must_keep = [m.strip() for m in sheet.must_keep if m.strip()][:12]
    sheet.version = SHEET_VERSION
    return sheet


def _person_lines(sheet: ContinuitySheet) -> list[str]:
    lines = []
    for p in sheet.people:
        wear = "; ".join(f"{w.item} ({w.how_worn})" if w.how_worn else w.item for w in p.wardrobe)
        parts = [
            f"Character design: {p.design.strip()}." if p.design.strip() else "",
            p.face_and_hair.strip(),
            f"Outfit: {wear}." if wear else "",
            f"Holds: {p.holds}." if p.holds else "",
        ]
        lines.append(f"- {p.who.strip()}: " + " ".join(x for x in parts if x))
    return lines


def sheet_prompt(
    sheet: ContinuitySheet, time_scale: float = 1.0, people_text: str = "", identity_refs: bool = False
) -> str:
    """Prompt text for a re-shoot. `people_text` (hand-written appearance) replaces the sheet's people.
    `time_scale` > 1 means the take plays the shot faster, so atmosphere times shrink to match."""
    out = []
    face = "; the first reference images are close-ups for the FACE and HAIR only" if identity_refs else ""
    people = people_text.strip() or "\n".join(_person_lines(sheet))
    if people:
        out.append(
            f"APPEARANCE (keep EXACTLY the same in every frame and from every angle{face}; this wins over "
            f"any other description of the people in this prompt):\n{people}"
        )
    look = [
        f"- Setting: {sheet.setting}" if sheet.setting else "",
        f"- Weather: {sheet.weather}" if sheet.weather else "",
        f"- Visibility: {sheet.visibility}" if sheet.visibility else "",
        f"- Lighting: {sheet.lighting}" if sheet.lighting else "",
        f"- Colour: {sheet.palette}" if sheet.palette else "",
        f"- Image texture: {sheet.texture}" if sheet.texture else "",
    ]
    look += [
        f"- {a.t0 / time_scale:.1f}s to {a.t1 / time_scale:.1f}s: {a.description}"
        for a in sheet.atmosphere_over_time
    ]
    look = [x for x in look if x]
    if look:
        out.append(
            "ATMOSPHERE AND LOOK (match the original shot exactly; this matters as much as the people; never "
            "clear up the air or change the weather):\n" + "\n".join(look)
        )
    if sheet.must_keep:
        out.append("MUST STAY TRUE IN EVERY FRAME:\n" + "\n".join(f"- {m}" for m in sheet.must_keep))
    return "\n".join(out)


# --------------------------------------------------------------------------- checking a take


class ItemCheck(BaseModel):
    item: str
    kept: bool
    seen: str = ""


class TakeCheck(BaseModel):
    items: list[ItemCheck] = Field(default_factory=list)
    fix: str = ""


CHECK_PROMPT = """{faces}The next {n_orig} images are frames of an ORIGINAL film shot. The next {n_take}
images are frames of a NEW take that re-shoots the same moment from another camera angle (a different angle
and framing are expected and fine; ignore any "AI-generated" badge).

Be strict about people: a person is only kept if they are the SAME character as in the original frames,
with the same face shape, nose, eyes, proportions, age and how worn or clean they look. A lookalike in
similar clothes is NOT kept. Also judge the image style (softness, glow, grain, how stylised) against the
original frames.

Statements starting "Camera angle:" describe the NEW view and win over the others: if one says something is
NOT in the shot, it must be absent, and any other statement about that thing (e.g. a door behind the people)
counts as kept when it is absent.

For each statement below, say whether it is true in the NEW take across its frames (kept), and in a few
words what you see instead if not (seen):
{items}

Then write `fix`: one short paragraph of direct instructions for the video generator that would make every
failed statement true in the next take (e.g. "Keep the air filled with thick blowing snow from the first
frame to the last; she starts as a faint shape in the fog"). Leave it empty if everything is kept.
"""


def identity_items(sheet: ContinuitySheet) -> list[str]:
    """Yes/no statements that fail a redesigned character or a changed image style, so a take with the right
    clothes on the wrong face (or crisp modern CG in place of a soft, glowing film) does not pass."""
    out = [
        f"Same character as the original, not a lookalike: {p.who.strip()} ({p.design.strip().rstrip('.')})."
        for p in sheet.people
        if p.who.strip() and p.design.strip()
    ]
    if sheet.texture.strip():
        out.append(f"The image style matches the original: {sheet.texture.strip().rstrip('.')}.")
    return out


def _view_of(cam: tuple[float, float, float], ax: float, ay: float, facing: float) -> tuple[str, str]:
    """Which way a camera sees a person: ("front"|"three-quarter front"|"profile"|"three-quarter back"|
    "back", "left"|"right"|""), from the angle between their facing and the direction to the camera."""
    import math

    from godshot import geometry

    to_cam = math.degrees(math.atan2(-(cam[0] - ax), cam[1] - ay))  # same convention as yaw/facing
    off = geometry.wrap180(to_cam - facing)  # 0 = camera at their nose, +90 = at their left
    a = abs(off)
    view = (
        "front" if a < 35 else "three-quarter front" if a < 65 else "profile" if a < 115
        else "three-quarter back" if a < 145 else "back"
    )  # fmt: skip
    side = "" if view in ("front", "back") else ("left" if off > 0 else "right")
    return view, side


def camera_items(scene_orig: SceneV1, scene_edited: SceneV1, max_items: int = 2) -> list[str]:
    """Yes/no statements about the NEW camera angle, worked out from the edited map: for each person
    the new camera sees from a different side than the original did, say from which side (e.g. "seen in
    profile from their left side"). Lets `check_take` fail a take that kept the look but ignored the move."""
    from godshot import geometry

    out: list[str] = []
    t = min(scene_orig.clip.duration_s, scene_edited.clip.duration_s) / 2
    for a in scene_edited.actors:
        orig = next((o for o in scene_orig.actors if o.id == a.id), None)
        if orig is None:
            continue
        ax, ay, f, vis = geometry.interp_actor(a, t)
        ox, oy, of, _ = geometry.interp_actor(orig, t)
        cam_e = geometry.interp_camera(scene_edited, t)
        if not vis or not geometry.in_view(cam_e, (ax, ay), scene_edited.camera.hfov_deg):
            continue
        new = _view_of(cam_e, ax, ay, f)
        old = _view_of(geometry.interp_camera(scene_orig, t), ox, oy, of)
        if new[0] == old[0]:
            continue
        who = _short_name(a.visual_description or a.id)
        side = f" from their {new[1]} side" if new[1] else ""
        what = {"front": "from the front, facing the camera", "back": "from behind, back to the camera"}.get(
            new[0], f"in {new[0]}{side}"
        )
        out.append(f"Camera angle: the {who} is seen {what} (the original showed them {old[0]}).")
        if len(out) >= max_items:
            break
    return out + _tilt_items(scene_orig, scene_edited, t) + _out_of_frame_items(scene_orig, scene_edited, t)


def _tilt_items(scene_orig: SceneV1, scene_edited: SceneV1, t: float) -> list[str]:
    """A check item for a raised, lowered or tilted camera, so a take shot at eye level fails."""
    from godshot import geometry
    from godshot.reshoot import tilt_phrase

    h, p = geometry.interp_tilt(scene_edited, t)
    oh, op = geometry.interp_tilt(scene_orig, min(t, scene_orig.clip.duration_s))
    phrase = tilt_phrase(h, p)
    if phrase is None or (abs(h - oh) < 0.3 and abs(p - op) < 5):
        return []
    return [f"Camera angle: this is {phrase}, not an eye-level shot."]


def _short_name(text: str) -> str:
    text = re.sub(r"^(the|a|an) ", "", text.strip().rstrip("."), flags=re.IGNORECASE)
    if len(text) <= 60:
        return text
    words = text[:57].rsplit(" ", 1)[0].rstrip(",;").split()
    while words and words[-1].lower() in {"and", "with", "of", "in", "a", "an", "the", "holding"}:
        words.pop()
    return " ".join(words).rstrip(",;")


def _out_of_frame_items(
    scene_orig: SceneV1, scene_edited: SceneV1, t: float, max_items: int = 3
) -> list[str]:
    """People and things the original camera saw that the new one cannot (behind or beside it), e.g. the
    door a reverse angle turns its back on. Without these the generator drifts back to the original view."""
    from godshot import geometry

    cam_o, cam_e = geometry.interp_camera(scene_orig, t), geometry.interp_camera(scene_edited, t)
    hfov_o, hfov_e = scene_orig.camera.hfov_deg, scene_edited.camera.hfov_deg
    things: list[tuple[str, tuple[float, float]]] = []
    for a in scene_edited.actors:
        ax, ay, _, vis = geometry.interp_actor(a, t)
        if vis:
            things.append((a.visual_description or a.id, (ax, ay)))
    things += [(o.visual_description or o.type, (o.center[0], o.center[1])) for o in scene_edited.objects]
    out = []
    for name, p in things:
        if geometry.in_view(cam_o, p, hfov_o) and not geometry.in_view(cam_e, p, hfov_e):
            where = "it is behind or beside the new camera"
            out.append(f"Camera angle: the {_short_name(name)} is NOT in the shot ({where}).")
        if len(out) >= max_items:
            break
    return out


def _frames(video: Path, k: int, out_dir: Path) -> list[Path]:
    from godshot import ingest

    info = ingest.probe(video, check_length=False)
    last = info.duration_s - 1.2 / info.fps
    return [ingest.frame_at(video, min((i + 0.5) / k * info.duration_s, last), out_dir) for i in range(k)]


def check_take(
    orig_clip: Path,
    take: Path,
    sheet: ContinuitySheet,
    work_dir: Path,
    k: int = 6,
    model: str | None = None,
    extra_items: Sequence[str] = (),
    n_orig: int = 5,
    size: int = 1024,
    faces: Sequence[Path] = (),
) -> dict[str, Any] | None:
    """Score a take (use the UNLABELLED raw video) against `sheet.must_keep` plus `extra_items` (e.g.
    `camera_items`, so a take that ignores the requested angle fails). Returns
    {"score", "kept", "n", "items", "fix", "model"}, or None when there is nothing to check or the call
    fails."""
    from google.genai import types

    from godshot import ingest, llm
    from godshot.reshoot import _jpeg

    statements = [*sheet.must_keep, *identity_items(sheet), *[s for s in extra_items if s.strip()]]
    if not statements:
        return None
    model = model or load_config().MODEL_CHEAP
    work_dir = Path(work_dir)
    # Faces need detail: enough original frames to see each person, at a size where a nose shape shows.
    orig = [_jpeg(p, size) for p in _frames(Path(orig_clip), n_orig, work_dir / "orig_frames")]
    new = [_jpeg(p, size) for p in _frames(Path(take), k, work_dir / "take_frames")]
    face_imgs = [_jpeg(Path(f), 768) for f in faces]
    face_note = (
        f"The first {len(face_imgs)} images are close-ups of the people's faces in the ORIGINAL shot; "
        "compare every face in the new take against them.\n"
        if face_imgs
        else ""
    )
    prompt = CHECK_PROMPT.format(
        faces=face_note, n_orig=len(orig), n_take=len(new), items="\n".join(f"- {m}" for m in statements)
    )
    if not face_imgs:
        prompt = prompt.replace("The next", "The first", 1)
    used: dict[str, str] = {}

    def call() -> dict[str, Any]:
        parts = [types.Part.from_bytes(data=b, mime_type="image/jpeg") for b in (*face_imgs, *orig, *new)]
        data, m = llm.generate_json(
            model, [*parts, prompt], TakeCheck.model_json_schema(), client=get_model_client()
        )
        used["model"] = m
        return data

    try:
        key = [ingest.sha256_file(Path(take)), *face_imgs, *orig, model, prompt, "take-check.v2"]
        res = TakeCheck.model_validate(cached(key, call, kind="continuity_check"))
    except Exception as e:
        log.warning("continuity check failed for %s (%s: %s)", Path(take).name, type(e).__name__, e)
        return None
    n = len(res.items) or len(statements)
    kept = sum(i.kept for i in res.items)
    out = {
        "score": round(kept / max(n, 1), 3),
        "kept": kept,
        "n": n,
        "items": [i.model_dump() for i in res.items],
        "fix": res.fix.strip(),
        "model": used.get("model", model),
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "continuity_check.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------------- face close-ups

FACE_FRAMES = 8


class _FaceBox(BaseModel):
    person: int = Field(ge=0)
    frame: int = Field(ge=0)
    box: list[int] = Field(min_length=4, max_length=4)  # ymin, xmin, ymax, xmax on a 0..1000 grid


class _FaceReply(BaseModel):
    faces: list[_FaceBox] = Field(default_factory=list, max_length=12)


FACE_PROMPT = """These {n} images are frames of one film shot, numbered 0 to {last}. The people are:
{people}

For each person, pick the ONE frame where their face is largest, sharpest and most visible (not turned
away, not covered by a hand or another person), and give a box around their head and shoulders in that
frame as [ymin, xmin, ymax, xmax] on a 0 to 1000 grid. Skip a person whose face is never visible.
"""


def face_refs(
    clip: Path, scene_orig: SceneV1, out_dir: Path, model: str | None = None, max_side: int = 768
) -> list[Path]:
    """Close-up head-and-shoulders crop of each person, from the ORIGINAL clip, located by one cached model
    call on a few frames (geometry-based crops miss people the map puts near the frame edge). Used as
    identity references for the generator and shown to the take check. Returns [] on any failure."""
    from google.genai import types
    from PIL import Image

    from godshot import ingest, llm
    from godshot.reshoot import _jpeg

    if not scene_orig.actors:
        return []
    model = model or load_config().MODEL_CHEAP
    out_dir = Path(out_dir)
    try:
        info = ingest.probe(Path(clip), check_length=False)
        last = info.duration_s - 1.2 / info.fps
        ts = [min((i + 0.5) / FACE_FRAMES * info.duration_s, last) for i in range(FACE_FRAMES)]
        frames = [ingest.frame_at(Path(clip), t, out_dir / "frames", max_w=1280) for t in ts]
        imgs = [_jpeg(p, 1024) for p in frames]
        people = "\n".join(f"{i}: {a.visual_description}" for i, a in enumerate(scene_orig.actors))
        prompt = FACE_PROMPT.format(n=len(imgs), last=len(imgs) - 1, people=people)

        def call() -> dict[str, Any]:
            parts = [types.Part.from_bytes(data=b, mime_type="image/jpeg") for b in imgs]
            data, _ = llm.generate_json(
                model, [*parts, prompt], _FaceReply.model_json_schema(), client=get_model_client()
            )
            return data

        key = [ingest.sha256_file(Path(clip)), *imgs, model, prompt, "face-refs.v1"]
        reply = _FaceReply.model_validate(cached(key, call, kind="continuity_faces"))
    except Exception as e:
        log.warning("face close-ups unavailable (%s: %s)", type(e).__name__, e)
        return []
    out: list[Path] = []
    seen: set[int] = set()
    for f in reply.faces:
        if f.person in seen or f.person >= len(scene_orig.actors) or f.frame >= len(frames):
            continue
        y0, x0, y1, x1 = (max(0, min(1000, v)) / 1000 for v in f.box)
        if y1 - y0 < 0.05 or x1 - x0 < 0.03:
            continue
        im = Image.open(frames[f.frame]).convert("RGB")
        w, h = im.size
        py, px = (y1 - y0) * 0.15, (x1 - x0) * 0.15  # a little room around the head
        crop = im.crop((int(max(0, x0 - px) * w), int(max(0, y0 - py) * h),
                        int(min(1, x1 + px) * w), int(min(1, y1 + py) * h)))  # fmt: skip
        if min(crop.size) < 48:
            continue
        scale = max_side / max(crop.size)
        if scale > 1:
            crop = crop.resize((round(crop.size[0] * scale), round(crop.size[1] * scale)), Image.LANCZOS)
        path = out_dir / f"face_{scene_orig.actors[f.person].id}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        crop.save(path, quality=92)
        out.append(path)
        seen.add(f.person)
    log.info("face close-ups: %d of %d people", len(out), len(scene_orig.actors))
    return out
