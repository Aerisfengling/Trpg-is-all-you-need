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
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from backend.cloud_doc_importer import import_cloud_share_items
from backend.doc_ingestor import ingest_file, slice_relevant_chunks
from backend.worker_supervisor import WORKER_SUPERVISOR
from backend.logger_setup import get_block_logger
from backend.state import (
    ACTIVE_SESSION,
    AGY_BRIDGE,
    CONFIG_DIR,
    EXTRACTED_SESSIONS_HISTORY,
    QQ_STORE,
    UPLOADS_INDEX_FILE,
    WORKSPACE_DIR,
    load_json_file,
    normalize_resolved_path,
    safe_workspace_path,
    save_json_file,
    scan_module_tree,
)

log = get_block_logger("block4")

# Shielded AI chat job store so streaming replies survive any HTTP chunked-stream proxy abort
CHAT_JOBS: dict[str, dict[str, Any]] = {}

PARSED_CACHE_DIR = CONFIG_DIR / "parsed_cache"
_PARSED_CACHE_MAX_FILES = 40
_WORKER_HEAVY_EXTS = {".pdf", ".docx", ".xlsx", ".doc", ".mht", ".mhtml", ".html", ".htm"}
_UPLOADS_INDEX_LOCK = threading.RLock()
_MAX_UPLOAD_DOC_BYTES = 128 * 1024 * 1024


def _resolve_safe_upload_parsed_file(raw_p: str, fallback_name: str = "") -> Path | None:
    """Resolve an uploaded/cloud parsed file strictly inside `workspace/uploads_parsed/` by basename.

    Prevents arbitrary file read/write from untrusted backup indices AND makes portable packages
    seamlessly survive moving to a different drive/folder or restoring onto another PC.
    """
    parsed_root = normalize_resolved_path(WORKSPACE_DIR / "uploads_parsed")
    raw_clean = str(raw_p or "").strip().replace("\\", "/")
    cand_name = Path(raw_clean).name if raw_clean else ""
    if not cand_name or cand_name in (".", ".."):
        fb_clean = str(fallback_name or "").strip().replace("\\", "/")
        cand_name = Path(fb_clean).name if fb_clean else ""
    if not cand_name or cand_name in (".", "..") or "/" in cand_name or "\\" in cand_name:
        return None
    try:
        resolved = normalize_resolved_path(parsed_root / cand_name)
    except OSError:
        return None
    if not resolved.is_relative_to(parsed_root) or resolved == parsed_root:
        return None
    return resolved


