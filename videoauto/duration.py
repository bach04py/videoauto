"""How long the video is, whether the footage can fill it, how to cut it, and how long the render
will take.

Length: the end of the script's last timed beat ("12-15s | ...", "2:45-3:00 | ..."). The script is
what the user wrote for this video, so a 30-second script never runs with a 15-second config.
brief.duration in config.yaml is only the fallback, for a script without timestamps or when the
model writes the script. 5 to 180 seconds.
"""

from __future__ import annotations

import json
import logging
import os
import re
import statistics
from pathlib import Path

from .errors import UserError

log = logging.getLogger("videoauto")

MIN_SECONDS, MAX_SECONDS = 5, 180

_T = r"(?:\d{1,2}:\d{2}(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
# a timed beat at the start of a line: "0-3s", "12 - 15 giây", "0:00-0:03", "[1:30–1:45]", "2:45-3:00 |"
_BEAT = re.compile(rf"^\s*\[?\s*(?P<a>{_T})\s*(?:s|giây)?\s*[-–—]\s*(?P<b>{_T})\s*(?P<unit>s\b|giây|gi\b)?\s*(?P<after>.?)",
                   re.IGNORECASE)


def _seconds(t: str) -> float:
    t = t.replace(",", ".")
    if ":" in t:
        m, s = t.split(":", 1)
        return int(m) * 60 + float(s)
    return float(t)


def script_end(script: str) -> float | None:
    """End of the last timed beat, or None when the script has no timestamps. A range only counts
    as a beat when it is clearly a time: m:ss, a unit (s / giây), or followed by | ] or :."""
    ends = []
    for line in script.splitlines():
        m = _BEAT.match(line)
        if not m:
            continue
        clock = ":" in m.group("a") or ":" in m.group("b")
        if not (clock or m.group("unit") or m.group("after") in ("|", "]", ":")):
            continue
        a, b = _seconds(m.group("a")), _seconds(m.group("b"))
        if b > a:
            ends.append(b)
    return max(ends) if ends else None


def effective(script: str, fallback: float) -> tuple[float, str]:
    """(seconds, where it came from). Raises UserError outside 5-180 s."""
    end = script_end(script) if script else None
    if end is None:
        why = ("brief.duration trong config.yaml (kịch bản không có mốc thời gian)" if script
               else "brief.duration trong config.yaml (model tự viết kịch bản)")
        return fallback, why
    if not MIN_SECONDS <= end <= MAX_SECONDS:
        raise UserError(f"Kịch bản kết thúc ở giây {end:g}: video phải dài từ {MIN_SECONDS} đến {MAX_SECONDS} giây "
                        f"(3 phút). Sửa mốc thời gian của nhịp cuối trong kịch bản.")
    return end, "mốc thời gian nhịp cuối của kịch bản"


# ---------------------------------------------------------------- footage before any model call

def need_seconds(duration: float, ratio: float) -> float:
    return ratio * duration


def shortage(duration: float, ratio: float, have: float, what: str) -> str | None:
    need = need_seconds(duration, ratio)
    if have >= need:
        return None
    return (f"Không đủ footage: cần ít nhất {need:.0f} giây footage dùng được cho video {duration:.0f} giây, "
            f"hiện có {have:.0f} giây ({what}). Thêm clip vào thư mục video hoặc rút ngắn kịch bản.")


def raw_footage_seconds(paths: list[Path], enough: float) -> float:
    """Total length of the video files, stopping once `enough` is reached (one ffprobe per file)."""
    from .probe import probe
    total = 0.0
    for p in paths:
        try:
            total += probe(p).duration
        except UserError:
            continue
        if total >= enough:
            break
    return total


# ---------------------------------------------------------------- cutting rhythm

def cut_plan(duration: float) -> dict:
    """Average clip length, allowed range and clip count for a video of this length. Longer
    videos get longer average clips and a wider range: 60 equal cuts in 3 minutes do not watch."""
    if duration <= 20:
        avg, lo, hi = 2.5, 1.2, 5.0
    elif duration <= 45:
        avg, lo, hi = 3.0, 1.2, 6.0
    elif duration <= 90:
        avg, lo, hi = 3.5, 1.5, 8.0
    else:
        avg, lo, hi = 4.0, 1.5, 10.0
    n = duration / avg
    return {"avg": avg, "min": lo, "max": hi, "count": round(n),
            "count_lo": max(1, round(n * 0.75)), "count_hi": max(2, round(n * 1.3))}


def cut_rules(duration: float) -> str:
    c = cut_plan(duration)
    return (f"Clips {c['min']:g}-{c['max']:g} s long, about {c['count_lo']}-{c['count_hi']} clips in total "
            f"(average near {c['avg']:g} s).\n"
            "   Vary the length with the content: hold wide, establishing, slow or text-carrying shots longer;\n"
            "   cut action, detail and fast-moving shots shorter. NEVER give every clip the same length (for\n"
            "   example all 3.0 s): a run of equal cuts feels mechanical, and the longer the video the worse it gets.")


