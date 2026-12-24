"""=============================================================================
【乐高开关与安全沙盒扩展仓 · EXTENSION MANAGER】(`backend/extension_manager.py`)
=============================================================================
设计目标（对应「分房通电改造 · 办法 3」）：
  1. 保住 ~28 MB 苗条主程序与清爽界面：核心四板块常驻，周边小工具可一键开关，未来大型新模块（如「🎬 Replay 剧场工坊」）
     支持离线直接拖入 `.zip` 扩展包安装（彻底避开国内连外网在线下载卡死的痛点）；
  2. 版本配对体检（防“新插座插旧插头”）：安装与启动时自动校验 `manifest.json` 的 `min_app_version` / `max_app_version`；
  3. 零 RCE / 零同源越权安全铁笼：
     - 压缩包流式限额解压（单包 ≤ 64MB、解压总计 ≤ 128MB、单文件 ≤ 32MB、文件数 ≤ 400），严防 Zip Bomb；
     - 严格静态前端白名单后缀，一票否决 `.py/.exe/.dll/.bat/.cmd/.ps1/.vbs/.cs/.svg/.lnk` 等可执行或高危文件及软链接；
     - 扩展界面运行于无 `allow-same-origin` 的独立不透明源沙盒 `<iframe sandbox="allow-scripts">`，响应头强制
       `CSP: sandbox allow-scripts; connect-src 'none'`，无法读取主程序 `X-Studio-Token`，仅能通过受控 `postMessage` 读取脱敏跑团快照。
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
import zipfile
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from backend.logger_setup import get_block_logger
from backend.state import ACTIVE_SESSION, CONFIG_DIR, STUDIO_ROOT, WORKSPACE_DIR, normalize_resolved_path, save_json_file
from backend.version_info import APP_VERSION, parse_semver_tuple
from backend.worker_supervisor import WORKER_SUPERVISOR

log = get_block_logger("about")

EXTENSIONS_DIR = STUDIO_ROOT / "extensions"
EXTENSION_DATA_DIR = CONFIG_DIR / "extension_data"
EXTENSIONS_STATE_FILE = CONFIG_DIR / "extensions_state.json"
_EXT_LOCK = threading.RLock()
_EXT_LIST_CACHE_TS: float = 0.0
_EXT_LIST_CACHE_VAL: list[dict[str, Any]] | None = None
_EXT_LIST_CACHE_TTL: float = 15.0


def invalidate_extensions_cache() -> None:
    global _EXT_LIST_CACHE_TS, _EXT_LIST_CACHE_VAL
    with _EXT_LOCK:
        _EXT_LIST_CACHE_TS = 0.0
        _EXT_LIST_CACHE_VAL = None
_MAX_EXT_STORAGE_BYTES = 2 * 1024 * 1024
_MAX_EXT_STORAGE_KEYS = 200
_MAX_EXT_ASSET_TEXT_BYTES = 4 * 1024 * 1024
_READABLE_PACKAGE_TEXT_EXTS = {".json", ".txt", ".md"}
_ICON_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}
_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_WIN_INVALID_SEG_CHARS = set('<>:"|?*')


def _is_valid_icon_image_file(fp: Path) -> bool:
    """Verify real raster image magic header (PNG/JPEG/GIF/WEBP/ICO) so corrupted/fake icon files never render broken images."""
    try:
        with fp.open("rb") as f:
            head = f.read(16)
    except OSError:
        return False
    if len(head) < 4:
        return False
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith((b"GIF87a", b"GIF89a")):
        return True
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    if head[:4] == b"\x00\x00\x01\x00":
        return True
    return False

_EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_RESERVED_EXT_IDS = {
    "block1",
    "block2",
    "block3",
    "block4",
    "blockabout",
    "about",
    "core",
    "settings",
    "api",
    "static",
    "replay",
}
_ALLOWED_ASSET_EXTS = {
    ".json",
    ".html",
    ".htm",
    ".css",
    ".js",
    ".mjs",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp3",
    ".wav",
    ".ogg",
    ".txt",
    ".md",
}
_MAX_ZIP_UPLOAD_BYTES = 64 * 1024 * 1024
_MAX_UNCOMPRESSED_TOTAL_BYTES = 128 * 1024 * 1024
_MAX_SINGLE_FILE_BYTES = 32 * 1024 * 1024
_MAX_EXTENSION_FILES = 400

DEFAULT_OPTIONAL_FEATURES: dict[str, bool] = {
    "rail_search": True,
    "rail_dice": True,
    "rail_feedback": True,
}

OPTIONAL_FEATURE_CATALOG: list[dict[str, Any]] = [
    {
        "id": "rail_search",
        "name": "左侧栏「🔍 搜索」快捷入口",
        "desc": "关闭后可隐藏左侧边栏搜索图标（你依然可以随时按 Ctrl + K 呼出全局秒搜）。",
    },
    {
        "id": "rail_dice",
        "name": "左侧栏「🎲 悬浮暗骰器」",
        "desc": "带团主持常用的 d4~d100 与匕首之心双 d12 悬浮暗骰窗；纯文字整理玩家可关闭隐藏。",
    },
    {
        "id": "rail_feedback",
        "name": "左侧栏「🛡️ 反馈与交流群」快捷图标",
        "desc": "关闭后可隐藏左栏盾牌图标（你依然可以随时在「ⓘ 关于」页打开官方交流群与反馈收集表）。",
    },
]

OFFICIAL_EXPANSION_SLOTS: list[dict[str, Any]] = [
    {
        "slot_id": "replay-studio",
        "name": "🎬 Replay 剧场演播室 & 剪映分层草稿工坊",
        "status": "slot_ready",
        "badge": "扩展槽位已就绪 · 0 MB 预留",
        "desc": "预留官方大型扩展仓位：支持读取清洗后的跑团对白、角色专属色与实时掉血/大成功时间轴，按需拖入扩展包即可激活，不给 28MB 标准绿色包增肥一兆。",
    },
]

_SANDBOX_CSP = (
    "default-src 'none'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'none'; "
    "frame-ancestors 'self'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "sandbox allow-scripts;"
)


def _load_ext_state() -> dict[str, Any]:
    with _EXT_LOCK:
        opt = dict(DEFAULT_OPTIONAL_FEATURES)
        enabled_map: dict[str, bool] = {}
        if EXTENSIONS_STATE_FILE.is_file():
            try:
                raw = json.loads(EXTENSIONS_STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw_opt = raw.get("optional_features")
                    if isinstance(raw_opt, dict):
                        for k in DEFAULT_OPTIONAL_FEATURES:
                            if k in raw_opt:
                                opt[k] = bool(raw_opt[k])
                    raw_en = raw.get("enabled_extensions")
                    if isinstance(raw_en, dict):
                        for k, v in raw_en.items():
                            if isinstance(k, str) and _EXT_ID_RE.fullmatch(k):
                                enabled_map[k] = bool(v)
            except Exception:
                pass
        return {"optional_features": opt, "enabled_extensions": enabled_map}


def _save_ext_state(state_obj: dict[str, Any]) -> None:
    with _EXT_LOCK:
        EXTENSIONS_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = EXTENSIONS_STATE_FILE.with_name(
            f"{EXTENSIONS_STATE_FILE.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
        )
        tmp.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, EXTENSIONS_STATE_FILE)


def check_extension_compatibility(manifest: dict[str, Any]) -> tuple[bool, str]:
    """Verify extension manifest `min_app_version` / `max_app_version` against current `APP_VERSION`."""
    cur_t = parse_semver_tuple(APP_VERSION)
    min_v = str(manifest.get("min_app_version") or "").strip()
    max_v = str(manifest.get("max_app_version") or "").strip()
    if min_v and cur_t < parse_semver_tuple(min_v):
        return (False, f"该扩展需要工作台 v{min_v} 及以上版本（当前为 v{APP_VERSION}），请先升级主程序")
    if max_v and cur_t > parse_semver_tuple(max_v):
        return (False, f"该扩展仅适配至工作台 v{max_v}（当前为 v{APP_VERSION}），请更换新版扩展包")
    return (True, "")


_PROTECTED_EXTRA_FOLDER_RELS = {
    "workspace",
    "workspace/lore",
    "workspace/drafts",
    "workspace/characters",
    "workspace/clocks",
    "workspace/logs",
    "workspace/worldbook",
    "workspace/rulebooks",
    "workspace/rulebooks/dnd5e",
    "workspace/rulebooks/coc7th",
    "workspace/rulebooks/wuxian",
    "workspace/rulebooks/fu",
    "workspace/rulebooks/daggerheart",
    "workspace/rulebooks/writing_resources",
    "workspace/assets",
    "workspace/assets/cloud_imgs",
    "workspace/uploads_raw",
    "workspace/uploads_parsed",
    "workspace/extensions",
    "config",
    "config/extension_data",
    "extensions",
    "backend",
    "static",
}
_MAX_DECLARED_EXTRA_FOLDERS = 12
_EXTRA_FOLDER_CONTAINER_ROOTS = {"workspace", "workspace/extensions", "config", "config/extension_data"}


def _is_protected_extra_folder(low: str, ext_id: str = "") -> bool:
    """Block exact core dirs, cross-plugin dirs, and any sub-path beneath protected user dirs."""
    if low in _PROTECTED_EXTRA_FOLDER_RELS:
        return True
    eid = str(ext_id or "").strip().lower()
    if low.startswith("config/extension_data/"):
        if not eid:
            return True
        allowed = f"config/extension_data/{eid}"
        return not (low == allowed or low.startswith(allowed + "/"))
    if low.startswith("workspace/extensions/"):
        if not eid:
            return True
        allowed = f"workspace/extensions/{eid}"
        return not (low == allowed or low.startswith(allowed + "/"))
    if eid:
        asset_allowed = f"workspace/assets/ext_{eid}"
        if low == asset_allowed or low.startswith(asset_allowed + "/"):
            return False
    for prot in _PROTECTED_EXTRA_FOLDER_RELS:
        if prot not in _EXTRA_FOLDER_CONTAINER_ROOTS and low.startswith(prot + "/"):
            return True
    return False


def _normalize_declared_extra_folders(raw_folders: Any, ext_id: str = "") -> list[str]:
    """Validate optional manifest `extra_folders` / `data_folders` entries (strictly relative inside workspace/ or config/extension_data/)."""
    if not isinstance(raw_folders, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_folders:
        if not isinstance(item, str):
            continue
        norm = item.strip().replace("\\", "/").strip("/")
        if not norm or ":" in norm or len(norm) > 120:
            continue
        parts = Path(norm).parts
        if len(parts) < 2:
            continue
        if any(pt in (".", "..") or pt.startswith(".") for pt in parts):
            continue
        if any(
            pt.endswith((" ", "."))
            or any(ch in _WIN_INVALID_SEG_CHARS or ord(ch) < 32 for ch in pt)
            or pt.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES
            for pt in parts
        ):
            continue
        low = norm.lower()
        if _is_protected_extra_folder(low, ext_id=ext_id):
            continue
        if not (low.startswith("workspace/") or low.startswith("config/extension_data/")):
            continue
        if low not in seen:
            seen.add(low)
            out.append(norm)
        if len(out) >= _MAX_DECLARED_EXTRA_FOLDERS:
            break
    return out


def _resolve_safe_extra_folder_path(rel_path: str, ext_id: str = "") -> Path | None:
    """Resolve a declared or convention extra folder strictly inside `WORKSPACE_DIR` or `EXTENSION_DATA_DIR`."""
    norm = str(rel_path or "").strip().replace("\\", "/").strip("/")
    low = norm.lower()
    if not norm or _is_protected_extra_folder(low, ext_id=ext_id):
        return None
    if low.startswith("workspace/"):
        prefix = "workspace/"
        sub = norm[len(prefix) :]
        raw_base = WORKSPACE_DIR
        base = normalize_resolved_path(WORKSPACE_DIR)
        cand = WORKSPACE_DIR / sub
    elif low.startswith("config/extension_data/"):
        prefix = "config/extension_data/"
        sub = norm[len(prefix) :]
        raw_base = EXTENSION_DATA_DIR
        base = normalize_resolved_path(EXTENSION_DATA_DIR)
        cand = EXTENSION_DATA_DIR / sub
    else:
        return None
    sub_parts = Path(sub).parts
    if not sub or any(pt in (".", "..") or pt.startswith(".") for pt in sub_parts):
        return None
    cur_check = raw_base
    for pt in sub_parts:
        cur_check = cur_check / pt
        if cur_check.is_symlink():
            return None
    try:
        resolved = normalize_resolved_path(cand)
    except OSError:
        return None
    if not resolved.is_relative_to(base) or resolved == base:
        return None
    resolved_rel = prefix + resolved.relative_to(base).as_posix()
    if _is_protected_extra_folder(resolved_rel.lower(), ext_id=ext_id):
        return None
    return resolved


def discover_extension_extra_folders_sync(ext_id: str, manifest: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Find all existing extra folders generated by an extension (convention dirs + manifest-declared safe dirs)."""
    if not _EXT_ID_RE.fullmatch(ext_id) or ext_id in _RESERVED_EXT_IDS:
        return []
    mf = manifest
    if mf is None:
        mf_path = EXTENSIONS_DIR / ext_id / "manifest.json"
        if mf_path.is_file():
            try:
                mf = _validate_and_normalize_manifest(json.loads(mf_path.read_text(encoding="utf-8")))
            except Exception:
                mf = {}
        else:
            mf = {}

    candidates: list[str] = [
        f"config/extension_data/{ext_id}",
        f"workspace/extensions/{ext_id}",
        f"workspace/assets/ext_{ext_id}",
    ]
    for declared in (mf.get("extra_folders") or []):
        if declared not in candidates:
            candidates.append(declared)

    found: list[dict[str, Any]] = []
    seen_resolved: set[Path] = set()
    for rel in candidates:
        resolved = _resolve_safe_extra_folder_path(rel, ext_id=ext_id)
        if not resolved or not resolved.is_dir() or resolved in seen_resolved:
            continue
        seen_resolved.add(resolved)
        file_count = 0
        total_bytes = 0
        try:
            for fp in resolved.rglob("*"):
                if fp.is_file() and not fp.is_symlink():
                    file_count += 1
                    try:
                        total_bytes += fp.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        found.append(
            {
                "rel_path": rel,
                "file_count": file_count,
                "size_kb": round(total_bytes / 1024.0, 1),
            }
        )
    return found


