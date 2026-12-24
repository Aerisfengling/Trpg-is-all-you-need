r"""=============================================================================
【通用跑团大格式 Log 解析器】(`backend/log_importer.py`)
=============================================================================
供「板块二 · 染色导出 (`block2_render_routes.py`)」与「Replay 剧场工坊 (`backend/replay_studio/scene_emotion.py`)」
双端共用，杜绝两套重复解析逻辑！

支持 5 大主流格式：
  1. 工作台 / 海豹 Markdown 导出：`**昵称** \`20:21:37\`：正文`（支持单行与换行多行续接，绝不在时间戳冒号处截断）
  2. 海豹骰 `.txt/.md` 导出：`昵称(QQ号) 2026-04-12 20:21:37` + 多行正文
  3. QQ 直接复制两行式：`昵称(123456)  2026/4/12 20:21:37\n正文` 或 `昵称 20:21:37\n正文`
  4. 赵骰 / Dice!：`[2026-04-12 20:21:37] <昵称> 正文` 或 `<昵称>(QQ) 正文`
  5. 纯文本剧本：`角色：台词`（自动跳过 Markdown 元信息头、日期头、链接与纯时间戳）

精准过滤：
  - 彻底剥离 `# 标题`、`- **来源**：...`、`> **来源**：...`、`> **时间范围**：...`、`> **总计消息**：...`、
    `> **主要发言人**：...`、`## 📅 YYYY-MM-DD` 日期分隔行与 `---` 分隔线；
  - 自动剥离 `(QQ号)` / `(QQ:xxx)` 尾缀并解析群名片中的 HP/MP/SAN 等状态标签；
  - 支持多行续接合并、以及可选过滤场外括号 `(...)`/`（...）` 与 `.r/.st` 骰子指令。
"""

from __future__ import annotations

from datetime import datetime
import json
import re
from typing import Any

# Meta / Header lines that must NEVER be mistaken as speakers
_RE_HEADING = re.compile(r"^#{1,6}\s+")
_RE_DATE_HEADING = re.compile(r"^#{1,6}\s*(?:📅\s*)?(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)")
_RE_META_LINE = re.compile(
    r"^(?:>|[-*])\s*\*\*(?:来源|时间范围|总计消息|主要发言人|导出时间|群号|导出工具|统计)\*\*\s*[：:]"
)
_RE_QQ_EXPORT_META = re.compile(r"^(?:消息记录(?:\s*[：:]|\s*[（(][^）)]*[）)]|\s*$)|(?:消息分组|消息对象)\s*[：:])")
_RE_CQ_CODE = re.compile(r"\[CQ:([a-zA-Z0-9_-]+)(?:,([^\]]*))?\]")
_RE_HR = re.compile(r"^[-—=*_]{3,}$")


def clean_cq_codes(text: str) -> str:
    """Convert `[CQ:at,...]` to `@name`/`@qq` and strip all other QQ/OneBot CQ tags cleanly."""
    s = str(text or "")
    if "[CQ:" not in s:
        return s

    def _repl(m: re.Match[str]) -> str:
        ctype = (m.group(1) or "").lower()
        raw_params = m.group(2) or ""
        if ctype == "at":
            kv: dict[str, str] = {}
            for part in raw_params.split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    kv[k.strip().lower()] = v.strip()
            name = kv.get("name") or ""
            if name:
                return f"@{name}"
            qq = kv.get("qq") or ""
            if qq.lower() == "all":
                return "@全体成员"
            return f"@{qq}" if qq else ""
        return ""

    out = _RE_CQ_CODE.sub(_repl, s)
    out = "\n".join(re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in out.split("\n"))
    return out.strip()
_RE_MD_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\r\n]+)\)")
_RE_MD_IMG_ONLY = re.compile(r"^!\[[^\]]*\]\([^)]+\)$")


