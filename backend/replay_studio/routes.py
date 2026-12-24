"""=============================================================================
[Replay 剧场工坊 · 受控脱敏 API 路由模块] (`backend/replay_studio/routes.py`)
=============================================================================
职责：
  - 统一暴露 `/api/replay-studio/*` 受控接口，全部由主程序 `room_extensions.js` 脱敏桥接转发；
  - 严禁向前端返回绝对路径、本机端口或明文密钥；所有异常自动记录到独立日志并返回人话提示。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import unquote

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from backend.state import ACTIVE_SESSION, CONFIG_DIR, STUDIO_ROOT, WORKSPACE_DIR, normalize_resolved_path


def _is_replay_plugin_enabled() -> bool:
    """True hot-plug guard: verify `extensions/replay_studio/manifest.json` exists and is not disabled."""
    manifest = STUDIO_ROOT / "extensions" / "replay_studio" / "manifest.json"
    if not manifest.is_file():
        return False
    state_file = CONFIG_DIR / "extensions_state.json"
    if state_file.is_file():
        try:
            raw = json.loads(state_file.read_text(encoding="utf-8"))
            en_map = raw.get("enabled_extensions") if isinstance(raw, dict) else None
            if isinstance(en_map, dict) and "replay_studio" in en_map:
                return bool(en_map["replay_studio"])
        except Exception:
            pass
    return True


def _disabled_response() -> JSONResponse:
    return JSONResponse({"ok": False, "error": "Replay 剧场工坊插件已停用或未安装，请在扩展仓重新启用。"}, status_code=403)

from backend.replay_studio.audio_mixer import probe_media_duration
from backend.replay_studio.logger_mod import (
    build_sanitized_log_bundle,
    humanize_error,
    log_event,
    read_sanitized_logs,
)
from backend.replay_studio.scene_emotion import (
    EMOTION_CATALOG,
    build_fu_demo_project,
    build_hakimi_demo_project,
    build_project_from_messages,
    parse_trpg_log_to_project,
)
from backend.replay_studio.storage_mod import (
    FRAME_SAFE_AREAS,
    delete_project,
    delete_uploaded_media,
    import_local_image_to_media,
    list_projects,
    list_uploaded_media,
    list_workspace_logs_readonly,
    load_project,
    read_media_as_data_url,
    read_workspace_log_readonly,
    resolve_media_filepath,
    save_project,
    save_uploaded_media,
    scan_builtin_assets,
)
from backend.replay_studio.nle_exporter import start_nle_export_job
from backend.replay_studio.tts_proxy import (
    delete_offline_voice_pack,
    get_public_tts_config,
    import_voice_pack_archive,
    save_tts_config,
    synthesize_preview,
)
from backend.replay_studio.video_exporter import (
    detect_ffmpeg_bin,
    get_export_job,
    list_exported_videos,
    resolve_export_filepath,
    start_export_job,
)


async def api_replay_bootstrap(_request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        return JSONResponse(
            {
                "ok": True,
                "projects": list_projects(),
                "assets": scan_builtin_assets(),
                "uploaded_media": list_uploaded_media(),
                "frame_safe_areas": FRAME_SAFE_AREAS,
                "ffmpeg_ready": bool(detect_ffmpeg_bin()),
                "exports": list_exported_videos(),
                "emotions": EMOTION_CATALOG,
                "tts": get_public_tts_config(),
                "workspace_logs": list_workspace_logs_readonly(),
            }
        )
    except Exception as exc:
        log_event("ERROR", f"初始化剧场工坊失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "初始化剧场工坊")}, status_code=500)


async def api_replay_project_get(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    pid = request.path_params.get("project_id", "")
    try:
        data = load_project(pid)
        if data is None:
            return JSONResponse({"ok": False, "error": "找不到指定的剧场工程"}, status_code=404)
        return JSONResponse({"ok": True, "project": data})
    except Exception as exc:
        log_event("ERROR", f"读取工程失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "读取工程")}, status_code=400)


async def api_replay_project_save(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        proj = body.get("project") if isinstance(body.get("project"), dict) else body
        res = save_project(proj)
        return JSONResponse({"ok": True, **res, "projects": list_projects()})
    except Exception as exc:
        log_event("ERROR", f"保存工程失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "保存工程")}, status_code=400)


async def api_replay_project_delete(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    pid = request.path_params.get("project_id", "")
    try:
        ok = delete_project(pid)
        return JSONResponse({"ok": ok, "projects": list_projects()})
    except Exception as exc:
        log_event("ERROR", f"删除工程失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "删除工程")}, status_code=400)


_RE_QQ_IMG_PLACEHOLDER = re.compile(r"\[(?:图片|动画表情|表情|QQ表情|商城表情)\]")
_RE_EXT_SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
_RE_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def _clean_qq_image_placeholders(text: str) -> str:
    """Remove `[图片]` / `[动画表情]` style placeholders so TTS never reads them aloud."""
    s = _RE_QQ_IMG_PLACEHOLDER.sub("", str(text or ""))
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def _classify_image_category(
    src_path: Path,
    *,
    is_gif_hint: bool = False,
    width_hint: int = 0,
    height_hint: int = 0,
) -> str:
    """Classify imported image into `cg` (large art/map >=320px) or `overlays` (GIF/small stickers)."""
    if is_gif_hint or src_path.suffix.lower() == ".gif":
        return "overlays"
    try:
        with src_path.open("rb") as fh:
            if fh.read(6) in (b"GIF87a", b"GIF89a"):
                return "overlays"
    except OSError:
        return "overlays"

    w, h = int(width_hint or 0), int(height_hint or 0)
    if w <= 0 or h <= 0:
        try:
            from PIL import Image

            with Image.open(src_path) as im:
                w, h = im.size
        except Exception:
            w, h = 0, 0
    return "cg" if max(w, h) >= 320 else "overlays"


def _resolve_safe_workspace_image(raw_ref: str, md_dir: Path, ws_base: Path) -> Path | None:
    """Strictly validate a Markdown image reference against `WORKSPACE_DIR` (blocks URLs, drive paths, symlinks, traversal)."""
    ref = str(raw_ref or "").strip()
    if not ref:
        return None
    ref = ref.split("#", 1)[0].split("?", 1)[0].strip()
    ref = unquote(ref).replace("\\", "/").strip()
    if not ref or _RE_EXT_SCHEME.match(ref) or _RE_DRIVE_PREFIX.match(ref) or ref.startswith("/"):
        return None
    for base_cand in (md_dir, WORKSPACE_DIR):
        raw_cand = base_cand / ref
        try:
            if raw_cand.is_symlink():
                return None
            resolved = normalize_resolved_path(raw_cand)
            if resolved.is_relative_to(ws_base) and resolved.is_file():
                return resolved
        except OSError:
            continue
    return None


async def api_replay_import_log(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        rel_path = str(body.get("workspace_log_rel") or body.get("workspace_rel_path") or "").strip()
        raw_text = str(body.get("raw_text") or "")
        docx_b64 = str(body.get("docx_base64") or "").strip()
        orig_filename = str(body.get("filename") or "").strip()
        title = str(body.get("title") or "").strip()
        hide_dice_bot = bool(body.get("hide_dice_bot", False))

        if docx_b64:
            import base64 as _b64
            import tempfile as _tf
            from backend.doc_ingestor import _extract_docx, ingest_file

            if "," in docx_b64[:80] and docx_b64.startswith("data:"):
                docx_b64 = docx_b64.split(",", 1)[1]
            # Base64 ceiling ~62MB -> decoded <=45MB
            if len(docx_b64) > 64 * 1024 * 1024:
                return JSONResponse({"ok": False, "error": "上传的文档超过 45MB 安全上限"}, status_code=413)
            raw_doc_bytes = _b64.b64decode(docx_b64)
            if len(raw_doc_bytes) > 45 * 1024 * 1024:
                return JSONResponse({"ok": False, "error": "上传的文档超过 45MB 安全上限"}, status_code=413)
            suffix = Path(orig_filename or "log.docx").suffix.lower()
            if not suffix or len(suffix) > 10:
                suffix = ".docx"
            tmp_doc: Path | None = None
            try:
                with _tf.NamedTemporaryFile("wb", suffix=suffix, delete=False) as tf:
                    tmp_doc = Path(tf.name)
                    tf.write(raw_doc_bytes)
                if suffix == ".docx" or raw_doc_bytes[:4] == b"PK\x03\x04":
                    raw_text = await asyncio.to_thread(_extract_docx, tmp_doc)
                else:
                    ing = await asyncio.to_thread(ingest_file, tmp_doc)
                    raw_text = str(ing.get("text") or ing.get("markdown") or ing.get("content") or "") if isinstance(ing, dict) else str(ing or "")
            finally:
                if tmp_doc is not None:
                    tmp_doc.unlink(missing_ok=True)
            if not title and orig_filename:
                title = re.sub(r"\.(?:json|md|txt|docx|doc|html|htm)$", "", orig_filename, flags=re.IGNORECASE).strip()
        elif rel_path:
            raw_text = await asyncio.to_thread(read_workspace_log_readonly, rel_path)
            if not title:
                title = rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        elif raw_text:
            head_t = raw_text[:4000]
            if head_t.startswith("PK\x03\x04") or ("[Content_Types].xml" in head_t and "word/" in head_t):
                return JSONResponse(
                    {"ok": False, "error": "检测到 .docx 二进制原始数据，请重新选择或拖入文件进行解析"},
                    status_code=400,
                )

        if not raw_text.strip():
            return JSONResponse({"ok": False, "error": "请粘贴跑团记录或选择一份工作台团记"}, status_code=400)

        from backend.log_importer import parse_universal_trpg_log

        parsed = parse_universal_trpg_log(raw_text)
        msgs = parsed.get("messages") or []
        imported_image_count = 0

        ws_base: Path | None = None
        md_dir: Path | None = None
        if rel_path:
            ws_base = normalize_resolved_path(WORKSPACE_DIR)
            md_file = normalize_resolved_path(WORKSPACE_DIR / "logs" / rel_path.replace("\\", "/").lstrip("/"))
            md_dir = md_file.parent

        for m in msgs:
            m["text"] = _clean_qq_image_placeholders(str(m.get("text") or ""))
            imp_list: list[dict[str, Any]] = []
            if rel_path and ws_base is not None and md_dir is not None:
                md_meta = m.get("md_image_meta") if isinstance(m.get("md_image_meta"), list) else []
                if not md_meta:
                    raw_paths = m.get("md_images") if isinstance(m.get("md_images"), list) else []
                    md_meta = [{"alt": "", "path": str(p)} for p in raw_paths]
                for it in md_meta:
                    raw_ref = str(it.get("path") or "").strip()
                    safe_fp = _resolve_safe_workspace_image(raw_ref, md_dir, ws_base)
                    if safe_fp is None:
                        continue
                    cat = _classify_image_category(safe_fp)
                    disp = str(it.get("alt") or safe_fp.stem).strip()
                    res = import_local_image_to_media(safe_fp, category=cat, display_name=disp)
                    if res is not None:
                        imp_list.append(res)
                        imported_image_count += 1
            if imp_list:
                m["imported_media"] = imp_list

        final_title = title.strip() if title and title.strip() != "未命名剧场工程" else (parsed.get("title") or "未命名剧场工程")
        proj = build_project_from_messages(msgs, title=final_title, hide_dice_bot=hide_dice_bot)
        saved = save_project(proj)
        proj["id"] = saved["id"]
        proj["updated_at"] = saved["updated_at"]
        log_event(
            "INFO",
            f"导入团记成功: 工程={saved['id']}, 台词={len(proj['lines'])}, 场景={len(proj['scenes'])}, 角色={len(proj['characters'])}, 图片={imported_image_count}",
        )
        return JSONResponse({
            "ok": True,
            "project": proj,
            "projects": list_projects(),
            "imported_image_count": imported_image_count,
        })
    except Exception as exc:
        log_event("ERROR", f"导入团记失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "导入团记")}, status_code=400)


async def api_replay_media_upload(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    ctype = str(request.headers.get("content-type") or "").lower()
    if ctype.startswith("multipart/form-data"):
        import tempfile
        from backend.replay_studio.storage_mod import MEDIA_DIR, ensure_replay_dirs, max_upload_bytes_for_category, save_uploaded_media_file

        tmp_path: Path | None = None
        try:
            form = await request.form()
            cat = str(form.get("category") or "misc").strip()
            uf = form.get("file")
            if uf is None or not hasattr(uf, "read"):
                return JSONResponse({"ok": False, "error": "未收到上传文件"}, status_code=400)
            fname = str(form.get("filename") or getattr(uf, "filename", "") or "asset.bin").strip()
            ext = Path(fname).suffix.lower()
            max_lim = max_upload_bytes_for_category(cat, ext)
            ensure_replay_dirs()
            fd, raw_tmp = tempfile.mkstemp(prefix=".up_", suffix=".tmp", dir=str(MEDIA_DIR))
            tmp_path = Path(raw_tmp)
            written = 0
            with os.fdopen(fd, "wb") as out_f:
                while True:
                    chunk = await uf.read(256 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_lim:
                        raise ValueError(f"单个媒体文件超过 {max_lim // (1024 * 1024)}MB 限制")
                    out_f.write(chunk)
            res = save_uploaded_media_file(cat, fname, tmp_path, written)
            tmp_path = None  # moved atomically
            return JSONResponse({"ok": True, **res, "uploaded_media": list_uploaded_media()})
        except Exception as exc:
            log_event("ERROR", f"流式上传媒体失败: {exc}")
            return JSONResponse({"ok": False, "error": humanize_error(exc, "上传素材")}, status_code=400)
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    try:
        body: dict[str, Any] = await request.json()
        res = save_uploaded_media(
            category=str(body.get("category") or "portraits"),
            filename=str(body.get("filename") or "image.png"),
            data_url=str(body.get("data_url") or ""),
        )
        return JSONResponse({"ok": True, **res, "uploaded_media": list_uploaded_media()})
    except Exception as exc:
        log_event("ERROR", f"上传媒体失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "上传素材")}, status_code=400)


async def api_replay_media_list(_request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    return JSONResponse({"ok": True, "uploaded_media": list_uploaded_media()})


async def api_replay_media_delete(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        ok = delete_uploaded_media(str(body.get("media_key") or ""))
        return JSONResponse({"ok": ok, "uploaded_media": list_uploaded_media()})
    except Exception as exc:
        log_event("ERROR", f"删除媒体失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "删除素材")}, status_code=400)


async def api_replay_media_read(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    mkey = str(request.query_params.get("key") or "").strip()
    try:
        res = read_media_as_data_url(mkey)
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": humanize_error(exc, "读取素材")}, status_code=404)


async def api_replay_media_stream(request: Request) -> Response:
    """Stream media file directly (supports HTTP Range & avoids Base64 inflation for large FLAC/WAV/MP4)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    mkey = str(request.query_params.get("key") or "").strip()
    try:
        fp = resolve_media_filepath(mkey)
        import mimetypes

        _STD_MIMES = {
            ".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".bmp": "image/bmp",
            ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
            ".flac": "audio/flac", ".m4a": "audio/mp4", ".aac": "audio/aac",
            ".mp4": "video/mp4", ".webm": "video/webm",
        }
        mime = _STD_MIMES.get(fp.suffix.lower()) or mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
        return FileResponse(str(fp), media_type=mime)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": humanize_error(exc, "读取素材")}, status_code=404)


