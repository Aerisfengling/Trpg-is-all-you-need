"""=============================================================================
【板块四 · BLOCK 4】挂载 Log 选择栏、外部规则书解析与双引擎 AI 讨论路由模块 (`block4_ai_routes.py`)
=============================================================================
职责边界：
  1. 枚举所有可选挂载的跑团 Log（实时群聊、提取缓存、归档目录 `logs/`、外部上传 Log）(`/api/logs/mount-options`)
  2. 上传与离线解析 PDF 规则书、Excel 角色卡、旧 Word/MHT Log (`GET / POST / DELETE /api/uploads`)
  3. 多平台云文档分享直读与多层智能文档递归导入 + 世界书多层目录转存 (`POST /api/cloud-docs/import`, `POST /api/cloud-docs/sync-worldbook`)
  4. 双引擎（反重力 Antigravity 本地直连 ⇄ DeepSeek Harness 原生 dsh 运行时）连接配置 (`/api/agy/config`, `/api/agy/reset`)
  5. 防断流 SSE 流式对话与后台任务轮询恢复 (`/api/agy/chat-stream`, `/api/agy/job/{job_id}`)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import re
import time
from typing import Any
import uuid

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from backend.cloud_doc_importer import import_cloud_share_items
from backend.doc_ingestor import ingest_file, slice_relevant_chunks
from backend.logger_setup import get_block_logger
from backend.state import (
    ACTIVE_SESSION,
    AGY_BRIDGE,
    EXTRACTED_SESSIONS_HISTORY,
    QQ_STORE,
    UPLOADS_INDEX_FILE,
    WORKSPACE_DIR,
    load_json_file,
    safe_workspace_path,
    save_json_file,
    scan_module_tree,
)

log = get_block_logger("block4")

# Shielded AI chat job store so streaming replies survive any HTTP chunked-stream proxy abort
CHAT_JOBS: dict[str, dict[str, Any]] = {}


async def api_logs_mount_options(request: Request) -> JSONResponse:
    active_info = None
    if ACTIVE_SESSION["loaded"]:
        active_info = {
            "ref": "active",
            "session_id": ACTIVE_SESSION.get("session_id", ""),
            "label": f"实时提取：{ACTIVE_SESSION['chat_name']} ({ACTIVE_SESSION['period_label']} · {len(ACTIVE_SESSION['messages'])}条)",
            "chat_name": ACTIVE_SESSION["chat_name"],
            "count": len(ACTIVE_SESSION["messages"]),
        }

    hist_list = []
    for sid, snap in reversed(list(EXTRACTED_SESSIONS_HISTORY.items())):
        if ACTIVE_SESSION.get("session_id") == sid:
            continue
        hist_list.append(
            {
                "ref": f"sess:{sid}",
                "label": f"提取缓存：{snap['chat_name']} ({snap['period_label']} · {len(snap['messages'])}条 @ {snap.get('fetched_at','')})",
                "count": len(snap["messages"]),
            }
        )

    _folders, log_files = await asyncio.to_thread(scan_module_tree, "logs")
    ws_logs = [
        {
            "ref": f"ws:{f['rel_path']}",
            "rel_path": f["rel_path"],
            "name": f["name"],
            "sub_dir": f["sub_dir"],
            "label": f"归档Log：{f['rel_path'].replace('logs/', '', 1)} ({round(f['size']/1024, 1)} KB)",
            "mtime": f["mtime"],
        }
        for f in log_files
    ]

    _NON_LOG_DOC_KINDS = {
        "pdf_rulebook",
        "xlsx_sheet",
        "cloud_tencent_aio",
        "cloud_tencent_doc",
        "cloud_sheet",
        "cloud_feishu",
        "cloud_kdocs",
        "cloud_yuque",
        "cloud_notion",
        "cloud_shimo",
        "cloud_gdoc",
        "cloud_web",
    }
    uploads_all = load_json_file(UPLOADS_INDEX_FILE, [])
    up_logs = [
        {
            "ref": f"up:{u['id']}",
            "id": u["id"],
            "label": f"{'云端Log' if u.get('doc_kind') == 'cloud_trpg_log' else '上传Log'}：{u['file_name']}",
        }
        for u in uploads_all
        if u.get("doc_kind") not in _NON_LOG_DOC_KINDS
    ]

    return JSONResponse(
        {
            "ok": True,
            "active": active_info,
            "history": hist_list,
            "workspace_logs": ws_logs,
            "uploaded_logs": up_logs,
        }
    )


async def api_uploads_list(request: Request) -> JSONResponse:
    idx = load_json_file(UPLOADS_INDEX_FILE, [])
    return JSONResponse({"ok": True, "uploads": idx})


async def api_uploads_post(request: Request) -> JSONResponse:
    form = await request.form()
    files = form.getlist("files")
    if not files:
        single = form.get("file")
        if single is not None:
            files = [single]
    if not files:
        return JSONResponse({"ok": False, "error": "未收到上传文件"}, status_code=400)

    idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
    added: list[dict[str, Any]] = []

    for uf in files:
        orig_name = Path(getattr(uf, "filename", "uploaded.txt")).name
        doc_id = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
        raw_dst = WORKSPACE_DIR / "uploads_raw" / f"{doc_id}_{orig_name}"
        data = await uf.read()
        raw_dst.write_bytes(data)

        parsed = await asyncio.to_thread(ingest_file, raw_dst)
        parsed_md_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}.md"
        parsed_md_path.write_text(parsed["text"], encoding="utf-8")

        meta = {
            "id": doc_id,
            "file_name": orig_name,
            "doc_kind": parsed["doc_kind"],
            "page_count": parsed["page_count"],
            "char_count": parsed["char_count"],
            "line_count": parsed["line_count"],
            "preview": parsed["preview"],
            "uploaded_at": datetime.now().strftime("%m-%d %H:%M"),
            "parsed_file": str(parsed_md_path),
        }
        idx.insert(0, meta)
        added.append(meta)
        log.info("外部资料解析入库: %s (kind=%s, 字数=%d)", orig_name, parsed["doc_kind"], parsed["char_count"])

    save_json_file(UPLOADS_INDEX_FILE, idx)
    return JSONResponse({"ok": True, "added": added, "uploads": idx})


async def api_uploads_delete(request: Request) -> JSONResponse:
    doc_id = request.path_params["doc_id"]
    idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
    kept: list[dict[str, Any]] = []
    for item in idx:
        if item.get("id") == doc_id:
            pf = Path(item.get("parsed_file") or "")
            if pf.is_file():
                pf.unlink(missing_ok=True)
            tf = Path(item.get("tree_file") or "")
            if tf.is_file():
                tf.unlink(missing_ok=True)
            for rf in (WORKSPACE_DIR / "uploads_raw").glob(f"{doc_id}_*"):
                rf.unlink(missing_ok=True)
            log.info("移除上传资料: %s (%s)", item.get("file_name"), doc_id)
        else:
            kept.append(item)
    save_json_file(UPLOADS_INDEX_FILE, kept)
    return JSONResponse({"ok": True, "uploads": kept})


def _sanitize_fs_seg(name: str, fallback: str = "未命名") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "").strip()).strip(". ")
    return (cleaned[:60] if cleaned else fallback)


def _sync_cloud_tree_to_worldbook(
    doc_title: str,
    pages_tree: list[dict[str, Any]],
    root_folder_override: str = "",
) -> dict[str, Any]:
    root_seg = _sanitize_fs_seg(root_folder_override or doc_title, "云文档导入")
    base_rel = f"lore/{root_seg}"
    base_dir = safe_workspace_path(base_rel)
    base_dir.mkdir(parents=True, exist_ok=True)

    written_paths: list[str] = []
    for idx, node in enumerate(pages_tree, 1):
        crumbs = [_sanitize_fs_seg(str(c), f"子页{idx}") for c in (node.get("breadcrumb") or []) if str(c).strip()]
        p_title = _sanitize_fs_seg(str(node.get("title") or (crumbs[-1] if crumbs else f"页面_{idx}")))
        sec_no = str(node.get("section_no") or idx).replace("/", "_")
        parent_parts = crumbs[:-1] if len(crumbs) > 1 else []
        sub_rel_dir = "/".join([base_rel] + parent_parts)
        target_dir = safe_workspace_path(sub_rel_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        file_rel = f"{sub_rel_dir}/{sec_no}_{p_title}.md"
        file_abs = safe_workspace_path(file_rel)
        file_abs.write_text(str(node.get("markdown") or ""), encoding="utf-8")
        written_paths.append(file_rel)

    return {
        "folder_rel": base_rel,
        "file_count": len(written_paths),
        "files": written_paths,
    }


async def api_cloud_docs_import(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "请求格式无效"}, status_code=400)

    share_text = str(body.get("share_text") or "").strip()
    crawl_layers = bool(body.get("crawl_layers", True))
    sync_to_worldbook = bool(body.get("sync_to_worldbook", False))
    worldbook_folder = str(body.get("worldbook_folder") or "").strip()
    localize_images = bool(body.get("localize_images", True))

    if not share_text:
        return JSONResponse({"ok": False, "error": "请粘贴云文档分享信息或链接"}, status_code=400)

    loc_dir = (WORKSPACE_DIR / "assets" / "cloud_imgs") if localize_images else None
    try:
        results = await import_cloud_share_items(
            share_text=share_text,
            crawl_layers=crawl_layers,
            localize_images_dir=loc_dir,
        )
    except (ValueError, PermissionError, RuntimeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        log.exception("导入云文档发生未预期异常: %s", exc)
        return JSONResponse({"ok": False, "error": f"云文档解析异常：{exc}"}, status_code=500)

    idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
    added: list[dict[str, Any]] = []
    wb_sync_reports: list[dict[str, Any]] = []

    (WORKSPACE_DIR / "uploads_parsed").mkdir(parents=True, exist_ok=True)

    for item in results:
        doc_id = f"cloud_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        parsed_md_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}.md"
        tree_json_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}_tree.json"

        parsed_md_path.write_text(item["markdown"], encoding="utf-8")
        pages_tree = item.get("pages_tree") or []
        tree_json_path.write_text(json.dumps(pages_tree, ensure_ascii=False, indent=2), encoding="utf-8")

        wb_info = None
        if sync_to_worldbook and pages_tree:
            wb_info = await asyncio.to_thread(
                _sync_cloud_tree_to_worldbook,
                item["title"],
                pages_tree,
                worldbook_folder if len(results) == 1 else "",
            )
            wb_sync_reports.append(wb_info)
            log.info(
                "云文档已按多层结构同步至世界书: %s (%d 个词条)",
                wb_info["folder_rel"],
                wb_info["file_count"],
            )

        meta = {
            "id": doc_id,
            "file_name": item["title"],
            "doc_kind": item["doc_kind"],
            "is_cloud_doc": True,
            "platform": item["platform"],
            "platform_label": item["platform_label"],
            "source_url": item["url"],
            "layer_count": item["layer_count"],
            "page_count": item["page_count"],
            "char_count": item["char_count"],
            "line_count": item["line_count"],
            "preview": item["preview"],
            "uploaded_at": datetime.now().strftime("%m-%d %H:%M"),
            "parsed_file": str(parsed_md_path),
            "tree_file": str(tree_json_path),
            "worldbook_folder": wb_info["folder_rel"] if wb_info else "",
            "localize_images": localize_images,
            "localized_image_count": item.get("localized_image_count", 0),
        }
        idx.insert(0, meta)
        added.append(meta)

    save_json_file(UPLOADS_INDEX_FILE, idx)
    return JSONResponse(
        {
            "ok": True,
            "added": added,
            "uploads": idx,
            "worldbook_synced": wb_sync_reports,
        }
    )


async def api_cloud_docs_sync_worldbook(request: Request) -> JSONResponse:
    body = await request.json()
    doc_id = str(body.get("doc_id") or "").strip()
    folder_override = str(body.get("worldbook_folder") or "").strip()
    idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
    target = next((u for u in idx if u.get("id") == doc_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该云文档记录"}, status_code=404)

    pages_tree: list[dict[str, Any]] = []
    tf = Path(target.get("tree_file") or "")
    if tf.is_file():
        try:
            pages_tree = json.loads(tf.read_text(encoding="utf-8"))
        except Exception:
            pages_tree = []

    if not pages_tree:
        pf = Path(target.get("parsed_file") or "")
        if not pf.is_file():
            return JSONResponse({"ok": False, "error": "云文档本地缓存不存在"}, status_code=404)
        md_txt = pf.read_text(encoding="utf-8", errors="replace")
        pages_tree = [
            {
                "title": target["file_name"],
                "breadcrumb": [target["file_name"]],
                "depth": 1,
                "section_no": "1",
                "markdown": md_txt,
            }
        ]

    wb_info = await asyncio.to_thread(
        _sync_cloud_tree_to_worldbook,
        target["file_name"],
        pages_tree,
        folder_override,
    )
    target["worldbook_folder"] = wb_info["folder_rel"]
    save_json_file(UPLOADS_INDEX_FILE, idx)
    log.info("手动转存云文档至多级世界书: %s -> %s (%d 篇)", target["file_name"], wb_info["folder_rel"], wb_info["file_count"])
    return JSONResponse({"ok": True, "worldbook": wb_info, "uploads": idx})


async def api_cloud_docs_refresh(request: Request) -> JSONResponse:
    """Pain point #09: 1-click incremental refresh of an imported cloud doc from its `source_url`."""
    body = await request.json()
    doc_id = str(body.get("doc_id") or "").strip()
    idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
    target = next((u for u in idx if u.get("id") == doc_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该云文档记录"}, status_code=404)
    src_url = str(target.get("source_url") or "").strip()
    if not src_url:
        return JSONResponse({"ok": False, "error": "该资料未记录原始云文档链接，无法在线刷新"}, status_code=400)

    localize_images = bool(body.get("localize_images", target.get("localize_images", True)))
    loc_dir = (WORKSPACE_DIR / "assets" / "cloud_imgs") if localize_images else None
    try:
        results = await import_cloud_share_items(
            share_text=src_url,
            crawl_layers=True,
            localize_images_dir=loc_dir,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"云文档刷新失败：{exc}"}, status_code=400)

    if not results:
        return JSONResponse({"ok": False, "error": "刷新未返回任何内容"}, status_code=400)

    fresh = results[0]
    (WORKSPACE_DIR / "uploads_parsed").mkdir(parents=True, exist_ok=True)
    parsed_md_path = Path(target.get("parsed_file") or (WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}.md"))
    tree_json_path = Path(target.get("tree_file") or (WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}_tree.json"))
    parsed_md_path.write_text(fresh["markdown"], encoding="utf-8")
    pages_tree = fresh.get("pages_tree") or []
    tree_json_path.write_text(json.dumps(pages_tree, ensure_ascii=False, indent=2), encoding="utf-8")

    old_chars = int(target.get("char_count") or 0)
    target["file_name"] = fresh["title"] or target["file_name"]
    target["layer_count"] = fresh["layer_count"]
    target["page_count"] = fresh["page_count"]
    target["char_count"] = fresh["char_count"]
    target["line_count"] = fresh["line_count"]
    target["preview"] = fresh["preview"]
    target["uploaded_at"] = f"刷新于 {datetime.now().strftime('%m-%d %H:%M')}"
    target["parsed_file"] = str(parsed_md_path)
    target["tree_file"] = str(tree_json_path)
    target["localized_image_count"] = fresh.get("localized_image_count", 0)

    wb_info = None
    bound_wb = str(target.get("worldbook_folder") or "").strip()
    if bound_wb and pages_tree:
        folder_name_only = bound_wb.split("/", 1)[1] if bound_wb.startswith("lore/") else bound_wb
        wb_info = await asyncio.to_thread(
            _sync_cloud_tree_to_worldbook,
            target["file_name"],
            pages_tree,
            folder_name_only,
        )

    save_json_file(UPLOADS_INDEX_FILE, idx)
    log.info(
        "已在线刷新云文档: %s (%d -> %d 字, 世界书同步=%s)",
        target["file_name"],
        old_chars,
        fresh["char_count"],
        bool(wb_info),
    )
    return JSONResponse(
        {
            "ok": True,
            "updated": target,
            "char_delta": fresh["char_count"] - old_chars,
            "worldbook_synced": wb_info,
            "uploads": idx,
        }
    )


async def api_uploads_raw_pdf(request: Request) -> Response:
    """Pain point #10: Stream raw uploaded PDF by `doc_id` so Block 3 can open `[PDF:xxx.pdf#p142]` citations directly."""
    doc_id = re.sub(r"[^0-9A-Za-z_-]", "", request.path_params.get("doc_id") or "")
    if not doc_id:
        return Response(status_code=400)
    matches = list((WORKSPACE_DIR / "uploads_raw").glob(f"{doc_id}_*.pdf")) + list((WORKSPACE_DIR / "uploads_raw").glob(f"{doc_id}_*.PDF"))
    if not matches:
        return Response(status_code=404)
    return FileResponse(str(matches[0]), media_type="application/pdf")


async def api_pdf_locate(request: Request) -> JSONResponse:
    """Pain point #10: Locate a cited PDF rulebook across `workspace/` (especially `rulebooks/`) or `uploads_raw/`."""
    import urllib.parse

    raw_name = (request.query_params.get("name") or "").strip()
    if not raw_name:
        return JSONResponse({"ok": False, "error": "缺少 PDF 文件名"}, status_code=400)
    q_low = Path(raw_name).name.lower()
    q_stem = Path(raw_name).stem.lower()

    # 1. Check workspace modules (prioritizing `rulebooks`)
    best_ws_rel = ""
    for pdf_p in WORKSPACE_DIR.rglob("*.pdf"):
        rel = pdf_p.relative_to(WORKSPACE_DIR).as_posix()
        if rel.startswith(("uploads_raw/", "uploads_parsed/", ".history/")):
            continue
        fn_low = pdf_p.name.lower()
        if fn_low == q_low:
            best_ws_rel = rel
            break
        if (q_stem and q_stem in fn_low) or (fn_low.removesuffix(".pdf") in q_low):
            if not best_ws_rel or rel.startswith("rulebooks/"):
                best_ws_rel = rel

    if best_ws_rel:
        return JSONResponse(
            {
                "ok": True,
                "source": "workspace",
                "rel_path": best_ws_rel,
                "name": Path(best_ws_rel).name,
                "pdf_url": f"/api/workspace/raw-file?path={urllib.parse.quote(best_ws_rel)}",
            }
        )

    # 2. Check uploaded rulebooks in `uploads_index.json`
    uploads_idx = load_json_file(UPLOADS_INDEX_FILE, [])
    for u in uploads_idx:
        fn = str(u.get("file_name") or "")
        if not fn.lower().endswith(".pdf"):
            continue
        if fn.lower() == q_low or (q_stem and q_stem in fn.lower()):
            uid = u["id"]
            return JSONResponse(
                {
                    "ok": True,
                    "source": "upload",
                    "doc_id": uid,
                    "name": fn,
                    "pdf_url": f"/api/uploads/raw-pdf/{urllib.parse.quote(uid)}",
                }
            )

    return JSONResponse({"ok": False, "error": f"未在规则书库或上传资料中找到《{raw_name}》"}, status_code=404)


async def api_agy_detect_local(request: Request) -> JSONResponse:
    """Pain point #01-AI: Auto-sniff zero-key local AI environments (Antigravity, dsh, Ollama, LM Studio)."""
    detected = await asyncio.to_thread(AGY_BRIDGE.detect_local_environments)
    return JSONResponse({"ok": True, **detected})


async def api_agy_test_connection(request: Request) -> JSONResponse:
    """Pain point #01-AI: Test connection latency & return plain-Chinese diagnostics before saving."""
    body = await request.json()
    res = await asyncio.to_thread(AGY_BRIDGE.test_connection_sync, body if isinstance(body, dict) else {})
    if isinstance(res, dict) and "diagnosis" not in res:
        res["diagnosis"] = res.get("message") or ""
    return JSONResponse(res)


async def api_agy_config_get(request: Request) -> JSONResponse:
    st = AGY_BRIDGE.get_public_status()
    st["history"] = AGY_BRIDGE.history
    return JSONResponse({"ok": True, **st})


async def api_agy_config_post(request: Request) -> JSONResponse:
    body = await request.json()
    st = await AGY_BRIDGE.update_settings(
        provider=body.get("provider"),
        model=body.get("model"),
        base_url=body.get("base_url"),
        api_key=body.get("api_key"),
        dsh_provider=body.get("dsh_provider"),
        dsh_reasoning_effort=body.get("dsh_reasoning_effort"),
    )
    log.info("AI 引擎设置更新: provider=%s | model=%s | ready=%s", st["provider"], st["model"], st["has_api_key"])
    return JSONResponse({"ok": True, **st})


async def api_agy_reset(request: Request) -> JSONResponse:
    await AGY_BRIDGE.reset_session()
    log.info("已重置 AI 对话上下文会话")
    return JSONResponse({"ok": True})


def _format_session_log_block(
    sess: dict[str, Any],
    qq_log_version: str,
    user_msg: str,
    mount_qq_images: bool,
) -> tuple[dict[str, str], list[str]]:
    tr_text = sess["clean_transcript"] if qq_log_version == "clean" else sess["raw_transcript"]
    st_lines = [
        f"- {cs['character']}: {cs['initial_card']} -> {cs['final_card']} ({', '.join(cs['net_deltas']) or '无变化'})"
        for cs in (sess.get("character_states") or [])
    ]
    img_lines = [
        f"- [{im['first_time']}] {im['first_sender']} 发送图片 ({im['width']}x{im['height']}, {im['likely_kind']}): {im['local_path']}"
        for im in (sess.get("unique_images") or [])[:25]
        if im.get("local_path")
    ]
    summary_head = (
        f"群聊：{sess['chat_name']} ({sess['period_label']})\n"
        f"消息总数：{len(sess['messages'])} 条 ｜ 状态变更：{len(sess.get('status_changes') or [])} 次\n"
        + ("【角色状态汇总】\n" + "\n".join(st_lines) + "\n" if st_lines else "")
        + ("【本地已缓存群图片清单】\n" + "\n".join(img_lines) + "\n" if img_lines else "")
        + "\n【聊天正文记录】\n"
    )
    sliced_tr = slice_relevant_chunks(tr_text, user_msg, max_chars=28000)
    blk = {
        "title": f"QQ 群记录：{sess['chat_name']} ({'无括号纯净版' if qq_log_version == 'clean' else '全量含括号版'})",
        "content": summary_head + sliced_tr,
    }
    imgs_out: list[str] = []
    if mount_qq_images:
        for im in sess.get("unique_images") or []:
            if im.get("local_path") and im.get("likely_kind") == "screenshot_or_art":
                imgs_out.append(im["local_path"])
        if not imgs_out:
            for im in (sess.get("unique_images") or [])[:6]:
                if im.get("local_path"):
                    imgs_out.append(im["local_path"])
    return blk, imgs_out


async def _resolve_log_ref_to_block(
    log_ref: str,
    qq_log_version: str,
    user_msg: str,
    mount_qq_images: bool,
) -> tuple[dict[str, str] | None, list[str]]:
    ref = (log_ref or "").strip()
    if not ref or ref == "none":
        return None, []
    if ref == "active":
        if not ACTIVE_SESSION["loaded"]:
            return None, []
        return _format_session_log_block(ACTIVE_SESSION, qq_log_version, user_msg, mount_qq_images)
    if ref.startswith("sess:"):
        sid = ref[5:]
        snap = EXTRACTED_SESSIONS_HISTORY.get(sid)
        if not snap:
            return None, []
        return _format_session_log_block(snap, qq_log_version, user_msg, mount_qq_images)
    if ref.startswith("ws:"):
        rel_p = ref[3:]
        wp = safe_workspace_path(rel_p)
        if not wp.is_file():
            return None, []
        ext = wp.suffix.lower()
        if ext == ".json":
            data = json.loads(wp.read_text(encoding="utf-8", errors="replace"))
            msgs = data.get("messages") or []
            lines_j: list[str] = []
            for m in msgs:
                txt = m.get("text") or ""
                if qq_log_version == "clean" and not m.get("images") and not m.get("forward") and QQ_STORE._is_ooc_line(txt):
                    continue
                lines_j.append(f"[{m.get('time','')}] <{m.get('sender_name','')}>: {txt}")
                fwd = m.get("forward")
                if isinstance(fwd, dict) and fwd.get("messages"):
                    for sm in fwd["messages"]:
                        lines_j.append(f"    ├─ [{sm.get('time','')}] <{sm.get('sender_name','')}>: {sm.get('text','')}")
            j_txt = "\n".join(lines_j)
            return {
                "title": f"归档 JSON 跑团记录：{rel_p}",
                "content": slice_relevant_chunks(j_txt, user_msg, max_chars=28000),
            }, []
        if ext in (".doc", ".html", ".htm", ".mht", ".docx"):
            parsed = await asyncio.to_thread(ingest_file, wp)
            return {
                "title": f"归档富文本跑团记录：{rel_p}",
                "content": slice_relevant_chunks(parsed["text"], user_msg, max_chars=28000),
            }, []
        raw_txt = wp.read_text(encoding="utf-8", errors="replace")
        return {
            "title": f"归档跑团记录：{rel_p}",
            "content": slice_relevant_chunks(raw_txt, user_msg, max_chars=28000),
        }, []
    if ref.startswith("up:"):
        uid = ref[3:]
        uploads_idx = {u["id"]: u for u in load_json_file(UPLOADS_INDEX_FILE, [])}
        u_meta = uploads_idx.get(uid)
        if u_meta:
            pf = Path(u_meta.get("parsed_file") or "")
            if pf.is_file():
                u_txt = pf.read_text(encoding="utf-8", errors="replace")
                return {
                    "title": f"外部上传跑团记录：{u_meta['file_name']}",
                    "content": slice_relevant_chunks(u_txt, user_msg, max_chars=28000),
                }, []
    return None, []


async def api_agy_job_get(request: Request) -> JSONResponse:
    job_id = request.path_params["job_id"]
    job = CHAT_JOBS.get(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "job not found"}, status_code=404)
    return JSONResponse(
        {
            "ok": True,
            "job_id": job_id,
            "done": job["done"],
            "status": job["status"],
            "thoughts": "".join(job["thoughts"]),
            "tools": job["tools"],
            "text": "".join(job["tokens"]),
            "error": job["error"],
        }
    )


async def _assemble_mounted_context(body: dict[str, Any], user_msg: str) -> tuple[list[dict[str, str]], list[str]]:
    mount_qq_log = bool(body.get("mount_qq_log", True))
    qq_log_version = str(body.get("qq_log_version") or "clean")
    mount_qq_images = bool(body.get("mount_qq_images", False))
    selected_log_refs: list[str] = list(body.get("selected_log_refs") or [])
    active_md_title = str(body.get("active_md_title") or "").strip()
    active_md_content = str(body.get("active_md_content") or "")
    mount_active_md = bool(body.get("mount_active_md", False))
    checked_upload_ids: list[str] = list(body.get("upload_ids") or [])
    checked_workspace_paths: list[str] = list(body.get("workspace_paths") or [])

    context_blocks: list[dict[str, str]] = []
    image_paths: list[str] = []

    if mount_qq_log:
        refs_to_load = selected_log_refs if selected_log_refs else ["active"]
        seen_refs: set[str] = set()
        for ref in refs_to_load:
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            try:
                blk, imgs_found = await _resolve_log_ref_to_block(ref, qq_log_version, user_msg, mount_qq_images)
                if blk:
                    context_blocks.append(blk)
                for ip in imgs_found:
                    if ip not in image_paths:
                        image_paths.append(ip)
            except Exception as exc:
                log.warning("解析挂载 Log 引用失败 (%s): %s", ref, exc)

    if mount_active_md and active_md_content.strip():
        context_blocks.append(
            {
                "title": f"板块三当前打开的创作文档：{active_md_title or '未命名草稿.md'}",
                "content": slice_relevant_chunks(active_md_content, user_msg, max_chars=20000),
            }
        )

    for rel_wp in checked_workspace_paths:
        try:
            wp = safe_workspace_path(rel_wp)
            if wp.is_file():
                if wp.suffix.lower() in {".pdf", ".docx", ".xlsx", ".doc", ".mht", ".html"}:
                    parsed_wp = await asyncio.to_thread(ingest_file, wp)
                    w_txt = parsed_wp["text"]
                else:
                    w_txt = wp.read_text(encoding="utf-8", errors="replace")
                context_blocks.append(
                    {
                        "title": f"工作区参考文档：{rel_wp}",
                        "content": slice_relevant_chunks(w_txt, user_msg, max_chars=22000),
                    }
                )
        except Exception:
            pass

    if checked_upload_ids:
        uploads_idx = {u["id"]: u for u in load_json_file(UPLOADS_INDEX_FILE, [])}
        for uid in checked_upload_ids:
            u_meta = uploads_idx.get(uid)
            if not u_meta:
                continue
            pf = Path(u_meta.get("parsed_file") or "")
            if pf.is_file():
                u_txt = pf.read_text(encoding="utf-8", errors="replace")
                if u_meta.get("is_cloud_doc"):
                    c_title = (
                        f"云文档 ({u_meta.get('platform_label','在线文档')} · "
                        f"{u_meta.get('layer_count',1)}层{u_meta.get('page_count',1)}页)：{u_meta['file_name']}"
                    )
                    max_c = 30000
                else:
                    c_title = f"上传资料 ({u_meta['doc_kind']})：{u_meta['file_name']}"
                    max_c = 22000
                context_blocks.append(
                    {
                        "title": c_title,
                        "content": slice_relevant_chunks(u_txt, user_msg, max_chars=max_c),
                    }
                )

    return context_blocks, image_paths


async def api_agy_export_web_prompt(request: Request) -> JSONResponse:
    """Pain point #01-AI (Tier 4): Zero-API-Key fallback — compile mounted TRPG logs, worldbooks & prompt for Web AI."""
    body = await request.json()
    user_msg = str(body.get("message") or "").strip() or "请结合以上挂载的跑团记录与设定资料，帮我梳理本场核心剧情脉络、角色状态变动与下一幕伏笔建议。"
    context_blocks, _img_paths = await _assemble_mounted_context(body, user_msg)

    parts = [
        "你是经验丰富的桌面角色扮演游戏（TRPG）主持（Gm）副手与世界观编辑。",
        "请严格依据下方由《Trpg is all you need》工作台整理挂载的跑团参考资料回答最底部的问题（切勿编造未出现的事实）：",
        "",
    ]
    if context_blocks:
        for idx, blk in enumerate(context_blocks, 1):
            parts.append(f"================ 【参考资料 {idx}：{blk['title']}】 ================")
            parts.append(blk["content"].strip())
            parts.append("")
    else:
        parts.append("（注：当前未勾选任何跑团 Log 或世界书资料，仅包含下方提问。）\n")

    parts.append("================ 【我的请求 / 推演任务】 ================")
    parts.append(user_msg)
    compiled = "\n".join(parts)

    saved_rel = ""
    if bool(body.get("save_file", False)) or len(compiled) > 45000:
        out_rel = f"drafts/网页AI提问资料包_{datetime.now().strftime('%m%d_%H%M%S')}.md"
        out_abs = safe_workspace_path(out_rel)
        out_abs.parent.mkdir(parents=True, exist_ok=True)
        out_abs.write_text(compiled, encoding="utf-8")
        saved_rel = out_rel

    return JSONResponse(
        {
            "ok": True,
            "compiled_prompt": compiled,
            "block_count": len(context_blocks),
            "char_count": len(compiled),
            "saved_rel_path": saved_rel,
        }
    )


async def api_agy_chat_stream(request: Request) -> Response:
    body = await request.json()
    user_msg = str(body.get("message") or "").strip()
    context_blocks, image_paths = await _assemble_mounted_context(body, user_msg)

    job_id = f"job_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    job_state: dict[str, Any] = {
        "done": False,
        "status": f"已同步 {len(context_blocks)} 份挂载资料，正在唤醒引擎...",
        "thoughts": [],
        "tools": [],
        "tokens": [],
        "error": "",
    }
    CHAT_JOBS[job_id] = job_state
    while len(CHAT_JOBS) > 25:
        CHAT_JOBS.pop(next(iter(CHAT_JOBS)), None)

    log.info(
        "发起 AI 对话任务: job=%s | 挂载块=%d | 附带图片=%d | 提问=%s",
        job_id,
        len(context_blocks),
        len(image_paths),
        user_msg[:60],
    )

    async def _produce() -> None:
        t0 = time.perf_counter()
        try:
            async for ev in AGY_BRIDGE.stream_chat(user_msg, context_blocks, image_paths=image_paths):
                et = ev.get("type")
                if et == "status":
                    job_state["status"] = str(ev.get("text") or "")
                elif et == "thought":
                    job_state["thoughts"].append(str(ev.get("text") or ""))
                elif et == "tool":
                    job_state["tools"].append({"name": ev.get("name", "tool")})
                elif et == "token":
                    job_state["tokens"].append(str(ev.get("text") or ""))
                elif et == "done":
                    if not job_state["tokens"] and ev.get("full_text"):
                        job_state["tokens"].append(str(ev["full_text"]))
                elif et == "error":
                    job_state["error"] = str(ev.get("message") or "调用失败")
                    log.warning("AI 对话返回错误 (job=%s): %s", job_id, job_state["error"])
                await q.put(ev)
            log.info(
                "AI 对话完成: job=%s | 回复字数=%d | 耗时=%.1fs",
                job_id,
                len("".join(job_state["tokens"])),
                time.perf_counter() - t0,
            )
        except Exception as exc:
            err_s = f"{type(exc).__name__}: {exc}"
            job_state["error"] = err_s
            log.exception("AI 对话未捕获异常 (job=%s): %s", job_id, exc)
            await q.put({"type": "error", "message": err_s})
        finally:
            job_state["done"] = True
            await q.put(None)

    asyncio.create_task(_produce())

    async def _sse_bytes_gen():
        first_ev = {"type": "job", "job_id": job_id, "text": job_state["status"]}
        yield f"event: job\ndata: {json.dumps(first_ev, ensure_ascii=False)}\n\n".encode("utf-8")
        while True:
            ev = await q.get()
            if ev is None:
                break
            et = ev.get("type", "message")
            yield f"event: {et}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")

    return StreamingResponse(
        _sse_bytes_gen(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Chat-Job-Id": job_id,
        },
    )