def _extract_md_images(raw_line: str) -> tuple[str, list[dict[str, str]]]:
    """Extract all `![alt](target)` image refs from a Markdown line and strip them from text."""
    found: list[dict[str, str]] = []
    if "![" not in raw_line:
        return raw_line, found

    def _repl(m: re.Match[str]) -> str:
        alt = (m.group(1) or "").strip()
        target = (m.group(2) or "").strip()
        if target.startswith("<") and ">" in target:
            target = target[1:target.index(">")].strip()
        else:
            # Strip optional trailing `"title"` or `'title'`
            target = re.sub(r"""\s+(?:"[^"]*"|'[^']*')\s*$""", "", target).strip()
        if target:
            found.append({"alt": alt, "path": target})
        return ""

    cleaned = _RE_MD_IMG.sub(_repl, raw_line)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, found

# Format 1: Studio / SealDice Markdown: `**Name** `20:21:37`：text` (text may be empty -> multiline continuation!)
_RE_FMT_STUDIO_MD = re.compile(
    r"^\*\*([^*\n]{1,60}?)\*\*\s*(?:`(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+)?(\d{1,2}:\d{2}(?::\d{2})?)`)?\s*[：:]\s*(.*)$"
)

# Format 2a: QQ Desktop native time-first header: `2026-12-21 20:01:02 Name(123456)`
_RE_FMT_QQ_TIME_FIRST = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+(\d{1,2}:\d{2}(?::\d{2})?)\s+([^\n]{1,64}?)(?:\((?:QQ[:：]?)?(\d{5,13})\)|<(\d{5,13})>)?\s*$"
)

# Format 2 & 3: QQ copy / SealDice 2-line header: `Name(123456) 2026-04-12 20:21:37` or `Name 20:21:37`
_RE_FMT_QQ_HEADER = re.compile(
    r"^([^\n]{1,64}?)\s*(?:\((?:QQ[:：]?)?(\d{5,13})\)|<(\d{5,13})>)?\s+(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+)?(\d{1,2}:\d{2}:\d{2}|\d{1,2}:\d{2})\s*$"
)

# Format 4: Dice! / ZhaoDice: `[2026-04-12 20:21:37] <Name> text` or `<Name> text`
_RE_FMT_DICE_ANGLE = re.compile(
    r"^(?:\[?(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+)?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s+)?<([^>\n]{1,50})>(?:\((?:QQ[:：]?)?\d{5,13}\))?\s*[：:]?\s*(.+)$"
)
_RE_DOCX_DECOR_LINE = re.compile(
    r"^(?:⚡\s*【状态变更】|✉\s*私聊暗线\s*·|💬\s*.+（共\s*\d+\s*条内置对话）)"
)

# Format 4b: Chinese bracket speaker: `【角色】台词` (excluding system/meta brackets)
_RE_FMT_BRACKET_SPK = re.compile(r"^【([^【】\n]{1,32})】\s*[：:]?\s*(.+)$")
_RE_FORBIDDEN_BRACKET_SPK = re.compile(
    r"^(?:系统|系统提示|提示|状态变更|公告|骰点|检定|场景|旁注|注|时间|地点|章节|第.{1,6}[幕章回节]|KP提示|GM提示|OOC|PL)$",
    re.IGNORECASE,
)

# Format 5: Plain `Speaker：Text` (carefully excluding timestamps, URLs, and meta prefixes)
_RE_FMT_PLAIN = re.compile(
    r"^(?:\*\*)?([^：:\[\]\n<>`]{1,36}?)(?:\*\*)?\s*[：:]\s*(.+)$"
)
_RE_FORBIDDEN_PLAIN_SPK = re.compile(
    r"^(?:https?|ftp|file|来源|时间范围|总计消息|主要发言人|导出时间|消息记录|消息分组|消息对象|备注|说明|📅|\d{1,2}|HR|HP|MP|SAN|IP|FP|SP|AC|PD|MD|伤害|命中|防御)$",
    re.IGNORECASE,
)

