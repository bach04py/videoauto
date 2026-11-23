"""Sound: background music, sound effects and voice-over from the audio folder (config `audio_dir`).

The planning model cannot hear. Everything it knows about a sound file is its NAME, the names of
the folders it sits in, its length and (for music) its tempo. So the file names must say what the
sound is (`sfx/ho-do-manh.mp3`, `nhac/soi-dong-128bpm.mp3`, `long-tieng/canh-1.wav`); README, Sound.

The script asks for sound with three kinds of line, at the start of a line or of a `|` column:

    | AUDIO: tiếng hô dô mạnh            a sound effect, chosen by the model by file name
    | AUDIO: sfx/ho-do.mp3 @ 2.5s        exactly this file, for 2.5 seconds (no guessing)
    | VOICE: long-tieng/canh-1.wav       voice-over (by file or by description); in a beat it starts
                                         at the beat, outside any beat it runs from the start
    MUSIC: nhạc sôi động                 background music for the whole video (else audio.music)

A request by description that no file name clearly matches is a WARNING and is skipped: a wrong
sound is worse than none, like a shot the footage does not have. The same for a named file that is
not in the audio folder.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .duration import _BEAT, _seconds

log = logging.getLogger("videoauto")

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
ROLES = {"AUDIO": "sfx", "VOICE": "voice", "MUSIC": "music"}
ROLE_VI = {"sfx": "AUDIO", "voice": "VOICE", "music": "MUSIC"}
INDEX_VERSION = 1
RAMP = 0.25                  # seconds the music takes to go down / up around a voice
MIN_SOUND = 0.1              # seconds; shorter is not worth placing

_LINE = re.compile(r"(?:^|\|)\s*(AUDIO|VOICE|MUSIC)\s*:\s*([^|]*)", re.I)
_EXACT = re.compile(r"^(?P<file>[^@]+?\.(?:" + "|".join(e[1:] for e in sorted(AUDIO_EXT)) + r"))"
                    r"\s*(?:@\s*(?P<secs>\d+(?:[.,]\d+)?)\s*(?:s|giây|gi)?)?\s*$", re.I)


def norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text)).split())


# ---------------------------------------------------------------- what the script asks for

@dataclass
class Request:
    id: str                       # a1, a2... in script order
    role: str                     # music | voice | sfx
    text: str                     # as written after the keyword
    file: str | None = None       # exact file as written, or None: chosen by description
    seconds: float | None = None  # "@ 2.5s": play this long
    beat_start: float | None = None   # the timed beat the line sits in (None: not in a timed beat)
    beat_end: float | None = None

    @property
    def by_description(self) -> bool:
        return self.file is None

    def label(self) -> str:
        return f"{ROLE_VI[self.role]}: {self.text}"


def requests(script: str) -> list[Request]:
    out: list[Request] = []
    start = end = None
    for line in script.splitlines():
        m = _BEAT.match(line)
        if m:
            clock = ":" in m.group("a") or ":" in m.group("b")
            if clock or m.group("unit") or m.group("after") in ("|", "]", ":"):
                a, b = _seconds(m.group("a")), _seconds(m.group("b"))
                if b > a:
                    start, end = a, b
        for kw, text in _LINE.findall(line):
            text = norm(text)
            if not text:
                continue
            r = Request(f"a{len(out) + 1}", ROLES[kw.upper()], text, beat_start=start, beat_end=end)
            ex = _EXACT.match(text)
            if ex:
                r.file = ex.group("file").strip().replace("\\", "/")
                if ex.group("secs"):
                    r.seconds = float(ex.group("secs").replace(",", "."))
            out.append(r)
    return out


# ---------------------------------------------------------------- the audio folder

@dataclass
class Sound:
    rel: str                      # path inside audio_dir, forward slashes: what the model reads
    path: Path
    sha256: str
    duration: float
    bpm: float | None = None

    @property
    def folder(self) -> str:
        return self.rel.rsplit("/", 1)[0] if "/" in self.rel else ""


@dataclass
class Library:
    folder: Path | None = None
    sounds: list[Sound] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def find(self, rel: str) -> Sound | None:
        """Exact file: by its path in the folder, or by bare name when that name is unique."""
        want = rel.strip().replace("\\", "/").strip("/").casefold()
        hit = [s for s in self.sounds if s.rel.casefold() == want]
        if not hit and "/" not in want:
            hit = [s for s in self.sounds if s.rel.rsplit("/", 1)[-1].casefold() == want]
        return hit[0] if len(hit) == 1 else None


def index_dir_of(index_dir: Path) -> Path:
    """Sound indexes live apart from the video indexes, so the footage prune never sees them."""
    return index_dir / "audio"


def index_library(audio_dir: Path | None, index_dir: Path) -> Library:
    """Length and tempo of every sound file, cached by content (sha256) under <index>/audio/.
    Tempo needs the [music] extra (librosa); without it the files are still usable."""
    lib = Library(folder=audio_dir)
    if audio_dir is None:
        return lib
    if not audio_dir.is_dir():
        lib.problems.append(f"audio_dir '{audio_dir}' không tồn tại: không dùng được nhạc, tiếng động, lồng tiếng")
        return lib
    from .cache import load_hash_memo, save_hash_memo, sha256_of
    cache = index_dir_of(index_dir)
    cache.mkdir(parents=True, exist_ok=True)
    load_hash_memo(cache)
    no_tempo = None
    try:
        for p in sorted(audio_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXT:
                continue
            rel = p.relative_to(audio_dir).as_posix()
            sha = sha256_of(p)
            f = cache / f"{sha}.json"
            ix = None
            try:
                ix = json.loads(f.read_text(encoding="utf-8"))
                if ix.get("version") != INDEX_VERSION:
                    ix = None
            except (OSError, ValueError):
                ix = None
            if ix is None:
                ix, why = _analyse(p, sha)
                if ix is None:
                    lib.problems.append(f"bỏ qua tệp âm thanh '{rel}': {why}")
                    continue
                no_tempo = no_tempo or why
                f.write_text(json.dumps(ix), encoding="utf-8")
            lib.sounds.append(Sound(rel, p, sha, ix["duration"], ix.get("bpm")))
    finally:
        save_hash_memo(cache)
    if no_tempo:
        log.info("âm thanh: %s", no_tempo)
    return lib


def _analyse(path: Path, sha: str) -> tuple[dict | None, str | None]:
    from .errors import UserError
    from .probe import probe
    try:
        pr = probe(path)
    except UserError as e:
        return None, e.message
    if not pr.has_audio or not pr.duration or pr.duration < MIN_SOUND:
        return None, "không có âm thanh đọc được"
    ix = {"version": INDEX_VERSION, "sha256": sha, "duration": round(pr.duration, 3), "bpm": None}
    try:
        from .music import index_music
        m = index_music(path, sha)
        ix["bpm"] = m["bpm"]
    except UserError as e:
        return ix, f"chưa đo nhịp (BPM) cho các tệp: {e.message}"
    return ix, None


# ---------------------------------------------------------------- the planning prompt

def needs_position(r: Request) -> bool:
    """Only a sound effect outside any timed beat is placed by the model."""
    return r.role == "sfx" and r.beat_start is None


MUSIC_RULE_AUTO = ("BACKGROUND MUSIC: pick ONE file from the library whose name and folder say it is music that fits "
                   "the STYLE/tone and the script; null when no file name says so")


def music_request(cfg, reqs: list[Request]) -> Request | None:
    """The script's MUSIC line, else audio.music from config.yaml (auto | description | file)."""
    for r in reqs:
        if r.role == "music":
            return r
    m = cfg.audio.music
    if not m or m.lower() in ("off", "none", "không"):
        return None
    r = Request("music", "music", m)
    if m.lower() == "auto":
        r.text = "auto"
        return r
    ex = _EXACT.match(m)
    if ex:
        r.file = ex.group("file").strip().replace("\\", "/")
    return r


