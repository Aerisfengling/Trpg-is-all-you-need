"""=============================================================================
[Replay 剧场工坊 · Log 解析、场景切换标记、情绪识别与哈基米示范工程] (`backend/replay_studio/scene_emotion.py`)
=============================================================================
职责：
  - 复用 `backend/log_importer.py` 通用 5 大格式解析器（与板块二染色模块完全同源，零重复逻辑）；
  - 支持直接从板块二已清洗染色的会话 (`build_project_from_session`) 无缝转入剧场工程；
  - 自动扫描场景切换关键词并绑定三妹 6 张预制背景与默认透明对话框；
  - 提供「载入哈基米测试剧场」一键示范工程（沙漠→酒馆→遗迹 + 大/二/四基米 7 种情绪差分自动切换）。
"""

from __future__ import annotations

import re
from typing import Any

from backend.log_importer import clean_cq_codes, parse_universal_trpg_log
from backend.log_renderer import is_dice_bot_message
from backend.replay_studio.storage_mod import EXT_ASSETS_DIR

EMOTION_CATALOG: list[dict[str, str]] = [
    {"id": "normal", "label": "平静", "color": "#64748b"},
    {"id": "happy", "label": "开心", "color": "#22c55e"},
    {"id": "angry", "label": "愤怒", "color": "#ef4444"},
    {"id": "sad", "label": "低落", "color": "#3b82f6"},
    {"id": "surprised", "label": "震惊", "color": "#f59e0b"},
    {"id": "scared", "label": "紧张", "color": "#8b5cf6"},
    {"id": "shy", "label": "害羞", "color": "#ec4899"},
    {"id": "serious", "label": "严肃", "color": "#0ea5e9"},
]

_EMOTION_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("angry", re.compile(r"怒|气死|可恶|混蛋|闭嘴|滚|吼|砸|拔剑|瞪|咬牙|？！")),
    ("scared", re.compile(r"颤抖|发抖|惨白|恐惧|可怕|救命|不好|糟了|完蛋|冷汗|惊恐|退后|小心")),
    ("surprised", re.compile(r"什么[！!？?]|居然|竟然|不会吧|纳尼|瞪大|惊呼|震惊|咦|诶[！!？?]")),
    ("sad", re.compile(r"哭|泪|呜呜|难过|悲伤|对不起|抱歉|叹气|遗憾|沉默|低头|失落")),
    ("shy", re.compile(r"脸红|害羞|不好意思|支吾|羞耻|别看|移开视线|结巴")),
    ("happy", re.compile(r"哈哈|嘿嘿|嘻嘻|太好了|开心|微笑|笑起来|欢呼|干杯|不错|耶")),
    ("serious", re.compile(r"检定|攻击|拔出|施法|警戒|注意|准备战斗|大成功|大失败|骰")),
]

_SCENE_KEYWORD_MAP: list[tuple[str, str, str, re.Pattern[str]]] = [
    ("金色沙漠", "desert", "bg_desert.webp", re.compile(r"沙漠|沙丘|黄沙|绿洲|烈日")),
    ("地下遗迹", "ruins", "bg_ruins.webp", re.compile(r"遗迹|废墟|古殿|神庙|石柱|地下城|古墓|迷宫|深渊|竖穴|探窟")),
    ("温暖酒馆", "tavern", "bg_tavern.webp", re.compile(r"酒馆|餐厅|吧台|客栈|旅店|饭馆|食堂")),
    ("迷雾森林", "forest", "bg_forest.webp", re.compile(r"森林|树林|林间|密林|荒野|草地|山谷")),
    ("雪山之巅", "snow", "bg_snow.webp", re.compile(r"雪山|冰原|暴风雪|冰川|寒峰|积雪")),
    ("微雨都市", "town", "bg_city.webp", re.compile(r"都市|城镇|街道|集市|广场|村庄|港口|码头|营地|雨夜")),
    ("城堡大厅", "castle", "", re.compile(r"城堡|大厅|房间|书房|实验室|教堂|走廊|宫殿")),
    ("夜空战场", "night", "", re.compile(r"深夜|夜色|月光|战场|血战|Boss|首领")),
]

_SCENE_TRANSITION_RE = re.compile(r"(?:来到|进入|抵达|走出|离开|前往|转向|切换|推开.*门|踏入|场景[：:])")
_CHAR_COLORS = ["#60a5fa", "#f472b6", "#34d399", "#fbbf24", "#a78bfa", "#fb7185", "#38bdf8", "#f97316"]


def _resolve_builtin_bg_rel(filename: str) -> str:
    if filename and (EXT_ASSETS_DIR / "backgrounds" / filename).is_file():
        return f"assets/backgrounds/{filename}"
    return ""


def _default_frame_style() -> str:
    if (EXT_ASSETS_DIR / "frames" / "frame_fantasy.png").is_file():
        return "assets/frames/frame_fantasy.png"
    return "classic_gold"


def detect_emotion(text: str) -> str:
    s = str(text or "")
    for emo, pat in _EMOTION_RULES:
        if pat.search(s):
            return emo
    if "！" in s or "!" in s:
        return "surprised"
    return "normal"


def detect_scene_hint(text: str) -> tuple[str, str, str] | None:
    s = str(text or "")
    if not (bool(_SCENE_TRANSITION_RE.search(s)) or len(s) >= 18):
        return None
    for label, theme, bg_file, pat in _SCENE_KEYWORD_MAP:
        if pat.search(s):
            return label, theme, _resolve_builtin_bg_rel(bg_file)
    return None


_RE_DICE_EXPR = re.compile(r"(?i)\b(\d{0,2}d\d{1,3}(?:[+-]\d{1,3})?)\b")
_RE_DICE_VAL = re.compile(r"(?:=|＝|结果(?:为|是)?|掷出|投出|出了)\s*(\d{1,3}(?:\s*/\s*\d{1,3})?)")
_RE_FU_PAIR = re.compile(r"(?i)【([^】]*d\d+[^】]*\+[^】]*d\d+[^】]*)】")
_RE_FU_ROLL = re.compile(
    r"(?:掷出|投出|结果(?:为|是)?[：:]?|=|＝)\s*[\[【]?\s*(\d{1,2})\s*(?:加|\+)\s*(\d{1,2})\s*[\]】]?\s*(?:等于|=|＝)\s*(\d{1,2})"
)