_RE_QQ_TAIL = re.compile(r"\s*[\(（](?:QQ[:：]?)?\d{5,13}[\)）]\s*$", re.IGNORECASE)
_RE_STAT_PAIR = re.compile(
    r"(?<![A-Za-z])(HP|MP|SAN|IP|FP|PD|MD|SP|AC)\s*[:：=]?\s*(-?\d+(?:/\d+)?)",
    re.IGNORECASE,
)
_RE_RAW_DICE_CMD = re.compile(r"^[.。]\s*(?:r|ra|rc|rd|rh|sc|st|sn|nn|log|bot|en|ti|li|set|pc|fuq?)\b", re.IGNORECASE)
_RE_DICE_BOT_NAME = re.compile(r"(?i)(?:^|[\s\[\(【（])(?:骰娘|海豹骰?|赵骰|塔骰|DiceBot|SealDice)(?:$|[\s\]\)】）\d_-])")


def _is_pure_ooc(text: str) -> bool:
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


def clean_speaker_and_extract_stats(raw_speaker: str) -> tuple[str, str, dict[str, str]]:
    """Return `(full_card_no_qq, clean_name, stats_dict)`."""
    s = re.sub(r"[*_`]", "", str(raw_speaker or "")).strip()
    s = _RE_QQ_TAIL.sub("", s).strip()
    stats: dict[str, str] = {}
    for m in _RE_STAT_PAIR.finditer(s):
        stats[m.group(1).upper()] = m.group(2)
    clean_name = _RE_STAT_PAIR.sub("", s)
    clean_name = re.sub(r"\s{2,}", " ", clean_name).strip(" -|｜:：")
    if not clean_name:
        clean_name = s or "旁白"
    return (s or clean_name, clean_name, stats)


def _build_time_str(cur_date: str, date_part: str | None, time_part: str | None) -> str:
    d = (date_part or "").strip().replace("/", "-")
    t = (time_part or "").strip()
    if d and t:
        return f"{d} {t}"
    if cur_date and t:
        return f"{cur_date} {t}"
    return t or cur_date


def _format_json_time(raw_t: Any) -> tuple[str, int]:
    """Convert Unix seconds/milliseconds or string timestamp into (`YYYY-MM-DD HH:MM:SS`, epoch_sec)."""
    if raw_t is None or raw_t == "":
        return ("", 0)
    if isinstance(raw_t, (int, float)):
        ts = float(raw_t)
        if ts >= 1e11:
            ts /= 1000.0
        try:
            return (datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), int(ts))
        except (OverflowError, OSError, ValueError):
            return ("", 0)
    s = str(raw_t).strip()
    if not s:
        return ("", 0)
    if s.isdigit():
        return _format_json_time(int(s))
    return (s.replace("/", "-"), 0)


def _extract_uin_str(item: dict[str, Any]) -> str:
    raw = str(item.get("IMUserId") or item.get("sender_uin") or item.get("uniformId") or "").strip()
    if not raw:
        return ""
    m = re.search(r"(\d{5,15})", raw)
    return m.group(1) if m else raw


