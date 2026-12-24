"""=============================================================================
【板块三 · BLOCK 3】多模块写作与多级世界书目录管理路由模块 (`block3_writing_routes.py`)
=============================================================================
职责边界：
  1. 递归扫描工作区各栏目（含自定义栏目名与图标）与多级世界书目录树 (`/api/workspace/tree`)
  2. 写作栏目管理：编辑栏目名称、增加新栏目、删除自定义栏目、设置栏目/文件夹图标 (`/api/workspace/category`, `/api/workspace/item-icon`)
  3. 本地「图标库」(`图标库/`) 管理：列举、裁剪/原图上传归档、读取、删除与打开本地图标库目录 (`/api/icon-library*`)
  4. 新建、重命名、删除世界书与模组子文件夹 (`POST / PUT / DELETE /api/workspace/folder`)
  5. 读取、保存、删除 Markdown / 文本创作文档 (`GET / POST / DELETE /api/workspace/file`)
  6. 大体积富文本 `.html` / `.doc` 独立画布流式渲染（自动热修复 GIF 动图与 MHTML，零卡顿）(`/api/workspace/raw-html`)
  7. 一键从 QQ 群名片同步角色实时血条看板 (`/api/workspace/sync-pc-states`) 与资源管理器定位 (`/api/workspace/open-external`)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import gc
import hashlib
import html as html_lib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import urllib.parse
import uuid

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from backend.icon_manager import (
    ICON_LIBRARY_DIR,
    apply_custom_icon_bytes,
    apply_custom_icon_file,
    list_icon_library,
    resolve_icon_library_file,
    save_bytes_to_icon_library,
    sync_running_window_icon,
)
from backend.doc_ingestor import ingest_file
from backend.worker_supervisor import WORKER_SUPERVISOR
from backend.log_renderer import (
    mhtml_or_html_to_browser_html,
    prepare_optimized_embed_image,
    render_html_file_to_pdf_file_async,
)
from backend.logger_setup import get_block_logger
from backend.state import (
    ACTIVE_SESSION,
    BUILTIN_RULEBOOK_SUBFOLDERS,
    WORKSPACE_DIR,
    load_writing_meta,
    normalize_resolved_path,
    safe_workspace_path,
    save_writing_meta,
    scan_module_tree,
)

log = get_block_logger("block3")

_RESERVED_TOP_DIRS = {"assets", "uploads_raw", "uploads_parsed", ".mounted_context", ".history"}
_PROTECTED_BUILTIN_SUBFOLDERS = {rel for rel, _ic in BUILTIN_RULEBOOK_SUBFOLDERS}
_PROTECTED_BUILTIN_SUBFOLDERS_LOWER = {rel.lower() for rel in _PROTECTED_BUILTIN_SUBFOLDERS}
_RESERVED_TOP_DIRS_LOWER = {d.lower() for d in _RESERVED_TOP_DIRS}
_HISTORY_ROOT = WORKSPACE_DIR / ".history"

_ALLOWED_TEXT_SAVE_EXTS = {".md", ".txt", ".json", ".csv", ".yaml", ".yml", ".ini", ".toml"}
_DANGEROUS_OPEN_EXEC_EXTS = {
    ".exe", ".bat", ".cmd", ".com", ".scr", ".pif", ".msi", ".msp",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".ps1", ".psm1",
    ".hta", ".lnk", ".reg", ".jar", ".py", ".pyw", ".cpl", ".msc",
    ".dll", ".sys", ".cs", ".chm", ".scf", ".url",
}
_RAW_HTML_SANDBOX_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-popups; "
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'none'; "
        "form-action 'none'; "
        "frame-ancestors 'self'; "
        "base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}
_RAW_SVG_SANDBOX_HEADERS = {
    "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'",
    "X-Content-Type-Options": "nosniff",
}


def _resolve_guarded_subfolder(rel_raw: str, action_label: str = "操作") -> tuple[Path, str]:
    """Resolve `rel_raw` under `WORKSPACE_DIR` FIRST, then enforce root / top-category / reserved / builtin guards."""
    raw_clean = str(rel_raw or "").strip().replace("\\", "/").strip("/")
    if not raw_clean:
        raise ValueError("文件夹路径不能为空")
    target = safe_workspace_path(raw_clean)
    ws_root = normalize_resolved_path(WORKSPACE_DIR)
    if target == ws_root:
        raise ValueError(f"工作区根目录受系统保护，不可{action_label}")
    canon_rel = target.relative_to(ws_root).as_posix()
    top_seg = canon_rel.split("/")[0].lower()
    if "/" not in canon_rel or top_seg in _RESERVED_TOP_DIRS_LOWER:
        raise ValueError(f"顶级系统栏目或保留目录不可{action_label}，请仅对子文件夹进行{action_label}")
    if canon_rel.lower() in _PROTECTED_BUILTIN_SUBFOLDERS_LOWER:
        raise ValueError(
            f"「规则书资料」的内置标准体系文件夹（DND5/COC7th/无限/FU/匕首之心/写作学习资源）受系统保护不可{action_label}"
        )
    return target, canon_rel


def _decode_text_bytes_smart(raw: bytes, byte_truncated: bool = False) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            if byte_truncated and len(raw) % 2 == 1:
                raw = raw[:-1]
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    cand = raw
    if byte_truncated and len(cand) > 4:
        # Precisely strip 1-3 trailing bytes ONLY if they form an incomplete multi-byte UTF-8 sequence
        n_b = len(cand)
        cont = 0
        while cont < 3 and cont < n_b and (cand[n_b - 1 - cont] & 0xC0) == 0x80:
            cont += 1
        if cont < n_b:
            lead_idx = n_b - 1 - cont
            b0 = cand[lead_idx]
            need = 2 if (b0 & 0xE0) == 0xC0 else (3 if (b0 & 0xF0) == 0xE0 else (4 if (b0 & 0xF8) == 0xF0 else 0))
            if need and (cont + 1) < need:
                cand = cand[:lead_idx]
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return cand.decode(enc)
        except UnicodeDecodeError:
            continue
    return cand.decode("utf-8", errors="replace")


def read_workspace_text_auto(path: Path) -> str:
    """Decode workspace `.txt`/`.md` with automatic UTF-8-SIG / UTF-16 / GB18030 detection (no GBK mojibake)."""
    raw = path.read_bytes()
    return _decode_text_bytes_smart(raw, byte_truncated=False)


def read_workspace_text_limited(path: Path, max_bytes: int = 2 * 1024 * 1024) -> tuple[str, bool, bool]:
    """Stream-read at most `max_bytes` from a text file and detect binary payloads.
    Returns `(text, byte_truncated, is_binary)`.
    """
    with path.open("rb") as fp:
        raw = fp.read(max_bytes + 1)
    byte_truncated = len(raw) > max_bytes
    if byte_truncated:
        raw = raw[:max_bytes]
    if not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        sample = raw[:8192]
        if sample:
            if b"\x00" in sample:
                return "", False, True
            ctrl_cnt = sum(1 for b in sample if b < 9 or (13 < b < 32) or b == 127)
            if ctrl_cnt / len(sample) > 0.15:
                return "", False, True
    return _decode_text_bytes_smart(raw, byte_truncated=byte_truncated), byte_truncated, False


def _cleanup_history_for_rel(norm_rel: str) -> None:
    if not norm_rel:
        return
    try:
        shutil.rmtree(_history_bucket_dir(norm_rel), ignore_errors=True)
    except Exception:
        pass


def _cleanup_history_for_dir(dir_path: Path) -> None:
    if not dir_path.is_dir():
        return
    ws_root = normalize_resolved_path(WORKSPACE_DIR)
    try:
        for fp in dir_path.rglob("*"):
            if fp.is_file():
                try:
                    rel_f = normalize_resolved_path(fp).relative_to(ws_root).as_posix()
                    _cleanup_history_for_rel(rel_f)
                except Exception:
                    continue
    except Exception:
        pass


_WIN_RESERVED_PDF_STEMS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _migrate_history_bucket(old_doc_rel: str, new_doc_rel: str) -> None:
    """Migrate a document's Time-Machine `.history/<hash>` folder when its parent folder is renamed."""
    old_b = _history_bucket_dir(old_doc_rel)
    if not old_b.is_dir():
        return
    new_b = _history_bucket_dir(new_doc_rel)
    if old_b == new_b:
        return
    try:
        if not new_b.exists():
            new_b.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old_b), str(new_b))
        else:
            for snap in old_b.glob("*.md"):
                dst_s = new_b / snap.name
                if not dst_s.exists():
                    shutil.move(str(snap), str(dst_s))
            shutil.rmtree(old_b, ignore_errors=True)
    except Exception:
        pass


def _history_bucket_dir(norm_rel: str) -> Path:
    digest = hashlib.sha1(norm_rel.lower().encode("utf-8")).hexdigest()[:16]
    safe_stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", Path(norm_rel).stem)[:24] or "doc"
    return _HISTORY_ROOT / f"{safe_stem}_{digest}"


_DOC_SAVE_LOCK = threading.RLock()


