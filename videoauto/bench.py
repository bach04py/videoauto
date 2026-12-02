"""Render benchmarks on this machine: numbers, not guesses.

    python -m videoauto.bench concurrency PLAN --footage DIR [--levels 1,2,4,6,8,12]
        One full build of PLAN per OPENCHATCUT_RENDER_CONCURRENCY level: occ render time, its
        start-up part (until the first frame), total build time, peak RAM, mean CPU while rendering.

    python -m videoauto.bench model PLAN --footage DIR [--repeat 2]
        Builds PLAN once, then renders its first second and the whole timeline from that project
        and solves  render = fixed + per_second x length. Saved for this machine
        (.occ-data/render-model.json), which is what the render-time estimate uses.

Results go to bench/<machine>.json and bench/<machine>.md (committed: no need to measure again).
Needs psutil (pip install -e .[bench]). The machine should be otherwise idle.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("videoauto")

REPO = Path(__file__).resolve().parent.parent
BENCH_DIR = REPO / "bench"


# ---------------------------------------------------------------- machine

def machine() -> dict:
    import psutil
    cpu = platform.processor()
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    ram = round(psutil.virtual_memory().total / 2**30)
    return {"cpu": cpu, "cores": psutil.cpu_count(logical=False), "threads": psutil.cpu_count(),
            "ram_gb": ram, "os": f"{platform.system()} {platform.release()}"}


def machine_key(m: dict) -> str:
    cpu = re.sub(r"(?i)\b(amd|intel|\(r\)|\(tm\)|processor|with radeon graphics|cpu|@.*)", " ", m["cpu"])
    cpu = re.sub(r"[^a-z0-9]+", "-", cpu.lower()).strip("-")
    return f"{cpu}-{m['ram_gb']}gb"


# ---------------------------------------------------------------- sampling

class Sampler:
    """Every `every` seconds: system CPU %, RSS of the process tree under `root`, system RAM in use."""

    def __init__(self, root_pid: int, every: float = 0.5):
        import psutil
        self.ps, self.root, self.every = psutil, root_pid, every
        self.rows: list[tuple[float, float, float, float]] = []    # (t, cpu%, tree GB, system used GB)
        self._stop = threading.Event()
        self.base_used = psutil.virtual_memory().used / 2**30
        self._t = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.ps.cpu_percent(None)
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        self._t.join()

    def _tree_rss(self) -> float:
        try:
            root = self.ps.Process(self.root)
            procs = [root, *root.children(recursive=True)]
        except self.ps.Error:
            return 0.0
        total = 0
        for p in procs:
            try:
                total += p.memory_info().rss
            except self.ps.Error:
                pass
        return total / 2**30

    def _loop(self):
        while not self._stop.wait(self.every):
            self.rows.append((time.monotonic(), self.ps.cpu_percent(None), self._tree_rss(),
                              self.ps.virtual_memory().used / 2**30))

    def window(self, a: float, b: float) -> dict:
        rows = [r for r in self.rows if a <= r[0] <= b] or self.rows
        if not rows:
            return {"cpu_mean": None, "tree_rss_peak_gb": None, "ram_used_peak_gb": None}
        return {"cpu_mean": round(statistics.fmean(r[1] for r in rows), 1),
                "tree_rss_peak_gb": round(max(r[2] for r in rows), 2),
                "ram_used_peak_gb": round(max(r[3] for r in rows) - self.base_used, 2)}


# ---------------------------------------------------------------- one full build

def _keep_render_log(data_dir: Path):
    """Benchmarks (concurrency 1, 1-second slices) must not move the user's render estimate."""
    f = data_dir / "render-times.json"
    saved = f.read_bytes() if f.is_file() else None

    def restore():
        if saved is None:
            f.unlink(missing_ok=True)
        else:
            f.write_bytes(saved)
    return restore


