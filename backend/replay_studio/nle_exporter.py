"""=============================================================================
[Replay 剧场工坊 · 独立 PR (FCP7 XML) 与 剪映草稿 NLE 工程导出模块] (`backend/replay_studio/nle_exporter.py`)
=============================================================================
职责：
  - 导出 Adobe Premiere Pro 便携工程包 (.zip)：标准 FCP7 XML (`xmeml version="4"`)
    含 V1 背景轨 / V2 立绘轨 / V3 透明对话框前景叠加轨 / V4 插播 CG&视频轨 +
    A1 角色配音轨 / A2 音效 SFX 轨 / A3 BGM 轨 + `subtitles.srt` + 中文 `导入说明.txt`；
  - 导出剪映草稿便携工程包 (.zip)：含 `draft_content.json` + `draft_meta_info.json`
    （微秒级精准时间轴，含画面/立绘/前景叠加/文本字幕/音效/BGM 轨道）+ 相对路径 `media/` + `subtitles.srt`；
  - 严格遵守插件开发四铁律：压缩包内所有 XML / JSON / 说明文本 100% 使用便携相对路径，
    严禁出现任何本机盘符、绝对路径或用户名；
  - 复用 `video_exporter` 的单任务互斥锁、`deepcopy`、500 句分段保护与全量错误脱敏。
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time
from typing import Any
import uuid
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image, ImageDraw

from backend.replay_studio.audio_mixer import (
    probe_has_audio_stream,
    probe_media_duration,
    probe_video_dimensions,
    synthesize_line_tts_to_file,
)
from backend.replay_studio.logger_mod import humanize_error, log_event, sanitize_log_text
from backend.replay_studio.scene_emotion import EMOTION_CATALOG
from backend.replay_studio.storage_mod import (
    EXPORTS_DIR,
    FRAME_SAFE_AREAS,
    _detect_image_ext,
    ensure_replay_dirs,
    resolve_media_filepath,
)
from backend.replay_studio.video_exporter import (
    _BUILTIN_FRAME_STYLES,
    _EXPORT_JOBS,
    _JOBS_LOCK,
    _MAX_RETAINED_JOBS,
    _WIN_RESERVED_EXPORT_NAMES,
    _clamp_aspect_size,
    _should_skip_line_tts,
    _collect_audio_and_video_plan,
    _draw_rounded_box,
    _draw_status_pills,
    _find_active_scene,
    _fit_cover,
    _format_stat_items,
    _get_font,
    _has_coord,
    _hex_to_rgba,
    _render_gradient_bg,
    _render_status_pills_surface,
    _slice_project_for_export,
    _to_safe_rgba,
    _truncate_text_to_width,
    _update_job,
    _wrap_cjk_text,
    build_bilibili_chapters,
    compute_line_duration,
)
from backend.state import normalize_resolved_path


def _safe_copy_suffix(src: Path, fallback_ext: str = ".png") -> str:
    sfx = src.suffix.lower()
    if sfx:
        return sfx
    try:
        head = src.read_bytes()[:2 * 1024 * 1024]
        det = _detect_image_ext(head, "")
        if det:
            return det
    except OSError:
        pass
    return fallback_ext

_EMOTION_META_MAP = {e["id"]: e for e in EMOTION_CATALOG}


def _fmt_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def build_srt_text(lines: list[dict[str, Any]], line_timings: list[tuple[float, float]]) -> str:
    """Generate standard UTF-8 SRT subtitles synced 1:1 with the timeline."""
    blocks: list[str] = []
    for idx, ln in enumerate(lines):
        t0, t1 = line_timings[idx]
        spk = str(ln.get("speaker") or "旁白").strip()
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        blocks.append(f"{len(blocks) + 1}\n{_fmt_srt_time(t0)} --> {_fmt_srt_time(t1)}\n{spk}：{txt}\n")
    return "\n".join(blocks)


def _composite_media_layer(
    canvas: Image.Image,
    project: dict[str, Any],
    line_idx: int,
    target_layer: str,
    width: int,
    height: int,
    cache: dict[str, Image.Image],
    *,
    include_legacy_cg: bool = False,
) -> bool:
    """Composite all `cg` and `overlay` tracks on `target_layer` (`behind`/`front`/`top`). Returns True if any drew."""
    lines = project.get("lines") or []
    line = lines[line_idx] if 0 <= line_idx < len(lines) else {}
    drew_any = False

    def _norm_layer(item: dict[str, Any] | None) -> str:
        val = str((item or {}).get("layer") or "front").strip().lower()
        return val if val in ("behind", "front", "top") else "front"

    def _paste_at(sub_im: Image.Image, cx_pct: float, cy_pct: float) -> None:
        px = int(round(width * cx_pct / 100.0 - sub_im.width / 2.0))
        py = int(round(height * cy_pct / 100.0 - sub_im.height / 2.0))
        canvas.alpha_composite(sub_im, (px, py))

    cg_items: list[tuple[str, dict[str, Any] | None]] = []
    seen_cg_keys: set[str] = set()
    for mk in project.get("media_tracks") or []:
        if isinstance(mk, dict) and str(mk.get("kind") or "").lower() == "cg" and int(mk.get("line_idx") or 0) == line_idx:
            mkey = str(mk.get("media_key") or "").strip()
            if mkey:
                cg_items.append((mkey, mk))
                seen_cg_keys.add(mkey)
    if include_legacy_cg:
        legacy_cg = str(line.get("cg_asset") or "").strip()
        if legacy_cg and legacy_cg not in seen_cg_keys:
            cg_items.insert(0, (legacy_cg, None))

    max_item_h = max(16, int(round(height * 2.5)))
    for cg_key, cg_tr in cg_items:
        if _norm_layer(cg_tr) != target_layer:
            continue
        is_pos = bool(cg_tr and (_has_coord(cg_tr.get("x")) or _has_coord(cg_tr.get("y")) or _has_coord(cg_tr.get("scale"))))
        ck = f"nle_cg_raw:{cg_key}" if is_pos else f"nle_cg:{width}x{height}:{cg_key}"
        cg_im = cache.get(ck)
        if cg_im is None:
            try:
                with Image.open(resolve_media_filepath(cg_key)) as im:
                    cg_im = _to_safe_rgba(im) if is_pos else _fit_cover(im, width, height)
                cache[ck] = cg_im
            except Exception:
                cg_im = None
        if cg_im is not None:
            if is_pos and cg_tr is not None:
                sc_val = max(0.25, min(2.6, float(cg_tr["scale"]) if _has_coord(cg_tr.get("scale")) else 1.0))
                fw, fh = _clamp_aspect_size(cg_im.width, cg_im.height, width * 0.60 * sc_val, max_item_h)
                cx = float(cg_tr["x"]) if _has_coord(cg_tr.get("x")) else 50.0
                cy = float(cg_tr["y"]) if _has_coord(cg_tr.get("y")) else 45.0
                _paste_at(cg_im.resize((fw, fh), Image.Resampling.LANCZOS), cx, cy)
            else:
                canvas.alpha_composite(cg_im, (0, 0))
            drew_any = True

    for mk in project.get("media_tracks") or []:
        if not isinstance(mk, dict) or str(mk.get("kind") or "").lower() != "overlay":
            continue
        if int(mk.get("line_idx") or 0) != line_idx or _norm_layer(mk) != target_layer:
            continue
        ov_key = str(mk.get("media_key") or "").strip()
        if not ov_key:
            continue
        ov_ck = f"nle_ov:{ov_key}"
        ov_raw = cache.get(ov_ck)
        if ov_raw is None:
            try:
                with Image.open(resolve_media_filepath(ov_key)) as im:
                    ov_raw = _to_safe_rgba(im)
                cache[ov_ck] = ov_raw
            except Exception:
                ov_raw = None
        if ov_raw is not None:
            ov_scale = max(0.2, min(2.8, float(mk["scale"]) if _has_coord(mk.get("scale")) else 1.0))
            ow, oh = _clamp_aspect_size(ov_raw.width, ov_raw.height, width * 0.24 * ov_scale, max_item_h)
            ox = float(mk["x"]) if _has_coord(mk.get("x")) else 50.0
            oy = float(mk["y"]) if _has_coord(mk.get("y")) else 40.0
            _paste_at(ov_raw.resize((ow, oh), Image.Resampling.LANCZOS), ox, oy)
            drew_any = True

    return drew_any


def render_behind_rgba(
    project: dict[str, Any],
    line_idx: int,
    width: int = 1280,
    height: int = 720,
    asset_cache: dict[str, Image.Image] | None = None,
) -> Image.Image | None:
    """Render optional transparent RGBA `behind`-layer track (placed strictly between V1 background & V2 portrait)."""
    cache = asset_cache if asset_cache is not None else {}
    has_behind = any(
        isinstance(mk, dict)
        and str(mk.get("kind") or "").lower() in ("cg", "overlay")
        and int(mk.get("line_idx") or 0) == line_idx
        and str(mk.get("layer") or "front").strip().lower() == "behind"
        and str(mk.get("media_key") or "").strip()
        for mk in (project.get("media_tracks") or [])
    )
    if not has_behind:
        return None
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    drew = _composite_media_layer(canvas, project, line_idx, "behind", width, height, cache, include_legacy_cg=False)
    return canvas if drew else None


def render_overlay_rgba(
    project: dict[str, Any],
    line_idx: int,
    width: int = 1280,
    height: int = 720,
    asset_cache: dict[str, Image.Image] | None = None,
) -> Image.Image:
    """Render transparent RGBA foreground overlay for V3 track:
    optional scene corner badge + dice crit highlight + nameplate/status + dialogue box & wrapped text.
    """
    cache = asset_cache if asset_cache is not None else {}
    scale_f = width / 1280.0
    lines = project.get("lines") or []
    line = lines[line_idx] if 0 <= line_idx < len(lines) else {"speaker": "旁白", "text": "", "emotion": "normal"}
    sc = _find_active_scene(project, line_idx)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    stage_layout = project.get("stage_layout") if isinstance(project.get("stage_layout"), dict) else {}
    stage_style = project.get("stage_style") if isinstance(project.get("stage_style"), dict) else {}
    show_emo_badge = stage_style.get("show_emotion_badge", True) is not False
    dice_badge_mode = str(stage_style.get("dice_badge_mode") or "floating").strip().lower()
    if dice_badge_mode not in ("floating", "merged", "hidden"):
        dice_badge_mode = "floating"
    third_lbl = str(project.get("third_stat_label") or "")

    def _layout_cfg(key: str) -> dict[str, float] | None:
        raw = stage_layout.get(key)
        if not isinstance(raw, dict):
            return None
        if not (_has_coord(raw.get("x")) and _has_coord(raw.get("y"))):
            return None
        lx = float(raw["x"])
        ly = float(raw["y"])
        lsc = float(raw["scale"]) if _has_coord(raw.get("scale")) else 1.0
        return {"x": max(0.0, min(100.0, lx)), "y": max(0.0, min(100.0, ly)), "scale": max(0.35, min(2.6, lsc))}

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

    # Composite ONLY `front` FX/CG layers here (`behind` sits on V1b strictly beneath V2 portrait!)
    _composite_media_layer(canvas, project, line_idx, "front", width, height, cache, include_legacy_cg=True)
    draw = ImageDraw.Draw(canvas, "RGBA")

    dice_style_map = {
        "crit_success": ((48, 34, 8, 232), (251, 191, 36, 255), (254, 240, 138, 255), "★ 大成功"),
        "crit_fail": ((54, 12, 18, 236), (239, 68, 68, 255), (254, 202, 202, 255), "× 大失败"),
        "success": ((12, 38, 28, 224), (34, 197, 94, 255), (187, 247, 208, 255), "◆ 检定成功"),
        "fail": ((36, 24, 38, 224), (244, 114, 182, 255), (251, 207, 232, 255), "◇ 检定失败"),
        "normal": ((15, 23, 42, 224), (96, 165, 250, 255), (191, 219, 254, 255), "● 掷骰检定"),
    }
    dice_obj = line.get("dice") if isinstance(line.get("dice"), dict) else None
    dice_has_content = bool(dice_obj and (dice_obj.get("label") or dice_obj.get("expr")))

    # 3. Nameplate/Status + Dialogue Box
    spk = str(line.get("speaker") or "旁白")
    chars = project.get("characters") or {}
    char_obj = chars.get(spk) or {"name": spk, "color": "#60a5fa", "stats": {}}
    emo_id = str(line.get("emotion") or "normal")
    emo_meta = _EMOTION_META_MAP.get(emo_id) or {"id": "normal", "label": "平静", "color": "#64748b"}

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
            _draw_rounded_box(draw, (cx0, cy0, cx0 + card_w, cy0 + card_h), radius=int(round(9 * scale_f)), fill=(15, 20, 32, 228), outline=(255, 255, 255, 76), width=max(1, int(round(1.8 * scale_f))))
            dot_x = cx0 + pad_x
            draw.ellipse((dot_x, name_y_center - dot_d // 2, dot_x + dot_d, name_y_center + dot_d // 2), fill=char_rgba)
            tx = dot_x + dot_d + gap
            draw.text((tx, cy0 + (card_h - nth) // 2 - int(round(2 * scale_f))), spk_disp, font=nfont, fill=(255, 255, 255, 255))
            cur_cx = tx + ntw
            ep_h = int(round(22 * scale_f))
            ep_y = name_y_center - ep_h // 2
            if show_emo_badge:
                ep_x = cur_cx + gap
                _draw_rounded_box(draw, (ep_x, ep_y, ep_x + emo_pill_w, ep_y + ep_h), radius=ep_h // 2, fill=(45, 56, 78, 220), outline=(148, 163, 184, 90), width=1)
                ed = int(round(8 * scale_f))
                draw.ellipse((ep_x + int(round(7 * scale_f)), name_y_center - ed // 2, ep_x + int(round(7 * scale_f)) + ed, name_y_center + ed // 2), fill=emo_rgba)
                draw.text((ep_x + int(round(18 * scale_f)), ep_y + int(round(2 * scale_f))), elbl, font=efont, fill=(241, 245, 249, 255))
                cur_cx = ep_x + emo_pill_w
            if merged_dice_txt:
                dx_m = cur_cx + gap
                _draw_rounded_box(draw, (dx_m, ep_y, dx_m + merged_dice_w, ep_y + ep_h), radius=ep_h // 2, fill=merged_dice_col[0], outline=merged_dice_col[1], width=1)
                draw.text((dx_m + int(round(8 * scale_f)), ep_y + int(round(2 * scale_f))), merged_dice_txt, font=efont, fill=merged_dice_col[2])
        if show_status and stats:
            if sb_bar_cfg:
                sb_crop = _render_status_pills_surface(stats, scale_f, merged=(layout_preset == "merged_status"), third_stat_label=third_lbl)
                if sb_crop is not None:
                    _paste_scaled_rgba(sb_crop, sb_bar_cfg["x"], sb_bar_cfg["y"], sb_bar_cfg["scale"])
            else:
                _draw_status_pills(draw, stats, dlg_x1, name_y_center, scale_f, merged=(layout_preset == "merged_status"), third_stat_label=third_lbl)
    elif layout_preset == "name_in_box" and show_status and stats:
        if sb_bar_cfg:
            sb_crop = _render_status_pills_surface(stats, scale_f, merged=True, third_stat_label=third_lbl)
            if sb_crop is not None:
                _paste_scaled_rgba(sb_crop, sb_bar_cfg["x"], sb_bar_cfg["y"], sb_bar_cfg["scale"])
        else:
            _draw_status_pills(draw, stats, dlg_x1, name_y_center, scale_f, merged=True, third_stat_label=third_lbl)

    frame_style = str(project.get("frame_style") or "classic_gold")
    safe = FRAME_SAFE_AREAS.get(frame_style) or {"top": 15.0, "right": 7.0, "bottom": 15.0, "left": 7.0, "text_mode": "dark", "text_color": "#f8fafc"}
    is_custom_frame = frame_style.startswith("assets/")
    if is_custom_frame:
        fck = f"nle_frame:{dlg_w}x{dlg_h}:{frame_style}"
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
        _draw_rounded_box(draw, (dlg_x0, dlg_y0, dlg_x1, dlg_y1), radius=int(round(11 * scale_f)), fill=st_cfg["bg"], outline=st_cfg["border"], width=max(2, int(round(2.2 * scale_f))))

    pad_off = max(-3.0, min(6.0, float(project.get("text_pad_offset", 0.0) or 0.0)))
    font_scale = max(0.75, min(1.35, float(project.get("text_font_scale", 1.0) or 1.0)))
    sx0 = dlg_x0 + int(round(dlg_w * max(3.0, float(safe["left"]) + pad_off) / 100.0))
    sy0 = dlg_y0 + int(round(dlg_h * max(4.0, float(safe["top"]) + pad_off * 0.8) / 100.0))
    sx1 = dlg_x1 - int(round(dlg_w * max(3.0, float(safe["right"]) + pad_off) / 100.0))
    sy1 = dlg_y1 - int(round(dlg_h * max(4.0, float(safe["bottom"]) + pad_off * 0.8) / 100.0))
    safe_w = max(80, sx1 - sx0)
    is_light = safe.get("text_mode") == "light"
    text_rgba = _hex_to_rgba(safe.get("text_color") or ("#2b2117" if is_light else "#f8fafc"), 255)
    cur_y = sy0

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
            disp_items = _format_stat_items(stats, third_lbl)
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
                    draw.text((max(stat_x_min, sx1 - stw), cur_y + int(round(3 * scale_f))), stat_str, font=sub_font, fill=(71, 85, 105, 255) if is_light else (203, 213, 225, 255))
        cur_y += draw.textbbox((0, 0), spk, font=hdr_font)[3] + int(round(6 * scale_f))
        draw.line((sx0, cur_y, sx1, cur_y), fill=(120, 90, 60, 72) if is_light else (255, 255, 255, 56), width=1)
        cur_y += int(round(6 * scale_f))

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
            chosen_font, wrapped, line_step = f_try, w_lines, step
            break
    else:
        chosen_font = _get_font(max(12, int(round(13 * scale_f))), bold=False)
        wrapped = _wrap_cjk_text(draw, body_text, chosen_font, safe_w)
        line_step = int(round(max(12, int(round(13 * scale_f))) * 1.32))

    max_vis = max(1, avail_h // max(1, line_step))
    if len(wrapped) > max_vis:
        wrapped = wrapped[:max_vis]
        if wrapped[-1]:
            wrapped[-1] = wrapped[-1][:-1] + "…"
    for ln_str in wrapped:
        if not is_light and is_custom_frame:
            draw.text((sx0 + 1, cur_y + 1), ln_str, font=chosen_font, fill=(0, 0, 0, 175))
        draw.text((sx0, cur_y), ln_str, font=chosen_font, fill=text_rgba)
        cur_y += line_step

    # Composite `top` FX/CG layers above dialogue box, then dice & scene corner badges
    _composite_media_layer(canvas, project, line_idx, "top", width, height, cache, include_legacy_cg=False)
    draw = ImageDraw.Draw(canvas, "RGBA")

    if dice_badge_mode == "floating" and dice_has_content and dice_obj:
        oc = str(dice_obj.get("outcome") or "normal")
        d_bg, d_bd, d_fg, d_tag = dice_style_map.get(oc, dice_style_map["normal"])
        tag_font = _get_font(int(round(16 * scale_f)), bold=True)
        lbl_font = _get_font(int(round(19 * scale_f)), bold=True)
        lbl_text = str(dice_obj.get("label") or f"{dice_obj.get('expr', '1D100')} {dice_obj.get('result', '')}").strip()[:32]
        box_w = max(draw.textbbox((0, 0), d_tag, font=tag_font)[2], draw.textbbox((0, 0), lbl_text, font=lbl_font)[2]) + int(round(36 * scale_f))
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
            _draw_rounded_box(draw, (dx0, dy0, dx1, dy0 + box_h), radius=int(round(10 * scale_f)), fill=d_bg, outline=d_bd, width=max(2, int(round(2.4 * scale_f))))
            draw.text((dx0 + int(round(16 * scale_f)), dy0 + int(round(8 * scale_f))), d_tag, font=tag_font, fill=d_bd)
            draw.text((dx0 + int(round(16 * scale_f)), dy0 + int(round(31 * scale_f))), lbl_text, font=lbl_font, fill=d_fg)

    if project.get("show_scene_badge", True) is not False:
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
            _draw_rounded_box(draw, (bx, by, bx + bw, by + bh), radius=int(round(8 * scale_f)), fill=(12, 16, 26, 188), outline=(255, 255, 255, 64), width=max(1, int(round(1.5 * scale_f))))
            draw.text((bx + int(round(13 * scale_f)), by + int(round(6 * scale_f))), badge_txt, font=bfont, fill=(248, 250, 252, 255))
    return canvas


def _subtract_cut_intervals(
    clips: list[dict[str, Any]],
    cuts: list[tuple[float, float]],
) -> list[dict[str, Any]]:
    """Split clips around V4 video-insert intervals so V1/A3 never bleed through cutaways."""
    if not clips or not cuts:
        return clips
    norm_cuts = sorted((float(a), float(b)) for a, b in cuts if float(b) > float(a) + 0.01)
    if not norm_cuts:
        return clips
    out: list[dict[str, Any]] = []
    for c in clips:
        pieces: list[tuple[float, float]] = [(float(c["start_sec"]), float(c["start_sec"]) + float(c["dur_sec"]))]
        for cut_s, cut_e in norm_cuts:
            next_pieces: list[tuple[float, float]] = []
            for p_s, p_e in pieces:
                if cut_e <= p_s or cut_s >= p_e:
                    next_pieces.append((p_s, p_e))
                else:
                    if cut_s - p_s >= 0.1:
                        next_pieces.append((p_s, cut_s))
                    if p_e - cut_e >= 0.1:
                        next_pieces.append((cut_e, p_e))
            pieces = next_pieces
            if not pieces:
                break
        for p_s, p_e in pieces:
            item = dict(c)
            item["start_sec"] = p_s
            item["dur_sec"] = p_e - p_s
            out.append(item)
    return out


def _prepare_nle_assets(
    proj: dict[str, Any],
    pkg_root: Path,
    width: int,
    height: int,
    include_sfx: bool,
    include_bgm: bool,
    include_tts: bool,
    include_video_inserts: bool = True,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Render & copy all separated track assets into `pkg_root/media/*` using strictly relative paths."""
    media_root = pkg_root / "media"
    for sub in ("v1_bg", "v2_portraits", "v3_overlay", "v4_inserts", "a1_tts", "a2_sfx", "a3_bgm"):
        (media_root / sub).mkdir(parents=True, exist_ok=True)

    lines = proj.get("lines") or []
    scenes = proj.get("scenes") or []
    chars = proj.get("characters") or {}
    total_lines = len(lines)
    asset_cache: dict[str, Image.Image] = {}

    # 1. Compute raw line durations + optional TTS files + pre-scan video inserts so V4 inserts shift subsequent timings cleanly
    raw_durs: list[float] = []
    tts_pending: dict[int, dict[str, Any]] = {}
    for idx, ln in enumerate(lines):
        tts_sec = 0.0
        skip_dice_tts = _should_skip_line_tts(proj, ln)
        if include_tts and not skip_dice_tts:
            spk = str(ln.get("speaker") or "")
            cobj = chars.get(spk) or {}
            tts_fp = synthesize_line_tts_to_file(
                text=str(ln.get("text") or ""),
                voice=str(cobj.get("voice") or ""),
                rate=int(cobj.get("rate") or 0),
                out_path=media_root / "a1_tts" / f"tts_{idx + 1:04d}.mp3",
            )
            if tts_fp is not None:
                tts_sec = probe_media_duration(tts_fp)
                tts_pending[idx] = {
                    "rel": f"media/a1_tts/{tts_fp.name}",
                    "name": f"配音_{idx + 1}_{spk}",
                    "dur_sec": max(0.3, tts_sec),
                }
        dur = compute_line_duration(ln, proj, tts_sec=tts_sec)
        has_manual_dur = ln.get("duration") is not None and str(ln.get("duration")).strip() != ""
        if not has_manual_dur:
            if not str(ln.get("text") or "").strip():
                dur = max(2.5, dur)
            elif skip_dice_tts:
                dur = max(2.2, dur)
        raw_durs.append(dur)

    # Pre-scan video inserts and copy them so we can shift line_timings around cut points
    video_inserts_map: dict[int, list[dict[str, Any]]] = {}
    v4_copied: dict[str, dict[str, Any]] = {}
    v4_clips: list[dict[str, Any]] = []
    if include_video_inserts:
        for mk in proj.get("media_tracks") or []:
            if not isinstance(mk, dict) or str(mk.get("kind") or "").lower() != "video":
                continue
            mkey = str(mk.get("media_key") or "").strip()
            if not mkey:
                continue
            try:
                src = resolve_media_filepath(mkey)
            except Exception:
                continue
            li = max(0, min(max(0, total_lines - 1), int(mk.get("line_idx") or 0)))
            key_s = str(src)
            if key_s not in v4_copied:
                dst_name = f"vid_{len(v4_copied) + 1:03d}{_safe_copy_suffix(src, '.mp4')}"
                shutil.copyfile(src, media_root / "v4_inserts" / dst_name)
                vw, vh = probe_video_dimensions(src)
                v4_copied[key_s] = {
                    "rel": f"media/v4_inserts/{dst_name}",
                    "has_audio": probe_has_audio_stream(src),
                    "width": vw if vw > 0 else width,
                    "height": vh if vh > 0 else height,
                }
            meta_v = v4_copied[key_s]
            vdur = max(0.2, float(probe_media_duration(src) or (raw_durs[li] if li < total_lines else 2.0)))
            video_inserts_map.setdefault(li, []).append({
                "rel": meta_v["rel"],
                "name": f"插播_{src.stem}",
                "dur_sec": vdur,
                "position": str(mk.get("position") or "before"),
                "has_audio": meta_v["has_audio"],
                "width": meta_v["width"],
                "height": meta_v["height"],
            })

    line_timings: list[tuple[float, float]] = []
    tts_clips: list[dict[str, Any]] = []
    t_cursor = 0.0
    for idx in range(total_lines):
        ins_here = video_inserts_map.get(idx) or []
        for it in ins_here:
            if it["position"] == "before":
                v4_clips.append({
                    "rel": it["rel"],
                    "name": it["name"],
                    "start_sec": t_cursor,
                    "dur_sec": it["dur_sec"],
                    "is_video": True,
                    "has_audio": bool(it.get("has_audio")),
                    "width": int(it.get("width") or width),
                    "height": int(it.get("height") or height),
                })
                t_cursor += it["dur_sec"]
        dur = raw_durs[idx]
        line_timings.append((t_cursor, t_cursor + dur))
        if idx in tts_pending:
            t_item = dict(tts_pending[idx])
            t_item["start_sec"] = t_cursor
            tts_clips.append(t_item)
        t_cursor += dur
        for it in ins_here:
            if it["position"] != "before":
                v4_clips.append({
                    "rel": it["rel"],
                    "name": it["name"],
                    "start_sec": t_cursor,
                    "dur_sec": it["dur_sec"],
                    "is_video": True,
                    "has_audio": bool(it.get("has_audio")),
                    "width": int(it.get("width") or width),
                    "height": int(it.get("height") or height),
                })
                t_cursor += it["dur_sec"]

    total_duration = t_cursor

    # 2. V1 Background clips (per scene)
    v1_clips: list[dict[str, Any]] = []
    for si, sc in enumerate(scenes):
        s_ln = max(0, min(total_lines - 1, int(sc.get("start_line") or 0)))
        e_ln = (int(scenes[si + 1].get("start_line") or total_lines) - 1) if si + 1 < len(scenes) else (total_lines - 1)
        e_ln = max(s_ln, min(total_lines - 1, e_ln))
        bg_name = f"scene_{si + 1:02d}.png"
        bg_out = media_root / "v1_bg" / bg_name
        bg_key = str(sc.get("bg_asset") or "").strip()
        bg_im = None
        if bg_key:
            try:
                with Image.open(resolve_media_filepath(bg_key)) as im:
                    bg_im = _fit_cover(im, width, height).convert("RGB")
            except Exception:
                bg_im = None
        if bg_im is None:
            bg_im = _render_gradient_bg(width, height, str(sc.get("theme") or "tavern")).convert("RGB")
        bg_im.save(bg_out, format="PNG", compress_level=1)
        v1_clips.append({
            "rel": f"media/v1_bg/{bg_name}",
            "name": f"场景{si + 1}_{sc.get('name', '背景')}",
            "start_sec": line_timings[s_ln][0],
            "dur_sec": line_timings[e_ln][1] - line_timings[s_ln][0],
        })

    # 3. V2 Portraits (EXIF-corrected & pre-rendered at canvas size with transform) + V3 Transparent Overlay PNGs
    portrait_copied: dict[tuple[Any, ...], str] = {}
    v2_clips: list[dict[str, Any]] = []
    v3_clips: list[dict[str, Any]] = []
    v1b_clips: list[dict[str, Any]] = []

    for idx, ln in enumerate(lines):
        t0, t1 = line_timings[idx]
        dur = t1 - t0
        spk = str(ln.get("speaker") or "旁白")
        cobj = chars.get(spk) or {}
        emo = str(ln.get("emotion") or "normal")
        portraits = cobj.get("portraits") or {}
        pkey = str(portraits.get(emo) or portraits.get("normal") or "").strip()
        if pkey:
            tf = cobj.get("transform") or {}
            tx = float(tf.get("x", 50.0))
            ty = float(tf.get("y", 54.0))
            sc_val = max(0.3, min(2.4, float(tf.get("scale", 1.0))))
            flip_x = bool(tf.get("flipX", False))
            p_sig = (pkey, round(tx, 2), round(ty, 2), round(sc_val, 3), flip_x)
            if p_sig not in portrait_copied:
                try:
                    raw_ck = f"nle_port_raw:{pkey}"
                    p_raw = asset_cache.get(raw_ck)
                    if p_raw is None:
                        src = resolve_media_filepath(pkey)
                        with Image.open(src) as im:
                            p_raw = _to_safe_rgba(im)
                        asset_cache[raw_ck] = p_raw
                    max_h = int(round(height * 0.70))
                    max_w = int(round(width * 0.37))
                    pw, ph = p_raw.size
                    base_fit = min(max_w / max(1, pw), max_h / max(1, ph))
                    final_w = max(1, int(round(pw * base_fit * sc_val)))
                    final_h = max(1, int(round(ph * base_fit * sc_val)))
                    p_im = p_raw.resize((final_w, final_h), Image.Resampling.LANCZOS)
                    if flip_x:
                        p_im = p_im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    p_canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
                    cx = int(round(width * tx / 100.0))
                    cy = int(round(height * ty / 100.0))
                    p_canvas.alpha_composite(p_im, (cx - final_w // 2, cy - final_h // 2))
                    dst_name = f"port_{len(portrait_copied) + 1:03d}.png"
                    p_canvas.save(media_root / "v2_portraits" / dst_name, format="PNG", compress_level=1)
                    portrait_copied[p_sig] = f"media/v2_portraits/{dst_name}"
                except Exception:
                    portrait_copied[p_sig] = ""
            if portrait_copied[p_sig]:
                v2_clips.append({
                    "rel": portrait_copied[p_sig],
                    "name": f"{spk}_{emo}",
                    "start_sec": t0,
                    "dur_sec": dur,
                    "transform": {"x": 50, "y": 50, "scale": 1.0, "flipX": False},
                })

        # Optional `behind` track strictly between V1 background and V2 portrait (created lazily)
        bh_im = render_behind_rgba(proj, idx, width=width, height=height, asset_cache=asset_cache)
        if bh_im is not None:
            bh_dir = media_root / "v1b_behind"
            bh_dir.mkdir(parents=True, exist_ok=True)
            bh_name = f"bh_{idx + 1:04d}.png"
            bh_im.save(bh_dir / bh_name, format="PNG", compress_level=1)
            v1b_clips.append({
                "rel": f"media/v1b_behind/{bh_name}",
                "name": f"背景特效_{idx + 1:03d}",
                "start_sec": t0,
                "dur_sec": dur,
            })

        ov_name = f"ov_{idx + 1:04d}.png"
        ov_im = render_overlay_rgba(proj, idx, width=width, height=height, asset_cache=asset_cache)
        ov_im.save(media_root / "v3_overlay" / ov_name, format="PNG", compress_level=1)
        v3_clips.append({
            "rel": f"media/v3_overlay/{ov_name}",
            "name": f"对话层_{idx + 1:03d}_{spk}",
            "start_sec": t0,
            "dur_sec": dur,
        })

        # Note: `ln.cg_asset` and `media_tracks` `cg`/`overlay` are already composited cleanly
        # into `v1b_behind` (behind) or `v3_overlay` (front/top) — never double-drawn or orphaned in `v4_inserts/`.

        if progress_cb:
            pct = int(round((idx + 1) / max(1, total_lines) * 72))
            progress_cb(pct, f"正在生成第 {idx + 1} / {total_lines} 句分轨透明素材…")

    # 4. Audio tracks (A2 SFX, A3 BGM) — V4 video inserts already shifted `line_timings` above
    sfx_events, bgm_segments, _unused_vid_inserts = _collect_audio_and_video_plan(
        proj, line_timings, total_duration, include_sfx=include_sfx, include_bgm=include_bgm
    )
    sfx_copied: dict[str, str] = {}
    a2_clips: list[dict[str, Any]] = []
    for ev in sfx_events:
        src = Path(ev["path"])
        key = str(src)
        if key not in sfx_copied:
            dst_name = f"sfx_{len(sfx_copied) + 1:03d}{_safe_copy_suffix(src, '.wav')}"
            shutil.copyfile(src, media_root / "a2_sfx" / dst_name)
            sfx_copied[key] = f"media/a2_sfx/{dst_name}"
        dur = probe_media_duration(src) or 1.2
        a2_clips.append({
            "rel": sfx_copied[key],
            "name": src.stem,
            "start_sec": float(ev["start_sec"]),
            "dur_sec": max(0.2, min(dur, max(0.2, total_duration - float(ev["start_sec"])))),
            "volume": float(ev.get("volume", 0.9)),
        })

    bgm_copied: dict[str, str] = {}
    a3_clips: list[dict[str, Any]] = []
    for seg in bgm_segments:
        src = Path(seg["path"])
        key = str(src)
        if key not in bgm_copied:
            dst_name = f"bgm_{len(bgm_copied) + 1:03d}{_safe_copy_suffix(src, '.mp3')}"
            shutil.copyfile(src, media_root / "a3_bgm" / dst_name)
            bgm_copied[key] = f"media/a3_bgm/{dst_name}"
        a3_clips.append({
            "rel": bgm_copied[key],
            "name": f"BGM_{src.stem}",
            "start_sec": float(seg["start_sec"]),
            "dur_sec": max(0.5, float(seg["end_sec"]) - float(seg["start_sec"])),
            "volume": float(seg.get("volume", 0.25)),
        })

    if v4_clips:
        v4_cuts = [(float(vc["start_sec"]), float(vc["start_sec"]) + float(vc["dur_sec"])) for vc in v4_clips]
        v1_clips = _subtract_cut_intervals(v1_clips, v4_cuts)
        a3_clips = _subtract_cut_intervals(a3_clips, v4_cuts)

    return {
        "lines": lines,
        "line_timings": line_timings,
        "total_duration": total_duration,
        "v1_clips": v1_clips,
        "v1b_clips": v1b_clips,
        "v2_clips": v2_clips,
        "v3_clips": v3_clips,
        "v4_clips": v4_clips,
        "a1_clips": tts_clips,
        "a2_clips": a2_clips,
        "a3_clips": a3_clips,
    }


_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_clean(val: Any) -> str:
    return _XML_CTRL_RE.sub("", str(val or ""))


def _build_fcp7_xml(title: str, width: int, height: int, fps: int, bundle: dict[str, Any]) -> str:
    """Build standard Premiere Pro / DaVinci Resolve FCP7 XML (`xmeml version="4"`) using relative paths only."""
    total_frames = max(1, int(round(bundle["total_duration"] * fps)))
    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence", id="replay_sequence_1")
    ET.SubElement(seq, "name").text = _xml_clean(title)
    ET.SubElement(seq, "duration").text = str(total_frames)
    rate = ET.SubElement(seq, "rate")
    ET.SubElement(rate, "timebase").text = str(fps)
    ET.SubElement(rate, "ntsc").text = "FALSE"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    vfmt = ET.SubElement(video, "format")
    sc = ET.SubElement(vfmt, "samplecharacteristics")
    vrate = ET.SubElement(sc, "rate")
    ET.SubElement(vrate, "timebase").text = str(fps)
    ET.SubElement(vrate, "ntsc").text = "FALSE"
    ET.SubElement(sc, "width").text = str(width)
    ET.SubElement(sc, "height").text = str(height)
    ET.SubElement(sc, "pixelaspectratio").text = "square"

    file_registry: dict[str, str] = {}

    def _clip_frame_range(c: dict[str, Any]) -> tuple[int, int, int]:
        st_f = int(round(c["start_sec"] * fps))
        en_f = int(round((c["start_sec"] + c["dur_sec"]) * fps))
        du_f = max(1, en_f - st_f)
        return st_f, st_f + du_f, du_f

    def _add_file_elem(
        parent: ET.Element,
        rel_path: str,
        clip_name: str,
        dur_frames: int,
        is_audio: bool,
        *,
        has_audio_stream: bool = False,
        clip_w: int = 0,
        clip_h: int = 0,
    ) -> None:
        fid = file_registry.get(rel_path)
        if fid:
            ET.SubElement(parent, "file", id=fid)
            return
        fid = f"file_{len(file_registry) + 1}"
        file_registry[rel_path] = fid
        fe = ET.SubElement(parent, "file", id=fid)
        ET.SubElement(fe, "name").text = Path(rel_path).name
        # Strictly portable relative URL (zero drive letters or usernames!)
        ET.SubElement(fe, "pathurl").text = f"./{rel_path}"
        fr = ET.SubElement(fe, "rate")
        ET.SubElement(fr, "timebase").text = str(fps)
        ET.SubElement(fr, "ntsc").text = "FALSE"
        ET.SubElement(fe, "duration").text = str(max(1, dur_frames))
        fm = ET.SubElement(fe, "media")
        if is_audio:
            fa = ET.SubElement(fm, "audio")
            ET.SubElement(fa, "channelcount").text = "2"
        else:
            fv = ET.SubElement(fm, "video")
            fsc = ET.SubElement(fv, "samplecharacteristics")
            ET.SubElement(fsc, "width").text = str(clip_w or width)
            ET.SubElement(fsc, "height").text = str(clip_h or height)
            if has_audio_stream:
                fa = ET.SubElement(fm, "audio")
                ET.SubElement(fa, "channelcount").text = "2"

    # Pre-aggregate max frame count per media `rel_path` so reused `<file id>` never truncates longer clips
    file_max_frames: dict[str, int] = {}
    for clips in [
        bundle["v1_clips"],
        bundle.get("v1b_clips") or [],
        bundle["v2_clips"],
        bundle["v3_clips"],
        bundle["v4_clips"],
    ]:
        for c in clips:
            _st_f, _en_f, du_f = _clip_frame_range(c)
            rel = c["rel"]
            prev = file_max_frames.get(rel, 0)
            if c.get("is_video"):
                file_max_frames[rel] = max(prev, du_f)
            else:
                file_max_frames[rel] = max(prev, total_frames, du_f)
    for clips in [bundle["a1_clips"], bundle["a2_clips"], bundle["a3_clips"]]:
        for c in clips:
            _st_f, _en_f, du_f = _clip_frame_range(c)
            rel = c["rel"]
            file_max_frames[rel] = max(file_max_frames.get(rel, 0), du_f)

    def _add_link_elem(parent: ET.Element, ref_id: str, media_type: str, track_idx: int, clip_idx: int) -> None:
        lk = ET.SubElement(parent, "link")
        ET.SubElement(lk, "linkclipref").text = ref_id
        ET.SubElement(lk, "mediatype").text = media_type
        ET.SubElement(lk, "trackindex").text = str(track_idx)
        ET.SubElement(lk, "clipindex").text = str(clip_idx)

    clip_seq = 0
    video_track_defs: list[tuple[str, list[dict[str, Any]]]] = [
        ("V1_背景轨", bundle["v1_clips"]),
    ]
    if bundle.get("v1b_clips"):
        video_track_defs.append(("V1b_背景特效与CG层(立绘后)", bundle["v1b_clips"]))
    video_track_defs.extend([
        ("V2_立绘轨", bundle["v2_clips"]),
        ("V3_对话框与文字前景轨", bundle["v3_clips"]),
        ("V4_插播视频轨", bundle["v4_clips"]),
    ])
    v4_track_idx = len(video_track_defs)
    a4_clips: list[dict[str, Any]] = []
    for t_idx, (track_label, clips) in enumerate(video_track_defs, start=1):
        tr = ET.SubElement(video, "track")
        ET.SubElement(tr, "enabled").text = "TRUE"
        ET.SubElement(tr, "locked").text = "FALSE"
        for c_idx, c in enumerate(clips, start=1):
            clip_seq += 1
            vclip_id = f"vclip_{clip_seq}"
            st_f, en_f, du_f = _clip_frame_range(c)
            ci = ET.SubElement(tr, "clipitem", id=vclip_id)
            ET.SubElement(ci, "name").text = _xml_clean(f"[{track_label}] {c['name']}")
            ET.SubElement(ci, "duration").text = str(du_f)
            cr = ET.SubElement(ci, "rate")
            ET.SubElement(cr, "timebase").text = str(fps)
            ET.SubElement(cr, "ntsc").text = "FALSE"
            ET.SubElement(ci, "start").text = str(st_f)
            ET.SubElement(ci, "end").text = str(en_f)
            ET.SubElement(ci, "in").text = "0"
            ET.SubElement(ci, "out").text = str(du_f)
            has_vid_audio = bool(c.get("is_video") and c.get("has_audio"))
            _add_file_elem(
                ci,
                c["rel"],
                c["name"],
                file_max_frames.get(c["rel"], du_f),
                is_audio=False,
                has_audio_stream=has_vid_audio,
                clip_w=int(c.get("width") or 0),
                clip_h=int(c.get("height") or 0),
            )
            if has_vid_audio:
                a4_idx = len(a4_clips) + 1
                a4_id = f"a4clip_{a4_idx}"
                a4_clips.append({
                    **c,
                    "a4_id": a4_id,
                    "a4_idx": a4_idx,
                    "linked_vclip_id": vclip_id,
                    "v_track_idx": v4_track_idx,
                    "v_clip_idx": c_idx,
                })
                _add_link_elem(ci, vclip_id, "video", t_idx, c_idx)
                _add_link_elem(ci, a4_id, "audio", 4, a4_idx)

    audio = ET.SubElement(media, "audio")
    afmt = ET.SubElement(audio, "format")
    asc = ET.SubElement(afmt, "samplecharacteristics")
    ET.SubElement(asc, "depth").text = "16"
    ET.SubElement(asc, "samplerate").text = "44100"

    aclip_seq = 0
    for track_label, clips in [
        ("A1_角色配音轨", bundle["a1_clips"]),
        ("A2_音效SFX轨", bundle["a2_clips"]),
        ("A3_BGM背景音乐轨", bundle["a3_clips"]),
    ]:
        tr = ET.SubElement(audio, "track")
        ET.SubElement(tr, "enabled").text = "TRUE"
        ET.SubElement(tr, "locked").text = "FALSE"
        for c in clips:
            aclip_seq += 1
            st_f, en_f, du_f = _clip_frame_range(c)
            ci = ET.SubElement(tr, "clipitem", id=f"aclip_{aclip_seq}")
            ET.SubElement(ci, "name").text = _xml_clean(f"[{track_label}] {c['name']}")
            ET.SubElement(ci, "duration").text = str(du_f)
            cr = ET.SubElement(ci, "rate")
            ET.SubElement(cr, "timebase").text = str(fps)
            ET.SubElement(cr, "ntsc").text = "FALSE"
            ET.SubElement(ci, "start").text = str(st_f)
            ET.SubElement(ci, "end").text = str(en_f)
            ET.SubElement(ci, "in").text = "0"
            ET.SubElement(ci, "out").text = str(du_f)
            _add_file_elem(ci, c["rel"], c["name"], file_max_frames.get(c["rel"], du_f), is_audio=True)
            st_el = ET.SubElement(ci, "sourcetrack")
            ET.SubElement(st_el, "mediatype").text = "audio"
            ET.SubElement(st_el, "trackindex").text = "1"

    if a4_clips:
        tr4 = ET.SubElement(audio, "track")
        ET.SubElement(tr4, "enabled").text = "TRUE"
        ET.SubElement(tr4, "locked").text = "FALSE"
        for c in a4_clips:
            st_f, en_f, du_f = _clip_frame_range(c)
            a4_id = c["a4_id"]
            ci = ET.SubElement(tr4, "clipitem", id=a4_id)
            ET.SubElement(ci, "name").text = _xml_clean(f"[A4_插播视频原声轨] {c['name']}")
            ET.SubElement(ci, "duration").text = str(du_f)
            cr = ET.SubElement(ci, "rate")
            ET.SubElement(cr, "timebase").text = str(fps)
            ET.SubElement(cr, "ntsc").text = "FALSE"
            ET.SubElement(ci, "start").text = str(st_f)
            ET.SubElement(ci, "end").text = str(en_f)
            ET.SubElement(ci, "in").text = "0"
            ET.SubElement(ci, "out").text = str(du_f)
            _add_file_elem(ci, c["rel"], c["name"], file_max_frames.get(c["rel"], du_f), is_audio=True)
            st_el = ET.SubElement(ci, "sourcetrack")
            ET.SubElement(st_el, "mediatype").text = "audio"
            ET.SubElement(st_el, "trackindex").text = "1"
            _add_link_elem(ci, c["linked_vclip_id"], "video", int(c["v_track_idx"]), int(c["v_clip_idx"]))
            _add_link_elem(ci, a4_id, "audio", 4, int(c["a4_idx"]))

    ET.indent(xmeml, space="  ")
    return _xml_clean('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(xmeml, encoding="unicode"))


def _build_jianying_draft(title: str, width: int, height: int, fps: int, bundle: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build portable JianYing Draft (`draft_content.json` + `draft_meta_info.json`) with microsecond timeline."""
    draft_id = str(uuid.uuid4()).upper()
    total_us = max(1, int(round(bundle["total_duration"] * 1_000_000)))
    now_us = int(time.time() * 1_000_000)

    mat_videos: list[dict[str, Any]] = []
    mat_audios: list[dict[str, Any]] = []
    mat_texts: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []

    def _add_video_track(name: str, clips: list[dict[str, Any]], render_index: int) -> None:
        segs: list[dict[str, Any]] = []
        for c in clips:
            mid = str(uuid.uuid4()).upper()
            st_us = int(round(c["start_sec"] * 1_000_000))
            du_us = max(100_000, int(round(c["dur_sec"] * 1_000_000)))
            is_vid = bool(c.get("is_video"))
            mat_videos.append({
                "id": mid,
                "type": "video" if is_vid else "photo",
                "material_name": Path(c["rel"]).name,
                "path": c["rel"],  # Portable relative path!
                "width": int(c.get("width") or width) if is_vid else width,
                "height": int(c.get("height") or height) if is_vid else height,
                "duration": du_us,
            })
            segs.append({
                "id": str(uuid.uuid4()).upper(),
                "material_id": mid,
                "render_index": render_index,
                "source_timerange": {"start": 0, "duration": du_us},
                "target_timerange": {"start": st_us, "duration": du_us},
                "volume": 1.0,
            })
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "video", "name": name, "attribute": 0, "segments": segs})

    _add_video_track("V1_背景轨", bundle["v1_clips"], 0)
    if bundle.get("v1b_clips"):
        _add_video_track("V1b_背景特效与CG层(立绘后)", bundle["v1b_clips"], 50)
    _add_video_track("V2_立绘轨", bundle["v2_clips"], 100)
    _add_video_track("V3_对话框与文字前景轨", bundle["v3_clips"], 200)
    if bundle["v4_clips"]:
        _add_video_track("V4_插播视频轨", bundle["v4_clips"], 300)

    # Text Subtitle Track
    text_segs: list[dict[str, Any]] = []
    for idx, ln in enumerate(bundle["lines"]):
        t0, t1 = bundle["line_timings"][idx]
        st_us = int(round(t0 * 1_000_000))
        du_us = max(100_000, int(round((t1 - t0) * 1_000_000)))
        tid = str(uuid.uuid4()).upper()
        spk = str(ln.get("speaker") or "旁白")
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        mat_texts.append({
            "id": tid,
            "type": "subtitle",
            "content": json.dumps({"text": f"{spk}：{txt}"}, ensure_ascii=False),
            "font_size": 7.0,
        })
        text_segs.append({
            "id": str(uuid.uuid4()).upper(),
            "material_id": tid,
            "render_index": 14000,
            "target_timerange": {"start": st_us, "duration": du_us},
        })
    tracks.append({"id": str(uuid.uuid4()).upper(), "type": "text", "name": "T1_台词字幕轨", "attribute": 0, "segments": text_segs})

    # Audio Tracks (TTS / SFX / BGM)
    for tname, clips in [
        ("A1_角色配音轨", bundle["a1_clips"]),
        ("A2_音效SFX轨", bundle["a2_clips"]),
        ("A3_BGM背景音乐轨", bundle["a3_clips"]),
    ]:
        if not clips:
            continue
        asegs: list[dict[str, Any]] = []
        for c in clips:
            aid = str(uuid.uuid4()).upper()
            st_us = int(round(c["start_sec"] * 1_000_000))
            du_us = max(100_000, int(round(c["dur_sec"] * 1_000_000)))
            mat_audios.append({
                "id": aid,
                "type": "extract_music",
                "name": c["name"],
                "path": c["rel"],  # Portable relative path!
                "duration": du_us,
            })
            asegs.append({
                "id": str(uuid.uuid4()).upper(),
                "material_id": aid,
                "source_timerange": {"start": 0, "duration": du_us},
                "target_timerange": {"start": st_us, "duration": du_us},
                "volume": float(c.get("volume", 1.0)),
            })
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "audio", "name": tname, "attribute": 0, "segments": asegs})

    draft_content = {
        "id": draft_id,
        "name": title,
        "version": 360000,
        "fps": float(fps),
        "duration": total_us,
        "canvas_config": {"width": width, "height": height, "ratio": "16:9"},
        "materials": {"videos": mat_videos, "audios": mat_audios, "texts": mat_texts},
        "tracks": tracks,
    }
    draft_meta = {
        "draft_id": draft_id,
        "draft_name": title,
        "draft_removable_storage_device": "",
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": total_us,
        "draft_materials_rel": "media",
    }
    return draft_content, draft_meta


def _zip_directory(src_dir: Path, out_zip: Path) -> None:
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(src_dir.rglob("*")):
            if fp.is_file():
                zf.write(fp, fp.relative_to(src_dir).as_posix())


def export_nle_package_sync(
    project: dict[str, Any],
    target: str = "premiere",
    resolution: str = "720p",
    fps: int = 24,
    start_line: int | None = None,
    end_line: int | None = None,
    include_sfx: bool = True,
    include_bgm: bool = True,
    include_tts: bool = False,
    include_video_inserts: bool = True,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Export a portable PR FCP7 XML or JianYing Draft ZIP package into isolated `exports/`."""
    tgt = "jianying" if str(target or "").lower() == "jianying" else "premiere"
    proj = _slice_project_for_export(project, start_line=start_line, end_line=end_line)
    res_tag = "1080p" if str(resolution).lower() == "1080p" else "720p"
    width, height = (1920, 1080) if res_tag == "1080p" else (1280, 720)
    fps = max(15, min(60, int(fps or 24)))
    ensure_replay_dirs()

    title = str(proj.get("title") or "Replay剧场工程").strip()
    safe_title = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "_", title)[:32] or "replay"
    if safe_title.split(".", 1)[0].upper() in _WIN_RESERVED_EXPORT_NAMES:
        safe_title = f"nle_{safe_title}"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag_name = "JianYing草稿" if tgt == "jianying" else "PR工程_FCP7XML"
    out_name = f"{safe_title}_{tag_name}_{res_tag}_{stamp}.zip"
    out_path = EXPORTS_DIR / out_name
    exports_root = normalize_resolved_path(EXPORTS_DIR)
    if not normalize_resolved_path(out_path).is_relative_to(exports_root):
        raise ValueError("安全拦截：NLE 导出文件路径越界")

    with tempfile.TemporaryDirectory(prefix="rs_nle_") as tmp_dir:
        pkg_root = Path(tmp_dir)
        bundle = _prepare_nle_assets(
            proj, pkg_root, width=width, height=height,
            include_sfx=include_sfx, include_bgm=include_bgm, include_tts=include_tts,
            include_video_inserts=include_video_inserts,
            progress_cb=progress_cb,
        )
        # Write universal SRT subtitles
        srt_text = build_srt_text(bundle["lines"], bundle["line_timings"])
        (pkg_root / "subtitles.srt").write_text(srt_text, encoding="utf-8")

        if progress_cb:
            progress_cb(82, "正在生成剪辑工程描述文件与中文导入说明…")

        if tgt == "premiere":
            xml_str = _build_fcp7_xml(title, width, height, fps, bundle)
            (pkg_root / "project.xml").write_text(xml_str, encoding="utf-8")
            readme = (
                f"《{title}》—— Adobe Premiere Pro / DaVinci Resolve 分轨工程包\n"
                "============================================================\n"
                "1. 请先将本压缩包完整解压到一个独立文件夹（不要直接在压缩包内双击打开）。\n"
                "2. 打开 Adobe Premiere Pro（或达芬奇 DaVinci Resolve），选择「文件 -> 导入」，选中解压目录中的 `project.xml`。\n"
                "3. 若提示重新链接媒体，请指向解压目录下的 `media` 文件夹，PR 会自动一次性全部链接完成。\n"
                "4. 轨道结构：\n"
                "   - V1：场景背景轨\n"
                "   - V2：角色立绘差分轨\n"
                "   - V3：透明对话框 + 安全区文字 + 名牌状态栏 + 骰子特写叠加轨\n"
                "   - V4：自定义插播 CG / 视频轨\n"
                "   - A1：角色配音轨 / A2：音效 SFX 轨 / A3：BGM 背景音乐轨\n"
                "5. 如需在剪辑软件里二次微调字幕字体，可直接导入同目录下的 `subtitles.srt`。\n"
            )
            (pkg_root / "导入说明.txt").write_text(readme, encoding="utf-8")
        else:
            dc, dm = _build_jianying_draft(title, width, height, fps, bundle)
            (pkg_root / "draft_content.json").write_text(json.dumps(dc, ensure_ascii=False, indent=2), encoding="utf-8")
            (pkg_root / "draft_meta_info.json").write_text(json.dumps(dm, ensure_ascii=False, indent=2), encoding="utf-8")
            readme = (
                f"《{title}》—— 剪映专业版便携草稿工程包\n"
                "============================================================\n"
                "1. 请先将本压缩包完整解压为一个单独的草稿文件夹。\n"
                "2. 打开剪映专业版 -> 右上角「设置」查看你的「草稿位置」，将解压后的整个文件夹复制进该草稿目录。\n"
                "3. 重启剪映专业版，即可在首页草稿箱看到本工程（含背景/立绘/前景叠加/字幕/音效/BGM 完整微秒级时间轴）。\n"
                "4. 包内同时附带了通用的 `subtitles.srt` 字幕与 `media/` 全套分轨素材，也可按需直接拖入任意剪辑软件使用。\n"
            )
            (pkg_root / "导入说明.txt").write_text(readme, encoding="utf-8")

        if progress_cb:
            progress_cb(90, "正在打包便携压缩包 (.zip)…")
        _zip_directory(pkg_root, out_path)

    size_bytes = out_path.stat().st_size
    log_event(
        "INFO",
        f"NLE 工程包导出成功: target={tgt}, file={out_name}, lines={len(bundle['lines'])}, size={size_bytes}B",
    )
    return {
        "filename": out_name,
        "kind": "zip",
        "target": tgt,
        "size_bytes": size_bytes,
        "duration_sec": round(bundle["total_duration"], 2),
        "line_count": len(bundle["lines"]),
        "resolution": f"{width}x{height}",
        "bilibili_chapters": build_bilibili_chapters(proj, bundle["line_timings"]),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def start_nle_export_job(
    project: dict[str, Any],
    target: str = "premiere",
    resolution: str = "720p",
    fps: int = 24,
    start_line: int | None = None,
    end_line: int | None = None,
    include_sfx: bool = True,
    include_bgm: bool = True,
    include_tts: bool = False,
    include_video_inserts: bool = True,
) -> dict[str, Any]:
    """Start an asynchronous NLE package export job sharing the same single-job mutual exclusion lock."""
    proj_sliced = _slice_project_for_export(project, start_line=start_line, end_line=end_line)
    tgt_label = "剪映草稿包" if str(target or "").lower() == "jianying" else "PR FCP7 XML 工程包"
    job_id = "nle_" + secrets.token_hex(5)
    job_rec = {
        "job_id": job_id,
        "status": "running",
        "progress": 2,
        "message": f"正在准备生成 {tgt_label}…",
        "result": None,
        "error": "",
        "started_at": time.time(),
    }
    with _JOBS_LOCK:
        for existing in _EXPORT_JOBS.values():
            if existing.get("status") == "running":
                raise RuntimeError("已有导出任务正在进行中，请等待当前任务完成后再发起新任务。")
        _EXPORT_JOBS[job_id] = job_rec
        if len(_EXPORT_JOBS) > _MAX_RETAINED_JOBS:
            oldest = sorted(_EXPORT_JOBS.items(), key=lambda kv: kv[1].get("started_at", 0))[:5]
            for k, _ in oldest:
                if _EXPORT_JOBS[k].get("status") != "running":
                    _EXPORT_JOBS.pop(k, None)

    def _worker() -> None:
        try:
            res = export_nle_package_sync(
                proj_sliced,
                target=target,
                resolution=resolution,
                fps=fps,
                include_sfx=include_sfx,
                include_bgm=include_bgm,
                include_tts=include_tts,
                include_video_inserts=include_video_inserts,
                progress_cb=lambda pct, msg: _update_job(job_id, progress=pct, message=msg),
            )
            _update_job(job_id, status="done", progress=100, message=f"{tgt_label} 导出完成！", result=res)
        except Exception as exc:
            log_event("ERROR", f"NLE 导出任务失败 ({job_id}): {sanitize_log_text(str(exc))}")
            safe_msg = sanitize_log_text(humanize_error(exc, f"导出{tgt_label}"))
            _update_job(job_id, status="error", message=safe_msg, error=safe_msg)

    t = threading.Thread(target=_worker, name=f"replay_nle_{job_id}", daemon=True)
    t.start()
    return dict(job_rec)
