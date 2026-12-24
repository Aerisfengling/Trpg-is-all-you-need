"""Unified strictly read-only repository & exporter for Windows QQNT 9.9.x local databases."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

try:
    from .crypto_vfs import (
        DEFAULT_VFS_NAME,
        clear_shared_vfs_page_caches,
        default_state_dir,
        discover_qqnt_db_dir,
        extract_qqnt_keys,
        is_keys_cache_dpapi_protected,
        register_qqnt_vfs,
    )
    from .qq_message_parser import (
        QQMessageParserMixin,
        _LIGHT_MSG_COLS,
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        _parse_bound,
        _parse_granularity_span,
        parse_period_or_range,
        parse_time_ranges,
    )
    from .qq_query import QQQueryMixin
    from .qq_trpg_export import QQTrpgExportMixin
    from .sender_index import SenderIndex
except ImportError:
    from crypto_vfs import (  # noqa: E402
        DEFAULT_VFS_NAME,
        clear_shared_vfs_page_caches,
        default_state_dir,
        discover_qqnt_db_dir,
        extract_qqnt_keys,
        is_keys_cache_dpapi_protected,
        register_qqnt_vfs,
    )
    from qq_message_parser import (  # noqa: E402
        QQMessageParserMixin,
        _LIGHT_MSG_COLS,
        _MSG_COLS,
        _append_ts_filter_clauses,
        _b2s,
        _fetch_rows_by_sorted_rowids,
        _int_or_str,
        _msg_order_key,
        _parse_bound,
        _parse_granularity_span,
        parse_period_or_range,
        parse_time_ranges,
    )
    from qq_query import QQQueryMixin  # noqa: E402
    from qq_trpg_export import QQTrpgExportMixin  # noqa: E402
    from sender_index import SenderIndex  # noqa: E402


_VFS_SEQ_LOCK = threading.Lock()
_VFS_GLOBAL_SEQ = 0


def _next_vfs_seq() -> int:
    global _VFS_GLOBAL_SEQ
    with _VFS_SEQ_LOCK:
        _VFS_GLOBAL_SEQ += 1
        return _VFS_GLOBAL_SEQ


class QQReadonlyStore(QQMessageParserMixin, QQQueryMixin, QQTrpgExportMixin):
    """Zero-copy read-only access layer for Windows QQNT 9.9.x databases."""

    def __init__(self, data_dir: Path | None = None, db_dir: str = "", *, allow_missing: bool = False) -> None:
        self.state_dir = data_dir or default_state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_dir: Path | None = None
        self.keys_path: Path = self.state_dir / "all_keys.json"
        self.nt_data_dir: Path | None = None
        self._recent_pic_months: list[str] = []
        self._vfs_seq = 0
        self._shared_vfs: Any | None = None
        self._shared_vfs_name: str = ""
        self._cached_keys: dict[str, dict[str, str]] | None = None
        self._mconn: Any | None = None
        self._msig: tuple[int, int, int, int] | None = None
        self._pconn: Any | None = None
        self._psig: tuple[int, int, int, int] | None = None
        self._gconn: Any | None = None
        self._gsig: tuple[int, int, int, int] | None = None
        self._cached_bundle: tuple[Any, Any, Any, Any, dict[str, dict[str, str]]] | None = None
        self._cached_sig: tuple[int, int, int, int] | None = None
        self._cached_profiles: tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]] | None = None
        self._cached_profile_sig: tuple[int, int, int, int] | None = None
        self._cached_profile_ts: float = 0.0
        self._cached_groups: dict[str, str] | None = None
        self._cached_group_sig: tuple[int, int, int, int] | None = None
        self._cached_group_cards: dict[str, dict[str, str]] = {}
        self.reconfigure_db_dir(db_dir, allow_missing=allow_missing)

    def reconfigure_db_dir(self, db_dir: str | Path = "", *, allow_missing: bool = True) -> Path | None:
        """Atomically switch or re-discover `nt_db` directory, updating `nt_data_dir`, `keys_path` & resetting handles."""
        raw_hint = str(db_dir or "").strip()
        resolved = discover_qqnt_db_dir(raw_hint or os.environ.get("QQNT_DB_DIR", ""))
        if not resolved and raw_hint:
            cand = Path(raw_hint)
            if (cand / "nt_msg.db").is_file():
                resolved = cand.resolve()
        if not resolved:
            if not allow_missing:
                raise RuntimeError("Could not locate QQNT nt_db directory")
            self._reset_cached_handles(close_all=True)
            self.db_dir = None
            self.nt_data_dir = None
            self._recent_pic_months = []
            return None

        resolved = resolved.resolve()
        if self.db_dir is not None and self.db_dir.resolve() == resolved:
            return self.db_dir

        self._reset_cached_handles(close_all=True)
        self._cached_keys = None
        self._cached_profiles = None
        self._cached_profile_ts = 0.0
        self._cached_groups = None
        self._cached_group_cards.clear()

        self.db_dir = resolved
        uin_dir = self.db_dir.parent.parent.name if self.db_dir.parent.name.startswith("nt_qq") else ""
        per_uin_key = self.state_dir / f"keys_{uin_dir}.json" if uin_dir.isdigit() else None
        self.keys_path = (
            per_uin_key
            if (per_uin_key and (per_uin_key.is_file() or not (self.state_dir / "all_keys.json").is_file()))
            else (self.state_dir / "all_keys.json")
        )
        cand_nt_data = self.db_dir.parent / "nt_data"
        self.nt_data_dir = cand_nt_data if cand_nt_data.is_dir() else None
        self._recent_pic_months = []
        if self.nt_data_dir and (self.nt_data_dir / "Pic").is_dir():
            try:
                self._recent_pic_months = sorted(
                    [p.name for p in (self.nt_data_dir / "Pic").iterdir() if p.is_dir()],
                    reverse=True,
                )[:6]
            except OSError:
                pass
        return self.db_dir

    def _file_wal_sig(self, db_name: str) -> tuple[int, int, int, int]:
        if self.db_dir is None:
            return (0, 0, 0, 0)
        db_p = self.db_dir / db_name
        wal_p = self.db_dir / f"{db_name}-wal"
        try:
            if db_p.is_file():
                dst = db_p.stat()
                db_sz, db_mt = dst.st_size, dst.st_mtime_ns
            else:
                db_sz, db_mt = 0, 0
            if wal_p.is_file():
                wst = wal_p.stat()
                return (db_sz, db_mt, wst.st_size, wst.st_mtime_ns)
            return (db_sz, db_mt, 0, 0)
        except OSError:
            return (0, 0, 0, 0)

    def _current_wal_sig(self) -> tuple[int, int, int, int]:
        return self._file_wal_sig("nt_msg.db")

    def _reset_cached_handles(self, *, close_all: bool = True) -> None:
        if close_all:
            self._close_dbs_real(self._shared_vfs, self._mconn, self._pconn, self._gconn)
        self._shared_vfs = None
        self._shared_vfs_name = ""
        self._mconn = None
        self._msig = None
        self._pconn = None
        self._psig = None
        self._gconn = None
        self._gsig = None
        self._cached_bundle = None
        self._cached_sig = None

    def _open_dbs(self, *, force_refresh: bool = False) -> tuple[Any, Any, Any, Any, dict[str, dict[str, str]]]:
        import apsw

        if self.db_dir is None:
            self.reconfigure_db_dir("", allow_missing=True)
        if self.db_dir is None:
            raise RuntimeError("尚未发现本机 QQNT 数据库目录 (nt_db)，可在左上角环境自检向导中手动指定路径")

        if force_refresh:
            self._reset_cached_handles(close_all=True)
            clear_shared_vfs_page_caches()
            self._cached_keys = None
            self._cached_profiles = None
            self._cached_groups = None
            self._cached_group_cards.clear()

        if self._cached_keys is None or self._shared_vfs is None:
            self._reset_cached_handles(close_all=True)
            keys = extract_qqnt_keys(self.db_dir, self.keys_path, force_refresh=force_refresh)
            kmap: dict[str, bytes] = {}
            for name, info in keys.items():
                kmap[os.path.normcase(os.path.abspath(str(self.db_dir / name)))] = bytes.fromhex(info["enc_key"])
            self._vfs_seq = _next_vfs_seq()
            self._shared_vfs_name = f"{DEFAULT_VFS_NAME}_{os.getpid()}_{self._vfs_seq}"
            self._shared_vfs = register_qqnt_vfs(kmap, vfs_name=self._shared_vfs_name)
            self._cached_keys = keys

        keys = self._cached_keys
        flags = apsw.SQLITE_OPEN_READONLY | apsw.SQLITE_OPEN_URI

        cur_msig = self._file_wal_sig("nt_msg.db")
        if self._mconn is None or self._msig != cur_msig:
            if self._mconn is not None:
                self._close_dbs_real(None, self._mconn)
            self._mconn = apsw.Connection(
                (self.db_dir / "nt_msg.db").resolve().as_uri() + "?immutable=1",
                flags=flags,
                vfs=self._shared_vfs_name,
            )
            self._msig = cur_msig

        if "profile_info.db" in keys:
            cur_psig = self._file_wal_sig("profile_info.db")
            if self._pconn is None or self._psig != cur_psig:
                if self._pconn is not None:
                    self._close_dbs_real(None, self._pconn)
                self._pconn = apsw.Connection(
                    (self.db_dir / "profile_info.db").resolve().as_uri() + "?immutable=1",
                    flags=flags,
                    vfs=self._shared_vfs_name,
                )
                self._psig = cur_psig

        if "group_info.db" in keys:
            cur_gsig = self._file_wal_sig("group_info.db")
            if self._gconn is None or self._gsig != cur_gsig:
                if self._gconn is not None:
                    self._close_dbs_real(None, self._gconn)
                self._gconn = apsw.Connection(
                    (self.db_dir / "group_info.db").resolve().as_uri() + "?immutable=1",
                    flags=flags,
                    vfs=self._shared_vfs_name,
                )
                self._gsig = cur_gsig

        self._cached_bundle = (self._shared_vfs, self._mconn, self._pconn, self._gconn, keys)
        self._cached_sig = cur_msig
        return self._cached_bundle

    @staticmethod
    def _close_dbs_real(vfs: Any | None, *conns: Any) -> None:
        for c in conns:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        if vfs is not None:
            try:
                vfs.unregister()
            except Exception:
                pass

    def _close_dbs(self, vfs: Any, *conns: Any) -> None:
        # Keep cached bundle alive unless this is a standalone uncached VFS handle (e.g. build_sender_index)
        if self._cached_bundle is not None and vfs is self._cached_bundle[0]:
            return
        self._close_dbs_real(vfs, *conns)

    def _load_profile_maps(self, pconn: Any, *, force: bool = False) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        psig = self._file_wal_sig("profile_info.db")
        now_m = time.monotonic()
        if self._cached_profiles is not None and not force:
            if self._cached_profile_sig == psig or (now_m - self._cached_profile_ts) < 30.0:
                return self._cached_profiles
        by_uid: dict[str, dict[str, str]] = {}
        by_uin: dict[str, dict[str, str]] = {}
        if pconn is None:
            return by_uid, by_uin
        try:
            rows = pconn.execute(
                'SELECT "1000", "1002", CAST("20002" AS BLOB), CAST("20009" AS BLOB) FROM profile_info_v6'
            ).fetchall()
        except Exception:
            return self._cached_profiles or (by_uid, by_uin)
        for raw_uid, raw_uin, raw_nick, raw_remark in rows:
            uid = _b2s(raw_uid)
            uin = _b2s(raw_uin)
            nick = _b2s(raw_nick)
            remark = _b2s(raw_remark)
            rec = {"uid": uid, "uin": uin, "nick": nick, "remark": remark, "name": remark or nick or uin or uid}
            if uid:
                by_uid[uid] = rec
            if uin:
                by_uin[uin] = rec
        self._cached_profiles = (by_uid, by_uin)
        self._cached_profile_sig = psig
        self._cached_profile_ts = now_m
        return by_uid, by_uin

    def _load_profile_subset(
        self,
        pconn: Any,
        uids: set[str],
        uins: set[str],
    ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """Targeted indexed lookup in `profile_info_v6` to avoid full 90k+ row scans on cold startup."""
        if self._cached_profiles is not None:
            return self._cached_profiles
        by_uid: dict[str, dict[str, str]] = {}
        by_uin: dict[str, dict[str, str]] = {}
        if pconn is None or (not uids and not uins):
            return by_uid, by_uin

        def _ingest(rows: list[Any]) -> None:
            for raw_uid, raw_uin, raw_nick, raw_remark in rows:
                uid = _b2s(raw_uid)
                uin = _b2s(raw_uin)
                nick = _b2s(raw_nick)
                remark = _b2s(raw_remark)
                rec = {"uid": uid, "uin": uin, "nick": nick, "remark": remark, "name": remark or nick or uin or uid}
                if uid:
                    by_uid[uid] = rec
                if uin:
                    by_uin[uin] = rec

        uid_list = [u for u in uids if u]
        uin_list = [u for u in uins if u]
        chunk_sz = 400
        try:
            for i in range(0, len(uid_list), chunk_sz):
                chunk = uid_list[i : i + chunk_sz]
                ph = ",".join("?" for _ in chunk)
                rows = pconn.execute(
                    f'SELECT "1000", "1002", CAST("20002" AS BLOB), CAST("20009" AS BLOB) '
                    f'FROM profile_info_v6 WHERE "1000" IN ({ph})',
                    tuple(chunk),
                ).fetchall()
                _ingest(rows)
            missing_uins = [u for u in uin_list if u not in by_uin]
            for i in range(0, len(missing_uins), chunk_sz):
                chunk = missing_uins[i : i + chunk_sz]
                vals: list[Any] = [int(x) if x.isdigit() else x for x in chunk]
                ph = ",".join("?" for _ in vals)
                rows = pconn.execute(
                    f'SELECT "1000", "1002", CAST("20002" AS BLOB), CAST("20009" AS BLOB) '
                    f'FROM profile_info_v6 WHERE "1002" IN ({ph})',
                    tuple(vals),
                ).fetchall()
                _ingest(rows)
        except Exception:
            return by_uid, by_uin
        return by_uid, by_uin

    def _load_group_map(self, gconn: Any) -> dict[str, str]:
        gsig = self._file_wal_sig("group_info.db")
        if self._cached_groups is not None and self._cached_group_sig == gsig:
            return self._cached_groups
        out: dict[str, str] = {}
        if gconn is None:
            return out
        try:
            for raw_code, raw_name in gconn.execute('SELECT "60001", CAST("60007" AS BLOB) FROM group_list').fetchall():
                code = _b2s(raw_code)
                name = _b2s(raw_name)
                if code:
                    out[code] = name or code
        except Exception:
            return self._cached_groups or out
        if out:
            self._cached_groups = out
            self._cached_group_sig = gsig
        return out

    def _load_group_cards(self, gconn: Any, group_code: str = "", uin: str = "") -> dict[str, str]:
        gsig = self._file_wal_sig("group_info.db")
        if self._cached_group_sig != gsig:
            self._cached_group_cards.clear()
        cache_key = f"g:{group_code}" if (group_code and not uin) else (f"u:{uin}" if uin else "")
        if cache_key and cache_key in self._cached_group_cards:
            return self._cached_group_cards[cache_key]
        out: dict[str, str] = {}
        if gconn is None:
            return out
        try:
            if group_code and not uin:
                rows = gconn.execute(
                    'SELECT "1002", "1000", CAST("64003" AS BLOB), CAST("20002" AS BLOB) '
                    'FROM group_member3_fts WHERE "60001"=?',
                    (int(group_code) if group_code.isdigit() else group_code,),
                ).fetchall()
                if not rows and group_code.isdigit():
                    rows = gconn.execute(
                        'SELECT "1002", "1000", CAST("64003" AS BLOB), CAST("20002" AS BLOB) '
                        'FROM group_member3_fts WHERE "60001"=?',
                        (str(group_code),),
                    ).fetchall()
                for muin, muid, card, nick in rows:
                    label = _b2s(card) or _b2s(nick)
                    suin = _b2s(muin)
                    suid = _b2s(muid)
                    if suin and label:
                        out[suin] = label
                    if suid and label:
                        out[suid] = label
            elif uin:
                rows = gconn.execute(
                    'SELECT "60001", CAST("64003" AS BLOB), CAST("20002" AS BLOB) '
                    'FROM group_member3_fts WHERE "1002"=? OR "1002"=?',
                    (int(uin) if uin.isdigit() else uin, str(uin)),
                ).fetchall()
                for gcode, card, nick in rows:
                    gc = _b2s(gcode)
                    if gc:
                        out[gc] = _b2s(card) or _b2s(nick)
        except Exception:
            pass
        if cache_key:
            self._cached_group_cards[cache_key] = out
        return out

    def _infer_self_identity(self, by_uin: dict[str, dict[str, str]]) -> tuple[str, str, str]:
        self_uin = ""
        if self.db_dir.parent.name == "nt_qq" and self.db_dir.parent.parent.name.isdigit():
            self_uin = self.db_dir.parent.parent.name
        rec = by_uin.get(self_uin) if self_uin else None
        self_uid = rec["uid"] if rec else ""
        self_name = (rec["name"] if rec else "") or "我"
        return self_uin, self_uid, self_name

    @staticmethod
    def _resolve_person(
        uid: str,
        uin: str,
        fallback_blob_name: Any,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
    ) -> tuple[str, str, str]:
        rec = (by_uin.get(uin) if uin else None) or (by_uid.get(uid) if uid else None)
        eff_uin = uin or (rec["uin"] if rec else "")
        eff_uid = uid or (rec["uid"] if rec else "")
        name = (rec["name"] if rec else "") or _b2s(fallback_blob_name) or eff_uin
        return eff_uin, eff_uid, name

    def _sender_index(self) -> SenderIndex:
        return SenderIndex(self.state_dir / "sender_index.sqlite")

    @staticmethod
    def _table_exists(conn: Any, table: str) -> bool:
        if conn is None:
            return False
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
                (table,),
            ).fetchone()
            return bool(row)
        except Exception:
            return False

    @staticmethod
    def _table_has_column(conn: Any, table: str, col: str) -> bool:
        if conn is None:
            return False
        try:
            cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info([{table}])").fetchall()}
            return col in cols
        except Exception:
            return False

    def _load_c2c_session_map(
        self,
        mconn: Any,
    ) -> tuple[dict[str, int], dict[str, int], dict[int, tuple[str, str]]]:
        uid_to_sid: dict[str, int] = {}
        uin_to_sid: dict[str, int] = {}
        sid_to_peer: dict[int, tuple[str, str]] = {}
        if not self._table_exists(mconn, "nt_uid_mapping_table"):
            return uid_to_sid, uin_to_sid, sid_to_peer
        try:
            rows = mconn.execute('SELECT "48901", "48902", "1002" FROM nt_uid_mapping_table').fetchall()
        except Exception:
            return uid_to_sid, uin_to_sid, sid_to_peer
        for sid_raw, uid_raw, uin_raw in rows:
            if sid_raw is None:
                continue
            sid = int(sid_raw)
            uid = _b2s(uid_raw)
            uin = _b2s(uin_raw)
            if uin == "0":
                uin = ""
            sid_to_peer[sid] = (uid, uin)
            if uid:
                uid_to_sid[uid] = sid
            if uin:
                uin_to_sid[uin] = sid
        return uid_to_sid, uin_to_sid, sid_to_peer

    def _list_all_group_codes(
        self,
        mconn: Any,
        gconn: Any,
        *,
        include_left: bool = True,
    ) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()

        def _add(raw_code: Any) -> None:
            gc = _b2s(raw_code)
            if gc and gc not in seen:
                seen.add(gc)
                ordered.append(gc)

        try:
            for (c21, c27) in mconn.execute(
                'SELECT "40021", "40027" FROM recent_contact_v3_table WHERE "40010"=2 ORDER BY "40050" DESC'
            ).fetchall():
                _add(c21 or c27)
        except Exception:
            pass

        if gconn is not None:
            try:
                for (gcode,) in gconn.execute('SELECT "60001" FROM group_list').fetchall():
                    _add(gcode)
            except Exception:
                pass

        if include_left:
            # Recursive CTE skip-scan over idx40027_40003: O(G log N) instead of full index scan
            try:
                rows = mconn.execute(
                    """
                    WITH RECURSIVE g(code) AS (
                        SELECT MIN("40027") FROM group_msg_table
                        UNION ALL
                        SELECT (SELECT MIN("40027") FROM group_msg_table WHERE "40027" > g.code)
                        FROM g WHERE g.code IS NOT NULL
                    )
                    SELECT code FROM g WHERE code IS NOT NULL
                    """
                ).fetchall()
                for (code,) in rows:
                    _add(code)
            except Exception:
                pass
        return ordered

    def _resolve_chat_target(
        self,
        chat: str,
        by_uid: dict[str, dict[str, str]],
        by_uin: dict[str, dict[str, str]],
        group_map: dict[str, str],
        mconn: Any = None,
    ) -> tuple[str, str, str]:
        """Return (chat_type: 'private'|'group', key_for_table, display_name)."""
        c = (chat or "").strip()
        if not c:
            raise ValueError("chat must not be empty")
        if c in group_map:
            return "group", c, group_map[c]
        if c in by_uin:
            rec = by_uin[c]
            return "private", rec["uid"], rec["name"]
        if c in by_uid:
            rec = by_uid[c]
            return "private", c, rec["name"]

        cl = c.lower()
        for gcode, gname in group_map.items():
            if gname.lower() == cl:
                return "group", gcode, gname
        for rec in by_uin.values():
            if cl in (rec["remark"].lower(), rec["nick"].lower(), rec["name"].lower()):
                return "private", rec["uid"], rec["name"]
        for gcode, gname in group_map.items():
            if cl in gname.lower():
                return "group", gcode, gname
        for rec in by_uin.values():
            if cl in rec["remark"].lower() or cl in rec["nick"].lower():
                return "private", rec["uid"], rec["name"]

        if mconn is not None and c.isdigit():
            try:
                hit = mconn.execute(
                    'SELECT 1 FROM group_msg_table WHERE "40027"=? LIMIT 1',
                    (_int_or_str(c),),
                ).fetchone()
                if hit:
                    return "group", c, c
            except Exception:
                pass
        raise ValueError(f"Chat not found: {chat}. Call qq_list_sessions or qq_resolve_chat first.")

    def status(self, refresh_keys: bool = False) -> dict[str, Any]:
        vfs, mconn, pconn, gconn, keys = self._open_dbs(force_refresh=refresh_keys)
        try:
            c2c_cnt = mconn.execute('SELECT COUNT(*) FROM recent_contact_v3_table WHERE "40010"=1').fetchone()[0]
            grp_cnt = mconn.execute('SELECT COUNT(*) FROM recent_contact_v3_table WHERE "40010"=2').fetchone()[0]
            wal_active = (self.db_dir / "nt_msg.db-wal").is_file()
            return {
                "ok": bool(keys),
                "read_only": True,
                "zero_copy": True,
                "key_cache_encrypted": is_keys_cache_dpapi_protected(self.keys_path),
                "databases_unlocked": sorted(keys.keys()),
                "c2c_sessions": int(c2c_cnt),
                "group_sessions": int(grp_cnt),
                "wal_active": wal_active,
                "sender_index": self._sender_index().status(),
            }
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

    def list_sessions(
        self,
        *,
        limit: int = 30,
        query: str = "",
        groups_only: bool = False,
        dms_only: bool = False,
    ) -> dict[str, Any]:
        cap = max(1, min(200, int(limit)))
        ql = (query or "").strip().lower()
        vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        try:
            clause = 'WHERE "40050" > 0'
            if groups_only and not dms_only:
                clause += ' AND "40010" = 2'
            elif dms_only and not groups_only:
                clause += ' AND "40010" = 1'
            else:
                clause += ' AND "40010" IN (1, 2)'

            fetch_n = max(cap * 4, 200) if ql else cap
            rows = mconn.execute(
                f'SELECT "40010", "40021", "40030", "40050" FROM recent_contact_v3_table '
                f'{clause} ORDER BY "40050" DESC LIMIT ?',
                (fetch_n,),
            ).fetchall()

            need_groups = not (dms_only and not groups_only)
            need_dms = not (groups_only and not dms_only)
            group_map = self._load_group_map(gconn) if need_groups else {}

            if not need_dms:
                by_uid, by_uin = {}, {}
            elif ql:
                by_uid, by_uin = self._load_profile_maps(pconn)
            else:
                dm_uids: set[str] = set()
                dm_uins: set[str] = set()
                for kind, col_21, col_30, _ts in rows:
                    if int(kind) != 2:
                        r21 = _b2s(col_21)
                        r30 = _b2s(col_30)
                        if r21:
                            dm_uids.add(r21)
                        if r30 and r30 != "0":
                            dm_uins.add(r30)
                by_uid, by_uin = self._load_profile_subset(pconn, dm_uids, dm_uins)

            sessions: list[dict[str, Any]] = []
            for kind, col_21, col_30, ts in rows:
                is_group = int(kind) == 2
                raw_21 = _b2s(col_21)
                raw_30 = _b2s(col_30)
                if raw_30 == "0":
                    raw_30 = ""
                if is_group:
                    cid = raw_21
                    name = group_map.get(cid, cid)
                else:
                    rec = (by_uid.get(raw_21) if raw_21 else None) or (by_uin.get(raw_30) if raw_30 else None)
                    cid = (rec["uin"] if rec else "") or raw_30 or raw_21
                    name = (rec["name"] if rec else "") or cid
                if ql and ql not in name.lower() and ql not in cid.lower():
                    continue
                ts_i = self._safe_unix_sec(ts)
                sessions.append(
                    {
                        "chat_id": cid,
                        "name": name,
                        "is_group": is_group,
                        "last_timestamp": ts_i,
                        "last_time": self._safe_fmt_ts(ts_i),
                    }
                )
                if len(sessions) >= cap:
                    break
            return {"count": len(sessions), "sessions": sessions}
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

    def resolve_chat(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []
        ql = q.lower()
        cap = max(1, min(50, int(limit)))
        vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            exact: list[dict[str, Any]] = []
            partial: list[dict[str, Any]] = []

            for gcode, gname in group_map.items():
                item = {"chat_id": gcode, "display_name": gname, "is_group": True}
                if ql in (gcode.lower(), gname.lower()):
                    exact.append(item)
                elif ql in gname.lower() or ql in gcode.lower():
                    partial.append(item)

            for uin, rec in by_uin.items():
                item = {
                    "chat_id": uin,
                    "uid": rec["uid"],
                    "display_name": rec["name"],
                    "nick_name": rec["nick"],
                    "remark": rec["remark"],
                    "is_group": False,
                }
                fields = (uin.lower(), rec["uid"].lower(), rec["remark"].lower(), rec["nick"].lower())
                if any(f == ql for f in fields if f):
                    exact.append(item)
                elif any(ql in f for f in fields if f):
                    partial.append(item)
            return (exact + partial)[:cap]
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

    def get_messages(
        self,
        chat: str,
        *,
        limit: int = 50,
        offset: int = 0,
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        cap = max(1, min(50000, int(limit)))
        off = max(0, int(offset))
        start_ts, end_ts = parse_period_or_range(period, start_time, end_time)

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("提取请求已取消")

        for _attempt in range(2):
            vfs, mconn, pconn, gconn, _keys = self._open_dbs()
            try:
                group_map = self._load_group_map(gconn)
                chat_s = (chat or "").strip()
                if self._cached_profiles is not None:
                    by_uid, by_uin = self._cached_profiles
                elif chat_s in group_map:
                    by_uid, by_uin = {}, {}
                elif any(gname.lower() == chat_s.lower() for gname in group_map.values()):
                    by_uid, by_uin = {}, {}
                elif chat_s.isdigit():
                    # Fast indexed check for numeric chat_id (private UIN vs group code) without scanning 90k+ rows
                    by_uid, by_uin = self._load_profile_subset(pconn, set(), {chat_s})
                else:
                    by_uid, by_uin = self._load_profile_maps(pconn)

                ctype, ckey, cname = self._resolve_chat_target(chat, by_uid, by_uin, group_map, mconn=mconn)
                gcards = self._load_group_cards(gconn, group_code=ckey) if ctype == "group" else None

                collected: list[dict[str, Any]] = []
                need = cap + off + 50
                if ctype == "group":
                    has_40058 = self._table_has_column(mconn, "group_msg_table", "40058")
                    key_param = _int_or_str(ckey)
                    if start_ts is None and end_ts is None:
                        # Covering index scan on idx40027_40003 + ascending rowid sequential fetch
                        rows = _fetch_rows_by_sorted_rowids(
                            mconn,
                            "group_msg_table",
                            'SELECT rowid FROM group_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                            (key_param, need),
                        )
                    elif has_40058:
                        # Covering index scan on idx40027_40058 + ascending rowid sequential fetch
                        clauses = ['"40027"=?']
                        params: list[Any] = [key_param]
                        _append_ts_filter_clauses(clauses, params, "40058", start_ts, end_ts, pad_sec=86400)
                        params.append(need)
                        rows = _fetch_rows_by_sorted_rowids(
                            mconn,
                            "group_msg_table",
                            f'SELECT rowid FROM group_msg_table WHERE {" AND ".join(clauses)} ORDER BY "40058" DESC LIMIT ?',
                            params,
                        )
                    else:
                        clauses = ['"40027"=?']
                        params = [key_param]
                        _append_ts_filter_clauses(clauses, params, "40050", start_ts, end_ts, pad_sec=0)
                        params.append(need)
                        rows = _fetch_rows_by_sorted_rowids(
                            mconn,
                            "group_msg_table",
                            f'SELECT rowid FROM group_msg_table WHERE {" AND ".join(clauses)} ORDER BY "40050" DESC LIMIT ?',
                            params,
                        )
                else:
                    uid_to_sid, uin_to_sid, _sid_to_peer = self._load_c2c_session_map(mconn)
                    target_rec = by_uid.get(ckey)
                    t_uin = target_rec["uin"] if target_rec else ""
                    sid = uid_to_sid.get(ckey) or (uin_to_sid.get(t_uin) if t_uin else None)
                    if sid is not None:
                        has_c2c_40058 = self._table_has_column(mconn, "c2c_msg_table", "40058")
                        if start_ts is None and end_ts is None:
                            rows = _fetch_rows_by_sorted_rowids(
                                mconn,
                                "c2c_msg_table",
                                'SELECT rowid FROM c2c_msg_table WHERE "40027"=? ORDER BY "40003" DESC LIMIT ?',
                                (sid, need),
                            )
                        elif has_c2c_40058:
                            clauses = ['"40027"=?']
                            params = [sid]
                            _append_ts_filter_clauses(clauses, params, "40058", start_ts, end_ts, pad_sec=86400)
                            params.append(need)
                            rows = _fetch_rows_by_sorted_rowids(
                                mconn,
                                "c2c_msg_table",
                                f'SELECT rowid FROM c2c_msg_table WHERE {" AND ".join(clauses)} ORDER BY "40058" DESC LIMIT ?',
                                params,
                            )
                        else:
                            clauses = ['"40027"=?']
                            params = [sid]
                            _append_ts_filter_clauses(clauses, params, "40050", start_ts, end_ts, pad_sec=0)
                            params.append(need)
                            rows = _fetch_rows_by_sorted_rowids(
                                mconn,
                                "c2c_msg_table",
                                f'SELECT rowid FROM c2c_msg_table WHERE {" AND ".join(clauses)} ORDER BY "40050" DESC LIMIT ?',
                                params,
                            )
                    else:
                        scan_n = max(4000, (cap + off) * 15)
                        raw_rows = mconn.execute(
                            f'SELECT {_MSG_COLS} FROM c2c_msg_table ORDER BY "40001" DESC LIMIT ?',
                            (scan_n,),
                        ).fetchall()
                        rows = [
                            r
                            for r in raw_rows
                            if _b2s(r[4]) == ckey or (t_uin and _b2s(r[6]) == t_uin)
                        ]

                # Subset-load only the sender/peer profiles actually referenced in this batch (avoids 90k+ full scan)
                raw_self_uin = ""
                if self.db_dir and self.db_dir.parent.name == "nt_qq" and self.db_dir.parent.parent.name.isdigit():
                    raw_self_uin = self.db_dir.parent.parent.name
                if self._cached_profiles is None:
                    need_uids: set[str] = set()
                    need_uins: set[str] = set()
                    if raw_self_uin:
                        need_uins.add(raw_self_uin)
                    if ctype == "private" and ckey:
                        need_uids.add(ckey)
                    for r in rows:
                        ts_val = self._safe_unix_sec(r[8])
                        if start_ts is not None and ts_val < start_ts:
                            continue
                        if end_ts is not None and ts_val > end_ts:
                            continue
                        suid_s = _b2s(r[3])
                        puid_s = _b2s(r[4])
                        pqq_s = _b2s(r[6])
                        sqq_s = _b2s(r[7])
                        if suid_s:
                            need_uids.add(suid_s)
                        if puid_s and ctype == "private":
                            need_uids.add(puid_s)
                        if sqq_s and sqq_s != "0":
                            need_uins.add(sqq_s)
                        if pqq_s and pqq_s != "0" and ctype == "private":
                            need_uins.add(pqq_s)
                    sub_uid, sub_uin = self._load_profile_subset(pconn, need_uids, need_uins)
                    if by_uid or by_uin:
                        by_uid = {**by_uid, **sub_uid}
                        by_uin = {**by_uin, **sub_uin}
                    else:
                        by_uid, by_uin = sub_uid, sub_uin
                self_uin, self_uid, self_name = self._infer_self_identity(by_uin)

                for idx_r, r in enumerate(rows):
                    if cancel_event is not None and (idx_r & 0xFF) == 0 and cancel_event.is_set():
                        raise InterruptedError("提取请求已取消")
                    ts_val = self._safe_unix_sec(r[8])
                    if start_ts is not None and ts_val < start_ts:
                        continue
                    if end_ts is not None and ts_val > end_ts:
                        continue
                    item = self._row_to_message(
                        r,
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
                        collected.append(item)

                collected.sort(key=_msg_order_key, reverse=True)
                has_more = len(collected) > off + cap
                page = collected[off : off + cap]
                page.sort(key=_msg_order_key)
                return {
                    "chat_id": (by_uid.get(ckey, {}).get("uin") or ckey) if ctype == "private" else ckey,
                    "name": cname,
                    "is_group": ctype == "group",
                    "returned": len(page),
                    "offset": off,
                    "has_more": has_more,
                    "next_offset": (off + cap) if has_more else None,
                    "messages": page,
                }
            except Exception as exc:
                is_transient_corrupt = (
                    "CorruptError" in type(exc).__name__
                    or "malformed" in str(exc).lower()
                )
                if _attempt == 0 and is_transient_corrupt:
                    self._reset_cached_handles(close_all=True)
                    time.sleep(0.08)
                    continue
                raise
            finally:
                self._close_dbs(vfs, mconn, pconn, gconn)
        raise RuntimeError("get_messages retry exhausted")

    def get_group_members(self, chat: str, limit: int = 100) -> dict[str, Any]:
        cap = max(1, min(500, int(limit)))
        vfs, mconn, pconn, gconn, _keys = self._open_dbs()
        try:
            by_uid, by_uin = self._load_profile_maps(pconn)
            group_map = self._load_group_map(gconn)
            ctype, gcode, gname = self._resolve_chat_target(chat, by_uid, by_uin, group_map)
            if ctype != "group":
                raise ValueError(f"{chat} is not a group chat")
            if gconn is None:
                return {"chat_id": gcode, "name": gname, "members": []}
            rows = gconn.execute(
                'SELECT "1002", "1000", CAST("20002" AS BLOB), CAST("64003" AS BLOB) '
                'FROM group_member3_fts WHERE "60001"=? OR "60001"=? LIMIT ?',
                (int(gcode) if gcode.isdigit() else gcode, str(gcode), cap),
            ).fetchall()
            members = []
            for muin, muid, mnick, mcard in rows:
                uin = _b2s(muin)
                uid = _b2s(muid)
                nick = _b2s(mnick)
                card = _b2s(mcard)
                members.append(
                    {
                        "uin": uin,
                        "uid": uid,
                        "display_name": card or nick or uin,
                        "nick_name": nick,
                        "group_card": card,
                    }
                )
            return {"chat_id": gcode, "name": gname, "member_count": len(members), "members": members}
        finally:
            self._close_dbs(vfs, mconn, pconn, gconn)

