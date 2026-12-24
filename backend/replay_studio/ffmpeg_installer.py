"""=============================================================================
[Replay 剧场工坊 · 免安装 FFmpeg 按需自动下载与定位模块] (`backend/replay_studio/ffmpeg_installer.py`)
=============================================================================
设计目标（遵循跨环境无硬路径 + 安全隔离 + 模块拆分 + 脱敏日志四铁律）：
  1. 相对工作台根目录定位 `tools/ffmpeg/`，零硬编码盘符；下完即刻生效，无需重启或改系统 PATH；
  2. 仅从固定官方 HTTPS 构建源流式下载（禁用户传入 URL 防 SSRF），单文件上限与总包上限防炸弹；
  3. 仅提取精确匹配的 `ffmpeg.exe` 与 `ffprobe.exe`（无视压缩包内目录层级防 Zip-Slip），原子替换后跑 `-version` 核验；
  4. 全部进度状态与报错经 `sanitize_log_text` 脱敏，绝不泄露本机绝对路径。
"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import urllib.request
import zipfile
from typing import Any

from backend.replay_studio.logger_mod import log_event, sanitize_log_text

STUDIO_ROOT = Path(__file__).resolve().parent.parent.parent
BUILTIN_FFMPEG_DIR = STUDIO_ROOT / "tools" / "ffmpeg"

_DOWNLOAD_SOURCES: tuple[tuple[str, str], ...] = (
    ("官方推荐构建源 (gyan.dev)", "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"),
    ("GitHub 备用构建源 (BtbN)", "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"),
)

_MAX_ZIP_BYTES = 400 * 1024 * 1024
_MAX_BINARY_BYTES = 350 * 1024 * 1024
_CHUNK_BYTES = 256 * 1024

_DL_LOCK = threading.Lock()
_DL_STATE: dict[str, Any] = {
    "status": "idle",  # idle | downloading | extracting | verifying | ready | error
    "progress": 0,
    "downloaded_mb": 0.0,
    "total_mb": 0.0,
    "source_label": "",
    "message": "",
    "error": "",
}


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def find_ffmpeg_binary(name: str = "ffmpeg") -> str | None:
    """Locate ffmpeg/ffprobe: env override -> builtin `tools/ffmpeg/` -> PATH -> optional imageio-ffmpeg."""
    tool = "ffprobe" if str(name).lower().startswith("ffprobe") else "ffmpeg"
    env_key = "FFPROBE_PATH" if tool == "ffprobe" else "FFMPEG_PATH"
    env_bin = str(os.environ.get(env_key) or "").strip().strip("\"'")
    if env_bin and Path(env_bin).is_file():
        return env_bin

    exe_name = f"{tool}.exe" if os.name == "nt" else tool
    local_cand = BUILTIN_FFMPEG_DIR / exe_name
    if local_cand.is_file() and local_cand.stat().st_size > 1024:
        return str(local_cand)

    found = shutil.which(tool)
    if found:
        return found

    if tool == "ffmpeg":
        try:
            import imageio_ffmpeg  # type: ignore

            cand = imageio_ffmpeg.get_ffmpeg_exe()
            if cand and Path(cand).is_file():
                return str(cand)
        except Exception:
            pass
    return None


def _set_dl_state(**updates: Any) -> dict[str, Any]:
    with _DL_LOCK:
        _DL_STATE.update(updates)
        return dict(_DL_STATE)


def get_ffmpeg_install_status() -> dict[str, Any]:
    ffmpeg_ok = bool(find_ffmpeg_binary("ffmpeg"))
    ffprobe_ok = bool(find_ffmpeg_binary("ffprobe"))
    with _DL_LOCK:
        snap = dict(_DL_STATE)
    if ffmpeg_ok and snap.get("status") not in ("downloading", "extracting", "verifying"):
        snap["status"] = "ready"
        snap["progress"] = 100
        if not snap.get("message"):
            snap["message"] = "FFmpeg 已就绪，可以直接导出有声 MP4。"
        snap["error"] = ""
    snap["ffmpeg_ready"] = ffmpeg_ok
    snap["ffprobe_ready"] = ffprobe_ok
    return snap


def _verify_ffmpeg_exe(exe_path: Path) -> bool:
    if not exe_path.is_file():
        return False
    try:
        proc = subprocess.run(
            [str(exe_path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creationflags(),
            timeout=15,
        )
        return proc.returncode == 0 and "ffmpeg version" in (proc.stdout or "").lower()
    except Exception:
        return False


def _extract_ffmpeg_bins_safe(zip_path: Path, dst_dir: Path) -> tuple[bool, bool]:
    """Safely extract ONLY `ffmpeg.exe` and `ffprobe.exe` into `dst_dir` (zero Zip-Slip)."""
    want_names = {"ffmpeg.exe", "ffprobe.exe"} if os.name == "nt" else {"ffmpeg", "ffprobe"}
    got_ffmpeg = False
    got_ffprobe = False
    dst_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for inf in zf.infolist():
            if inf.is_dir():
                continue
            mode_hi = (inf.external_attr >> 16) & 0o170000
            if mode_hi == 0o120000:
                continue
            arc_norm = inf.filename.replace("\\", "/")
            base = arc_norm.rsplit("/", 1)[-1].lower()
            if base not in want_names:
                continue
            if inf.file_size <= 0 or inf.file_size > _MAX_BINARY_BYTES:
                raise RuntimeError(f"压缩包内 {base} 体积异常")
            target_fp = dst_dir / base
            tmp_fp = dst_dir / f".{base}.{secrets.token_hex(4)}.new"
            written = 0
            try:
                with zf.open(inf, "r") as src, open(tmp_fp, "wb") as out:
                    while True:
                        chunk = src.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > _MAX_BINARY_BYTES:
                            raise RuntimeError(f"解压 {base} 超出安全体积上限")
                        out.write(chunk)
                os.replace(tmp_fp, target_fp)
                if base.startswith("ffmpeg"):
                    got_ffmpeg = True
                elif base.startswith("ffprobe"):
                    got_ffprobe = True
            finally:
                if tmp_fp.exists():
                    try:
                        tmp_fp.unlink()
                    except OSError:
                        pass
            if got_ffmpeg and got_ffprobe:
                break
    return got_ffmpeg, got_ffprobe


def _download_worker() -> None:
    if os.name != "nt":
        _set_dl_state(
            status="error",
            progress=0,
            message="自动下载免安装 FFmpeg 目前仅支持 Windows。",
            error="请使用系统包管理器安装 ffmpeg 后重试。",
        )
        return

    BUILTIN_FFMPEG_DIR.mkdir(parents=True, exist_ok=True)
    tmp_zip = BUILTIN_FFMPEG_DIR / f".tmp_ffmpeg_{secrets.token_hex(5)}.zip"
    last_err = ""
    try:
        for label, url in _DOWNLOAD_SOURCES:
            try:
                _set_dl_state(
                    status="downloading",
                    progress=1,
                    downloaded_mb=0.0,
                    total_mb=0.0,
                    source_label=label,
                    message=f"正在连接{label}…",
                    error="",
                )
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "TrpgIsAllYouNeed-ReplayStudio/1.0.5"},
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    cl_raw = resp.headers.get("Content-Length") or "0"
                    try:
                        total_bytes = int(cl_raw)
                    except ValueError:
                        total_bytes = 0
                    if total_bytes > _MAX_ZIP_BYTES:
                        raise RuntimeError("远程压缩包超出安全体积上限")
                    downloaded = 0
                    last_report_pct = -1
                    with open(tmp_zip, "wb") as out_f:
                        while True:
                            chunk = resp.read(_CHUNK_BYTES)
                            if not chunk:
                                break
                            downloaded += len(chunk)
                            if downloaded > _MAX_ZIP_BYTES:
                                raise RuntimeError("下载数据超出安全体积上限")
                            out_f.write(chunk)
                            dl_mb = round(downloaded / (1024 * 1024), 1)
                            tot_mb = round(total_bytes / (1024 * 1024), 1) if total_bytes > 0 else 0.0
                            pct = min(84, int(downloaded * 84 / total_bytes)) if total_bytes > 0 else min(80, 5 + int(dl_mb * 0.7))
                            if pct != last_report_pct:
                                last_report_pct = pct
                                msg = (
                                    f"正在下载免安装 FFmpeg：{dl_mb:.1f} / {tot_mb:.1f} MB ({pct}%)"
                                    if tot_mb > 0
                                    else f"正在下载免安装 FFmpeg：{dl_mb:.1f} MB…"
                                )
                                _set_dl_state(
                                    status="downloading",
                                    progress=pct,
                                    downloaded_mb=dl_mb,
                                    total_mb=tot_mb,
                                    message=msg,
                                )

                _set_dl_state(status="extracting", progress=88, message="下载完成，正在安全解压 ffmpeg.exe 与 ffprobe.exe…")
                got_ffmpeg, got_ffprobe = _extract_ffmpeg_bins_safe(tmp_zip, BUILTIN_FFMPEG_DIR)
                if not got_ffmpeg:
                    raise RuntimeError("压缩包中未找到 ffmpeg.exe")

                _set_dl_state(status="verifying", progress=95, message="正在校验 FFmpeg 是否可正常运行…")
                exe_p = BUILTIN_FFMPEG_DIR / "ffmpeg.exe"
                if not _verify_ffmpeg_exe(exe_p):
                    raise RuntimeError("FFmpeg 校验失败，请重试下载")

                log_event("INFO", f"免安装 FFmpeg 自动部署成功 (source={label}, ffprobe={got_ffprobe})")
                _set_dl_state(
                    status="ready",
                    progress=100,
                    message="FFmpeg 已下载并校验就绪，现在可以直接导出有声 MP4！",
                    error="",
                )
                return
            except Exception as exc:
                last_err = sanitize_log_text(str(exc))
                log_event("WARNING", f"FFmpeg 下载源尝试失败 ({label}): {last_err}")
                if tmp_zip.exists():
                    try:
                        tmp_zip.unlink()
                    except OSError:
                        pass
                continue

        _set_dl_state(
            status="error",
            progress=0,
            message="自动下载 FFmpeg 失败（可检查网络后重试，或先导出 PR/剪映工程包）。",
            error=last_err or "所有下载源均连接失败",
        )
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass


def start_ffmpeg_download() -> dict[str, Any]:
    if find_ffmpeg_binary("ffmpeg"):
        return get_ffmpeg_install_status()
    with _DL_LOCK:
        if _DL_STATE.get("status") in ("downloading", "extracting", "verifying"):
            snap = dict(_DL_STATE)
            snap["ffmpeg_ready"] = False
            snap["ffprobe_ready"] = bool(find_ffmpeg_binary("ffprobe"))
            return snap
        _DL_STATE.update(
            status="downloading",
            progress=1,
            downloaded_mb=0.0,
            total_mb=0.0,
            source_label="",
            message="正在准备下载免安装 FFmpeg…",
            error="",
        )
    t = threading.Thread(target=_download_worker, name="replay_ffmpeg_dl", daemon=True)
    t.start()
    return get_ffmpeg_install_status()