_AI_KNOWLEDGE_ALLOWED_EXTS = {".md", ".txt"}
_AI_KNOWLEDGE_MAX_FILE_BYTES = 64 * 1024
_AI_KNOWLEDGE_PER_EXT_CHARS = 6000
_AI_KNOWLEDGE_TOTAL_CHARS = 12000


def _normalize_declared_ai_knowledge(raw_val: Any) -> list[str]:
    """Validate optional manifest `ai_knowledge` relative .md/.txt paths (up to 3, zero traversal)."""
    if not raw_val:
        return []
    raw_list = [raw_val] if isinstance(raw_val, str) else (list(raw_val) if isinstance(raw_val, list) else [])
    out: list[str] = []
    for item in raw_list:
        if not isinstance(item, str):
            continue
        rel = item.strip().replace("\\", "/")
        if not rel or rel.startswith("/") or ":" in rel or "\x00" in rel:
            continue
        parts = Path(rel).parts
        if any(pt in (".", "..") or pt.startswith(".") for pt in parts):
            continue
        if Path(rel).suffix.lower() not in _AI_KNOWLEDGE_ALLOWED_EXTS:
            continue
        if rel not in out:
            out.append(rel)
        if len(out) >= 3:
            break
    return out


def _validate_and_normalize_manifest(raw_manifest: Any) -> dict[str, Any]:
    if not isinstance(raw_manifest, dict):
        raise ValueError("manifest.json 格式无效（必须为 JSON 对象）")
    ext_id = str(raw_manifest.get("id") or "").strip().lower()
    if not _EXT_ID_RE.fullmatch(ext_id) or ext_id in _RESERVED_EXT_IDS:
        raise ValueError(f"扩展 ID「{ext_id or '空'}」不合法或与系统核心模块重名（需为 2~32 位小写字母/数字/连字符）")
    name = str(raw_manifest.get("name") or "").strip()[:48]
    if not name:
        raise ValueError("manifest.json 缺少扩展名称 (name)")
    short_label = str(raw_manifest.get("short_label") or name[:4]).strip()[:6] or "扩展"
    version = str(raw_manifest.get("version") or "1.0.0").strip()[:24]
    desc = str(raw_manifest.get("description") or "").strip()[:240]
    entry = str(raw_manifest.get("entry") or "index.html").strip().replace("\\", "/").lstrip("/")
    if not entry or ".." in Path(entry).parts or Path(entry).suffix.lower() not in {".html", ".htm"}:
        raise ValueError("manifest.json 的入口文件 (entry) 必须是相对路径下的 .html 文件")
    min_v = str(raw_manifest.get("min_app_version") or "").strip()[:24]
    max_v = str(raw_manifest.get("max_app_version") or "").strip()[:24]

    raw_icon = str(raw_manifest.get("icon") or "").strip()[:96]
    icon_val = ""
    icon_type = "default"
    if raw_icon:
        norm_ic = raw_icon.replace("\\", "/").lstrip("/")
        ic_suf = Path(norm_ic).suffix.lower()
        if ic_suf in _ICON_IMAGE_EXTS:
            ic_parts = Path(norm_ic).parts
            if norm_ic and not any(pt in (".", "..") or pt.startswith(".") for pt in ic_parts) and ":" not in norm_ic:
                icon_val = norm_ic
                icon_type = "image"
        elif not any(ch in raw_icon for ch in '<>"\'/\\') and len(raw_icon) <= 8:
            icon_val = raw_icon
            icon_type = "glyph"

    extra_folders = _normalize_declared_extra_folders(
        raw_manifest.get("extra_folders") or raw_manifest.get("data_folders"),
        ext_id=ext_id,
    )
    ai_knowledge = _normalize_declared_ai_knowledge(raw_manifest.get("ai_knowledge"))

    return {
        "id": ext_id,
        "name": name,
        "short_label": short_label,
        "version": version,
        "description": desc,
        "entry": entry,
        "icon": icon_val,
        "icon_type": icon_type,
        "min_app_version": min_v,
        "max_app_version": max_v,
        "extra_folders": extra_folders,
        "ai_knowledge": ai_knowledge,
    }


