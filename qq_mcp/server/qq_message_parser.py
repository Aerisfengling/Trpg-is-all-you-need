"""Message row parser, forward-item hydrator, image lister, and time-range helpers for QQReadonlyStore."""

from __future__ import annotations

import calendar
import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

try:
    from .media_resolver import clean_ntos_path, resolve_qqnt_image
    from .proto_40800 import decode_40800, decode_40900_forward_items
except ImportError:
    from media_resolver import clean_ntos_path, resolve_qqnt_image  # noqa: E402
    from proto_40800 import decode_40800, decode_40900_forward_items  # noqa: E402


_MSG_COLS = (
    '"40001", "40011", "40013", "40020", "40021", "40027", '
    '"40030", "40033", "40050", CAST("40090" AS BLOB), CAST("40093" AS BLOB), "40800", "40900"'
)
_LIGHT_MSG_COLS = (
    '"40001", "40003", "40011", "40013", "40020", "40021", "40027", '
    '"40030", "40033", "40050", CAST("40090" AS BLOB), CAST("40093" AS BLOB)'
)


def _int_or_str(val: str) -> int | str:
    return int(val) if val.isdigit() else val


def _b2s(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (bytes, bytearray)):
        return bytes(val).decode("utf-8", errors="replace").strip()
    return str(val).strip()


def _msg_order_key(m: dict[str, Any]) -> tuple[int, int, int | str]:
    mid_s = str(m.get("msg_id") or "")
    is_dig = mid_s.isdigit()
    return (int(m.get("create_time") or 0), 0 if is_dig else 1, int(mid_s) if is_dig else mid_s)


def _fetch_rows_by_sorted_rowids(
    mconn: Any,
    table_name: str,
    rowid_sql: str,
    rowid_params: list[Any] | tuple[Any, ...],
    *,
    batch_size: int = 900,
) -> list[tuple[Any, ...]]:
    """Two-phase sequential HDD table lookup: covering-index rowid scan -> ascending rowid sort -> batched IN fetch."""
    rids = [r[0] for r in mconn.execute(rowid_sql, rowid_params).fetchall()]
    if not rids:
        return []
    rids.sort()
    rows: list[tuple[Any, ...]] = []
    for i in range(0, len(rids), batch_size):
        batch = rids[i : i + batch_size]
        placeholders = ",".join("?" * len(batch))
        rows.extend(
            mconn.execute(
                f"SELECT {_MSG_COLS} FROM [{table_name}] WHERE rowid IN ({placeholders})",
                batch,
            ).fetchall()
        )
    return rows


def _append_ts_filter_clauses(
    clauses: list[str],
    params: list[Any],
    col: str,
    start_ts: int | None,
    end_ts: int | None,
    *,
    pad_sec: int = 0,
) -> None:
    """Append SQL time-range filter compatible with both 10-digit seconds and 13-digit milliseconds."""
    s = max(0, start_ts - pad_sec) if start_ts is not None else None
    e = (end_ts + pad_sec) if end_ts is not None else None
    if s is not None and e is not None:
        clauses.append(f'(("{col}" >= ? AND "{col}" <= ?) OR ("{col}" >= ? AND "{col}" <= ?))')
        params.extend([s, e, s * 1000, e * 1000 + 999])
    elif s is not None:
        clauses.append(f'(("{col}" >= ? AND "{col}" < 10000000000) OR ("{col}" >= ?))')
        params.extend([s, s * 1000])
    elif e is not None:
        clauses.append(f'(("{col}" <= ?) OR ("{col}" >= 10000000000 AND "{col}" <= ?))')
        params.extend([e, e * 1000 + 999])


def parse_period_or_range(
    period: str = "",
    start_time: str = "",
    end_time: str = "",
) -> tuple[int | None, int | None]:
    now = datetime.now()
    p = (period or "").strip().lower()
    has_explicit_range = bool((start_time or "").strip() or (end_time or "").strip())
    if p and not has_explicit_range:
        if p in {"today", "今天"}:
            s = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return int(s.timestamp()), int(now.timestamp())
        if p in {"yesterday", "昨天"}:
            y = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            e = y.replace(hour=23, minute=59, second=59)
            return int(y.timestamp()), int(e.timestamp())
        if p in {"this_week", "本周"}:
            s = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            return int(s.timestamp()), int(now.timestamp())
        if p in {"last_week", "上周"}:
            this_mon = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            last_mon = this_mon - timedelta(days=7)
            return int(last_mon.timestamp()), int((this_mon - timedelta(seconds=1)).timestamp())
        m = re.fullmatch(r"(\d+)\s*([hdw])", p)
        if m:
            val, unit = int(m.group(1)), m.group(2)
            delta = timedelta(hours=val) if unit == "h" else (timedelta(days=val) if unit == "d" else timedelta(weeks=val))
            return int((now - delta).timestamp()), int(now.timestamp())
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p):
            dt = datetime.strptime(p, "%Y-%m-%d")
            return int(dt.timestamp()), int(dt.replace(hour=23, minute=59, second=59).timestamp())

    def _parse_one(val: str, is_end: bool) -> int | None:
        v = (val or "").strip()
        if not v:
            return None
        for fmt, date_only in (
            ("%Y-%m-%d %H:%M:%S", False),
            ("%Y-%m-%d %H:%M", False),
            ("%Y-%m-%d", True),
        ):
            try:
                dt = datetime.strptime(v, fmt)
                if date_only and is_end:
                    dt = dt.replace(hour=23, minute=59, second=59)
                return int(dt.timestamp())
            except ValueError:
                continue
        raise ValueError(f"Invalid time format: {v}. Expected YYYY-MM-DD[ HH:MM[:SS]]")

    return _parse_one(start_time, False), _parse_one(end_time, True)


def _parse_granularity_span(expr: str) -> tuple[int, int]:
    """Parse a single date/time string into an inclusive (start_ts, end_ts) span matching its precision."""
    v = (expr or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}", v):
        dt = datetime.strptime(v, "%Y-%m")
        last_day = calendar.monthrange(dt.year, dt.month)[1]
        end_dt = dt.replace(day=last_day, hour=23, minute=59, second=59)
        return int(dt.timestamp()), int(end_dt.timestamp())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        dt = datetime.strptime(v, "%Y-%m-%d")
        return int(dt.timestamp()), int(dt.replace(hour=23, minute=59, second=59).timestamp())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}", v):
        dt = datetime.strptime(v.replace("T", " "), "%Y-%m-%d %H")
        return int(dt.timestamp()), int(dt.replace(minute=59, second=59).timestamp())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", v):
        dt = datetime.strptime(v.replace("T", " "), "%Y-%m-%d %H:%M")
        return int(dt.timestamp()), int(dt.replace(second=59).timestamp())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", v):
        dt = datetime.strptime(v.replace("T", " "), "%Y-%m-%d %H:%M:%S")
        ts = int(dt.timestamp())
        return ts, ts
    raise ValueError(
        f"Invalid time expression: {expr}. Expected YYYY-MM, YYYY-MM-DD[ HH[:MM[:SS]]], period keyword, or start..end."
    )


def _parse_bound(val: str, is_end: bool) -> int | None:
    v = (val or "").strip()
    if not v:
        return None
    s_ts, e_ts = _parse_granularity_span(v)
    return e_ts if is_end else s_ts


def parse_time_ranges(
    time_ranges: list[str | dict[str, Any]] | str | None = None,
    *,
    period: str = "",
    start_time: str = "",
    end_time: str = "",
) -> list[tuple[int | None, int | None]]:
    """Parse one or more discrete timestamps, named periods, or [start, end] windows into merged spans."""
    raw_spans: list[tuple[int | None, int | None]] = []
    if (period or "").strip() or (start_time or "").strip() or (end_time or "").strip():
        s0, e0 = parse_period_or_range(period=period, start_time=start_time, end_time=end_time)
        if s0 is not None or e0 is not None:
            raw_spans.append((s0, e0))

    items: list[str | dict[str, Any]]
    if time_ranges is None:
        items = []
    elif isinstance(time_ranges, str):
        items = [time_ranges] if time_ranges.strip() else []
    else:
        items = list(time_ranges)

    for entry in items:
        if isinstance(entry, dict):
            if "at" in entry and str(entry.get("at") or "").strip():
                s_pt, e_pt = _parse_granularity_span(str(entry["at"]))
                win_min = float(entry.get("window_minutes") or 0)
                pad = max(0, int(round(win_min * 60)))
                raw_spans.append((max(0, s_pt - pad), e_pt + pad))
                continue
            s_raw = str(entry.get("start") or entry.get("start_time") or "").strip()
            e_raw = str(entry.get("end") or entry.get("end_time") or "").strip()
            s_ts = _parse_bound(s_raw, False)
            e_ts = _parse_bound(e_raw, True)
            if s_ts is not None or e_ts is not None:
                raw_spans.append((s_ts, e_ts))
        elif isinstance(entry, str):
            val = entry.strip()
            if not val:
                continue
            sep = ".." if ".." in val else ("~" if "~" in val else "")
            if sep:
                left, right = val.split(sep, 1)
                s_ts = _parse_bound(left, False)
                e_ts = _parse_bound(right, True)
                if s_ts is not None or e_ts is not None:
                    raw_spans.append((s_ts, e_ts))
                continue
            low = val.lower()
            if low in {"today", "今天", "yesterday", "昨天", "this_week", "本周", "last_week", "上周"} or re.fullmatch(
                r"\d+\s*[hdw]", low
            ):
                s_ts, e_ts = parse_period_or_range(period=val)
                raw_spans.append((s_ts, e_ts))
                continue
            raw_spans.append(_parse_granularity_span(val))

    if not raw_spans:
        return []

    raw_spans.sort(key=lambda sp: (sp[0] if sp[0] is not None else -10**18, sp[1] if sp[1] is not None else 10**18))
    merged: list[tuple[int | None, int | None]] = [raw_spans[0]]
    for cur_s, cur_e in raw_spans[1:]:
        prev_s, prev_e = merged[-1]
        if prev_e is None or cur_s is None or cur_s <= prev_e + 1:
            new_e = None if (prev_e is None or cur_e is None) else max(prev_e, cur_e)
            merged[-1] = (prev_s, new_e)
        else:
            merged.append((cur_s, cur_e))
    return merged


