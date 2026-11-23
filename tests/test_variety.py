"""Task B: colour, effects, transitions and text templates vary with the content and with
style.variety, instead of one LUT pasted on every clip. Checked against the real catalogue.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from videoauto.brief import load_project_config
from videoauto.planner import looks
from videoauto.planner.catalogue import Catalogue
from videoauto.planner.planner import Material, assemble, build_prompt
from videoauto.planner.validate import schema_errors

REPO = Path(__file__).resolve().parent.parent
CAT = Catalogue.load(REPO / "catalogue.json")
KEYPOP = "library:motion-graphic:ss-keyword-pop"
NUMBER = "library:motion-graphic:ss-big-number"
COVER = "library:motion-graphic:ss-cover-title"


def cfg_with(tmp_path: Path, variety: str = "", script: str = "", logo_mode: str | None = None, **style):
    lines = ["brief:", "  duration: 12", '  aspect: "9:16"', "  fps: 30",
             f"catalogue: {json.dumps(str(REPO / 'catalogue.json'))}",
             "openchatcut:", "  repo: nowhere", "  node: node", "style:"]
    if variety:
        lines.append(f"  variety: {variety}")
    for k, v in style.items():
        lines.append(f"  {k}: {json.dumps(v, ensure_ascii=False)}")
    if script:
        (tmp_path / "kb.txt").write_text(script, encoding="utf-8")
        lines.append("script_file: kb.txt")
    if logo_mode:
        from test_overlays import make_logo
        make_logo(tmp_path / "logo.png")
        lines += ["brand:", "  logo: logo.png", f"  logo_mode: {logo_mode}"]
    (tmp_path / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return load_project_config(tmp_path / "config.yaml")


def material() -> Material:
    shots = [{"id": "s01", "start": 0.0, "end": 30.0, "flags": [], "sharpness": 100.0, "motion": 0.2,
              "camera": "static", "shot_size": "wide", "caption": "phòng gym", "transcript": None}]
    ix = {"file": "a.mp4", "sha256": "0" * 64, "duration": 30.0, "orientation": "vertical", "width": 1080,
          "height": 1920, "audio": {"has_audio": False}, "has_speech": False, "shots": shots}
    return Material(indexes={"a.mp4": ix})


def look(lut="builtin:look-fuji-velvia", **params):
    return {"id": lut, "params": params or {"intensity": 0.8}}


def reply(clips, **extra):
    base = {"grade": {"source": "content", "reason": "Sân ngoài trời, nắng: chọn màu tươi."},
            "clips": clips, "transitions": [], "fades": {"in": 0.5, "out": 0.5}, "confidence": 0.9,
            "script": "x"}
    return base | extra


def four_clips(looks_=None):
    looks_ = looks_ or [look(intensity=0.9), look(intensity=0.7), look("builtin:look-cool"), look(intensity=0.6)]
    return [{"src": "a.mp4", "shot": "s01", "in": 3.0 * i, "out": 3.0 * i + 3.0, "look": lk}
            for i, lk in enumerate(looks_)]


# ---------------------------------------------------------------- what the planner is shown

def section(prompt: str, head: str) -> list[str]:
    rows = []
    for ln in prompt.split(head, 1)[1].splitlines()[1:]:
        if not ln.startswith("  "):
            if rows:
                break
            continue                     # the heading's continuation line
        rows.append(ln.split(" | ", 1)[0].strip())
    return rows


def test_prompt_offers_described_looks_effects_and_every_transition(tmp_path):
    prompt = build_prompt(cfg_with(tmp_path), material(), CAT)
    luts = section(prompt, "LUTS (")
    assert len(luts) == 14 and not set(luts) & set(looks.LOG_LUTS)       # 16 minus the two log conversions
    assert "One LUT for the whole piece" not in prompt
    assert "Do NOT default to a cinematic teal-orange look" in prompt
    trans = section(prompt, "TRANSITIONS (")
    assert sorted(trans) == sorted(it["assetId"] for it in CAT.of_kind("transition"))   # all 16
    assert "plain cuts are fine" not in prompt
    fx = section(prompt, "EFFECTS (")
    assert len(fx) == 11 and "builtin:fx-glitch" not in fx                # medium: finish + motion


@pytest.mark.parametrize("variety, n_fx, share", [("low", 0, "at most one cut in four"),
                                                  ("medium", 11, "a third to a half"),
                                                  ("high", 19, "on most cuts")])
def test_variety_changes_what_is_offered(tmp_path, variety, n_fx, share):
    prompt = build_prompt(cfg_with(tmp_path, variety), material(), CAT)
    assert len(section(prompt, "EFFECTS (")) == n_fx if n_fx else "EFFECTS (" not in prompt
    assert share in prompt
    assert looks.COLOUR_VARIETY[variety] in prompt


def test_a_log_lut_is_offered_when_the_user_prefers_it(tmp_path):
    prompt = build_prompt(cfg_with(tmp_path, prefer_luts=["builtin:slog3-s709"]), material(), CAT)
    assert "builtin:slog3-s709" in section(prompt, "LUTS (")


def test_tone_and_script_colour_words_lead_the_colour_choice(tmp_path):
    cfg = cfg_with(tmp_path, tone="tươi mát, thư giãn",
                   script="0-6s | Hồ bơi buổi sáng, màu tươi sáng\n6-12s | Sân pickleball")
    prompt = build_prompt(cfg, material(), CAT)
    colour = prompt.split("COLOUR (", 1)[1]
    assert colour.index("the user script") < colour.index("STYLE") < colour.index("content of the shots")
    assert "- tone: tươi mát, thư giãn" in prompt and "màu tươi sáng" in prompt


def test_logo_on_screen_all_the_time_still_means_no_transitions(tmp_path):
    prompt = build_prompt(cfg_with(tmp_path, "high", logo_mode="always"), material(), CAT)
    assert "5. NO transitions" in prompt


def test_text_templates_are_offered_by_role(tmp_path):
    cfg = cfg_with(tmp_path, "high", script="0-4s | a\n| TEXT: ĐẾN GIỜ TẬP!\n4-8s | b\n| TEXT: GIẢM 50%")
    prompt = build_prompt(cfg, material(), CAT)
    tpl = prompt.split("TEMPLATES (", 1)[1].split("REPLY FORMAT", 1)[0]
    for asset, field in ((KEYPOP, "keyword"), (NUMBER, "numberText"), (COVER, "title")):
        row = next(ln for ln in tpl.splitlines() if asset in ln)
        assert f"TEXT field: {field}" in row
    assert "kb-split-note" not in tpl and "ss-step-list" not in tpl        # multi-slot / full-screen ones
    assert "For a short punchy line use the first one" not in prompt


# ---------------------------------------------------------------- what comes back

def test_per_clip_looks_effects_and_the_reason_land_in_the_plan(tmp_path):
    cfg = cfg_with(tmp_path, "medium")
    clips = four_clips()
    clips[1]["effects"] = [{"id": "builtin:fx-vignette", "params": {"amount": 0.3}}]
    plan = assemble(reply(clips, transitions=[{"after_clip": 2, "id": "builtin:tr-whip-pan", "frames": 6}]),
                    cfg, material(), CAT)
    assert schema_errors(plan) == []
    assert [c["effects"][0]["id"].split(":")[1] for c in plan["clips"]] == \
        ["look-fuji-velvia", "look-fuji-velvia", "look-cool", "look-fuji-velvia"]
    assert plan["clips"][1]["effects"][1] == {"id": "builtin:fx-vignette", "params": [0.3]}
    assert plan["grade"] == {"variety": "medium", "source": "content",
                             "reason": "Sân ngoài trời, nắng: chọn màu tươi."}
    assert plan["warnings"] == [] and plan["tier"] == "full"


def test_one_lut_with_the_same_params_on_every_clip_is_flagged(tmp_path):
    same = [look("builtin:look-teal-orange", intensity=0.6, contrast=1.15)] * 4
    plan = assemble(reply(four_clips(same)), cfg_with(tmp_path, "low"), material(), CAT)
    assert any("4 clip cùng một màu look-teal-orange với cùng tham số [0.6, 1.15]" in w for w in plan["warnings"])
    assert plan["tier"] == "basic"


def test_the_same_lut_tuned_per_clip_is_fine_at_low_variety(tmp_path):
    tuned = [look("builtin:look-teal-orange", intensity=v) for v in (0.9, 0.7, 0.8, 0.6)]
    plan = assemble(reply(four_clips(tuned)), cfg_with(tmp_path, "low"), material(), CAT)
    assert plan["warnings"] == []


def test_high_variety_with_one_lut_is_flagged(tmp_path):
    tuned = [look(intensity=v) for v in (0.9, 0.7, 0.8, 0.6)]
    plan = assemble(reply(four_clips(tuned)), cfg_with(tmp_path, "high"), material(), CAT)
    assert any("high nhưng cả video chỉ dùng một LUT" in w for w in plan["warnings"])


def test_no_transition_at_medium_is_flagged_unless_the_logo_forbids_them(tmp_path):
    plan = assemble(reply(four_clips()), cfg_with(tmp_path, "medium"), material(), CAT)
    assert any("không có chuyển cảnh nào trên 3 điểm cắt" in w for w in plan["warnings"])
    (tmp_path / "logo").mkdir()
    plan = assemble(reply(four_clips()), cfg_with(tmp_path / "logo", "medium", logo_mode="always"), material(), CAT)
    assert not any("chuyển cảnh" in w for w in plan["warnings"])


def test_effects_outside_the_variety_or_over_the_limit_are_dropped(tmp_path):
    clips = four_clips()
    clips[0]["effects"] = [{"id": "builtin:fx-glitch", "params": {}}]          # stylized: high only
    clips[1]["effects"] = [{"id": "builtin:fx-vignette", "params": {}},
                           {"id": "builtin:fx-film-grain", "params": {}}]       # 2 > 1 at medium
    clips[2]["effects"] = [{"id": "builtin:fx-invert", "params": {}}]           # never offered
    plan = assemble(reply(clips), cfg_with(tmp_path, "medium"), material(), CAT)
    assert [len(c["effects"]) for c in plan["clips"]] == [1, 2, 1, 1]
    w = "\n".join(plan["warnings"])
    assert "fx-glitch" in w and "quá 1 hiệu ứng" in w and "fx-invert" in w


def test_a_plan_without_a_colour_reason_says_so(tmp_path):
    r = reply(four_clips())
    del r["grade"]
    plan = assemble(r, cfg_with(tmp_path, "low"), material(), CAT)
    assert "model không giải thích lý do chọn màu (thiếu 'grade')" in plan["warnings"]
    assert schema_errors(plan) == []


def test_older_reply_with_one_top_level_look_still_works(tmp_path):
    r = reply([{k: v for k, v in c.items() if k != "look"} for c in four_clips()],
              look={"id": "builtin:look-warm", "params": {"intensity": 0.7}})
    plan = assemble(r, cfg_with(tmp_path, "low"), material(), CAT)
    assert all(c["effects"] == [{"id": "builtin:look-warm", "params": [0.7]}] for c in plan["clips"])
    assert any("cùng một màu look-warm" in w for w in plan["warnings"])


def test_every_text_line_in_one_template_is_flagged_above_low_variety(tmp_path):
    script = "\n".join(f"{i * 3}-{i * 3 + 3}s | cảnh\n| TEXT: DÒNG {i}" for i in range(4))
    ovs = [{"template": KEYPOP, "at": 3.0 * i + 0.4, "duration": 2.0, "fields": {"keyword": f"DÒNG {i}"}}
           for i in range(4)]
    plan = assemble(reply(four_clips(), overlays=ovs), cfg_with(tmp_path, "medium", script=script), material(), CAT)
    assert len(plan["overlays"]) == 4
    assert any("4 dòng chữ cùng một kiểu template ss-keyword-pop" in w for w in plan["warnings"])
    ovs[1] = {"template": NUMBER, "at": 3.4, "duration": 2.0, "fields": {"numberText": "DÒNG 1"}}
    plan = assemble(reply(four_clips(), overlays=ovs), cfg_with(tmp_path, "medium", script=script), material(), CAT)
    assert len(plan["overlays"]) == 4 and not any("kiểu template" in w for w in plan["warnings"])


def test_variety_values_and_the_summary_line():
    from videoauto.plan import grade_summary
    assert looks.variety_setting("Nhiều") == "high" and looks.variety_setting("") == ""
    assert looks.variety_setting("max") is None
    plan = {"clips": [{"effects": [{"id": "builtin:look-cool", "params": []}]},
                      {"effects": [{"id": "builtin:look-cool", "params": []}, {"id": "builtin:fx-bloom", "params": []}]}],
            "grade": {"variety": "high", "source": "script", "reason": "kịch bản nói tông lạnh"}}
    assert grade_summary(plan) == "look-cool ×2; 1 hiệu ứng thêm; đa dạng: nhiều; theo kịch bản: kịch bản nói tông lạnh"