_MEDIA_DURATION_CACHE: dict[tuple[str, int, int], float] = {}
_MEDIA_DURATION_CACHE_LOCK = asyncio.Lock()


async def api_replay_media_duration(request: Request) -> JSONResponse:
    """Lightweight non-blocking media duration probe backed by mtime+size cache (zero path leak)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    mkey = str(request.query_params.get("key") or "").strip()
    if not mkey:
        return JSONResponse({"ok": False, "error": "缺少媒体标识"}, status_code=400)
    try:
        fp = resolve_media_filepath(mkey)
        st = fp.stat()
        cache_key = (str(fp), int(st.st_mtime_ns), int(st.st_size))
        async with _MEDIA_DURATION_CACHE_LOCK:
            if cache_key in _MEDIA_DURATION_CACHE:
                cached = _MEDIA_DURATION_CACHE[cache_key]
                return JSONResponse({"ok": True, "key": mkey, "duration_sec": round(cached, 3), "source": "cache"})
        dur = await asyncio.to_thread(probe_media_duration, fp)
        dur = max(0.0, float(dur or 0.0))
        if dur > 0.0:
            async with _MEDIA_DURATION_CACHE_LOCK:
                if len(_MEDIA_DURATION_CACHE) > 256:
                    _MEDIA_DURATION_CACHE.clear()
                _MEDIA_DURATION_CACHE[cache_key] = dur
            return JSONResponse({"ok": True, "key": mkey, "duration_sec": round(dur, 3), "source": "ffprobe"})
        return JSONResponse({"ok": True, "key": mkey, "duration_sec": 0.0, "source": "unavailable"})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": humanize_error(exc, "读取音频时长")}, status_code=404)


async def api_replay_tts_config(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    if request.method == "GET":
        return JSONResponse({"ok": True, "tts": get_public_tts_config()})
    try:
        body: dict[str, Any] = await request.json()
        cfg = save_tts_config(body)
        return JSONResponse({"ok": True, "tts": cfg})
    except Exception as exc:
        log_event("ERROR", f"保存配音插座配置失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "保存配音配置")}, status_code=400)


async def api_replay_tts_preview(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        try:
            rate_val = max(-80, min(80, int(body.get("rate") or 0)))
        except (TypeError, ValueError):
            rate_val = 0
        res = await synthesize_preview(
            text=str(body.get("text") or ""),
            voice=str(body.get("voice") or ""),
            rate=rate_val,
        )
        return JSONResponse(res)
    except Exception as exc:
        log_event("ERROR", f"语音试听失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "语音试听")}, status_code=500)


async def api_replay_voice_pack_import(request: Request) -> JSONResponse:
    """Streaming multipart upload of a custom Sherpa-ONNX voice pack (.zip/.tar.bz2/.tar.gz/.tgz)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    import tempfile
    from pathlib import Path

    tmp_fp: Path | None = None
    try:
        form = await request.form()
        up = form.get("file")
        display_name = str(form.get("display_name") or "").strip()
        if up is None or not hasattr(up, "read"):
            return JSONResponse({"ok": False, "error": "请选择有效的声音包压缩文件"}, status_code=400)
        orig_name = os.path.basename(str(getattr(up, "filename", "") or ""))
        low_name = orig_name.lower()
        suffix = ""
        for cand_ext in (".tar.bz2", ".tar.gz", ".tgz", ".zip"):
            if low_name.endswith(cand_ext):
                suffix = cand_ext
                break
        if not suffix:
            return JSONResponse({"ok": False, "error": "仅支持导入 .zip / .tar.bz2 / .tar.gz / .tgz 格式的声音包"}, status_code=400)

        max_bytes = 600 * 1024 * 1024
        written = 0
        fd, raw_tmp = tempfile.mkstemp(prefix="rs_vpack_", suffix=suffix)
        tmp_fp = Path(raw_tmp)
        with os.fdopen(fd, "wb") as dst:
            while True:
                chunk = await up.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    return JSONResponse({"ok": False, "error": "声音包超过 600 MB 上限，请改用「打开目录」手动拷入"}, status_code=400)
                dst.write(chunk)

        import asyncio
        res = await asyncio.to_thread(import_voice_pack_archive, tmp_fp, orig_name, display_name)
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        log_event("ERROR", f"导入离线声音包失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "导入声音包")}, status_code=400)
    finally:
        if tmp_fp is not None and tmp_fp.exists():
            try:
                tmp_fp.unlink()
            except Exception:
                pass


async def api_replay_voice_pack_open_folder(_request: Request) -> JSONResponse:
    """Controlled no-arg action: open isolated VOICE_PACKS_DIR in OS file manager (zero path leak)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        from backend.replay_studio.storage_mod import VOICE_PACKS_DIR, ensure_replay_dirs

        ensure_replay_dirs()
        target_dir = str(VOICE_PACKS_DIR)
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer.exe", target_dir])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target_dir])
        else:
            subprocess.Popen(["xdg-open", target_dir])
        log_event("INFO", "已按用户请求打开离线声音包目录")
        return JSONResponse({"ok": True})
    except Exception as exc:
        log_event("ERROR", f"打开离线声音包目录失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "打开声音包目录")}, status_code=500)


async def api_replay_voice_pack_delete(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    pack_id = str(request.path_params.get("pack_id") or "").strip()
    try:
        res = delete_offline_voice_pack(pack_id)
        return JSONResponse({"ok": True, **res})
    except FileNotFoundError:
        return JSONResponse({"ok": False, "error": "找不到指定的离线声音包"}, status_code=404)
    except Exception as exc:
        log_event("ERROR", f"移除离线声音包失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "移除声音包")}, status_code=400)


async def api_replay_logs(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    mode = str(request.query_params.get("mode") or "list").strip().lower()
    if mode == "export":
        return JSONResponse({"ok": True, "bundle": build_sanitized_log_bundle()})
    try:
        lim = max(1, min(1000, int(request.query_params.get("limit") or 120)))
    except (TypeError, ValueError):
        lim = 120
    return JSONResponse({"ok": True, "logs": read_sanitized_logs(limit=lim)})


async def api_replay_log_client_error(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        lvl = str(body.get("level") or "ERROR").upper()
        msg = str(body.get("message") or "").strip()[:500]
        if msg:
            log_event(lvl, f"[前端] {msg}")
        return JSONResponse({"ok": True})
    except Exception:
        return JSONResponse({"ok": True})


async def api_replay_import_from_session(request: Request) -> JSONResponse:
    """One-click bridge from Block 2 (Coloring) ACTIVE_SESSION -> Replay Studio project."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        msgs = ACTIVE_SESSION.get("messages") or []
        if not msgs:
            return JSONResponse({"ok": False, "error": "染色区当前尚未加载任何团记，请先提取群聊或导入外部 Log"}, status_code=400)
        filter_mode = str(body.get("filter_mode") or "ic_only")
        hide_dice_bot = bool(body.get("hide_dice_bot", False))
        speaker_colors = body.get("speaker_colors") if isinstance(body.get("speaker_colors"), dict) else {}
        title = str(body.get("title") or ACTIVE_SESSION.get("chat_name") or "染色直通剧场").strip()
        from backend.log_importer import _is_pure_ooc, clean_speaker_and_extract_stats

        filtered: list[dict[str, Any]] = []
        imported_image_count = 0
        for m in msgs:
            imgs = m.get("images") if isinstance(m.get("images"), list) else []
            raw_txt = str(m.get("text") or "").strip()
            txt = _clean_qq_image_placeholders(raw_txt)
            if not txt and not imgs:
                continue
            if filter_mode == "ic_only" and txt and _is_pure_ooc(txt) and not imgs:
                continue

            imported_media: list[dict[str, Any]] = []
            for im in imgs:
                if not isinstance(im, dict):
                    continue
                lp = str(im.get("local_path") or "").strip()
                if not lp:
                    continue
                src = Path(lp)
                fname = str(im.get("file_name") or im.get("name") or "").strip()
                is_gif = bool(im.get("is_gif")) or src.suffix.lower() == ".gif" or fname.lower().endswith(".gif")
                cat = _classify_image_category(
                    src,
                    is_gif_hint=is_gif,
                    width_hint=int(im.get("width") or 0),
                    height_hint=int(im.get("height") or 0),
                )
                res = import_local_image_to_media(src, category=cat, display_name=fname)
                if res is not None:
                    imported_media.append(res)
                    imported_image_count += 1

            if not txt and not imported_media:
                continue
            full_c, clean_n, stats = clean_speaker_and_extract_stats(m.get("sender_name") or "")
            merged_stats = dict(m.get("stats") or {})
            merged_stats.update(stats)
            filtered.append({
                "sender_name": full_c,
                "clean_name": clean_n,
                "text": txt,
                "stats": merged_stats,
                "is_dice": bool(m.get("is_dice")),
                "imported_media": imported_media,
            })

        if not filtered:
            return JSONResponse({"ok": False, "error": "过滤后没有剩余台词可送入剧场"}, status_code=400)
        proj = build_project_from_messages(filtered, title=title, speaker_colors=speaker_colors, hide_dice_bot=hide_dice_bot)
        saved = save_project(proj)
        proj["id"] = saved["id"]
        proj["updated_at"] = saved["updated_at"]
        log_event(
            "INFO",
            f"从染色区一键直通剧场: id={saved['id']}, lines={len(proj['lines'])}, scenes={len(proj['scenes'])}, images={imported_image_count}",
        )
        return JSONResponse({
            "ok": True,
            "project_id": saved["id"],
            "project": proj,
            "projects": list_projects(),
            "imported_image_count": imported_image_count,
        })
    except Exception as exc:
        log_event("ERROR", f"染色直通剧场失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "送入剧场")}, status_code=400)


async def api_replay_demo_project(request: Request) -> JSONResponse:
    """Create/load built-in demo Replay project (`preset="hakimi"` default or `preset="fu"`)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        preset = str(request.query_params.get("preset") or "").strip().lower()
        if not preset:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    preset = str(body.get("preset") or "").strip().lower()
            except Exception:
                preset = ""
        if preset == "fu":
            proj = build_fu_demo_project()
        else:
            preset = "hakimi"
            proj = build_hakimi_demo_project()
        saved = save_project(proj)
        proj["id"] = saved["id"]
        proj["updated_at"] = saved["updated_at"]
        return JSONResponse({"ok": True, "preset": preset, "project": proj, "projects": list_projects()})
    except Exception as exc:
        log_event("ERROR", f"载入示范剧场失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "载入示范剧场")}, status_code=500)


async def api_replay_export_mp4(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        proj = body.get("project")
        if not isinstance(proj, dict):
            pid = str(body.get("project_id") or "").strip()
            proj = load_project(pid) if pid else None
        if not isinstance(proj, dict):
            return JSONResponse({"ok": False, "error": "找不到可导出的剧场工程"}, status_code=400)
        resolution = str(body.get("resolution") or "720p")
        fps = int(body.get("fps") or 24)
        start_line = body.get("start_line")
        end_line = body.get("end_line")
        include_sfx = body.get("include_sfx", True) is not False
        include_bgm = body.get("include_bgm", True) is not False
        include_tts = bool(body.get("include_tts", False))
        include_video_inserts = body.get("include_video_inserts", True) is not False
        silent_fast = bool(body.get("silent_fast", False))
        job = start_export_job(
            proj,
            resolution=resolution,
            fps=fps,
            start_line=start_line,
            end_line=end_line,
            include_sfx=include_sfx,
            include_bgm=include_bgm,
            include_tts=include_tts,
            include_video_inserts=include_video_inserts,
            silent_fast=silent_fast,
        )
        return JSONResponse({"ok": True, "job": job})
    except Exception as exc:
        log_event("ERROR", f"启动 MP4 导出失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "导出 MP4 视频")}, status_code=400)


async def api_replay_export_status(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    jid = str(request.path_params.get("job_id") or "").strip()
    job = get_export_job(jid)
    if job is None:
        return JSONResponse({"ok": False, "error": "导出任务不存在或已过期"}, status_code=404)
    return JSONResponse({"ok": True, "job": job, "exports": list_exported_videos() if job.get("status") == "done" else None})


async def api_replay_export_list(_request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    from backend.replay_studio.ffmpeg_installer import get_ffmpeg_install_status

    return JSONResponse(
        {
            "ok": True,
            "ffmpeg_ready": bool(detect_ffmpeg_bin()),
            "ffmpeg_status": get_ffmpeg_install_status(),
            "exports": list_exported_videos(),
        }
    )


async def api_replay_ffmpeg_install_post(_request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    from backend.replay_studio.ffmpeg_installer import start_ffmpeg_download

    st = start_ffmpeg_download()
    return JSONResponse({"ok": True, "ffmpeg_status": st, "ffmpeg_ready": bool(st.get("ffmpeg_ready"))})


async def api_replay_ffmpeg_status_get(_request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    from backend.replay_studio.ffmpeg_installer import get_ffmpeg_install_status

    st = get_ffmpeg_install_status()
    return JSONResponse({"ok": True, "ffmpeg_status": st, "ffmpeg_ready": bool(st.get("ffmpeg_ready"))})


async def api_replay_export_nle(request: Request) -> JSONResponse:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        body: dict[str, Any] = await request.json()
        proj = body.get("project")
        if not isinstance(proj, dict):
            pid = str(body.get("project_id") or "").strip()
            proj = load_project(pid) if pid else None
        if not isinstance(proj, dict):
            return JSONResponse({"ok": False, "error": "找不到可导出的剧场工程"}, status_code=400)
        target = str(body.get("target") or "premiere")
        resolution = str(body.get("resolution") or "720p")
        fps = int(body.get("fps") or 24)
        start_line = body.get("start_line")
        end_line = body.get("end_line")
        include_sfx = body.get("include_sfx", True) is not False
        include_bgm = body.get("include_bgm", True) is not False
        include_tts = bool(body.get("include_tts", False))
        include_video_inserts = body.get("include_video_inserts", True) is not False
        job = start_nle_export_job(
            proj,
            target=target,
            resolution=resolution,
            fps=fps,
            start_line=start_line,
            end_line=end_line,
            include_sfx=include_sfx,
            include_bgm=include_bgm,
            include_tts=include_tts,
            include_video_inserts=include_video_inserts,
        )
        return JSONResponse({"ok": True, "job": job})
    except Exception as exc:
        log_event("ERROR", f"启动剪辑工程导出失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "导出剪辑工程包")}, status_code=400)


async def api_replay_export_download(request: Request) -> Any:
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    fname = str(request.path_params.get("filename") or "").strip()
    try:
        fp = resolve_export_filepath(fname)
        mtype = "application/zip" if fp.suffix.lower() == ".zip" else "video/mp4"
        return FileResponse(str(fp), media_type=mtype, filename=fp.name)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": humanize_error(exc, "下载导出文件")}, status_code=404)


async def api_replay_export_preview(request: Request) -> JSONResponse:
    """Return an exported MP4 as CSP-safe Base64 payload for in-sandbox <video> preview (capped at 45MB)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    fname = str(request.path_params.get("filename") or "").strip()
    try:
        fp = resolve_export_filepath(fname)
        if fp.suffix.lower() != ".mp4":
            return JSONResponse({"ok": False, "error": "仅支持在线预览 MP4 视频文件"}, status_code=400)
        size = fp.stat().st_size
        if size > 45 * 1024 * 1024:
            return JSONResponse({"ok": False, "error": "该视频超过 45MB，请点「打开导出文件夹」用本机播放器观看"}, status_code=400)
        b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
        return JSONResponse({"ok": True, "filename": fp.name, "mime": "video/mp4", "b64": b64})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": humanize_error(exc, "预览导出视频")}, status_code=404)


async def api_replay_export_open_folder(_request: Request) -> JSONResponse:
    """Controlled no-argument action: open isolated EXPORTS_DIR in OS file manager (zero path leak to frontend)."""
    if not _is_replay_plugin_enabled():
        return _disabled_response()
    try:
        from backend.replay_studio.storage_mod import EXPORTS_DIR, ensure_replay_dirs

        ensure_replay_dirs()
        target_dir = str(EXPORTS_DIR)
        if sys.platform.startswith("win"):
            os.startfile(target_dir)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target_dir])
        else:
            subprocess.Popen(["xdg-open", target_dir])
        log_event("INFO", "已按用户请求在系统文件管理器中打开导出目录")
        return JSONResponse({"ok": True})
    except Exception as exc:
        log_event("ERROR", f"打开导出文件夹失败: {exc}")
        return JSONResponse({"ok": False, "error": humanize_error(exc, "打开导出文件夹")}, status_code=500)