def _prune_parsed_cache_sync() -> None:
    try:
        if not PARSED_CACHE_DIR.is_dir():
            return
        files = sorted(
            (p for p in PARSED_CACHE_DIR.glob("*.txt") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[_PARSED_CACHE_MAX_FILES:]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


async def ingest_workspace_file_cached(wp: Path) -> dict[str, Any]:
    """Parse a workspace document via isolated worker process + mtime/size disk cache so AI chat never stalls or bloats RAM."""
    st = wp.stat()
    fp_key = hashlib.sha256(f"{wp.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8")).hexdigest()[:24]
    PARSED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_fp = PARSED_CACHE_DIR / f"{fp_key}.txt"

    if cache_fp.is_file():
        txt = await asyncio.to_thread(cache_fp.read_text, "utf-8", "replace")
        return {"text": txt, "cache_hit": True, "cache_path": str(cache_fp)}

    use_worker = wp.suffix.lower() in _WORKER_HEAVY_EXTS or st.st_size >= 256 * 1024
    if use_worker:
        try:
            await WORKER_SUPERVISOR.run_task(
                "ingest_document",
                {
                    "file_path": str(wp),
                    "output_md_path": str(cache_fp),
                    "return_text": False,
                },
                timeout_sec=120.0,
            )
            if cache_fp.is_file():
                await asyncio.to_thread(_prune_parsed_cache_sync)
                txt = await asyncio.to_thread(cache_fp.read_text, "utf-8", "replace")
                return {"text": txt, "cache_hit": False, "cache_path": str(cache_fp), "via_worker": True}
        except Exception as exc:
            log.warning("后台 worker 解析工作区文件失败，回退线程解析 (%s): %s", wp.name, exc)

    parsed = await asyncio.to_thread(ingest_file, wp)
    txt = str(parsed.get("text") or "")
    try:
        tmp_fp = PARSED_CACHE_DIR / f".{fp_key}.{uuid.uuid4().hex[:6]}.tmp"
        await asyncio.to_thread(tmp_fp.write_text, txt, "utf-8")
        await asyncio.to_thread(tmp_fp.replace, cache_fp)
        await asyncio.to_thread(_prune_parsed_cache_sync)
    except Exception:
        pass
    return {"text": txt, "cache_hit": False, "cache_path": str(cache_fp), "via_worker": False}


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

    from backend.extension_manager import collect_active_extension_ai_knowledge_sync

    ext_k_docs = await asyncio.to_thread(collect_active_extension_ai_knowledge_sync)
    ext_k_summary = [
        {"ext_id": d["ext_id"], "ext_name": d["ext_name"], "chars": d["chars"]}
        for d in ext_k_docs
    ]

    return JSONResponse(
        {
            "ok": True,
            "active": active_info,
            "history": hist_list,
            "workspace_logs": ws_logs,
            "uploaded_logs": up_logs,
            "active_extension_knowledge": ext_k_summary,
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

    added: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    (WORKSPACE_DIR / "uploads_raw").mkdir(parents=True, exist_ok=True)
    (WORKSPACE_DIR / "uploads_parsed").mkdir(parents=True, exist_ok=True)

    for uf in files:
        raw_fname = Path(getattr(uf, "filename", "uploaded.txt")).name
        f_stem = _sanitize_fs_seg(Path(raw_fname).stem, "uploaded")
        f_ext = re.sub(r"[^0-9A-Za-z._-]+", "", Path(raw_fname).suffix)[:16]
        orig_name = f"{f_stem}{f_ext}" if f_ext else f_stem
        doc_id = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
        raw_dst = WORKSPACE_DIR / "uploads_raw" / f"{doc_id}_{orig_name}"
        parsed_md_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}.md"
        try:
            data = await uf.read(_MAX_UPLOAD_DOC_BYTES + 1)
            if len(data) > _MAX_UPLOAD_DOC_BYTES:
                raise ValueError(f"单文件体积超过安全上限 ({_MAX_UPLOAD_DOC_BYTES // (1024 * 1024)} MB)")
            await asyncio.to_thread(raw_dst.write_bytes, data)
            ext_low = raw_dst.suffix.lower()
            if ext_low in {".pdf", ".docx", ".xlsx", ".doc", ".mht", ".mhtml"} or len(data) >= 256 * 1024:
                parsed = await WORKER_SUPERVISOR.run_task(
                    "ingest_document",
                    {"file_path": str(raw_dst), "output_md_path": str(parsed_md_path), "return_text": False},
                    timeout_sec=120.0,
                )
            else:
                parsed = await asyncio.to_thread(ingest_file, raw_dst)
                await asyncio.to_thread(parsed_md_path.write_text, parsed["text"], "utf-8")

            meta = {
                "id": doc_id,
                "file_name": orig_name,
                "doc_kind": parsed["doc_kind"],
                "page_count": parsed["page_count"],
                "char_count": parsed["char_count"],
                "line_count": parsed["line_count"],
                "preview": parsed["preview"],
                "uploaded_at": datetime.now().strftime("%m-%d %H:%M"),
                "parsed_file": f"uploads_parsed/{doc_id}.md",
            }
            added.append(meta)
            log.info("外部资料解析入库: %s (kind=%s, 字数=%d)", orig_name, parsed["doc_kind"], parsed["char_count"])
        except Exception as exc:
            raw_dst.unlink(missing_ok=True)
            parsed_md_path.unlink(missing_ok=True)
            log.warning("上传资料解析失败并已清理残留 (%s): %s", orig_name, exc)
            failed.append({"file_name": orig_name, "error": str(exc)})

    with _UPLOADS_INDEX_LOCK:
        idx = load_json_file(UPLOADS_INDEX_FILE, [])
        if added:
            for m in reversed(added):
                idx.insert(0, m)
            save_json_file(UPLOADS_INDEX_FILE, idx)
    if not added and failed:
        err_msg = "；".join(f"《{f['file_name']}》{f['error']}" for f in failed)
        return JSONResponse({"ok": False, "error": f"资料解析失败：{err_msg}", "failed": failed}, status_code=400)
    return JSONResponse({"ok": True, "added": added, "failed": failed, "uploads": idx})


async def api_uploads_delete(request: Request) -> JSONResponse:
    doc_id = str(request.path_params.get("doc_id") or "").strip()
    if not re.fullmatch(r"[0-9A-Za-z_-]{4,64}", doc_id):
        return JSONResponse({"ok": False, "error": "非法的资料 ID"}, status_code=400)
    raw_root = (WORKSPACE_DIR / "uploads_raw").resolve()
    with _UPLOADS_INDEX_LOCK:
        idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
        kept: list[dict[str, Any]] = []
        for item in idx:
            if item.get("id") == doc_id:
                for key, fb in (("parsed_file", f"{doc_id}.md"), ("tree_file", f"{doc_id}_tree.json")):
                    fp_res = _resolve_safe_upload_parsed_file(str(item.get(key) or ""), fb)
                    if fp_res and fp_res.is_file():
                        try:
                            fp_res.unlink(missing_ok=True)
                        except OSError:
                            pass
                if raw_root.is_dir():
                    for rf in raw_root.glob(f"{doc_id}_*"):
                        try:
                            rf_res = rf.resolve()
                            if rf_res.is_file() and rf_res.is_relative_to(raw_root):
                                rf_res.unlink(missing_ok=True)
                        except OSError:
                            pass
                log.info("移除上传资料: %s (%s)", item.get("file_name"), doc_id)
            else:
                kept.append(item)
        save_json_file(UPLOADS_INDEX_FILE, kept)
    return JSONResponse({"ok": True, "uploads": kept})


def _sanitize_fs_seg(name: str, fallback: str = "未命名") -> str:
    from backend.state import _WIN_RESERVED_DEVICE_NAMES

    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "").strip())[:60].strip(". ")
    if not cleaned:
        return fallback
    if cleaned.split(".", 1)[0].upper() in _WIN_RESERVED_DEVICE_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


