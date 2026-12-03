"""Look transfer: make a generated take match the ORIGINAL shot's air, colour and grain.

Video models tend to clear the air and clean the image. This pass measures three things in the original
clip and moves the take toward them, frame by frame, with no per-clip settings:

1. Haze (fog, snow, dust, smoke): the haze model I' = k·I + (1 - k)·A scales image contrast by exactly k, so
   the per-frame keep factor is contrast(original) / contrast(take) at the same point in time. The haze colour
   A (airlight) comes from the original's dark channel (He et al. 2009). Haze of that colour is added, more on
   far pixels when depth is available (Depth Anything, the optional 3D deps), so a person can emerge from it
   the way they do in the original. Haze is only ever added, never removed. (The dark channel alone is not
   used for the amount: bright snow and sand read as haze in it.)
2. Grade: one Lab mean and spread transfer (Reinhard et al. 2001) for the whole take, so the colour drifts
   toward the original without flicker.
3. Grain: noise level (Immerkaer 1996) of both; if the original is grainier, matching grain is added.

Black letterbox bars in the original are found and left out of every measurement.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

log = logging.getLogger(__name__)

PATCH = 15  # dark-channel window (px at ANALYSIS_W)
ANALYSIS_W = 480
MIN_KEEP = 0.15  # never fade the take below 15 % of its own image
NEAR_HAZE = 0.55  # share of the haze the nearest pixels still get when depth is used
SMOOTH = 9  # frames, for haze curves
GRADE_STRENGTH = 0.75

DepthFn = Callable[[Sequence[np.ndarray]], list[np.ndarray]]


# --------------------------------------------------------------------------- reading frames


def read_frames(video: Path, max_w: int | None = None) -> tuple[list[np.ndarray], float]:
    """All frames as RGB uint8 (optionally downscaled to `max_w`), plus fps."""
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    frames = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if max_w and rgb.shape[1] > max_w:
            h = round(rgb.shape[0] * max_w / rgb.shape[1])
            rgb = cv2.resize(rgb, (max_w, h), interpolation=cv2.INTER_AREA)
        frames.append(rgb)
    cap.release()
    if not frames:
        raise ValueError(f"no frames in {video}")
    return frames, float(fps)


def active_box(frames: Sequence[np.ndarray], black: float = 14.0) -> tuple[int, int, int, int]:
    """(y0, y1, x0, x1) without letterbox or pillarbox bars: edge rows/cols that are black in every frame."""
    stack = np.stack([f.mean(axis=2) for f in frames[:: max(1, len(frames) // 12)]])
    row = stack.max(axis=0).mean(axis=1)
    col = stack.max(axis=0).mean(axis=0)

    def span(v: np.ndarray) -> tuple[int, int]:
        idx = np.flatnonzero(v > black)
        return (0, len(v)) if idx.size == 0 else (int(idx[0]), int(idx[-1]) + 1)

    (y0, y1), (x0, x1) = span(row), span(col)
    if (y1 - y0) < 0.3 * len(row) or (x1 - x0) < 0.3 * len(col):
        return 0, len(row), 0, len(col)
    return y0, y1, x0, x1


def _small(f: np.ndarray) -> np.ndarray:
    """Downscale to ANALYSIS_W wide (area filter), the scale every measurement is made at."""
    h = round(f.shape[0] * ANALYSIS_W / f.shape[1])
    return cv2.resize(f, (ANALYSIS_W, h), interpolation=cv2.INTER_AREA)


def _crop(f: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    y0, y1, x0, x1 = box
    return f[y0:y1, x0:x1]


# --------------------------------------------------------------------------- haze


def dark_channel(img: np.ndarray, patch: int = PATCH) -> np.ndarray:
    """img float RGB in [0, 1] → per-pixel min over channels and a patch."""
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (patch, patch))
    return cv2.erode(img.min(axis=2).astype(np.float32), kernel)


def airlight(img: np.ndarray) -> np.ndarray:
    """Haze colour: mean RGB of the 0.1 % pixels with the brightest dark channel."""
    dc = dark_channel(img)
    n = max(1, dc.size // 1000)
    idx = np.argpartition(dc.ravel(), -n)[-n:]
    return np.clip(img.reshape(-1, 3)[idx].mean(axis=0), 0.05, 1.0)


def contrast(img: np.ndarray) -> float:
    """Luminance standard deviation (lightly blurred so grain does not count). Haze scales it by k."""
    g = cv2.GaussianBlur(img.mean(axis=2).astype(np.float32), (5, 5), 0)
    return float(g.std())


def haze_stats(img: np.ndarray) -> tuple[float, np.ndarray]:
    """(contrast, airlight RGB in [0, 1]). Lower contrast = hazier."""
    return contrast(img), airlight(img)


def _smooth(v: np.ndarray, w: int = SMOOTH) -> np.ndarray:
    if len(v) < 3:
        return v
    w = max(1, min(w, len(v) | 1))
    pad = w // 2
    ext = np.pad(v, [(pad, pad)] + [(0, 0)] * (v.ndim - 1), mode="edge")
    ker = np.ones(w) / w
    if v.ndim == 1:
        return np.convolve(ext, ker, mode="valid")
    return np.stack([np.convolve(ext[:, c], ker, mode="valid") for c in range(v.shape[1])], axis=1)


def haze_curve(frames: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Smoothed per-frame contrast (n,) and airlight (n, 3) for float RGB frames."""
    stats = [haze_stats(f) for f in frames]
    return _smooth(np.array([s[0] for s in stats])), _smooth(np.stack([s[1] for s in stats]))


