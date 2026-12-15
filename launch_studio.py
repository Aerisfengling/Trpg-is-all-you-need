"""Standalone App-Window Launcher for `Trpg is all you need` (Supports both `.bat` and windowless `.lnk` shortcut launch)."""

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
WINDOW_PROFILE_DIR = STUDIO_DIR / "config" / "app_window_profile"
PORT = 17860
URL = f"http://127.0.0.1:{PORT}"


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


def _sync_taskbar_icon_with_retry() -> None:
    try:
        from backend.icon_manager import get_icon_meta, sync_running_window_icon

        meta = get_icon_meta()
        ico_p = Path(meta["ico_path"])
        for _ in range(18):
            cnt = sync_running_window_icon(ico_p)
            if cnt > 0:
                # Re-assert after Chrome finishes initial favicon load so straight-alpha Win32 HICON always wins
                for delay in (0.8, 1.8):
                    time.sleep(delay)
                    sync_running_window_icon(ico_p)
                break
            time.sleep(0.3)
    except Exception:
        pass


def open_standalone_window(url: str) -> None:
    browser = _find_app_browser()
    if browser:
        WINDOW_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                browser,
                f"--app={url}",
                f"--user-data-dir={WINDOW_PROFILE_DIR}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1560,940",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _sync_taskbar_icon_with_retry()
    else:
        webbrowser.open(url)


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


def main() -> None:
    _set_console_title("Trpg is all you need (后台服务运行中)")

    if _port_open(PORT):
        if _try_restore_existing_tray_window():
            _safe_print(f"[工作台] 已从系统托盘/最小化状态唤醒主窗口 ({URL})")
            return
        _safe_print(f"[工作台] 检测到后台服务已在运行 ({URL})，正在弹出独立软件窗口...")
        open_standalone_window(URL)
        return

    _safe_print("[工作台] 正在启动本地服务 (只读 QQNT 引擎 + 双引擎 AI 助手)...")
    creation_flags = 0x08000000 if (_is_windowless() and os.name == "nt") else 0
    py_exe = sys.executable
    proc = subprocess.Popen(
        [py_exe, str(SERVER_SCRIPT), str(PORT)],
        cwd=str(STUDIO_DIR),
        stdout=subprocess.DEVNULL if _is_windowless() else None,
        stderr=subprocess.DEVNULL if _is_windowless() else None,
        creationflags=creation_flags,
    )

    ready = False
    for _ in range(60):
        if _port_open(PORT):
            ready = True
            break
        if proc.poll() is not None:
            break
        time.sleep(0.25)

    if not ready:
        _safe_print("\n[错误] 本地后台服务未能成功监听端口。")
        if not _is_windowless():
            input("按回车键退出...")
        sys.exit(1)

    _safe_print(f"[工作台] 服务已就绪！已为你弹出独立单窗口程序 ({URL})")
    open_standalone_window(URL)

    if _is_windowless():
        # In windowless .lnk shortcut mode, let the background server keep running cleanly without tying up a launcher process
        return

    _safe_print("[提示] 请将本黑色后台小窗最小化即可（关闭本黑框将退出工作台后台）。")
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()


if __name__ == "__main__":
    main()