def _try_parse_sealdice_json(
    raw_text: str,
    *,
    filter_ooc: bool = False,
    hide_raw_commands: bool = False,
) -> dict[str, Any] | None:
    """Parse SealDice standard JSON (`{"version": ..., "items": [...]}` or raw list `[...]`). Returns None if not a SealDice log JSON."""
    stripped = str(raw_text or "").lstrip("\ufeff").lstrip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        data = json.loads(stripped)
    except Exception:
        return None

    items: list[Any] | None = None
    detected_title = ""
    if isinstance(data, dict):
        cand = data.get("items")
        if isinstance(cand, list):
            items = cand
            detected_title = str(data.get("title") or data.get("name") or data.get("logName") or "").strip()
    elif isinstance(data, list):
        items = data

    if items is None:
        return None
    if items:
        valid_keys = ("message", "text", "nickname", "IMUserId", "sender_name")
        if not any(isinstance(it, dict) and any(k in it for k in valid_keys) for it in items[:20]):
            return None

    messages: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        raw_msg = str(it.get("message") if "message" in it else (it.get("text") or ""))
        text = clean_cq_codes(raw_msg.replace("\r\n", "\n").replace("\r", "\n")).strip()
        if not text:
            continue
        if filter_ooc and _is_pure_ooc(text):
            continue
        if hide_raw_commands and _RE_RAW_DICE_CMD.match(text):
            continue
        raw_spk = str(
            it.get("nickname")
            or it.get("sender_name")
            or it.get("name")
            or it.get("IMUserId")
            or "未知"
        ).strip()
        uin = _extract_uin_str(it)
        time_str, ts_sec = _format_json_time(it.get("time"))
        full_card, clean_name, stats = clean_speaker_and_extract_stats(raw_spk)
        msg_id = f"ext_{len(messages) + 1}"
        messages.append(
            {
                "msg_id": msg_id,
                "sender_name": full_card,
                "clean_name": clean_name,
                "sender_uin": uin,
                "sender_uid": "",
                "time": time_str,
                "time_str": time_str,
                "timestamp": ts_sec,
                "text": text,
                "stats": stats,
                "is_dice": bool(it.get("isDice") or it.get("is_dice")),
                "images": [],
                "files": [],
                "forward": None,
                "forwards": [],
                "is_self": False,
                "is_private_chat": False,
            }
        )

    speakers = list(dict.fromkeys(m["clean_name"] for m in messages))
    return {
        "title": detected_title or f"海豹JSON团记_{datetime.now().strftime('%m%d_%H%M')}",
        "messages": messages,
        "count": len(messages),
        "speakers": speakers,
    }