def collect_active_extension_ai_knowledge_sync() -> list[dict[str, Any]]:
    """Read-only hot-plug collector: gather built-in AI knowledge docs from enabled & compatible extensions."""
    out: list[dict[str, Any]] = []
    used_total = 0
    for ext in list_installed_extensions():
        if not ext.get("enabled") or ext.get("compatible") is False:
            continue
        rels = ext.get("ai_knowledge") or []
        if not rels:
            continue
        ext_id = str(ext.get("id") or "")
        ext_dir = EXTENSIONS_DIR / ext_id
        if not ext_dir.is_dir() or ext_dir.is_symlink():
            continue
        ext_abs = normalize_resolved_path(ext_dir)
        chunks: list[str] = []
        used_ext = 0
        for rel in rels:
            if used_ext >= _AI_KNOWLEDGE_PER_EXT_CHARS or used_total >= _AI_KNOWLEDGE_TOTAL_CHARS:
                break
            raw_cand = ext_dir / rel
            if raw_cand.is_symlink():
                continue
            try:
                resolved = normalize_resolved_path(raw_cand)
            except Exception:
                continue
            if not resolved.is_relative_to(ext_abs) or not resolved.is_file():
                continue
            if resolved.suffix.lower() not in _AI_KNOWLEDGE_ALLOWED_EXTS:
                continue
            try:
                raw_bytes = resolved.read_bytes()[:_AI_KNOWLEDGE_MAX_FILE_BYTES]
                txt = raw_bytes.decode("utf-8", errors="replace").strip()
            except OSError:
                continue
            if not txt:
                continue
            cap = min(_AI_KNOWLEDGE_PER_EXT_CHARS - used_ext, _AI_KNOWLEDGE_TOTAL_CHARS - used_total)
            if len(txt) > cap:
                txt = txt[: max(0, cap - 1)].rstrip() + "\n…"
            chunks.append(txt)
            used_ext += len(txt)
            used_total += len(txt)
        if chunks:
            merged = "\n\n".join(chunks)
            ext_name = str(ext.get("name") or ext_id)
            out.append(
                {
                    "ext_id": ext_id,
                    "ext_name": ext_name,
                    "version": str(ext.get("version") or ""),
                    "title": f"扩展插件内置知识：{ext_name}",
                    "content": merged,
                    "chars": len(merged),
                }
            )
    return out


