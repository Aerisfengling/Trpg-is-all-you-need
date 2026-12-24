"""=============================================================================
【板块一 · BLOCK 1】QQ 群聊只读提取与基础 Log 导出路由模块 (`block1_qq_routes.py`)
=============================================================================
职责边界：
  1. 检测本地 QQNT 9.9.x 数据库只读连接状态 (`/api/qq/status`)
  2. 搜索与加载 QQ 群聊 + 个人私聊会话列表、真实 QQ 群/好友头像缓存代理 (`/api/qq/groups`, `/api/qq/avatar`)
  3. 群聊/个人会话右键置顶与取消置顶 (`/api/qq/pin`)
  4. 定时自动同步管理与后台守护协程（支持分钟/小时粒度，上限 48 小时）(`GET / POST / DELETE /api/qq/auto-sync`)
  5. 提取群聊/个人消息、海豹 `.log on~end` 自动切片、合并转发内置对话、角色群名片血条变动与去重图片 (`/api/qq/fetch-log`)
  6. 恢复当前内存会话供页面 F5 刷新无缝衔接 (`/api/qq/active-session`)
  7. 导出基础 `.txt` / 结构化 `.json` Log (`/api/qq/export-base`) 与本地图片安全只读代理 (`/api/local-image`)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any
import urllib.request

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from backend.log_renderer import detect_image_mime_and_ext
from backend.logger_setup import get_block_logger
from backend.state import (
    ACTIVE_SESSION,
    EXTRACTED_SESSIONS_HISTORY,
    QQ_CHAT_PREFS_FILE,
    QQ_META_STORE,
    QQ_STORE,
    WORKSPACE_DIR,
    load_json_file,
    run_qq_affine,
    run_qq_meta_affine,
    save_json_file,
)
from backend.window_guard import (
    build_dice_regex,
    build_stat_tokens_list,
    copy_file_to_windows_clipboard,
    load_studio_settings,
    save_studio_settings,
    show_tray_balloon,
)

log = get_block_logger("block1")

MAX_AUTO_SYNC_MINUTES = 48 * 60  # 48 hours hard ceiling per user requirement
_AVATAR_CACHE_DIR = WORKSPACE_DIR / "assets" / "qq_avatars"
# 3-minute negative cache for missing/unreachable avatars (`cache_key -> expire_monotonic`), cleared on manual refresh
_AVATAR_NEG_CACHE: dict[str, float] = {}
_AVATAR_NEG_TTL_SEC = 180.0
_AVATAR_INFLIGHT: dict[str, asyncio.Future[bytes | None]] = {}
# Magic-byte MIME/GIF cache keyed by normalized `local_path` so repeated extractions don't reopen image headers
_IMAGE_MAGIC_CACHE: dict[str, tuple[str, str, bool]] = {}

_ST_CMD_HEAD_RE = re.compile(r"^[.。]\s*st(?![A-Za-z_])\s*(.+)$", re.IGNORECASE)
_ST_WHO_RE = re.compile(r"[「\[<【]([^」\]>】\n]{1,18})[」\]>】]")
_ST_SAN_LOSS_RE = re.compile(r"(?:减少|扣除|损失)\s*(\d+)\s*点")


def clear_avatar_negative_cache() -> int:
    """Clear 3-minute missing-avatar negative cache (triggered when user clicks Refresh)."""
    cnt = len(_AVATAR_NEG_CACHE)
    _AVATAR_NEG_CACHE.clear()
    return cnt


@functools.lru_cache(maxsize=32)
def _compile_stat_regexes(
    tokens_tuple: tuple[str, ...],
) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None, re.Pattern[str] | None]:
    """Precompile card stat & inline `.st` regexes keyed by exact `tokens_tuple` (zero stale cache when settings change!)."""
    cleaned = [t for t in tokens_tuple if t]
    if not cleaned:
        return None, None, None
    joined = "|".join(re.escape(t) for t in cleaned)
    card_pat = re.compile(rf"(?<![A-Za-z0-9])({joined})\s*[:：=]?\s*(-?\d+(?:\s*/\s*\d+)?)", re.IGNORECASE)
    st_cmd_pat = re.compile(
        rf"({joined})(?:\s*([=:：])\s*(-?\d+)|\s*([+\-＋－])\s*(\d+)|\s+(-?\d+)|(\d+))",
        re.IGNORECASE,
    )
    st_rcpt_pat = re.compile(
        rf"({joined})[值点]?\s*[:：]?\s*(-?\d+)(?:\s*/\s*\d+)?\s*(?:->|→|=>)\s*(-?\d+)(?:\s*/\s*\d+)?",
        re.IGNORECASE,
    )
    return card_pat, st_cmd_pat, st_rcpt_pat


def _load_qq_prefs() -> dict[str, Any]:
    raw = load_json_file(QQ_CHAT_PREFS_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    pinned = raw.get("pinned_chats") if isinstance(raw.get("pinned_chats"), list) else []
    pinned_meta = raw.get("pinned_meta") if isinstance(raw.get("pinned_meta"), dict) else {}
    schedules = raw.get("auto_sync_schedules") if isinstance(raw.get("auto_sync_schedules"), dict) else {}
    bookmarks = raw.get("bookmarks") if isinstance(raw.get("bookmarks"), dict) else {}
    last_global = float(raw.get("last_global_sync_ts") or 0.0)
    return {
        "pinned_chats": [str(x) for x in pinned if str(x).strip()],
        "pinned_meta": pinned_meta,
        "auto_sync_schedules": schedules,
        "bookmarks": bookmarks,
        "last_global_sync_ts": last_global,
    }


def _parse_card_with_custom_keywords(
    card: str,
    custom_tokens: list[str] | tuple[str, ...],
) -> tuple[str, dict[str, str]]:
    """#30: Combine standard `QQ_STORE._parse_trpg_status_card` with user's custom stat tokens (precompiled by token tuple)."""
    base_n, stats = QQ_STORE._parse_trpg_status_card(card)
    stats_out = dict(stats)
    s = (card or "").strip()
    if s and custom_tokens:
        tok_tup = custom_tokens if isinstance(custom_tokens, tuple) else tuple(custom_tokens)
        card_pat, _, _ = _compile_stat_regexes(tok_tup)
        if card_pat is not None:
            first_idx = len(s)
            for m_hit in card_pat.finditer(s):
                k_raw = m_hit.group(1).upper()
                v_raw = m_hit.group(2).replace(" ", "")
                if k_raw not in stats_out:
                    stats_out[k_raw] = v_raw
                if m_hit.start() < first_idx:
                    first_idx = m_hit.start()
            if (not stats) and stats_out and first_idx < len(s):
                cand_base = s[:first_idx].rstrip(" -_|/·:：[]【】()")
                if cand_base:
                    base_n = cand_base
    return base_n, stats_out


def _extract_inline_st_deltas(
    txt: str,
    sender_char: str,
    custom_tokens: list[str] | tuple[str, ...],
) -> tuple[str, list[str]]:
    """#19: Parse inline `.st` triggers & dice-bot attribute settlement lines using precompiled regexes."""
    s = (txt or "").strip()
    if not s or len(s) > 260 or not custom_tokens:
        return "", []
    tok_tup = custom_tokens if isinstance(custom_tokens, tuple) else tuple(custom_tokens)
    _, st_cmd_pat, st_rcpt_pat = _compile_stat_regexes(tok_tup)
    if st_cmd_pat is None or st_rcpt_pat is None:
        return "", []

    deltas: list[str] = []
    target_char = sender_char

    # Case A: Player `.st 属性+50` / `.st 属性 -3` / `.st 属性 65`
    if s[0] in (".", "。"):
        m_cmd = _ST_CMD_HEAD_RE.match(s)
        if m_cmd:
            body_s = m_cmd.group(1).strip()
            if not body_s.lower().startswith(("show", "clr", "del", "rm", "help", "list")):
                for mh in st_cmd_pat.finditer(body_s):
                    attr = mh.group(1).upper()
                    assign_op, assign_val = mh.group(2), mh.group(3)
                    delta_op, delta_val = mh.group(4), mh.group(5)
                    bare_val = mh.group(6) if mh.group(6) is not None else mh.group(7)
                    if delta_op:
                        norm_op = "+" if delta_op in ("+", "＋") else "-"
                        deltas.append(f"{attr} {norm_op}{delta_val} (.st)")
                    elif assign_op:
                        deltas.append(f"{attr} → {assign_val} (.st)")
                    elif bare_val is not None:
                        deltas.append(f"{attr} → {bare_val} (.st)")
                if deltas:
                    return target_char, deltas

    # Case B: SealDice / Zhao / Suhui bot attribute change receipt
    if any(k in s for k in ("->", "→", "=>", "属性变化", "属性更新", "理智检定", "减少", "扣除", "恢复")):
        m_who = _ST_WHO_RE.search(s)
        if m_who:
            target_char = m_who.group(1).strip()
        for mh in st_rcpt_pat.finditer(s):
            attr, old_v, new_v = mh.group(1).upper(), int(mh.group(2)), int(mh.group(3))
            diff = new_v - old_v
            if diff != 0:
                sign = "+" if diff > 0 else ""
                deltas.append(f"{attr} {old_v}→{new_v} ({sign}{diff})")
        if not deltas and ("理智" in s or "SAN" in s.upper()) and ("检定" in s or "损失" in s or "扣除" in s):
            m_san = _ST_SAN_LOSS_RE.search(s)
            if m_san:
                deltas.append(f"SAN -{m_san.group(1)} (检定结算)")

    return target_char, deltas


