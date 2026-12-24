"""Custom App Icon Manager, Windows `.lnk` Shortcut Builder, and Live Win32 Taskbar Icon Synchronizer."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import io
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

STUDIO_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = STUDIO_ROOT.parent
CONFIG_DIR = STUDIO_ROOT / "config"
ICONS_DIR = CONFIG_DIR / "icons"
ICON_LIBRARY_DIR = STUDIO_ROOT / "图标库"
ICON_PNG_PATH = CONFIG_DIR / "app_icon.png"
ICON_ICO_PATH = CONFIG_DIR / "app_icon.ico"
ICON_META_PATH = CONFIG_DIR / "icon_meta.json"
ICON_DISMISSED_PATH = CONFIG_DIR / "icon_library_dismissed.json"
_ICON_FILE_LOCK = threading.RLock()

VENV_PYTHONW = WORKSPACE_ROOT / "qq-trpg-mcp" / ".venv" / "Scripts" / "pythonw.exe"
VENV_PYTHON = WORKSPACE_ROOT / "qq-trpg-mcp" / ".venv" / "Scripts" / "python.exe"
BOOTSTRAP_SCRIPT = WORKSPACE_ROOT / "run_trpg_studio.py"

SHORTCUT_NAME = "Trpg is all you need.lnk"
LEGACY_SHORTCUT_NAMES = ("艾尔伊斯·跑团工作台.lnk",)
# Include 20x20 & 40x40 for 125% DPI Windows scaling, 24x24 & 48x48 for 150% DPI, 16x16 & 32x32 for 100% DPI
ICO_SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)]

# Keep alive the active Win32 HICON handles (and destroy retired ones) so Windows taskbar never leaks GDI handles or reads a freed handle
_LIVE_HICONS: list[int] = []
_HICON_CACHE_LOCK = threading.Lock()
_CACHED_HICON_SPEC: tuple[Any, ...] | None = None
_CACHED_HICON_PAIR: tuple[int, int] = (0, 0)


def _bleed_rgb_into_transparent_pixels(im_rgba: Image.Image) -> Image.Image:
    """Fill RGB values of fully transparent corner pixels from a blurred copy of opaque pixels so downsampling never bleeds black (0,0,0) into anti-aliased edges."""
    r, g, b, a = im_rgba.split()
    if a.getextrema()[0] > 0:
        return im_rgba
    # Composite over edge-matched light neutral canvas for RGB channels only while keeping exact alpha channel `a`!
    white_bg = Image.new("RGBA", im_rgba.size, (255, 255, 255, 255))
    rgb_clean = Image.alpha_composite(white_bg, im_rgba).convert("RGB")
    cr, cg, cb = rgb_clean.split()
    return Image.merge("RGBA", (cr, cg, cb, a))


def _apply_rounded_mask_if_opaque(im_rgba: Image.Image) -> Image.Image:
    """Always intersect image alpha with a crisp rounded-square squircle mask so corners never spill outside the frame."""
    orig_alpha = im_rgba.getchannel("A")
    size = im_rgba.size[0]
    scale = 4
    big = size * scale
    mask_big = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(mask_big)
    radius = int(big * 0.22)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=255)
    rounded_mask = mask_big.resize((size, size), Image.Resampling.LANCZOS)
    combined_alpha = ImageChops.darker(orig_alpha, rounded_mask)
    out = im_rgba.copy()
    out.putalpha(combined_alpha)
    return _bleed_rgb_into_transparent_pixels(out)


def _generate_default_emblem(size: int = 512) -> Image.Image:
    """Render a clean sky-blue & white high-DPI emblem icon when no custom user image has been set yet."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)

    # Smooth vertical sky-blue gradient inside rounded square
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    g_px = grad.load()
    for y in range(size):
        t = y / max(1, size - 1)
        r = int(14 * (1 - t) + 0 * t)
        g = int(165 * (1 - t) + 114 * t)
        b = int(255 * (1 - t) + 235 * t)
        for x in range(size):
            g_px[x, y] = (r, g, b, 255)

    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    pad = int(size * 0.03)
    mdraw.rounded_rectangle((pad, pad, size - 1 - pad, size - 1 - pad), radius=int(size * 0.22), fill=255)
    im.paste(grad, (0, 0), mask)

    # Subtle inner border highlight + stylized d20 / star compass ring
    draw = ImageDraw.Draw(im)
    cx, cy = size // 2, size // 2
    ring_r = int(size * 0.36)
    draw.ellipse(
        (cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
        outline=(255, 255, 255, 85),
        width=max(2, size // 85),
    )

    # Crisp centered "TRPG" emblem using Microsoft YaHei Bold if available
    font = None
    for font_cand in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
    ):
        if Path(font_cand).is_file():
            try:
                font = ImageFont.truetype(font_cand, int(size * 0.24))
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()

    label_txt = "TRPG"
    bbox = draw.textbbox((0, 0), label_txt, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = (size - th) // 2 - bbox[1]
    draw.text((tx, ty), label_txt, font=font, fill=(255, 255, 255, 255))
    return im


def _normalize_to_square_rgba(raw_bytes: bytes, canvas_size: int = 512) -> Image.Image:
    """Decode any uploaded image format, center-crop 1:1 without distortion, and output antialiased RGBA."""
    with Image.open(io.BytesIO(raw_bytes)) as src:
        sw, sh = src.size
        if sw <= 0 or sh <= 0 or sw * sh > 36_000_000:
            raise ValueError("图片分辨率过大（上限 3600 万像素），请裁剪或缩小后重试")
        im = ImageOps.exif_transpose(src)
        # If animated GIF, take first visible frame
        if getattr(im, "is_animated", False):
            im.seek(0)
        if im.mode in ("I;16", "I;16L", "I;16B", "I"):
            im = im.point(lambda p: p * (1.0 / 256.0)).convert("L")
        im = im.convert("RGBA")
        w, h = im.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        cropped = im.crop((left, top, left + side, top + side))
        resized = cropped.resize((canvas_size, canvas_size), Image.Resampling.LANCZOS)
        return _apply_rounded_mask_if_opaque(resized)


def _write_icon_files(square_512: Image.Image, *, is_custom: bool) -> dict[str, Any]:
    with _ICON_FILE_LOCK:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        ICONS_DIR.mkdir(parents=True, exist_ok=True)

        ver = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}"
        png_256 = square_512.resize((256, 256), Image.Resampling.LANCZOS)
        png_256.save(ICON_PNG_PATH, format="PNG")

        versioned_ico = ICONS_DIR / f"app_icon_{ver}.ico"
        square_512.save(ICON_ICO_PATH, format="ICO", sizes=ICO_SIZES)
        square_512.save(versioned_ico, format="ICO", sizes=ICO_SIZES)

        # Clean up old versioned .ico files safely under lock (keep latest 2 in case Explorer holds a brief read handle)
        def _safe_mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0

        old_icos = sorted(ICONS_DIR.glob("app_icon_*.ico"), key=_safe_mtime, reverse=True)
        for old_p in old_icos[2:]:
            if old_p == versioned_ico:
                continue
            try:
                old_p.unlink(missing_ok=True)
            except OSError:
                pass

        meta = {
            "version": ver,
            "is_custom": is_custom,
            "png_path": str(ICON_PNG_PATH.resolve()),
            "ico_path": str(versioned_ico.resolve()),
        }
        _tmp_m = ICON_META_PATH.with_name(f".{ICON_META_PATH.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            _tmp_m.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            for _att in range(5):
                try:
                    os.replace(_tmp_m, ICON_META_PATH)
                    break
                except (PermissionError, OSError):
                    if _att == 4:
                        raise
                    time.sleep(0.015 * (_att + 1))
        except Exception:
            _tmp_m.unlink(missing_ok=True)
            raise
        return meta


def get_icon_meta() -> dict[str, Any]:
    """Ensure icon files exist and return current icon metadata."""
    if ICON_META_PATH.is_file() and ICON_PNG_PATH.is_file():
        try:
            meta = json.loads(ICON_META_PATH.read_text(encoding="utf-8"))
            ico_p = Path(meta.get("ico_path") or "")
            if ico_p.is_file():
                return meta
        except Exception:
            pass
    # If pre-packaged default `app_icon.png` + `app_icon.ico` already exist (e.g. fresh portable unpack),
    # initialize `icon_meta.json` directly without triggering a redundant `csc.exe` rebuild on first launch.
    if ICON_PNG_PATH.is_file() and ICON_ICO_PATH.is_file():
        meta = {
            "version": f"init_{int(ICON_ICO_PATH.stat().st_mtime)}",
            "is_custom": False,
            "png_path": str(ICON_PNG_PATH.resolve()),
            "ico_path": str(ICON_ICO_PATH.resolve()),
        }
        with _ICON_FILE_LOCK:
            _tmp_m2 = ICON_META_PATH.with_name(f".{ICON_META_PATH.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                _tmp_m2.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                for _att in range(5):
                    try:
                        os.replace(_tmp_m2, ICON_META_PATH)
                        break
                    except (PermissionError, OSError):
                        if _att == 4:
                            raise
                        time.sleep(0.015 * (_att + 1))
            except OSError:
                try:
                    _tmp_m2.unlink(missing_ok=True)
                except OSError:
                    pass
        return meta
    default_im = _generate_default_emblem(512)
    meta = _write_icon_files(default_im, is_custom=False)
    sync_shortcuts_and_taskbar(Path(meta["ico_path"]))
    return meta


def _resolve_shortcut_launcher() -> tuple[Path, str, Path]:
    """Return `(target_exe, arguments_str, working_dir)` working on both dev workspace and zero-Python portable PC."""
    native_exe = STUDIO_ROOT / "Trpg is all you need.exe"
    if native_exe.is_file():
        return native_exe.resolve(), "", STUDIO_ROOT.resolve()
    portable_pyw = STUDIO_ROOT / "runtime" / "pythonw.exe"
    portable_py = STUDIO_ROOT / "runtime" / "python.exe"
    studio_launcher = STUDIO_ROOT / "launch_studio.py"
    if portable_pyw.is_file():
        return portable_pyw.resolve(), f'"{studio_launcher.resolve()}"', STUDIO_ROOT.resolve()
    if portable_py.is_file():
        return portable_py.resolve(), f'"{studio_launcher.resolve()}"', STUDIO_ROOT.resolve()
    if VENV_PYTHONW.is_file() and BOOTSTRAP_SCRIPT.is_file():
        return VENV_PYTHONW.resolve(), f'"{BOOTSTRAP_SCRIPT.resolve()}"', WORKSPACE_ROOT.resolve()
    if VENV_PYTHON.is_file() and BOOTSTRAP_SCRIPT.is_file():
        return VENV_PYTHON.resolve(), f'"{BOOTSTRAP_SCRIPT.resolve()}"', WORKSPACE_ROOT.resolve()
    import sys

    py_cur = Path(sys.executable).resolve()
    pyw_cur = py_cur.with_name("pythonw.exe")
    chosen = pyw_cur if pyw_cur.is_file() else py_cur
    return chosen, f'"{studio_launcher.resolve()}"', STUDIO_ROOT.resolve()


def sync_windows_shortcuts(ico_path: Path) -> list[str]:
    """Create or update `.lnk` shortcuts on Desktop, Studio folder, Start Menu Programs (and dev Workspace root)."""
    if os.name != "nt":
        return []

    target_exe, args_str, workdir_path = _resolve_shortcut_launcher()
    ico_abs = str(ico_path.resolve())
    workdir_abs = str(workdir_path)
    is_portable = (STUDIO_ROOT / "runtime").is_dir()

    def _ps_q(s: str) -> str:
        return "'" + str(s).replace("'", "''") + "'"

    studio_q = _ps_q(str(STUDIO_ROOT.resolve()))
    ws_lnk_q = _ps_q(str((WORKSPACE_ROOT / SHORTCUT_NAME).resolve()))
    studio_lnk_q = _ps_q(str((STUDIO_ROOT / SHORTCUT_NAME).resolve()))
    exe_q = _ps_q(str(target_exe))
    args_q = _ps_q(args_str)
    wdir_q = _ps_q(workdir_abs)
    icon_q = _ps_q(f"{ico_abs},0")
    sname_q = _ps_q(SHORTCUT_NAME)

    ws_root_q = _ps_q(str(WORKSPACE_ROOT.resolve()))
    extra_ws_target = "" if is_portable else f"$targets += {ws_lnk_q}"
    extra_ws_dir = "" if is_portable else f", {ws_root_q}"

    # Resolve real Desktop & Start Menu paths via PowerShell Environment::GetFolderPath (handles OneDrive & apostrophe usernames!)
    ps_script = f"""
$ErrorActionPreference = 'SilentlyContinue'
$wsh = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$programs = [Environment]::GetFolderPath('Programs')
$dirs = @({studio_q}{extra_ws_dir})
if ($desktop) {{ $dirs += $desktop }}
if ($programs) {{ $dirs += $programs }}

foreach ($d in $dirs) {{
    foreach ($legacyName in @('艾尔伊斯·跑团工作台.lnk', 'Trpg is all your need.lnk')) {{
        $oldLnk = Join-Path $d $legacyName
        if (Test-Path $oldLnk) {{ Remove-Item $oldLnk -Force }}
    }}
}}

$targets = @()
if ($desktop) {{ $targets += (Join-Path $desktop {sname_q}) }}
if ($programs) {{ $targets += (Join-Path $programs {sname_q}) }}
{extra_ws_target}
$targets += {studio_lnk_q}

foreach ($lnkPath in $targets) {{
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = {exe_q}
    $sc.Arguments = {args_q}
    $sc.WorkingDirectory = {wdir_q}
    $sc.IconLocation = {icon_q}
    $sc.Description = 'Trpg is all you need · 跑团创作工作台'
    $sc.WindowStyle = 1
    $sc.Save()
    Write-Output $lnkPath
}}
"""
    created: list[str] = []
    try:
        encoded_cmd = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_cmd],
            capture_output=True,
            timeout=10,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        # Check expected candidate paths directly in Python (immune to stdout console codepage!)
        cand_paths = [
            WORKSPACE_ROOT / SHORTCUT_NAME,
            STUDIO_ROOT / SHORTCUT_NAME,
            Path.home() / "Desktop" / SHORTCUT_NAME,
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / SHORTCUT_NAME,
        ]
        # Also include any OneDrive-redirected Desktop path returned by PowerShell
        for raw_ln in (res.stdout or b"").decode("gbk", errors="ignore").splitlines():
            s = raw_ln.strip()
            if s.endswith(".lnk") and Path(s).is_file():
                p_obj = Path(s)
                if p_obj not in cand_paths:
                    cand_paths.append(p_obj)
        for cp in cand_paths:
            if cp.is_file():
                created.append(str(cp.resolve()))
    except Exception:
        pass

    # Notify Windows Explorer Shell (`SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST)`) so Desktop icon refreshes immediately
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
    except Exception:
        pass
    return created


def sync_running_window_icon(ico_path: Path | None = None) -> int:
    """Push the new `.ico` directly to any currently open《艾尔伊斯 · 跑团创作工作台》HWND via Win32 `WM_SETICON`."""
    if os.name != "nt":
        return 0

    if ico_path is None:
        meta = get_icon_meta()
        ico_path = Path(meta["ico_path"])
    if not ico_path.is_file():
        return 0

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    SM_CXICON, SM_CYICON = 11, 12
    SM_CXSMICON, SM_CYSMICON = 49, 50
    cx_big = user32.GetSystemMetrics(SM_CXICON) or 48
    cy_big = user32.GetSystemMetrics(SM_CYICON) or 48
    cx_sm = user32.GetSystemMetrics(SM_CXSMICON) or 16
    cy_sm = user32.GetSystemMetrics(SM_CYSMICON) or 16

    resolved_ico = ico_path.resolve()
    ico_str = str(resolved_ico)
    try:
        st = resolved_ico.stat()
        spec_key = (ico_str, st.st_mtime_ns, st.st_size, cx_big, cy_big, cx_sm, cy_sm)
    except OSError:
        return 0

    global _CACHED_HICON_SPEC, _CACHED_HICON_PAIR
    with _HICON_CACHE_LOCK:
        if _CACHED_HICON_SPEC == spec_key and (_CACHED_HICON_PAIR[0] or _CACHED_HICON_PAIR[1]):
            hicon_big, hicon_sm = _CACHED_HICON_PAIR
        else:
            # Load straight-alpha Win32 HICON at exact DPI system icon metrics
            raw_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
            raw_sm = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
            hicon_big = int(raw_big) if raw_big else 0
            hicon_sm = int(raw_sm) if raw_sm else 0
            if not hicon_big and not hicon_sm:
                return 0
            _CACHED_HICON_SPEC = spec_key
            _CACHED_HICON_PAIR = (hicon_big, hicon_sm)
            if hicon_big:
                _LIVE_HICONS.append(hicon_big)
            if hicon_sm:
                _LIVE_HICONS.append(hicon_sm)
            # Retain current + immediately previous pair (max 4 HICONs); destroy older retired handles to prevent GDI leaks!
            while len(_LIVE_HICONS) > 4:
                old_h = _LIVE_HICONS.pop(0)
                if old_h and old_h not in _CACHED_HICON_PAIR:
                    try:
                        user32.DestroyIcon(wintypes.HICON(old_h))
                    except Exception:
                        pass

    updated_count = 0

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal updated_count
        w_hwnd = wintypes.HWND(hwnd)
        if not user32.IsWindowVisible(w_hwnd):
            return True
        ln = user32.GetWindowTextLengthW(w_hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(w_hwnd, buf, ln + 1)
        title = buf.value
        # Match ONLY our standalone `--app` Studio window, never regular browser tabs (e.g. GitHub repo pages) or IDEs
        from backend.window_guard import is_studio_window_title

        if is_studio_window_title(title):
            cbuf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(w_hwnd, cbuf, 128)
            if cbuf.value == "Chrome_WidgetWin_1":
                if hicon_big:
                    user32.SendMessageW(w_hwnd, WM_SETICON, ICON_BIG, wintypes.LPARAM(hicon_big))
                if hicon_sm:
                    user32.SendMessageW(w_hwnd, WM_SETICON, ICON_SMALL, wintypes.LPARAM(hicon_sm))
                updated_count += 1
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    return updated_count


def _try_rebuild_native_launcher_exe(ico_path: Path) -> bool:
    """Re-embed updated custom `.ico` into `Trpg is all you need.exe` via built-in `.NET csc.exe` when available."""
    if os.name != "nt":
        return False
    cs_file = CONFIG_DIR / "launcher_win32.cs"
    out_exe = STUDIO_ROOT / "Trpg is all you need.exe"
    legacy_exe = STUDIO_ROOT / "Trpg is all your need.exe"
    if legacy_exe.is_file():
        try:
            legacy_exe.unlink()
        except OSError:
            pass
    if not cs_file.is_file() or not ico_path.is_file():
        return False
    for csc in (
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ):
        if csc.is_file():
            try:
                res = subprocess.run(
                    [
                        str(csc),
                        "/nologo",
                        "/optimize+",
                        "/target:winexe",
                        f"/out:{out_exe}",
                        f"/win32icon:{ico_path.resolve()}",
                        "/r:System.Windows.Forms.dll",
                        str(cs_file.resolve()),
                    ],
                    capture_output=True,
                    timeout=8,
                    creationflags=0x08000000,
                )
                return res.returncode == 0
            except Exception:
                return False
    return False


def sync_shortcuts_and_taskbar(ico_path: Path) -> dict[str, Any]:
    _try_rebuild_native_launcher_exe(ico_path)
    shortcuts = sync_windows_shortcuts(ico_path)
    windows_updated = sync_running_window_icon(ico_path)
    try:
        from backend.window_guard import refresh_tray_icon

        refresh_tray_icon()
    except Exception:
        pass
    return {
        "shortcuts": shortcuts,
        "windows_updated": windows_updated,
    }


def _load_dismissed_icons() -> set[str]:
    if ICON_DISMISSED_PATH.is_file():
        try:
            raw = json.loads(ICON_DISMISSED_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return {str(x) for x in raw if isinstance(x, str) and x.strip()}
        except Exception:
            pass
    return set()


def _save_dismissed_icons(names: set[str]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp_p = ICON_DISMISSED_PATH.with_name(f".{ICON_DISMISSED_PATH.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        tmp_p.write_text(json.dumps(sorted(names), ensure_ascii=False, indent=2), encoding="utf-8")
        for _att in range(5):
            try:
                os.replace(tmp_p, ICON_DISMISSED_PATH)
                break
            except (PermissionError, OSError):
                if _att == 4:
                    raise
                time.sleep(0.015 * (_att + 1))
    except Exception:
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def mark_icon_dismissed(file_name: str) -> None:
    """Remember user-deleted preset/seeded icons so `list_icon_library()` never resurrects them."""
    clean = Path(file_name or "").name
    if not clean:
        return
    with _ICON_FILE_LOCK:
        dismissed = _load_dismissed_icons()
        if clean not in dismissed:
            dismissed.add(clean)
            _save_dismissed_icons(dismissed)


def ensure_icon_library_seeded() -> Path:
    """确保本地 `图标库/` 目录存在；初始化跑团常用基础预设图标，并归档用户现有自定义主图标方便直接复用。"""
    with _ICON_FILE_LOCK:
        ICON_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        dismissed = _load_dismissed_icons()
        if ICON_META_PATH.is_file() and ICON_PNG_PATH.is_file():
            try:
                meta = json.loads(ICON_META_PATH.read_text(encoding="utf-8"))
                if meta.get("is_custom"):
                    save_bytes_to_icon_library(
                        ICON_PNG_PATH.read_bytes(),
                        "当前软件主图标.png",
                        respect_dismissed=True,
                    )
            except Exception:
                pass
        try:
            from backend.preset_icons import ensure_preset_icons

            ensure_preset_icons(ICON_LIBRARY_DIR, dismissed_names=dismissed)
        except Exception:
            pass
    return ICON_LIBRARY_DIR


def save_bytes_to_icon_library(
    raw_bytes: bytes,
    orig_name: str = "icon.png",
    *,
    respect_dismissed: bool = False,
) -> dict[str, Any]:
    """将任意上传或裁剪后的图片标准化为高清圆角图标并存入 `图标库/`（相同画面自动去重复用）。"""
    square_256 = _normalize_to_square_rgba(raw_bytes, canvas_size=256)
    digest10 = hashlib.sha256(square_256.tobytes()).hexdigest()[:10]
    raw_stem = Path(orig_name or "icon").stem
    clean_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", raw_stem).strip("._")
    clean_stem = re.sub(r"_h[0-9a-f]{10}$", "", clean_stem)[:28] or "自定义图标"
    fname = f"{clean_stem}_h{digest10}.png"

    with _ICON_FILE_LOCK:
        ICON_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        dismissed = _load_dismissed_icons()
        if respect_dismissed and fname in dismissed:
            return {
                "file_name": fname,
                "url": f"/api/icon-library/img/{urllib.parse.quote(fname)}",
                "deduped": True,
                "skipped_dismissed": True,
            }
        for existing in ICON_LIBRARY_DIR.glob(f"*_h{digest10}.png"):
            if existing.is_file():
                try:
                    os.utime(existing, None)
                except OSError:
                    pass
                return {
                    "file_name": existing.name,
                    "url": f"/api/icon-library/img/{urllib.parse.quote(existing.name)}",
                    "deduped": True,
                }
        if not respect_dismissed and fname in dismissed:
            dismissed.discard(fname)
            _save_dismissed_icons(dismissed)
        dst = ICON_LIBRARY_DIR / fname
        square_256.save(dst, format="PNG")
    return {
        "file_name": fname,
        "url": f"/api/icon-library/img/{urllib.parse.quote(fname)}",
        "deduped": False,
    }


def list_icon_library() -> list[dict[str, Any]]:
    ensure_icon_library_seeded()
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico"}
    items: list[dict[str, Any]] = []
    for p in ICON_LIBRARY_DIR.iterdir():
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in allowed:
            continue
        st = p.stat()
        display_label = re.sub(r"_h[0-9a-f]{10}$", "", p.stem)
        items.append(
            {
                "file_name": p.name,
                "label": display_label or p.stem,
                "url": f"/api/icon-library/img/{urllib.parse.quote(p.name)}?t={int(st.st_mtime)}",
                "size": st.st_size,
                "_mtime_ns": st.st_mtime_ns,
            }
        )
    items.sort(key=lambda x: x["_mtime_ns"], reverse=True)
    for it in items:
        it.pop("_mtime_ns", None)
    return items


def resolve_icon_library_file(file_name: str) -> Path:
    ensure_icon_library_seeded()
    safe_name = Path(file_name).name
    target = (ICON_LIBRARY_DIR / safe_name).resolve()
    if target.parent != ICON_LIBRARY_DIR.resolve():
        raise ValueError("非法图标文件名")
    return target


def apply_custom_icon_bytes(raw_bytes: bytes, orig_name: str = "软件图标.png") -> dict[str, Any]:
    """Process user-uploaded image bytes, archive into `图标库`, write PNG + versioned multi-size `.ico`, and sync shortcuts + taskbar."""
    square = _normalize_to_square_rgba(raw_bytes, canvas_size=512)
    lib_item = save_bytes_to_icon_library(raw_bytes, orig_name=orig_name)
    meta = _write_icon_files(square, is_custom=True)
    sync_res = sync_shortcuts_and_taskbar(Path(meta["ico_path"]))
    return {**meta, **sync_res, "library_icon": lib_item}


def apply_custom_icon_file(src_path: Path | str) -> dict[str, Any]:
    """Convenience helper to set custom icon from a local image path (e.g., from `图标库` or chat)."""
    p = Path(src_path)
    return apply_custom_icon_bytes(p.read_bytes(), orig_name=p.name)


def rebuild_ico_from_existing_png() -> dict[str, Any]:
    """Repack existing `app_icon.png` with clean straight-alpha edge RGB & full DPI size table (`20x20`, `40x40`, etc.) without changing user's image."""
    meta = get_icon_meta()
    if not ICON_PNG_PATH.is_file():
        return meta
    with Image.open(ICON_PNG_PATH) as src:
        rgba = src.convert("RGBA").resize((512, 512), Image.Resampling.LANCZOS)
        clean_512 = _apply_rounded_mask_if_opaque(rgba)
    is_cust = bool(meta.get("is_custom", True))
    new_meta = _write_icon_files(clean_512, is_custom=is_cust)
    sync_res = sync_shortcuts_and_taskbar(Path(new_meta["ico_path"]))
    return {**new_meta, **sync_res}
