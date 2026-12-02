"""Render proxies (not the indexing proxy of proxy.py): the part of a clip the plan uses, at the output frame size, made once.

Remotion renders a clip by extracting, for every output frame, the source frame at that time
(OpenChatCut's /proxy?src=…&time=10.234 requests). From a 4K source that is a 3840x2160 decode
and an 8.3-megapixel frame handed to Chrome per output frame, of which a 9:16 fill shows a
1080x1920 centre crop. A proxy holds only what the video shows: the clip's source range (plus a
second either side for transitions), centre-cropped to the frame's shape and no larger than the
frame. OpenChatCut then imports a short 1080p H.264/AAC file instead of the whole 4K original,
which it would otherwise re-encode first (Sony PCM audio is not "browser-aligned").

Cached like normalized/: one file per (original's sha256, range, size) in <data_dir>/render-proxy/,
made by ffmpeg into a .tmp file and renamed, reused by every later build of the same cut.
Measured before/after on the same 15 s video: README, Render speed.
"""

from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import UserError
from .probe import probe
from .tools import run

log = logging.getLogger("videoauto")

DIR = "render-proxy"
VERSION = 2            # in the file name: proxies of an older recipe are never reused
HANDLE = 1.0          # seconds of source kept before and after the used range
# effects that move, turn or warp the picture show what lies outside the frame: no crop for them
UNCROPPED_EFFECTS = frozenset({"builtin:fx-shake", "builtin:fx-fisheye", "builtin:fx-kaleidoscope"})
KEEP_DAYS = 30        # proxies unused for this long are deleted
WORKERS = 3           # proxies made at once (each ffmpeg is itself multi-threaded)


@dataclass(frozen=True)
class Proxy:
    path: Path
    first_frame: int      # project frame of the original where the proxy starts


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _filter(src_w: int, src_h: int, canvas: tuple[int, int], fill: bool, crop: bool) -> tuple[str, tuple[int, int]]:
    """ffmpeg -vf and the proxy's size. Never scales up."""
    cw, ch = canvas
    if fill and crop:
        # centre crop to the frame's shape (what occ's fill shows), then down to the frame
        kw, kh = (src_w, src_w * ch / cw) if src_w * ch <= src_h * cw else (src_h * cw / ch, src_h)
        w = _even(min(cw, kw))
        h = _even(w * ch / cw)
        return f"crop={_even(kw)}:{_even(kh)},scale={w}:{h}:flags=lanczos,setsar=1", (w, h)
    s = max(cw / src_w, ch / src_h) if fill else min(cw / src_w, ch / src_h)
    s = min(1.0, s)
    w, h = _even(src_w * s), _even(src_h * s)
    return f"scale={w}:{h}:flags=lanczos,setsar=1", (w, h)


def wanted(src_w: int, src_h: int, canvas: tuple[int, int]) -> bool:
    """Worth a proxy: the source has more pixels than the frame can show."""
    return src_w * src_h > canvas[0] * canvas[1] * 1.05


def ensure(src: Path, sha: str, clip: dict, duration: float, fps: int, canvas: tuple[int, int],
           fill: bool, cache_dir: Path) -> Proxy:
    """The proxy for `clip` (source seconds in/out of `src`), made the first time."""
    pr = probe(src)
    crop = not any(e["id"] in UNCROPPED_EFFECTS for e in clip.get("effects") or [])
    vf, (w, h) = _filter(pr.width, pr.height, canvas, fill, crop)
    a = max(0, round(clip["in"] * fps) - round(HANDLE * fps))
    b = min(math.floor(duration * fps), round(clip["out"] * fps) + round(HANDLE * fps))
    out = cache_dir / DIR / f"{sha}-{fps}-{a}-{b}-{w}x{h}{'c' if fill and crop else ''}-v{VERSION}.mp4"
    if out.is_file() and out.stat().st_size > 0:
        os.utime(out)                       # used: not pruned
        return Proxy(out, a)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".tmp.mp4")
    t0 = time.monotonic()
    args = ["ffmpeg", "-v", "error", "-y", "-ss", f"{a / fps:.6f}", "-i", str(src), "-t", f"{(b - a) / fps:.6f}",
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-g", str(fps // 2), "-bf", "0", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
    try:
        run(args, file=src)
        got, start = probe(tmp), video_start(tmp)
        if (got.width, got.height) != (w, h) or got.duration < (b - a) / fps - 0.2 or abs(start) > 0.25 / fps:
            # start: a first frame shown later than 0 (B-frame delay without an edit list) put every
            # clip one frame late in the render, measured 2026-12-01
            raise UserError(f"proxy của '{src.name}' ra {got.width}x{got.height}, {got.duration:.2f} giây, khung đầu "
                            f"ở {start:.3f} giây; cần {w}x{h}, {(b - a) / fps:.2f} giây, khung đầu ở 0")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    log.info("  proxy %s %.1f-%.1fs → %dx%d (%.1f giây): %s", src.name, a / fps, b / fps, w, h,
             time.monotonic() - t0, out.name)
    return Proxy(out, a)


def video_start(path: Path) -> float:
    """When the first video frame is shown (stream start_time)."""
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=start_time",
               "-of", "default=nw=1:nk=1", str(path)], file=path).stdout.decode().strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def prune(cache_dir: Path, days: int = KEEP_DAYS) -> None:
    """Delete proxies no build used for `days` (they are cheap to make again)."""
    d = cache_dir / DIR
    if not d.is_dir():
        return
    cutoff = time.time() - days * 86400
    for p in d.glob("*.mp4"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass
