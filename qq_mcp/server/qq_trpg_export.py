"""TRPG log slicing, chat export, incremental dump, and multi-group digest for QQReadonlyStore."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from .qq_message_parser import (
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        parse_period_or_range,
    )
except ImportError:
    from qq_message_parser import (  # noqa: E402
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        parse_period_or_range,
    )


class QQTrpgExportMixin:
    """Mixin providing TRPG .log extraction, status-card parsing, export_chat, and digest_all_groups."""

    def dump_incremental(
        self,
        *,
        since_sec: int = 0,
        max_messages: int = 500,
        max_sessions: int = 60,
        per_chat_limit: int = 80,
    ) -> dict[str, Any]:
        """Incrementally dump recent DMs + active groups via indexed lookups."""
        try:
            vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        except Exception as exc:
            return {"ok": False, "reason": f"open_failed:{type(exc).__name__}:{exc}", "messages": []}

        cap = max(20, min(2000, int(max_messages)))
        sess_cap = max(1, min(200, int(max_sessions)))
        chat_cap = max(10, min(300, int(per_chat_limit)))
        since_i = max(0, int(since_sec))
        max_ts = since_i
        c2c_msgs: list[dict[str, Any]] = []
        group_msgs: list[dict[str, Any]] = []
        seen_msg_keys: set[str] = set()

        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            self_uin, self_uid, self_name = self._infer_self_identity(by_uin)

            c2c_rows = mconn.execute(
                f'SELECT {_MSG_COLS} FROM c2c_msg_table ORDER BY "40001" DESC LIMIT ?',
                (max(200, cap),),
            ).fetchall()
            for row in c2c_rows:
                ts_val = int(row[8] or 0)
                if since_i > 0 and ts_val < since_i:
                    continue
                item = self._row_to_message(
                    row,
                    chat_type="private",
                    by_uid=by_uid,
                    by_uin=by_uin,
                    group_map=group_map,
                    group_cards=None,
                    self_uin=self_uin,
                    self_uid=self_uid,
                    self_name=self_name,
                )
                if not item:
                    continue
                dedup = f"private:{item['msg_id']}"
                if dedup in seen_msg_keys:
                    continue
                seen_msg_keys.add(dedup)
                c2c_msgs.append(item)
                if ts_val > max_ts:
                    max_ts = ts_val

            group_sessions = mconn.execute(
                'SELECT "40021", "40027", "40050" FROM recent_contact_v3_table '
                'WHERE "40010"=2 AND "40050" >= ? ORDER BY "40050" DESC LIMIT ?',
                (since_i, sess_cap),
            ).fetchall()

            for col_21, col_27, _last_ts in group_sessions:
                gcode = _b2s(col_21) or _b2s(col_27)
                if not gcode:
                    continue
                rows = mconn.execute(
                    f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                    (gcode, chat_cap),
                ).fetchall()
                for row in rows:
                    ts_val = int(row[8] or 0)
                    if since_i > 0 and ts_val < since_i:
                        continue
                    item = self._row_to_message(
                        row,
                        chat_type="group",
                        by_uid=by_uid,
                        by_uin=by_uin,
                        group_map=group_map,
                        group_cards=None,
                        self_uin=self_uin,
                        self_uid=self_uid,
                        self_name=self_name,
                    )
                    if not item:
                        continue
                    dedup = f"group:{item['msg_id']}"
                    if dedup in seen_msg_keys:
                        continue
                    seen_msg_keys.add(dedup)
                    group_msgs.append(item)
                    if ts_val > max_ts:
                        max_ts = ts_val
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

        c2c_msgs.sort(key=lambda m: (int(m["create_time"]), m["msg_id"]))
        group_msgs.sort(key=lambda m: (int(m["create_time"]), m["msg_id"]))
        c2c_keep = c2c_msgs[-max(100, cap // 3) :]
        grp_budget = max(0, cap - len(c2c_keep))
        grp_keep = group_msgs[-grp_budget:] if grp_budget else []
        messages = sorted(c2c_keep + grp_keep, key=lambda m: (int(m["create_time"]), m["msg_id"]))

        return {
            "ok": True,
            "self_uin": self_uin,
            "self_name": self_name,
            "max_ts_sec": max_ts,
            "messages": messages,
        }

    def export_chat(
        self,
        chat: str,
        *,
        fmt: str = "json",
        out_path: str = "",
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        limit: int = 5000,
    ) -> dict[str, Any]:
        """Export local chat history as qq-chat-exporter-compatible JSON, JSONL, or TXT."""
        cap = max(1, min(50_000, int(limit)))
        fmt_l = (fmt or "json").strip().lower()
        if fmt_l not in {"json", "jsonl", "txt"}:
            raise ValueError(f"Unsupported format: {fmt}")

        # Collect paginated chronological messages
        all_msgs: list[dict[str, Any]] = []
        offset = 0
        meta: dict[str, Any] = {}
        while len(all_msgs) < cap:
            batch_lim = min(300, cap - len(all_msgs))
            res = self.get_messages(
                chat,
                limit=batch_lim,
                offset=offset,
                period=period,
                start_time=start_time,
                end_time=end_time,
            )
            if not meta:
                meta = {"chat_id": res["chat_id"], "name": res["name"], "is_group": res["is_group"]}
            batch = res.get("messages") or []
            if not batch:
                break
            all_msgs.extend(batch)
            if not res.get("has_more"):
                break
            offset += batch_lim

        all_msgs.sort(key=_msg_order_key)
        self_uin = all_msgs[0]["self_uin"] if all_msgs else ""
        self_uid = all_msgs[0]["self_uid"] if all_msgs else ""
        self_name = all_msgs[0]["self_name"] if all_msgs else ""

        chat_info = {
            "type": "group" if meta.get("is_group") else "private",
            "name": meta.get("name") or chat,
            "peerUid": str(meta.get("chat_id") or ""),
            "selfUin": self_uin,
            "selfUid": self_uid,
            "selfName": self_name,
        }

        if fmt_l == "json":
            exported_msgs = []
            for m in all_msgs:
                elements = [{"type": "text", "data": {"text": m["text"]}}] if m.get("text") else []
                if m.get("reply_sender_uin") or m.get("reply_sender_uid") or m.get("reply_sender_name"):
                    elements.insert(
                        0,
                        {
                            "type": "reply",
                            "data": {
                                "senderUin": m.get("reply_sender_uin", ""),
                                "senderUid": m.get("reply_sender_uid", ""),
                                "senderName": m.get("reply_sender_name", ""),
                            },
                        },
                    )
                for at in (m.get("mentions") or []):
                    elements.append(
                        {
                            "type": "at",
                            "data": {
                                "uin": at.get("uin", ""),
                                "uid": at.get("uid", ""),
                                "name": at.get("name", ""),
                            },
                        }
                    )
                exported_msgs.append(
                    {
                        "id": m["msg_id"],
                        "timestamp": int(m["create_time"]) * 1000,
                        "time": m["time"],
                        "sender": {
                            "uin": m["sender_uin"],
                            "uid": m["sender_uid"],
                            "nickname": m["sender_name"],
                        },
                        "content": {
                            "text": m["text"],
                            "mentions": m.get("mentions") or [],
                            "elements": elements,
                        },
                    }
                )
            text_out = json.dumps({"chatInfo": chat_info, "messages": exported_msgs}, ensure_ascii=False, indent=2)
        elif fmt_l == "jsonl":
            text_out = "\n".join(json.dumps(m, ensure_ascii=False) for m in all_msgs) + ("\n" if all_msgs else "")
        else:
            lines = [f"[{m['time']}] {m['sender_name']}: {m['text']}" for m in all_msgs]
            text_out = "\n".join(lines) + ("\n" if lines else "")

        if out_path:
            out_p = Path(out_path).expanduser()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(text_out, encoding="utf-8")

        return {
            "ok": True,
            "format": fmt_l,
            "chat": chat_info,
            "exported_count": len(all_msgs),
            "out_path": str(Path(out_path).expanduser()) if out_path else "",
            "bytes": len(text_out.encode("utf-8")),
            **({"content": text_out} if not out_path else {}),
        }

    @staticmethod
    def _is_ooc_line(text: str) -> bool:
        """Return True iff all non-whitespace text lies inside (...) or （...） (preserving '（擦汗）“台词”（喘气）' as IC)."""
        t = (text or "").strip()
        if not t:
            return True
        if t[0] not in ("(", "（"):
            return False
        depth = 0
        for ch in t:
            if ch in ("(", "（"):
                depth += 1
            elif ch in (")", "）"):
                if depth > 0:
                    depth -= 1
            elif not ch.isspace() and depth == 0:
                return False
        return True

    @staticmethod
    def _is_sender_exempt(
        msg: dict[str, Any],
        clean_sname: str,
        exempt_tokens: list[str],
    ) -> bool:
        """Return True if this message's sender matches `unfiltered_senders` (by 'self'/'gm', UIN, UID, or name)."""
        if not exempt_tokens:
            return False
        suin = str(msg.get("sender_uin") or "").lower()
        suid = str(msg.get("sender_uid") or "").lower()
        full_n = str(msg.get("sender_name") or "").lower()
        clean_l = (clean_sname or "").lower()
        is_self = bool(msg.get("is_self"))
        for tok in exempt_tokens:
            if tok in {"self", "me", "gm", "kp", "主持人", "自己"} and is_self:
                return True
            if tok and (tok == suin or tok == suid or tok == clean_l or tok in clean_l or tok in full_n):
                return True
        return False

    _STAT_TOKEN_RE = re.compile(
        r"(?<![A-Za-z0-9])(HP|MP|SAN|IP|FP|Z|PD|MD|LP|SP|AP|AC|DC|生命|魔力|理智)\s*[:：]?\s*(-?\d+(?:\s*/\s*-?\d+)?)",
        re.IGNORECASE,
    )

    @classmethod
    def _parse_trpg_status_card(cls, card: str) -> tuple[str, dict[str, str]]:
        """Split a dice-bot status group card (e.g. '蕾魅雅 HP56/76 MP101/101') into (base_name, {stat: val})."""
        s = (card or "").strip()
        if not s:
            return "", {}
        matches = list(cls._STAT_TOKEN_RE.finditer(s))
        if not matches:
            return s, {}
        base = s[: matches[0].start()].strip(" \t-_|/·:：[]【】()")
        if not base:
            base = s
        stats: dict[str, str] = {}
        for m in matches:
            k = m.group(1).upper()
            v = re.sub(r"\s+", "", m.group(2))
            stats[k] = v
        return base, stats

    @staticmethod
    def _compute_stat_deltas(old_stats: dict[str, str], new_stats: dict[str, str]) -> list[str]:
        """Compute human-readable stat changes (e.g. 'HP: 56/76 -> 0/76 (-56)') between two status cards."""
        deltas: list[str] = []
        all_keys = list(dict.fromkeys(list(old_stats.keys()) + list(new_stats.keys())))
        for k in all_keys:
            ov = old_stats.get(k)
            nv = new_stats.get(k)
            if ov == nv or ov is None or nv is None:
                continue
            try:
                o_cur = int(ov.split("/", 1)[0])
                n_cur = int(nv.split("/", 1)[0])
                diff = n_cur - o_cur
                sign = f"+{diff}" if diff > 0 else str(diff)
                deltas.append(f"{k}: {ov} -> {nv} ({sign})" if diff != 0 else f"{k}: {ov} -> {nv}")
            except ValueError:
                deltas.append(f"{k}: {ov} -> {nv}")
        return deltas

    def get_trpg_log(
        self,
        chat: str,
        *,
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        limit: int = 2000,
        filter_mode: str = "all",
        unfiltered_senders: str | list[str] | None = None,
        auto_slice_log: bool = False,
        log_format: str = "standard",
        speaker_style: str = "full_card",
        inject_status_events: bool = True,
        out_path: str = "",
        save_dual_logs: bool = False,
    ) -> dict[str, Any]:
        """Fetch a chronological TRPG session transcript (up to 5,000 messages) with real-time status-bar tracking & dual log export."""
        cap = max(1, min(5000, int(limit)))
        mode = (filter_mode or "all").strip().lower()
        if mode not in {"all", "ic_only", "media_only"}:
            raise ValueError("filter_mode must be 'all', 'ic_only', or 'media_only'")
        fmt_l = (log_format or "standard").strip().lower()
        if fmt_l not in {"standard", "sealdice", "compact"}:
            raise ValueError("log_format must be 'standard', 'sealdice', or 'compact'")
        spk_style = (speaker_style or "full_card").strip().lower()
        if spk_style not in {"full_card", "clean_name"}:
            raise ValueError("speaker_style must be 'full_card' or 'clean_name'")

        raw_exempt = (
            [unfiltered_senders]
            if isinstance(unfiltered_senders, str)
            else list(unfiltered_senders or [])
        )
        exempt_tokens = [str(x).strip().lower() for x in raw_exempt if str(x).strip()]

        res = self.get_messages(
            chat,
            limit=min(3000, cap),
            offset=0,
            period=period,
            start_time=start_time,
            end_time=end_time,
        )
        all_msgs: list[dict[str, Any]] = list(res.get("messages") or [])
        offset = len(all_msgs)
        while len(all_msgs) < cap and res.get("has_more"):
            batch_lim = min(3000, cap - len(all_msgs))
            res = self.get_messages(
                chat,
                limit=batch_lim,
                offset=offset,
                period=period,
                start_time=start_time,
                end_time=end_time,
            )
            batch = res.get("messages") or []
            if not batch:
                break
            all_msgs.extend(batch)
            offset += len(batch)

        all_msgs.sort(key=_msg_order_key)

        # Optional auto-slice around SealDice `.log on`/`.log new` .. `.log off`/`.log end`
        sliced_info = None
        if auto_slice_log and all_msgs:
            start_idx = None
            end_idx = None
            log_start_re = re.compile(r"^[.。]\s*log\s+(?:on|new)\b", re.IGNORECASE)
            log_end_re = re.compile(r"^[.。]\s*log\s+(?:off|end|halt)\b", re.IGNORECASE)
            for idx_m in range(len(all_msgs) - 1, -1, -1):
                txt = (all_msgs[idx_m].get("text") or "").strip()
                if end_idx is None and log_end_re.search(txt):
                    end_idx = idx_m
                elif log_start_re.search(txt):
                    start_idx = idx_m
                    break
            if start_idx is not None:
                hi = (end_idx + 1) if (end_idx is not None and end_idx >= start_idx) else len(all_msgs)
                all_msgs = all_msgs[start_idx:hi]
                sliced_info = {
                    "start_time": all_msgs[0]["time"] if all_msgs else "",
                    "end_time": all_msgs[-1]["time"] if all_msgs else "",
                    "count": len(all_msgs),
                }

        # Pass 1: Track real-time per-message group card snapshots (col 40093) across ALL chronological messages
        active_card_by_sender: dict[str, str] = {}
        initial_card_by_sender: dict[str, str] = {}
        char_name_by_sender: dict[str, str] = {}
        status_changes: list[dict[str, Any]] = []
        status_events_by_msgid: dict[str, dict[str, Any]] = {}

        for m in all_msgs:
            s_key = m.get("sender_uin") or m.get("sender_uid") or m.get("sender_name") or "unknown"
            snap = str(m.get("sender_card_snapshot") or "").strip()
            if snap:
                prev_card = active_card_by_sender.get(s_key)
                base_n, new_st = self._parse_trpg_status_card(snap)
                if base_n:
                    char_name_by_sender[s_key] = base_n
                if prev_card is None:
                    active_card_by_sender[s_key] = snap
                    initial_card_by_sender[s_key] = snap
                elif prev_card != snap:
                    prev_base, old_st = self._parse_trpg_status_card(prev_card)
                    # Ignore bare-nickname frames (e.g. 'Aeris' without stats) when sender already has an active stat card
                    if old_st and not new_st and base_n and prev_base and base_n == prev_base:
                        m["sender_name"] = prev_card
                        continue
                    deltas = self._compute_stat_deltas(old_st, new_st)
                    ev = {
                        "time": m["time"],
                        "msg_id": m["msg_id"],
                        "sender_uin": m.get("sender_uin", ""),
                        "character": char_name_by_sender.get(s_key) or base_n or s_key,
                        "old_card": prev_card,
                        "new_card": snap,
                        "deltas": deltas,
                        "message_preview": (m.get("text") or "")[:100],
                    }
                    status_changes.append(ev)
                    status_events_by_msgid[str(m["msg_id"])] = ev
                    active_card_by_sender[s_key] = snap
            else:
                # Carry forward last observed real-time snapshot within session if outgoing row omitted 40093
                if s_key in active_card_by_sender:
                    m["sender_name"] = active_card_by_sender[s_key]

        character_states: list[dict[str, Any]] = []
        for s_key, init_c in initial_card_by_sender.items():
            fin_c = active_card_by_sender.get(s_key, init_c)
            base_n, init_st = self._parse_trpg_status_card(init_c)
            _, fin_st = self._parse_trpg_status_card(fin_c)
            if init_st or fin_st or init_c != fin_c:
                character_states.append(
                    {
                        "character": char_name_by_sender.get(s_key) or base_n or s_key,
                        "sender_uin": s_key,
                        "initial_card": init_c,
                        "final_card": fin_c,
                        "net_deltas": self._compute_stat_deltas(init_st, fin_st),
                    }
                )

        # Pass 2: Build formatted transcripts (supports simultaneous full + clean dual-log generation)
        def _render_mode(target_mode: str) -> tuple[list[dict[str, Any]], list[str]]:
            kept: list[dict[str, Any]] = []
            emitted_ev: set[str] = set()
            lines_out: list[str] = []
            for m in all_msgs:
                mid_s = str(m["msg_id"])
                ev = status_events_by_msgid.get(mid_s)
                txt = m.get("text") or ""
                imgs = m.get("images") or []
                fls = m.get("files") or []
                full_sname = m.get("sender_name") or m.get("sender_uin") or "未知"
                base_sname, _ = self._parse_trpg_status_card(full_sname)
                clean_sname = base_sname or full_sname

                if inject_status_events and ev is not None and mid_s not in emitted_ev and fmt_l != "sealdice":
                    emitted_ev.add(mid_s)
                    delta_str = ", ".join(ev["deltas"]) if ev["deltas"] else f"名片变更为 '{ev['new_card']}'"
                    lines_out.append(f"[{ev['time']}] 【状态变更】{ev['character']}: {delta_str}")

                is_exempt = self._is_sender_exempt(m, clean_sname, exempt_tokens)
                if target_mode == "ic_only" and not is_exempt and not imgs and not fls and self._is_ooc_line(txt):
                    continue
                if target_mode == "media_only" and not imgs and not fls:
                    continue

                kept.append(m)
                disp_speaker = clean_sname if spk_style == "clean_name" else full_sname
                q_info = m.get("quoted")
                q_prefix = f"[回复 {q_info.get('sender','')}: {str(q_info.get('text',''))[:40]}] " if isinstance(q_info, dict) else ""
                body_line = f"{q_prefix}{txt}"

                if fmt_l == "sealdice":
                    dt_slash = m["time"].replace("-", "/")
                    uin_tag = f"({m['sender_uin']})" if m.get("sender_uin") else ""
                    lines_out.append(f"{disp_speaker}{uin_tag} {dt_slash}\n{body_line}\n")
                elif fmt_l == "compact":
                    hms = m["time"].split(" ", 1)[-1]
                    lines_out.append(f"{hms} <{disp_speaker}>: {body_line}")
                else:
                    lines_out.append(f"[{m['time']}] <{disp_speaker}>: {body_line}")
            return kept, lines_out

        filtered, transcript_lines = _render_mode(mode)

        speaker_counts: dict[str, int] = {}
        unique_images: dict[str, dict[str, Any]] = {}
        dice_roll_count = 0
        dice_re = re.compile(r"(?:^[.。]r|掷出了|检定|大成功|大失败)", re.IGNORECASE)

        for m in filtered:
            mid_s = str(m["msg_id"])
            txt = m.get("text") or ""
            imgs = m.get("images") or []
            full_sname = m.get("sender_name") or m.get("sender_uin") or "未知"
            base_sname, _ = self._parse_trpg_status_card(full_sname)
            clean_sname = base_sname or full_sname
            speaker_counts[clean_sname] = speaker_counts.get(clean_sname, 0) + 1
            if dice_re.search(txt):
                dice_roll_count += 1

            for im in imgs:
                key = im.get("md5") or im.get("local_path") or im.get("file_name") or f"msg_{mid_s}"
                ent = unique_images.get(key)
                if ent is None:
                    w = int(im.get("width") or 0)
                    h = int(im.get("height") or 0)
                    fsize = int(im.get("file_size") or 0)
                    likely_kind = (
                        "screenshot_or_art"
                        if (w >= 450 or h >= 450 or fsize >= 120_000)
                        else "sticker_or_icon"
                    )
                    unique_images[key] = {
                        "md5": im.get("md5", ""),
                        "local_path": im.get("local_path", ""),
                        "variant": im.get("variant", "not_cached"),
                        "width": w,
                        "height": h,
                        "file_size": fsize,
                        "likely_kind": likely_kind,
                        "count": 1,
                        "first_time": m["time"],
                        "first_sender": clean_sname,
                        "context_text": txt[:160],
                    }
                else:
                    ent["count"] += 1

        img_list = sorted(
            unique_images.values(),
            key=lambda x: (x["likely_kind"] == "screenshot_or_art", bool(x["local_path"]), x["file_size"]),
            reverse=True,
        )

        transcript_text = "\n".join(transcript_lines)
        saved_path = ""
        saved_full_path = ""
        saved_clean_path = ""
        clean_lines_count: int | None = None
        full_lines_count: int | None = None

        if out_path and out_path.strip():
            out_p = Path(out_path).expanduser()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            if save_dual_logs:
                ext = out_p.suffix or ".txt"
                stem = out_p.stem if out_p.suffix else out_p.name
                full_p = out_p.parent / f"{stem}_有括号有图{ext}"
                clean_p = out_p.parent / f"{stem}_无括号有图{ext}"
                full_kept, full_lines = _render_mode("all")
                clean_kept, clean_lines = _render_mode("ic_only")
                full_body = "\n".join(full_lines)
                clean_body = "\n".join(clean_lines)
                full_p.write_text(full_body + ("\n" if full_body and not full_body.endswith("\n") else ""), encoding="utf-8")
                clean_p.write_text(clean_body + ("\n" if clean_body and not clean_body.endswith("\n") else ""), encoding="utf-8")
                saved_full_path = str(full_p.resolve())
                saved_clean_path = str(clean_p.resolve())
                full_lines_count = len(full_kept)
                clean_lines_count = len(clean_kept)
            else:
                out_p.write_text(transcript_text + ("\n" if transcript_text and not transcript_text.endswith("\n") else ""), encoding="utf-8")
                saved_path = str(out_p.resolve())

        return {
            "ok": True,
            "chat_id": res.get("chat_id", ""),
            "chat_name": res.get("name", chat),
            "is_group": res.get("is_group", True),
            "filter_mode": mode,
            "unfiltered_senders": exempt_tokens,
            "log_format": fmt_l,
            "speaker_style": spk_style,
            "auto_sliced": sliced_info,
            "total_fetched": len(all_msgs),
            "returned_lines": len(filtered),
            "dice_related_lines": dice_roll_count,
            "speakers": dict(sorted(speaker_counts.items(), key=lambda kv: kv[1], reverse=True)),
            "character_states": character_states,
            "status_change_count": len(status_changes),
            "status_changes": status_changes,
            "unique_image_count": len(img_list),
            "cached_local_image_count": sum(1 for x in img_list if x["local_path"]),
            "unique_images": img_list,
            **({"out_path": saved_path} if saved_path else {}),
            **(
                {
                    "out_full_path": saved_full_path,
                    "out_clean_path": saved_clean_path,
                    "full_lines_count": full_lines_count,
                    "clean_lines_count": clean_lines_count,
                }
                if saved_full_path
                else {}
            ),
            "transcript": transcript_text,
        }

    def digest_all_groups(
        self,
        *,
        chats: str | list[str] | None = None,
        period: str = "24h",
        start_time: str = "",
        end_time: str = "",
        max_groups: int = 20,
        per_group_messages: int = 100,
    ) -> dict[str, Any]:
        """Generate a cross-group message + image digest across specified groups or all active QQ groups."""
        g_cap = max(1, min(60, int(max_groups)))
        m_cap = max(10, min(500, int(per_group_messages)))

        if chats:
            target_list = [chats] if isinstance(chats, str) else [str(c) for c in chats if str(c).strip()]
        else:
            sess = self.list_sessions(limit=g_cap, groups_only=True)
            target_list = [str(s["chat_id"]) for s in (sess.get("sessions") or []) if s.get("chat_id")]

        groups_out: list[dict[str, Any]] = []
        for ch in target_list[:g_cap]:
            try:
                res = self.get_messages(
                    ch,
                    limit=m_cap,
                    offset=0,
                    period=period,
                    start_time=start_time,
                    end_time=end_time,
                )
            except Exception:
                continue
            msgs = res.get("messages") or []
            if not msgs:
                continue
            speakers: dict[str, int] = {}
            imgs: dict[str, dict[str, Any]] = {}
            lines: list[str] = []
            for m in msgs:
                sn = m.get("sender_name") or m.get("sender_uin") or "未知"
                speakers[sn] = speakers.get(sn, 0) + 1
                lines.append(f"[{m['time']}] <{sn}>: {m['text']}")
                for im in m.get("images") or []:
                    k = im.get("md5") or im.get("local_path") or f"m_{m['msg_id']}"
                    if k not in imgs:
                        imgs[k] = {
                            "md5": im.get("md5", ""),
                            "local_path": im.get("local_path", ""),
                            "variant": im.get("variant", ""),
                            "width": im.get("width", 0),
                            "height": im.get("height", 0),
                            "sender": sn,
                            "time": m["time"],
                        }
            groups_out.append(
                {
                    "chat_id": res.get("chat_id", ch),
                    "chat_name": res.get("name", ch),
                    "message_count": len(msgs),
                    "has_more_in_window": bool(res.get("has_more")),
                    "active_speakers": dict(sorted(speakers.items(), key=lambda kv: kv[1], reverse=True)[:15]),
                    "unique_images": list(imgs.values())[:20],
                    "transcript": "\n".join(lines),
                }
            )

        return {
            "ok": True,
            "period": period,
            "active_group_count": len(groups_out),
            "groups": groups_out,
        }