def list_installed_extensions(force: bool = False) -> list[dict[str, Any]]:
    global _EXT_LIST_CACHE_TS, _EXT_LIST_CACHE_VAL
    now = time.monotonic()
    if not force:
        with _EXT_LOCK:
            if _EXT_LIST_CACHE_VAL is not None and (now - _EXT_LIST_CACHE_TS) < _EXT_LIST_CACHE_TTL:
                return copy.deepcopy(_EXT_LIST_CACHE_VAL)
    EXTENSIONS_DIR.mkdir(parents=True, exist_ok=True)
    st = _load_ext_state()
    enabled_map = st["enabled_extensions"]
    items: list[dict[str, Any]] = []
    for sub in sorted(EXTENSIONS_DIR.iterdir(), key=lambda p: p.name):
        if not sub.is_dir() or sub.name.startswith(".") or not _EXT_ID_RE.fullmatch(sub.name):
            continue
        mf_path = sub / "manifest.json"
        if not mf_path.is_file():
            continue
        try:
            mf = _validate_and_normalize_manifest(json.loads(mf_path.read_text(encoding="utf-8")))
            if mf["id"] != sub.name:
                continue
            sub_abs = normalize_resolved_path(sub)
            entry_fp = normalize_resolved_path(sub / mf["entry"])
            if not entry_fp.is_file() or not entry_fp.is_relative_to(sub_abs):
                continue
            icon_url = ""
            if mf.get("icon_type") == "image" and mf.get("icon"):
                ic_fp = normalize_resolved_path(sub / mf["icon"])
                if ic_fp.is_file() and ic_fp.is_relative_to(sub_abs) and _is_valid_icon_image_file(ic_fp):
                    icon_url = f"/ext-sandbox/{mf['id']}/{mf['icon']}"
                else:
                    mf["icon_type"] = "default"
                    mf["icon"] = ""
            compat_ok, compat_reason = check_extension_compatibility(mf)
            is_enabled = bool(enabled_map.get(mf["id"], True)) and compat_ok
            total_bytes = sum(fp.stat().st_size for fp in sub.rglob("*") if fp.is_file())
            storage_fp = EXTENSION_DATA_DIR / f"{mf['id']}.json"
            storage_kb = round(storage_fp.stat().st_size / 1024.0, 1) if storage_fp.is_file() else 0.0
            extra_folder_items = discover_extension_extra_folders_sync(mf["id"], mf)
            items.append(
                {
                    **mf,
                    "icon_url": icon_url,
                    "enabled": is_enabled,
                    "compatible": compat_ok,
                    "compat_message": compat_reason,
                    "size_kb": round(total_bytes / 1024.0, 1),
                    "storage_kb": storage_kb,
                    "extra_folder_items": extra_folder_items,
                    "sandbox_url": f"/ext-sandbox/{mf['id']}/{mf['entry']}",
                }
            )
        except Exception as exc:
            log.warning("跳过损坏的扩展目录 %s: %s", sub.name, exc)
    with _EXT_LOCK:
        _EXT_LIST_CACHE_VAL = items
        _EXT_LIST_CACHE_TS = time.monotonic()
    return copy.deepcopy(items)


def _is_macos_zip_junk(filename: str) -> bool:
    norm = filename.replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = norm.split("/")
    if parts[0] == "__MACOSX" or any(pt == "__MACOSX" for pt in parts):
        return True
    if parts[-1] == ".DS_Store" or parts[-1].startswith("._"):
        return True
    return False


