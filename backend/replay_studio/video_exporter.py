"""=============================================================================
[Replay 剧场工坊 · 独立一站式 MP4 视频渲染导出模块] (`backend/replay_studio/video_exporter.py`)
=============================================================================
职责：
  - 全程零硬编码盘符：动态探测系统 FFmpeg (`shutil.which`) 与系统 CJK 字体；
  - 用 Pillow 1:1 复刻四层分离舞台（背景/可选场景角标、立绘位置缩放翻转、
    4 套名牌与状态栏布局、预制透明框精确安全区 CJK 换行排版）；
  - 与前端严格共用「全局阅读播速 + 单句手动时长 + 配音时长」计算公式；
  - 导出成片严格隔离至 `config/extension_data/replay_studio/exports/`，绝不污染 `workspace/`；
  - 对外仅返回脱敏文件名与进度状态，严禁暴露本机绝对路径。
"""

from __future__ import annotations

import copy
from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from backend.log_renderer import is_dice_bot_message
from backend.replay_studio.audio_mixer import (
    build_mixed_audio_track,
    normalize_insert_video_clip,
    probe_has_audio_stream,
    probe_media_duration,
    synthesize_line_tts_to_file,
)
from backend.replay_studio.logger_mod import humanize_error, log_event, sanitize_log_text
from backend.replay_studio.scene_emotion import EMOTION_CATALOG
from backend.replay_studio.storage_mod import (
    EXPORTS_DIR,
    FRAME_SAFE_AREAS,
    ensure_replay_dirs,
    resolve_media_filepath,
)
from backend.state import normalize_resolved_path

_JOBS_LOCK = threading.RLock()
_EXPORT_JOBS: dict[str, dict[str, Any]] = {}
_MAX_RETAINED_JOBS = 20
MAX_LINES_PER_EXPORT = 500

_THEME_GRADIENTS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "desert": ((94, 59, 31), (166, 108, 53)),
    "ruins": ((29, 36, 48), (55, 67, 82)),
    "tavern": ((45, 27, 18), (92, 55, 33)),
    "forest": ((16, 37, 28), (36, 79, 58)),
    "snow": ((29, 50, 71), (92, 125, 153)),
    "town": ((35, 44, 66), (68, 85, 115)),
    "castle": ((27, 24, 41), (52, 44, 79)),
    "night": ((9, 13, 26), (26, 36, 66)),
}

_BUILTIN_FRAME_STYLES: dict[str, dict[str, Any]] = {
    "classic_gold": {"bg": (14, 18, 28, 228), "border": (212, 163, 89, 255), "text": (248, 250, 252, 255)},
    "abyss_slate": {"bg": (10, 26, 34, 232), "border": (56, 189, 248, 255), "text": (224, 242, 254, 255)},
    "parchment": {"bg": (246, 236, 214, 242), "border": (139, 90, 43, 255), "text": (43, 33, 23, 255)},
    "cyber_glass": {"bg": (19, 14, 38, 220), "border": (167, 139, 250, 255), "text": (243, 232, 255, 255)},
}

_EMOTION_META_MAP = {e["id"]: e for e in EMOTION_CATALOG}
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
_RESOLVED_FONT_PATH: str | None = None
_RESOLVED_BOLD_FONT_PATH: str | None = None


def detect_ffmpeg_bin() -> str | None:
    """Dynamically locate FFmpeg: env -> builtin `tools/ffmpeg/` -> PATH -> optional imageio-ffmpeg."""
    from backend.replay_studio.ffmpeg_installer import find_ffmpeg_binary

    return find_ffmpeg_binary("ffmpeg")


def detect_ffprobe_bin() -> str | None:
    from backend.replay_studio.ffmpeg_installer import find_ffmpeg_binary

    return find_ffmpeg_binary("ffprobe")


def _discover_cjk_fonts() -> tuple[str | None, str | None]:
    global _RESOLVED_FONT_PATH, _RESOLVED_BOLD_FONT_PATH
    if _RESOLVED_FONT_PATH is not None:
        return _RESOLVED_FONT_PATH, _RESOLVED_BOLD_FONT_PATH

    candidates_regular: list[Path] = []
    candidates_bold: list[Path] = []

    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if windir:
        wf = Path(windir) / "Fonts"
        candidates_regular.extend([wf / "msyh.ttc", wf / "msyh.ttf", wf / "simhei.ttf", wf / "simsun.ttc"])
        candidates_bold.extend([wf / "msyhbd.ttc", wf / "msyhbd.ttf", wf / "simhei.ttf", wf / "msyh.ttc"])

    for base in (Path("/usr/share/fonts"), Path("/System/Library/Fonts"), Path("/Library/Fonts")):
        if base.is_dir():
            for name in ("NotoSansCJK-Regular.ttc", "PingFang.ttc", "wqy-zenhei.ttc", "DroidSansFallbackFull.ttf"):
                candidates_regular.append(base / name)
            for name in ("NotoSansCJK-Bold.ttc", "PingFang.ttc", "wqy-zenhei.ttc"):
                candidates_bold.append(base / name)

    reg = next((str(p) for p in candidates_regular if p.is_file()), "")
    bld = next((str(p) for p in candidates_bold if p.is_file()), reg)
    _RESOLVED_FONT_PATH = reg
    _RESOLVED_BOLD_FONT_PATH = bld
    return reg or None, bld or None


def _get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    reg, bld = _discover_cjk_fonts()
    path = (bld if bold else reg) or ""
    key = (path, max(10, int(size)))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    if path:
        try:
            font = ImageFont.truetype(path, key[1])
            _FONT_CACHE[key] = font
            return font
        except Exception:
            pass
    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _hex_to_rgba(hex_str: str, alpha: int = 255) -> tuple[int, int, int, int]:
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (96, 165, 250, alpha)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), alpha)
    except ValueError:
        return (96, 165, 250, alpha)


def compute_line_duration(line: dict[str, Any], project: dict[str, Any], tts_sec: float = 0.0) -> float:
    """Shared duration formula (100% synced with frontend auto-play):
    1. Manual per-line duration (>0) wins;
    2. Else if TTS audio duration > 0 -> tts_sec + 0.3s;
    3. Else max(min_duration, effective_chars / chars_per_sec).
    """
    manual = line.get("duration")
    if manual is not None and manual != "":
        try:
            val = float(manual)
            if val > 0:
                return round(max(0.3, min(60.0, val)), 2)
        except (TypeError, ValueError):
            pass

    if tts_sec and tts_sec > 0:
        return round(max(0.5, float(tts_sec) + 0.3), 2)

    pb = project.get("playback") if isinstance(project.get("playback"), dict) else {}
    try:
        cps = float(pb.get("chars_per_sec", 6.0))
    except (TypeError, ValueError):
        cps = 6.0
    cps = max(2.0, min(15.0, cps))

    try:
        min_dur = float(pb.get("min_duration", 1.5))
    except (TypeError, ValueError):
        min_dur = 1.5
    min_dur = max(0.5, min(10.0, min_dur))

    text = str(line.get("text") or "")
    effective_chars = len(re.sub(r"\s+", "", text))
    return round(max(min_dur, max(1, effective_chars) / cps), 2)


def _find_active_scene(project: dict[str, Any], line_idx: int) -> dict[str, Any]:
    scenes = project.get("scenes") or []
    active = scenes[0] if scenes else {"index": 1, "name": "温暖酒馆", "theme": "tavern", "bg_asset": ""}
    for sc in scenes:
        if int(sc.get("start_line") or 0) <= line_idx:
            active = sc
    return active


def _render_gradient_bg(w: int, h: int, theme: str) -> Image.Image:
    c1, c2 = _THEME_GRADIENTS.get(theme, _THEME_GRADIENTS["tavern"])
    strip = Image.new("RGB", (1, h))
    px = strip.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(c1[0] + (c2[0] - c1[0]) * t)
        g = int(c1[1] + (c2[1] - c1[1]) * t)
        b = int(c1[2] + (c2[2] - c1[2]) * t)
        px[0, y] = (r, g, b)
    return strip.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")


def _to_safe_rgba(im: Image.Image) -> Image.Image:
    """Apply EXIF auto-rotation, safe 16-bit grayscale downshift (prevents pure-white blowout), and convert to RGBA."""
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    if im.mode.startswith("I;16") or im.mode == "I":
        im = im.convert("I").point(lambda v: v / 256.0).convert("L")
    return im.convert("RGBA")


def _clamp_aspect_size(src_w: int, src_h: int, target_w: float, max_h: int) -> tuple[int, int]:
    """Compute target (fw, fh) preserving aspect ratio while clamping height to prevent extreme-aspect OOM bombs."""
    sw = max(1, int(src_w))
    sh = max(1, int(src_h))
    fw = max(1, int(round(target_w)))
    fh = max(1, int(round(sh * (fw / sw))))
    mh = max(16, int(max_h))
    if fh > mh:
        ratio = mh / max(1, fh)
        fh = mh
        fw = max(1, int(round(fw * ratio)))
    return fw, fh


