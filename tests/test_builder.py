from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_planner import CATALOGUE, FX, LUT, TR
from videoauto import build as build_cli
from videoauto.brief import OccConfig, load_project_config
from videoauto.builder.builder import Builder
from videoauto.builder.occ import Occ, OccResult, _Proc
from videoauto.cache import sha256_of


class FakeOcc:
    """Records every occ command; `fail` = set of label prefixes that fail.
    render_json=False: the render prints no JSON (like `occ render` with progress lines only);
    render_seconds: the length the fake render reports (default: the timeline's)."""

    def __init__(self, media: Path, fail: tuple[str, ...] = (), render_json: bool = True,
                 render_seconds: float | None = None):
        self.media, self.fail, self.history, self.n = media, fail, [], 0
        self.render_json, self.render_seconds = render_json, render_seconds
        self.fps, self.end_frame = 30, 0
        self.tracks, self.timeline = 1, []      # motion-graphic items: occ's add returns no itemId
        self.envs = []                          # env= of every call (the render's encoder choice)

    def check(self):
        pass

    def run(self, label, args, tool_args=None, timeout=300, read=False, env=None, json_required=True):
        self.n += 1
        self.envs.append(env)
        ok = not any(label.startswith(f) for f in self.fail)
        data = None
        if ok:
            if args[:2] == ["project", "new"]:
                self.fps = int(args[args.index("--fps") + 1]) if "--fps" in args else 30
                data = {"id": "proj1"}
            elif "import_folder" in args:
                data = {"applied": True, "ops": [{"result": {"ok": True, "imported": [
                    {"id": f"asset-{p.name}", "name": p.name} for p in sorted(self.media.iterdir())]}}]}
            elif "edit_item" in args and tool_args.get("adds", [{}])[0].get("type") in ("video", "image", "audio"):
                for add in tool_args["adds"]:          # all clips of a build come in one edit_item
                    if add["type"] == "video":
                        self.end_frame = max(self.end_frame, add["fromFrame"] + add["sourceDurationInFrames"])
                data = {"applied": True, "ops": [{"result": {"ok": True, "results": [
                    {"placed": {"itemId": f"item{self.n}" + (f"-{k}" if k else "")}}
                    for k in range(len(tool_args["adds"]))]}}]}
            elif "import_asset" in args:
                data = {"applied": True, "ops": [{"result": {"ok": True, "imported": [
                    {"id": "logo-asset", "name": Path(tool_args["path"]).name, "kind": "image"}]}}]}
            elif "edit_track" in args:
                self.tracks += 1
                data = {"applied": True, "ops": [{"result": {"ok": True, "created": [
                    {"id": f"track_v{self.tracks}", "alias": f"V{self.tracks}"}]}}]}
            elif "edit_item" in args and tool_args.get("adds", [{}])[0].get("type") == "motion-graphic":
                add = tool_args["adds"][0]
                self.timeline.append({"id": f"mg{self.n}", "kind": "motion-graphic", "trackId": add["track"],
                                      "startFrame": add["fromFrame"], "durationInFrames": 90})
                data = {"applied": True, "ops": [{"result": {"ok": True, "results": [
                    {"ok": True, "kind": "motion-graphic", "templateId": add["assetId"]}]}}]}
            elif "read_timeline" in args:
                data = {"applied": False, "ops": [{"result": {"items": list(self.timeline)}}]}
            elif "remove_item" in args:
                self.timeline = [i for i in self.timeline if i["id"] != tool_args["itemId"]]
                data = {"applied": True, "ops": [{"result": {"ok": True}}]}
            elif args[0] == "render":
                # like the real thing: libx264 leaves its version string in the stream, NVENC does not
                sw = (env or {}).get("OPENCHATCUT_DISABLE_HARDWARE_ENCODING") == "1"
                out = Path(args[args.index("--out") + 1])
                out.write_bytes(b"\0" * 1024 + (b"x264 - core 164 r3108" if sw else b"") + b"\0" * 1024)
                from conftest import FAKE_RENDERS
                FAKE_RENDERS[str(out.resolve())] = (self.render_seconds if self.render_seconds is not None
                                                    else self.end_frame / self.fps)
                data = {"frames": 1} if self.render_json else None
            else:
                data = {"applied": True, "ops": [{"result": {"ok": True}}]}
        res = OccResult(label, args, ok, 0.01, data, "" if ok else "boom", tool_args, 0 if ok else 1)
        self.history.append(res)
        return res


