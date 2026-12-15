"""Global Studio Settings, Win32 Dark Titlebar (DWM), System Tray (`Shell_NotifyIconW`), Clipboard File Copy & Close-Guard (`window_guard.py`).

覆盖痛点：
  - `#01`: 原生 Windows 剪贴板文件实体复制（`copy_file_to_windows_clipboard`，切回 QQNT 直接 `Ctrl+V` 发送文件）
  - `#08`: 黑夜模式联动 Windows 10/11 原生沉浸式暗色系统标题栏（`DwmSetWindowAttribute` `DWMWA_USE_IMMERSIVE_DARK_MODE=20`）
  - `#14`: 点击关闭按钮可选缩进右下角 Windows 系统托盘（`Shell_NotifyIconW`），支持双击唤醒、右键菜单与定时同步托盘气泡提示
  - `#24`: 全局正文字号缩放档位（`small` / `normal` / `large` / `xlarge`）
  - `#30`: 自定义跑团角色状态名片属性词与骰点高亮关键词（通吃海豹、溯洄、赵骰、塔骰、匕首之心希望/恐惧、FU 等任意私骰）
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = STUDIO_ROOT / "config"
SETTINGS_FILE = CONFIG_DIR / "studio_settings.json"

VALID_AUTO_SAVE = {0, 1, 2, 5, 10}
VALID_THEMES = {"light", "dark", "warm"}
VALID_FONT_SCALES = {"compact", "small", "normal", "large", "xlarge"}

DEFAULT_STAT_KEYWORDS = "HP, MP, SAN, IP, FP, PD, MD, AC, DC, 生命, 魔力, 理智, 护甲, 信用点, 希望, 恐惧, 压力, 金币, 经验, 物防, 魔防"
DEFAULT_DICE_KEYWORDS = "掷出了, 检定, 大成功, 大失败, 极难成功, 困难成功, 成功, 失败, 暗骰, 先攻, 伤害, 豁免, 理智检定"

_CLOSE_TO_MINIMIZE_ENABLED = False
_MINIMIZE_TO_TRAY_ENABLED = False
_HOOK_THREAD_STARTED = False
_TRAY_THREAD_STARTED = False
_TRAY_ICON_ACTIVE = False
_TRAY_HWND: int = 0
_HIDDEN_STUDIO_HWNDS: set[int] = set()
_CACHED_STUDIO_HWNDS: set[int] = set()
_HOOK_REF_THREAD_STARTED = False
_SHUTTING_DOWN = False
_HOOK_LOCK = threading.Lock()

_BROWSER_SUFFIX_TOKENS = (
    "- google chrome",
    "- microsoft",
    "edge",
    "- mozilla firefox",
    "- brave",
    "- opera",
    "- vivaldi",
    "github",
    "antigravity",
)


def is_studio_window_title(title: str) -> bool:
    """Strictly match ONLY our standalone `--app` Studio window, NEVER regular browser tabs (e.g. GitHub repo pages)."""
    t = (title or "").strip()
    if not t:
        return False
    low = t.lower().replace("\u200b", "")
    if any(tok in low for tok in _BROWSER_SUFFIX_TOKENS):
        return False
    if "/" in low:
        return False
    if low in ("trpg is all you need", "trpg is all your need"):
        return True
    if low.startswith((
        "trpg is all you need ",
        "trpg is all you need—",
        "trpg is all you need -",
        "trpg is all your need ",
        "trpg is all your need—",
        "trpg is all your need -",
    )):
        return True
    if "艾尔伊斯 · 跑团创作工作台" in t or "艾尔伊斯 · KP全能跑团工作台" in t:
        return True
    return False


def load_studio_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "auto_save_minutes": 2,
        "close_to_minimize": False,
        "minimize_to_tray": False,
        "theme_mode": "light",
        "font_scale": "normal",
        "stat_keywords": DEFAULT_STAT_KEYWORDS,
        "dice_keywords": DEFAULT_DICE_KEYWORDS,
        "custom_qq_db_dir": "",
        "dismissed_welcome": False,
        "dismissed_update_version": "",
        "last_update_check_ts": 0.0,
    }
    if SETTINGS_FILE.is_file():
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                asm = int(raw.get("auto_save_minutes", 2))
                defaults["auto_save_minutes"] = asm if asm in VALID_AUTO_SAVE else 2
                defaults["close_to_minimize"] = bool(raw.get("close_to_minimize", False))
                defaults["minimize_to_tray"] = bool(raw.get("minimize_to_tray", False))
                tm = str(raw.get("theme_mode") or "light").lower()
                defaults["theme_mode"] = tm if tm in VALID_THEMES else "light"
                fs = str(raw.get("font_scale") or "normal").lower()
                defaults["font_scale"] = fs if fs in VALID_FONT_SCALES else "normal"
                sk = str(raw.get("stat_keywords") or "").strip()
                if sk:
                    defaults["stat_keywords"] = sk
                dk = str(raw.get("dice_keywords") or "").strip()
                if dk:
                    defaults["dice_keywords"] = dk
                defaults["custom_qq_db_dir"] = str(raw.get("custom_qq_db_dir") or "").strip()
                defaults["dismissed_welcome"] = bool(raw.get("dismissed_welcome", False))
                defaults["dismissed_update_version"] = str(raw.get("dismissed_update_version") or "").lstrip("vV").strip()
                try:
                    defaults["last_update_check_ts"] = float(raw.get("last_update_check_ts") or 0.0)
                except Exception:
                    defaults["last_update_check_ts"] = 0.0
        except Exception:
            pass
    return defaults


def build_stat_tokens_list(settings: dict[str, Any] | None = None) -> list[str]:
    st = settings or load_studio_settings()
    raw = str(st.get("stat_keywords") or DEFAULT_STAT_KEYWORDS)
    toks = [re.sub(r"[^\w\u4e00-\u9fff]+", "", x).strip() for x in re.split(r"[,，|/\s]+", raw)]
    clean = [t for t in toks if t]
    return clean or ["HP", "MP", "SAN", "PD", "MD", "生命", "魔力"]


def build_dice_regex(settings: dict[str, Any] | None = None) -> re.Pattern[str]:
    st = settings or load_studio_settings()
    raw = str(st.get("dice_keywords") or DEFAULT_DICE_KEYWORDS)
    toks = [re.escape(x.strip()) for x in re.split(r"[,，|/]+", raw) if x.strip()]
    joined = "|".join(toks) if toks else "掷出了|检定|大成功|大失败"
    return re.compile(rf"(?:^[.。]r|(?:{joined}))", re.IGNORECASE)


def save_studio_settings(updates: dict[str, Any]) -> dict[str, Any]:
    cur = load_studio_settings()
    if "auto_save_minutes" in updates and updates["auto_save_minutes"] is not None:
        try:
            asm = int(updates["auto_save_minutes"])
            if asm in VALID_AUTO_SAVE:
                cur["auto_save_minutes"] = asm
        except Exception:
            pass
    if "close_to_minimize" in updates and updates["close_to_minimize"] is not None:
        cur["close_to_minimize"] = bool(updates["close_to_minimize"])
    if "minimize_to_tray" in updates and updates["minimize_to_tray"] is not None:
        cur["minimize_to_tray"] = bool(updates["minimize_to_tray"])
    if "theme_mode" in updates and updates["theme_mode"] is not None:
        tm = str(updates["theme_mode"]).lower().strip()
        if tm in VALID_THEMES:
            cur["theme_mode"] = tm
    if "font_scale" in updates and updates["font_scale"] is not None:
        fs = str(updates["font_scale"]).lower().strip()
        if fs in VALID_FONT_SCALES:
            cur["font_scale"] = fs
    if "stat_keywords" in updates and updates["stat_keywords"] is not None:
        val = str(updates["stat_keywords"]).strip()
        cur["stat_keywords"] = DEFAULT_STAT_KEYWORDS if val == "__RESET__" or not val else val
    if "dice_keywords" in updates and updates["dice_keywords"] is not None:
        val = str(updates["dice_keywords"]).strip()
        cur["dice_keywords"] = DEFAULT_DICE_KEYWORDS if val == "__RESET__" or not val else val
    if "custom_qq_db_dir" in updates and updates["custom_qq_db_dir"] is not None:
        cur["custom_qq_db_dir"] = str(updates["custom_qq_db_dir"]).strip()
    if "dismissed_welcome" in updates and updates["dismissed_welcome"] is not None:
        cur["dismissed_welcome"] = bool(updates["dismissed_welcome"])
    if "dismissed_update_version" in updates and updates["dismissed_update_version"] is not None:
        cur["dismissed_update_version"] = str(updates["dismissed_update_version"]).lstrip("vV").strip()
    if "last_update_check_ts" in updates and updates["last_update_check_ts"] is not None:
        try:
            cur["last_update_check_ts"] = float(updates["last_update_check_ts"])
        except Exception:
            pass

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp_p = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_p, SETTINGS_FILE)

    apply_window_dark_titlebar(cur["theme_mode"] == "dark")
    apply_close_and_tray_guards(cur["close_to_minimize"], cur["minimize_to_tray"])
    return cur


def find_studio_hwnds(include_hidden: bool = False) -> list[int]:
    if os.name != "nt":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    if include_hidden:
        # Prune any stale HWNDs that were already destroyed
        alive_hidden = {h for h in list(_HIDDEN_STUDIO_HWNDS) if user32.IsWindow(wintypes.HWND(h))}
        _HIDDEN_STUDIO_HWNDS.intersection_update(alive_hidden)
        found: list[int] = list(alive_hidden)
    else:
        found = []

    def _cb(hwnd: int, _lp: int) -> bool:
        if not include_hidden and not user32.IsWindowVisible(hwnd):
            return True
        ln = user32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, buf, ln + 1)
        title = buf.value
        if is_studio_window_title(title):
            cbuf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cbuf, 64)
            if cbuf.value == "Chrome_WidgetWin_1" and int(hwnd) not in found:
                found.append(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found


def apply_window_dark_titlebar(dark: bool) -> int:
    """#08: Sync Windows 10/11 native window caption bar dark/light color via `DwmSetWindowAttribute`."""
    if os.name != "nt":
        return 0
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        val = ctypes.c_int(1 if dark else 0)
        cnt = 0
        for hwnd in find_studio_hwnds(include_hidden=True):
            # Attribute 20 (Win10 20H1+ & Win11) and fallback 19 (older Win10)
            res = dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(val), ctypes.sizeof(val))
            if res != 0:
                dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), 19, ctypes.byref(val), ctypes.sizeof(val))
            # Force subtle non-client frame repaint
            user32.SetWindowPos(wintypes.HWND(hwnd), 0, 0, 0, 0, 0, 0x0027)  # SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER|SWP_FRAMECHANGED
            cnt += 1
        return cnt
    except Exception:
        return 0


