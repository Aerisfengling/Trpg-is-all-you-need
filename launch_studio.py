"""Standalone App-Window Launcher for `Trpg is all you need` (Supports `.exe`, `.bat`, `--browser` mode, and automatic crash fallback)."""

from __future__ import annotations

import ctypes
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

SERVER_SCRIPT = STUDIO_DIR / "backend" / "app_server.py"
PORT = 17860
URL = f"http://127.0.0.1:{PORT}"


def _is_pure_ascii(text: str) -> bool:
    return all(ord(ch) < 128 for ch in text)


def _resolve_window_profile_dir() -> Path:
    """Prefer a pure-ASCII writable profile dir so Chromium `--app` never breaks on Chinese paths or OneDrive folders."""
    candidates: list[Path] = []
    local_app_data = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app_data and _is_pure_ascii(local_app_data):
        candidates.append(Path(local_app_data) / "TrpgIsAllYouNeed" / "app_profile")
    public_root = Path(r"C:\Users\Public")
    if os.name == "nt" and public_root.is_dir():
        candidates.append(public_root / "TrpgIsAllYouNeed" / "app_profile")
    candidates.append(STUDIO_DIR / "config" / "app_window_profile")

    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return cand
        except Exception:
            continue
    return STUDIO_DIR / "config" / "app_window_profile"


WINDOW_PROFILE_DIR = _resolve_window_profile_dir()


def _log_launcher(level: str, msg: str) -> None:
    try:
        from backend.logger_setup import get_block_logger

        lg = get_block_logger("core")
        if level == "warning":
            lg.warning(msg)
        else:
            lg.info(msg)
    except Exception:
        pass


def _is_windowless() -> bool:
    exe_name = Path(sys.executable).name.lower()
    return exe_name == "pythonw.exe" or sys.stdin is None


def _safe_print(msg: str) -> None:
    if not _is_windowless():
        try:
            print(msg)
        except Exception:
            pass


def _set_console_title(title: str) -> None:
    if _is_windowless():
        return
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:
        pass


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def _has_visible_studio_window() -> bool:
    try:
        from backend.window_guard import find_studio_hwnds

        return len(find_studio_hwnds(include_hidden=False)) > 0
    except Exception:
        return False


def _sync_taskbar_icon_once() -> int:
    try:
        from backend.icon_manager import get_icon_meta, sync_running_window_icon

        meta = get_icon_meta()
        return sync_running_window_icon(Path(meta["ico_path"]))
    except Exception:
        return 0


def _build_standalone_browser_args(browser: str, url: str, profile_dir: Path) -> list[str]:
    """Build crash-resistant, proxy-immune Chromium `--app` flags for Windows 10/11 compatibility."""
    return [
        browser,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-proxy-server",
        "--disable-gpu-compositing",
        "--disable-features=RendererCodeIntegrity,msEdgeSidebarV2",
        "--disable-extensions",
        "--disable-sync",
        "--disable-background-mode",
        "--window-size=1560,940",
    ]


def open_in_default_browser(url: str, reason: str = "") -> None:
    if reason:
        _log_launcher("warning", f"回退至系统默认浏览器打开 ({url})：{reason}")
        _safe_print(f"[工作台] {reason}，已自动改用系统默认浏览器打开：{url}")
    else:
        _log_launcher("info", f"默认浏览器模式打开工作台: {url}")
        _safe_print(f"[工作台] 已使用系统默认浏览器打开工作台：{url}")
    webbrowser.open(url)


def open_standalone_window(url: str, *, force_browser: bool = False) -> None:
    if force_browser:
        open_in_default_browser(url)
        return

    browser = _find_app_browser()
    if not browser:
        open_in_default_browser(url, reason="未检测到本机 Chrome/Edge 独立窗口引擎")
        return

    profile_dir = _resolve_window_profile_dir()
    args = _build_standalone_browser_args(browser, url, profile_dir)
    _log_launcher("info", f"启动独立软件窗口: browser={Path(browser).name}, profile={profile_dir}")
    try:
        browser_proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        open_in_default_browser(url, reason=f"拉起独立窗口失败 ({exc})")
        return

    # Monitor initial startup (~5s): sync taskbar icon AND auto-fallback if the Chromium `--app` window crashes early
    synced = False
    for _ in range(18):
        rc = browser_proc.poll()
        if rc is not None:
            # Give Chromium a brief moment in case it handed off to an already-running instance on the same profile
            time.sleep(0.8)
            if not _has_visible_studio_window():
                open_in_default_browser(
                    url,
                    reason=f"独立窗口启动后异常退出 (exit={rc})",
                )
                return
            synced = _sync_taskbar_icon_once() > 0
            break

        cnt = _sync_taskbar_icon_once()
        if cnt > 0:
            synced = True
            # Re-assert straight-alpha Win32 HICON after initial favicon load & watch for early 3s crash
            for delay in (0.8, 1.8):
                time.sleep(delay)
                rc_mid = browser_proc.poll()
                if rc_mid is not None and rc_mid != 0 and not _has_visible_studio_window():
                    open_in_default_browser(
                        url,
                        reason=f"独立窗口在启动后闪退 (exit={rc_mid})",
                    )
                    return
                _sync_taskbar_icon_once()
            break
        time.sleep(0.3)

    if not synced and browser_proc.poll() is not None and not _has_visible_studio_window():
        open_in_default_browser(url, reason="独立窗口未能正常显示")