def _atomic_write_text_sync(target: Path, content: str) -> int:
    """Thread-safe atomic text write with short backoff retries for transient Windows NTFS handle locks (`WinError 5`)."""
    data = content.encode("utf-8")
    with _DOC_SAVE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_p.write_bytes(data)
            last_err: Exception | None = None
            for attempt in range(4):
                try:
                    os.replace(tmp_p, target)
                    return len(data)
                except PermissionError as pe:
                    last_err = pe
                    time.sleep(0.015 * (attempt + 1))
            if last_err is not None:
                raise last_err
            return len(data)
        except Exception:
            tmp_p.unlink(missing_ok=True)
            raise


def _record_history_snapshot_sync(norm_rel: str, content: str, prev_content: str | None = None, force: bool = False) -> None:
    """Pain point #02: Local Time-Machine snapshot recorder (retains latest 20 versions when diff >= 15 chars)."""
    with _DOC_SAVE_LOCK:
        bucket = _history_bucket_dir(norm_rel)
        bucket.mkdir(parents=True, exist_ok=True)
        snaps = sorted(bucket.glob("*.md"))

        # If file existed prior to first snapshot and had different text, preserve original baseline first
        if not snaps and prev_content is not None and prev_content != content and prev_content.strip():
            ts0 = datetime.now().strftime("%Y%m%d_%H%M%S") + "_000_init"
            (bucket / f"{ts0}.md").write_text(prev_content, encoding="utf-8")
            snaps = sorted(bucket.glob("*.md"))

        if snaps and not force:
            try:
                latest_txt = snaps[-1].read_text(encoding="utf-8", errors="replace")
            except OSError:
                latest_txt = ""
            if latest_txt == content:
                return
            # Record snapshot when content delta >= 15 chars or line count changed or >= 90s elapsed since last snapshot
            char_diff = abs(len(content) - len(latest_txt))
            try:
                age_sec = time.time() - snaps[-1].stat().st_mtime
            except OSError:
                age_sec = 999.0
            if char_diff < 15 and age_sec < 90 and sum(1 for a, b in zip(content, latest_txt) if a != b) < 15:
                return

        ts_now = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        snap_file = bucket / f"{ts_now}_{uuid.uuid4().hex[:4]}.md"
        snap_file.write_text(content, encoding="utf-8")

        all_snaps = sorted(bucket.glob("*.md"))
        if len(all_snaps) > 20:
            for old_f in all_snaps[:-20]:
                old_f.unlink(missing_ok=True)


async def api_workspace_tree(request: Request) -> JSONResponse:
    wmeta = await asyncio.to_thread(load_writing_meta)
    folder_icons = wmeta.get("folder_icons") or {}
    modules_out: list[dict[str, Any]] = []
    for cat in wmeta["categories"]:
        cid = cat["id"]
        ic_file = str(cat.get("icon") or "").strip()
        subfolders, files = await asyncio.to_thread(scan_module_tree, cid, folder_icons)
        modules_out.append(
            {
                "id": cid,
                "label": cat["label"],
                "icon": ic_file,
                "icon_url": f"/api/icon-library/img/{urllib.parse.quote(ic_file)}" if ic_file else "",
                "builtin": bool(cat.get("builtin", False)),
                "folders": subfolders,
                "files": files,
            }
        )
    return JSONResponse({"ok": True, "workspace_root": str(WORKSPACE_DIR.resolve()), "modules": modules_out})


async def api_workspace_category_create(request: Request) -> JSONResponse:
    body = await request.json()
    label = str(body.get("label") or "").strip()
    icon_file = str(body.get("icon") or "").strip()
    if not label:
        return JSONResponse({"ok": False, "error": "栏目名称不能为空"}, status_code=400)

    wmeta = load_writing_meta()
    existing_ids = {c["id"].lower() for c in wmeta["categories"]} | _RESERVED_TOP_DIRS
    from backend.state import _WIN_RESERVED_DEVICE_NAMES

    base_slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", label)
    base_slug = re.sub(r"_+", "_", base_slug).strip("_-")[:28]
    if not base_slug or base_slug.split(".", 1)[0].upper() in _WIN_RESERVED_DEVICE_NAMES:
        base_slug = f"cat_{int(time.time())}"
    cat_id = base_slug
    seq = 2
    while cat_id.lower() in existing_ids:
        cat_id = f"{base_slug[:24]}_{seq}"
        seq += 1

    (WORKSPACE_DIR / cat_id).mkdir(parents=True, exist_ok=True)
    new_cat = {
        "id": cat_id,
        "label": label,
        "icon": icon_file,
        "builtin": False,
    }
    wmeta["categories"].append(new_cat)
    save_writing_meta(wmeta)
    log.info("新增写作栏目: id=%s | label=%s", cat_id, label)
    return JSONResponse({"ok": True, "category": new_cat})