_CLOUD_SUBPAGE_PLACEHOLDER_RE = re.compile(
    r"^\s*-\s*📄\s*\*\*子页面：《(.+?)》\*\*\s*\*\(已递归展开于下方子章节\)\*\s*$"
)
_CLOUD_META_LINE_RE = re.compile(
    r"^(?:#\s+.+|-\s*\*\*(?:所属云文档|多层路径|原文档链接)\*\*：.*|\*\(本页暂无正文内容\)\*)$"
)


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
    base_resolved = normalize_resolved_path(base_dir)
    valid_nodes = [n for n in (pages_tree or []) if isinstance(n, dict)]
    if not valid_nodes:
        return {"folder_rel": base_rel, "file_count": 0, "files": []}

    # Detect redundant top-level wrapper when every breadcrumb starts with the same segment as `root_seg`
    sanitized_crumbs_list: list[list[str]] = []
    for idx, node in enumerate(valid_nodes, 1):
        crumbs = [_sanitize_fs_seg(str(c), f"子页{idx}") for c in (node.get("breadcrumb") or []) if str(c).strip()]
        sanitized_crumbs_list.append(crumbs)

    strip_top_wrapper = (
        len(valid_nodes) > 1
        and all(len(c) >= 1 and c[0] == root_seg for c in sanitized_crumbs_list)
    )

    # First pass: inspect hierarchy so parent nodes know which children exist and their final wikilink stems
    node_infos: list[dict[str, Any]] = []
    crumb_key_to_children: dict[tuple[str, ...], list[dict[str, Any]]] = {}

    for idx, (node, raw_crumbs) in enumerate(zip(valid_nodes, sanitized_crumbs_list), 1):
        eff_crumbs = raw_crumbs[1:] if strip_top_wrapper else list(raw_crumbs)
        p_title = _sanitize_fs_seg(str(node.get("title") or (eff_crumbs[-1] if eff_crumbs else root_seg)))
        sec_no = _sanitize_fs_seg(str(node.get("section_no") or idx), str(idx))
        stem = f"{sec_no}_{p_title}"
        key = tuple(raw_crumbs)
        info = {
            "node": node,
            "raw_crumbs": raw_crumbs,
            "eff_crumbs": eff_crumbs,
            "p_title": p_title,
            "sec_no": sec_no,
            "stem": stem,
            "key": key,
        }
        node_infos.append(info)
        if len(raw_crumbs) > 1:
            parent_key = tuple(raw_crumbs[:-1])
            crumb_key_to_children.setdefault(parent_key, []).append(info)

    # Determine which nodes have meaningful own body text vs pure folder-index shells
    for info in node_infos:
        raw_md = str(info["node"].get("markdown") or "")
        lines = raw_md.splitlines()
        meaningful_lines = []
        for ln in lines:
            s = ln.strip()
            if not s or _CLOUD_META_LINE_RE.match(s) or _CLOUD_SUBPAGE_PLACEHOLDER_RE.match(s):
                continue
            meaningful_lines.append(s)
        info["has_children"] = bool(crumb_key_to_children.get(info["key"]))
        info["has_body"] = bool(meaningful_lines)
        # Skip writing pure empty directory shell files when child pages already live in the subfolder
        info["skip_shell"] = info["has_children"] and not info["has_body"]

    # Map each child page title -> best clickable wikilink target (first non-shell descendant if child is itself a folder)
    def _resolve_clickable_target(child_info: dict[str, Any]) -> tuple[str, str]:
        if not child_info["skip_shell"]:
            return child_info["stem"], child_info["p_title"]
        for grand in crumb_key_to_children.get(child_info["key"], []):
            t_stem, _ = _resolve_clickable_target(grand)
            if t_stem:
                return t_stem, child_info["p_title"]
        return "", child_info["p_title"]

    for info in node_infos:
        if info["skip_shell"]:
            continue
        eff_crumbs = info["eff_crumbs"]
        parent_parts = eff_crumbs[:-1] if len(eff_crumbs) > 1 else []
        # If a node has both its own body AND child pages, place it inside its own subfolder as the overview file
        # so the file and its children stay neatly grouped together instead of floating outside the folder.
        if info["has_children"] and eff_crumbs:
            sub_dir_parts = list(eff_crumbs)
        else:
            sub_dir_parts = list(parent_parts)

        sub_rel_dir = "/".join([base_rel] + sub_dir_parts)
        target_dir = safe_workspace_path(sub_rel_dir)
        if not normalize_resolved_path(target_dir).is_relative_to(base_resolved):
            continue
        target_dir.mkdir(parents=True, exist_ok=True)

        # Rewrite `*(已递归展开于下方子章节)*` lines into real clickable `[[wikilink]]` chips
        children = crumb_key_to_children.get(info["key"], [])
        child_by_title: dict[str, tuple[str, str]] = {}
        for ch in children:
            raw_t = str(ch["node"].get("title") or ch["p_title"]).strip()
            resolved = _resolve_clickable_target(ch)
            child_by_title[raw_t] = resolved
            child_by_title[ch["p_title"]] = resolved

        raw_md = str(info["node"].get("markdown") or "")
        out_lines: list[str] = []
        for ln in raw_md.splitlines():
            m = _CLOUD_SUBPAGE_PLACEHOLDER_RE.match(ln)
            if m:
                sub_name = m.group(1).strip()
                t_stem, t_alias = child_by_title.get(sub_name, ("", sub_name))
                if t_stem:
                    out_lines.append(f"- 📄 [[{t_stem}|{t_alias}]]")
                else:
                    out_lines.append(f"- 📁 **{sub_name}**")
            else:
                out_lines.append(ln)

        file_rel = f"{sub_rel_dir}/{info['stem']}.md"
        file_abs = safe_workspace_path(file_rel)
        if not normalize_resolved_path(file_abs).is_relative_to(base_resolved):
            continue
        file_abs.write_text("\n".join(out_lines).rstrip() + "\n", encoding="utf-8")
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

    added: list[dict[str, Any]] = []
    wb_sync_reports: list[dict[str, Any]] = []

    (WORKSPACE_DIR / "uploads_parsed").mkdir(parents=True, exist_ok=True)

    for item in results:
        doc_id = f"cloud_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        parsed_md_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}.md"
        tree_json_path = WORKSPACE_DIR / "uploads_parsed" / f"{doc_id}_tree.json"

        _atomic_write_text_retry(parsed_md_path, item["markdown"])
        pages_tree = item.get("pages_tree") or []
        _atomic_write_text_retry(tree_json_path, json.dumps(pages_tree, ensure_ascii=False, indent=2))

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
            "parsed_file": f"uploads_parsed/{doc_id}.md",
            "tree_file": f"uploads_parsed/{doc_id}_tree.json",
            "worldbook_folder": wb_info["folder_rel"] if wb_info else "",
            "localize_images": localize_images,
            "localized_image_count": item.get("localized_image_count", 0),
        }
        added.append(meta)

    with _UPLOADS_INDEX_LOCK:
        idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
        for m in reversed(added):
            idx.insert(0, m)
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
    with _UPLOADS_INDEX_LOCK:
        idx: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
        target = next((u for u in idx if u.get("id") == doc_id), None)
    if not target:
        return JSONResponse({"ok": False, "error": "未找到该云文档记录"}, status_code=404)

    pages_tree: list[dict[str, Any]] = []
    tf = _resolve_safe_upload_parsed_file(str(target.get("tree_file") or ""), f"{doc_id}_tree.json")
    if tf and tf.is_file():
        try:
            raw_tree = json.loads(tf.read_text(encoding="utf-8"))
            if isinstance(raw_tree, list):
                pages_tree = [n for n in raw_tree if isinstance(n, dict)]
            elif isinstance(raw_tree, dict) and isinstance(raw_tree.get("pages"), list):
                pages_tree = [n for n in raw_tree["pages"] if isinstance(n, dict)]
            else:
                pages_tree = []
        except Exception:
            pages_tree = []

    if not pages_tree:
        pf = _resolve_safe_upload_parsed_file(str(target.get("parsed_file") or ""), f"{doc_id}.md")
        if not pf or not pf.is_file():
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
    with _UPLOADS_INDEX_LOCK:
        idx = load_json_file(UPLOADS_INDEX_FILE, [])
        for u in idx:
            if u.get("id") == doc_id:
                u["worldbook_folder"] = wb_info["folder_rel"]
                break
        save_json_file(UPLOADS_INDEX_FILE, idx)
    log.info("手动转存云文档至多级世界书: %s -> %s (%d 篇)", target["file_name"], wb_info["folder_rel"], wb_info["file_count"])
    return JSONResponse({"ok": True, "worldbook": wb_info, "uploads": idx})


