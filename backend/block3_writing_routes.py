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
    safe_workspace_path,
    save_writing_meta,
    scan_module_tree,
)

log = get_block_logger("block3")

_RESERVED_TOP_DIRS = {"assets", "uploads_raw", "uploads_parsed", ".mounted_context", ".history"}
_PROTECTED_BUILTIN_SUBFOLDERS = {rel for rel, _ic in BUILTIN_RULEBOOK_SUBFOLDERS}
_HISTORY_ROOT = WORKSPACE_DIR / ".history"


def _history_bucket_dir(norm_rel: str) -> Path:
    digest = hashlib.sha1(norm_rel.lower().encode("utf-8")).hexdigest()[:16]
    safe_stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", Path(norm_rel).stem)[:24] or "doc"
    return _HISTORY_ROOT / f"{safe_stem}_{digest}"


def _record_history_snapshot_sync(norm_rel: str, content: str, prev_content: str | None = None, force: bool = False) -> None:
    """Pain point #02: Local Time-Machine snapshot recorder (retains latest 20 versions when diff >= 15 chars)."""
    bucket = _history_bucket_dir(norm_rel)
    bucket.mkdir(parents=True, exist_ok=True)
    snaps = sorted(bucket.glob("*.md"))

    # If file existed prior to first snapshot and had different text, preserve original baseline first
    if not snaps and prev_content is not None and prev_content != content and prev_content.strip():
        ts0 = datetime.now().strftime("%Y%m%d_%H%M%S") + "_000_init"
        (bucket / f"{ts0}.md").write_text(prev_content, encoding="utf-8")
        snaps = sorted(bucket.glob("*.md"))

    if snaps and not force:
        latest_txt = snaps[-1].read_text(encoding="utf-8", errors="replace")
        if latest_txt == content:
            return
        # Record snapshot when content delta >= 15 chars or line count changed or >= 90s elapsed since last snapshot
        char_diff = abs(len(content) - len(latest_txt))
        age_sec = time.time() - snaps[-1].stat().st_mtime
        if char_diff < 15 and age_sec < 90 and sum(1 for a, b in zip(content, latest_txt) if a != b) < 15:
            return

    ts_now = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
    snap_file = bucket / f"{ts_now}.md"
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

    base_slug = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", label).strip(". _")[:32] or f"栏目_{int(time.time())}"
    cat_id = base_slug
    seq = 2
    while cat_id.lower() in existing_ids:
        cat_id = f"{base_slug}_{seq}"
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
    cat_id = (request.query_params.get("id") or "").strip()
    force = (request.query_params.get("force") or "").lower() in ("1", "true", "yes")
    wmeta = load_writing_meta()
    target = next((c for c in wmeta["categories"] if c["id"] == cat_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该栏目"}, status_code=404)
    if target.get("builtin"):
        return JSONResponse({"ok": False, "error": "系统内置核心栏目不可删除（可直接右键编辑它的名称或图标）"}, status_code=400)

    cat_dir = safe_workspace_path(cat_id)
    if cat_dir.is_dir():
        has_docs = any(fp.is_file() and not fp.name.startswith(".") for fp in cat_dir.rglob("*"))
        if has_docs and not force:
            return JSONResponse(
                {"ok": False, "non_empty": True, "error": "该栏目下含有文档，确定连同栏目内文档一并删除吗？"},
                status_code=409,
            )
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

    raw_bytes = await uf.read()
    if not raw_bytes:
        return JSONResponse({"ok": False, "error": "图片内容为空"}, status_code=400)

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
        target = resolve_icon_library_file(fname)
        if target.is_file():
            target.unlink()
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
    old_rel = str(body.get("rel_path") or "").strip().replace("\\", "/").strip("/")
    new_name = re.sub(r'[\\/:*?"<>|]+', "_", str(body.get("new_name") or "").strip())
    if not old_rel or "/" not in old_rel:
        return JSONResponse({"ok": False, "error": "顶级分类不可重命名，请重命名子文件夹"}, status_code=400)
    if old_rel in _PROTECTED_BUILTIN_SUBFOLDERS:
        return JSONResponse({"ok": False, "error": "「规则书资料」的内置标准体系文件夹（DND5/COC7th/无限/FU/匕首之心/写作学习资源）受系统保护不可重命名，可在其内部创建子文件夹"}, status_code=400)
    if not new_name:
        return JSONResponse({"ok": False, "error": "新名称不能为空"}, status_code=400)
    try:
        src = safe_workspace_path(old_rel)
        if not src.is_dir():
            return JSONResponse({"ok": False, "error": "原文件夹不存在"}, status_code=404)
        dst = src.parent / new_name
        if dst.exists():
            return JSONResponse({"ok": False, "error": "同名文件夹已存在"}, status_code=400)
        src.rename(dst)
        new_rel = dst.relative_to(WORKSPACE_DIR).as_posix()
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
        log.warning("重命名文件夹失败 (%s): %s", old_rel, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_folder_delete(request: Request) -> JSONResponse:
    rel_p = (request.query_params.get("path") or "").strip().replace("\\", "/").strip("/")
    force = (request.query_params.get("force") or "").lower() in ("1", "true", "yes")
    if not rel_p or "/" not in rel_p:
        return JSONResponse({"ok": False, "error": "顶级系统分类不可删除"}, status_code=400)
    if rel_p in _PROTECTED_BUILTIN_SUBFOLDERS:
        return JSONResponse({"ok": False, "error": "「规则书资料」的内置标准体系文件夹（DND5/COC7th/无限/FU/匕首之心/写作学习资源）受系统保护不可删除"}, status_code=400)
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_dir():
            return JSONResponse({"ok": False, "error": "文件夹不存在"}, status_code=404)
        has_docs = any(fp.is_file() and not fp.name.startswith(".") for fp in target.rglob("*"))
        if has_docs and not force:
            return JSONResponse({"ok": False, "non_empty": True, "error": "文件夹内含有文档，确认连同内部文档一并删除？"}, status_code=409)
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
        log.warning("删除文件夹失败 (%s): %s", rel_p, exc)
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
            parsed = await asyncio.to_thread(ingest_file, target)
            return JSONResponse(
                {
                    "ok": True,
                    "rel_path": rel_p,
                    "name": target.name,
                    "content": parsed["text"],
                    "readonly_binary": True,
                    "truncated": False,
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
        raw_text = target.read_text(encoding="utf-8", errors="replace")
        truncated = False
        if len(raw_text) > 300_000:
            raw_text = raw_text[:300_000] + f"\n\n... [文件较大（共 {len(raw_text)} 字），编辑器仅展示前 30 万字以保障流畅度] ..."
            truncated = True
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
        return FileResponse(str(target), media_type=mime)
    except Exception:
        return Response(status_code=400)


async def api_workspace_raw_html(request: Request) -> Response:
    rel_p = request.query_params.get("path") or ""
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_file():
            return HTMLResponse("<p>文件不存在</p>", status_code=404)
        # Fast-path zero-RAM streaming for plain `.html`/`.htm` files (no MHTML unpacking needed)
        with target.open("rb") as fp:
            head_b = fp.read(512)
        head_s = head_b.decode("utf-8", errors="ignore").lstrip()
        if target.suffix.lower() in {".html", ".htm"} and not (head_s.startswith("MIME-Version:") or "multipart/related" in head_s):
            return FileResponse(str(target), media_type="text/html; charset=utf-8")
        raw_bytes = await asyncio.to_thread(target.read_bytes)
        playable_html = await asyncio.to_thread(mhtml_or_html_to_browser_html, raw_bytes)
        del raw_bytes
        gc.collect()
        return HTMLResponse(playable_html)
    except Exception as exc:
        return HTMLResponse(f"<p>{exc}</p>", status_code=400)


async def api_workspace_open_external(request: Request) -> JSONResponse:
    body = await request.json()
    rel_p = str(body.get("rel_path") or "logs").strip()
    open_mode = str(body.get("mode") or "reveal").strip()
    try:
        target = safe_workspace_path(rel_p)
        if open_mode == "direct" and target.is_file():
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
    rel_p = str(body.get("rel_path") or "").strip()
    content = str(body.get("content") or "")
    force_snap = bool(body.get("force_snapshot", False))
    if not rel_p:
        return JSONResponse({"ok": False, "error": "路径不能为空"}, status_code=400)
    if not Path(rel_p).suffix:
        rel_p += ".md"
    try:
        target = safe_workspace_path(rel_p)
        prev_txt: str | None = None
        if target.is_file() and target.stat().st_size < 1_500_000:
            try:
                prev_txt = target.read_text(encoding="utf-8", errors="replace")
            except Exception:
                prev_txt = None
        target.parent.mkdir(parents=True, exist_ok=True)
        b_len = len(content.encode("utf-8"))
        target.write_text(content, encoding="utf-8")
        norm_rel = rel_p.replace("\\", "/")
        if target.suffix.lower() in {".md", ".txt"}:
            await asyncio.to_thread(_record_history_snapshot_sync, norm_rel, content, prev_txt, force_snap)
        log.info("保存创作文档: %s (%d bytes)", norm_rel, b_len)
        return JSONResponse({"ok": True, "rel_path": norm_rel, "bytes": b_len})
    except Exception as exc:
        log.warning("保存文档失败 (%s): %s", rel_p, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_workspace_file_delete(request: Request) -> JSONResponse:
    rel_p = request.query_params.get("path") or ""
    try:
        target = safe_workspace_path(rel_p)
        if target.is_file():
            target.unlink()
            log.info("删除创作文档: %s", rel_p)
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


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
    for cs in ACTIVE_SESSION["character_states"]:
        deltas = "、".join(cs.get("net_deltas") or []) or "无数值增减"
        lines.append(
            f"| **{cs['character']}** | `{cs['sender_uin']}` | `{cs['initial_card']}` | **`{cs['final_card']}`** | {deltas} |"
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
    bucket = _history_bucket_dir(rel_p)
    if not bucket.is_dir():
        return JSONResponse({"ok": True, "rel_path": rel_p, "snapshots": []})

    out: list[dict[str, Any]] = []
    for fp in sorted(bucket.glob("*.md"), reverse=True)[:20]:
        st = fp.stat()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        out.append(
            {
                "id": fp.name,
                "time": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "char_count": len(txt),
                "line_count": txt.count("\n") + 1,
                "preview": re.sub(r"\s+", " ", txt).strip()[:120],
            }
        )
    return JSONResponse({"ok": True, "rel_path": rel_p, "snapshots": out})


async def api_workspace_history_content(request: Request) -> JSONResponse:
    """Pain point #02: Fetch full content of a historical snapshot for preview or 1-click restore."""
    rel_p = (request.query_params.get("path") or "").strip().replace("\\", "/").lstrip("/")
    snap_id = Path(request.query_params.get("id") or "").name
    if not rel_p or not snap_id:
        return JSONResponse({"ok": False, "error": "缺少路径或快照 ID"}, status_code=400)
    snap_file = _history_bucket_dir(rel_p) / snap_id
    if not snap_file.is_file():
        return JSONResponse({"ok": False, "error": "该历史快照不存在"}, status_code=404)
    txt = snap_file.read_text(encoding="utf-8", errors="replace")
    return JSONResponse({"ok": True, "rel_path": rel_p, "id": snap_id, "content": txt})


async def api_workspace_paste_image(request: Request) -> JSONResponse:
    """Pain point #04: Save pasted clipboard image to `workspace/assets/` and return clean Markdown image syntax."""
    ctype = (request.headers.get("content-type") or "").lower()
    raw_bytes = b""
    orig_name = "paste.png"
    doc_rel = ""

    if "multipart/form-data" in ctype:
        form = await request.form()
        doc_rel = str(form.get("doc_rel_path") or "").strip().replace("\\", "/").lstrip("/")
        uf = form.get("file")
        if uf is None:
            files = form.getlist("files")
            uf = files[0] if files else None
        if uf is not None:
            orig_name = str(getattr(uf, "filename", "paste.png") or "paste.png")
            raw_bytes = await uf.read()
    else:
        body = await request.json()
        doc_rel = str(body.get("doc_rel_path") or "").strip().replace("\\", "/").lstrip("/")
        orig_name = str(body.get("filename") or "paste.png")
        data_url = str(body.get("data_url") or "").strip()
        if "," in data_url:
            import base64

            raw_bytes = base64.b64decode(data_url.split(",", 1)[1])

    if not raw_bytes:
        return JSONResponse({"ok": False, "error": "剪贴板图片内容为空"}, status_code=400)

    # Detect image format by magic header
    if raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
        ext = ".gif"
    elif raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif raw_bytes[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        ext = ".webp"
    else:
        ext = Path(orig_name).suffix.lower() if Path(orig_name).suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"} else ".png"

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
            if fp.suffix.lower() not in text_exts or f.get("size", 0) > 1_600_000:
                continue
            try:
                body = fp.read_text(encoding="utf-8", errors="replace")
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
            if fp.suffix.lower() not in {".md", ".txt"} or f.get("size", 0) > 1_200_000:
                continue
            try:
                txt = fp.read_text(encoding="utf-8", errors="replace")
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
    date_re = re.compile(r"(20\d{2}[-_./]?\d{2}[-_./]?\d{2}|\d{4}-\d{2}-\d{2}|\d{8})")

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
            raw_d = re.sub(r"[-_./]", "", m_dt.group(1))
            if len(raw_d) == 8:
                session_date = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}"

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
    def _inline_fmt(s: str) -> str:
        esc = html_lib.escape(s)
        # Images `![alt](href)` -> resolve relative to doc_dir or WORKSPACE_DIR as `file:///` URI for headless Chromium PDF
        def _repl_img(m: re.Match[str]) -> str:
            alt_t, raw_src = m.group(1), html_lib.unescape(m.group(2).strip())
            if raw_src.startswith(("http://", "https://", "data:", "file:")):
                resolved = raw_src
            else:
                cand1 = (doc_dir / raw_src).resolve()
                cand2 = (WORKSPACE_DIR / raw_src.lstrip("/")).resolve()
                chosen = cand1 if cand1.is_file() else (cand2 if cand2.is_file() else None)
                if chosen:
                    opt_chosen, _m, _e, _g = prepare_optimized_embed_image(chosen, compress_oversized=True)
                    resolved = opt_chosen.resolve().as_uri()
                else:
                    resolved = raw_src
            return f'<div style="margin:10px 0;"><img src="{html_lib.escape(resolved)}" alt="{alt_t}" style="max-width:100%;max-height:460px;border-radius:6px;" /></div>'

        esc = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _repl_img, esc)
        esc = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: f'<span style="color:#1d4ed8;font-weight:600;">{m.group(2) or m.group(1)}</span>', esc)
        esc = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" style="color:#2563eb;text-decoration:none;">\1</a>', esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", esc)
        esc = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", esc)
        esc = re.sub(r"`([^`]+)`", r'<code style="background:#f1f5f9;padding:1px 5px;border-radius:4px;font-family:Consolas,monospace;font-size:12px;">\1</code>', esc)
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
            cells = [c.strip() for c in s.strip("|").split("|")]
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
        m_h = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m_h:
            lvl = len(m_h.group(1))
            sizes = {1: "22px", 2: "18px", 3: "15.5px", 4: "14px", 5: "13px", 6: "12.5px"}
            bdr = "border-bottom:1.5px solid #e2e8f0;padding-bottom:6px;" if lvl <= 2 else ""
            out.append(f'<h{lvl} style="font-size:{sizes[lvl]};color:#0f172a;margin:18px 0 8px;{bdr}">{_inline_fmt(m_h.group(2))}</h{lvl}>')
            continue
        m_clk = re.search(r"【命刻】\s*([^0-9\n]+?)\s*(\d+)\s*/\s*(\d+)", s)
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
    try:
        if rel_p:
            src_path = safe_workspace_path(rel_p)
            doc_dir = src_path.parent
            doc_title = src_path.stem
            md_text = str(raw_content) if raw_content is not None else (src_path.read_text(encoding="utf-8", errors="replace") if src_path.is_file() else "")
        else:
            doc_dir = WORKSPACE_DIR / "drafts"
            doc_title = str(body.get("title") or "未命名设定集")
            md_text = str(raw_content or "")

        if not md_text.strip():
            return JSONResponse({"ok": False, "error": "文档内容为空，无法导出 PDF"}, status_code=400)

        html_doc = await asyncio.to_thread(_markdown_to_print_html, md_text, doc_title, doc_dir)
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", doc_title).strip() or "导出设定"
        out_rel = f"logs/导出PDF/{safe_stem}.pdf"
        out_abs = safe_workspace_path(out_rel)
        out_abs.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf_md:
            tf_md.write(html_doc)
            tmp_md_html = Path(tf_md.name)
        del html_doc
        try:
            written_bytes = await render_html_file_to_pdf_file_async(tmp_md_html, out_abs, doc_title=doc_title)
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