def prompt_block(cfg, lib: Library, reqs: list[Request]) -> tuple[str, str]:
    """(prompt block, reply-format line). Empty when nothing needs the model: no request by
    description, no request needing a position, and no automatic music."""
    music = music_request(cfg, [r for r in reqs if r.role == "music"])
    asks = [r for r in reqs if r.role != "music"]
    need = [r for r in asks if r.by_description or needs_position(r)]
    if music is not None and music.by_description:
        need.append(music)
    if not need or not lib.sounds:
        return "", ""
    rows = [f"  {s.rel} | {s.duration:.1f} s" + (f" | {s.bpm:.0f} BPM" if s.bpm else "") for s in lib.sounds]
    req_rows = []
    for r in need:
        if r.role == "music":
            where = "whole video"
        elif r.beat_start is not None:
            where = f"beat {r.beat_start:g}-{r.beat_end:g}s (starts there)"
        elif r.role == "voice":
            where = "from the start of the video"
        else:
            where = "give \"at\": where it belongs in your edit"
        what = (f'choose by description: "{r.text}"' if r.by_description and r.text != "auto"
                else ("choose automatically" if r.text == "auto" else f"file given: {r.file} (only place it)"))
        req_rows.append(f"  {r.id} | {r.role} | {where} | {what}")
    block = f"""
SOUND (you cannot hear these files: their NAME and FOLDER are all you know about them)
- For a request by description, pick the ONE file whose name or folder clearly names that same sound.
  If no file name clearly matches, give "file": null. NEVER pick a file that is merely similar or
  the closest you have: a wrong sound is worse than none, just like footage.
- {MUSIC_RULE_AUTO}.
- "at" is the timeline second where the sound starts: the start of its beat in YOUR edit.
SOUND REQUESTS (id | role | where | what)
{chr(10).join(req_rows)}
AUDIO LIBRARY (path in the audio folder | length | tempo)
{chr(10).join(rows)}
"""
    rule = ('\n "sounds": [{"id": "<request id>", "file": "<path from AUDIO LIBRARY, or null>", "at": 0.0, '
            '"reason": "<Vietnamese: why this file, or why none fits>"}],')
    return block, rule