async def api_cloud_docs_refresh(request: Request) -> JSONResponse:
    """Pain point #09: 1-click incremental refresh of an imported cloud doc from its `source_url`."""
    body = await request.json()
    doc_id = str(body.get("doc_id") or "").strip()
    if not re.fullmatch(r"[0-9A-Za-z_-]{4,64}", doc_id):
        return JSONResponse({"ok": False, "error": "非法的资料 ID"}, status_code=400)
    with _UPLOADS_INDEX_LOCK:
        idx_snap: list[dict[str, Any]] = load_json_file(UPLOADS_INDEX_FILE, [])
        target = next((dict(u) for u in idx_snap if u.get("id") == doc_id), None)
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
    parsed_md_path = _resolve_safe_upload_parsed_file(str(target.get("parsed_file") or ""), f"{doc_id}.md")
    tree_json_path = _resolve_safe_upload_parsed_file(str(target.get("tree_file") or ""), f"{doc_id}_tree.json")
    if parsed_md_path is None or tree_json_path is None:
        return JSONResponse({"ok": False, "error": "云文档本地缓存路径校验失败"}, status_code=400)
    _atomic_write_text_retry(parsed_md_path, fresh["markdown"])
    pages_tree = fresh.get("pages_tree") or []
    _atomic_write_text_retry(tree_json_path, json.dumps(pages_tree, ensure_ascii=False, indent=2))

    old_chars = int(target.get("char_count") or 0)
    updated_fields = {
        "file_name": fresh["title"] or target["file_name"],
        "layer_count": fresh["layer_count"],
        "page_count": fresh["page_count"],
        "char_count": fresh["char_count"],
        "line_count": fresh["line_count"],
        "preview": fresh["preview"],
        "uploaded_at": f"刷新于 {datetime.now().strftime('%m-%d %H:%M')}",
        "parsed_file": f"uploads_parsed/{parsed_md_path.name}",
        "tree_file": f"uploads_parsed/{tree_json_path.name}",
        "localized_image_count": fresh.get("localized_image_count", 0),
    }
    target.update(updated_fields)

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

    with _UPLOADS_INDEX_LOCK:
        idx = load_json_file(UPLOADS_INDEX_FILE, [])
        for u in idx:
            if u.get("id") == doc_id:
                u.update(updated_fields)
                break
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
    force_flag = str(request.query_params.get("force") or "").strip().lower() in {"1", "true", "yes"}
    detected = await asyncio.to_thread(AGY_BRIDGE.detect_local_environments, force_flag)
    return JSONResponse({"ok": True, **detected})


async def api_agy_test_connection(request: Request) -> JSONResponse:
    """Pain point #01-AI: Test connection latency & return plain-Chinese diagnostics before saving."""
    body = await request.json()
    res = await asyncio.to_thread(AGY_BRIDGE.test_connection_sync, body if isinstance(body, dict) else {})
    if isinstance(res, dict) and "diagnosis" not in res:
        res["diagnosis"] = res.get("message") or ""
    return JSONResponse(res)


async def api_agy_config_get(request: Request) -> JSONResponse:
    st = await asyncio.to_thread(AGY_BRIDGE.get_public_status)
    st["history"] = list(AGY_BRIDGE.history)
    return JSONResponse({"ok": True, **st})