def parse_universal_trpg_log(
    raw_text: str,
    *,
    filter_ooc: bool = False,
    hide_raw_commands: bool = False,
) -> dict[str, Any]:
    """
    Parse any mainstream TRPG log (including SealDice standard JSON) into normalized message objects compatible with BOTH:
      - `ACTIVE_SESSION["messages"]` in Studio Block 2 (Coloring & 6-Format Export)
      - `Replay Studio` scene/emotion timeline builder
    """
    raw_text = str(raw_text or "").lstrip("\ufeff")
    json_parsed = _try_parse_sealdice_json(raw_text, filter_ooc=filter_ooc, hide_raw_commands=hide_raw_commands)
    if json_parsed is not None:
        return json_parsed

    lines = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    messages: list[dict[str, Any]] = []
    cur_date = ""
    pending_header: dict[str, Any] | None = None
    in_top_meta = True
    saw_structured_header = False
    detected_title = ""

    def flush_msg(
        *,
        raw_spk: str,
        qq_uin: str,
        time_str: str,
        body_lines: list[str],
        extra_md_meta: list[dict[str, str]] | None = None,
    ) -> None:
        cleaned_lines: list[str] = []
        md_meta: list[dict[str, str]] = []
        seen_paths: set[str] = set()

        def _add_meta(items: list[dict[str, str]]) -> None:
            for it in items:
                p = str(it.get("path") or "").strip()
                if p and p not in seen_paths:
                    seen_paths.add(p)
                    md_meta.append({"alt": str(it.get("alt") or "").strip(), "path": p})

        for ln_item in body_lines:
            if ln_item is None:
                continue
            cln, found_imgs = _extract_md_images(ln_item)
            if found_imgs:
                _add_meta(found_imgs)
            if cln:
                cleaned_lines.append(cln)
        if extra_md_meta:
            _add_meta(extra_md_meta)

        text = clean_cq_codes("\n".join(cleaned_lines)).strip()
        md_paths = [x["path"] for x in md_meta]
        if not text and not md_paths:
            return
        if filter_ooc and text and _is_pure_ooc(text) and not md_paths:
            return
        if hide_raw_commands and text and _RE_RAW_DICE_CMD.match(text) and not md_paths:
            return
        full_card, clean_name, stats = clean_speaker_and_extract_stats(raw_spk)
        msg_id = f"ext_{len(messages) + 1}"
        messages.append(
            {
                "msg_id": msg_id,
                "sender_name": full_card,
                "clean_name": clean_name,
                "sender_uin": qq_uin or "",
                "sender_uid": "",
                "time": time_str,
                "time_str": time_str,
                "timestamp": 0,
                "text": text,
                "stats": stats,
                "is_dice": bool(_RE_DICE_BOT_NAME.search(clean_name)),
                "images": [],
                "md_images": md_paths,
                "md_image_meta": md_meta,
                "files": [],
                "forward": None,
                "forwards": [],
                "is_self": False,
                "is_private_chat": False,
            }
        )

    def commit_pending() -> None:
        nonlocal pending_header
        if pending_header is not None:
            flush_msg(
                raw_spk=pending_header["speaker"],
                qq_uin=pending_header["uin"],
                time_str=pending_header["time_str"],
                body_lines=pending_header["lines"],
                extra_md_meta=pending_header.get("md_image_meta"),
            )
            pending_header = None

    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            # Blank line ends top meta or separates multiline blocks cleanly
            if pending_header is not None and (pending_header["lines"] or pending_header.get("md_image_meta")):
                commit_pending()
            continue

        # 1. Skip horizontal rules & decorative .docx banners
        if _RE_HR.match(ln) or _RE_DOCX_DECOR_LINE.match(ln):
            in_top_meta = False
            commit_pending()
            continue

        # 1b. Standalone Markdown image line(s) -> attach to pending or previous message (do NOT discard!)
        if "![" in ln:
            stripped_img_ln, line_img_meta = _extract_md_images(ln)
            if line_img_meta and not stripped_img_ln:
                in_top_meta = False
                if pending_header is not None:
                    pending_header.setdefault("md_image_meta", []).extend(line_img_meta)
                elif messages:
                    prev = messages[-1]
                    prev_meta = prev.setdefault("md_image_meta", [])
                    prev_paths = prev.setdefault("md_images", [])
                    for it in line_img_meta:
                        p = it["path"]
                        if p and p not in prev_paths:
                            prev_paths.append(p)
                            prev_meta.append(it)
                else:
                    flush_msg(raw_spk="旁白", qq_uin="", time_str=cur_date, body_lines=[], extra_md_meta=line_img_meta)
                continue

        # 2. Date heading (`## 📅 2026-04-12`) -> update current date, NEVER a speaker!
        md_date = _RE_DATE_HEADING.match(ln)
        if md_date:
            in_top_meta = False
            commit_pending()
            cur_date = md_date.group(1).replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "")
            continue

        # 3. Document title / other Markdown headings (`# 标题`) — never swallow dialogue lines starting with `# ` after a speaker header!
        if _RE_HEADING.match(ln) and pending_header is None:
            commit_pending()
            if not detected_title and ln.startswith("# "):
                detected_title = ln[2:].strip()
            continue

        # 4. Metadata lines (`> **来源**：...`, `消息分组：...`, top blockquotes) — allow quoted speaker lines like `> **GM**：台词`
        if _RE_META_LINE.match(ln) or _RE_QQ_EXPORT_META.match(ln):
            commit_pending()
            continue
        if ln.startswith(">"):
            unquoted = re.sub(r"^>\s*", "", ln).strip()
            if (
                _RE_FMT_STUDIO_MD.match(unquoted)
                or (_RE_FMT_BRACKET_SPK.match(unquoted) and not _RE_FORBIDDEN_BRACKET_SPK.match(_RE_FMT_BRACKET_SPK.match(unquoted).group(1).strip()))
                or (not in_top_meta and _RE_FMT_PLAIN.match(unquoted))
            ):
                ln = unquoted
                in_top_meta = False
            elif in_top_meta:
                continue

        in_top_meta = False

        # 5. Format 1: Studio / SealDice Markdown (`**Name** `20:21:37`：text`)
        m1 = _RE_FMT_STUDIO_MD.match(ln)
        if m1:
            commit_pending()
            spk = m1.group(1).strip()
            tstr = _build_time_str(cur_date, m1.group(2), m1.group(3))
            body = (m1.group(4) or "").strip()
            pending_header = {"speaker": spk, "uin": "", "time_str": tstr, "lines": [body] if body else []}
            saw_structured_header = True
            continue

        # 5b. Format 2a: QQ Desktop native time-first header (`2026-12-21 20:01:02 Name(123456)`)
        m2a = _RE_FMT_QQ_TIME_FIRST.match(ln)
        if m2a:
            commit_pending()
            tstr = _build_time_str(cur_date, m2a.group(1), m2a.group(2))
            spk = m2a.group(3).strip()
            uin = m2a.group(4) or m2a.group(5) or ""
            pending_header = {"speaker": spk, "uin": uin, "time_str": tstr, "lines": []}
            saw_structured_header = True
            continue

        # 6. Format 2 & 3: QQ copy / SealDice 2-line header (`Name(123456) 2026-04-12 20:21:37`)
        m2 = _RE_FMT_QQ_HEADER.match(ln)
        if m2:
            commit_pending()
            spk = m2.group(1).strip()
            uin = m2.group(2) or m2.group(3) or ""
            tstr = _build_time_str(cur_date, m2.group(4), m2.group(5))
            pending_header = {"speaker": spk, "uin": uin, "time_str": tstr, "lines": []}
            saw_structured_header = True
            continue

        # 7. Format 4: Dice! / ZhaoDice (`[20:21:37] <Name> text`)
        m4 = _RE_FMT_DICE_ANGLE.match(ln)
        if m4:
            commit_pending()
            tstr = _build_time_str(cur_date, m4.group(1), m4.group(2))
            spk = m4.group(3).strip()
            body = m4.group(4).strip()
            flush_msg(raw_spk=spk, qq_uin="", time_str=tstr, body_lines=[body])
            saw_structured_header = True
            continue

        # 8. Multiline continuation of an active Studio/QQ/Dice message
        if pending_header is not None:
            pending_header["lines"].append(ln)
            continue

        # 8b. Format 4b: Chinese bracket speaker (`【角色】台词`, excluding system/meta brackets)
        mb = _RE_FMT_BRACKET_SPK.match(ln)
        if mb:
            cand_spk = mb.group(1).strip()
            cand_body = mb.group(2).strip()
            if not _RE_FORBIDDEN_BRACKET_SPK.match(cand_spk) and not cand_spk.isdigit():
                flush_msg(raw_spk=cand_spk, qq_uin="", time_str=cur_date, body_lines=[cand_body])
                continue

        # 9. Format 5: Plain `Speaker：Text` (when not inside a structured header block and not pure OOC parens)
        m5 = None if _is_pure_ooc(ln) else _RE_FMT_PLAIN.match(ln)
        if m5:
            cand_spk = m5.group(1).strip()
            cand_body = m5.group(2).strip()
            if (
                not _RE_FORBIDDEN_PLAIN_SPK.match(cand_spk)
                and not cand_spk.isdigit()
                and not (saw_structured_header and re.fullmatch(r"[A-Z0-9_]{1,4}", cand_spk))
            ):
                flush_msg(raw_spk=cand_spk, qq_uin="", time_str=cur_date, body_lines=[cand_body])
                continue

        # Fallback: attach to previous message or emit as narrator (strip inline MD images cleanly)
        if messages:
            fb_txt, fb_imgs = _extract_md_images(ln)
            if fb_imgs:
                prev = messages[-1]
                prev_meta = prev.setdefault("md_image_meta", [])
                prev_paths = prev.setdefault("md_images", [])
                for it in fb_imgs:
                    p = it["path"]
                    if p and p not in prev_paths:
                        prev_paths.append(p)
                        prev_meta.append(it)
            if fb_txt:
                fb_txt = clean_cq_codes(fb_txt)
            if fb_txt:
                messages[-1]["text"] = (messages[-1]["text"] + "\n" + fb_txt).strip()
        else:
            flush_msg(raw_spk="旁白", qq_uin="", time_str=cur_date, body_lines=[ln])

    commit_pending()

    # Collect unique speakers
    speakers = list(dict.fromkeys(m["clean_name"] for m in messages))
    return {
        "title": detected_title or f"外部导入团记_{datetime.now().strftime('%m%d_%H%M')}",
        "messages": messages,
        "count": len(messages),
        "speakers": speakers,
    }
