"""=============================================================================
【关于与系统维护中心 · ABOUT & LOGS】图标三端同步、GitHub 预留接口与系统运行日志 (`about_routes.py`)
=============================================================================
职责边界：
  1. 左上角自定义软件图标上传、多尺寸 `.ico` 转换、桌面/目录快捷方式与任务栏窗口图标同步 (`/api/app/icon*`, `/favicon.ico`, `/manifest.webmanifest`)
  2. 版本信息、版本更新日志时间轴、四板块代码维护地图、GitHub 预留配置读写 (`GET / POST /api/app/about`)
  3. GitHub Releases 远程更新检测预留接口 (`GET /api/app/check-update`)
  4. 分级系统运行日志实时过滤查询与打开本地 `system_logs/` 日志文件夹 (`/api/app/system-logs`, `/api/app/open-system-logs`)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import gc
import io
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import urllib.parse
import zipfile

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from backend.icon_manager import (
    ICON_LIBRARY_DIR,
    ICON_PNG_PATH,
    apply_custom_icon_bytes,
    get_icon_meta,
    sync_running_window_icon,
    sync_windows_shortcuts,
)
from backend.logger_setup import (
    ERROR_LOG_FILE,
    MAIN_LOG_FILE,
    SYSTEM_LOGS_DIR,
    get_block_logger,
    query_recent_logs,
)
from backend.state import AGY_BRIDGE, CONFIG_DIR, STUDIO_ROOT, WORKSPACE_DIR, safe_workspace_path
from backend.version_info import (
    APP_NAME,
    APP_RELEASE_DATE,
    APP_SUBTITLE,
    APP_VERSION,
    ARCHITECTURE_MODULES,
    CHANGELOG_HISTORY,
    OPEN_SOURCE_CREDITS,
    PROJECT_INTRO,
    check_github_release_update,
    load_github_config,
    parse_semver_tuple,
    save_github_config,
)
from backend.window_guard import (
    copy_file_to_windows_clipboard,
    force_close_studio_window,
    load_studio_settings,
    minimize_studio_window,
    restore_studio_window_from_tray,
    save_studio_settings,
)

log = get_block_logger("about")


async def _schedule_win32_taskbar_reassert() -> None:
    """Chromium `--app` converts `<link rel='icon'>` via premultiplied SkBitmap -> HICON (causing dark gray corner halos on Windows taskbar).
    Re-asserting our native straight-alpha Win32 `LoadImageW` HICON right after serving favicon/icon guarantees crystal-clear transparent corners."""
    for delay in (0.2, 0.75, 1.6):
        await asyncio.sleep(delay)
        try:
            meta = await asyncio.to_thread(get_icon_meta)
            await asyncio.to_thread(sync_running_window_icon, Path(meta["ico_path"]))
        except Exception:
            pass


async def api_app_icon_ico(request: Request) -> Response:
    meta = await asyncio.to_thread(get_icon_meta)
    ico_p = Path(meta["ico_path"])
    asyncio.create_task(_schedule_win32_taskbar_reassert())
    return FileResponse(
        str(ico_p),
        media_type="image/x-icon",
        headers={"Cache-Control": "no-cache, max-age=0"},
    )


async def api_app_icon_png(request: Request) -> Response:
    await asyncio.to_thread(get_icon_meta)
    asyncio.create_task(_schedule_win32_taskbar_reassert())
    return FileResponse(
        str(ICON_PNG_PATH),
        media_type="image/png",
        headers={"Cache-Control": "no-cache, max-age=0"},
    )


async def api_app_sync_window_icon(request: Request) -> JSONResponse:
    meta = await asyncio.to_thread(get_icon_meta)
    cnt = await asyncio.to_thread(sync_running_window_icon, Path(meta["ico_path"]))
    return JSONResponse({"ok": True, "windows_updated": cnt})


async def api_app_manifest(request: Request) -> JSONResponse:
    meta = await asyncio.to_thread(get_icon_meta)
    v = meta.get("version", 1)
    return JSONResponse(
        {
            "name": APP_NAME,
            "short_name": APP_NAME,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#ffffff",
            "theme_color": "#0099ff",
            "icons": [
                {"src": f"/api/app/icon.png?v={v}", "sizes": "256x256", "type": "image/png"},
                {"src": f"/api/app/icon.ico?v={v}", "sizes": "16x16 32x32 48x48 256x256", "type": "image/x-icon"},
            ],
        },
        media_type="application/manifest+json",
    )


async def api_app_icon_meta_get(request: Request) -> JSONResponse:
    meta = await asyncio.to_thread(get_icon_meta)
    await asyncio.to_thread(sync_running_window_icon, Path(meta["ico_path"]))
    return JSONResponse({"ok": True, **meta})


async def api_app_icon_upload(request: Request) -> JSONResponse:
    form = await request.form()
    uf = form.get("file")
    if uf is None:
        files = form.getlist("files")
        uf = files[0] if files else None
    if uf is None:
        return JSONResponse({"ok": False, "error": "请选择一张图片"}, status_code=400)
    raw_bytes = await uf.read()
    if not raw_bytes:
        return JSONResponse({"ok": False, "error": "图片内容为空"}, status_code=400)
    orig_name = str(getattr(uf, "filename", "app_icon.png") or "app_icon.png")
    try:
        res = await asyncio.to_thread(apply_custom_icon_bytes, raw_bytes, orig_name)
        ico_p = Path(res["ico_path"])
        log.info(
            "已更换自定义软件图标: version=%s | 同步快捷方式=%d个 | 同步任务栏窗口=%d个",
            res["version"],
            len(res.get("shortcuts") or []),
            res.get("windows_updated", 0),
        )

        async def _delayed_reapply() -> None:
            await asyncio.sleep(0.9)
            await asyncio.to_thread(sync_running_window_icon, ico_p)

        asyncio.create_task(_delayed_reapply())
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        log.warning("更换软件图标失败: %s", exc)
        return JSONResponse({"ok": False, "error": f"图标转换失败: {exc}"}, status_code=400)


async def api_app_about_get(request: Request) -> JSONResponse:
    gh = load_github_config()
    agy_st = AGY_BRIDGE.get_public_status()
    return JSONResponse(
        {
            "ok": True,
            "app_name": APP_NAME,
            "app_subtitle": APP_SUBTITLE,
            "version": APP_VERSION,
            "release_date": APP_RELEASE_DATE,
            "studio_root": str(STUDIO_ROOT.resolve()),
            "log_file": str(MAIN_LOG_FILE.resolve()),
            "error_log_file": str(ERROR_LOG_FILE.resolve()),
            "runtime": {
                "python": sys.version.split()[0],
                "os": f"{platform.system()} {platform.release()}",
                "antigravity_ls_alive": agy_st.get("ls_alive", False),
                "deepseek_harness_installed": agy_st.get("dsh_installed", False),
                "deepseek_harness_version": agy_st.get("dsh_version", ""),
            },
            "github": gh,
            "project_intro": PROJECT_INTRO,
            "credits": OPEN_SOURCE_CREDITS,
            "changelog": CHANGELOG_HISTORY,
            "architecture": ARCHITECTURE_MODULES,
        }
    )


async def api_app_about_save(request: Request) -> JSONResponse:
    """GitHub repository URL is permanently fixed to the official repo and cannot be altered."""
    locked_cfg = load_github_config()
    log.warning("拦截修改官方固定 GitHub 仓库接口的请求: repo_url=%s (locked)", locked_cfg["repo_url"])
    return JSONResponse(
        {
            "ok": False,
            "locked": True,
            "error": "官方 GitHub 仓库链接已永久固定，不支持修改。",
            "github": locked_cfg,
        },
        status_code=403,
    )


async def api_app_check_update(request: Request) -> JSONResponse:
    is_auto = (request.query_params.get("auto") or "").strip().lower() in {"1", "true", "yes"}
    res = await asyncio.to_thread(check_github_release_update)
    st = await asyncio.to_thread(load_studio_settings)
    dismissed_ver = str(st.get("dismissed_update_version") or "").lstrip("vV").strip()
    now_ts = time.time()
    if res.get("ok"):
        await asyncio.to_thread(save_studio_settings, {"last_update_check_ts": now_ts})
    latest_ver = str(res.get("latest_version") or "").lstrip("vV").strip()
    has_upd = bool(res.get("has_update"))
    # Automatic checks suppress popup if user already clicked "否" for this exact (or higher) version;
    # as soon as an even newer version (> dismissed_ver) is published on GitHub, should_popup becomes True again!
    is_dismissed = bool(
        has_upd
        and dismissed_ver
        and parse_semver_tuple(latest_ver) <= parse_semver_tuple(dismissed_ver)
    )
    should_popup = bool(has_upd and (not is_auto or not is_dismissed))
    res["dismissed_update_version"] = dismissed_ver
    res["is_dismissed_for_latest"] = is_dismissed
    res["should_popup"] = should_popup
    res["checked_at_ts"] = now_ts
    log.info(
        "执行 GitHub Release 检查更新 (auto=%s): has_update=%s | latest=%s | dismissed=%s | popup=%s",
        is_auto,
        has_upd,
        latest_ver or "-",
        dismissed_ver or "-",
        should_popup,
    )
    return JSONResponse(res)


async def api_app_dismiss_update(request: Request) -> JSONResponse:
    body = await request.json()
    ver = str(body.get("version") or "").lstrip("vV").strip()
    saved = await asyncio.to_thread(save_studio_settings, {"dismissed_update_version": ver})
    log.info("用户暂不更新版本 v%s（在检测到更高版本前不再自动弹窗）", ver or "-")
    return JSONResponse({"ok": True, "dismissed_update_version": saved.get("dismissed_update_version", "")})


async def api_app_system_logs(request: Request) -> JSONResponse:
    limit = max(20, min(500, int(request.query_params.get("limit") or 120)))
    tag = (request.query_params.get("tag") or "").strip()
    level = (request.query_params.get("level") or "").strip()
    entries = query_recent_logs(limit=limit, tag_filter=tag, level_filter=level)
    return JSONResponse(
        {
            "ok": True,
            "count": len(entries),
            "log_file": str(MAIN_LOG_FILE.resolve()),
            "entries": entries,
        }
    )


async def api_app_open_system_logs(request: Request) -> JSONResponse:
    try:
        SYSTEM_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(SYSTEM_LOGS_DIR.resolve()))
        return JSONResponse({"ok": True, "path": str(SYSTEM_LOGS_DIR.resolve())})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_app_settings_get(request: Request) -> JSONResponse:
    st = await asyncio.to_thread(load_studio_settings)
    return JSONResponse({"ok": True, **st})


async def api_app_settings_post(request: Request) -> JSONResponse:
    body = await request.json()
    saved = await asyncio.to_thread(save_studio_settings, body)
    log.info(
        "已更新全局软件设置: auto_save=%s分钟 | close_to_minimize=%s | theme=%s",
        saved["auto_save_minutes"],
        saved["close_to_minimize"],
        saved["theme_mode"],
    )
    return JSONResponse({"ok": True, **saved})


async def api_app_window_action(request: Request) -> JSONResponse:
    body = await request.json()
    act = str(body.get("action") or "minimize").lower()
    if act == "force_close":
        cnt = await asyncio.to_thread(force_close_studio_window)
        log.info("用户通过设置面板执行彻底关闭软件窗口 (hwnd_count=%d)", cnt)
        return JSONResponse({"ok": True, "closed": cnt})
    if act == "restore":
        cnt = await asyncio.to_thread(restore_studio_window_from_tray)
        return JSONResponse({"ok": True, "restored": cnt})
    cnt = await asyncio.to_thread(minimize_studio_window)
    return JSONResponse({"ok": True, "minimized": cnt})


async def api_app_copy_file_clipboard(request: Request) -> JSONResponse:
    """#01: Copy an exported workspace file entity to Windows system clipboard for direct Ctrl+V in QQ."""
    body = await request.json()
    rel_p = str(body.get("rel_path") or "").strip()
    if not rel_p:
        return JSONResponse({"ok": False, "error": "缺少文件路径"}, status_code=400)
    try:
        target = safe_workspace_path(rel_p)
        if not target.is_file():
            return JSONResponse({"ok": False, "error": f"文件不存在：{rel_p}"}, status_code=404)
        ok = await asyncio.to_thread(copy_file_to_windows_clipboard, target)
        if not ok:
            return JSONResponse({"ok": False, "error": "写入系统剪贴板失败"}, status_code=500)
        log.info("已将文件实体复制入系统剪贴板供 QQ 直接粘贴: %s", rel_p)
        return JSONResponse({"ok": True, "file_name": target.name, "rel_path": rel_p})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_app_create_shortcut(request: Request) -> JSONResponse:
    meta = await asyncio.to_thread(get_icon_meta)
    created = await asyncio.to_thread(sync_windows_shortcuts, Path(meta["ico_path"]))
    return JSONResponse({"ok": True, "shortcuts": created})


