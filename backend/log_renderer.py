"""Block 2: Rich TRPG Log Renderer, Magic-Byte Animated GIF Handler, Streaming Low-RAM Exporters, and Multi-Format Suite."""

from __future__ import annotations

import base64
import email
import gc
import hashlib
import html
import io
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Iterator, TextIO
from urllib.parse import quote

DEFAULT_PALETTE = [
    "#2563eb",  # 宝石蓝
    "#059669",  # 翡翠绿
    "#db2777",  # 樱桃粉
    "#7c3aed",  # 鸢尾紫
    "#ea580c",  # 琥珀橘
    "#0891b2",  # 深海青
    "#dc2626",  # 绯红
    "#b45309",  # 暖金棕
    "#9333ea",  # 幻紫
    "#475569",  # 石墨灰
]

_STUDIO_ROOT = Path(__file__).resolve().parent.parent
_EMBED_THUMB_CACHE_DIR = _STUDIO_ROOT / "workspace" / "assets" / ".embed_thumbs"
# 57 * 1024 = 58,368 bytes: exact multiple of 57 bytes (1 line of 76 base64 chars in RFC 2045 MIME)
_MIME_B64_CHUNK_BYTES = 57 * 1024
_TRANSPARENT_1PX_GIF = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"


def detect_image_mime_and_ext(header_or_path: bytes | Path | str) -> tuple[str, str, bool]:
    """Sniff true image MIME type, canonical extension, and whether it is an animated/GIF file from magic bytes.

    QQNT frequently stores `GIF89a` animated stickers/diagrams with a `.jpg` filename extension!
    Relying on filename suffix mislabels GIFs as `image/jpeg` and breaks animation playback.
    """
    head = b""
    fallback_ext = ".png"
    if isinstance(header_or_path, (bytes, bytearray)):
        head = bytes(header_or_path[:16])
    else:
        p = Path(header_or_path)
        fallback_ext = p.suffix.lower() or ".png"
        try:
            with p.open("rb") as fp:
                head = fp.read(16)
        except OSError:
            head = b""

    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif", True
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png", False
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg", False
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp", False
    if head.startswith(b"BM"):
        return "image/bmp", ".bmp", False

    if fallback_ext == ".gif":
        return "image/gif", ".gif", True
    if fallback_ext in (".jpg", ".jpeg"):
        return "image/jpeg", ".jpg", False
    if fallback_ext == ".webp":
        return "image/webp", ".webp", False
    return "image/png", ".png", False


def prepare_optimized_embed_image(
    src_path: Path,
    *,
    compress_oversized: bool = True,
    max_dim: int = 1440,
    jpeg_quality: int = 84,
    force_word_compat: bool = False,
) -> tuple[Path, str, str, bool]:
    """Return `(effective_path, mime_type, ext, is_gif)` for embedding into `.html` / `.doc` / `.pdf`.

    - Animated GIFs (`GIF87a`/`GIF89a`) are ALWAYS preserved 100% untouched unless `force_word_compat=True`.
    - Small static images (`<= 260 KB`) are returned untouched at zero CPU cost (except `.webp` when `force_word_compat=True`).
    - Oversized static screenshots/maps (e.g. 5-12 MB 4K uncompressed QQNT PNGs) are downscaled once
      into `workspace/assets/.embed_thumbs/` (max 1440px, quality 84), cutting file & RAM footprint by 90-98%.
    """
    mime, true_ext, is_gif = detect_image_mime_and_ext(src_path)
    if not force_word_compat and (is_gif or not compress_oversized):
        return src_path, mime, true_ext, is_gif

    try:
        st = src_path.stat()
    except OSError:
        return src_path, mime, true_ext, is_gif

    need_word_convert = force_word_compat and (true_ext not in (".jpg", ".png") or is_gif)
    if not need_word_convert and (not compress_oversized or st.st_size <= 260 * 1024):
        return src_path, mime, true_ext, is_gif

    cache_tag = "wc" if force_word_compat else "std"
    cache_sig = hashlib.sha1(
        f"{src_path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{max_dim}|{jpeg_quality}|{cache_tag}".encode("utf-8", errors="ignore")
    ).hexdigest()[:22]

    _EMBED_THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_jpg = _EMBED_THUMB_CACHE_DIR / f"{cache_sig}.jpg"
    cached_png = _EMBED_THUMB_CACHE_DIR / f"{cache_sig}.png"
    cached_webp = _EMBED_THUMB_CACHE_DIR / f"{cache_sig}.webp"
    if cached_jpg.is_file():
        return cached_jpg, "image/jpeg", ".jpg", False
    if force_word_compat and cached_png.is_file():
        return cached_png, "image/png", ".png", False
    if not force_word_compat and cached_webp.is_file():
        return cached_webp, "image/webp", ".webp", False

    try:
        from PIL import Image, ImageOps

        with Image.open(src_path) as im_raw:
            sw, sh = im_raw.size
            if sw <= 0 or sh <= 0 or sw * sh > 36_000_000:
                return src_path, mime, true_ext, is_gif
            # Skip multi-frame animated WebP/APNG so animations stay intact (HTML mode only)
            if not force_word_compat and getattr(im_raw, "is_animated", False) and getattr(im_raw, "n_frames", 1) > 1:
                return src_path, mime, true_ext, True
            if force_word_compat and getattr(im_raw, "is_animated", False):
                im_raw.seek(0)

            im = ImageOps.exif_transpose(im_raw)
            im = _normalize_pil_16bit(im)
            w, h = im.size
            if max(w, h) > max_dim:
                im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

            has_transparency = False
            if im.mode in ("RGBA", "LA"):
                alpha_min, _ = im.getchannel("A").getextrema()
                has_transparency = alpha_min < 250
            elif im.mode == "P" and "transparency" in im.info:
                im = im.convert("RGBA")
                alpha_min, _ = im.getchannel("A").getextrema()
                has_transparency = alpha_min < 250

            buf = io.BytesIO()
            if has_transparency:
                if force_word_compat:
                    out_mime, out_ext, dst_cache = "image/png", ".png", cached_png
                    im.save(buf, format="PNG", optimize=True)
                else:
                    out_mime, out_ext, dst_cache = "image/webp", ".webp", cached_webp
                    im.save(buf, format="WEBP", quality=jpeg_quality, method=4)
            else:
                out_mime, out_ext, dst_cache = "image/jpeg", ".jpg", cached_jpg
                if im.mode != "RGB":
                    if im.mode in ("RGBA", "LA"):
                        bg_im = Image.new("RGB", im.size, (255, 255, 255))
                        bg_im.paste(im.convert("RGBA"), mask=im.convert("RGBA").getchannel("A"))
                        im = bg_im
                    else:
                        im = im.convert("RGB")
                im.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)

            comp_bytes = buf.getvalue()
            if comp_bytes and (need_word_convert or len(comp_bytes) < int(st.st_size * 0.88)):
                dst_cache.write_bytes(comp_bytes)
                return dst_cache, out_mime, out_ext, False
    except Exception:
        pass

    return src_path, mime, true_ext, is_gif


def _stream_file_as_mime_base64(src_path: Path, out_fp: BinaryIO) -> None:
    """Stream `src_path` into `out_fp` as 76-column CRLF-wrapped RFC 2045 Base64 with < 150 KB peak memory."""
    with src_path.open("rb") as rfp:
        while True:
            chunk = rfp.read(_MIME_B64_CHUNK_BYTES)
            if not chunk:
                break
            # base64.encodebytes wraps every 76 chars with `\n` in C; convert `\n` -> `\r\n` for MHTML
            b64_chunk = base64.encodebytes(chunk).replace(b"\n", b"\r\n")
            out_fp.write(b64_chunk)


_HEX6_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX3_RE = re.compile(r"^#?([0-9a-fA-F]{3})$")


def _normalize_pil_16bit(im: Any) -> Any:
    """Scale 16-bit grayscale images (`I;16` / `I`) down to 8-bit `L` before RGBA/RGB conversion."""
    if getattr(im, "mode", "") in ("I;16", "I;16L", "I;16B", "I"):
        return im.point(lambda p: p * (1.0 / 256.0)).convert("L")
    return im


def _sanitize_hex_color(raw: Any, fallback: str = "#2563eb") -> str:
    """Strictly validate hex color (`#rgb` or `#rrggbb`) to eliminate HTML/CSS attribute injection."""
    s = str(raw or "").strip()
    m6 = _HEX6_RE.match(s)
    if m6:
        return f"#{m6.group(1).lower()}"
    m3 = _HEX3_RE.match(s)
    if m3:
        a, b, c = m3.group(1).lower()
        return f"#{a}{a}{b}{b}{c}{c}"
    return fallback


def _ensure_readable_on_theme(hex_col: str, dark_theme: bool) -> str:
    """Adjust overly pale pastel colors on white theme or overly dark colors on dark theme."""
    safe_col = _sanitize_hex_color(hex_col, "#2563eb")
    h = safe_col.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    if not dark_theme and lum > 175:
        r, g, b = int(r * 0.52), int(g * 0.52), int(b * 0.58)
        return f"#{r:02x}{g:02x}{b:02x}"
    if dark_theme and lum < 85:
        r, g, b = min(255, r + 110), min(255, g + 110), min(255, b + 110)
        return f"#{r:02x}{g:02x}{b:02x}"
    return safe_col


_DICE_CRIT_RE = re.compile(r"(大成功|极限成功|双10|\[7\+7\]|\[8\+8\]|\[10\+10\])")
_DICE_FUMBLE_RE = re.compile(r"(大失败|\[1\+1\])")
_DICE_ROLL_RE = re.compile(r"(^[.。]r\S*|掷出了|检定|暗骰|豁免|先攻)")
_RAW_CMD_TRIGGER_RE = re.compile(
    r"^[.。]\s*(?:init|jrrp|help|bot|log|ra|rc|rd|rh|rb|rp|sc|st|nn|en|ri|li|ti|r)(?![A-Za-z_])",
    re.IGNORECASE,
)
_DICE_BOT_NAME_RE = re.compile(
    r"(?i)(?:^|[\s\[\(【（])(?:骰娘|海豹骰?|赵骰|塔骰|DiceBot|SealDice)(?:$|[\s\]\)】）\d_-])"
)


