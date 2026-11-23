"""Colour, effects, transitions and text templates the planner may choose from, described in words
the model can act on, and the variety checks run on its reply.

catalogue.json only carries ids, param ranges and short Chinese descriptions (the transitions none at
all), so the planner used to see a bare list and fell back on the same safe choice every time. The
tables below say what each item looks like and when it suits a shot. An item that is in the
catalogue but not here is still valid in a hand-edited plan; the planner is simply not offered it.

Left out on purpose (the model cannot see the footage, and these need to know where things are in
the frame or what the footage was shot as):
- the two camera-log LUTs (S-Log3, Canon Log 3): technical conversions for log footage only; on
  normal footage they crush contrast and colour;
- masks, local mosaic, magnifier, chroma/luma key: need a position or a key colour in the picture;
- ascii rain, mirror, kaleidoscope, fisheye, invert, colour wheels, levels, HSL qualify: either
  gimmicks that destroy the footage, or grading tools that need to read the pixels.
"""

from __future__ import annotations

VARIETIES = ("low", "medium", "high")
DEFAULT_VARIETY = "medium"
# what the watcher editor and config.yaml accept besides the English names
VARIETY_ALIASES = {"ít": "low", "it": "low", "vừa": "medium", "vua": "medium", "nhiều": "high",
                   "nhieu": "high", "thấp": "low", "cao": "high"}


def variety_setting(value) -> str | None:
    """'' / None -> '' (not set, DEFAULT_VARIETY applies); a known name -> its English key; else None."""
    v = " ".join(str(value or "").split()).lower()
    if not v:
        return ""
    v = VARIETY_ALIASES.get(v, v)
    return v if v in VARIETIES else None


# ---------------------------------------------------------------- LUTs

LOG_LUTS = ("builtin:slog3-s709", "builtin:canon-log3-709")

LUT_LOOKS = {
    "builtin:look-teal-orange": "teal shadows, orange highlights; blockbuster cinematic. Action, sport, "
                                "dramatic or heroic moments",
    "builtin:look-fuji-chrome": "low saturation, soft contrast, cool grey mids; calm documentary, travel, "
                                "street, understated",
    "builtin:look-fuji-portra": "creamy skin, soft pastel highlights, lifted shadows; people, portraits, "
                                "lifestyle, warm and friendly",
    "builtin:look-fuji-velvia": "vivid greens and blues, clear contrast; nature, landscape, pools, sky, "
                                "bright outdoor and fresh scenes",
    "builtin:look-ricoh-gr": "harder contrast, cool neutral grey; urban, gritty, raw, serious",
    "builtin:look-kodak-gold": "warm yellow-green nostalgia, soft contrast; memories, family, 'old photo album'",
    "builtin:look-disposable": "soft, green cast, heavy grain, vignette; disposable camera, playful, "
                               "lo-fi, youthful",
    "builtin:look-cinestill": "tungsten cyan with glowing highlights; night, neon, indoor artificial light",
    "builtin:look-mono": "high-contrast black and white with grain; serious, timeless, emphasis, strength",
    "builtin:look-warm": "warm temperature, slight fade; vintage, cosy, welcoming",
    "builtin:look-cool": "cool temperature, blue shadows; cold, clean, technical, calm, water",
    "builtin:look-sunset": "golden highlights, warm shadows; dusk, golden hour, romantic, hopeful endings",
    "builtin:look-cyber": "cyan shadows, magenta highlights; neon sci-fi, nightlife, high energy, edgy",
    "builtin:look-bleach": "low saturation, lifted blacks (bleach bypass); tough, gritty, intense, "
                           "war/sport documentary",
}


# ---------------------------------------------------------------- effects (on top of the LUT)