def build_once(plan: Path, footage: Path, out: Path, env: dict[str, str], config: Path | None,
               code: Path = REPO) -> dict:
    """code: the videoauto checkout to build with (another worktree: before/after comparisons)."""
    cmd = [sys.executable, "-m", "videoauto.build", str(plan), "--out", str(out), "--footage", str(footage)]
    if config:
        cmd += ["--config", str(config)]
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=code, env={**os.environ, **env}, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    s = Sampler(proc.pid).start()
    output = proc.communicate()[0]
    t1 = time.monotonic()
    s.stop()
    rep_path = out.with_name(out.name + ".build.json")
    if proc.returncode != 0 or not rep_path.is_file():
        raise RuntimeError(f"build failed ({proc.returncode}):\n{output[-2000:]}")
    rep = json.loads(rep_path.read_text(encoding="utf-8"))
    cmds = rep["commands"]
    render = next(c for c in cmds if c["label"] == "render")
    rs = render["seconds"]
    ops = sum(len(c.get("ops") or [c]) for c in cmds if c is not render)
    usage = s.window(t1 - rs, t1)                 # render is the last command of a build
    return {"project_id": rep["project_id"], "total_s": round(t1 - t0, 1), "render_s": rs,
            "render_startup_s": render.get("first_progress_seconds"),
            "occ_commands": len(cmds), "occ_ops": ops, "command_s": round(sum(c["seconds"] for c in cmds if c is not render), 1),
            "commands": [[c["label"], c["seconds"]] for c in cmds if c is not render],
            "encoder": (rep.get("encoder") or {}).get("used"), **usage}


def render_once(occ, pid: str, out: Path, env: dict[str, str], to_seconds: float | None, fps: int) -> dict:
    """occ render of an existing project (optionally only its first `to_seconds`), sampled."""
    from .builder.occ import _run_timed
    args = ["render", pid, "--out", str(out), "--resolution", occ.cfg.resolution, "--fps", str(fps),
            "--bitrate", str(round(occ.cfg.video_bitrate_mbps * 1_000_000)), "--json"]
    if to_seconds:
        args += ["--to", str(round(to_seconds * fps))]
    full_env = {**os.environ, **env, "OPENCHATCUT_DATA_DIR": str(occ.cfg.data_dir)}
    out.unlink(missing_ok=True)
    holder: dict = {}

    def go():
        holder["p"] = _run_timed([occ.cfg.node, "--import", "tsx", "cli/main.ts", *args], cwd=occ.cfg.repo,
                                 env=full_env, timeout=occ.cfg.timeout)
    import psutil
    before = {p.pid for p in psutil.Process().children()}
    t0 = time.monotonic()
    th = threading.Thread(target=go)
    th.start()
    child = None
    while child is None and th.is_alive():
        new = [p for p in psutil.Process().children() if p.pid not in before]
        child = new[0].pid if new else None
        time.sleep(0.05)
    s = Sampler(child or os.getpid()).start()
    th.join()
    t1 = time.monotonic()
    s.stop()
    p = holder["p"]
    if p.returncode != 0 or not out.is_file():
        raise RuntimeError(f"occ render failed ({p.returncode}): {p.stderr[-1500:]}")
    return {"render_s": round(t1 - t0, 2),
            "render_startup_s": round(p.first_progress - t0, 2) if p.first_progress else None,
            **s.window(t0, t1)}


# ---------------------------------------------------------------- results

def save(kind: str, m: dict, payload: dict) -> Path:
    BENCH_DIR.mkdir(exist_ok=True)
    key = machine_key(m)
    f = BENCH_DIR / f"{key}.json"
    data = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {"machine": m}
    data["machine"] = m
    if kind in ("concurrency", "render_proxy") and kind in data:         # runs add up: every measurement is kept
        payload = {**payload, "rows": data[kind]["rows"] + payload["rows"]}
    data[kind] = {"date": datetime.now().isoformat(timespec="minutes"), **payload}
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f


def table(rows: list[dict]) -> str:
    head = ("| concurrency | occ render (s) | start-up (s) | frames (s) | total build (s) | "
            "peak RAM, tree RSS (GB) | peak RAM, system delta (GB) | mean CPU while rendering (%) |")
    out = [head, "|" + "---|" * 8]
    for r in rows:
        if "error" in r:
            out.append(f"| {r['concurrency']} | HỎNG: {r['error'][:160]} |||||||")
            continue
        su = r.get("render_startup_s")
        fr = round(r["render_s"] - su, 1) if su is not None else "?"
        out.append(f"| {r['concurrency']} | {r['render_s']:.1f} | {su if su is not None else '?'} | {fr} | "
                   f"{r.get('total_s', '-')} | {r['tree_rss_peak_gb']} | {r['ram_used_peak_gb']} | {r['cpu_mean']} |")
    return "\n".join(out)