def is_dice_bot_message(msg: dict[str, Any], clean_name: str = "") -> bool:
    """Detect whether a message came from a dice bot (`is_dice` flag or common bot sender names)."""
    if msg.get("is_dice") or msg.get("isDice"):
        return True
    cand = str(clean_name or msg.get("clean_name") or msg.get("sender_name") or "").strip()
    if not cand:
        return False
    return bool(_DICE_BOT_NAME_RE.search(cand))


def is_raw_dice_command_line(txt: str) -> bool:
    """#11: Detect raw player command trigger lines like `.ra 侦查`, `.r 1d100`, `.st hp-3` (while keeping bot settlement replies)."""
    s = (txt or "").strip()
    if not s or "\n" in s:
        return False
    return bool(_RAW_CMD_TRIGGER_RE.match(s))


_CN_PUNCT_PROTECT_RE = re.compile(r"(`[^`]+`|https?://\S+)")


def _normalize_cn_punct_segment(seg: str) -> str:
    s = re.sub(r"\.{3,}", "……", seg)
    chars = list(s)
    open_idx: int | None = None
    for i, ch in enumerate(chars):
        if ch != '"':
            continue
        if open_idx is None:
            # Skip inch marks like 27" directly following a digit when not closing an open quote
            if i > 0 and chars[i - 1].isdigit():
                continue
            open_idx = i
        else:
            chars[open_idx] = "「"
            chars[i] = "」"
            open_idx = None
    return "".join(chars)


def normalize_chinese_punctuation(txt: str) -> str:
    """#11: Safely normalize paired straight ASCII quotes and ellipsis into Chinese typography while skipping code/URLs/inch marks."""
    if not txt:
        return txt
    parts = _CN_PUNCT_PROTECT_RE.split(txt)
    for idx in range(0, len(parts), 2):
        if parts[idx]:
            parts[idx] = _normalize_cn_punct_segment(parts[idx])
    return "".join(parts)


_MULTI_GRP_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*(.+)$")


def assign_speaker_colors(speakers: list[str], saved_colors: dict[str, str]) -> dict[str, str]:
    """Assign deterministic per-character hex colors while honoring per-group saved preferences (including `[群名] 角色` multi-group prefixes)."""
    out: dict[str, str] = {}
    base_assigned: dict[str, str] = {}
    for k, v in (saved_colors or {}).items():
        clean_v = _sanitize_hex_color(v, "")
        if clean_v:
            out[k] = clean_v
            base_assigned[k] = clean_v
            m_k = _MULTI_GRP_PREFIX_RE.match(k)
            if m_k:
                base_assigned.setdefault(m_k.group(1).strip(), clean_v)
    idx = 0
    for spk in speakers:
        if spk not in out or not out[spk]:
            m_pref = _MULTI_GRP_PREFIX_RE.match(spk)
            base_spk = m_pref.group(1).strip() if m_pref else spk
            if base_spk in base_assigned:
                out[spk] = base_assigned[base_spk]
                continue
            up = base_spk.upper()
            if any(k in base_spk for k in ("骰", "Dice", "dice")):
                col = "#b45309"
            elif up in ("GM", "KP", "DM") or any(k in base_spk for k in ("旁白", "主持", "[GM]", "【GM】", "[KP]", "【KP】")):
                col = "#334155"
            else:
                col = DEFAULT_PALETTE[idx % len(DEFAULT_PALETTE)]
                idx += 1
            out[spk] = col
            base_assigned.setdefault(base_spk, col)
    return out


