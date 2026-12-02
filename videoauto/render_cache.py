"""Reuse OpenChatCut's Remotion serve bundle across renders.

Every `occ render` is a new Node process, and its first step is webpacking the whole Remotion
composition (remotion/serve-bundle.mjs: "Bundling is expensive (webpack over the whole app +
@babel/standalone)"). OpenChatCut caches that bundle only inside one process, so videoauto paid
for it on every video. OpenChatCut also supports a prebuilt bundle for its desktop app:
CC_REMOTION_BUNDLE=<dir> makes getServeUrl() skip webpack and only relink the uploads folder.

videoauto builds that bundle once per OpenChatCut commit into <data_dir>/remotion-bundle/<commit>
and passes CC_REMOTION_BUNDLE to every occ render. The bundle depends only on OpenChatCut's own
source (the composition, its assets); project media is linked at render time, not bundled.
A checkout with local changes under src/, remotion/ or assets/ is never cached: the bundle
would not match the code.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from .brief import OccConfig

log = logging.getLogger("videoauto")

BUNDLE_DIR = "remotion-bundle"
MARKER = "videoauto-bundle.json"
SOURCES = ("src", "remotion", "assets", "package-lock.json")
_PREBUILD = ("import('./remotion/serve-bundle.mjs')"
             ".then((m) => m.prebuildServeBundle(process.argv[1]))"
             ".then((url) => { console.log(JSON.stringify({ serveUrl: url })); process.exit(0); })"
             ".catch((e) => { console.error(e && e.stack || String(e)); process.exit(1); });")


def _git(repo: Path, *args: str) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def bundle_key(repo: Path) -> tuple[str | None, str]:
    """(commit to key the bundle by, or None) and why not."""
    head = _git(repo, "rev-parse", "HEAD")
    if not head:
        return None, "OpenChatCut không phải git clone, không biết bản nào"
    dirty = _git(repo, "status", "--porcelain", "--", *SOURCES)
    if dirty is None:
        return None, "không đọc được git status của OpenChatCut"
    if dirty:
        return None, "OpenChatCut có thay đổi chưa commit trong src/, remotion/ hoặc assets/"
    return head[:12], ""


def bundle_env(cfg: OccConfig, timeout: int = 900) -> dict[str, str]:
    """{"CC_REMOTION_BUNDLE": dir} for occ render, building the bundle the first time; {} when it
    cannot be used (occ then bundles by itself, as before)."""
    key, why = bundle_key(cfg.repo)
    if key is None:
        log.info("đóng gói Remotion: không dùng lại (%s); occ render tự đóng gói", why)
        return {}
    root = cfg.data_dir / BUNDLE_DIR
    out = root / key
    if (out / MARKER).is_file() and (out / "index.html").is_file():
        return {"CC_REMOTION_BUNDLE": str(out)}
    log.info("đóng gói composition Remotion một lần cho OpenChatCut %s (lần render sau dùng lại)…", key)
    t0 = time.monotonic()
    env = {**os.environ, "OPENCHATCUT_DATA_DIR": str(cfg.data_dir)}
    try:
        p = subprocess.run([cfg.node, "--import", "tsx", "-e", _PREBUILD, str(out)], cwd=cfg.repo, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("đóng gói Remotion thất bại (%s); occ render tự đóng gói", e)
        return {}
    if p.returncode != 0 or not (out / "index.html").is_file():
        tail = " | ".join((p.stderr or p.stdout).strip().splitlines()[-3:])[:400]
        log.warning("đóng gói Remotion thất bại (exit %s: %s); occ render tự đóng gói", p.returncode, tail)
        shutil.rmtree(out, ignore_errors=True)
        return {}
    secs = time.monotonic() - t0
    (out / MARKER).write_text(json.dumps({"commit": key, "seconds": round(secs, 1)}), encoding="utf-8")
    log.info("đóng gói Remotion xong trong %.0f giây: %s", secs, out)
    for old in root.iterdir():                 # ~150 MB each: keep only the current commit's
        if old.is_dir() and old.name != key:
            _remove_bundle(old)
    return {"CC_REMOTION_BUNDLE": str(out)}


def _remove_bundle(path: Path) -> None:
    # media/uploads is a junction to the live uploads folder: unlink it first so the recursive
    # delete can only see the bundle's own files (as OpenChatCut's disposeServeBundle does)
    link = path / "media" / "uploads"
    try:
        if link.is_symlink() or getattr(link, "is_junction", lambda: False)():
            os.unlink(link) if link.is_symlink() else os.rmdir(link)
    except OSError:
        return                                 # never risk deleting through the link
    shutil.rmtree(path, ignore_errors=True)