async def api_workspace_category_update(request: Request) -> JSONResponse:
    body = await request.json()
    cat_id = str(body.get("id") or "").strip()
    new_label = str(body.get("label") or "").strip()
    if not cat_id or not new_label:
        return JSONResponse({"ok": False, "error": "栏目 ID 与新名称不能为空"}, status_code=400)

    wmeta = load_writing_meta()
    target = next((c for c in wmeta["categories"] if c["id"] == cat_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该栏目"}, status_code=404)

    old_label = target["label"]
    target["label"] = new_label
    if "icon" in body and body["icon"] is not None:
        target["icon"] = str(body["icon"]).strip()
    save_writing_meta(wmeta)
    log.info("编辑写作栏目名称: %s (%s -> %s)", cat_id, old_label, new_label)
    return JSONResponse({"ok": True, "category": target})


async def api_workspace_category_delete(request: Request) -> JSONResponse:
    from backend.state import RESERVED_WORKSPACE_TOP_DIRS, is_valid_category_id

    cat_id = (request.query_params.get("id") or "").strip()
    force = (request.query_params.get("force") or "").lower() in ("1", "true", "yes")
    if not is_valid_category_id(cat_id) or cat_id.lower() in RESERVED_WORKSPACE_TOP_DIRS:
        return JSONResponse({"ok": False, "error": "非法或受保护的系统目录，禁止删除"}, status_code=400)
    wmeta = load_writing_meta()
    target = next((c for c in wmeta["categories"] if c["id"] == cat_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该栏目"}, status_code=404)
    if target.get("builtin"):
        return JSONResponse({"ok": False, "error": "系统内置核心栏目不可删除（可直接右键编辑它的名称或图标）"}, status_code=400)

    cat_dir = safe_workspace_path(cat_id)
    if normalize_resolved_path(cat_dir) == normalize_resolved_path(WORKSPACE_DIR):
        return JSONResponse({"ok": False, "error": "禁止删除工作区根目录"}, status_code=400)
    if cat_dir.is_dir():
        has_docs = any(fp.is_file() and not fp.name.startswith(".") for fp in cat_dir.rglob("*"))
        if has_docs and not force:
            return JSONResponse(
                {"ok": False, "non_empty": True, "error": "该栏目下含有文档，确定连同栏目内文档一并删除吗？"},
                status_code=409,
            )
        _cleanup_history_for_dir(cat_dir)
        shutil.rmtree(cat_dir, ignore_errors=True)

    wmeta["categories"] = [c for c in wmeta["categories"] if c["id"] != cat_id]
    prefix = f"{cat_id}/"
    wmeta["folder_icons"] = {k: v for k, v in (wmeta.get("folder_icons") or {}).items() if not k.startswith(prefix)}
    save_writing_meta(wmeta)
    log.info("删除自定义写作栏目: %s (force=%s)", cat_id, force)
    return JSONResponse({"ok": True})


async def api_workspace_set_item_icon(request: Request) -> JSONResponse:
    body = await request.json()
    target_type = str(body.get("target_type") or "").strip()
    target_id = str(body.get("target_id") or "").strip().replace("\\", "/").strip("/")
    icon_file = Path(str(body.get("icon_file") or "").strip()).name if str(body.get("icon_file") or "").strip() else ""

    if target_type == "app":
        if not icon_file:
            return JSONResponse({"ok": False, "error": "请选择图标库中的图标"}, status_code=400)
        lib_p = resolve_icon_library_file(icon_file)
        if not lib_p.is_file():
            return JSONResponse({"ok": False, "error": "图标库中不存在该图片"}, status_code=404)
        res = await asyncio.to_thread(apply_custom_icon_file, lib_p)
        ico_p = Path(res["ico_path"])

        async def _delayed() -> None:
            await asyncio.sleep(0.8)
            await asyncio.to_thread(sync_running_window_icon, ico_p)

        asyncio.create_task(_delayed())
        log.info("从图标库复用设置软件主图标: %s", icon_file)
        return JSONResponse({"ok": True, "target_type": "app", **res})

    wmeta = load_writing_meta()
    if target_type == "category":
        cat = next((c for c in wmeta["categories"] if c["id"] == target_id), None)
        if not cat:
            return JSONResponse({"ok": False, "error": "未找到目标栏目"}, status_code=404)
        cat["icon"] = icon_file
        save_writing_meta(wmeta)
        log.info("设置栏目图标: %s -> %s", target_id, icon_file or "(恢复默认)")
        return JSONResponse({"ok": True, "target_type": "category", "target_id": target_id, "icon": icon_file})

    if target_type == "folder":
        if not target_id:
            return JSONResponse({"ok": False, "error": "文件夹路径不能为空"}, status_code=400)
        if icon_file:
            wmeta.setdefault("folder_icons", {})[target_id] = icon_file
        else:
            wmeta.setdefault("folder_icons", {}).pop(target_id, None)
        save_writing_meta(wmeta)
        log.info("设置文件夹图标: %s -> %s", target_id, icon_file or "(恢复默认)")
        return JSONResponse({"ok": True, "target_type": "folder", "target_id": target_id, "icon": icon_file})

    return JSONResponse({"ok": False, "error": "未知的图标绑定目标类型"}, status_code=400)


async def api_icon_library_list(request: Request) -> JSONResponse:
    items = await asyncio.to_thread(list_icon_library)
    return JSONResponse({"ok": True, "library_dir": str(ICON_LIBRARY_DIR.resolve()), "icons": items})


async def api_icon_library_img(request: Request) -> Response:
    fname = request.path_params["file_name"]
    try:
        target = resolve_icon_library_file(fname)
        if not target.is_file():
            return Response(status_code=404)
        ext = target.suffix.lower()
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".ico": "image/x-icon",
        }.get(ext, "image/png")
        return FileResponse(str(target), media_type=mime, headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        return Response(status_code=400)


async def api_icon_library_upload(request: Request) -> JSONResponse:
    form = await request.form()
    uf = form.get("file")
    if uf is None:
        files = form.getlist("files")
        uf = files[0] if files else None
    if uf is None:
        return JSONResponse({"ok": False, "error": "未收到图标图片"}, status_code=400)

    _max_icon_bytes = 20 * 1024 * 1024
    raw_bytes = await uf.read(_max_icon_bytes + 1)
    if not raw_bytes:
        return JSONResponse({"ok": False, "error": "图片内容为空"}, status_code=400)
    if len(raw_bytes) > _max_icon_bytes:
        return JSONResponse({"ok": False, "error": "单张图标图片不能超过 20 MB"}, status_code=413)

    orig_name = str(form.get("orig_name") or getattr(uf, "filename", "图标.png") or "图标.png")
    target_type = str(form.get("target_type") or "").strip()
    target_id = str(form.get("target_id") or "").strip().replace("\\", "/").strip("/")

    try:
        if target_type == "app":
            res = await asyncio.to_thread(apply_custom_icon_bytes, raw_bytes, orig_name)
            ico_p = Path(res["ico_path"])

            async def _delayed_app() -> None:
                await asyncio.sleep(0.8)
                await asyncio.to_thread(sync_running_window_icon, ico_p)

            asyncio.create_task(_delayed_app())
            items = await asyncio.to_thread(list_icon_library)
            log.info("上传并同步软件主图标（已自动归档至图标库）: %s", res["library_icon"]["file_name"])
            return JSONResponse({"ok": True, "target_type": "app", "saved_icon": res["library_icon"], "icons": items, **res})

        saved = await asyncio.to_thread(save_bytes_to_icon_library, raw_bytes, orig_name)
        if target_type in ("category", "folder") and target_id:
            wmeta = load_writing_meta()
            if target_type == "category":
                cat = next((c for c in wmeta["categories"] if c["id"] == target_id), None)
                if cat:
                    cat["icon"] = saved["file_name"]
            else:
                wmeta.setdefault("folder_icons", {})[target_id] = saved["file_name"]
            save_writing_meta(wmeta)
            log.info("上传新图标入图标库并应用至 %s(%s): %s", target_type, target_id, saved["file_name"])
        else:
            log.info("上传新图标入图标库: %s", saved["file_name"])

        items = await asyncio.to_thread(list_icon_library)
        return JSONResponse({"ok": True, "saved_icon": saved, "icons": items})
    except Exception as exc:
        log.warning("上传图标至图标库失败: %s", exc)
        return JSONResponse({"ok": False, "error": f"图标处理失败：{exc}"}, status_code=400)


async def api_icon_library_delete(request: Request) -> JSONResponse:
    fname = request.path_params["file_name"]
    try:
        from backend.icon_manager import mark_icon_dismissed

        target = resolve_icon_library_file(fname)
        if target.is_file():
            target.unlink()
        mark_icon_dismissed(target.name)
        wmeta = load_writing_meta()
        changed = False
        for c in wmeta["categories"]:
            if c.get("icon") == target.name:
                c["icon"] = ""
                changed = True
        fi = wmeta.get("folder_icons") or {}
        for k in [k for k, v in fi.items() if v == target.name]:
            fi.pop(k, None)
            changed = True
        if changed:
            save_writing_meta(wmeta)
        items = await asyncio.to_thread(list_icon_library)
        log.info("从图标库移除图标: %s", target.name)
        return JSONResponse({"ok": True, "icons": items})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_icon_library_open_folder(request: Request) -> JSONResponse:
    try:
        ICON_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(ICON_LIBRARY_DIR.resolve()))
        return JSONResponse({"ok": True, "path": str(ICON_LIBRARY_DIR.resolve())})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_folder_create(request: Request) -> JSONResponse:
    body = await request.json()
    parent_rel = str(body.get("parent_rel") or "lore").strip().replace("\\", "/").strip("/")
    raw_name = str(body.get("folder_name") or "").strip().replace("\\", "/").strip("/")
    if not raw_name:
        return JSONResponse({"ok": False, "error": "文件夹名称不能为空"}, status_code=400)
    clean_parts = [
        re.sub(r'[:*?"<>|]+', "_", seg).strip()
        for seg in raw_name.split("/")
        if seg.strip() and seg.strip() not in (".", "..")
    ]
    if not clean_parts:
        return JSONResponse({"ok": False, "error": "无效的文件夹名称"}, status_code=400)
    top_mod = parent_rel.split("/")[0]
    valid_cat_ids = {c["id"] for c in load_writing_meta()["categories"]}
    if top_mod not in valid_cat_ids:
        parent_rel = f"lore/{parent_rel}" if parent_rel else "lore"
    full_rel = f"{parent_rel}/{'/'.join(clean_parts)}"
    try:
        target = safe_workspace_path(full_rel)
        target.mkdir(parents=True, exist_ok=True)
        log.info("新建世界书/写作文件夹: %s", full_rel)
        return JSONResponse({"ok": True, "rel_path": full_rel, "name": clean_parts[-1]})
    except Exception as exc:
        log.warning("新建文件夹失败 (%s): %s", full_rel, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_folder_rename(request: Request) -> JSONResponse:
    body = await request.json()
    old_rel_raw = str(body.get("rel_path") or "").strip()
    new_name = re.sub(r'[\\/:*?"<>|]+', "_", str(body.get("new_name") or "").strip()).strip(". ")
    if not new_name or new_name in {".", ".."}:
        return JSONResponse({"ok": False, "error": "新名称不能为空或非法字符"}, status_code=400)
    try:
        src, old_rel = _resolve_guarded_subfolder(old_rel_raw, "重命名")
        if not src.is_dir():
            return JSONResponse({"ok": False, "error": "原文件夹不存在"}, status_code=404)
        dst = normalize_resolved_path(src.parent / new_name)
        if dst.parent != src.parent:
            return JSONResponse({"ok": False, "error": "非法文件夹目标名称"}, status_code=400)
        if dst.exists():
            return JSONResponse({"ok": False, "error": "同名文件夹已存在"}, status_code=400)
        src.rename(dst)
        ws_root = normalize_resolved_path(WORKSPACE_DIR)
        new_rel = dst.relative_to(ws_root).as_posix()
        # Migrate Time-Machine `.history` buckets for all documents inside the renamed folder
        for fp in dst.rglob("*"):
            if fp.is_file() and fp.suffix.lower() in {".md", ".txt"}:
                new_doc_rel = normalize_resolved_path(fp).relative_to(ws_root).as_posix()
                old_doc_rel = old_rel + new_doc_rel[len(new_rel) :]
                _migrate_history_bucket(old_doc_rel, new_doc_rel)
        wmeta = load_writing_meta()
        fi = wmeta.get("folder_icons") or {}
        updated_fi: dict[str, str] = {}
        old_prefix = old_rel + "/"
        for k, v in fi.items():
            if k == old_rel:
                updated_fi[new_rel] = v
            elif k.startswith(old_prefix):
                updated_fi[new_rel + "/" + k[len(old_prefix) :]] = v
            else:
                updated_fi[k] = v
        wmeta["folder_icons"] = updated_fi
        save_writing_meta(wmeta)
        log.info("重命名文件夹: %s -> %s", old_rel, new_rel)
        return JSONResponse({"ok": True, "old_rel": old_rel, "rel_path": new_rel, "name": new_name})
    except Exception as exc:
        log.warning("重命名文件夹失败 (%s): %s", old_rel_raw, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_folder_delete(request: Request) -> JSONResponse:
    rel_p_raw = (request.query_params.get("path") or "").strip()
    force = (request.query_params.get("force") or "").lower() in ("1", "true", "yes")
    try:
        target, rel_p = _resolve_guarded_subfolder(rel_p_raw, "删除")
        if not target.is_dir():
            return JSONResponse({"ok": False, "error": "文件夹不存在"}, status_code=404)
        has_docs = any(fp.is_file() and not fp.name.startswith(".") for fp in target.rglob("*"))
        if has_docs and not force:
            return JSONResponse({"ok": False, "non_empty": True, "error": "文件夹内含有文档，确认连同内部文档一并删除？"}, status_code=409)
        _cleanup_history_for_dir(target)
        shutil.rmtree(target)
        wmeta = load_writing_meta()
        old_prefix = rel_p + "/"
        wmeta["folder_icons"] = {
            k: v
            for k, v in (wmeta.get("folder_icons") or {}).items()
            if k != rel_p and not k.startswith(old_prefix)
        }
        save_writing_meta(wmeta)
        log.info("删除文件夹: %s (force=%s)", rel_p, force)
        return JSONResponse({"ok": True})
    except Exception as exc:
        log.warning("删除文件夹失败 (%s): %s", rel_p_raw, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_file_get(request: Request) -> JSONResponse:
    rel_p = request.query_params.get("path") or ""
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_file():
            return JSONResponse({"ok": False, "error": "文件不存在"}, status_code=404)
        ext = target.suffix.lower()
        fsize = target.stat().st_size
        if ext == ".pdf":
            return JSONResponse(
                {
                    "ok": True,
                    "rel_path": rel_p,
                    "name": target.name,
                    "pdf_embed_only": True,
                    "size": fsize,
                }
            )
        if ext in {".docx", ".xlsx"}:
            if fsize >= 256 * 1024:
                parsed = await WORKER_SUPERVISOR.run_task(
                    "ingest_document",
                    {"file_path": str(target), "return_text": True},
                    timeout_sec=90.0,
                )
            else:
                parsed = await asyncio.to_thread(ingest_file, target)
            doc_txt = str(parsed.get("text") or "")
            doc_trunc = False
            if len(doc_txt) > 300_000:
                doc_txt = doc_txt[:300_000] + f"\n\n... [文档较大（共 {len(doc_txt)} 字），预览视图仅展示前 30 万字以保障流畅度] ..."
                doc_trunc = True
            return JSONResponse(
                {
                    "ok": True,
                    "rel_path": rel_p,
                    "name": target.name,
                    "content": doc_txt,
                    "readonly_binary": True,
                    "truncated": doc_trunc,
                }
            )
        if ext in {".html", ".doc", ".htm"}:
            return JSONResponse(
                {
                    "ok": True,
                    "rel_path": rel_p,
                    "name": target.name,
                    "rich_html_only": True,
                    "size": fsize,
                }
            )
        raw_text, byte_trunc, is_binary = await asyncio.to_thread(read_workspace_text_limited, target)
        if is_binary:
            return JSONResponse({"ok": False, "error": "该文件疑似非文本二进制文件，无法作为纯文本打开"}, status_code=400)
        truncated = byte_trunc
        if len(raw_text) > 300_000:
            raw_text = raw_text[:300_000] + f"\n\n... [文件较大（共 {len(raw_text)} 字），编辑器仅展示前 30 万字以保障流畅度] ..."
            truncated = True
        elif byte_trunc:
            raw_text = raw_text + "\n\n... [文件超过 2MB，编辑器仅展示前 2MB 内容以保障流畅度] ..."
        return JSONResponse({"ok": True, "rel_path": rel_p, "name": target.name, "content": raw_text, "truncated": truncated})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_raw_file(request: Request) -> Response:
    rel_p = request.query_params.get("path") or ""
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_file():
            return Response(status_code=404)
        ext = target.suffix.lower()
        mime = {
            ".pdf": "application/pdf",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
        }.get(ext, "application/octet-stream")
        hdrs = _RAW_SVG_SANDBOX_HEADERS if ext == ".svg" else {"X-Content-Type-Options": "nosniff"}
        return FileResponse(str(target), media_type=mime, headers=hdrs)
    except Exception:
        return Response(status_code=400)


async def api_workspace_raw_html(request: Request) -> Response:
    rel_p = request.query_params.get("path") or ""
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_file():
            return HTMLResponse("<p>文件不存在</p>", status_code=404, headers=_RAW_HTML_SANDBOX_HEADERS)
        # Fast-path zero-RAM streaming for plain `.html`/`.htm` files (no MHTML unpacking needed)
        with target.open("rb") as fp:
            head_b = fp.read(512)
        head_s = head_b.decode("utf-8", errors="ignore").lstrip()
        if target.suffix.lower() in {".html", ".htm"} and not (head_s.startswith("MIME-Version:") or "multipart/related" in head_s):
            return FileResponse(str(target), media_type="text/html; charset=utf-8", headers=_RAW_HTML_SANDBOX_HEADERS)
        raw_bytes = await asyncio.to_thread(target.read_bytes)
        playable_html = await asyncio.to_thread(mhtml_or_html_to_browser_html, raw_bytes)
        del raw_bytes
        gc.collect()
        return HTMLResponse(playable_html, headers=_RAW_HTML_SANDBOX_HEADERS)
    except Exception as exc:
        return HTMLResponse(f"<p>{html_lib.escape(str(exc))}</p>", status_code=400, headers=_RAW_HTML_SANDBOX_HEADERS)


async def api_workspace_open_external(request: Request) -> JSONResponse:
    body = await request.json()
    rel_p = str(body.get("rel_path") or "logs").strip()
    open_mode = str(body.get("mode") or "reveal").strip()
    try:
        target = safe_workspace_path(rel_p)
        if open_mode == "direct" and target.is_file():
            if target.suffix.lower() in _DANGEROUS_OPEN_EXEC_EXTS:
                # Never ShellExecute dangerous script/executable files from workspace; reveal safely in Explorer instead
                subprocess.Popen(["explorer.exe", f"/select,{target}"])
                return JSONResponse({"ok": True, "path": str(target), "downgraded_to_reveal": True})
            os.startfile(str(target))
        elif target.is_file():
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
        else:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))
        return JSONResponse({"ok": True, "path": str(target)})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_file_save(request: Request) -> JSONResponse:
    body = await request.json()
    raw_rel = str(body.get("rel_path") or "")
    if raw_rel and raw_rel.endswith((" ", ".")):
        return JSONResponse({"ok": False, "error": "文件名末尾不能包含空格或句点"}, status_code=400)
    rel_p = raw_rel.strip()
    content = str(body.get("content") or "")
    force_snap = bool(body.get("force_snapshot", False))
    if not rel_p:
        return JSONResponse({"ok": False, "error": "路径不能为空"}, status_code=400)
    if not Path(rel_p).suffix:
        rel_p += ".md"
    if Path(rel_p).suffix.lower() not in _ALLOWED_TEXT_SAVE_EXTS:
        return JSONResponse(
            {
                "ok": False,
                "error": "创作编辑器仅支持保存纯文本文档（.md / .txt / .json / .csv），不支持直接写入该扩展名",
            },
            status_code=400,
        )
    try:
        target = safe_workspace_path(rel_p)
        ws_root = normalize_resolved_path(WORKSPACE_DIR)
        canon_rel = target.relative_to(ws_root).as_posix()
        if "/" not in canon_rel or canon_rel.split("/")[0].lower() in _RESERVED_TOP_DIRS_LOWER:
            return JSONResponse({"ok": False, "error": "请将文档保存在有效写作分类栏目下"}, status_code=400)
        prev_txt: str | None = None
        if target.is_file():
            existing_sz = target.stat().st_size
            if existing_sz > 300_000 and not bool(body.get("allow_overwrite_large", False)):
                existing_txt = await asyncio.to_thread(read_workspace_text_auto, target)
                if len(existing_txt) > 300_000 and len(content) < 280_000:
                    return JSONResponse(
                        {
                            "ok": False,
                            "large_file_protected": True,
                            "error": f"目标文档超过 30 万字（共 {len(existing_txt)} 字），已拦截直接覆盖以防截断丢失原内容",
                        },
                        status_code=409,
                    )
            if existing_sz < 1_500_000:
                try:
                    prev_txt = await asyncio.to_thread(read_workspace_text_auto, target)
                except Exception:
                    prev_txt = None
        b_len = await asyncio.to_thread(_atomic_write_text_sync, target, content)
        norm_rel = canon_rel
        if target.suffix.lower() in {".md", ".txt"}:
            await asyncio.to_thread(_record_history_snapshot_sync, norm_rel, content, prev_txt, force_snap)
        log.info("保存创作文档: %s (%d bytes)", norm_rel, b_len)
        return JSONResponse({"ok": True, "rel_path": norm_rel, "bytes": b_len})
    except Exception as exc:
        log.warning("保存文档失败 (%s): %s", rel_p, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


def _resolve_deletable_workspace_file(rel_p: str) -> Path:
    """Validate that `rel_p` points to a user document (blocking root files, system reserved dirs, and `.keep`)."""
    from backend.state import RESERVED_WORKSPACE_TOP_DIRS

    norm = str(rel_p or "").strip().replace("\\", "/").strip("/")
    if "/" not in norm:
        raise ValueError("禁止删除工作区根目录文件")
    top_dir = norm.split("/", 1)[0].lower()
    if top_dir in RESERVED_WORKSPACE_TOP_DIRS or top_dir.startswith("."):
        raise ValueError(f"系统保留目录受保护，禁止删除: {top_dir}")
    target = safe_workspace_path(norm)
    if target.name.lower() == ".keep":
        raise ValueError("内置目录保护文件 (.keep) 不可删除")
    return target


async def api_workspace_file_delete(request: Request) -> JSONResponse:
    rel_p = request.query_params.get("path") or ""
    try:
        target = _resolve_deletable_workspace_file(rel_p)
        if target.is_file():
            target.unlink()
            _cleanup_history_for_rel(str(rel_p or "").strip().replace("\\", "/").strip("/"))
            log.info("删除创作文档: %s", rel_p)
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_batch_delete(request: Request) -> JSONResponse:
    """Batch delete multiple workspace files and/or non-protected subfolders in one atomic call."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "无效的请求体"}, status_code=400)

    raw_files = body.get("files") if isinstance(body.get("files"), list) else []
    raw_folders = body.get("folders") if isinstance(body.get("folders"), list) else []
    if not raw_files and not raw_folders:
        return JSONResponse({"ok": False, "error": "未选择任何待删除的文档或文件夹"}, status_code=400)

    deleted_folders: list[str] = []
    deleted_files: list[str] = []
    skipped: list[dict[str, str]] = []

    # Sort folders shallowest-first or deepest-first: deepest-first avoids parent-child ordering issues,
    # or deduplicate child folders covered by selected parent folders.
    norm_folders = sorted(
        {str(p or "").strip().replace("\\", "/").strip("/") for p in raw_folders if str(p or "").strip()},
        key=lambda s: (s.count("/"), len(s)),
    )
    for rel_f_raw in norm_folders:
        try:
            target_dir, canon_f = _resolve_guarded_subfolder(rel_f_raw, "删除")
            if any(canon_f == done or canon_f.startswith(done + "/") for done in deleted_folders):
                continue
            if target_dir.is_dir():
                _cleanup_history_for_dir(target_dir)
                shutil.rmtree(target_dir)
                deleted_folders.append(canon_f)
        except Exception as exc:
            skipped.append({"path": rel_f_raw, "reason": str(exc)})

    if deleted_folders:
        wmeta = load_writing_meta()
        fi = dict(wmeta.get("folder_icons") or {})
        changed_fi = False
        for k in list(fi.keys()):
            if any(k == df or k.startswith(df + "/") for df in deleted_folders):
                fi.pop(k, None)
                changed_fi = True
        if changed_fi:
            wmeta["folder_icons"] = fi
            save_writing_meta(wmeta)

    norm_files = sorted(
        {str(p or "").strip().replace("\\", "/").strip("/") for p in raw_files if str(p or "").strip()}
    )
    for rel_p in norm_files:
        if any(rel_p.startswith(df + "/") for df in deleted_folders):
            deleted_files.append(rel_p)
            continue
        try:
            target_fp = _resolve_deletable_workspace_file(rel_p)
            if target_fp.is_file():
                target_fp.unlink()
                _cleanup_history_for_rel(rel_p)
                deleted_files.append(rel_p)
        except Exception as exc:
            skipped.append({"path": rel_p, "reason": str(exc)})

    log.info(
        "批量删除写作目录项: 成功删除 %d 篇文档, %d 个文件夹 (跳过 %d 项)",
        len(deleted_files),
        len(deleted_folders),
        len(skipped),
    )
    return JSONResponse(
        {
            "ok": True,
            "deleted_files": deleted_files,
            "deleted_folders": deleted_folders,
            "deleted_file_count": len(deleted_files),
            "deleted_folder_count": len(deleted_folders),
            "skipped": skipped,
        }
    )


async def api_workspace_sync_pc_states(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"] or not ACTIVE_SESSION["character_states"]:
        return JSONResponse({"ok": False, "error": "请先在板块一提取含有角色状态名片（如 HP/MP）的跑团群记录"}, status_code=400)

    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"# 🎭 当前小队实时状态看板（源自：{ACTIVE_SESSION['chat_name']}）",
        "",
        f"> 最后从 QQ 群名片同步时间：`{now_s}` ｜ 统计区间：`{ACTIVE_SESSION['period_label']}`",
        "",
        "| 角色名 | QQ号 | 期初名片快照 | 最新实时名片 | 本场净变化 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    def _esc_cell(v: Any) -> str:
        return str(v or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()

    for cs in ACTIVE_SESSION["character_states"]:
        deltas = _esc_cell("、".join(cs.get("net_deltas") or []) or "无数值增减")
        lines.append(
            f"| **{_esc_cell(cs.get('character'))}** | `{_esc_cell(cs.get('sender_uin'))}` | `{_esc_cell(cs.get('initial_card'))}` | **`{_esc_cell(cs.get('final_card'))}`** | {deltas} |"
        )

    if ACTIVE_SESSION["status_changes"]:
        lines.extend(["", "## ⚡ 本场血条/资源变动时间轴", ""])
        for ev in ACTIVE_SESSION["status_changes"][-40:]:
            d_txt = "，".join(ev["deltas"]) if ev["deltas"] else f"变更为 `{ev['new_card']}`"
            lines.append(f"- `{ev['time']}` **{ev['character']}**：{d_txt}  *(触发语境：{ev['message_preview'][:45]})*")

    rel_p = "characters/当前小队实时状态看板.md"
    target = safe_workspace_path(rel_p)
    body_md = "\n".join(lines) + "\n"
    target.write_text(body_md, encoding="utf-8")
    log.info("已从 QQ 群名片同步角色血条看板: %s (%d 人)", rel_p, len(ACTIVE_SESSION["character_states"]))
    return JSONResponse({"ok": True, "rel_path": rel_p, "content": body_md, "count": len(ACTIVE_SESSION["character_states"])})


async def api_workspace_history_list(request: Request) -> JSONResponse:
    """Pain point #02: List latest 20 local history snapshots for a document."""
    rel_p = (request.query_params.get("path") or "").strip().replace("\\", "/").lstrip("/")
    if not rel_p:
        return JSONResponse({"ok": False, "error": "缺少文档路径"}, status_code=400)

    def _scan_hist() -> list[dict[str, Any]]:
        bucket = _history_bucket_dir(rel_p)
        if not bucket.is_dir():
            return []
        out_items: list[dict[str, Any]] = []
        for fp in sorted(bucket.glob("*.md"), reverse=True)[:20]:
            st = fp.stat()
            txt = fp.read_text(encoding="utf-8", errors="replace")
            out_items.append(
                {
                    "id": fp.name,
                    "time": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "char_count": len(txt),
                    "line_count": txt.count("\n") + 1,
                    "preview": re.sub(r"\s+", " ", txt).strip()[:120],
                }
            )
        return out_items

    out = await asyncio.to_thread(_scan_hist)
    return JSONResponse({"ok": True, "rel_path": rel_p, "snapshots": out})


async def api_workspace_history_content(request: Request) -> JSONResponse:
    """Pain point #02: Fetch full content of a historical snapshot for preview or 1-click restore."""
    rel_p = (request.query_params.get("path") or "").strip().replace("\\", "/").lstrip("/")
    snap_id = Path(request.query_params.get("id") or "").name
    if not rel_p or not snap_id:
        return JSONResponse({"ok": False, "error": "缺少路径或快照 ID"}, status_code=400)

    def _read_snap() -> str | None:
        snap_file = _history_bucket_dir(rel_p) / snap_id
        if not snap_file.is_file():
            return None
        return snap_file.read_text(encoding="utf-8", errors="replace")

    txt = await asyncio.to_thread(_read_snap)
    if txt is None:
        return JSONResponse({"ok": False, "error": "该历史快照不存在"}, status_code=404)
    return JSONResponse({"ok": True, "rel_path": rel_p, "id": snap_id, "content": txt})


async def api_workspace_paste_image(request: Request) -> JSONResponse:
    """Pain point #04: Save pasted clipboard image to `workspace/assets/` and return clean Markdown image syntax."""
    ctype = (request.headers.get("content-type") or "").lower()
    raw_bytes = b""
    orig_name = "paste.png"
    doc_rel = ""

    _MAX_PASTE_IMG_BYTES = 25 * 1024 * 1024
    if "multipart/form-data" in ctype:
        form = await request.form()
        doc_rel = str(form.get("doc_rel_path") or "").strip().replace("\\", "/").lstrip("/")
        uf = form.get("file")
        if uf is None:
            files = form.getlist("files")
            uf = files[0] if files else None
        if uf is not None:
            orig_name = str(getattr(uf, "filename", "paste.png") or "paste.png")
            raw_bytes = await uf.read(_MAX_PASTE_IMG_BYTES + 1)
            if len(raw_bytes) > _MAX_PASTE_IMG_BYTES:
                return JSONResponse({"ok": False, "error": "粘贴图片体积超过 25MB 上限"}, status_code=413)
    else:
        body = await request.json()
        doc_rel = str(body.get("doc_rel_path") or "").strip().replace("\\", "/").lstrip("/")
        orig_name = str(body.get("filename") or "paste.png")
        data_url = str(body.get("data_url") or "").strip()
        if "," in data_url:
            import base64

            b64_part = data_url.split(",", 1)[1]
            if len(b64_part) > int(_MAX_PASTE_IMG_BYTES * 1.4):
                return JSONResponse({"ok": False, "error": "粘贴图片体积超过 25MB 上限"}, status_code=413)
            try:
                raw_bytes = base64.b64decode(b64_part)
            except Exception:
                return JSONResponse({"ok": False, "error": "无效的 Base64 图片数据"}, status_code=400)
            if len(raw_bytes) > _MAX_PASTE_IMG_BYTES:
                return JSONResponse({"ok": False, "error": "粘贴图片体积超过 25MB 上限"}, status_code=413)

    if not raw_bytes:
        return JSONResponse({"ok": False, "error": "剪贴板图片内容为空"}, status_code=400)

    # Detect image format strictly by magic header (reject non-image spoofed/script bytes)
    if raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
        ext = ".gif"
    elif raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif raw_bytes[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        ext = ".webp"
    elif raw_bytes[:2] == b"BM":
        ext = ".bmp"
    else:
        return JSONResponse({"ok": False, "error": "剪贴板数据不是受支持的有效图片格式（仅支持 PNG / JPG / GIF / WEBP / BMP）"}, status_code=400)

    try:
        import io as _io
        from PIL import Image

        with Image.open(_io.BytesIO(raw_bytes)) as im_chk:
            iw, ih = im_chk.size
            if iw <= 0 or ih <= 0 or iw * ih > 36_000_000:
                return JSONResponse({"ok": False, "error": "粘贴图片尺寸异常或超过 3600 万像素安全上限"}, status_code=400)
            im_chk.verify()
    except Exception:
        return JSONResponse({"ok": False, "error": "粘贴的图片数据已损坏或不完整，无法解码"}, status_code=400)

    assets_dir = WORKSPACE_DIR / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    fname = f"paste_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}{ext}"
    dst = assets_dir / fname
    dst.write_bytes(raw_bytes)
    asset_rel = f"assets/{fname}"

    if doc_rel:
        try:
            doc_parent = safe_workspace_path(doc_rel).parent
            md_href = os.path.relpath(str(dst), str(doc_parent)).replace("\\", "/")
        except Exception:
            md_href = asset_rel
    else:
        md_href = asset_rel

    raw_url = f"/api/workspace/raw-file?path={urllib.parse.quote(asset_rel)}"
    log.info("剪贴板贴图已落盘: %s (%d bytes)", asset_rel, len(raw_bytes))
    return JSONResponse(
        {
            "ok": True,
            "file_name": fname,
            "asset_rel": asset_rel,
            "md_href": md_href,
            "markdown": f"![截图]({md_href})",
            "raw_url": raw_url,
        }
    )


def _search_workspace_sync(query: str, limit: int = 60) -> list[dict[str, Any]]:
    q = query.strip().lower()
    if not q:
        return []
    tokens = [t for t in re.split(r"\s+", q) if t]
    wmeta = load_writing_meta()
    results: list[dict[str, Any]] = []
    text_exts = {".md", ".txt", ".json"}

    for cat in wmeta["categories"]:
        cid = cat["id"]
        clabel = cat["label"]
        _folders, files = scan_module_tree(cid, wmeta.get("folder_icons"))
        for f in files:
            rel_p = f["rel_path"]
            fname = f["name"]
            hay_title = f"{fname} {rel_p}".lower()
            title_hit = all(tok in hay_title for tok in tokens)
            if title_hit:
                results.append(
                    {
                        "rel_path": rel_p,
                        "name": fname,
                        "category_id": cid,
                        "category_label": clabel,
                        "match_type": "title",
                        "line_no": 1,
                        "snippet": f"标题/路径匹配：{rel_p}",
                        "score": 100,
                    }
                )

            fp = WORKSPACE_DIR / rel_p
            if fp.suffix.lower() not in text_exts or f.get("size", 0) > 20_000_000:
                continue
            try:
                body = read_workspace_text_auto(fp)
            except Exception:
                continue
            body_low = body.lower()
            if not all(tok in body_low for tok in tokens):
                continue

            matched_lines = 0
            for ln_idx, ln in enumerate(body.splitlines(), 1):
                ln_low = ln.lower()
                if any(tok in ln_low for tok in tokens):
                    clean_snip = ln.strip()
                    if len(clean_snip) > 140:
                        pos = ln_low.find(tokens[0])
                        start = max(0, pos - 40)
                        clean_snip = ("…" if start > 0 else "") + clean_snip[start : start + 130] + "…"
                    results.append(
                        {
                            "rel_path": rel_p,
                            "name": fname,
                            "category_id": cid,
                            "category_label": clabel,
                            "match_type": "content",
                            "line_no": ln_idx,
                            "snippet": clean_snip,
                            "score": 85 if all(tok in ln_low for tok in tokens) else 65,
                        }
                    )
                    matched_lines += 1
                    if matched_lines >= 3:
                        break
            if len(results) >= limit * 2:
                break

    results.sort(key=lambda x: (-x["score"], x["rel_path"], x["line_no"]))
    # Deduplicate same file+line
    seen: set[tuple[str, int]] = set()
    dedup: list[dict[str, Any]] = []
    for r in results:
        key = (r["rel_path"], r["line_no"])
        if key in seen:
            continue
        seen.add(key)
        r.pop("score", None)
        dedup.append(r)
        if len(dedup) >= limit:
            break
    return dedup


async def api_workspace_search(request: Request) -> JSONResponse:
    """Pain point #06: Global Ctrl+K / Ctrl+P full-text & title search across all writing modules."""
    q = (request.query_params.get("q") or "").strip()
    if not q:
        return JSONResponse({"ok": True, "query": "", "results": []})
    t0 = time.perf_counter()
    hits = await asyncio.to_thread(_search_workspace_sync, q, 60)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return JSONResponse({"ok": True, "query": q, "elapsed_ms": elapsed_ms, "results": hits})


def _find_backlinks_sync(target_rel: str) -> list[dict[str, Any]]:
    norm_target = target_rel.replace("\\", "/").lstrip("/")
    stem = Path(norm_target).stem.strip()
    if not stem:
        return []
    # Also match stripped numeric prefix e.g. `03_新地平` -> `新地平` if >= 2 chars
    alt_stem = re.sub(r"^\d+[_.\-\s]+", "", stem).strip()
    candidates = [stem]
    if alt_stem and alt_stem != stem and len(alt_stem) >= 2:
        candidates.append(alt_stem)

    wiki_patterns = [f"[[{c}]]".lower() for c in candidates] + [f"[[{c}|".lower() for c in candidates]
    wmeta = load_writing_meta()
    backlinks: list[dict[str, Any]] = []

    for cat in wmeta["categories"]:
        cid = cat["id"]
        clabel = cat["label"]
        _folders, files = scan_module_tree(cid, wmeta.get("folder_icons"))
        for f in files:
            rel_p = f["rel_path"]
            if rel_p == norm_target:
                continue
            fp = WORKSPACE_DIR / rel_p
            if fp.suffix.lower() not in {".md", ".txt"} or f.get("size", 0) > 20_000_000:
                continue
            try:
                txt = read_workspace_text_auto(fp)
            except Exception:
                continue
            txt_low = txt.lower()
            is_wiki = any(wp in txt_low for wp in wiki_patterns)
            is_mention = is_wiki or any(len(c) >= 2 and c.lower() in txt_low for c in candidates)
            if not is_mention:
                continue

            hit_line = 1
            hit_snip = ""
            for idx, ln in enumerate(txt.splitlines(), 1):
                ll = ln.lower()
                if any(wp in ll for wp in wiki_patterns) or any(len(c) >= 2 and c.lower() in ll for c in candidates):
                    hit_line = idx
                    hit_snip = ln.strip()[:130]
                    break
            backlinks.append(
                {
                    "rel_path": rel_p,
                    "name": f["name"],
                    "category_id": cid,
                    "category_label": clabel,
                    "line_no": hit_line,
                    "snippet": hit_snip,
                    "is_wikilink": is_wiki,
                }
            )
    backlinks.sort(key=lambda x: (0 if x["is_wikilink"] else 1, x["rel_path"]))
    return backlinks[:40]


async def api_workspace_backlinks(request: Request) -> JSONResponse:
    """Pain point #12: Bidirectional backlinks panel showing all worldbook/log entries mentioning this document."""
    rel_p = (request.query_params.get("path") or "").strip()
    if not rel_p:
        return JSONResponse({"ok": True, "backlinks": []})
    items = await asyncio.to_thread(_find_backlinks_sync, rel_p)
    return JSONResponse({"ok": True, "rel_path": rel_p, "backlinks": items})


def _build_chronicle_sync() -> dict[str, Any]:
    """Pain point #20: Group `logs/` archived sessions into a chronological campaign chronicle timeline."""
    _folders, files = scan_module_tree("logs")
    entries: list[dict[str, Any]] = []
    # Match only valid calendar YYYY-MM-DD / YYYYMMDD dates (19xx/20xx, month 01-12, day 01-31) not embedded inside 9-10 digit QQ group IDs
    date_re = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_./]?(0[1-9]|1[0-2])[-_./]?(0[1-9]|[12]\d|3[01])(?!\d)")

    for f in files:
        rel_p = f["rel_path"]
        name = f["name"]
        sub_dir = f.get("sub_dir") or ""
        fp = WORKSPACE_DIR / rel_p
        ext = fp.suffix.lower()

        campaign = sub_dir.split("/")[0] if sub_dir else ""
        session_date = ""
        msg_count = 0
        summary = ""

        m_dt = date_re.search(name)
        if m_dt:
            session_date = f"{m_dt.group(1)}-{m_dt.group(2)}-{m_dt.group(3)}"

        if not campaign:
            # Infer campaign prefix before `_` or date
            clean_stem = re.sub(r"_(纯净无括号版|全量含括号版|排版|自动同步_纯净版|自动同步_全量版|自动同步)$", "", fp.stem)
            parts = [p for p in re.split(r"[_｜|-]+", clean_stem) if p and not re.fullmatch(r"\d{6,14}", p)]
            campaign = parts[0] if parts else "默认跑团归档"

        if ext == ".json" and f.get("size", 0) < 5_000_000:
            try:
                j = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
                campaign = str(j.get("chat_name") or campaign)
                msgs = j.get("messages") or []
                msg_count = len(msgs)
                if msgs and msgs[0].get("time"):
                    session_date = str(msgs[0]["time"])[:10]
                summary = f"结构化记录 · 共 {msg_count} 条消息"
            except Exception:
                pass
        elif ext in {".md", ".txt"} and f.get("size", 0) < 2_000_000:
            try:
                head = fp.read_text(encoding="utf-8", errors="replace")[:4000]
                if not session_date:
                    m_h = re.search(r"(20\d{2}-\d{2}-\d{2})", head)
                    if m_h:
                        session_date = m_h.group(1)
                non_empty = [ln.strip() for ln in head.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                summary = (non_empty[0][:100] if non_empty else f"{round(f['size']/1024, 1)} KB")
            except Exception:
                pass

        if not session_date:
            session_date = datetime.fromtimestamp(fp.stat().st_mtime).strftime("%Y-%m-%d")
        if not summary:
            summary = f"{ext.upper().lstrip('.')} 归档 · {round(f['size']/1024, 1)} KB"

        variant = "纯净版" if "纯净" in name else ("全量版" if "全量" in name else ext.upper().lstrip("."))
        entries.append(
            {
                "rel_path": rel_p,
                "name": name,
                "campaign": campaign,
                "date": session_date,
                "mtime": f["mtime"],
                "size_kb": round(f["size"] / 1024, 1),
                "variant": variant,
                "msg_count": msg_count,
                "summary": summary,
            }
        )

    entries.sort(key=lambda x: (x["date"], x["mtime"]), reverse=True)
    campaigns_map: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        campaigns_map.setdefault(e["campaign"], []).append(e)

    campaigns = [
        {"campaign": k, "count": len(v), "latest_date": v[0]["date"], "items": v}
        for k, v in campaigns_map.items()
    ]
    campaigns.sort(key=lambda c: c["latest_date"], reverse=True)
    return {"campaigns": campaigns, "total": len(entries)}


async def api_workspace_chronicle(request: Request) -> JSONResponse:
    """Pain point #20: Campaign Chronicle timeline endpoint."""
    data = await asyncio.to_thread(_build_chronicle_sync)
    return JSONResponse({"ok": True, **data})


def _markdown_to_print_html(md_text: str, doc_title: str, doc_dir: Path) -> str:
    """Convert workspace Markdown (headings, tables, lists, Fate Clocks, local images) into crisp A4 book HTML."""
    ws_root = normalize_resolved_path(WORKSPACE_DIR)

    def _inline_fmt(s: str) -> str:
        esc = html_lib.escape(s)

        # Images `![alt](href)` -> resolve strictly within `WORKSPACE_DIR` as `file:///` URI for headless Chromium PDF
        def _repl_img(m: re.Match[str]) -> str:
            alt_t, raw_src = m.group(1), html_lib.unescape(m.group(2).strip())
            resolved = ""
            if raw_src.startswith(("http://", "https://", "data:image/")):
                resolved = raw_src
            elif raw_src.startswith("file:"):
                try:
                    parsed_u = urllib.parse.urlparse(raw_src)
                    local_p = normalize_resolved_path(Path(urllib.parse.unquote(parsed_u.path.lstrip("/") if os.name == "nt" else parsed_u.path)))
                    if local_p.is_file() and local_p.is_relative_to(ws_root):
                        opt_chosen, _m, _e, _g = prepare_optimized_embed_image(local_p, compress_oversized=True)
                        resolved = opt_chosen.resolve().as_uri()
                except Exception:
                    resolved = ""
            else:
                rel_candidate = raw_src
                if raw_src.startswith("/api/workspace/raw-file"):
                    q_map = urllib.parse.parse_qs(urllib.parse.urlparse(raw_src).query)
                    rel_candidate = (q_map.get("path") or [""])[0]
                unq = urllib.parse.unquote(rel_candidate).strip()
                if unq:
                    chosen: Path | None = None
                    for base_d in (doc_dir, WORKSPACE_DIR):
                        try:
                            cand = normalize_resolved_path(base_d / unq.lstrip("/\\"))
                            if cand.is_file() and cand.is_relative_to(ws_root):
                                chosen = cand
                                break
                        except Exception:
                            continue
                    if chosen is not None:
                        opt_chosen, _m, _e, _g = prepare_optimized_embed_image(chosen, compress_oversized=True)
                        resolved = opt_chosen.resolve().as_uri()
            if not resolved:
                return f'<span style="color:#64748b;font-size:12px;">[配图：{alt_t or "未找到本地文件"}]</span>'
            return f'<div style="margin:10px 0;"><img src="{html_lib.escape(resolved)}" alt="{alt_t}" style="max-width:100%;max-height:460px;border-radius:6px;" /></div>'

        code_spans: list[str] = []

        def _stash_code(m: re.Match[str]) -> str:
            idx_c = len(code_spans)
            code_spans.append(m.group(1))
            return f"\x00C{idx_c}\x00"

        def _repl_link(m: re.Match[str]) -> str:
            label = m.group(1)
            raw_href = html_lib.unescape(m.group(2)).strip()
            low_href = raw_href.lower()
            if low_href.startswith(("https://", "http://", "mailto:", "#")):
                safe_href = html_lib.escape(raw_href, quote=True)
                return f'<a href="{safe_href}" style="color:#2563eb;text-decoration:none;">{label}</a>'
            return label

        esc = re.sub(r"`([^`]+)`", _stash_code, esc)
        esc = re.sub(r"!\[([^\]]*)\]\(((?:[^()]+|\([^()]*\))+)\)", _repl_img, esc)
        esc = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: f'<span style="color:#1d4ed8;font-weight:600;">{m.group(2) or m.group(1)}</span>', esc)
        esc = re.sub(r"\[([^\]]+)\]\(((?:[^()\s]+|\([^()\s]*\))+)\)", _repl_link, esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", esc)
        esc = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", esc)
        if code_spans:
            esc = re.sub(
                r"\x00C(\d+)\x00",
                lambda m: f'<code style="background:#f1f5f9;padding:1px 5px;border-radius:4px;font-family:Consolas,monospace;font-size:12px;">{code_spans[int(m.group(1))]}</code>',
                esc,
            )
        return esc

    lines = md_text.splitlines()
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    tbl_buf: list[list[str]] = []

    def _flush_table() -> None:
        if not tbl_buf:
            return
        rows = [r for idx, r in enumerate(tbl_buf) if not (idx == 1 and all(re.fullmatch(r"[:\-\s]+", c) for c in r))]
        if rows:
            out.append('<table style="width:100%;border-collapse:collapse;margin:12px 0;font-size:12.5px;">')
            out.append("<thead><tr>" + "".join(f'<th style="border:1px solid #cbd5e1;background:#f8fafc;padding:7px 10px;text-align:left;">{_inline_fmt(c)}</th>' for c in rows[0]) + "</tr></thead>")
            if len(rows) > 1:
                out.append("<tbody>")
                for r in rows[1:]:
                    out.append("<tr>" + "".join(f'<td style="border:1px solid #cbd5e1;padding:6px 10px;">{_inline_fmt(c)}</td>' for c in r) + "</tr>")
                out.append("</tbody>")
            out.append("</table>")
        tbl_buf.clear()

    for ln in lines:
        if ln.strip().startswith("```"):
            _flush_table()
            if in_code:
                out.append('<pre style="background:#0f172a;color:#f8fafc;padding:12px 14px;border-radius:8px;font-size:12px;overflow-x:auto;white-space:pre-wrap;">' + html_lib.escape("\n".join(code_buf)) + "</pre>")
                code_buf.clear()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(ln)
            continue

        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            # State-machine table row splitter: ignore `|` inside inline code, `[[wiki|alias]]`, and escaped `\|`
            inner_row = s[1:-1]
            cells: list[str] = []
            cur_c: list[str] = []
            in_inline_code = False
            wiki_depth = 0
            ci = 0
            n_row = len(inner_row)
            while ci < n_row:
                ch = inner_row[ci]
                if ch == "\\" and ci + 1 < n_row and inner_row[ci + 1] == "|":
                    cur_c.append("|")
                    ci += 2
                    continue
                if ch == "`":
                    in_inline_code = not in_inline_code
                    cur_c.append(ch)
                    ci += 1
                    continue
                if not in_inline_code:
                    if inner_row[ci : ci + 2] == "[[":
                        wiki_depth += 1
                        cur_c.append("[[")
                        ci += 2
                        continue
                    if inner_row[ci : ci + 2] == "]]" and wiki_depth > 0:
                        wiki_depth -= 1
                        cur_c.append("]]")
                        ci += 2
                        continue
                    if ch == "|" and wiki_depth == 0:
                        cells.append("".join(cur_c).strip())
                        cur_c = []
                        ci += 1
                        continue
                cur_c.append(ch)
                ci += 1
            cells.append("".join(cur_c).strip())
            tbl_buf.append(cells)
            continue
        else:
            _flush_table()

        if not s:
            out.append('<div style="height:6px;"></div>')
            continue
        if re.fullmatch(r"[-*_]{3,}", s):
            out.append('<hr style="border:none;border-top:1px solid #cbd5e1;margin:16px 0;" />')
            continue
        m_clk = re.match(r"^(?:#{1,6}\s*)?[-*+]?\s*【命刻】\s*(.+?)(?:\s+|(?=`))`?(\d+)\s*/\s*(\d+)`?\s*$", s)
        if m_clk:
            cname, cur_v, max_v = m_clk.group(1).strip(), int(m_clk.group(2)), max(1, int(m_clk.group(3)))
            pct = min(100, round(cur_v * 100 / max_v))
            out.append(
                f'<div style="border:1px solid #cbd5e1;background:#f8fafc;border-radius:8px;padding:10px 14px;margin:10px 0;">'
                f'<div style="font-weight:700;color:#0f172a;">⏳ 【命刻】{html_lib.escape(cname)} — {cur_v} / {max_v}</div>'
                f'<div style="height:8px;background:#e2e8f0;border-radius:99px;margin-top:6px;overflow:hidden;"><div style="width:{pct}%;height:100%;background:#0099ff;"></div></div>'
                f"</div>"
            )
            continue
        m_h = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m_h:
            lvl = len(m_h.group(1))
            sizes = {1: "22px", 2: "18px", 3: "15.5px", 4: "14px", 5: "13px", 6: "12.5px"}
            bdr = "border-bottom:1.5px solid #e2e8f0;padding-bottom:6px;" if lvl <= 2 else ""
            out.append(f'<h{lvl} style="font-size:{sizes[lvl]};color:#0f172a;margin:18px 0 8px;{bdr}">{_inline_fmt(m_h.group(2))}</h{lvl}>')
            continue
        if s == "<details>":
            out.append('<details open style="margin:10px 0;padding:8px 12px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc;">')
            continue
        if s == "</details>":
            out.append("</details>")
            continue
        if s.startswith("<summary>") and s.endswith("</summary>"):
            sum_inner = s[len("<summary>") : -len("</summary>")]
            sum_inner = re.sub(r"</?b>", "**", sum_inner, flags=re.IGNORECASE)
            out.append(f'<summary style="font-weight:700;color:#0f172a;margin-bottom:6px;">{_inline_fmt(sum_inner)}</summary>')
            continue
        if s.startswith(">"):
            out.append(f'<blockquote style="margin:8px 0;padding:8px 14px;border-left:4px solid #3b82f6;background:#f8fafc;color:#334155;">{_inline_fmt(s.lstrip("> "))}</blockquote>')
            continue
        m_ul = re.match(r"^(\s*)[-*+]\s+(.+)$", ln)
        if m_ul:
            pad_px = min(80, len(m_ul.group(1)) * 10)
            out.append(f'<div style="margin:4px 0 4px {pad_px}px;">• {_inline_fmt(m_ul.group(2))}</div>')
            continue
        m_ol = re.match(r"^(\s*)(\d+)\.\s+(.+)$", ln)
        if m_ol:
            pad_px = min(80, len(m_ol.group(1)) * 10)
            out.append(f'<div style="margin:4px 0 4px {pad_px}px;"><strong>{m_ol.group(2)}.</strong> {_inline_fmt(m_ol.group(3))}</div>')
            continue
        out.append(f'<p style="margin:6px 0;line-height:1.8;color:#1e293b;">{_inline_fmt(ln)}</p>')

    _flush_table()
    if in_code and code_buf:
        out.append(
            '<pre style="background:#0f172a;color:#f8fafc;padding:12px 14px;border-radius:8px;font-size:12px;overflow-x:auto;white-space:pre-wrap;">'
            + html_lib.escape("\n".join(code_buf))
            + "</pre>"
        )
        code_buf.clear()
    body_html = "\n".join(out)
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'/>"
        f"<title>{html_lib.escape(doc_title)}</title>"
        "<style>"
        "body{font-family:'Microsoft YaHei','PingFang SC','Noto Serif SC',sans-serif;font-size:13.5px;color:#0f172a;max-width:780px;margin:0 auto;}"
        "img,table,pre,blockquote{page-break-inside:avoid;}"
        "h1,h2,h3{page-break-after:avoid;}"
        "</style></head><body>"
        + body_html
        + "</body></html>"
    )


async def api_workspace_export_pdf(request: Request) -> JSONResponse:
    """Pain point #25: Export any Block 3 Markdown document into an A4 book-formatted vector PDF."""
    body = await request.json()
    rel_p = str(body.get("rel_path") or "").strip().replace("\\", "/").lstrip("/")
    raw_content = body.get("content")
    use_disk_full = bool(body.get("use_disk_full", False))
    try:
        if rel_p:
            src_path = safe_workspace_path(rel_p)
            doc_dir = src_path.parent
            doc_title = src_path.stem
            if use_disk_full or raw_content is None:
                md_text = await asyncio.to_thread(read_workspace_text_auto, src_path) if src_path.is_file() else ""
            else:
                md_text = str(raw_content)
        else:
            doc_dir = WORKSPACE_DIR / "drafts"
            doc_title = str(body.get("title") or "未命名设定集")
            md_text = str(raw_content or "")

        if not md_text.strip():
            return JSONResponse({"ok": False, "error": "文档内容为空，无法导出 PDF"}, status_code=400)

        html_doc = await asyncio.to_thread(_markdown_to_print_html, md_text, doc_title, doc_dir)
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", doc_title).strip(" .") or "导出设定"
        if safe_stem.split(".", 1)[0].upper() in _WIN_RESERVED_PDF_STEMS:
            safe_stem = f"_{safe_stem}"
        out_rel = f"logs/导出PDF/{safe_stem}.pdf"
        out_abs = safe_workspace_path(out_rel)
        out_abs.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf_md:
            tf_md.write(html_doc)
            tmp_md_html = Path(tf_md.name)
        del html_doc
        try:
            wres = await WORKER_SUPERVISOR.run_task(
                "render_pdf",
                {"html_path": str(tmp_md_html), "out_pdf_path": str(out_abs), "doc_title": doc_title},
                timeout_sec=180.0,
            )
            written_bytes = int(wres.get("written_bytes", 0))
            if written_bytes <= 0 or not out_abs.is_file() or out_abs.stat().st_size <= 0:
                out_abs.unlink(missing_ok=True)
                raise RuntimeError("生成的 PDF 文件为空")
        except Exception:
            out_abs.unlink(missing_ok=True)
            raise
        finally:
            tmp_md_html.unlink(missing_ok=True)
            gc.collect()

        log.info("板块三文档导出印刷级 PDF 成功: %s (%d bytes)", out_rel, written_bytes)
        return JSONResponse(
            {
                "ok": True,
                "rel_path": out_rel,
                "abs_path": str(out_abs),
                "bytes": written_bytes,
            }
        )
    except Exception as exc:
        log.warning("导出写作文档 PDF 失败: %s", exc)
        return JSONResponse({"ok": False, "error": f"导出 PDF 失败：{exc}"}, status_code=500)


BLOCK3_ROUTES = [
    Route("/api/workspace/tree", api_workspace_tree),
    Route("/api/workspace/category", api_workspace_category_create, methods=["POST"]),
    Route("/api/workspace/category", api_workspace_category_update, methods=["PUT"]),
    Route("/api/workspace/category", api_workspace_category_delete, methods=["DELETE"]),
    Route("/api/workspace/item-icon", api_workspace_set_item_icon, methods=["POST"]),
    Route("/api/icon-library", api_icon_library_list, methods=["GET"]),
    Route("/api/icon-library/upload", api_icon_library_upload, methods=["POST"]),
    Route("/api/icon-library/open-folder", api_icon_library_open_folder, methods=["POST"]),
    Route("/api/icon-library/img/{file_name:path}", api_icon_library_img, methods=["GET"]),
    Route("/api/icon-library/img/{file_name:path}", api_icon_library_delete, methods=["DELETE"]),
    Route("/api/workspace/folder", api_workspace_folder_create, methods=["POST"]),
    Route("/api/workspace/folder", api_workspace_folder_rename, methods=["PUT"]),
    Route("/api/workspace/folder", api_workspace_folder_delete, methods=["DELETE"]),
    Route("/api/workspace/file", api_workspace_file_get, methods=["GET"]),
    Route("/api/workspace/file", api_workspace_file_save, methods=["POST"]),
    Route("/api/workspace/file", api_workspace_file_delete, methods=["DELETE"]),
    Route("/api/workspace/batch-delete", api_workspace_batch_delete, methods=["POST"]),
    Route("/api/workspace/raw-file", api_workspace_raw_file, methods=["GET"]),
    Route("/api/workspace/raw-html", api_workspace_raw_html, methods=["GET"]),
    Route("/api/workspace/open-external", api_workspace_open_external, methods=["POST"]),
    Route("/api/workspace/sync-pc-states", api_workspace_sync_pc_states, methods=["POST"]),
    Route("/api/workspace/history", api_workspace_history_list, methods=["GET"]),
    Route("/api/workspace/history-content", api_workspace_history_content, methods=["GET"]),
    Route("/api/workspace/paste-image", api_workspace_paste_image, methods=["POST"]),
    Route("/api/workspace/search", api_workspace_search, methods=["GET"]),
    Route("/api/workspace/backlinks", api_workspace_backlinks, methods=["GET"]),
    Route("/api/workspace/chronicle", api_workspace_chronicle, methods=["GET"]),
    Route("/api/workspace/export-pdf", api_workspace_export_pdf, methods=["POST"]),
]
