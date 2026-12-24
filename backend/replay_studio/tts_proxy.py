"""=============================================================================
[Replay 剧场工坊 · 轻量配音与保密外部 TTS 插座模块] (`backend/replay_studio/tts_proxy.py`)
=============================================================================
职责：
  - 默认支持轻量 Edge-TTS（本机有 `edge_tts` 时直接生成并缓存至 `tts_cache/`；未安装时优雅指示前端回退浏览器语音朗读）；
  - 为免费商用离线声音包（七妹预备中）、GPT-SoVITS、Fish Audio、通用 OpenAI TTS 预留标准保密插座；
  - 严格保密接口：外部插座 API Key 采用 DPAPI 加密存盘，绝不明文回传前端、绝不打入日志、绝不向前端暴露内网 URL。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sys
import tarfile
import threading
import time
from typing import Any
import urllib.parse
import urllib.request
import zipfile

from backend.agy_bridge import dpapi_protect, dpapi_unprotect
from backend.replay_studio.logger_mod import REPLAY_DATA_ROOT, humanize_error, log_event
from backend.replay_studio.storage_mod import TTS_CACHE_DIR, VOICE_PACKS_DIR, ensure_replay_dirs

TTS_CONFIG_FILE = REPLAY_DATA_ROOT / "tts_config.json"
_TTS_LOCK = threading.RLock()
_OFFLINE_TTS_CACHE: dict[str, Any] = {}

BUILTIN_EDGE_VOICES: list[dict[str, str]] = [
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓（温柔女声 · 默认）", "gender": "F"},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓伊（活泼少女）", "gender": "F"},
    {"id": "zh-CN-YunxiNeural", "label": "云希（清朗男声 / 旁白）", "gender": "M"},
    {"id": "zh-CN-YunjianNeural", "label": "云健（沉稳解说 / 战斗）", "gender": "M"},
    {"id": "zh-CN-YunyangNeural", "label": "云扬（端庄播音 / GM）", "gender": "M"},
    {"id": "zh-CN-liaoning-XiaobeiNeural", "label": "晓北（东北爽朗女声）", "gender": "F"},
    {"id": "zh-TW-HsiaoChenNeural", "label": "晓臻（柔和台湾女声）", "gender": "F"},
    {"id": "ja-JP-NanamiNeural", "label": "七海（日语女声）", "gender": "F"},
]

EXTERNAL_TTS_PROVIDERS: list[dict[str, str]] = [
    {"id": "edge_tts", "label": "Edge-TTS 轻量云配音（免费 · 推荐默认）", "needs_key": "0"},
    {"id": "offline_voice_pack", "label": "本地免费商用离线声音包（Sherpa-ONNX 插座）", "needs_key": "0"},
    {"id": "browser_speech", "label": "浏览器内置离线语音（零依赖兜底）", "needs_key": "0"},
    {"id": "openai_tts", "label": "通用 OpenAI TTS 兼容插座", "needs_key": "1"},
    {"id": "fish_audio", "label": "Fish Audio 外部插座", "needs_key": "1"},
    {"id": "gpt_sovits", "label": "GPT-SoVITS 外部插座（仅填你自己的服务端）", "needs_key": "0"},
]


def _has_edge_tts_pkg() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def _has_sherpa_onnx_pkg() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except Exception:
        return False


def scan_offline_voice_packs() -> list[dict[str, Any]]:
    """Scan isolated `config/extension_data/replay_studio/voice_packs/` for Apache-2.0 ONNX TTS packs (zero absolute paths)."""
    ensure_replay_dirs()
    packs: list[dict[str, Any]] = []
    if not VOICE_PACKS_DIR.is_dir():
        return packs
    for sub in sorted(VOICE_PACKS_DIR.iterdir()):
        if not sub.is_dir() or sub.name.startswith("."):
            continue
        onnx_files = sorted(sub.glob("*.onnx"))
        if not onnx_files:
            continue
        low = sub.name.lower()
        # Exclude deprecated 8kHz / zero-punctuation legacy models from active recommendations
        if "aishell3" in low:
            continue
        meta_display = ""
        meta_speakers: list[dict[str, Any]] = []
        meta_fp = sub / "pack_meta.json"
        if meta_fp.is_file():
            try:
                meta = json.loads(meta_fp.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    meta_display = str(meta.get("display_name") or "").strip()[:80]
                    if isinstance(meta.get("speakers"), list):
                        meta_speakers = [s for s in meta["speakers"] if isinstance(s, dict)][:32]
            except Exception:
                pass
        is_kokoro = "kokoro" in low or (sub / "voices.bin").is_file()
        packs.append(
            {
                "id": sub.name,
                "name": meta_display or sub.name,
                "display_name": meta_display or sub.name,
                "model_file": onnx_files[0].name,
                "is_kokoro": is_kokoro,
                "has_tokens": (sub / "tokens.txt").is_file(),
                "has_lexicon": (sub / "lexicon.txt").is_file() or (sub / "lexicon-zh.txt").is_file(),
                "speakers": meta_speakers,
                "speaker_hint": "24kHz Apache-2.0 免费商用中文主力包（已精选 11 位男女声线）" if is_kokoro else "自定义 Sherpa-ONNX 离线语音包",
            }
        )
    return packs


_ALLOWED_PACK_EXTS = (".tar.bz2", ".tar.gz", ".tgz", ".zip")
_MAX_PACK_ARCHIVE_BYTES = 600 * 1024 * 1024
_MAX_PACK_EXTRACTED_BYTES = 1536 * 1024 * 1024
_MAX_PACK_FILES = 5000
_FORBIDDEN_PACK_EXTS = {
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".mjs", ".cjs", ".msi",
    ".scr", ".lnk", ".hta", ".com", ".dll", ".so", ".pyd", ".py", ".pyw",
    ".sh", ".bash", ".zsh", ".reg", ".inf",
}
_SAFE_PACK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def _voice_pack_archive_ext(filename: str) -> str:
    low = os.path.basename(str(filename or "")).lower()
    for ext in _ALLOWED_PACK_EXTS:
        if low.endswith(ext):
            return ext
    return ""


_WIN_INVALID_PACK_CHARS = set('<>:"|?*')


def _safe_pack_entry_relpath(raw_name: str) -> Path | None:
    s = str(raw_name or "")
    if "\x00" in s:
        raise ValueError("安全拦截：压缩包内包含非法空字符路径")
    norm = s.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        raise ValueError("安全拦截：压缩包内禁止包含绝对路径或盘符")
    parts = [p for p in norm.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError("安全拦截：压缩包内禁止包含路径穿越条目 (..)")
    for p in parts:
        if p.endswith((" ", ".")):
            raise ValueError("安全拦截：压缩包路径包含非法结尾空格或点")
        if any(ch in _WIN_INVALID_PACK_CHARS or ord(ch) < 32 for ch in p):
            raise ValueError("安全拦截：压缩包路径包含非法字符")
        if p.split(".", 1)[0].upper() in _WIN_RESERVED_PACK_NAMES:
            raise ValueError("安全拦截：压缩包包含 Windows 系统保留设备名")
    if not parts:
        return None
    return Path(*parts)


_WIN_RESERVED_PACK_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _ascii_safe_pack_id(orig_filename: str, root_dir: Path) -> str:
    base = os.path.basename(str(orig_filename or ""))
    ext = _voice_pack_archive_ext(base)
    stem = base[: -len(ext)] if ext else os.path.splitext(base)[0]
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    ascii_stem = re.sub(r"_+", "_", ascii_stem)[:56]
    if len(ascii_stem) < 2:
        ascii_stem = f"custom_pack_{secrets.token_hex(4)}"
    if ascii_stem.split(".", 1)[0].upper() in _WIN_RESERVED_PACK_NAMES:
        ascii_stem = f"pack_{ascii_stem}"
    cand = ascii_stem
    if (root_dir / cand).exists():
        cand = f"{ascii_stem[:48]}_{secrets.token_hex(3)}"
    return cand


def _check_pack_member_ext(rel_path: Path) -> None:
    ext = rel_path.suffix.lower()
    if ext in _FORBIDDEN_PACK_EXTS:
        raise ValueError(f"安全拦截：压缩包包含禁止的可执行或脚本文件 ({ext})")


def import_voice_pack_archive(tmp_archive_path: Path, orig_filename: str, display_name: str = "") -> dict[str, Any]:
    """Safely extract and validate an uploaded Sherpa-ONNX voice pack archive into pure ASCII folder inside `VOICE_PACKS_DIR`."""
    ensure_replay_dirs()
    ext = _voice_pack_archive_ext(orig_filename)
    if not ext:
        raise ValueError("仅支持导入 .zip / .tar.bz2 / .tar.gz / .tgz 格式的声音包")
    if not tmp_archive_path.is_file():
        raise ValueError("上传的声音包临时文件丢失，请重试")
    arch_size = tmp_archive_path.stat().st_size
    if arch_size <= 0:
        raise ValueError("上传的声音包为空文件")
    if arch_size > _MAX_PACK_ARCHIVE_BYTES:
        raise ValueError("声音包压缩体积超过 600 MB 上限，请改用「打开目录」手动拷入")

    stage_dir = VOICE_PACKS_DIR / f".tmp_import_{secrets.token_hex(6)}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    stage_resolved = stage_dir.resolve()
    total_extracted = 0
    file_count = 0

    try:
        if ext == ".zip":
            with zipfile.ZipFile(tmp_archive_path, "r") as zf:
                for info in zf.infolist():
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        raise ValueError("安全拦截：压缩包内禁止包含符号链接")
                    rel = _safe_pack_entry_relpath(info.filename)
                    if rel is None or info.is_dir():
                        continue
                    _check_pack_member_ext(rel)
                    file_count += 1
                    if file_count > _MAX_PACK_FILES:
                        raise ValueError("安全拦截：压缩包内文件数量超过 5,000 个上限")
                    dest = (stage_dir / rel).resolve()
                    if not dest.is_relative_to(stage_resolved):
                        raise ValueError("安全拦截：压缩包解压路径越界")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(dest, "wb") as dst:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            total_extracted += len(chunk)
                            if total_extracted > _MAX_PACK_EXTRACTED_BYTES:
                                raise ValueError("安全拦截：解压后总体积超过 1.5 GB 上限")
                            dst.write(chunk)
        else:
            mode_str = "r:bz2" if ext == ".tar.bz2" else "r:gz"
            with tarfile.open(tmp_archive_path, mode_str) as tf:
                for member in tf.getmembers():
                    if member.issym() or member.islnk():
                        raise ValueError("安全拦截：压缩包内禁止包含符号链接或硬链接")
                    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                        raise ValueError("安全拦截：压缩包内禁止包含特殊设备文件")
                    rel = _safe_pack_entry_relpath(member.name)
                    if rel is None or member.isdir():
                        continue
                    if not member.isfile():
                        continue
                    _check_pack_member_ext(rel)
                    file_count += 1
                    if file_count > _MAX_PACK_FILES:
                        raise ValueError("安全拦截：压缩包内文件数量超过 5,000 个上限")
                    dest = (stage_dir / rel).resolve()
                    if not dest.is_relative_to(stage_resolved):
                        raise ValueError("安全拦截：压缩包解压路径越界")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, open(dest, "wb") as dst:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            total_extracted += len(chunk)
                            if total_extracted > _MAX_PACK_EXTRACTED_BYTES:
                                raise ValueError("安全拦截：解压后总体积超过 1.5 GB 上限")
                            dst.write(chunk)

        # Strip single top-level wrapper folder (e.g. kokoro-int8-multi-lang-v1_1/...)
        content_root = stage_dir
        for _ in range(4):
            entries = list(content_root.iterdir())
            if len(entries) == 1 and entries[0].is_dir():
                content_root = entries[0]
            else:
                break

        top_onnx = list(content_root.glob("*.onnx"))
        if not top_onnx:
            raise ValueError("压缩包内未找到有效的 .onnx 语音模型文件")

        with _TTS_LOCK:
            pack_id = _ascii_safe_pack_id(orig_filename, VOICE_PACKS_DIR)
            raw_stem = os.path.basename(str(orig_filename or ""))
            raw_stem = raw_stem[: -len(ext)] if ext else raw_stem
            clean_display = str(display_name or raw_stem or pack_id).strip()[:80]

            meta_fp = content_root / "pack_meta.json"
            if not meta_fp.is_file() or clean_display:
                meta_obj: dict[str, Any] = {}
                if meta_fp.is_file():
                    try:
                        loaded = json.loads(meta_fp.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            meta_obj.update(loaded)
                    except Exception:
                        pass
                meta_obj["display_name"] = clean_display
                tmp_meta = meta_fp.with_name(f".{meta_fp.name}.{os.getpid()}.tmp")
                try:
                    tmp_meta.write_text(json.dumps(meta_obj, ensure_ascii=False, indent=2), encoding="utf-8")
                    for _att in range(5):
                        try:
                            os.replace(tmp_meta, meta_fp)
                            break
                        except (PermissionError, OSError):
                            if _att == 4:
                                raise
                            time.sleep(0.015 * (_att + 1))
                except Exception:
                    tmp_meta.unlink(missing_ok=True)
                    raise

            target_dir = (VOICE_PACKS_DIR / pack_id).resolve()
            if not target_dir.is_relative_to(VOICE_PACKS_DIR.resolve()):
                raise ValueError("安全拦截：目标声音包目录越界")
            shutil.move(str(content_root), str(target_dir))
            _OFFLINE_TTS_CACHE.pop(pack_id, None)
        log_event("INFO", f"已导入离线声音包: id={pack_id}, files={file_count}")
        return {"pack_id": pack_id, "display_name": clean_display, "tts": get_public_tts_config()}
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def delete_offline_voice_pack(pack_id: str) -> dict[str, Any]:
    """Safely remove an installed offline voice pack by validated ASCII ID and clear its engine cache."""
    ensure_replay_dirs()
    pid = str(pack_id or "").strip()
    if not pid or ".." in pid or not _SAFE_PACK_ID_RE.match(pid):
        raise ValueError("非法的声音包标识")
    root = VOICE_PACKS_DIR.resolve()
    target = (VOICE_PACKS_DIR / pid).resolve()
    if target.parent != root or not target.is_relative_to(root):
        raise ValueError("安全拦截：拒绝删除目录外路径")
    if not target.is_dir():
        raise FileNotFoundError("找不到指定的离线声音包")
    shutil.rmtree(target)
    with _TTS_LOCK:
        _OFFLINE_TTS_CACHE.pop(pid, None)
    # Safely reset default_voice if it pointed to the deleted pack
    cfg = _load_raw_tts_config()
    if str(cfg.get("default_voice") or "").startswith(f"offline:{pid}:"):
        cfg["default_voice"] = "zh-CN-XiaoxiaoNeural"
        with _TTS_LOCK:
            tmp = TTS_CONFIG_FILE.with_name(f".{TTS_CONFIG_FILE.name}.{secrets.token_hex(4)}.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, TTS_CONFIG_FILE)
    log_event("INFO", f"已移除离线声音包: id={pid}")
    return {"deleted": pid, "tts": get_public_tts_config()}


# Benchmark-verified Chinese speaker whitelist for kokoro-int8-multi-lang-v1_1 (exact id2speaker names)
KOKORO_CURATED_VOICES: list[tuple[int, str, str]] = [
    (3, "F", "Kokoro 24k · 清亮女声（默认 · zf_001）"),
    (4, "F", "Kokoro 24k · 温柔女声（zf_002）"),
    (5, "F", "Kokoro 24k · 沉稳御姐（zf_003）"),
    (10, "F", "Kokoro 24k · 饱满叙事女声（zf_008）"),
    (20, "F", "Kokoro 24k · 轻快少女（zf_028）"),
    (45, "F", "Kokoro 24k · 舒缓女旁白（zf_078）"),
    (58, "M", "Kokoro 24k · 清朗青年男声（zm_009）"),
    (59, "M", "Kokoro 24k · 低沉男声（zm_010）"),
    (60, "M", "Kokoro 24k · 浑厚大叔/守密人（zm_011）"),
    (70, "M", "Kokoro 24k · 稳重男旁白（zm_031）"),
    (85, "M", "Kokoro 24k · 温和男声（zm_061）"),
]


def _build_offline_voice_options(packs: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not packs:
        return []
    out: list[dict[str, str]] = []
    for p in packs:
        pid = p["id"]
        dname = p.get("display_name") or p.get("name") or pid
        custom_spks = p.get("speakers") or []
        if custom_spks:
            for sp in custom_spks:
                try:
                    sid = max(0, int(sp.get("sid", 0)))
                except (TypeError, ValueError):
                    continue
                lbl = str(sp.get("label") or f"{dname} · {sid}号").strip()
                out.append({"id": f"offline:{pid}:sid{sid}", "label": lbl, "gender": str(sp.get("gender") or "N"), "provider": "offline_voice_pack", "pack_id": pid, "pack_name": dname})
            continue
        if p.get("is_kokoro") or "kokoro" in pid.lower():
            for sid, gender, lbl in KOKORO_CURATED_VOICES:
                out.append({"id": f"offline:{pid}:sid{sid}", "label": lbl, "gender": gender, "provider": "offline_voice_pack", "pack_id": pid, "pack_name": dname})
        else:
            out.append({"id": f"offline:{pid}:sid0", "label": f"自定义离线 · {dname} (0号)", "gender": "N", "provider": "offline_voice_pack", "pack_id": pid, "pack_name": dname})
    return out


_TTS_OOV_BRACKETS_RE = re.compile(r"[（）【】「」『』《》〈〉()\[\]{}]+")
_TTS_NOISE_SYMBOLS_RE = re.compile(r"[*_~`#^<>|\\]+")
_TTS_DICE_RATIO_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_TTS_DICE_EXPR_RE = re.compile(r"\b(\d*)[dD](\d+)\b")
_TTS_ELLIPSIS_RE = re.compile(r"…+|\.{2,}")
_TTS_MULTI_COMMA_RE = re.compile(r"[，,、]{2,}")
_TTS_MULTI_SPACE_RE = re.compile(r"\s+")


def _normalize_tts_text(text: str) -> str:
    """Clean TRPG symbols & OOV characters so Kokoro 24kHz Chinese synthesis reads naturally with zero OOV drops."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = _TTS_ELLIPSIS_RE.sub("，", s)
    s = _TTS_DICE_EXPR_RE.sub(lambda m: f"{m.group(1) or '1'} D {m.group(2)}", s)
    s = _TTS_DICE_RATIO_RE.sub(r"\1 比 \2", s)
    s = s.replace("=", " 等于 ").replace("/", " ")
    s = _TTS_OOV_BRACKETS_RE.sub("，", s)
    s = _TTS_NOISE_SYMBOLS_RE.sub("", s)
    s = s.replace("—", "，").replace("——", "，").replace("·", "，")
    s = _TTS_MULTI_COMMA_RE.sub("，", s)
    s = re.sub(r"^[，,、。！？；：:.\s]+", "", s)
    s = re.sub(r"([。！？；!?])[，,、]+", r"\1", s)
    s = re.sub(r"[，,、]+\s*([。！？；!?])", r"\1", s)
    s = _TTS_MULTI_SPACE_RE.sub(" ", s).strip()
    # Clean stray trailing comma or ensure short interjections end cleanly
    s = re.sub(r"[，,、]+$", "", s).strip()
    if s and s[-1] not in "。！？!?；;":
        s += "。"
    return s


