"""O(1) zero-glob local media path resolver for Windows QQNT (`nt_data/Pic`, `Emoji`, `File`) with tiered MD5 caching."""

from __future__ import annotations

import collections
from datetime import datetime
import os
from pathlib import Path
import time
from typing import Any

_COMMON_EXTS = (".jpg", ".png", ".gif", ".webp", ".jpeg", ".bmp")

# Tiered MD5 cache: `(norm_nt_data_dir, md5)` -> `(cached_at_monotonic, matched_month_dir, dict_snapshot)`
# Safeguard rules:
#   1. `not_cached` is NEVER stored in cache (next extraction probes disk immediately).
#   2. `ori` / `emoji_ori` is cached long-term (re-validated via 1 fast `os.path.isfile` if age > 3s).
#   3. `thumb*` / `emoji_thumb` is cached within a 1.5s extraction burst for duplicate stickers,
#      and on any subsequent extraction (> 1.5s) automatically probes `Ori/` first so newly opened
#      full-resolution images in QQ upgrade to `ori` immediately!
_MEDIA_MD5_CACHE: collections.OrderedDict[tuple[str, str], tuple[float, str, dict[str, str]]] = collections.OrderedDict()
_MAX_MEDIA_CACHE = 8192

# Short-lived directory existence cache (`dir_path` -> `(expires_at, exists)`) to avoid thousands of `os.path.isdir` calls
_DIR_EXISTS_CACHE: dict[str, tuple[float, bool]] = {}
_DIR_CACHE_TTL_SEC = 8.0


def clear_media_resolver_cache() -> None:
    """Clear in-memory media MD5 and directory existence caches."""
    _MEDIA_MD5_CACHE.clear()
    _DIR_EXISTS_CACHE.clear()


def _fast_isdir(dir_str: str, now_m: float) -> bool:
    hit = _DIR_EXISTS_CACHE.get(dir_str)
    if hit is not None and now_m < hit[0]:
        return True
    ex = os.path.isdir(dir_str)
    if ex:
        if len(_DIR_EXISTS_CACHE) > 4096:
            _DIR_EXISTS_CACHE.clear()
        _DIR_EXISTS_CACHE[dir_str] = (now_m + _DIR_CACHE_TTL_SEC, True)
    return ex


def _norm_posix(path_str: str) -> str:
    return path_str.replace("\\", "/")


def clean_ntos_path(raw_path: str, nt_data_dir: Path | None = None) -> str:
    """Normalize QQNT `::NTOSFull::` or `::NTOS::` path prefixes into standard filesystem paths."""
    s = (raw_path or "").strip()
    if not s:
        return ""
    if s.startswith("::NTOSFull::"):
        s = s[len("::NTOSFull::") :].strip()
    elif s.startswith("::NTOS::"):
        rel = s[len("::NTOS::") :].strip().lstrip("\\/")
        if nt_data_dir is not None:
            s = os.path.join(str(nt_data_dir), rel)
        else:
            return ""
    return s


def _month_candidates(ts_sec: int) -> list[str]:
    """Return likely `YYYY-MM` folder names around `ts_sec` without scanning directories."""
    months: list[str] = []
    if ts_sec > 0:
        dt = datetime.fromtimestamp(ts_sec)
        y, m = dt.year, dt.month
        months.append(f"{y:04d}-{m:02d}")
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        months.append(f"{ny:04d}-{nm:02d}")
        py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
        months.append(f"{py:04d}-{pm:02d}")
    now_m = datetime.now().strftime("%Y-%m")
    if now_m not in months:
        months.append(now_m)
    return months