def restore_studio_window_from_tray() -> int:
    if os.name != "nt":
        return 0
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    SW_SHOW = 5
    SW_RESTORE = 9
    cnt = 0
    targets = find_studio_hwnds(include_hidden=True)
    for hwnd in targets:
        user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOW)
        user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        _HIDDEN_STUDIO_HWNDS.discard(hwnd)
        cnt += 1
    return cnt


def minimize_studio_window() -> int:
    if os.name != "nt":
        return 0
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    SW_HIDE = 0
    SW_MINIMIZE = 6
    cnt = 0
    for hwnd in find_studio_hwnds(include_hidden=False):
        if _MINIMIZE_TO_TRAY_ENABLED:
            _HIDDEN_STUDIO_HWNDS.add(hwnd)
            user32.ShowWindowAsync(wintypes.HWND(hwnd), SW_HIDE)
        else:
            user32.ShowWindowAsync(wintypes.HWND(hwnd), SW_MINIMIZE)
        cnt += 1
    return cnt


def remove_tray_icon() -> bool:
    """Remove system tray icon cleanly via `NIM_DELETE` so no ghost icon lingers after exit."""
    global _TRAY_ICON_ACTIVE
    if os.name != "nt" or not _TRAY_HWND:
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = wintypes.HWND(_TRAY_HWND)
        nid.uID = 1001
        ok = bool(shell32.Shell_NotifyIconW(0x0002, ctypes.byref(nid)))  # NIM_DELETE
        _TRAY_ICON_ACTIVE = False
        return ok
    except Exception:
        return False