@pytest.fixture
def setup(tmp_path, gym, sunset):
    media = tmp_path / "media"
    media.mkdir()
    shutil.copy(gym, media / "gym.mp4")
    shutil.copy(sunset, media / "sunset.mp4")
    (tmp_path / "catalogue.json").write_text(json.dumps(CATALOGUE), encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        f"media_dir: {json.dumps(str(media))}\ncatalogue: catalogue.json\n"
        # these tests pin the command sequence; filling the frame (default) is tested in
        # test_index_speed_and_fill.py on clips of known shapes
        "brief:\n  fit: fit\n"
        "openchatcut:\n  repo: nowhere\n  data_dir: occdata\n", encoding="utf-8")
    plan = {
        "version": 1, "target": {"duration": 15, "aspect": "9:16", "fps": 30}, "confidence": 0.8,
        "tier": "full",
        "clips": [{"src": "gym.mp4", "in": 0.0, "out": 6.0, "track": "V1",
                   "effects": [{"id": LUT["assetId"], "params": [0.8]}]},
                  {"src": "sunset.mp4", "in": 1.0, "out": 5.0, "track": "V1",
                   "effects": [{"id": LUT["assetId"], "params": [0.8]}]},
                  {"src": "gym.mp4", "in": 8.0, "out": 13.0, "track": "V1",
                   "effects": [{"id": LUT["assetId"], "params": [0.8]}]}],
        "transitions": [{"at": 6.0, "id": TR["assetId"], "frames": 6}],
        "fades": {"in": 0.5, "out": 0.8}, "script": "", "warnings": [],
        "sources": {"gym.mp4": {"sha256": sha256_of(gym), "duration": 15.542},
                    "sunset.mp4": {"sha256": sha256_of(sunset), "duration": 9.381}},
    }
    return tmp_path, media, plan


def build(tmp_path, media, plan, fail=()):
    cfg = load_project_config(tmp_path / "config.yaml")
    occ = FakeOcc(media, fail)
    rep = Builder(cfg, occ).build(plan, tmp_path / "out" / "final.mp4")
    return rep, occ


def test_build_runs_the_sequence(setup):
    tmp_path, media, plan = setup
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and rep.output.exists() and rep.failed == 0 and rep.attempted == 9
    labels = [r.label for r in occ.history]
    assert labels == ["project new", "import_folder", "clips", "effect clip 1", "effect clip 2", "effect clip 3",
                      "transition tr-flash", "fade in", "fade out", "mute clips", "render"]
    assert occ.history[0].argv[-4:] == ["--size", "1080x1920", "--fps", "30"]
    adds = occ.history[2].tool_args["adds"]                     # every clip in one edit_item
    assert [(a["fromFrame"], a["sourceStartFrame"], a["sourceDurationInFrames"]) for a in adds] ==         [(0, 0, 180), (180, 30, 120), (300, 240, 150)]
    assert adds[1]["assetId"] == "asset-sunset.mp4"
    items = ("item3", "item3-1", "item3-2")
    assert occ.history[3].tool_args == {"action": "add", "targetItemId": items[0], "assetId": LUT["assetId"],
                                        "propertyOverrides": {"intensity": 0.8}}
    tr = occ.history[6].tool_args["adds"][0]
    assert (tr["outgoingItemId"], tr["incomingItemId"], tr["durationInFrames"]) == (items[0], items[1], 6)
    assert occ.history[7].tool_args["updates"][0] == {"type": "video", "itemId": items[0], "fadeInSeconds": 0.5}
    assert occ.history[8].tool_args["updates"][0]["itemId"] == items[2]
    assert occ.history[9].tool_args == {"updates": [{"type": "video", "itemId": i, "volume": 0}
                                                   for i in items]}   # audio.keep_source off
    assert occ.history[10].argv[-2:] == ["--bitrate", "10000000"]       # default 10 Mbps