def _split_tts_chunks(text: str, max_chars: int = 45) -> list[str]:
    """Split normalized Chinese text along sentence/comma boundaries so long lines stay stable & well-paced."""
    s = str(text or "").strip()
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]
    raw_parts = [p.strip() for p in re.split(r"(?<=[。！？；!?;])", s) if p.strip()]
    chunks: list[str] = []
    for part in raw_parts:
        if len(part) <= max_chars:
            chunks.append(part)
            continue
        sub_parts = [sp.strip() for sp in re.split(r"(?<=[，、,])", part) if sp.strip()]
        buf = ""
        for sp in sub_parts:
            if not buf:
                buf = sp
            elif len(buf) + len(sp) <= max_chars:
                buf += sp
            else:
                chunks.append(buf)
                buf = sp
        if buf:
            chunks.append(buf)
    # Hard-wrap any still-oversized unpunctuated segment
    final_chunks: list[str] = []
    for c in chunks:
        while len(c) > max_chars:
            final_chunks.append(c[:max_chars])
            c = c[max_chars:]
        if c:
            if final_chunks and len(c) < 4 and len(final_chunks[-1]) + len(c) <= max_chars + 4:
                final_chunks[-1] += c
            else:
                final_chunks.append(c)
    return final_chunks


def _postprocess_pcm_samples(raw_samples: Any, sample_rate: int) -> list[float]:
    """Remove DC offset, normalize peak to 0.92 (gain-capped), and apply 15ms fade-in/out to eliminate clicks & clipping."""
    vals = [float(x) for x in raw_samples if math.isfinite(float(x))]
    n = len(vals)
    if n == 0:
        return []
    mean = sum(vals) / n
    centered = [v - mean for v in vals]
    peak = max((abs(v) for v in centered), default=0.0)
    if peak > 1e-4:
        gain = min(6.0, 0.92 / peak)
        centered = [v * gain for v in centered]
    fade_n = min(n // 2, max(1, int(sample_rate * 0.015)))
    for i in range(fade_n):
        w = i / float(fade_n)
        centered[i] *= w
        centered[n - 1 - i] *= w
    return centered


def _get_or_create_offline_tts(pack_id: str) -> Any:
    """Load & cache a Sherpa-ONNX OfflineTts engine supporting both Kokoro 24kHz and custom VITS packs.
    Temporarily chdirs into `pack_dir` under `_TTS_LOCK` so all C++ ONNX/OpenFst paths are pure ASCII filenames,
    making it 100% immune to Chinese folder names regardless of process CWD or NTFS 8.3 short-path settings.
    """
    with _TTS_LOCK:
        if pack_id in _OFFLINE_TTS_CACHE:
            return _OFFLINE_TTS_CACHE[pack_id]

        import sherpa_onnx

        pack_dir = VOICE_PACKS_DIR / pack_id
        onnx_files = sorted(pack_dir.glob("*.onnx"))
        if not onnx_files:
            raise FileNotFoundError(f"离线声音包缺少 .onnx 模型文件: {pack_id}")
        model_name = onnx_files[0].name
        tokens_name = "tokens.txt" if (pack_dir / "tokens.txt").is_file() else ""
        voices_name = "voices.bin" if (pack_dir / "voices.bin").is_file() else ""

        # Strict official FST ordering for Kokoro Chinese frontend (never alphabetical!)
        is_kokoro = bool(voices_name or "kokoro" in pack_id.lower())
        if is_kokoro:
            ordered_fsts = ("phone-zh.fst", "date-zh.fst", "number-zh.fst")
        else:
            ordered_fsts = ("phone.fst", "date.fst", "number.fst", "new_heteronym.fst")
        rule_fsts = ",".join(fn for fn in ordered_fsts if (pack_dir / fn).is_file())

        orig_cwd = os.getcwd()
        try:
            os.chdir(str(pack_dir))
            if is_kokoro:
                data_dir = "espeak-ng-data" if (pack_dir / "espeak-ng-data").is_dir() else ""
                dict_dir = "dict" if (pack_dir / "dict").is_dir() else ""
                lex_list = [n for n in ("lexicon-us-en.txt", "lexicon-zh.txt") if (pack_dir / n).is_file()]
                kokoro_cfg = sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=model_name,
                    voices=voices_name,
                    tokens=tokens_name,
                    data_dir=data_dir,
                    dict_dir=dict_dir,
                    lexicon=",".join(lex_list),
                    lang="zh",
                )
                tts_cfg = sherpa_onnx.OfflineTtsConfig(
                    model=sherpa_onnx.OfflineTtsModelConfig(kokoro=kokoro_cfg, num_threads=2),
                    rule_fsts=rule_fsts,
                )
            else:
                lexicon_name = "lexicon.txt" if (pack_dir / "lexicon.txt").is_file() else ""
                vits_cfg = sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=model_name,
                    tokens=tokens_name,
                    lexicon=lexicon_name,
                )
                tts_cfg = sherpa_onnx.OfflineTtsConfig(
                    model=sherpa_onnx.OfflineTtsModelConfig(vits=vits_cfg, num_threads=2),
                    rule_fsts=rule_fsts,
                )
            engine = sherpa_onnx.OfflineTts(tts_cfg)
        finally:
            os.chdir(orig_cwd)

        _OFFLINE_TTS_CACHE[pack_id] = engine
        return engine