def force_close_studio_window(terminate_backend: bool = True, exit_delay_sec: float = 0.35) -> int:
    """Close all Studio `--app` windows, remove tray icon, and terminate the background Uvicorn process cleanly."""
    global _CLOSE_TO_MINIMIZE_ENABLED, _MINIMIZE_TO_TRAY_ENABLED, _SHUTTING_DOWN
    if os.name != "nt":
        if terminate_backend:
            threading.Thread(target=lambda: (time.sleep(exit_delay_sec), os._exit(0)), daemon=True).start()
        return 0
    _CLOSE_TO_MINIMIZE_ENABLED = False
    if terminate_backend:
        _MINIMIZE_TO_TRAY_ENABLED = False
        _SHUTTING_DOWN = True
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WM_CLOSE = 0x0010
    cnt = 0
    for hwnd in find_studio_hwnds(include_hidden=True):
        user32.ShowWindow(wintypes.HWND(hwnd), 5)
        user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
        _HIDDEN_STUDIO_HWNDS.discard(hwnd)
        cnt += 1
    if terminate_backend:
        remove_tray_icon()
        tok_f = CONFIG_DIR / ".runtime_token"
        tok_f.unlink(missing_ok=True)

        def _terminate_proc() -> None:
            time.sleep(max(0.05, exit_delay_sec))
            remove_tray_icon()
            os._exit(0)

        threading.Thread(target=_terminate_proc, name="studio_shutdown", daemon=True).start()
    return cnt