def _at(curve: np.ndarray, u: float) -> Any:
    """Curve value at fraction u in [0, 1] of the shot (linear)."""
    x = u * (len(curve) - 1)
    i = int(np.floor(x))
    j = min(i + 1, len(curve) - 1)
    a = x - i
    return curve[i] * (1 - a) + curve[j] * a


def keep_factors(c_take: np.ndarray, c_orig_at: np.ndarray) -> np.ndarray:
    """How much of the take's own image to keep per frame so its haze matches: k = c_orig / c_take, in
    [MIN_KEEP, 1]. 1 means the take is already as hazy as the original (nothing added)."""
    return np.clip(c_orig_at / np.maximum(c_take, 1e-4), MIN_KEEP, 1.0)


def add_haze(img: np.ndarray, k: float, air: np.ndarray, depth: np.ndarray | None = None) -> np.ndarray:
    """I' = I·k(x) + A·(1 - k(x)). With depth (0 near, 1 far) far pixels get more haze, keeping the
    frame's average keep-factor at k."""
    if k >= 0.999:
        return img
    if depth is None:
        kx = np.full(img.shape[:2], k, dtype=np.float32)
    else:
        d = NEAR_HAZE + (1.0 - NEAR_HAZE) * depth  # air between camera and subject is hazy too
        d = d / max(float(d.mean()), 1e-3)
        kx = np.clip(np.power(k, d), MIN_KEEP, 1.0).astype(np.float32)
    return img * kx[..., None] + air[None, None, :] * (1.0 - kx[..., None])


# --------------------------------------------------------------------------- grade + grain


def lab_stats(frames: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Mean and std per Lab channel over frames (float RGB in [0, 1])."""
    labs = np.concatenate(
        [cv2.cvtColor(f.astype(np.float32), cv2.COLOR_RGB2LAB).reshape(-1, 3) for f in frames]
    )
    return labs.mean(axis=0), labs.std(axis=0) + 1e-6


def grade(img: np.ndarray, src: tuple[np.ndarray, np.ndarray], dst: tuple[np.ndarray, np.ndarray],
          strength: float = GRADE_STRENGTH) -> np.ndarray:  # fmt: skip
    """Move img's Lab statistics from `src` toward `dst` (scale clamped to [0.5, 2])."""
    lab = cv2.cvtColor(img.astype(np.float32), cv2.COLOR_RGB2LAB)
    scale = np.clip(dst[1] / src[1], 0.5, 2.0)
    moved = (lab - src[0]) * scale + dst[0]
    lab = lab * (1 - strength) + moved * strength
    return np.clip(cv2.cvtColor(lab.astype(np.float32), cv2.COLOR_LAB2RGB), 0.0, 1.0)


def noise_sigma(img: np.ndarray) -> float:
    """Immerkaer's fast noise estimate on the luminance of a float RGB image (units of [0, 1])."""
    g = img.mean(axis=2).astype(np.float32)
    m = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float32)
    h, w = g.shape
    conv = np.abs(cv2.filter2D(g, -1, m))[1:-1, 1:-1]
    return float(np.sqrt(np.pi / 2) * conv.sum() / (6 * (w - 2) * (h - 2)))


# --------------------------------------------------------------------------- the pass