def _build_full_backup_zip_to_file(out_zip_path: Path) -> int:
    """#21: Stream `workspace/` + `图标库/` + portable `config/` files directly to an on-disk `.zip` archive (< 8 MB RAM)."""
    skip_ws_top = {".mounted_context"}
    skip_dir_names = {".embed_thumbs"}
    portable_cfg_names = {
        "writing_meta.json",
        "group_profiles.json",
        "qq_chat_prefs.json",
        "studio_settings.json",
        "github_config.json",
        "uploads_index.json",
        "app_icon.png",
        "app_icon.ico",
    }
    with zipfile.ZipFile(out_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if WORKSPACE_DIR.is_dir():
            for fp in WORKSPACE_DIR.rglob("*"):
                if not fp.is_file():
                    continue
                rel = fp.relative_to(WORKSPACE_DIR)
                if rel.parts and rel.parts[0] in skip_ws_top:
                    continue
                if any(part in skip_dir_names for part in rel.parts):
                    continue
                zf.write(fp, arcname=f"workspace/{rel.as_posix()}")
        if ICON_LIBRARY_DIR.is_dir():
            for fp in ICON_LIBRARY_DIR.rglob("*"):
                if fp.is_file():
                    rel = fp.relative_to(ICON_LIBRARY_DIR)
                    zf.write(fp, arcname=f"图标库/{rel.as_posix()}")
        if CONFIG_DIR.is_dir():
            for nm in portable_cfg_names:
                cp = CONFIG_DIR / nm
                if cp.is_file():
                    zf.write(cp, arcname=f"config/{nm}")
    gc.collect()
    return out_zip_path.stat().st_size


async def api_app_backup_export(request: Request) -> Response:
    with tempfile.NamedTemporaryFile("wb", suffix=".zip", delete=False) as tf:
        tmp_zip = Path(tf.name)
    try:
        zip_size = await asyncio.to_thread(_build_full_backup_zip_to_file, tmp_zip)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    fname = f"Trpg_is_all_you_need_全量备份_{ts}.zip"
    quoted = urllib.parse.quote(fname)
    log.info("已生成全量工作台备份包(磁盘流式): %s (%.1f KB)", fname, zip_size / 1024)
    return FileResponse(
        str(tmp_zip),
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
            "Cache-Control": "no-cache",
        },
        background=BackgroundTask(lambda p=tmp_zip: p.unlink(missing_ok=True)),
    )