def _load_raw_tts_config() -> dict[str, Any]:
    ensure_replay_dirs()
    default_cfg = {
        "provider": "edge_tts",
        "default_voice": "zh-CN-XiaoxiaoNeural",
        "rate": 0,
        "external_model": "tts-1",
        "external_endpoint_enc": "",
        "external_api_key_enc": "",
    }
    with _TTS_LOCK:
        if not TTS_CONFIG_FILE.is_file():
            return default_cfg
        try:
            raw = json.loads(TTS_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                default_cfg.update(raw)
        except Exception:
            pass
    return default_cfg


def _enc_secret(plain: str) -> str:
    s = (plain or "").strip()
    if not s:
        return ""
    return base64.b64encode(dpapi_protect(s.encode("utf-8"))).decode("ascii")


def _dec_secret(enc_b64: str) -> str:
    if not enc_b64:
        return ""
    try:
        return dpapi_unprotect(base64.b64decode(enc_b64)).decode("utf-8").strip()
    except Exception:
        return ""


def get_public_tts_config() -> dict[str, Any]:
    """Return strictly sanitized TTS config to frontend (zero plaintext keys or local endpoint URLs!)."""
    cfg = _load_raw_tts_config()
    packs = scan_offline_voice_packs()
    prov = cfg.get("provider") or "edge_tts"
    has_ep = bool(cfg.get("external_endpoint_enc"))
    has_key = bool(cfg.get("external_api_key_enc"))
    edge_voices = [{**v, "provider": "edge_tts"} for v in BUILTIN_EDGE_VOICES]
    offline_voices = _build_offline_voice_options(packs)
    voice_groups: list[dict[str, Any]] = [
        {
            "id": "edge_tts",
            "label": "微软 Edge-TTS（云端神经 · 推荐）",
            "provider": "edge_tts",
            "voices": edge_voices,
        }
    ]
    for p in packs:
        pid = p["id"]
        dname = p.get("display_name") or p.get("name") or pid
        p_voices = [v for v in offline_voices if v.get("pack_id") == pid]
        if p_voices:
            voice_groups.append(
                {
                    "id": f"pack:{pid}",
                    "label": f"本地语音包 · {dname}",
                    "provider": "offline_voice_pack",
                    "pack_id": pid,
                    "voices": p_voices,
                }
            )
    if has_ep or has_key or prov in ("openai_tts", "fish_audio", "gpt_sovits"):
        ext_prov = prov if prov in ("openai_tts", "fish_audio", "gpt_sovits") else "openai_tts"
        voice_groups.append(
            {
                "id": "external",
                "label": f"外部保密插座（{ext_prov}）",
                "provider": ext_prov,
                "voices": [{"id": "external:default", "label": "使用外部插座默认音色", "gender": "N", "provider": ext_prov}],
            }
        )
    voices = edge_voices + offline_voices
    return {
        "provider": prov,
        "default_voice": cfg.get("default_voice") or "zh-CN-XiaoxiaoNeural",
        "rate": int(cfg.get("rate") or 0),
        "external_model": cfg.get("external_model") or "tts-1",
        "has_api_key": has_key,
        "has_endpoint": has_ep,
        "edge_tts_installed": _has_edge_tts_pkg(),
        "sherpa_onnx_installed": _has_sherpa_onnx_pkg(),
        "offline_packs": packs,
        "offline_pack_rel_dir": "config/extension_data/replay_studio/voice_packs/",
        "voices": voices,
        "voice_groups": voice_groups,
        "providers": EXTERNAL_TTS_PROVIDERS,
    }


_BLOCKED_METADATA_HOSTS = {"metadata.google.internal", "metadata"}
_BLOCKED_INTERNAL_HOSTS = {"localhost", "ip6-localhost", "ip6-loopback"}
_BLOCKED_INTERNAL_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".localhost")


