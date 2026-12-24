"""Shared Application State, Workspace Paths, and Thread-Affine QQNT Engine for `Trpg is all you need`."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any
import urllib.parse
import uuid

STUDIO_ROOT = Path(__file__).resolve().parent.parent
for _cand in (
    STUDIO_ROOT,
    STUDIO_ROOT.parent / "qq-trpg-mcp",
    STUDIO_ROOT / "qq_mcp",
):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from server.qq_store import QQReadonlyStore  # noqa: E402
from backend.agy_bridge import EmbeddedAntigravityBridge  # noqa: E402
from backend.window_guard import load_studio_settings  # noqa: E402

WORKSPACE_DIR = STUDIO_ROOT / "workspace"
CONFIG_DIR = STUDIO_ROOT / "config"
STATIC_DIR = STUDIO_ROOT / "static"

WORKSPACE_MODULES = {
    "lore": "世界书与设定集",
    "rulebooks": "规则书资料",
    "drafts": "模组与草稿",
    "characters": "角色与状态卡",
    "clocks": "命刻与伏笔",
    "logs": "归档 Log",
}

DEFAULT_WRITING_CATEGORIES: list[dict[str, Any]] = [
    {"id": "lore", "label": "世界书与设定集", "icon": "", "builtin": True},
    {"id": "rulebooks", "label": "规则书资料", "icon": "预设_规则书典籍.png", "builtin": True},
    {"id": "drafts", "label": "模组与草稿", "icon": "", "builtin": True},
    {"id": "characters", "label": "角色与状态卡", "icon": "", "builtin": True},
    {"id": "clocks", "label": "命刻与伏笔", "icon": "", "builtin": True},
    {"id": "logs", "label": "归档 Log", "icon": "", "builtin": True},
]

# 永久内置于「规则书资料」栏目的六大子目录（即使发布版打包也永久保留不清除）
BUILTIN_RULEBOOK_SUBFOLDERS: list[tuple[str, str]] = [
    ("rulebooks/DND5", "预设_DND龙与地下城.png"),
    ("rulebooks/COC7th", "预设_COC克苏鲁调查.png"),
    ("rulebooks/无限", "预设_无限流轮回.png"),
    ("rulebooks/FU", "预设_最终物语FU.png"),
    ("rulebooks/匕首之心", "预设_匕首之心Daggerheart.png"),
    ("rulebooks/写作学习资源", "预设_写作学习与灵感.png"),
]

for _sub in (*WORKSPACE_MODULES.keys(), "assets", "assets/qq_avatars", "uploads_raw", "uploads_parsed", "logs/定时同步"):
    (WORKSPACE_DIR / _sub).mkdir(parents=True, exist_ok=True)
for _rb_rel, _rb_ic in BUILTIN_RULEBOOK_SUBFOLDERS:
    _rb_dir = WORKSPACE_DIR / _rb_rel
    _rb_dir.mkdir(parents=True, exist_ok=True)
    _keep = _rb_dir / ".keep"
    if not _keep.is_file():
        _keep.write_text("Permanent built-in rulebook folder for Trpg is all you need.\n", encoding="utf-8")
(STUDIO_ROOT / "图标库").mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

PROFILES_FILE = CONFIG_DIR / "group_profiles.json"
UPLOADS_INDEX_FILE = CONFIG_DIR / "uploads_index.json"
WRITING_META_FILE = CONFIG_DIR / "writing_meta.json"
QQ_CHAT_PREFS_FILE = CONFIG_DIR / "qq_chat_prefs.json"

# Dual-lane QQ Readonly Engines (physical isolation prevents heavy fetch-log from head-of-line blocking status/groups!)
_BOOT_CUSTOM_QQ_DIR = str(load_studio_settings().get("custom_qq_db_dir") or "").strip()
QQ_STORE = QQReadonlyStore(db_dir=_BOOT_CUSTOM_QQ_DIR, allow_missing=True)
_QQ_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq_store_worker")
QQ_META_STORE = QQReadonlyStore(db_dir=_BOOT_CUSTOM_QQ_DIR, allow_missing=True)
_QQ_META_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq_meta_worker")


async def run_qq_affine(fn: Any, *args: Any, **kwargs: Any) -> Any:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_QQ_EXEC, partial(fn, *args, **kwargs))


async def run_qq_meta_affine(fn: Any, *args: Any, **kwargs: Any) -> Any:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_QQ_META_EXEC, partial(fn, *args, **kwargs))


# Active in-memory fetched session shared across Block 1, Block 2, Block 3, and Block 4
ACTIVE_SESSION: dict[str, Any] = {
    "loaded": False,
    "session_id": "",
    "chat_id": "",
    "chat_name": "",
    "period_label": "",
    "messages": [],
    "status_events_by_msgid": {},
    "status_changes": [],
    "character_states": [],
    "speakers": {},
    "unique_images": [],
    "raw_transcript": "",
    "clean_transcript": "",
}

# History of extracted QQ sessions during this Studio run so Block 4 can mount any of them
EXTRACTED_SESSIONS_HISTORY: dict[str, dict[str, Any]] = {}


def _qq_quick_search(chat: str, query: str, limit: int) -> str:
    """Callback tool exposed to the embedded AI Agent in Block 4 (dispatched to _QQ_EXEC)."""
    def _inner() -> str:
        try:
            if query.strip():
                res = QQ_STORE.search_messages(query=query.strip(), chat=chat, limit=limit)
                msgs = res.get("matches") or res.get("results") or res.get("messages") or []
            else:
                res = QQ_STORE.get_trpg_log(chat=chat, limit=limit, filter_mode="all")
                return str(res.get("transcript") or "无记录")[:16000]
            lines = [f"[{m.get('time','')}] {m.get('sender_name','')}: {m.get('text','')}" for m in msgs]
            return "\n".join(lines)[:16000] or "未检索到匹配消息。"
        except Exception as exc:
            return f"检索失败: {exc}"

    return _QQ_EXEC.submit(_inner).result(timeout=30)


AGY_BRIDGE = EmbeddedAntigravityBridge(
    workspace_dir=WORKSPACE_DIR,
    config_dir=CONFIG_DIR,
    qq_search_callback=_qq_quick_search,
)


_JSON_IO_LOCK = threading.RLock()


def load_json_file(path: Path, default: Any) -> Any:
    with _JSON_IO_LOCK:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return default
        return default


def save_json_file(path: Path, data: Any) -> None:
    """Atomically write JSON config via unique sibling temp file + `os.replace` under `_JSON_IO_LOCK`."""
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in payload):
        payload = "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in payload)
    raw_bytes = payload.encode("utf-8", errors="replace")
    with _JSON_IO_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_p.write_bytes(raw_bytes)
            for attempt in range(4):
                try:
                    os.replace(tmp_p, path)
                    return
                except PermissionError:
                    if attempt < 3:
                        time.sleep(0.015 * (attempt + 1))
                    else:
                        raise
        except Exception:
            tmp_p.unlink(missing_ok=True)
            path.write_bytes(raw_bytes)


_WIN_RESERVED_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_WIN_INVALID_PATH_SEG_CHARS = set('<>:"|?*')


def _strip_win_ext_prefix(p: Path) -> Path:
    """Strip Windows extended-length path prefix (`\\\\?\\` / `\\\\?\\UNC\\`) so `is_relative_to`/`relative_to` never mismatch under concurrency."""
    s = str(p)
    if s.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + s[8:])
    if s.startswith("\\\\?\\"):
        return Path(s[4:])
    return p


def normalize_resolved_path(p: Path) -> Path:
    return _strip_win_ext_prefix(p.resolve())


def safe_workspace_path(rel_path: str) -> Path:
    raw = str(rel_path or "").replace("\\", "/")
    clean = raw.lstrip("/")
    if clean:
        # Reject empty intermediate segments (`a//b`), trailing spaces/dots, illegal NTFS chars & reserved Windows device names
        raw_trimmed = clean.rstrip("/")
        if raw_trimmed:
            segs = raw_trimmed.split("/")
            for seg in segs:
                if not seg or seg in (".", ".."):
                    raise ValueError("非法路径段（不允许空路径、. 或 ..）")
                if seg.endswith((" ", ".")):
                    raise ValueError("文件名或目录名末尾不能包含空格或句点")
                if any(ch in _WIN_INVALID_PATH_SEG_CHARS or ord(ch) < 32 for ch in seg):
                    raise ValueError("路径包含 Windows 非法字符或控制字符")
                stem_upper = seg.split(".", 1)[0].upper()
                if stem_upper in _WIN_RESERVED_DEVICE_NAMES:
                    raise ValueError(f"禁止使用 Windows 系统保留设备名作为文件或目录名: {seg}")
    ws_root = normalize_resolved_path(WORKSPACE_DIR)
    target = normalize_resolved_path(WORKSPACE_DIR / clean)
    if not target.is_relative_to(ws_root):
        raise ValueError("非法路径越界访问")
    return target


_VALID_CATEGORY_ID_RE = re.compile(r"^[0-9A-Za-z\u4e00-\u9fff_-]{1,32}$")
RESERVED_WORKSPACE_TOP_DIRS = {
    "assets",
    "uploads_raw",
    "uploads_parsed",
    ".history",
    ".mounted_context",
}


def is_valid_category_id(cid: str) -> bool:
    s = (cid or "").strip()
    if not s or s in (".", "..") or "/" in s or "\\" in s:
        return False
    if s.lower() in RESERVED_WORKSPACE_TOP_DIRS:
        return False
    return bool(_VALID_CATEGORY_ID_RE.match(s))


def load_writing_meta() -> dict[str, Any]:
    """读取板块三栏目列表（含自定义栏目名与栏目图标）及子文件夹自定义图标配置。"""
    raw = load_json_file(WRITING_META_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    saved_cats = raw.get("categories") if isinstance(raw.get("categories"), list) else []
    folder_icons = raw.get("folder_icons") if isinstance(raw.get("folder_icons"), dict) else {}

    by_id: dict[str, dict[str, Any]] = {}
    ordered_cats: list[dict[str, Any]] = []
    for c in saved_cats:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"]).strip()
        if not is_valid_category_id(cid):
            # Keep pre-existing safe on-disk legacy custom category folders from vanishing on refresh
            try:
                if (
                    "/" in cid
                    or "\\" in cid
                    or cid.lower() in RESERVED_WORKSPACE_TOP_DIRS
                    or not safe_workspace_path(cid).is_dir()
                ):
                    continue
            except Exception:
                continue
        if cid in by_id:
            continue
        entry = {
            "id": cid,
            "label": str(c.get("label") or cid).strip(),
            "icon": str(c.get("icon") or "").strip(),
            "builtin": bool(c.get("builtin", cid in WORKSPACE_MODULES)),
        }
        by_id[cid] = entry
        ordered_cats.append(entry)

    # Ensure all 6 built-in categories & built-in rulebook subfolders are always present
    for idx, bcat in enumerate(DEFAULT_WRITING_CATEGORIES):
        bid = bcat["id"]
        if bid not in by_id:
            entry = dict(bcat)
            ordered_cats.insert(min(idx, len(ordered_cats)), entry)
            by_id[bid] = entry
        else:
            by_id[bid]["builtin"] = True
            if bid == "rulebooks" and not by_id[bid].get("icon"):
                by_id[bid]["icon"] = bcat["icon"]

    ws_root = normalize_resolved_path(WORKSPACE_DIR)
    for cat in ordered_cats:
        c_dir = normalize_resolved_path(WORKSPACE_DIR / cat["id"])
        if c_dir.is_relative_to(ws_root) and c_dir != ws_root:
            c_dir.mkdir(parents=True, exist_ok=True)

    clean_f_icons = {str(k): str(v) for k, v in folder_icons.items() if k and v}
    for rb_rel, rb_default_icon in BUILTIN_RULEBOOK_SUBFOLDERS:
        rb_dir = WORKSPACE_DIR / rb_rel
        rb_dir.mkdir(parents=True, exist_ok=True)
        keep_f = rb_dir / ".keep"
        if not keep_f.is_file():
            keep_f.write_text("Permanent built-in rulebook folder.\n", encoding="utf-8")
        if rb_rel not in clean_f_icons:
            clean_f_icons[rb_rel] = rb_default_icon

    return {
        "categories": ordered_cats,
        "folder_icons": clean_f_icons,
    }


def save_writing_meta(meta: dict[str, Any]) -> None:
    save_json_file(
        WRITING_META_FILE,
        {
            "categories": meta.get("categories") or DEFAULT_WRITING_CATEGORIES,
            "folder_icons": meta.get("folder_icons") or {},
        },
    )


_NUM_PREFIX_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:[_\-\s\.、）)\]]|$)")


def _natural_sort_key(name: str) -> tuple[Any, ...]:
    """Natural numeric sort key so `1.2` < `1.10` and `2.2` < `2.10`."""
    parts = re.split(r"(\d+)", name or "")
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts if p)


def _file_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    """Numbered chapters/worldbook entries sort in natural ascending order; free-form notes/logs stay newest-first."""
    name = str(item.get("name") or "")
    m = _NUM_PREFIX_RE.match(name)
    if m:
        nums = tuple(int(seg) for seg in m.group(1).split("."))
        return (0, nums, _natural_sort_key(name))
    return (1, -int(item.get("_mtime_ns") or 0), _natural_sort_key(name))


def scan_module_tree(
    mod_id: str,
    folder_icons: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Recursively scan subfolders and documents inside `WORKSPACE_DIR / mod_id`."""
    if not is_valid_category_id(mod_id):
        raise ValueError(f"非法写作栏目目录名: {mod_id}")
    ws_root = normalize_resolved_path(WORKSPACE_DIR)
    root = normalize_resolved_path(WORKSPACE_DIR / mod_id)
    if not root.is_relative_to(ws_root) or root == ws_root:
        raise ValueError(f"禁止越界扫描写作栏目: {mod_id}")
    root.mkdir(parents=True, exist_ok=True)
    allowed_exts = {".md", ".txt", ".html", ".doc", ".json", ".pdf", ".docx", ".xlsx"}
    f_icons = folder_icons if folder_icons is not None else load_writing_meta().get("folder_icons", {})

    folders: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted([dn for dn in dirnames if not dn.startswith(".")], key=_natural_sort_key)
        cur_dir = Path(dirpath)
        rel_from_ws = cur_dir.relative_to(WORKSPACE_DIR).as_posix()
        rel_from_mod = "" if cur_dir == root else cur_dir.relative_to(root).as_posix()

        valid_files_here = []
        for fn in filenames:
            fp = cur_dir / fn
            if fp.suffix.lower() not in allowed_exts or fn.startswith("."):
                continue
            st = fp.stat()
            file_rel = fp.relative_to(WORKSPACE_DIR).as_posix()
            item = {
                "name": fp.name,
                "rel_path": file_rel,
                "folder_rel": rel_from_ws,
                "sub_dir": rel_from_mod,
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
                "_mtime_ns": st.st_mtime_ns,
            }
            valid_files_here.append(item)
            files.append(item)

        if cur_dir != root:
            parent_rel = cur_dir.parent.relative_to(WORKSPACE_DIR).as_posix()
            depth = len(Path(rel_from_mod).parts)
            ic_file = str(f_icons.get(rel_from_ws) or "").strip()
            folders.append(
                {
                    "name": cur_dir.name,
                    "rel_path": rel_from_ws,
                    "sub_dir": rel_from_mod,
                    "parent_rel": parent_rel,
                    "depth": depth,
                    "direct_file_count": len(valid_files_here),
                    "icon": ic_file,
                    "icon_url": f"/api/icon-library/img/{urllib.parse.quote(ic_file)}" if ic_file else "",
                }
            )

    files.sort(key=_file_sort_key)
    for f in files:
        f.pop("_mtime_ns", None)

    for fd in folders:
        prefix = fd["rel_path"] + "/"
        fd["total_file_count"] = sum(
            1 for f in files if f["folder_rel"] == fd["rel_path"] or f["folder_rel"].startswith(prefix)
        )
    return folders, files