_GROUPS_CACHE_TTL_SEC = 30.0
_GROUPS_CACHE: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}
_GROUPS_INFLIGHT: dict[tuple[str, str, int], asyncio.Future[dict[str, Any]]] = {}
_GROUPS_CACHE_GEN = 0

_STATUS_CACHE_TTL_SEC = 15.0
_STATUS_CACHE: tuple[float, dict[str, Any]] | None = None
_STATUS_INFLIGHT: asyncio.Future[dict[str, Any]] | None = None
_STATUS_CACHE_GEN = 0


def _invalidate_qq_groups_cache(*, include_status: bool = False) -> None:
    global _GROUPS_CACHE_GEN, _STATUS_CACHE, _STATUS_CACHE_GEN
    _GROUPS_CACHE_GEN += 1
    _GROUPS_CACHE.clear()
    if include_status:
        _STATUS_CACHE_GEN += 1
        _STATUS_CACHE = None


def _save_qq_prefs(prefs: dict[str, Any]) -> None:
    save_json_file(QQ_CHAT_PREFS_FILE, prefs)
    _invalidate_qq_groups_cache(include_status=False)


def analyze_messages_into_session(
    all_msgs: list[dict[str, Any]],
    *,
    chat_id: str,
    chat_name: str,
    period_label: str,
    auto_slice_log: bool,
    update_active_session: bool = True,
) -> dict[str, Any]:
    """Run status-bar tracking, auto-slicing, image/GIF deduplication, and transcript building on raw QQ messages."""
    all_msgs.sort(
        key=lambda m: (
            int(m.get("create_time") or 0),
            0 if str(m.get("msg_id") or "").isdigit() else 1,
            int(str(m.get("msg_id") or "")) if str(m.get("msg_id") or "").isdigit() else str(m.get("msg_id") or ""),
        )
    )

    sliced_info = None
    if auto_slice_log and all_msgs:
        log_cmd_re = re.compile(r"^[.。/]\s*log\s+(new|on|off|end|halt)(?![A-Za-z])", re.IGNORECASE)
        sessions: list[list[dict[str, Any]]] = []
        cur_session: list[dict[str, Any]] | None = None
        recording = False
        seen_any_cmd = False
        for m in all_msgs:
            txt = (m.get("text") or "").strip()
            cmd_match = log_cmd_re.search(txt)
            if cmd_match:
                cmd = cmd_match.group(1).lower()
                seen_any_cmd = True
                if cmd == "new":
                    if cur_session:
                        sessions.append(cur_session)
                    cur_session = [m]
                    recording = True
                elif cmd == "on":
                    if cur_session is None:
                        cur_session = [m]
                    else:
                        cur_session.append(m)
                    recording = True
                elif cmd in ("off", "halt"):
                    if cur_session is not None and recording:
                        cur_session.append(m)
                    recording = False
                elif cmd == "end":
                    if cur_session is not None:
                        cur_session.append(m)
                        sessions.append(cur_session)
                        cur_session = None
                    recording = False
            elif recording and cur_session is not None:
                cur_session.append(m)
        if cur_session:
            sessions.append(cur_session)
        non_empty_sessions = [s for s in sessions if s]
        if seen_any_cmd and non_empty_sessions:
            all_msgs = non_empty_sessions[-1]
            sliced_info = {
                "start_time": all_msgs[0]["time"] if all_msgs else "",
                "end_time": all_msgs[-1]["time"] if all_msgs else "",
                "count": len(all_msgs),
            }

    studio_st = load_studio_settings()
    stat_tokens = tuple(build_stat_tokens_list(studio_st))
    custom_dice_re = build_dice_regex(studio_st)

    active_card_by_sender: dict[str, str] = {}
    initial_card_by_sender: dict[str, str] = {}
    char_name_by_sender: dict[str, str] = {}
    inline_deltas_by_char: dict[str, list[str]] = {}
    status_changes: list[dict[str, Any]] = []
    status_events_by_msgid: dict[str, dict[str, Any]] = {}

    for _msg_idx, m in enumerate(all_msgs):
        m_time = str(m.get("time") or "")
        m_id = m.get("msg_id") if m.get("msg_id") is not None else f"idx_{_msg_idx}"
        mid_str = str(m_id)
        s_key = m.get("sender_uin") or m.get("sender_uid") or m.get("sender_name") or "unknown"
        snap = str(m.get("sender_card_snapshot") or "").strip()
        if snap:
            prev_card = active_card_by_sender.get(s_key)
            base_n, new_st = _parse_card_with_custom_keywords(snap, stat_tokens)
            if base_n:
                char_name_by_sender[s_key] = base_n
            if prev_card is None:
                active_card_by_sender[s_key] = snap
                initial_card_by_sender[s_key] = snap
            elif prev_card != snap:
                prev_base, old_st = _parse_card_with_custom_keywords(prev_card, stat_tokens)
                if old_st and not new_st and base_n and prev_base and base_n == prev_base:
                    m["sender_name"] = prev_card
                else:
                    deltas = QQ_STORE._compute_stat_deltas(old_st, new_st)
                    ev = {
                        "time": m_time,
                        "msg_id": m_id,
                        "sender_uin": m.get("sender_uin", ""),
                        "character": char_name_by_sender.get(s_key) or base_n or s_key,
                        "old_card": prev_card,
                        "new_card": snap,
                        "deltas": deltas,
                        "source": "card",
                        "message_preview": (m.get("text") or "")[:100],
                    }
                    status_changes.append(ev)
                    status_events_by_msgid[mid_str] = ev
                    active_card_by_sender[s_key] = snap
        else:
            if s_key in active_card_by_sender:
                m["sender_name"] = active_card_by_sender[s_key]

        # #19: Also capture inline `.st` triggers & dice-bot attribute settlement receipts from message text!
        if mid_str not in status_events_by_msgid:
            fallback_char = char_name_by_sender.get(s_key) or str(m.get("sender_name") or s_key)
            base_fb, _ = _parse_card_with_custom_keywords(fallback_char, stat_tokens)
            st_char, st_deltas = _extract_inline_st_deltas(m.get("text") or "", base_fb or fallback_char, stat_tokens)
            if st_deltas:
                ev_st = {
                    "time": m_time,
                    "msg_id": m_id,
                    "sender_uin": m.get("sender_uin", ""),
                    "character": st_char,
                    "old_card": "",
                    "new_card": "正文属性指令/回执",
                    "deltas": st_deltas,
                    "source": "inline_st",
                    "message_preview": (m.get("text") or "")[:100],
                }
                status_changes.append(ev_st)
                status_events_by_msgid[mid_str] = ev_st
                inline_deltas_by_char.setdefault(st_char, []).extend(st_deltas)

    character_states: list[dict[str, Any]] = []
    seen_chars: set[str] = set()
    for s_key, init_c in initial_card_by_sender.items():
        fin_c = active_card_by_sender.get(s_key, init_c)
        base_n, init_st = _parse_card_with_custom_keywords(init_c, stat_tokens)
        _, fin_st = _parse_card_with_custom_keywords(fin_c, stat_tokens)
        c_label = char_name_by_sender.get(s_key) or base_n or s_key
        extra_st = inline_deltas_by_char.get(c_label) or []
        if init_st or fin_st or init_c != fin_c or extra_st:
            seen_chars.add(c_label)
            character_states.append(
                {
                    "character": c_label,
                    "sender_uin": s_key,
                    "initial_card": init_c,
                    "final_card": fin_c,
                    "final_stats": fin_st,
                    "net_deltas": QQ_STORE._compute_stat_deltas(init_st, fin_st) + extra_st[-4:],
                }
            )
    for c_label, extra_st in inline_deltas_by_char.items():
        if c_label not in seen_chars and extra_st:
            character_states.append(
                {
                    "character": c_label,
                    "sender_uin": "",
                    "initial_card": "(正文 .st 记录)",
                    "final_card": "(正文 .st 记录)",
                    "final_stats": {},
                    "net_deltas": extra_st[-6:],
                }
            )

    speaker_counts: dict[str, int] = {}
    unique_images: dict[str, dict[str, Any]] = {}
    raw_lines: list[str] = []
    clean_lines: list[str] = []
    dice_count = 0
    dice_re = custom_dice_re

    def _flatten_forward_recursive(
        f_obj: dict[str, Any],
        depth: int = 1,
        max_depth: int = 4,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        indent = "    " * depth
        if depth > max_depth:
            return [f"{indent}├─ (嵌套转发层级过深，已省略)"], []
        f_lines: list[str] = []
        f_imgs: list[dict[str, Any]] = []
        f_msgs = f_obj.get("messages") or []
        if f_msgs:
            for sm in f_msgs:
                if not isinstance(sm, dict):
                    continue
                f_lines.append(f"{indent}├─ [{sm.get('time','')}] <{sm.get('sender_name','')}>: {sm.get('text','')}")
                f_imgs.extend(sm.get("images") or [])
                nested = sm.get("forward")
                if isinstance(nested, dict):
                    n_lines, n_imgs = _flatten_forward_recursive(nested, depth + 1, max_depth)
                    f_lines.extend(n_lines)
                    f_imgs.extend(n_imgs)
        elif f_obj.get("preview_lines"):
            f_lines.extend(f"{indent}├─ {pl}" for pl in f_obj["preview_lines"])
        return f_lines, f_imgs

    for _msg_idx, m in enumerate(all_msgs):
        m_time = str(m.get("time") or "")
        m_id = m.get("msg_id") if m.get("msg_id") is not None else f"idx_{_msg_idx}"
        mid_s = str(m_id)
        ev = status_events_by_msgid.get(mid_s)
        txt = m.get("text") or ""
        imgs = m.get("images") or []
        full_sname = m.get("sender_name") or m.get("sender_uin") or "未知"
        base_sname, _ = QQ_STORE._parse_trpg_status_card(full_sname)
        clean_sname = base_sname or full_sname
        speaker_counts[clean_sname] = speaker_counts.get(clean_sname, 0) + 1
        if dice_re.search(txt):
            dice_count += 1

        if ev is not None:
            d_str = ", ".join(ev["deltas"]) if ev["deltas"] else f"名片变更为 '{ev['new_card']}'"
            ev_line = f"[{ev['time']}] 【状态变更】{ev['character']}: {d_str}"
            raw_lines.append(ev_line)
            clean_lines.append(ev_line)

        line_s = f"[{m_time}] <{full_sname}>: {txt}"
        fwd = m.get("forward")
        has_fwd = isinstance(fwd, dict)
        all_msg_imgs = list(imgs)
        if has_fwd:
            f_lines, f_imgs = _flatten_forward_recursive(fwd, depth=1, max_depth=4)
            if f_lines:
                line_s += "\n" + "\n".join(f_lines)
            if f_imgs:
                all_msg_imgs.extend(f_imgs)
        raw_lines.append(line_s)
        if imgs or has_fwd or not QQ_STORE._is_ooc_line(txt) or bool(m.get("is_self")):
            clean_lines.append(line_s)

        for im in all_msg_imgs:
            key = im.get("md5") or im.get("local_path") or f"msg_{mid_s}"
            if key not in unique_images:
                w = int(im.get("width") or 0)
                h = int(im.get("height") or 0)
                fsize = int(im.get("file_size") or 0)
                lp_s = str(im.get("local_path") or "")
                # Zero-disk-IO GIF hint during extraction (avoid opening thousands of image files synchronously)
                lp_low = lp_s.lower()
                fname_low = str(im.get("file_name") or "").lower()
                is_gif = bool(im.get("is_gif")) or lp_low.endswith(".gif") or fname_low.endswith(".gif")
                likely_kind = "screenshot_or_art" if (w >= 450 or h >= 450 or fsize >= 120_000) else "sticker_or_icon"
                unique_images[key] = {
                    "md5": im.get("md5", ""),
                    "local_path": lp_s,
                    "width": w,
                    "height": h,
                    "file_size": fsize,
                    "is_gif": is_gif,
                    "likely_kind": likely_kind,
                    "count": 1,
                    "first_time": m_time,
                    "first_sender": clean_sname,
                    "context_text": re.sub(r"\[(?:图片|表情图)#\d+[^\]]*\]", "", txt).strip()[:120],
                }
            else:
                unique_images[key]["count"] += 1

    img_list = sorted(
        unique_images.values(),
        key=lambda x: (x["likely_kind"] == "screenshot_or_art", bool(x["local_path"]), x["file_size"]),
        reverse=True,
    )
    sorted_speakers = dict(sorted(speaker_counts.items(), key=lambda kv: kv[1], reverse=True))

    sess_id = f"sess_{re.sub(r'[^0-9A-Za-z_]+', '_', chat_id)[:24]}_{int(time.time())}"
    fetched_at = datetime.now().strftime("%H:%M:%S")
    snap_dict = {
        "loaded": True,
        "session_id": sess_id,
        "fetched_at": fetched_at,
        "chat_id": chat_id,
        "chat_name": chat_name,
        "period_label": period_label,
        "auto_sliced": sliced_info,
        "messages": all_msgs,
        "dice_count": dice_count,
        "status_events_by_msgid": status_events_by_msgid,
        "status_changes": status_changes,
        "character_states": character_states,
        "speakers": sorted_speakers,
        "unique_images": img_list,
        "raw_transcript": "\n".join(raw_lines),
        "clean_transcript": "\n".join(clean_lines),
    }
    if update_active_session:
        ACTIVE_SESSION.update(snap_dict)
    dup_keys = [
        k for k, v in EXTRACTED_SESSIONS_HISTORY.items()
        if v.get("chat_id") == chat_id and v.get("period_label") == period_label
    ]
    for dk in dup_keys:
        EXTRACTED_SESSIONS_HISTORY.pop(dk, None)
    EXTRACTED_SESSIONS_HISTORY[sess_id] = dict(snap_dict)
    while len(EXTRACTED_SESSIONS_HISTORY) > 12:
        EXTRACTED_SESSIONS_HISTORY.pop(next(iter(EXTRACTED_SESSIONS_HISTORY)), None)
    return snap_dict


def _allowed_local_image_roots() -> list[Path]:
    """Build dynamic read-only image roots supporting QQNT folders on ANY drive (`C:`..`Z:`) plus workspace assets."""
    roots: list[Path] = [
        WORKSPACE_DIR.resolve(),
        (WORKSPACE_DIR.parent / "图标库").resolve(),
    ]
    nt_data = getattr(QQ_STORE, "nt_data_dir", None)
    if isinstance(nt_data, Path):
        roots.append(nt_data.resolve())
    db_dir = getattr(QQ_STORE, "db_dir", None)
    if isinstance(db_dir, Path):
        for cand in (db_dir.parent, db_dir.parent.parent):
            resolved_c = cand.resolve()
            if resolved_c != Path(resolved_c.anchor) and resolved_c not in roots:
                roots.append(resolved_c)
    default_tf = Path.home() / "Documents" / "Tencent Files"
    if default_tf.exists():
        roots.append(default_tf.resolve())
    return roots


async def api_local_image(request: Request) -> Response:
    from backend.agy_bridge import _is_valid_image_by_magic
    from backend.state import normalize_resolved_path

    raw_p = (request.query_params.get("path") or "").strip()
    if not raw_p:
        return JSONResponse({"ok": False, "error": "missing path"}, status_code=400)
    try:
        p = Path(raw_p)
        p = normalize_resolved_path(WORKSPACE_DIR / raw_p) if not p.is_absolute() else normalize_resolved_path(p)
    except OSError:
        return JSONResponse({"ok": False, "error": "invalid path"}, status_code=400)
    allowed_roots = [normalize_resolved_path(r) for r in _allowed_local_image_roots()]
    if not any(p.is_relative_to(r) for r in allowed_roots):
        log.warning("拦截非白名单本地图片读取请求: %s", p)
        return JSONResponse({"ok": False, "error": "path not allowed"}, status_code=403)
    if not p.is_file() or not _is_valid_image_by_magic(p):
        return JSONResponse({"ok": False, "error": "image not found"}, status_code=404)
    true_mime, _ext, _is_gif = detect_image_mime_and_ext(p)
    return FileResponse(str(p), media_type=true_mime)


async def api_qq_status(request: Request) -> JSONResponse:
    global _STATUS_CACHE, _STATUS_INFLIGHT
    want_refresh = (request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    now_m = time.monotonic()
    if not want_refresh and _STATUS_CACHE is not None and now_m < _STATUS_CACHE[0]:
        cached_payload = dict(_STATUS_CACHE[1])
        cached_payload["cached"] = True
        return JSONResponse(cached_payload)

    if not want_refresh and _STATUS_INFLIGHT is not None and not _STATUS_INFLIGHT.done():
        payload = await asyncio.shield(_STATUS_INFLIGHT)
        return JSONResponse(payload)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[dict[str, Any]] | None = None
    if not want_refresh:
        fut = loop.create_future()
        _STATUS_INFLIGHT = fut
    my_gen = _STATUS_CACHE_GEN

    t0 = time.perf_counter()
    st_cfg = load_studio_settings()
    custom_db = str(st_cfg.get("custom_qq_db_dir") or "").strip()
    try:
        if custom_db and Path(custom_db).is_dir():
            await run_qq_meta_affine(QQ_META_STORE.reconfigure_db_dir, custom_db, allow_missing=True)
        st = await run_qq_meta_affine(QQ_META_STORE.status)
        st["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        st["db_dir"] = str(getattr(QQ_META_STORE, "db_dir", "") or "")
        st["custom_db_dir"] = custom_db
        for part in Path(st["db_dir"]).parts:
            if part.isdigit() and len(part) >= 5:
                st["uin"] = part
                break
        if _STATUS_CACHE_GEN == my_gen and (st.get("ok") or st.get("uin")):
            _STATUS_CACHE = (time.monotonic() + _STATUS_CACHE_TTL_SEC, dict(st))
        log.info("QQNT 只读库状态检测成功 (UIN=%s, 耗时=%.1fms)", st.get("uin", "?"), st["latency_ms"])
        if fut is not None and not fut.done():
            fut.set_result(st)
        return JSONResponse(st)
    except Exception as exc:
        log.warning("QQNT 数据库暂未就绪: %s", exc)
        err_payload = {
            "ok": False,
            "needs_db_path": True,
            "custom_db_dir": custom_db,
            "friendly_hint": "若你修改过 QQ 聊天文件保存位置，可在下方手动填入 nt_db 路径；未登录 QQ 时写作世界书、规则库、云文档与 AI 也 100% 正常可用。",
            "error": f"暂未自动探测到本机已登录的 QQNT 数据库（{exc}）。",
        }
        if fut is not None and not fut.done():
            fut.set_result(err_payload)
        return JSONResponse(err_payload)
    except BaseException as exc:
        if fut is not None and not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        if fut is not None and _STATUS_INFLIGHT is fut:
            _STATUS_INFLIGHT = None


_SKIP_SCAN_DIR_NAMES = {
    "windows",
    "program files",
    "program files (x86)",
    "$recycle.bin",
    "system volume information",
    "programdata",
    "recovery",
    ".git",
    "node_modules",
    "__pycache__",
}


def _find_nt_msg_db_bounded(root: Path, max_depth: int = 5) -> Path | None:
    """Bounded depth-limited walk for `nt_msg.db` so pointing to a drive root like `D:\\` never hangs the server."""
    if (root / "nt_msg.db").is_file():
        return root
    root_resolved = root.resolve()
    root_depth = len(root_resolved.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(root_resolved, topdown=True, onerror=lambda _e: None):
            cur = Path(dirpath)
            if "nt_msg.db" in filenames:
                return cur
            rel_depth = len(cur.parts) - root_depth
            if rel_depth >= max_depth:
                dirnames[:] = []
                continue
            dirnames[:] = [
                dn
                for dn in dirnames
                if dn.lower() not in _SKIP_SCAN_DIR_NAMES and not dn.startswith("$")
            ]
    except OSError:
        return None
    return None


async def api_qq_set_db_path(request: Request) -> JSONResponse:
    """#01: Allow friends with non-standard QQ install drives to specify their QQNT data directory."""
    body = await request.json()
    raw_dir = str(body.get("db_dir") or "").strip().strip("\"'")
    if not raw_dir:
        save_studio_settings({"custom_qq_db_dir": ""})
        _invalidate_qq_groups_cache(include_status=True)
        await run_qq_meta_affine(QQ_META_STORE.reconfigure_db_dir, "", allow_missing=True)
        await run_qq_affine(QQ_STORE.reconfigure_db_dir, "", allow_missing=True)
        return JSONResponse({"ok": True, "cleared": True})
    p = Path(raw_dir)
    if not p.exists():
        return JSONResponse({"ok": False, "error": "所填写的目录不存在，请检查路径"}, status_code=400)
    cand = p
    if not (cand / "nt_msg.db").is_file():
        found_dir = await asyncio.to_thread(_find_nt_msg_db_bounded, p, 5)
        if found_dir is not None:
            cand = found_dir
    if not (cand / "nt_msg.db").is_file():
        return JSONResponse({"ok": False, "error": "未在该目录（5 层以内）找到 QQNT 消息库文件 (nt_msg.db)，请选择更具体的 QQ 数据文件夹"}, status_code=400)
    resolved_str = str(cand.resolve())
    save_studio_settings({"custom_qq_db_dir": resolved_str})
    _invalidate_qq_groups_cache(include_status=True)
    await run_qq_meta_affine(QQ_META_STORE.reconfigure_db_dir, resolved_str, allow_missing=True)
    await run_qq_affine(QQ_STORE.reconfigure_db_dir, resolved_str, allow_missing=True)
    try:
        st = await run_qq_meta_affine(QQ_META_STORE.status)
        for part in cand.resolve().parts:
            if part.isdigit() and len(part) >= 5:
                st["uin"] = part
                break
        return JSONResponse({"ok": True, "db_dir": resolved_str, **st})
    except Exception as exc:
        return JSONResponse(
            {
                "ok": False,
                "db_dir": resolved_str,
                "error": f"已定位到 nt_msg.db，但提取密钥需本机 QQ 保持登录运行一次（{exc}）",
            },
            status_code=400,
        )


def _resolve_bookmark_for_chat_id(bookmarks: dict[str, Any], chat_id: str) -> tuple[str, dict[str, Any] | None]:
    """Look up bookmark for exact `chat_id`, falling back across individual IDs in multi-group `"g1,g2"` sessions."""
    cid = str(chat_id or "").strip()
    if not cid or not isinstance(bookmarks, dict):
        return cid, None
    exact = bookmarks.get(cid)
    if isinstance(exact, dict) and exact.get("msg_id"):
        return cid, exact
    if "," in cid:
        for sub_id in [x.strip() for x in cid.split(",") if x.strip()]:
            sub_bm = bookmarks.get(sub_id)
            if isinstance(sub_bm, dict) and sub_bm.get("msg_id"):
                return sub_id, sub_bm
    return cid, None


async def api_qq_active_session(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": True, "loaded": False})
    sess = ACTIVE_SESSION
    bm_cid, bm = _resolve_bookmark_for_chat_id(_load_qq_prefs().get("bookmarks") or {}, str(sess["chat_id"]))
    return JSONResponse(
        {
            "ok": True,
            "loaded": True,
            "bookmark_chat_id": bm_cid,
            "elapsed_ms": 0,
            "chat_id": sess["chat_id"],
            "chat_name": sess["chat_name"],
            "period_label": sess["period_label"],
            "bookmark": bm,
            "auto_sliced": sess.get("auto_sliced"),
            "total_messages": len(sess["messages"]),
            "dice_count": sess.get("dice_count", 0),
            "speakers": sess["speakers"],
            "character_states": sess["character_states"],
            "status_changes": sess["status_changes"],
            "unique_images": sess["unique_images"],
            "preview_messages": sess["messages"][-250:],
            "raw_transcript_preview": sess["raw_transcript"][:45000],
            "raw_transcript_total_chars": len(sess["raw_transcript"]),
        }
    )


async def api_qq_avatar(request: Request) -> Response:
    """获取并本地缓存真实 QQ 群头像 (`p.qlogo.cn`) 或个人 QQ 头像 (`q1.qlogo.cn`)，含 3 分钟缺失负缓存与并发合并。"""
    chat_type = (request.query_params.get("type") or "group").strip().lower()
    chat_id = re.sub(r"[^0-9]", "", (request.query_params.get("id") or "").strip())
    if not chat_id:
        return Response(status_code=404)

    av_key = f"{'grp' if chat_type == 'group' else 'usr'}_{chat_id}"
    _AVATAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_p = _AVATAR_CACHE_DIR / f"{av_key}.jpg"

    try:
        st = cache_p.stat()
        if st.st_size > 120 and (time.time() - st.st_mtime) < 7 * 86400:
            _AVATAR_NEG_CACHE.pop(av_key, None)
            return FileResponse(str(cache_p), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    except OSError:
        pass

    now_m = time.monotonic()
    neg_exp = _AVATAR_NEG_CACHE.get(av_key)
    if neg_exp is not None:
        if now_m < neg_exp:
            return Response(status_code=404, headers={"Cache-Control": "no-store"})
        _AVATAR_NEG_CACHE.pop(av_key, None)

    def _download() -> bytes | None:
        url = (
            f"https://p.qlogo.cn/gh/{chat_id}/{chat_id}/100/"
            if chat_type == "group"
            else f"https://q1.qlogo.cn/g?b=qq&nk={chat_id}&s=100"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=2.5).read()
            if data and len(data) > 120:
                cache_p.write_bytes(data)
                return data
        except Exception:
            pass
        return cache_p.read_bytes() if cache_p.is_file() else None

    inflight = _AVATAR_INFLIGHT.get(av_key)
    if inflight is not None:
        raw = await asyncio.shield(inflight)
    else:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bytes | None] = loop.create_future()
        _AVATAR_INFLIGHT[av_key] = fut
        try:
            raw = await asyncio.to_thread(_download)
            if not fut.done():
                fut.set_result(raw)
        except BaseException:
            raw = None
            if not fut.done():
                fut.set_result(None)
            raise
        finally:
            if not fut.done():
                fut.set_result(None)
            _AVATAR_INFLIGHT.pop(av_key, None)

    if not raw:
        if len(_AVATAR_NEG_CACHE) > 4096:
            _AVATAR_NEG_CACHE.clear()
        _AVATAR_NEG_CACHE[av_key] = time.monotonic() + _AVATAR_NEG_TTL_SEC
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    mime = "image/png" if raw[:4] == b"\x89PNG" else ("image/gif" if raw[:3] == b"GIF" else "image/jpeg")
    return Response(content=raw, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


def _list_sessions_single_trip(chat_type: str, q: str, limit: int) -> list[dict[str, Any]]:
    """Fetch group / private / balanced-all sessions on the dedicated `_QQ_META_EXEC` lightweight lane."""
    if chat_type == "group":
        return list((QQ_META_STORE.list_sessions(groups_only=True, dms_only=False, query=q, limit=limit) or {}).get("sessions") or [])
    if chat_type == "private":
        return list((QQ_META_STORE.list_sessions(groups_only=False, dms_only=True, query=q, limit=limit) or {}).get("sessions") or [])
    half = max(80, limit // 2)
    grp_res = QQ_META_STORE.list_sessions(groups_only=True, dms_only=False, query=q, limit=half)
    dm_res = QQ_META_STORE.list_sessions(groups_only=False, dms_only=True, query=q, limit=half)
    merged_by_key: dict[str, dict[str, Any]] = {}
    for s in (grp_res.get("sessions") or []) + (dm_res.get("sessions") or []):
        k = f"{'g' if s.get('is_group', True) else 'p'}:{s.get('chat_id')}"
        merged_by_key[k] = s
    return sorted(merged_by_key.values(), key=lambda x: int(x.get("last_timestamp") or 0), reverse=True)


async def api_qq_groups(request: Request) -> JSONResponse:
    q = (request.query_params.get("q") or "").strip()
    chat_type = (request.query_params.get("type") or "all").strip().lower()
    if chat_type not in ("all", "group", "private"):
        chat_type = "all"
    try:
        limit = max(1, min(2000, int(request.query_params.get("limit") or 180)))
    except (TypeError, ValueError):
        limit = 180
    want_refresh = (request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    cache_key = (chat_type, q, limit)

    if want_refresh:
        _invalidate_qq_groups_cache(include_status=False)
        clear_avatar_negative_cache()
        try:
            from server.media_resolver import clear_media_resolver_cache

            clear_media_resolver_cache()
        except Exception:
            pass
    else:
        hit = _GROUPS_CACHE.get(cache_key)
        if hit is not None and time.monotonic() < hit[0]:
            cached_payload = dict(hit[1])
            cached_payload["cached"] = True
            return JSONResponse(cached_payload)
        inflight = _GROUPS_INFLIGHT.get(cache_key)
        if inflight is not None and not inflight.done():
            payload = await asyncio.shield(inflight)
            return JSONResponse(payload)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[dict[str, Any]] | None = None
    if not want_refresh:
        fut = loop.create_future()
        _GROUPS_INFLIGHT[cache_key] = fut
    my_gen = _GROUPS_CACHE_GEN

    try:
        sessions = await run_qq_meta_affine(_list_sessions_single_trip, chat_type, q, limit)
    except Exception as exc:
        prefs = _load_qq_prefs()
        err_payload = {
            "ok": True,
            "sessions": [],
            "needs_db_path": True,
            "hint": str(exc),
            "pinned_chats": prefs["pinned_chats"],
            "auto_sync_count": 0,
            "last_global_sync_ts": prefs["last_global_sync_ts"],
        }
        if fut is not None and not fut.done():
            fut.set_result(err_payload)
        if fut is not None and _GROUPS_INFLIGHT.get(cache_key) is fut:
            _GROUPS_INFLIGHT.pop(cache_key, None)
        return JSONResponse(err_payload)
    except BaseException as exc:
        if fut is not None and not fut.done():
            fut.set_exception(exc)
        if fut is not None and _GROUPS_INFLIGHT.get(cache_key) is fut:
            _GROUPS_INFLIGHT.pop(cache_key, None)
        raise

    try:
        prefs = _load_qq_prefs()
        pinned_list = prefs["pinned_chats"]
        pinned_set = set(pinned_list)
        pinned_order = {cid: idx for idx, cid in enumerate(pinned_list)}
        schedules = prefs["auto_sync_schedules"]

        # Ensure pinned chats matching the current type filter & query appear even if older than `limit`
        present_ids = {str(s.get("chat_id")) for s in sessions}
        for cid in pinned_list:
            if cid in present_ids:
                continue
            pmeta = (prefs.get("pinned_meta") or {}).get(cid)
            if not isinstance(pmeta, dict):
                continue
            is_grp = bool(pmeta.get("is_group", True))
            if chat_type == "group" and not is_grp:
                continue
            if chat_type == "private" and is_grp:
                continue
            cname = str(pmeta.get("name") or cid)
            if q and q.lower() not in cname.lower() and q.lower() not in cid.lower():
                continue
            sessions.append(
                {
                    "chat_id": cid,
                    "name": cname,
                    "is_group": is_grp,
                    "last_timestamp": int(pmeta.get("last_timestamp") or 0),
                    "last_time": str(pmeta.get("last_time") or ""),
                }
            )

        enriched: list[dict[str, Any]] = []
        for s in sessions:
            cid = str(s.get("chat_id") or "")
            is_grp = bool(s.get("is_group", True))
            sched = schedules.get(cid)
            enriched.append(
                {
                    **s,
                    "chat_id": cid,
                    "is_group": is_grp,
                    "pinned": cid in pinned_set,
                    "avatar_url": f"/api/qq/avatar?type={'group' if is_grp else 'private'}&id={cid}",
                    "auto_sync": sched if (isinstance(sched, dict) and sched.get("enabled")) else None,
                }
            )

        enriched.sort(
            key=lambda x: (
                0 if x["pinned"] else 1,
                pinned_order.get(x["chat_id"], 9999) if x["pinned"] else 0,
                -int(x.get("last_timestamp") or 0),
            )
        )
        payload = {
            "ok": True,
            "sessions": enriched,
            "pinned_chats": pinned_list,
            "auto_sync_count": sum(1 for v in schedules.values() if isinstance(v, dict) and v.get("enabled")),
            "last_global_sync_ts": prefs["last_global_sync_ts"],
        }
        if _GROUPS_CACHE_GEN == my_gen:
            if len(_GROUPS_CACHE) > 64:
                _GROUPS_CACHE.clear()
            _GROUPS_CACHE[cache_key] = (time.monotonic() + _GROUPS_CACHE_TTL_SEC, payload)
        if fut is not None and not fut.done():
            fut.set_result(payload)
        return JSONResponse(payload)
    except BaseException as exc:
        if fut is not None and not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        if fut is not None and _GROUPS_INFLIGHT.get(cache_key) is fut:
            _GROUPS_INFLIGHT.pop(cache_key, None)


async def api_qq_pin_toggle(request: Request) -> JSONResponse:
    body = await request.json()
    chat_id = str(body.get("chat_id") or "").strip()
    if not chat_id:
        return JSONResponse({"ok": False, "error": "缺少会话 ID"}, status_code=400)
    want_pin = bool(body.get("pinned", True))
    chat_name = str(body.get("chat_name") or chat_id).strip()
    is_group = bool(body.get("is_group", True))

    prefs = _load_qq_prefs()
    pins: list[str] = [x for x in prefs["pinned_chats"] if x != chat_id]
    if want_pin:
        pins.insert(0, chat_id)
        prefs.setdefault("pinned_meta", {})[chat_id] = {
            "name": chat_name,
            "is_group": is_group,
        }
    else:
        prefs.setdefault("pinned_meta", {}).pop(chat_id, None)
    prefs["pinned_chats"] = pins
    _save_qq_prefs(prefs)
    log.info("%s会话: %s (%s)", "置顶" if want_pin else "取消置顶", chat_name, chat_id)
    return JSONResponse({"ok": True, "chat_id": chat_id, "pinned": want_pin, "pinned_chats": pins})


def _sync_single_chat_now_blocking(chat_id: str, chat_name_hint: str = "", limit: int = 1000) -> dict[str, Any]:
    res = QQ_STORE.get_messages(chat_id, limit=min(2500, limit), offset=0)
    c_name = str(res.get("name") or chat_name_hint or chat_id)
    c_id = str(res.get("chat_id") or chat_id)
    msgs = list(res.get("messages") or [])

    # Never clobber ACTIVE_SESSION in-place if user is actively viewing a different chat (eliminates cross-thread race!)
    update_active = (not ACTIVE_SESSION["loaded"]) or (str(ACTIVE_SESSION.get("chat_id")) == c_id)
    synced_copy = analyze_messages_into_session(
        msgs,
        chat_id=c_id,
        chat_name=c_name,
        period_label=f"定时同步({len(msgs)}条)",
        auto_slice_log=False,
        update_active_session=update_active,
    )

    sync_dir = WORKSPACE_DIR / "logs" / "定时同步"
    sync_dir.mkdir(parents=True, exist_ok=True)
    safe_n = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", c_name)[:36].strip(". _") or "chat"
    safe_cid = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", c_id)[:40].strip(". _") or "id"
    txt_p = sync_dir / f"{safe_n}_{safe_cid}_自动同步.txt"
    json_p = sync_dir / f"{safe_n}_{safe_cid}_自动同步.json"
    txt_p.write_text(synced_copy["raw_transcript"] + "\n", encoding="utf-8")
    json_p.write_text(
        json.dumps(
            {
                "chat_id": c_id,
                "chat_name": c_name,
                "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "character_states": synced_copy["character_states"],
                "status_changes": synced_copy["status_changes"],
                "unique_images": synced_copy["unique_images"],
                "messages": synced_copy["messages"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        "chat_id": c_id,
        "chat_name": c_name,
        "msg_count": len(msgs),
        "saved_rel": f"logs/定时同步/{txt_p.name}",
    }


async def api_qq_auto_sync_get(request: Request) -> JSONResponse:
    prefs = _load_qq_prefs()
    schedules = list((prefs.get("auto_sync_schedules") or {}).values())
    schedules.sort(key=lambda x: bool((x or {}).get("enabled")), reverse=True)
    return JSONResponse(
        {
            "ok": True,
            "max_hours": 48,
            "max_minutes": MAX_AUTO_SYNC_MINUTES,
            "last_global_sync_ts": prefs["last_global_sync_ts"],
            "schedules": schedules,
        }
    )


async def api_qq_auto_sync_post(request: Request) -> JSONResponse:
    body = await request.json()
    chat_id = str(body.get("chat_id") or "").strip()
    if not chat_id:
        return JSONResponse({"ok": False, "error": "请选择要定时同步的群聊或个人会话"}, status_code=400)
    chat_name = str(body.get("chat_name") or chat_id).strip()
    is_group = bool(body.get("is_group", True))
    enabled = bool(body.get("enabled", True))
    run_now = bool(body.get("run_now", True))

    try:
        raw_iv = body.get("interval_minutes")
        interval_minutes = 30 if (raw_iv is None or raw_iv == "") else int(round(float(raw_iv)))
    except Exception:
        return JSONResponse({"ok": False, "error": "同步间隔时间数值无效"}, status_code=400)

    if interval_minutes < 1:
        return JSONResponse({"ok": False, "error": "定时同步间隔不能少于 1 分钟"}, status_code=400)
    if interval_minutes > MAX_AUTO_SYNC_MINUTES:
        return JSONResponse({"ok": False, "error": "定时同步间隔上限为 48 小时（2880 分钟）"}, status_code=400)

    prefs = _load_qq_prefs()
    existing = (prefs.get("auto_sync_schedules") or {}).get(chat_id) or {}
    entry = {
        "chat_id": chat_id,
        "chat_name": chat_name,
        "is_group": is_group,
        "interval_minutes": interval_minutes,
        "enabled": enabled,
        "last_sync_ts": float(existing.get("last_sync_ts") or 0.0),
        "last_sync_str": str(existing.get("last_sync_str") or "待首次同步"),
        "last_msg_count": int(existing.get("last_msg_count") or 0),
        "saved_rel": str(existing.get("saved_rel") or ""),
    }

    if enabled and run_now:
        try:
            sync_out = await run_qq_affine(_sync_single_chat_now_blocking, chat_id, chat_name, 1000)
            now_ts = time.time()
            entry["chat_name"] = sync_out["chat_name"]
            entry["last_sync_ts"] = now_ts
            entry["last_sync_str"] = datetime.now().strftime("%m-%d %H:%M:%S")
            entry["last_msg_count"] = sync_out["msg_count"]
            entry["saved_rel"] = sync_out["saved_rel"]
            prefs["last_global_sync_ts"] = now_ts
        except Exception as exc:
            log.warning("定时同步首次立即拉取失败 (%s): %s", chat_id, exc)

    prefs.setdefault("auto_sync_schedules", {})[chat_id] = entry
    _save_qq_prefs(prefs)
    log.info("配置定时自动同步: %s (%s) | 每 %d 分钟 | enabled=%s", entry["chat_name"], chat_id, interval_minutes, enabled)
    return JSONResponse({"ok": True, "schedule": entry, "schedules": list(prefs["auto_sync_schedules"].values())})


async def api_qq_auto_sync_delete(request: Request) -> JSONResponse:
    chat_id = (request.query_params.get("chat_id") or "").strip()
    prefs = _load_qq_prefs()
    removed = prefs.setdefault("auto_sync_schedules", {}).pop(chat_id, None)
    _save_qq_prefs(prefs)
    if removed:
        log.info("已关闭并移除定时同步: %s (%s)", removed.get("chat_name"), chat_id)
    return JSONResponse({"ok": True, "schedules": list(prefs["auto_sync_schedules"].values())})


_AUTO_SYNC_FAIL_BACKOFF: dict[str, tuple[float, int]] = {}


async def qq_auto_sync_daemon_loop() -> None:
    """后台异步定时同步循环：每 15 秒扫描一次到期任务（单群异常隔离退避 + 写入时重新合并最新配置，防冲掉书签/置顶）。"""
    while True:
        await asyncio.sleep(15)
        try:
            prefs = _load_qq_prefs()
            schedules = prefs.get("auto_sync_schedules") or {}
            now_ts = time.time()
            updated_entries: dict[str, dict[str, Any]] = {}
            latest_done_ts = 0.0

            for cid, sched in list(schedules.items()):
                if not isinstance(sched, dict) or not sched.get("enabled"):
                    continue
                cid_str = str(cid)
                retry_after, streak = _AUTO_SYNC_FAIL_BACKOFF.get(cid_str, (0.0, 0))
                if now_ts < retry_after:
                    continue
                iv_min = max(1, min(MAX_AUTO_SYNC_MINUTES, int(sched.get("interval_minutes") or 30)))
                last_ts = float(sched.get("last_sync_ts") or 0.0)
                if now_ts - last_ts < iv_min * 60:
                    continue
                try:
                    out = await run_qq_affine(
                        _sync_single_chat_now_blocking,
                        cid_str,
                        str(sched.get("chat_name") or ""),
                        1000,
                    )
                    done_ts = time.time()
                    _AUTO_SYNC_FAIL_BACKOFF.pop(cid_str, None)
                    updated_entries[cid_str] = {
                        "chat_name": out["chat_name"],
                        "last_sync_ts": done_ts,
                        "last_sync_str": datetime.now().strftime("%m-%d %H:%M:%S"),
                        "last_msg_count": out["msg_count"],
                        "saved_rel": out["saved_rel"],
                    }
                    latest_done_ts = max(latest_done_ts, done_ts)
                    log.info("后台定时同步完成: %s (%s) -> %d 条消息", out["chat_name"], cid_str, out["msg_count"])
                    show_tray_balloon(
                        "跑团记录定时同步完成",
                        f"已自动同步《{out['chat_name']}》最新 {out['msg_count']} 条消息。",
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as chat_exc:
                    next_streak = streak + 1
                    backoff_sec = min(1800.0, 60.0 * (2 ** min(next_streak - 1, 5)))
                    _AUTO_SYNC_FAIL_BACKOFF[cid_str] = (time.time() + backoff_sec, next_streak)
                    log.warning(
                        "后台定时同步单群失败，已隔离退避 %.0f 秒 (%s): %s",
                        backoff_sec,
                        cid_str,
                        chat_exc,
                    )

            if updated_entries:
                # Re-read fresh prefs right before saving so concurrent pin/bookmark/schedule edits are NEVER overwritten!
                fresh_prefs = _load_qq_prefs()
                fresh_scheds = fresh_prefs.setdefault("auto_sync_schedules", {})
                any_merged = False
                for cid_str, patch in updated_entries.items():
                    cur_entry = fresh_scheds.get(cid_str)
                    if isinstance(cur_entry, dict):
                        cur_entry.update(patch)
                        any_merged = True
                if any_merged:
                    fresh_prefs["last_global_sync_ts"] = max(
                        float(fresh_prefs.get("last_global_sync_ts") or 0.0),
                        latest_done_ts,
                    )
                    _save_qq_prefs(fresh_prefs)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            log.warning("后台定时同步轮询异常: %s", exc)


def _parse_loose_time_str(raw: str) -> datetime | None:
    s = str(raw or "").strip().replace("/", "-").replace("T", " ")
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[: len(fmt) + 2].strip(), fmt)
        except ValueError:
            continue
    return None


async def api_qq_fetch_log(request: Request) -> JSONResponse:
    body = await request.json()
    chats_raw = body.get("chats") or body.get("chat") or ""
    chat_list = list(
        dict.fromkeys(
            str(x).strip()
            for x in (chats_raw if isinstance(chats_raw, list) else str(chats_raw).split(","))
            if str(x).strip()
        )
    )
    if not chat_list:
        return JSONResponse({"ok": False, "error": "请至少选择一个 QQ 群或会话"}, status_code=400)
    if len(chat_list) > 20:
        return JSONResponse({"ok": False, "error": "单次最多同时提取 20 个 QQ 群或会话"}, status_code=400)

    period = str(body.get("period") or "").strip()
    start_time = str(body.get("start_time") or "").strip()
    end_time = str(body.get("end_time") or "").strip()
    if start_time and end_time:
        dt_start = _parse_loose_time_str(start_time)
        dt_end = _parse_loose_time_str(end_time)
        if dt_start is not None and dt_end is not None and dt_start > dt_end:
            return JSONResponse({"ok": False, "error": "起始时间不能晚于结束时间，请检查时间范围"}, status_code=400)
    max_fetch_cap = 50000
    raw_lim_in = body.get("limit")
    period_low = period.lower()
    has_explicit_dates = bool(start_time or end_time)
    query_period = "" if (has_explicit_dates or period_low in ("recent", "all")) else period

    if raw_lim_in is None or str(raw_lim_in).strip() == "" or str(raw_lim_in).strip() == "0":
        if period_low == "recent" and not has_explicit_dates:
            raw_lim = 500
            is_unlimited_req = False
        else:
            raw_lim = max_fetch_cap
            is_unlimited_req = True
    else:
        try:
            raw_lim = int(raw_lim_in)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "提取条数上限需填写有效的正整数（留空则按周期默认）"}, status_code=400)
        is_unlimited_req = raw_lim <= 0
        if is_unlimited_req:
            raw_lim = 500 if (period_low == "recent" and not has_explicit_dates) else max_fetch_cap
    limit = max(10, min(max_fetch_cap, raw_lim))
    was_capped = (raw_lim > max_fetch_cap) or is_unlimited_req
    auto_slice = bool(body.get("auto_slice_log", False))

    cancel_ev = threading.Event()

    def _work() -> dict[str, Any]:
        t0 = time.perf_counter()
        combined_msgs: list[dict[str, Any]] = []
        names: list[str] = []
        ids: list[str] = []
        any_has_more = False
        per_chat_cap = max(50, limit // len(chat_list))

        for ch in chat_list:
            if cancel_ev.is_set():
                raise InterruptedError("提取已随页面刷新中止")
            res = QQ_STORE.get_messages(
                ch,
                limit=per_chat_cap,
                offset=0,
                period=query_period,
                start_time=start_time,
                end_time=end_time,
                cancel_event=cancel_ev,
            )
            c_name = res.get("name") or ch
            c_id = res.get("chat_id") or ch
            is_grp_chat = bool(res.get("is_group", True))
            if res.get("has_more"):
                any_has_more = True
            names.append(c_name)
            ids.append(c_id)
            batch = list(res.get("messages") or [])
            for m in batch:
                m["is_private_chat"] = not is_grp_chat
                m["source_chat_name"] = c_name
                m["source_chat_id"] = c_id
                if len(chat_list) > 1 and is_grp_chat:
                    m["sender_name"] = f"[{c_name}] {m.get('sender_name','')}"
            combined_msgs.extend(batch)

        if has_explicit_dates:
            p_label = f"{start_time} ~ {end_time}"
        elif period_low == "recent":
            p_label = f"最近{limit}条" if any_has_more else f"最近 {len(combined_msgs)} 条"
        elif period_low == "all":
            p_label = "全部历史"
        elif period:
            p_label = period
        elif any_has_more:
            p_label = f"最近 {len(combined_msgs)} 条（仍有更早记录）"
        else:
            p_label = f"全部 {len(combined_msgs)} 条"

        capped_notice = ""
        if was_capped and any_has_more:
            capped_notice = f"已按单次安全上限提取最近 {max_fetch_cap:,} 条消息（如需更早历史，可配合截止日期分段提取）"
        elif raw_lim > max_fetch_cap:
            capped_notice = f"已提取当前会话全部可用记录（共 {len(combined_msgs):,} 条，单次安全上限 {max_fetch_cap:,} 条）"

        if cancel_ev.is_set():
            raise InterruptedError("提取已随页面刷新中止")

        sess = analyze_messages_into_session(
            combined_msgs,
            chat_id=",".join(ids),
            chat_name=" + ".join(names),
            period_label=p_label,
            auto_slice_log=auto_slice,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        bm_cid, bm = _resolve_bookmark_for_chat_id(_load_qq_prefs().get("bookmarks") or {}, sess["chat_id"])
        return {
            "ok": True,
            "elapsed_ms": elapsed_ms,
            "chat_id": sess["chat_id"],
            "chat_name": sess["chat_name"],
            "period_label": sess["period_label"],
            "has_more": any_has_more,
            "requested_limit": raw_lim,
            "applied_limit": limit,
            "capped_notice": capped_notice,
            "bookmark": bm,
            "bookmark_chat_id": bm_cid,
            "auto_sliced": sess.get("auto_sliced"),
            "total_messages": len(sess["messages"]),
            "dice_count": sess.get("dice_count", 0),
            "speakers": sess["speakers"],
            "character_states": sess["character_states"],
            "status_changes": sess["status_changes"],
            "unique_images": sess["unique_images"],
            "preview_messages": sess["messages"][-250:],
            "raw_transcript_preview": sess["raw_transcript"][:45000],
            "raw_transcript_total_chars": len(sess["raw_transcript"]),
        }

    async def _watch_disconnect() -> None:
        try:
            while not cancel_ev.is_set():
                if await request.is_disconnected():
                    cancel_ev.set()
                    return
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            pass

    watch_task = asyncio.create_task(_watch_disconnect())
    try:
        out = await run_qq_affine(_work)
        log.info(
            "提取群聊成功: %s (%s) | 消息=%d条 | 血条角色=%d | 状态变更=%d | 去重图=%d | 耗时=%.1fms",
            out["chat_name"],
            out["period_label"],
            out["total_messages"],
            len(out["character_states"]),
            len(out["status_changes"]),
            len(out["unique_images"]),
            out["elapsed_ms"],
        )
        return JSONResponse(out)
    except InterruptedError:
        log.info("提取群聊已随客户端断连/刷新中止 (chats=%s)", chat_list)
        return JSONResponse({"ok": False, "cancelled": True, "error": "提取已随页面刷新中止"}, status_code=499)
    except ValueError as exc:
        msg_s = str(exc)
        if "Invalid time format" in msg_s:
            msg_s = f"时间范围格式不正确（请使用 YYYY-MM-DD 格式）：{exc}"
        elif "Chat not found" in msg_s:
            msg_s = f"未找到所选会话，请先点击会话栏「🔄 刷新」后重试：{exc}"
        return JSONResponse({"ok": False, "error": msg_s}, status_code=400)
    except Exception as exc:
        log.exception("提取群聊失败 (chats=%s): %s", chat_list, exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    finally:
        cancel_ev.set()
        watch_task.cancel()


async def api_qq_export_base(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": False, "error": "请先在板块一提取群聊记录"}, status_code=400)
    body = await request.json()
    fmt = str(body.get("format") or "txt").lower()
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", ACTIVE_SESSION["chat_name"])[:40] or "跑团群聊"
    raw_stem = str(body.get("file_stem") or "").strip()
    if raw_stem:
        raw_stem = re.sub(r"\.(?:txt|json|md)$", "", raw_stem, flags=re.IGNORECASE).strip()
    from backend.state import safe_workspace_path

    base_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", raw_stem or f"{safe_name}_基础Log_{ts_tag}").strip(". ")[:80].strip(". ")
    if not base_name or base_name in {".", ".."}:
        base_name = f"{safe_name}_基础Log_{ts_tag}"

    ext_out = "json" if fmt == "json" else "txt"
    try:
        out_p = safe_workspace_path(f"logs/{base_name}.{ext_out}")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        if ext_out == "json":
            payload = {
                "chat_id": ACTIVE_SESSION["chat_id"],
                "chat_name": ACTIVE_SESSION["chat_name"],
                "character_states": ACTIVE_SESSION["character_states"],
                "status_changes": ACTIVE_SESSION["status_changes"],
                "unique_images": ACTIVE_SESSION["unique_images"],
                "messages": ACTIVE_SESSION["messages"],
            }
            out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            out_p.write_text(ACTIVE_SESSION["raw_transcript"] + "\n", encoding="utf-8")
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"导出文件名无效或写入失败：{exc}"}, status_code=400)

    log.info("导出基础 Log 成功: logs/%s (%d 条)", out_p.name, len(ACTIVE_SESSION["messages"]))
    return JSONResponse(
        {
            "ok": True,
            "saved_path": str(out_p.resolve()),
            "rel_path": f"logs/{out_p.name}",
            "count": len(ACTIVE_SESSION["messages"]),
        }
    )


async def api_qq_bookmark_post(request: Request) -> JSONResponse:
    """#17: Save or clear a GM session progress bookmark on a specific message in a chat."""
    body = await request.json()
    chat_id = str(body.get("chat_id") or ACTIVE_SESSION.get("chat_id") or "").strip()
    if not chat_id:
        return JSONResponse({"ok": False, "error": "缺少会话 ID"}, status_code=400)
    prefs = _load_qq_prefs()
    if body.get("clear"):
        prefs.setdefault("bookmarks", {}).pop(chat_id, None)
        _save_qq_prefs(prefs)
        return JSONResponse({"ok": True, "bookmark": None})
    bm_time = str(body.get("msg_time") or body.get("time") or "")
    bm_sender = str(body.get("sender_name") or body.get("sender") or "")
    bm = {
        "msg_id": str(body.get("msg_id") or ""),
        "time": bm_time,
        "msg_time": bm_time,
        "sender": bm_sender,
        "sender_name": bm_sender,
        "preview": str(body.get("preview") or "")[:80],
        "saved_at": datetime.now().strftime("%m-%d %H:%M"),
    }
    prefs.setdefault("bookmarks", {})[chat_id] = bm
    _save_qq_prefs(prefs)
    log.info("已保存跑团带团进度书签: chat=%s | msg=%s (%s)", chat_id, bm["msg_id"], bm["time"])
    return JSONResponse({"ok": True, "bookmark": bm})


async def api_qq_gallery_action(request: Request) -> JSONResponse:
    """#13: Batch export gallery images or archive into `workspace/assets/` for 1-click insertion into Worldbook."""
    body = await request.json()
    action = str(body.get("action") or "to_assets").strip()
    raw_paths = body.get("image_paths") or body.get("paths") or []
    doc_rel_path = str(body.get("doc_rel_path") or "").strip().replace("\\", "/").lstrip("/")
    if not isinstance(raw_paths, list) or not raw_paths:
        return JSONResponse({"ok": False, "error": "请至少选择一张群聊图片"}, status_code=400)

    from backend.agy_bridge import _is_valid_image_by_magic
    from backend.state import normalize_resolved_path

    allowed_roots = [normalize_resolved_path(r) for r in _allowed_local_image_roots()]
    blocked_exec_exts = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".py", ".dll", ".msi", ".com", ".scr", ".sh"}
    valid_files: list[Path] = []
    for rp in raw_paths:
        try:
            p = normalize_resolved_path(Path(str(rp or "")))
        except OSError:
            continue
        if (
            p.is_file()
            and p.suffix.lower() not in blocked_exec_exts
            and any(p.is_relative_to(r) for r in allowed_roots)
            and _is_valid_image_by_magic(p)
        ):
            valid_files.append(p)
    if not valid_files:
        return JSONResponse({"ok": False, "error": "未找到有效的本地缓存原图文件"}, status_code=404)

    if action == "copy_clipboard":
        ok = await asyncio.to_thread(copy_file_to_windows_clipboard, valid_files[0])
        return JSONResponse({"ok": ok, "copied": valid_files[0].name})

    def _sha256_file_chunked(p: Path, chunk_size: int = 65536) -> str:
        h = hashlib.sha256()
        with p.open("rb") as fp:
            while True:
                buf = fp.read(chunk_size)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()

    if action == "batch_export":
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = WORKSPACE_DIR / "assets" / f"群图批量导出_{ts}"

        def _do_batch_export() -> int:
            out_dir.mkdir(parents=True, exist_ok=True)
            cnt = 0
            for idx, src_p in enumerate(valid_files, 1):
                _mime, true_ext, _gif = detect_image_mime_and_ext(src_p)
                dst = out_dir / f"{idx:03d}_{src_p.stem[:20]}{true_ext}"
                shutil.copy2(src_p, dst)
                cnt += 1
            return cnt

        exported_cnt = await asyncio.to_thread(_do_batch_export)
        if bool(body.get("open_folder", False)) and os.name == "nt":
            try:
                os.startfile(str(out_dir.resolve()))
            except Exception:
                pass
        rel_dir = out_dir.relative_to(WORKSPACE_DIR).as_posix()
        log.info("批量导出群聊图片完成: %s (%d 张)", rel_dir, exported_cnt)
        return JSONResponse(
            {
                "ok": True,
                "count": exported_cnt,
                "folder_rel": rel_dir,
                "rel_dir": rel_dir,
                "abs_dir": str(out_dir.resolve()),
            }
        )

    # Default `to_assets`: save with magic-byte-corrected extension into `workspace/assets/` & return Markdown syntax
    assets_dir = WORKSPACE_DIR / "assets"
    doc_parent: Path | None = None
    if doc_rel_path:
        try:
            cand_doc = (WORKSPACE_DIR / doc_rel_path).resolve()
            if cand_doc.is_relative_to(WORKSPACE_DIR.resolve()):
                doc_parent = cand_doc.parent
        except OSError:
            doc_parent = None

    def _do_to_assets() -> tuple[list[str], list[str], list[dict[str, str]]]:
        assets_dir.mkdir(parents=True, exist_ok=True)
        snips: list[str] = []
        rels: list[str] = []
        items: list[dict[str, str]] = []
        for src_p in valid_files:
            _mime, true_ext, _gif = detect_image_mime_and_ext(src_p)
            h10 = _sha256_file_chunked(src_p)[:10]
            fname = f"qqimg_{h10}{true_ext}"
            dst = assets_dir / fname
            if not dst.is_file():
                shutil.copy2(src_p, dst)
            asset_rel = f"assets/{fname}"
            if doc_parent is not None:
                try:
                    md_href = os.path.relpath(str(dst), str(doc_parent)).replace("\\", "/")
                except ValueError:
                    md_href = f"../assets/{fname}"
            else:
                md_href = f"../assets/{fname}"
            rels.append(asset_rel)
            items.append({"asset_rel": asset_rel, "md_href": md_href})
            snips.append(f"![群聊配图]({md_href})")
        return snips, rels, items

    snippets, saved_rels, saved_items = await asyncio.to_thread(_do_to_assets)
    return JSONResponse(
        {
            "ok": True,
            "saved": saved_items,
            "saved_rels": saved_rels,
            "markdown": "\n".join(snippets),
        }
    )


def _aggregate_session_members_by_uin(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate extracted messages strictly by unique `sender_uin` (fallback `sender_uid`) with full alias history."""
    buckets: dict[str, dict[str, Any]] = {}
    for m in messages:
        uin = str(m.get("sender_uin") or "").strip()
        uid = str(m.get("sender_uid") or "").strip()
        key = uin or uid
        if not key:
            continue
        raw_name = str(m.get("sender_name") or uin or "未知成员").strip()
        base_n, _ = QQ_STORE._parse_trpg_status_card(raw_name)
        disp_n = (base_n or raw_name).strip()
        b = buckets.get(key)
        if b is None:
            b = {
                "uin": key,
                "is_uin": bool(uin),
                "count": 0,
                "name_counts": {},
                "first_time": str(m.get("time") or ""),
                "last_time": str(m.get("time") or ""),
            }
            buckets[key] = b
        b["count"] += 1
        if disp_n:
            b["name_counts"][disp_n] = b["name_counts"].get(disp_n, 0) + 1
        t_s = str(m.get("time") or "")
        if t_s:
            if not b["first_time"] or t_s < b["first_time"]:
                b["first_time"] = t_s
            if not b["last_time"] or t_s > b["last_time"]:
                b["last_time"] = t_s

    out: list[dict[str, Any]] = []
    for b in buckets.values():
        sorted_names = [
            nm for nm, _cnt in sorted(b["name_counts"].items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        out.append(
            {
                "uin": b["uin"],
                "is_uin": b["is_uin"],
                "primary_name": sorted_names[0] if sorted_names else b["uin"],
                "names": sorted_names[:12],
                "count": b["count"],
                "first_time": b["first_time"],
                "last_time": b["last_time"],
            }
        )
    out.sort(key=lambda x: (-x["count"], x["uin"]))
    return out


async def api_qq_session_members(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": False, "error": "请先在板块一提取群聊记录"}, status_code=400)
    members = _aggregate_session_members_by_uin(ACTIVE_SESSION["messages"])
    return JSONResponse(
        {
            "ok": True,
            "chat_name": ACTIVE_SESSION["chat_name"],
            "period_label": ACTIVE_SESSION["period_label"],
            "total_messages": len(ACTIVE_SESSION["messages"]),
            "members": members,
        }
    )


async def api_qq_export_by_members(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": False, "error": "请先在板块一提取群聊记录"}, status_code=400)
    body = await request.json()
    raw_uins = body.get("uins")
    if not isinstance(raw_uins, list):
        return JSONResponse({"ok": False, "error": "请至少勾选一位成员的 QQ 号"}, status_code=400)
    selected_uins = {str(u).strip() for u in raw_uins if str(u).strip()}
    if not selected_uins:
        return JSONResponse({"ok": False, "error": "请至少勾选一位成员的 QQ 号"}, status_code=400)

    include_quoted = bool(body.get("include_quoted", True))
    include_qq_uin = bool(body.get("include_qq_uin", True))
    raw_fname = str(body.get("file_name") or "").strip()

    all_members = _aggregate_session_members_by_uin(ACTIVE_SESSION["messages"])
    sel_meta = [mb for mb in all_members if mb["uin"] in selected_uins]
    if not sel_meta:
        return JSONResponse({"ok": False, "error": "当前已提取记录中未找到所选成员的发言"}, status_code=404)

    matched_msgs: list[dict[str, Any]] = []
    for m in ACTIVE_SESSION["messages"]:
        m_key = str(m.get("sender_uin") or m.get("sender_uid") or "").strip()
        if m_key in selected_uins:
            matched_msgs.append(m)

    if not matched_msgs:
        return JSONResponse({"ok": False, "error": "所选成员在当前时间段内没有发言记录"}, status_code=404)

    ts_tag = datetime.now().strftime("%Y%m%d_%H%M")
    if raw_fname:
        stem_in = re.sub(r"\.md$", "", raw_fname, flags=re.IGNORECASE).strip()
        stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", stem_in).strip(". _")[:72].strip(". _")
    else:
        if len(sel_meta) == 1:
            one_nm = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", sel_meta[0]["primary_name"])[:24].strip(". _") or sel_meta[0]["uin"]
            stem = f"按人筛选_{one_nm}_QQ{sel_meta[0]['uin']}_{ts_tag}"
        else:
            stem = f"按人筛选_{len(sel_meta)}位成员_{ts_tag}"

    from backend.state import _WIN_RESERVED_DEVICE_NAMES

    if not stem or stem.split(".", 1)[0].upper() in _WIN_RESERVED_DEVICE_NAMES:
        stem = f"按人筛选_{ts_tag}"

    lines_md: list[str] = [
        f"# 按 QQ 号筛选专属发言集 — {ACTIVE_SESSION['chat_name']}",
        "",
        f"- 原始时间范围：`{ACTIVE_SESSION['period_label']}`",
        f"- 筛选成员数：`{len(sel_meta)}` 位 ｜ 命中发言数：`{len(matched_msgs)}` 条",
        "",
        "## 成员身份与曾用名片映射表（按唯一 QQ 号精确锁定）",
        "",
        "| QQ 号 | 曾用名片集合 | 发言条数 |",
        "| :--- | :--- | :---: |",
    ]
    for mb in sel_meta:
        aliases = " / ".join(mb["names"]).replace("|", "\\|")
        lines_md.append(f"| `{mb['uin']}` | {aliases} | {mb['count']} |")

    lines_md.extend(["", "---", "", "## 专属发言正文（仅含所选 QQ 号本人消息）", ""])

    for m in matched_msgs:
        full_s = str(m.get("sender_name") or m.get("sender_uin") or "未知").strip()
        base_s, _ = QQ_STORE._parse_trpg_status_card(full_s)
        disp_s = base_s or full_s
        m_uin = str(m.get("sender_uin") or "").strip()
        spk_label = f"{disp_s}(QQ:{m_uin})" if (include_qq_uin and m_uin) else disp_s
        t_s = str(m.get("time") or "").strip()
        txt = str(m.get("text") or "").strip()
        q_info = m.get("quoted")
        if include_quoted and isinstance(q_info, dict) and (q_info.get("sender") or q_info.get("text")):
            q_sender = str(q_info.get("sender") or "群成员").strip()
            q_txt = str(q_info.get("text") or "").replace("\n", " ").strip()[:160]
            lines_md.append(f"> ↩ 回复 {q_sender}：{q_txt}")
        lines_md.append(f"`{t_s}` **{spk_label}**：{txt}")
        lines_md.append("")

    logs_dir = (WORKSPACE_DIR / "logs").resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    out_p = logs_dir / f"{stem}.md"
    out_p.write_text("\n".join(lines_md), encoding="utf-8")
    rel_p = f"logs/{out_p.name}"
    log.info("按 QQ 号筛人导出完成: %s | 成员=%d | 发言=%d条", rel_p, len(sel_meta), len(matched_msgs))
    return JSONResponse(
        {
            "ok": True,
            "path": str(out_p.resolve()),
            "rel_path": rel_p,
            "file_name": out_p.name,
            "member_count": len(sel_meta),
            "message_count": len(matched_msgs),
        }
    )


BLOCK1_ROUTES = [
    Route("/api/local-image", api_local_image),
    Route("/api/qq/status", api_qq_status),
    Route("/api/qq/db-path", api_qq_set_db_path, methods=["POST"]),
    Route("/api/qq/avatar", api_qq_avatar),
    Route("/api/qq/active-session", api_qq_active_session),
    Route("/api/qq/groups", api_qq_groups),
    Route("/api/qq/pin", api_qq_pin_toggle, methods=["POST"]),
    Route("/api/qq/bookmark", api_qq_bookmark_post, methods=["POST"]),
    Route("/api/qq/gallery-action", api_qq_gallery_action, methods=["POST"]),
    Route("/api/qq/auto-sync", api_qq_auto_sync_get, methods=["GET"]),
    Route("/api/qq/auto-sync", api_qq_auto_sync_post, methods=["POST"]),
    Route("/api/qq/auto-sync", api_qq_auto_sync_delete, methods=["DELETE"]),
    Route("/api/qq/fetch-log", api_qq_fetch_log, methods=["POST"]),
    Route("/api/qq/export-base", api_qq_export_base, methods=["POST"]),
    Route("/api/qq/session-members", api_qq_session_members, methods=["GET"]),
    Route("/api/qq/export-by-members", api_qq_export_by_members, methods=["POST"]),
]
