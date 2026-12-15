"""=============================================================================
`Trpg is all your need` — 主服务入口 (`backend/app_server.py`)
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
from pathlib import Path
import sys
import time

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
from backend.icon_manager import (
    SHORTCUT_NAME,
    ensure_icon_library_seeded,
    get_icon_meta,
    sync_running_window_icon,
    sync_windows_shortcuts,
)  # noqa: E402
from backend.logger_setup import get_block_logger, init_studio_logging  # noqa: E402
from backend.state import STATIC_DIR  # noqa: E402
from backend.version_info import APP_NAME, APP_VERSION  # noqa: E402
from backend.window_guard import init_settings_on_startup  # noqa: E402

init_studio_logging()
core_log = get_block_logger("core")


class StudioDiagnosticsMiddleware(BaseHTTPMiddleware):
    """Log uncaught API exceptions and slow endpoints (>2500ms) to `system_logs/trpg_studio.log`."""

    async def dispatch(self, request: Request, call_next):
        t0 = time.perf_counter()
        path = request.url.path
        try:
            response = await call_next(request)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if path.startswith("/api/") and path != "/api/agy/chat-stream" and elapsed_ms >= 2500:
                core_log.info("慢请求提示: %s %s -> HTTP %d (%.0fms)", request.method, path, response.status_code, elapsed_ms)
            return response
        except Exception as exc:
            core_log.exception("未捕获接口异常: %s %s -> %s", request.method, path, exc)
            return JSONResponse({"ok": False, "error": f"服务器内部异常: {exc}"}, status_code=500)


async def index_page(request: Request) -> Response:
    idx_file = STATIC_DIR / "index.html"
    css_v = int((STATIC_DIR / "styles.css").stat().st_mtime)
    js_v = int((STATIC_DIR / "app.js").stat().st_mtime)
    html_s = (
        idx_file.read_text(encoding="utf-8")
        .replace('href="/static/styles.css"', f'href="/static/styles.css?v={css_v}"')
        .replace('src="/static/app.js"', f'src="/static/app.js?v={js_v}"')
    )
    return HTMLResponse(html_s, headers={"Cache-Control": "no-cache, max-age=0"})


@asynccontextmanager
async def _lifespan(_app: Starlette):
    core_log.info("启动 %s v%s 后台服务", APP_NAME, APP_VERSION)
    sync_task: asyncio.Task[None] | None = None
    try:
        await asyncio.to_thread(init_settings_on_startup)
        await asyncio.to_thread(ensure_icon_library_seeded)
        meta = await asyncio.to_thread(get_icon_meta)
        ico_p = Path(meta["ico_path"])
        if not (STUDIO_ROOT / SHORTCUT_NAME).is_file():
            await asyncio.to_thread(sync_windows_shortcuts, ico_p)
        await asyncio.to_thread(sync_running_window_icon, ico_p)
        sync_task = asyncio.create_task(qq_auto_sync_daemon_loop())
    except Exception as exc:
        core_log.warning("启动初始化子任务略过: %s", exc)
    yield
    if sync_task:
        sync_task.cancel()
    core_log.info("%s 后台服务正常退出", APP_NAME)


routes = [
    Route("/", index_page),
    *ABOUT_ROUTES,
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
    middleware=[Middleware(StudioDiagnosticsMiddleware)],
)


if __name__ == "__main__":
    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 17860
    print("\n========================================================")
    print(f"  {APP_NAME} (v{APP_VERSION}) 已启动！")
    print(f"  本地单窗口访问地址: http://127.0.0.1:{port}")
    print("========================================================\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