def _iter_all_message_images(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Yield images from both top-level messages and recursively nested merged-forward dialogs."""
    found: list[dict[str, Any]] = []
    for m in messages:
        for im in m.get("images") or []:
            found.append(im)
        fwd = m.get("forward")
        if isinstance(fwd, dict) and fwd.get("messages"):
            found.extend(_iter_all_message_images(fwd["messages"]))
    return found


def archive_session_images(
    messages: list[dict[str, Any]],
    assets_dir: Path,
    *,
    min_size_kb: int = 0,
) -> dict[str, str]:
    """Copy local QQNT cached images by MD5 into workspace `assets/` with magic-byte-corrected extensions (`.gif` preserved!)."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    md5_to_rel: dict[str, str] = {}
    min_bytes = max(0, int(min_size_kb)) * 1024
    seen_src: set[str] = set()

    for im in _iter_all_message_images(messages):
        lp = str(im.get("local_path") or "").strip()
        if not lp or lp in seen_src:
            continue
        seen_src.add(lp)
        src = Path(lp)
        if not src.is_file():
            continue
        try:
            sz = src.stat().st_size
        except OSError:
            continue
        if min_bytes > 0 and sz < min_bytes:
            continue
        # Always hash actual file bytes so colliding/spoofed message metadata md5 never overwrites distinct images
        try:
            h_md5 = hashlib.md5()
            with src.open("rb") as rfp:
                for chunk in iter(lambda: rfp.read(65536), b""):
                    h_md5.update(chunk)
            md5 = h_md5.hexdigest()
        except OSError:
            md5 = hashlib.md5(f"{src.resolve()}|{sz}".encode("utf-8", errors="ignore")).hexdigest()
        _mime, true_ext, _is_gif = detect_image_mime_and_ext(src)
        dst_name = f"{md5}{true_ext}"
        dst = assets_dir / dst_name
        if not dst.is_file():
            try:
                shutil.copy2(src, dst)
            except OSError:
                continue
        md5_to_rel[lp] = f"../assets/{dst_name}"
        md5_to_rel[md5] = str(dst.resolve().as_posix())
    return md5_to_rel


def _strip_media_markers(txt: str, has_forward: bool = False) -> str:
    s = re.sub(r"\[(?:图片|表情图)#\d+[^\]]*\]", "", txt or "")
    if has_forward:
        s = re.sub(r"\[合并转发[^\]]*\]", "", s)
    return s.strip()


def _iter_rich_html_log_chunks(
    *,
    title: str,
    messages: list[dict[str, Any]],
    status_events_by_msgid: dict[str, dict[str, Any]],
    speaker_colors: dict[str, str],
    parse_card_fn: Any,
    is_ooc_fn: Any,
    is_exempt_fn: Any,
    filter_mode: str = "all",
    exempt_tokens: list[str] | None = None,
    speaker_style: str = "clean_name",
    inject_status_events: bool = True,
    dark_theme: bool = False,
    warm_theme: bool = False,
    hide_raw_commands: bool = False,
    hide_dice_bot: bool = False,
    hide_timestamps: bool = False,
    hide_qq_uin: bool = True,
    highlight_dice_badges: bool = True,
    normalize_cn_punct: bool = False,
    include_private_whispers: bool = True,
    custom_dice_re: re.Pattern[str] | None = None,
    embed_images_base64: bool = False,
    local_file_uri_images: bool = False,
    compress_images: bool = True,
    image_url_prefix: str = "/api/local-image?path=",
    expand_forwards_by_default: bool = False,
    interactive_toolbar: bool = True,
    mhtml_file_collector: list[dict[str, Any]] | None = None,
) -> Iterator[str]:
    """Stream HTML log fragments sequentially so peak RAM stays flat even with hundreds of images."""
    exempt_list = exempt_tokens or []
    if dark_theme:
        bg, fg, card_bg, _card_hover, muted, border_col, ev_fg, ev_bg = (
            "#0b0f19", "#e2e8f0", "#131b2e", "#19233a", "#64748b", "#1e293b", "#7dd3fc", "#131b2e"
        )
        whisper_bg, whisper_border, whisper_head = "#1a1829", "#7c3aed", "#c4b5fd"
    elif warm_theme:
        bg, fg, card_bg, _card_hover, muted, border_col, ev_fg, ev_bg = (
            "#fbf7ef", "#2d241b", "#f3ece0", "#ebe1d0", "#8b7b68", "#dfd3be", "#9a3412", "#fef3c7"
        )
        whisper_bg, whisper_border, whisper_head = "#f6efe2", "#b45309", "#92400e"
    else:
        bg, fg, card_bg, _card_hover, muted, border_col, ev_fg, ev_bg = (
            "#ffffff", "#1e293b", "#f8fafc", "#f1f5f9", "#94a3b8", "#e2e8f0", "#0369a1", "#f0f9ff"
        )
        whisper_bg, whisper_border, whisper_head = "#faf5ff", "#a855f7", "#6b21a8"

    is_mhtml = mhtml_file_collector is not None
    seen_mhtml_map: dict[str, str] = {}

    def _fmt_spk_uin(name_s: str, msg_obj: dict[str, Any]) -> str:
        if hide_qq_uin:
            return name_s
        u_s = str(msg_obj.get("sender_uin") or "").strip()
        return f"{name_s}(QQ:{u_s})" if u_s else name_s
    # Deduplicated single-file offline image pack: `dedup_key -> (pack_id, effective_path, mime)`
    dedup_embed_pack: dict[str, tuple[str, Path, str]] = {}
    seen_local_uri_map: dict[str, tuple[str, bool]] = {}
    real_file_md5_cache: dict[str, str] = {}

    def _file_content_dedup_key(path_obj: Path, fallback_lp: str) -> str:
        if fallback_lp in real_file_md5_cache:
            return real_file_md5_cache[fallback_lp]
        try:
            h_md5 = hashlib.md5()
            with path_obj.open("rb") as rfp:
                for chunk in iter(lambda: rfp.read(65536), b""):
                    h_md5.update(chunk)
            key = h_md5.hexdigest()
        except OSError:
            key = fallback_lp
        real_file_md5_cache[fallback_lp] = key
        return key

    def _resolve_img_tag(im: dict[str, Any], max_large: str = "520px") -> str:
        lp = str(im.get("local_path") or "").strip()
        if not lp:
            return '<span class="missing-img">[未缓存原图]</span>'
        p = Path(lp)
        dedup_k = _file_content_dedup_key(p, lp) if p.is_file() else (str(im.get("md5") or "").strip().lower() or lp)
        src_attr = ""
        pack_key_attr = ""
        is_gif = False

        if p.is_file():
            if is_mhtml:
                if dedup_k not in seen_mhtml_map:
                    opt_p, mime, true_ext, is_gif = prepare_optimized_embed_image(
                        p,
                        compress_oversized=compress_images,
                        max_dim=1080,
                        jpeg_quality=82,
                        force_word_compat=True,
                    )
                    idx_part = len(mhtml_file_collector) + 1  # type: ignore[arg-type]
                    cid_name = f"img_{idx_part}{true_ext}"
                    loc_url = f"cid:{cid_name}"
                    mhtml_file_collector.append(  # type: ignore[union-attr]
                        {
                            "cid": cid_name,
                            "location": loc_url,
                            "mime": mime,
                            "path": opt_p,
                        }
                    )
                    seen_mhtml_map[dedup_k] = loc_url
                src_attr = seen_mhtml_map[dedup_k]
            elif local_file_uri_images:
                if dedup_k not in seen_local_uri_map:
                    opt_p, _mime, _ext, is_gif = prepare_optimized_embed_image(p, compress_oversized=compress_images)
                    seen_local_uri_map[dedup_k] = (opt_p.resolve().as_uri(), is_gif)
                src_attr, is_gif = seen_local_uri_map[dedup_k]
            elif embed_images_base64:
                try:
                    fsize = p.stat().st_size
                except OSError:
                    fsize = 0
                if 0 < fsize <= 25 * 1024 * 1024:
                    if dedup_k not in dedup_embed_pack:
                        opt_p, mime, _ext, is_gif = prepare_optimized_embed_image(p, compress_oversized=compress_images)
                        pid = f"i{len(dedup_embed_pack) + 1}"
                        dedup_embed_pack[dedup_k] = (pid, opt_p, mime)
                    else:
                        pid, _opt_p, mime = dedup_embed_pack[dedup_k]
                        is_gif = mime == "image/gif"
                    src_attr = _TRANSPARENT_1PX_GIF
                    pack_key_attr = f' data-img-key="{pid}"'
            else:
                _mime, _ext, is_gif = detect_image_mime_and_ext(p)

        if not src_attr:
            src_attr = f"{image_url_prefix}{quote(lp)}"

        w = int(im.get("width") or 0)
        max_w = "220px" if (0 < w <= 320) else max_large
        gif_badge = '<span class="gif-pill">GIF</span>' if (is_gif and not is_mhtml and not local_file_uri_images) else ""
        if is_mhtml or local_file_uri_images:
            extra_attr = ""
        else:
            extra_attr = f'{pack_key_attr} loading="lazy" decoding="async" onclick="zoomImg(this.src)"'
        return f'<div class="img-wrap">{gif_badge}<img src="{src_attr}" style="max-width:{max_w};"{extra_attr} /></div>'

    def _render_forward_card(fwd: dict[str, Any], depth: int = 0) -> str:
        if not isinstance(fwd, dict):
            return ""
        f_title = str(fwd.get("title") or "合并转发的聊天记录")
        f_msgs = fwd.get("messages") or []
        f_prev = fwd.get("preview_lines") or []
        f_cnt = int(fwd.get("count") or len(f_msgs) or len(f_prev))

        inner_rows: list[str] = []
        filtered_prev_lines: list[str] = []
        if f_msgs:
            for sm in f_msgs:
                s_full = sm.get("sender_name") or sm.get("sender_uin") or "群成员"
                s_base, _ = parse_card_fn(s_full)
                s_clean = s_base or s_full
                s_imgs_list = sm.get("images") or []
                s_has_fwd = isinstance(sm.get("forward"), dict)
                s_raw_txt = sm.get("text") or ""
                if hide_dice_bot and is_dice_bot_message(sm, s_clean):
                    continue
                if hide_raw_commands and not s_imgs_list and not s_has_fwd and is_raw_dice_command_line(s_raw_txt):
                    continue
                if filter_mode == "ic_only" and not s_imgs_list and not s_has_fwd and not is_exempt_fn(sm, s_clean, exempt_list) and is_ooc_fn(s_raw_txt):
                    continue
                if filter_mode == "media_only" and not s_imgs_list and not s_has_fwd:
                    continue
                s_col = _ensure_readable_on_theme(speaker_colors.get(s_clean, "#0284c7"), dark_theme)
                s_disp = _fmt_spk_uin(s_clean if speaker_style == "clean_name" else s_full, sm)
                s_hms = (sm.get("time") or "").split(" ")[-1]
                s_ts_html = "" if hide_timestamps else f'<span class="ts">{html.escape(s_hms)}</span>'
                s_txt = _strip_media_markers(s_raw_txt, has_forward=s_has_fwd)
                if normalize_cn_punct:
                    s_txt = normalize_chinese_punctuation(s_txt)
                if len(filtered_prev_lines) < 4:
                    filtered_prev_lines.append(f"{s_disp}: {(s_txt or ('[图片]' if s_imgs_list else '[转发]'))[:60]}")
                q_sub = sm.get("quoted")
                q_html = (
                    f'<div class="quoted-line">回复 {html.escape(q_sub.get("sender",""))}: {html.escape(str(q_sub.get("text",""))[:80])}</div>'
                    if isinstance(q_sub, dict)
                    else ""
                )
                s_imgs = "".join(_resolve_img_tag(sim, max_large="420px") for sim in s_imgs_list)
                s_nested = _render_forward_card(sm["forward"], depth=depth + 1) if (s_has_fwd and depth < 3) else ""
                inner_rows.append(
                    f'<div class="fwd-msg-item">'
                    f'<div class="fwd-msg-head">'
                    f'<span class="fwd-spk" style="color:{s_col};">{html.escape(s_disp)}</span>'
                    f'{s_ts_html}'
                    f'</div>'
                    f'{q_html}'
                    f'{"<div class=\"fwd-msg-text\">" + html.escape(s_txt).replace(chr(10), "<br>") + "</div>" if s_txt else ""}'
                    f'{s_imgs}{s_nested}'
                    f'</div>'
                )
        else:
            for line in f_prev:
                pl_s = normalize_chinese_punctuation(str(line)) if normalize_cn_punct else str(line)
                if len(filtered_prev_lines) < 4:
                    filtered_prev_lines.append(pl_s[:80])
                inner_rows.append(f'<div class="fwd-msg-item"><div class="fwd-msg-text">{html.escape(pl_s)}</div></div>')

        prev_html = "".join(
            f'<div class="fwd-prev-line">{html.escape(str(line))}</div>'
            for line in (filtered_prev_lines if filtered_prev_lines else [str(x) for x in f_prev[:4]])
        )

        if is_mhtml:
            return (
                f'<div class="fwd-word-box">'
                f'<div class="fwd-title">💬 {html.escape(f_title)}（共 {f_cnt} 条内置对话）</div>'
                f'{"".join(inner_rows)}'
                f'</div>'
            )

        open_attr = " open" if expand_forwards_by_default else ""
        return (
            f'<details class="fwd-card"{open_attr}>'
            f'<summary class="fwd-summary">'
            f'<div class="fwd-title">💬 {html.escape(f_title)}</div>'
            f'<div class="fwd-preview-box">{prev_html}</div>'
            f'<div class="fwd-footer">'
            f'<span>共 {f_cnt} 条内置对话</span>'
            f'<span class="fwd-toggle-label"></span>'
            f'</div>'
            f'</summary>'
            f'<div class="fwd-dialog-list">{"".join(inner_rows)}</div>'
            f'</details>'
        )

    forward_card_count = sum(1 for m in messages if isinstance(m.get("forward"), dict))
    if interactive_toolbar and not is_mhtml:
        fwd_btn_html = (
            f'<button class="tb-btn" onclick="toggleAllForwards(true)">展开全部内置对话 ({forward_card_count})</button>'
            f'<button class="tb-btn" onclick="toggleAllForwards(false)">收起内置对话</button>'
            if forward_card_count > 0
            else ""
        )
        toolbar_html = (
            f'<div class="top-bar">'
            f'<h1>{html.escape(title)}</h1>'
            f'<div class="tb-actions">'
            f'{fwd_btn_html}'
            f'<button class="tb-btn" id="oocToggleBtn" onclick="toggleOocRows()">隐藏括号闲聊</button>'
            f'</div>'
            f'</div>'
            f'<div id="zoomOverlay" onclick="this.style.display=\'none\'"><img id="zoomTarget" src="" /></div>'
        )
    else:
        toolbar_html = f"<h1>{html.escape(title)}</h1>"

    yield f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>{html.escape(title)}</title>
<style>
  body {{ background:{bg}; color:{fg}; font-family:"HarmonyOS Sans SC","PingFang SC","Microsoft YaHei UI",sans-serif; font-size:14.5px; line-height:1.8; padding:24px 36px 48px; max-width:940px; margin:0 auto; }}
  .top-bar {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; border-bottom:1px solid {border_col}; padding-bottom:12px; margin-bottom:20px; }}
  .top-bar h1 {{ font-size:19px; font-weight:700; margin:0; border:none; padding:0; }}
  h1 {{ font-size:20px; font-weight:700; border-bottom:1px solid {border_col}; padding-bottom:12px; margin-bottom:20px; }}
  .tb-actions {{ display:flex; gap:6px; flex-wrap:wrap; }}
  .tb-btn {{ background:{card_bg}; color:{fg}; border:1px solid {border_col}; border-radius:7px; padding:4px 11px; font-size:12.5px; cursor:pointer; font-family:inherit; }}
  .tb-btn:hover {{ border-color:#0099ff; color:#0099ff; }}
  .msg-row {{ padding:5px 10px; border-radius:8px; margin-bottom:4px; word-break:break-word; }}
  @media screen {{
    .msg-row {{ content-visibility:auto; contain-intrinsic-size:auto 34px; }}
  }}
  .whisper-row {{ background:{whisper_bg}; border:1.5px dashed {whisper_border}; padding:8px 14px; margin:8px 0 8px 18px; border-radius:10px; }}
  .whisper-head {{ font-size:11.5px; font-weight:700; color:{whisper_head}; margin-bottom:3px; letter-spacing:0.3px; }}
  .ooc-row {{ opacity:0.7; font-style:italic; }}
  @media print {{
    .top-bar .tb-actions {{ display:none !important; }}
    body {{ padding: 8px 12px; max-width: 100%; }}
    .msg-row {{ content-visibility:visible !important; contain-intrinsic-size:none !important; }}
    .msg-row, .status-ev, details.fwd-card, .img-wrap {{ break-inside: avoid; page-break-inside: avoid; }}
  }}
  body.hide-ooc .ooc-row {{ display:none; }}
  .ts {{ color:{muted}; font-size:12px; font-family:Consolas,monospace; margin-right:8px; }}
  .spk {{ font-weight:700; margin-right:6px; }}
  .quoted-inline {{ font-size:12.5px; color:{muted}; background:{card_bg}; padding:1px 7px; border-radius:5px; margin-right:4px; }}
  .quoted-line {{ font-size:12px; color:{muted}; border-left:2px solid {border_col}; padding-left:8px; margin-bottom:3px; }}
  .status-ev {{ background:{ev_bg}; border-left:3px solid #0099ff; padding:8px 14px; margin:10px 0; border-radius:6px; font-size:13px; color:{ev_fg}; }}
  .badge {{ display:inline-block; font-size:11px; padding:1px 7px; border-radius:99px; margin-right:6px; font-weight:600; }}
  .badge.crit {{ background:#fef3c7; color:#b45309; border:1px solid #fde68a; }}
  .badge.fumble {{ background:#fee2e2; color:#b91c1c; border:1px solid #fecaca; }}
  .badge.roll {{ background:#e0f2fe; color:#0369a1; border:1px solid #bae6fd; }}
  .img-wrap {{ position:relative; display:inline-block; margin:8px 10px 6px 56px; vertical-align:top; }}
  .img-wrap img {{ display:block; border-radius:10px; border:1px solid {border_col}; height:auto; box-shadow:0 2px 8px rgba(0,0,0,0.06); cursor:zoom-in; }}
  .gif-pill {{ position:absolute; top:7px; right:7px; background:rgba(15,23,42,0.68); color:#fff; font-size:10px; font-weight:700; padding:1px 6px; border-radius:5px; pointer-events:none; letter-spacing:0.5px; }}
  .missing-img {{ font-size:12px; color:{muted}; margin-left:8px; }}

  details.fwd-card {{ margin:8px 0 8px 56px; max-width:560px; background:{card_bg}; border:1px solid {border_col}; border-radius:11px; overflow:hidden; transition:border-color 0.15s; }}
  details.fwd-card:hover {{ border-color:#0099ff; }}
  details.fwd-card > summary.fwd-summary {{ list-style:none; cursor:pointer; padding:11px 15px; user-select:none; }}
  details.fwd-card > summary.fwd-summary::-webkit-details-marker {{ display:none; }}
  .fwd-title {{ font-size:13.5px; font-weight:700; color:{fg}; margin-bottom:6px; }}
  .fwd-preview-box {{ font-size:12.5px; color:{muted}; line-height:1.6; border-left:2px solid #0099ff; padding-left:9px; margin-bottom:8px; }}
  .fwd-prev-line {{ white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
  details.fwd-card[open] .fwd-preview-box {{ display:none; }}
  .fwd-footer {{ display:flex; align-items:center; justify-content:space-between; font-size:12px; color:#0099ff; font-weight:600; border-top:1px solid {border_col}; padding-top:7px; }}
  details.fwd-card:not([open]) .fwd-toggle-label::after {{ content:"点击查看内置对话 ▾"; }}
  details.fwd-card[open] .fwd-toggle-label::after {{ content:"收起内置对话 ▴"; }}
  .fwd-dialog-list {{ padding:6px 15px 12px; border-top:1px dashed {border_col}; background:{bg}; }}
  .fwd-msg-item {{ padding:7px 0; border-bottom:1px solid {border_col}; }}
  .fwd-msg-item:last-child {{ border-bottom:none; }}
  .fwd-msg-head {{ display:flex; align-items:center; justify-content:space-between; font-size:12.5px; margin-bottom:2px; }}
  .fwd-spk {{ font-weight:700; }}
  .fwd-msg-text {{ font-size:13.5px; line-height:1.65; color:{fg}; }}
  .fwd-msg-item .img-wrap {{ margin:6px 0 4px 0; }}
  .fwd-word-box {{ margin:8px 0 8px 36px; padding:10px 14px; border:1px solid #cbd5e1; border-left:3px solid #0099ff; background:#f8fafc; border-radius:6px; }}

  #zoomOverlay {{ display:none; position:fixed; inset:0; background:rgba(15,23,42,0.82); z-index:9999; align-items:center; justify-content:center; cursor:zoom-out; }}
  #zoomOverlay img {{ max-width:92vw; max-height:92vh; border-radius:10px; box-shadow:0 16px 48px rgba(0,0,0,0.4); }}
</style>
</head>
<body>
{toolbar_html}
"""

    emitted_ev: set[str] = set()
    has_any_group = any(not m.get("is_private_chat") for m in messages)
    has_any_private = any(bool(m.get("is_private_chat")) for m in messages)
    show_whisper_box = has_any_group and has_any_private
    active_dice_re = custom_dice_re or _DICE_ROLL_RE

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
        base_sname, _ = parse_card_fn(full_sname)
        clean_sname = base_sname or full_sname

        if inject_status_events and ev is not None and mid_s not in emitted_ev:
            emitted_ev.add(mid_s)
            d_txt = "，".join(ev["deltas"]) if ev["deltas"] else f"名片变更为 {ev['new_card']}"
            ev_ts_html = "" if hide_timestamps else f' <span class="ts">{html.escape(ev["time"].split(" ")[-1])}</span>'
            yield (
                f'<div class="status-ev">⚡ <b>【状态变更】{html.escape(ev["character"])}</b>：{html.escape(d_txt)}'
                f'{ev_ts_html}</div>\n'
            )

        if hide_dice_bot and is_dice_bot_message(m, clean_sname):
            continue
        if hide_raw_commands and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
            continue

        is_ooc = is_ooc_fn(txt) if not has_fwd else False
        is_ex = is_exempt_fn(m, clean_sname, exempt_list)
        if filter_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
            continue
        if filter_mode == "media_only" and not imgs and not fls and not has_fwd:
            continue

        color = _ensure_readable_on_theme(speaker_colors.get(clean_sname, "#2563eb"), dark_theme)
        disp_name = _fmt_spk_uin(clean_sname if speaker_style == "clean_name" else full_sname, m)

        clean_display_txt = _strip_media_markers(txt, has_forward=has_fwd)
        if normalize_cn_punct:
            clean_display_txt = normalize_chinese_punctuation(clean_display_txt)
        esc_txt = html.escape(clean_display_txt).replace("\n", "<br>")

        q_info = m.get("quoted")
        quoted_html = (
            f'<span class="quoted-inline">「回复 {html.escape(q_info.get("sender",""))}：{html.escape(str(q_info.get("text",""))[:48])}」</span> '
            if isinstance(q_info, dict) and (q_info.get("sender") or q_info.get("text"))
            else ""
        )

        badge = ""
        if highlight_dice_badges:
            if _DICE_CRIT_RE.search(clean_display_txt):
                badge = '<span class="badge crit">★ 大成功</span>'
            elif _DICE_FUMBLE_RE.search(clean_display_txt):
                badge = '<span class="badge fumble">✖ 大失败</span>'
            elif active_dice_re.search(clean_display_txt):
                badge = '<span class="badge roll">🎲 检定</span>'

        row_cls = "msg-row ooc-row" if is_ooc else "msg-row"
        if m.get("is_private_chat") and show_whisper_box:
            row_cls += " whisper-row"
        img_tags = [_resolve_img_tag(im) for im in imgs]
        fwd_html = _render_forward_card(fwd) if has_fwd else ""

        whisper_tag = (
            f'<div class="whisper-head">✉️ 私聊暗线 · {html.escape(str(m.get("source_chat_name") or "秘密通讯"))}</div>'
            if (m.get("is_private_chat") and show_whisper_box)
            else ""
        )

        hms = str(m.get("time") or "").split(" ")[-1]
        ts_html = "" if hide_timestamps else f'<span class="ts">{html.escape(hms)}</span> '
        yield (
            f'<div class="{row_cls}">'
            f'{whisper_tag}'
            f'{ts_html}'
            f'<span class="spk" style="color:{color};">&lt;{html.escape(disp_name)}&gt;</span> '
            f'{badge}{quoted_html}'
            f'<span class="body" style="color:{color if not is_ooc else muted};">{esc_txt}</span>'
            f'{"".join(img_tags)}'
            f'{fwd_html}'
            f"</div>\n"
        )

    # Stream deduplicated offline image pack one unique image at a time (zero duplicate Base64 in file or RAM!)
    if embed_images_base64 and dedup_embed_pack and not is_mhtml:
        yield '<script id="trpgImgPack" type="application/json">{'
        first_item = True
        for pid, opt_p, mime in dedup_embed_pack.values():
            try:
                raw_b = opt_p.read_bytes()
            except OSError:
                continue
            if not first_item:
                yield ","
            first_item = False
            b64_s = base64.b64encode(raw_b).decode("ascii")
            yield f'"{pid}":"data:{mime};base64,{b64_s}"'
            del raw_b, b64_s
        yield "}</script>\n"
        yield """<script>
(function(){
  var el = document.getElementById('trpgImgPack');
  if (!el) return;
  var pack = {};
  try { pack = JSON.parse(el.textContent || '{}'); } catch (e) { return; }
  el.textContent = '';
  el.remove();
  var blobUrls = {};
  function resolveUrl(k) {
    if (blobUrls[k]) return blobUrls[k];
    var d = pack[k];
    if (!d) return '';
    try {
      var comma = d.indexOf(',');
      var mime = d.slice(5, d.indexOf(';'));
      var bin = atob(d.slice(comma + 1));
      var len = bin.length;
      var arr = new Uint8Array(len);
      for (var i = 0; i < len; i++) arr[i] = bin.charCodeAt(i);
      blobUrls[k] = URL.createObjectURL(new Blob([arr], {type: mime}));
      delete pack[k];
      return blobUrls[k];
    } catch (e) {
      return d;
    }
  }
  document.querySelectorAll('img[data-img-key]').forEach(function(img) {
    var k = img.getAttribute('data-img-key');
    var u = resolveUrl(k);
    if (u) img.src = u;
  });
})();
</script>
"""

    if interactive_toolbar and not is_mhtml:
        yield """<script>
function toggleAllForwards(openState) {
  document.querySelectorAll('details.fwd-card').forEach(function(el) { el.open = openState; });
}
var _hideOoc = false;
function toggleOocRows() {
  _hideOoc = !_hideOoc;
  document.body.classList.toggle('hide-ooc', _hideOoc);
  var btn = document.getElementById('oocToggleBtn');
  if (btn) btn.textContent = _hideOoc ? '显示括号闲聊' : '隐藏括号闲聊';
}
function zoomImg(src) {
  var ov = document.getElementById('zoomOverlay');
  var im = document.getElementById('zoomTarget');
  if (ov && im) { im.src = src; ov.style.display = 'flex'; }
}
</script>"""

    yield "\n</body>\n</html>"


def write_rich_html_log_to_file(out_path: Path, **kwargs: Any) -> int:
    """Stream rich HTML log directly to `out_path` on disk without holding giant Base64 strings in memory."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written_chars = 0
    with out_path.open("w", encoding="utf-8") as fp:
        for chunk in _iter_rich_html_log_chunks(**kwargs):
            fp.write(chunk)
            written_chars += len(chunk)
    gc.collect()
    return written_chars


def render_rich_html_log(**kwargs: Any) -> str:
    """Render rich HTML log as an in-memory string (used for lightweight non-Base64 live preview)."""
    return "".join(_iter_rich_html_log_chunks(**kwargs))


def write_word_mhtml_doc_to_file(out_path: Path, **kwargs: Any) -> int:
    """Stream Word-compatible MHTML `.doc` archive straight to `out_path` in 57 KB chunks (< 5 MB peak RAM)."""
    parts: list[dict[str, Any]] = []
    kwargs_copy = dict(kwargs)
    kwargs_copy["dark_theme"] = False
    kwargs_copy["interactive_toolbar"] = False
    kwargs_copy["embed_images_base64"] = False
    kwargs_copy["local_file_uri_images"] = False
    kwargs_copy["mhtml_file_collector"] = parts

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf:
        tmp_html_path = Path(tf.name)
        for chunk in _iter_rich_html_log_chunks(**kwargs_copy):
            tf.write(chunk)

    boundary = "----=_NextPart_AerisTrpgStudio_001"
    try:
        with out_path.open("wb") as out_fp:
            header_lines = (
                "MIME-Version: 1.0\r\n"
                f'Content-Type: multipart/related; boundary="{boundary}"; type="text/html"\r\n'
                "\r\n"
                f"--{boundary}\r\n"
                "Content-ID: <index.html>\r\n"
                "Content-Location: index.html\r\n"
                "Content-Transfer-Encoding: base64\r\n"
                'Content-Type: text/html; charset="utf-8"\r\n'
                "\r\n"
            )
            out_fp.write(header_lines.encode("ascii"))
            _stream_file_as_mime_base64(tmp_html_path, out_fp)

            for pt in parts:
                part_path = Path(pt["path"])
                if not part_path.is_file():
                    continue
                cid_val = str(pt.get("cid") or Path(pt["location"]).name)
                part_head = (
                    f"\r\n--{boundary}\r\n"
                    f"Content-ID: <{cid_val}>\r\n"
                    f"Content-Location: {cid_val}\r\n"
                    "Content-Transfer-Encoding: base64\r\n"
                    f"Content-Type: {pt['mime']}\r\n"
                    "\r\n"
                )
                out_fp.write(part_head.encode("ascii"))
                _stream_file_as_mime_base64(part_path, out_fp)

            out_fp.write(f"\r\n--{boundary}--\r\n".encode("ascii"))
    finally:
        tmp_html_path.unlink(missing_ok=True)
        gc.collect()

    return out_path.stat().st_size


def render_word_mhtml_doc(**kwargs: Any) -> str:
    """Backward-compatible helper returning MHTML string via streaming temp file."""
    with tempfile.NamedTemporaryFile("wb", suffix=".doc", delete=False) as tf:
        tmp_doc = Path(tf.name)
    try:
        write_word_mhtml_doc_to_file(tmp_doc, **kwargs)
        return tmp_doc.read_text(encoding="ascii", errors="replace")
    finally:
        tmp_doc.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Native Standard OOXML Word (.docx) Exporter — Zero External URLs, Instant Open
# ---------------------------------------------------------------------------
def _docx_normalize_image(
    src_path: Path,
    *,
    max_dim: int = 1080,
    jpeg_quality: int = 82,
    compress_oversized: bool = True,
) -> tuple[bytes, str, int, int] | None:
    """Normalize any local image (WebP/GIF/APNG/BMP/PNG/JPG) into Word/WPS 100%-compatible JPEG or PNG bytes.

    Returns `(img_bytes, ext_no_dot, width_px, height_px)` where `ext_no_dot` is `"jpg"` or `"png"`.
    """
    from PIL import Image, ImageOps

    try:
        with Image.open(src_path) as im_raw:
            sw, sh = im_raw.size
            if sw <= 0 or sh <= 0 or sw * sh > 36_000_000:
                return None

            _mime, true_ext, is_gif = detect_image_mime_and_ext(src_path)
            is_animated = bool(getattr(im_raw, "is_animated", False) and getattr(im_raw, "n_frames", 1) > 1)
            exif_orient = 1
            try:
                exif_orient = int(im_raw.getexif().get(274, 1) or 1)
            except Exception:
                exif_orient = 1

            # Fast pass-through for small, already Word-native JPEG/PNG with normal orientation
            if (
                not is_gif
                and not is_animated
                and true_ext in (".jpg", ".png")
                and exif_orient == 1
                and max(sw, sh) <= max_dim
                and (not compress_oversized or src_path.stat().st_size <= 260 * 1024)
            ):
                raw_b = src_path.read_bytes()
                if raw_b:
                    return raw_b, true_ext.lstrip("."), sw, sh

            if is_animated or is_gif:
                try:
                    im_raw.seek(0)
                except Exception:
                    pass

            im = ImageOps.exif_transpose(im_raw)
            im = _normalize_pil_16bit(im)
            eff_max = max_dim if compress_oversized else max(max_dim, 1600)
            if max(im.size) > eff_max:
                im.thumbnail((eff_max, eff_max), Image.Resampling.LANCZOS)

            has_transparency = False
            if im.mode in ("RGBA", "LA"):
                alpha_min, _ = im.getchannel("A").getextrema()
                has_transparency = alpha_min < 250
            elif im.mode == "P":
                if "transparency" in im.info:
                    im = im.convert("RGBA")
                    alpha_min, _ = im.getchannel("A").getextrema()
                    has_transparency = alpha_min < 250
                else:
                    im = im.convert("RGB")

            buf = io.BytesIO()
            if has_transparency:
                if im.mode not in ("RGBA", "LA"):
                    im = im.convert("RGBA")
                im.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "png", im.size[0], im.size[1]

            if im.mode in ("RGBA", "LA"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.getchannel("A"))
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
            return buf.getvalue(), "jpg", im.size[0], im.size[1]
    except Exception:
        return None


def _docx_hex6(raw_color: Any, fallback: str = "1e293b") -> str:
    return _ensure_readable_on_theme(str(raw_color or f"#{fallback}"), False).lstrip("#").upper()


def _docx_run(
    text: str,
    *,
    color: str = "1E293B",
    bold: bool = False,
    italic: bool = False,
    size_half_pt: int = 20,
    font_name: str = "Microsoft YaHei",
    shading_fill: str = "",
) -> str:
    safe_t = _xml_safe_cell(text)
    if not safe_t:
        return ""
    rpr_parts = [f'<w:rFonts w:ascii="{font_name}" w:hAnsi="{font_name}" w:eastAsia="{font_name}" w:cs="{font_name}"/>']
    if bold:
        rpr_parts.append("<w:b/>")
    if italic:
        rpr_parts.append("<w:i/>")
    rpr_parts.append(f'<w:color w:val="{color}"/>')
    rpr_parts.append(f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>')
    if shading_fill:
        rpr_parts.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shading_fill}"/>')
    return f'<w:r><w:rPr>{"".join(rpr_parts)}</w:rPr><w:t xml:space="preserve">{safe_t}</w:t></w:r>'


def _docx_para(
    inner_xml: str,
    *,
    space_before: int = 40,
    space_after: int = 60,
    line_spacing: int = 280,
    left_indent: int = 0,
    bg_fill: str = "",
    left_border_color: str = "",
    left_border_sz: int = 18,
    bottom_border_color: str = "",
) -> str:
    ppr_parts: list[str] = []
    bdr_parts: list[str] = []
    if left_border_color:
        bdr_parts.append(f'<w:left w:val="single" w:sz="{left_border_sz}" w:space="8" w:color="{left_border_color}"/>')
    if bottom_border_color:
        bdr_parts.append(f'<w:bottom w:val="single" w:sz="6" w:space="6" w:color="{bottom_border_color}"/>')
    if bdr_parts:
        ppr_parts.append(f'<w:pBdr>{"".join(bdr_parts)}</w:pBdr>')
    if bg_fill:
        ppr_parts.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{bg_fill}"/>')
    ppr_parts.append(f'<w:spacing w:before="{space_before}" w:after="{space_after}" w:line="{line_spacing}" w:lineRule="auto"/>')
    if left_indent > 0:
        ppr_parts.append(f'<w:ind w:left="{left_indent}"/>')
    return f'<w:p><w:pPr>{"".join(ppr_parts)}</w:pPr>{inner_xml}</w:p>'


def _docx_drawing_run(rid: str, doc_pr_id: int, img_name: str, cx_emu: int, cy_emu: int) -> str:
    safe_name = html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]", "", str(img_name)), quote=True)
    return (
        "<w:r><w:drawing>"
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx_emu}" cy="{cy_emu}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{doc_pr_id}" name="{safe_name}"/>'
        "<wp:cNvGraphicFramePr>"
        '<a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/>'
        "</wp:cNvGraphicFramePr>"
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<pic:nvPicPr>"
        f'<pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/>'
        "<pic:cNvPicPr/>"
        "</pic:nvPicPr>"
        "<pic:blipFill>"
        f'<a:blip r:embed="{rid}"/>'
        "<a:stretch><a:fillRect/></a:stretch>"
        "</pic:blipFill>"
        "<pic:spPr>"
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx_emu}" cy="{cy_emu}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        "</pic:spPr>"
        "</pic:pic>"
        "</a:graphicData>"
        "</a:graphic>"
        "</wp:inline>"
        "</w:drawing></w:r>"
    )


def write_word_docx_to_file(
    out_path: Path,
    *,
    title: str,
    messages: list[dict[str, Any]],
    status_events_by_msgid: dict[str, dict[str, Any]],
    speaker_colors: dict[str, str],
    parse_card_fn: Any,
    is_ooc_fn: Any,
    is_exempt_fn: Any,
    filter_mode: str = "all",
    exempt_tokens: list[str] | None = None,
    speaker_style: str = "clean_name",
    inject_status_events: bool = True,
    hide_raw_commands: bool = False,
    hide_dice_bot: bool = False,
    hide_timestamps: bool = False,
    hide_qq_uin: bool = True,
    highlight_dice_badges: bool = True,
    normalize_cn_punct: bool = False,
    include_private_whispers: bool = True,
    custom_dice_re: re.Pattern[str] | None = None,
    compress_images: bool = True,
    **_unused: Any,
) -> int:
    """Write a native standard OOXML `.docx` archive with binary-embedded JPEG/PNG media (zero Base64, zero external URLs)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    exempt_list = exempt_tokens or []
    active_dice_re = custom_dice_re or _DICE_ROLL_RE

    # Image deduplication & relationship registries
    # md5_key -> (rid, media_filename, width_px, height_px) | None
    dedup_media: dict[str, tuple[str, str, int, int] | None] = {}
    media_entries: list[tuple[str, str, bytes]] = []  # (rid, media_filename, raw_bytes)
    next_rid_num = 2  # rId1 is reserved for styles.xml
    next_doc_pr_id = 1
    body_paras: list[str] = []

    def _fmt_spk_uin(name_s: str, msg_obj: dict[str, Any]) -> str:
        if hide_qq_uin:
            return name_s
        u_s = str(msg_obj.get("sender_uin") or "").strip()
        return f"{name_s}(QQ:{u_s})" if u_s else name_s

    def _md5_of_file(p: Path) -> str:
        h = hashlib.md5()
        with p.open("rb") as fp:
            for chunk in iter(lambda: fp.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def _append_image_para(im: dict[str, Any], *, left_indent: int = 360, max_w_emu: int = 5220000) -> None:
        nonlocal next_rid_num, next_doc_pr_id
        lp = str(im.get("local_path") or "").strip()
        if not lp:
            body_paras.append(_docx_para(_docx_run("[未缓存原图]", color="94A3B8", italic=True, size_half_pt=18), space_before=20, space_after=40, left_indent=left_indent))
            return
        src_p = Path(lp)
        if not src_p.is_file():
            body_paras.append(_docx_para(_docx_run("[图片文件缺失]", color="94A3B8", italic=True, size_half_pt=18), space_before=20, space_after=40, left_indent=left_indent))
            return
        try:
            dedup_k = _md5_of_file(src_p)
        except OSError:
            dedup_k = lp

        if dedup_k not in dedup_media:
            norm_res = _docx_normalize_image(src_p, max_dim=1080, jpeg_quality=82, compress_oversized=compress_images)
            if norm_res is None:
                dedup_media[dedup_k] = None
            else:
                img_bytes, ext_nodot, w_px, h_px = norm_res
                idx_m = len(media_entries) + 1
                media_name = f"img_{idx_m}.{ext_nodot}"
                rid = f"rId{next_rid_num}"
                next_rid_num += 1
                media_entries.append((rid, media_name, img_bytes))
                dedup_media[dedup_k] = (rid, media_name, w_px, h_px)

        entry = dedup_media.get(dedup_k)
        if entry is None:
            body_paras.append(_docx_para(_docx_run("[图片无法读取]", color="94A3B8", italic=True, size_half_pt=18), space_before=20, space_after=40, left_indent=left_indent))
            return

        rid, media_name, w_px, h_px = entry
        hint_w = int(im.get("width") or 0)
        eff_max_w = min(max_w_emu, 2095500) if (0 < hint_w <= 320 and w_px <= 360) else max_w_emu
        max_h_emu = 6840000  # ~19cm so tall phone screenshots stay cleanly on one A4 page

        cx_emu = max(9525, int(w_px) * 9525)
        cy_emu = max(9525, int(h_px) * 9525)
        if cx_emu > eff_max_w:
            scale = eff_max_w / cx_emu
            cx_emu = int(round(cx_emu * scale))
            cy_emu = max(9525, int(round(cy_emu * scale)))
        if cy_emu > max_h_emu:
            scale = max_h_emu / cy_emu
            cx_emu = max(9525, int(round(cx_emu * scale)))
            cy_emu = int(round(cy_emu * scale))

        doc_pr_id = next_doc_pr_id
        next_doc_pr_id += 1
        body_paras.append(
            _docx_para(
                _docx_drawing_run(rid, doc_pr_id, media_name, cx_emu, cy_emu),
                space_before=40,
                space_after=80,
                line_spacing=240,
                left_indent=left_indent,
            )
        )

    def _append_multiline_text_runs(
        runs: list[str],
        text: str,
        *,
        color: str,
        italic: bool = False,
        size_half_pt: int = 20,
    ) -> None:
        lines = text.split("\n")
        for idx_l, ln in enumerate(lines):
            if idx_l > 0:
                runs.append("<w:r><w:br/></w:r>")
            if ln:
                runs.append(_docx_run(ln, color=color, italic=italic, size_half_pt=size_half_pt))

    def _append_forward_box(fwd: dict[str, Any], *, depth: int = 0) -> None:
        if not isinstance(fwd, dict) or depth > 3:
            return
        f_title = str(fwd.get("title") or "合并转发的聊天记录")
        f_msgs = fwd.get("messages") or []
        f_prev = fwd.get("preview_lines") or []
        f_cnt = int(fwd.get("count") or len(f_msgs) or len(f_prev))
        indent_base = 360 + depth * 240

        body_paras.append(
            _docx_para(
                _docx_run(f"💬 {f_title}（共 {f_cnt} 条内置对话）", color="0369A1", bold=True, size_half_pt=19),
                space_before=80,
                space_after=30,
                left_indent=indent_base,
                bg_fill="F1F5F9",
                left_border_color="0099FF",
                left_border_sz=18,
            )
        )
        if f_msgs:
            for sm in f_msgs:
                s_full = sm.get("sender_name") or sm.get("sender_uin") or "群成员"
                s_base, _ = parse_card_fn(s_full)
                s_clean = s_base or s_full
                s_imgs = sm.get("images") or []
                s_has_fwd = isinstance(sm.get("forward"), dict)
                s_raw_txt = sm.get("text") or ""
                if hide_dice_bot and is_dice_bot_message(sm, s_clean):
                    continue
                if hide_raw_commands and not s_imgs and not s_has_fwd and is_raw_dice_command_line(s_raw_txt):
                    continue
                if filter_mode == "ic_only" and not s_imgs and not s_has_fwd and not is_exempt_fn(sm, s_clean, exempt_list) and is_ooc_fn(s_raw_txt):
                    continue
                if filter_mode == "media_only" and not s_imgs and not s_has_fwd:
                    continue
                s_col = _docx_hex6(speaker_colors.get(s_clean, "#0284c7"))
                s_disp = _fmt_spk_uin(s_clean if speaker_style == "clean_name" else s_full, sm)
                s_hms = str(sm.get("time") or "").split(" ")[-1]
                s_txt = _strip_media_markers(s_raw_txt, has_forward=s_has_fwd)
                if normalize_cn_punct:
                    s_txt = normalize_chinese_punctuation(s_txt)

                runs: list[str] = []
                if not hide_timestamps and s_hms:
                    runs.append(_docx_run(f"{s_hms} ", color="94A3B8", size_half_pt=17))
                runs.append(_docx_run(f"<{s_disp}> ", color=s_col, bold=True, size_half_pt=19))
                q_sub = sm.get("quoted")
                if isinstance(q_sub, dict) and (q_sub.get("sender") or q_sub.get("text")):
                    runs.append(_docx_run(f"「回复 {q_sub.get('sender','')}：{str(q_sub.get('text',''))[:48]}」 ", color="64748B", size_half_pt=17))
                if s_txt:
                    _append_multiline_text_runs(runs, s_txt, color=s_col, size_half_pt=19)
                body_paras.append(
                    _docx_para(
                        "".join(runs),
                        space_before=20,
                        space_after=25,
                        line_spacing=260,
                        left_indent=indent_base + 120,
                        bg_fill="F8FAFC",
                        left_border_color="CBD5E1",
                        left_border_sz=12,
                    )
                )
                for sim in s_imgs:
                    _append_image_para(sim, left_indent=indent_base + 220, max_w_emu=4320000)
                if s_has_fwd:
                    _append_forward_box(sm["forward"], depth=depth + 1)
        else:
            for line in f_prev:
                pl_s = normalize_chinese_punctuation(str(line)) if normalize_cn_punct else str(line)
                body_paras.append(
                    _docx_para(
                        _docx_run(pl_s, color="475569", size_half_pt=18),
                        space_before=15,
                        space_after=20,
                        left_indent=indent_base + 120,
                        bg_fill="F8FAFC",
                        left_border_color="CBD5E1",
                        left_border_sz=12,
                    )
                )

    # Title paragraph
    body_paras.append(
        _docx_para(
            _docx_run(title, color="0F172A", bold=True, size_half_pt=32),
            space_before=0,
            space_after=200,
            line_spacing=320,
            bottom_border_color="CBD5E1",
        )
    )

    emitted_ev: set[str] = set()
    has_any_group = any(not m.get("is_private_chat") for m in messages)
    has_any_private = any(bool(m.get("is_private_chat")) for m in messages)
    show_whisper_box = has_any_group and has_any_private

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
        base_sname, _ = parse_card_fn(full_sname)
        clean_sname = base_sname or full_sname

        if inject_status_events and ev is not None and mid_s not in emitted_ev:
            emitted_ev.add(mid_s)
            d_txt = "，".join(ev["deltas"]) if ev["deltas"] else f"名片变更为 {ev['new_card']}"
            ev_runs = [_docx_run(f"⚡ 【状态变更】{ev['character']}：{d_txt}", color="0369A1", bold=True, size_half_pt=19)]
            if not hide_timestamps:
                ev_runs.append(_docx_run(f"  {str(ev['time']).split(' ')[-1]}", color="64748B", size_half_pt=17))
            body_paras.append(
                _docx_para(
                    "".join(ev_runs),
                    space_before=90,
                    space_after=90,
                    bg_fill="F0F9FF",
                    left_border_color="0099FF",
                    left_border_sz=18,
                )
            )

        if hide_dice_bot and is_dice_bot_message(m, clean_sname):
            continue
        if hide_raw_commands and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
            continue

        is_ooc = is_ooc_fn(txt) if not has_fwd else False
        is_ex = is_exempt_fn(m, clean_sname, exempt_list)
        if filter_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
            continue
        if filter_mode == "media_only" and not imgs and not fls and not has_fwd:
            continue

        color_hex = _docx_hex6(speaker_colors.get(clean_sname, "#2563eb"))
        disp_name = _fmt_spk_uin(clean_sname if speaker_style == "clean_name" else full_sname, m)
        clean_display_txt = _strip_media_markers(txt, has_forward=has_fwd)
        if normalize_cn_punct:
            clean_display_txt = normalize_chinese_punctuation(clean_display_txt)

        is_whisper = bool(m.get("is_private_chat") and show_whisper_box)
        if is_whisper:
            body_paras.append(
                _docx_para(
                    _docx_run(f"✉ 私聊暗线 · {m.get('source_chat_name') or '秘密通讯'}", color="6B21A8", bold=True, size_half_pt=17),
                    space_before=80,
                    space_after=10,
                    left_indent=240,
                    bg_fill="FAF5FF",
                    left_border_color="A855F7",
                    left_border_sz=16,
                )
            )

        runs: list[str] = []
        hms = str(m.get("time") or "").split(" ")[-1]
        if not hide_timestamps and hms:
            runs.append(_docx_run(f"{hms}  ", color="94A3B8", size_half_pt=17))
        runs.append(_docx_run(f"<{disp_name}> ", color=color_hex, bold=True, size_half_pt=20))

        if highlight_dice_badges:
            if _DICE_CRIT_RE.search(clean_display_txt):
                runs.append(_docx_run(" ★ 大成功 ", color="B45309", bold=True, size_half_pt=17, shading_fill="FEF3C7"))
                runs.append(_docx_run(" ", color="1E293B", size_half_pt=20))
            elif _DICE_FUMBLE_RE.search(clean_display_txt):
                runs.append(_docx_run(" ✖ 大失败 ", color="B91C1C", bold=True, size_half_pt=17, shading_fill="FEE2E2"))
                runs.append(_docx_run(" ", color="1E293B", size_half_pt=20))
            elif active_dice_re.search(clean_display_txt):
                runs.append(_docx_run(" 🎲 检定 ", color="0369A1", bold=True, size_half_pt=17, shading_fill="E0F2FE"))
                runs.append(_docx_run(" ", color="1E293B", size_half_pt=20))

        q_info = m.get("quoted")
        if isinstance(q_info, dict) and (q_info.get("sender") or q_info.get("text")):
            runs.append(
                _docx_run(
                    f"「回复 {q_info.get('sender','')}：{str(q_info.get('text',''))[:48]}」 ",
                    color="64748B",
                    size_half_pt=18,
                    shading_fill="F1F5F9",
                )
            )

        if clean_display_txt:
            _append_multiline_text_runs(
                runs,
                clean_display_txt,
                color="64748B" if is_ooc else color_hex,
                italic=is_ooc,
                size_half_pt=20,
            )

        body_paras.append(
            _docx_para(
                "".join(runs),
                space_before=25,
                space_after=45,
                line_spacing=280,
                left_indent=240 if is_whisper else 0,
                bg_fill="FAF5FF" if is_whisper else "",
                left_border_color="A855F7" if is_whisper else "",
                left_border_sz=16,
            )
        )

        for im in imgs:
            _append_image_para(im, left_indent=420 if is_whisper else 360)
        if has_fwd:
            _append_forward_box(fwd, depth=0)

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    rel_items = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    for rid, media_name, _raw in media_entries:
        rel_items.append(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{media_name}"/>'
        )
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(rel_items)}'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/>'
        '<w:rPr>'
        '<w:rFonts w:ascii="Microsoft YaHei" w:hAnsi="Microsoft YaHei" w:eastAsia="Microsoft YaHei" w:cs="Microsoft YaHei"/>'
        '<w:color w:val="1E293B"/>'
        '<w:sz w:val="20"/><w:szCs w:val="20"/>'
        "</w:rPr>"
        "</w:style>"
        "</w:styles>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<w:body>"
        f'{"".join(body_paras)}'
        "<w:sectPr>"
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080" w:header="567" w:footer="567" w:gutter="0"/>'
        "</w:sectPr>"
        "</w:body>"
        "</w:document>"
    )

    tmp_docx = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", root_rels_xml)
            zf.writestr("word/styles.xml", styles_xml)
            zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
            zf.writestr("word/document.xml", document_xml)
            for _rid, media_name, raw_bytes in media_entries:
                # Store JPEG/PNG uncompressed inside ZIP (already compressed, faster open & write!)
                zf.writestr(f"word/media/{media_name}", raw_bytes, compress_type=zipfile.ZIP_STORED)
        os.replace(tmp_docx, out_path)
    finally:
        if tmp_docx.exists():
            tmp_docx.unlink(missing_ok=True)
        gc.collect()

    return out_path.stat().st_size


def mhtml_or_html_to_browser_html(raw_bytes: bytes) -> str:
    """Convert either a plain HTML `.doc`/`.html` OR a `multipart/related` MHTML `.doc` into browser-playable HTML with animated GIFs!"""
    head_str = raw_bytes[:512].decode("utf-8", errors="ignore").lstrip()
    if not (head_str.startswith("MIME-Version:") or "multipart/related" in head_str):
        text = raw_bytes.decode("utf-8", errors="replace")
        return text.replace("data:image/jpeg;base64,R0lGOD", "data:image/gif;base64,R0lGOD")

    msg = email.message_from_bytes(raw_bytes)
    html_part = ""
    loc_to_data_uri: dict[str, str] = {}

    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        loc = (part.get("Content-Location") or "").strip()
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        payload = part.get_payload(decode=True) or b""
        if ctype == "text/html" and not html_part:
            charset = part.get_content_charset() or "utf-8"
            html_part = payload.decode(charset, errors="replace")
        elif ctype.startswith("image/") and payload:
            true_mime, _, _ = detect_image_mime_and_ext(payload)
            d_uri = f"data:{true_mime};base64,{base64.b64encode(payload).decode('ascii')}"
            if loc:
                loc_to_data_uri[loc] = d_uri
            if cid:
                loc_to_data_uri[f"cid:{cid}"] = d_uri

    if not html_part:
        return raw_bytes.decode("utf-8", errors="replace")
    for k, v in sorted(loc_to_data_uri.items(), key=lambda kv: len(kv[0]), reverse=True):
        html_part = html_part.replace(k, v)
    return html_part


# ---------------------------------------------------------------------------
# #15: Bilibili TRPG Replay Video Dubbing Script (.xlsx) Exporter
# ---------------------------------------------------------------------------
def _xml_safe_cell(val: Any) -> str:
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]", "", str(val if val is not None else ""))
    return html.escape(s, quote=False)


def _excel_col_letter(col_idx_0: int) -> str:
    n = col_idx_0 + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def render_replay_xlsx_bytes(
    *,
    messages: list[dict[str, Any]],
    status_events_by_msgid: dict[str, dict[str, Any]],
    parse_card_fn: Any,
    is_ooc_fn: Any,
    is_exempt_fn: Any,
    filter_mode: str = "ic_only",
    exempt_tokens: list[str] | None = None,
    hide_raw_commands: bool = True,
    hide_dice_bot: bool = False,
    hide_timestamps: bool = False,
    normalize_cn_punct: bool = False,
    include_private_whispers: bool = True,
    custom_dice_re: re.Pattern[str] | None = None,
) -> tuple[bytes, int]:
    """Generate a standard 6-column OpenXML `.xlsx` dubbing & subtitle script for Bilibili TRPG Replay video creators."""
    exempt_list = exempt_tokens or []
    dice_re = custom_dice_re or _DICE_ROLL_RE
    rows_data: list[list[str]] = [
        ["序号", "时间", "角色名", "建议立绘差分", "纯净配音台词", "骰点/状态/音效备注"]
    ]
    seq = 0

    def _emit_msg_rows(m: dict[str, Any], fwd_source: str = "", depth: int = 0) -> None:
        nonlocal seq
        if depth > 4:
            return
        if m.get("is_private_chat") and not include_private_whispers:
            return
        mid_s = str(m.get("msg_id") or "")
        txt = m.get("text") or ""
        imgs = m.get("images") or []
        fls = m.get("files") or []
        fwd = m.get("forward")
        has_fwd = isinstance(fwd, dict) and bool(fwd.get("messages") or fwd.get("preview_lines"))
        full_s = m.get("sender_name") or m.get("sender_uin") or "未知"
        base_s, _ = parse_card_fn(full_s)
        clean_s = re.sub(r"^\[[^\]]+\]\s*", "", base_s or full_s).strip() or full_s

        if hide_dice_bot and is_dice_bot_message(m, clean_s):
            return
        if hide_raw_commands and not imgs and not fls and not has_fwd and is_raw_dice_command_line(txt):
            return
        is_ooc = is_ooc_fn(txt) if not has_fwd else False
        is_ex = is_exempt_fn(m, clean_s, exempt_list)
        if filter_mode == "ic_only" and not is_ex and not imgs and not fls and not has_fwd and is_ooc:
            return
        if filter_mode == "media_only" and depth == 0 and not imgs and not fls and not has_fwd:
            return

        clean_txt = _strip_media_markers(txt, has_forward=has_fwd)
        if normalize_cn_punct:
            clean_txt = normalize_chinese_punctuation(clean_txt)
        if not clean_txt and imgs:
            clean_txt = f"[展示图片 ×{len(imgs)}]"

        if clean_txt:
            ev = status_events_by_msgid.get(mid_s) if depth == 0 else None
            notes: list[str] = []
            expr = "默认"
            if fwd_source:
                notes.append(f"合并转发:{fwd_source}")
            if m.get("is_private_chat"):
                notes.append(f"私聊暗线({m.get('source_chat_name','')})")
                expr = "低语/暗线"
            if _DICE_CRIT_RE.search(clean_txt):
                expr = "高光/大成功"
                notes.append("SFX:大成功音效")
            elif _DICE_FUMBLE_RE.search(clean_txt):
                expr = "惊慌/大失败"
                notes.append("SFX:大失败音效")
            elif dice_re.search(clean_txt):
                expr = "检定/掷骰"
                notes.append("SFX:掷骰声")
            if ev:
                d_s = "，".join(ev.get("deltas") or []) or ev.get("new_card", "")
                notes.append(f"状态:{d_s}")
                if any("-" in d for d in (ev.get("deltas") or [])):
                    expr = "受伤/战损"
            if is_ooc:
                expr = "场外吐槽"
                notes.append("场外括号")

            seq += 1
            rows_data.append(
                [
                    str(seq),
                    "" if hide_timestamps else (m.get("time") or "").split(" ")[-1],
                    clean_s,
                    expr,
                    clean_txt,
                    " | ".join(notes),
                ]
            )

        if has_fwd:
            f_title = str(fwd.get("title") or "聊天记录")[:24]
            f_msgs = fwd.get("messages") or []
            if f_msgs:
                for sm in f_msgs:
                    _emit_msg_rows(sm, fwd_source=f_title, depth=depth + 1)
            else:
                for pl in fwd.get("preview_lines") or []:
                    pl_txt = normalize_chinese_punctuation(str(pl)) if normalize_cn_punct else str(pl)
                    pl_txt = pl_txt.strip()
                    if not pl_txt:
                        continue
                    seq += 1
                    rows_data.append(
                        [
                            str(seq),
                            "" if hide_timestamps else (m.get("time") or "").split(" ")[-1],
                            clean_s,
                            "默认",
                            pl_txt,
                            f"合并转发:{f_title}",
                        ]
                    )

    for m in messages:
        _emit_msg_rows(m, fwd_source="", depth=0)

    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(rows_data, 1):
        style_attr = ' s="1"' if r_idx == 1 else ""
        cells_xml: list[str] = []
        for c_idx, cell_val in enumerate(row):
            ref = f"{_excel_col_letter(c_idx)}{r_idx}"
            cells_xml.append(
                f'<c r="{ref}"{style_attr} t="inlineStr"><is><t xml:space="preserve">{_xml_safe_cell(cell_val)}</t></is></c>'
            )
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<cols>'
        '<col min="1" max="1" width="7" customWidth="1"/>'
        '<col min="2" max="2" width="11" customWidth="1"/>'
        '<col min="3" max="3" width="18" customWidth="1"/>'
        '<col min="4" max="4" width="15" customWidth="1"/>'
        '<col min="5" max="5" width="58" customWidth="1"/>'
        '<col min="6" max="6" width="28" customWidth="1"/>'
        '</cols>'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        '</worksheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="跑团Replay配音台本" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="11"/><name val="Microsoft YaHei"/></font>'
        '</fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue(), seq


# ---------------------------------------------------------------------------
# #25: Low-RAM Streaming A4 Vector PDF Printer via Local Headless Chrome/Edge CDP
# ---------------------------------------------------------------------------
async def render_html_file_to_pdf_file_async(
    html_file_path: Path,
    out_pdf_path: Path,
    doc_title: str = "跑团文档",
) -> int:
    """Render an on-disk HTML file into `out_pdf_path` via CDP `ReturnAsStream` (512 KB chunks, zero WebSocket OOM)."""
    import asyncio
    from backend.cloud_doc_importer import _HeadlessCDPSession

    out_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    file_url = html_file_path.resolve().as_uri()

    async with _HeadlessCDPSession() as cdp:
        await cdp.send("Page.navigate", {"url": file_url})
        await asyncio.sleep(0.45)
        for _ in range(20):
            ready = await cdp.eval_js(
                "document.readyState === 'complete' && Array.from(document.images).every(im => im.complete)"
            )
            if ready:
                break
            await asyncio.sleep(0.2)

        footer_tpl = (
            '<div style="width:100%;font-size:9px;color:#94a3b8;text-align:center;font-family:Microsoft YaHei,sans-serif;">'
            f'<span>{html.escape(doc_title[:48])}</span> · '
            '<span class="pageNumber"></span> / <span class="totalPages"></span>'
            '</div>'
        )
        pdf_resp = await cdp.send(
            "Page.printToPDF",
            {
                "printBackground": True,
                "paperWidth": 8.27,
                "paperHeight": 11.69,
                "marginTop": 0.55,
                "marginBottom": 0.65,
                "marginLeft": 0.55,
                "marginRight": 0.55,
                "displayHeaderFooter": True,
                "headerTemplate": "<div></div>",
                "footerTemplate": footer_tpl,
                "transferMode": "ReturnAsStream",
            },
            timeout=90.0,
        )
        res_obj = pdf_resp.get("result") or {}
        stream_handle = res_obj.get("stream")
        written_bytes = 0

        if stream_handle:
            try:
                with out_pdf_path.open("wb") as pfp:
                    while True:
                        chunk_resp = await cdp.send(
                            "IO.read",
                            {"handle": stream_handle, "size": 512 * 1024},
                            timeout=30.0,
                        )
                        cres = chunk_resp.get("result") or {}
                        cdata = cres.get("data") or ""
                        if cdata:
                            raw_chunk = base64.b64decode(cdata) if cres.get("base64Encoded") else cdata.encode("latin1")
                            pfp.write(raw_chunk)
                            written_bytes += len(raw_chunk)
                        if cres.get("eof"):
                            break
            finally:
                try:
                    await cdp.send("IO.close", {"handle": stream_handle}, timeout=5.0)
                except Exception:
                    pass
        else:
            b64_pdf = res_obj.get("data") or ""
            if not b64_pdf:
                raise RuntimeError("浏览器未能返回 PDF 数据")
            raw_pdf = base64.b64decode(b64_pdf)
            out_pdf_path.write_bytes(raw_pdf)
            written_bytes = len(raw_pdf)

    gc.collect()
    return written_bytes


async def render_html_to_pdf_bytes_async(html_content: str, doc_title: str = "跑团文档") -> bytes:
    """Backward-compatible wrapper returning PDF bytes via streaming file renderer."""
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf_in:
        tf_in.write(html_content)
        tmp_html = Path(tf_in.name)
    with tempfile.NamedTemporaryFile("wb", suffix=".pdf", delete=False) as tf_out:
        tmp_pdf = Path(tf_out.name)
    try:
        await render_html_file_to_pdf_file_async(tmp_html, tmp_pdf, doc_title=doc_title)
        return tmp_pdf.read_bytes()
    finally:
        tmp_html.unlink(missing_ok=True)
        tmp_pdf.unlink(missing_ok=True)