async def api_agy_config_post(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        st = await AGY_BRIDGE.update_settings(
            provider=body.get("provider"),
            model=body.get("model"),
            base_url=body.get("base_url"),
            api_key=body.get("api_key"),
            dsh_provider=body.get("dsh_provider"),
            dsh_reasoning_effort=body.get("dsh_reasoning_effort"),
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log.info("AI 引擎设置更新: provider=%s | model=%s | ready=%s", st["provider"], st["model"], st["has_api_key"])
    return JSONResponse({"ok": True, **st})


def _cancel_chat_jobs(target_job_id: str = "") -> int:
    """Signal one or all active AI chat jobs to stop immediately and brake underlying engines."""
    stopped_cnt = 0
    targets = [target_job_id] if target_job_id else list(CHAT_JOBS.keys())
    for jid in targets:
        job = CHAT_JOBS.get(jid)
        if not job or job.get("done"):
            continue
        job["stopped"] = True
        job["status"] = "已手动停止 AI 思考（后台引擎已同步刹车）"
        ev_obj = job.get("_cancel_event")
        if isinstance(ev_obj, asyncio.Event) and not ev_obj.is_set():
            ev_obj.set()
            stopped_cnt += 1
    stopped_cnt += AGY_BRIDGE.request_cancel_active()
    return stopped_cnt


async def api_agy_reset(request: Request) -> JSONResponse:
    _cancel_chat_jobs()
    await AGY_BRIDGE.reset_session()
    log.info("已重置 AI 对话上下文会话")
    return JSONResponse({"ok": True})


async def api_agy_chat_stop(request: Request) -> JSONResponse:
    """Emergency brake endpoint: immediately stop active AI generation & cancel underlying engine work."""
    try:
        raw = await request.body()
        body = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}
    target_jid = str(body.get("job_id") or "").strip()
    stopped_cnt = _cancel_chat_jobs(target_jid)
    log.info("收到手动停止 AI 生成指令: job_id=%s | 触发刹停=%d", target_jid or "ALL", stopped_cnt)
    return JSONResponse({"ok": True, "stopped": True, "job_id": target_jid, "cancelled_count": stopped_cnt})


def _format_session_log_block(
    sess: dict[str, Any],
    qq_log_version: str,
    user_msg: str,
    mount_qq_images: bool,
) -> tuple[dict[str, str], list[str]]:
    tr_text = str((sess.get("clean_transcript") if qq_log_version == "clean" else sess.get("raw_transcript")) or "")
    if not tr_text.strip() and sess.get("messages"):
        dyn_lines: list[str] = []
        for m in sess.get("messages") or []:
            txt_v = str(m.get("text") or "").strip()
            if not txt_v:
                continue
            if qq_log_version == "clean" and not m.get("images") and not m.get("files") and not isinstance(m.get("forward"), dict):
                if QQ_STORE._is_ooc_line(txt_v):
                    continue
            t_lbl = str(m.get("time") or m.get("time_str") or "").strip()
            s_lbl = str(m.get("sender_name") or m.get("clean_name") or "未知").strip()
            dyn_lines.append(f"[{t_lbl}] {s_lbl}: {txt_v}" if t_lbl else f"{s_lbl}: {txt_v}")
        tr_text = "\n".join(dyn_lines)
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
            from backend.block3_writing_routes import read_workspace_text_auto

            data = json.loads(read_workspace_text_auto(wp))
            msgs = data if isinstance(data, list) else (data.get("messages") or [] if isinstance(data, dict) else [])
            lines_j: list[str] = []

            # Attach archived character status summary (HP/MP/SAN deltas & current states) if present
            if isinstance(data, dict):
                c_states = data.get("character_states")
                s_changes = data.get("status_changes")
                summary_parts: list[str] = []
                if isinstance(c_states, dict) and c_states:
                    summary_parts.append("【角色状态汇总】")
                    for cname, cinfo in c_states.items():
                        if isinstance(cinfo, dict):
                            st_map = cinfo.get("stats") or cinfo.get("current_stats") or {}
                            if isinstance(st_map, dict) and st_map:
                                st_s = " / ".join(f"{k}:{v}" for k, v in st_map.items())
                                summary_parts.append(f"- {cname}: {st_s}")
                            elif cinfo.get("current_card"):
                                summary_parts.append(f"- {cname}: {cinfo['current_card']}")
                        elif cinfo:
                            summary_parts.append(f"- {cname}: {cinfo}")
                elif isinstance(c_states, list) and c_states:
                    summary_parts.append("【角色状态汇总】")
                    for cs in c_states:
                        if not isinstance(cs, dict):
                            continue
                        ch_name = str(cs.get("character") or cs.get("name") or "未知角色")
                        init_c = str(cs.get("initial_card") or "").strip()
                        fin_c = str(cs.get("final_card") or cs.get("current_card") or "").strip()
                        nd = cs.get("net_deltas") or []
                        nd_s = ", ".join(str(x) for x in nd if x) if isinstance(nd, list) else str(nd or "")
                        if init_c or fin_c:
                            card_part = f"{init_c} -> {fin_c}" if (init_c and fin_c and init_c != fin_c) else (fin_c or init_c)
                            summary_parts.append(f"- {ch_name}: {card_part} ({nd_s or '无变化'})")
                        elif nd_s:
                            summary_parts.append(f"- {ch_name}: {nd_s}")
                if isinstance(s_changes, list) and s_changes:
                    summary_parts.append("【战损与状态变动记录】")
                    for ev in s_changes[:40]:
                        if isinstance(ev, dict):
                            d_str = "，".join(ev.get("deltas") or []) or str(ev.get("new_card") or "")
                            summary_parts.append(f"- [{ev.get('time','')}] {ev.get('character','')}: {d_str}")
                if summary_parts:
                    lines_j.extend(summary_parts)
                    lines_j.append("")

            def _append_fwd_lines(fwd_obj: dict[str, Any], depth: int = 1) -> None:
                if depth > 4:
                    return
                indent = "    " * depth
                f_msgs = fwd_obj.get("messages") or []
                if f_msgs:
                    for sm in f_msgs:
                        if not isinstance(sm, dict):
                            continue
                        stxt = str(sm.get("text") or "")
                        snested = sm.get("forward")
                        s_has_nested = isinstance(snested, dict) and bool(snested.get("messages") or snested.get("preview_lines"))
                        if qq_log_version == "clean" and not sm.get("images") and not s_has_nested and QQ_STORE._is_ooc_line(stxt):
                            continue
                        lines_j.append(f"{indent}├─ [{sm.get('time','')}] <{sm.get('sender_name','群成员')}>: {stxt}")
                        if s_has_nested:
                            _append_fwd_lines(snested, depth + 1)
                else:
                    for pl in fwd_obj.get("preview_lines") or []:
                        pl_s = str(pl or "").strip()
                        if pl_s:
                            lines_j.append(f"{indent}├─ {pl_s}")

            for m in msgs:
                if not isinstance(m, dict):
                    continue
                txt = str(m.get("text") or "")
                fwd = m.get("forward")
                has_fwd = isinstance(fwd, dict) and bool(fwd.get("messages") or fwd.get("preview_lines"))
                if qq_log_version == "clean" and not m.get("images") and not has_fwd and QQ_STORE._is_ooc_line(txt):
                    continue
                lines_j.append(f"[{m.get('time','')}] <{m.get('sender_name','')}>: {txt}")
                if has_fwd:
                    _append_fwd_lines(fwd, 1)
            j_txt = "\n".join(lines_j)
            return {
                "title": f"归档 JSON 跑团记录：{rel_p}",
                "content": slice_relevant_chunks(j_txt, user_msg, max_chars=28000),
            }, []
        if ext in (".doc", ".html", ".htm", ".mht", ".mhtml", ".docx", ".pdf", ".xlsx"):
            parsed = await ingest_workspace_file_cached(wp)
            return {
                "title": f"归档富文本跑团记录：{rel_p}",
                "content": slice_relevant_chunks(parsed["text"], user_msg, max_chars=28000),
            }, []
        from backend.block3_writing_routes import read_workspace_text_auto

        raw_txt = read_workspace_text_auto(wp)
        return {
            "title": f"归档跑团记录：{rel_p}",
            "content": slice_relevant_chunks(raw_txt, user_msg, max_chars=28000),
        }, []
    if ref.startswith("up:"):
        uid = ref[3:]
        uploads_idx = {u["id"]: u for u in load_json_file(UPLOADS_INDEX_FILE, [])}
        u_meta = uploads_idx.get(uid)
        if u_meta:
            pf = _resolve_safe_upload_parsed_file(str(u_meta.get("parsed_file") or ""), f"{uid}.md")
            if pf and pf.is_file():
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
            "stopped": bool(job.get("stopped")),
            "status": job["status"],
            "thoughts": "".join(job["thoughts"]),
            "tools": job["tools"],
            "text": "".join(job["tokens"]),
            "error": job["error"],
        }
    )