def detect_dice_roll(text: str) -> dict[str, Any] | None:
    """Detect TRPG dice roll expressions (COC d100 & FU dual-dice checks) and critical outcomes."""
    t = str(text or "").strip()
    if not t:
        return None
    m_fu = _RE_FU_PAIR.search(t)
    if m_fu:
        fu_expr = re.sub(r"\s+", "", m_fu.group(1)).upper()
        m_roll = _RE_FU_ROLL.search(t)
        result_str = ""
        d1 = d2 = None
        if m_roll:
            d1, d2 = int(m_roll.group(1)), int(m_roll.group(2))
            result_str = f"{d1}+{d2}={m_roll.group(3)}"
        outcome = "normal"
        outcome_label = "检定"
        if "大成功" in t or (d1 is not None and d1 == d2 and d1 >= 6):
            outcome = "crit_success"
            outcome_label = "大成功"
        elif "大失败" in t or (d1 == 1 and d2 == 1):
            outcome = "crit_fail"
            outcome_label = "大失败"
        elif "成功" in t:
            outcome = "success"
            outcome_label = "成功"
        elif "失败" in t:
            outcome = "fail"
            outcome_label = "失败"
        parts = [p for p in [fu_expr, f"= {result_str}" if result_str else "", outcome_label] if p]
        return {
            "expr": fu_expr,
            "result": result_str,
            "outcome": outcome,
            "label": " ".join(parts),
        }

    m_expr = _RE_DICE_EXPR.search(t)
    has_kw = any(k in t for k in ("大成功", "大失败", "检定", "掷骰", "投骰", "投掷", "豁免", "极难成功", "困难成功"))
    if not m_expr and not has_kw:
        return None

    expr = (m_expr.group(1).upper() if m_expr else "1D100")
    m_val = _RE_DICE_VAL.search(t)
    result_str = m_val.group(1).replace(" ", "") if m_val else ""

    outcome = "normal"
    outcome_label = "掷骰"
    if "大成功" in t or "极难成功" in t:
        outcome = "crit_success"
        outcome_label = "大成功"
    elif "大失败" in t:
        outcome = "crit_fail"
        outcome_label = "大失败"
    elif "困难成功" in t or "成功" in t:
        outcome = "success"
        outcome_label = "成功"
    elif "失败" in t:
        outcome = "fail"
        outcome_label = "失败"

    m_skill = re.search(r"([\u4e00-\u9fffA-Za-z]{1,8})(?:检定|豁免)", t)
    skill = m_skill.group(1) if m_skill else ""
    parts = [p for p in [f"{skill}检定" if skill else "", expr, f"= {result_str}" if result_str else "", outcome_label] if p]
    return {
        "expr": expr,
        "result": result_str,
        "outcome": outcome,
        "label": " ".join(parts),
    }


def _default_sfx_for_line(dice_obj: dict[str, Any] | None, emotion: str, is_scene_start: bool) -> str:
    if dice_obj:
        oc = dice_obj.get("outcome")
        if oc == "crit_success":
            return "assets/sfx/sfx_crit_success.wav"
        if oc == "crit_fail":
            return "assets/sfx/sfx_crit_fail.wav"
        return "assets/sfx/sfx_dice_roll.wav"
    if is_scene_start:
        return "assets/sfx/sfx_scene_whoosh.wav"
    if emotion == "surprised":
        return "assets/sfx/sfx_shock.wav"
    return ""


_RE_DICE_BOT_STRICT = re.compile(
    r"(?:\b\d{0,2}d\d{1,3}(?:[+-]\d{1,3})?\s*(?:=|＝)\s*\d|"
    r"\[\s*\d+\s*\+\s*\d+\s*\]\s*(?:=|＝)\s*\d|"
    r"(?:掷出|投出|骰出)\s*[：:=＝\[]?\s*\d)",
    re.IGNORECASE,
)
_RE_DICE_BOT_OUTPUT = re.compile(
    r"(?:\b\d{0,2}d\d{1,3}(?:[+-]\d{1,3})?\s*(?:=|＝)\s*\d|"
    r"\[\s*\d+\s*\+\s*\d+\s*\]\s*(?:=|＝)\s*\d|"
    r"(?:掷出|投出|骰出|检定结果)\s*[：:=＝\[]?\s*\d|"
    r"(?:检定|豁免).{0,24}(?:大成功|大失败|极难成功|困难成功|成功|失败)|"
    r"先攻.{0,12}(?:=|＝|\d))",
    re.IGNORECASE,
)