class BatchingFakeOcc(FakeOcc):
    """FakeOcc with run_ops: every op still goes through FakeOcc.run (same fakes, same failures by
    label), and each batch is noted as the one occ process it would be."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.batches = []

    def run_ops(self, label, pid, ops):
        from videoauto.builder.occ import _call_args
        self.batches.append((label, [o.label for o in ops]))
        return [self.run(o.label, _call_args(pid, o), o.args, read=o.read) for o in ops]


@pytest.mark.parametrize("n_clips", [3, 12])
def test_occ_processes_do_not_grow_with_the_clips(setup, n_clips):
    """3 or 12 clips with an effect each and a transition: the same 5 occ processes
    (project new, 3 batches, render)."""
    tmp_path, media, plan = setup
    length = 15 / n_clips                                      # same 15 s video, cut finer
    plan["clips"] = [{**plan["clips"][k % 2], "in": k // 2 * length, "out": (k // 2 + 1) * length} for k in range(n_clips)]
    plan["transitions"] = [{**plan["transitions"][0], "at": length}]
    plan["fades"] = {"in": 0.5, "out": 0.5}
    cfg = load_project_config(tmp_path / "config.yaml")
    occ = BatchingFakeOcc(media)
    rep = Builder(cfg, occ).build(plan, tmp_path / "out" / "final.mp4")
    assert rep.error is None and rep.failed == 0, rep.warnings
    singles = [r.label for r in occ.history if not any(r.label in ops for _, ops in occ.batches)]
    assert singles == ["project new", "render"]
    assert [name for name, _ in occ.batches] == ["nhập", "đặt", "hoàn thiện"]
    assert len(occ.batches[2][1]) == n_clips + 1 + 2 + 1, rep.warnings   # effects, transition, fades, mute


def test_one_failed_item_is_skipped_and_recorded(setup):
    tmp_path, media, plan = setup
    rep, occ = build(tmp_path, media, plan, fail=("effect clip 2",))
    assert rep.error is None and rep.output.exists()
    assert rep.failed == 1 and rep.attempted == 9
    assert any("effect clip 2" in w for w in rep.warnings)


def test_failed_clip_packs_left_and_skips_its_transition(setup):
    tmp_path, media, plan = setup
    # all clips go in one edit_item; when it fails they are placed one by one
    rep, occ = build(tmp_path, media, plan, fail=("clips", "clip 2"))
    assert rep.error is None and rep.failed == 1
    adds = [r.tool_args["adds"][0] for r in occ.history if r.label.startswith("clip ") and r.ok]
    assert [a["fromFrame"] for a in adds] == [0, 180]                  # clip 3 moved into the gap
    assert not any(r.label.startswith("transition") for r in occ.history)
    assert any("chuyển cảnh" in w for w in rep.warnings)


def test_more_than_30_percent_failures_abort_before_render(setup):
    tmp_path, media, plan = setup
    rep, occ = build(tmp_path, media, plan, fail=("clip",))
    assert rep.error is not None and "Dừng dựng" in rep.error.message
    assert "render" not in [r.label for r in occ.history] and not rep.output.exists()


def test_fatal_step_failure_aborts(setup):
    tmp_path, media, plan = setup
    rep, occ = build(tmp_path, media, plan, fail=("import_folder",))
    assert rep.error is not None and "nhập thư mục video" in rep.error.message
    assert [r.label for r in occ.history] == ["project new", "import_folder"]


def test_changed_media_is_not_used(setup):
    tmp_path, media, plan = setup
    plan["sources"]["sunset.mp4"]["sha256"] = "f" * 64
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None
    clips = next(r for r in occ.history if r.label == "clips").tool_args["adds"]
    assert [a["assetId"] for a in clips] == ["asset-gym.mp4", "asset-gym.mp4"]
    assert any("không có tệp khớp nội dung" in w for w in rep.warnings)


def test_cli_writes_report_and_refuses_reject(setup, capsys):
    tmp_path, media, plan = setup
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan), encoding="utf-8")
    out = tmp_path / "out" / "final.mp4"
    code = build_cli.main([str(p), "--out", str(out), "--config", str(tmp_path / "config.yaml")],
                          occ=FakeOcc(media, fail=("clip",)))
    assert code == 6 and "Dừng dựng" in capsys.readouterr().err
    report = json.loads((tmp_path / "out" / "final.mp4.build.json").read_text(encoding="utf-8"))
    assert report["ok"] is False and len(report["commands"]) >= 3

    p.write_text(json.dumps({**plan, "tier": "reject", "reason": "Không đủ hình.", "clips": []}),
                 encoding="utf-8")
    code = build_cli.main([str(p), "--out", str(out), "--config", str(tmp_path / "config.yaml")],
                          occ=FakeOcc(media))
    assert code == 2 and "Không đủ hình." in capsys.readouterr().err


def test_occ_runner_uses_one_data_dir_and_args_file(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, env, **kw):
        seen.update(cmd=cmd, cwd=cwd, data=env["OPENCHATCUT_DATA_DIR"])
        at = next(a for a in cmd if a.startswith("@"))
        seen["args"] = json.loads(Path(at[1:]).read_text(encoding="utf-8"))
        return _Proc(0, json.dumps({"applied": True, "ops": [{"result": {"ok": True}}]}), "", None)

    monkeypatch.setattr("videoauto.builder.occ._run_timed", fake_run)
    cfg = OccConfig(repo=tmp_path, data_dir=tmp_path / "d", node="node", resolution="1080p",
                    timeout=10, max_fail_ratio=0.3)
    r = Occ(cfg).run("x", ["tools", "call", "edit_item", "--project", "p", "--apply"], {"adds": [{"a": "đ"}]})
    assert r.ok
    assert seen["cmd"][:4] == ["node", "--import", "tsx", "cli/main.ts"] and seen["cmd"][-1] == "--json"
    assert seen["cwd"] == tmp_path and seen["data"] == str(tmp_path / "d")
    assert seen["args"] == {"adds": [{"a": "đ"}]}


def test_occ_runner_reports_tool_failure(tmp_path, monkeypatch):
    out = {"applied": False, "ops": [{"result": {"ok": False, "error": "unknown effect"}}]}
    monkeypatch.setattr("videoauto.builder.occ._run_timed",
                        lambda cmd, **kw: _Proc(0, json.dumps(out), "", None))
    cfg = OccConfig(tmp_path, tmp_path, "node", "1080p", 10, 0.3)
    r = Occ(cfg).run("fx", ["tools", "call", "manage_effects"], {"action": "add"})
    assert not r.ok and "unknown effect" in r.error


def _fake_edit(monkeypatch, behave):
    """_run_timed double: `occ edit --ops @f` answers with behave(ops); `tools call` with ok."""
    calls = []

    def run(cmd, **kw):
        if "edit" in cmd:
            ops = json.loads(Path(cmd[cmd.index("--ops") + 1][1:]).read_text(encoding="utf-8"))
            calls.append(("edit", [o["tool"] for o in ops]))
            code, out = behave(ops)
            return _Proc(code, json.dumps(out) if out is not None else "", "boom" if code else "", None)
        calls.append(("call", cmd[cmd.index("call") + 1]))
        return _Proc(0, json.dumps({"applied": True, "ops": [{"result": {"ok": True, "single": True}}]}), "", None)
    monkeypatch.setattr("videoauto.builder.occ._run_timed", run)
    return calls


def _ops():
    from videoauto.builder.occ import Op
    return [Op("a", "edit_item", {"adds": []}), Op("b", "manage_effects", {"action": "add"}),
            Op("find", "read_timeline", {}, read=True)]


def test_run_ops_is_one_process_with_a_result_per_op(tmp_path, monkeypatch):
    calls = _fake_edit(monkeypatch, lambda ops: (0, {"applied": True, "ops": [
        {"tool": "edit_item", "result": {"ok": True, "n": 1}}, {"tool": "manage_effects", "result": {"ok": False, "error": "unknown"}},
        {"tool": "read_timeline", "result": {"items": []}}]}))
    occ = Occ(OccConfig(tmp_path, tmp_path / "d", "node", "1080p", 10, 0.3))
    a, b, find = occ.run_ops("lô", "p", _ops())
    assert calls == [("edit", ["edit_item", "manage_effects", "read_timeline"])]
    assert a.ok and a.tool_result() == {"ok": True, "n": 1}
    assert not b.ok and "unknown" in b.error                 # judged like its own tools call
    assert find.ok and find.tool_result() == {"items": []}
    assert [r.label for r in occ.history] == ["lô (3 lệnh)"]   # one process in the report


def test_run_ops_falls_back_to_one_call_per_op_when_the_batch_fails(tmp_path, monkeypatch):
    calls = _fake_edit(monkeypatch, lambda ops: (1, None))  # occ threw: the session was discarded
    occ = Occ(OccConfig(tmp_path, tmp_path / "d", "node", "1080p", 10, 0.3))
    res = occ.run_ops("lô", "p", _ops())
    assert calls == [("edit", ["edit_item", "manage_effects", "read_timeline"]),
                     ("call", "edit_item"), ("call", "manage_effects"), ("call", "read_timeline")]
    assert all(r.ok for r in res) and [r.label for r in res] == ["a", "b", "find"]
    assert "--apply" not in occ.history[-1].argv               # a read is never applied