def _store_cache(cache_key: tuple[str, str], now_m: float, matched_mdir: str, out: dict[str, Any]) -> None:
    variant = out.get("variant") or "not_cached"
    if variant == "not_cached" or not out.get("local_path"):
        return
    snap = {
        "local_path": str(out.get("local_path") or ""),
        "ori_path": str(out.get("ori_path") or ""),
        "thumb_path": str(out.get("thumb_path") or ""),
        "variant": str(variant),
    }
    _MEDIA_MD5_CACHE[cache_key] = (now_m, matched_mdir, snap)
    _MEDIA_MD5_CACHE.move_to_end(cache_key)
    if len(_MEDIA_MD5_CACHE) > _MAX_MEDIA_CACHE:
        _MEDIA_MD5_CACHE.popitem(last=False)


def resolve_qqnt_image(
    nt_data_dir: Path | None,
    meta: dict[str, Any],
    ts_sec: int = 0,
    recent_pic_months: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve an image entry decoded from `40800` to an existing local file on disk (Ori -> Thumb720 -> Thumb0)."""
    md5 = str(meta.get("md5") or "").lower().strip()
    file_name = str(meta.get("file_name") or "").strip()
    if not md5 and file_name:
        dot = file_name.rfind(".")
        stem = (file_name[:dot] if dot > 0 else file_name).lower()
        if len(stem) == 32 and all(c in "0123456789abcdef" for c in stem):
            md5 = stem

    dot_idx = file_name.rfind(".")
    orig_ext = file_name[dot_idx:].lower() if dot_idx >= 0 else ""
    exts: list[str] = []
    if orig_ext:
        exts.append(orig_ext)
    for e in _COMMON_EXTS:
        if e not in exts:
            exts.append(e)

    out: dict[str, Any] = {
        "md5": md5,
        "file_name": file_name or (f"{md5}{exts[0]}" if md5 else ""),
        "width": int(meta.get("width") or 0),
        "height": int(meta.get("height") or 0),
        "file_size": int(meta.get("file_size") or 0),
        "local_path": "",
        "ori_path": "",
        "thumb_path": "",
        "variant": "not_cached",
    }
    if meta.get("remote_url"):
        out["remote_url"] = str(meta["remote_url"])

    now_m = time.monotonic()
    nt_dir_str = str(nt_data_dir) if nt_data_dir is not None else ""
    cache_key = (os.path.normcase(nt_dir_str), md5) if (nt_dir_str and md5) else ("", "")

    # 0. Tiered MD5 Cache Lookup (with automatic Thumb -> Ori upgrade safeguard!)
    if cache_key[1]:
        cached_entry = _MEDIA_MD5_CACHE.get(cache_key)
        if cached_entry is not None:
            c_ts, c_mdir, c_snap = cached_entry
            c_var = c_snap["variant"]
            c_lp = c_snap["local_path"]
            age = now_m - c_ts

            if c_var in ("ori", "emoji_ori"):
                if age <= 3.0 or os.path.isfile(c_lp):
                    out.update(c_snap)
                    _MEDIA_MD5_CACHE.move_to_end(cache_key)
                    return out
                _MEDIA_MD5_CACHE.pop(cache_key, None)
            else:
                # Cached thumbnail: reuse within 1.5s same-extraction burst; afterwards check if Ori was newly downloaded!
                if age <= 1.5:
                    out.update(c_snap)
                    return out
                if c_mdir:
                    for sub in ("Ori", "OriTemp"):
                        sdir = os.path.join(c_mdir, sub)
                        if _fast_isdir(sdir, now_m):
                            for ext in exts:
                                cand_ori = os.path.join(sdir, f"{md5}{ext}")
                                if os.path.isfile(cand_ori):
                                    norm_ori = _norm_posix(cand_ori)
                                    out["ori_path"] = norm_ori
                                    out["local_path"] = norm_ori
                                    out["thumb_path"] = c_snap["thumb_path"]
                                    out["variant"] = "ori"
                                    _store_cache(cache_key, now_m, c_mdir, out)
                                    return out
                if age <= 15.0 and os.path.isfile(c_lp):
                    out.update(c_snap)
                    # Refresh timestamp slightly so repeated stickers in this new extraction share the upgrade check
                    _MEDIA_MD5_CACHE[cache_key] = (now_m, c_mdir, c_snap)
                    return out
                _MEDIA_MD5_CACHE.pop(cache_key, None)

    # 1. Explicit NTOS path check
    for raw_key, vtype in (("explicit_path", "ori"), ("thumb_hint", "thumb")):
        cand_str = clean_ntos_path(str(meta.get(raw_key) or ""), nt_data_dir)
        if cand_str and os.path.isfile(cand_str):
            norm = _norm_posix(cand_str)
            if vtype == "ori":
                out["ori_path"] = norm
                out["local_path"] = norm
                out["variant"] = "ori"
                if cache_key[1]:
                    _store_cache(cache_key, now_m, os.path.dirname(os.path.dirname(cand_str)), out)
                return out
            if not out["thumb_path"]:
                out["thumb_path"] = norm

    if not nt_dir_str or not md5:
        if out["thumb_path"]:
            out["local_path"] = out["thumb_path"]
            out["variant"] = "thumb"
        return out

    # 2. Month folders to probe in O(1) using fast string `os.path` operations
    months = _month_candidates(ts_sec)
    if recent_pic_months:
        for rm in recent_pic_months:
            if rm not in months:
                months.append(rm)

    pic_root = os.path.join(nt_dir_str, "Pic")
    for ym in months:
        mdir = os.path.join(pic_root, ym)
        if not _fast_isdir(mdir, now_m):
            continue
        for sub in ("Ori", "OriTemp"):
            sdir = os.path.join(mdir, sub)
            if not _fast_isdir(sdir, now_m):
                continue
            for ext in exts:
                p_str = os.path.join(sdir, f"{md5}{ext}")
                if os.path.isfile(p_str):
                    norm = _norm_posix(p_str)
                    out["ori_path"] = norm
                    out["local_path"] = norm
                    out["variant"] = "ori"
                    _store_cache(cache_key, now_m, mdir, out)
                    return out
        tdir = os.path.join(mdir, "Thumb")
        if not out["thumb_path"] and _fast_isdir(tdir, now_m):
            for suffix, vtag in (("_720", "thumb_720"), ("_0", "thumb_0"), ("", "thumb")):
                for ext in exts:
                    tp_str = os.path.join(tdir, f"{md5}{suffix}{ext}")
                    if os.path.isfile(tp_str):
                        out["thumb_path"] = _norm_posix(tp_str)
                        out["variant"] = vtag
                        break
                if out["thumb_path"]:
                    break
        if out["thumb_path"]:
            out["local_path"] = out["thumb_path"]
            _store_cache(cache_key, now_m, mdir, out)
            return out

    # 3. Check Emoji folders (personal_emoji & emoji-recv) for custom stickers
    emoji_root = os.path.join(nt_dir_str, "Emoji")
    if _fast_isdir(emoji_root, now_m):
        base_dirs = [os.path.join(emoji_root, "personal_emoji")] + [
            os.path.join(emoji_root, "emoji-recv", ym) for ym in months[:4]
        ]
        for base_dir in base_dirs:
            if not _fast_isdir(base_dir, now_m):
                continue
            for sub, vtag in (("Ori", "emoji_ori"), ("Thumb", "emoji_thumb")):
                sdir = os.path.join(base_dir, sub)
                if not _fast_isdir(sdir, now_m):
                    continue
                for suffix in ("", "_0", "_720"):
                    for ext in exts:
                        ep_str = os.path.join(sdir, f"{md5}{suffix}{ext}")
                        if os.path.isfile(ep_str):
                            norm = _norm_posix(ep_str)
                            out["local_path"] = norm
                            if sub == "Ori":
                                out["ori_path"] = norm
                            else:
                                out["thumb_path"] = norm
                            out["variant"] = vtag
                            _store_cache(cache_key, now_m, base_dir, out)
                            return out

    if out["thumb_path"]:
        out["local_path"] = out["thumb_path"]
    return out