# id -> (group, what it does / when). group: finish (subtle, any variety but low),
# motion (energy on action shots), stylized (strong, only at high variety)
EFFECTS = {
    "builtin:fx-vignette": ("finish", "darkens the edges, pulls the eye to the centre subject"),
    "builtin:fx-film-grain": ("finish", "moving film grain; texture, nostalgia (keep amount <= 0.2)"),
    "builtin:fx-clarity": ("finish", "midtone local contrast: positive = gritty texture (muscle, metal), "
                                     "negative = softer skin"),
    "builtin:fx-highlights-shadows": ("finish", "lift shadows / pull back highlights: rescues dark or "
                                                "blown shots (shadows > 0 for dark shots)"),
    "builtin:fx-bloom": ("finish", "bright parts glow; dreamy, sunlit, neon"),
    "builtin:fx-light-leak": ("finish", "warm film light leak, gently breathing; warm openings, memories"),
    "builtin:fx-soft-blur": ("finish", "overall soft focus (amount <= 1.5); dreamy, gentle"),
    "builtin:fx-tilt-shift": ("finish", "miniature look: sharp band, blurred top/bottom; WIDE overview shots only"),
    "builtin:fx-shake": ("motion", "handheld camera shake/zoom (animated); energy on action, impact moments"),
    "builtin:fx-motion-blur": ("motion", "directional smear; speed (running, pushing, swinging)"),
    "builtin:fx-rgb-split": ("motion", "colour channel offset (amount <= 0.012); punchy, edgy accents"),
    "builtin:fx-glitch": ("stylized", "digital glitch slices (animated); tech, hype, a single shock beat"),
    "builtin:fx-crt": ("stylized", "old CRT screen: scanlines, curvature; retro, throwback"),
    "builtin:fx-sepia": ("stylized", "sepia tint; old film, history, flashback"),
    "builtin:fx-duotone": ("stylized", "two-colour poster mapping; graphic, bold title beats"),
    "builtin:fx-posterize": ("stylized", "fewer colour levels; illustration / poster look"),
    "builtin:fx-halftone": ("stylized", "print halftone dots; comic, pop-art"),
    "builtin:fx-pixelate": ("stylized", "pixel blocks; 8-bit, game-like (short beats only)"),
    "builtin:fx-edge-glow": ("stylized", "glowing outlines; neon, futuristic"),
}
EFFECT_GROUPS = {"low": (), "medium": ("finish", "motion"), "high": ("finish", "motion", "stylized")}
EFFECTS_PER_CLIP = {"low": 0, "medium": 1, "high": 2}


# ---------------------------------------------------------------- transitions

# id -> (energy, what it looks like). energy: soft | punchy | break (marks a change of section)
TRANSITIONS = {
    "builtin:tr-cross-dissolve": ("soft", "classic dissolve; calm, time passing"),
    "builtin:tr-organic-dissolve": ("soft", "dissolve through a warm glowing edge; dreamy, warm"),
    "builtin:tr-soft-wipe": ("soft", "feathered wipe with slight parallax; smooth continuation"),
    "builtin:tr-rack-focus": ("soft", "defocus out and refocus in; reveal, change of subject"),
    "builtin:tr-luma-blend": ("soft", "bright parts bleed into the next shot; light, airy"),
    "builtin:tr-page-curl": ("soft", "page turns over; storybook, next chapter (use rarely)"),
    "builtin:tr-whip-pan": ("punchy", "fast whip-pan blur; energy, moving to the next action"),
    "builtin:tr-impact-shake": ("punchy", "zoom punch with shake; hits, lifts, drops on the beat"),
    "builtin:tr-anticipation-zoom": ("punchy", "wind-up then zoom into the next shot; build-up, reveal"),
    "builtin:tr-radial-blur": ("punchy", "radial zoom blur from the centre; speed, intensity"),
    "builtin:tr-glitch-cut": ("punchy", "digital glitch switch; tech, edgy"),
    "builtin:tr-flash": ("break", "white flash; a strong moment, a reveal, a before/after"),
    "builtin:tr-dip-to-black": ("break", "dip to black; a new section, a pause, a serious turn"),
    "builtin:tr-dip-to-color": ("break", "dip through a solid orange colour; upbeat section change"),
    "builtin:tr-clean-line-wipe": ("break", "a thin white line wipes across; clean, modern section change"),
    "builtin:tr-circle-wipe": ("break", "circle opens from the centre; playful reveal"),
}
TRANSITION_SHARE = {"low": "only where the script changes section, at most one cut in four",
                    "medium": "on roughly a third to a half of the cuts, where the beat calls for it",
                    "high": "on most cuts, and never the same id on two cuts in a row"}


# ---------------------------------------------------------------- text templates for TEXT lines