def install_extension_zip_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Validate and atomically install a local `.zip` extension package with strict anti-RCE & zip-bomb guards."""
    if not raw_bytes or len(raw_bytes) > _MAX_ZIP_UPLOAD_BYTES:
        raise ValueError(f"扩展压缩包为空或超过 {_MAX_ZIP_UPLOAD_BYTES // (1024 * 1024)}MB 上限")
    if raw_bytes[:4] != b"PK\x03\x04":
        raise ValueError("所选文件不是有效的 .zip 扩展包")

    EXTENSIONS_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        infos = [inf for inf in zf.infolist() if not inf.is_dir() and not _is_macos_zip_junk(inf.filename)]
        if not infos:
            raise ValueError("扩展包内没有任何文件")
        if len(infos) > _MAX_EXTENSION_FILES:
            raise ValueError(f"扩展包文件数量过多（上限 {_MAX_EXTENSION_FILES} 个）")

        # Detect whether all files share a single top-level wrapper directory
        norm_names = [inf.filename.replace("\\", "/").strip("/") for inf in infos]
        manifest_arc = ""
        strip_prefix = ""
        if "manifest.json" in norm_names:
            manifest_arc = "manifest.json"
        else:
            top_roots = {nm.split("/")[0] for nm in norm_names if "/" in nm}
            if len(top_roots) == 1:
                only_root = next(iter(top_roots))
                cand = f"{only_root}/manifest.json"
                if cand in norm_names:
                    manifest_arc = cand
                    strip_prefix = only_root + "/"
        if not manifest_arc:
            raise ValueError("未在压缩包根目录找到 manifest.json（请确认所选文件是工作台扩展包）")

        # Read manifest safely
        mf_info = next(inf for inf in infos if inf.filename.replace("\\", "/").strip("/") == manifest_arc)
        if mf_info.file_size > 256 * 1024:
            raise ValueError("manifest.json 体积异常")
        with zf.open(mf_info, "r") as mfp:
            mf = _validate_and_normalize_manifest(json.loads(mfp.read(262144).decode("utf-8")))

        compat_ok, compat_reason = check_extension_compatibility(mf)
        if not compat_ok:
            raise ValueError(compat_reason)

        ext_id = mf["id"]
        staging_dir = EXTENSIONS_DIR / f".staging_{ext_id}_{secrets.token_hex(4)}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        staging_abs = normalize_resolved_path(staging_dir)
        total_unpacked = 0
        upgraded_from = ""
        try:
            for inf in infos:
                # Reject symlinks inside zip
                mode_hi = (inf.external_attr >> 16) & 0o170000
                if mode_hi == 0o120000:
                    raise ValueError(f"扩展包内禁止包含符号链接: {inf.filename}")

                arc = inf.filename.replace("\\", "/").strip("/")
                if strip_prefix:
                    if not arc.startswith(strip_prefix):
                        raise ValueError(f"扩展包目录结构不一致: {arc}")
                    rel_arc = arc[len(strip_prefix) :]
                else:
                    rel_arc = arc

                if not rel_arc or ":" in rel_arc:
                    raise ValueError(f"扩展包包含非法路径: {arc}")
                rel_parts = Path(rel_arc).parts
                if any(pt in (".", "..") or pt.startswith(".") for pt in rel_parts):
                    raise ValueError(f"扩展包禁止包含隐藏文件或上级路径跳转: {rel_arc}")
                for pt in rel_parts:
                    if (
                        pt.endswith((" ", "."))
                        or any(ch in _WIN_INVALID_SEG_CHARS or ord(ch) < 32 for ch in pt)
                        or pt.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES
                    ):
                        raise ValueError(f"安全拦截：扩展包包含非法或系统保留文件名 ({rel_arc})")

                ext_low = Path(rel_arc).suffix.lower()
                if ext_low not in _ALLOWED_ASSET_EXTS:
                    raise ValueError(f"安全拦截：扩展包禁止包含「{ext_low or '无后缀'}」类型文件 ({rel_arc})")

                dst_fp = normalize_resolved_path(staging_dir / rel_arc)
                if not dst_fp.is_relative_to(staging_abs):
                    raise ValueError(f"路径越界拦截: {rel_arc}")

                dst_fp.parent.mkdir(parents=True, exist_ok=True)
                file_written = 0
                with zf.open(inf, "r") as src_stream, open(dst_fp, "wb") as out_fp:
                    while True:
                        chunk = src_stream.read(65536)
                        if not chunk:
                            break
                        file_written += len(chunk)
                        total_unpacked += len(chunk)
                        if file_written > _MAX_SINGLE_FILE_BYTES:
                            raise ValueError(f"单文件超出 {_MAX_SINGLE_FILE_BYTES // (1024 * 1024)}MB 安全上限: {rel_arc}")
                        if total_unpacked > _MAX_UNCOMPRESSED_TOTAL_BYTES:
                            raise ValueError(f"扩展包解压总大小超出 {_MAX_UNCOMPRESSED_TOTAL_BYTES // (1024 * 1024)}MB 安全上限")
                        out_fp.write(chunk)

            # Verify declared entry HTML actually exists inside extracted staging tree
            entry_check = normalize_resolved_path(staging_dir / mf["entry"])
            if not entry_check.is_file() or not entry_check.is_relative_to(staging_abs):
                raise ValueError(f"扩展包内缺少 manifest.json 声明的入口文件: {mf['entry']}")
            if mf.get("icon_type") == "image" and mf.get("icon"):
                ic_check = normalize_resolved_path(staging_dir / mf["icon"])
                if not ic_check.is_file() or not ic_check.is_relative_to(staging_abs) or not _is_valid_icon_image_file(ic_check):
                    mf["icon_type"] = "default"
                    mf["icon"] = ""

            # Rewrite normalized manifest.json cleanly
            (staging_dir / "manifest.json").write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")

            with _EXT_LOCK:
                final_dir = EXTENSIONS_DIR / ext_id
                backup_old: Path | None = None
                if final_dir.exists():
                    old_mf = final_dir / "manifest.json"
                    if old_mf.is_file():
                        try:
                            upgraded_from = str(json.loads(old_mf.read_text(encoding="utf-8")).get("version") or "")
                        except Exception:
                            upgraded_from = ""
                    backup_old = EXTENSIONS_DIR / f".old_{ext_id}_{secrets.token_hex(4)}"
                    final_dir.rename(backup_old)
                try:
                    staging_dir.rename(final_dir)
                except Exception:
                    if backup_old and backup_old.exists() and not final_dir.exists():
                        backup_old.rename(final_dir)
                    raise
                finally:
                    if backup_old and backup_old.exists():
                        shutil.rmtree(backup_old, ignore_errors=True)
                st = _load_ext_state()
                st["enabled_extensions"][ext_id] = True
                _save_ext_state(st)
                invalidate_extensions_cache()
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    log.info("已安全安装本地扩展模块: %s (%s v%s, upgraded_from=%s)", mf["name"], ext_id, mf["version"], upgraded_from or "-")
    all_exts = list_installed_extensions(force=True)
    installed = next((x for x in all_exts if x["id"] == ext_id), mf)
    if upgraded_from:
        installed = {**installed, "upgraded_from": upgraded_from}
    return installed


# ==================== HTTP Routes ====================
async def api_architecture_and_extensions_get(request: Request) -> JSONResponse:
    force_flag = str(request.query_params.get("force") or "").strip().lower() in {"1", "true", "yes"}
    st = await asyncio.to_thread(_load_ext_state)
    exts = await asyncio.to_thread(list_installed_extensions, force_flag)
    return JSONResponse(
        {
            "ok": True,
            "app_version": APP_VERSION,
            "optional_features": st["optional_features"],
            "optional_catalog": OPTIONAL_FEATURE_CATALOG,
            "official_slots": OFFICIAL_EXPANSION_SLOTS,
            "extensions": exts,
            "worker_bay": WORKER_SUPERVISOR.get_status_snapshot(),
        }
    )


def _update_optional_feature_sync(feat_id: str, enabled: bool) -> dict[str, Any]:
    with _EXT_LOCK:
        st = _load_ext_state()
        st["optional_features"][feat_id] = enabled
        _save_ext_state(st)
        return st["optional_features"]


def _set_extension_enabled_sync(ext_id: str, enabled: bool | None) -> None:
    with _EXT_LOCK:
        st = _load_ext_state()
        if enabled is None:
            st["enabled_extensions"].pop(ext_id, None)
        else:
            st["enabled_extensions"][ext_id] = enabled
        _save_ext_state(st)
        invalidate_extensions_cache()


async def api_optional_feature_toggle(request: Request) -> JSONResponse:
    body = await request.json()
    feat_id = str(body.get("feature_id") or "").strip()
    if feat_id not in DEFAULT_OPTIONAL_FEATURES:
        return JSONResponse({"ok": False, "error": f"未知的可选功能开关: {feat_id}"}, status_code=400)
    enabled = bool(body.get("enabled"))
    opt_res = await asyncio.to_thread(_update_optional_feature_sync, feat_id, enabled)
    return JSONResponse({"ok": True, "optional_features": opt_res})


async def api_extension_install_post(request: Request) -> JSONResponse:
    try:
        cl = int(request.headers.get("content-length") or "0")
    except (TypeError, ValueError):
        cl = 0
    if cl > _MAX_ZIP_UPLOAD_BYTES + 1024 * 1024:
        return JSONResponse({"ok": False, "error": "扩展包体积超过 64MB 安全限制"}, status_code=413)
    form = await request.form()
    uf = form.get("file")
    if uf is None:
        files = form.getlist("files")
        uf = files[0] if files else None
    if uf is None:
        return JSONResponse({"ok": False, "error": "请选择或拖入 .zip 扩展模块包"}, status_code=400)
    raw = await uf.read(_MAX_ZIP_UPLOAD_BYTES + 1)
    if len(raw) > _MAX_ZIP_UPLOAD_BYTES:
        return JSONResponse({"ok": False, "error": "扩展包体积超过 64MB 安全限制"}, status_code=413)
    try:
        installed = await asyncio.to_thread(install_extension_zip_bytes, raw)
        exts = await asyncio.to_thread(list_installed_extensions)
        return JSONResponse({"ok": True, "installed": installed, "extensions": exts})
    except Exception as exc:
        log.warning("安装扩展包被拦截或失败: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_extension_toggle_post(request: Request) -> JSONResponse:
    body = await request.json()
    ext_id = str(body.get("id") or "").strip().lower()
    if not _EXT_ID_RE.fullmatch(ext_id):
        return JSONResponse({"ok": False, "error": "非法的扩展 ID"}, status_code=400)
    want_enable = bool(body.get("enabled"))
    ext_dir = EXTENSIONS_DIR / ext_id
    mf_path = ext_dir / "manifest.json"
    if not mf_path.is_file():
        return JSONResponse({"ok": False, "error": "该扩展模块不存在"}, status_code=404)
    if want_enable:
        try:
            mf = _validate_and_normalize_manifest(json.loads(mf_path.read_text(encoding="utf-8")))
            compat_ok, compat_reason = check_extension_compatibility(mf)
            if not compat_ok:
                return JSONResponse({"ok": False, "error": compat_reason}, status_code=400)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"扩展清单校验失败: {exc}"}, status_code=400)

    await asyncio.to_thread(_set_extension_enabled_sync, ext_id, want_enable)
    exts = await asyncio.to_thread(list_installed_extensions)
    return JSONResponse({"ok": True, "extensions": exts})


async def api_extension_uninstall_preview_get(request: Request) -> JSONResponse:
    """Inspect storage archive and any extra folders generated by an extension before uninstalling."""
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    if not _EXT_ID_RE.fullmatch(ext_id) or ext_id in _RESERVED_EXT_IDS:
        return JSONResponse({"ok": False, "error": "非法的扩展 ID"}, status_code=400)

    def _inspect() -> dict[str, Any]:
        storage_fp = EXTENSION_DATA_DIR / f"{ext_id}.json"
        storage_kb = round(storage_fp.stat().st_size / 1024.0, 1) if storage_fp.is_file() else 0.0
        extra_folders = discover_extension_extra_folders_sync(ext_id)
        return {
            "ext_id": ext_id,
            "storage_kb": storage_kb,
            "has_storage": storage_kb > 0,
            "extra_folders": extra_folders,
            "has_extra_folders": len(extra_folders) > 0,
            "total_extra_files": sum(int(x.get("file_count") or 0) for x in extra_folders),
            "total_extra_kb": round(sum(float(x.get("size_kb") or 0.0) for x in extra_folders), 1),
        }

    info = await asyncio.to_thread(_inspect)
    return JSONResponse({"ok": True, **info})


async def api_extension_uninstall_delete(request: Request) -> JSONResponse:
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    if not _EXT_ID_RE.fullmatch(ext_id) or ext_id in _RESERVED_EXT_IDS:
        return JSONResponse({"ok": False, "error": "非法的扩展 ID"}, status_code=400)
    clear_data = str(request.query_params.get("clear_data") or "").strip().lower() in {"1", "true", "yes"}
    delete_extra_folders = str(request.query_params.get("delete_extra_folders") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    # Discover extra folders BEFORE deleting the extension directory (so manifest `extra_folders` is still readable)
    extra_folders_snapshot = await asyncio.to_thread(discover_extension_extra_folders_sync, ext_id)

    ext_dir = normalize_resolved_path(EXTENSIONS_DIR / ext_id)
    base_abs = normalize_resolved_path(EXTENSIONS_DIR)
    if ext_dir.is_dir() and ext_dir.is_relative_to(base_abs) and ext_dir != base_abs:
        try:
            await asyncio.to_thread(shutil.rmtree, ext_dir)
            invalidate_extensions_cache()
        except OSError as exc:
            log.warning("卸载扩展目录失败 (%s): %s", ext_id, exc)
            return JSONResponse(
                {"ok": False, "error": f"扩展目录当前被占用无法完全删除，请关闭占用程序后重试：{exc}"},
                status_code=400,
            )
    if clear_data:
        def _rm_data():
            with _EXT_LOCK:
                fp = EXTENSION_DATA_DIR / f"{ext_id}.json"
                if fp.is_file():
                    fp.unlink(missing_ok=True)
        await asyncio.to_thread(_rm_data)

    deleted_extra_folders: list[str] = []
    failed_extra_folders: list[str] = []
    if delete_extra_folders and extra_folders_snapshot:
        def _rm_extra() -> None:
            for item in extra_folders_snapshot:
                rel = str(item.get("rel_path") or "")
                target = _resolve_safe_extra_folder_path(rel, ext_id=ext_id)
                if not target or not target.is_dir():
                    continue
                try:
                    shutil.rmtree(target)
                    deleted_extra_folders.append(rel)
                except OSError as exc:
                    log.warning("清理扩展额外文件夹失败 (%s -> %s): %s", ext_id, rel, exc)
                    failed_extra_folders.append(rel)
        await asyncio.to_thread(_rm_extra)

    await asyncio.to_thread(_set_extension_enabled_sync, ext_id, None)
    log.info(
        "已卸载扩展模块: %s (clear_data=%s, delete_extra_folders=%s, deleted_dirs=%s)",
        ext_id,
        clear_data,
        delete_extra_folders,
        deleted_extra_folders,
    )
    exts = await asyncio.to_thread(list_installed_extensions)
    return JSONResponse(
        {
            "ok": True,
            "extensions": exts,
            "deleted_extra_folders": deleted_extra_folders,
            "failed_extra_folders": failed_extra_folders,
        }
    )


def _ensure_active_extension_sync(ext_id: str) -> tuple[bool, str, Path | None]:
    if not _EXT_ID_RE.fullmatch(ext_id) or ext_id in _RESERVED_EXT_IDS:
        return False, "非法的扩展 ID", None
    ext_root = normalize_resolved_path(EXTENSIONS_DIR / ext_id)
    base_abs = normalize_resolved_path(EXTENSIONS_DIR)
    if not ext_root.is_dir() or not ext_root.is_relative_to(base_abs):
        return False, "该扩展模块未安装", None
    st = _load_ext_state()
    if not st["enabled_extensions"].get(ext_id, True):
        return False, "该扩展模块当前已停用", None
    mf_file = ext_root / "manifest.json"
    if not mf_file.is_file():
        return False, "扩展清单缺失", None
    try:
        mf_obj = _validate_and_normalize_manifest(json.loads(mf_file.read_text(encoding="utf-8")))
        compat_ok, compat_msg = check_extension_compatibility(mf_obj)
        if not compat_ok:
            return False, compat_msg or "扩展版本不兼容", None
    except Exception:
        return False, "扩展清单损坏", None
    return True, "", ext_root


def _read_ext_storage_sync(ext_id: str) -> dict[str, Any]:
    with _EXT_LOCK:
        fp = EXTENSION_DATA_DIR / f"{ext_id}.json"
        if not fp.is_file():
            return {}
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}


def _write_ext_storage_sync(ext_id: str, mode: str, patch_data: Any, delete_keys: list[str] | None = None) -> tuple[dict[str, Any], int]:
    with _EXT_LOCK:
        EXTENSION_DATA_DIR.mkdir(parents=True, exist_ok=True)
        cur = _read_ext_storage_sync(ext_id)
        if mode == "replace":
            if not isinstance(patch_data, dict):
                raise ValueError("扩展存档数据必须是 JSON 对象")
            nxt = dict(patch_data)
        elif mode == "delete":
            nxt = dict(cur)
            for k in (delete_keys or []):
                nxt.pop(str(k), None)
        else:
            if not isinstance(patch_data, dict):
                raise ValueError("扩展存档写入数据必须是 JSON 对象")
            nxt = dict(cur)
            for k, v in patch_data.items():
                if v is None:
                    nxt.pop(str(k), None)
                else:
                    nxt[str(k)] = v

        if len(nxt) > _MAX_EXT_STORAGE_KEYS:
            raise ValueError(f"单扩展存档键数量不能超过 {_MAX_EXT_STORAGE_KEYS} 个")
        encoded = json.dumps(nxt, ensure_ascii=False).encode("utf-8", errors="replace")
        if len(encoded) > _MAX_EXT_STORAGE_BYTES:
            raise ValueError(f"单扩展持久化存档超出 {_MAX_EXT_STORAGE_BYTES // (1024 * 1024)}MB 安全上限")
        fp = EXTENSION_DATA_DIR / f"{ext_id}.json"
        save_json_file(fp, nxt)
        invalidate_extensions_cache()
        return nxt, len(encoded)


async def api_extension_storage_get(request: Request) -> JSONResponse:
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    ok, err, _root = await asyncio.to_thread(_ensure_active_extension_sync, ext_id)
    if not ok:
        return JSONResponse({"ok": False, "error": err}, status_code=403)
    data = await asyncio.to_thread(_read_ext_storage_sync, ext_id)
    keys_param = str(request.query_params.get("keys") or "").strip()
    if keys_param:
        wanted = [k.strip() for k in keys_param.split(",") if k.strip()]
        data = {k: data.get(k) for k in wanted if k in data}
    return JSONResponse({"ok": True, "ext_id": ext_id, "data": data})


async def api_extension_storage_post(request: Request) -> JSONResponse:
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    ok, err, _root = await asyncio.to_thread(_ensure_active_extension_sync, ext_id)
    if not ok:
        return JSONResponse({"ok": False, "error": err}, status_code=403)
    body = await request.json()
    mode = str(body.get("mode") or "merge").strip().lower()
    if mode not in {"merge", "replace", "delete"}:
        return JSONResponse({"ok": False, "error": "不支持的存档写入模式"}, status_code=400)
    patch_data = body.get("data")
    delete_keys = body.get("keys") if isinstance(body.get("keys"), list) else []
    try:
        saved, size_bytes = await asyncio.to_thread(_write_ext_storage_sync, ext_id, mode, patch_data, delete_keys)
        return JSONResponse({"ok": True, "ext_id": ext_id, "size_bytes": size_bytes, "key_count": len(saved)})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


def _read_ext_package_text_sync(ext_id: str, rel_path: str) -> tuple[int, str]:
    ok, err, ext_root = _ensure_active_extension_sync(ext_id)
    if not ok or ext_root is None:
        return 403, err
    clean_rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not clean_rel or ":" in clean_rel:
        return 400, "缺少有效的包内相对路径"
    parts = Path(clean_rel).parts
    if any(pt in (".", "..") or pt.startswith(".") for pt in parts):
        return 403, "禁止读取隐藏文件或越界路径"
    target = normalize_resolved_path(ext_root / clean_rel)
    if not target.is_file() or target.is_symlink() or not target.is_relative_to(ext_root):
        return 404, f"扩展包内不存在文件: {clean_rel}"
    if target.suffix.lower() not in _READABLE_PACKAGE_TEXT_EXTS:
        return 403, f"仅允许读取扩展包内的 .json / .txt / .md 文本数据文件"
    if target.stat().st_size > _MAX_EXT_ASSET_TEXT_BYTES:
        return 413, "包内数据文件超出 4MB 读取上限"
    return 200, target.read_text(encoding="utf-8", errors="replace")


async def api_extension_asset_text_get(request: Request) -> JSONResponse:
    """Allow an opaque-origin sandboxed extension to read its own bundled `.json/.txt/.md` files via parent postMessage
    while keeping `CSP: connect-src 'none'` 100% intact."""
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    rel_path = str(request.query_params.get("path") or "").strip()
    code, content_or_err = await asyncio.to_thread(_read_ext_package_text_sync, ext_id, rel_path)
    if code != 200:
        return JSONResponse({"ok": False, "error": content_or_err}, status_code=code)
    parsed_json = None
    if rel_path.lower().endswith(".json"):
        try:
            parsed_json = json.loads(content_or_err)
        except Exception:
            parsed_json = None
    return JSONResponse({"ok": True, "path": rel_path, "text": content_or_err, "json": parsed_json})


async def api_extension_replay_snapshot_get(request: Request) -> JSONResponse:
    """Provide a clean, paginated, sanitized read-only snapshot of the current extracted TRPG session
    so sandboxed extensions (like a future Replay theater) can receive structured dialogue, colors, image dimensions & HP deltas
    via the parent window's `postMessage` broker without touching raw DBs, private whispers, QQ numbers, local paths, or tokens."""
    if not ACTIVE_SESSION.get("loaded"):
        return JSONResponse(
            {
                "ok": True,
                "loaded": False,
                "total_lines": 0,
                "offset": 0,
                "limit": 0,
                "has_more": False,
                "next_offset": 0,
                "lines": [],
                "character_states": [],
            }
        )
    try:
        offset = max(0, int(request.query_params.get("offset") or "0"))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = max(1, min(5000, int(request.query_params.get("limit") or "1500")))
    except (TypeError, ValueError):
        limit = 1500

    # Strict privacy boundary: filter private whispers before computing pagination totals
    public_msgs = [m for m in (ACTIVE_SESSION.get("messages") or []) if not m.get("is_private_chat")]
    total_lines = len(public_msgs)
    page_msgs = public_msgs[offset : offset + limit]
    ev_map = ACTIVE_SESSION.get("status_events_by_msgid") or {}
    lines_out = []
    for m in page_msgs:
        mid = str(m.get("msg_id") or "")
        ev = ev_map.get(mid)
        safe_imgs = []
        for idx_i, im in enumerate(m.get("images") or [], 1):
            if isinstance(im, dict):
                safe_imgs.append(
                    {
                        "index": idx_i,
                        "width": int(im.get("width") or 0),
                        "height": int(im.get("height") or 0),
                        "has_local": bool(im.get("local_path")),
                    }
                )
        lines_out.append(
            {
                "msg_id": mid,
                "time": m.get("time", ""),
                "speaker": m.get("sender_name", ""),
                "text": m.get("text", ""),
                "status_deltas": (ev.get("deltas") if isinstance(ev, dict) else None) or [],
                "images": safe_imgs,
            }
        )
    # Strip raw QQ account IDs (`sender_uin`) from character_states before crossing sandbox boundary
    safe_states = [
        {k: v for k, v in cs.items() if k != "sender_uin"}
        for cs in (ACTIVE_SESSION.get("character_states") or [])
        if isinstance(cs, dict)
    ]
    next_offset = offset + len(lines_out)
    return JSONResponse(
        {
            "ok": True,
            "loaded": True,
            "title": ACTIVE_SESSION.get("chat_name", ""),
            "period": ACTIVE_SESSION.get("period_label", ""),
            "total_lines": total_lines,
            "offset": offset,
            "limit": limit,
            "has_more": next_offset < total_lines,
            "next_offset": next_offset,
            "character_states": safe_states,
            "lines": lines_out,
        }
    )