def build_project_from_messages(
    messages: list[dict[str, Any]],
    *,
    title: str = "未命名剧场工程",
    speaker_colors: dict[str, str] | None = None,
    hide_dice_bot: bool = False,
) -> dict[str, Any]:
    """Convert normalized message list (from log_importer or Block 2 ACTIVE_SESSION) into a Replay project."""
    lines_out: list[dict[str, Any]] = []
    characters: dict[str, dict[str, Any]] = {}
    scenes: list[dict[str, Any]] = []
    color_map = speaker_colors or {}

    # Detect custom-named dice bots (e.g. SealDice TXT logs without `isDice` flag) by roll-output ratio
    spk_totals: dict[str, int] = {}
    spk_dice_hits: dict[str, int] = {}
    spk_strict_hits: dict[str, int] = {}
    for m in messages:
        s_name = str(m.get("clean_name") or m.get("sender_name") or "旁白").strip() or "旁白"
        m_txt = str(m.get("text") or "").strip()
        if not m_txt:
            continue
        spk_totals[s_name] = spk_totals.get(s_name, 0) + 1
        if _RE_DICE_BOT_OUTPUT.search(m_txt):
            spk_dice_hits[s_name] = spk_dice_hits.get(s_name, 0) + 1
        if _RE_DICE_BOT_STRICT.search(m_txt):
            spk_strict_hits[s_name] = spk_strict_hits.get(s_name, 0) + 1
    _NON_DICE_EXEMPT_NAMES = {"gm", "kp", "dm", "pl", "旁白", "主持人", "narrator"}
    _RE_NON_DICE_ROLE_PREFIX = re.compile(r"^(?:gm|kp|dm)(?:[\s:：\-_（(]|$)", re.IGNORECASE)
    auto_dice_speakers: set[str] = {
        s_name
        for s_name, tot in spk_totals.items()
        if s_name.strip().lower() not in _NON_DICE_EXEMPT_NAMES
        and not _RE_NON_DICE_ROLE_PREFIX.match(s_name.strip())
        and tot >= 5
        and (spk_dice_hits.get(s_name, 0) / tot >= 0.70)
    }

    def _is_dice_msg(m_obj: dict[str, Any], spk_name: str) -> bool:
        return is_dice_bot_message(m_obj, spk_name) or (spk_name in auto_dice_speakers)

    has_dice_bot = (not hide_dice_bot) and any(
        _is_dice_msg(m, str(m.get("clean_name") or m.get("sender_name") or "").strip())
        for m in messages
    )

    def ensure_char(name: str, stats: dict[str, str]) -> None:
        if name not in characters:
            color = color_map.get(name) or _CHAR_COLORS[len(characters) % len(_CHAR_COLORS)]
            is_narrator = name in {"旁白", "GM", "KP", "主持人", "Aeris"}
            characters[name] = {
                "name": name,
                "color": color,
                "is_narrator": is_narrator,
                "stats": dict(stats),
                "voice": "zh-CN-XiaoxiaoNeural" if not is_narrator else "zh-CN-YunxiNeural",
                "rate": 0,
                "portraits": {},
                "transform": {"x": 50, "y": 54, "scale": 1.0, "flipX": False},
            }
        elif stats:
            characters[name]["stats"].update(stats)

    media_tracks: list[dict[str, Any]] = []

    for m in messages:
        spk = str(m.get("clean_name") or m.get("sender_name") or "旁白").strip() or "旁白"
        is_dice_line = _is_dice_msg(m, spk)
        if hide_dice_bot and is_dice_line:
            continue
        text = clean_cq_codes(str(m.get("text") or "")).strip()
        imp_media = m.get("imported_media") if isinstance(m.get("imported_media"), list) else []
        if not text and not imp_media:
            continue
        stats = m.get("stats") if isinstance(m.get("stats"), dict) else {}
        ensure_char(spk, stats)
        emo = detect_emotion(text) if text else "normal"
        line_idx = len(lines_out)

        # Cap auto-scene markers at 30 so 12,000-line logs stay crisp and readable
        is_scene_start = False
        if len(scenes) < 30 and not is_dice_line and text:
            hint = detect_scene_hint(text)
            if hint:
                sc_label, sc_theme, sc_bg_asset = hint
                if not scenes or scenes[-1]["theme"] != sc_theme:
                    scenes.append(
                        {
                            "id": f"scene_{len(scenes) + 1}",
                            "index": len(scenes) + 1,
                            "name": sc_label,
                            "theme": sc_theme,
                            "start_line": line_idx,
                            "bg_asset": sc_bg_asset,
                        }
                    )
                    is_scene_start = True

        # When dedicated dice-bot lines exist, attach dice badges & SFX to those lines so PC chatter stays clean
        dice_obj = detect_dice_roll(text) if (text and (is_dice_line or not has_dice_bot)) else None
        auto_sfx = _default_sfx_for_line(dice_obj, emo, is_scene_start) if text else ""

        line_obj: dict[str, Any] = {
            "id": f"ln_{line_idx + 1}",
            "speaker": spk,
            "text": text,
            "emotion": emo,
            "stats": dict(characters[spk]["stats"]),
            "sfx": auto_sfx,
            "bgm": "",
            "dice": dice_obj,
            "is_dice": bool(is_dice_line),
        }
        if not text and imp_media:
            line_obj["duration"] = 2.5
        lines_out.append(line_obj)

        line_has_cg = False
        for sub_i, item in enumerate(imp_media):
            if not isinstance(item, dict):
                continue
            file_rel = str(item.get("file") or item.get("media_key") or "").strip()
            if not file_rel:
                continue
            req_kind = "cg" if str(item.get("kind") or "").lower() == "cg" else "overlay"
            if req_kind == "cg" and not line_has_cg:
                kind = "cg"
                line_has_cg = True
                trk = {
                    "id": f"trk_imp_{line_idx}_{sub_i}",
                    "kind": "cg",
                    "line_idx": line_idx,
                    "media_key": file_rel,
                    "label": str(item.get("label") or "插图")[:36],
                    "layer": "front",
                    "x": 50.0,
                    "y": 40.0,
                    "scale": 0.9,
                }
            else:
                kind = "overlay"
                trk = {
                    "id": f"trk_imp_{line_idx}_{sub_i}",
                    "kind": "overlay",
                    "line_idx": line_idx,
                    "media_key": file_rel,
                    "label": str(item.get("label") or "贴纸")[:36],
                    "layer": "front",
                    "x": round(max(20.0, 72.0 - sub_i * 16.0), 1),
                    "y": 38.0,
                    "scale": 1.0,
                }
            media_tracks.append(trk)

    if not scenes:
        scenes.append(
            {
                "id": "scene_1",
                "index": 1,
                "name": "温暖酒馆",
                "theme": "tavern",
                "start_line": 0,
                "bg_asset": _resolve_builtin_bg_rel("bg_tavern.webp"),
            }
        )
    elif scenes[0]["start_line"] > 0:
        scenes.insert(
            0,
            {
                "id": "scene_0",
                "index": 1,
                "name": "开场场景",
                "theme": "tavern",
                "start_line": 0,
                "bg_asset": _resolve_builtin_bg_rel("bg_tavern.webp"),
            },
        )
        for i, sc in enumerate(scenes, 1):
            sc["index"] = i

    return {
        "title": title,
        "frame_style": _default_frame_style(),
        "lines": lines_out,
        "scenes": scenes,
        "characters": characters,
        "media_tracks": media_tracks,
        "tts_settings": {"mute_dice_tts": True},
        "export_profile": {"fps": 30, "width": 1920, "height": 1080, "target": "jianying"},
    }


def parse_trpg_log_to_project(
    raw_text: str,
    title: str = "未命名剧场工程",
    *,
    hide_dice_bot: bool = False,
) -> dict[str, Any]:
    """Unified entry: parse any 5-format TRPG log via `backend.log_importer` and build a Replay project."""
    parsed = parse_universal_trpg_log(raw_text)
    final_title = title.strip() if title and title.strip() != "未命名剧场工程" else parsed["title"]
    return build_project_from_messages(parsed["messages"], title=final_title, hide_dice_bot=hide_dice_bot)