def _try_restore_existing_tray_window() -> bool:
    import json
    import urllib.request

    try:
        tok_file = STUDIO_DIR / "config" / ".runtime_token"
        tok = tok_file.read_text(encoding="utf-8").strip() if tok_file.is_file() else ""
        hdrs = {"Content-Type": "application/json"}
        if tok:
            hdrs["X-Studio-Token"] = tok
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"{URL}/api/app/window-action",
            data=b'{"action":"restore"}',
            headers=hdrs,
            method="POST",
        )
        raw = opener.open(req, timeout=1.5).read().decode("utf-8")
        res = json.loads(raw)
        return int(res.get("restored") or 0) > 0
    except Exception:
        return False


def _is_our_studio_running(port: int) -> bool:
    """Verify whether the process listening on `127.0.0.1:<port>` is actually our TRPG Studio (`/api/health`)."""
    import json
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/health", method="GET")
        with opener.open(req, timeout=1.5) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and data.get("service") == "trpg-is-all-you-need"
    except Exception:
        return False


def _show_error_notice(title: str, message: str) -> None:
    _safe_print(f"[错误] {message}")
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x00000010)
        except Exception:
            pass


def _resolve_background_python_exe() -> str:
    py_path = Path(sys.executable)
    if os.name == "nt" and py_path.name.lower() == "python.exe":
        pyw = py_path.with_name("pythonw.exe")
        if pyw.is_file():
            return str(pyw)
    return str(py_path)


def _want_browser_mode(argv: list[str]) -> bool:
    env_flag = (os.environ.get("TRPG_OPEN_IN_BROWSER") or "").strip().lower() in {"1", "true", "yes"}
    cli_flag = any(a in {"--browser", "--default-browser", "-b"} for a in argv)
    return env_flag or cli_flag


def main() -> None:
    force_browser = _want_browser_mode(sys.argv[1:])
    _set_console_title("Trpg is all you need (正在启动...)")

    if _port_open(PORT):
        if not _is_our_studio_running(PORT):
            _show_error_notice(
                "Trpg is all you need · 端口被占用",
                f"本机端口 {PORT} 已被其他软件占用，无法启动 Trpg is all you need。\n\n请先关闭占用 {PORT} 端口的程序后再重新双击启动。",
            )
            sys.exit(1)
        if not force_browser and _try_restore_existing_tray_window():
            _safe_print(f"[工作台] 已从系统托盘/最小化状态唤醒主窗口 ({URL})")
            return
        _safe_print(f"[工作台] 检测到后台服务已在运行 ({URL})，正在打开工作台...")
        open_standalone_window(URL, force_browser=force_browser)
        return

    _safe_print("[工作台] 正在启动本地服务 (只读 QQNT 引擎 + 双引擎 AI 助手)...")
    creation_flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | 0x08000000) if os.name == "nt" else 0
    py_exe = _resolve_background_python_exe()
    proc = subprocess.Popen(
        [py_exe, str(SERVER_SCRIPT), str(PORT)],
        cwd=str(STUDIO_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

    ready = False
    for _ in range(60):
        if _port_open(PORT) and _is_our_studio_running(PORT):
            ready = True
            break
        if proc.poll() is not None:
            break
        time.sleep(0.25)

    if not ready:
        _show_error_notice(
            "Trpg is all you need · 启动失败",
            f"本地后台服务未能成功监听端口 {PORT}，请查看 system_logs/error.log 了解详情。",
        )
        sys.exit(1)

    if force_browser:
        _safe_print(f"[工作台] 服务已就绪！正在用系统默认浏览器打开 ({URL})")
    else:
        _safe_print(f"[工作台] 服务已就绪！已为你弹出独立单窗口程序 ({URL})")
    open_standalone_window(URL, force_browser=force_browser)
    # Background server runs detached (`pythonw.exe` + `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`) and auto-exits when the app window closes.
    return


if __name__ == "__main__":
    main()