def _resolve_sandbox_asset_sync(ext_id: str, rel_asset: str) -> tuple[int, str | Path]:
    ext_root = normalize_resolved_path(EXTENSIONS_DIR / ext_id)
    base_abs = normalize_resolved_path(EXTENSIONS_DIR)
    if not ext_root.is_dir() or not ext_root.is_relative_to(base_abs):
        return 404, "Extension Not Found"

    st = _load_ext_state()
    if not st["enabled_extensions"].get(ext_id, True):
        return 403, "Extension Disabled"
    mf_file = ext_root / "manifest.json"
    if not mf_file.is_file():
        return 404, "Invalid Extension"
    try:
        mf_obj = _validate_and_normalize_manifest(json.loads(mf_file.read_text(encoding="utf-8")))
        compat_ok, _compat_msg = check_extension_compatibility(mf_obj)
        if not compat_ok:
            return 403, "Extension Incompatible"
    except Exception:
        return 403, "Invalid Extension Manifest"

    target = normalize_resolved_path(ext_root / rel_asset)
    if (
        not target.is_file()
        or target.is_symlink()
        or not target.is_relative_to(ext_root)
        or target.suffix.lower() not in _ALLOWED_ASSET_EXTS
    ):
        return 403, "Forbidden Asset"
    return 200, target


