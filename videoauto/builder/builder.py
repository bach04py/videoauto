"""M3 builder: EditPlan -> occ project new -> import_folder -> clips -> LUT -> transitions
-> fades -> text overlays -> logo -> occ render.

A failed item command is skipped and recorded; the run aborts only when more than
max_fail_ratio (30 %) of the item commands fail. project/import/render failing is fatal,
because every later step depends on them. What the user explicitly asked for is never dropped:
a text overlay (TEXT: line) or the logo that cannot be placed stops the build before the
render, so no video goes out without the text or logo it was asked to carry.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..brief import ASPECTS, ProjectConfig
from ..cache import sha256_of
from .. import gpu, normalize
from ..errors import BuildAborted, UserError
from ..features import check_plan_text
from ..planner import overlays as ov
from ..planner.catalogue import Catalogue
from ..planner.validate import clip_frames, logo_window, overlay_frames, schema_errors, validate_plan
from .occ import Occ, OccResult, Op, run_ops

log = logging.getLogger("videoauto")


@dataclass
class BuildReport:
    output: Path
    project_id: str | None = None
    attempted: int = 0
    failed: int = 0
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0.0
    commands: list[dict] = field(default_factory=list)
    error: UserError | None = None
    overlays: list[dict] = field(default_factory=list)     # one record per planned overlay
    sounds: list[dict] = field(default_factory=list)       # one record per planned sound
    encoder: dict | None = None                             # gpu.verify(): what encoded the video
    kept_video: Path | None = None                          # failed build: the video kept as .loi.mp4

    def to_json(self) -> dict:
        return {"ok": self.error is None, "error": self.error.message if self.error else None,
                "output": str(self.output), "project_id": self.project_id,
                "item_commands": self.attempted, "item_failures": self.failed,
                "seconds": round(self.seconds, 1), "warnings": self.warnings, "encoder": self.encoder,
                "kept_video": str(self.kept_video) if self.kept_video else None,
                "overlays": self.overlays, "sounds": self.sounds, "commands": self.commands}


def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise UserError(f"Không đọc được '{path}'. Chạy M2 trước: python -m videoauto.plan .index --out {path}") from None
    except ValueError as e:
        raise UserError(f"'{path.name}' không phải JSON hợp lệ: {e}") from None
    errs = schema_errors(plan)
    if errs:
        raise UserError(f"'{path.name}' không đúng định dạng EditPlan:\n  " + "\n  ".join(errs[:8]))
    if plan["tier"] == "reject":
        raise UserError(f"Kế hoạch bị từ chối nên không dựng: {plan['reason']}")
    return plan


class Builder:
    def __init__(self, cfg: ProjectConfig, occ: Occ | None = None, note=None):
        """note: where the render-time estimate goes besides the log (the watcher's console)."""
        self.cfg = cfg
        self.occ = occ or Occ(cfg.occ)
        self.note = note

    def build(self, plan: dict, out: Path) -> BuildReport:
        """Never raises a UserError: it lands in rep.error, so the caller can still write
        the per-command report before telling the user."""
        t0 = time.monotonic()
        rep = BuildReport(output=out.resolve())
        first = len(self.occ.history)       # one Occ serves many builds in the watcher: report only ours
        try:
            self._build(plan, rep)
        except UserError as e:
            rep.error = e
        finally:
            rep.seconds = time.monotonic() - t0
            rep.commands = [r.record() for r in self.occ.history[first:]]
        return rep

    # ------------------------------------------------------------------
    def _build(self, plan: dict, rep: BuildReport) -> None:
        cfg, fps = self.cfg, plan["target"]["fps"]
        if cfg.footage_dir is None or not cfg.footage_dir.is_dir():
            raise UserError("Cần footage_dir (thư mục video gốc) trong config.yaml để nhập vào OpenChatCut.")
        cat = Catalogue.load(cfg.catalogue)
        rep.warnings += validate_plan(plan, cat, brand=cfg.brand)   # plan.json may be hand-edited
        self._check_media(plan, rep, cat)
        if not plan["clips"]:
            raise BuildAborted("Không còn clip hợp lệ nào trong kế hoạch, không dựng.")
        check_plan_text(plan)          # TEXT lines the validation left without an overlay: no build
        self.occ.check()
        self._proxies = self._make_proxies(plan, rep)

        # ---- fatal steps: everything later depends on them
        w, h = ASPECTS[plan["target"]["aspect"]]
        r = self.occ.run("project new", ["project", "new", f"videoauto {datetime.now():%Y-%m-%d %H:%M:%S}",
                                         "--size", f"{w}x{h}", "--fps", str(fps)])
        self._fatal(r, "tạo project")
        pid = self._pid = rep.project_id = r.data["id"]
        # ---- the rest goes in three occ processes (occ edit --ops), not one per item: imports and
        # tracks -> placing -> everything that needs the placed items' ids. ~1.6 s of Node start-up
        # per process made a 15 s video spend 70 s sending commands (README, Render speed).
        clips = plan["clips"]
        fills = self._fill_scales(clips, (w, h))
        total = (len(clips) + sum(len(c["effects"]) for c in clips) + len(plan["transitions"])
                 + sum(1 for k in range(len(clips)) if fills.get(k, 1.0) > FILL_MIN)
                 + (plan["fades"]["in"] > 0) + (plan["fades"]["out"] > 0)
                 + (LOGO_COMMANDS if cfg.brand.logo is not None else 0))
        overlays = plan.get("overlays") or []
        logo = cfg.brand.logo
        video_track = {"action": "create", "json": json.dumps({"trackType": "video"})}
        counted: set[int] = set()

        def item(op: Op) -> Op:               # an item command: counts toward max_fail_ratio
            counted.add(id(op))
            return op

        def run(name: str, ops: list[Op]) -> dict[int, OccResult]:
            got = dict(zip(map(id, ops), run_ops(self.occ, name, pid, ops)))
            for op in ops:
                if id(op) in counted:
                    rep.attempted += 1
                    if not got[id(op)].ok:
                        self._fail(rep, total, f"{op.label}: {got[id(op)].error}")
            return got

        planned = sum(clip_frames(c, fps) for c in clips)
        sounds = self._sounds_prepare(rep, plan, fps, planned)
        if isinstance(sounds, str):
            raise BuildAborted(f"{sounds}; dừng trước khi xuất để không ra video sai âm thanh. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")

        # ---- round 1: footage, normalized copies, tracks, logo and sound files
        # a clip with a render proxy imports only that; the folder only for clips without one
        direct = {c["src"] for k, c in enumerate(clips) if k not in self._proxies}
        imp = Op("import_folder", "import_folder", {"path": str(cfg.footage_dir)}) if direct else None
        norm = {name: Op(f"normalized import {name}", "import_asset", {"path": str(path)})
                for name, path in self._normalized.items() if name in direct}
        prox = {path: Op(f"proxy import {path.stem[:8]}{path.stem[64:]}", "import_asset", {"path": str(path)})
                for path in dict.fromkeys(px.path for px in self._proxies.values())}
        ov_track = Op("overlay track", "edit_track", video_track) if overlays else None
        logo_imp = item(Op("logo import", "import_asset", {"path": str(logo)})) if logo else None
        logo_track = item(Op("logo track", "edit_track", video_track)) if logo else None
        ops = [*([imp] if imp else []), *norm.values(), *prox.values(),
               *([ov_track] if ov_track else []),                             # overlay track first:
               *([logo_imp, logo_track] if logo else []), *sounds.round1()]  # the logo's ends up above
        res = run("nhập", ops)
        assets = {}
        if imp:
            self._fatal(res[id(imp)], "nhập thư mục video")
            for a in res[id(imp)].tool_result().get("imported") or []:
                assets.setdefault(a["name"], a["id"])
        for name, op in norm.items():
            # a clip with a rotation tag: OpenChatCut gets the upright copy, never the tagged file
            r = res[id(op)]
            got = ((r.tool_result().get("imported") or [{}])[0]).get("id") if r.ok else None
            assets.pop(name, None)
            if got:
                assets[name] = got
            else:
                rep.warnings.append(f"'{name}' có thẻ xoay nhưng không nhập được bản đã chuẩn hoá "
                                    f"({self._normalized[name]}): {r.error}; các clip từ tệp này bị bỏ để "
                                    "không dựng hình nằm nghiêng")
        clip_asset: dict[int, str] = {}       # clip index -> OpenChatCut asset
        for k, c in enumerate(clips):
            px = self._proxies.get(k)
            if px is None:
                if assets.get(c["src"]):
                    clip_asset[k] = assets[c["src"]]
            elif _imported(res[id(prox[px.path])]):
                clip_asset[k] = _imported(res[id(prox[px.path])])
            else:
                rep.warnings.append(f"không nhập được proxy render của clip {k + 1} ({px.path.name}): "
                                    f"{res[id(prox[px.path])].error}")
        sounds.after_round1(res)
        if sounds.problem:
            raise BuildAborted(f"{sounds.problem}; dừng trước khi xuất để không ra video sai âm thanh. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")
        ov_track_id = _created(res[id(ov_track)]) if ov_track else None
        ov_track_err = res[id(ov_track)].error if ov_track else ""
        logo_asset = _imported(res[id(logo_imp)]) if logo else None
        logo_track_id = _created(res[id(logo_track)]) if logo else None

        # ---- round 2: every clip (one edit_item, all or nothing), text overlays, logo, sounds
        adds, order, cursor = [], [], 0
        for n, c in enumerate(clips, 1):
            asset = clip_asset.get(n - 1)
            if asset is None:
                rep.attempted += 1
                self._fail(rep, total, f"clip {n} ({c['src']}): không nhập được vào OpenChatCut")
                continue
            adds.append(self._clip_add(c, asset, cursor, fps, self._first_frame(n - 1)))
            order.append(n)
            cursor += clip_frames(c, fps)
        clip_op = Op("clips", "edit_item", {"adds": adds}) if adds else None
        ov_ops = ({n: Op(f"overlay {n} add", "edit_item",
                         {"adds": [{"type": "motion-graphic", "assetId": o["template"], "track": ov_track_id,
                                    "fromFrame": overlay_frames(o, fps)[0]}]})
                   for n, o in enumerate(overlays, 1)} if ov_track_id else {})
        logo_op = (item(self._logo_place(logo_asset, logo_track_id, fps, cursor))
                   if logo and logo_asset and logo_track_id else None)
        ops = [*([clip_op] if clip_op else []), *ov_ops.values(), *([logo_op] if logo_op else []),
               *sounds.round2()]
        res = run("đặt", ops)
        placed: list[str | None] = [None] * len(clips)
        planned_cursor = cursor
        if clip_op and res[id(clip_op)].ok:
            rep.attempted += len(order)
            got = res[id(clip_op)].tool_result().get("results") or []
            for k, n in enumerate(order):
                try:
                    placed[n - 1] = got[k]["placed"]["itemId"]
                except (KeyError, IndexError, TypeError):
                    self._fail(rep, total, f"clip {n}: occ không trả về itemId")
            cursor = sum(clip_frames(clips[n - 1], fps) for n in order if placed[n - 1])
        elif clip_op:
            # the batch is atomic: nothing was placed. One by one, so the failure is pinned to its
            # clip, the others still go on, and later clips pack left over the gap
            log.warning("  đặt cả %d clip một lần không được (%s); đặt từng clip", len(order), res[id(clip_op)].error)
            cursor = 0
            for n in order:
                c = clips[n - 1]
                r = self._item(rep, total, f"clip {n} {c['src']}", _with(CALL(pid), "edit_item"),
                               {"adds": [self._clip_add(c, clip_asset[n - 1], cursor, fps,
                                                        self._first_frame(n - 1))]})
                if r.ok:
                    try:
                        placed[n - 1] = r.tool_result()["results"][0]["placed"]["itemId"]
                    except (KeyError, IndexError, TypeError):
                        self._fail(rep, total, f"clip {n}: occ không trả về itemId")
                if placed[n - 1]:
                    cursor += clip_frames(c, fps)
        real = [i for i in placed if i]
        if not real:
            raise BuildAborted("Không đặt được clip nào lên timeline, không xuất video.")

        logo_item = _placed(res[id(logo_op)]) if logo_op else None
        if logo_item and cursor != planned_cursor:
            # a clip was dropped: the logo was sized to the planned length; place it again
            self._soft("logo remove", _with(CALL(pid), "remove_item"), {"itemId": logo_item})
            r = self._item(rep, total, "logo place again", _with(CALL(pid), "edit_item"),
                           self._logo_place(logo_asset, logo_track_id, fps, cursor).args)
            logo_item = _placed(r)
        sounds.after_round2(res)
        if sounds.problem:
            raise BuildAborted(f"{sounds.problem}; dừng trước khi xuất để không ra video sai âm thanh. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")

        # overlays: the add returns no itemId; find each on the timeline by track and start
        ov_items: dict[int, str] = {}
        ov_errors: dict[int, str] = {}
        if overlays and not ov_track_id:
            rep.warnings.append(f"bỏ {len(overlays)} overlay chữ: không tạo được track phía trên V1 ({ov_track_err})")
            ov_errors = {n: "không tạo được track" for n in range(1, len(overlays) + 1)}
        elif overlays:
            r = self._soft("overlays find", ["tools", "call", "read_timeline", "--project", pid], {}, read=True)
            timeline = (r.tool_result().get("items") or []) if r.ok else []
            seen: set[str] = set()
            for n, o in enumerate(overlays, 1):
                if not res[id(ov_ops[n])].ok:
                    ov_errors[n] = f"thêm template: {res[id(ov_ops[n])].error}"
                    continue
                start = overlay_frames(o, fps)[0]
                found = [i["id"] for i in timeline if i.get("kind") == "motion-graphic"
                         and i.get("trackId") == ov_track_id and i.get("startFrame") == start
                         and i.get("id") not in seen]
                if len(found) != 1:
                    ov_errors[n] = (f"không tìm thấy item vừa thêm trên timeline ({len(found)} khớp; "
                                    f"{r.error or 'ok'}); item có thể vẫn nằm trên timeline với chữ mẫu của template")
                    continue
                ov_items[n] = found[0]
                seen.add(found[0])

        # ---- round 3: fill, effects, transitions, fades, muting, overlay text, logo position, sound levels
        ops = []
        for n, (c, it) in enumerate(zip(clips, placed), 1):
            if it and fills.get(n - 1, 1.0) > FILL_MIN:
                # fill the frame, centre crop (occ fits 'contain' by default: black bars)
                ops.append(item(Op(f"fill clip {n}", "edit_item", {"updates": [
                    {"type": "video", "itemId": it, "transform": {"scale": round(fills[n - 1], 5), "x": 0, "y": 0}}]})))
        for n, (c, it) in enumerate(zip(clips, placed), 1):
            for e in c["effects"]:
                if it is None:
                    rep.warnings.append(f"bỏ hiệu ứng {e['id']} của clip {n}: clip không được đặt")
                    continue
                ops.append(item(Op(f"effect clip {n}", "manage_effects",
                                   {"action": "add", "targetItemId": it, "assetId": e["id"],
                                    "propertyOverrides": cat.overrides(e["id"], e["params"])})))
        cut_index = _cut_indexes(clips, fps)
        for t in plan["transitions"]:
            k = cut_index.get(round(t["at"] * fps))
            a, b = (placed[k], placed[k + 1]) if k is not None else (None, None)
            if a is None or b is None:
                rep.warnings.append(f"bỏ chuyển cảnh {t['id']} tại {t['at']:.2f}s: clip kề bên không được đặt")
                continue
            ops.append(item(Op(f"transition {t['id'].split(':')[-1]}", "edit_item",
                               {"adds": [{"type": "transition", "assetId": t["id"], "outgoingItemId": a,
                                          "incomingItemId": b, "durationInFrames": t["frames"]}]})))
        for edge, key, it in (("in", "fadeInSeconds", real[0]), ("out", "fadeOutSeconds", real[-1])):
            if plan["fades"][edge] > 0:
                ops.append(item(Op(f"fade {edge}", "edit_item",
                                   {"updates": [{"type": "video", "itemId": it, key: plan["fades"][edge]}]})))
        mute = (Op("mute clips", "edit_item", {"updates": [{"type": "video", "itemId": i, "volume": 0} for i in real]})
                if not cfg.audio.keep_source else None)
        ops += [mute] if mute else []
        ov_props, ov_steps = {}, {}
        for n, it in ov_items.items():
            o = overlays[n - 1]
            start, end = overlay_frames(o, fps)
            tpl = cat.items.get(o["template"]) or {}
            # same contrast check as validate_overlays, which already put its notes in the warnings
            ov_props[n] = {**o["fields"], **ov.readable_brand_props(tpl, cfg.brand.colors)[0]}
            ov_steps[n] = [("đặt độ dài", Op(f"overlay {n} duration", "edit_item", {"updates": [
                               {"type": "motion-graphic", "itemId": it, "durationInFrames": end - start}]})),
                           ("điền chữ và màu", Op(f"overlay {n} props", "update_item_props",
                                                  {"itemId": it, "props": ov_props[n]}))]
            ops += [op for _, op in ov_steps[n]]
        logo_tf = (item(Op("logo transform", "edit_item", {"updates": [
            {"type": "image", "itemId": logo_item, "transform": logo_transform(cfg.brand, (w, h))}]}))
            if logo_item else None)
        ops += [logo_tf] if logo_tf else []
        ops += sounds.round3(cursor)
        res = run("hoàn thiện", ops)

        # ---- what the user asked for and did not get: no render (sound, then text, then logo)
        problem = (f"Không tắt được tiếng gốc của clip ({res[id(mute)].error})"
                   if mute and not res[id(mute)].ok else sounds.after_round3(res))
        if problem:
            raise BuildAborted(f"{problem}; dừng trước khi xuất để không ra video sai âm thanh. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")
        for n, o in enumerate(overlays, 1):
            error = ov_errors.get(n)
            if error is None and n in ov_items:
                bad = [(what, res[id(op)]) for what, op in ov_steps[n] if not res[id(op)].ok]
                if bad:
                    error = f"{bad[0][0]}: {bad[0][1].error}"
                    rr = self._soft(f"overlay {n} remove", _with(CALL(pid), "remove_item"), {"itemId": ov_items[n]})
                    if not rr.ok:
                        error += f"; XOÁ LẠI CŨNG LỖI, video có thể hiện chữ mẫu của template: {rr.error}"
            rep.overlays.append({**o, "props": ov_props.get(n), "itemId": None if error else ov_items.get(n),
                                 "ok": error is None, "error": error})
            if error:
                rep.warnings.append(f"lỗi, bỏ qua overlay {n} ({o['at']:.2f}s): {error}")
        bad = [r for r in rep.overlays if not r["ok"]]
        if bad:       # asked-for text that did not make it: never render a video without it
            raise BuildAborted(f"Không đặt được {len(bad)}/{len(rep.overlays)} overlay chữ vào OpenChatCut "
                               f"({bad[0]['error']}); dừng trước khi xuất để không ra video thiếu chữ. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")
        if logo:
            problem = ("không nhập được ảnh logo vào OpenChatCut" if not logo_asset
                       else "không tạo được track phía trên V1" if not logo_track_id
                       else "không đặt được ảnh logo lên timeline" if not logo_item
                       else f"không đặt được vị trí/kích thước logo: {res[id(logo_tf)].error}"
                       if not res[id(logo_tf)].ok else None)
            if problem:
                raise BuildAborted(f"Không đặt được logo ({problem}); dừng trước khi xuất để không ra video "
                                   "thiếu logo. Kiểm tra brand.logo, hoặc xoá dòng logo nếu không cần logo.")

        # ---- render (fatal)
        choice = gpu.choose(cfg.occ.gpu_encode, cfg.occ.repo)     # cached; gpu_encode=on raises here
        log.info("mã hoá: %s (gpu_encode=%s)", choice.label(), choice.mode)
        rep.output.parent.mkdir(parents=True, exist_ok=True)
        from ..duration import record_render, render_estimate
        est = render_estimate(cursor / fps, cfg.occ.data_dir)
        log.info(est)
        if self.note:
            self.note(est)
        r = self.occ.run("render", ["render", pid, "--out", str(rep.output),
                                    "--resolution", cfg.occ.resolution, "--fps", str(fps),
                                    "--bitrate", str(round(cfg.occ.video_bitrate_mbps * 1_000_000))],
                         timeout=cfg.occ.timeout, env=choice.env(), json_required=False)
        self._fatal(r, "xuất video (render)")
        record_render(cfg.occ.data_dir, cursor / fps, r.seconds, r.first_progress)
        # success = exit 0 + the file exists + it is not empty + its length is the timeline's;
        # what occ printed on stdout plays no part (it prints progress lines before its JSON)
        problem = render_problem(rep.output, cursor / fps, fps)
        if problem:
            raise BuildAborted(f"occ render thoát mã 0 nhưng {problem}")
        if r.data is None:
            log.info("occ render không in JSON kết quả; tệp xuất đã được kiểm tra trực tiếp")
        rep.encoder = gpu.verify(choice, rep.output)
        if rep.encoder.get("fallback"):
            rep.warnings.append(f"mã hoá: {rep.encoder['fallback']}")
        if choice.mode == "on" and not rep.encoder["hardware"]:
            raise BuildAborted("openchatcut.gpu_encode = on nhưng video đã được mã hoá bằng CPU (libx264): "
                               f"{rep.encoder.get('fallback', '')} Đặt gpu_encode: auto nếu chấp nhận mã hoá CPU.")

    # ------------------------------------------------------------------
    def _soft(self, label: str, args: list[str], tool_args: dict, read: bool = False) -> OccResult:
        """An occ command whose failure is recorded by the caller but never aborts the build."""
        return self.occ.run(label, args, tool_args, read=read)

    @staticmethod
    def _clip_add(c: dict, asset: str, cursor: int, fps: int, first_frame: int = 0) -> dict:
        """first_frame: where the imported file starts in the original (a render proxy)."""
        return {"type": "video", "assetId": asset, "track": "V1", "fromFrame": cursor,
                "sourceStartFrame": round(c["in"] * fps) - first_frame, "sourceDurationInFrames": clip_frames(c, fps)}

    def _first_frame(self, k: int) -> int:
        px = self._proxies.get(k)
        return px.first_frame if px else 0

    def _make_proxies(self, plan: dict, rep: BuildReport) -> dict:
        """Clip index -> render proxy (videoauto/render_proxy.py). A clip whose proxy cannot be
        made is built from the original, as before."""
        import os
        from concurrent.futures import ThreadPoolExecutor
        from .. import render_proxy
        from ..probe import probe
        if not self.cfg.occ.render_proxy or os.environ.get("VIDEOAUTO_RENDER_PROXY") == "0":
            return {}
        fps, canvas = plan["target"]["fps"], ASPECTS[plan["target"]["aspect"]]
        cache = self.cfg.occ.data_dir
        render_proxy.prune(cache)
        todo = []
        for k, c in enumerate(plan["clips"]):
            src = self._media.get(c["src"])
            try:
                pr = probe(src) if src else None
            except UserError:
                pr = None
            if pr is not None and render_proxy.wanted(pr.width, pr.height, canvas):
                todo.append((k, c, src))
        if not todo:
            return {}
        t0 = time.monotonic()

        def one(job):
            k, c, src = job
            s = plan["sources"][c["src"]]
            try:
                return k, render_proxy.ensure(src, s["sha256"], c, s["duration"], fps, canvas,
                                              self.cfg.brief.fit == "fill", cache), None
            except UserError as e:
                return k, None, e.message

        with ThreadPoolExecutor(max_workers=render_proxy.WORKERS) as pool:
            got = list(pool.map(one, todo))
        out = {}
        for k, px, err in got:
            if px:
                out[k] = px
            else:
                rep.warnings.append(f"clip {k + 1}: không tạo được proxy render ({err}); dùng tệp gốc")
        log.info("proxy render: %d/%d clip trong %.1f giây", len(out), len(plan["clips"]), time.monotonic() - t0)
        return out

    def _logo_place(self, asset: str, track: str, fps: int, timeline_frames: int) -> Op:
        """The logo image on its own track above V1 (its transform comes in the next round).
        Arguments as probed against occ; see README."""
        start, end = logo_window(self.cfg.brand, timeline_frames, fps)
        return Op("logo place", "edit_item", {"adds": [{"type": "image", "assetId": asset, "track": track,
                                                        "fromFrame": start, "durationInFrames": end - start}]})

    def _sounds_prepare(self, rep: BuildReport, plan: dict, fps: int, timeline_frames: int) -> "_Sounds | str":
        """Every sound of plan["audio"], checked before any occ command. Returns why a sound the
        script asked for cannot be used (no build), else the per-round ops."""
        from ..cache import sha256_of
        cfg = self.cfg
        audio = plan.get("audio") or {"keep_source": cfg.audio.keep_source, "items": []}
        items = sorted(audio.get("items") or [], key=lambda i: ({"music": 0, "voice": 1, "sfx": 2}[i["role"]], i["at"]))
        s = _Sounds(self, rep, fps, [i for i in items if i["role"] == "voice"])
        for it in items:
            err = None
            path = cfg.audio_dir / it["file"] if cfg.audio_dir is not None else None
            if path is None:
                err = "chưa đặt audio_dir trong config.yaml"
            elif not path.is_file() or sha256_of(path) != it["sha256"]:
                err = f"tệp '{path}' không còn, hoặc đã đổi nội dung từ lúc lập kế hoạch"
            elif min(round(it["duration"] * fps), timeline_frames - round(it["at"] * fps)) < 1:
                err = "nằm ngoài video"
            if err is None:
                s.add(it, path)
            elif s.failed(it, err):
                return s.problem
        return s

    def _fill_scales(self, clips: list[dict], canvas: tuple[int, int]) -> dict[int, float]:
        """Clip index -> transform.scale that fills the frame (brief.fit = fill); {} for fit.
        Measured on the file OpenChatCut gets: a cropped render proxy already has the frame's shape."""
        if self.cfg.brief.fit != "fill":
            return {}
        from ..crop import fill_scale
        from ..probe import probe
        out, seen = {}, {}
        proxies = getattr(self, "_proxies", {})
        for k, c in enumerate(clips):
            path = proxies[k].path if k in proxies else self._media.get(c["src"])
            if path is None:
                continue
            if path not in seen:
                try:
                    pr = probe(path)
                    seen[path] = fill_scale(pr.width, pr.height, *canvas)
                except UserError:
                    seen[path] = None
            if seen[path] is not None:
                out[k] = seen[path]
        return out

    def _check_media(self, plan: dict, rep: BuildReport, cat: Catalogue) -> None:
        ok: dict[str, bool] = {}
        self._media: dict[str, Path] = {}
        self._normalized: dict[str, Path] = {}
        for name in sorted({c["src"] for c in plan["clips"]}):
            want = plan["sources"][name]["sha256"]
            hits = [p for p in self.cfg.footage_dir.rglob(name) if p.is_file()]
            match = next((p for p in hits if sha256_of(p) == want), None)
            ok[name] = match is not None
            if match is not None:
                self._media[name] = match
                norm = plan["sources"][name].get("normalized")
                if norm:
                    norm = Path(norm)
                    if not norm.is_file():       # cache cleaned: make it again from the original
                        norm = normalize.ensure(match, want, norm.parent.parent)
                    self._normalized[name] = self._media[name] = norm
            if not ok[name]:
                rep.warnings.append(f"bỏ các clip từ '{name}': không có tệp khớp nội dung trong footage_dir")
        if not all(ok.values()):
            plan["clips"] = [c for c in plan["clips"] if ok[c["src"]]]
            rep.warnings += validate_plan(plan, cat, brand=self.cfg.brand)  # re-ties transitions

    def _item(self, rep: BuildReport, total: int, label: str, args: list[str], tool_args: dict) -> OccResult:
        rep.attempted += 1
        r = self.occ.run(label, args, tool_args)
        if not r.ok:
            self._fail(rep, total, f"{label}: {r.error}")
        return r

    def _fail(self, rep: BuildReport, total: int, msg: str) -> None:
        """One item failed: record it, carry on, abort only above the configured ratio."""
        rep.warnings.append(f"lỗi, bỏ qua {msg}")
        rep.failed += 1
        if rep.failed > self.cfg.occ.max_fail_ratio * total:
            raise BuildAborted(
                f"Dừng dựng: {rep.failed}/{total} lệnh occ thất bại (vượt {self.cfg.occ.max_fail_ratio:.0%}). "
                "Xem chi tiết từng lệnh trong tệp báo cáo .build.json cạnh tệp xuất.")

    def _fatal(self, r: OccResult, what: str) -> None:
        if not r.ok:
            raise BuildAborted(f"Không {what} được trong OpenChatCut: {r.error}. "
                               "Xem tệp báo cáo .build.json cạnh tệp xuất.")


LOGO_COMMANDS = 4      # import_asset, edit_track, edit_item add, edit_item transform
FILL_MIN = 1.01        # below this the shapes match: no fill command


def CALL(pid: str) -> list:
    return ["tools", "call", None, "--project", pid, "--apply"]


def _created(r: OccResult) -> str | None:
    return ((r.tool_result().get("created") or [{}])[0]).get("id") if r.ok else None


def _imported(r: OccResult) -> str | None:
    return ((r.tool_result().get("imported") or [{}])[0]).get("id") if r.ok else None


def _placed(r: OccResult) -> str | None:
    try:
        return r.tool_result()["results"][0]["placed"]["itemId"] if r.ok else None
    except (KeyError, IndexError, TypeError):
        return None


class _Sounds:
    """plan["audio"] in the three rounds: import_asset + edit_track create (audio) -> edit_item
    add -> edit_item update (length, volume, fades, ducking keyframes). One audio track per role;
    sound effects that overlap get another track. Arguments as probed against occ (README, Sound)."""

    def __init__(self, b: Builder, rep: BuildReport, fps: int, voices: list[dict]):
        self.b, self.rep, self.fps, self.voices = b, rep, fps, voices
        self.items: list[dict] = []                       # usable sounds, in placing order
        self.path: dict[str, Path] = {}                   # sha256 -> file
        self.spans: dict[str, list[list]] = {}            # role -> [[track key, [(a, b)]]]
        self.track_of: dict[str, str] = {}                # sound id -> track key
        self.imp: dict[str, Op] = {}                      # sha256 -> import op
        self.trk: dict[str, Op] = {}                      # track key -> create op
        self.asset: dict[str, str] = {}
        self.track: dict[str, str] = {}
        self.add_op: dict[str, Op] = {}
        self.set_op: dict[str, Op] = {}
        self.item_id: dict[str, str] = {}
        self.problem: str | None = None

    def add(self, it: dict, path: Path) -> None:
        self.items.append(it)
        self.path[it["sha256"]] = path
        start = round(it["at"] * self.fps)
        span = (start, start + round(it["duration"] * self.fps))
        for key, spans in self.spans.get(it["role"], []):
            if all(span[0] >= b or span[1] <= a for a, b in spans):
                spans.append(span)
                self.track_of[it["id"]] = key
                return
        key = f"{it['role']}{len(self.spans.get(it['role'], []))}"
        self.spans.setdefault(it["role"], []).append([key, [span]])
        self.track_of[it["id"]] = key

    def failed(self, it: dict, err: str) -> bool:
        """Record a sound that is not used; True when the script asked for it (no build)."""
        what = f"âm thanh {it['id']} ({it['role']} '{it['file']}')"
        self.rep.sounds.append({**it, "ok": False, "error": err})
        if it.get("required"):
            self.problem = f"Không đặt được {what} mà kịch bản yêu cầu: {err}"
            return True
        self.rep.warnings.append(f"bỏ {what}: {err}")
        return False

    def round1(self) -> list[Op]:
        for it in self.items:
            self.imp.setdefault(it["sha256"], Op(f"sound import {it['id']}", "import_asset",
                                                 {"path": str(self.path[it["sha256"]])}))
        for role, tracks in self.spans.items():
            for key, _ in tracks:
                self.trk[key] = Op(f"sound track {role}", "edit_track",
                                   {"action": "create", "json": json.dumps({"trackType": "audio"})})
        return [*self.imp.values(), *self.trk.values()]

    def after_round1(self, res: dict) -> None:
        for sha, op in self.imp.items():
            got = ((res[id(op)].tool_result().get("imported") or [{}])[0]) if res[id(op)].ok else {}
            if got.get("id"):
                self.asset[sha] = got["id"]
        for key, op in self.trk.items():
            if _created(res[id(op)]):
                self.track[key] = _created(res[id(op)])
        keep = []
        for it in self.items:
            r_imp, key = res[id(self.imp[it["sha256"]])], self.track_of[it["id"]]
            if it["sha256"] not in self.asset:
                err = f"không nhập được vào OpenChatCut ({r_imp.error or 'không có id'})"
            elif key not in self.track:
                err = f"không tạo được track âm thanh ({res[id(self.trk[key])].error})"
            else:
                keep.append(it)
                continue
            if self.failed(it, err):
                break
        self.items = keep if self.problem is None else []

    def round2(self) -> list[Op]:
        for it in self.items:
            self.add_op[it["id"]] = Op(f"sound add {it['id']}", "edit_item", {"adds": [
                {"type": "audio", "assetId": self.asset[it["sha256"]], "track": self.track[self.track_of[it["id"]]],
                 "fromFrame": round(it["at"] * self.fps)}]})
        return list(self.add_op.values())

    def after_round2(self, res: dict) -> None:
        keep = []
        for it in self.items:
            r = res[id(self.add_op[it["id"]])]
            if _placed(r):
                self.item_id[it["id"]] = _placed(r)
                keep.append(it)
            elif self.failed(it, f"không đặt được lên timeline ({r.error or 'không có itemId'})"):
                break
        self.items = keep if self.problem is None else []

    def round3(self, timeline_frames: int) -> list[Op]:
        from ..soundtrack import duck_keyframes
        fps, cfg = self.fps, self.b.cfg
        for it in list(self.items):
            start = round(it["at"] * fps)
            frames = min(round(it["duration"] * fps), timeline_frames - start)
            if frames < 1:                   # a clip was dropped and the video got shorter
                self._remove(it, "nằm ngoài video")
                continue
            upd = {"type": "audio", "itemId": self.item_id[it["id"]], "durationInFrames": frames, "volume": it["volume"]}
            if it.get("fade_in"):
                upd["fadeInSeconds"] = min(it["fade_in"], frames / fps / 2)
            if it.get("fade_out"):
                upd["fadeOutSeconds"] = min(it["fade_out"], frames / fps / 2)
            if it["role"] == "music" and self.voices:
                keys = duck_keyframes({**it, "duration": frames / fps}, self.voices, fps, cfg.audio.duck_volume)
                if keys:
                    upd["keyframes"] = {"volume": keys}
            self.set_op[it["id"]] = Op(f"sound set {it['id']}", "edit_item", {"updates": [upd]})
        return list(self.set_op.values())

    def after_round3(self, res: dict) -> str | None:
        """Why a sound the script asked for is missing (no render), else None."""
        if self.problem:
            return self.problem
        for it in self.items:
            op = self.set_op.get(it["id"])
            if op is None:
                continue
            if res[id(op)].ok:
                self.rep.sounds.append({**it, "ok": True, "error": None})
            else:
                self._remove(it, f"không đặt được độ dài/âm lượng ({res[id(op)].error})")
        return self.problem

    def _remove(self, it: dict, err: str) -> None:
        """A full-length item left on the timeline would make the video longer: take it off again."""
        rr = self.b._soft(f"sound remove {it['id']}", ["tools", "call", "remove_item", "--project",
                                                       self.b._pid, "--apply"], {"itemId": self.item_id[it["id"]]})
        if not rr.ok:
            err += f"; XOÁ LẠI CŨNG LỖI, video có thể dài hơn timeline: {rr.error}"
        self.failed(it, err)


def media_duration(path: Path) -> float | None:
    """Container duration in seconds (ffprobe), or None if it cannot be read."""
    from ..errors import UserError as _UserError
    from ..probe import probe
    try:
        return probe(path).duration
    except (_UserError, OSError, ValueError):
        return None


def render_problem(video: Path, expected: float, fps: int) -> str | None:
    """None when the rendered file is a real video of the timeline's length; else what is wrong.
    Tolerance: 3 frames or 0.25 s, whichever is larger (AAC priming and padding add a little)."""
    if not video.is_file():
        return f"không có tệp '{video}'."
    size = video.stat().st_size
    if size == 0:
        return f"tệp '{video.name}' rỗng (0 byte)."
    got = media_duration(video)
    if got is None:
        return f"không đọc được thời lượng của '{video.name}' ({size / 1e6:.1f} MB): tệp có thể hỏng."
    if abs(got - expected) > max(0.25, 3 / fps):
        return (f"'{video.name}' dài {got:.2f}s, trong khi timeline dài {expected:.2f}s: bản xuất bị "
                "cắt ngắn hoặc hỏng.")
    return None


def _with(call: list, tool: str) -> list[str]:
    return [tool if a is None else a for a in call]


def logo_transform(brand, canvas: tuple[int, int]) -> dict:
    """occ image transform for the logo, from measured occ semantics:
    - an image without transform is fitted 'contain' into the canvas, centred;
    - transform.scale multiplies that fitted size;
    - transform.x / .y move its CENTRE by % of canvas width / height from the canvas centre.
    logo_scale is the logo's width as a fraction of the frame width; aspect is kept."""
    W, H = canvas
    lw, lh = brand.logo_size
    fitted_w = lw * min(W / lw, H / lh)
    w = brand.logo_scale * W
    h = w * lh / lw
    m = brand.logo_margin * W
    cx = m + w / 2 if brand.logo_position.endswith("left") else W - m - w / 2
    cy = m + h / 2 if brand.logo_position.startswith("top") else H - m - h / 2
    return {"scale": round(w / fitted_w, 5),
            "x": round((cx - W / 2) / W * 100, 3), "y": round((cy - H / 2) / H * 100, 3),
            "opacity": brand.logo_opacity}


def _cut_indexes(clips: list[dict], fps: int) -> dict[int, int]:
    """Frame of each planned cut -> index of the clip before it."""
    out, f = {}, 0
    for k, c in enumerate(clips[:-1]):
        f += clip_frames(c, fps)
        out[f] = k
    return out