MAX_TOTAL_MOUNTED_CHARS = 96_000


def _score_and_slice_mounted_candidates_sync(
    candidates: list[dict[str, Any]],
    user_msg: str,
    total_budget: int,
) -> list[dict[str, str]]:
    """Rank mounted workspace/upload docs by relevance to `user_msg` and pack within `total_budget` chars."""
    from backend.doc_ingestor import _extract_weighted_query_tokens

    if not candidates:
        return []

    w_tokens = _extract_weighted_query_tokens(user_msg)
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(candidates):
        txt = item.get("text") or ""
        if not txt.strip():
            continue
        title_low = str(item.get("title") or "").lower()
        sample_low = txt[:60000].lower()
        sc = 0
        if w_tokens:
            distinct_hits = 0
            for tok, w in w_tokens:
                t_hits = title_low.count(tok)
                b_hits = sample_low.count(tok)
                if t_hits or b_hits:
                    distinct_hits += 1
                    sc += min(t_hits, 3) * (w * 4) + min(b_hits, 6) * w
            sc += distinct_hits * 2
        scored.append((sc, -idx, item))

    # Keep original order when query has no tokens, otherwise rank highest relevance first
    if w_tokens:
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

    hard_budget = max(0, int(total_budget))
    if hard_budget < 200:
        return []
    # Reserve space for overflow directory index when many docs are mounted so total stays strictly <= total_budget
    reserve_for_index = min(2600, hard_budget // 10) if len(scored) > 6 else 0
    budget = hard_budget - reserve_for_index
    used_content = 0
    out_blocks: list[dict[str, str]] = []
    overflow_titles: list[str] = []
    total_items = len(scored)

    for pos, (_sc, _neg_i, item) in enumerate(scored):
        remaining_items = max(1, total_items - pos)
        if budget < 600:
            overflow_titles.append(str(item.get("short_name") or item.get("title") or "未命名文档"))
            continue
        default_cap = int(item.get("default_cap") or 22000)
        if total_items <= 4:
            per_cap = min(default_cap, budget)
        else:
            # Dynamically share budget so top relevant docs get rich excerpts without starving peers
            dynamic_share = max(1800, min(default_cap, int((budget / min(remaining_items, 8)) * 1.35)))
            per_cap = min(default_cap, dynamic_share, budget)
        sliced = slice_relevant_chunks(item["text"], user_msg, max_chars=per_cap)
        if len(sliced) > budget:
            keep_n = max(0, budget - 2)
            sliced = (sliced[:keep_n] + "\n…") if keep_n > 0 else ""
        if not sliced:
            overflow_titles.append(str(item.get("short_name") or item.get("title") or "未命名文档"))
            continue
        out_blocks.append({"title": item["title"], "content": sliced})
        budget -= len(sliced)
        used_content += len(sliced)

    if overflow_titles:
        idx_budget = max(0, hard_budget - used_content)
        if idx_budget >= 80:
            shown = overflow_titles[:80]
            extra_note = f"\n…等共 {len(overflow_titles)} 篇" if len(overflow_titles) > 80 else ""
            idx_body = (
                "以下已勾选参考资料因总字数超出单轮安全预算未展开正文，如需细查其中某篇请直接在提问中点名其标题或关键词：\n- "
                + "\n- ".join(shown)
                + extra_note
            )
            if len(idx_body) > idx_budget:
                idx_body = idx_body[: max(0, idx_budget - 2)] + "\n…"
            out_blocks.append(
                {
                    "title": f"其余已挂载资料目录索引（共 {len(overflow_titles)} 篇，受上下文总预算保护未展开全文）",
                    "content": idx_body,
                }
            )
    return out_blocks


def _atomic_write_text_retry(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        last_exc: Exception | None = None
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                last_exc = None
                break
            except (PermissionError, OSError) as exc:
                last_exc = exc
                if attempt < 4:
                    time.sleep(0.015 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _clean_str_list(raw: Any, max_items: int = 200) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            s = item.strip()
            if s:
                out.append(s)
                if len(out) >= max_items:
                    break
    return out


async def _assemble_mounted_context(body: dict[str, Any], user_msg: str) -> tuple[list[dict[str, str]], list[str]]:
    mount_qq_log = bool(body.get("mount_qq_log", True))
    qq_log_version = str(body.get("qq_log_version") or "clean")
    mount_qq_images = bool(body.get("mount_qq_images", False))
    selected_log_refs: list[str] = _clean_str_list(body.get("selected_log_refs"))
    active_md_title = str(body.get("active_md_title") or "").strip()
    active_md_content = str(body.get("active_md_content") or "")
    mount_active_md = bool(body.get("mount_active_md", False))
    checked_upload_ids: list[str] = _clean_str_list(body.get("upload_ids"))
    checked_workspace_paths: list[str] = _clean_str_list(body.get("workspace_paths"))

    context_blocks: list[dict[str, str]] = []
    image_paths: list[str] = []
    used_chars = 0
    seen_ws: set[str] = set()
    seen_uploads: set[str] = set()
    skipped_log_refs: list[str] = []

    if mount_qq_log:
        refs_to_load = selected_log_refs if selected_log_refs else ["active"]
        # Pre-compute which refs overlap with ws:/up: and whether other non-log docs are mounted
        log_ws_norm = {r[3:].strip().replace("\\", "/").lstrip("/") for r in refs_to_load if r.startswith("ws:")}
        log_up_ids = {r[3:].strip() for r in refs_to_load if r.startswith("up:")}
        has_extra_ws = any(p.strip().replace("\\", "/").lstrip("/") not in log_ws_norm for p in checked_workspace_paths)
        has_extra_up = any(u.strip() not in log_up_ids for u in checked_upload_ids)
        has_other_docs = (mount_active_md and bool(active_md_content.strip())) or has_extra_ws or has_extra_up
        log_stage_cap = int(MAX_TOTAL_MOUNTED_CHARS * 0.60) if has_other_docs else MAX_TOTAL_MOUNTED_CHARS

        seen_refs: set[str] = set()
        for ref in refs_to_load:
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            if ref.startswith("ws:"):
                seen_ws.add(ref[3:].strip().replace("\\", "/").lstrip("/"))
            elif ref.startswith("up:"):
                seen_uploads.add(ref[3:].strip())
            try:
                blk, imgs_found = await _resolve_log_ref_to_block(ref, qq_log_version, user_msg, mount_qq_images)
                if blk:
                    rem_log = max(0, log_stage_cap - used_chars)
                    if len(blk["content"]) > rem_log:
                        if rem_log >= 200:
                            blk = {**blk, "content": blk["content"][: max(0, rem_log - 2)] + "\n…"}
                        else:
                            skipped_log_refs.append(str(blk.get("title") or ref))
                            continue
                    context_blocks.append(blk)
                    used_chars += len(blk["content"])
                for ip in imgs_found:
                    if ip not in image_paths:
                        image_paths.append(ip)
            except Exception as exc:
                log.warning("解析挂载 Log 引用失败 (%s): %s", ref, exc)
        if skipped_log_refs:
            idx_rem = max(0, MAX_TOTAL_MOUNTED_CHARS - used_chars)
            if idx_rem >= 120:
                shown_logs = skipped_log_refs[:40]
                extra_l = f"\n…等共 {len(skipped_log_refs)} 份" if len(skipped_log_refs) > 40 else ""
                idx_txt = "以下已选 Log 因预算上限未展开全文（如需细查请在提问中点名）：\n- " + "\n- ".join(shown_logs) + extra_l
                if len(idx_txt) > idx_rem:
                    idx_txt = idx_txt[: max(0, idx_rem - 2)] + "\n…"
                context_blocks.append({"title": f"其余已选 Log 目录索引（共 {len(skipped_log_refs)} 份）", "content": idx_txt})
                used_chars += len(idx_txt)

    if mount_active_md and active_md_content.strip():
        rem_act = max(0, MAX_TOTAL_MOUNTED_CHARS - used_chars)
        if rem_act >= 200:
            act_cap = min(20000, rem_act)
            act_sliced = await asyncio.to_thread(slice_relevant_chunks, active_md_content, user_msg, act_cap)
            if len(act_sliced) > rem_act:
                act_sliced = act_sliced[: max(0, rem_act - 2)] + "\n…"
            context_blocks.append(
                {
                    "title": f"板块三当前打开的创作文档：{active_md_title or '未命名草稿.md'}",
                    "content": act_sliced,
                }
            )
            used_chars += len(act_sliced)

    # Collect workspace & uploaded reference documents without blocking the event loop, then rank & pack under global budget
    ref_candidates: list[dict[str, Any]] = []
    heavy_ws_paths: list[tuple[str, Path]] = []
    plain_ws_paths: list[tuple[str, Path]] = []
    for rel_wp in checked_workspace_paths:
        norm_wp = rel_wp.strip().replace("\\", "/").lstrip("/")
        if not norm_wp or norm_wp in seen_ws:
            continue
        seen_ws.add(norm_wp)
        try:
            wp = safe_workspace_path(norm_wp)
            if not wp.is_file():
                continue
            if wp.suffix.lower() in {".pdf", ".docx", ".xlsx", ".doc", ".mht", ".mhtml", ".html", ".htm"}:
                heavy_ws_paths.append((norm_wp, wp))
            else:
                plain_ws_paths.append((norm_wp, wp))
        except Exception:
            pass

    for rel_wp, wp in heavy_ws_paths:
        try:
            parsed_wp = await ingest_workspace_file_cached(wp)
            ref_candidates.append(
                {
                    "title": f"工作区参考文档：{rel_wp}",
                    "short_name": rel_wp,
                    "text": parsed_wp["text"],
                    "default_cap": 22000,
                }
            )
        except Exception:
            pass

    if plain_ws_paths:
        def _read_plain_ws_batch(items: list[tuple[str, Path]]) -> list[dict[str, Any]]:
            from backend.block3_writing_routes import read_workspace_text_auto

            out_c: list[dict[str, Any]] = []
            for rel_s, fpath in items:
                try:
                    out_c.append(
                        {
                            "title": f"工作区参考文档：{rel_s}",
                            "short_name": rel_s,
                            "text": read_workspace_text_auto(fpath),
                            "default_cap": 22000,
                        }
                    )
                except Exception:
                    pass
            return out_c

        ref_candidates.extend(await asyncio.to_thread(_read_plain_ws_batch, plain_ws_paths))

    dedup_upload_ids: list[str] = []
    for uid in checked_upload_ids:
        uid_s = uid.strip()
        if not uid_s or uid_s in seen_uploads:
            continue
        seen_uploads.add(uid_s)
        dedup_upload_ids.append(uid_s)

    if dedup_upload_ids:
        def _read_uploads_batch(uids: list[str]) -> list[dict[str, Any]]:
            raw_uploads = load_json_file(UPLOADS_INDEX_FILE, [])
            uploads_idx = {
                u["id"]: u
                for u in (raw_uploads if isinstance(raw_uploads, list) else [])
                if isinstance(u, dict) and isinstance(u.get("id"), str)
            }
            out_u: list[dict[str, Any]] = []
            for uid in uids:
                u_meta = uploads_idx.get(uid)
                if not u_meta:
                    continue
                pf = _resolve_safe_upload_parsed_file(str(u_meta.get("parsed_file") or ""), f"{uid}.md")
                if pf and pf.is_file():
                    try:
                        u_txt = pf.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    if u_meta.get("is_cloud_doc"):
                        c_title = (
                            f"云文档 ({u_meta.get('platform_label','在线文档')} · "
                            f"{u_meta.get('layer_count',1)}层{u_meta.get('page_count',1)}页)：{u_meta['file_name']}"
                        )
                        max_c = 30000
                    else:
                        c_title = f"上传资料 ({u_meta['doc_kind']})：{u_meta['file_name']}"
                        max_c = 22000
                    out_u.append(
                        {
                            "title": c_title,
                            "short_name": str(u_meta.get("file_name") or uid),
                            "text": u_txt,
                            "default_cap": max_c,
                        }
                    )
            return out_u

        ref_candidates.extend(await asyncio.to_thread(_read_uploads_batch, dedup_upload_ids))

    if ref_candidates:
        rem_budget = max(0, MAX_TOTAL_MOUNTED_CHARS - used_chars)
        if rem_budget >= 200:
            packed = await asyncio.to_thread(_score_and_slice_mounted_candidates_sync, ref_candidates, user_msg, rem_budget)
            context_blocks.extend(packed)

    # Hot-plug auto-injection: built-in AI knowledge docs from enabled & compatible extensions (separate 12K budget)
    try:
        from backend.extension_manager import collect_active_extension_ai_knowledge_sync

        ext_docs = await asyncio.to_thread(collect_active_extension_ai_knowledge_sync)
        for ek in ext_docs:
            context_blocks.append(
                {
                    "title": ek["title"],
                    "content": ek["content"],
                }
            )
    except Exception as exc:
        log.warning("自动注入扩展插件内置知识失败: %s", exc)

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
    eco_mode = bool(body.get("eco_mode", True))
    context_blocks, image_paths = await _assemble_mounted_context(body, user_msg)

    job_id = f"job_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    cancel_event = asyncio.Event()
    job_state: dict[str, Any] = {
        "done": False,
        "stopped": False,
        "status": f"已同步 {len(context_blocks)} 份挂载资料，正在唤醒引擎...",
        "thoughts": [],
        "tools": [],
        "tokens": [],
        "error": "",
        "_cancel_event": cancel_event,
    }
    CHAT_JOBS[job_id] = job_state
    while len(CHAT_JOBS) > 25:
        CHAT_JOBS.pop(next(iter(CHAT_JOBS)), None)

    log.info(
        "发起 AI 对话任务: job=%s | 挂载块=%d | 附带图片=%d | 省流直答=%s | 提问=%s",
        job_id,
        len(context_blocks),
        len(image_paths),
        eco_mode,
        user_msg[:60],
    )

    async def _produce() -> None:
        t0 = time.perf_counter()
        try:
            async for ev in AGY_BRIDGE.stream_chat(
                user_msg,
                context_blocks,
                image_paths=image_paths,
                eco_mode=eco_mode,
                cancel_event=cancel_event,
            ):
                et = ev.get("type")
                if et == "status":
                    job_state["status"] = str(ev.get("text") or "")
                elif et == "thought":
                    job_state["thoughts"].append(str(ev.get("text") or ""))
                elif et == "tool":
                    job_state["tools"].append({"name": ev.get("name", "tool")})
                elif et == "token":
                    job_state["tokens"].append(str(ev.get("text") or ""))
                elif et == "stopped":
                    job_state["stopped"] = True
                    job_state["status"] = str(ev.get("message") or "已手动停止生成")
                elif et == "done":
                    if ev.get("stopped"):
                        job_state["stopped"] = True
                    if not job_state["tokens"] and ev.get("full_text"):
                        job_state["tokens"].append(str(ev["full_text"]))
                elif et == "error":
                    job_state["error"] = str(ev.get("message") or "调用失败")
                    log.warning("AI 对话返回错误 (job=%s): %s", job_id, job_state["error"])
                await q.put(ev)
            log.info(
                "AI 对话完成: job=%s | 手动停止=%s | 回复字数=%d | 耗时=%.1fs",
                job_id,
                job_state["stopped"],
                len("".join(job_state["tokens"])),
                time.perf_counter() - t0,
            )
        except asyncio.CancelledError:
            job_state["stopped"] = True
            await q.put({"type": "stopped", "message": "已手动停止生成"})
        except Exception as exc:
            err_s = f"{type(exc).__name__}: {exc}"
            job_state["error"] = err_s
            log.exception("AI 对话未捕获异常 (job=%s): %s", job_id, exc)
            await q.put({"type": "error", "message": err_s})
        finally:
            job_state["done"] = True
            await q.put(None)

    prod_task = asyncio.create_task(_produce())
    job_state["_task"] = prod_task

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
    Route("/api/agy/stop", api_agy_chat_stop, methods=["POST"]),
    Route("/api/agy/chat-stream", api_agy_chat_stream, methods=["POST"]),
    Route("/api/agy/job/{job_id}", api_agy_job_get, methods=["GET"]),
]