async def serve_extension_sandbox_asset(request: Request) -> Response:
    """Serve static extension assets inside a strict opaque-origin CSP sandbox (`connect-src 'none'`)."""
    ext_id = str(request.path_params.get("ext_id") or "").strip().lower()
    rel_asset = str(request.path_params.get("asset_path") or "index.html").strip().replace("\\", "/").lstrip("/")
    if not _EXT_ID_RE.fullmatch(ext_id) or not rel_asset:
        return Response("Not Found", status_code=404)

    status_code, resolved = await asyncio.to_thread(_resolve_sandbox_asset_sync, ext_id, rel_asset)
    if status_code != 200 or not isinstance(resolved, Path):
        return Response(str(resolved), status_code=status_code)
    target = resolved

    mime, _ = mimetypes.guess_type(str(target))
    media_type = mime or "application/octet-stream"
    if target.suffix.lower() in {".js", ".mjs"}:
        media_type = "application/javascript; charset=utf-8"
    elif target.suffix.lower() in {".html", ".htm"}:
        media_type = "text/html; charset=utf-8"
    elif target.suffix.lower() == ".css":
        media_type = "text/css; charset=utf-8"

    return FileResponse(
        str(target),
        media_type=media_type,
        headers={
            "Content-Security-Policy": _SANDBOX_CSP,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-cache, max-age=0",
        },
    )


EXTENSION_ROUTES = [
    Route("/api/app/extensions", api_architecture_and_extensions_get, methods=["GET"]),
    Route("/api/app/extensions/optional-toggle", api_optional_feature_toggle, methods=["POST"]),
    Route("/api/app/extensions/install", api_extension_install_post, methods=["POST"]),
    Route("/api/app/extensions/toggle", api_extension_toggle_post, methods=["POST"]),
    Route("/api/app/extensions/replay-snapshot", api_extension_replay_snapshot_get, methods=["GET"]),
    Route("/api/app/extensions/{ext_id}/storage", api_extension_storage_get, methods=["GET"]),
    Route("/api/app/extensions/{ext_id}/storage", api_extension_storage_post, methods=["POST"]),
    Route("/api/app/extensions/{ext_id}/asset-text", api_extension_asset_text_get, methods=["GET"]),
    Route("/api/app/extensions/{ext_id}/uninstall-preview", api_extension_uninstall_preview_get, methods=["GET"]),
    Route("/api/app/extensions/{ext_id}", api_extension_uninstall_delete, methods=["DELETE"]),
    Route("/ext-sandbox/{ext_id}/{asset_path:path}", serve_extension_sandbox_asset, methods=["GET"]),
]
