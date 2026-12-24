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


def _get_process_integrity_rid() -> int | None:
    """Return the current Windows process Mandatory Integrity Level RID (e.g. 0x1000=Low, 0x2000=Medium), or None."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        adv.GetTokenInformation.restype = wintypes.BOOL
        adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        ht = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(ht)):
            return None
        try:
            sz = wintypes.DWORD(0)
            adv.GetTokenInformation(ht, 25, None, 0, ctypes.byref(sz))
            if sz.value == 0:
                return None
            buf = ctypes.create_string_buffer(sz.value)
            if not adv.GetTokenInformation(ht, 25, buf, sz, ctypes.byref(sz)):
                return None
            sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p)).contents.value
            if not sid_ptr:
                return None
            sub_cnt = adv.GetSidSubAuthorityCount(ctypes.c_void_p(sid_ptr)).contents.value
            if sub_cnt == 0:
                return None
            rid = adv.GetSidSubAuthority(ctypes.c_void_p(sid_ptr), sub_cnt - 1).contents.value
            return int(rid)
        finally:
            if ht:
                k32.CloseHandle(ht)
    except Exception:
        return None


def _is_low_integrity_process() -> bool:
    rid = _get_process_integrity_rid()
    return rid is not None and rid < 0x2000


def _resolve_window_profile_dir() -> Path:
    """Prefer a pure-ASCII writable profile dir so Chromium `--app` never breaks on Chinese paths or OneDrive folders."""
    local_app_data = (os.environ.get("LOCALAPPDATA") or "").strip()
    public_env = (os.environ.get("PUBLIC") or "").strip()
    user_profile = (os.environ.get("USERPROFILE") or "").strip()

    local_app_cand: Path | None = None
    if local_app_data and _is_pure_ascii(local_app_data):
        local_app_cand = Path(local_app_data) / "TrpgIsAllYouNeed" / "app_profile"

    public_cand: Path | None = None
    if os.name == "nt" and public_env and _is_pure_ascii(public_env) and Path(public_env).is_dir():
        public_cand = Path(public_env) / "TrpgIsAllYouNeed" / "app_profile"

    local_low_cand: Path | None = None
    if os.name == "nt":
        local_low_base: Path | None = None
        if local_app_data:
            cand_base = Path(local_app_data).parent / "LocalLow"
            if cand_base.is_dir():
                local_low_base = cand_base
        if local_low_base is None and user_profile:
            cand_base = Path(user_profile) / "AppData" / "LocalLow"
            if cand_base.is_dir():
                local_low_base = cand_base
        if local_low_base is not None and _is_pure_ascii(str(local_low_base)):
            local_low_cand = local_low_base / "TrpgIsAllYouNeed" / "app_profile"

    ordered_optional = (
        (local_low_cand, local_app_cand, public_cand)
        if _is_low_integrity_process()
        else (local_app_cand, public_cand, local_low_cand)
    )
    candidates: list[Path] = [c for c in ordered_optional if c is not None]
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


def _find_app_browsers() -> list[str]:
    """Discover installed Chromium app-window engines (Chrome first, then Edge) using env vars with zero hardcoded drives."""
    raw_candidates: list[str | None] = []
    env_roots = [
        (os.environ.get("PROGRAMFILES") or "").strip(),
        (os.environ.get("PROGRAMFILES(X86)") or "").strip(),
        (os.environ.get("LOCALAPPDATA") or "").strip(),
    ]
    for root in env_roots:
        if root:
            raw_candidates.append(str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    raw_candidates.append(shutil.which("chrome"))

    for root in env_roots:
        if root:
            raw_candidates.append(str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    raw_candidates.append(shutil.which("msedge"))

    found: list[str] = []
    seen: set[str] = set()
    for c in raw_candidates:
        if not c:
            continue
        p = Path(c)
        try:
            if not p.is_file():
                continue
            norm = os.path.normcase(str(p.resolve()))
        except OSError:
            continue
        if norm in seen:
            continue
        seen.add(norm)
        found.append(str(p))
    return found


def _find_app_browser() -> str | None:
    browsers = _find_app_browsers()
    return browsers[0] if browsers else None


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


def _profile_dir_for_browser(base_profile: Path, browser: str) -> Path:
    """Isolate Edge from Chrome user-data-dir so fallback never hits profile lock or schema conflicts."""
    if Path(browser).name.lower().startswith("msedge"):
        return base_profile.parent / f"{base_profile.name}_edge"
    return base_profile


def _try_launch_browser_window(browser: str, url: str, profile_dir: Path) -> tuple[bool, str]:
    bname = Path(browser).name
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    args = _build_standalone_browser_args(browser, url, profile_dir)
    _log_launcher("info", f"启动独立软件窗口: browser={bname}, profile={profile_dir}")
    try:
        browser_proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        return False, f"拉起 {bname} 独立窗口失败 ({exc})"

    # Monitor initial startup (~7.5s): sync taskbar icon AND detect early crash / silent hang
    for _ in range(25):
        rc = browser_proc.poll()
        if rc is not None:
            # Give Chromium a brief moment in case it handed off to an already-running instance on the same profile
            time.sleep(0.8)
            if _has_visible_studio_window():
                _sync_taskbar_icon_once()
                return True, ""
            return False, f"{bname} 独立窗口启动后异常退出 (exit={rc})"

        cnt = _sync_taskbar_icon_once()
        if cnt > 0 or _has_visible_studio_window():
            # Re-assert straight-alpha Win32 HICON after initial favicon load & watch for early 3s crash
            for delay in (0.8, 1.8):
                time.sleep(delay)
                rc_mid = browser_proc.poll()
                if rc_mid is not None and rc_mid != 0 and not _has_visible_studio_window():
                    return False, f"{bname} 独立窗口在启动后闪退 (exit={rc_mid})"
                _sync_taskbar_icon_once()
            return True, ""
        time.sleep(0.3)

    if _has_visible_studio_window():
        _sync_taskbar_icon_once()
        return True, ""
    rc_end = browser_proc.poll()
    if rc_end is not None:
        return False, f"{bname} 独立窗口未能正常显示 (exit={rc_end})"

    # Clean up silently hanging Chromium process so it doesn't linger without a window
    try:
        browser_proc.terminate()
        try:
            browser_proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            browser_proc.kill()
    except Exception:
        pass
    return False, f"{bname} 独立窗口启动超时未显示"


def open_standalone_window(url: str, *, force_browser: bool = False) -> None:
    if force_browser:
        open_in_default_browser(url)
        return

    if _is_low_integrity_process():
        rid = _get_process_integrity_rid()
        rid_str = f"0x{rid:x}" if rid is not None else "unknown"
        _log_launcher(
            "warning",
            f"检测到当前启动器处于 Windows 低完整性级别 (Low Integrity, RID={rid_str})，"
            "通常因程序目录被沙盒/DSH 标记低完整性导致，Chromium 独立窗口无法在此级别下启动",
        )
        open_in_default_browser(
            url,
            reason="程序所在目录处于 Windows 低完整性限制 (Low Integrity)，独立窗口引擎无法运行；请将工作台移出低完整性目录或恢复目录完整性级别",
        )
        return

    browsers = _find_app_browsers()
    if not browsers:
        open_in_default_browser(url, reason="未检测到本机 Chrome/Edge 独立窗口引擎")
        return

    base_profile = _resolve_window_profile_dir()
    failures: list[str] = []
    for idx, browser in enumerate(browsers):
        profile_dir = _profile_dir_for_browser(base_profile, browser)
        ok, reason = _try_launch_browser_window(browser, url, profile_dir)
        if ok:
            return
        failures.append(reason)
        if idx + 1 < len(browsers):
            _log_launcher(
                "warning",
                f"{reason}，正在自动尝试备用独立窗口引擎 ({Path(browsers[idx + 1]).name})",
            )

    open_in_default_browser(url, reason="；".join(failures))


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


def _get_disk_backend_mtime() -> float:
    backend_dir = STUDIO_DIR / "backend"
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


def _get_running_studio_health(port: int) -> dict | None:
    """Fetch `/api/health` from `127.0.0.1:<port>` and verify it is our TRPG Studio."""
    import json
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/health", method="GET")
        with opener.open(req, timeout=1.5) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("service") == "trpg-is-all-you-need":
                return data
            return None
    except Exception:
        return None


def _is_our_studio_running(port: int) -> bool:
    return _get_running_studio_health(port) is not None


def _request_stale_backend_shutdown(port: int) -> bool:
    """Ask a stale running backend to shut down gracefully so launcher can start fresh updated code."""
    import urllib.request

    token_file = STUDIO_DIR / "config" / ".runtime_token"
    hdrs = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
    try:
        if token_file.is_file():
            tok = token_file.read_text(encoding="utf-8").strip()
            if tok:
                hdrs["X-Studio-Token"] = tok
    except Exception:
        pass
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for ep, payload in (
        (f"http://127.0.0.1:{port}/api/app/shutdown", b"{}"),
        (f"http://127.0.0.1:{port}/api/app/window-action", b'{"action":"close"}'),
    ):
        try:
            req = urllib.request.Request(ep, data=payload, headers=hdrs, method="POST")
            with opener.open(req, timeout=1.5) as resp:
                if resp.status == 200:
                    break
        except Exception:
            continue
    for _ in range(25):
        if not _port_open(port):
            return True
        time.sleep(0.2)
    return not _port_open(port)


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


_LAUNCHER_MUTEX_HANDLE = None


def _acquire_single_instance_mutex() -> bool:
    """Acquire a Windows named mutex so rapid double-clicks never race two launchers."""
    global _LAUNCHER_MUTEX_HANDLE
    if os.name != "nt":
        return True
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_bool
        h = k32.CreateMutexW(None, False, "Local\\TrpgIsAllYouNeed_Launcher_Mutex")
        err = ctypes.get_last_error()
        if err == 183:  # ERROR_ALREADY_EXISTS
            if h:
                k32.CloseHandle(h)
            return False
        _LAUNCHER_MUTEX_HANDLE = h
        return True
    except Exception:
        return True


def main() -> None:
    force_browser = _want_browser_mode(sys.argv[1:])
    _set_console_title("Trpg is all you need (正在启动...)")
    if _is_low_integrity_process():
        _rid = _get_process_integrity_rid()
        _log_launcher(
            "warning",
            f"启动时检测到低完整性进程令牌 (Low Integrity, RID=0x{_rid:x})，将影响独立窗口与部分本地运行环境",
        )

    if not _acquire_single_instance_mutex():
        if _port_open(PORT) and _is_our_studio_running(PORT):
            if not force_browser and _try_restore_existing_tray_window():
                return
            open_standalone_window(URL, force_browser=force_browser)
        return

    if _port_open(PORT):
        health = _get_running_studio_health(PORT)
        if not health:
            _show_error_notice(
                "Trpg is all you need · 端口被占用",
                f"本机端口 {PORT} 已被其他软件占用，无法启动 Trpg is all you need。\n\n请先关闭占用 {PORT} 端口的程序后再重新双击启动。",
            )
            sys.exit(1)
        running_mtime = float(health.get("code_mtime") or 0.0)
        disk_mtime = _get_disk_backend_mtime()
        if disk_mtime > running_mtime + 0.5:
            _safe_print("[工作台] 检测到后端代码已更新，正在平滑重启后台服务以加载最新版本...")
            if _request_stale_backend_shutdown(PORT):
                _log_launcher("info", "已平滑关闭旧后台服务，准备拉起新版本后端")
            else:
                _log_launcher("warning", "旧后台未在宽限期内释放端口，继续复用当前实例")
                open_standalone_window(URL, force_browser=force_browser)
                return
        else:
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
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass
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