# template key -> (primary text field, role). Only single-line templates: a TEXT line goes into the
# primary field, the other text fields stay empty. Multi-field ones (step list, checklist,
# before/after, price tag, CTA button row...) would show empty slots and are not offered.
TEXT_ROLES = {
    "ss-keyword-pop": ("keyword", "EMPHASIS: a short punchy word or exclamation, pops in the centre"),
    "ss-big-number": ("numberText", "NUMBER/OFFER: a line built around a number or percent (GIẢM 50%)"),
    "ss-cover-title": ("title", "INTRO/TITLE: the opening line or a section title, big and calm"),
    "ss-quote-card": ("quote", "STATEMENT: a full sentence or slogan on a centred card"),
    "ss-big-caption": ("caption", "CAPTION: an explanatory line in a bar at the bottom"),
    "ss-name-bar": ("nameText", "NAME/BRAND: a name or the brand, lower third"),
    "ss-note-sticker": ("note", "ASIDE: a small side note on a sticker, top right"),
}


def text_role(asset_id: str) -> tuple[str, str] | None:
    return TEXT_ROLES.get(asset_id.rsplit(":", 1)[-1])


# ---------------------------------------------------------------- the variety rules in the prompt

COLOUR_RULE = """COLOUR (decide this first and explain it in "grade")
- Where the colour direction comes from, in this order:
  1. the user script, if it says anything about colour or look ("màu tươi sáng", "tông lạnh",
     "phim xưa", "đen trắng", "ấm áp"...): follow it;
  2. otherwise STYLE (tone, preferred looks) and the BRAND context;
  3. otherwise the content of the shots themselves (indoor/outdoor, light, time of day, mood of the beat).
- Do NOT default to a cinematic teal-orange look: choose the LUT whose description fits the reason.
- Each clip gets its own "look" (LUT id + params). Tune the params PER CLIP to the shot: a dark or
  soft shot gets less intensity/contrast, a flat daylight shot more. Never give every clip the same
  LUT with the same params."""

COLOUR_VARIETY = {
    "low": "- Variety LOW: one LUT for the whole video (a consistent grade), params adapted per clip.",
    "medium": "- Variety MEDIUM: one main LUT, plus a second, contrasting LUT for the beats whose content or mood\n"
              "  clearly differs (e.g. outdoor vs indoor, the closing beat). Params adapted per clip.",
    "high": "- Variety HIGH: let the look follow the beats: 2-4 different LUTs across the video, each beat\n"
            "  graded for its own mood, params adapted per clip.",
}


def _luts(clip: dict, cat) -> list[dict]:
    return [e for e in clip["effects"] if cat.kind(e["id"]) == "lut"]


def same_grade_warning(clips: list[dict], cat) -> str | None:
    """Every clip carries the identical LUT with identical params: the 'one look pasted everywhere'
    edit. Like duration.monotony, from 3 clips on."""
    if len(clips) < 3:
        return None
    luts = [tuple((e["id"], tuple(e["params"])) for e in _luts(c, cat)) for c in clips]
    if len(set(luts)) != 1 or not luts[0]:
        return None
    lut_id, params = luts[0][0]
    return (f"{len(clips)} clip cùng một màu {lut_id.split(':')[-1]} với cùng tham số {list(params)}: "
            "màu đơn điệu, như dán một bộ lọc cho cả video; tham số nên thay đổi theo từng cảnh")


def variety_warnings(plan: dict, cat, variety: str, transitions_allowed: bool) -> list[str]:
    """What a plan of this variety level should show and does not."""
    out = []
    clips, cuts = plan["clips"], max(0, len(plan["clips"]) - 1)
    if variety == "high" and len(clips) >= 4:
        ids = {e["id"] for c in clips for e in _luts(c, cat)}
        if len(ids) < 2:
            out.append("style.variety = high nhưng cả video chỉ dùng một LUT")
    if variety != "low" and transitions_allowed and cuts >= 3 and not plan["transitions"]:
        out.append(f"style.variety = {variety} nhưng kế hoạch không có chuyển cảnh nào trên {cuts} điểm cắt")
    tpls = [o["template"] for o in plan.get("overlays") or []]
    if variety != "low" and len(tpls) >= 3 and len(set(tpls)) == 1:
        out.append(f"{len(tpls)} dòng chữ cùng một kiểu template {tpls[0].rsplit(':', 1)[-1]}: nhấn mạnh, "
                   "giới thiệu, kêu gọi nên dùng kiểu khác nhau")
    return out
