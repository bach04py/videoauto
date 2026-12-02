"""Task A: the clips' own sound is off by default; music, sound effects and voice-over come from
audio_dir, chosen by file name or named exactly, placed on audio tracks; music is ducked under a voice."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from videoauto import soundtrack as st
from videoauto.brief import AudioConfig, load_project_config, parse_audio
from videoauto.errors import UserError
from videoauto.planner.validate import schema_errors

from test_builder import setup  # noqa: F401  (fixture: occ fake, clips, a plan)

SCRIPT = """\
MUSIC: nhạc sôi động
0-3s  | Mở cửa phòng tập
      | AUDIO: tiếng hô dô mạnh
3-6s  | Kéo tạ
      | AUDIO: sfx/ho-do.wav @ 0.5s
      | TEXT: KÉO HẾT SỨC!
6-9s  | Kết | VOICE: long-tieng/canh-3.wav
"""


def tone(path: Path, seconds: float, hz: int = 440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={hz}:d={seconds}:sample_rate=22050",
                    str(path)], check=True)
    return path


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    root = tmp_path_factory.mktemp("am-thanh")
    tone(root / "sfx" / "ho-do.wav", 1.0, 900)
    tone(root / "sfx" / "tieng-vo-tay.wav", 1.5, 1200)
    tone(root / "nhac" / "soi-dong-128bpm.wav", 6.0, 440)
    tone(root / "long-tieng" / "canh-3.wav", 2.0, 2500)
    (root / "ghi-chu.txt").write_text("not a sound", encoding="utf-8")
    return root


def cfg_for(tmp_path: Path, audio_dir: Path | None, script: str = SCRIPT, extra: str = ""):
    (tmp_path / "kb.txt").write_text(script, encoding="utf-8")
    lines = ["brief:", "  duration: 9", "script_file: kb.txt", "openchatcut:", "  repo: nowhere", "  node: node"]
    if audio_dir is not None:
        lines.append(f"audio_dir: {json.dumps(str(audio_dir))}")
    (tmp_path / "config.yaml").write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")
    return load_project_config(tmp_path / "config.yaml")


# ---------------------------------------------------------------- the script

def test_script_lines_become_requests_with_their_beat():
    rs = st.requests(SCRIPT)
    assert [(r.id, r.role, r.text, r.file, r.seconds, r.beat_start) for r in rs] == [
        ("a1", "music", "nhạc sôi động", None, None, None),
        ("a2", "sfx", "tiếng hô dô mạnh", None, None, 0.0),
        ("a3", "sfx", "sfx/ho-do.wav @ 0.5s", "sfx/ho-do.wav", 0.5, 3.0),
        ("a4", "voice", "long-tieng/canh-3.wav", "long-tieng/canh-3.wav", None, 6.0)]
    assert st.requests("0-3s | cảnh | TEXT: CHỮ") == []


@pytest.mark.parametrize("text, file, secs", [
    ("sfx/ho-do.mp3 @ 2.5s", "sfx/ho-do.mp3", 2.5), ("ho-do.MP3@2,5 giây", "ho-do.MP3", 2.5),
    ("sfx\\ho do.wav", "sfx/ho do.wav", None), ("tiếng hô dô @ 2s", None, None)])
def test_exact_file_syntax(text, file, secs):
    r = st.requests(f"AUDIO: {text}")[0]
    assert (r.file, r.seconds) == (file, secs)


# ---------------------------------------------------------------- the audio folder

def test_library_lists_sound_files_by_path_and_caches_them(library, tmp_path, monkeypatch):
    lib = st.index_library(library, tmp_path / "idx")
    assert sorted(s.rel for s in lib.sounds) == ["long-tieng/canh-3.wav", "nhac/soi-dong-128bpm.wav",
                                                 "sfx/ho-do.wav", "sfx/tieng-vo-tay.wav"]
    assert {s.rel: round(s.duration, 1) for s in lib.sounds}["nhac/soi-dong-128bpm.wav"] == 6.0
    assert len(list((tmp_path / "idx" / "audio").glob("*.json"))) == 4     # apart from the video indexes
    monkeypatch.setattr(st, "_analyse", lambda *a: pytest.fail("cached files are not analysed again"))
    assert len(st.index_library(library, tmp_path / "idx").sounds) == 4
    assert lib.find("sfx/HO-DO.wav").rel == "sfx/ho-do.wav" and lib.find("ho-do.wav").rel == "sfx/ho-do.wav"
    assert lib.find("khong-co.wav") is None


# ---------------------------------------------------------------- planning

def test_prompt_shows_file_names_and_only_what_needs_choosing(library, tmp_path):
    cfg = cfg_for(tmp_path, library)
    lib = st.index_library(library, tmp_path / "idx")
    block, rule = st.prompt_block(cfg, lib, st.requests(SCRIPT))
    assert "you cannot hear these files" in block and "NEVER pick a file that is merely similar" in block
    assert "  sfx/ho-do.wav | 1.0 s" in block and "  nhac/soi-dong-128bpm.wav | 6.0 s" in block
    rows = block.split("SOUND REQUESTS", 1)[1].split("AUDIO LIBRARY", 1)[0]
    assert '"tiếng hô dô mạnh"' in rows and '"nhạc sôi động"' in rows
    assert "a3" not in rows and "a4" not in rows             # named files in timed beats: nothing to choose
    assert '"sounds"' in rule
    exact = "0-3s | x\n| AUDIO: sfx/ho-do.wav\n"
    assert st.prompt_block(cfg_for(tmp_path, library, extra="audio:\n  music: \"\"\n"), lib,
                           st.requests(exact)) == ("", "")


def plan_audio(tmp_path, library, reply, script=SCRIPT, extra="", total=9.0):
    cfg = cfg_for(tmp_path, library, script, extra)
    lib = st.index_library(library, tmp_path / "idx") if library else st.Library()
    warn: list[str] = []
    return st.assemble(reply, cfg, lib, st.requests(script), total, warn), warn


GOOD = {"sounds": [{"id": "a1", "file": "nhac/soi-dong-128bpm.wav", "reason": "tên tệp: sôi động"},
                   {"id": "a2", "file": "sfx/ho-do.wav", "at": 0.0, "reason": "ho-do = hô dô"}]}


def test_reply_becomes_audio_items_at_their_beats(library, tmp_path):
    audio, warn = plan_audio(tmp_path, library, GOOD)
    got = [(i["id"], i["role"], i["file"], i["at"], i["duration"], i["required"]) for i in audio["items"]]
    assert got == [("a2", "sfx", "sfx/ho-do.wav", 0.0, 1.0, True),
                   ("a3", "sfx", "sfx/ho-do.wav", 3.0, 0.5, True),        # @ 0.5s: exactly that long
                   ("a4", "voice", "long-tieng/canh-3.wav", 6.0, 2.0, True),
                   ("a1", "music", "nhac/soi-dong-128bpm.wav", 0.0, 6.0, True)]
    assert audio["keep_source"] is False
    music = audio["items"][3]
    assert (music["volume"], music["fade_in"], music["fade_out"]) == (0.6, 1.0, 1.5)
    assert warn == ["nhạc nền 'nhac/soi-dong-128bpm.wav' dài 6.0s, ngắn hơn video (9s): 3.0s cuối không có nhạc"]


def test_no_matching_file_name_is_a_warning_and_nothing_is_guessed(library, tmp_path):
    reply = {"sounds": [{"id": "a1", "file": None, "reason": "không có tệp nhạc sôi động"},
                        {"id": "a2", "file": None, "reason": "không tệp nào tên là tiếng hô"}]}
    audio, warn = plan_audio(tmp_path, library, reply)
    assert [i["id"] for i in audio["items"]] == ["a3", "a4"]
    assert any("AUDIO: tiếng hô dô mạnh: không có tệp nào trong thư mục âm thanh khớp theo tên, bỏ qua" in w
               for w in warn)
    assert any("MUSIC: nhạc sôi động: không có tệp nào" in w for w in warn)


def test_model_cannot_name_a_file_that_is_not_in_the_folder(library, tmp_path):
    reply = {"sounds": [{"id": "a1", "file": "sfx/ho-do-manh.wav", "at": 0}]}
    audio, warn = plan_audio(tmp_path, library, reply, script="0-3s | x | AUDIO: tiếng hô dô mạnh")
    assert audio["items"] == [] and "không phải một tệp trong thư mục âm thanh" in warn[0]


def test_named_file_missing_or_too_short_is_reported(library, tmp_path):
    script = "0-3s | x | AUDIO: sfx/khong-co.wav\n3-6s | y | AUDIO: sfx/ho-do.wav @ 4s"
    audio, warn = plan_audio(tmp_path, library, {}, script=script, extra="audio:\n  music: \"\"\n")
    assert [(i["file"], i["duration"]) for i in audio["items"]] == [("sfx/ho-do.wav", 1.0)]
    assert any("không có tệp 'sfx/khong-co.wav'" in w for w in warn)
    assert any("chỉ dài 1.0s, không đủ 4s" in w for w in warn)


def test_sounds_are_cut_at_the_end_of_the_video(library, tmp_path):
    audio, warn = plan_audio(tmp_path, library, {}, script="7-8s | x | VOICE: long-tieng/canh-3.wav",
                             extra="audio:\n  music: \"\"\n", total=8.0)
    assert [(i["at"], i["duration"]) for i in audio["items"]] == [(7.0, 1.0)]
    assert "bị cắt ở cuối video" in warn[0]


def test_voice_outside_any_beat_runs_from_the_start_and_untimed_sfx_needs_a_position(library, tmp_path):
    script = "VOICE: long-tieng/canh-3.wav\nCảnh mở đầu | AUDIO: tiếng vỗ tay"
    reply = {"sounds": [{"id": "a2", "file": "sfx/tieng-vo-tay.wav", "at": 2.5}]}
    audio, _ = plan_audio(tmp_path, library, reply, script=script, extra="audio:\n  music: \"\"\n")
    assert [(i["role"], i["at"]) for i in audio["items"]] == [("voice", 0.0), ("sfx", 2.5)]


def test_automatic_music_from_config_is_optional(library, tmp_path):
    reply = {"sounds": [{"id": "music", "file": "nhac/soi-dong-128bpm.wav"}]}
    audio, warn = plan_audio(tmp_path, library, reply, script="0-6s | x", total=6.0)
    assert [(i["role"], i["required"]) for i in audio["items"]] == [("music", False)]
    audio, warn = plan_audio(tmp_path, library, {"sounds": [{"id": "music", "file": None}]}, script="0-6s | x",
                             total=6.0)
    assert audio["items"] == [] and "video không có nhạc nền" in warn[0]


def test_script_sound_without_an_audio_folder_is_a_warning(tmp_path):
    audio, warn = plan_audio(tmp_path, None, {})
    assert audio == {"keep_source": False, "items": []}
    assert "chưa đặt audio_dir" in warn[0]


def test_keep_source_comes_from_config(library, tmp_path):
    audio, _ = plan_audio(tmp_path, library, GOOD, extra="audio:\n  keep_source: true\n")
    assert audio["keep_source"] is True


# ---------------------------------------------------------------- ducking

def test_music_goes_down_under_each_voice_and_back_up():
    music = {"at": 0.0, "duration": 10.0, "volume": 0.6}
    voices = [{"at": 2.0, "duration": 2.0}, {"at": 4.3, "duration": 1.0}, {"at": 8.0, "duration": 5.0}]
    keys = st.duck_keyframes(music, voices, 30, 0.15)
    assert keys == [{"frame": 0, "value": 0.6}, {"frame": 52, "value": 0.6}, {"frame": 60, "value": 0.15},
                    {"frame": 159, "value": 0.15}, {"frame": 166, "value": 0.6},     # 2-5.3 s merged
                    {"frame": 232, "value": 0.6}, {"frame": 240, "value": 0.15}, {"frame": 300, "value": 0.15}]
    assert st.duck_keyframes(music, [], 30, 0.15) is None


# ---------------------------------------------------------------- config

def test_audio_config_defaults_and_errors():
    a = parse_audio(None)
    assert (a.keep_source, a.music, a.music_volume, a.duck_volume) == (False, "auto", 0.6, 0.15)
    assert parse_audio({"keep_source": "on", "music": "  nhạc   nhẹ "}).keep_source is True
    assert parse_audio({"music": "nhạc   nhẹ"}).music == "nhạc nhẹ"
    with pytest.raises(UserError, match="audio.music_volume"):
        parse_audio({"music_volume": 1.5})
    with pytest.raises(UserError, match="audio.keep_source"):
        parse_audio({"keep_source": "maybe"})
    assert isinstance(parse_audio({}), AudioConfig)


def test_plan_with_audio_passes_the_schema(library, tmp_path):
    audio, _ = plan_audio(tmp_path, library, GOOD)
    plan = {"version": 1, "target": {"duration": 9, "aspect": "9:16", "fps": 30}, "confidence": 1, "tier": "full",
            "clips": [], "transitions": [], "fades": {"in": 0, "out": 0}, "script": "", "warnings": [],
            "sources": {}, "audio": audio}
    assert schema_errors(plan) == []


# ---------------------------------------------------------------- building

@pytest.fixture
def built(setup, library):
    """test_builder's setup plus the audio folder and a plan with sounds."""
    tmp_path, media, plan = setup
    cfg = tmp_path / "config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + f"audio_dir: {json.dumps(str(library))}\n", encoding="utf-8")
    lib = st.index_library(library, tmp_path / "idx")
    sha = {s.rel: s.sha256 for s in lib.sounds}

    def item(i, role, rel, at, dur, **kw):
        return {"id": i, "role": role, "file": rel, "sha256": sha[rel], "at": at, "duration": dur,
                "volume": kw.pop("volume", 1.0), "required": kw.pop("required", True), **kw}
    plan["audio"] = {"keep_source": False, "items": [
        item("a1", "music", "nhac/soi-dong-128bpm.wav", 0.0, 6.0, volume=0.6, fade_in=1.0, fade_out=1.5,
             required=False),
        item("a2", "sfx", "sfx/ho-do.wav", 1.0, 1.0),
        item("a3", "sfx", "sfx/tieng-vo-tay.wav", 1.5, 1.5),          # overlaps a2: another track
        item("a4", "voice", "long-tieng/canh-3.wav", 3.0, 2.0)]}
    return tmp_path, media, plan