def build_hakimi_demo_project() -> dict[str, Any]:
    """Build a ready-to-play demo Replay project showcasing 3rd sister's Hakimi 7-emotion portraits & 3 scenes."""

    def _demo_portraits(name: str) -> dict[str, str]:
        mapping = {
            "normal": f"assets/demo_portraits/{name}/{name}_平静.png",
            "happy": f"assets/demo_portraits/{name}/{name}_开心.png",
            "angry": f"assets/demo_portraits/{name}/{name}_愤怒.png",
            "sad": f"assets/demo_portraits/{name}/{name}_悲伤.png",
            "surprised": f"assets/demo_portraits/{name}/{name}_震惊.png",
            "scared": f"assets/demo_portraits/{name}/{name}_紧张.png",
            "shy": f"assets/demo_portraits/{name}/{name}_害羞.png",
            "serious": f"assets/demo_portraits/{name}/{name}_立绘.png",
        }
        return {k: v for k, v in mapping.items() if (EXT_ASSETS_DIR / v.replace("assets/", "")).is_file()}

    characters = {
        "大基米": {
            "name": "大基米",
            "color": "#a78bfa",
            "is_narrator": False,
            "stats": {"HP": "48/48", "MP": "60/60", "SAN": "75/75"},
            "voice": "zh-CN-XiaoxiaoNeural",
            "rate": 0,
            "portraits": _demo_portraits("大基米"),
            "transform": {"x": 50, "y": 52, "scale": 1.0, "flipX": False},
        },
        "二基米": {
            "name": "二基米",
            "color": "#38bdf8",
            "is_narrator": False,
            "stats": {"HP": "42/45", "MP": "50/55", "SAN": "68/70"},
            "voice": "zh-CN-XiaoyiNeural",
            "rate": 5,
            "portraits": _demo_portraits("二基米"),
            "transform": {"x": 28, "y": 52, "scale": 1.0, "flipX": False},
        },
        "四基米": {
            "name": "四基米",
            "color": "#f472b6",
            "is_narrator": False,
            "stats": {"HP": "40/40", "MP": "52/52", "SAN": "72/72"},
            "voice": "zh-CN-liaoning-XiaobeiNeural",
            "rate": 5,
            "portraits": _demo_portraits("四基米"),
            "transform": {"x": 72, "y": 52, "scale": 1.0, "flipX": True},
        },
    }

    scenes = [
        {"id": "scene_1", "index": 1, "name": "金色沙漠", "theme": "desert", "start_line": 0, "bg_asset": _resolve_builtin_bg_rel("bg_desert.webp")},
        {"id": "scene_2", "index": 2, "name": "温暖酒馆", "theme": "tavern", "start_line": 5, "bg_asset": _resolve_builtin_bg_rel("bg_tavern.webp")},
        {"id": "scene_3", "index": 3, "name": "地下遗迹", "theme": "ruins", "start_line": 8, "bg_asset": _resolve_builtin_bg_rel("bg_ruins.webp")},
    ]

    demo_lines = [
        ("大基米", "normal", "漫天黄沙渐歇，哈基米探险小队终于抵达了金色沙漠边缘的绿洲前哨。", None, "assets/sfx/sfx_scene_whoosh.wav"),
        ("二基米", "happy", "太好啦！我先来一次侦查检定 1d100 = 3/60 大成功！一眼就望见了绿洲酒馆和发光遗物！",
         {"expr": "1D100", "result": "3/60", "outcome": "crit_success", "label": "侦查检定 1D100 = 3/60 大成功"}, "assets/sfx/sfx_crit_success.wav"),
        ("四基米", "surprised", "什么？！你们看那边的沙丘后面，居然埋着半截会发光的古代齿轮！", None, "assets/sfx/sfx_shock.wav"),
        ("大基米", "shy", "咳、咳……大家别光顾着夸我带路稳嘛，先进酒馆歇歇脚再说。", None, "assets/sfx/sfx_chime.wav"),
        ("二基米", "normal", "我顺手做个神秘学检定 1d100 = 42/70 成功，这齿轮是古老星象仪的零件。",
         {"expr": "1D100", "result": "42/70", "outcome": "success", "label": "神秘学检定 1D100 = 42/70 成功"}, "assets/sfx/sfx_dice_roll.wav"),
        ("四基米", "angry", "可恶！是谁把我的机械扳手偷偷藏到酒馆吧台底下的？快老实交代！", None, "assets/sfx/sfx_scene_whoosh.wav"),
        ("二基米", "sad", "呜呜对不起四妹，刚才收拾背包时不小心塞错格了，我这就还给你……", None, ""),
        ("大基米", "happy", "好啦好啦，喝完这杯热麦茶，我们就去酒馆地窖深处的遗迹入口探险吧！", None, "assets/sfx/sfx_chime.wav"),
        ("二基米", "scared", "小心！遗迹石门后面传来了低沉的嗡鸣声，空气里的魔力浓度突然飙升！", None, "assets/sfx/sfx_scene_whoosh.wav"),
        ("四基米", "surprised", "看我现场拆掉石门陷阱——机械维修检定 1d100 = 99/80 大失败！糟糕，扳手卡进齿轮里了！",
         {"expr": "1D100", "result": "99/80", "outcome": "crit_fail", "label": "机械维修检定 1D100 = 99/80 大失败"}, "assets/sfx/sfx_crit_fail.wav"),
        ("四基米", "serious", "全员警戒！备用测绘仪已锁定机关核心，准备迎接首领战！", None, "assets/sfx/sfx_hit.wav"),
    ]

    lines_out = []
    for i, (spk, emo, txt, dice_obj, sfx_rel) in enumerate(demo_lines):
        lines_out.append(
            {
                "id": f"ln_{i + 1}",
                "speaker": spk,
                "text": txt,
                "emotion": emo,
                "stats": dict(characters[spk]["stats"]),
                "sfx": sfx_rel,
                "bgm": "",
                "dice": dice_obj,
            }
        )

    return {
        "id": "demo_hakimi_theater",
        "title": "哈基米测试剧场（三场景×七情绪×掷骰音效示范）",
        "frame_style": _default_frame_style(),
        "lines": lines_out,
        "scenes": scenes,
        "characters": characters,
        "media_tracks": [],
        "export_profile": {"fps": 30, "width": 1920, "height": 1080, "target": "jianying"},
    }