# ---------------------------------------------------------------- commands

def cmd_concurrency(a) -> int:
    from .brief import load_project_config
    m = machine()
    data_dir = load_project_config(a.config).occ.data_dir
    restore = _keep_render_log(data_dir)
    rows = []
    work = Path(tempfile.mkdtemp(prefix="videoauto_bench_"))
    try:
        for lvl in a.levels:
            for rep in range(a.repeat):
                print(f"concurrency {lvl} (lần {rep + 1}/{a.repeat})…", flush=True)
                try:
                    r = build_once(a.plan, a.footage, work / f"c{lvl}-{rep}.mp4",
                                   {"OPENCHATCUT_RENDER_CONCURRENCY": str(lvl)}, a.config)
                except RuntimeError as e:          # a level that breaks the render is a result too
                    r = {"error": str(e)}
                r["concurrency"] = lvl
                r["date"] = datetime.now().isoformat(timespec="minutes")
                rows.append(r)
                print("  ", json.dumps(r), flush=True)
    finally:
        restore()
        shutil.rmtree(work, ignore_errors=True)
    f = save("concurrency", m, {"plan": str(a.plan), "rows": rows})
    print(table(json.loads(f.read_text(encoding="utf-8"))["concurrency"]["rows"]))
    print(f"đã ghi {f}")
    return 0


def cmd_model(a) -> int:
    from .brief import load_project_config
    from .builder.occ import Occ
    from .duration import save_render_model
    m = machine()
    pcfg = load_project_config(a.config)
    occ = Occ(pcfg.occ)
    plan = json.loads(a.plan.read_text(encoding="utf-8"))
    fps = plan["target"]["fps"]
    restore = _keep_render_log(pcfg.occ.data_dir)
    env = {"OPENCHATCUT_RENDER_CONCURRENCY": str(a.concurrency)} if a.concurrency else {}
    work = Path(tempfile.mkdtemp(prefix="videoauto_bench_"))
    try:
        b = build_once(a.plan, a.footage, work / "full.mp4", env, a.config)
        length = sum(round(c["out"] * fps) - round(c["in"] * fps) for c in plan["clips"]) / fps
        from .builder.builder import media_duration
        length = media_duration(work / "full.mp4") or length
        runs = []
        for rep in range(a.repeat):
            for secs in (1.0, None):
                r = render_once(occ, b["project_id"], work / f"m{rep}-{secs}.mp4", env, secs, fps)
                r["video_s"] = secs or round(length, 2)
                runs.append(r)
                print("  ", json.dumps(r), flush=True)
    finally:
        restore()
        shutil.rmtree(work, ignore_errors=True)
    short = statistics.median(r["render_s"] for r in runs if r["video_s"] == 1.0)
    full = statistics.median(r["render_s"] for r in runs if r["video_s"] != 1.0)
    per_s = (full - short) / (length - 1.0)
    fixed = short - per_s
    model = {"fixed_s": round(fixed, 1), "per_second_s": round(per_s, 2), "measured_with": f"1 s and {length:.1f} s",
             "concurrency": a.concurrency or "default"}
    print(f"render = {fixed:.1f} s + {per_s:.2f} s × độ dài video")
    save_render_model(pcfg.occ.data_dir, model, machine_key(m))
    f = save("model", m, {"plan": str(a.plan), "runs": runs, "build": b, **model})
    print(f"đã ghi {f} và {pcfg.occ.data_dir / 'render-model.json'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m videoauto.bench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("concurrency", "model"):
        p = sub.add_parser(name)
        p.add_argument("plan", type=Path)
        p.add_argument("--footage", type=Path, required=True)
        p.add_argument("--config", type=Path, default=None)
        p.add_argument("--repeat", type=int, default=1 if name == "concurrency" else 2)
    sub.choices["concurrency"].add_argument("--levels", type=lambda s: [int(x) for x in s.split(",")],
                                            default=[1, 2, 4, 6, 8, 12])
    sub.choices["model"].add_argument("--concurrency", type=int, default=None)
    a = ap.parse_args(argv)
    from .cli import setup_io
    setup_io(False)
    a.plan, a.footage = a.plan.resolve(), a.footage.resolve()
    return {"concurrency": cmd_concurrency, "model": cmd_model}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