def _studio_self_ports() -> set[int]:
    ports = {17860}
    for cand in (os.environ.get("TRPG_STUDIO_PORT"), sys.argv[1] if len(sys.argv) > 1 else None):
        if cand is None:
            continue
        s = str(cand).strip()
        if s.isdigit():
            p = int(s)
            if 1024 <= p <= 65535:
                ports.add(p)
    return ports


def _assert_safe_tts_endpoint(raw_url: str, *, allow_local: bool = False) -> str:
    """Validate external TTS endpoint against SSRF (loopback/private/link-local/metadata/credentials)."""
    u = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(u)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("外部插座地址必须以 http:// 或 https:// 开头")
    if parsed.username or parsed.password:
        raise ValueError("安全拦截：外部配音地址不能包含内嵌账号密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("安全拦截：外部配音地址缺少有效域名")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("安全拦截：禁止访问云元数据地址")
    if not allow_local and (host in _BLOCKED_INTERNAL_HOSTS or host.endswith(_BLOCKED_INTERNAL_SUFFIXES)):
        raise ValueError("安全拦截：外部云配音插座禁止访问本机或内网地址")

    port = parsed.port or (443 if scheme == "https" else 80)

    def _check_ip(ip_str: str) -> None:
        ip_obj = ipaddress.ip_address(ip_str.split("%")[0])
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
            ip_obj = ip_obj.ipv4_mapped
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
            raise ValueError("安全拦截：禁止访问云元数据、链路本地或保留内网地址")
        if not allow_local:
            if ip_obj.is_loopback or ip_obj.is_private:
                raise ValueError("安全拦截：外部云配音插座禁止访问本机回环或局域网内网地址")
        elif ip_obj.is_loopback and port in _studio_self_ports():
            raise ValueError("安全拦截：本地配音插座禁止指向工作台自身端口")

    try:
        _check_ip(host)
    except ValueError as ve:
        if str(ve).startswith("安全拦截"):
            raise

    try:
        addr_infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError("无法解析外部配音接口域名，请检查地址或网络连接") from exc
    if not addr_infos:
        raise ValueError("无法解析外部配音接口域名，请检查地址或网络连接")
    for _fam, _stype, _proto, _canon, sockaddr in addr_infos:
        _check_ip(str(sockaddr[0]))

    return u.rstrip("/")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 30x redirects on external TTS calls to prevent SSRF bypasses."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("安全拦截：外部配音接口禁止 HTTP 重定向跳转")


def save_tts_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = _load_raw_tts_config()
    prov = str(patch.get("provider") or cfg["provider"]).strip()
    valid_ids = {p["id"] for p in EXTERNAL_TTS_PROVIDERS}
    if prov in valid_ids:
        cfg["provider"] = prov
    if "default_voice" in patch and str(patch["default_voice"]).strip():
        cfg["default_voice"] = str(patch["default_voice"]).strip()
    if "rate" in patch:
        cfg["rate"] = max(-50, min(50, int(patch.get("rate") or 0)))
    if "external_model" in patch and str(patch["external_model"]).strip():
        cfg["external_model"] = str(patch["external_model"]).strip()[:64]

    # Secrets are DPAPI-encrypted at rest and never echoed back
    if "external_api_key" in patch:
        raw_k = str(patch["external_api_key"] or "").strip()
        if raw_k == "__CLEAR__":
            cfg["external_api_key_enc"] = ""
        elif raw_k:
            cfg["external_api_key_enc"] = _enc_secret(raw_k)
    allow_local = cfg["provider"] == "gpt_sovits"
    ep_updated = False
    if "external_endpoint" in patch:
        raw_ep = str(patch["external_endpoint"] or "").strip()
        if raw_ep == "__CLEAR__":
            cfg["external_endpoint_enc"] = ""
            ep_updated = True
        elif raw_ep:
            safe_ep = _assert_safe_tts_endpoint(raw_ep, allow_local=allow_local)
            cfg["external_endpoint_enc"] = _enc_secret(safe_ep)
            ep_updated = True
    if not ep_updated and "provider" in patch and cfg["provider"] in ("openai_tts", "fish_audio") and cfg.get("external_endpoint_enc"):
        existing_ep = _dec_secret(cfg.get("external_endpoint_enc") or "")
        if existing_ep:
            _assert_safe_tts_endpoint(existing_ep, allow_local=False)

    ensure_replay_dirs()
    with _TTS_LOCK:
        tmp = TTS_CONFIG_FILE.with_name(f".{TTS_CONFIG_FILE.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, TTS_CONFIG_FILE)
    log_event("INFO", f"更新配音插座配置: provider={cfg['provider']}")
    return get_public_tts_config()


_EDGE_VOICE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}-.+Neural$")


def _resolve_tts_route(raw_voice: str, cfg: dict[str, Any]) -> tuple[str, str, str | None]:
    """Resolve effective `(provider, voice_id, error_msg)` from a character's voice prefix for mixed-source dubbing."""
    global_prov = str(cfg.get("provider") or "edge_tts").strip()
    def_voice = str(cfg.get("default_voice") or "zh-CN-XiaoxiaoNeural").strip()
    rv = str(raw_voice or "").strip()

    if rv.startswith("offline:"):
        parts = rv.split(":")
        req_pid = parts[1].strip() if len(parts) >= 2 else ""
        if req_pid and "aishell3" in req_pid.lower():
            return "offline_voice_pack", rv, "已下架旧版 aishell3 模型，请在配音插座改选其他声音包或 Edge-TTS 声线"
        packs = scan_offline_voice_packs()
        if req_pid and not any(p["id"] == req_pid for p in packs):
            return "offline_voice_pack", rv, f"所选本地语音包「{req_pid}」不存在或已移除，请在配音插座重新选择声线"
        return "offline_voice_pack", rv, None

    if _EDGE_VOICE_RE.match(rv):
        return "edge_tts", rv, None

    if rv.startswith("external:"):
        ext_prov = global_prov if global_prov in ("openai_tts", "fish_audio", "gpt_sovits") else "openai_tts"
        sub = rv[len("external:") :].strip()
        use_v = "" if (not sub or sub == "default") else sub
        return ext_prov, use_v, None

    # Empty or unrecognized voice -> follow global default provider cleanly
    if global_prov == "edge_tts":
        use_v = def_voice if (def_voice and not def_voice.startswith("offline:")) else "zh-CN-XiaoxiaoNeural"
        return "edge_tts", use_v, None
    if global_prov == "offline_voice_pack":
        return "offline_voice_pack", def_voice if def_voice.startswith("offline:") else "", None
    return global_prov, rv or def_voice, None


async def synthesize_preview(text: str, voice: str = "", rate: int = 0) -> dict[str, Any]:
    """Synthesize a single dialogue line via per-voice mixed-source routing (Edge / per-pack Offline / External)."""
    clean_text = str(text or "").strip()
    if not clean_text:
        return {"ok": False, "error": "试听台词不能为空"}
    clean_text = clean_text[:300]

    cfg = _load_raw_tts_config()
    raw_voice = (voice or "").strip()
    use_rate = max(-50, min(50, int(rate if rate is not None else cfg.get("rate") or 0)))

    prov, use_voice, route_err = _resolve_tts_route(raw_voice, cfg)
    if route_err:
        return {"ok": False, "error": route_err}

    if prov == "browser_speech":
        return {"ok": True, "mode": "browser_speech", "text": clean_text, "rate": use_rate}

    if prov == "offline_voice_pack":
        packs = scan_offline_voice_packs()
        if not packs or not _has_sherpa_onnx_pkg():
            tip = (
                "未检测到离线声音包，请将免费商用 24kHz ONNX 声音包（如 kokoro-int8-multi-lang-v1_1）解压到扩展数据目录 voice_packs/ 中；当前先用浏览器朗读试听。"
                if not packs
                else "已检测到本地离线声音包，但当前 Python 环境未安装 sherpa-onnx，先用浏览器朗读试听。"
            )
            return {
                "ok": True,
                "mode": "browser_speech",
                "fallback_notice": tip,
                "text": clean_text,
                "rate": use_rate,
            }
        try:
            import wave
            import struct

            norm_text = _normalize_tts_text(clean_text)
            if not norm_text:
                return {"ok": False, "error": "预处理后无可朗读文字"}

            # Prefer Kokoro 24kHz pack when multiple packs exist
            kokoro_packs = [p for p in packs if "kokoro" in p["id"].lower()]
            pack_id = kokoro_packs[0]["id"] if kokoro_packs else packs[0]["id"]
            allowed_kokoro_sids = {sid for sid, _g, _l in KOKORO_CURATED_VOICES}
            sid = 3 if "kokoro" in pack_id.lower() else 0
            if use_voice.startswith("offline:"):
                parts = use_voice.split(":")
                if len(parts) >= 2 and parts[1].strip():
                    req_pid = parts[1].strip()
                    if any(p["id"] == req_pid for p in packs):
                        pack_id = req_pid
                if len(parts) >= 3 and parts[2].strip():
                    sid_raw = re.sub(r"^sid", "", parts[2].strip(), flags=re.IGNORECASE)
                    if sid_raw.isdigit():
                        cand_sid = max(0, int(sid_raw))
                        if "kokoro" in pack_id.lower() and cand_sid not in allowed_kokoro_sids:
                            sid = 3
                        else:
                            sid = cand_sid
            ensure_replay_dirs()
            ckey = hashlib.sha256(f"offline_v2|{pack_id}|{sid}|{use_rate}|{norm_text}".encode("utf-8")).hexdigest()[:20]
            wav_fp = TTS_CACHE_DIR / f"{ckey}.wav"
            if wav_fp.is_file() and wav_fp.stat().st_size > 128:
                b64 = base64.b64encode(wav_fp.read_bytes()).decode("ascii")
                return {"ok": True, "mode": "audio_data", "cached": True, "audio_data_url": f"data:audio/wav;base64,{b64}"}

            tts_engine = _get_or_create_offline_tts(pack_id)
            speed = max(0.6, min(1.6, 1.0 + use_rate / 100.0))
            chunks = _split_tts_chunks(norm_text, max_chars=45)
            merged_pcm: list[float] = []
            sample_rate = 24000
            for ci, chunk in enumerate(chunks):
                audio = tts_engine.generate(chunk, sid=sid, speed=speed)
                sample_rate = int(audio.sample_rate)
                seg = _postprocess_pcm_samples(audio.samples, sample_rate)
                if not seg:
                    continue
                if merged_pcm:
                    merged_pcm.extend([0.0] * int(sample_rate * 0.12))
                merged_pcm.extend(seg)
            if not merged_pcm:
                raise RuntimeError("离线语音引擎返回空波形")
            with wave.open(str(wav_fp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                pcm = [max(-32768, min(32767, int(s * 32767))) for s in merged_pcm]
                wf.writeframes(struct.pack(f"<{len(pcm)}h", *pcm))
            b64 = base64.b64encode(wav_fp.read_bytes()).decode("ascii")
            return {"ok": True, "mode": "audio_data", "cached": False, "audio_data_url": f"data:audio/wav;base64,{b64}"}
        except Exception as exc:
            log_event("WARNING", f"离线声音包合成失败，回退浏览器语音: {exc}")
            return {
                "ok": True,
                "mode": "browser_speech",
                "fallback_notice": humanize_error(exc, "离线声音包试听") + "（已切换浏览器语音兜底）",
                "text": clean_text,
                "rate": use_rate,
            }

    # Cache key based on provider + voice + rate + text
    ensure_replay_dirs()
    ckey = hashlib.sha256(f"{prov}|{use_voice}|{use_rate}|{clean_text}".encode("utf-8")).hexdigest()[:20]
    cache_fp = TTS_CACHE_DIR / f"{ckey}.mp3"
    if cache_fp.is_file() and cache_fp.stat().st_size > 128:
        b64 = base64.b64encode(cache_fp.read_bytes()).decode("ascii")
        return {"ok": True, "mode": "audio_data", "cached": True, "audio_data_url": f"data:audio/mpeg;base64,{b64}"}

    if prov == "edge_tts":
        if not _has_edge_tts_pkg():
            log_event("INFO", "本机未安装 edge_tts，已优雅回退浏览器语音朗读")
            return {
                "ok": True,
                "mode": "browser_speech",
                "fallback_notice": "当前环境未安装轻量 Edge-TTS 库，已自动切换浏览器语音试听。",
                "text": clean_text,
                "rate": use_rate,
            }
        try:
            import edge_tts

            rate_str = f"{use_rate:+d}%"
            comm = edge_tts.Communicate(clean_text, use_voice, rate=rate_str)
            await comm.save(str(cache_fp))
            b64 = base64.b64encode(cache_fp.read_bytes()).decode("ascii")
            return {"ok": True, "mode": "audio_data", "cached": False, "audio_data_url": f"data:audio/mpeg;base64,{b64}"}
        except Exception as exc:
            log_event("WARNING", f"Edge-TTS 合成失败，回退浏览器语音: {exc}")
            return {
                "ok": True,
                "mode": "browser_speech",
                "fallback_notice": humanize_error(exc, "Edge-TTS 试听") + "（已切换浏览器语音兜底）",
                "text": clean_text,
                "rate": use_rate,
            }

    if prov == "openai_tts":
        ep = _dec_secret(cfg.get("external_endpoint_enc") or "") or "https://api.openai.com/v1"
        api_key = _dec_secret(cfg.get("external_api_key_enc") or "")
        if not api_key:
            return {"ok": False, "error": "请先在配音插座中填写 OpenAI TTS 兼容密钥"}
        try:
            safe_ep = _assert_safe_tts_endpoint(ep, allow_local=False)
            url = safe_ep + "/audio/speech"
            body = json.dumps(
                {"model": cfg.get("external_model") or "tts-1", "input": clean_text, "voice": use_voice or "alloy"},
                ensure_ascii=False,
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(req, timeout=15) as resp:
                audio_bytes = resp.read()
            cache_fp.write_bytes(audio_bytes)
            b64 = base64.b64encode(audio_bytes).decode("ascii")
            return {"ok": True, "mode": "audio_data", "cached": False, "audio_data_url": f"data:audio/mpeg;base64,{b64}"}
        except Exception as exc:
            log_event("ERROR", f"OpenAI TTS 外部插座请求失败: {exc}")
            return {"ok": False, "error": humanize_error(exc, "外部 TTS 合成")}

    return {
        "ok": True,
        "mode": "browser_speech",
        "fallback_notice": f"外部插座「{prov}」已预留配置通道，当前试听先使用浏览器语音兜底。",
        "text": clean_text,
        "rate": use_rate,
    }


def synthesize_windows_sapi_wav(text: str, out_wav: Path, rate: int = 0) -> Path | None:
    """Zero-dependency offline Windows SAPI5 fallback to synthesize a real .wav file during MP4 export."""
    if os.name != "nt":
        return None
    clean = str(text or "").strip()[:300]
    if not clean:
        return None
    import subprocess
    import tempfile

    # Map -50..+50 percentage rate into SAPI5 -5..+5 range cleanly
    sapi_rate = max(-10, min(10, int(round(int(rate or 0) / 10.0))))
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_txt_fd, tmp_txt_path = tempfile.mkstemp(prefix="rs_sapi_", suffix=".txt")
    try:
        with os.fdopen(tmp_txt_fd, "w", encoding="utf-8") as tf:
            tf.write(clean)
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "try { "
            "$s.Rate = [int]$env:RS_TTS_RATE; "
            "$t = [System.IO.File]::ReadAllText($env:RS_TTS_TXT, [System.Text.Encoding]::UTF8); "
            "$s.SetOutputToWaveFile($env:RS_TTS_OUT); "
            "$s.Speak($t); "
            "} finally { $s.Dispose() }"
        )
        env = dict(os.environ)
        env["RS_TTS_TXT"] = tmp_txt_path
        env["RS_TTS_OUT"] = str(out_wav)
        env["RS_TTS_RATE"] = str(sapi_rate)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=25,
        )
        if proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 200:
            return out_wav
        log_event("WARNING", f"Windows SAPI5 离线兜底合成失败 (rc={proc.returncode})")
        return None
    except Exception as exc:
        log_event("WARNING", f"Windows SAPI5 离线兜底异常: {exc}")
        return None
    finally:
        try:
            Path(tmp_txt_path).unlink(missing_ok=True)
        except OSError:
            pass