class QQMessageParserMixin:
    """Mixin providing message decoding, forward hydration, timestamp formatting, and image listing."""

    def _row_to_message(
        self,
        row: tuple[Any, ...],
        *,
        chat_type: str,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        group_map: dict[str, str],
        group_cards: dict[str, str] | None,
        self_uin: str,
        self_uid: str,
        self_name: str,
    ) -> dict[str, Any] | None:
        msg_id, msg_type, direction, suid_raw, puid_raw, cuid_raw, pqq_raw, sqq_raw, ts_sec, n90, n93, blob = row[:12]
        blob_40900 = row[12] if len(row) > 12 else None
        if int(msg_type or 0) == 5 or int(direction or 0) == 3:
            return None
        ts_i = int(ts_sec or 0)
        if ts_i <= 0:
            return None

        suid = _b2s(suid_raw)
        suin = _b2s(sqq_raw)
        if suin == "0":
            suin = ""
        snap_nick = _b2s(n90)
        snap_card = _b2s(n93) or snap_nick
        s_uin, s_uid, s_name = self._resolve_person(suid, suin, snap_card, by_uid, by_uin)
        is_self = (
            int(direction or 0) == 1
            or (bool(self_uin) and s_uin == self_uin)
            or (bool(self_uid) and s_uid == self_uid)
        )

        curr_card = ""
        if chat_type == "group":
            gcode = _b2s(cuid_raw) or _b2s(puid_raw) or _b2s(pqq_raw)
            if not gcode:
                return None
            chat_id = gcode
            chat_name = group_map.get(gcode, gcode)
            peer_uin = ""
            peer_uid = ""
            if group_cards:
                curr_card = group_cards.get(s_uin) or group_cards.get(s_uid) or ""
            # Prefer per-message real-time group card snapshot (col 40093) over static current group card!
            if snap_card:
                s_name = snap_card
            elif curr_card:
                s_name = curr_card
            elif snap_nick:
                s_name = snap_nick
        else:
            puid = _b2s(puid_raw)
            puin = _b2s(pqq_raw)
            if puin == "0":
                puin = ""
            peer_uin, peer_uid, chat_name = self._resolve_person(
                puid, puin, None if is_self else (n90 or n93), by_uid, by_uin
            )
            chat_id = peer_uin or peer_uid
            if not chat_id:
                return None

        decoded = decode_40800(blob)
        resolved_images: list[dict[str, Any]] = []
        msg_text = decoded["text"]
        for raw_img in decoded.get("images") or []:
            r_img = resolve_qqnt_image(self.nt_data_dir, raw_img, ts_sec=ts_i, recent_pic_months=self._recent_pic_months)
            idx_num = raw_img.get("index", len(resolved_images) + 1)
            r_img["index"] = idx_num
            resolved_images.append(r_img)
            if r_img.get("local_path"):
                marker_prefix = f"[图片#{idx_num}"
                if marker_prefix in msg_text:
                    msg_text = msg_text.replace(marker_prefix, f"[图片#{idx_num} path={r_img['local_path']}", 1)
                else:
                    ek_prefix = f"[表情图#{idx_num}"
                    if ek_prefix in msg_text:
                        msg_text = msg_text.replace(ek_prefix, f"[表情图#{idx_num} path={r_img['local_path']}", 1)

        resolved_files: list[dict[str, Any]] = []
        for raw_f in decoded.get("files") or []:
            lp = clean_ntos_path(str(raw_f.get("explicit_path") or ""), self.nt_data_dir)
            tp = clean_ntos_path(str(raw_f.get("thumb_hint") or ""), self.nt_data_dir)
            resolved_files.append(
                {
                    "kind": raw_f.get("kind", "file"),
                    "file_name": raw_f.get("file_name", ""),
                    "file_size": int(raw_f.get("file_size") or 0),
                    "md5": raw_f.get("md5", ""),
                    "local_path": Path(lp).as_posix() if (lp and Path(lp).is_file()) else "",
                    "thumb_path": Path(tp).as_posix() if (tp and Path(tp).is_file()) else "",
                }
            )

        mentions_out: list[dict[str, str]] = []
        for m in decoded["mentions"]:
            muin, muid, mname = self._resolve_person(m.get("uid", ""), m.get("uin", ""), m.get("name", ""), by_uid, by_uin)
            mentions_out.append({"uin": muin, "uid": muid, "name": m.get("name") or mname})

        reply_raw = decoded.get("reply")
        r_uin = ""
        r_uid = ""
        r_name = ""
        r_summary = ""
        if isinstance(reply_raw, dict):
            r_uin, r_uid, r_name = self._resolve_person(
                reply_raw.get("uid", ""),
                reply_raw.get("uin", ""),
                reply_raw.get("name", ""),
                by_uid,
                by_uin,
            )
            r_summary = str(reply_raw.get("summary") or "")

        forward_obj: dict[str, Any] | None = None
        fmeta = decoded.get("forward_meta")
        is_multi_msg = fmeta is not None or (16 in (decoded.get("content_types") or [])) or int(msg_type or 0) == 8
        if is_multi_msg:
            raw_fwd_items = decode_40900_forward_items(blob_40900) if blob_40900 else []
            hydrated_fwd = self._hydrate_forward_items(
                raw_fwd_items,
                parent_ts=ts_i,
                by_uid=by_uid,
                by_uin=by_uin,
                group_cards=group_cards,
            )
            if fmeta or hydrated_fwd:
                title_s = (fmeta or {}).get("title") or "合并转发的聊天记录"
                prev_lines = list((fmeta or {}).get("preview_lines") or [])
                if not prev_lines and hydrated_fwd:
                    prev_lines = [f"{fm['sender_name']}: {fm['text'][:60]}" for fm in hydrated_fwd[:4]]
                cnt_n = len(hydrated_fwd) or int((fmeta or {}).get("count") or len(prev_lines))
                sum_s = (fmeta or {}).get("summary") or f"查看{cnt_n}条转发消息"
                forward_obj = {
                    "title": title_s,
                    "summary": sum_s,
                    "count": cnt_n,
                    "preview_lines": prev_lines,
                    "messages": hydrated_fwd,
                }
                if not msg_text:
                    msg_text = f"[合并转发: {title_s} ({cnt_n}条)]"

        return {
            "chat_type": chat_type,
            "chat_id": chat_id,
            "chat_name": chat_name,
            "peer_uin": peer_uin,
            "peer_uid": peer_uid,
            "msg_id": str(msg_id),
            "create_time": self._safe_unix_sec(ts_i),
            "time": self._safe_fmt_ts(ts_i),
            "sender_uin": s_uin,
            "sender_uid": s_uid,
            "sender_name": (self_name if is_self and (not s_name or s_name == self_uin) else s_name),
            **({"sender_card_snapshot": snap_card} if snap_card else {}),
            **({"sender_current_card": curr_card} if curr_card else {}),
            "is_self": is_self,
            "text": msg_text,
            "mentions": mentions_out,
            **({"images": resolved_images} if resolved_images else {}),
            **({"files": resolved_files} if resolved_files else {}),
            **({"forward": forward_obj} if forward_obj else {}),
            "reply_sender_uin": r_uin,
            "reply_sender_uid": r_uid,
            "reply_sender_name": r_name,
            **({"quoted": {"sender": r_name, "text": r_summary}} if (r_name or r_summary) else {}),
            "self_uin": self_uin,
            "self_uid": self_uid,
            "self_name": self_name,
        }

    @staticmethod
    def _safe_unix_sec(ts_val: Any, fallback: int = 0) -> int:
        try:
            ts = int(ts_val or 0)
        except (ValueError, TypeError):
            ts = 0
        if ts > 10**11:
            ts //= 1000
        if ts <= 0 or ts > 32503680000:
            if fallback > 0:
                return QQMessageParserMixin._safe_unix_sec(fallback, 0)
            return 0
        return ts

    @staticmethod
    def _safe_fmt_ts(ts_val: Any, fallback: int = 0) -> str:
        safe_ts = QQMessageParserMixin._safe_unix_sec(ts_val, fallback)
        if safe_ts <= 0:
            return ""
        try:
            return datetime.fromtimestamp(safe_ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            return ""

    def _hydrate_forward_items(
        self,
        raw_items: list[dict[str, Any]],
        *,
        parent_ts: int,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        group_cards: dict[str, str] | None,
    ) -> list[dict[str, Any]]:
        """Hydrate decoded `40900` merged-forward entries with resolved names, timestamps, images, and nested dialogs."""
        out: list[dict[str, Any]] = []
        for it in raw_items:
            dec = it.get("decoded") or {}
            fts = self._safe_unix_sec(it.get("create_time"), parent_ts)
            raw_sname = str(it.get("sender_name") or "").strip()
            suin = str(it.get("sender_uin") or "").strip()
            suid = str(it.get("sender_uid") or "").strip()
            e_uin, e_uid, resolved_name = self._resolve_person(suid, suin, raw_sname, by_uid, by_uin)
            # Prefer embedded card snapshot (`raw_sname` from 40093/40090) when non-numeric, else group card / profile
            if raw_sname and not raw_sname.isdigit() and not raw_sname.startswith("u_"):
                disp_name = raw_sname
            elif group_cards and (group_cards.get(e_uin) or group_cards.get(e_uid)):
                disp_name = group_cards.get(e_uin) or group_cards.get(e_uid) or resolved_name
            else:
                disp_name = resolved_name or raw_sname or "群成员"

            ftxt = str(dec.get("text") or "")
            f_imgs: list[dict[str, Any]] = []
            for raw_img in dec.get("images") or []:
                r_img = resolve_qqnt_image(self.nt_data_dir, raw_img, ts_sec=fts, recent_pic_months=self._recent_pic_months)
                idx_num = raw_img.get("index", len(f_imgs) + 1)
                r_img["index"] = idx_num
                f_imgs.append(r_img)
                if r_img.get("local_path"):
                    mp = f"[图片#{idx_num}"
                    if mp in ftxt:
                        ftxt = ftxt.replace(mp, f"[图片#{idx_num} path={r_img['local_path']}", 1)

            nested_raw = it.get("nested_forward_items") or []
            nested_hydrated = (
                self._hydrate_forward_items(
                    nested_raw,
                    parent_ts=fts,
                    by_uid=by_uid,
                    by_uin=by_uin,
                    group_cards=group_cards,
                )
                if nested_raw
                else []
            )
            nf_meta = dec.get("forward_meta")
            nested_fwd = None
            if nf_meta or nested_hydrated:
                ntitle = (nf_meta or {}).get("title") or "合并转发的聊天记录"
                ncnt = len(nested_hydrated) or int((nf_meta or {}).get("count") or 0)
                nested_fwd = {
                    "title": ntitle,
                    "summary": (nf_meta or {}).get("summary") or f"查看{ncnt}条转发消息",
                    "count": ncnt,
                    "preview_lines": list((nf_meta or {}).get("preview_lines") or []),
                    "messages": nested_hydrated,
                }

            rep = dec.get("reply")
            quoted_sub = None
            if isinstance(rep, dict) and (rep.get("name") or rep.get("summary")):
                quoted_sub = {"sender": str(rep.get("name") or ""), "text": str(rep.get("summary") or "")}

            out.append(
                {
                    "msg_id": it.get("msg_id", ""),
                    "create_time": fts,
                    "time": self._safe_fmt_ts(fts),
                    "sender_uin": e_uin,
                    "sender_uid": e_uid,
                    "sender_name": disp_name,
                    "text": ftxt,
                    **({"images": f_imgs} if f_imgs else {}),
                    **({"quoted": quoted_sub} if quoted_sub else {}),
                    **({"forward": nested_fwd} if nested_fwd else {}),
                }
            )
        return out

    def list_chat_images(
        self,
        *,
        chats: str | list[str] | None = None,
        period: str = "3d",
        start_time: str = "",
        end_time: str = "",
        limit: int = 80,
        min_width: int = 0,
        only_cached: bool = False,
    ) -> dict[str, Any]:
        """List and deduplicate images across specified QQ chats (or all recently active groups) with local disk paths."""
        cap = max(1, min(300, int(limit)))
        min_w = max(0, int(min_width))

        target_chats: list[str] = []
        if chats:
            target_chats = [chats] if isinstance(chats, str) else [str(c) for c in chats if str(c).strip()]
        else:
            sess = self.list_sessions(limit=25, groups_only=True)
            target_chats = [str(s["chat_id"]) for s in (sess.get("sessions") or []) if s.get("chat_id")]

        dedup: dict[str, dict[str, Any]] = {}
        scanned_msgs = 0
        for ch in target_chats:
            try:
                res = self.get_messages(
                    ch,
                    limit=400,
                    offset=0,
                    period=period,
                    start_time=start_time,
                    end_time=end_time,
                )
            except Exception:
                continue
            msgs = res.get("messages") or []
            cname = res.get("name", ch)
            cid = res.get("chat_id", ch)
            for idx_m, m in enumerate(msgs):
                scanned_msgs += 1
                imgs = m.get("images") or []
                if not imgs:
                    continue
                prev_txt = msgs[idx_m - 1]["text"][:80] if idx_m > 0 else ""
                next_txt = msgs[idx_m + 1]["text"][:80] if idx_m + 1 < len(msgs) else ""
                for im in imgs:
                    w = int(im.get("width") or 0)
                    h = int(im.get("height") or 0)
                    lp = str(im.get("local_path") or "")
                    if min_w > 0 and w < min_w:
                        continue
                    if only_cached and not lp:
                        continue
                    key = im.get("md5") or lp or f"{cid}:{m['msg_id']}"
                    if key not in dedup:
                        dedup[key] = {
                            "md5": im.get("md5", ""),
                            "local_path": lp,
                            "variant": im.get("variant", "not_cached"),
                            "width": w,
                            "height": h,
                            "file_size": int(im.get("file_size") or 0),
                            "count": 1,
                            "chat_id": cid,
                            "chat_name": cname,
                            "sender_name": m.get("sender_name", ""),
                            "time": m.get("time", ""),
                            "msg_id": m.get("msg_id", ""),
                            "surrounding_context": " / ".join(x for x in (prev_txt, m.get("text", "")[:100], next_txt) if x),
                        }
                    else:
                        dedup[key]["count"] += 1

        items = sorted(dedup.values(), key=lambda x: (bool(x["local_path"]), x["time"]), reverse=True)[:cap]
        return {
            "ok": True,
            "chats_scanned": len(target_chats),
            "messages_scanned": scanned_msgs,
            "unique_images_found": len(dedup),
            "returned": len(items),
            "images": items,
        }