def _restore_backup_zip_bytes(raw_bytes: bytes) -> dict[str, int]:
    allowed_prefixes = ("workspace/", "图标库/", "config/")
    blocked_cfg = {"ls_session_dpapi.json", "ai_settings.json"}
    restored_files = 0
    studio_abs = STUDIO_ROOT.resolve()

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            arc = info.filename.replace("\\", "/").lstrip("/")
            if not any(arc.startswith(p) for p in allowed_prefixes):
                continue
            if ".." in Path(arc).parts:
                continue
            if arc.startswith("config/") and Path(arc).name in blocked_cfg:
                continue
            dst = (STUDIO_ROOT / arc).resolve()
            if not dst.is_relative_to(studio_abs):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(zf.read(info))
            restored_files += 1
    return {"restored_files": restored_files}


async def api_app_backup_restore(request: Request) -> JSONResponse:
    form = await request.form()
    uf = form.get("file")
    if uf is None:
        return JSONResponse({"ok": False, "error": "请选择备份 .zip 文件"}, status_code=400)
    raw = await uf.read()
    if not raw or raw[:4] != b"PK\x03\x04":
        return JSONResponse({"ok": False, "error": "所选文件不是有效的 .zip 备份包"}, status_code=400)
    try:
        out = await asyncio.to_thread(_restore_backup_zip_bytes, raw)
        log.info("已从备份包恢复工作台数据: 共还原 %d 个文件", out["restored_files"])
        return JSONResponse({"ok": True, **out})
    except Exception as exc:
        log.warning("恢复备份包失败: %s", exc)
        return JSONResponse({"ok": False, "error": f"恢复失败：{exc}"}, status_code=400)


