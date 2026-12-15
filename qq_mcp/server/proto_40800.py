"""Pure-Python protobuf wire decoder for QQNT `40800` MsgBody payloads (with full image/file/emoji/forward extraction)."""

from __future__ import annotations

import re
from typing import Any

_CTRL_BYTES_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def read_varint(buf: bytes, idx: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while idx < n:
        b = buf[idx]
        idx += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, idx
        shift += 7
        if shift > 70:
            raise ValueError("varint overflow")
    raise ValueError("truncated varint")


def parse_wire(buf: bytes) -> list[tuple[int, int, Any]]:
    idx = 0
    n = len(buf)
    out: list[tuple[int, int, Any]] = []
    while idx < n:
        tag, idx = read_varint(buf, idx)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            val, idx = read_varint(buf, idx)
        elif wt == 2:
            ln, idx = read_varint(buf, idx)
            if idx + ln > n:
                break
            val = buf[idx : idx + ln]
            idx += ln
        elif wt == 5:
            if idx + 4 > n:
                break
            val = buf[idx : idx + 4]
            idx += 4
        elif wt == 1:
            if idx + 8 > n:
                break
            val = buf[idx : idx + 8]
            idx += 8
        else:
            break
        out.append((fn, wt, val))
    return out


_XML_TEXT_RE = re.compile(r'<(?:title|summary|des|prompt)[^>]*>([^<]+)</(?:title|summary|des|prompt)>', re.IGNORECASE)
_XML_TITLE_TAG_RE = re.compile(r'<title[^>]*>([^<]+)</title>', re.IGNORECASE)
_XML_SUMMARY_TAG_RE = re.compile(r'<summary[^>]*>([^<]+)</summary>', re.IGNORECASE)
_XML_TSUM_ATTR_RE = re.compile(r'\btSum="(\d+)"', re.IGNORECASE)


def _extract_xml_forward_meta(xml_s: str) -> dict[str, Any]:
    """Parse QQNT `48602` (`ctype == 16` viewMultiMsg) XML card into title, preview lines, summary, and count."""
    titles = [html_unescape(t.strip()) for t in _XML_TITLE_TAG_RE.findall(xml_s) if t.strip()]
    summaries = [html_unescape(s.strip()) for s in _XML_SUMMARY_TAG_RE.findall(xml_s) if s.strip()]
    m_sum = _XML_TSUM_ATTR_RE.search(xml_s)
    card_title = titles[0] if titles else "合并转发的聊天记录"
    preview_lines = titles[1:] if len(titles) > 1 else []
    summary_txt = summaries[0] if summaries else ""
    total_count = int(m_sum.group(1)) if m_sum else len(preview_lines)
    return {
        "title": card_title,
        "preview_lines": preview_lines,
        "summary": summary_txt or (f"查看{total_count}条转发消息" if total_count else "查看转发消息"),
        "count": total_count,
    }


def html_unescape(s: str) -> str:
    return (
        s.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )


def _extract_forward_preview(fields: dict[int, list[tuple[int, Any]]]) -> str:
    """Extract human-readable title or Ark card prompt from `47901`."""
    import json as _json

    raw_47901 = b""
    for swt, sv in fields.get(47901, ()):
        if swt == 2:
            raw_47901 = bytes(sv)
            break
    if raw_47901:
        s_json = raw_47901.decode("utf-8", errors="ignore").strip()
        if s_json.startswith("{"):
            try:
                obj = _json.loads(s_json)
                prompt = str(obj.get("prompt") or "").strip()
                app_name = str(obj.get("app") or "")
                if app_name == "com.tencent.multimsg":
                    detail = ((obj.get("meta") or {}).get("detail") or {})
                    news = [str(n.get("text") or "").strip() for n in (detail.get("news") or []) if isinstance(n, dict) and n.get("text")]
                    src = str(detail.get("source") or prompt or "群聊的聊天记录").strip()
                    if news:
                        return f"[合并转发: {src} | " + " | ".join(news[:5]) + "]"
                    return f"[合并转发: {src}]"
                if prompt:
                    return prompt if prompt.startswith("[") else f"[卡片: {prompt}]"
            except Exception:
                pass

    snippets: list[str] = []
    for k in sorted(fields):
        if k < 47900 or k > 47999:
            continue
        for swt, sv in fields[k]:
            if swt != 2:
                continue
            raw_s = bytes(sv).decode("utf-8", errors="ignore").strip()
            if not raw_s:
                continue
            xml_hits = [m.strip() for m in _XML_TEXT_RE.findall(raw_s) if m.strip()]
            if xml_hits:
                for h in xml_hits:
                    if h not in snippets:
                        snippets.append(h)
            elif len(raw_s) <= 200 and all(c.isprintable() or c in "\r\n\t" for c in raw_s):
                if raw_s not in snippets:
                    snippets.append(raw_s)
    if snippets:
        return "[合并转发: " + " | ".join(snippets[:6]) + "]"
    return "[卡片消息]"


def decode_40800(blob: bytes | None) -> dict[str, Any]:
    """Decode QQNT `40800` MsgBody protobuf into text, @mentions, reply targets, images, and files."""
    if not blob:
        return {
            "text": "",
            "mentions": [],
            "reply": None,
            "content_types": [],
            "images": [],
            "files": [],
            "forward_meta": None,
        }
    raw = bytes(blob)
    try:
        top = parse_wire(raw)
    except Exception:
        return {
            "text": "",
            "mentions": [],
            "reply": None,
            "content_types": [],
            "images": [],
            "files": [],
            "forward_meta": None,
        }

    parts: list[str] = []
    mentions: list[dict[str, str]] = []
    seen_mentions: set[tuple[str, str]] = set()
    reply_info: dict[str, str] | None = None
    ctypes_seen: list[int] = []
    images: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    forward_meta: dict[str, Any] | None = None

    for fn, wt, val in top:
        if fn != 40800 or wt != 2:
            continue
        try:
            sub = parse_wire(val)
        except Exception:
            continue
        fields: dict[int, list[tuple[int, Any]]] = {}
        for sfn, swt, sv in sub:
            fields.setdefault(sfn, []).append((swt, sv))

        def _first_int(k: int) -> int:
            for swt, sv in fields.get(k, ()):
                if swt == 0:
                    return int(sv)
            return 0

        def _first_bytes(k: int) -> bytes:
            for swt, sv in fields.get(k, ()):
                if swt == 2:
                    return bytes(sv)
            return b""

        def _first_str(k: int) -> str:
            b = _first_bytes(k)
            if not b:
                return ""
            return _CTRL_BYTES_RE.sub("", b.decode("utf-8", errors="replace")).strip()

        def _first_clean_utf8(k: int) -> str:
            b = _first_bytes(k)
            if not b or any(c < 32 and c not in (9, 10, 13) for c in b):
                return ""
            try:
                s = b.decode("utf-8").strip()
            except UnicodeDecodeError:
                return ""
            return s if len(s) <= 80 else ""

        ctype = _first_int(45002)
        if ctype > 0:
            ctypes_seen.append(ctype)

        if ctype == 1:
            txt = _first_str(45101)
            attr = _first_int(45102)
            if attr == 2:
                m_uin = _first_int(45103)
                m_uid = _first_str(45105)
                m_name = txt.lstrip("@").strip()
                key = (str(m_uin or ""), m_uid)
                if (m_uin or m_uid) and key not in seen_mentions:
                    seen_mentions.add(key)
                    mentions.append(
                        {
                            "uin": str(m_uin) if m_uin > 0 else "",
                            "uid": m_uid,
                            "name": m_name,
                        }
                    )
            if txt:
                parts.append(txt)
        elif ctype == 2:
            md5_raw = _first_bytes(45406)
            md5_hex = md5_raw.hex() if len(md5_raw) == 16 else ""
            fname = _first_str(45402)
            if not md5_hex and fname and len(fname) >= 32:
                cand = fname.split(".", 1)[0].lower()
                if len(cand) == 32 and all(c in "0123456789abcdef" for c in cand):
                    md5_hex = cand
            fsize = _first_int(45405)
            width = _first_int(45411)
            height = _first_int(45412)
            exp_path = _first_str(45403)
            thumb_hint = _first_str(45954)
            dl_path = _first_str(45802) or _first_str(45803)
            dl_host = _first_str(45816)
            remote_url = f"https://{dl_host}{dl_path}" if (dl_host and dl_path.startswith("/")) else ""
            summary_alt = _first_clean_utf8(45424)

            idx_img = len(images) + 1
            images.append(
                {
                    "index": idx_img,
                    "md5": md5_hex,
                    "file_name": fname,
                    "file_size": fsize,
                    "width": width,
                    "height": height,
                    "explicit_path": exp_path,
                    "thumb_hint": thumb_hint,
                    "remote_url": remote_url,
                    "summary": summary_alt,
                }
            )
            dim_tag = f" {width}x{height}" if (width and height) else ""
            alt_tag = f" {summary_alt}" if summary_alt else ""
            parts.append(f"[图片#{idx_img}{dim_tag}{alt_tag}]")
        elif ctype in (3, 5):
            fnm = _first_str(45402)
            fsize = _first_int(45405)
            fpath = _first_str(45403)
            fthumb = _first_str(45954)
            md5_b = _first_bytes(45406)
            kind_label = "视频" if ctype == 5 else "文件"
            files.append(
                {
                    "kind": "video" if ctype == 5 else "file",
                    "file_name": fnm,
                    "file_size": fsize,
                    "md5": md5_b.hex() if len(md5_b) == 16 else "",
                    "explicit_path": fpath,
                    "thumb_hint": fthumb,
                }
            )
            parts.append(f"[{kind_label}:{fnm}]" if fnm else f"[{kind_label}]")
        elif ctype == 4:
            ptt_txt = _first_str(45908) or _first_str(45402)
            parts.append(f"[语音:{ptt_txt}]" if ptt_txt else "[语音]")
        elif ctype == 6:
            face_text = _first_str(47602)
            md5_raw = _first_bytes(45406)
            fname = _first_str(45402)
            if md5_raw or fname:
                idx_img = len(images) + 1
                images.append(
                    {
                        "index": idx_img,
                        "md5": md5_raw.hex() if len(md5_raw) == 16 else "",
                        "file_name": fname,
                        "file_size": _first_int(45405),
                        "width": _first_int(45411),
                        "height": _first_int(45412),
                        "explicit_path": _first_str(45403),
                        "thumb_hint": _first_str(45954),
                        "remote_url": "",
                        "summary": face_text or "商城表情",
                    }
                )
                parts.append(f"[表情图#{idx_img}:{face_text or fname}]")
            else:
                parts.append(face_text if face_text else "[表情]")
        elif ctype == 7:
            q_uid = _first_str(40020)
            q_name = _first_str(47421)
            q_summary = _first_str(47413)
            q_uin_raw = _first_int(47403)
            q_ts_alt = _first_int(47404)
            q_uin = str(q_uin_raw) if (q_ts_alt > 0 and 10_000 <= q_uin_raw < 10_000_000_000) else ""
            if not q_uid and 47710 in fields:
                for swt, sv in fields[47710]:
                    if swt == 2:
                        try:
                            for rfn, rwt, rval in parse_wire(sv):
                                if rfn == 40020 and rwt == 2:
                                    q_uid = bytes(rval).decode("utf-8", errors="replace").strip()
                                    break
                        except Exception:
                            pass
            if q_uid or q_uin or q_name or q_summary:
                reply_info = {"uid": q_uid, "uin": q_uin, "name": q_name, "summary": q_summary}
        elif ctype == 8 or 48153 in fields:
            parts.append(_first_str(48153) or "[通话]")
        elif ctype == 16 or 48602 in fields:
            xml_s = _first_str(48602)
            resid = _first_str(48601)
            fname_id = _first_str(48603)
            meta = _extract_xml_forward_meta(xml_s) if xml_s else {
                "title": "合并转发的聊天记录",
                "preview_lines": [],
                "summary": "查看转发消息",
                "count": 0,
            }
            meta["resid"] = resid
            meta["file_name_id"] = fname_id
            forward_meta = meta
            cnt_tag = f" ({meta['count']}条)" if meta.get("count") else ""
            parts.append(f"[合并转发: {meta['title']}{cnt_tag}]")
        elif 47901 in fields:
            parts.append(_extract_forward_preview(fields))
        elif 45851 in fields:
            parts.append("[位置]")
        elif 80900 in fields:
            sys_txt = _first_str(80900)
            if sys_txt:
                parts.append(sys_txt)
        else:
            txt = _first_str(45101)
            if txt:
                parts.append(txt)

    text = "".join(parts).strip()
    if not text and reply_info:
        text = "[回复]"
    return {
        "text": text,
        "mentions": mentions,
        "reply": reply_info,
        "content_types": ctypes_seen,
        "images": images,
        "files": files,
        "forward_meta": forward_meta,
    }


def decode_40900_forward_items(blob_40900: bytes | None, depth: int = 0) -> list[dict[str, Any]]:
    """Decode embedded merged-forward sub-messages stored in QQNT column `40900` (supports nesting)."""
    if not blob_40900 or depth > 3:
        return []
    try:
        entries = parse_wire(bytes(blob_40900))
    except Exception:
        return []

    items: list[dict[str, Any]] = []
    for fn, wt, val in entries:
        if fn != 40900 or wt != 2:
            continue
        try:
            sub = parse_wire(val)
        except Exception:
            continue

        s_mid = 0
        s_mtype = 0
        s_uid = ""
        s_uin = ""
        s_ts = 0
        s_nick = ""
        s_card = ""
        raw_40800_chunks: list[bytes] = []
        nested_40900_chunks: list[bytes] = []

        for sfn, swt, sv in sub:
            if sfn == 40001 and swt == 0:
                s_mid = int(sv)
            elif sfn == 40011 and swt == 0 and s_mtype == 0:
                s_mtype = int(sv)
            elif sfn == 40020 and swt == 2:
                s_uid = bytes(sv).decode("utf-8", errors="replace").strip()
            elif sfn == 40033 and swt == 0 and int(sv) > 0:
                s_uin = str(int(sv))
            elif sfn == 40050 and swt == 0:
                s_ts = int(sv)
            elif sfn == 40090 and swt == 2:
                s_nick = bytes(sv).decode("utf-8", errors="replace").strip()
            elif sfn == 40093 and swt == 2:
                s_card = bytes(sv).decode("utf-8", errors="replace").strip()
            elif sfn == 40800 and swt == 2:
                # Re-wrap field 40800 (tag = (40800 << 3) | 2 = 326402 -> varint \x82\xf6\x13)
                b_chunk = bytes(sv)
                raw_40800_chunks.append(_encode_len_field(40800, b_chunk))
            elif sfn == 40900 and swt == 2:
                nested_40900_chunks.append(_encode_len_field(40900, bytes(sv)))

        dec = decode_40800(b"".join(raw_40800_chunks)) if raw_40800_chunks else {
            "text": "",
            "images": [],
            "files": [],
            "reply": None,
            "content_types": [],
            "forward_meta": None,
        }
        nested_fwds: list[dict[str, Any]] = []
        if (dec.get("forward_meta") is not None or 16 in (dec.get("content_types") or [])) and nested_40900_chunks:
            nested_fwds = decode_40900_forward_items(b"".join(nested_40900_chunks), depth=depth + 1)

        items.append(
            {
                "msg_id": str(s_mid) if s_mid else "",
                "msg_type": s_mtype,
                "create_time": s_ts,
                "sender_uid": s_uid,
                "sender_uin": s_uin,
                "sender_name": s_card or s_nick or s_uin or s_uid or "群成员",
                "decoded": dec,
                "nested_forward_items": nested_fwds,
            }
        )
    return items


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    v = int(val)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _encode_len_field(field_no: int, payload: bytes) -> bytes:
    tag = (field_no << 3) | 2
    return _encode_varint(tag) + _encode_varint(len(payload)) + payload