BLOCK4_ROUTES = [
    Route("/api/logs/mount-options", api_logs_mount_options, methods=["GET"]),
    Route("/api/uploads", api_uploads_list, methods=["GET"]),
    Route("/api/uploads", api_uploads_post, methods=["POST"]),
    Route("/api/uploads/raw-pdf/{doc_id}", api_uploads_raw_pdf, methods=["GET"]),
    Route("/api/uploads/{doc_id}", api_uploads_delete, methods=["DELETE"]),
    Route("/api/pdf/locate", api_pdf_locate, methods=["GET"]),
    Route("/api/cloud-docs/import", api_cloud_docs_import, methods=["POST"]),
    Route("/api/cloud-docs/refresh", api_cloud_docs_refresh, methods=["POST"]),
    Route("/api/cloud-docs/sync-worldbook", api_cloud_docs_sync_worldbook, methods=["POST"]),
    Route("/api/agy/config", api_agy_config_get, methods=["GET"]),
    Route("/api/agy/config", api_agy_config_post, methods=["POST"]),
    Route("/api/agy/detect-local", api_agy_detect_local, methods=["GET"]),
    Route("/api/agy/test-connection", api_agy_test_connection, methods=["POST"]),
    Route("/api/agy/export-web-prompt", api_agy_export_web_prompt, methods=["POST"]),
    Route("/api/agy/reset", api_agy_reset, methods=["POST"]),
    Route("/api/agy/chat-stream", api_agy_chat_stream, methods=["POST"]),
    Route("/api/agy/job/{job_id}", api_agy_job_get, methods=["GET"]),
]