def _fit_cover(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    img = _to_safe_rgba(img)
    iw, ih = img.size
    if iw <= 0 or ih <= 0:
        return Image.new("RGBA", (target_w, target_h), (16, 20, 31, 255))
    # Crop source to target aspect ratio FIRST so extreme-aspect images (e.g. 1x500) never explode during resize!
    src_ar = iw / ih
    dst_ar = target_w / max(1, target_h)
    if src_ar > dst_ar:
        crop_w = max(1, int(round(ih * dst_ar)))
        left = max(0, (iw - crop_w) // 2)
        cropped = img.crop((left, 0, left + crop_w, ih))
    else:
        crop_h = max(1, int(round(iw / max(1e-6, dst_ar))))
        top = max(0, (ih - crop_h) // 2)
        cropped = img.crop((0, top, iw, top + crop_h))
    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS).convert("RGBA")


def _wrap_cjk_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    lines: list[str] = []
    for raw_para in str(text or "").splitlines() or [""]:
        if not raw_para:
            lines.append("")
            continue
        cur = ""
        for ch in raw_para:
            test = cur + ch
            bbox = draw.textbbox((0, 0), test, font=font)
            tw = bbox[2] - bbox[0]
            if tw <= max_width or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines or [""]


def _draw_rounded_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    radius: int,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int] | None = None,
    width: int = 2,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def _format_stat_items(stats: dict[str, Any], third_stat_label: str = "") -> list[tuple[str, str]]:
    if not isinstance(stats, dict):
        return []
    custom_third = str(third_stat_label or "").strip().upper()
    out: list[tuple[str, str]] = []
    for k, v in stats.items():
        lbl = str(k)
        if custom_third and lbl.upper() == "SAN":
            lbl = custom_third
        out.append((lbl, str(v)))
    return out


def _draw_status_pills(
    draw: ImageDraw.ImageDraw,
    stats: dict[str, Any],
    right_x: int,
    y_center: int,
    scale_f: float,
    merged: bool,
    third_stat_label: str = "",
) -> None:
    if not stats:
        return
    font = _get_font(int(round(16 * scale_f)), bold=True)
    items = _format_stat_items(stats, third_stat_label)
    color_map = {
        "HP": ((252, 165, 165, 255), (239, 68, 68, 255)),
        "MP": ((147, 197, 253, 255), (59, 130, 246, 255)),
        "SAN": ((216, 180, 254, 255), (168, 85, 247, 255)),
        "IP": ((253, 230, 138, 255), (245, 158, 11, 255)),
    }
    pad_x = int(round(11 * scale_f))
    pad_y = int(round(5 * scale_f))
    if merged:
        seg_texts = [f"{k} {v}" for k, v in items]
        sep = "  |  "
        total_w = pad_x * 2
        sep_w = draw.textbbox((0, 0), sep, font=font)[2]
        seg_ws = [draw.textbbox((0, 0), t, font=font)[2] for t in seg_texts]
        total_w += sum(seg_ws) + sep_w * max(0, len(seg_ws) - 1)
        th = draw.textbbox((0, 0), "HP 10", font=font)[3]
        box_h = th + pad_y * 2
        x0 = right_x - total_w
        y0 = y_center - box_h // 2
        _draw_rounded_box(
            draw,
            (x0, y0, right_x, y0 + box_h),
            radius=int(round(8 * scale_f)),
            fill=(15, 20, 32, 224),
            outline=(255, 255, 255, 72),
            width=max(1, int(round(1.5 * scale_f))),
        )
        cx = x0 + pad_x
        ty = y0 + pad_y - int(round(1 * scale_f))
        for idx, (k, v) in enumerate(items):
            txt = f"{k} {v}"
            fg = color_map.get(k.upper(), ((241, 245, 249, 255), (148, 163, 184, 255)))[0]
            draw.text((cx, ty), txt, font=font, fill=fg)
            cx += seg_ws[idx]
            if idx < len(items) - 1:
                draw.text((cx, ty), sep, font=font, fill=(148, 163, 184, 180))
                cx += sep_w
    else:
        gap = int(round(8 * scale_f))
        cur_right = right_x
        th = draw.textbbox((0, 0), "HP 10", font=font)[3]
        box_h = th + pad_y * 2
        y0 = y_center - box_h // 2
        for k, v in reversed(items):
            txt = f"{k} {v}"
            tw = draw.textbbox((0, 0), txt, font=font)[2]
            bw = tw + pad_x * 2
            x0 = cur_right - bw
            fg, bd = color_map.get(k.upper(), ((241, 245, 249, 255), (255, 255, 255, 64)))
            _draw_rounded_box(
                draw,
                (x0, y0, cur_right, y0 + box_h),
                radius=int(round(7 * scale_f)),
                fill=(15, 20, 32, 224),
                outline=bd,
                width=max(1, int(round(1.5 * scale_f))),
            )
            draw.text((x0 + pad_x, y0 + pad_y - int(round(1 * scale_f))), txt, font=font, fill=fg)
            cur_right = x0 - gap


def _render_status_pills_surface(
    stats: dict[str, Any],
    scale_f: float,
    merged: bool,
    third_stat_label: str = "",
) -> Image.Image | None:
    """Render status pills onto a dynamically sized RGBA canvas so dragged bars never clip left-side stats."""
    if not stats:
        return None
    font = _get_font(int(round(16 * scale_f)), bold=True)
    items = _format_stat_items(stats, third_stat_label)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), "RGBA")
    pad_x = int(round(11 * scale_f))
    if merged:
        sep_w = probe.textbbox((0, 0), "  |  ", font=font)[2]
        total_w = pad_x * 2 + sum(probe.textbbox((0, 0), f"{k} {v}", font=font)[2] for k, v in items) + sep_w * max(0, len(items) - 1)
    else:
        gap = int(round(8 * scale_f))
        total_w = sum(probe.textbbox((0, 0), f"{k} {v}", font=font)[2] + pad_x * 2 for k, v in items) + gap * max(0, len(items) - 1)
    canvas_w = max(int(round(160 * scale_f)), total_w + int(round(28 * scale_f)))
    canvas_h = max(int(round(48 * scale_f)), int(round(64 * scale_f)))
    sb_sub = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    sbd = ImageDraw.Draw(sb_sub, "RGBA")
    _draw_status_pills(sbd, stats, canvas_w - int(round(8 * scale_f)), canvas_h // 2, scale_f, merged=merged, third_stat_label=third_stat_label)
    bbox = sb_sub.getbbox()
    return sb_sub.crop(bbox) if bbox else None


def _truncate_text_to_width(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int) -> str:
    """Truncate single-line text with `…` so its rendered width never exceeds `max_w`."""
    s = str(text or "")
    if not s or max_w <= 0:
        return ""
    if draw.textbbox((0, 0), s, font=font)[2] <= max_w:
        return s
    ell = "…"
    if draw.textbbox((0, 0), ell, font=font)[2] > max_w:
        return ""
    lo, hi = 0, len(s)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = s[:mid] + ell
        if draw.textbbox((0, 0), cand, font=font)[2] <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _has_coord(val: Any) -> bool:
    if val is None or val == "" or isinstance(val, bool):
        return False
    try:
        n = float(val)
        return n == n and n not in (float("inf"), float("-inf"))
    except (TypeError, ValueError):
        return False


def _load_gif_anim_frames(fp: Path, max_frames: int = 60) -> list[tuple[Image.Image, float]] | None:
    """Extract animated GIF frames `(rgba_frame, duration_sec)` if multi-frame; else return None."""
    try:
        with Image.open(fp) as im:
            if not getattr(im, "is_animated", False) or int(getattr(im, "n_frames", 1) or 1) <= 1:
                return None
            frames: list[tuple[Image.Image, float]] = []
            for idx_f, fr in enumerate(ImageSequence.Iterator(im)):
                if idx_f >= max_frames:
                    break
                dur_ms = float(fr.info.get("duration") or im.info.get("duration") or 100.0)
                dur_sec = max(0.04, min(2.0, dur_ms / 1000.0))
                frames.append((_to_safe_rgba(fr), dur_sec))
            return frames if len(frames) > 1 else None
    except Exception:
        return None


def _pick_anim_frame(frames: list[tuple[Image.Image, float]], t_sec: float) -> Image.Image:
    total = sum(d for _, d in frames)
    if total <= 0:
        return frames[0][0]
    pos = max(0.0, float(t_sec)) % total
    acc = 0.0
    for fr_im, dur in frames:
        acc += dur
        if pos < acc:
            return fr_im
    return frames[-1][0]


def _get_line_anim_cycle_duration(
    proj: dict[str, Any],
    line_idx: int,
    asset_cache: dict[str, Any],
) -> float:
    """Return the longest loop cycle duration (seconds) among animated GIF/WebP assets mounted on `line_idx`."""
    lines = proj.get("lines") or []
    keys: list[str] = []
    if 0 <= line_idx < len(lines):
        ln_obj = lines[line_idx]
        legacy_cg = str(ln_obj.get("cg_asset") or "").strip()
        if legacy_cg:
            keys.append(legacy_cg)
        spk_n = str(ln_obj.get("speaker") or "旁白")
        c_obj = (proj.get("characters") or {}).get(spk_n) or {}
        emo_k = str(ln_obj.get("emotion") or "normal")
        p_map = c_obj.get("portraits") or {}
        p_key = str(p_map.get(emo_k) or p_map.get("normal") or "").strip()
        if p_key:
            keys.append(p_key)
    for mk in proj.get("media_tracks") or []:
        if not isinstance(mk, dict):
            continue
        if str(mk.get("kind") or "").lower() not in ("overlay", "cg"):
            continue
        if int(mk.get("line_idx") or 0) != line_idx:
            continue
        mkey = str(mk.get("media_key") or "").strip()
        if mkey:
            keys.append(mkey)
    max_cycle = 0.0
    for k in keys:
        anim_ck = f"anim_frames:{k}"
        if anim_ck not in asset_cache:
            frames = None
            try:
                fp = resolve_media_filepath(k)
                if fp.suffix.lower() in (".gif", ".webp"):
                    frames = _load_gif_anim_frames(fp)
            except Exception:
                frames = None
            asset_cache[anim_ck] = frames
        frames = asset_cache.get(anim_ck)
        if frames:
            cyc = sum(d for _, d in frames)
            if cyc > max_cycle:
                max_cycle = cyc
    if max_cycle <= 0.0:
        return 0.0
    return max(0.25, min(6.0, max_cycle))


def _get_line_animated_gif_flag(
    proj: dict[str, Any],
    line_idx: int,
    anim_probe_cache: dict[str, bool],
) -> bool:
    """Fast check whether a line has any mounted multi-frame animated GIF/WebP (`portrait`, `overlay`, or `cg`)."""
    lines = proj.get("lines") or []
    keys: list[str] = []
    if 0 <= line_idx < len(lines):
        ln_obj = lines[line_idx]
        legacy_cg = str(ln_obj.get("cg_asset") or "").strip()
        if legacy_cg:
            keys.append(legacy_cg)
        spk_n = str(ln_obj.get("speaker") or "旁白")
        c_obj = (proj.get("characters") or {}).get(spk_n) or {}
        emo_k = str(ln_obj.get("emotion") or "normal")
        p_map = c_obj.get("portraits") or {}
        p_key = str(p_map.get(emo_k) or p_map.get("normal") or "").strip()
        if p_key:
            keys.append(p_key)
    for mk in proj.get("media_tracks") or []:
        if not isinstance(mk, dict):
            continue
        if str(mk.get("kind") or "").lower() not in ("overlay", "cg"):
            continue
        if int(mk.get("line_idx") or 0) != line_idx:
            continue
        mkey = str(mk.get("media_key") or "").strip()
        if mkey:
            keys.append(mkey)
    for k in keys:
        if k in anim_probe_cache:
            if anim_probe_cache[k]:
                return True
            continue
        is_anim = False
        try:
            fp = resolve_media_filepath(k)
            if fp.suffix.lower() in (".gif", ".webp"):
                with Image.open(fp) as im:
                    is_anim = bool(getattr(im, "is_animated", False) and int(getattr(im, "n_frames", 1) or 1) > 1)
        except Exception:
            is_anim = False
        anim_probe_cache[k] = is_anim
        if is_anim:
            return True
    return False


def render_line_frame(
    project: dict[str, Any],
    line_idx: int,
    width: int = 1280,
    height: int = 720,
    asset_cache: dict[str, Image.Image] | None = None,
    gif_time_sec: float | None = None,
) -> Image.Image:
    """Render a single 16:9 RGBA/RGB stage frame matching the live preview 1:1."""
    cache = asset_cache if asset_cache is not None else {}
    scale_f = width / 1280.0
    lines = project.get("lines") or []
    line = lines[line_idx] if 0 <= line_idx < len(lines) else {"speaker": "旁白", "text": "", "emotion": "normal"}
    sc = _find_active_scene(project, line_idx)

    # 1. Layer 1: Background
    bg_key = str(sc.get("bg_asset") or "").strip()
    canvas: Image.Image | None = None
    if bg_key:
        ck = f"bg:{width}x{height}:{bg_key}"
        if ck in cache:
            canvas = cache[ck].copy()
        else:
            try:
                fp = resolve_media_filepath(bg_key)
                with Image.open(fp) as im:
                    fitted = _fit_cover(im, width, height)
                cache[ck] = fitted
                canvas = fitted.copy()
            except Exception:
                canvas = None
    if canvas is None:
        theme = str(sc.get("theme") or "tavern")
        ck = f"grad:{width}x{height}:{theme}"
        if ck not in cache:
            cache[ck] = _render_gradient_bg(width, height, theme)
        canvas = cache[ck].copy()

    draw = ImageDraw.Draw(canvas, "RGBA")

    # Optional Corner Scene Badge (respects show_scene_badge & stage_layout.scene_badge)
    stage_layout = project.get("stage_layout") if isinstance(project.get("stage_layout"), dict) else {}

    def _layout_cfg(key: str) -> dict[str, float] | None:
        raw = stage_layout.get(key)
        if not isinstance(raw, dict):
            return None
        try:
            lx = float(raw["x"])
            ly = float(raw["y"])
            lsc = max(0.35, min(2.6, float(raw.get("scale", 1.0))))
            return {"x": max(0.0, min(100.0, lx)), "y": max(0.0, min(100.0, ly)), "scale": lsc}
        except (KeyError, TypeError, ValueError):
            return None

    def _paste_scaled_rgba(sub_im: Image.Image, cx_pct: float, cy_pct: float, sc: float) -> None:
        nonlocal draw
        if abs(sc - 1.0) > 0.01:
            nw = max(1, int(round(sub_im.width * sc)))
            nh = max(1, int(round(sub_im.height * sc)))
            sub_im = sub_im.resize((nw, nh), Image.Resampling.LANCZOS)
        px = int(round(width * cx_pct / 100.0 - sub_im.width / 2.0))
        py = int(round(height * cy_pct / 100.0 - sub_im.height / 2.0))
        canvas.alpha_composite(sub_im, (px, py))
        draw = ImageDraw.Draw(canvas, "RGBA")

    def _norm_layer(item: dict[str, Any] | None) -> str:
        val = str((item or {}).get("layer") or "front").strip().lower()
        return val if val in ("behind", "front", "top") else "front"

    # Pre-resolve ALL active CG tracks (preserve custom x/y/scale/layer!) + legacy line.cg_asset fallback
    cg_items: list[tuple[str, dict[str, Any] | None]] = []
    seen_cg_keys: set[str] = set()
    for mk in project.get("media_tracks") or []:
        if not isinstance(mk, dict) or str(mk.get("kind") or "").lower() != "cg":
            continue
        if int(mk.get("line_idx") or 0) != line_idx:
            continue
        mkey = str(mk.get("media_key") or "").strip()
        if mkey:
            cg_items.append((mkey, mk))
            seen_cg_keys.add(mkey)
    legacy_cg = str(line.get("cg_asset") or "").strip()
    if legacy_cg and legacy_cg not in seen_cg_keys:
        cg_items.insert(0, (legacy_cg, None))

    def _load_image_maybe_anim(media_key: str, *, fit_cover: bool = False) -> Image.Image | None:
        if gif_time_sec is not None:
            anim_ck = f"anim_frames:{media_key}"
            frames = cache.get(anim_ck)
            if anim_ck not in cache:
                try:
                    fp = resolve_media_filepath(media_key)
                    frames = _load_gif_anim_frames(fp) if fp.suffix.lower() in (".gif", ".webp") else None
                except Exception:
                    frames = None
                cache[anim_ck] = frames  # type: ignore[assignment]
            if frames:
                fr = _pick_anim_frame(frames, gif_time_sec)  # type: ignore[arg-type]
                return _fit_cover(fr, width, height) if fit_cover else fr
        raw_ck = f"cover:{width}x{height}:{media_key}" if fit_cover else f"raw_rgba:{media_key}"
        im_out = cache.get(raw_ck)
        if im_out is None:
            try:
                fp = resolve_media_filepath(media_key)
                with Image.open(fp) as im:
                    im_out = _fit_cover(im, width, height) if fit_cover else _to_safe_rgba(im)
                cache[raw_ck] = im_out
            except Exception:
                im_out = None
        return im_out

    def _draw_cg_and_overlays(target_layer: str) -> None:
        nonlocal draw
        max_item_h = max(16, int(round(height * 2.5)))
        for cg_key, cg_track in cg_items:
            if _norm_layer(cg_track) != target_layer:
                continue
            is_pos = bool(cg_track and (_has_coord(cg_track.get("x")) or _has_coord(cg_track.get("y")) or _has_coord(cg_track.get("scale"))))
            cg_im = _load_image_maybe_anim(cg_key, fit_cover=not is_pos)
            if cg_im is not None:
                if is_pos and cg_track is not None:
                    sc_val = max(0.25, min(2.6, float(cg_track.get("scale") if _has_coord(cg_track.get("scale")) else 1.0)))
                    fw, fh = _clamp_aspect_size(cg_im.width, cg_im.height, width * 0.60 * sc_val, max_item_h)
                    cx = float(cg_track.get("x") if _has_coord(cg_track.get("x")) else 50.0)
                    cy = float(cg_track.get("y") if _has_coord(cg_track.get("y")) else 45.0)
                    _paste_scaled_rgba(cg_im.resize((fw, fh), Image.Resampling.LANCZOS), cx, cy, 1.0)
                else:
                    canvas.alpha_composite(cg_im, (0, 0))
                    draw = ImageDraw.Draw(canvas, "RGBA")

        for mk in project.get("media_tracks") or []:
            if not isinstance(mk, dict) or str(mk.get("kind") or "").lower() != "overlay":
                continue
            if int(mk.get("line_idx") or 0) != line_idx:
                continue
            if _norm_layer(mk) != target_layer:
                continue
            ov_key = str(mk.get("media_key") or "").strip()
            if not ov_key:
                continue
            ov_raw = _load_image_maybe_anim(ov_key, fit_cover=False)
            if ov_raw is not None:
                ov_scale = max(0.2, min(2.8, float(mk.get("scale") if _has_coord(mk.get("scale")) else 1.0)))
                # Matches CSS `.rs-overlay-item { width: 24%; height: auto; }` 1:1 (zero aspect distortion, height clamped)
                ow, oh = _clamp_aspect_size(ov_raw.width, ov_raw.height, width * 0.24 * ov_scale, max_item_h)
                ox = float(mk.get("x") if _has_coord(mk.get("x")) else 50.0)
                oy = float(mk.get("y") if _has_coord(mk.get("y")) else 40.0)
                _paste_scaled_rgba(ov_raw.resize((ow, oh), Image.Resampling.LANCZOS), ox, oy, 1.0)

    def _draw_scene_badge() -> None:
        if project.get("show_scene_badge", True) is False:
            return
        raw_badge_txt = f"场景 {sc.get('index', 1)} · {sc.get('name', '开场')}"
        bfont = _get_font(int(round(17 * scale_f)), bold=True)
        max_badge_txt_w = max(80, int(round(width * 0.48)) - int(round(26 * scale_f)))
        badge_txt = _truncate_text_to_width(draw, raw_badge_txt, bfont, max_badge_txt_w)
        bb = draw.textbbox((0, 0), badge_txt, font=bfont)
        bw = (bb[2] - bb[0]) + int(round(26 * scale_f))
        bh = (bb[3] - bb[1]) + int(round(14 * scale_f))
        sb_cfg = _layout_cfg("scene_badge")
        if sb_cfg:
            sub = Image.new("RGBA", (bw + 4, bh + 4), (0, 0, 0, 0))
            sd = ImageDraw.Draw(sub, "RGBA")
            _draw_rounded_box(sd, (2, 2, 2 + bw, 2 + bh), radius=int(round(8 * scale_f)), fill=(12, 16, 26, 188), outline=(255, 255, 255, 64), width=max(1, int(round(1.5 * scale_f))))
            sd.text((2 + int(round(13 * scale_f)), 2 + int(round(6 * scale_f))), badge_txt, font=bfont, fill=(248, 250, 252, 255))
            _paste_scaled_rgba(sub, sb_cfg["x"], sb_cfg["y"], sb_cfg["scale"])
        else:
            bx, by = int(round(20 * scale_f)), int(round(18 * scale_f))
            _draw_rounded_box(
                draw,
                (bx, by, bx + bw, by + bh),
                radius=int(round(8 * scale_f)),
                fill=(12, 16, 26, 188),
                outline=(255, 255, 255, 64),
                width=max(1, int(round(1.5 * scale_f))),
            )
            draw.text((bx + int(round(13 * scale_f)), by + int(round(6 * scale_f))), badge_txt, font=bfont, fill=(248, 250, 252, 255))

    stage_style = project.get("stage_style") if isinstance(project.get("stage_style"), dict) else {}
    show_emo_badge = stage_style.get("show_emotion_badge", True) is not False
    dice_badge_mode = str(stage_style.get("dice_badge_mode") or "floating").strip().lower()
    if dice_badge_mode not in ("floating", "merged", "hidden"):
        dice_badge_mode = "floating"
    dice_obj = line.get("dice") if isinstance(line.get("dice"), dict) else None
    dice_has_content = bool(dice_obj and (dice_obj.get("label") or dice_obj.get("expr")))
    dice_style_map = {
        "crit_success": ((48, 34, 8, 232), (251, 191, 36, 255), (254, 240, 138, 255), "★ 大成功"),
        "crit_fail": ((54, 12, 18, 236), (239, 68, 68, 255), (254, 202, 202, 255), "× 大失败"),
        "success": ((12, 38, 28, 224), (34, 197, 94, 255), (187, 247, 208, 255), "◆ 检定成功"),
        "fail": ((36, 24, 38, 224), (244, 114, 182, 255), (251, 207, 232, 255), "◇ 检定失败"),
        "normal": ((15, 23, 42, 224), (96, 165, 250, 255), (191, 219, 254, 255), "● 掷骰检定"),
    }

    def _draw_dice_badge() -> None:
        if dice_badge_mode != "floating" or not dice_has_content or not dice_obj:
            return
        oc = str(dice_obj.get("outcome") or "normal")
        d_bg, d_bd, d_fg, d_tag = dice_style_map.get(oc, dice_style_map["normal"])
        tag_font = _get_font(int(round(16 * scale_f)), bold=True)
        lbl_font = _get_font(int(round(19 * scale_f)), bold=True)
        lbl_text = str(dice_obj.get("label") or f"{dice_obj.get('expr', '1D100')} {dice_obj.get('result', '')}").strip()[:32]
        tw_tag = draw.textbbox((0, 0), d_tag, font=tag_font)[2]
        tw_lbl = draw.textbbox((0, 0), lbl_text, font=lbl_font)[2]
        box_w = max(tw_tag, tw_lbl) + int(round(36 * scale_f))
        box_h = int(round(62 * scale_f))
        df_cfg = _layout_cfg("dice_fx")
        if df_cfg:
            d_sub = Image.new("RGBA", (box_w + 6, box_h + 6), (0, 0, 0, 0))
            dd = ImageDraw.Draw(d_sub, "RGBA")
            _draw_rounded_box(dd, (3, 3, 3 + box_w, 3 + box_h), radius=int(round(10 * scale_f)), fill=d_bg, outline=d_bd, width=max(2, int(round(2.4 * scale_f))))
            dd.text((3 + int(round(16 * scale_f)), 3 + int(round(8 * scale_f))), d_tag, font=tag_font, fill=d_bd)
            dd.text((3 + int(round(16 * scale_f)), 3 + int(round(31 * scale_f))), lbl_text, font=lbl_font, fill=d_fg)
            _paste_scaled_rgba(d_sub, df_cfg["x"], df_cfg["y"], df_cfg["scale"])
        else:
            dx1 = width - int(round(24 * scale_f))
            dx0 = dx1 - box_w
            dy0 = int(round(20 * scale_f))
            dy1 = dy0 + box_h
            _draw_rounded_box(draw, (dx0, dy0, dx1, dy1), radius=int(round(10 * scale_f)), fill=d_bg, outline=d_bd, width=max(2, int(round(2.4 * scale_f))))
            draw.text((dx0 + int(round(16 * scale_f)), dy0 + int(round(8 * scale_f))), d_tag, font=tag_font, fill=d_bd)
            draw.text((dx0 + int(round(16 * scale_f)), dy0 + int(round(31 * scale_f))), lbl_text, font=lbl_font, fill=d_fg)

    # Layer order 1:1 with CSS z-index: Background -> behind FX/CG -> Portrait -> front FX/CG -> UI/Dialogue -> top FX/CG -> Badges
    _draw_cg_and_overlays("behind")

    # 2. Layer 2: Portrait
    spk = str(line.get("speaker") or "旁白")
    chars = project.get("characters") or {}
    char_obj = chars.get(spk) or {"name": spk, "color": "#60a5fa", "stats": {}, "portraits": {}, "transform": {}}
    emo_id = str(line.get("emotion") or "normal")
    emo_meta = _EMOTION_META_MAP.get(emo_id) or {"id": "normal", "label": "平静", "color": "#64748b"}
    portraits = char_obj.get("portraits") or {}
    port_key = str(portraits.get(emo_id) or portraits.get("normal") or "").strip()
    if port_key:
        p_raw = _load_image_maybe_anim(port_key, fit_cover=False)
        if p_raw is not None:
            tf = char_obj.get("transform") or {}
            tx = float(tf.get("x", 50.0))
            ty = float(tf.get("y", 54.0))
            sc_val = max(0.3, min(2.4, float(tf.get("scale", 1.0))))
            flip_x = bool(tf.get("flipX", False))
            max_h = int(round(height * 0.70))
            max_w = int(round(width * 0.37))
            pw, ph = p_raw.size
            base_fit = min(max_w / max(1, pw), max_h / max(1, ph))
            final_w = max(1, int(round(pw * base_fit * sc_val)))
            final_h = max(1, int(round(ph * base_fit * sc_val)))
            p_im = p_raw.resize((final_w, final_h), Image.Resampling.LANCZOS)
            if flip_x:
                p_im = p_im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            cx = int(round(width * tx / 100.0))
            cy = int(round(height * ty / 100.0))
            canvas.alpha_composite(p_im, (cx - final_w // 2, cy - final_h // 2))
            draw = ImageDraw.Draw(canvas, "RGBA")

    # Layer 2.5/2.8: Default `front` CG & transparent FX overlays (in front of portrait, behind dialogue box)
    _draw_cg_and_overlays("front")

    # 3 & 4. Dialogue Box Geometry (resolve custom transform BEFORE anchoring default nameplate & status bar!)
    dlg_margin_x = int(round(34 * scale_f))
    dlg_bottom_gap = int(round(20 * scale_f))
    dlg_h = int(round(height * 0.25))
    dlg_w = width - dlg_margin_x * 2
    dlg_x0 = dlg_margin_x
    dlg_y0 = height - dlg_bottom_gap - dlg_h
    dlg_x1 = dlg_x0 + dlg_w
    dlg_y1 = dlg_y0 + dlg_h
    dlg_cfg = _layout_cfg("dialogue_box")
    if dlg_cfg:
        dlg_w = max(int(round(200 * scale_f)), int(round(dlg_w * dlg_cfg["scale"])))
        dlg_h = max(int(round(80 * scale_f)), int(round(dlg_h * dlg_cfg["scale"])))
        dlg_x0 = int(round(width * dlg_cfg["x"] / 100.0 - dlg_w / 2.0))
        dlg_y0 = int(round(height * dlg_cfg["y"] / 100.0 - dlg_h / 2.0))
        dlg_x1 = dlg_x0 + dlg_w
        dlg_y1 = dlg_y0 + dlg_h

    layout_preset = str(project.get("ui_layout_preset") or "split_badges")
    if layout_preset not in ("split_badges", "merged_status", "name_in_box", "merged_in_box"):
        layout_preset = "split_badges"
    show_status = project.get("show_status_bar", True) is not False
    stats = (
        line.get("stats")
        if isinstance(line.get("stats"), dict) and line.get("stats")
        else (char_obj.get("stats") if isinstance(char_obj.get("stats"), dict) else {})
    )
    char_rgba = _hex_to_rgba(char_obj.get("color") or "#60a5fa", 255)
    emo_rgba = _hex_to_rgba(emo_meta.get("color") or "#94a3b8", 255)

    # Floating Layer 3 (supports stage_layout.nameplate & stage_layout.status_bar)
    np_cfg = _layout_cfg("nameplate")
    sb_bar_cfg = _layout_cfg("status_bar")
    name_y_center = dlg_y0 - int(round(26 * scale_f))
    if layout_preset in ("split_badges", "merged_status"):
        nfont = _get_font(int(round(20 * scale_f)), bold=True)
        efont = _get_font(int(round(14 * scale_f)), bold=True)
        spk_disp = _truncate_text_to_width(draw, spk, nfont, max(80, int(round(width * 0.34))))
        ntw = draw.textbbox((0, 0), spk_disp, font=nfont)[2]
        nth = draw.textbbox((0, 0), spk_disp, font=nfont)[3]
        elbl = str(emo_meta.get("label") or "平静")
        etw = draw.textbbox((0, 0), elbl, font=efont)[2] if show_emo_badge else 0
        dot_d = int(round(11 * scale_f))
        pad_x = int(round(14 * scale_f))
        gap = int(round(9 * scale_f))
        emo_pill_w = (etw + int(round(24 * scale_f))) if show_emo_badge else 0
        merged_dice_txt = ""
        merged_dice_w = 0
        merged_dice_col = ((45, 56, 78, 220), (148, 163, 184, 120), (241, 245, 249, 255))
        if dice_badge_mode == "merged" and dice_has_content and dice_obj:
            moc = str(dice_obj.get("outcome") or "normal")
            m_bg, m_bd, m_fg, m_tag = dice_style_map.get(moc, dice_style_map["normal"])
            m_lbl = str(dice_obj.get("label") or "").strip()[:20]
            raw_md = f"{m_tag}" + (f" · {m_lbl}" if m_lbl and m_lbl != m_tag else "")
            merged_dice_txt = _truncate_text_to_width(draw, raw_md, efont, max(60, int(round(width * 0.28))))
            merged_dice_w = draw.textbbox((0, 0), merged_dice_txt, font=efont)[2] + int(round(16 * scale_f))
            merged_dice_col = (m_bg, m_bd, m_fg)
        card_w = (
            pad_x * 2 + dot_d + gap + ntw
            + ((gap + emo_pill_w) if show_emo_badge else 0)
            + ((gap + merged_dice_w) if merged_dice_txt else 0)
        )
        card_h = max(int(round(36 * scale_f)), nth + int(round(14 * scale_f)))
        if np_cfg:
            nsub = Image.new("RGBA", (card_w + 4, card_h + 4), (0, 0, 0, 0))
            nd = ImageDraw.Draw(nsub, "RGBA")
            _draw_rounded_box(nd, (2, 2, 2 + card_w, 2 + card_h), radius=int(round(9 * scale_f)), fill=(15, 20, 32, 228), outline=(255, 255, 255, 76), width=max(1, int(round(1.8 * scale_f))))
            nd.ellipse((2 + pad_x, 2 + card_h // 2 - dot_d // 2, 2 + pad_x + dot_d, 2 + card_h // 2 - dot_d // 2 + dot_d), fill=char_rgba)
            ntx = 2 + pad_x + dot_d + gap
            nd.text((ntx, 2 + (card_h - nth) // 2 - int(round(2 * scale_f))), spk_disp, font=nfont, fill=(255, 255, 255, 255))
            cur_nx = ntx + ntw
            ep_h = int(round(22 * scale_f))
            nep_y = 2 + card_h // 2 - ep_h // 2
            if show_emo_badge:
                nep_x = cur_nx + gap
                _draw_rounded_box(nd, (nep_x, nep_y, nep_x + emo_pill_w, nep_y + ep_h), radius=ep_h // 2, fill=(45, 56, 78, 220), outline=(148, 163, 184, 90), width=1)
                ed = int(round(8 * scale_f))
                nd.ellipse((nep_x + int(round(7 * scale_f)), 2 + card_h // 2 - ed // 2, nep_x + int(round(7 * scale_f)) + ed, 2 + card_h // 2 - ed // 2 + ed), fill=emo_rgba)
                nd.text((nep_x + int(round(18 * scale_f)), nep_y + int(round(2 * scale_f))), elbl, font=efont, fill=(241, 245, 249, 255))
                cur_nx = nep_x + emo_pill_w
            if merged_dice_txt:
                dx_m = cur_nx + gap
                _draw_rounded_box(nd, (dx_m, nep_y, dx_m + merged_dice_w, nep_y + ep_h), radius=ep_h // 2, fill=merged_dice_col[0], outline=merged_dice_col[1], width=1)
                nd.text((dx_m + int(round(8 * scale_f)), nep_y + int(round(2 * scale_f))), merged_dice_txt, font=efont, fill=merged_dice_col[2])
            _paste_scaled_rgba(nsub, np_cfg["x"], np_cfg["y"], np_cfg["scale"])
        else:
            cx0 = dlg_x0
            cy0 = name_y_center - card_h // 2
            _draw_rounded_box(
                draw,
                (cx0, cy0, cx0 + card_w, cy0 + card_h),
                radius=int(round(9 * scale_f)),
                fill=(15, 20, 32, 228),
                outline=(255, 255, 255, 76),
                width=max(1, int(round(1.8 * scale_f))),
            )
            dot_x = cx0 + pad_x
            dot_y = name_y_center - dot_d // 2
            draw.ellipse((dot_x, dot_y, dot_x + dot_d, dot_y + dot_d), fill=char_rgba)
            tx = dot_x + dot_d + gap
            draw.text((tx, cy0 + (card_h - nth) // 2 - int(round(2 * scale_f))), spk_disp, font=nfont, fill=(255, 255, 255, 255))
            cur_cx = tx + ntw
            ep_h = int(round(22 * scale_f))
            ep_y = name_y_center - ep_h // 2
            if show_emo_badge:
                ep_x = cur_cx + gap
                _draw_rounded_box(
                    draw,
                    (ep_x, ep_y, ep_x + emo_pill_w, ep_y + ep_h),
                    radius=ep_h // 2,
                    fill=(45, 56, 78, 220),
                    outline=(148, 163, 184, 90),
                    width=1,
                )
                ed = int(round(8 * scale_f))
                draw.ellipse((ep_x + int(round(7 * scale_f)), name_y_center - ed // 2, ep_x + int(round(7 * scale_f)) + ed, name_y_center + ed // 2), fill=emo_rgba)
                draw.text((ep_x + int(round(18 * scale_f)), ep_y + int(round(2 * scale_f))), elbl, font=efont, fill=(241, 245, 249, 255))
                cur_cx = ep_x + emo_pill_w
            if merged_dice_txt:
                dx_m = cur_cx + gap
                _draw_rounded_box(draw, (dx_m, ep_y, dx_m + merged_dice_w, ep_y + ep_h), radius=ep_h // 2, fill=merged_dice_col[0], outline=merged_dice_col[1], width=1)
                draw.text((dx_m + int(round(8 * scale_f)), ep_y + int(round(2 * scale_f))), merged_dice_txt, font=efont, fill=merged_dice_col[2])

        third_lbl = str(project.get("third_stat_label") or "")
        if show_status and stats:
            if sb_bar_cfg:
                sb_crop = _render_status_pills_surface(stats, scale_f, merged=(layout_preset == "merged_status"), third_stat_label=third_lbl)
                if sb_crop is not None:
                    _paste_scaled_rgba(sb_crop, sb_bar_cfg["x"], sb_bar_cfg["y"], sb_bar_cfg["scale"])
            else:
                _draw_status_pills(draw, stats, dlg_x1, name_y_center, scale_f, merged=(layout_preset == "merged_status"), third_stat_label=third_lbl)
    elif layout_preset == "name_in_box" and show_status and stats:
        third_lbl = str(project.get("third_stat_label") or "")
        if sb_bar_cfg:
            sb_crop = _render_status_pills_surface(stats, scale_f, merged=True, third_stat_label=third_lbl)
            if sb_crop is not None:
                _paste_scaled_rgba(sb_crop, sb_bar_cfg["x"], sb_bar_cfg["y"], sb_bar_cfg["scale"])
        else:
            _draw_status_pills(draw, stats, dlg_x1, name_y_center, scale_f, merged=True, third_stat_label=third_lbl)

    # Layer 4: Dialogue Box Background / Custom Transparent Frame
    frame_style = str(project.get("frame_style") or "classic_gold")
    safe = FRAME_SAFE_AREAS.get(frame_style) or {
        "top": 15.0, "right": 7.0, "bottom": 15.0, "left": 7.0,
        "text_mode": "dark", "text_color": "#f8fafc",
    }
    is_custom_frame = frame_style.startswith("assets/")
    if is_custom_frame:
        fck = f"frame:{dlg_w}x{dlg_h}:{frame_style}"
        f_im = cache.get(fck)
        if f_im is None:
            try:
                fp = resolve_media_filepath(frame_style)
                with Image.open(fp) as im:
                    f_im = _to_safe_rgba(im).resize((dlg_w, dlg_h), Image.Resampling.LANCZOS)
                cache[fck] = f_im
            except Exception:
                f_im = None
        if f_im is not None:
            canvas.alpha_composite(f_im, (dlg_x0, dlg_y0))
            draw = ImageDraw.Draw(canvas, "RGBA")
        else:
            is_custom_frame = False

    if not is_custom_frame:
        st_cfg = _BUILTIN_FRAME_STYLES.get(frame_style, _BUILTIN_FRAME_STYLES["classic_gold"])
        _draw_rounded_box(
            draw,
            (dlg_x0, dlg_y0, dlg_x1, dlg_y1),
            radius=int(round(11 * scale_f)),
            fill=st_cfg["bg"],
            outline=st_cfg["border"],
            width=max(2, int(round(2.2 * scale_f))),
        )

    # Compute exact safe text box with user pad offset & font scale
    try:
        pad_off = float(project.get("text_pad_offset", 0.0))
    except (TypeError, ValueError):
        pad_off = 0.0
    pad_off = max(-3.0, min(6.0, pad_off))

    try:
        font_scale = float(project.get("text_font_scale", 1.0))
    except (TypeError, ValueError):
        font_scale = 1.0
    font_scale = max(0.75, min(1.35, font_scale))

    pad_t = max(4.0, float(safe["top"]) + pad_off * 0.8) / 100.0
    pad_b = max(4.0, float(safe["bottom"]) + pad_off * 0.8) / 100.0
    pad_l = max(3.0, float(safe["left"]) + pad_off) / 100.0
    pad_r = max(3.0, float(safe["right"]) + pad_off) / 100.0

    sx0 = dlg_x0 + int(round(dlg_w * pad_l))
    sy0 = dlg_y0 + int(round(dlg_h * pad_t))
    sx1 = dlg_x1 - int(round(dlg_w * pad_r))
    sy1 = dlg_y1 - int(round(dlg_h * pad_b))
    safe_w = max(80, sx1 - sx0)
    safe_h = max(40, sy1 - sy0)

    is_light = safe.get("text_mode") == "light"
    text_rgba = _hex_to_rgba(safe.get("text_color") or ("#2b2117" if is_light else "#f8fafc"), 255)
    cur_y = sy0

    # Inline header inside dialogue box for `name_in_box` & `merged_in_box`
    if layout_preset in ("name_in_box", "merged_in_box"):
        hdr_font = _get_font(int(round(19 * scale_f * min(1.15, font_scale))), bold=True)
        sub_font = _get_font(int(round(14 * scale_f)), bold=True)
        dot_d = int(round(10 * scale_f))
        draw.ellipse((sx0, cur_y + int(round(5 * scale_f)), sx0 + dot_d, cur_y + int(round(5 * scale_f)) + dot_d), fill=char_rgba)
        nx = sx0 + dot_d + int(round(8 * scale_f))
        max_spk_inline_w = max(50, int(round(safe_w * (0.45 if (show_emo_badge or (dice_badge_mode == "merged" and dice_has_content) or (layout_preset == "merged_in_box" and show_status and stats)) else 0.92))))
        spk_inline = _truncate_text_to_width(draw, spk, hdr_font, max_spk_inline_w)
        draw.text((nx, cur_y), spk_inline, font=hdr_font, fill=text_rgba)
        cur_ix = nx + draw.textbbox((0, 0), spk_inline, font=hdr_font)[2]
        if show_emo_badge:
            elbl = f"[{emo_meta.get('label', '平静')}]"
            avail_e = max(0, sx1 - (cur_ix + int(round(8 * scale_f))))
            elbl = _truncate_text_to_width(draw, elbl, sub_font, avail_e)
            if elbl:
                draw.text((cur_ix + int(round(8 * scale_f)), cur_y + int(round(3 * scale_f))), elbl, font=sub_font, fill=emo_rgba)
                cur_ix += int(round(8 * scale_f)) + draw.textbbox((0, 0), elbl, font=sub_font)[2]
        if dice_badge_mode == "merged" and dice_has_content and dice_obj:
            moc = str(dice_obj.get("outcome") or "normal")
            _m_bg, m_bd, _m_fg, m_tag = dice_style_map.get(moc, dice_style_map["normal"])
            m_lbl = str(dice_obj.get("label") or "").strip()[:18]
            raw_m = f"[{m_tag}" + (f" · {m_lbl}" if m_lbl and m_lbl != m_tag else "") + "]"
            avail_m = max(0, sx1 - (cur_ix + int(round(8 * scale_f))))
            m_str = _truncate_text_to_width(draw, raw_m, sub_font, avail_m)
            if m_str:
                draw.text((cur_ix + int(round(8 * scale_f)), cur_y + int(round(3 * scale_f))), m_str, font=sub_font, fill=m_bd)
                cur_ix += int(round(8 * scale_f)) + draw.textbbox((0, 0), m_str, font=sub_font)[2]

        if layout_preset == "merged_in_box" and show_status and stats:
            disp_items = _format_stat_items(stats, str(project.get("third_stat_label") or ""))
            stat_str = "  ·  ".join(f"{k} {v}" for k, v in disp_items)
            stat_x_min = cur_ix + int(round(12 * scale_f))
            avail_stat_w = max(0, sx1 - stat_x_min)
            if avail_stat_w > int(round(24 * scale_f)):
                stw = draw.textbbox((0, 0), stat_str, font=sub_font)[2]
                if stw > avail_stat_w:
                    while stat_str and draw.textbbox((0, 0), stat_str + "…", font=sub_font)[2] > avail_stat_w:
                        stat_str = stat_str[:-1]
                    stat_str = (stat_str.rstrip(" ·") + "…") if stat_str else ""
                    stw = draw.textbbox((0, 0), stat_str, font=sub_font)[2] if stat_str else 0
                if stat_str:
                    stat_fill = (71, 85, 105, 255) if is_light else (203, 213, 225, 255)
                    draw.text((max(stat_x_min, sx1 - stw), cur_y + int(round(3 * scale_f))), stat_str, font=sub_font, fill=stat_fill)

        hdr_h = draw.textbbox((0, 0), spk, font=hdr_font)[3]
        cur_y += hdr_h + int(round(6 * scale_f))
        div_col = (120, 90, 60, 72) if is_light else (255, 255, 255, 56)
        draw.line((sx0, cur_y, sx1, cur_y), fill=div_col, width=1)
        cur_y += int(round(6 * scale_f))

    # Auto-fit dialogue body inside remaining safe box (never overflows ornate border!)
    avail_h = max(24, sy1 - cur_y)
    body_text = str(line.get("text") or "")
    base_px = int(round(22 * scale_f * font_scale))
    chosen_font = _get_font(base_px, bold=False)
    wrapped: list[str] = []
    line_step = int(round(base_px * 1.42))

    for try_px in range(base_px, max(12, int(round(13 * scale_f))) - 1, -2):
        f_try = _get_font(try_px, bold=False)
        w_lines = _wrap_cjk_text(draw, body_text, f_try, safe_w)
        step = int(round(try_px * 1.38))
        if len(w_lines) * step <= avail_h + int(round(4 * scale_f)):
            chosen_font = f_try
            wrapped = w_lines
            line_step = step
            break
    else:
        chosen_font = _get_font(max(12, int(round(13 * scale_f))), bold=False)
        wrapped = _wrap_cjk_text(draw, body_text, chosen_font, safe_w)
        line_step = int(round(max(12, int(round(13 * scale_f))) * 1.32))

    max_visible = max(1, avail_h // max(1, line_step))
    if len(wrapped) > max_visible:
        wrapped = wrapped[:max_visible]
        if wrapped[-1]:
            wrapped[-1] = wrapped[-1][:-1] + "…"

    for ln_str in wrapped:
        if not is_light and is_custom_frame:
            draw.text((sx0 + 1, cur_y + 1), ln_str, font=chosen_font, fill=(0, 0, 0, 175))
        draw.text((sx0, cur_y), ln_str, font=chosen_font, fill=text_rgba)
        cur_y += line_step

    # Topmost overlays/CG (`layer == "top"`) above dialogue box, then dice & scene corner badges for readability
    _draw_cg_and_overlays("top")
    _draw_dice_badge()
    _draw_scene_badge()

    return canvas.convert("RGB")


def list_exported_videos() -> list[dict[str, Any]]:
    """List exported MP4 & NLE ZIP packages in isolated `exports/` (sanitized metadata only, zero absolute paths)."""
    ensure_replay_dirs()
    out: list[dict[str, Any]] = []
    files = [fp for fp in EXPORTS_DIR.iterdir() if fp.is_file() and fp.suffix.lower() in {".mp4", ".zip"}]
    for fp in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
        st = fp.stat()
        ext = fp.suffix.lower().lstrip(".")
        out.append(
            {
                "filename": fp.name,
                "kind": ext,
                "size_bytes": st.st_size,
                "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        if len(out) >= 30:
            break
    return out


def resolve_export_filepath(filename: str) -> Path:
    name = str(filename or "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9\u4e00-\u9fff_.-]{1,120}\.(mp4|zip)", name, re.IGNORECASE):
        raise ValueError("非法的导出文件名")
    ensure_replay_dirs()
    base = normalize_resolved_path(EXPORTS_DIR)
    cand = normalize_resolved_path(EXPORTS_DIR / name)
    if not cand.is_relative_to(base) or not cand.is_file():
        raise FileNotFoundError("找不到指定的导出文件")
    return cand


def _update_job(job_id: str, **kwargs: Any) -> None:
    with _JOBS_LOCK:
        job = _EXPORT_JOBS.get(job_id)
        if job is not None:
            job.update(kwargs)


def get_export_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _EXPORT_JOBS.get(str(job_id or "").strip())
        return dict(job) if job else None


def _should_skip_line_tts(proj: dict[str, Any], ln: dict[str, Any]) -> bool:
    """Skip TTS for empty-text image-only lines and (when `mute_dice_tts` is True) dice-bot lines while keeping SFX."""
    if not str(ln.get("text") or "").strip():
        return True
    tts_st = proj.get("tts_settings") if isinstance(proj.get("tts_settings"), dict) else {}
    if tts_st.get("mute_dice_tts", True) is False:
        return False
    return bool(ln.get("is_dice")) or is_dice_bot_message(ln, str(ln.get("speaker") or ""))


def _slice_project_for_export(
    project: dict[str, Any],
    start_line: int | None = None,
    end_line: int | None = None,
) -> dict[str, Any]:
    """Deep-copy project and slice to a safe line range (1-based inclusive, capped at MAX_LINES_PER_EXPORT)."""
    proj = copy.deepcopy(project)
    all_lines = proj.get("lines") or []
    total = len(all_lines)
    if total == 0:
        raise ValueError("当前剧场工程没有台词，无法导出视频")

    s_idx = max(0, int(start_line) - 1) if start_line is not None and str(start_line).strip() != "" else 0
    e_idx = min(total, int(end_line)) if end_line is not None and str(end_line).strip() != "" else total
    if s_idx >= total or e_idx <= s_idx:
        raise ValueError(f"起止句范围无效（当前工程共 {total} 句，请确认起始句不大于结束句）")

    count = e_idx - s_idx
    if count > MAX_LINES_PER_EXPORT:
        raise ValueError(
            f"单次导出上限为 {MAX_LINES_PER_EXPORT} 句（当前选中 {count} 句），请在导出面板设置起止句范围分段导出，以防占用过多临时磁盘空间。"
        )

    if s_idx > 0 or e_idx < total:
        # Preserve the active scene at s_idx as the initial scene at relative line 0
        init_scene = copy.deepcopy(_find_active_scene(proj, s_idx))
        init_scene["start_line"] = 0
        new_scenes = [init_scene]
        for sc in proj.get("scenes") or []:
            st_ln = int(sc.get("start_line") or 0)
            if s_idx < st_ln < e_idx:
                sc_copy = copy.deepcopy(sc)
                sc_copy["start_line"] = st_ln - s_idx
                new_scenes.append(sc_copy)
        proj["scenes"] = new_scenes
        proj["lines"] = all_lines[s_idx:e_idx]
        # Rebase media_tracks indices onto sliced window
        new_tracks: list[dict[str, Any]] = []
        for mk in proj.get("media_tracks") or []:
            if not isinstance(mk, dict):
                continue
            li = int(mk.get("line_idx") or 0)
            if mk.get("kind") == "bgm":
                ei = int(mk.get("end_line") if mk.get("end_line") is not None else total - 1)
                if ei < s_idx or li >= e_idx:
                    continue
                mk_c = copy.deepcopy(mk)
                mk_c["line_idx"] = max(0, li - s_idx)
                mk_c["end_line"] = min(count - 1, ei - s_idx)
                new_tracks.append(mk_c)
            elif s_idx <= li < e_idx:
                mk_c = copy.deepcopy(mk)
                mk_c["line_idx"] = li - s_idx
                new_tracks.append(mk_c)
        proj["media_tracks"] = new_tracks
    return proj


def _safe_nonneg_float(raw: Any) -> float | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        v = float(raw)
        if not (v == v) or v == float("inf") or v == float("-inf"):
            return None
        return max(0.0, v)
    except (TypeError, ValueError):
        return None


def _collect_audio_and_video_plan(
    proj: dict[str, Any],
    line_timings: list[tuple[float, float]],
    total_duration: float,
    include_sfx: bool,
    include_bgm: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """Build SFX event list, BGM segment list, and video-insert cue map (line_idx -> clips)."""
    sfx_events: list[dict[str, Any]] = []
    bgm_segments: list[dict[str, Any]] = []
    video_inserts: dict[int, list[dict[str, Any]]] = {}
    lines = proj.get("lines") or []
    scenes = proj.get("scenes") or []

    if include_sfx:
        for idx, ln in enumerate(lines):
            sfx_key = str(ln.get("sfx") or "").strip()
            if sfx_key and sfx_key != "none":
                try:
                    fp = resolve_media_filepath(sfx_key)
                    sfx_events.append({"path": fp, "start_sec": line_timings[idx][0], "volume": 0.9})
                except Exception:
                    pass

    if include_bgm:
        # 1) Scene-bound BGM
        for si, sc in enumerate(scenes):
            bgm_key = str(sc.get("bgm_asset") or "").strip()
            if not bgm_key:
                continue
            s_ln = max(0, min(len(lines) - 1, int(sc.get("start_line") or 0)))
            default_e_ln = (int(scenes[si + 1].get("start_line") or len(lines)) - 1) if si + 1 < len(scenes) else (len(lines) - 1)
            raw_end = sc.get("bgm_end_line")
            try:
                e_ln = int(raw_end) if (raw_end is not None and str(raw_end).strip() != "") else default_e_ln
            except (TypeError, ValueError):
                e_ln = default_e_ln
            e_ln = max(s_ln, min(len(lines) - 1, e_ln))
            try:
                fp = resolve_media_filepath(bgm_key)
                clip_start = _safe_nonneg_float(sc.get("bgm_clip_start_sec")) or 0.0
                clip_dur = _safe_nonneg_float(sc.get("bgm_clip_duration_sec"))
                bgm_segments.append(
                    {
                        "path": fp,
                        "start_sec": line_timings[s_ln][0],
                        "end_sec": line_timings[e_ln][1],
                        "volume": float(sc.get("bgm_volume", 0.25)),
                        "fade_sec": float(sc.get("bgm_fade", 1.2)),
                        "clip_start_sec": clip_start,
                        "clip_duration_sec": clip_dur,
                        "loop": sc.get("bgm_loop", True) is not False,
                        "auto_stop": sc.get("bgm_auto_stop", True) is not False,
                    }
                )
            except Exception:
                pass

    for mk in proj.get("media_tracks") or []:
        if not isinstance(mk, dict):
            continue
        kind = str(mk.get("kind") or "").lower()
        mkey = str(mk.get("media_key") or "").strip()
        if not mkey:
            continue
        li = max(0, min(len(lines) - 1, int(mk.get("line_idx") or 0)))
        try:
            fp = resolve_media_filepath(mkey)
        except Exception:
            continue
        if kind == "sfx" and include_sfx:
            sfx_events.append({"path": fp, "start_sec": line_timings[li][0], "volume": float(mk.get("volume", 0.9))})
        elif kind == "bgm" and include_bgm:
            raw_end = mk.get("end_line")
            try:
                ei = int(raw_end) if (raw_end is not None and str(raw_end).strip() != "") else (len(lines) - 1)
            except (TypeError, ValueError):
                ei = len(lines) - 1
            ei = max(li, min(len(lines) - 1, ei))
            clip_start = _safe_nonneg_float(mk.get("clip_start_sec")) or 0.0
            clip_dur = _safe_nonneg_float(mk.get("clip_duration_sec"))
            bgm_segments.append(
                {
                    "path": fp,
                    "start_sec": line_timings[li][0],
                    "end_sec": line_timings[ei][1],
                    "volume": float(mk.get("volume", 0.25)),
                    "fade_sec": float(mk.get("fade_sec", 1.2)),
                    "clip_start_sec": clip_start,
                    "clip_duration_sec": clip_dur,
                    "loop": mk.get("loop_bgm", True) is not False,
                    "auto_stop": mk.get("auto_stop", True) is not False,
                }
            )
        elif kind == "video":
            video_inserts.setdefault(li, []).append({"path": fp, "position": str(mk.get("position") or "before")})

    return sfx_events, bgm_segments, video_inserts


def _format_chapter_time(sec: float) -> str:
    total = max(0, int(sec or 0))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def build_bilibili_chapters(proj: dict[str, Any], line_timings: list[tuple[float, float]]) -> str:
    """Build exact Bilibili chapter timestamps from backend real line_timings (TTS + insert offsets included)."""
    lines = proj.get("lines") or []
    if not lines or not line_timings:
        return ""
    raw_scenes = proj.get("scenes") or []
    parsed_scenes = []
    for i, sc in enumerate(raw_scenes):
        if not isinstance(sc, dict):
            continue
        sl = max(0, min(len(line_timings) - 1, int(sc.get("start_line") or 0)))
        nm = re.sub(r"[\r\n]+", " ", str(sc.get("name") or f"场景 {sc.get('index') or i + 1}")).strip()
        parsed_scenes.append((sl, i, nm))
    parsed_scenes.sort(key=lambda x: (x[0], x[1]))

    entries: list[tuple[float, str]] = []
    if not parsed_scenes:
        title_clean = re.sub(r"[\r\n]+", " ", str(proj.get("title") or "开场")).strip() or "开场"
        entries.append((0.0, title_clean))
    else:
        first_sl = parsed_scenes[0][0]
        if first_sl > 0 or line_timings[first_sl][0] >= 1.0:
            entries.append((0.0, "开场"))
        for sl, _ord, nm in parsed_scenes:
            sec = float(line_timings[sl][0])
            ts = _format_chapter_time(sec)
            if entries and _format_chapter_time(entries[-1][0]) == ts:
                entries[-1] = (entries[-1][0], nm or entries[-1][1])
            else:
                entries.append((sec, nm or f"场景 {len(entries) + 1}"))
    return "\n".join(f"{_format_chapter_time(sec)} {nm}" for sec, nm in entries)


def _generate_silent_wav(out_wav: Path, duration_sec: float, ffmpeg_bin: str, creationflags: int) -> Path:
    dur = max(0.1, float(duration_sec))
    cmd = [
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", f"{dur:.3f}", "-c:a", "pcm_s16le", str(out_wav),
    ]
    subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=creationflags, timeout=60)
    return out_wav


_WIN_RESERVED_EXPORT_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def export_project_to_mp4_sync(
    project: dict[str, Any],
    resolution: str = "720p",
    fps: int = 24,
    start_line: int | None = None,
    end_line: int | None = None,
    include_sfx: bool = True,
    include_bgm: bool = True,
    include_tts: bool = False,
    include_video_inserts: bool = True,
    silent_fast: bool = False,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Synchronous MP4 renderer with full multi-track audio mixing (TTS + SFX + BGM) & mid-line video stitching."""
    ffmpeg_bin = detect_ffmpeg_bin()
    if not ffmpeg_bin:
        raise RuntimeError("未检测到本机 FFmpeg，无法合成 MP4 视频。请先安装 FFmpeg 并加入系统 PATH。")

    proj = _slice_project_for_export(project, start_line=start_line, end_line=end_line)
    lines = proj.get("lines") or []
    chars = proj.get("characters") or {}

    if silent_fast:
        include_sfx = False
        include_bgm = False
        include_tts = False

    res_tag = "1080p" if str(resolution).lower() == "1080p" else "720p"
    width, height = (1920, 1080) if res_tag == "1080p" else (1280, 720)
    fps = max(15, min(60, int(fps or 24)))
    ensure_replay_dirs()

    safe_title = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "_", str(proj.get("title") or "replay"))[:36] or "replay"
    if safe_title.split(".", 1)[0].upper() in _WIN_RESERVED_EXPORT_NAMES:
        safe_title = f"exp_{safe_title}"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_name = f"{safe_title}_{res_tag}_{stamp}.mp4"
    out_path = EXPORTS_DIR / out_name
    exports_root = normalize_resolved_path(EXPORTS_DIR)
    if not normalize_resolved_path(out_path).is_relative_to(exports_root):
        raise ValueError("安全拦截：导出文件路径越界")

    asset_cache: dict[str, Any] = {}
    anim_probe_cache: dict[str, bool] = {}
    total_lines = len(lines)
    total_duration = 0.0
    line_timings: list[tuple[float, float]] = []
    line_durs: list[float] = []
    line_frames: list[list[tuple[str, float]]] = []
    line_tts_files: list[Path | None] = []
    tts_events: list[dict[str, Any]] = []
    spoken_candidates = 0
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    with tempfile.TemporaryDirectory(prefix="rs_mp4_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        concat_lines: list[str] = []
        last_frame_name = ""

        for idx, ln in enumerate(lines):
            tts_sec = 0.0
            tts_file: Path | None = None
            skip_dice_tts = _should_skip_line_tts(proj, ln)
            if include_tts and not skip_dice_tts:
                if str(ln.get("text") or "").strip():
                    spoken_candidates += 1
                spk = str(ln.get("speaker") or "")
                cobj = chars.get(spk) or {}
                tts_file = synthesize_line_tts_to_file(
                    text=str(ln.get("text") or ""),
                    voice=str(cobj.get("voice") or ""),
                    rate=int(cobj.get("rate") or 0),
                    out_path=tmp_root / f"tts_{idx:05d}.mp3",
                )
                if tts_file is not None:
                    tts_sec = probe_media_duration(tts_file)

            dur = compute_line_duration(ln, proj, tts_sec=tts_sec)
            has_manual_dur = ln.get("duration") is not None and str(ln.get("duration")).strip() != ""
            if not has_manual_dur:
                if not str(ln.get("text") or "").strip():
                    dur = max(2.5, dur)
                elif skip_dice_tts:
                    dur = max(2.2, dur)
            t_start = total_duration
            total_duration += dur
            line_durs.append(dur)
            line_timings.append((t_start, total_duration))
            line_tts_files.append(tts_file)
            if tts_file is not None:
                tts_events.append({"path": tts_file, "start_sec": t_start, "volume": 1.0})

            cur_frames: list[tuple[str, float]] = []
            if _get_line_animated_gif_flag(proj, idx, anim_probe_cache):
                anim_fps = max(12, min(int(fps or 24), 15))
                loop_dur = _get_line_anim_cycle_duration(proj, idx, asset_cache)
                if loop_dur > 0.0 and dur > loop_dur + 0.05:
                    cycle_dur = min(dur, loop_dur)
                    n_cycle = max(2, min(90, int(round(cycle_dur * anim_fps))))
                    step_dur = cycle_dur / n_cycle
                    cycle_names: list[str] = []
                    for sub_i in range(n_cycle):
                        t_rel = sub_i * step_dur
                        img = render_line_frame(
                            proj, idx, width=width, height=height, asset_cache=asset_cache, gif_time_sec=t_rel
                        )
                        frame_name = f"f_{idx:05d}_{sub_i:03d}.png"
                        img.save(tmp_root / frame_name, format="PNG", compress_level=1)
                        cycle_names.append(frame_name)
                    acc_t = 0.0
                    c_pos = 0
                    while acc_t < dur - 1e-4:
                        rem = dur - acc_t
                        seg_d = step_dur if rem > step_dur + 1e-4 else rem
                        if seg_d <= 1e-4:
                            break
                        fn = cycle_names[c_pos % len(cycle_names)]
                        cur_frames.append((fn, seg_d))
                        concat_lines.append(f"file '{fn}'")
                        concat_lines.append(f"duration {seg_d:.4f}")
                        last_frame_name = fn
                        acc_t += seg_d
                        c_pos += 1
                else:
                    n_steps = max(2, min(90, int(round(dur * anim_fps))))
                    step_dur = dur / n_steps
                    for sub_i in range(n_steps):
                        t_rel = sub_i * step_dur
                        img = render_line_frame(
                            proj, idx, width=width, height=height, asset_cache=asset_cache, gif_time_sec=t_rel
                        )
                        frame_name = f"f_{idx:05d}_{sub_i:03d}.png"
                        img.save(tmp_root / frame_name, format="PNG", compress_level=1)
                        cur_frames.append((frame_name, step_dur))
                        concat_lines.append(f"file '{frame_name}'")
                        concat_lines.append(f"duration {step_dur:.4f}")
                        last_frame_name = frame_name
            else:
                img = render_line_frame(proj, idx, width=width, height=height, asset_cache=asset_cache)
                frame_name = f"f_{idx:05d}.png"
                frame_path = tmp_root / frame_name
                img.save(frame_path, format="PNG", compress_level=1)
                cur_frames.append((frame_name, dur))
                concat_lines.append(f"file '{frame_name}'")
                concat_lines.append(f"duration {dur:.3f}")
                last_frame_name = frame_name
            line_frames.append(cur_frames)
            if progress_cb:
                pct = int(round((idx + 1) / max(1, total_lines) * 68))
                progress_cb(pct, f"正在渲染第 {idx + 1} / {total_lines} 句画面…")

        if last_frame_name:
            concat_lines.append(f"file '{last_frame_name}'")

        sfx_events, bgm_segments, video_inserts = _collect_audio_and_video_plan(
            proj, line_timings, total_duration, include_sfx=include_sfx, include_bgm=include_bgm
        )
        all_audio_events = tts_events + sfx_events
        any_insert_audio = (
            include_video_inserts
            and bool(video_inserts)
            and any(probe_has_audio_stream(it["path"]) for items in video_inserts.values() for it in items)
        )
        has_audio = (not silent_fast) and (bool(all_audio_events or bgm_segments) or any_insert_audio)
        final_timings = list(line_timings)
        final_duration = total_duration

        if include_video_inserts and video_inserts:
            if progress_cb:
                progress_cb(76, "正在按真实时间切点分段封装与拼接插播视频…")
            # Build ordered ops coalescing consecutive theater lines into segments
            ops: list[dict[str, Any]] = []
            cur_seg_lines: list[int] = []
            def _flush_seg() -> None:
                if cur_seg_lines:
                    ops.append({"kind": "segment", "line_indices": list(cur_seg_lines)})
                    cur_seg_lines.clear()

            clip_seq = 0
            for li in range(total_lines):
                items_here = video_inserts.get(li) or []
                for item in items_here:
                    if item.get("position") == "before":
                        _flush_seg()
                        clip_seq += 1
                        ops.append({"kind": "insert", "seq": clip_seq, "path": item["path"]})
                cur_seg_lines.append(li)
                for item in items_here:
                    if item.get("position") != "before":
                        _flush_seg()
                        clip_seq += 1
                        ops.append({"kind": "insert", "seq": clip_seq, "path": item["path"]})
            _flush_seg()

            # Compute true shifted line_timings & encode segments + normalized inserts
            stitch_parts: list[Path] = []
            shifted_timings: list[tuple[float, float]] = [(0.0, 0.0)] * total_lines
            raw_line_starts = [t[0] for t in line_timings]
            raw_line_ends = [t[1] for t in line_timings]
            t_cursor = 0.0
            seg_seq = 0

            for op in ops:
                if op["kind"] == "insert":
                    norm_clip = normalize_insert_video_clip(
                        src_path=op["path"],
                        out_mp4=tmp_root / f"ins_clip_{op['seq']}.mp4",
                        width=width,
                        height=height,
                        fps=fps,
                        with_audio=has_audio,
                        ffmpeg_bin=ffmpeg_bin,
                        tmp_dir=tmp_root,
                    )
                    vdur = max(0.0, float(probe_media_duration(norm_clip) or 0.0))
                    t_cursor += vdur
                    stitch_parts.append(norm_clip)
                else:
                    seg_seq += 1
                    idxs = op["line_indices"]
                    seg_lines_txt: list[str] = []
                    seg_last_fn = ""
                    seg_dur = 0.0
                    seg_audio_events: list[dict[str, Any]] = []
                    for li in idxs:
                        shifted_timings[li] = (t_cursor, t_cursor + line_durs[li])
                        tts_fp = line_tts_files[li]
                        if tts_fp is not None:
                            seg_audio_events.append({"path": tts_fp, "start_sec": seg_dur, "volume": 1.0})
                        for ev in sfx_events:
                            ev_t = float(ev["start_sec"])
                            if raw_line_starts[li] - 1e-4 <= ev_t < raw_line_ends[li] - 1e-4:
                                seg_audio_events.append({"path": ev["path"], "start_sec": seg_dur + max(0.0, ev_t - raw_line_starts[li]), "volume": ev.get("volume", 0.9)})
                        for fn, fd in line_frames[li]:
                            seg_lines_txt.append(f"file '{fn}'")
                            seg_lines_txt.append(f"duration {fd:.4f}")
                            seg_last_fn = fn
                        seg_dur += line_durs[li]
                        t_cursor += line_durs[li]
                    if seg_last_fn:
                        seg_lines_txt.append(f"file '{seg_last_fn}'")
                    seg_txt = tmp_root / f"seg_{seg_seq}_frames.txt"
                    seg_txt.write_text("\n".join(seg_lines_txt) + "\n", encoding="utf-8")

                    seg_raw_start = raw_line_starts[idxs[0]]
                    seg_raw_end = raw_line_ends[idxs[-1]]
                    seg_bgm: list[dict[str, Any]] = []
                    for bg in bgm_segments:
                        bs = max(float(bg["start_sec"]), seg_raw_start)
                        be = min(float(bg["end_sec"]), seg_raw_end)
                        if be > bs + 0.05:
                            seg_bgm.append({
                                "path": bg["path"],
                                "start_sec": bs - seg_raw_start,
                                "end_sec": be - seg_raw_start,
                                "volume": bg.get("volume", 0.25),
                                "fade_sec": bg.get("fade_sec", 1.2),
                            })

                    seg_wav: Path | None = None
                    if has_audio:
                        if seg_audio_events or seg_bgm:
                            seg_wav = build_mixed_audio_track(
                                events=seg_audio_events,
                                bgm_segments=seg_bgm,
                                total_duration=seg_dur,
                                out_wav=tmp_root / f"seg_{seg_seq}_audio.wav",
                                ffmpeg_bin=ffmpeg_bin,
                                tmp_dir=tmp_root,
                            )
                        if seg_wav is None or not seg_wav.is_file():
                            seg_wav = _generate_silent_wav(tmp_root / f"seg_{seg_seq}_silent.wav", seg_dur, ffmpeg_bin, creationflags)

                    seg_mp4 = tmp_root / f"seg_{seg_seq}.mp4"
                    scmd = [
                        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "concat", "-safe", "0", "-i", seg_txt.name,
                    ]
                    if has_audio and seg_wav is not None:
                        scmd.extend(["-i", str(seg_wav)])
                    if has_audio and seg_wav is not None:
                        scmd.extend([
                            "-r", str(fps),
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-shortest",
                        ])
                    else:
                        scmd.extend([
                            "-vf", f"fps={fps}",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                            "-t", f"{seg_dur:.3f}",
                        ])
                    scmd.extend(["-movflags", "+faststart", str(seg_mp4)])
                    sproc = subprocess.run(
                        scmd, cwd=str(tmp_root), capture_output=True, text=True,
                        encoding="utf-8", errors="replace", creationflags=creationflags, timeout=300,
                    )
                    if sproc.returncode != 0 or not seg_mp4.is_file():
                        safe_serr = sanitize_log_text((sproc.stderr or "").strip()[-240:])
                        log_event("ERROR", f"分段封装失败 (seg={seg_seq}): {safe_serr or '未知错误'}")
                        raise RuntimeError("视频分段封装失败，请查看脱敏日志。")
                    stitch_parts.append(seg_mp4)

            st_txt = tmp_root / "stitch.txt"
            st_txt.write_text("\n".join(f"file '{p.name}'" for p in stitch_parts) + "\n", encoding="utf-8")
            proc2 = subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", "stitch.txt",
                    "-c", "copy", "-movflags", "+faststart", str(out_path),
                ],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                timeout=300,
            )
            if proc2.returncode != 0 or not out_path.is_file():
                safe_err2 = sanitize_log_text((proc2.stderr or "").strip()[-240:])
                log_event("ERROR", f"插播视频拼接失败: {safe_err2 or '未知错误'}")
                raise RuntimeError("插播视频拼接失败，请检查插播片段编码或查看脱敏日志。")
            final_timings = shifted_timings
            final_duration = t_cursor
        else:
            concat_txt = tmp_root / "frames.txt"
            concat_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            mixed_wav: Path | None = None
            if has_audio:
                if progress_cb:
                    progress_cb(74, f"正在多轨混音（音效/配音 {len(all_audio_events)} 条，BGM {len(bgm_segments)} 段）…")
                mixed_wav = build_mixed_audio_track(
                    events=all_audio_events,
                    bgm_segments=bgm_segments,
                    total_duration=total_duration,
                    out_wav=tmp_root / "mixed_master.wav",
                    ffmpeg_bin=ffmpeg_bin,
                    tmp_dir=tmp_root,
                )
            has_audio = mixed_wav is not None and mixed_wav.is_file()
            if progress_cb:
                progress_cb(84, "正在调用 FFmpeg 封装 H.264 MP4 成片…")
            cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", "frames.txt",
            ]
            if has_audio:
                cmd.extend(["-i", str(mixed_wav)])
            if has_audio:
                cmd.extend([
                    "-r", str(fps),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-shortest",
                ])
            else:
                cmd.extend([
                    "-vf", f"fps={fps}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-t", f"{total_duration:.3f}",
                ])
            cmd.extend(["-movflags", "+faststart", str(out_path)])
            proc = subprocess.run(
                cmd, cwd=str(tmp_root), capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=creationflags, timeout=600,
            )
            if proc.returncode != 0 or not out_path.is_file():
                safe_err = sanitize_log_text((proc.stderr or "").strip()[-240:])
                log_event("ERROR", f"FFmpeg 编码失败 (code={proc.returncode}): {safe_err or '未知错误'}")
                raise RuntimeError("视频封装失败，请点击「脱敏日志」查看详情或检查本机 FFmpeg 状态。")

    size_bytes = out_path.stat().st_size
    chapters_txt = build_bilibili_chapters(proj, final_timings)
    tts_warning = ""
    if include_tts and spoken_candidates > 0 and len(tts_events) == 0:
        tts_warning = "未合成角色配音（请检查网络或配音引擎）"
        log_event("WARNING", f"MP4 导出完成但零人声: file={out_name}, candidates={spoken_candidates}")
    log_event(
        "INFO",
        f"MP4 导出成功: file={out_name}, lines={total_lines}, dur={final_duration:.1f}s, audio={has_audio}, tts={len(tts_events)}/{spoken_candidates}, size={size_bytes}B",
    )
    return {
        "filename": out_name,
        "size_bytes": size_bytes,
        "duration_sec": round(final_duration, 2),
        "line_count": total_lines,
        "resolution": f"{width}x{height}",
        "has_audio": has_audio,
        "tts_count": len(tts_events),
        "tts_warning": tts_warning,
        "bilibili_chapters": chapters_txt,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def start_export_job(
    project: dict[str, Any],
    resolution: str = "720p",
    fps: int = 24,
    start_line: int | None = None,
    end_line: int | None = None,
    include_sfx: bool = True,
    include_bgm: bool = True,
    include_tts: bool = False,
    include_video_inserts: bool = True,
    silent_fast: bool = False,
) -> dict[str, Any]:
    """Start an asynchronous MP4 export job with single-job mutual exclusion & deep-copy isolation."""
    if not detect_ffmpeg_bin():
        raise RuntimeError("未检测到本机 FFmpeg，无法合成 MP4 视频。请先安装 FFmpeg 并加入系统 PATH。")

    proj_sliced = _slice_project_for_export(project, start_line=start_line, end_line=end_line)

    job_id = "mp4_" + secrets.token_hex(5)
    job_rec = {
        "job_id": job_id,
        "status": "running",
        "progress": 2,
        "message": "正在准备渲染剧场帧…",
        "result": None,
        "error": "",
        "started_at": time.time(),
    }
    with _JOBS_LOCK:
        for existing in _EXPORT_JOBS.values():
            if existing.get("status") == "running":
                raise RuntimeError("已有 MP4 导出任务正在进行中，请等待当前导出完成后再发起新任务。")
        _EXPORT_JOBS[job_id] = job_rec
        if len(_EXPORT_JOBS) > _MAX_RETAINED_JOBS:
            oldest = sorted(_EXPORT_JOBS.items(), key=lambda kv: kv[1].get("started_at", 0))[:5]
            for k, _ in oldest:
                if _EXPORT_JOBS[k].get("status") != "running":
                    _EXPORT_JOBS.pop(k, None)

    def _worker() -> None:
        try:
            res = export_project_to_mp4_sync(
                proj_sliced,
                resolution=resolution,
                fps=fps,
                include_sfx=include_sfx,
                include_bgm=include_bgm,
                include_tts=include_tts,
                include_video_inserts=include_video_inserts,
                silent_fast=silent_fast,
                progress_cb=lambda pct, msg: _update_job(job_id, progress=pct, message=msg),
            )
            done_msg = f"MP4 成片导出完成，但{res['tts_warning']}" if res.get("tts_warning") else "MP4 成片导出完成！"
            _update_job(job_id, status="done", progress=100, message=done_msg, result=res)
        except Exception as exc:
            log_event("ERROR", f"MP4 导出任务失败 ({job_id}): {sanitize_log_text(str(exc))}")
            safe_msg = sanitize_log_text(humanize_error(exc, "导出 MP4 视频"))
            _update_job(job_id, status="error", message=safe_msg, error=safe_msg)

    t = threading.Thread(target=_worker, name=f"replay_mp4_{job_id}", daemon=True)
    t.start()
    return dict(job_rec)
