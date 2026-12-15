"""Shared Application State, Workspace Paths, and Thread-Affine QQNT Engine for `Trpg is all you need`."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.parse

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

# Singleton QQ Readonly Engine (allow_missing=True so non-QQ PCs or custom-drive QQ setups boot cleanly!)
_BOOT_CUSTOM_QQ_DIR = str(load_studio_settings().get("custom_qq_db_dir") or "").strip()
QQ_STORE = QQReadonlyStore(db_dir=_BOOT_CUSTOM_QQ_DIR, allow_missing=True)
_QQ_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq_store_worker")


async def run_qq_affine(fn: Any, *args: Any, **kwargs: Any) -> Any:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_QQ_EXEC, partial(fn, *args, **kwargs))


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


def load_json_file(path: Path, default: Any) -> Any:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json_file(path: Path, data: Any) -> None:
    """Atomically write JSON config via sibling temp file + `os.replace` to prevent 0-byte corruption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        tmp_p.write_text(payload, encoding="utf-8")
        os.replace(tmp_p, path)
    except Exception:
        tmp_p.unlink(missing_ok=True)
        path.write_text(payload, encoding="utf-8")


def safe_workspace_path(rel_path: str) -> Path:
    clean = rel_path.replace("\\", "/").lstrip("/")
    target = (WORKSPACE_DIR / clean).resolve()
    ws_root = WORKSPACE_DIR.resolve()
    if not target.is_relative_to(ws_root):
        raise ValueError("非法路径越界访问")
    return target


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

    for cat in ordered_cats:
        (WORKSPACE_DIR / cat["id"]).mkdir(parents=True, exist_ok=True)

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


def scan_module_tree(
    mod_id: str,
    folder_icons: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Recursively scan subfolders and documents inside `WORKSPACE_DIR / mod_id`."""
    root = WORKSPACE_DIR / mod_id
    root.mkdir(parents=True, exist_ok=True)
    allowed_exts = {".md", ".txt", ".html", ".doc", ".json", ".pdf", ".docx", ".xlsx"}
    f_icons = folder_icons if folder_icons is not None else load_writing_meta().get("folder_icons", {})

    folders: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted([dn for dn in dirnames if not dn.startswith(".")])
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

    files.sort(key=lambda x: x["_mtime_ns"], reverse=True)
    for f in files:
        f.pop("_mtime_ns", None)

    for fd in folders:
        prefix = fd["rel_path"] + "/"
        fd["total_file_count"] = sum(
            1 for f in files if f["folder_rel"] == fd["rel_path"] or f["folder_rel"].startswith(prefix)
        )
    return folders, files
