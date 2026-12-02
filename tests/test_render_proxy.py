"""Render proxies: the used range of a clip at the frame's size, imported instead of the original."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from test_builder import build, setup  # noqa: F401  (fixture)
from videoauto import render_proxy
from videoauto.probe import probe
from videoauto.tools import which


@pytest.mark.parametrize("src,fill,crop,want", [
    ((3840, 2160), True, True, (1080, 1920)),     # 4K landscape in 9:16, fill: the shown centre only
    ((3840, 2160), True, False, (3412, 1920)),    # an effect that moves the picture: whole frame, covering
    ((3840, 2160), False, True, (1080, 606)),     # fit: the whole picture, as large as it is shown
    ((1280, 720), True, True, (404, 718)),        # smaller than the frame: cropped, never scaled up
])
def test_proxy_size(src, fill, crop, want):
    assert render_proxy._filter(*src, (1080, 1920), fill, crop)[1] == want


def test_only_sources_larger_than_the_frame_get_one():
    assert render_proxy.wanted(3840, 2160, (1080, 1920))
    assert not render_proxy.wanted(1080, 1920, (1080, 1920)) and not render_proxy.wanted(640, 360, (1080, 1920))


def _frames(path: Path, w: int, h: int):
    """Every frame decoded in order, as players and Remotion show them (no seeking)."""
    raw = subprocess.run([which("ffmpeg"), "-v", "error", "-i", str(path), "-vf", f"scale={w}:{h}", "-pix_fmt", "gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float)


def _psnr(a, b) -> float:
    mse = ((a - b) ** 2).mean()
    return float("inf") if mse == 0 else 10 * np.log10(255 ** 2 / mse)


def test_build_imports_the_proxies_and_shifts_the_source_start(setup, monkeypatch):  # noqa: F811
    tmp_path, media, plan = setup
    monkeypatch.setattr(render_proxy, "wanted", lambda w, h, canvas: True)   # the fixtures are small
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and rep.failed == 0
    labels = [r.label for r in occ.history]
    assert "import_folder" not in labels                    # the 4K originals are never imported
    imports = [r for r in occ.history if r.label.startswith("proxy import")]
    assert len(imports) == 3
    adds = next(r for r in occ.history if r.label == "clips").tool_args["adds"]
    # clip in-points 0, 1 and 8 s; each proxy starts a second earlier where the source allows it
    assert [(a["fromFrame"], a["sourceStartFrame"], a["sourceDurationInFrames"]) for a in adds] == \
        [(0, 0, 180), (180, 30, 120), (300, 30, 150)]
    third = Path(imports[2].tool_args["path"])
    assert third.parent == tmp_path / "occdata" / render_proxy.DIR
    assert abs(probe(third).duration - 7.0) < 0.15          # 8-13 s used, 7-14 s kept
    # the first frame is shown at 0: Remotion fetches frames by time, and a B-frame delay without
    # an edit list (start 0.067 s) once made every clip one frame late. Decoding in order, as
    # below, does not see that delay; this check does
    assert abs(render_proxy.video_start(third)) < 0.005
    # frame k of the proxy is frame 210 + k of the original: the cut is where the plan says
    src, prx = _frames(media / "gym.mp4", 158, 300), _frames(third, 158, 300)
    for k in (0, 30, 60, 150):
        same = _psnr(prx[k], src[210 + k])
        assert same > 35, k
        assert same > max(_psnr(prx[k], src[210 + k - 1]), _psnr(prx[k], src[210 + k + 1])) + 3, k


def test_second_build_reuses_the_proxies(setup, monkeypatch):  # noqa: F811
    tmp_path, media, plan = setup
    monkeypatch.setattr(render_proxy, "wanted", lambda w, h, canvas: True)
    build(tmp_path, media, plan)

    def no_ffmpeg(*a, **k):
        raise AssertionError("proxy made again")
    monkeypatch.setattr(render_proxy, "run", no_ffmpeg)
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and sum(r.label.startswith("proxy import") for r in occ.history) == 3


def test_proxies_off_imports_the_folder_as_before(setup, monkeypatch):  # noqa: F811
    tmp_path, media, plan = setup
    monkeypatch.setattr(render_proxy, "wanted", lambda w, h, canvas: True)
    monkeypatch.setenv("VIDEOAUTO_RENDER_PROXY", "0")
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and occ.history[1].label == "import_folder"
    assert not (tmp_path / "occdata" / render_proxy.DIR).exists()


def test_a_proxy_that_cannot_be_made_falls_back_to_the_original(setup, monkeypatch):  # noqa: F811
    tmp_path, media, plan = setup
    monkeypatch.setattr(render_proxy, "wanted", lambda w, h, canvas: True)
    real = render_proxy.ensure

    def broken_for_sunset(src, *a, **k):
        if src.name == "sunset.mp4":
            from videoauto.errors import UnreadableFile
            raise UnreadableFile("hỏng")
        return real(src, *a, **k)
    monkeypatch.setattr(render_proxy, "ensure", broken_for_sunset)
    rep, occ = build(tmp_path, media, plan)
    assert rep.error is None and rep.failed == 0
    adds = next(r for r in occ.history if r.label == "clips").tool_args["adds"]
    assert adds[1]["assetId"] == "asset-sunset.mp4" and adds[1]["sourceStartFrame"] == 30   # from the folder
    assert any("clip 2: không tạo được proxy render" in w for w in rep.warnings)
