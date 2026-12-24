"""Advanced query, keyword search, context window, and sender-index helpers for QQReadonlyStore."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable

try:
    from .crypto_vfs import DEFAULT_VFS_NAME, register_qqnt_vfs
    from .proto_40800 import decode_40800
    from .qq_message_parser import (
        _LIGHT_MSG_COLS,
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        parse_period_or_range,
        parse_time_ranges,
    )
    from .sender_index import SenderIndex
except ImportError:
    from crypto_vfs import DEFAULT_VFS_NAME, register_qqnt_vfs  # noqa: E402
    from proto_40800 import decode_40800  # noqa: E402
    from qq_message_parser import (  # noqa: E402
        _LIGHT_MSG_COLS,
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        parse_period_or_range,
        parse_time_ranges,
    )
    from sender_index import SenderIndex  # noqa: E402


class QQQueryMixin:
    """Mixin providing get_context, search_messages, build_sender_index, and query_messages."""

    def get_context(self, chat: str, msg_id: str, before: int = 10, after: int = 10) -> dict[str, Any]:
        b_lim = max(0, min(50, int(before)))
        a_lim = max(0, min(50, int(after)))
        mid_i = int(msg_id) if str(msg_id).isdigit() else None

        vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            self_uin, self_uid, self_name = self._infer_self_identity(by_uin)
            ctype, ckey, cname = self._resolve_chat_target(chat, by_uid, by_uin, group_map, mconn=mconn)
            gcards = self._load_group_cards(gconn, group_code=ckey) if ctype == "group" else None

            if mid_i is None:
                raise ValueError(f"Message msg_id={msg_id} must be a numeric id")

            tbl = "group_msg_table" if ctype == "group" else "c2c_msg_table"
            anchor_meta = mconn.execute(
                f'SELECT "40003", "40050", "40027", {_MSG_COLS} FROM [{tbl}] WHERE "40001"=?',
                (mid_i,),
            ).fetchone()
            if not anchor_meta:
                raise ValueError(f"Message msg_id={msg_id} not found in {cname}")

            anchor_seq = int(anchor_meta[0] or 0)
            anchor_ts = int(anchor_meta[1] or 0)
            anchor_cat = anchor_meta[2]
            anchor_row = anchor_meta[3:]

            before_rows: list[tuple[Any, ...]] = []
            after_rows: list[tuple[Any, ...]] = []
            if ctype == "group":
                key_param = _int_or_str(ckey)
                if b_lim > 0:
                    before_rows = mconn.execute(
                        f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? AND "40003" < ? '
                        f'ORDER BY "40003" DESC LIMIT ?',
                        (key_param, anchor_seq, b_lim + 15),
                    ).fetchall()
                if a_lim > 0:
                    after_rows = mconn.execute(
                        f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? AND "40003" > ? '
                        f'ORDER BY "40003" ASC LIMIT ?',
                        (key_param, anchor_seq, a_lim + 15),
                    ).fetchall()
            else:
                uid_to_sid, uin_to_sid, _ = self._load_c2c_session_map(mconn)
                target_rec = by_uid.get(ckey)
                t_uin = target_rec["uin"] if target_rec else ""
                sid = uid_to_sid.get(ckey) or (uin_to_sid.get(t_uin) if t_uin else None) or (
                    int(anchor_cat) if anchor_cat is not None else None
                )
                if sid is not None:
                    if b_lim > 0:
                        cand_b = mconn.execute(
                            f'SELECT {_MSG_COLS} FROM c2c_msg_table WHERE "40027"=? AND "40050" <= ? '
                            f'ORDER BY "40050" DESC LIMIT ?',
                            (sid, anchor_ts, b_lim + 25),
                        ).fetchall()
                        before_rows = [
                            r
                            for r in cand_b
                            if int(r[8] or 0) < anchor_ts or (int(r[8] or 0) == anchor_ts and int(r[0]) < mid_i)
                        ]
                    if a_lim > 0:
                        cand_a = mconn.execute(
                            f'SELECT {_MSG_COLS} FROM c2c_msg_table WHERE "40027"=? AND "40050" >= ? '
                            f'ORDER BY "40050" ASC LIMIT ?',
                            (sid, anchor_ts, a_lim + 25),
                        ).fetchall()
                        after_rows = [
                            r
                            for r in cand_a
                            if int(r[8] or 0) > anchor_ts or (int(r[8] or 0) == anchor_ts and int(r[0]) > mid_i)
                        ]
                else:
                    # Fallback for synthetic DBs without nt_uid_mapping_table
                    self._close_dbs(vfs, mconn, pconn, gconn)
                    res = self.get_messages(chat, limit=300, offset=0)
                    msgs = res.get("messages") or []
                    idx = next((i for i, m in enumerate(msgs) if str(m.get("msg_id")) == str(msg_id)), None)
                    if idx is None:
                        raise ValueError(f"Message msg_id={msg_id} not found in recent window of {res.get('name')}")
                    lo = max(0, idx - b_lim)
                    hi = min(len(msgs), idx + a_lim + 1)
                    return {
                        "chat_id": res["chat_id"],
                        "name": res["name"],
                        "anchor_msg_id": str(msg_id),
                        "messages": msgs[lo:hi],
                    }

            def _hydrate(raw_rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
                out_list: list[dict[str, Any]] = []
                for rr in raw_rows:
                    item = self._row_to_message(
                        rr,
                        chat_type=ctype,
                        by_uid=by_uid,
                        by_uin=by_uin,
                        group_map=group_map,
                        group_cards=gcards,
                        self_uin=self_uin,
                        self_uid=self_uid,
                        self_name=self_name,
                    )
                    if item:
                        out_list.append(item)
                return out_list

            before_items = _hydrate(before_rows)[:b_lim]
            before_items.reverse()
            anchor_items = _hydrate([anchor_row])
            after_items = _hydrate(after_rows)[:a_lim]
            combined = before_items + anchor_items + after_items
            combined.sort(key=lambda m: (int(m["create_time"]), int(m["msg_id"]) if m["msg_id"].isdigit() else m["msg_id"]))
            return {
                "chat_id": (by_uid.get(ckey, {}).get("uin") or ckey) if ctype == "private" else ckey,
                "name": cname,
                "anchor_msg_id": str(msg_id),
                "messages": combined,
            }
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

    def search_messages(
        self,
        *,
        query: str = "",
        uin: str = "",
        chat: str = "",
        limit: int = 30,
        group_scan_limit: int = 300,
    ) -> dict[str, Any]:
        """Indexed lookup by person/UIN/chat plus bounded recent tail keyword scan."""
        try:
            vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        except Exception as exc:
            return {"ok": False, "reason": f"open_failed:{type(exc).__name__}:{exc}", "matches": []}

        cap = max(1, min(200, int(limit)))
        q = (query or "").strip()
        ql = q.lower()
        target_uin = (uin or (q if q.isdigit() and len(q) >= 5 else "")).strip()

        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            self_uin, self_uid, self_name = self._infer_self_identity(by_uin)

            matched_profile: dict[str, str] | None = None
            if target_uin and target_uin in by_uin:
                matched_profile = by_uin[target_uin]
            elif q:
                for rec in by_uin.values():
                    if ql in rec["remark"].lower() or ql in rec["nick"].lower():
                        matched_profile = rec
                        if not target_uin:
                            target_uin = rec["uin"]
                        break

            target_uid = matched_profile["uid"] if matched_profile else ""
            group_cards = self._load_group_cards(gconn, uin=target_uin) if target_uin else {}

            hits: list[dict[str, Any]] = []
            seen_ids: set[str] = set()

            def _collect(row: tuple[Any, ...], ctype: str, require_text_match: bool) -> None:
                item = self._row_to_message(
                    row,
                    chat_type=ctype,
                    by_uid=by_uid,
                    by_uin=by_uin,
                    group_map=group_map,
                    group_cards=None,
                    self_uin=self_uin,
                    self_uid=self_uid,
                    self_name=self_name,
                )
                if not item:
                    return
                if ctype == "group" and target_uin and item["sender_uin"] == target_uin:
                    card = group_cards.get(item["chat_id"])
                    if card:
                        item["sender_card"] = card
                if require_text_match and q:
                    hay = " ".join(
                        [item["text"], item["chat_name"], item["sender_name"], item["sender_uin"], item["chat_id"]]
                    ).lower()
                    if ql not in hay:
                        return
                dedup = f"{ctype}:{item['msg_id']}"
                if dedup in seen_ids:
                    return
                seen_ids.add(dedup)
                hits.append(item)

            if chat:
                ctype, ckey, _cname = self._resolve_chat_target(chat, by_uid, by_uin, group_map)
                if ctype == "group":
                    for r in mconn.execute(
                        f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                        (ckey, max(500, cap * 10)),
                    ).fetchall():
                        _collect(r, "group", require_text_match=bool(q))
                else:
                    for r in mconn.execute(
                        f'SELECT {_MSG_COLS} FROM c2c_msg_table ORDER BY "40001" DESC LIMIT 4000'
                    ).fetchall():
                        if _b2s(r[4]) == ckey:
                            _collect(r, "private", require_text_match=bool(q))
            else:
                if target_uid or target_uin:
                    for r in mconn.execute(
                        f'SELECT {_MSG_COLS} FROM c2c_msg_table ORDER BY "40001" DESC LIMIT 4000'
                    ).fetchall():
                        if (target_uid and (_b2s(r[4]) == target_uid or _b2s(r[3]) == target_uid)) or (
                            target_uin and (_b2s(r[6]) == target_uin or _b2s(r[7]) == target_uin)
                        ):
                            _collect(r, "private", require_text_match=False)

                if target_uin and group_cards:
                    recent_groups: list[tuple[int, str]] = []
                    for gcode in group_cards:
                        top_r = mconn.execute(
                            'SELECT "40050" FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT 1',
                            (gcode,),
                        ).fetchone()
                        if top_r and top_r[0]:
                            recent_groups.append((int(top_r[0]), gcode))
                    recent_groups.sort(reverse=True)
                    for _ts, gcode in recent_groups[:15]:
                        for r in mconn.execute(
                            f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                            (gcode, group_scan_limit),
                        ).fetchall():
                            suin_r = _b2s(r[7])
                            suid_r = _b2s(r[3])
                            if (suin_r == target_uin) or (target_uid and suid_r == target_uid):
                                _collect(r, "group", require_text_match=False)
                            else:
                                dec = decode_40800(r[11])
                                rep = dec.get("reply") or {}
                                mentioned = any(
                                    (m.get("uin") == target_uin) or (target_uid and m.get("uid") == target_uid)
                                    for m in (dec.get("mentions") or [])
                                )
                                replied = (rep.get("uin") == target_uin) or (target_uid and rep.get("uid") == target_uid)
                                if mentioned or replied:
                                    _collect(r, "group", require_text_match=False)

                if q and not q.isdigit():
                    for gcode, gname in group_map.items():
                        if ql in gname.lower():
                            for r in mconn.execute(
                                f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                                (gcode, cap),
                            ).fetchall():
                                _collect(r, "group", require_text_match=False)

                if q and (not target_uin or len(hits) < cap):
                    for tbl, ctype in (("c2c_msg_table", "private"), ("group_msg_table", "group")):
                        for r in mconn.execute(f'SELECT {_MSG_COLS} FROM [{tbl}] ORDER BY "40001" DESC LIMIT 1500').fetchall():
                            _collect(r, ctype, require_text_match=True)

            hits.sort(key=_msg_order_key, reverse=True)
            return {
                "ok": True,
                "profile": matched_profile,
                "group_cards": {group_map.get(gc, gc): card for gc, card in group_cards.items() if card},
                "group_count": len(group_cards),
                "count": min(cap, len(hits)),
                "matches": hits[:cap],
            }
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

    def build_sender_index(
        self,
        *,
        rebuild: bool = False,
        progress_cb: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Build or incrementally update the local metadata-only sidecar sender index."""
        import apsw

        vfs, mconn, pconn, gconn, keys = self._open_dbs()
        self._reset_cached_handles(close_all=False)
        holder: list[Any] = [vfs, mconn]
        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            _uid_to_sid, _uin_to_sid, sid_to_peer = self._load_c2c_session_map(mconn)
            group_codes = self._list_all_group_codes(mconn, gconn, include_left=True)
            self._close_dbs_real(None, pconn, gconn)
            pconn = None
            gconn = None

            msg_key_hex = keys["nt_msg.db"]["enc_key"]
            msg_norm = os.path.normcase(os.path.abspath(str(self.db_dir / "nt_msg.db")))
            msg_uri = (self.db_dir / "nt_msg.db").resolve().as_uri() + "?immutable=1"
            flags = apsw.SQLITE_OPEN_READONLY | apsw.SQLITE_OPEN_URI

            def _reopen_mconn() -> Any:
                self._close_dbs_real(holder[0], holder[1])
                self._vfs_seq += 1
                v_name = f"{DEFAULT_VFS_NAME}_{os.getpid()}_{self._vfs_seq}"
                new_vfs = register_qqnt_vfs({msg_norm: bytes.fromhex(msg_key_hex)}, vfs_name=v_name)
                new_mconn = apsw.Connection(msg_uri, flags=flags, vfs=v_name)
                holder[0] = new_vfs
                holder[1] = new_mconn
                return new_mconn

            return self._sender_index().build_or_update(
                mconn,
                by_uid=by_uid,
                by_uin=by_uin,
                c2c_id_to_peer=sid_to_peer,
                group_codes=group_codes,
                rebuild=rebuild,
                progress_cb=progress_cb,
                reopen_mconn=_reopen_mconn,
            )
        finally:
            self._close_dbs_real(holder[0], holder[1], pconn, gconn)

    def _resolve_chat_list(
        self,
        chats: str | list[str] | None,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        group_map: dict[str, str],
        mconn: Any,
    ) -> tuple[list[str], list[tuple[str, str]], set[str]]:
        if chats is None:
            return [], [], set()
        raw_items = [chats] if isinstance(chats, str) else list(chats)
        tokens = [str(x).strip() for x in raw_items if str(x).strip()]
        if not tokens:
            return [], [], set()

        group_keys: list[str] = []
        seen_groups: set[str] = set()
        private_uid_uin: list[tuple[str, str]] = []
        seen_private: set[str] = set()
        private_chat_ids: set[str] = set()

        def _add_group(gcode: str) -> None:
            if gcode and gcode not in seen_groups:
                seen_groups.add(gcode)
                group_keys.append(gcode)

        def _add_private(uid: str, uin: str) -> None:
            key = uid or uin
            if key and key not in seen_private:
                seen_private.add(key)
                private_uid_uin.append((uid, uin))
                if uin:
                    private_chat_ids.add(uin)
                elif uid:
                    private_chat_ids.add(uid)

        for tok in tokens:
            matched = False
            if tok in group_map:
                _add_group(tok)
                matched = True
            if tok in by_uin:
                rec = by_uin[tok]
                _add_private(rec["uid"], rec["uin"])
                matched = True
            if tok in by_uid:
                rec = by_uid[tok]
                _add_private(rec["uid"], rec["uin"])
                matched = True

            if not matched:
                tl = tok.lower()
                for gcode, gname in group_map.items():
                    if gname.lower() == tl:
                        _add_group(gcode)
                        matched = True
                for rec in by_uin.values():
                    if tl in (rec["remark"].lower(), rec["nick"].lower(), rec["name"].lower()):
                        _add_private(rec["uid"], rec["uin"])
                        matched = True

            if not matched and tok.isdigit():
                hit = mconn.execute(
                    'SELECT 1 FROM group_msg_table WHERE "40027"=? LIMIT 1',
                    (_int_or_str(tok),),
                ).fetchone()
                if hit:
                    _add_group(tok)
                    matched = True

            if not matched:
                tl = tok.lower()
                for gcode, gname in group_map.items():
                    if tl in gname.lower():
                        _add_group(gcode)
                        matched = True
                for rec in by_uin.values():
                    if tl in rec["remark"].lower() or tl in rec["nick"].lower():
                        _add_private(rec["uid"], rec["uin"])
                        matched = True

            if not matched:
                raise ValueError(f"Chat not found: {tok}. Call qq_list_sessions or qq_resolve_chat first.")

        return group_keys, private_uid_uin, private_chat_ids

    @staticmethod
    def _resolve_sender_filter(
        senders: str | list[str] | None,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        gconn: Any,
        scoped_groups: list[str],
    ) -> tuple[list[str], set[str], set[str], list[str], set[str]]:
        if senders is None:
            return [], set(), set(), [], set()
        raw_items = [senders] if isinstance(senders, str) else list(senders)
        tokens = [str(x).strip() for x in raw_items if str(x).strip()]
        if not tokens:
            return [], set(), set(), [], set()

        uins: set[str] = set()
        uids: set[str] = set()
        name_tokens: list[str] = []

        for tok in tokens:
            if tok.isdigit() and len(tok) >= 5:
                uins.add(tok)
                if tok in by_uin and by_uin[tok].get("uid"):
                    uids.add(by_uin[tok]["uid"])
            elif tok.startswith("u_"):
                uids.add(tok)
                if tok in by_uid and by_uid[tok].get("uin"):
                    uins.add(by_uid[tok]["uin"])
            else:
                tl = tok.lower()
                name_tokens.append(tl)
                for rec in by_uin.values():
                    if (
                        tl in rec["remark"].lower()
                        or tl in rec["nick"].lower()
                        or tl in rec["name"].lower()
                    ):
                        if rec["uin"]:
                            uins.add(rec["uin"])
                        if rec["uid"]:
                            uids.add(rec["uid"])
                for rec in by_uid.values():
                    if not rec["uin"] and tl in rec["name"].lower() and rec["uid"]:
                        uids.add(rec["uid"])

        member_groups: set[str] = set()
        if gconn is not None:
            try:
                if name_tokens:
                    if scoped_groups:
                        placeholders = ",".join("?" for _ in scoped_groups)
                        params: list[Any] = [_int_or_str(gc) for gc in scoped_groups]
                        rows = gconn.execute(
                            f'SELECT "60001", "1002", "1000", CAST("20002" AS BLOB), CAST("64003" AS BLOB) '
                            f'FROM group_member3_fts WHERE "60001" IN ({placeholders})',
                            params,
                        ).fetchall()
                    else:
                        rows = gconn.execute(
                            'SELECT "60001", "1002", "1000", CAST("20002" AS BLOB), CAST("64003" AS BLOB) '
                            "FROM group_member3_fts"
                        ).fetchall()
                    for gcode, muin, muid, mnick, mcard in rows:
                        suin = _b2s(muin)
                        suid = _b2s(muid)
                        nick_l = _b2s(mnick).lower()
                        card_l = _b2s(mcard).lower()
                        matched_tok = any(tl in card_l or tl in nick_l for tl in name_tokens)
                        matched_id = (suin and suin in uins) or (suid and suid in uids)
                        if matched_tok or matched_id:
                            if suin:
                                uins.add(suin)
                            if suid:
                                uids.add(suid)
                            gc = _b2s(gcode)
                            if gc:
                                member_groups.add(gc)
                else:
                    for suin in list(uins):
                        for (gc,) in gconn.execute(
                            'SELECT "60001" FROM group_member3_fts WHERE "1002"=? OR "1002"=?',
                            (_int_or_str(suin), suin),
                        ).fetchall():
                            if _b2s(gc):
                                member_groups.add(_b2s(gc))
                    for suid in list(uids):
                        for (gc,) in gconn.execute(
                            'SELECT "60001" FROM group_member3_fts WHERE "1000"=?',
                            (suid,),
                        ).fetchall():
                            if _b2s(gc):
                                member_groups.add(_b2s(gc))
            except Exception:
                pass

        # Cross-expand any resolved IDs via profile maps
        for suin in list(uins):
            if suin in by_uin and by_uin[suin].get("uid"):
                uids.add(by_uin[suin]["uid"])
        for suid in list(uids):
            if suid in by_uid and by_uid[suid].get("uin"):
                uins.add(by_uid[suid]["uin"])

        return tokens, uins, uids, name_tokens, member_groups

    def _hydrate_msg_ids(
        self,
        mconn: Any,
        gconn: Any,
        candidates: list[tuple[str, int]],
        *,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        group_map: dict[str, str],
        self_uin: str,
        self_uid: str,
        self_name: str,
    ) -> list[dict[str, Any]]:
        grp_ids = [mid for ct, mid in candidates if ct == "group"]
        c2c_ids = [mid for ct, mid in candidates if ct == "private"]

        raw_rows: list[tuple[str, tuple[Any, ...]]] = []
        chunk_sz = 400
        for i in range(0, len(grp_ids), chunk_sz):
            chunk = grp_ids[i : i + chunk_sz]
            ph = ",".join("?" for _ in chunk)
            for row in mconn.execute(f'SELECT {_MSG_COLS} FROM group_msg_table WHERE "40001" IN ({ph})', chunk).fetchall():
                raw_rows.append(("group", row))
        for i in range(0, len(c2c_ids), chunk_sz):
            chunk = c2c_ids[i : i + chunk_sz]
            ph = ",".join("?" for _ in chunk)
            for row in mconn.execute(f'SELECT {_MSG_COLS} FROM c2c_msg_table WHERE "40001" IN ({ph})', chunk).fetchall():
                raw_rows.append(("private", row))

        group_cards_cache: dict[str, dict[str, str]] = {}
        items: list[dict[str, Any]] = []
        for ctype, row in raw_rows:
            gcards = None
            if ctype == "group":
                gcode = _b2s(row[5]) or _b2s(row[4]) or _b2s(row[6])
                if gcode not in group_cards_cache:
                    group_cards_cache[gcode] = self._load_group_cards(gconn, group_code=gcode)
                gcards = group_cards_cache[gcode]
            item = self._row_to_message(
                row,
                chat_type=ctype,
                by_uid=by_uid,
                by_uin=by_uin,
                group_map=group_map,
                group_cards=gcards,
                self_uin=self_uin,
                self_uid=self_uid,
                self_name=self_name,
            )
            if item:
                items.append(item)
        return items

    @staticmethod
    def _item_matches_query(item: dict[str, Any], ql: str) -> bool:
        if not ql:
            return True
        hay = " ".join(
            [
                str(item.get("text") or ""),
                str(item.get("chat_name") or ""),
                str(item.get("sender_name") or ""),
                str(item.get("sender_uin") or ""),
                str(item.get("chat_id") or ""),
            ]
        ).lower()
        return ql in hay

    def query_messages(
        self,
        *,
        chats: str | list[str] | None = None,
        senders: str | list[str] | None = None,
        time_ranges: str | list[str | dict[str, Any]] | None = None,
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        query: str = "",
        chat_scope: str = "all",
        include_mentions_replies: bool = False,
        include_left_groups: bool = False,
        limit: int = 50,
        offset: int = 0,
        order: str = "desc",
        scan_budget: int = 50_000,
    ) -> dict[str, Any]:
        """Query messages across any combination of chats, senders (including former members), and time ranges."""
        scope_l = (chat_scope or "all").strip().lower()
        if scope_l not in {"all", "group", "private"}:
            raise ValueError(f"Invalid chat_scope: {chat_scope}. Expected all, group, or private.")
        order_l = (order or "desc").strip().lower()
        if order_l not in {"asc", "desc"}:
            raise ValueError(f"Invalid order: {order}. Expected asc or desc.")

        cap = max(1, min(3000, int(limit)))
        off = max(0, int(offset))
        budget = max(500, min(500_000, int(scan_budget)))
        ql = (query or "").strip().lower()
        ranges = parse_time_ranges(time_ranges, period=period, start_time=start_time, end_time=end_time)

        vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            self_uin, self_uid, self_name = self._infer_self_identity(by_uin)
            uid_to_sid, uin_to_sid, sid_to_peer = self._load_c2c_session_map(mconn)

            group_keys, private_uid_uin, private_chat_ids = self._resolve_chat_list(
                chats, by_uid, by_uin, group_map, mconn
            )
            chats_given = chats is not None and bool(
                [chats] if isinstance(chats, str) and chats.strip() else (list(chats) if not isinstance(chats, str) else [])
            )
            sender_tokens, uins, uids, name_tokens, member_groups = self._resolve_sender_filter(
                senders, by_uid, by_uin, gconn, group_keys
            )

            idx = self._sender_index()
            idx_ready = idx.is_ready()

            # Path 1: Sidecar metadata index (millisecond person/time/chat combinations)
            if idx_ready and not include_mentions_replies:
                idx.catch_up_recent(
                    mconn,
                    by_uid=by_uid,
                    by_uin=by_uin,
                    uid_to_c2c_id=uid_to_sid,
                    c2c_id_to_peer=sid_to_peer,
                )
                if sender_tokens and name_tokens:
                    al_uins, al_uids = idx.resolve_aliases(
                        name_tokens,
                        chat_ids=set(group_keys) if group_keys else None,
                    )
                    uins.update(al_uins)
                    uids.update(al_uids)

                if sender_tokens and not uins and not uids:
                    return {
                        "ok": True,
                        "strategy": "sidecar_index",
                        "index_available": True,
                        "truncated": False,
                        "scanned_rows": 0,
                        "returned": 0,
                        "offset": off,
                        "has_more": False,
                        "next_offset": None,
                        "hint": "",
                        "messages": [],
                    }

                grp_filter = set(group_keys) if chats_given else None
                prv_filter = set(private_chat_ids) if chats_given else None
                suin_filter = uins if sender_tokens else None
                suid_filter = uids if sender_tokens else None

                if not ql:
                    cands, has_more = idx.query_candidates(
                        chat_scope=scope_l,
                        group_ids=grp_filter,
                        private_ids=prv_filter,
                        sender_uins=suin_filter,
                        sender_uids=suid_filter,
                        time_ranges=ranges,
                        limit=cap,
                        offset=off,
                        order=order_l,
                    )
                    items = self._hydrate_msg_ids(
                        mconn,
                        gconn,
                        cands,
                        by_uid=by_uid,
                        by_uin=by_uin,
                        group_map=group_map,
                        self_uin=self_uin,
                        self_uid=self_uid,
                        self_name=self_name,
                    )
                    items.sort(
                        key=lambda m: (int(m["create_time"]), int(m["msg_id"]) if m["msg_id"].isdigit() else m["msg_id"]),
                        reverse=(order_l == "desc"),
                    )
                    return {
                        "ok": True,
                        "strategy": "sidecar_index",
                        "index_available": True,
                        "truncated": False,
                        "scanned_rows": len(cands),
                        "returned": len(items),
                        "offset": off,
                        "has_more": has_more,
                        "next_offset": (off + cap) if has_more else None,
                        "hint": "",
                        "messages": items,
                    }

                # Sidecar candidates + hydrated text keyword filter
                matched: list[dict[str, Any]] = []
                cand_off = 0
                hydrated_total = 0
                truncated = False
                max_hydrate = 2000
                while hydrated_total < max_hydrate:
                    cands, more_cands = idx.query_candidates(
                        chat_scope=scope_l,
                        group_ids=grp_filter,
                        private_ids=prv_filter,
                        sender_uins=suin_filter,
                        sender_uids=suid_filter,
                        time_ranges=ranges,
                        limit=200,
                        offset=cand_off,
                        order=order_l,
                    )
                    if not cands:
                        break
                    hydrated_total += len(cands)
                    cand_off += len(cands)
                    chunk_items = self._hydrate_msg_ids(
                        mconn,
                        gconn,
                        cands,
                        by_uid=by_uid,
                        by_uin=by_uin,
                        group_map=group_map,
                        self_uin=self_uin,
                        self_uid=self_uid,
                        self_name=self_name,
                    )
                    chunk_items.sort(
                        key=lambda m: (int(m["create_time"]), int(m["msg_id"]) if m["msg_id"].isdigit() else m["msg_id"]),
                        reverse=(order_l == "desc"),
                    )
                    for it in chunk_items:
                        if self._item_matches_query(it, ql):
                            matched.append(it)
                    if len(matched) > off + cap:
                        break
                    if not more_cands:
                        break
                else:
                    truncated = True

                has_more = len(matched) > off + cap
                page = matched[off : off + cap]
                return {
                    "ok": True,
                    "strategy": "sidecar_index",
                    "index_available": True,
                    "truncated": truncated,
                    "scanned_rows": hydrated_total,
                    "returned": len(page),
                    "offset": off,
                    "has_more": has_more,
                    "next_offset": (off + cap) if has_more else None,
                    "hint": "",
                    "messages": page,
                }

            # Path 2: Native SQLite indexed / bounded deep-scan fallback (works with zero sidecar index)
            has_40058 = self._table_has_column(mconn, "group_msg_table", "40058")
            strategy = "native_indexed" if (ranges or chats_given) else "native_deep_scan"
            dir_sql = "ASC" if order_l == "asc" else "DESC"

            def _light_row_matches(r: tuple[Any, ...]) -> tuple[bool, bool]:
                # Returns (keep_for_sender, need_40800_check)
                if int(r[2] or 0) == 5 or int(r[3] or 0) == 3 or int(r[9] or 0) <= 0:
                    return False, False
                if not sender_tokens:
                    return True, False
                suid = _b2s(r[4])
                suin = _b2s(r[8])
                if suin == "0":
                    suin = ""
                if (suin and suin in uins) or (suid and suid in uids):
                    return True, False
                if name_tokens:
                    n90 = _b2s(r[10]).lower()
                    n93 = _b2s(r[11]).lower()
                    if any(tl in n90 or tl in n93 for tl in name_tokens):
                        return True, False
                return False, include_mentions_replies

            seen_msg_keys: set[str] = set()
            collected_items: list[dict[str, Any]] = []
            cand_msg_rows: list[tuple[int, int, str]] = []  # (ts_val, msg_id, ctype)
            scanned_rows = 0
            truncated = False

            inline_hydrate = bool(include_mentions_replies or (ql and not sender_tokens))
            cols_sql = _MSG_COLS if inline_hydrate else _LIGHT_MSG_COLS

            def _handle_native_row(ctype: str, r: tuple[Any, ...], gcards_local: dict[str, str] | None) -> bool:
                nonlocal scanned_rows
                scanned_rows += 1
                if not inline_hydrate:
                    ts_val = int(r[9] or 0)
                    if ranges and not any(
                        (s is None or ts_val >= s) and (e is None or ts_val <= e) for s, e in ranges
                    ):
                        return False
                    keep, _ = _light_row_matches(r)
                    if not keep:
                        return False
                    mid = int(r[0])
                    dk = f"{ctype}:{mid}"
                    if dk in seen_msg_keys:
                        return False
                    seen_msg_keys.add(dk)
                    cand_msg_rows.append((ts_val, mid, ctype))
                    return True

                # Inline hydration path (_MSG_COLS layout)
                ts_val = int(r[8] or 0)
                if ranges and not any(
                    (s is None or ts_val >= s) and (e is None or ts_val <= e) for s, e in ranges
                ):
                    return False
                if sender_tokens:
                    suid = _b2s(r[3])
                    suin = _b2s(r[7])
                    if suin == "0":
                        suin = ""
                    matched_sender = (
                        (suin and suin in uins)
                        or (suid and suid in uids)
                        or (name_tokens and any(tl in _b2s(r[9]).lower() or tl in _b2s(r[10]).lower() for tl in name_tokens))
                    )
                    if not matched_sender and include_mentions_replies:
                        dec = decode_40800(r[11])
                        rep = dec.get("reply") or {}
                        matched_sender = any(
                            (m.get("uin") in uins) or (m.get("uid") in uids)
                            for m in (dec.get("mentions") or [])
                        ) or (rep.get("uin") in uins) or (rep.get("uid") in uids)
                    if not matched_sender:
                        return False
                item = self._row_to_message(
                    r,
                    chat_type=ctype,
                    by_uid=by_uid,
                    by_uin=by_uin,
                    group_map=group_map,
                    group_cards=gcards_local,
                    self_uin=self_uin,
                    self_uid=self_uid,
                    self_name=self_name,
                )
                if not item:
                    return False
                if ql and not self._item_matches_query(item, ql):
                    return False
                dk = f"{ctype}:{item['msg_id']}"
                if dk in seen_msg_keys:
                    return False
                seen_msg_keys.add(dk)
                collected_items.append(item)
                return True

            # 2A. Group queries
            if scope_l in {"all", "group"}:
                if chats_given:
                    target_groups = list(group_keys)
                elif sender_tokens and not ranges and not include_left_groups and member_groups:
                    recent_order = {
                        gc: i for i, gc in enumerate(self._list_all_group_codes(mconn, gconn, include_left=False))
                    }
                    target_groups = sorted(member_groups, key=lambda gc: recent_order.get(gc, 10**9))
                else:
                    target_groups = self._list_all_group_codes(mconn, gconn, include_left=True)

                single_chat_mode = len(target_groups) == 1 and scope_l == "group" and not ql
                need_matches = off + cap + 1
                total_tg = len(target_groups)
                for idx_g, gcode in enumerate(target_groups):
                    rem_budget = budget - scanned_rows
                    if rem_budget <= 0:
                        truncated = True
                        break
                    rem_groups = max(1, total_tg - idx_g)
                    per_group_cap = rem_budget if (total_tg == 1 or ranges) else max(250, rem_budget // rem_groups)
                    gcards_local = self._load_group_cards(gconn, group_code=gcode) if inline_hydrate else None
                    key_param = _int_or_str(gcode)
                    matched_in_group = 0

                    if ranges and has_40058:
                        per_chat_need = (off + cap + 20) if (not sender_tokens and not ql and total_tg > 1) else per_group_cap
                        for s_ts, e_ts in ranges:
                            rem = budget - scanned_rows
                            if rem <= 0:
                                truncated = True
                                break
                            clauses = ['"40027"=?']
                            params: list[Any] = [key_param]
                            if s_ts is not None:
                                clauses.append('"40058" >= ?')
                                params.append(max(0, s_ts - 86400))
                            if e_ts is not None:
                                clauses.append('"40058" <= ?')
                                params.append(e_ts + 86400)
                            if s_ts is not None:
                                clauses.append('"40050" >= ?')
                                params.append(s_ts)
                            if e_ts is not None:
                                clauses.append('"40050" <= ?')
                                params.append(e_ts)
                            params.append(min(per_chat_need, rem))
                            for r in mconn.execute(
                                f'SELECT {cols_sql} FROM group_msg_table WHERE {" AND ".join(clauses)} '
                                f'ORDER BY "40058" {dir_sql}, "40003" {dir_sql} LIMIT ?',
                                params,
                            ).fetchall():
                                if _handle_native_row("group", r, gcards_local):
                                    matched_in_group += 1
                    else:
                        rows = mconn.execute(
                            f'SELECT {cols_sql} FROM group_msg_table WHERE "40027"=? '
                            f'ORDER BY "40003" {dir_sql} LIMIT ?',
                            (key_param, per_group_cap),
                        ).fetchall()
                        if len(rows) == per_group_cap:
                            truncated = True
                        for r in rows:
                            if _handle_native_row("group", r, gcards_local):
                                matched_in_group += 1
                                if single_chat_mode and matched_in_group >= need_matches:
                                    truncated = False
                                    break

            # 2B. Private C2C queries
            if scope_l in {"all", "private"} and scanned_rows < budget:
                if chats_given:
                    target_c2c: list[tuple[str, str, int | None]] = [
                        (puid, puin, uid_to_sid.get(puid) or (uin_to_sid.get(puin) if puin else None))
                        for puid, puin in private_uid_uin
                    ]
                elif sender_tokens and not include_mentions_replies and not name_tokens and (
                    (not self_uin or self_uin not in uins) and (not self_uid or self_uid not in uids)
                ):
                    target_c2c = []
                    seen_p: set[str] = set()
                    for suin in uins:
                        sid = uin_to_sid.get(suin)
                        suid = by_uin.get(suin, {}).get("uid", "")
                        if suin not in seen_p:
                            seen_p.add(suin)
                            target_c2c.append((suid, suin, sid))
                    for suid in uids:
                        suin = by_uid.get(suid, {}).get("uin", "")
                        k = suin or suid
                        if k not in seen_p:
                            seen_p.add(k)
                            target_c2c.append((suid, suin, uid_to_sid.get(suid)))
                elif sid_to_peer:
                    target_c2c = [(puid, puin, sid) for sid, (puid, puin) in sorted(sid_to_peer.items())]
                else:
                    target_c2c = [("", "", None)]

                for puid, puin, sid in target_c2c:
                    rem = budget - scanned_rows
                    if rem <= 0:
                        truncated = True
                        break
                    per_c2c_cap = rem if (len(target_c2c) == 1 or ranges) else max(200, rem // len(target_c2c))
                    if sid is not None:
                        if ranges:
                            per_c2c_need = (off + cap + 20) if (not sender_tokens and not ql and len(target_c2c) > 1) else per_c2c_cap
                            for s_ts, e_ts in ranges:
                                rem = budget - scanned_rows
                                if rem <= 0:
                                    truncated = True
                                    break
                                clauses = ['"40027"=?']
                                params = [sid]
                                if s_ts is not None:
                                    clauses.append('"40050" >= ?')
                                    params.append(s_ts)
                                if e_ts is not None:
                                    clauses.append('"40050" <= ?')
                                    params.append(e_ts)
                                params.append(min(per_c2c_need, rem))
                                for r in mconn.execute(
                                    f'SELECT {cols_sql} FROM c2c_msg_table WHERE {" AND ".join(clauses)} '
                                    f'ORDER BY "40050" {dir_sql} LIMIT ?',
                                    params,
                                ).fetchall():
                                    _handle_native_row("private", r, None)
                        else:
                            for r in mconn.execute(
                                f'SELECT {cols_sql} FROM c2c_msg_table WHERE "40027"=? '
                                f'ORDER BY "40050" {dir_sql} LIMIT ?',
                                (sid, per_c2c_cap),
                            ).fetchall():
                                _handle_native_row("private", r, None)
                    else:
                        # Unmapped synthetic fallback
                        for r in mconn.execute(
                            f'SELECT {cols_sql} FROM c2c_msg_table ORDER BY "40001" {dir_sql} LIMIT ?',
                            (min(4000, per_c2c_cap),),
                        ).fetchall():
                            p_col_idx = 5 if not inline_hydrate else 4
                            q_col_idx = 7 if not inline_hydrate else 6
                            if (puid and _b2s(r[p_col_idx]) != puid) and (puin and _b2s(r[q_col_idx]) != puin):
                                continue
                            if puid and not puin and _b2s(r[p_col_idx]) != puid:
                                continue
                            _handle_native_row("private", r, None)

            pre_paginated_has_more: bool | None = None
            if not inline_hydrate and cand_msg_rows:
                cand_msg_rows.sort(key=lambda t: (t[0], t[1]), reverse=(order_l == "desc"))
                if not ql:
                    pre_paginated_has_more = len(cand_msg_rows) > off + cap
                    cand_slice = cand_msg_rows[off : off + cap + 15]
                else:
                    cand_slice = cand_msg_rows
                hydrated = self._hydrate_msg_ids(
                    mconn,
                    gconn,
                    [(ct, mid) for _ts, mid, ct in cand_slice],
                    by_uid=by_uid,
                    by_uin=by_uin,
                    group_map=group_map,
                    self_uin=self_uin,
                    self_uid=self_uid,
                    self_name=self_name,
                )
                for it in hydrated:
                    if not ql or self._item_matches_query(it, ql):
                        collected_items.append(it)

            collected_items.sort(
                key=lambda m: (int(m["create_time"]), int(m["msg_id"]) if m["msg_id"].isdigit() else m["msg_id"]),
                reverse=(order_l == "desc"),
            )
            if pre_paginated_has_more is not None:
                has_more = pre_paginated_has_more or (len(collected_items) > cap)
                page = collected_items[:cap]
            else:
                has_more = len(collected_items) > off + cap
                page = collected_items[off : off + cap]
            hint = ""
            if truncated and not idx_ready:
                hint = (
                    "Scan budget reached without sidecar index. "
                    "Run `python server/cli.py build-index` once for millisecond historical person-only lookups."
                )
            return {
                "ok": True,
                "strategy": strategy,
                "index_available": idx_ready,
                "truncated": truncated,
                "scanned_rows": scanned_rows,
                "returned": len(page),
                "offset": off,
                "has_more": has_more,
                "next_offset": (off + cap) if has_more else None,
                "hint": hint,
                "messages": page,
            }
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

