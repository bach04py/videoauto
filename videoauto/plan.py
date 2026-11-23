"""CLI: python -m videoauto.plan <index-folder> --out plan.json"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from .cli import guarded, setup_io

log = logging.getLogger("videoauto")
EXIT_REJECT = 5


def main(argv: list[str] | None = None, provider=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m videoauto.plan",
                                 description="Lập kế hoạch dựng (EditPlan) từ chỉ mục M1.")
    ap.add_argument("index_dir", type=Path, help="thư mục chỉ mục của M1 (vd .index)")
    ap.add_argument("--out", type=Path, default=Path("plan.json"))
    ap.add_argument("--config", type=Path, default=None, help="config.yaml (brief + đường dẫn)")
    ap.add_argument("--vision-config", type=Path, default=None, help="videoauto.toml (provider)")
    ap.add_argument("--provider", choices=["claude", "openai-compatible"], default=None)
    ap.add_argument("--footage", type=Path, default=None, help="ghi đè footage_dir")
    ap.add_argument("--script", type=Path, default=None, help="ghi đè script_file")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)
    setup_io(args.verbose or args.debug)

    def run() -> int:
        from .brief import load_project_config
        from .config import load_config
        from .planner.planner import make_plan
        from .vision import make_provider
        t0 = time.monotonic()
        pcfg = load_project_config(args.config)
        if args.footage:
            pcfg.footage_dir = args.footage.resolve()
        if args.script:
            pcfg.script_file = args.script.resolve()
        vcfg = load_config(args.vision_config)
        if args.provider:
            vcfg["vision"]["provider"] = args.provider
        plan = make_plan(pcfg, args.index_dir, provider or make_provider(vcfg["vision"]))
        save_plan(plan, args.out)
        log_plan(plan, args.out, time.monotonic() - t0)
        if plan["tier"] == "reject":
            print(f"Từ chối: {plan['reason']}", file=sys.stderr)
            return EXIT_REJECT
        return 0

    return guarded(run, args.debug)


def save_plan(plan: dict, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, out)


def log_plan(plan: dict, out: Path, seconds: float) -> None:
    total = sum(c["out"] - c["in"] for c in plan["clips"])
    for w in plan["warnings"]:
        log.warning("cảnh báo: %s", w)
    log.info("kế hoạch: tier %s, %d clip, %.1fs / mục tiêu %gs, %d chuyển cảnh, độ tin cậy %.2f",
             plan["tier"], len(plan["clips"]), total, plan["target"]["duration"],
             len(plan["transitions"]), plan["confidence"])
    if plan["clips"]:
        log.info("màu: %s", grade_summary(plan))
    log.info("model: %d lượt gọi; thời gian %.1fs; đã ghi %s", plan["model_calls"], seconds, out)


def grade_summary(plan: dict) -> str:
    """'look-velvia ×3, look-cool ×2; 2 hiệu ứng; mức vừa; theo kịch bản: <reason>'"""
    from collections import Counter
    luts = Counter(e["id"].rsplit(":", 1)[-1] for c in plan["clips"] for e in c["effects"][:1])
    fx = sum(max(0, len(c["effects"]) - 1) for c in plan["clips"])
    g = plan.get("grade") or {}
    src = {"script": "theo kịch bản", "style": "theo style/brand", "content": "theo nội dung cảnh"}.get(
        g.get("source", ""), "nguồn không rõ")
    level = {"low": "ít", "medium": "vừa", "high": "nhiều"}.get(g.get("variety", ""), "?")
    looks = ", ".join(f"{k} ×{v}" for k, v in luts.most_common()) or "không LUT"
    return f"{looks}; {fx} hiệu ứng thêm; đa dạng: {level}; {src}: {g.get('reason') or '(không có lý do)'}"


if __name__ == "__main__":
    sys.exit(main())
