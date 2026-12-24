"""=============================================================================
【板块二 · BLOCK 2】角色染色预览与多格式双版导出路由模块 (`block2_render_routes.py`)
=============================================================================
职责边界：
  1. 按 QQ 群持久化读取与保存角色专属配色、免过滤白名单、排版偏好 (`/api/profiles/{chat_id}`)
  2. 实时生成角色染色、场外括号过滤、合并转发折叠卡片与血条变动条预览 (`/api/log/render-preview`)
  3. 离线归档图片（魔数还原 `.gif` 动图）并一键导出：
     - 双版本 Markdown（`_有括号有图.md` + `_无括号有图.md`）
     - 单文件离线动图彩色网页（`_动图彩色版.html`）
     - Word 多部件排版文档（`_染色排版.doc`）
     - 海豹染色器兼容文本（`_海豹标准格式.txt`）(`/api/log/export`)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import gc
from pathlib import Path
import re
import tempfile
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from backend.log_importer import parse_universal_trpg_log
from backend.log_renderer import (
    archive_session_images,
    assign_speaker_colors,
    is_dice_bot_message,
    is_raw_dice_command_line,
    normalize_chinese_punctuation,
    render_html_file_to_pdf_file_async,
    render_replay_xlsx_bytes,
    render_rich_html_log,
    write_rich_html_log_to_file,
    write_word_docx_to_file,
)
from backend.logger_setup import get_block_logger
from backend.worker_supervisor import WORKER_SUPERVISOR
from backend.state import (
    ACTIVE_SESSION,
    PROFILES_FILE,
    QQ_STORE,
    WORKSPACE_DIR,
    load_json_file,
    save_json_file,
)
from backend.window_guard import build_dice_regex, load_studio_settings

log = get_block_logger("block2")


def format_markdown_dual_lines(
    messages: list[dict[str, Any]],
    status_events_by_msgid: dict[str, dict[str, Any]],
    *,
    target_mode: str,
    exempt_tokens: list[str],
    speaker_style: str,
    inject_status_events: bool,
    img_path_map: dict[str, str],
    hide_raw_commands: bool = False,
    hide_dice_bot: bool = False,
    hide_timestamps: bool = False,
    hide_qq_uin: bool = True,
    normalize_cn_punct: bool = False,
    include_private_whispers: bool = True,
    suppress_unmapped_file_links: bool = False,
) -> tuple[int, str]:
    """Render Markdown log lines with offline image links (`![](../assets/xxx.gif)`), whisper cards & collapsible forward dialogs."""
    kept_count = 0
    emitted_ev: set[str] = set()
    out_lines: list[str] = []
    has_mixed_whisper = any(not m.get("is_private_chat") for m in messages) and any(bool(m.get("is_private_chat")) for m in messages)

    def _with_qq_uin(name_s: str, msg_obj: dict[str, Any]) -> str:
        if hide_qq_uin:
            return name_s
        u_s = str(msg_obj.get("sender_uin") or "").strip()
        return f"{name_s}(QQ:{u_s})" if u_s else name_s

    def html_esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def _render_md_forward(fwd: dict[str, Any], depth: int = 0) -> str:
        if depth >= 4:
            return "> *(嵌套转发层级过深，已省略)*"
        f_title = html_esc(str(fwd.get("title") or "合并转发的聊天记录"))
        f_msgs = fwd.get("messages") or []
        f_prev = fwd.get("preview_lines") or []
        f_cnt = int(fwd.get("count") or len(f_msgs) or len(f_prev))
        prefix = "> " * (depth + 1)
        sub_blocks: list[str] = [
            f"<details>\n<summary>💬 <b>{f_title}</b>（点击展开查看 {f_cnt} 条内置对话）</summary>\n"
        ]
        if f_msgs:
            for sm in f_msgs:
                sf_name = sm.get("sender_name") or sm.get("sender_uin") or "群成员"
                sb_name, _ = QQ_STORE._parse_trpg_status_card(sf_name)
                s_disp = _with_qq_uin((sb_name or sf_name) if speaker_style == "clean_name" else sf_name, sm)
                s_imgs = sm.get("images") or []
                s_nested_fwd = sm.get("forward")
                s_has_nested = isinstance(s_nested_fwd, dict) and bool(s_nested_fwd.get("messages") or s_nested_fwd.get("preview_lines"))
                s_raw_txt = sm.get("text") or ""
                if hide_dice_bot and is_dice_bot_message(sm, sb_name or sf_name):
                    continue
                if hide_raw_commands and not s_imgs and not s_has_nested and is_raw_dice_command_line(s_raw_txt):
                    continue
                if target_mode == "ic_only" and not s_imgs and not s_has_nested and QQ_STORE._is_ooc_line(s_raw_txt):
                    continue
                s_hms = (sm.get("time") or "").split(" ")[-1]
                s_ts_md = "" if hide_timestamps else f"`{s_hms}` "
                s_txt = re.sub(r"\[(?:图片|表情图)#\d+[^\]]*\]", "", s_raw_txt)
                if s_has_nested:
                    s_txt = re.sub(r"\[合并转发[^\]]*\]", "", s_txt)
                s_txt = s_txt.strip()
                if normalize_cn_punct:
                    s_txt = normalize_chinese_punctuation(s_txt)
                if s_txt or not s_has_nested:
                    sub_blocks.append(f"{prefix}{s_ts_md}**{s_disp}**: {s_txt}")
                for sim in s_imgs:
                    slp = str(sim.get("local_path") or "").strip()
                    srel = img_path_map.get(slp)
                    if srel:
                        sub_blocks.append(f"{prefix}![内置对话图片]({srel})")
                    elif slp and not suppress_unmapped_file_links:
                        sub_blocks.append(f"{prefix}![内置对话图片](file:///{slp.replace(chr(92), '/')})")
                if s_has_nested:
                    sub_blocks.append(_render_md_forward(s_nested_fwd, depth + 1))
        else:
            for pl in f_prev:
                pl_txt = normalize_chinese_punctuation(str(pl)) if normalize_cn_punct else str(pl)
                sub_blocks.append(f"{prefix}{pl_txt}")
        sub_blocks.append("\n</details>")
        return "\n".join(sub_blocks)

    for m in messages:
        if m.get("is_private_chat") and not include_private_whispers:
            continue
        mid_s = str(m.get("msg_id") or "")
        ev = status_events_by_msgid.get(mid_s)
        txt = m.get("text") or ""
        imgs = m.get("images") or []
        fls = m.get("files") or []
        fwd = m.get("forward")
        has_fwd = isinstance(fwd, dict)
        full_sname = m.get("sender_name") or m.get("sender_uin") or "未知"
        base_sname, _ = QQ_STORE._parse_trpg_status_card(full_sname)
        clean_sname = base_sname or full_sname

        if inject_status_events and ev is not None and mid_s not in emitted_ev:
            emitted_ev.add(mid_s)
            d_str = "，".join(ev["deltas"]) if ev["deltas"] else f"名片变更为 `{ev['new_card']}`"
            ev_ts_md = "" if hide_timestamps else f" `{ev['time']}`"
            out_lines.append(f"> ⚡ **【状态变更】{ev['character']}**{ev_ts_md}：{d_str}")

        if hide_dice_bot and is_dice_bot_message(m, clean_sname):
            continue
        if hide_raw_commands and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
            continue

        is_ex = QQ_STORE._is_sender_exempt(m, clean_sname, exempt_tokens)
        is_ooc = QQ_STORE._is_ooc_line(txt) if not has_fwd else False
        if target_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
            continue
        if target_mode == "media_only" and not imgs and not fls and not has_fwd:
            continue

        kept_count += 1
        disp_spk = _with_qq_uin(clean_sname if speaker_style == "clean_name" else full_sname, m)
        clean_txt = re.sub(r"\[(?:图片|表情图)#\d+[^\]]*\]", "", txt)
        if has_fwd:
            clean_txt = re.sub(r"\[合并转发[^\]]*\]", "", clean_txt)
        clean_txt = clean_txt.strip()
        if normalize_cn_punct:
            clean_txt = normalize_chinese_punctuation(clean_txt)
        if clean_txt.count("```") % 2 == 1:
            clean_txt = clean_txt + "\n```"
        q_info = m.get("quoted")
        q_prefix = f"*(回复 {q_info.get('sender','')}: {str(q_info.get('text',''))[:36]})* " if isinstance(q_info, dict) else ""

        hms = str(m.get("time") or "").split(" ")[-1]
        ts_prefix = "" if hide_timestamps else f"`{hms}` "
        if m.get("is_private_chat") and has_mixed_whisper:
            whisper_body = clean_txt.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n> ")
            out_lines.append(f"> ✉️ **【私聊暗线 · {m.get('source_chat_name','秘密通讯')}】** {ts_prefix}**{disp_spk}**: {q_prefix}{whisper_body}")
        elif is_ooc and clean_txt:
            norm_ooc = clean_txt.replace("\r\n", "\n").replace("\r", "\n")
            if "\n" in norm_ooc:
                ooc_fmt = "<br>".join(f"*{seg}*" if seg.strip() else "" for seg in norm_ooc.split("\n"))
            else:
                ooc_fmt = f"*{norm_ooc}*"
            out_lines.append(f"{ts_prefix}**{disp_spk}**: {q_prefix}{ooc_fmt}")
        else:
            out_lines.append(f"{ts_prefix}**{disp_spk}**: {q_prefix}{clean_txt}")

        for im in imgs:
            lp = str(im.get("local_path") or "").strip()
            rel_img = img_path_map.get(lp)
            if rel_img:
                out_lines.append(f"  ![群图片]({rel_img})")
            elif lp:
                if not suppress_unmapped_file_links:
                    out_lines.append(f"  ![群图片](file:///{lp.replace(chr(92), '/')})")
            else:
                out_lines.append("  `[未缓存图片]`")

        if has_fwd:
            out_lines.append(_render_md_forward(fwd))

    return kept_count, "\n\n".join(out_lines)


async def api_profile_get(request: Request) -> JSONResponse:
    chat_id = request.path_params["chat_id"]
    all_profiles = load_json_file(PROFILES_FILE, {})
    prof = all_profiles.get(chat_id)
    if not prof and "," in chat_id:
        merged_colors: dict[str, str] = {}
        for sub_id in [x.strip() for x in chat_id.split(",") if x.strip()]:
            sub_p = all_profiles.get(sub_id)
            if isinstance(sub_p, dict) and isinstance(sub_p.get("speaker_colors"), dict):
                for sk, sv in sub_p["speaker_colors"].items():
                    if sv and sk not in merged_colors:
                        merged_colors[sk] = sv
        prof = {
            "speaker_colors": merged_colors,
            "unfiltered_senders": ["self"],
            "speaker_style": "clean_name",
            "inject_status_events": True,
            "dark_theme": False,
            "hide_timestamps": False,
            "hide_qq_uin": True,
        }
    if not prof:
        prof = {
            "speaker_colors": {},
            "unfiltered_senders": ["self"],
            "speaker_style": "clean_name",
            "inject_status_events": True,
            "dark_theme": False,
            "hide_timestamps": False,
            "hide_qq_uin": True,
        }
    else:
        prof = dict(prof)
    if ACTIVE_SESSION["loaded"]:
        prof["speaker_colors"] = assign_speaker_colors(
            list(ACTIVE_SESSION["speakers"].keys()),
            prof.get("speaker_colors") or {},
        )
    return JSONResponse({"ok": True, "chat_id": chat_id, "profile": prof})


async def api_profile_save(request: Request) -> JSONResponse:
    chat_id = request.path_params["chat_id"]
    body = await request.json()
    from backend.log_renderer import _sanitize_hex_color

    raw_cols = body.get("speaker_colors")
    if isinstance(raw_cols, dict):
        sanitized_cols: dict[str, str] = {}
        for k, v in raw_cols.items():
            clean_c = _sanitize_hex_color(v, "")
            if clean_c:
                sanitized_cols[str(k)] = clean_c
        body = dict(body)
        body["speaker_colors"] = sanitized_cols
    all_profiles = load_json_file(PROFILES_FILE, {})
    all_profiles[chat_id] = body
    save_json_file(PROFILES_FILE, all_profiles)
    log.info("已保存群聊染色与过滤配置: chat_id=%s (%d 名角色色值)", chat_id, len(body.get("speaker_colors") or {}))
    return JSONResponse({"ok": True, "chat_id": chat_id})


def _parse_exempt_tokens(raw_ex: Any) -> list[str]:
    """Safely normalize `unfiltered_senders` from str/list/tuple/set without raising on malformed payloads."""
    if raw_ex is None:
        return ["self"]
    if isinstance(raw_ex, str):
        return [x.strip().lower() for x in raw_ex.split(",") if x.strip()]
    if isinstance(raw_ex, (list, tuple, set)):
        return [
            str(x).strip().lower()
            for x in raw_ex
            if not isinstance(x, (dict, list, tuple, set)) and str(x).strip()
        ]
    return ["self"]


async def api_log_render_preview(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": False, "error": "尚未加载群聊 Log，请先在板块一拉取群记录"}, status_code=400)
    body = await request.json()
    filter_mode = str(body.get("filter_mode") or "all")
    exempt_tokens = _parse_exempt_tokens(body.get("unfiltered_senders"))

    saved_colors = body.get("speaker_colors") if isinstance(body.get("speaker_colors"), dict) else {}
    colors = assign_speaker_colors(list(ACTIVE_SESSION["speakers"].keys()), saved_colors)
    speaker_style = str(body.get("speaker_style") or "clean_name")
    inject_status = bool(body.get("inject_status_events", True))
    studio_st = load_studio_settings()
    dark_theme = bool(body.get("dark_theme", studio_st.get("theme_mode") == "dark"))
    warm_theme = (not dark_theme) and bool(body.get("warm_theme", studio_st.get("theme_mode") == "warm"))
    expand_forwards = bool(body.get("expand_forwards", False))
    hide_raw_cmds = bool(body.get("hide_raw_commands", False))
    hide_dice_bot = bool(body.get("hide_dice_bot", False))
    hide_timestamps = bool(body.get("hide_timestamps", False))
    hide_qq_uin = bool(body.get("hide_qq_uin", True))
    dice_badges = bool(body.get("highlight_dice_badges", True))
    norm_punct = bool(body.get("normalize_cn_punct", False))
    inc_whispers = bool(body.get("include_private_whispers", True))

    msgs = ACTIVE_SESSION["messages"]
    html_str = render_rich_html_log(
        title=f"{ACTIVE_SESSION['chat_name']} ({ACTIVE_SESSION['period_label']})",
        messages=msgs,
        status_events_by_msgid=ACTIVE_SESSION["status_events_by_msgid"],
        speaker_colors=colors,
        parse_card_fn=QQ_STORE._parse_trpg_status_card,
        is_ooc_fn=QQ_STORE._is_ooc_line,
        is_exempt_fn=QQ_STORE._is_sender_exempt,
        filter_mode=filter_mode,
        exempt_tokens=exempt_tokens,
        speaker_style=speaker_style,
        inject_status_events=inject_status,
        dark_theme=dark_theme,
        warm_theme=warm_theme,
        hide_raw_commands=hide_raw_cmds,
        hide_dice_bot=hide_dice_bot,
        hide_timestamps=hide_timestamps,
        hide_qq_uin=hide_qq_uin,
        highlight_dice_badges=dice_badges,
        normalize_cn_punct=norm_punct,
        include_private_whispers=inc_whispers,
        custom_dice_re=build_dice_regex(studio_st),
        embed_images_base64=False,
        expand_forwards_by_default=expand_forwards,
    )

    full_cnt = len(msgs)
    clean_cnt = 0
    filtered_ooc_cnt = 0
    filtered_cmd_cnt = 0
    filtered_dice_cnt = 0
    filtered_whisper_cnt = 0
    for m in msgs:
        if m.get("is_private_chat") and not inc_whispers:
            filtered_whisper_cnt += 1
            continue
        txt = m.get("text") or ""
        imgs = m.get("images") or []
        fls = m.get("files") or []
        has_fwd = isinstance(m.get("forward"), dict)
        base_n, _ = QQ_STORE._parse_trpg_status_card(m.get("sender_name") or "")
        if hide_dice_bot and is_dice_bot_message(m, base_n):
            filtered_dice_cnt += 1
            continue
        if hide_raw_cmds and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
            filtered_cmd_cnt += 1
            continue
        is_ex = QQ_STORE._is_sender_exempt(m, base_n, exempt_tokens)
        is_ooc = QQ_STORE._is_ooc_line(txt) if not has_fwd else False
        if filter_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
            filtered_ooc_cnt += 1
            continue
        if filter_mode == "media_only" and not imgs and not fls and not has_fwd:
            continue
        clean_cnt += 1

    return JSONResponse(
        {
            "ok": True,
            "html": html_str,
            "speaker_colors": colors,
            "full_count": full_cnt,
            "clean_count": clean_cnt,
            "filtered_ooc_count": filtered_ooc_cnt,
            "filtered_cmd_count": filtered_cmd_cnt,
            "filtered_dice_count": filtered_dice_cnt,
            "filtered_whisper_count": filtered_whisper_cnt,
        }
    )


async def api_log_export(request: Request) -> JSONResponse:
    if not ACTIVE_SESSION["loaded"]:
        return JSONResponse({"ok": False, "error": "请先提取群聊记录"}, status_code=400)
    body = await request.json()
    export_kind = str(body.get("export_kind") or "dual_md")
    exempt_tokens = _parse_exempt_tokens(body.get("unfiltered_senders"))
    colors = assign_speaker_colors(list(ACTIVE_SESSION["speakers"].keys()), body.get("speaker_colors") if isinstance(body.get("speaker_colors"), dict) else {})
    speaker_style = str(body.get("speaker_style") or "clean_name")
    inject_status = bool(body.get("inject_status_events", True))
    studio_st = load_studio_settings()
    dark_theme = bool(body.get("dark_theme", False))
    warm_theme = (not dark_theme) and bool(body.get("warm_theme", studio_st.get("theme_mode") == "warm"))
    archive_imgs = bool(body.get("archive_images", True))
    compress_imgs = bool(body.get("compress_images", True))
    try:
        min_img_kb = max(0, int(body.get("min_image_kb") or 0))
    except (ValueError, TypeError):
        min_img_kb = 0
    hide_raw_cmds = bool(body.get("hide_raw_commands", False))
    hide_dice_bot = bool(body.get("hide_dice_bot", False))
    hide_timestamps = bool(body.get("hide_timestamps", False))
    hide_qq_uin = bool(body.get("hide_qq_uin", True))
    dice_badges = bool(body.get("highlight_dice_badges", True))
    norm_punct = bool(body.get("normalize_cn_punct", False))
    inc_whispers = bool(body.get("include_private_whispers", True))
    custom_dice_re = build_dice_regex(studio_st)

    ts_tag = datetime.now().strftime("%Y%m%d_%H%M")
    safe_chat = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", ACTIVE_SESSION["chat_name"])[:36].strip(". _") or "跑团记录"
    raw_stem_in = str(body.get("file_stem") or "").strip()
    if raw_stem_in:
        raw_stem_in = re.sub(r"\.(?:md|html|htm|pdf|doc|docx|xlsx|txt)$", "", raw_stem_in, flags=re.IGNORECASE).strip()
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", raw_stem_in).strip(". _")[:80].strip(". _") or f"{safe_chat}_{ts_tag}"
    if stem.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}:
        return JSONResponse({"ok": False, "error": f"禁止使用系统保留名作为导出文件名: {stem}"}, status_code=400)

    logs_dir = (WORKSPACE_DIR / "logs").resolve()
    assets_dir = WORKSPACE_DIR / "assets"
    logs_dir.mkdir(parents=True, exist_ok=True)
    msgs = ACTIVE_SESSION["messages"]
    ev_map = ACTIVE_SESSION["status_events_by_msgid"]

    img_map: dict[str, str] = {}
    archived_img_count = 0
    if archive_imgs and export_kind == "dual_md":
        img_map = await asyncio.to_thread(archive_session_images, msgs, assets_dir, min_size_kb=min_img_kb)
        archived_img_count = len([k for k in img_map if ":" in k or k.startswith("/")])

    saved_files: list[dict[str, Any]] = []

    if export_kind == "dual_md":
        suppress_filtered_file_links = bool(archive_imgs and min_img_kb > 0)
        full_cnt, full_md = format_markdown_dual_lines(
            msgs,
            ev_map,
            target_mode="all",
            exempt_tokens=exempt_tokens,
            speaker_style=speaker_style,
            inject_status_events=inject_status,
            img_path_map=img_map,
            hide_raw_commands=hide_raw_cmds,
            hide_dice_bot=hide_dice_bot,
            hide_timestamps=hide_timestamps,
            hide_qq_uin=hide_qq_uin,
            normalize_cn_punct=norm_punct,
            include_private_whispers=inc_whispers,
            suppress_unmapped_file_links=suppress_filtered_file_links,
        )
        clean_cnt, clean_md = format_markdown_dual_lines(
            msgs,
            ev_map,
            target_mode="ic_only",
            exempt_tokens=exempt_tokens,
            speaker_style=speaker_style,
            inject_status_events=inject_status,
            img_path_map=img_map,
            hide_raw_commands=hide_raw_cmds,
            hide_dice_bot=hide_dice_bot,
            hide_timestamps=hide_timestamps,
            hide_qq_uin=hide_qq_uin,
            normalize_cn_punct=norm_punct,
            include_private_whispers=inc_whispers,
            suppress_unmapped_file_links=suppress_filtered_file_links,
        )
        header = f"# {ACTIVE_SESSION['chat_name']} — 跑团记录\n\n- 时间范围：`{ACTIVE_SESSION['period_label']}`\n- 状态变更捕获：`{len(ACTIVE_SESSION['status_changes'])}` 次\n\n---\n\n"
        p_full = logs_dir / f"{stem}_有括号有图.md"
        p_clean = logs_dir / f"{stem}_无括号有图.md"
        p_full.write_text(header + full_md + "\n", encoding="utf-8")
        p_clean.write_text(header + clean_md + "\n", encoding="utf-8")
        saved_files.append({"label": "有括号有图 (全量版)", "path": str(p_full.resolve()), "rel_path": f"logs/{p_full.name}", "lines": full_cnt})
        saved_files.append({"label": "无括号有图 (纯净剧情版)", "path": str(p_clean.resolve()), "rel_path": f"logs/{p_clean.name}", "lines": clean_cnt})

    elif export_kind == "rich_html":
        filter_mode = str(body.get("filter_mode") or "ic_only")
        expand_forwards = bool(body.get("expand_forwards", False))
        out_p = logs_dir / f"{stem}_动图彩色版.html"
        await asyncio.to_thread(
            write_rich_html_log_to_file,
            out_p,
            title=f"{ACTIVE_SESSION['chat_name']} ({ACTIVE_SESSION['period_label']})",
            messages=msgs,
            status_events_by_msgid=ev_map,
            speaker_colors=colors,
            parse_card_fn=QQ_STORE._parse_trpg_status_card,
            is_ooc_fn=QQ_STORE._is_ooc_line,
            is_exempt_fn=QQ_STORE._is_sender_exempt,
            filter_mode=filter_mode,
            exempt_tokens=exempt_tokens,
            speaker_style=speaker_style,
            inject_status_events=inject_status,
            dark_theme=dark_theme,
            warm_theme=warm_theme,
            hide_raw_commands=hide_raw_cmds,
            hide_dice_bot=hide_dice_bot,
            hide_timestamps=hide_timestamps,
            hide_qq_uin=hide_qq_uin,
            highlight_dice_badges=dice_badges,
            normalize_cn_punct=norm_punct,
            include_private_whispers=inc_whispers,
            custom_dice_re=custom_dice_re,
            embed_images_base64=True,
            compress_images=compress_imgs,
            expand_forwards_by_default=expand_forwards,
        )
        saved_files.append({"label": "单文件离线动图网页 (.html)", "path": str(out_p.resolve()), "rel_path": f"logs/{out_p.name}", "lines": len(msgs)})

    elif export_kind == "word_doc":
        filter_mode = str(body.get("filter_mode") or "ic_only")
        out_p = logs_dir / f"{stem}_染色排版.docx"
        await asyncio.to_thread(
            write_word_docx_to_file,
            out_p,
            title=f"{ACTIVE_SESSION['chat_name']} ({ACTIVE_SESSION['period_label']})",
            messages=msgs,
            status_events_by_msgid=ev_map,
            speaker_colors=colors,
            parse_card_fn=QQ_STORE._parse_trpg_status_card,
            is_ooc_fn=QQ_STORE._is_ooc_line,
            is_exempt_fn=QQ_STORE._is_sender_exempt,
            filter_mode=filter_mode,
            exempt_tokens=exempt_tokens,
            speaker_style=speaker_style,
            inject_status_events=inject_status,
            hide_raw_commands=hide_raw_cmds,
            hide_dice_bot=hide_dice_bot,
            hide_timestamps=hide_timestamps,
            hide_qq_uin=hide_qq_uin,
            highlight_dice_badges=dice_badges,
            normalize_cn_punct=norm_punct,
            include_private_whispers=inc_whispers,
            custom_dice_re=custom_dice_re,
            compress_images=compress_imgs,
        )
        saved_files.append({"label": "Word 文档 (.docx)", "path": str(out_p.resolve()), "rel_path": f"logs/{out_p.name}", "lines": len(msgs)})

    elif export_kind == "print_pdf":
        filter_mode = str(body.get("filter_mode") or "ic_only")
        doc_title = f"{ACTIVE_SESSION['chat_name']} ({ACTIVE_SESSION['period_label']})"
        out_p = logs_dir / f"{stem}_印刷讲义版.pdf"
        with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf_pdf_html:
            tmp_html_p = Path(tf_pdf_html.name)
        try:
            await asyncio.to_thread(
                write_rich_html_log_to_file,
                tmp_html_p,
                title=doc_title,
                messages=msgs,
                status_events_by_msgid=ev_map,
                speaker_colors=colors,
                parse_card_fn=QQ_STORE._parse_trpg_status_card,
                is_ooc_fn=QQ_STORE._is_ooc_line,
                is_exempt_fn=QQ_STORE._is_sender_exempt,
                filter_mode=filter_mode,
                exempt_tokens=exempt_tokens,
                speaker_style=speaker_style,
                inject_status_events=inject_status,
                dark_theme=False,
                warm_theme=warm_theme,
                hide_raw_commands=hide_raw_cmds,
                hide_dice_bot=hide_dice_bot,
                hide_timestamps=hide_timestamps,
                hide_qq_uin=hide_qq_uin,
                highlight_dice_badges=dice_badges,
                normalize_cn_punct=norm_punct,
                include_private_whispers=inc_whispers,
                custom_dice_re=custom_dice_re,
                embed_images_base64=False,
                local_file_uri_images=True,
                compress_images=compress_imgs,
                expand_forwards_by_default=True,
                interactive_toolbar=False,
            )
            wres = await WORKER_SUPERVISOR.run_task(
                "render_pdf",
                {"html_path": str(tmp_html_p), "out_pdf_path": str(out_p), "doc_title": doc_title},
                timeout_sec=180.0,
            )
            if int(wres.get("written_bytes", 0)) <= 0 or not out_p.is_file() or out_p.stat().st_size <= 0:
                out_p.unlink(missing_ok=True)
                raise RuntimeError("生成的 PDF 文件为空")
        except Exception:
            out_p.unlink(missing_ok=True)
            raise
        finally:
            tmp_html_p.unlink(missing_ok=True)
        saved_files.append({"label": "A4 印刷级 PDF (.pdf)", "path": str(out_p.resolve()), "rel_path": f"logs/{out_p.name}", "lines": len(msgs)})

    elif export_kind == "replay_xlsx":
        filter_mode = str(body.get("filter_mode") or "ic_only")
        xlsx_bytes, row_cnt = await asyncio.to_thread(
            render_replay_xlsx_bytes,
            messages=msgs,
            status_events_by_msgid=ev_map,
            parse_card_fn=QQ_STORE._parse_trpg_status_card,
            is_ooc_fn=QQ_STORE._is_ooc_line,
            is_exempt_fn=QQ_STORE._is_sender_exempt,
            filter_mode=filter_mode,
            exempt_tokens=exempt_tokens,
            hide_raw_commands=True,
            hide_dice_bot=hide_dice_bot,
            hide_timestamps=hide_timestamps,
            normalize_cn_punct=norm_punct,
            include_private_whispers=inc_whispers,
            custom_dice_re=custom_dice_re,
        )
        out_p = logs_dir / f"{stem}_Replay视频配音台本.xlsx"
        out_p.write_bytes(xlsx_bytes)
        saved_files.append({"label": "B站视频配音台本 (.xlsx)", "path": str(out_p.resolve()), "rel_path": f"logs/{out_p.name}", "lines": row_cnt})

    elif export_kind == "sealdice_txt":
        filter_mode = str(body.get("filter_mode") or "ic_only")
        lines_sd: list[str] = []
        for m in msgs:
            if m.get("is_private_chat") and not inc_whispers:
                continue
            txt = m.get("text") or ""
            imgs = m.get("images") or []
            fls = m.get("files") or []
            fwd = m.get("forward")
            has_fwd = isinstance(fwd, dict) and bool(fwd.get("messages"))
            full_s = m.get("sender_name") or "未知"
            base_s, _ = QQ_STORE._parse_trpg_status_card(full_s)
            clean_s = base_s or full_s

            if hide_dice_bot and is_dice_bot_message(m, clean_s):
                continue
            if hide_raw_cmds and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
                continue
            is_ooc = QQ_STORE._is_ooc_line(txt) if not has_fwd else False
            is_ex = QQ_STORE._is_sender_exempt(m, clean_s, exempt_tokens)
            if filter_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
                continue
            if filter_mode == "media_only" and not imgs and not fls and not has_fwd:
                continue

            dt_slash = str(m.get("time") or "").replace("-", "/")
            uin_tag = "" if hide_qq_uin else (f"(QQ:{m['sender_uin']})" if m.get("sender_uin") else "")
            dsp = clean_s if speaker_style == "clean_name" else full_s
            body_txt = normalize_chinese_punctuation(txt) if norm_punct else txt
            if has_fwd:
                def _render_txt_fwd(f_obj: dict[str, Any], depth: int = 1) -> list[str]:
                    if depth > 4:
                        return [f"{'  ' * depth}| (嵌套转发层级过深，已省略)"]
                    lines_f: list[str] = []
                    indent = "  " * depth
                    for sm in f_obj.get("messages") or []:
                        sm_txt = str(sm.get("text") or "")
                        sm_nested = sm.get("forward")
                        sm_has_nested = isinstance(sm_nested, dict) and bool(sm_nested.get("messages"))
                        if hide_dice_bot and is_dice_bot_message(sm):
                            continue
                        if hide_raw_cmds and not sm.get("images") and not sm_has_nested and is_raw_dice_command_line(sm_txt):
                            continue
                        if filter_mode == "ic_only" and not sm.get("images") and not sm_has_nested and QQ_STORE._is_ooc_line(sm_txt):
                            continue
                        if norm_punct:
                            sm_txt = normalize_chinese_punctuation(sm_txt)
                        sm_ts = "" if hide_timestamps else f" ({sm.get('time','')})"
                        lines_f.append(f"{indent}| {sm.get('sender_name','群成员')}{sm_ts}: {sm_txt}")
                        if sm_has_nested:
                            lines_f.extend(_render_txt_fwd(sm_nested, depth + 1))
                    return lines_f

                sub_lines = _render_txt_fwd(fwd, 1)
                if sub_lines:
                    body_txt = f"{body_txt}\n" + "\n".join(sub_lines)
            header_sd = f"{dsp}{uin_tag}" if hide_timestamps else f"{dsp}{uin_tag} {dt_slash}"
            lines_sd.append(f"{header_sd}\n{body_txt}\n")
        out_p = logs_dir / f"{stem}_海豹标准格式.txt"
        out_p.write_text("\n".join(lines_sd), encoding="utf-8")
        saved_files.append({"label": "海豹染色器兼容 TXT", "path": str(out_p.resolve()), "rel_path": f"logs/{out_p.name}", "lines": len(lines_sd)})

    gc.collect()
    log.info(
        "染色导出完成: kind=%s | 固化图片=%d张 | 文件=%s",
        export_kind,
        archived_img_count,
        [f["rel_path"] for f in saved_files],
    )
    return JSONResponse(
        {
            "ok": True,
            "export_kind": export_kind,
            "archived_images": archived_img_count,
            "saved_files": saved_files,
        }
    )


def _is_ooxml_garbage_text(raw_text: str) -> bool:
    head = (raw_text or "")[:4000]
    return head.startswith("PK\x03\x04") or ("[Content_Types].xml" in head and "word/" in head)


def _extract_uploaded_log_file_text(file_path: Path, filename: str) -> str:
    """Safely extract clean dialogue text from uploaded `.docx`, `.doc`, `.html`, `.md`, `.txt`, or `.json` file."""
    from backend.doc_ingestor import _extract_docx, ingest_file

    suffix = Path(filename or "").suffix.lower()
    head = b""
    try:
        with file_path.open("rb") as fp:
            head = fp.read(8)
    except OSError:
        head = b""
    if suffix == ".docx" or head.startswith(b"PK\x03\x04"):
        return _extract_docx(file_path)
    if suffix in {".doc", ".html", ".htm"}:
        res = ingest_file(file_path)
        if isinstance(res, dict):
            return str(res.get("text") or res.get("markdown") or res.get("content") or "")
        return str(res or "")
    raw_bytes = file_path.read_bytes()
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw_bytes.decode("gb18030")
        except UnicodeDecodeError:
            return raw_bytes.decode("utf-8", errors="replace")


async def api_log_import_external(request: Request) -> JSONResponse:
    """Import external .json/.txt/.md/.docx/.doc TRPG log into ACTIVE_SESSION for full Block 2 coloring & export."""
    ctype = str(request.headers.get("content-type") or "").lower()
    raw_text = ""
    title = ""
    if "multipart/form-data" in ctype:
        form = await request.form()
        title = str(form.get("title") or "").strip()
        up_file = form.get("file")
        if up_file is None or not hasattr(up_file, "read"):
            return JSONResponse({"ok": False, "error": "未收到有效的上传文件"}, status_code=400)
        orig_name = str(getattr(up_file, "filename", "") or "log.txt").strip()
        suffix = Path(orig_name).suffix.lower()
        if not suffix or len(suffix) > 10:
            suffix = ".bin"
        if not title:
            title = re.sub(r"\.(?:json|md|txt|docx|doc|html|htm)$", "", orig_name, flags=re.IGNORECASE).strip()
        max_bytes = 50 * 1024 * 1024
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("wb", suffix=suffix, delete=False) as tf:
                tmp_path = Path(tf.name)
                total = 0
                while True:
                    chunk = await up_file.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        return JSONResponse({"ok": False, "error": "上传的 Log 文件超过 50MB 安全上限"}, status_code=413)
                    tf.write(chunk)
            raw_text = await asyncio.to_thread(_extract_uploaded_log_file_text, tmp_path, orig_name)
        except Exception as exc:
            log.warning("解析上传外部 Log 失败 (%s): %s", orig_name, exc)
            return JSONResponse({"ok": False, "error": f"解析文档失败：{exc}"}, status_code=400)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    else:
        body = await request.json()
        raw_text = str(body.get("raw_text") or "")
        title = str(body.get("title") or "").strip()
        if _is_ooxml_garbage_text(raw_text):
            return JSONResponse(
                {"ok": False, "error": "检测到 .docx 二进制原始数据，请重新选择或拖入文件进行解析"},
                status_code=400,
            )

    if not raw_text.strip():
        return JSONResponse({"ok": False, "error": "请上传 .json/.txt/.md/.docx 文件或粘贴跑团记录文本"}, status_code=400)
    parsed = parse_universal_trpg_log(raw_text)
    msgs = parsed["messages"]
    if not msgs:
        return JSONResponse({"ok": False, "error": "未能解析出有效台词，请检查文件格式或文本内容"}, status_code=400)

    from collections import Counter

    raw_lines: list[str] = []
    clean_lines: list[str] = []
    for m in msgs:
        ts_lbl = str(m.get("time") or m.get("time_str") or "").strip()
        spk_lbl = str(m.get("sender_name") or m.get("clean_name") or "未知").strip()
        txt_val = str(m.get("text") or "").strip()
        line_str = f"[{ts_lbl}] {spk_lbl}: {txt_val}" if ts_lbl else f"{spk_lbl}: {txt_val}"
        raw_lines.append(line_str)
        if m.get("images") or m.get("files") or isinstance(m.get("forward"), dict) or not QQ_STORE._is_ooc_line(txt_val):
            clean_lines.append(line_str)
    raw_transcript = "\n".join(raw_lines)
    clean_transcript = "\n".join(clean_lines) or raw_transcript

    speakers_counter = dict(Counter(m["sender_name"] for m in msgs))
    chat_name = title or parsed["title"]
    chat_id = f"ext_import_{abs(hash(chat_name)) % 1000000}"
    ACTIVE_SESSION.clear()
    ACTIVE_SESSION.update(
        {
            "loaded": True,
            "session_id": chat_id,
            "chat_id": chat_id,
            "chat_name": chat_name,
            "chat_type": "group",
            "is_group": True,
            "self_uin": "",
            "period_label": "外部导入",
            "extracted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "messages": msgs,
            "message_count": len(msgs),
            "speakers": speakers_counter,
            "status_events": [],
            "status_events_by_msgid": {},
            "status_changes": [],
            "character_states": [],
            "unique_images": [],
            "images_by_path": {},
            "raw_transcript": raw_transcript,
            "clean_transcript": clean_transcript,
            "source_kind": "external_import",
        }
    )
    log.info("染色页导入外部 Log 成功: title=%s, count=%d, speakers=%d", chat_name, len(msgs), len(parsed["speakers"]))
    return JSONResponse(
        {
            "ok": True,
            "session": {
                "chat_id": chat_id,
                "chat_name": chat_name,
                "message_count": len(msgs),
                "extracted_at": ACTIVE_SESSION["extracted_at"],
                "speakers": parsed["speakers"],
            },
        }
    )


BLOCK2_ROUTES = [
    Route("/api/profiles/{chat_id}", api_profile_get, methods=["GET"]),
    Route("/api/profiles/{chat_id}", api_profile_save, methods=["POST"]),
    Route("/api/log/render-preview", api_log_render_preview, methods=["POST"]),
    Route("/api/log/export", api_log_export, methods=["POST"]),
    Route("/api/log/import-external", api_log_import_external, methods=["POST"]),
]
