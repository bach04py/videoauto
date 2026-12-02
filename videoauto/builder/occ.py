"""Run the OpenChatCut `occ` CLI as a subprocess. Nothing from OpenChatCut is imported.

Every call: `node --import tsx cli/main.ts <args> --json`, cwd = the repo (so tsx resolves),
OPENCHATCUT_DATA_DIR = the one configured data dir. Tool arguments go through a temp file
(`--args @file.json`) so JSON never has to survive Windows command-line quoting.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..brief import OccConfig
from ..errors import ToolMissing, UserError

log = logging.getLogger("videoauto")


@dataclass
class OccResult:
    label: str
    argv: list[str]
    ok: bool
    seconds: float
    data: Any = None
    error: str = ""
    tool_args: dict | None = None
    returncode: int | None = None       # None: timed out
    first_progress: float | None = None  # render: seconds until the first "rendering N%" line, i.e.
                                         # the start-up (bundle, Chrome, composition) before frames
    parts: list[dict] | None = None      # a batch (run_ops): each op's label, ok and error

    def record(self) -> dict:
        rec = {"label": self.label, "argv": self.argv, "args": self.tool_args, "ok": self.ok,
               "seconds": round(self.seconds, 2), "error": self.error or None,
               "result": _summary(self.data)}
        if self.first_progress is not None:
            rec["first_progress_seconds"] = round(self.first_progress, 2)
        if self.parts is not None:
            rec["ops"] = self.parts
        return rec

    def tool_result(self) -> dict:
        return ((self.data or {}).get("ops") or [{}])[0].get("result") or {}


def _summary(data: Any) -> Any:
    if isinstance(data, dict) and "ops" in data:
        return [op.get("result") for op in data["ops"]]
    return data


def parse_stdout(stdout: str) -> Any:
    """The JSON document occ printed with --json, or None.

    `occ render` prints progress lines ("rendering 120/450") before its JSON, so the whole
    stdout is not one JSON document: the JSON is the first line that opens a value and parses
    to the end of the output (one line or pretty-printed)."""
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.lstrip()[:1] not in ("{", "["):
            continue
        try:
            return json.loads("\n".join(lines[i:]))
        except ValueError:
            continue
    return None


@dataclass
class Occ:
    cfg: OccConfig
    history: list[OccResult] = field(default_factory=list)

    def problems(self) -> list[str]:
        """Everything that stops occ from running, all at once (empty list: ready)."""
        out = []
        if not (self.cfg.repo / "cli" / "main.ts").exists():
            out.append(f"openchatcut.repo = '{self.cfg.repo}' không phải repo OpenChatCut (thiếu cli/main.ts). "
                       "Chạy python -m videoauto.setup (tự tải đúng bản OpenChatCut cạnh videoauto) hoặc sửa openchatcut.repo "
                       "trong config.yaml.")
        elif not (self.cfg.repo / "node_modules" / "tsx").exists():
            out.append(f"Repo OpenChatCut tại '{self.cfg.repo}' chưa cài thư viện. Chạy: python -m videoauto.setup")
        if not (shutil.which(self.cfg.node) or Path(self.cfg.node).exists()):
            out.append(f"Không tìm thấy Node.js ('{self.cfg.node}'). Cài Node (bản trong .nvmrc của "
                       "OpenChatCut) hoặc đặt openchatcut.node trong config.yaml.")
        return out

    def check(self) -> None:
        found = self.problems()
        if found:
            if any(m.startswith("Không tìm thấy Node.js") for m in found) and len(found) == 1:
                raise ToolMissing(found[0])
            raise UserError(" ".join(found))
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)

    def run(self, label: str, args: list[str], tool_args: dict | list | None = None,
            timeout: int = 300, read: bool = False, env: dict[str, str] | None = None,
            json_required: bool = True, _batch: bool = False) -> OccResult:
        """read=True for read-only tools (read_timeline): they report applied=false and no
        "ok" key, which is success for a read; only an "error" in the result fails it.
        env: extra environment variables for this call only (the render's encoder choice).
        json_required=False (render): exit 0 is enough here; the caller judges the result by the
        file it wrote, never by whether stdout parsed."""
        argv = [*args, "--json"]
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="videoauto_occ_") as tmp:
            if tool_args is not None:
                f = Path(tmp) / "args.json"
                f.write_text(json.dumps(tool_args, ensure_ascii=False), encoding="utf-8")
                argv = [*args, "--ops" if _batch else "--args", f"@{f}", "--json"]
            full_env = {**os.environ, **(env or {}), "OPENCHATCUT_DATA_DIR": str(self.cfg.data_dir)}
            try:
                proc = _run_timed([self.cfg.node, "--import", "tsx", "cli/main.ts", *argv],
                                  cwd=self.cfg.repo, env=full_env, timeout=timeout)
            except subprocess.TimeoutExpired:
                res = OccResult(label, args, False, time.monotonic() - t0,
                                error=f"quá thời gian {timeout}s", tool_args=tool_args, returncode=None)
                return self._done(res)
            except OSError as e:
                raise ToolMissing(f"Không chạy được Node.js ('{self.cfg.node}'): {e.strerror}.") from None
        secs = time.monotonic() - t0
        data, err = parse_stdout(proc.stdout), ""
        ok = proc.returncode == 0 and (data is not None or not json_required)
        if ok and tool_args is not None and isinstance(data, dict) and not _batch:
            r = (data.get("ops") or [{}])[0].get("result") or {}
            if read:
                ok = "error" not in r
            else:
                ok = bool(data.get("applied", True)) and r.get("ok", True) is not False
            if not ok:
                err = json.dumps(r, ensure_ascii=False)[:400]
        if not ok and not err:
            lines = [ln for ln in (proc.stderr + "\n" + proc.stdout).splitlines()
                     if ln.strip() and not ln.startswith("rendering ")]
            err = f"exit {proc.returncode}: " + " | ".join(lines[-6:])[:600]
            if proc.returncode == 0 and data is None:
                err += " (occ thoát mã 0 nhưng không in ra JSON kết quả)"
        res = OccResult(label, args, ok, secs, data, err, tool_args, proc.returncode)
        if proc.first_progress is not None:
            res.first_progress = proc.first_progress - t0
        return self._done(res)

    def run_ops(self, label: str, pid: str, ops: list[Op], timeout: int = 600) -> list[OccResult]:
        """Several tool calls in ONE occ process (`occ edit --ops`, one edit session, one commit).
        Every occ process costs ~1.6 s of Node/tsx start-up, so a 3-minute video's ~45 clips with
        their effects and transitions cost minutes when sent one by one.

        Returns one OccResult per op, judged like a single `tools call` (an op whose result says
        ok=false failed, the others still count). When the batch as a whole fails (occ threw:
        the session is discarded, nothing was written), every op is run again on its own, so a
        failure is pinned to the op that caused it, exactly as before batching."""
        if not ops:
            return []
        if len(ops) == 1:
            return [self._single(pid, ops[0])]
        batch = self.run(f"{label} ({len(ops)} lệnh)", ["edit", "--project", pid, "--apply"],
                         [{"tool": o.tool, "args": o.args} for o in ops], timeout=timeout, _batch=True)
        execs = (batch.data or {}).get("ops") if isinstance(batch.data, dict) else None
        if not batch.ok or not isinstance(execs, list) or len(execs) != len(ops):
            log.warning("  lô '%s' không chạy được (%s); chạy lại từng lệnh", label, batch.error or "thiếu kết quả")
            return [self._single(pid, o) for o in ops]
        applied = bool(batch.data.get("applied", True)) or bool(batch.data.get("noChanges"))
        out = []
        for o, ex in zip(ops, execs):
            r = (ex or {}).get("result") or {}
            ok = ("error" not in r) if o.read else (applied and r.get("ok", True) is not False)
            res = OccResult(o.label, _call_args(pid, o), ok, 0.0, {"applied": applied, "ops": [ex]},
                            "" if ok else json.dumps(r, ensure_ascii=False)[:400], o.args, 0)
            if not ok:
                log.warning("  occ %-28s LỖI  (trong lô '%s')  %s", o.label, label, res.error)
            out.append(res)
        batch.parts = [{"label": r.label, "ok": r.ok, "error": r.error or None} for r in out]
        return out

    def _single(self, pid: str, o: Op) -> OccResult:
        return self.run(o.label, _call_args(pid, o), o.args, read=o.read)

    def _done(self, res: OccResult) -> OccResult:
        self.history.append(res)
        if res.ok:
            log.info("  occ %-28s ok    %5.1fs", res.label, res.seconds)
        else:
            log.warning("  occ %-28s LỖI  %5.1fs  %s", res.label, res.seconds, res.error)
        return res


@dataclass
class Op:
    """One tool call for Occ.run_ops."""
    label: str
    tool: str
    args: dict
    read: bool = False


def _call_args(pid: str, o: Op) -> list[str]:
    return ["tools", "call", o.tool, "--project", pid, *([] if o.read else ["--apply"])]


def run_ops(occ, label: str, pid: str, ops: list[Op]) -> list[OccResult]:
    """occ.run_ops when the runner has it (the real Occ), else one call per op (test doubles)."""
    batched = getattr(occ, "run_ops", None)
    if batched is not None:
        return batched(label, pid, ops)
    return [occ.run(o.label, _call_args(pid, o), o.args, read=o.read) for o in ops]


@dataclass
class _Proc:
    returncode: int
    stdout: str
    stderr: str
    first_progress: float | None      # time.monotonic() of the first "rendering " line on stderr


def _run_timed(cmd: list[str], cwd: Path, env: dict, timeout: float) -> _Proc:
    """subprocess.run(capture_output=True) that also notes when the first render progress line
    arrived. Both pipes are drained by threads, so neither can fill up and block occ."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    out: list[str] = []
    err: list[str] = []
    first: list[float] = []

    def drain(pipe, sink, watch):
        for line in pipe:
            if watch and not first and line.startswith("rendering "):
                first.append(time.monotonic())
            sink.append(line)

    threads = [threading.Thread(target=drain, args=(proc.stdout, out, False), daemon=True),
               threading.Thread(target=drain, args=(proc.stderr, err, True), daemon=True)]
    for t in threads:
        t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    finally:
        for t in threads:
            t.join(timeout=5)
    return _Proc(proc.returncode, "".join(out), "".join(err), first[0] if first else None)
