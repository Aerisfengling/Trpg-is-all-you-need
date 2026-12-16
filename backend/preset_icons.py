"""Curated Starter Pack of Crisp 256x256 Rounded-Square TRPG & Writing Icons for `图标库/`."""

from __future__ import annotations

from pathlib import Path
import math
from PIL import Image, ImageDraw, ImageFont

PRESET_SPECS: list[tuple[str, tuple[int, int, int], tuple[int, int, int], str, str]] = [
    ("预设_规则书典籍.png", (37, 99, 235), (29, 78, 216), "BOOK", "典"),
    ("预设_DND龙与地下城.png", (220, 38, 38), (153, 27, 27), "D20", "D&D"),
    ("预设_COC克苏鲁调查.png", (13, 148, 136), (17, 94, 89), "EYE", "CoC"),
    ("预设_无限流轮回.png", (124, 58, 237), (91, 33, 182), "INF", "∞"),
    ("预设_最终物语FU.png", (14, 165, 233), (3, 105, 161), "CRYSTAL", "FU"),
    ("预设_匕首之心Daggerheart.png", (217, 119, 6), (180, 83, 9), "DAGGER", "DH"),
    ("预设_写作学习与灵感.png", (16, 185, 129), (5, 150, 105), "QUILL", "写"),
    ("预设_世界书与舆图.png", (2, 132, 199), (30, 64, 175), "COMPASS", "界"),
    ("预设_二十面骰D20.png", (79, 70, 229), (55, 48, 163), "D20", "20"),
    ("预设_模组与剧情手稿.png", (59, 130, 246), (37, 99, 235), "SCROLL", "模"),
    ("预设_角色与NPC卡.png", (244, 63, 94), (190, 18, 60), "USER", "角"),
    ("预设_怪物与BOSS图鉴.png", (159, 18, 57), (88, 28, 135), "CROWN", "怪"),
    ("预设_命刻与伏笔时钟.png", (245, 158, 11), (180, 83, 9), "CLOCK", "刻"),
    ("预设_神明与教会势力.png", (168, 85, 247), (107, 33, 168), "STAR", "神"),
    ("预设_奇物与装备道具.png", (20, 184, 166), (15, 118, 110), "CRYSTAL", "物"),
    ("预设_跑团战报Log归档.png", (14, 116, 144), (21, 94, 117), "CHAT", "志"),
]


def _load_font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
    ):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, px)
            except Exception:
                pass
    return ImageFont.load_default()


def _draw_motif(draw: ImageDraw.ImageDraw, motif: str, size: int) -> None:
    cx, cy = size // 2, size // 2
    faint = (255, 255, 255, 52)
    accent = (255, 255, 255, 92)
    w = max(3, size // 64)

    # Decorative subtle outer emblem ring
    r_outer = int(size * 0.38)
    draw.ellipse((cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer), outline=faint, width=w)

    if motif == "D20":
        r = int(size * 0.34)
        pts = [
            (cx + int(r * math.cos(math.radians(-90 + i * 60))), cy + int(r * math.sin(math.radians(-90 + i * 60))))
            for i in range(6)
        ]
        draw.polygon(pts, outline=accent, width=w)
    elif motif == "CLOCK":
        r = int(size * 0.33)
        for i in range(12):
            ang = math.radians(i * 30)
            x1 = cx + int((r - 10) * math.cos(ang))
            y1 = cy + int((r - 10) * math.sin(ang))
            x2 = cx + int(r * math.cos(ang))
            y2 = cy + int(r * math.sin(ang))
            draw.line((x1, y1, x2, y2), fill=accent, width=w)
    elif motif in ("CRYSTAL", "DAGGER"):
        r = int(size * 0.35)
        pts = [(cx, cy - r), (cx + int(r * 0.72), cy), (cx, cy + r), (cx - int(r * 0.72), cy)]
        draw.polygon(pts, outline=accent, width=w)
    elif motif in ("STAR", "COMPASS"):
        r1, r2 = int(size * 0.36), int(size * 0.17)
        pts = []
        for i in range(8):
            rr = r1 if i % 2 == 0 else r2
            ang = math.radians(-90 + i * 45)
            pts.append((cx + int(rr * math.cos(ang)), cy + int(rr * math.sin(ang))))
        draw.polygon(pts, outline=faint, width=w)
    elif motif == "BOOK":
        pad = int(size * 0.23)
        draw.rounded_rectangle((pad, pad, size - pad, size - pad), radius=18, outline=accent, width=w)


def _render_single_preset_icon(
    c_top: tuple[int, int, int],
    c_bot: tuple[int, int, int],
    motif: str,
    badge_text: str,
    size: int = 256,
) -> Image.Image:
    im = Image.new("RGBA", (size, size), (255, 255, 255, 0))
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = grad.load()
    for y in range(size):
        t = y / max(1, size - 1)
        r = int(c_top[0] * (1 - t) + c_bot[0] * t)
        g = int(c_top[1] * (1 - t) + c_bot[1] * t)
        b = int(c_top[2] * (1 - t) + c_bot[2] * t)
        for x in range(size):
            px[x, y] = (r, g, b, 255)

    scale = 4
    big = size * scale
    mask_big = Image.new("L", (big, big), 0)
    mdraw = ImageDraw.Draw(mask_big)
    pad = int(big * 0.02)
    mdraw.rounded_rectangle((pad, pad, big - 1 - pad, big - 1 - pad), radius=int(big * 0.22), fill=255)
    mask = mask_big.resize((size, size), Image.Resampling.LANCZOS)
    im.paste(grad, (0, 0), mask)

    draw = ImageDraw.Draw(im)
    _draw_motif(draw, motif, size)

    f_size = int(size * (0.38 if len(badge_text) == 1 else (0.30 if len(badge_text) == 2 else 0.24)))
    font = _load_font(f_size)
    bbox = draw.textbbox((0, 0), badge_text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = (size - th) // 2 - bbox[1]
    # Subtle drop shadow for crisp readability
    draw.text((tx, ty + 3), badge_text, font=font, fill=(0, 0, 0, 55))
    draw.text((tx, ty), badge_text, font=font, fill=(255, 255, 255, 255))
    return im


def ensure_preset_icons(icon_lib_dir: Path, dismissed_names: set[str] | None = None) -> int:
    """Create starter TRPG & writing icons inside `图标库/` if they don't already exist or weren't dismissed."""
    icon_lib_dir.mkdir(parents=True, exist_ok=True)
    dismissed = dismissed_names or set()
    created = 0
    for fname, c_top, c_bot, motif, txt in PRESET_SPECS:
        if fname in dismissed:
            continue
        dst = icon_lib_dir / fname
        if dst.is_file():
            continue
        im = _render_single_preset_icon(c_top, c_bot, motif, txt, size=256)
        im.save(dst, format="PNG")
        created += 1
    return created