def monotony(lengths: list[float]) -> str | None:
    """Warning when the clips are (nearly) all the same length."""
    if len(lengths) < 5:
        return None
    spread = max(lengths) - min(lengths)
    if spread >= 0.5:
        return None
    return (f"{len(lengths)} clip dài gần bằng nhau ({min(lengths):.1f}-{max(lengths):.1f}s): nhịp cắt đều, đơn điệu; "
            "độ dài clip nên thay đổi theo cảnh")


# ---------------------------------------------------------------- render time
#
# render = fixed + per_second x length. The fixed part is OpenChatCut's start-up on every
# `occ render`: webpack bundling of the Remotion composition, Chrome, composition selection.
# It does not shrink with the video: a 1 s video took 97 s on the Ryzen 7 5800H, which a
# "x times the length" ratio (learned from 15 s videos) put at 3 s. Measured per machine.

RENDER_LOG = "render-times.json"
RENDER_MODEL = "render-model.json"       # written by: python -m videoauto.bench model
# Defaults until this machine has its own numbers: measured on the Ryzen 7 5800H / 24 GB laptop,
# libx264, default concurrency (bench/ in the repo).
DEFAULT_FIXED = 60.0
DEFAULT_PER_SECOND = 5.0
KEEP = 20
MIN_SPREAD = 5.0                          # seconds between the shortest and longest render to fit a line


def machine_id() -> str:
    """Host, logical CPUs and RAM: a data dir copied to another machine (or a RAM upgrade, which
    changes OpenChatCut's default render concurrency) does not reuse these numbers."""
    import platform
    ram = 0
    try:
        if os.name == "nt":
            import ctypes

            class _Mem(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = _Mem()
            m.dwLength = ctypes.sizeof(_Mem)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            ram = m.ullTotalPhys
        else:
            ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, AttributeError):
        pass
    return f"{platform.node()}|{os.cpu_count()}|{round(ram / 2**30)}"


def _records(data_dir: Path) -> list[dict]:
    """This machine's renders. Records without a machine id predate the fixed-cost model (and
    may come from another machine): ignored."""
    me = machine_id()
    try:
        rows = json.loads((data_dir / RENDER_LOG).read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict) and r.get("video", 0) > 0 and r.get("render", 0) > 0
                and r.get("machine") == me]
    except (OSError, ValueError, TypeError):
        return []


def _fit(rows: list[dict]) -> tuple[float, float] | None:
    """Least squares render = a + b x video; None unless the lengths differ enough and the
    line makes sense (both parts positive)."""
    xs, ys = [r["video"] for r in rows], [r["render"] for r in rows]
    if len(rows) < 2 or max(xs) - min(xs) < MIN_SPREAD:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    a = my - b * mx
    return (a, b) if a >= 0 and b > 0 else None


def render_model(data_dir: Path) -> tuple[float, float, str]:
    """(fixed seconds, seconds per second of video, where the numbers come from)."""
    try:
        m = json.loads((data_dir / RENDER_MODEL).read_text(encoding="utf-8"))
        if m.get("machine") == machine_id() and m["fixed_s"] >= 0 and m["per_second_s"] > 0:
            return float(m["fixed_s"]), float(m["per_second_s"]), f"đo trên máy này ({m.get('measured_with', '')})"
    except (OSError, ValueError, TypeError, KeyError):
        pass
    rows = _records(data_dir)
    fit = _fit(rows)
    if fit:
        return fit[0], fit[1], f"khớp từ {len(rows)} lần render trước trên máy này"
    return DEFAULT_FIXED, DEFAULT_PER_SECOND, "số mặc định đo trên Ryzen 7 5800H"


def render_estimate(video_seconds: float, data_dir: Path) -> str:
    fixed, per_s, basis = render_model(data_dir)
    secs = fixed + per_s * video_seconds
    if secs < 90:
        when = f"{secs:.0f} giây"
    else:
        m, r = divmod(int(round(secs / 10) * 10), 60)
        when = f"{m} phút" + (f" {r} giây" if r else "")
    return (f"ước tính thời gian render: khoảng {when} cho video {video_seconds:g} giây "
            f"({fixed:.0f} giây khởi động + {per_s:.1f} giây cho mỗi giây video; {basis})")


def record_render(data_dir: Path, video_seconds: float, render_seconds: float,
                  startup_seconds: float | None = None) -> None:
    row = {"video": round(video_seconds, 2), "render": round(render_seconds, 1), "machine": machine_id()}
    if startup_seconds is not None:
        row["startup"] = round(startup_seconds, 1)
    _write(data_dir, RENDER_LOG, _records(data_dir)[-(KEEP - 1):] + [row])


def save_render_model(data_dir: Path, model: dict, label: str = "") -> None:
    _write(data_dir, RENDER_MODEL, {**model, "machine": machine_id(), "label": label})


def _write(data_dir: Path, name: str, value) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        tmp = data_dir / (name + ".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        os.replace(tmp, data_dir / name)
    except OSError as e:
        log.debug("không ghi được %s: %s", name, e)
