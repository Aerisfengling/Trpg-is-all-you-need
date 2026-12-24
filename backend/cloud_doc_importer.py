"""=============================================================================
【板块四 · 云文档扩展】多平台云文档分享解析与多层智能文档递归提取器 (`cloud_doc_importer.py`)
=============================================================================
支持直接粘贴带文案的分享消息（如 QQ/微信分享的「【腾讯文档】xxx https://...」），自动识别并提取：
  1. 腾讯多层智能文档 (`docs.qq.com/aio/...`) —— 递归遍历所有顶层页与无限嵌套子页面 (`type=="page"`)、简单表格、待办与富文本块
  2. 腾讯在线文档 / 在线表格 / 智能表 (`docs.qq.com/doc|sheet|smartsheet/...`) —— 捕获 opendoc 数据流与渲染 DOM
  3. 飞书云文档 / 知识库 (`*.feishu.cn/docx|docs|wiki|sheets/...`, `*.larksuite.com/...`)
  4. 金山文档 / WPS 云文档 (`kdocs.cn/l/...`, `wps.cn/...`)
  5. 语雀 (`yuque.com/...`)、Notion (`notion.site/...`)、石墨文档 (`shimo.im/...`)
  6. Google Docs / Google Sheets (`docs.google.com/document|spreadsheets/d/...`)
  7. 海豹骰等在线跑团 Log 分享页 (`log.weizaima.com/?key=...`) 及通用公开网页兜底

安全边界：
  仅读取公开链接可访问的文档内容；遇到私密权限锁、登录墙或人机验证挑战时立即停止并返回明确提示，绝不绕过访问控制或验证码。
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import shutil
import time
from typing import Any
import urllib.parse
import urllib.request

import websockets

from backend.doc_ingestor import ingest_file
from backend.logger_setup import get_block_logger

log = get_block_logger("block4")

_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.IGNORECASE)
_BRACKET_TITLE_RE = re.compile(r"【([^】]{1,24})】\s*([^\r\n]+)")
_SHARE_NOISE_TAILS_RE = re.compile(
    r"(?:点击链接查看|点击查看|打开查看|立即查看|分享给你|快来查看|快来看看|邀请你协作|邀你查看|点击打开|查看详情|查看文档)+",
    re.IGNORECASE,
)

_CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _find_headless_browser() -> str | None:
    for p in _CHROME_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _clean_extracted_url(raw_url: str) -> str:
    u = raw_url.strip()
    while u:
        last = u[-1]
        if last in "，。！？、；：,.;!?）>】》":
            u = u[:-1]
            continue
        if last == ")" and u.count("(") < u.count(")"):
            u = u[:-1]
            continue
        if last == "]" and u.count("[") < u.count("]"):
            u = u[:-1]
            continue
        break
    return u


_BLOCKED_INTERNAL_HOST_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".localhost")
_BLOCKED_EXACT_HOSTS = {"localhost", "metadata.google.internal", "metadata", "ip6-localhost", "ip6-loopback"}


def _assert_safe_public_http_url(raw_url: str) -> str:
    """Reject non-http(s) schemes, credentials-in-URL, localhost, private/intranet/link-local/metadata IPs (SSRF defense)."""
    u = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(u)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("仅允许访问公开的 http / https 云文档链接")
    if parsed.username or parsed.password:
        raise ValueError("拒绝包含内嵌凭据的链接")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("链接缺少有效域名")
    if host in _BLOCKED_EXACT_HOSTS or host.endswith(_BLOCKED_INTERNAL_HOST_SUFFIXES):
        raise ValueError(f"安全拦截：禁止访问本地或内网地址 ({host})")

    def _check_ip(ip_str: str) -> None:
        ip_obj = ipaddress.ip_address(ip_str.split("%")[0])
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if (
            ip_obj.is_loopback
            or ip_obj.is_private
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
            or not ip_obj.is_global
        ):
            raise ValueError(f"安全拦截：禁止访问本机回环、局域网或云元数据内网地址 ({host})")

    # Direct IP literal check first (covers decimal/hex/IPv6 notations parsed by ipaddress or socket)
    try:
        _check_ip(host)
    except ValueError as ve:
        if "安全拦截" in str(ve):
            raise

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析目标云文档域名 ({host}): {exc}") from exc
    if not addr_infos:
        raise ValueError(f"无法解析目标云文档域名 ({host})")
    for _fam, _stype, _proto, _canon, sockaddr in addr_infos:
        _check_ip(str(sockaddr[0]))
    return u


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every HTTP 30x redirect target against SSRF rules before following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_new = urllib.parse.urljoin(req.full_url, newurl)
        _assert_safe_public_http_url(resolved_new)
        return super().redirect_request(req, fp, code, msg, headers, resolved_new)


def _host_matches_domain(host: str, domain: str) -> bool:
    """Strict domain suffix match (ignores port, blocks `docs.qq.com.evil.com` spoofing)."""
    h = (host or "").strip().lower().rstrip(".")
    d = (domain or "").strip().lower().rstrip(".")
    return bool(h and d and (h == d or h.endswith("." + d)))


def classify_cloud_url(url: str) -> dict[str, str]:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    path = (parsed.path or "").lower()

    if _host_matches_domain(host, "docs.qq.com"):
        if path.startswith("/aio/"):
            return {
                "platform": "tencent_smartdoc",
                "platform_label": "腾讯多层智能文档",
                "doc_kind": "cloud_tencent_aio",
            }
        if path.startswith("/sheet/") or path.startswith("/smartsheet/"):
            return {
                "platform": "tencent_sheet",
                "platform_label": "腾讯在线表格",
                "doc_kind": "cloud_sheet",
            }
        return {
            "platform": "tencent_doc",
            "platform_label": "腾讯在线文档",
            "doc_kind": "cloud_tencent_doc",
        }

    if (
        _host_matches_domain(host, "feishu.cn")
        or _host_matches_domain(host, "larksuite.com")
        or _host_matches_domain(host, "larkoffice.com")
    ):
        is_wiki = "/wiki/" in path
        is_sheet = "/sheets/" in path or "/base/" in path
        return {
            "platform": "feishu",
            "platform_label": "飞书知识库(多页)" if is_wiki else ("飞书表格" if is_sheet else "飞书云文档"),
            "doc_kind": "cloud_sheet" if is_sheet else "cloud_feishu",
        }

    if _host_matches_domain(host, "kdocs.cn") or _host_matches_domain(host, "wps.cn"):
        return {
            "platform": "kdocs",
            "platform_label": "金山WPS云文档",
            "doc_kind": "cloud_kdocs",
        }

    if _host_matches_domain(host, "yuque.com"):
        return {
            "platform": "yuque",
            "platform_label": "语雀知识库",
            "doc_kind": "cloud_yuque",
        }

    if _host_matches_domain(host, "notion.site") or _host_matches_domain(host, "notion.so"):
        return {
            "platform": "notion",
            "platform_label": "Notion云文档",
            "doc_kind": "cloud_notion",
        }

    if _host_matches_domain(host, "shimo.im"):
        return {
            "platform": "shimo",
            "platform_label": "石墨文档",
            "doc_kind": "cloud_shimo",
        }

    if _host_matches_domain(host, "docs.google.com"):
        if "/spreadsheets/" in path:
            return {
                "platform": "google_sheet",
                "platform_label": "Google Sheets",
                "doc_kind": "cloud_sheet",
            }
        return {
            "platform": "google_doc",
            "platform_label": "Google Docs",
            "doc_kind": "cloud_gdoc",
        }

    if _host_matches_domain(host, "weizaima.com") or (
        "key=" in (parsed.query or "").lower() and (host == "log" or host.startswith("log."))
    ):
        return {
            "platform": "sealdice_log",
            "platform_label": "海豹在线跑团Log",
            "doc_kind": "cloud_trpg_log",
        }

    return {
        "platform": "generic_cloud",
        "platform_label": "在线云文档/网页",
        "doc_kind": "cloud_web",
    }


def parse_share_input(raw_text: str) -> list[dict[str, str]]:
    """从用户整段粘贴的 QQ/微信分享文案中提取一个或多个云文档链接及分享标题。"""
    text = (raw_text or "").strip()
    if not text:
        return []

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    # Global fallback title from `【平台】文档标题`
    global_title_hint = ""
    m_global = _BRACKET_TITLE_RE.search(text)
    if m_global:
        cand = _URL_RE.sub("", m_global.group(2)).strip(" -—:：|\t")
        if cand:
            global_title_hint = cand

    for idx, ln in enumerate(lines):
        matches = list(_URL_RE.finditer(ln))
        if not matches:
            continue
        for m in matches:
            clean_u = _clean_extracted_url(m.group(0))
            if not clean_u or clean_u in seen_urls:
                continue
            seen_urls.add(clean_u)

            # Try finding title on the same line or the immediately preceding non-URL line
            same_line_rem = (ln[: m.start()] + " " + ln[m.end() :]).strip()
            same_line_clean = _SHARE_NOISE_TAILS_RE.sub("", same_line_rem).strip(" -—:：|，。！？、\t")
            prev_bracket_title = ""
            if idx > 0:
                prev_ln = lines[idx - 1]
                if not _URL_RE.search(prev_ln):
                    m_pb = _BRACKET_TITLE_RE.search(prev_ln)
                    if m_pb:
                        prev_bracket_title = m_pb.group(2).strip(" -—:：|\t")

            title_hint = ""
            m_b = _BRACKET_TITLE_RE.search(same_line_clean)
            if m_b:
                title_hint = m_b.group(2).strip(" -—:：|\t")
            elif prev_bracket_title:
                title_hint = prev_bracket_title
            elif same_line_clean:
                cleaned_rem = re.sub(r"^【[^】]+】\s*", "", same_line_clean).strip(" -—:：|\t")
                if 1 <= len(cleaned_rem) <= 60 and not cleaned_rem.endswith("借阅"):
                    title_hint = cleaned_rem

            if not title_hint and idx > 0:
                prev_ln = lines[idx - 1]
                if not _URL_RE.search(prev_ln):
                    cleaned_prev = re.sub(r"^【[^】]+】\s*", "", prev_ln).strip(" -—:：|\t")
                    cleaned_prev = _SHARE_NOISE_TAILS_RE.sub("", cleaned_prev).strip(" -—:：|，。！？、\t")
                    if 1 <= len(cleaned_prev) <= 60:
                        title_hint = cleaned_prev

            if not title_hint:
                title_hint = global_title_hint

            cls = classify_cloud_url(clean_u)
            results.append(
                {
                    "url": clean_u,
                    "title_hint": title_hint,
                    "platform": cls["platform"],
                    "platform_label": cls["platform_label"],
                    "doc_kind": cls["doc_kind"],
                }
            )

    return results


# ---------------------------------------------------------------------------
# Tencent Multi-Layer Smart Doc (`docs.qq.com/aio/...`) AST -> Markdown Engine
# ---------------------------------------------------------------------------


def _decode_smartdoc_rich_text(segments: Any) -> str:
    """将腾讯智能文档 AST 的 `props.title` 富文本片段数组还原为 Markdown 文本。"""
    if not segments:
        return ""
    if isinstance(segments, str):
        return segments
    if not isinstance(segments, list):
        return str(segments)

    out_parts: list[str] = []
    for seg in segments:
        if isinstance(seg, str):
            out_parts.append(seg)
            continue
        if not isinstance(seg, list) or not seg:
            continue
        txt = str(seg[0]) if seg[0] is not None else ""
        if not txt:
            continue
        marks = seg[1] if len(seg) > 1 and isinstance(seg[1], list) else []
        for mk in marks:
            if not isinstance(mk, list) or not mk:
                continue
            mtype = str(mk[0])
            if mtype == "b":
                txt = f"**{txt}**"
            elif mtype == "i":
                txt = f"*{txt}*"
            elif mtype == "s":
                txt = f"~~{txt}~~"
            elif mtype == "c":
                txt = f"`{txt}`"
            elif mtype == "a" and len(mk) > 1 and mk[1]:
                txt = f"[{txt}]({mk[1]})"
        out_parts.append(txt)
    return "".join(out_parts)


def _extract_block_val(raw_entry: Any) -> dict[str, Any] | None:
    if not isinstance(raw_entry, dict):
        return None
    val = raw_entry.get("value") if isinstance(raw_entry.get("value"), dict) else raw_entry
    if not isinstance(val, dict):
        return None
    if val.get("enabled") is False or val.get("alive") is False:
        return None
    return val


def _block_plain_title(val: dict[str, Any]) -> str:
    props = val.get("props") if isinstance(val.get("props"), dict) else {}
    raw_t = props.get("title")
    if raw_t is None and "text" in props:
        raw_t = props.get("text")
    txt = _decode_smartdoc_rich_text(raw_t).strip()
    return txt


def _render_simple_table(
    table_val: dict[str, Any],
    all_blocks: dict[str, dict[str, Any]],
) -> list[str]:
    row_ids = table_val.get("children") or []
    matrix: list[list[str]] = []

    for rid in row_ids:
        r_val = all_blocks.get(rid)
        if not r_val:
            continue
        cell_ids = r_val.get("children") or []
        row_cells: list[str] = []
        for cid in cell_ids:
            c_val = all_blocks.get(cid)
            if not c_val:
                row_cells.append("")
                continue
            cell_texts: list[str] = []
            direct_t = _block_plain_title(c_val)
            if direct_t:
                cell_texts.append(direct_t)
            for sub_id in c_val.get("children") or []:
                sub_val = all_blocks.get(sub_id)
                if sub_val:
                    st = _block_plain_title(sub_val)
                    if st:
                        cell_texts.append(st)
            joined = " / ".join(cell_texts).replace("|", "\\|").replace("\n", "<br>")
            row_cells.append(joined)
        if row_cells:
            matrix.append(row_cells)

    if not matrix:
        return []

    col_cnt = max(len(r) for r in matrix)
    norm_rows = [r + [""] * (col_cnt - len(r)) for r in matrix]
    lines = [
        "| " + " | ".join(norm_rows[0]) + " |",
        "| " + " | ".join(["---"] * col_cnt) + " |",
    ]
    for r in norm_rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return lines


def _render_smartdoc_page_blocks(
    page_id: str,
    all_blocks: dict[str, dict[str, Any]],
    visited_blocks: set[str],
    indent: int = 0,
) -> tuple[list[str], list[str]]:
    """渲染单个智能文档页面内的所有非页面内容块，同时返回该页直接挂载的子页面 ID 列表。"""
    page_val = all_blocks.get(page_id)
    if not page_val:
        return [], []

    lines: list[str] = []
    child_page_ids: list[str] = []

    def _walk_children(children_ids: list[str], level: int) -> None:
        num_idx = 0
        for bid in children_ids:
            if not isinstance(bid, str) or bid in visited_blocks:
                continue
            bval = all_blocks.get(bid)
            if not bval:
                continue
            btype = str(bval.get("type") or "text").lower()

            if btype == "page":
                if bid not in child_page_ids:
                    child_page_ids.append(bid)
                p_title = re.sub(r"[*_`~]", "", _block_plain_title(bval)).strip() or "未命名子页面"
                pad = "  " * level
                lines.append(f"{pad}- 📄 **子页面：《{p_title}》** *(已递归展开于下方子章节)*")
                continue

            visited_blocks.add(bid)

            if btype == "simple_table":
                num_idx = 0
                tbl_lines = _render_simple_table(bval, all_blocks)
                if tbl_lines:
                    lines.append("")
                    lines.extend(tbl_lines)
                    lines.append("")
                continue

            if btype in ("simple_table_row", "simple_table_cell"):
                continue

            txt = _block_plain_title(bval)
            props = bval.get("props") if isinstance(bval.get("props"), dict) else {}
            sub_children = bval.get("children") or []
            pad = "  " * level

            if btype in ("header", "heading1", "h1"):
                num_idx = 0
                if txt:
                    lines.append(f"\n### {txt}")
            elif btype in ("sub_header", "heading2", "h2"):
                num_idx = 0
                if txt:
                    lines.append(f"\n#### {txt}")
            elif btype in ("sub_sub_header", "heading3", "h3", "heading4", "h4"):
                num_idx = 0
                if txt:
                    lines.append(f"\n##### {txt}")
            elif btype in ("bulleted_list", "bullet"):
                num_idx = 0
                lines.append(f"{pad}- {txt}" if txt else f"{pad}-")
            elif btype in ("numbered_list", "ordered_list"):
                num_idx += 1
                lines.append(f"{pad}{num_idx}. {txt}" if txt else f"{pad}{num_idx}.")
            elif btype in ("to_do", "todo"):
                num_idx = 0
                ck = bool(props.get("checked"))
                mark = "x" if ck else " "
                lines.append(f"{pad}- [{mark}] {txt}")
            elif btype in ("quote",):
                num_idx = 0
                if txt:
                    lines.append(f"{pad}> {txt}")
            elif btype in ("callout",):
                num_idx = 0
                if txt:
                    lines.append(f"{pad}> 💡 {txt}")
            elif btype in ("code",):
                num_idx = 0
                lang = str(props.get("language") or "")
                lines.append(f"\n```{lang}\n{txt}\n```\n")
            elif btype in ("divider", "hr"):
                num_idx = 0
                lines.append("\n---\n")
            elif btype in ("toggle",):
                num_idx = 0
                lines.append(f"{pad}- **▸ {txt or '折叠内容'}**")
            elif btype in ("image",):
                num_idx = 0
                img_src = props.get("source") or props.get("url") or ""
                if isinstance(img_src, list):
                    img_src = _decode_smartdoc_rich_text(img_src)
                lines.append(f"{pad}![云文档配图]({img_src})" if img_src else f"{pad}[云文档内嵌图片]")
            else:
                num_idx = 0
                if txt:
                    lines.append(f"{pad}{txt}")

            if sub_children:
                next_level = level + 1 if btype in ("bulleted_list", "bullet", "numbered_list", "ordered_list", "to_do", "todo", "toggle") else level
                _walk_children(sub_children, next_level)

    _walk_children(page_val.get("children") or [], indent)
    return lines, child_page_ids


# ---------------------------------------------------------------------------
# Headless Chrome CDP Session Helper (Zero-CAPTCHA / Strict Public-Share Reader)
# ---------------------------------------------------------------------------

_ACCESS_WALL_PATTERNS = [
    "验证你是人类",
    "请完成安全验证",
    "拖动下方滑块完成拼图",
    "暂无权限访问",
    "暂无查看权限",
    "向作者申请权限",
    "申请权限后可查看",
    "需要密码才能访问",
    "请输入访问密码",
]


def _detect_access_wall(title: str, body_text: str) -> str | None:
    combined = f"{title}\n{body_text[:1500]}"
    for pat in _ACCESS_WALL_PATTERNS:
        if pat in combined:
            return f"该云文档受访问权限或安全验证保护（检测到「{pat}」）。请将云文档分享权限设为「获得链接的人可查看」，或导出为本地文件后上传。"
    if len(body_text.strip()) < 140 and any(k in combined for k in ("登录腾讯文档", "登录飞书", "登录后查看", "扫码登录")):
        return "该云文档未开放免登录公开阅读权限（需登录账号查看）。请将分享范围改为「互联网获得链接的人可查看」，或导出文件上传。"
    return None


class _HeadlessCDPSession:
    """轻量级本地无头浏览器 CDP 会话（严格直连 127.0.0.1，绕过系统 HTTP 代理）。"""

    def __init__(self) -> None:
        self.browser_exe = _find_headless_browser()
        self.port = _pick_free_port()
        self.tmp_dir = tempfile.mkdtemp(prefix="trpg_clouddoc_cdp_")
        self.proc: subprocess.Popen[bytes] | None = None
        self.ws: Any = None
        self._msg_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=2000)
        self._reader_task: asyncio.Task[None] | None = None
        self._host_safety_cache: dict[tuple[str, str, int], bool] = {}
        self._fetch_tasks: set[asyncio.Task[None]] = set()
        self.blocked_urls: list[str] = []

    async def __aenter__(self) -> "_HeadlessCDPSession":
        if not self.browser_exe:
            shutil.rmtree(self.tmp_dir, ignore_errors=True)
            raise RuntimeError("未检测到本机 Chrome 或 Edge 浏览器，无法渲染动态云文档页面。")

        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.proc = subprocess.Popen(
                [
                    self.browser_exe,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--disable-file-system",
                    "--disable-sync",
                    "--disable-translate",
                    "--disable-dev-shm-usage",
                    "--mute-audio",
                    "--renderer-process-limit=1",
                    "--js-flags=--max-old-space-size=512",
                    "--window-size=1280,960",
                    f"--remote-debugging-port={self.port}",
                    f"--user-data-dir={self.tmp_dir}",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            ws_url = ""

            def _probe_cdp_json() -> str:
                return opener.open(f"http://127.0.0.1:{self.port}/json", timeout=1.5).read().decode("utf-8")

            for _ in range(45):
                await asyncio.sleep(0.15)
                try:
                    raw = await asyncio.to_thread(_probe_cdp_json)
                    targets = json.loads(raw)
                    page_targets = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                    if page_targets:
                        ws_url = page_targets[0]["webSocketDebuggerUrl"]
                        break
                except Exception:
                    pass

            if not ws_url:
                raise RuntimeError("启动本地无头浏览器渲染通道超时。")

            self.ws = await websockets.connect(ws_url, max_size=64 * 1024 * 1024, proxy=None)
            self._reader_task = asyncio.create_task(self._read_loop())
            await self.send("Page.enable")
            await self.send("Network.enable")
            await self.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            await self.send("Runtime.enable")
            await self.send(
                "Network.setExtraHTTPHeaders",
                {"headers": {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}},
            )
            return self
        except BaseException:
            await self._cleanup()
            raise

    async def _is_cdp_request_allowed(self, req_url: str) -> bool:
        u = (req_url or "").strip()
        if not u:
            return False
        low = u.lower()
        if low == "about:blank" or low.startswith(("data:", "blob:")):
            return True
        parsed = urllib.parse.urlparse(u)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        port = parsed.port or (443 if scheme == "https" else 80)
        cache_key = (scheme, host, port)
        cached = self._host_safety_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            await asyncio.to_thread(_assert_safe_public_http_url, u)
            self._host_safety_cache[cache_key] = True
            return True
        except Exception:
            self._host_safety_cache[cache_key] = False
            return False

    async def _handle_fetch_paused(self, params: dict[str, Any]) -> None:
        req_id = params.get("requestId")
        if not req_id:
            return
        req_url = str((params.get("request") or {}).get("url") or "")
        try:
            allowed = await self._is_cdp_request_allowed(req_url)
            if allowed:
                await self.send("Fetch.continueRequest", {"requestId": req_id}, timeout=8.0)
            else:
                self.blocked_urls.append(req_url)
                await self.send(
                    "Fetch.failRequest",
                    {"requestId": req_id, "errorReason": "BlockedByClient"},
                    timeout=8.0,
                )
        except Exception:
            pass

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                else:
                    if msg.get("method") == "Fetch.requestPaused":
                        t = asyncio.create_task(self._handle_fetch_paused(msg.get("params") or {}))
                        self._fetch_tasks.add(t)
                        t.add_done_callback(self._fetch_tasks.discard)
                    else:
                        self.events.append(msg)
        except Exception:
            pass
        finally:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("本地无头浏览器渲染连接已关闭"))
            self._pending.clear()

    async def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 25.0) -> dict[str, Any]:
        self._msg_id += 1
        mid = self._msg_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        try:
            await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(mid, None)

    async def eval_js(self, expression: str, await_promise: bool = True, timeout: float = 30.0) -> Any:
        resp = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        return (((resp.get("result") or {}).get("result") or {}).get("value"))

    async def get_response_body_json(self, request_id: str) -> Any:
        try:
            resp = await self.send("Network.getResponseBody", {"requestId": request_id}, timeout=8.0)
            res = resp.get("result") or {}
            body = res.get("body") or ""
            if not body:
                return None
            if res.get("base64Encoded"):
                body = base64.b64decode(body).decode("utf-8", errors="replace")
            return json.loads(body)
        except Exception:
            return None

    async def _cleanup(self) -> None:
        for t in list(self._fetch_tasks):
            t.cancel()
        self._fetch_tasks.clear()
        if self._reader_task:
            self._reader_task.cancel()
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self.proc:
            pid = self.proc.pid
            if os.name == "nt" and pid:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:
                    pass
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
            except Exception:
                pass
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._cleanup()


# ---------------------------------------------------------------------------
# 1. Multi-Layer Tencent Smart Doc (`docs.qq.com/aio/...`) Importer
# ---------------------------------------------------------------------------


def _safe_int(val: Any, default: int = -1) -> int:
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


async def _import_tencent_smartdoc(
    url: str,
    title_hint: str,
    crawl_layers: bool = True,
    max_pages: int = 100,
    max_depth: int = 7,
) -> dict[str, Any]:
    async with _HeadlessCDPSession() as cdp:
        await cdp.send("Page.navigate", {"url": url})

        initial_doc_json: dict[str, Any] | None = None
        scanned_req_ids: set[str] = set()

        for _ in range(55):
            await asyncio.sleep(0.25)
            for ev in list(cdp.events):
                if ev.get("method") == "Network.responseReceived":
                    params = ev.get("params") or {}
                    r_url = str((params.get("response") or {}).get("url") or "")
                    req_id = str(params.get("requestId") or "")
                    if "/api/smartdoc/get/doc" in r_url and req_id and req_id not in scanned_req_ids:
                        scanned_req_ids.add(req_id)
                        await asyncio.sleep(0.25)
                        j = await cdp.get_response_body_json(req_id)
                        if isinstance(j, dict) and isinstance(j.get("result"), dict):
                            initial_doc_json = j
                            break
            if initial_doc_json:
                break

        page_title_dom = str(await cdp.eval_js("document.title || ''") or "").strip()
        page_body_dom = str(await cdp.eval_js("document.body ? document.body.innerText : ''") or "").strip()

        if not initial_doc_json or _safe_int(initial_doc_json.get("retcode"), -1) != 0:
            wall = _detect_access_wall(page_title_dom, page_body_dom)
            if wall:
                raise PermissionError(wall)
            if page_body_dom and len(page_body_dom) > 80:
                clean_t = title_hint or re.sub(r"[-_—]\s*腾讯文档.*$", "", page_title_dom).strip() or "腾讯智能文档"
                return {
                    "title": clean_t,
                    "markdown": f"# {clean_t}\n\n> 来源：{url}\n\n{page_body_dom}",
                    "page_count": 1,
                    "layer_count": 1,
                    "pages_tree": [{"title": clean_t, "breadcrumb": [clean_t], "depth": 1, "markdown": page_body_dom}],
                }
            raise RuntimeError("未能获取腾讯智能文档数据结构，请确认该分享链接有效且已开启公开查看权限。")

        res = initial_doc_json["result"]
        pad_id = str(res.get("padId") or "")
        cur_page_id = str(res.get("curPageId") or "")
        space_pages: list[str] = [str(x) for x in ((res.get("space") or {}).get("pages") or []) if x]
        if cur_page_id and cur_page_id not in space_pages:
            space_pages.insert(0, cur_page_id)

        all_blocks: dict[str, dict[str, Any]] = {}

        def _merge_records_from_result(r_obj: dict[str, Any]) -> list[str]:
            discovered_pages: list[str] = []
            for section_key in ("topPages", "curPageData"):
                rec = ((r_obj.get(section_key) or {}).get("records") or {}).get("block") or {}
                if not isinstance(rec, dict):
                    continue
                for bid, raw_entry in rec.items():
                    bval = _extract_block_val(raw_entry)
                    if not bval:
                        continue
                    # Keep entry with fuller `children` if already present
                    existing = all_blocks.get(bid)
                    if existing and (existing.get("children") and not bval.get("children")):
                        continue
                    all_blocks[bid] = bval
                    if str(bval.get("type") or "").lower() == "page":
                        discovered_pages.append(bid)
            return discovered_pages

        _merge_records_from_result(res)
        fetched_pages: set[str] = {cur_page_id} if cur_page_id else set()

        if crawl_layers and pad_id:
            queue: list[str] = [pid for pid in space_pages if pid not in fetched_pages]
            for bid, bval in list(all_blocks.items()):
                if str(bval.get("type") or "").lower() == "page" and bid not in fetched_pages and bid not in queue:
                    queue.append(bid)

            while queue and len(fetched_pages) < max_pages:
                batch = queue[:6]
                queue = queue[6:]
                for pid in batch:
                    fetched_pages.add(pid)

                js_fetch_batch = f"""
                (async () => {{
                    const m = document.cookie.match(/(?:^|;\\s*)TOK=([^;]+)/);
                    const xsrf = m ? m[1] : '';
                    const padId = {json.dumps(pad_id)};
                    const pids = {json.dumps(batch)};
                    const results = await Promise.all(pids.map(async (pageId) => {{
                        try {{
                            const r = await fetch('/api/smartdoc/get/doc?xsrf=' + encodeURIComponent(xsrf), {{
                                method: 'POST',
                                headers: {{ 'content-type': 'application/json' }},
                                body: JSON.stringify({{ padId, pageId, chunked: 1 }})
                            }});
                            return await r.json();
                        }} catch (e) {{
                            return null;
                        }}
                    }}));
                    return results;
                }})()
                """
                batch_res = await cdp.eval_js(js_fetch_batch, await_promise=True, timeout=25.0)
                if isinstance(batch_res, list):
                    for item in batch_res:
                        if isinstance(item, dict) and isinstance(item.get("result"), dict):
                            new_pages = _merge_records_from_result(item["result"])
                            for np_id in new_pages:
                                if np_id not in fetched_pages and np_id not in queue and len(fetched_pages) + len(queue) < max_pages:
                                    queue.append(np_id)

        # Reconstruct hierarchical multi-layer tree starting from top-level `space_pages`
        doc_title = (
            title_hint
            or re.sub(r"\s*[-_—|]\s*腾讯文档.*$", "", page_title_dom).strip()
            or (
                re.sub(r"[*_`~]", "", _block_plain_title(all_blocks[space_pages[0]])).strip()
                if space_pages and space_pages[0] in all_blocks
                else "腾讯多层智能文档"
            )
        )

        pages_tree: list[dict[str, Any]] = []
        visited_pages: set[str] = set()
        visited_blocks: set[str] = set()
        toc_lines: list[str] = []
        body_sections: list[str] = []
        max_layer_seen = 1

        def _build_page_subtree(pid: str, parent_crumbs: list[str], num_prefix: str, depth: int) -> None:
            nonlocal max_layer_seen
            if pid in visited_pages or depth > max_depth:
                return
            pval = all_blocks.get(pid)
            if not pval:
                return
            visited_pages.add(pid)
            if depth > max_layer_seen:
                max_layer_seen = depth

            raw_p_title = re.sub(r"[*_`~]", "", _block_plain_title(pval)).strip() or f"未命名页面_{len(visited_pages)}"
            crumbs = parent_crumbs + [raw_p_title]

            content_lines, child_pids = _render_smartdoc_page_blocks(pid, all_blocks, visited_blocks, indent=0)
            page_body_md = "\n".join(content_lines).strip()
            if not page_body_md and not child_pids:
                page_body_md = "*(本页暂无正文内容)*"

            toc_indent = "  " * (depth - 1)
            toc_lines.append(f"{toc_indent}- **{num_prefix}** {raw_p_title}")

            h_hashes = "#" * min(depth + 1, 5)
            crumb_str = " / ".join(crumbs)
            section_header = f"{h_hashes} {num_prefix} {raw_p_title}\n> 层级路径：`{crumb_str}`\n"
            body_sections.append(section_header + ("\n" + page_body_md if page_body_md else ""))

            single_page_md = (
                f"# {raw_p_title}\n\n"
                f"- **所属云文档**：{doc_title}\n"
                f"- **多层路径**：`{crumb_str}`\n"
                f"- **原文档链接**：{url}\n\n"
                f"{page_body_md}\n"
            )
            pages_tree.append(
                {
                    "page_id": pid,
                    "title": raw_p_title,
                    "breadcrumb": crumbs,
                    "depth": depth,
                    "section_no": num_prefix,
                    "markdown": single_page_md,
                }
            )

            for c_idx, c_pid in enumerate(child_pids, 1):
                _build_page_subtree(c_pid, crumbs, f"{num_prefix}.{c_idx}", depth + 1)

        root_list = space_pages if crawl_layers else ([cur_page_id] if cur_page_id else space_pages[:1])
        for r_idx, r_pid in enumerate(root_list, 1):
            _build_page_subtree(r_pid, [], str(r_idx), 1)

        combined_md = (
            f"# {doc_title}\n\n"
            f"- **云文档类型**：腾讯多层智能文档 (`docs.qq.com/aio`)\n"
            f"- **原始分享链接**：{url}\n"
            f"- **解析规模**：共 **{max_layer_seen} 层** 嵌套结构 · **{len(pages_tree)} 个子页面**\n\n"
            f"## 📑 多层智能文档目录树\n\n"
            + "\n".join(toc_lines)
            + "\n\n---\n\n"
            + "\n\n---\n\n".join(body_sections)
            + "\n"
        )

        return {
            "title": doc_title,
            "markdown": combined_md,
            "page_count": len(pages_tree),
            "layer_count": max_layer_seen,
            "pages_tree": pages_tree,
        }


# ---------------------------------------------------------------------------
# 2. Google Docs / Google Sheets Fast Export + Fallback
# ---------------------------------------------------------------------------


def _try_google_direct_export(url: str, platform: str, title_hint: str) -> dict[str, Any] | None:
    m = re.search(r"/(?:document|spreadsheets)/d/([a-zA-Z0-9_-]+)", url)
    if not m:
        return None
    doc_id = m.group(1)
    safe_opener = urllib.request.build_opener(_SafePublicRedirectHandler())
    if platform == "google_doc":
        exp_url = f"https://docs.google.com/document/d/{doc_id}/export?format=txt"
        _assert_safe_public_http_url(exp_url)
        req = urllib.request.Request(exp_url, headers={"User-Agent": "Mozilla/5.0"})
        raw = safe_opener.open(req, timeout=15).read(32 * 1024 * 1024).decode("utf-8-sig", errors="replace")
        if "<!DOCTYPE html>" in raw[:300] or "<html" in raw[:300].lower():
            return None
        title = title_hint or f"GoogleDoc_{doc_id[:8]}"
        md = f"# {title}\n\n> 来源：{url}\n\n{raw.strip()}\n"
        return {
            "title": title,
            "markdown": md,
            "page_count": 1,
            "layer_count": 1,
            "pages_tree": [{"title": title, "breadcrumb": [title], "depth": 1, "markdown": md}],
        }

    if platform == "google_sheet":
        exp_url = f"https://docs.google.com/spreadsheets/d/{doc_id}/export?format=xlsx"
        _assert_safe_public_http_url(exp_url)
        req = urllib.request.Request(exp_url, headers={"User-Agent": "Mozilla/5.0"})
        data = safe_opener.open(req, timeout=18).read(48 * 1024 * 1024)
        if data[:2] != b"PK":
            return None
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
            tf.write(data)
            tmp_xlsx = Path(tf.name)
        try:
            parsed = ingest_file(tmp_xlsx)
            title = title_hint or f"GoogleSheet_{doc_id[:8]}"
            md = f"# {title}\n\n> 来源：{url}\n\n{parsed['text']}\n"
            return {
                "title": title,
                "markdown": md,
                "page_count": max(1, parsed.get("page_count") or 1),
                "layer_count": 1,
                "pages_tree": [{"title": title, "breadcrumb": [title], "depth": 1, "markdown": md}],
            }
        finally:
            tmp_xlsx.unlink(missing_ok=True)
    return None


# ---------------------------------------------------------------------------
# 3. Universal Rendered Cloud Doc / Sheet / Wiki / Online TRPG Log Extractor
# ---------------------------------------------------------------------------

_DOM_TO_MARKDOWN_JS = r"""
(async () => {
    // Scroll main scrollable containers gently to hydrate virtualized blocks (Feishu / Notion / Yuque / SealDice Log)
    const scrollers = Array.from(document.querySelectorAll('*')).filter(el => {
        const st = window.getComputedStyle(el);
        return (st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 300;
    });
    const mainScroller = scrollers.sort((a, b) => b.scrollHeight - a.scrollHeight)[0] || document.scrollingElement;
    if (mainScroller) {
        const maxSteps = 10;
        const stepPx = Math.max(800, Math.floor(mainScroller.scrollHeight / maxSteps));
        for (let i = 0; i < maxSteps; i++) {
            mainScroller.scrollTop = Math.min(mainScroller.scrollTop + stepPx, mainScroller.scrollHeight);
            await new Promise(r => setTimeout(r, 140));
            if (mainScroller.scrollTop + mainScroller.clientHeight >= mainScroller.scrollHeight - 20) break;
        }
        mainScroller.scrollTop = 0;
        await new Promise(r => setTimeout(r, 120));
    }

    const cleanTitle = (document.title || '')
        .replace(/\s*[-_—|]\s*(腾讯文档|飞书云文档|飞书文档|金山文档|WPS云文档|语雀|石墨文档|Notion|Google\s*Docs).*$/i, '')
        .trim();

    // Extract structured Markdown from semantic DOM (headings, tables, lists, code, paragraphs)
    const root =
        document.querySelector('.wiki-content, .docx-container, .lark-editor-core, .yuque-doc-content, .ne-viewer-body, .notion-page-content, .ql-editor, main, article')
        || document.body;

    const lines = [];
    const seenTables = new Set();

    function tableToMd(tbl) {
        if (seenTables.has(tbl)) return;
        seenTables.add(tbl);
        const rows = Array.from(tbl.querySelectorAll('tr'));
        if (!rows.length) return;
        const matrix = rows.map(tr =>
            Array.from(tr.querySelectorAll('th, td')).map(td =>
                (td.innerText || '').trim().replace(/\|/g, '\\|').replace(/\r?\n+/g, '<br>')
            )
        ).filter(r => r.some(c => c.length > 0));
        if (!matrix.length) return;
        const cols = Math.max(...matrix.map(r => r.length));
        const norm = matrix.map(r => r.concat(Array(cols - r.length).fill('')));
        lines.push('');
        lines.push('| ' + norm[0].join(' | ') + ' |');
        lines.push('| ' + Array(cols).fill('---').join(' | ') + ' |');
        for (let i = 1; i < norm.length; i++) {
            lines.push('| ' + norm[i].join(' | ') + ' |');
        }
        lines.push('');
    }

    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT, null);
    let node = walker.currentNode;
    while (node) {
        const tag = (node.tagName || '').toUpperCase();
        if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'NAV') {
            node = walker.nextSibling() || walker.parentNode && walker.nextNode();
            continue;
        }
        if (tag === 'TABLE') {
            tableToMd(node);
        } else if (/^H[1-6]$/.test(tag)) {
            const lvl = parseInt(tag[1], 10);
            const t = (node.innerText || '').trim();
            if (t) lines.push('\n' + '#'.repeat(Math.min(lvl + 1, 6)) + ' ' + t);
        } else if (tag === 'PRE') {
            const t = (node.innerText || '').trim();
            if (t) lines.push('\n```\n' + t + '\n```\n');
        } else if (tag === 'IMG') {
            const src = node.getAttribute('data-src') || node.getAttribute('src') || '';
            if (src && /^https?:\/\//i.test(src) && (node.naturalWidth === 0 || node.naturalWidth >= 48)) {
                lines.push('\n![云文档配图](' + src + ')\n');
            }
        }
        node = walker.nextNode();
    }

    const rawBodyText = (root.innerText || document.body.innerText || '').trim();

    // Collect visible sidebar sub-page links for multi-page Wiki / Knowledge bases (same host)
    const subLinks = [];
    const curOrigin = location.origin;
    const curHref = location.href.split('#')[0];
    document.querySelectorAll('aside a[href], .wiki-tree a[href], .catalog a[href], [role="tree"] a[href]').forEach(a => {
        try {
            const u = new URL(a.getAttribute('href'), location.href);
            const cleanHref = u.href.split('#')[0];
            const label = (a.innerText || '').trim();
            if (u.origin === curOrigin && cleanHref !== curHref && label && label.length <= 80) {
                if (!subLinks.some(x => x.url === cleanHref)) {
                    subLinks.push({ title: label, url: cleanHref });
                }
            }
        } catch (_e) {}
    });

    return {
        title: cleanTitle,
        structuredBlocks: lines.join('\n').trim(),
        rawText: rawBodyText,
        subLinks: subLinks.slice(0, 18)
    };
})()
"""


def _extract_strings_from_opendoc_payload(payload: Any) -> str:
    """从腾讯文档/表格 `/dop-api/opendoc` 或在线跑团染色器 JSON 响应中提取可读正文或单元格矩阵。"""
    if not isinstance(payload, dict):
        return ""

    # SealDice online log JSON (`items` / `logs` / `data`)
    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    for key in ("items", "logs", "messages"):
        arr = payload.get(key) or data_obj.get(key)
        if isinstance(arr, list) and arr:
            log_lines: list[str] = []
            for it in arr:
                if not isinstance(it, dict):
                    continue
                nick = it.get("nickname") or it.get("name") or it.get("sender") or "角色"
                tm = it.get("time") or ""
                msg = it.get("message") or it.get("content") or it.get("text") or ""
                if isinstance(msg, str) and msg.strip():
                    prefix = f"[{tm}] " if tm else ""
                    log_lines.append(f"{prefix}<{nick}>: {msg.strip()}")
            if log_lines:
                return "\n".join(log_lines)

    # Tencent Classic Doc / Sheet `clientVars` text extraction
    cv = payload.get("clientVars")
    if isinstance(cv, dict):
        collab = cv.get("collab_client_vars") or {}
        if isinstance(collab, dict):
            init_apool = collab.get("initialAttributedText") or {}
            if isinstance(init_apool, dict) and isinstance(init_apool.get("text"), list):
                joined = "\n".join(str(x) for x in init_apool["text"] if x)
                if len(joined.strip()) > 30:
                    return joined.strip()
    return ""


async def _import_rendered_cloud_doc(
    url: str,
    platform: str,
    platform_label: str,
    title_hint: str,
    crawl_layers: bool = True,
) -> dict[str, Any]:
    async with _HeadlessCDPSession() as cdp:
        await cdp.send("Page.navigate", {"url": url})

        # Wait for SPA hydration & network settling
        await asyncio.sleep(3.2)
        for _ in range(10):
            ready = await cdp.eval_js("document.readyState")
            body_len = await cdp.eval_js("document.body ? document.body.innerText.trim().length : 0")
            if ready == "complete" and isinstance(body_len, (int, float)) and body_len > 160:
                break
            await asyncio.sleep(0.5)

        # Inspect captured XHR JSON responses (e.g. Tencent opendoc / SealDice load_data)
        xhr_extracted_chunks: list[str] = []
        for ev in list(cdp.events):
            if ev.get("method") != "Network.responseReceived":
                continue
            params = ev.get("params") or {}
            resp = params.get("response") or {}
            r_url = str(resp.get("url") or "")
            mime = str(resp.get("mimeType") or "").lower()
            if any(k in r_url for k in ("opendoc", "get/sheet", "smartsheet", "load_data", "api/log", "/api/")):
                if "json" in mime or "javascript" in mime or "text/plain" in mime:
                    req_id = str(params.get("requestId") or "")
                    if req_id:
                        j = await cdp.get_response_body_json(req_id)
                        extra = _extract_strings_from_opendoc_payload(j)
                        if extra:
                            xhr_extracted_chunks.append(extra)

        dom_data = await cdp.eval_js(_DOM_TO_MARKDOWN_JS, await_promise=True, timeout=35.0) or {}
        dom_title = str(dom_data.get("title") or "").strip()
        raw_text = str(dom_data.get("rawText") or "").strip()
        structured_blocks = str(dom_data.get("structuredBlocks") or "").strip()
        sub_links: list[dict[str, str]] = list(dom_data.get("subLinks") or [])

        combined_body = "\n\n".join([c for c in xhr_extracted_chunks if c]).strip()
        if raw_text and len(raw_text) > len(combined_body):
            # Merge any Markdown tables extracted from DOM with full readable text
            if "|" in structured_blocks and "---" in structured_blocks:
                combined_body = f"{raw_text}\n\n### 提取的结构化表格\n\n{structured_blocks}"
            else:
                combined_body = raw_text

        wall = _detect_access_wall(dom_title, combined_body)
        if wall:
            raise PermissionError(wall)

        if not combined_body or len(combined_body.strip()) < 10:
            raise RuntimeError(
                f"打开 {platform_label} 页面后未读取到有效正文（可能是私有链接、Canvas 纯图渲染或网络超时）。请确认链接已开启「公开可查看」权限。"
            )

        doc_title = title_hint or dom_title or platform_label
        pages_tree: list[dict[str, Any]] = [
            {
                "title": doc_title,
                "breadcrumb": [doc_title],
                "depth": 1,
                "section_no": "1",
                "markdown": f"# {doc_title}\n\n- **来源类型**：{platform_label}\n- **链接**：{url}\n\n{combined_body}\n",
            }
        ]

        # Optional multi-page Wiki / Knowledge Base sub-page crawl (Feishu Wiki / Yuque Book)
        if crawl_layers and sub_links and platform in ("feishu", "yuque", "notion"):
            for idx, sl in enumerate(sub_links[:12], 2):
                sub_url = sl.get("url") or ""
                sub_t = sl.get("title") or f"子页面_{idx}"
                if not sub_url:
                    continue
                try:
                    await asyncio.to_thread(_assert_safe_public_http_url, sub_url)
                    await cdp.send("Page.navigate", {"url": sub_url})
                    await asyncio.sleep(2.0)
                    sub_dom = await cdp.eval_js(_DOM_TO_MARKDOWN_JS, await_promise=True, timeout=20.0) or {}
                    sub_raw = str(sub_dom.get("rawText") or "").strip()
                    if sub_raw and not _detect_access_wall(sub_t, sub_raw):
                        pages_tree.append(
                            {
                                "title": sub_t,
                                "breadcrumb": [doc_title, sub_t],
                                "depth": 2,
                                "section_no": f"1.{idx - 1}",
                                "markdown": f"# {sub_t}\n\n- **所属知识库**：{doc_title}\n- **链接**：{sub_url}\n\n{sub_raw}\n",
                            }
                        )
                except Exception:
                    continue

        layer_cnt = max(p["depth"] for p in pages_tree)
        if len(pages_tree) > 1:
            toc = "\n".join(f"- **{p['section_no']}** {p['title']}" for p in pages_tree)
            sections = "\n\n---\n\n".join(
                f"## {p['section_no']} {p['title']}\n\n" + p["markdown"].split("\n\n", 2)[-1]
                for p in pages_tree
            )
            final_md = (
                f"# {doc_title}\n\n"
                f"- **云文档类型**：{platform_label}\n"
                f"- **原始分享链接**：{url}\n"
                f"- **解析规模**：共 **{layer_cnt} 层** · **{len(pages_tree)} 个页面**\n\n"
                f"## 📑 目录\n\n{toc}\n\n---\n\n{sections}\n"
            )
        else:
            final_md = (
                f"# {doc_title}\n\n"
                f"- **云文档类型**：{platform_label}\n"
                f"- **原始分享链接**：{url}\n\n"
                f"{combined_body}\n"
            )

        return {
            "title": doc_title,
            "markdown": final_md,
            "page_count": len(pages_tree),
            "layer_count": layer_cnt,
            "pages_tree": pages_tree,
        }


# ---------------------------------------------------------------------------
# Pain Point #29: Localize Embedded Cloud Document Images for Offline Durability
# ---------------------------------------------------------------------------

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_DOMESTIC_IMG_DOMAINS = ("qq.com", "qpic.cn", "gtimg.com", "myqcloud.com", "feishu.cn", "larksuite.com", "wps.cn", "kdocs.cn", "aliyuncs.com", "yuque.com", "shimo.im")


_MAX_CLOUD_IMG_BYTES = 12 * 1024 * 1024
MAX_CLOUD_IMPORT_LINKS = 8


def _download_single_cloud_image(img_url: str, dst_dir: Path, referer_url: str = "") -> str | None:
    """Download remote raster image into `dst_dir` (`workspace/assets/cloud_imgs/`) and return workspace-relative path."""
    _assert_safe_public_http_url(img_url)
    dst_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:14]
    existing = [p for p in dst_dir.glob(f"cloud_{digest}.*") if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}]
    if existing:
        return f"assets/cloud_imgs/{existing[0].name}"

    host = (urllib.parse.urlparse(img_url).netloc or "").lower()
    use_direct = any(d in host for d in _DOMESTIC_IMG_DOMAINS)
    handlers: list[Any] = [_SafePublicRedirectHandler()]
    if use_direct:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/png,image/jpeg,image/gif;q=0.9",
    }
    if referer_url:
        headers["Referer"] = referer_url
    req = urllib.request.Request(img_url, headers=headers)
    with opener.open(req, timeout=8) as resp:
        raw = resp.read(_MAX_CLOUD_IMG_BYTES + 1)
    if not raw or len(raw) < 16 or len(raw) > _MAX_CLOUD_IMG_BYTES:
        return None

    # Strict raster magic-byte allowlist ONLY (never save .svg / HTML / script payloads!)
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        ext = ".gif"
    elif raw[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif raw[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        ext = ".webp"
    elif raw[:2] == b"BM" and len(raw) >= 54:
        ext = ".bmp"
    else:
        return None

    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as _im:
            _im.verify()
    except Exception:
        return None

    fname = f"cloud_{digest}{ext}"
    dst_fp = dst_dir / fname
    tmp_fp = dst_dir / f".{fname}.{os.getpid()}.{hashlib.sha1(os.urandom(8)).hexdigest()[:6]}.tmp"
    try:
        tmp_fp.write_bytes(raw)
        for _att in range(5):
            try:
                os.replace(tmp_fp, dst_fp)
                break
            except (PermissionError, OSError):
                if _att == 4:
                    raise
                time.sleep(0.015 * (_att + 1))
    except Exception:
        tmp_fp.unlink(missing_ok=True)
        raise
    return f"assets/cloud_imgs/{fname}"


def localize_cloud_doc_images_sync(
    item_data: dict[str, Any],
    dst_dir: Path,
    referer_url: str = "",
    max_images: int = 35,
) -> int:
    """Replace remote Markdown image URLs in `item_data['markdown']` and `pages_tree` with local `assets/cloud_imgs/...`."""
    md_main = str(item_data.get("markdown") or "")
    urls_found: list[str] = []
    for m in _MD_IMAGE_RE.finditer(md_main):
        u = m.group(2)
        if u not in urls_found:
            urls_found.append(u)
    for node in item_data.get("pages_tree") or []:
        for m in _MD_IMAGE_RE.finditer(str(node.get("markdown") or "")):
            u = m.group(2)
            if u not in urls_found:
                urls_found.append(u)

    if not urls_found:
        return 0

    url_map: dict[str, str] = {}
    for u in urls_found[:max_images]:
        try:
            rel_saved = _download_single_cloud_image(u, dst_dir, referer_url=referer_url)
            if rel_saved:
                url_map[u] = rel_saved
        except Exception as exc:
            log.debug("云文档内嵌图片本地化跳过 (%s): %s", u[:80], exc)

    if not url_map:
        return 0

    def _sub_fn(m: re.Match[str]) -> str:
        alt_t, orig_u = m.group(1), m.group(2)
        local_rel = url_map.get(orig_u)
        return f"![{alt_t}]({local_rel})" if local_rel else m.group(0)

    item_data["markdown"] = _MD_IMAGE_RE.sub(_sub_fn, md_main)
    for node in item_data.get("pages_tree") or []:
        if node.get("markdown"):
            node["markdown"] = _MD_IMAGE_RE.sub(_sub_fn, str(node["markdown"]))
    return len(url_map)


# ---------------------------------------------------------------------------
# Public Entrypoint: Import One or Multiple Cloud Docs from Raw Share Text
# ---------------------------------------------------------------------------


async def import_cloud_share_items(
    share_text: str,
    crawl_layers: bool = True,
    localize_images_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """解析整段分享文本并逐个抓取云文档，返回标准化结构列表。"""
    parsed_items = parse_share_input(share_text)
    if not parsed_items:
        raise ValueError("未在输入内容中识别到有效的 http/https 云文档分享链接，请直接粘贴完整的分享消息或网址。")
    if len(parsed_items) > MAX_CLOUD_IMPORT_LINKS:
        log.warning("云文档单次分享链接超过上限 (%d > %d)，仅处理前 %d 条", len(parsed_items), MAX_CLOUD_IMPORT_LINKS, MAX_CLOUD_IMPORT_LINKS)
        parsed_items = parsed_items[:MAX_CLOUD_IMPORT_LINKS]

    imported_results: list[dict[str, Any]] = []
    errors: list[str] = []

    for item in parsed_items:
        url = item["url"]
        platform = item["platform"]
        platform_label = item["platform_label"]
        title_hint = item["title_hint"]
        doc_kind = item["doc_kind"]
        t0 = time.perf_counter()

        try:
            await asyncio.to_thread(_assert_safe_public_http_url, url)
            data: dict[str, Any] | None = None
            if platform == "tencent_smartdoc":
                data = await _import_tencent_smartdoc(
                    url=url,
                    title_hint=title_hint,
                    crawl_layers=crawl_layers,
                )
            elif platform in ("google_doc", "google_sheet"):
                data = await asyncio.to_thread(_try_google_direct_export, url, platform, title_hint)
                if data is None:
                    data = await _import_rendered_cloud_doc(
                        url=url,
                        platform=platform,
                        platform_label=platform_label,
                        title_hint=title_hint,
                        crawl_layers=crawl_layers,
                    )
            else:
                data = await _import_rendered_cloud_doc(
                    url=url,
                    platform=platform,
                    platform_label=platform_label,
                    title_hint=title_hint,
                    crawl_layers=crawl_layers,
                )

            localized_imgs = 0
            if localize_images_dir is not None:
                localized_imgs = await asyncio.to_thread(
                    localize_cloud_doc_images_sync,
                    data,
                    localize_images_dir,
                    url,
                )

            md_text = data["markdown"]
            elapsed = round(time.perf_counter() - t0, 2)
            log.info(
                "云文档导入成功: [%s] %s | 层数=%d | 页数=%d | 字数=%d | 固化配图=%d | 耗时=%.2fs",
                platform_label,
                data["title"],
                data["layer_count"],
                data["page_count"],
                len(md_text),
                localized_imgs,
                elapsed,
            )
            imported_results.append(
                {
                    "title": data["title"],
                    "url": url,
                    "platform": platform,
                    "platform_label": platform_label,
                    "doc_kind": doc_kind,
                    "markdown": md_text,
                    "page_count": data["page_count"],
                    "layer_count": data["layer_count"],
                    "char_count": len(md_text),
                    "line_count": md_text.count("\n") + 1,
                    "preview": md_text[:450],
                    "pages_tree": data.get("pages_tree") or [],
                    "localized_image_count": localized_imgs,
                    "elapsed_sec": elapsed,
                }
            )
        except Exception as exc:
            log.warning("云文档导入失败 (%s): %s", url, exc)
            errors.append(f"【{platform_label}】{exc}")

    if not imported_results and errors:
        raise RuntimeError("；".join(errors))

    return imported_results
