"""Unified Rotating File & In-Memory Ring-Buffer Logger for `Trpg is all you need`.

Log Tags by Functional Block (for easy maintenance & filtering):
  - `studio.core`    -> [CORE]    App lifecycle, HTTP request middleware, uncaught errors
  - `studio.block1`  -> [BLOCK1]  QQNT read-only extraction, status-bar parser, media/forward decoding
  - `studio.block2`  -> [BLOCK2]  Character coloring profiles, preview rendering, dual MD / HTML / DOC / TXT export
  - `studio.block3`  -> [BLOCK3]  Multi-module Markdown editor, nested Worldbook folders, status sync
  - `studio.block4`  -> [BLOCK4]  Log mount selector, rulebook/sheet ingestor, Antigravity & DeepSeek Harness chat
  - `studio.about`   -> [ABOUT]   Custom icon/shortcut/taskbar sync, version & GitHub update checks
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent
SYSTEM_LOGS_DIR = STUDIO_ROOT / "system_logs"
SYSTEM_LOGS_DIR.mkdir(parents=True, exist_ok=True)

MAIN_LOG_FILE = SYSTEM_LOGS_DIR / "trpg_studio.log"
ERROR_LOG_FILE = SYSTEM_LOGS_DIR / "error.log"

_BLOCK_TAG_MAP = {
    "studio.core": "CORE",
    "studio.block1": "BLOCK1·群聊提取",
    "studio.block2": "BLOCK2·染色导出",
    "studio.block3": "BLOCK3·写作世界书",
    "studio.block4": "BLOCK4·AI双引擎",
    "studio.about": "ABOUT·关于维护",
}


class _RingBufferHandler(logging.Handler):
    """Thread-safe in-memory ring buffer so the UI's `ⓘ 关于` tab can filter & inspect recent logs instantly."""

    def __init__(self, maxlen: int = 600) -> None:
        super().__init__()
        self._buf: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            tag = _BLOCK_TAG_MAP.get(record.name, record.name.upper())
            msg = self.format(record)
            entry = {
                "time": datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S"),
                "level": record.levelname,
                "logger": record.name,
                "tag": tag,
                "message": record.getMessage(),
                "formatted": msg,
            }
            with self._lock:
                self._buf.append(entry)
        except Exception:
            pass

    def query(self, *, limit: int = 150, tag_filter: str = "", level_filter: str = "") -> list[dict[str, Any]]:
        tf = (tag_filter or "").strip().upper()
        lf = (level_filter or "").strip().upper()
        with self._lock:
            snapshot = list(self._buf)
        out: list[dict[str, Any]] = []
        for item in reversed(snapshot):
            if tf and tf != "ALL" and tf not in item["tag"].upper() and tf not in item["logger"].upper():
                continue
            if lf and lf != "ALL" and item["level"].upper() != lf:
                continue
            out.append(item)
            if len(out) >= limit:
                break
        out.reverse()
        return out


_RING_HANDLER = _RingBufferHandler(maxlen=600)
_INITIALIZED = False


def init_studio_logging() -> None:
    """Configure rotating UTF-8 log files (`5 MB x 5`) + in-memory ring buffer once."""
    global _INITIALIZED
    if _INITIALIZED:
        return
    _INITIALIZED = True

    root_studio = logging.getLogger("studio")
    root_studio.setLevel(logging.INFO)
    root_studio.propagate = False

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        MAIN_LOG_FILE,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(fmt)

    err_handler = RotatingFileHandler(
        ERROR_LOG_FILE,
        maxBytes=3 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    err_handler.setLevel(logging.WARNING)
    err_handler.setFormatter(fmt)

    _RING_HANDLER.setLevel(logging.INFO)
    _RING_HANDLER.setFormatter(fmt)

    root_studio.addHandler(file_handler)
    root_studio.addHandler(err_handler)
    root_studio.addHandler(_RING_HANDLER)


def get_block_logger(block_key: str) -> logging.Logger:
    """Return a block-scoped logger (`core`, `block1`, `block2`, `block3`, `block4`, or `about`)."""
    init_studio_logging()
    name = block_key if block_key.startswith("studio.") else f"studio.{block_key}"
    return logging.getLogger(name)


def query_recent_logs(*, limit: int = 150, tag_filter: str = "", level_filter: str = "") -> list[dict[str, Any]]:
    """Query recent logs from ring buffer, falling back to reading tail of `trpg_studio.log` on fresh boot."""
    init_studio_logging()
    items = _RING_HANDLER.query(limit=limit, tag_filter=tag_filter, level_filter=level_filter)
    if items or not MAIN_LOG_FILE.is_file():
        return items
    try:
        lines = MAIN_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        return [
            {"time": "", "level": "INFO", "logger": "file", "tag": "DISK", "message": ln, "formatted": ln}
            for ln in lines
            if ln.strip()
        ]
    except Exception:
        return []