def is_shutting_down() -> bool:
    return _SHUTTING_DOWN


def has_tray_or_hidden_state() -> bool:
    return bool(_MINIMIZE_TO_TRAY_ENABLED and _HIDDEN_STUDIO_HWNDS)


# ---------------- #01: Copy Exported File Entity to Windows System Clipboard (`CF_HDROP`) ----------------
def copy_file_to_windows_clipboard(file_path: Path) -> bool:
    """将导出的本地文件实体放入 Windows 剪贴板，用户切回 QQ 聊天框直接按 Ctrl+V 即可作为群文件发送！"""
    if os.name != "nt" or not file_path.is_file():
        return False
    abs_s = str(file_path.resolve()).replace("'", "''")
    ps_cmd = f"Set-Clipboard -LiteralPath '{abs_s}'"
    encoded = base64.b64encode(ps_cmd.encode("utf-16le")).decode("ascii")
    try:
        res = subprocess.run(
            ["powershell.exe", "-STA", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=6,
            creationflags=0x08000000,
        )
        return res.returncode == 0
    except Exception:
        return False


# ---------------- #14: Pure Win32 System Tray Icon (`Shell_NotifyIconW`) ----------------
class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


def show_tray_balloon(title: str, message: str) -> bool:
    """后台定时同步完成或最小化至托盘时发送安静的右下角气泡轻提示。"""
    if os.name != "nt" or not _TRAY_HWND or not _MINIMIZE_TO_TRAY_ENABLED:
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = wintypes.HWND(_TRAY_HWND)
        nid.uID = 1001
        nid.uFlags = 0x0010  # NIF_INFO
        nid.szInfoTitle = (title or "Trpg is all you need")[:60]
        nid.szInfo = (message or "")[:240]
        nid.dwInfoFlags = 0x0001 | 0x0020  # NIIF_INFO | NIIF_NOSOUND (quiet!)
        return bool(shell32.Shell_NotifyIconW(0x0001, ctypes.byref(nid)))  # NIM_MODIFY
    except Exception:
        return False


def _run_win32_tray_loop() -> None:
    global _TRAY_HWND
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WM_TRAY = 0x0400 + 55
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_COMMAND = 0x0111

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    @WNDPROC
    def _tray_wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAY:
            ev = lparam & 0xFFFF
            if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                restore_studio_window_from_tray()
                return 0
            if ev == WM_RBUTTONUP:
                hmenu = user32.CreatePopupMenu()
                user32.AppendMenuW(hmenu, 0x0000, 2001, "打开 Trpg is all you need 主窗口")
                user32.AppendMenuW(hmenu, 0x0800, 0, None)
                user32.AppendMenuW(hmenu, 0x0000, 2002, "彻底退出软件窗口")
                pt = POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                cmd = user32.TrackPopupMenu(hmenu, 0x0100 | 0x0002, pt.x, pt.y, 0, hwnd, None)  # TPM_RETURNCMD | TPM_RIGHTBUTTON
                user32.DestroyMenu(hmenu)
                if cmd == 2001:
                    restore_studio_window_from_tray()
                elif cmd == 2002:
                    force_close_studio_window()
                return 0
        elif msg == WM_COMMAND:
            cid = wparam & 0xFFFF
            if cid == 2001:
                restore_studio_window_from_tray()
            elif cid == 2002:
                force_close_studio_window()
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = "TrpgIsAllYouNeedTrayHost"
    wc = WNDCLASSW()
    wc.lpfnWndProc = _tray_wnd_proc
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0, None, None, hinst, None)
    if not hwnd:
        return
    _TRAY_HWND = int(hwnd)

    ico_file = CONFIG_DIR / "app_icon.ico"
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    hicon = user32.LoadImageW(None, str(ico_file.resolve()), 1, 16, 16, 0x0010) if ico_file.is_file() else user32.LoadIconW(None, 32512)

    nid = _NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1001
    nid.uFlags = 0x0001 | 0x0002 | 0x0004  # NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAY
    nid.hIcon = hicon
    nid.szTip = "Trpg is all you need · 跑团工作台（点击打开窗口）"
    global _TRAY_ICON_ACTIVE
    shell32.Shell_NotifyIconW(0x0000, ctypes.byref(nid))  # NIM_ADD
    _TRAY_ICON_ACTIVE = True

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def _run_win32_mouse_close_guard_loop() -> None:
    """Dedicated Win32 message loop that intercepts ONLY clicks on `HTCLOSE` (20) of `Trpg is all you need`."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WH_MOUSE_LL = 14
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_NCHITTEST = 0x0084
    HTCLOSE = 20
    GA_ROOT = 2
    SW_HIDE = 0
    SW_MINIMIZE = 6
    SMTO_ABORTIFHUNG = 0x0002

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HANDLE
    user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.WindowFromPoint.argtypes = [POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    swallow_next_up = False

    @HOOKPROC
    def _low_level_mouse_proc(nCode: int, wParam: int, lParam: int) -> int:
        nonlocal swallow_next_up
        if nCode >= 0 and _CLOSE_TO_MINIMIZE_ENABLED and _CACHED_STUDIO_HWNDS:
            if wParam == WM_LBUTTONUP and swallow_next_up:
                swallow_next_up = False
                return 1
            if wParam == WM_LBUTTONDOWN:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                px, py = info.pt.x, info.pt.y
                h_hit = user32.WindowFromPoint(info.pt)
                if h_hit:
                    h_root = user32.GetAncestor(h_hit, GA_ROOT)
                    root_int = int(ctypes.cast(h_root, ctypes.c_void_p).value or 0)
                    if root_int and root_int in _CACHED_STUDIO_HWNDS:
                        rc = RECT()
                        if user32.GetWindowRect(h_root, ctypes.byref(rc)):
                            if (rc.right - 110) <= px <= (rc.right + 4) and (rc.top - 4) <= py <= (rc.top + 64):
                                lp_pos = ((py & 0xFFFF) << 16) | (px & 0xFFFF)
                                hit_res = wintypes.DWORD(0)
                                ok = user32.SendMessageTimeoutW(
                                    h_root,
                                    WM_NCHITTEST,
                                    0,
                                    lp_pos,
                                    SMTO_ABORTIFHUNG,
                                    35,
                                    ctypes.byref(hit_res),
                                )
                                if ok and hit_res.value == HTCLOSE:
                                    swallow_next_up = True
                                    if _MINIMIZE_TO_TRAY_ENABLED:
                                        _HIDDEN_STUDIO_HWNDS.add(root_int)
                                        user32.ShowWindowAsync(h_root, SW_HIDE)
                                        show_tray_balloon("Trpg is all you need", "窗口已收起至右下角系统托盘，点击托盘图标即可恢复。")
                                    else:
                                        user32.ShowWindowAsync(h_root, SW_MINIMIZE)
                                    return 1
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    hmod = kernel32.GetModuleHandleW(None)
    hhook = user32.SetWindowsHookExW(WH_MOUSE_LL, _low_level_mouse_proc, hmod, 0)
    if not hhook:
        return

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def _refresh_cached_hwnds_loop() -> None:
    """Refresh `_CACHED_STUDIO_HWNDS` out-of-band every 1.5s so `WH_MOUSE_LL` NEVER calls `EnumWindows` on mouse clicks."""
    global _CACHED_STUDIO_HWNDS
    while not _SHUTTING_DOWN:
        if _CLOSE_TO_MINIMIZE_ENABLED:
            try:
                _CACHED_STUDIO_HWNDS = set(find_studio_hwnds(include_hidden=False))
            except Exception:
                pass
        else:
            _CACHED_STUDIO_HWNDS = set()
        time.sleep(1.5)


def apply_close_and_tray_guards(close_to_min: bool, min_to_tray: bool) -> None:
    global _CLOSE_TO_MINIMIZE_ENABLED, _MINIMIZE_TO_TRAY_ENABLED, _HOOK_THREAD_STARTED, _TRAY_THREAD_STARTED, _HOOK_REF_THREAD_STARTED, _CACHED_STUDIO_HWNDS
    _CLOSE_TO_MINIMIZE_ENABLED = bool(close_to_min)
    _MINIMIZE_TO_TRAY_ENABLED = bool(min_to_tray)
    if os.name != "nt":
        return
    with _HOOK_LOCK:
        if _CLOSE_TO_MINIMIZE_ENABLED:
            try:
                _CACHED_STUDIO_HWNDS = set(find_studio_hwnds(include_hidden=False))
            except Exception:
                pass
            if not _HOOK_REF_THREAD_STARTED:
                _HOOK_REF_THREAD_STARTED = True
                threading.Thread(target=_refresh_cached_hwnds_loop, name="studio_hwnd_cache", daemon=True).start()
            if not _HOOK_THREAD_STARTED:
                _HOOK_THREAD_STARTED = True
                threading.Thread(target=_run_win32_mouse_close_guard_loop, name="studio_close_guard", daemon=True).start()
        else:
            _CACHED_STUDIO_HWNDS = set()
        if _MINIMIZE_TO_TRAY_ENABLED and not _TRAY_THREAD_STARTED:
            _TRAY_THREAD_STARTED = True
            threading.Thread(target=_run_win32_tray_loop, name="studio_tray_host", daemon=True).start()


def init_settings_on_startup() -> dict[str, Any]:
    st = load_studio_settings()
    apply_window_dark_titlebar(st["theme_mode"] == "dark")
    apply_close_and_tray_guards(st["close_to_minimize"], st["minimize_to_tray"])
    return st
