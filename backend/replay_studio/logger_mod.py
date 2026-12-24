"""=============================================================================
[Replay 剧场工坊 · 独立脱敏日志模块] (`backend/replay_studio/logger_mod.py`)
=============================================================================
职责：
  - 日志独立存放于 `config/extension_data/replay_studio/logs/replay_studio.log`（按体积轮转）；
  - 自动抹去 Windows/Unix 用户名、绝对盘符路径、本机端口/内网地址、API Key 与长 Token；
  - 提供面向普通玩家的「人话报错提示」与「一键导出脱敏报错日志」数据生成。
"""

from __future__ import annotations

from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import threading
from typing import Any

from backend.state import CONFIG_DIR

REPLAY_DATA_ROOT = CONFIG_DIR / "extension_data" / "replay_studio"
REPLAY_LOGS_DIR = REPLAY_DATA_ROOT / "logs"
REPLAY_LOG_FILE = REPLAY_LOGS_DIR / "replay_studio.log"

_LOG_LOCK = threading.RLock()
_LOGGER: logging.Logger | None = None

# Sanitization patterns (Iron Law #2 & #4: never leak usernames, drive paths, local ports, or API keys)
_RE_WIN_USER = re.compile(r"(?i)[a-z]:[\\/]+users[\\/]+[^\\/\s\"']+([\\/]?)", re.IGNORECASE)
_RE_DRIVE_PATH = re.compile(r"(?i)\b[a-z]:[\\/][^\s\"'<>|]+")
_RE_UNIX_HOME = re.compile(r"/(?:Users|home)/[^/\s\"']+")
_RE_LOCAL_ADDR = re.compile(
    r"(?i)(?:https?://)?(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|169\.254\.\d+\.\d+)(?::\d{2,5})?"
)
_RE_SECRET_TOKEN = re.compile(
    r"(?i)(?:bearer\s+[a-z0-9._\-]{8,}|sk-[a-z0-9_\-]{10,}|AIza[0-9A-Za-z\-_]{20,}|(?:api[_-]?key|token|secret)\s*[:=]\s*['\"]?[a-z0-9._\-]{8,}['\"]?)"
)


def sanitize_log_text(text: str) -> str:
    """Scrub usernames, absolute paths, local ports/LAN IPs, and secrets from any log line."""
    s = str(text or "")
    s = _RE_SECRET_TOKEN.sub("<SECRET_REDACTED>", s)
    s = _RE_LOCAL_ADDR.sub("<LOCAL_BRIDGE>", s)
    s = _RE_WIN_USER.sub("<USER_HOME>/", s)
    s = _RE_UNIX_HOME.sub("<USER_HOME>", s)
    s = _RE_DRIVE_PATH.sub("<LOCAL_PATH>", s)
    cur_user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    if len(cur_user) >= 3:
        s = re.sub(re.escape(cur_user), "<USER>", s, flags=re.IGNORECASE)
    return s


def humanize_error(exc: Exception | str, context: str = "") -> str:
    """Translate technical exceptions into plain, friendly Chinese guidance."""
    raw = str(exc or "").lower()
    prefix = f"{context}时遇到问题：" if context else "操作未完成："
    if "timeout" in raw or "timed out" in raw:
        return f"{prefix}连接配音或外部接口超时，请检查网络或稍后再试。"
    if "permission" in raw or "access is denied" in raw:
        return f"{prefix}目录写入权限不足，请确认工作台所在目录未被系统只读保护。"
    if "json" in raw:
        return f"{prefix}工程文件格式有损，已自动拦截以保护现有内容。"
    if "edge_tts" in raw or "no module named" in raw:
        return f"{prefix}当前环境未安装 Edge-TTS 轻量语音库，已自动切换为浏览器内置朗读兜底。"
    if "401" in raw or "403" in raw or "unauthorized" in raw:
        return f"{prefix}外部配音接口鉴权未通过，请重新核对插座里的密钥配置。"
    if "not found" in raw or "不存在" in raw:
        return f"{prefix}目标文件或项目不存在，可能已被移动或删除。"
    return f"{prefix}{sanitize_log_text(str(exc))[:120]}"


def get_replay_logger() -> logging.Logger:
    global _LOGGER
    with _LOG_LOCK:
        if _LOGGER is not None:
            return _LOGGER
        REPLAY_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("trpg_studio.replay_studio")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        if not logger.handlers:
            handler = RotatingFileHandler(
                str(REPLAY_LOG_FILE),
                maxBytes=1 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
            logger.addHandler(handler)
        _LOGGER = logger
        return logger


def log_event(level: str, message: str) -> None:
    logger = get_replay_logger()
    clean = sanitize_log_text(message)
    lvl = (level or "INFO").upper()
    if lvl == "ERROR":
        logger.error(clean)
    elif lvl == "WARNING":
        logger.warning(clean)
    else:
        logger.info(clean)


def read_sanitized_logs(limit: int = 120) -> list[dict[str, str]]:
    """Return recent sanitized log entries for the in-plugin log drawer."""
    lim = max(10, min(500, int(limit or 120)))
    if not REPLAY_LOG_FILE.is_file():
        return []
    try:
        lines = REPLAY_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-lim:]
    except OSError:
        return []
    out: list[dict[str, str]] = []
    for ln in lines:
        clean = sanitize_log_text(ln)
        m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[([A-Z]+)\] (.*)$", clean)
        if m:
            out.append({"time": m.group(1), "level": m.group(2), "message": m.group(3)})
        else:
            out.append({"time": "", "level": "INFO", "message": clean})
    return out


def build_sanitized_log_bundle() -> str:
    """Build a privacy-scrubbed diagnostic log bundle ready for 1-click export & bug reporting."""
    header = [
        "========================================================",
        "  《Replay 剧场工坊》脱敏报错诊断日志 (已自动抹去路径/用户名/密钥)",
        f"  导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"  运行环境: {platform.system()} {platform.release()} / Python {platform.python_version()}",
        "========================================================",
        "",
    ]
    rows = read_sanitized_logs(limit=300)
    if not rows:
        header.append("(当前尚无插件运行日志记录)")
    else:
        for r in rows:
            ts = f"{r['time']} " if r["time"] else ""
            header.append(f"{ts}[{r['level']}] {r['message']}")
    return "\n".join(header) + "\n"