def _depth_fn() -> DepthFn | None:
    try:
        from godshot import reproject

        if reproject.available():
            return reproject.estimate_depth_batch
    except Exception as e:  # optional deps missing or broken
        log.info("depth unavailable for look transfer (%s)", e)
    return None


def _far_maps(disps: list[np.ndarray]) -> list[np.ndarray]:
    """Depth Anything gives disparity (high = near). → 0 near, 1 far, per frame."""
    out = []
    for d in disps:
        lo, hi = np.percentile(d, 2), np.percentile(d, 98)
        out.append(np.clip(1.0 - (d - lo) / max(hi - lo, 1e-6), 0.0, 1.0).astype(np.float32))
    return out


def _write(frames: list[np.ndarray], fps: float, audio_from: Path, out: Path) -> None:
    h, w = frames[0].shape[:2]
    ff = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [
        ff, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", f"{fps}", "-i", "-",
        "-i", str(audio_from), "-map", "0:v", "-map", "1:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-c:a", "copy",
        "-shortest", str(out),
    ]  # fmt: skip
    proc = subprocess.run(cmd, input=b"".join(f.tobytes() for f in frames), capture_output=True)
    if proc.returncode:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode(errors='replace')[-400:]}")


def match_look(
    orig_clip: Path,
    take: Path,
    out: Path,
    use_depth: bool = True,
    depth_fn: DepthFn | None = None,
    haze: bool = True,
    color: bool = True,
    grain: bool = True,
    seed: int = 0,
) -> dict[str, Any]:
    """Write `out` = `take` with the original's haze, grade and grain. Returns what was measured and done."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    orig_small, _ = read_frames(Path(orig_clip), ANALYSIS_W)
    box = active_box(orig_small)
    o = [_crop(f, box).astype(np.float32) / 255.0 for f in orig_small]
    frames, fps = read_frames(Path(take))
    t_small = [_small(f.astype(np.float32) / 255.0) for f in frames]
    n = len(frames)
    us = np.linspace(0.0, 1.0, n)
    stats: dict[str, Any] = {"frames": n, "letterbox": list(box), "haze": None, "grade": None, "grain": None}

    work = [f.astype(np.float32) / 255.0 for f in frames]
    if haze:
        t_o, air_o = haze_curve(o)
        t_t, _ = haze_curve(t_small)
        target = np.array([_at(t_o, u) for u in us])
        ks = keep_factors(t_t, target)
        depths = None
        if use_depth and ks.min() < 0.999:
            fn = depth_fn or _depth_fn()
            if fn is not None:
                depths = _far_maps(fn(frames))
        for i in range(n):
            d = None
            if depths is not None:
                d = cv2.resize(
                    depths[i], (work[i].shape[1], work[i].shape[0]), interpolation=cv2.INTER_LINEAR
                )
            work[i] = add_haze(work[i], float(ks[i]), _at(air_o, us[i]).astype(np.float32), d)
        stats["haze"] = {
            "orig_contrast": [round(float(x), 3) for x in t_o[:: max(1, len(t_o) // 8)]],
            "take_contrast": [round(float(x), 3) for x in t_t[:: max(1, n // 8)]],
            "keep": [round(float(x), 3) for x in ks[:: max(1, n // 8)]],
            "added": bool(ks.min() < 0.999),
            "depth": depths is not None,
        }
    if color:
        sample = [_small(w) for w in work[::4]]
        src, dst = lab_stats(sample), lab_stats(o[::4])
        work = [grade(w, src, dst) for w in work]
        stats["grade"] = {
            "take_lab_mean": src[0].round(2).tolist(),
            "orig_lab_mean": dst[0].round(2).tolist(),
        }
    if grain:
        so = float(np.median([noise_sigma(f) for f in o[::4]]))
        st = float(np.median([noise_sigma(_small(w)) for w in work[::4]]))  # both at ANALYSIS_W
        add = float(np.sqrt(max(so * so - st * st, 0.0))) * (work[0].shape[1] / ANALYSIS_W) ** 0.5
        if add > 1e-3:
            rng = np.random.default_rng(seed)
            work = [
                np.clip(w + rng.normal(0.0, add, w.shape[:2])[..., None].astype(np.float32), 0, 1)
                for w in work
            ]
        stats["grain"] = {
            "orig_sigma": round(so, 4),
            "take_sigma": round(st, 4),
            "added_sigma": round(add, 4),
        }
    _write([(w * 255.0 + 0.5).astype(np.uint8) for w in work], fps, Path(take), out)
    return stats