# ---------------------------------------------------------------- the reply -> plan["audio"]

def assemble(reply: dict, cfg, lib: Library, reqs: list[Request], total: float, warn: list[str]) -> dict:
    """plan["audio"]: what goes on the audio tracks. Never guesses: every item is a file that is
    in the library, at a position inside the video, cut to end with it."""
    a = cfg.audio
    out = {"keep_source": a.keep_source, "items": []}
    got = {}
    for s in reply.get("sounds") or [] if isinstance(reply.get("sounds"), list) else []:
        if isinstance(s, dict) and isinstance(s.get("id"), str):
            got[s["id"]] = s
    music = music_request(cfg, [r for r in reqs if r.role == "music"])
    todo = [r for r in reqs if r.role != "music"] + ([music] if music else [])
    if todo and lib.folder is None:
        asked = [r for r in todo if r.id != "music"]
        if asked:
            warn.append(f"kịch bản có {len(asked)} dòng AUDIO/VOICE/MUSIC nhưng config.yaml chưa đặt audio_dir "
                        "(thư mục âm thanh): bỏ qua phần âm thanh")
        return out
    for r in todo:
        item = _item(r, got.get(r.id) or {}, cfg, lib, total, warn)
        if item:
            out["items"].append(item)
    return out


def _item(r: Request, ans: dict, cfg, lib: Library, total: float, warn: list[str]) -> dict | None:
    a = cfg.audio
    label = "nhạc nền (audio.music: auto)" if r.text == "auto" else r.label()
    if r.by_description:
        f = ans.get("file")
        if not isinstance(f, str) or not f.strip():
            why = str(ans.get("reason") or "").strip()
            if r.text == "auto":
                warn.append("nhạc nền: không có tệp nào trong thư mục âm thanh có tên cho biết là nhạc hợp với video; "
                            "video không có nhạc nền" + (f" ({why})" if why else ""))
            else:
                warn.append(f"{label}: không có tệp nào trong thư mục âm thanh khớp theo tên, bỏ qua (không lấy "
                            "tệp gần giống)" + (f". Model: {why}" if why else ""))
            return None
        snd = lib.find(f)
        if snd is None or snd.rel.casefold() != f.strip().replace("\\", "/").casefold():
            warn.append(f"{label}: model chọn '{f}', không phải một tệp trong thư mục âm thanh; bỏ qua")
            return None
    else:
        snd = lib.find(r.file)
        if snd is None:
            warn.append(f"{label}: không có tệp '{r.file}' trong thư mục âm thanh {lib.folder}; bỏ qua")
            return None
    # where it starts: its beat when the script is timed (the script's own timing); music and a
    # voice line outside any beat from the start; only an untimed sound effect is placed by the model
    if not needs_position(r):
        at = r.beat_start or 0.0
    else:
        v = ans.get("at")
        at = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        if at is None:
            warn.append(f"{label}: model không cho vị trí ('at'); bỏ qua")
            return None
    if not 0 <= at < total - MIN_SOUND:
        warn.append(f"{label}: vị trí {at:g}s nằm ngoài video ({total:g}s); bỏ qua")
        return None
    length = snd.duration
    if r.seconds is not None:
        if r.seconds > snd.duration + 0.05:
            warn.append(f"{label}: '{snd.rel}' chỉ dài {snd.duration:.1f}s, không đủ {r.seconds:g}s; phát hết tệp")
        length = min(r.seconds, snd.duration)
    if r.role == "music":
        if snd.duration < total - at - 0.05:
            warn.append(f"nhạc nền '{snd.rel}' dài {snd.duration:.1f}s, ngắn hơn video ({total:g}s): "
                        f"{total - at - snd.duration:.1f}s cuối không có nhạc")
    end = min(at + length, total)
    if r.role == "voice" and at + length > total + 0.05:
        warn.append(f"{label}: '{snd.rel}' dài {snd.duration:.1f}s, bị cắt ở cuối video ({end - at:.1f}s)")
    vol = {"music": a.music_volume, "voice": a.voice_volume, "sfx": a.sfx_volume}[r.role]
    item = {"id": r.id, "role": r.role, "file": snd.rel, "sha256": snd.sha256, "at": round(at, 3),
            "duration": round(end - at, 3), "volume": vol, "request": r.text,
            "required": r.text != "auto" and r.id != "music"}
    if r.role == "music":
        item["fade_in"], item["fade_out"] = a.music_fade_in, a.music_fade_out
        item["required"] = r.id != "music"     # a MUSIC line in the script is asked for; config's is not
    reason = str(ans.get("reason") or "").strip()
    if reason:
        item["reason"] = reason
    log.info("âm thanh: %s → %s (%.1f–%.1fs)", label, snd.rel, at, end)
    return item


# ---------------------------------------------------------------- ducking

def duck_keyframes(music: dict, voices: list[dict], fps: int, duck: float) -> list[dict] | None:
    """Volume keyframes for the music item (frames local to it; values are the absolute volume,
    measured: occ's keyframe value replaces the clip volume). None when no voice overlaps it."""
    m0, m1 = music["at"], music["at"] + music["duration"]
    spans = sorted((max(v["at"], m0), min(v["at"] + v["duration"], m1)) for v in voices)
    spans = [s for s in spans if s[1] - s[0] > 0.05]
    if not spans:
        return None
    merged: list[list[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 2 * RAMP:       # voices close together: stay down
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    full, low = music["volume"], min(duck, music["volume"])

    def frame(t: float) -> int:
        return max(0, min(round((t - m0) * fps), round((m1 - m0) * fps)))
    keys = {0: full}
    for a, b in merged:
        for t, v in ((a - RAMP, full), (a, low), (b, low), (b + RAMP, full)):
            if t <= m1 + 1e-9:            # a voice running to the end keeps the music down to the end
                keys[frame(t)] = v
    return [{"frame": f, "value": round(v, 4)} for f, v in sorted(keys.items())]