ABOUT_ROUTES = [
    Route("/favicon.ico", api_app_icon_ico),
    Route("/manifest.webmanifest", api_app_manifest),
    Route("/api/app/icon.ico", api_app_icon_ico),
    Route("/api/app/icon.png", api_app_icon_png),
    Route("/api/app/icon-meta", api_app_icon_meta_get, methods=["GET"]),
    Route("/api/app/icon", api_app_icon_upload, methods=["POST"]),
    Route("/api/app/sync-window-icon", api_app_sync_window_icon, methods=["POST"]),
    Route("/api/app/settings", api_app_settings_get, methods=["GET"]),
    Route("/api/app/settings", api_app_settings_post, methods=["POST"]),
    Route("/api/app/window-action", api_app_window_action, methods=["POST"]),
    Route("/api/app/copy-file-clipboard", api_app_copy_file_clipboard, methods=["POST"]),
    Route("/api/app/create-shortcut", api_app_create_shortcut, methods=["POST"]),
    Route("/api/app/backup-export", api_app_backup_export, methods=["GET"]),
    Route("/api/app/backup-restore", api_app_backup_restore, methods=["POST"]),
    Route("/api/app/about", api_app_about_get, methods=["GET"]),
    Route("/api/app/about", api_app_about_save, methods=["POST"]),
    Route("/api/app/check-update", api_app_check_update, methods=["GET"]),
    Route("/api/app/dismiss-update", api_app_dismiss_update, methods=["POST"]),
    Route("/api/app/system-logs", api_app_system_logs, methods=["GET"]),
    Route("/api/app/open-system-logs", api_app_open_system_logs, methods=["POST"]),
]
