"""=============================================================================
[Replay 剧场工坊 · 独立存储与资产扫描模块] (`backend/replay_studio/storage_mod.py`)
=============================================================================
职责：
  - 严格限定项目工程、媒体库与配音缓存于 `config/extension_data/replay_studio/`，绝不污染 `workspace/`；
  - 全程相对路径动态解析（严禁硬编码盘符或绝对路径）；
  - 自动扫描 `extensions/replay_studio/assets/backgrounds/` 与 `assets/frames/` 预制美术图；
  - 提供只读列出与读取工作台现有跑团 Log 文档的能力（供剧场工坊一键导入）。
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime
import hashlib
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import struct
import threading
from typing import Any

from backend.replay_studio.logger_mod import REPLAY_DATA_ROOT, log_event
from backend.state import STUDIO_ROOT, WORKSPACE_DIR, normalize_resolved_path

PROJECTS_DIR = REPLAY_DATA_ROOT / "projects"
MEDIA_DIR = REPLAY_DATA_ROOT / "media"
TTS_CACHE_DIR = REPLAY_DATA_ROOT / "tts_cache"
EXPORTS_DIR = REPLAY_DATA_ROOT / "exports"
VOICE_PACKS_DIR = REPLAY_DATA_ROOT / "voice_packs"
EXT_ASSETS_DIR = STUDIO_ROOT / "extensions" / "replay_studio" / "assets"

# 前后端共用的对话框安全区四向百分比内边距（单位 %），保证 4 套预制透明框绝不撞边
FRAME_SAFE_AREAS: dict[str, dict[str, Any]] = {
    "assets/frames/frame_fantasy.png": {
        "top": 20.0, "right": 8.0, "bottom": 20.0, "left": 8.0,
        "text_mode": "light", "text_color": "#2b2117",
    },
    "assets/frames/frame_abyss.png": {
        "top": 20.0, "right": 8.0, "bottom": 20.0, "left": 8.0,
        "text_mode": "dark", "text_color": "#f1f5f9",
    },
    "assets/frames/frame_scifi.png": {
        "top": 17.0, "right": 8.5, "bottom": 17.0, "left": 8.5,
        "text_mode": "dark", "text_color": "#e0f2fe",
    },
    "assets/frames/frame_anime.png": {
        "top": 17.0, "right": 9.0, "bottom": 17.0, "left": 9.0,
        "text_mode": "light", "text_color": "#2b2438",
    },
    "classic_gold": {
        "top": 12.0, "right": 4.0, "bottom": 12.0, "left": 4.0,
        "text_mode": "dark", "text_color": "#f8fafc",
    },
    "abyss_slate": {
        "top": 12.0, "right": 4.0, "bottom": 12.0, "left": 4.0,
        "text_mode": "dark", "text_color": "#e0f2fe",
    },
    "parchment": {
        "top": 12.0, "right": 4.0, "bottom": 12.0, "left": 4.0,
        "text_mode": "light", "text_color": "#2b2117",
    },
    "cyber_glass": {
        "top": 12.0, "right": 4.0, "bottom": 12.0, "left": 4.0,
        "text_mode": "dark", "text_color": "#f3e8ff",
    },
}

_IO_LOCK = threading.RLock()
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_WIN_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac"}
_VIDEO_EXTS = {".mp4", ".webm"}
_MEDIA_EXTS = _IMAGE_EXTS | _AUDIO_EXTS | _VIDEO_EXTS
_MAX_IMAGE_UPLOAD_BYTES = 30 * 1024 * 1024
_MAX_AUDIO_UPLOAD_BYTES = 100 * 1024 * 1024
_MAX_VIDEO_UPLOAD_BYTES = 200 * 1024 * 1024
# Keep alias for backwards compatibility
_MAX_MEDIA_UPLOAD_BYTES = _MAX_IMAGE_UPLOAD_BYTES


def max_upload_bytes_for_category(category: str, ext: str = "") -> int:
    """Return max allowed upload size in bytes: video=200MB, audio=100MB, image=30MB."""
    cat = str(category or "").strip().lower()
    ext_low = str(ext or "").strip().lower()
    if cat == "video" or ext_low in _VIDEO_EXTS:
        return _MAX_VIDEO_UPLOAD_BYTES
    if cat in {"audio", "bgm", "sfx"} or ext_low in _AUDIO_EXTS:
        return _MAX_AUDIO_UPLOAD_BYTES
    return _MAX_IMAGE_UPLOAD_BYTES


def ensure_replay_dirs() -> None:
    for d in (REPLAY_DATA_ROOT, PROJECTS_DIR, MEDIA_DIR, TTS_CACHE_DIR, EXPORTS_DIR, VOICE_PACKS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _safe_project_path(project_id: str) -> Path:
    pid = str(project_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(pid) or pid.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES:
        raise ValueError("非法的项目编号")
    ensure_replay_dirs()
    cand = PROJECTS_DIR / f"{pid}.json"
    resolved = normalize_resolved_path(cand)
    base = normalize_resolved_path(PROJECTS_DIR)
    if not resolved.is_relative_to(base):
        raise ValueError("路径越界拦截")
    return resolved


def _safe_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def list_projects() -> list[dict[str, Any]]:
    ensure_replay_dirs()
    out: list[dict[str, Any]] = []
    with _IO_LOCK:
        for fp in sorted(PROJECTS_DIR.glob("*.json"), key=_safe_mtime, reverse=True):
            try:
                mt = fp.stat().st_mtime
                data = json.loads(fp.read_text(encoding="utf-8"))
                out.append(
                    {
                        "id": fp.stem,
                        "title": str(data.get("title") or fp.stem),
                        "updated_at": str(data.get("updated_at") or datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M")),
                        "line_count": len(data.get("lines") or []),
                        "scene_count": len(data.get("scenes") or []),
                        "character_count": len(data.get("characters") or {}),
                    }
                )
            except FileNotFoundError:
                continue
            except Exception as exc:
                log_event("WARNING", f"跳过损坏项目文件 {fp.name}: {exc}")
    return out


def load_project(project_id: str) -> dict[str, Any] | None:
    fp = _safe_project_path(project_id)
    if not fp.is_file():
        return None
    with _IO_LOCK:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log_event("WARNING", f"读取损坏项目文件 {fp.name}: {exc}")
            return None
    if not isinstance(data, dict):
        log_event("WARNING", f"跳过非字典格式项目文件 {fp.name}")
        return None
    return data


def save_project(project_data: dict[str, Any]) -> dict[str, Any]:
    ensure_replay_dirs()
    pid = str(project_data.get("id") or "").strip()
    if not pid or not _SAFE_ID_RE.fullmatch(pid):
        pid = "proj_" + secrets.token_hex(4)
    elif pid.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES:
        pid = f"proj_{pid}"
    fp = _safe_project_path(pid)
    payload = dict(project_data)
    payload["id"] = pid
    payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _IO_LOCK:
        tmp = fp.with_name(f".{fp.name}.{secrets.token_hex(4)}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            last_exc: Exception | None = None
            for attempt in range(5):
                try:
                    os.replace(tmp, fp)
                    last_exc = None
                    break
                except (PermissionError, OSError) as exc:
                    last_exc = exc
                    if attempt < 4:
                        import time

                        time.sleep(0.015 * (attempt + 1))
            if last_exc is not None:
                raise last_exc
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    log_event("INFO", f"保存剧场工程 {pid}（台词 {len(payload.get('lines') or [])} 条）")
    return {"id": pid, "updated_at": payload["updated_at"]}


def delete_project(project_id: str) -> bool:
    fp = _safe_project_path(project_id)
    with _IO_LOCK:
        if fp.is_file():
            fp.unlink()
            log_event("INFO", f"删除剧场工程 {project_id}")
            return True
    return False


_BUILTIN_ASSET_LABELS: dict[str, tuple[str, str]] = {
    "frame_fantasy": ("西幻羊皮纸卷轴框", ""),
    "frame_abyss": ("深渊石刻微光框", ""),
    "frame_scifi": ("科幻全息终端框", ""),
    "frame_anime": ("二次元星光框", ""),
    "bg_desert": ("金色沙漠", "desert"),
    "bg_tavern": ("温暖酒馆", "tavern"),
    "bg_forest": ("迷雾森林", "forest"),
    "bg_ruins": ("地下遗迹", "ruins"),
    "bg_snow": ("雪山之巅", "snow"),
    "bg_city": ("微雨都市", "town"),
    "sfx_dice_roll": ("骰子滚动", "dice"),
    "sfx_crit_success": ("大成功星光", "crit_success"),
    "sfx_crit_fail": ("大失败警报", "crit_fail"),
    "sfx_page_turn": ("翻页提示", "ui"),
    "sfx_shock": ("震惊冲击", "emotion"),
    "sfx_scene_whoosh": ("转场呼啸", "scene"),
    "sfx_hit": ("战斗打击", "combat"),
    "sfx_chime": ("清脆提示音", "ui"),
    "fx_dice_roll": ("掷骰旋转动效", "dice"),
    "fx_explosion": ("过载星爆动效", "fx"),
    "fx_crit_sparkle": ("大成功星芒动效", "crit_success"),
    "fx_slash_lightning": ("风雷斩击动效", "fx"),
    "fx_fire_burst": ("炎弹烈焰特效", "fx"),
    "fx_heal_aura": ("治愈星光特效", "fx"),
    "fx_shock_mark": ("震惊符号贴纸", "emotion"),
    "fx_sweat_drop": ("冷汗符号贴纸", "emotion"),
}


def scan_builtin_assets() -> dict[str, list[dict[str, str]]]:
    """Auto-scan `extensions/replay_studio/assets/{backgrounds,frames,sfx,fx}/` with friendly Chinese names."""
    result: dict[str, list[dict[str, str]]] = {"backgrounds": [], "frames": [], "sfx": [], "fx": []}
    allowed_map = {"backgrounds": _IMAGE_EXTS, "frames": _IMAGE_EXTS, "sfx": _AUDIO_EXTS, "fx": _IMAGE_EXTS}
    for folder_key in ("backgrounds", "frames", "sfx", "fx"):
        target_dir = EXT_ASSETS_DIR / folder_key
        if not target_dir.is_dir():
            continue
        exts = allowed_map[folder_key]
        for fp in sorted(target_dir.iterdir()):
            if not fp.is_file() or fp.suffix.lower() not in exts:
                continue
            rel_path = f"assets/{folder_key}/{fp.name}"
            friendly, theme_hint = _BUILTIN_ASSET_LABELS.get(fp.stem.lower(), (fp.stem, ""))
            result[folder_key].append(
                {
                    "id": fp.stem,
                    "name": friendly,
                    "theme_hint": theme_hint,
                    "rel_path": rel_path,
                    "ext": fp.suffix.lower(),
                }
            )
    return result


def save_uploaded_media(category: str, filename: str, data_url: str) -> dict[str, Any]:
    """Store user-uploaded portrait/background/BGM asset inside isolated `config/extension_data/replay_studio/media/`."""
    ensure_replay_dirs()
    cat = re.sub(r"[^a-z0-9_-]", "", str(category or "misc").lower()) or "misc"
    if cat not in {"portraits", "backgrounds", "frames", "audio", "bgm", "sfx", "cg", "overlays", "video", "misc"}:
        cat = "misc"
    raw_b64 = str(data_url or "")
    if "," in raw_b64 and raw_b64.startswith("data:"):
        header, b64_part = raw_b64.split(",", 1)
    else:
        header, b64_part = "", raw_b64
    b64_clean = b64_part.strip()
    if not b64_clean:
        raise ValueError("上传的媒体文件不能为空")
    ext_hint = Path(str(filename or "")).suffix.lower()
    if ext_hint not in _MEDIA_EXTS:
        if "flac" in header:
            ext_hint = ".flac"
        elif "m4a" in header or "audio/mp4" in header:
            ext_hint = ".m4a"
        elif "aac" in header:
            ext_hint = ".aac"
        elif "mpeg" in header or "mp3" in header:
            ext_hint = ".mp3"
        elif "wav" in header:
            ext_hint = ".wav"
        elif "ogg" in header:
            ext_hint = ".ogg"
        elif "video/mp4" in header:
            ext_hint = ".mp4"
        elif "webm" in header:
            ext_hint = ".webm"
    max_lim = max_upload_bytes_for_category(cat, ext_hint)
    max_b64_len = (max_lim * 4) // 3 + 128
    if len(b64_clean) > max_b64_len:
        raise ValueError(f"单个媒体文件超过 {max_lim // (1024 * 1024)}MB 限制")
    try:
        raw_bytes = base64.b64decode(b64_clean, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("媒体数据 Base64 格式损坏或无效") from exc
    if not raw_bytes:
        raise ValueError("上传的媒体文件不能为空 (0 字节)")
    if len(raw_bytes) > max_lim:
        raise ValueError(f"单个媒体文件超过 {max_lim // (1024 * 1024)}MB 限制")

    ext = Path(str(filename or "asset.png")).suffix.lower()
    if ext not in _MEDIA_EXTS:
        if "png" in header:
            ext = ".png"
        elif "jpeg" in header or "jpg" in header:
            ext = ".jpg"
        elif "webp" in header:
            ext = ".webp"
        elif "flac" in header:
            ext = ".flac"
        elif "m4a" in header or "audio/mp4" in header:
            ext = ".m4a"
        elif "aac" in header:
            ext = ".aac"
        elif "mpeg" in header or "mp3" in header:
            ext = ".mp3"
        elif "wav" in header:
            ext = ".wav"
        elif "ogg" in header:
            ext = ".ogg"
        elif "mp4" in header:
            ext = ".mp4"
        elif "webm" in header:
            ext = ".webm"
        else:
            raise ValueError(f"不支持的媒体文件后缀: {ext or '未知'}")

    if ext in _IMAGE_EXTS:
        detected = _detect_image_ext(raw_bytes, ext)
        if not detected:
            raise ValueError("上传的图片文件内容无效或与扩展名不符（魔数校验未通过）")
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw_bytes)) as _chk_im:
                _chk_im.verify()
        except Exception as exc:
            raise ValueError("上传的图片文件已损坏或无法解析") from exc
        ext = detected

    stem = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "_", Path(str(filename or "asset")).stem)[:40] or "asset"
    save_name = f"{stem}_{secrets.token_hex(3)}{ext}"
    cat_dir = MEDIA_DIR / cat
    cat_dir.mkdir(parents=True, exist_ok=True)
    target = cat_dir / save_name
    with _IO_LOCK:
        target.write_bytes(raw_bytes)
    rel_key = f"{cat}/{save_name}"
    log_event("INFO", f"已存入独立媒体库: {rel_key} ({len(raw_bytes)} B)")
    return {"media_key": rel_key, "name": stem, "category": cat, "size_bytes": len(raw_bytes)}


def save_uploaded_media_file(category: str, filename: str, src_tmp_path: Path, size_bytes: int) -> dict[str, Any]:
    """Validate and atomically move a streamed multipart upload into isolated `MEDIA_DIR/{cat}/` (zero Base64 bloat)."""
    ensure_replay_dirs()
    cat = re.sub(r"[^a-z0-9_-]", "", str(category or "misc").lower()) or "misc"
    if cat not in {"portraits", "backgrounds", "frames", "audio", "bgm", "sfx", "cg", "overlays", "video", "misc"}:
        cat = "misc"
    ext = Path(str(filename or "")).suffix.lower()
    if ext not in _MEDIA_EXTS:
        raise ValueError(f"不支持的媒体文件后缀: {ext or '未知'}")
    if size_bytes <= 0:
        raise ValueError("上传的媒体文件不能为空 (0 字节)")
    max_lim = max_upload_bytes_for_category(cat, ext)
    if size_bytes > max_lim:
        raise ValueError(f"单个媒体文件超过 {max_lim // (1024 * 1024)}MB 限制")

    if ext in _IMAGE_EXTS:
        raw_head = src_tmp_path.read_bytes()
        detected = _detect_image_ext(raw_head, ext)
        if not detected:
            raise ValueError("上传的图片文件内容无效或与扩展名不符（魔数校验未通过）")
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw_head)) as _chk_im:
                _chk_im.verify()
        except Exception as exc:
            raise ValueError("上传的图片文件已损坏或无法解析") from exc
        ext = detected

    stem = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "_", Path(str(filename or "asset")).stem)[:40] or "asset"
    save_name = f"{stem}_{secrets.token_hex(3)}{ext}"
    cat_dir = MEDIA_DIR / cat
    cat_dir.mkdir(parents=True, exist_ok=True)
    target = cat_dir / save_name
    with _IO_LOCK:
        os.replace(src_tmp_path, target)
    rel_key = f"{cat}/{save_name}"
    log_event("INFO", f"已流式存入独立媒体库: {rel_key} ({size_bytes} B)")
    return {"media_key": rel_key, "name": stem, "category": cat, "size_bytes": size_bytes}


def _detect_image_ext(raw_bytes: bytes, orig_ext: str = "") -> str:
    """Detect real image extension via magic bytes (blocks spoofed non-images & handles extensionless QQ cache files)."""
    if len(raw_bytes) >= 8 and raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if len(raw_bytes) >= 3 and raw_bytes[:3] == b"\xff\xd8\xff":
        return ".jpeg" if orig_ext == ".jpeg" else ".jpg"
    if len(raw_bytes) >= 6 and raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return ".webp"
    if len(raw_bytes) >= 26 and raw_bytes[:2] == b"BM":
        bmp_size = struct.unpack_from("<I", raw_bytes, 2)[0]
        dib_size = struct.unpack_from("<I", raw_bytes, 14)[0]
        if bmp_size == len(raw_bytes) and dib_size in (12, 40, 52, 56, 108, 124):
            return ".bmp"
    return ""


def import_local_image_to_media(
    src_path: Path | str,
    category: str = "cg",
    display_name: str = "",
) -> dict[str, Any] | None:
    """Copy a validated local image into isolated `MEDIA_DIR/{cg,overlays}/` with SHA256 dedup.
    Returns strictly sanitized relative descriptor `{"kind", "file", "label"}` with zero absolute path leak."""
    raw_s = str(src_path or "").strip()
    if not raw_s:
        return None
    try:
        src = Path(raw_s)
        if src.is_symlink() or not src.is_file():
            return None
        fsize = src.stat().st_size
        if fsize <= 0 or fsize > _MAX_MEDIA_UPLOAD_BYTES:
            return None
        raw_bytes = src.read_bytes()
    except OSError:
        return None

    ext = _detect_image_ext(raw_bytes, src.suffix.lower())
    if not ext or ext not in _IMAGE_EXTS:
        return None

    cat = "overlays" if str(category or "").strip().lower() in ("overlay", "overlays") else "cg"
    ensure_replay_dirs()
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    save_name = f"{digest}{ext}"
    cat_dir = MEDIA_DIR / cat
    target = cat_dir / save_name
    with _IO_LOCK:
        cat_dir.mkdir(parents=True, exist_ok=True)
        if not target.is_file():
            target.write_bytes(raw_bytes)

    raw_lbl = str(display_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    raw_lbl = re.sub(r"^[A-Za-z]:", "", raw_lbl)
    raw_lbl = re.sub(r"[\x00-\x1f<>:\"/\\|?*]+", "", raw_lbl).strip()
    if raw_lbl:
        label = Path(raw_lbl).stem[:36].strip() or raw_lbl[:36].strip()
    else:
        label = "动图表情" if cat == "overlays" else "插图"
    return {
        "kind": "cg" if cat == "cg" else "overlay",
        "file": f"{cat}/{save_name}",
        "label": label,
    }


def _has_unsafe_path_part(norm: str) -> bool:
    if not norm or "\x00" in norm or re.match(r"^[A-Za-z]:", norm):
        return True
    parts = Path(norm).parts
    if not parts or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return True
    return False


def _has_symlink_segment(base_dir: Path, parts: tuple[str, ...]) -> bool:
    cur = base_dir
    for pt in parts:
        cur = cur / pt
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
    return False


_MEDIA_DIR_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("overlays", ("overlays", "overlay", "fx", "vfx", "sticker", "stickers", "特效", "贴纸", "透明", "动效")),
    ("backgrounds", ("backgrounds", "background", "bg", "scene", "scenes", "背景", "场景")),
    ("frames", ("frames", "frame", "ui", "对话框", "边框")),
    ("portraits", ("portraits", "portrait", "char", "chars", "character", "sprite", "sprites", "立绘", "角色", "差分")),
    ("bgm", ("bgm", "music", "ost", "音乐", "配乐", "背景音", "曲")),
    ("sfx", ("sfx", "se", "sound", "sounds", "音效", "效果音")),
    ("video", ("video", "videos", "vid", "视频", "插播")),
    ("cg", ("cg", "illust", "插图", "插画")),
)

_SFX_NAME_HINTS = ("sfx", "se_", "_se", "hit", "click", "boom", "whoosh", "roll", "dice", "chime", "alert", "turn", "音效", "打击", "警报", "提示", "翻页", "爆", "枪", "剑", "斩")
_BGM_NAME_HINTS = ("bgm", "music", "ost", "theme", "loop", "音乐", "配乐", "雨", "夜", "曲", "歌", "钢琴", "交响")
_BG_NAME_HINTS = ("bg_", "background", "背景", "场景", "酒馆", "沙漠", "森林", "遗迹", "雪山", "都市")
_FRAME_NAME_HINTS = ("frame_", "对话框", "边框")
_FX_NAME_HINTS = ("fx_", "overlay", "sticker", "特效", "贴纸", "动效", "光效", "爆炸", "斩击", "治愈", "震惊", "冷汗")
_PORTRAIT_NAME_HINTS = ("portrait", "sprite", "立绘", "差分")


def classify_local_media(rel_parts: tuple[str, ...], stem: str, ext: str, size_bytes: int = 0) -> str:
    """Classify a local file into one canonical media category with zero drops."""
    ext_low = ext.lower()
    dir_parts = [p.lower() for p in rel_parts[:-1]]
    stem_low = stem.lower()

    # 1) Exact or keyword match against directory segments (deepest segment first)
    for d in reversed(dir_parts):
        for cat, kws in _MEDIA_DIR_KEYWORDS:
            if d == cat:
                return cat
        for cat, kws in _MEDIA_DIR_KEYWORDS:
            if any(kw in d for kw in kws):
                # Avoid misclassifying e.g. audio inside a "bg" folder
                if ext_low in _AUDIO_EXTS and cat not in ("bgm", "sfx"):
                    continue
                if ext_low in _VIDEO_EXTS and cat != "video":
                    continue
                if ext_low in _IMAGE_EXTS and cat in ("bgm", "sfx", "video"):
                    continue
                return cat

    # 2) Extension + filename keywords + size fallback (handles root-level or misc/audio files)
    if ext_low in _VIDEO_EXTS:
        return "video"
    if ext_low in _AUDIO_EXTS:
        if any(k in stem_low for k in _SFX_NAME_HINTS):
            return "sfx"
        if any(k in stem_low for k in _BGM_NAME_HINTS):
            return "bgm"
        if ext_low in (".mp3", ".ogg", ".flac", ".m4a", ".aac") or size_bytes >= 512 * 1024:
            return "bgm"
        return "sfx"
    if ext_low in _IMAGE_EXTS:
        if any(k in stem_low for k in _FRAME_NAME_HINTS):
            return "frames"
        if any(k in stem_low for k in _BG_NAME_HINTS):
            return "backgrounds"
        if any(k in stem_low for k in _FX_NAME_HINTS):
            return "overlays"
        if any(k in stem_low for k in _PORTRAIT_NAME_HINTS):
            return "portraits"
        return "cg"
    return "cg"


def resolve_media_filepath(media_key: str) -> Path:
    """Resolve an isolated media asset OR whitelisted builtin `assets/*` to a validated Path."""
    norm = str(media_key or "").strip().replace("\\", "/").lstrip("/")
    if _has_unsafe_path_part(norm):
        raise ValueError("非法媒体标识")
    parts = Path(norm).parts

    if len(parts) == 3 and parts[0] == "assets" and parts[1] in ("frames", "backgrounds", "sfx", "fx"):
        if _has_symlink_segment(EXT_ASSETS_DIR, parts[1:]):
            raise ValueError("非法媒体标识")
        base = normalize_resolved_path(EXT_ASSETS_DIR / parts[1])
        cand = normalize_resolved_path(EXT_ASSETS_DIR / parts[1] / parts[2])
        allowed = _AUDIO_EXTS if parts[1] == "sfx" else _IMAGE_EXTS
        if not cand.is_relative_to(base) or not cand.is_file() or cand.suffix.lower() not in allowed:
            raise FileNotFoundError("预制素材不存在")
        return cand
    if len(parts) == 4 and parts[0] == "assets" and parts[1] == "demo_portraits":
        if _has_symlink_segment(EXT_ASSETS_DIR, parts[1:]):
            raise ValueError("非法媒体标识")
        base = normalize_resolved_path(EXT_ASSETS_DIR / "demo_portraits")
        cand = normalize_resolved_path(EXT_ASSETS_DIR / "demo_portraits" / parts[2] / parts[3])
        if not cand.is_relative_to(base) or not cand.is_file() or cand.suffix.lower() not in _IMAGE_EXTS:
            raise FileNotFoundError("测试差分立绘不存在")
        return cand
    if 1 <= len(parts) <= 4 and parts[0] != "assets":
        if _has_symlink_segment(MEDIA_DIR, parts):
            raise ValueError("非法媒体标识")
        base = normalize_resolved_path(MEDIA_DIR)
        cand = normalize_resolved_path(MEDIA_DIR.joinpath(*parts))
        if not cand.is_relative_to(base) or not cand.is_file() or cand.suffix.lower() not in _MEDIA_EXTS:
            raise FileNotFoundError("媒体文件不存在")
        return cand
    raise ValueError("非法媒体标识")


def read_media_as_data_url(media_key: str) -> dict[str, Any]:
    """Read an isolated media asset OR whitelisted builtin `assets/{frames,backgrounds}/*` as a Base64 data URL (100% CSP-safe)."""
    norm = str(media_key or "").strip().replace("\\", "/").lstrip("/")
    cand = resolve_media_filepath(norm)
    ext_low = cand.suffix.lower()
    mime_map = {
        ".webp": "image/webp",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
    }
    mime = mime_map.get(ext_low) or mimetypes.guess_type(cand.name)[0] or "application/octet-stream"
    b64 = base64.b64encode(cand.read_bytes()).decode("ascii")
    return {"media_key": norm, "mime": mime, "data_url": f"data:{mime};base64,{b64}"}


def list_uploaded_media() -> list[dict[str, Any]]:
    """Recursively list user/local media files under `MEDIA_DIR` (up to depth 4) with smart canonical classification."""
    ensure_replay_dirs()
    out: list[dict[str, Any]] = []
    base = normalize_resolved_path(MEDIA_DIR)
    with _IO_LOCK:
        candidates: list[tuple[float, Path, tuple[str, ...]]] = []
        for root_dir, dirnames, filenames in os.walk(MEDIA_DIR, followlinks=False):
            rel_root = Path(root_dir).relative_to(MEDIA_DIR)
            # Prune hidden dirs, symlinks, and depth >= 4
            if len(rel_root.parts) >= 3:
                dirnames[:] = []
            else:
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not d.startswith(".") and not (Path(root_dir) / d).is_symlink()
                )
            for fname in filenames:
                if fname.startswith("."):
                    continue
                fp = Path(root_dir) / fname
                if fp.is_symlink() or not fp.is_file():
                    continue
                ext = fp.suffix.lower()
                if ext not in _MEDIA_EXTS:
                    continue
                try:
                    resolved = normalize_resolved_path(fp)
                    if not resolved.is_relative_to(base):
                        continue
                    rel_parts = rel_root.parts + (fname,)
                    if len(rel_parts) > 4:
                        continue
                    candidates.append((fp.stat().st_mtime, fp, rel_parts))
                except OSError:
                    continue

        candidates.sort(key=lambda item: item[0], reverse=True)
        for _mt, fp, rel_parts in candidates[:200]:
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            rel_key = "/".join(rel_parts)
            folder_cat = rel_parts[0] if len(rel_parts) >= 2 else "misc"
            ext = fp.suffix.lower()
            canon_cat = classify_local_media(rel_parts, fp.stem, ext, sz)
            out.append(
                {
                    "media_key": rel_key,
                    "name": fp.stem,
                    "category": folder_cat,
                    "canonical_category": canon_cat,
                    "source": "local",
                    "ext": ext,
                    "size_bytes": sz,
                }
            )
    return out


def delete_uploaded_media(media_key: str) -> bool:
    """Safely delete a user-uploaded media file under isolated `MEDIA_DIR` only (never builtin assets)."""
    norm = str(media_key or "").strip().replace("\\", "/").lstrip("/")
    if _has_unsafe_path_part(norm):
        raise ValueError("非法媒体标识")
    parts = Path(norm).parts
    if not (1 <= len(parts) <= 4) or parts[0] == "assets" or _has_symlink_segment(MEDIA_DIR, parts):
        raise ValueError("非法媒体标识")
    base = normalize_resolved_path(MEDIA_DIR)
    cand = normalize_resolved_path(MEDIA_DIR.joinpath(*parts))
    if not cand.is_relative_to(base):
        raise ValueError("路径越界拦截")
    with _IO_LOCK:
        if cand.is_file():
            cand.unlink()
            log_event("INFO", f"已从独立媒体库删除: {norm}")
            return True
    return False


def list_workspace_logs_readonly() -> list[dict[str, Any]]:
    """Read-only listing of TRPG log files in `workspace/logs` (zero writes to workspace!)."""
    logs_dir = WORKSPACE_DIR / "logs"
    if not logs_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    base = normalize_resolved_path(logs_dir)
    for fp in sorted(logs_dir.rglob("*"), key=lambda p: p.stat().st_mtime if p.is_file() else 0, reverse=True):
        if not fp.is_file() or fp.suffix.lower() not in {".md", ".txt"}:
            continue
        try:
            rel = normalize_resolved_path(fp).relative_to(base).as_posix()
        except ValueError:
            continue
        out.append(
            {
                "rel_path": rel,
                "name": fp.name,
                "size_bytes": fp.stat().st_size,
                "updated_at": datetime.fromtimestamp(fp.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            }
        )
        if len(out) >= 80:
            break
    return out


def _trim_incomplete_utf8_tail(data: bytes) -> bytes:
    """Trim 1-3 trailing bytes only if they form an incomplete multi-byte UTF-8 sequence."""
    if not data:
        return data
    n = len(data)
    cont = 0
    while cont < 3 and cont < n and (data[n - 1 - cont] & 0xC0) == 0x80:
        cont += 1
    if cont < n:
        lead_idx = n - 1 - cont
        b = data[lead_idx]
        if (b & 0xE0) == 0xC0:
            need = 2
        elif (b & 0xF0) == 0xE0:
            need = 3
        elif (b & 0xF8) == 0xF0:
            need = 4
        else:
            return data
        if cont + 1 < need:
            return data[:lead_idx]
    return data


def read_workspace_log_readonly(rel_path: str) -> str:
    """Read-only fetch of a single `.md`/`.txt`/`.docx` TRPG log file under `workspace/logs` (max 15MB for docx, 2MB for text, no symlinks)."""
    norm = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    rel_parts = Path(norm).parts
    if not norm or any(pt in (".", "..") for pt in rel_parts):
        raise ValueError("非法的团记路径")
    logs_raw_base = WORKSPACE_DIR / "logs"
    cur_check = logs_raw_base
    for pt in rel_parts:
        cur_check = cur_check / pt
        if cur_check.is_symlink():
            raise ValueError("安全拦截：禁止读取符号链接团记")
    logs_base = normalize_resolved_path(logs_raw_base)
    cand = normalize_resolved_path(logs_raw_base / norm)
    if not cand.is_relative_to(logs_base) or not cand.is_file():
        raise FileNotFoundError("团记文档不存在")
    ext_low = cand.suffix.lower()
    if ext_low == ".docx":
        if cand.stat().st_size > 15 * 1024 * 1024:
            raise ValueError("团记 .docx 超过 15MB 安全读取上限")
        from backend.doc_ingestor import _extract_docx

        return _extract_docx(cand)[:800_000]
    if ext_low not in {".md", ".txt"}:
        raise ValueError("仅支持只读导入 .md / .txt / .docx 格式的团记文档")
    max_bytes = 2 * 1024 * 1024
    with cand.open("rb") as fp:
        raw_bytes = fp.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raw_bytes = _trim_incomplete_utf8_tail(raw_bytes[:max_bytes])
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw_bytes.decode("gb18030")
        except UnicodeDecodeError:
            text = raw_bytes.decode("utf-8", errors="replace")
    return text[:800_000]