REPLAY_STUDIO_ROUTES = [
    Route("/api/replay-studio/bootstrap", api_replay_bootstrap, methods=["GET"]),
    Route("/api/replay-studio/projects/{project_id}", api_replay_project_get, methods=["GET"]),
    Route("/api/replay-studio/projects", api_replay_project_save, methods=["POST"]),
    Route("/api/replay-studio/projects/{project_id}", api_replay_project_delete, methods=["DELETE"]),
    Route("/api/replay-studio/import-log", api_replay_import_log, methods=["POST"]),
    Route("/api/replay-studio/import-from-session", api_replay_import_from_session, methods=["POST"]),
    Route("/api/replay-studio/demo-project", api_replay_demo_project, methods=["POST"]),
    Route("/api/replay-studio/media/upload", api_replay_media_upload, methods=["POST"]),
    Route("/api/replay-studio/media/list", api_replay_media_list, methods=["GET"]),
    Route("/api/replay-studio/media/delete", api_replay_media_delete, methods=["POST"]),
    Route("/api/replay-studio/media/read", api_replay_media_read, methods=["GET"]),
    Route("/api/replay-studio/media/stream", api_replay_media_stream, methods=["GET"]),
    Route("/api/replay-studio/media/duration", api_replay_media_duration, methods=["GET"]),
    Route("/api/replay-studio/tts/config", api_replay_tts_config, methods=["GET", "POST"]),
    Route("/api/replay-studio/tts/preview", api_replay_tts_preview, methods=["POST"]),
    Route("/api/replay-studio/tts/voice-packs/import", api_replay_voice_pack_import, methods=["POST"]),
    Route("/api/replay-studio/tts/voice-packs/open-folder", api_replay_voice_pack_open_folder, methods=["POST"]),
    Route("/api/replay-studio/tts/voice-packs/{pack_id}", api_replay_voice_pack_delete, methods=["DELETE"]),
    Route("/api/replay-studio/export/mp4", api_replay_export_mp4, methods=["POST"]),
    Route("/api/replay-studio/export/nle", api_replay_export_nle, methods=["POST"]),
    Route("/api/replay-studio/export/status/{job_id}", api_replay_export_status, methods=["GET"]),
    Route("/api/replay-studio/export/list", api_replay_export_list, methods=["GET"]),
    Route("/api/replay-studio/export/ffmpeg/install", api_replay_ffmpeg_install_post, methods=["POST"]),
    Route("/api/replay-studio/export/ffmpeg/status", api_replay_ffmpeg_status_get, methods=["GET"]),
    Route("/api/replay-studio/export/download/{filename}", api_replay_export_download, methods=["GET"]),
    Route("/api/replay-studio/export/preview/{filename}", api_replay_export_preview, methods=["GET"]),
    Route("/api/replay-studio/export/open-folder", api_replay_export_open_folder, methods=["POST"]),
    Route("/api/replay-studio/logs", api_replay_logs, methods=["GET"]),
    Route("/api/replay-studio/logs/client", api_replay_log_client_error, methods=["POST"]),
]
