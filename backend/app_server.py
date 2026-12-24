"""=============================================================================
`Trpg is all you need` — 主服务入口 (`backend/app_server.py`)
=============================================================================
本入口仅负责：
  1. 初始化分级轮转日志 (`backend/logger_setup.py` -> `system_logs/trpg_studio.log`)
  2. 注册全局异常捕获与慢请求监控中间件
  3. 聚合五大解耦路由模块：
     - 【板块一】`backend/block1_qq_routes.py`      (QQ 群聊只读提取与基础导出)
     - 【板块二】`backend/block2_render_routes.py`  (角色染色预览与双版/动图导出)
     - 【板块三】`backend/block3_writing_routes.py` (多模块写作与多级世界书管理)
     - 【板块四】`backend/block4_ai_routes.py`      (挂载 Log 选择栏与双引擎 AI 对话)
     - 【关于栏】`backend/about_routes.py`          (自定义图标同步、GitHub 预留接口、版本与系统日志)
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import secrets
import sys
import time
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

from starlette.applications import Starlette  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, Response  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402

from backend.about_routes import ABOUT_ROUTES  # noqa: E402
from backend.block1_qq_routes import BLOCK1_ROUTES, qq_auto_sync_daemon_loop  # noqa: E402
from backend.block2_render_routes import BLOCK2_ROUTES  # noqa: E402
from backend.block3_writing_routes import BLOCK3_ROUTES  # noqa: E402
from backend.block4_ai_routes import BLOCK4_ROUTES  # noqa: E402
from backend.extension_manager import EXTENSION_ROUTES  # noqa: E402
try:  # Optional hot-plug Replay Studio backend routes (zero-error when plugin removed)
    from backend.replay_studio import REPLAY_STUDIO_ROUTES  # noqa: E402
except ImportError:
    REPLAY_STUDIO_ROUTES = []
from backend.worker_supervisor import WORKER_SUPERVISOR  # noqa: E402
from backend.icon_manager import (
    SHORTCUT_NAME,
    ensure_icon_library_seeded,
    get_icon_meta,
    sync_running_window_icon,
    sync_windows_shortcuts,
)  # noqa: E402
from backend.logger_setup import get_block_logger, init_studio_logging  # noqa: E402
from backend.state import AGY_BRIDGE, CONFIG_DIR, STATIC_DIR  # noqa: E402
from backend.version_info import APP_NAME, APP_VERSION  # noqa: E402
from backend.window_guard import (  # noqa: E402
    find_studio_hwnds,
    force_close_studio_window,
    has_tray_or_hidden_state,
    init_settings_on_startup,
    is_shutting_down,
    register_shutdown_hook,
)

init_studio_logging()
core_log = get_block_logger("core")

STUDIO_SESSION_TOKEN = secrets.token_urlsafe(24)
RUNTIME_TOKEN_FILE = CONFIG_DIR / ".runtime_token"
_ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}
_MUTATING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
_SAFE_SANDBOX_IMAGE_GET_PATHS = {"/api/local-image", "/api/qq/avatar", "/api/workspace/raw-file"}
_LAST_CLIENT_ACTIVITY_MONOTONIC: float = time.monotonic()


class StudioDiagnosticsMiddleware(BaseHTTPMiddleware):
    """Enforce localhost CSRF/Origin/DNS-rebinding protection and log uncaught API exceptions & slow endpoints."""

    async def dispatch(self, request: Request, call_next):
        global _LAST_CLIENT_ACTIVITY_MONOTONIC
        t0 = time.perf_counter()
        path = request.url.path

        # 1. Anti-DNS-Rebinding Host check
        raw_host = (request.headers.get("host") or "").strip().lower()
        if raw_host:
            host_only = raw_host.split("]")[0] + "]" if raw_host.startswith("[") else raw_host.split(":")[0]
            if host_only not in _ALLOWED_LOCAL_HOSTS:
                return JSONResponse({"ok": False, "error": "禁止非本地 Host 访问"}, status_code=403)

        # 2. Block cross-site browser requests (Fetch Metadata `Sec-Fetch-Site: cross-site`)
        #    Exception: read-only `<img>` loads (`Sec-Fetch-Dest: image`) from our own sandboxed opaque-origin preview iframes,
        #    provided any `Referer` present is still localhost.
        sfs = (request.headers.get("sec-fetch-site") or "").strip().lower()
        sfd = (request.headers.get("sec-fetch-dest") or "").strip().lower()
        if sfs == "cross-site" and path.startswith("/api/"):
            allow_sandbox_img = False
            if request.method.upper() == "GET" and sfd == "image" and path in _SAFE_SANDBOX_IMAGE_GET_PATHS:
                ref = (request.headers.get("referer") or "").strip()
                ref_host = (urllib.parse.urlparse(ref).hostname or "").lower() if ref else ""
                if not ref or ref_host in _ALLOWED_LOCAL_HOSTS:
                    allow_sandbox_img = True
            if not allow_sandbox_img:
                core_log.warning("拦截跨站请求: %s %s (Origin=%s)", request.method, path, request.headers.get("origin"))
                return JSONResponse({"ok": False, "error": "拒绝跨站访问本地工作台接口"}, status_code=403)

        # 3. Require valid Origin (if present) and per-boot `X-Studio-Token` on all mutating `/api/*` calls
        if path.startswith("/api/") and request.method.upper() in _MUTATING_METHODS:
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                orig_host = (urllib.parse.urlparse(origin).hostname or "").lower()
                if orig_host not in _ALLOWED_LOCAL_HOSTS:
                    core_log.warning("拦截非本地 Origin 写请求: %s %s (Origin=%s)", request.method, path, origin)
                    return JSONResponse({"ok": False, "error": "非法请求来源 (Origin)"}, status_code=403)
            client_tok = (request.headers.get("x-studio-token") or "").strip()
            if not client_tok or not secrets.compare_digest(client_tok, STUDIO_SESSION_TOKEN):
                return JSONResponse(
                    {"ok": False, "error": "本地安全令牌已过期或缺失，请按 F5 刷新工作台窗口后重试"},
                    status_code=403,
                )

        if path == "/" or path.startswith(("/api/", "/static/", "/ext-sandbox/")):
            _LAST_CLIENT_ACTIVITY_MONOTONIC = time.monotonic()

        try:
            response = await call_next(request)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            if path.startswith("/static/") and path.lower().endswith((".js", ".css", ".html")):
                response.headers["Cache-Control"] = "no-cache, max-age=0"
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if path.startswith("/api/") and path != "/api/agy/chat-stream" and elapsed_ms >= 2500:
                core_log.info("慢请求提示: %s %s -> HTTP %d (%.0fms)", request.method, path, response.status_code, elapsed_ms)
            return response
        except json.JSONDecodeError:
            return JSONResponse({"ok": False, "error": "请求体 JSON 格式无效"}, status_code=400)
        except Exception as exc:
            core_log.exception("未捕获接口异常: %s %s -> %s", request.method, path, exc)
            return JSONResponse({"ok": False, "error": f"服务器内部异常: {exc}"}, status_code=500)


def _sanitize_lone_surrogates(obj: Any) -> tuple[Any, bool]:
    """Recursively replace lone UTF-16 surrogates (`\\ud800`..`\\udfff`) with `\\ufffd` so UTF-8 I/O never crashes."""
    if isinstance(obj, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in obj):
            return "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in obj), True
        return obj, False
    if isinstance(obj, list):
        changed = False
        out_l = []
        for item in obj:
            v, c = _sanitize_lone_surrogates(item)
            out_l.append(v)
            changed = changed or c
        return out_l, changed
    if isinstance(obj, dict):
        changed = False
        out_d = {}
        for k, v in obj.items():
            nk, ck = _sanitize_lone_surrogates(k)
            nv, cv = _sanitize_lone_surrogates(v)
            out_d[nk] = nv
            changed = changed or ck or cv
        return out_d, changed
    return obj, False


class JsonObjectBodyGuardMiddleware:
    """Pure ASGI middleware validating that non-empty non-multipart mutating API payloads parse to a JSON object (`dict`)."""

    _SKIP_MAIN_CTYPES = ("multipart/form-data", "application/octet-stream")
    _MAX_JSON_BODY_BYTES = 64 * 1024 * 1024
    _BINARY_UPLOAD_PATHS = {
        "/api/icon-library/upload",
        "/api/workspace/backup-restore",
        "/api/uploads",
        "/api/app/extensions/install",
    }

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            method = str(scope.get("method") or "").upper()
            path = str(scope.get("path") or "")
            if method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith("/api/"):
                headers_raw = scope.get("headers") or []
                ctype = ""
                for k, v in headers_raw:
                    if k.lower() == b"content-type":
                        ctype = v.decode("latin-1", errors="ignore").lower()
                        break
                main_ctype = ctype.split(";", 1)[0].strip()
                if main_ctype not in self._SKIP_MAIN_CTYPES and path not in self._BINARY_UPLOAD_PATHS:
                    for hk, hv in headers_raw:
                        if hk.lower() == b"content-length":
                            try:
                                if int(hv.decode("latin-1").strip()) > self._MAX_JSON_BODY_BYTES:
                                    resp = JSONResponse({"ok": False, "error": "请求体超过 64MB 安全上限"}, status_code=413)
                                    await resp(scope, receive, send)
                                    return
                            except ValueError:
                                pass
                            break
                    chunks: list[bytes] = []
                    total_len = 0
                    more_body = True
                    while more_body:
                        msg = await receive()
                        if msg.get("type") == "http.disconnect":
                            return
                        body_part = msg.get("body") or b""
                        if body_part:
                            total_len += len(body_part)
                            if total_len > self._MAX_JSON_BODY_BYTES:
                                resp = JSONResponse({"ok": False, "error": "请求体超过 64MB 安全上限"}, status_code=413)
                                await resp(scope, receive, send)
                                return
                            chunks.append(body_part)
                        more_body = bool(msg.get("more_body", False))
                    full_body = b"".join(chunks)
                    if full_body.strip():
                        try:
                            parsed = json.loads(full_body)
                        except Exception:
                            resp = JSONResponse({"ok": False, "error": "请求体 JSON 格式无效"}, status_code=400)
                            await resp(scope, receive, send)
                            return
                        if not isinstance(parsed, dict):
                            resp = JSONResponse({"ok": False, "error": "请求体必须为 JSON 对象 ({...})"}, status_code=400)
                            await resp(scope, receive, send)
                            return
                        cleaned, changed = _sanitize_lone_surrogates(parsed)
                        if changed:
                            full_body = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")

                    sent_replay = False

                    async def _replay_receive():
                        nonlocal sent_replay
                        if not sent_replay:
                            sent_replay = True
                            return {"type": "http.request", "body": full_body, "more_body": False}
                        return await receive()

                    await self.app(scope, _replay_receive, send)
                    return

        await self.app(scope, receive, send)


_LAST_INDEX_LOG_TS = 0.0


async def index_page(request: Request) -> Response:
    global _LAST_INDEX_LOG_TS
    now_m = time.monotonic()
    if now_m - _LAST_INDEX_LOG_TS >= 30.0:
        _LAST_INDEX_LOG_TS = now_m
        ua = (request.headers.get("user-agent") or "unknown")[:120]
        core_log.info("前端主界面已命中加载 (UA=%s)", ua)
    idx_file = STATIC_DIR / "index.html"
    css_mtime = int((STATIC_DIR / "styles.css").stat().st_mtime)
    js_mtime = max((int(p.stat().st_mtime) for p in STATIC_DIR.rglob("*.js")), default=0)
    css_v = f"{APP_VERSION}-{css_mtime}"
    js_v = f"{APP_VERSION}-{js_mtime}"
    html_s = idx_file.read_text(encoding="utf-8").replace(
        '<meta charset="UTF-8" />',
        f'<meta charset="UTF-8" />\n  <meta name="studio-token" content="{STUDIO_SESSION_TOKEN}" />\n  <meta name="studio-asset-ver" content="{js_v}" />',
        1,
    )
    html_s = re.sub(r'href="/static/styles\.css(?:\?[^"]*)?"', f'href="/static/styles.css?v={css_v}"', html_s, count=1)
    html_s = re.sub(r'src="/static/app\.js(?:\?[^"]*)?"', f'src="/static/app.js?v={js_v}"', html_s, count=1)
    return HTMLResponse(html_s, headers={"Cache-Control": "no-cache, max-age=0"})


async def _app_window_watchdog_loop() -> None:
    """Auto-reap detached `pythonw.exe` backend ~2.5s after all standalone `--app` windows close (unless hidden to tray)."""
    saw_app_window = False
    missing_ticks = 0
    while True:
        await asyncio.sleep(1.25)
        if is_shutting_down():
            break
        try:
            hwnds = await asyncio.to_thread(find_studio_hwnds, True)
            if hwnds:
                saw_app_window = True
                missing_ticks = 0
            elif (time.monotonic() - _LAST_CLIENT_ACTIVITY_MONOTONIC) < 48.0:
                # Fallback regular browser tab is actively polling `/api/qq/auto-sync` (every 20s) or interacting;
                # never reap the backend while an active browser client is connected!
                missing_ticks = 0
            elif saw_app_window and not has_tray_or_hidden_state():
                missing_ticks += 1
                if missing_ticks >= 2:
                    core_log.info("检测到独立主窗口已关闭且无活跃浏览器会话，后台服务进程自动退出释放端口")
                    await asyncio.to_thread(force_close_studio_window, True, 0.1)
                    break
        except asyncio.CancelledError:
            break
        except Exception:
            pass


@asynccontextmanager
async def _lifespan(_app: Starlette):
    core_log.info("启动 %s v%s 后台服务", APP_NAME, APP_VERSION)
    sync_task: asyncio.Task[None] | None = None
    watchdog_task: asyncio.Task[None] | None = None
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        RUNTIME_TOKEN_FILE.write_text(STUDIO_SESSION_TOKEN, encoding="utf-8")
        register_shutdown_hook(AGY_BRIDGE.close_sync)
        register_shutdown_hook(WORKER_SUPERVISOR.shutdown_sync)
        await asyncio.to_thread(init_settings_on_startup)
        await asyncio.to_thread(ensure_icon_library_seeded)
        meta = await asyncio.to_thread(get_icon_meta)
        ico_p = Path(meta["ico_path"])
        if not (STUDIO_ROOT / SHORTCUT_NAME).is_file():
            await asyncio.to_thread(sync_windows_shortcuts, ico_p)
        await asyncio.to_thread(sync_running_window_icon, ico_p)
        sync_task = asyncio.create_task(qq_auto_sync_daemon_loop())
        watchdog_task = asyncio.create_task(_app_window_watchdog_loop())
    except Exception as exc:
        core_log.warning("启动初始化子任务略过: %s", exc)
    yield
    if watchdog_task:
        watchdog_task.cancel()
    if sync_task:
        sync_task.cancel()
    await asyncio.to_thread(WORKER_SUPERVISOR.shutdown_sync)
    await asyncio.to_thread(AGY_BRIDGE.close_sync)
    RUNTIME_TOKEN_FILE.unlink(missing_ok=True)
    core_log.info("%s 后台服务正常退出", APP_NAME)


def _compute_backend_code_mtime() -> float:
    backend_dir = STUDIO_ROOT / "backend"
    latest = 0.0
    if backend_dir.is_dir():
        for fp in backend_dir.rglob("*.py"):
            try:
                mt = fp.stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                pass
    return round(latest, 3)


_BACKEND_BOOT_MTIME: float = _compute_backend_code_mtime()


async def api_health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "service": "trpg-is-all-you-need",
            "version": APP_VERSION,
            "code_mtime": _BACKEND_BOOT_MTIME,
        }
    )


async def api_app_shutdown(_request: Request) -> JSONResponse:
    """Gracefully shut down running backend (token-guarded by StudioDiagnosticsMiddleware) so launcher can reload updated code."""
    core_log.info("收到启动器平滑重启指令，准备退出旧后台进程")
    await asyncio.to_thread(force_close_studio_window, True, 0.15)
    return JSONResponse({"ok": True})


routes = [
    Route("/", index_page),
    Route("/api/health", api_health, methods=["GET"]),
    Route("/api/app/shutdown", api_app_shutdown, methods=["POST"]),
    *ABOUT_ROUTES,
    *EXTENSION_ROUTES,
    *REPLAY_STUDIO_ROUTES,
    *BLOCK1_ROUTES,
    *BLOCK2_ROUTES,
    *BLOCK3_ROUTES,
    *BLOCK4_ROUTES,
    Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
]

app = Starlette(
    debug=False,
    routes=routes,
    lifespan=_lifespan,
    middleware=[
        Middleware(StudioDiagnosticsMiddleware),
        Middleware(JsonObjectBodyGuardMiddleware),
    ],
)


if __name__ == "__main__":
    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 17860
    print("\n========================================================")
    print(f"  {APP_NAME} (v{APP_VERSION}) 已启动！")
    print(f"  本地单窗口访问地址: http://127.0.0.1:{port}")
    print("========================================================\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