def test_clips_are_muted_and_sounds_placed_trimmed_and_ducked(built):
    from test_builder import build
    tmp_path, media, plan = built
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None, rep.error
    by = {r.label: r.tool_args for r in occ.history}
    clips = next(r for r in occ.history if r.label == "clips").data["ops"][0]["result"]["results"]
    assert by["mute clips"] == {"updates": [{"type": "video", "itemId": c["placed"]["itemId"], "volume": 0}
                                            for c in clips]}
    labels = [r.label for r in occ.history]
    order = ["sound import a1", "clips", "sound add a1", "fade out", "mute clips", "sound set a1", "render"]
    assert [labels.index(x) for x in order] == sorted(labels.index(x) for x in order)
    assert [lab for lab in labels if lab.startswith("sound track")] == \
        ["sound track music", "sound track voice", "sound track sfx", "sound track sfx"]
    assert by["sound add a2"]["adds"][0]["track"] != by["sound add a3"]["adds"][0]["track"]
    assert by["sound add a2"]["adds"][0]["fromFrame"] == 30
    music = by["sound set a1"]["updates"][0]
    assert (music["durationInFrames"], music["volume"], music["fadeInSeconds"], music["fadeOutSeconds"]) == \
        (180, 0.6, 1.0, 1.5)
    assert [k["value"] for k in music["keyframes"]["volume"]] == [0.6, 0.6, 0.15, 0.15, 0.6]
    assert by["sound set a2"]["updates"][0] == {"type": "audio", "itemId": by and
                                               by["sound set a2"]["updates"][0]["itemId"],
                                               "durationInFrames": 30, "volume": 1.0}
    assert [s["ok"] for s in rep.sounds] == [True] * 4