def build_fu_demo_project() -> dict[str, Any]:
    """Build the 100-line full-feature Fabula Ultima (FU Core v1.03) demo Replay project:
    6 scenes (all built-in backgrounds), 8 pre-mounted transparent FX stickers, 10 dice-bot lines,
    evolving HP/MP/IP stats, 8-emotion portraits, Edge-TTS neural voices, and `mute_dice_tts: True`.
    """

    def _demo_portraits(name: str) -> dict[str, str]:
        mapping = {
            "normal": f"assets/demo_portraits/{name}/{name}_平静.png",
            "happy": f"assets/demo_portraits/{name}/{name}_开心.png",
            "angry": f"assets/demo_portraits/{name}/{name}_愤怒.png",
            "sad": f"assets/demo_portraits/{name}/{name}_悲伤.png",
            "surprised": f"assets/demo_portraits/{name}/{name}_震惊.png",
            "scared": f"assets/demo_portraits/{name}/{name}_紧张.png",
            "shy": f"assets/demo_portraits/{name}/{name}_害羞.png",
            "serious": f"assets/demo_portraits/{name}/{name}_立绘.png",
        }
        return {k: v for k, v in mapping.items() if (EXT_ASSETS_DIR / v.replace("assets/", "")).is_file()}

    characters = {
        "旁白": {
            "name": "旁白",
            "color": "#94a3b8",
            "is_narrator": True,
            "stats": {},
            "voice": "zh-CN-YunyangNeural",
            "rate": 0,
            "portraits": {},
            "transform": {"x": 50, "y": 52, "scale": 1.0, "flipX": False},
        },
        "骰娘": {
            "name": "骰娘",
            "color": "#f59e0b",
            "is_narrator": False,
            "stats": {},
            "voice": "zh-CN-XiaoyiNeural",
            "rate": 10,
            "portraits": {},
            "transform": {"x": 50, "y": 52, "scale": 1.0, "flipX": False},
        },
        "大基米": {
            "name": "大基米",
            "color": "#a78bfa",
            "is_narrator": False,
            "stats": {"HP": "42/42", "MP": "60/60", "IP": "6/6"},
            "voice": "zh-CN-XiaoxiaoNeural",
            "rate": 0,
            "portraits": _demo_portraits("大基米"),
            "transform": {"x": 50, "y": 52, "scale": 1.0, "flipX": False},
        },
        "二基米": {
            "name": "二基米",
            "color": "#38bdf8",
            "is_narrator": False,
            "stats": {"HP": "48/48", "MP": "40/40", "IP": "6/6"},
            "voice": "zh-CN-XiaoyiNeural",
            "rate": 5,
            "portraits": _demo_portraits("二基米"),
            "transform": {"x": 28, "y": 52, "scale": 1.0, "flipX": False},
        },
        "四基米": {
            "name": "四基米",
            "color": "#f472b6",
            "is_narrator": False,
            "stats": {"HP": "50/50", "MP": "50/50", "IP": "8/8"},
            "voice": "zh-CN-liaoning-XiaobeiNeural",
            "rate": 5,
            "portraits": _demo_portraits("四基米"),
            "transform": {"x": 72, "y": 52, "scale": 1.0, "flipX": True},
        },
    }

    scenes = [
        {"id": "scene_1", "index": 1, "name": "星港酒馆", "theme": "tavern", "start_line": 0, "bg_asset": _resolve_builtin_bg_rel("bg_tavern.webp")},
        {"id": "scene_2", "index": 2, "name": "暮色森林", "theme": "forest", "start_line": 18, "bg_asset": _resolve_builtin_bg_rel("bg_forest.webp")},
        {"id": "scene_3", "index": 3, "name": "金色沙漠", "theme": "desert", "start_line": 35, "bg_asset": _resolve_builtin_bg_rel("bg_desert.webp")},
        {"id": "scene_4", "index": 4, "name": "古代浮空遗迹", "theme": "ruins", "start_line": 51, "bg_asset": _resolve_builtin_bg_rel("bg_ruins.webp")},
        {"id": "scene_5", "index": 5, "name": "极光雪巅决战", "theme": "snow", "start_line": 70, "bg_asset": _resolve_builtin_bg_rel("bg_snow.webp")},
        {"id": "scene_6", "index": 6, "name": "星港现代街景凯旋", "theme": "town", "start_line": 90, "bg_asset": _resolve_builtin_bg_rel("bg_city.webp")},
    ]

    # Exact 100-line script (embedded verbatim with relative asset links, zero external file reads)
    raw_script: list[tuple[str, str]] = [
        # 场景1：星港酒馆 (1..18)
        ("旁白", "水晶星辉洒落在浮空港口的石板路上，喧闹的星港酒馆里飘着麦芽酒与烤肉的香气。"),
        ("旁白", "角落的圆桌旁，三名年轻的探险者正围着一张泛着微光的羊皮纸委托书低声商议。"),
        ("大基米", "大家先看看这份星港公会刚发出的紧急委托——浮空岛北侧的古代星核遗迹，从昨晚开始不断喷涌失控的以太风暴。 (HP 42/42 MP 60/60 IP 6/6)"),
        ("二基米", "哇，赏金足足有三千泽尼特！而且还是未探索过的古代浮空遗迹，听起来就超热血的！ (HP 48/48 MP 40/40 IP 6/6)"),
        ("四基米", "先别急着兴奋啦二姐，公会连着派了两支侦察小队都没能靠近外围，说明里面肯定藏着不好惹的家伙。 (HP 50/50 MP 50/50 IP 8/8)"),
        ("大基米", "四妹说得对。根据我在图书馆翻到的残卷，遗迹深处沉睡着一台负责稳定浮空岛的古代守护魔像。"),
        ("二基米", "只要把它暴走的核心净化掉，不仅能救下整座星港，咱们还能顺理成章升级名声对吧！"),
        ("四基米", "你眼里是不是只剩下名声和赏金了啊……话说我背包里的以太药剂原料还差一点，先向酒保打听下近路吧。"),
        ("旁白", "酒馆吧台后，戴着单片眼镜的老酒保正擦拭着铜杯。大基米走上前询问遗迹外围的异象——请进行一次【洞察 + 意志】检定，难度 10！"),
        ("骰娘", "<大基米>的【洞察 d10 + 意志 d8】检定结果为：[7 + 5] = 12（HR：7），检定成功！"),
        ("旁白", "老酒保压低声音，顺手往桌下塞出一张手绘的密道草图，提醒你们森林入口已被狂暴的以太兽群占据。"),
        ("大基米", "太好了，拿到了避开正面风暴的森林小径地图，还能省下一整天赶路时间！"),
        ("二基米", "哼哼，有大姐出马果然稳妥！对了四妹，刚才你的机械扳手是不是又落在椅子底下了？"),
        ("四基米", "什么？！我明明好好塞进工具腰包里的，什么时候掉下去的！"),
        ("二基米", "哈哈，刚刚站起来挥长枪的时候不小心钩出来了，别生气嘛，我帮你捡好了。"),
        ("四基米", "真是的，每次出门前都要被你吓出一身冷汗……算了，装备和药剂都清点完毕。"),
        ("大基米", "大家的生命值、魔力值和道具点都处于满状态。出发吧，在黄昏前穿过暮色森林！"),
        ("旁白", "三人推开酒馆厚重的橡木门，迎着星港呼啸的高空晚风，迈向浮空岛北方的深林。"),
        # 场景2：暮色森林 (19..35)
        ("旁白", "踏入暮色森林，参天古木的枝叶间悬浮着点点淡蓝色的失控以太微粒，四周静得有些反常。"),
        ("四基米", "空气里的以太浓度比地图上标注的高了三倍，大家保持阵型，注意头顶的树冠。"),
        ("旁白", "话音未落，三道紫黑色的残影从灌木丛中猛然扑出！是被以太风暴侵蚀的晶壳魔狼！"),
        ("二基米", "来得正好！看我先手抢攻——风语长枪，疾风突刺！"),
        ("旁白", "二基米腾空跃起刺向领头魔狼，请进行【灵巧 d10 + 力量 d8】命中检定！"),
        ("骰娘", "<二基米>的【灵巧 d10 + 力量 d8】攻击检定结果为：[8 + 4] = 12（HR：8），命中目标，造成 18 点物理伤害！"),
        ("旁白", "长枪带着青色风压贯穿魔狼侧腹，但另外两只魔狼已顺势合围扑向后排的大基米！"),
        ("大基米", "休想靠近！元素使法术——炎弹！消耗二十点魔力，同时锁定两只魔狼！ (HP 42/42 MP 40/60 IP 6/6)"),
        ("骰娘", "<大基米>的【洞察 d10 + 意志 d8】施法检定结果为：[9 + 6] = 15（HR：9），法术命中！对两只目标各造成 24 点火系伤害！"),
        ("旁白", "炽热火球在林间轰然炸开，火光映亮了整片树影，两只魔狼发出一声哀鸣踉跄后退。"),
        ("四基米", "它们还没倒下，正在蓄力反扑！我消耗两点道具点，调配冰霜以太药剂封住它们的退路！ (HP 50/50 MP 50/50 IP 6/8)"),
        ("旁白", "透明药瓶在魔狼脚下碎裂，霜雾瞬间凝结成冰晶锁链，彻底迟滞了魔狼的动作。"),
        ("二基米", "漂亮四妹！趁它们动弹不得，我来收尾——双连风刃斩！"),
        ("骰娘", "<二基米>的【灵巧 d10 + 力量 d8】攻击检定结果为：[7 + 7] = 14（HR：7），大成功！触发机会，一击清场！"),
        ("旁白", "凌厉的苍蓝剑气呼啸掠过，三只晶壳魔狼化作纯净的以太光点消散在暮色林间。"),
        ("大基米", "呼……总算有惊无险。穿过前面那片枯树林，就是通往遗迹的金色荒漠了。"),
        ("四基米", "刚才大姐消耗了不少魔力，趁还没进沙漠，先记好补给状态，别掉以轻心。"),
        # 场景3：金色沙漠 (36..51)
        ("旁白", "走出密林，眼前豁然展开一片漫天黄沙的金色沙漠，远方地平线上矗立着半掩在沙丘里的古代碑林。"),
        ("二基米", "好热啊……浮空岛上怎么会有这么大一片沙漠，鞋子里全灌满沙子啦！"),
        ("大基米", "这是古代以太炉长期散热烤干地表形成的荒漠。看那边，古代碑林中央刻着开启遗迹封印的星象阵。"),
        ("旁白", "突然间，狂暴的金色沙暴卷地而起，碑林四周的符文石柱开始剧烈摇晃。必须合作解读星象铭文才能稳住传送阵——请进行团队检定，难度 13！"),
        ("四基米", "我来当团队检定协助者，先用便携测绘仪校准石柱倾角！"),
        ("骰娘", "<四基米>的【洞察 d8 + 灵巧 d8】协助检定结果为：[6 + 5] = 11，协助成功！为领队提供 +1 检定加值与羁绊呼应！"),
        ("大基米", "收到坐标！那我立刻按星轨顺序触发中央符文——请看我的！"),
        ("旁白", "就在大基米按下石碑的瞬间，脚下流沙骤然塌陷！四基米抢步上前试图拉住大基米，请进行【灵巧 d8 + 力量 d8】危机豁免检定！"),
        ("骰娘", "<四基米>的【灵巧 d8 + 力量 d8】检定结果为：[1 + 1] = 2，大失败！对手获得机会，沙暴符文雷光当场反噬！"),
        ("四基米", "呜啊——！符文电流顺着护臂蹿上来了！ (HP 22/50 MP 50/50 IP 6/8)"),
        ("旁白", "一道刺目雷弧击中四基米的盾牌，她的生命值骤降至半数以下，正式陷入「危机」状态！"),
        ("二基米", "四妹！！你没事吧？刚才替大姐挡下那一下太险了！"),
        ("大基米", "对不起四妹，是我没看清流沙下的暗纹陷阱！快退后，别硬撑！"),
        ("四基米", "别慌，我可是圣殿骑士兼炼金术士。咏唱治愈术！消耗十点魔力，生命值恢复四十点！ (HP 50/50 MP 40/50 IP 6/8)"),
        ("旁白", "温柔的翡翠星光环绕在四基米周身，灼伤的焦痕迅速愈合，她的气息重新稳固下来。"),
        ("大基米", "趁着星象阵重新点亮，我也消耗两点道具点喝下以太浓缩剂，回复魔力准备进遗迹！ (HP 42/42 MP 60/60 IP 4/6)"),
        # 场景4：古代浮空遗迹 (52..70)
        ("旁白", "伴随着低沉的轰鸣，沙漠中央的碑林缓缓向两侧分开，露出一条通往地底古代浮空遗迹的发光阶梯。"),
        ("旁白", "沿着发光石阶深入地底，宏伟的古代遗迹展现在眼前，幽蓝水晶沿着穹顶脉动，仿佛一颗仍在跳动的巨型心脏。"),
        ("四基米", "这里的机关纹路和外界完全不同，每一块地砖下面都连着高压魔导回路，千万别乱踩。"),
        ("二基米", "咦？大姐你看那座石像底座上刻着的文字，好像不是普通的警示语，更像是……一封告别信？"),
        ("大基米", "我来看看……「致后来者：若星核再度鸣响，请勿憎恨沉睡的守望者，它只是在等待永不归来的主人。」"),
        ("旁白", "话音刚落，遗迹尽头的青铜巨门轰然洞开！一股令人窒息的古老魔力如潮水般涌了出来。"),
        ("旁白", "一尊高达十米的白金星核魔像缓步走出阴影，胸口裂开的晶核正不断溢散出猩红雷光！"),
        ("四基米", "果然是星核守护魔像！它的胸口核心已经出现了裂纹，所以才会把整座浮空岛的以太都搅乱！"),
        ("大基米", "它并没有邪恶意图，只是坏掉的守护程序一直在强行维持浮空岛不坠落……我们必须用外力打断它的过载循环！"),
        ("二基米", "也就是说，只要狠狠把它的暴走外壳敲醒、再让大姐净化核心就行了对吧！"),
        ("旁白", "星核魔像举起白金巨臂，发出仿佛来自千年前的悲鸣，一道炽白光柱直冲遗迹穹顶！"),
        ("四基米", "糟糕！它在把整座大厅抬升到高空云层之上，地面要裂开了！抓紧我！"),
        ("旁白", "遗迹大厅在剧烈震颤中破土而出，带着三人与魔像一路冲上万里高空的极光雪巅！"),
        ("二基米", "哇啊——这就是传说中的 Boss 战换场转阶段吗？！太帅但也太吓人了吧！"),
        ("大基米", "站稳阵脚！魔像启动了古代物理护盾，普通斩击会被大幅减伤，必须先打破它的护盾机制！"),
        ("旁白", "魔像双眸亮起耀眼金芒，宣告终极形态降临——请全员确认状态，准备迎战星核守护魔像！"),
        ("四基米", "我的盾牌已经架好了，大姐和二姐放心输出，前排交给我顶住！"),
        ("二基米", "既然是最终战，那我也彻底认真起来了！风语长枪，全功率共鸣！"),
        ("大基米", "让我们一起把这座浮空岛的星光夺回来吧！"),
        # 场景5：极光雪巅决战 (71..90)
        ("旁白", "凛冽的雪风在万米高空的遗迹平台呼啸，绚烂极光在魔像身后如幕布般铺开，决战正式打响！"),
        ("旁白", "星核魔像率先发难，双臂汇聚炽烈星爆轰向平台中央——整片地面瞬间化作翻涌火海！"),
        ("骰娘", "<星核魔像>的【过载星爆】全员范围攻击命中！对前排造成 26 点火焰伤害，后排受到余波震荡！"),
        ("四基米", "唔……好猛的冲击波！我替大姐挡下大部分伤害，但护盾快撑不住了！ (HP 24/50 MP 40/50 IP 6/8)"),
        ("大基米", "我也被余波擦到了！魔像的过载能量正在飙升，下一回合它就会引爆整颗星核！ (HP 26/42 MP 60/60 IP 4/6)"),
        ("二基米", "决不能让它引爆！看我冲上高台斩断它胸口的护盾晶环！"),
        ("旁白", "二基米顶着暴风雪跃至半空，挥枪斩向魔像核心——请进行【灵巧 d10 + 力量 d8】破盾检定，难度 14！"),
        ("骰娘", "<二基米>的【灵巧 d10 + 力量 d8】检定结果为：[3 + 4] = 7，未达到难度 14，攻击被魔像护盾弹开！"),
        ("二基米", "可恶，风雪太大滑偏了……不！我绝不在这里停下！"),
        ("二基米", "我援用我的主题特质「星海领航的约定」，消耗一点命运点——请求重掷这关键一击！"),
        ("旁白", "羁绊的光辉在二基米的长枪上骤然绽放！命运的齿轮逆转，请重新掷出【灵巧 d10 + 力量 d8】！"),
        ("骰娘", "<二基米>消耗命运点重掷【灵巧 d10 + 力量 d8】结果为：[8 + 8] = 16（HR：8），双 8 大成功！！触发绝佳机会！"),
        ("二基米", "中了！！苍蓝风雷贯穿护盾——把你的古代装甲给我彻底碎掉吧！！"),
        ("旁白", "伴随震耳欲聋的晶裂声，白金护盾在耀眼雷光与金色星芒中化作漫天碎片，魔像的星核彻底暴露在众人眼前！"),
        ("四基米", "就是现在大姐！我消耗两点道具点投出增幅以太结晶，帮你把魔力回路推到极限！ (HP 24/50 MP 40/50 IP 4/8)"),
        ("大基米", "干得漂亮二妹、四妹！接好我的最终奥义——元素使法术，焰流！消耗二十点魔力，造成【高值 + 25】火系伤害，无视一切抵抗相性！ (HP 26/42 MP 40/60 IP 4/6)"),
        ("骰娘", "<大基米>的【洞察 d10 + 意志 d8】施法检定结果为：[10 + 7] = 17（HR：10），法术完美命中！造成 35 点无视抵抗的火系终结伤害！"),
        ("旁白", "璀璨的金色焰流如流星般洞穿暴走的星核，将积压百年的失控能量瞬间蒸发净化！"),
        ("旁白", "星核魔像动作缓缓停住，胸口的猩红雷光褪去，重新化作柔和宁静的蔚蓝星辉。它向着三人微微颔首，仿佛终于卸下了千年的重担。"),
        ("四基米", "它……平静下来了。天空里的以太风暴也在慢慢消散呢。"),
        # 场景6：星港现代街景凯旋 (91..100)
        ("旁白", "清晨的阳光重新照亮繁华的星港大道，浮空岛平稳地航行在云海之间，街道上响起市民欢呼的掌声。"),
        ("大基米", "公会不仅全额发放了三千泽尼特赏金，还把我们净化星核魔像的事迹写进了星港编年史呢。 (HP 42/42 MP 60/60 IP 6/6)"),
        ("二基米", "耶！刚才那一记消耗命运点重掷出的双 8 大成功，绝对是我今年最帅的名场面！ (HP 48/48 MP 40/40 IP 6/6)"),
        ("四基米", "哼，明明最后差点因为乱冲被弹飞，还好有大姐的焰流和我的治疗术兜底啦。 (HP 50/50 MP 50/50 IP 8/8)"),
        ("二基米", "哎呀别拆穿我嘛四妹！今天我请客，街角那家新开的甜品店热可可随便喝！"),
        ("大基米", "哈哈，那我可就不客气啦。对了，这次冒险大家各自都收获了宝贵的经验值，也加深了彼此的羁绊。"),
        ("四基米", "下一次无论要去哪个世界、哪个深渊还是星海，只要咱们姐妹还在一起，就什么都不怕。"),
        ("二基米", "一言为定！下一个委托，咱们也要拿下最帅的大成功！"),
        ("大基米", "那么，今天的冒险故事就先写到这里——敬星光，也敬每一位热爱跑团的旅人！"),
        ("旁白", "【全剧终 · 《最终物语 FU》100 句全功能演示剧场圆满落幕，欢迎体验自由拖拽舞台、四轨时间轴与三路导出！】"),
    ]

    scene_start_set = {sc["start_line"] for sc in scenes}
    stat_tail_re = re.compile(r"\s*\((HP\s+\S+\s+MP\s+\S+\s+IP\s+\S+)\)\s*$")
    stat_item_re = re.compile(r"(HP|MP|IP)\s+(\d+/\d+)")
    live_stats: dict[str, dict[str, str]] = {
        k: dict(v["stats"]) for k, v in characters.items()
    }

    lines_out: list[dict[str, Any]] = []
    for idx, (spk, raw_txt) in enumerate(raw_script):
        txt = raw_txt
        m_st = stat_tail_re.search(txt)
        if m_st:
            parsed_st = {mk: mv for mk, mv in stat_item_re.findall(m_st.group(1))}
            if parsed_st:
                live_stats.setdefault(spk, {}).update(parsed_st)
            txt = txt[: m_st.start()].strip()

        is_dice = spk == "骰娘"
        emo = "serious" if is_dice else detect_emotion(txt)
        if idx == 13:
            emo = "surprised"
        elif idx == 15:
            emo = "scared"
        elif idx == 44:
            emo = "scared"
        elif idx == 82:
            emo = "happy"

        dice_obj: dict[str, Any] | None = None
        sfx_rel = ""
        if is_dice:
            dice_obj = detect_dice_roll(txt) or {
                "expr": "2D6",
                "result": "",
                "outcome": "normal",
                "label": "检定报点",
            }
            if idx == 72:
                dice_obj = {
                    "expr": "过载星爆",
                    "result": "26伤害",
                    "outcome": "fail",
                    "label": "星核魔像 · 过载星爆全员命中",
                }
            elif idx == 77:
                dice_obj = {
                    "expr": "D10+D8",
                    "result": "3+4=7",
                    "outcome": "fail",
                    "label": "D10+D8 = 3+4=7 未达难度 14",
                }
            elif idx == 81:
                dice_obj = {
                    "expr": "D10+D8",
                    "result": "8+8=16",
                    "outcome": "crit_success",
                    "label": "双 8 大成功！！绝佳机会",
                }
            elif idx == 31:
                dice_obj = {
                    "expr": "D10+D8",
                    "result": "7+7=14",
                    "outcome": "crit_success",
                    "label": "双 7 大成功！触发机会",
                }
            elif idx == 43:
                dice_obj = {
                    "expr": "D8+D8",
                    "result": "1+1=2",
                    "outcome": "crit_fail",
                    "label": "双 1 大失败！沙暴雷光反噬",
                }
            sfx_rel = _default_sfx_for_line(dice_obj, emo, False)
        elif idx in scene_start_set:
            sfx_rel = "assets/sfx/sfx_scene_whoosh.wav"
        elif idx == 13:
            sfx_rel = "assets/sfx/sfx_shock.wav"
        elif idx == 48:
            sfx_rel = "assets/sfx/sfx_chime.wav"
        elif idx in (27, 71, 87):
            sfx_rel = "assets/sfx/sfx_hit.wav"

        lines_out.append(
            {
                "id": f"ln_{idx + 1}",
                "speaker": spk,
                "text": txt,
                "emotion": emo,
                "stats": dict(live_stats.get(spk, {})),
                "sfx": sfx_rel,
                "bgm": "",
                "dice": dice_obj,
                "is_dice": is_dice,
            }
        )

    # Pre-mount 8 transparent FX overlays onto their signature showcase moments (1-based line numbers -> 0-based index)
    fx_mounts: list[tuple[int, str, str, float, float, float]] = [
        (14, "fx_shock_mark.png", "震惊符号贴纸", 68.0, 28.0, 0.85),
        (16, "fx_sweat_drop.png", "冷汗符号贴纸", 66.0, 28.0, 0.85),
        (10, "fx_dice_roll.gif", "掷骰旋转动效", 50.0, 38.0, 0.95),
        (24, "fx_dice_roll.gif", "掷骰旋转动效", 50.0, 38.0, 0.95),
        (27, "fx_dice_roll.gif", "掷骰旋转动效", 50.0, 38.0, 0.95),
        (41, "fx_dice_roll.gif", "掷骰旋转动效", 50.0, 38.0, 0.95),
        (78, "fx_dice_roll.gif", "掷骰旋转动效", 50.0, 38.0, 0.95),
        (28, "fx_fire_burst.png", "炎弹烈焰特效", 50.0, 42.0, 1.15),
        (88, "fx_fire_burst.png", "焰流烈焰特效", 50.0, 42.0, 1.2),
        (32, "fx_crit_sparkle.gif", "大成功星芒动效", 50.0, 36.0, 1.15),
        (82, "fx_crit_sparkle.gif", "大成功星芒动效", 50.0, 36.0, 1.2),
        (33, "fx_slash_lightning.gif", "风雷斩击动效", 50.0, 40.0, 1.15),
        (83, "fx_slash_lightning.gif", "风雷斩击动效", 50.0, 40.0, 1.2),
        (49, "fx_heal_aura.png", "治愈星光特效", 68.0, 46.0, 1.1),
        (72, "fx_explosion.gif", "过载星爆动效", 50.0, 40.0, 1.2),
    ]
    media_tracks: list[dict[str, Any]] = []
    for ov_seq, (line_num, fname, lbl, ox, oy, osc) in enumerate(fx_mounts, 1):
        rel = f"assets/fx/{fname}"
        if (EXT_ASSETS_DIR / "fx" / fname).is_file():
            media_tracks.append(
                {
                    "id": f"fx_fu_{ov_seq}",
                    "line_idx": line_num - 1,
                    "kind": "overlay",
                    "media_key": rel,
                    "label": f"特效：{lbl}",
                    "x": ox,
                    "y": oy,
                    "scale": osc,
                    "layer": "behind" if fname == "fx_heal_aura.png" else "front",
                }
            )

    return {
        "id": "demo_fu_theater",
        "title": "最终物语 FU · 100句全功能演示剧场（星核浮空岛之歌）",
        "frame_style": _default_frame_style(),
        "third_stat_label": "IP",
        "lines": lines_out,
        "scenes": scenes,
        "characters": characters,
        "media_tracks": media_tracks,
        "tts_settings": {"mute_dice_tts": True},
        "export_profile": {"fps": 30, "width": 1920, "height": 1080, "target": "jianying"},
    }