def test_keep_source_leaves_the_clips_sound_on(built):
    from test_builder import build
    tmp_path, media, plan = built
    cfg = tmp_path / "config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "audio:\n  keep_source: true\n", encoding="utf-8")
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and "mute clips" not in [r.label for r in occ.history]


def test_a_sound_the_script_asked_for_that_fails_stops_before_render(built):
    from test_builder import build
    tmp_path, media, plan = built
    rep, occ = build(tmp_path, media, plan, fail=("sound add a2",))
    assert rep.error is not None and "kịch bản yêu cầu" in rep.error.message
    assert "render" not in [r.label for r in occ.history]


def test_failing_automatic_music_is_a_warning_and_its_item_is_removed(built):
    from test_builder import build
    tmp_path, media, plan = built
    rep, occ = build(tmp_path, media, plan, fail=("sound set a1",))
    assert rep.error is None and rep.output.exists()
    assert "sound remove a1" in [r.label for r in occ.history]
    assert any("bỏ âm thanh a1" in w for w in rep.warnings)


def test_muting_that_fails_stops_before_render(built):
    from test_builder import build
    tmp_path, media, plan = built
    rep, occ = build(tmp_path, media, plan, fail=("mute clips",))
    assert rep.error is not None and "tắt được tiếng gốc" in rep.error.message


def test_changed_sound_file_is_not_used(built, library, tmp_path):
    from test_builder import build
    tmp_path_, media, plan = built
    plan["audio"]["items"][1]["sha256"] = "0" * 64
    rep, occ = build(tmp_path_, media, plan)
    assert rep.error is not None and "đã đổi nội dung" in rep.error.message
