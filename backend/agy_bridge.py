"""Block 4: Dual-Engine AI Bridge — Supports Antigravity (`ConversationService` + `google.antigravity`) & Official `DeepSeek Harness` (`deepseek_harness` SDK)."""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Callable

_STUDIO_ROOT = Path(__file__).resolve().parent.parent
for _cand_mcp in (
    _STUDIO_ROOT.parent / "qq-trpg-mcp",
    _STUDIO_ROOT / "qq_mcp",
):
    if _cand_mcp.is_dir() and str(_cand_mcp) not in sys.path:
        sys.path.insert(0, str(_cand_mcp))

from server.crypto_vfs import dpapi_protect, dpapi_unprotect  # noqa: E402

APP_DATA_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
_BINARY_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PROTO_GARBAGE_TAG_RE = re.compile(r"(\[(?:图片|表情图)#\d+[^\]]*?\d+x\d+)\s+[^\]]*\ufffd[^\]]*\]")
_AI_SETTINGS_IO_LOCK = threading.RLock()
_TEXT_ONLY_MODEL_HINTS = (
    "deepseek-chat",
    "deepseek-reasoner",
    "deepseek-r1",
    "deepseek-v3",
    "deepseek-v4",
)
_PUBLIC_CLOUD_ONLY_PROVIDERS = {
    "deepseek_api",
    "kimi",
    "qwen",
    "siliconflow",
    "zhipu",
    "gemini",
    "doubao",
}
_MASKED_KEY_RE = re.compile(r"^.{2,6}\.\.\..{2,6}$")


def _validate_ai_base_url(raw_url: str, provider: str = "") -> str:
    """Validate AI endpoint base URL against protocol abuse, cloud metadata SSRF, and self-port loopback."""
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return ""
    parsed = urllib.parse.urlparse(u)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("AI 接口地址仅支持 http:// 或 https:// 协议")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("AI 接口地址不允许内嵌账号或密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("AI 接口地址缺少有效主机名")
    if host in ("metadata.google.internal", "metadata.goog", "instance-data") or (
        host.endswith(".internal") and "metadata" in host
    ):
        raise ValueError("禁止将 AI 接口地址指向云服务元数据主机")

    eff_port = parsed.port or (443 if scheme == "https" else 80)
    studio_ports = {17860}
    try:
        env_p = int(os.environ.get("TRPG_STUDIO_PORT") or "0")
        if env_p > 0:
            studio_ports.add(env_p)
    except ValueError:
        pass

    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    if host == "localhost":
        ips.append(ipaddress.ip_address("127.0.0.1"))
    else:
        try:
            ips.append(ipaddress.ip_address(host))
        except ValueError:
            try:
                for _fam, _st, _pr, _cn, sockaddr in socket.getaddrinfo(host, eff_port, type=socket.SOCK_STREAM):
                    try:
                        ips.append(ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0]))
                    except ValueError:
                        pass
            except OSError:
                pass

    prov = (provider or "").strip().lower()
    for ip_obj in ips:
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast or ip_obj.is_reserved:
            raise ValueError(f"禁止将 AI 接口地址指向受保护或保留地址段 ({ip_obj})")
        if ip_obj.is_loopback and eff_port in studio_ports:
            raise ValueError(f"禁止将 AI 接口地址回环指向本工作台自身监听端口 ({eff_port})")
        if prov in _PUBLIC_CLOUD_ONLY_PROVIDERS and (ip_obj.is_private or ip_obj.is_loopback or not ip_obj.is_global):
            raise ValueError(f"公网云端厂商 [{prov}] 不允许配置为内网或本机回环地址；如需连接本地模型请选用 Ollama / LM Studio / 自定义兼容接口")
    return u


def _guess_image_mime(img_p: Path) -> str:
    """Detect true image MIME by magic bytes first (handles QQNT PNG/GIF/WEBP saved as `.jpg` or extensionless)."""
    try:
        from backend.log_renderer import detect_image_mime_and_ext

        true_mime, _ext, _is_gif = detect_image_mime_and_ext(img_p)
        if true_mime and true_mime.startswith("image/"):
            return true_mime
    except Exception:
        pass
    ext = img_p.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext == ".gif":
        return "image/gif"
    if ext == ".webp":
        return "image/webp"
    if ext == ".bmp":
        return "image/bmp"
    return "image/jpeg"


def _is_valid_image_by_magic(img_p: Path) -> bool:
    if not img_p.is_file():
        return False
    try:
        with img_p.open("rb") as fp:
            hdr = fp.read(16)
    except OSError:
        return False
    if len(hdr) < 4:
        return False
    if hdr.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if hdr.startswith(b"\xff\xd8\xff"):
        return True
    if hdr[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP":
        return True
    if hdr[:2] == b"BM":
        return True
    return False


def _prepare_vision_image_payload(img_p: Path, max_dim: int = 1440, max_bytes: int = 4 * 1024 * 1024) -> tuple[str, bytes] | None:
    """Return `(true_mime, optimized_bytes)` safe for Gemini/OpenAI vision endpoints (resizes 4K/oversized images & fixes spoofed `.jpg`)."""
    if not _is_valid_image_by_magic(img_p):
        return None
    try:
        from backend.log_renderer import prepare_optimized_embed_image

        opt_p, true_mime, _ext, is_gif = prepare_optimized_embed_image(img_p, compress_oversized=True, max_dim=max_dim)
        raw = opt_p.read_bytes()
        if len(raw) <= max_bytes and true_mime != "image/bmp" and not (is_gif and len(raw) > 2 * 1024 * 1024):
            return true_mime, raw
        # Re-encode oversized/animated/BMP image to compact first-frame JPEG for vision models
        import io
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as src:
            w, h = src.size
            if w <= 0 or h <= 0 or w * h > 36_000_000:
                return None
            im = ImageOps.exif_transpose(src)
            if getattr(im, "is_animated", False):
                im.seek(0)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            if max(im.size) > max_dim:
                im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            im.save(out_buf, format="JPEG", quality=85, optimize=True)
            return "image/jpeg", out_buf.getvalue()
    except Exception:
        try:
            raw = img_p.read_bytes()
            if len(raw) <= max_bytes:
                return _guess_image_mime(img_p), raw
        except Exception:
            pass
    return None


def _is_known_text_only_model(model_name: str) -> bool:
    low = (model_name or "").strip().lower()
    if any(k in low for k in ("vl", "vision", "4v", "4o", "omni", "gemini", "claude", "qvq")):
        return False
    return any(low.startswith(h) or f"/{h}" in low for h in _TEXT_ONLY_MODEL_HINTS)


def _sanitize_clean_text(s: str) -> str:
    """Strip non-whitespace ASCII control bytes and broken protobuf image-tag tails so `read_file` never flags `.md` snapshots as binary."""
    if not s:
        return ""
    cleaned = _BINARY_CTRL_RE.sub("", str(s))
    cleaned = _PROTO_GARBAGE_TAG_RE.sub(r"\1]", cleaned)
    return cleaned.replace("\ufffd", "")

AI_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "antigravity_desktop": {
        "label": "反重力 Antigravity 本地直连",
        "tag": "免Key · 本地会话",
        "base_url": "",
        "default_model": "flash",
        "models": ["flash", "pro"],
        "needs_key": False,
        "is_domestic": False,
        "key_url": "",
        "guide": "已安装并运行反重力桌面端时全自动免密钥直连。",
    },
    "deepseek_harness": {
        "label": "DeepSeek Harness 原生 Agent",
        "tag": "自动识别本机 dsh",
        "base_url": "",
        "default_model": "deepseek-v4-flash",
        "models": ["deepseek-v4-flash", "deepseek-flash", "deepseek-chat", "deepseek-reasoner"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://platform.deepseek.com/api_keys",
        "guide": "自动识别本机已安装的 dsh 运行时（支持复用 ~/.dsh 登录态）；若本机未装 dsh，填好密钥后会自动回退直连 DeepSeek 官方 API。",
    },
    "deepseek_api": {
        "label": "DeepSeek 官方开放平台",
        "tag": "国内直连 · 高性价比",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://platform.deepseek.com/api_keys",
        "guide": "无需任何外部框架，填入 sk- 开头的 DeepSeek API Key 即可国内极速直连。",
    },
    "zhipu": {
        "label": "智谱清言 GLM (含永久免费模型)",
        "tag": "推荐萌新 · 免费可用",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "models": ["glm-4-flash", "glm-4-air", "glm-4-plus", "glm-z1-flash"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "guide": "智谱官方 glm-4-flash / glm-z1-flash 为免费模型，手机号注册复制 API Key 即可 0 成本无限畅聊！",
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow",
        "tag": "新人送额度 · 模型全",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
        "models": [
            "Qwen/Qwen2.5-7B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen2.5-72B-Instruct",
        ],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://cloud.siliconflow.cn/account/ak",
        "guide": "国内免翻墙聚合平台，Qwen2.5-7B 等多款小模型免费，新注册还送满血 DeepSeek 体验额度。",
    },
    "kimi": {
        "label": "Kimi 月之暗面 (Moonshot)",
        "tag": "超长跑团Log强项",
        "base_url": "https://api.moonshot.cn/v1",
        "default_model": "moonshot-v1-128k",
        "models": ["moonshot-v1-128k", "moonshot-v1-32k", "kimi-latest"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://platform.moonshot.cn/console/api-keys",
        "guide": "擅长一次性阅读十几万字超长跑团群记录与设定集，手机号登录官网即可领新人免费额度。",
    },
    "qwen": {
        "label": "阿里云百炼 · 通义千问",
        "tag": "送百万免费Token",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo", "qwen-long"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://bailian.console.aliyun.com/?apiKey=1",
        "guide": "阿里云官方通道，开通百炼即送百万免费 Token，稳定高速。",
    },
    "doubao": {
        "label": "豆包 · 火山方舟",
        "tag": "字节国内直连",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "doubao-1-5-pro-32k-250115",
        "models": ["doubao-1-5-pro-32k-250115", "doubao-1-5-lite-32k-250115"],
        "needs_key": True,
        "is_domestic": True,
        "key_url": "https://console.volcengine.com/ark",
        "guide": "字节火山方舟接口，模型栏可填预置模型名或你的推理接入点 ep-xxxx。",
    },
    "ollama_local": {
        "label": "Ollama 本地免费离线模型",
        "tag": "纯本地 · 免联网免Key",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:7b",
        "models": [],
        "needs_key": False,
        "is_domestic": True,
        "key_url": "https://ollama.com/",
        "guide": "本机安装并运行 Ollama 后自动识别已下载模型，断网可用、完全免费。",
    },
    "lmstudio_local": {
        "label": "LM Studio 本地离线模型",
        "tag": "纯本地 · 免联网免Key",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "local-model",
        "models": [],
        "needs_key": False,
        "is_domestic": True,
        "key_url": "https://lmstudio.ai/",
        "guide": "在 LM Studio 开启 Local Server (端口 1234) 即可免 Key 直连。",
    },
    "gemini": {
        "label": "Google Gemini 官方 API",
        "tag": "多模态看图强",
        "base_url": "https://generativelanguage.googleapis.com",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
        "needs_key": True,
        "is_domestic": False,
        "key_url": "https://aistudio.google.com/apikey",
        "guide": "Google AI Studio 申请免费 API Key 即可使用（需海外网络环境或自定义反代 Base URL）。",
    },
    "openai_compat": {
        "label": "自定义 OpenAI 兼容 / 中转站",
        "tag": "OneAPI / NewAPI",
        "base_url": "",
        "default_model": "gpt-4o-mini",
        "models": ["gpt-4o-mini", "claude-3-7-sonnet", "deepseek-chat"],
        "needs_key": True,
        "is_domestic": False,
        "key_url": "",
        "guide": "支持任意兼容 OpenAI `/v1/chat/completions` 协议的聚合中转站或私有部署服务。",
    },
}

_DOMESTIC_OR_LOCAL_HOSTS = (
    "127.0.0.1",
    "localhost",
    "deepseek.com",
    "siliconflow.cn",
    "moonshot.cn",
    "aliyuncs.com",
    "bigmodel.cn",
    "volces.com",
    "baidubce.com",
    "minimaxi.com",
)

SYSTEM_PROMPT_TEMPLATE = """你是内置在《Trpg is all you need》跑团创作工作台第四板块中的【跑团智囊与世界书创作副手】（当前驱动引擎：{engine_label}）。
当前用户是跑团主持人（Gm），正在使用本工作台提取 QQ 群聊与私聊记录、导入云端设定文档、管理多级世界书设定集与撰写模组战报。

你的核心职责与注意事项：
1. **直接回答，无需寒暄客套**：上下文中已由跑团工作台自动同步挂载了用户选择的 Log 记录、实时角色血条/资源变动、左侧正在编辑的 Markdown 世界书文档或外部规则书/人物卡。除非挂载资料中缺少信息，否则**优先直接基于已挂载文本作答**，以保证最快响应速度。
2. **PDF 规则书页码锚点引用约定（重要）**：当引用上下文中带有 `## [第 N 页]` 标记的 PDF 规则书条文时，请在引用处用标准角标格式注明出处：`[PDF:文件名.pdf#pN]`（例如 `[PDF:DND5核心规则.pdf#p142]`），工作台会自动将该角标渲染为可点击直跳 PDF 第 N 页的交互按钮！
3. **多模态原图识别**：若上下文附带了本地 QQ 群图片缓存路径且用户要求看图/识图，可结合图片或前后语境分析画面细节。
4. **辅助世界书与模组创作**：你输出的团报、战损统计、世界书词条、NPC 设定或规则裁定应结构清晰，方便用户一键点击【插入光标处】、【追加到当前文档】或【存为新文档】。
5. **内容整洁约定**：若群聊或旧日志中偶有成人暴露或过度血腥描写，直接以一句中性因果概括跳过敏感细节。
"""


def _sanitize_pasted_key(raw_key: str) -> str:
    """自动帮小白清理复制密钥时误带的引号、中文空格、换行或 `Bearer ` 前缀。"""
    s = (raw_key or "").strip().strip("\"'“”‘’`")
    if s.lower().startswith("bearer "):
        s = s[7:].strip()
    return re.sub(r"\s+", "", s)


def _should_bypass_proxy(url: str, force_bypass: bool = False) -> bool:
    if force_bypass:
        return True
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _DOMESTIC_OR_LOCAL_HOSTS)


class _SafeAIBaseRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every HTTP 30x redirect target against SSRF rules and strip Authorization on cross-origin hops."""

    def __init__(self, provider: str = "") -> None:
        super().__init__()
        self.provider = provider

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_ai_base_url(resolved, self.provider)
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is not None:
            orig_p = urllib.parse.urlparse(req.full_url)
            new_p = urllib.parse.urlparse(resolved)
            orig_scheme = (orig_p.scheme or "").lower()
            new_scheme = (new_p.scheme or "").lower()
            orig_port = orig_p.port or (443 if orig_scheme == "https" else 80)
            new_port = new_p.port or (443 if new_scheme == "https" else 80)
            orig_origin = (orig_scheme, (orig_p.hostname or "").lower().rstrip("."), orig_port)
            new_origin = (new_scheme, (new_p.hostname or "").lower().rstrip("."), new_port)
            if orig_origin != new_origin:
                new_req.remove_header("Authorization")
                for hk in list(new_req.unredirected_hdrs.keys()):
                    if hk.lower() == "authorization":
                        new_req.unredirected_hdrs.pop(hk, None)
        return new_req


def _build_url_opener(url: str, bypass_domestic: bool = True, provider: str = "") -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_SafeAIBaseRedirectHandler(provider)]
    if bypass_domestic and _should_bypass_proxy(url):
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _translate_ai_error_plain_cn(exc_or_msg: Any, provider: str = "") -> str:
    raw = str(exc_or_msg or "")
    low = raw.lower()
    if "401" in low or "unauthorized" in low or "invalid api key" in low or "authentication" in low:
        return f"密钥验证未通过（HTTP 401）：请检查粘贴的 API Key 是否完整（通常以 sk- 等开头，注意不要漏掉首尾字符）。原始提示：{raw[:140]}"
    if "402" in low or "insufficient" in low or "balance" in low or "quota" in low or "余额" in raw:
        return f"当前账号免费额度或余额不足（HTTP 402/Quota）：可切换至【智谱 GLM (glm-4-flash 永久免费)】或充值/更换平台密钥。原始提示：{raw[:140]}"
    if "404" in low or "model_not_found" in low or "not exist" in low:
        return f"模型名称或接口地址不存在（HTTP 404）：请在模型下拉框中切换该平台支持的标准模型名。原始提示：{raw[:140]}"
    if "429" in low or "rate limit" in low or "too many" in low:
        return f"请求过于频繁触发限流（HTTP 429）：请稍等几秒后再试。原始提示：{raw[:140]}"
    if "timed out" in low or "timeout" in low or "urlopen error" in low or "connection refused" in low:
        if provider in ("ollama_local", "lmstudio_local"):
            return "未检测到本地大模型服务端口：请确认已启动 Ollama (11434) 或 LM Studio Local Server (1234)。"
        return f"网络连接超时：如果你开启了游戏加速器或全局代理，建议保持「国内模型自动绕过系统代理直连」开启。原始提示：{raw[:140]}"
    return raw[:320]


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _discover_host_dsh_binary() -> tuple[str | None, str]:
    """Discover an already-installed DeepSeek Harness (`dsh`) runtime on the host machine.

    Searches in order:
      1. `DSH_BIN` environment variable;
      2. Current Python environment's `deepseek_harness_runtime` (dev venv);
      3. `dsh` / `dsh.exe` / `dsh.cmd` on system `PATH` or standard npm / uv / user bin directories;
      4. Host Python installations (`%LOCALAPPDATA%\\Programs\\Python`, `%APPDATA%\\Python`, `uv\\tools`, Conda, `py.exe -0p`)
         that have `deepseek_harness_runtime` installed.
    Returns `(executable_path, version_or_source_tag)` or `(None, "")`.
    """
    # 1. Explicit env override
    env_bin = (os.environ.get("DSH_BIN") or "").strip().strip("\"'")
    if env_bin and Path(env_bin).is_file():
        return str(Path(env_bin).resolve()), "env:DSH_BIN"

    # 2. Current Python environment (when developer installed `deepseek-harness-runtime-bin` in venv)
    try:
        from deepseek_harness_runtime import resolve_bundled_launch_args

        args = resolve_bundled_launch_args()
        if args and Path(args[0]).is_file():
            return str(Path(args[0]).resolve()), "0.2.3"
    except Exception:
        pass

    # 3. System PATH & common standalone CLI locations (`dsh.exe`, npm `dsh.cmd`, `~/.dsh/bin`, `~/.local/bin`)
    for cmd_name in ("dsh.exe", "dsh", "dsh.cmd"):
        found = shutil.which(cmd_name)
        if found and Path(found).is_file():
            return str(Path(found).resolve()), "system-path"

    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    localapp = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))

    direct_candidates = [
        home / ".dsh" / "bin" / "dsh.exe",
        home / ".local" / "bin" / "dsh.exe",
        home / "scoop" / "shims" / "dsh.exe",
        home / "scoop" / "shims" / "dsh.cmd",
        appdata / "npm" / "dsh.cmd",
        localapp / "Programs" / "dsh" / "dsh.exe",
        localapp / "Programs" / "deepseek-harness" / "dsh.exe",
        localapp / "deepseek-harness" / "dsh.exe",
        Path(r"C:\Program Files\DeepSeek Harness\dsh.exe"),
        Path(r"C:\Program Files\dsh\dsh.exe"),
        _STUDIO_ROOT / ".venv" / "Scripts" / "dsh.exe",
        _STUDIO_ROOT.parent / ".venv" / "Scripts" / "dsh.exe",
        _STUDIO_ROOT.parent / "qq-trpg-mcp" / ".venv" / "Scripts" / "dsh.exe",
    ]
    for dc in direct_candidates:
        if dc.is_file():
            return str(dc.resolve()), "host-cli"

    # 4. Scan host Python / uv / pipx / Conda installations for `deepseek_harness_runtime` binary wheel
    rt_rel = Path("Lib") / "site-packages" / "deepseek_harness_runtime" / "runtime" / "deepseek-harness-sdk-runtime-win-x64.exe"
    search_roots = [
        localapp / "Programs" / "Python",
        localapp / "uv" / "tools",
        localapp / "pipx" / "venvs",
        home / "pipx" / "venvs",
        home / "miniconda3",
        home / "anaconda3",
        Path(r"C:\Python311"),
        Path(r"C:\Python312"),
        Path(r"C:\Python313"),
        Path(r"C:\Python314"),
    ]
    for root in search_roots:
        if not root.is_dir():
            continue
        direct_rt = root / rt_rel
        if direct_rt.is_file():
            return str(direct_rt.resolve()), "host-python"
        try:
            for sub in root.iterdir():
                if sub.is_dir():
                    cand_rt = sub / rt_rel
                    if cand_rt.is_file():
                        return str(cand_rt.resolve()), "host-python"
        except OSError:
            pass

    # User-scheme pip (`%APPDATA%\Python\Python3*\site-packages\...`)
    user_py_root = appdata / "Python"
    if user_py_root.is_dir():
        try:
            for sub in user_py_root.iterdir():
                cand_rt = sub / "site-packages" / "deepseek_harness_runtime" / "runtime" / "deepseek-harness-sdk-runtime-win-x64.exe"
                if cand_rt.is_file():
                    return str(cand_rt.resolve()), "host-user-python"
        except OSError:
            pass

    # Query Windows Python Launcher `py.exe -0p` or `where.exe python` for custom-drive Python/venv installs
    if os.name == "nt":
        for probe_cmd in (["py.exe", "-0p"], ["where.exe", "python"]):
            try:
                res = subprocess.run(
                    probe_cmd,
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    creationflags=0x08000000,
                )
                for ln in (res.stdout or "").splitlines():
                    m_path = re.search(r"([A-Za-z]:\\[^\r\n]+?python(?:w)?\.exe)", ln, re.IGNORECASE)
                    if m_path:
                        py_dir = Path(m_path.group(1)).resolve().parent
                        for base_cand in (py_dir, py_dir.parent):
                            cand_rt = base_cand / rt_rel
                            if cand_rt.is_file():
                                return str(cand_rt.resolve()), "host-python"
                            cand_scr = base_cand / "Scripts" / "dsh.exe"
                            if cand_scr.is_file():
                                return str(cand_scr.resolve()), "host-scripts"
            except Exception:
                pass

    return None, ""


_DSH_PROBE_CACHE_LOCK = threading.Lock()
_DSH_PROBE_CACHE_TS: float = 0.0
_DSH_PROBE_CACHE_VAL: tuple[bool, str] = (False, "")
_DSH_PROBE_CACHE_TTL: float = 45.0


def _probe_dsh_runtime(force: bool = False) -> tuple[bool, str]:
    """Check whether `deepseek_harness` SDK client and an installed host `dsh` runtime binary are available."""
    global _DSH_PROBE_CACHE_TS, _DSH_PROBE_CACHE_VAL
    now = time.monotonic()
    if not force:
        with _DSH_PROBE_CACHE_LOCK:
            if _DSH_PROBE_CACHE_TS > 0.0 and (now - _DSH_PROBE_CACHE_TS) < _DSH_PROBE_CACHE_TTL:
                return _DSH_PROBE_CACHE_VAL
    try:
        import deepseek_harness  # noqa: F401
    except Exception:
        res: tuple[bool, str] = (False, "")
    else:
        dsh_bin, ver = _discover_host_dsh_binary()
        res = (True, ver or "installed") if dsh_bin else (False, "")
    with _DSH_PROBE_CACHE_LOCK:
        _DSH_PROBE_CACHE_VAL = res
        _DSH_PROBE_CACHE_TS = time.monotonic()
    return res


class EmbeddedAntigravityBridge:
    """Manages Dual-Engine AI Assistant:
    1. Antigravity Desktop Zero-Key RPC (`ConversationService`)
    2. DeepSeek Harness Official Native Runtime (`deepseek_harness.DeepSeekHarness`)
    3. Standalone Gemini / OpenAI-compatible SDK (`google.antigravity.Agent`)
    """

    def __init__(
        self,
        workspace_dir: Path,
        config_dir: Path,
        qq_search_callback: Callable[[str, str, int], str] | None = None,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.config_dir = config_dir
        self.config_file = config_dir / "ai_settings.json"
        self.ls_cache_file = config_dir / "ls_session_dpapi.json"
        self.dsh_isolated_home = config_dir / "dsh_home"
        self.qq_search_callback = qq_search_callback

        self._dsh_harness: Any = None
        self._dsh_session_id: str = ""
        self._active_cancel_events: set[asyncio.Event] = set()
        self._active_conv_ids: set[str] = set()
        self._active_http_closers: set[Any] = set()
        # Bug #141: Short-TTL cache for local Antigravity liveness probe to avoid repeated UI stalls
        self._ls_ping_cache_ts: float = 0.0
        self._ls_ping_cache_ok: bool = False
        self._ls_ping_cache_ttl: float = 8.0
        self._local_env_cache_lock = threading.Lock()
        self._local_env_cache_ts: float = 0.0
        self._local_env_cache_val: dict[str, Any] | None = None
        self._local_env_cache_ttl: float = 20.0

        self._lock = asyncio.Lock()
        self.history: list[dict[str, Any]] = []
        self._capture_env_ls_session()

    def request_cancel_active(self) -> int:
        """Immediately signal all active generations to stop and sever underlying engine connections."""
        count = 0
        for ev in list(self._active_cancel_events):
            if not ev.is_set():
                ev.set()
                count += 1
        for closer in list(self._active_http_closers):
            try:
                closer()
            except Exception:
                pass
        if self._dsh_harness is not None and count > 0:
            try:
                self.close_sync()
            except Exception:
                pass
        return count

    # ---------------- Documented Local Antigravity `ConversationService` Discovery ----------------
    def _capture_env_ls_session(self) -> None:
        addr = (os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
        csrf = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
        proj = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if addr and csrf:
            payload = json.dumps({"addr": addr, "csrf": csrf, "proj": proj}).encode("utf-8")
            enc_b64 = base64.b64encode(dpapi_protect(payload)).decode("ascii")
            self.config_dir.mkdir(parents=True, exist_ok=True)
            tmp_ls = self.ls_cache_file.with_name(f".{self.ls_cache_file.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                tmp_ls.write_text(json.dumps({"dpapi": enc_b64}), encoding="utf-8")
                for _att in range(5):
                    try:
                        os.replace(tmp_ls, self.ls_cache_file)
                        break
                    except (PermissionError, OSError):
                        if _att == 4:
                            raise
                        time.sleep(0.015 * (_att + 1))
            except Exception:
                tmp_ls.unlink(missing_ok=True)
                raise

    def _get_ls_credentials(self) -> tuple[str, str, str]:
        addr = (os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
        csrf = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
        proj = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if addr and csrf:
            return addr, csrf, proj
        if self.ls_cache_file.is_file():
            try:
                enc_b64 = json.loads(self.ls_cache_file.read_text(encoding="utf-8")).get("dpapi", "")
                if enc_b64:
                    data = json.loads(dpapi_unprotect(base64.b64decode(enc_b64)).decode("utf-8"))
                    return str(data.get("addr") or ""), str(data.get("csrf") or ""), str(data.get("proj") or "")
            except Exception:
                pass
        return "", "", ""

    @staticmethod
    def _normalize_loopback_addr(addr: str) -> str:
        """Bug #141: Normalize `localhost[:port]` -> `127.0.0.1[:port]` to prevent Windows IPv6+IPv4 double timeout."""
        s = (addr or "").strip()
        if not s:
            return ""
        low = s.lower()
        if low == "localhost":
            return "127.0.0.1"
        if low.startswith("localhost:"):
            return "127.0.0.1:" + s.split(":", 1)[1]
        return s

    def invalidate_ls_ping_cache(self) -> None:
        self._ls_ping_cache_ts = 0.0

    def _ping_local_antigravity(self, force: bool = False) -> bool:
        now = time.monotonic()
        if not force and self._ls_ping_cache_ts > 0.0 and (now - self._ls_ping_cache_ts) < self._ls_ping_cache_ttl:
            return self._ls_ping_cache_ok
        addr, csrf, _ = self._get_ls_credentials()
        if not (addr and csrf):
            self._ls_ping_cache_ok = False
            self._ls_ping_cache_ts = now
            return False
        norm_addr = self._normalize_loopback_addr(addr)
        ok = False
        try:
            req = urllib.request.Request(
                f"http://{norm_addr}/product.v1.ConversationService/ListConversations",
                data=b'{"pageSize":1}',
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": csrf,
                },
                method="POST",
            )
            with _no_proxy_opener().open(req, timeout=0.3) as resp:
                ok = resp.status == 200
        except Exception:
            ok = False
        self._ls_ping_cache_ok = ok
        self._ls_ping_cache_ts = time.monotonic()
        return ok

    def _ls_post(self, method: str, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        addr, csrf, _ = self._get_ls_credentials()
        if not (addr and csrf):
            raise RuntimeError("未检测到本地反重力客户端连接会话")
        norm_addr = self._normalize_loopback_addr(addr)
        req = urllib.request.Request(
            f"http://{norm_addr}/product.v1.ConversationService/{method}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        with _no_proxy_opener().open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # ---------------- DeepSeek Harness Local Detection ----------------
    def _has_user_dsh_login(self) -> bool:
        user_dsh = Path.home() / ".dsh"
        if not user_dsh.is_dir():
            return False
        for sub in ("credentials", "storages"):
            sdir = user_dsh / sub
            if sdir.is_dir() and any(fp.is_file() and fp.stat().st_size > 2 for fp in sdir.rglob("*")):
                return True
        settings_f = user_dsh / "settings.yaml"
        if settings_f.is_file() and settings_f.stat().st_size > 10:
            return True
        return False

    def _ping_dsh_web_3080(self) -> bool:
        try:
            req = urllib.request.Request("http://127.0.0.1:3080", method="GET")
            with _no_proxy_opener().open(req, timeout=0.6) as resp:
                return resp.status < 500
        except Exception:
            return False

    # ---------------- Settings & Per-Engine DPAPI Key Management ----------------
    def load_settings(self) -> dict[str, Any]:
        default_cfg: dict[str, Any] = {
            "provider": "antigravity_desktop",
            "model": "flash",
            "base_url": "",
            "bypass_domestic_proxy": True,
            "dsh_provider": "deepseek-official",
            "dsh_model": "deepseek-v4-flash",
            "dsh_reasoning_effort": "",
            "dsh_base_url": "",
            "encrypted_api_key_b64": "",
            "encrypted_deepseek_key_b64": "",
            "encrypted_keys_by_provider": {},
            "endpoints_by_provider": {},
        }
        with _AI_SETTINGS_IO_LOCK:
            if self.config_file.is_file():
                try:
                    loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        default_cfg.update(loaded)
                except Exception:
                    pass

        if (
            default_cfg.get("provider") == "gemini"
            and not self._resolve_api_key(default_cfg, "gemini")
            and not str(default_cfg.get("base_url") or "").strip()
            and self._ping_local_antigravity()
        ):
            default_cfg["provider"] = "antigravity_desktop"
            if default_cfg.get("model") not in ("flash", "pro", "flash_lite"):
                default_cfg["model"] = "flash"
        return default_cfg

    def _resolve_api_key(self, cfg: dict[str, Any], target_provider: str | None = None) -> str:
        prov = target_provider or str(cfg.get("provider") or "antigravity_desktop")
        per_prov = cfg.get("encrypted_keys_by_provider") if isinstance(cfg.get("encrypted_keys_by_provider"), dict) else {}
        if prov in per_prov and per_prov[prov]:
            try:
                return _sanitize_pasted_key(dpapi_unprotect(base64.b64decode(per_prov[prov])).decode("utf-8"))
            except Exception:
                pass
        if prov in ("deepseek_harness", "deepseek_api"):
            legacy_ds = ""
            if not per_prov and str(cfg.get("provider") or "") in ("deepseek_harness", "deepseek_api"):
                legacy_ds = str(cfg.get("encrypted_api_key_b64") or "")
            enc_ds = str(
                cfg.get("encrypted_deepseek_key_b64")
                or per_prov.get("deepseek_api")
                or per_prov.get("deepseek_harness")
                or legacy_ds
                or ""
            ).strip()
            if enc_ds:
                try:
                    return _sanitize_pasted_key(dpapi_unprotect(base64.b64decode(enc_ds)).decode("utf-8"))
                except Exception:
                    pass
            return _sanitize_pasted_key(os.environ.get("DEEPSEEK_API_KEY") or "")

        # Only fall back to legacy single-provider `encrypted_api_key_b64` when `encrypted_keys_by_provider` is empty and matches active provider
        if not per_prov and prov == str(cfg.get("provider") or ""):
            enc_b64 = str(cfg.get("encrypted_api_key_b64") or "").strip()
            if enc_b64:
                try:
                    return _sanitize_pasted_key(dpapi_unprotect(base64.b64decode(enc_b64)).decode("utf-8"))
                except Exception:
                    pass
        if prov == "gemini":
            return _sanitize_pasted_key(os.environ.get("GEMINI_API_KEY") or "")
        if prov == "openai_compat":
            return _sanitize_pasted_key(os.environ.get("OPENAI_API_KEY") or "")
        return ""

    def _effective_base_url(self, cfg: dict[str, Any], provider: str) -> str:
        ep_map = cfg.get("endpoints_by_provider") if isinstance(cfg.get("endpoints_by_provider"), dict) else {}
        ep_saved = str((ep_map.get(provider) or {}).get("base_url") or "").strip() if isinstance(ep_map.get(provider), dict) else ""
        if provider == "deepseek_harness":
            return str(cfg.get("dsh_base_url") or ep_saved or "").strip()
        saved = ep_saved or str(cfg.get("base_url") or "").strip()
        preset_url = str((AI_PROVIDER_PRESETS.get(provider) or {}).get("base_url") or "").strip()
        if provider in ("openai_compat", "gemini"):
            return saved or preset_url
        return preset_url or saved

    @staticmethod
    def _probe_ollama_models(timeout: float = 0.25) -> list[str]:
        try:
            req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
            with _no_proxy_opener().open(req, timeout=timeout) as resp:
                j = json.loads(resp.read().decode("utf-8"))
                return [str(m.get("name")) for m in (j.get("models") or []) if m.get("name")]
        except Exception:
            return []

    @staticmethod
    def _probe_lmstudio_models(timeout: float = 0.25) -> list[str]:
        try:
            req = urllib.request.Request("http://127.0.0.1:1234/v1/models", method="GET")
            with _no_proxy_opener().open(req, timeout=timeout) as resp:
                j = json.loads(resp.read().decode("utf-8"))
                return [str(m.get("id")) for m in (j.get("data") or []) if m.get("id")]
        except Exception:
            return []

    def detect_local_environments(self, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force:
            with self._local_env_cache_lock:
                if self._local_env_cache_val is not None and (now - self._local_env_cache_ts) < self._local_env_cache_ttl:
                    return copy.deepcopy(self._local_env_cache_val)

        with ThreadPoolExecutor(max_workers=4) as pool:
            fut_ls = pool.submit(self._ping_local_antigravity, force)
            fut_dsh = pool.submit(_probe_dsh_runtime, force)
            fut_ollama = pool.submit(self._probe_ollama_models, 0.25)
            fut_lm = pool.submit(self._probe_lmstudio_models, 0.25)
            dsh_login = self._has_user_dsh_login()
            ls_alive = fut_ls.result()
            dsh_installed, dsh_ver = fut_dsh.result()
            ollama_models = fut_ollama.result()
            lmstudio_models = fut_lm.result()

        result = {
            "antigravity_alive": ls_alive,
            "antigravity_desktop": {"available": ls_alive},
            "dsh_installed": dsh_installed,
            "dsh_version": dsh_ver,
            "dsh_user_login": dsh_login,
            "deepseek_harness": {"installed": dsh_installed, "version": dsh_ver, "user_logged_in": dsh_login},
            "ollama_alive": len(ollama_models) > 0,
            "ollama_models": ollama_models,
            "ollama_local": {"available": len(ollama_models) > 0, "models": ollama_models},
            "lmstudio_alive": len(lmstudio_models) > 0,
            "lmstudio_models": lmstudio_models,
            "lmstudio_local": {"available": len(lmstudio_models) > 0, "models": lmstudio_models},
        }
        with self._local_env_cache_lock:
            self._local_env_cache_val = result
            self._local_env_cache_ts = time.monotonic()
        return copy.deepcopy(result)

    def get_public_status(self) -> dict[str, Any]:
        cfg = self.load_settings()
        provider = str(cfg.get("provider") or "antigravity_desktop")
        preset = AI_PROVIDER_PRESETS.get(provider) or AI_PROVIDER_PRESETS["openai_compat"]
        ls_alive = self._ping_local_antigravity()
        dsh_installed, dsh_ver = _probe_dsh_runtime()
        dsh_user_login = self._has_user_dsh_login()

        key = self._resolve_api_key(cfg, provider)
        masked = ""
        if key:
            masked = f"{key[:4]}...{key[-4:]}" if len(key) > 8 else "已配置密钥"

        eff_url = self._effective_base_url(cfg, provider)
        if provider == "antigravity_desktop":
            ready = ls_alive
            active_model = cfg.get("model") or "flash"
            engine_title = "反重力助手"
            badge_hint = "免Key直连本地反重力" if ls_alive else "未检测到反重力，点此一键切换其他免费/国内AI"
        elif provider == "deepseek_harness":
            ready = dsh_installed and (bool(key) or dsh_user_login or bool(eff_url))
            active_model = cfg.get("dsh_model") or cfg.get("model") or "deepseek-v4-flash"
            engine_title = "DeepSeek Harness"
            badge_hint = masked or ("复用本地 ~/.dsh 登录态" if dsh_user_login else "需配置 DeepSeek API Key")
        elif provider in ("ollama_local", "lmstudio_local"):
            ready = True
            active_model = cfg.get("model") or preset["default_model"]
            engine_title = preset["label"]
            badge_hint = "本地离线免Key"
        else:
            ready = bool(key) or (not preset.get("needs_key", True))
            active_model = cfg.get("model") or preset["default_model"]
            engine_title = preset["label"]
            badge_hint = masked or "点此粘贴密钥"

        enriched_presets: dict[str, dict[str, Any]] = {}
        saved_key_providers: list[str] = []
        masked_keys_by_provider: dict[str, str] = {}
        for pid, pinfo in AI_PROVIDER_PRESETS.items():
            pkey = self._resolve_api_key(cfg, pid)
            if pkey:
                saved_key_providers.append(pid)
                masked_keys_by_provider[pid] = f"{pkey[:4]}...{pkey[-4:]}" if len(pkey) > 8 else "已配置密钥"
            enriched_presets[pid] = {
                **pinfo,
                "badge": pinfo.get("badge") or pinfo.get("tag") or "",
                "free_tip": pinfo.get("free_tip") or pinfo.get("guide") or "",
                "apply_url": pinfo.get("apply_url") or pinfo.get("key_url") or "",
            }

        raw_ep_map = cfg.get("endpoints_by_provider") if isinstance(cfg.get("endpoints_by_provider"), dict) else {}
        public_ep_map: dict[str, dict[str, str]] = {}
        for pid, ep in raw_ep_map.items():
            if isinstance(ep, dict):
                public_ep_map[str(pid)] = {
                    "base_url": str(ep.get("base_url") or "").strip(),
                    "model": str(ep.get("model") or "").strip(),
                }
        public_ep_map[provider] = {"base_url": eff_url, "model": active_model}

        return {
            "provider": provider,
            "provider_label": engine_title,
            "engine_title": engine_title,
            "model": active_model,
            "base_url": eff_url,
            "bypass_domestic_proxy": bool(cfg.get("bypass_domestic_proxy", True)),
            "dsh_provider": cfg.get("dsh_provider", "deepseek-official"),
            "dsh_reasoning_effort": cfg.get("dsh_reasoning_effort", "medium"),
            "dsh_installed": dsh_installed,
            "dsh_version": dsh_ver,
            "dsh_user_login": dsh_user_login,
            "ls_alive": ls_alive,
            "has_api_key": ready,
            "masked_key": badge_hint,
            "masked_keys_by_provider": masked_keys_by_provider,
            "endpoints_by_provider": public_ep_map,
            "providers_with_saved_keys": saved_key_providers,
            "presets": enriched_presets,
            "provider_presets": enriched_presets,
            "history_len": len(self.history),
        }

    async def update_settings(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        dsh_provider: str | None = None,
        dsh_reasoning_effort: str | None = None,
        bypass_domestic_proxy: bool | None = None,
    ) -> dict[str, Any]:
        cfg = self.load_settings()
        prev_prov = cfg.get("provider", "antigravity_desktop")
        ep_map = cfg.get("endpoints_by_provider") if isinstance(cfg.get("endpoints_by_provider"), dict) else {}

        if provider is not None:
            cfg["provider"] = provider.strip() or "antigravity_desktop"
        prov = cfg["provider"]
        preset = AI_PROVIDER_PRESETS.get(prov) or {}

        # Preserve previous provider's custom base_url & model before switching so users never lose custom relay configs
        if prov != prev_prov:
            prev_base = str(cfg.get("dsh_base_url") if prev_prov == "deepseek_harness" else cfg.get("base_url") or "").strip()
            prev_model = str(cfg.get("dsh_model") if prev_prov == "deepseek_harness" else cfg.get("model") or "").strip()
            if prev_base or prev_model:
                ep_map[prev_prov] = {"base_url": prev_base, "model": prev_model}

        saved_ep = ep_map.get(prov) if isinstance(ep_map.get(prov), dict) else {}

        if bypass_domestic_proxy is not None:
            cfg["bypass_domestic_proxy"] = bool(bypass_domestic_proxy)
        if dsh_provider is not None and dsh_provider.strip():
            cfg["dsh_provider"] = dsh_provider.strip()
        if dsh_reasoning_effort is not None:
            cfg["dsh_reasoning_effort"] = dsh_reasoning_effort.strip()

        if model is not None and model.strip():
            m_clean = model.strip()
            if prov == "deepseek_harness":
                cfg["dsh_model"] = m_clean
            else:
                cfg["model"] = m_clean
        elif prov != prev_prov:
            restored_model = str(saved_ep.get("model") or preset.get("default_model") or "").strip()
            if restored_model:
                if prov == "deepseek_harness":
                    cfg["dsh_model"] = restored_model
                else:
                    cfg["model"] = restored_model

        if base_url is not None:
            b_clean = _validate_ai_base_url(base_url, prov) if base_url.strip() else ""
            if prov == "deepseek_harness":
                cfg["dsh_base_url"] = b_clean
            elif prov in ("openai_compat", "gemini", "ollama_local", "lmstudio_local"):
                cfg["base_url"] = b_clean
            else:
                cfg["base_url"] = b_clean or str(preset.get("base_url") or "")
        elif prov != prev_prov:
            restored_base = str(saved_ep.get("base_url") or preset.get("base_url") or "").strip().rstrip("/")
            if prov == "deepseek_harness":
                cfg["dsh_base_url"] = restored_base
            else:
                cfg["base_url"] = restored_base

        cur_base = str(cfg.get("dsh_base_url") if prov == "deepseek_harness" else cfg.get("base_url") or "").strip()
        cur_model = str(cfg.get("dsh_model") if prov == "deepseek_harness" else cfg.get("model") or "").strip()
        ep_map[prov] = {"base_url": cur_base, "model": cur_model}
        cfg["endpoints_by_provider"] = ep_map

        if api_key is not None:
            raw_trim = api_key.strip()
            per_prov = cfg.get("encrypted_keys_by_provider") if isinstance(cfg.get("encrypted_keys_by_provider"), dict) else {}
            existing_plain = self._resolve_api_key(cfg, prov)
            existing_masked = (
                f"{existing_plain[:4]}...{existing_plain[-4:]}"
                if len(existing_plain) > 8
                else ("已配置密钥" if existing_plain else "")
            )
            is_mask_echo = bool(
                raw_trim
                and (
                    raw_trim == "已配置密钥"
                    or (existing_masked and raw_trim == existing_masked)
                    or _MASKED_KEY_RE.match(raw_trim)
                )
            )
            if raw_trim == "__CLEAR__":
                per_prov.pop(prov, None)
                if prov in ("deepseek_harness", "deepseek_api"):
                    cfg["encrypted_deepseek_key_b64"] = ""
                    per_prov.pop("deepseek_api", None)
                    per_prov.pop("deepseek_harness", None)
                cfg["encrypted_api_key_b64"] = ""
            elif raw_trim and not is_mask_echo:
                clean_key = _sanitize_pasted_key(raw_trim)
                enc_s = base64.b64encode(dpapi_protect(clean_key.encode("utf-8"))).decode("ascii")
                per_prov[prov] = enc_s
                if prov in ("deepseek_harness", "deepseek_api"):
                    cfg["encrypted_deepseek_key_b64"] = enc_s
                # Never overwrite legacy global encrypted_api_key_b64 across providers
                cfg["encrypted_api_key_b64"] = ""
            cfg["encrypted_keys_by_provider"] = per_prov

        with _AI_SETTINGS_IO_LOCK:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            tmp_f = self.config_file.with_name(f".{self.config_file.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp_f.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_f, self.config_file)
        await self._close_all_runtimes_unlocked()
        self.invalidate_ls_ping_cache()
        return self.get_public_status()

    def test_connection_sync(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        """1-second live connectivity check with beginner-friendly plain-Chinese diagnostics."""
        cfg = self.load_settings()
        ov = override or {}
        prov = str(ov.get("provider") or cfg.get("provider") or "antigravity_desktop").strip()
        preset = AI_PROVIDER_PRESETS.get(prov) or AI_PROVIDER_PRESETS["openai_compat"]
        t0 = time.perf_counter()

        if prov == "antigravity_desktop":
            ok = self._ping_local_antigravity(force=True)
            ms = round((time.perf_counter() - t0) * 1000)
            if ok:
                return {"ok": True, "latency_ms": ms, "message": f"✓ 本地反重力客户端直连正常（延迟 {ms}ms，免 API Key）！"}
            return {
                "ok": False,
                "message": "未检测到本机运行中的反重力客户端会话。如果你是未安装反重力的朋友，请在上方直接点选【智谱 GLM (免费)】、【硅基流动】、【DeepSeek】或使用右下角【打包资料去网页版 AI 粘贴】！",
            }

        raw_ov_key = _sanitize_pasted_key(str(ov.get("api_key") or ""))
        if raw_ov_key == "已配置密钥" or _MASKED_KEY_RE.match(raw_ov_key):
            raw_ov_key = ""
        api_key = raw_ov_key or self._resolve_api_key(cfg, prov)
        model = str(ov.get("model") or (cfg.get("dsh_model") if prov == "deepseek_harness" else cfg.get("model")) or preset["default_model"]).strip()
        base_url = str(ov.get("base_url") or "").strip().rstrip("/") or self._effective_base_url(cfg, prov)
        if base_url:
            try:
                base_url = _validate_ai_base_url(base_url, prov)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
        bypass = bool(ov.get("bypass_domestic_proxy", cfg.get("bypass_domestic_proxy", True)))

        if prov == "deepseek_harness":
            dsh_ok, dsh_ver = _probe_dsh_runtime()
            if not dsh_ok:
                return {"ok": False, "message": "未检测到内置 DeepSeek Harness 运行时，请切换为【DeepSeek 官方开放平台】直连模式。"}
            if not api_key and self._has_user_dsh_login():
                return {"ok": True, "latency_ms": 12, "message": f"✓ DeepSeek Harness (v{dsh_ver}) 已就绪，正在复用本机 ~/.dsh 登录凭证！"}
            if not api_key:
                return {"ok": False, "message": "请先粘贴 sk- 开头的 DeepSeek API Key 后再测试连接。"}
            base_url = base_url or "https://api.deepseek.com/v1"
            model = "deepseek-chat"

        if prov == "gemini":
            if not api_key:
                return {"ok": False, "message": "请先填入 Google Gemini API Key。"}
            g_base = (base_url or "https://generativelanguage.googleapis.com").rstrip("/")
            url = f"{g_base}/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
            payload = {"contents": [{"parts": [{"text": "回复OK"}]}], "generationConfig": {"maxOutputTokens": 8}}
            try:
                req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                with _build_url_opener(url, bypass, provider=prov).open(req, timeout=8.0) as resp:
                    _ = resp.read(2 * 1024 * 1024)
                ms = round((time.perf_counter() - t0) * 1000)
                return {"ok": True, "latency_ms": ms, "message": f"✓ Gemini ({model}) 连接成功！响应耗时 {ms}ms。"}
            except urllib.error.HTTPError as he:
                err_b = he.read().decode("utf-8", errors="replace")
                return {"ok": False, "message": _translate_ai_error_plain_cn(f"HTTP {he.code}: {err_b}", prov)}
            except Exception as exc:
                return {"ok": False, "message": _translate_ai_error_plain_cn(exc, prov)}

        # Standard OpenAI-compatible `/chat/completions` ping (DeepSeek / Zhipu / SiliconFlow / Kimi / Qwen / Doubao / Ollama / LM Studio / OneAPI)
        if not base_url:
            return {"ok": False, "message": "请填写接口 Base URL（例如 https://api.deepseek.com/v1）。"}
        if preset.get("needs_key", True) and not api_key:
            return {"ok": False, "message": f"请先粘贴【{preset['label']}】的 API Key（可点右侧链接去官网免费领取）。"}

        chat_url = base_url.rstrip("/")
        if not chat_url.endswith("/chat/completions"):
            chat_url += "/chat/completions"
        headers = {"Content-Type": "application/json", "User-Agent": "TrpgIsAllYouNeed/0.8"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "请仅回复OK两个字母"}],
            "max_tokens": 12,
            "stream": False,
        }
        try:
            req = urllib.request.Request(chat_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with _build_url_opener(chat_url, bypass, provider=prov).open(req, timeout=9.0) as resp:
                raw_j = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
            if not isinstance(raw_j, dict):
                return {"ok": False, "message": "接口返回数据格式异常（非 JSON 对象）"}
            ms = round((time.perf_counter() - t0) * 1000)
            reply_preview = ""
            choices = raw_j.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                msg_obj = choices[0].get("message")
                if isinstance(msg_obj, dict):
                    reply_preview = str(msg_obj.get("content") or "").strip()[:24]
            return {"ok": True, "latency_ms": ms, "message": f"✓ 连接成功！（{preset['label']} · {model}，耗时 {ms}ms{f'，返回: {reply_preview}' if reply_preview else ''}）"}
        except urllib.error.HTTPError as he:
            err_b = he.read().decode("utf-8", errors="replace")
            return {"ok": False, "message": _translate_ai_error_plain_cn(f"HTTP {he.code}: {err_b}", prov)}
        except Exception as exc:
            return {"ok": False, "message": _translate_ai_error_plain_cn(exc, prov)}

    async def _stream_via_direct_http_api(
        self,
        full_prompt: str,
        cfg: dict[str, Any],
        valid_imgs: list[Path],
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Zero-SDK pure HTTP SSE streaming client for all domestic/OpenAI-compatible providers, Ollama/LM Studio, and Gemini REST."""
        prov = str(cfg.get("provider") or "deepseek_api")
        preset = AI_PROVIDER_PRESETS.get(prov) or AI_PROVIDER_PRESETS["openai_compat"]
        api_key = self._resolve_api_key(cfg, prov)
        model = str(cfg.get("model") or preset["default_model"]).strip()
        base_url = self._effective_base_url(cfg, prov)
        if base_url:
            try:
                base_url = _validate_ai_base_url(base_url, prov)
            except ValueError as exc:
                yield {"type": "error", "message": str(exc)}
                return
        bypass = bool(cfg.get("bypass_domestic_proxy", True))

        sys_inst = SYSTEM_PROMPT_TEMPLATE.format(
            engine_label=f"{preset['label']} ({model})",
            workspace_dir=self.workspace_dir.as_posix(),
        )

        if preset.get("needs_key", True) and not api_key:
            yield {
                "type": "error",
                "message": f"当前选择了【{preset['label']}】，尚未填入 API Key。请点击右上角【设置】粘贴密钥，或直接点击输入框旁【📋 打包去网页版 AI 粘贴】零成本使用！",
            }
            return

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        active_resp_holder: list[Any] = [None]

        def _close_active_resp() -> None:
            r_obj = active_resp_holder[0]
            if r_obj is not None:
                try:
                    r_obj.close()
                except Exception:
                    pass

        self._active_http_closers.add(_close_active_resp)
        prior_turns = [h for h in self.history[:-1] if not h.get("error")][-8:]

        async def _consume_worker_queue(fut_task: asyncio.Task[Any]) -> AsyncIterator[dict[str, Any]]:
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        _close_active_resp()
                        yield {"type": "stopped", "message": "已手动停止生成"}
                        break
                    get_t = asyncio.create_task(q.get())
                    if cancel_event is not None:
                        wait_c = asyncio.create_task(cancel_event.wait())
                        done_set, pending_set = await asyncio.wait({get_t, wait_c}, return_when=asyncio.FIRST_COMPLETED)
                        for p_t in pending_set:
                            p_t.cancel()
                        if wait_c in done_set and cancel_event.is_set():
                            _close_active_resp()
                            yield {"type": "stopped", "message": "已手动停止生成"}
                            break
                        ev = get_t.result()
                    else:
                        ev = await get_t
                    if ev is None:
                        break
                    yield ev
            finally:
                _close_active_resp()
                self._active_http_closers.discard(_close_active_resp)
                if cancel_event is None or not cancel_event.is_set():
                    try:
                        await fut_task
                    except Exception:
                        pass

        if prov == "gemini":
            def _gemini_worker() -> None:
                g_base = (base_url or "https://generativelanguage.googleapis.com").rstrip("/")
                url = f"{g_base}/v1beta/models/{urllib.parse.quote(model)}:streamGenerateContent?alt=sse&key={urllib.parse.quote(api_key)}"
                contents: list[dict[str, Any]] = []
                for h in prior_turns:
                    g_role = "user" if h["role"] == "user" else "model"
                    contents.append({"role": g_role, "parts": [{"text": str(h.get("text") or "")[:6000]}]})
                user_parts: list[dict[str, Any]] = [{"text": full_prompt}]
                for img_p in valid_imgs[:4]:
                    try:
                        prepared = _prepare_vision_image_payload(img_p)
                        if not prepared:
                            continue
                        mime, raw_img = prepared
                        b64_img = base64.b64encode(raw_img).decode("ascii")
                        user_parts.append({"inline_data": {"mime_type": mime, "data": b64_img}})
                    except Exception:
                        pass
                contents.append({"role": "user", "parts": user_parts})
                payload = {
                    "systemInstruction": {"parts": [{"text": sys_inst}]},
                    "contents": contents,
                }
                try:
                    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    with _build_url_opener(url, bypass, provider=prov).open(req, timeout=90.0) as resp:
                        active_resp_holder[0] = resp
                        for raw_line in resp:
                            if cancel_event is not None and cancel_event.is_set():
                                break
                            ln = raw_line.decode("utf-8", errors="replace").strip()
                            if not ln.startswith("data:"):
                                continue
                            data_s = ln[5:].strip()
                            if not data_s or data_s == "[DONE]":
                                continue
                            try:
                                chunk = json.loads(data_s)
                            except Exception:
                                continue
                            if not isinstance(chunk, dict):
                                continue
                            cands = chunk.get("candidates")
                            if not isinstance(cands, list):
                                continue
                            for cand in cands:
                                if not isinstance(cand, dict):
                                    continue
                                content = cand.get("content")
                                if not isinstance(content, dict):
                                    continue
                                parts = content.get("parts")
                                if not isinstance(parts, list):
                                    continue
                                for pt in parts:
                                    if not isinstance(pt, dict):
                                        continue
                                    tx = str(pt.get("text") or "")
                                    if tx:
                                        if pt.get("thought"):
                                            loop.call_soon_threadsafe(q.put_nowait, {"type": "thought", "text": tx})
                                        else:
                                            loop.call_soon_threadsafe(q.put_nowait, {"type": "token", "text": tx})
                except urllib.error.HTTPError as he:
                    if not (cancel_event and cancel_event.is_set()):
                        err_b = he.read().decode("utf-8", errors="replace")
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": _translate_ai_error_plain_cn(f"HTTP {he.code}: {err_b}", prov)})
                except Exception as exc:
                    if not (cancel_event and cancel_event.is_set()):
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": _translate_ai_error_plain_cn(exc, prov)})
                finally:
                    active_resp_holder[0] = None
                    loop.call_soon_threadsafe(q.put_nowait, None)

            fut = asyncio.create_task(asyncio.to_thread(_gemini_worker))
            async for ev in _consume_worker_queue(fut):
                yield ev
            return

        # Standard OpenAI-Compatible SSE Streaming (DeepSeek, Zhipu, SiliconFlow, Kimi, Qwen, Doubao, Ollama, LM Studio, OneAPI)
        def _oai_worker() -> None:
            if not base_url:
                loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": "请先在【设置】中填写接口 Base URL。"})
                loop.call_soon_threadsafe(q.put_nowait, None)
                return
            chat_url = base_url.rstrip("/")
            if not chat_url.endswith("/chat/completions"):
                chat_url += "/chat/completions"

            base_messages: list[dict[str, Any]] = [{"role": "system", "content": sys_inst}]
            for h in prior_turns:
                r_name = "user" if h["role"] == "user" else "assistant"
                base_messages.append({"role": r_name, "content": str(h.get("text") or "")[:6000]})

            user_content: Any = full_prompt
            attached_multimodal = False
            if valid_imgs:
                if _is_known_text_only_model(model):
                    loop.call_soon_threadsafe(
                        q.put_nowait,
                        {
                            "type": "token",
                            "text": "> 💡 当前所选模型为纯文本模型，本次仅挂载群聊文字记录；如需同时看图，可切换 Gemini / GLM-4V / Qwen-VL / GPT-4o 等视觉模型。\n\n",
                        },
                    )
                else:
                    parts: list[dict[str, Any]] = [{"type": "text", "text": full_prompt}]
                    for img_p in valid_imgs[:4]:
                        try:
                            prepared = _prepare_vision_image_payload(img_p)
                            if not prepared:
                                continue
                            mime, raw_img = prepared
                            b64_img = base64.b64encode(raw_img).decode("ascii")
                            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_img}"}})
                        except Exception:
                            pass
                    if len(parts) > 1:
                        user_content = parts
                        attached_multimodal = True

            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": "TrpgIsAllYouNeed/0.8",
            }
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            def _stream_oai_once(u_content: Any) -> None:
                payload = {
                    "model": model,
                    "messages": [*base_messages, {"role": "user", "content": u_content}],
                    "stream": True,
                }
                req = urllib.request.Request(chat_url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
                with _build_url_opener(chat_url, bypass, provider=prov).open(req, timeout=120.0) as resp:
                    active_resp_holder[0] = resp
                    for raw_line in resp:
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        ln = raw_line.decode("utf-8", errors="replace").strip()
                        if not ln or not ln.startswith("data:"):
                            continue
                        data_s = ln[5:].strip()
                        if data_s == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_s)
                        except Exception:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        choices = chunk.get("choices")
                        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                            continue
                        delta = choices[0].get("delta")
                        if not isinstance(delta, dict):
                            continue
                        r_txt = str(delta.get("reasoning_content") or "")
                        if r_txt:
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "thought", "text": r_txt})
                        c_txt = str(delta.get("content") or "")
                        if c_txt:
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "token", "text": c_txt})

            try:
                try:
                    _stream_oai_once(user_content)
                except urllib.error.HTTPError as he:
                    err_b = he.read().decode("utf-8", errors="replace")
                    low_err = err_b.lower()
                    if attached_multimodal and he.code in (400, 422) and any(
                        k in low_err for k in ("image", "vision", "multimodal", "content", "type")
                    ):
                        loop.call_soon_threadsafe(
                            q.put_nowait,
                            {
                                "type": "token",
                                "text": "> 💡 当前模型不支持直接看图，已自动改为纯文字模式继续回答。\n\n",
                            },
                        )
                        _stream_oai_once(full_prompt)
                    else:
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": _translate_ai_error_plain_cn(f"HTTP {he.code}: {err_b}", prov)})
            except urllib.error.HTTPError as he2:
                if not (cancel_event and cancel_event.is_set()):
                    err_b2 = he2.read().decode("utf-8", errors="replace")
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": _translate_ai_error_plain_cn(f"HTTP {he2.code}: {err_b2}", prov)})
            except Exception as exc:
                if not (cancel_event and cancel_event.is_set()):
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": _translate_ai_error_plain_cn(exc, prov)})
            finally:
                active_resp_holder[0] = None
                loop.call_soon_threadsafe(q.put_nowait, None)

        fut = asyncio.create_task(asyncio.to_thread(_oai_worker))
        async for ev in _consume_worker_queue(fut):
            yield ev

    # ---------------- Runtime Lifecycles ----------------
    def close_sync(self) -> None:
        """Synchronously close any active `dsh` harness subprocess (safe for atexit / Win32 shutdown hooks)."""
        h_old = self._dsh_harness
        self._dsh_harness = None
        self._dsh_session_id = ""
        if h_old is not None:
            try:
                h_old.close()
            except Exception:
                pass

    async def _close_all_runtimes_unlocked(self) -> None:
        if self._dsh_harness is not None:
            await asyncio.to_thread(self.close_sync)

    async def reset_session(self) -> None:
        async with self._lock:
            await self._close_all_runtimes_unlocked()
            self.history.clear()

    def _build_custom_tools(self) -> list[Callable[..., Any]]:
        tools: list[Callable[..., Any]] = []
        cb = self.qq_search_callback
        if cb is not None:
            def search_qq_group_history(chat: str, query: str = "", limit: int = 40) -> str:
                """从本地只读 QQNT 数据库按群号/群名与关键词补充检索历史聊天记录。"""
                return cb(chat, query, min(max(1, int(limit)), 200))

            tools.append(search_qq_group_history)
        return tools

    # ---------------- Engine 2: Official DeepSeek Harness (`deepseek_harness` SDK driving host `dsh`) ----------------
    def _ensure_dsh_harness_sync(self, cfg: dict[str, Any]) -> tuple[Any, str]:
        from deepseek_harness import DeepSeekHarness

        if self._dsh_harness is not None:
            if not self._dsh_session_id:
                self._dsh_session_id = f"trpg-{uuid.uuid4().hex[:10]}"
            return self._dsh_harness, self._dsh_session_id

        dsh_bin, _dsh_ver = _discover_host_dsh_binary()
        if not dsh_bin:
            raise FileNotFoundError(
                "未在本机检测到已安装的 DeepSeek Harness (dsh) 运行时。"
                "若你的电脑尚未安装 dsh，可在右上角【设置】切换至【DeepSeek 官方开放平台】直连卡片，或在本机执行 pip install deepseek-harness-sdk 后即可自动识别。"
            )

        api_key = self._resolve_api_key(cfg, "deepseek_harness")
        dsh_base_url = str(cfg.get("dsh_base_url") or "").strip() or None
        user_dsh_dir = Path.home() / ".dsh"
        if not api_key and self._has_user_dsh_login():
            dsh_home_path = user_dsh_dir
        else:
            self.dsh_isolated_home.mkdir(parents=True, exist_ok=True)
            dsh_home_path = self.dsh_isolated_home

        if not api_key and not self._has_user_dsh_login() and not dsh_base_url:
            raise ValueError(
                "已检测到本机 DeepSeek Harness (dsh) 运行时，但当前尚未配置 DeepSeek API Key。"
                "请点击右上角【设置】粘贴你的 DeepSeek API Key（使用 Windows DPAPI 本机加密保存），或在本地登录 ~/.dsh。"
            )

        dsh_provider = str(cfg.get("dsh_provider") or "deepseek-official").strip()
        dsh_model = str(cfg.get("dsh_model") or "deepseek-v4-flash").strip()
        effort = str(cfg.get("dsh_reasoning_effort") or "").strip() or None
        if effort == "none" or any(k in dsh_model.lower() for k in ("flash", "chat")):
            effort = None

        resolved_dsh_home = str(dsh_home_path.resolve())
        # Keep `dsh` inside its default Windows ACL / workspace sandbox (never force `danger-full-access`!)
        env_extra = {
            "DSH_HOME": resolved_dsh_home,
            "DSH_TELEMETRY_MODE": "DISABLED",
        }
        custom_perm = str(cfg.get("dsh_permission_mode") or "").strip()
        if custom_perm and custom_perm != "danger-full-access":
            env_extra["DSH_PERMISSION_MODE"] = custom_perm
        if api_key:
            env_extra["DEEPSEEK_API_KEY"] = api_key
            env_extra["OPENAI_API_KEY"] = api_key
        if dsh_base_url:
            env_extra["DEEPSEEK_BASE_URL"] = dsh_base_url
            env_extra["OPENAI_BASE_URL"] = dsh_base_url

        # Support both native `.exe` binaries (`dsh_bin=...`) and Windows npm `.cmd`/`.bat` shims (`_launch_args=...`)
        launch_override: tuple[str, ...] | None = None
        bin_arg: str | None = dsh_bin
        if os.name == "nt" and dsh_bin.lower().endswith((".cmd", ".bat")):
            bin_arg = None
            launch_override = ("cmd.exe", "/d", "/s", "/c", dsh_bin, "--profile", "sdk")

        harness = DeepSeekHarness(
            dsh_bin=bin_arg,
            dsh_home=resolved_dsh_home,
            cwd=str(self.workspace_dir.resolve()),
            provider=dsh_provider,
            model=dsh_model,
            reasoning_effort=effort,
            api_key=api_key or None,
            base_url=dsh_base_url,
            env=env_extra,
            approval_requests=False,
            _launch_args=launch_override,
        )
        harness.start()
        self._dsh_harness = harness
        self._dsh_session_id = f"trpg-{uuid.uuid4().hex[:10]}"
        return harness, self._dsh_session_id

    async def _stream_via_deepseek_harness(
        self,
        full_prompt: str,
        cfg: dict[str, Any],
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Drive official `DeepSeekHarness` JSON-RPC runtime and stream live thoughts, tool calls, and text deltas."""
        sys_head = SYSTEM_PROMPT_TEMPLATE.format(
            engine_label="DeepSeek Harness 原生 Agent 引擎",
            workspace_dir=self.workspace_dir.as_posix(),
        )
        # Only prepend system prompt on the first turn of a dsh session (dsh persists multi-turn session history automatically!)
        is_first_turn = not any(h.get("engine") == "deepseek_harness" for h in self.history[:-1] if h.get("role") == "assistant")
        effective_input = f"{sys_head}\n\n{full_prompt}" if is_first_turn else full_prompt

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        emitted_any_token = False

        def _on_notif(notif: Any) -> None:
            nonlocal emitted_any_token
            if getattr(notif, "method", "") != "session.event":
                return
            payload = getattr(notif, "payload", {}) or {}
            ev = payload.get("event")
            if not isinstance(ev, dict):
                return
            etype = str(ev.get("type") or "")
            edata = ev.get("data") if isinstance(ev.get("data"), dict) else {}

            # Incremental text / reasoning / tool streaming events from Cordis / dsh-agent
            if etype in ("assistant/delta", "llm/text_delta", "message/delta", "content_block_delta"):
                delta_txt = str(edata.get("delta") or edata.get("text") or "")
                if delta_txt:
                    emitted_any_token = True
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "token", "text": delta_txt})
            elif etype in ("assistant/thinking_delta", "assistant/reasoning_delta", "llm/thinking_delta", "reasoning/delta"):
                th_txt = str(edata.get("delta") or edata.get("text") or "")
                if th_txt:
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "thought", "text": th_txt})
            elif "tool" in etype and any(k in etype for k in ("start", "call", "invoke", "use")):
                t_name = str(edata.get("toolName") or edata.get("name") or edata.get("tool") or etype)
                loop.call_soon_threadsafe(q.put_nowait, {"type": "tool", "name": t_name, "args": edata.get("input") or edata.get("args") or {}})
            elif etype == "assistant/message":
                msg_obj = edata.get("message") if isinstance(edata.get("message"), dict) else edata
                blocks = msg_obj.get("content") if isinstance(msg_obj.get("content"), list) else []
                for blk in blocks:
                    if not isinstance(blk, dict):
                        continue
                    btype = blk.get("type")
                    if btype in ("thinking", "reasoning"):
                        th_s = str(blk.get("thinking") or blk.get("text") or "")
                        if th_s:
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "thought", "text": th_s + "\n"})
                    elif btype in ("toolCall", "tool_use"):
                        t_n = str(blk.get("name") or blk.get("toolName") or "dsh_tool")
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "tool", "name": t_n, "args": blk.get("arguments") or blk.get("input") or {}})
                    elif btype == "text" and not emitted_any_token:
                        tx = str(blk.get("text") or "")
                        if tx:
                            emitted_any_token = True
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "token", "text": tx})

        def _worker() -> None:
            nonlocal emitted_any_token
            run_cfg = dict(cfg)
            for attempt in range(2):
                try:
                    harness, sid = self._ensure_dsh_harness_sync(run_cfg)
                    sess = harness.start_session(sid)
                    res = sess.run(effective_input, on_notification=_on_notif)
                    if not emitted_any_token and res.final_response:
                        emitted_any_token = True
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "token", "text": res.final_response})
                    elif res.finish_reason == "error" and not emitted_any_token:
                        err_detail = res.final_response or "DeepSeek Harness 返回错误状态，请检查 API Key 或模型名称。"
                        if attempt == 0 and "does not support reasoning effort" in err_detail.lower():
                            if self._dsh_harness is not None:
                                try:
                                    self._dsh_harness.close()
                                except Exception:
                                    pass
                                self._dsh_harness = None
                            run_cfg = {**run_cfg, "dsh_reasoning_effort": ""}
                            continue
                        loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": err_detail})
                    break
                except Exception as exc:
                    # Reset broken subprocess on error so next attempt starts cleanly
                    if self._dsh_harness is not None:
                        try:
                            self._dsh_harness.close()
                        except Exception:
                            pass
                        self._dsh_harness = None
                    if attempt == 0 and "does not support reasoning effort" in str(exc).lower():
                        run_cfg = {**run_cfg, "dsh_reasoning_effort": ""}
                        continue
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "message": f"DeepSeek Harness: {exc}"})
                    break
            loop.call_soon_threadsafe(q.put_nowait, None)

        fut = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    await asyncio.to_thread(self.close_sync)
                    yield {"type": "stopped", "message": "已手动停止 DeepSeek Harness 生成"}
                    break
                get_t = asyncio.create_task(q.get())
                if cancel_event is not None:
                    wait_c = asyncio.create_task(cancel_event.wait())
                    done_set, pending_set = await asyncio.wait({get_t, wait_c}, return_when=asyncio.FIRST_COMPLETED)
                    for p_t in pending_set:
                        p_t.cancel()
                    if wait_c in done_set and cancel_event.is_set():
                        await asyncio.to_thread(self.close_sync)
                        yield {"type": "stopped", "message": "已手动停止 DeepSeek Harness 生成"}
                        break
                    item = get_t.result()
                else:
                    item = await get_t
                if item is None:
                    break
                yield item
        finally:
            if cancel_event is None or not cancel_event.is_set():
                try:
                    await fut
                except Exception:
                    pass

    # ---------------- Engine 1: Zero-Key Local Antigravity Desktop Streaming ----------------
    async def _stream_via_desktop_ls(
        self,
        user_message: str,
        context_blocks: list[dict[str, str]],
        valid_imgs: list[Path],
        model_tier: str,
        eco_mode: bool = True,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        _addr, _csrf, proj = self._get_ls_credentials()
        tier = model_tier if model_tier in ("flash", "pro", "flash_lite") else "flash"

        sys_head = SYSTEM_PROMPT_TEMPLATE.format(
            engine_label="本地反重力 Antigravity 直连",
            workspace_dir=self.workspace_dir.as_posix(),
        )
        prior_turns = [h for h in self.history[:-1] if not h.get("error")][-6:]
        hist_block = ""
        if prior_turns:
            h_lines = ["【本讨论室前序对话记录】"]
            for h in prior_turns:
                role_cn = "Gm用户" if h["role"] == "user" else "AI副手"
                h_lines.append(f"{role_cn}: {str(h.get('text',''))[:2500]}")
            hist_block = "\n".join(h_lines) + "\n\n"

        # Sanitize all context blocks so zero binary control bytes ever reach prompts or `.mounted_context/*.md`
        clean_blocks: list[dict[str, str]] = [
            {
                "title": _sanitize_clean_text(cb.get("title") or "参考资料"),
                "content": _sanitize_clean_text(cb.get("content") or ""),
            }
            for cb in context_blocks
        ]
        user_message = _sanitize_clean_text(user_message)
        total_ctx_chars = sum(len(cb["content"]) for cb in clean_blocks)
        img_section = ""
        if valid_imgs:
            img_list_s = "\n".join(f"- {p.as_posix()}" for p in valid_imgs)
            img_section = f"\n--- 用户勾选附带的本地群聊原图路径（如需看图请调用 read_file 读取） ---\n{img_list_s}\n"

        sync_exec_rule = (
            "【同步执行约束】若本轮确实需要调用命令行或脚本处理/导出文件，必须同步等待命令全部执行完毕并拿到最终产物后再回复用户；"
            "严禁把长耗时脚本留在后台挂起后就提前结束回合。"
        )
        # Bug fix (token snowball): Raise direct inline threshold from 48,000 -> 100,000 chars (aligned with Block 4's 96,000-char mounted cap!)
        # In Eco Mode (default ON), explicitly forbid wasteful multi-turn disk exploration when context is already inlined.
        if clean_blocks and total_ctx_chars > 100_000:
            snap_dir = self.workspace_dir / ".mounted_context"
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap_file = snap_dir / "current_turn_context.md"
            bundle_lines = ["# 当前跑团工作台已挂载资料快照\n"]
            for idx, cb in enumerate(clean_blocks, 1):
                bundle_lines.append(f"## 挂载资料 #{idx}: {cb['title']}\n\n{cb['content']}\n\n---\n")
            full_bundle = _sanitize_clean_text("\n".join(bundle_lines))
            snap_file.write_text(full_bundle, encoding="utf-8")
            titles_list = "、".join(f"《{cb['title']}》" for cb in clean_blocks)
            combined_text = (
                f"{sys_head}\n\n{hist_block}"
                f"【本轮工作台已挂载资料】：{titles_list}\n"
                f"资料全文已同步保存在纯文本文件：`{snap_file.as_posix()}`（共 {len(full_bundle)} 字）。\n"
                f"请使用 `read_file`（如文件较长可分段指定 StartLine/EndLine）读取 `{snap_file.as_posix()}`，然后直接回答以下问题"
                f"（效率要求：分析大文件时优先 1~2 次工具调用快速汇总后直接作答，避免拆成十余步零碎脚本拖慢速度；{sync_exec_rule}）：\n"
                f"{img_section}\n"
                f"{user_message}"
            )
        else:
            inline_parts: list[str] = []
            if clean_blocks:
                for idx, cb in enumerate(clean_blocks, 1):
                    inline_parts.append(f"--- 挂载资料 #{idx}: {cb['title']} ---\n{cb['content']}\n")
            if eco_mode:
                mode_hint = (
                    "\n【省流直答模式（默认开启）】上述本轮挂载的全部参考资料已完整贴在正文中。"
                    "请直接基于已提供的文字内容一轮完成分析并输出最终回答，严禁再去调用 read_file / run_command / write_file 反复翻硬盘或写临时分析脚本"
                    "（仅当用户本轮明确要求修改/导出本地文件或查看上方列出的原图路径时才允许调用工具，且" + sync_exec_rule + "）。\n"
                )
            else:
                mode_hint = f"\n【允许深度查文件模式】如需跨目录查阅更多本地世界书或执行导出脚本可按需调用工具；{sync_exec_rule}\n"
            combined_text = f"{sys_head}\n\n{hist_block}" + "\n".join(inline_parts) + img_section + mode_hint + f"\n{user_message}"

        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "stopped", "message": "已手动停止生成"}
            return

        create_req: dict[str, Any] = {
            "title": "Trpg is all you need 内置讨论",
            "model": tier,
            "tags": ["trpg-studio-embedded"],
            "prompt": [{"text": combined_text}],
        }
        if proj:
            create_req["projectId"] = proj

        created = await asyncio.to_thread(self._ls_post, "CreateConversation", create_req, 15.0)
        conv = created.get("conversation") or {}
        conv_id = str(conv.get("id") or "").strip()
        if not conv_id:
            raise RuntimeError(f"创建本地反重力会话未返回 ID: {created}")
        init_run_state = ((conv.get("state") or {}).get("runState")) or ""
        self._active_conv_ids.add(conv_id)

        transcript_full = APP_DATA_BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript_full.jsonl"
        transcript_compact = APP_DATA_BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript.jsonl"

        seen_steps: set[int] = set()
        emitted_text_parts: list[str] = []
        saw_active_work = False
        fatal_model_error = ""
        idle_polls_after_active = 0
        last_run_state = init_run_state

        mode_cn = "省流直答" if eco_mode else "深度工具"
        yield {"type": "status", "text": f"反重力引擎 ({tier} · {mode_cn}) 已接单，正在阅读挂载资料并思考..."}

        def _drain_transcript() -> tuple[list[dict[str, Any]], bool]:
            nonlocal saw_active_work, fatal_model_error
            events_out: list[dict[str, Any]] = []
            has_running_step = False
            log_file = transcript_full if transcript_full.is_file() else (transcript_compact if transcript_compact.is_file() else None)
            if log_file is None:
                return events_out, False
            try:
                raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                return events_out, False
            for ln in raw_lines:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    step = json.loads(ln)
                except Exception:
                    continue
                s_idx = int(step.get("step_index", -1))
                st_status = str(step.get("status") or "").upper()
                st_type = str(step.get("type") or "")
                if st_status in ("RUNNING", "PENDING", "IN_PROGRESS"):
                    has_running_step = True
                if s_idx in seen_steps:
                    continue

                if st_status == "ERROR" or st_type == "ERROR_MESSAGE":
                    seen_steps.add(s_idx)
                    step_src = str(step.get("source") or "").upper()
                    # Intermediate TOOL errors (e.g. a bad path or range) are fed back to the model to recover — never kill the turn early!
                    if step_src == "TOOL" and st_type != "ERROR_MESSAGE":
                        continue
                    raw_err = str(step.get("error") or "模型响应返回错误")
                    if "content safety filters" in raw_err or "Prohibited Use" in raw_err:
                        fatal_model_error = (
                            "当前挂载的跑团记录或文本触发了 Google 内容安全过滤拦截。"
                            "你可以点击右上角切换至【DeepSeek】或其他国内引擎继续处理该段记录，或缩小挂载范围后重试。"
                        )
                    else:
                        fatal_model_error = f"反重力模型返回错误：{raw_err[:260]}"
                    continue

                if step.get("source") == "MODEL":
                    saw_active_work = True
                if st_status != "DONE":
                    continue
                seen_steps.add(s_idx)

                if step.get("source") == "MODEL" and st_type == "PLANNER_RESPONSE":
                    th = str(step.get("thinking") or "").strip()
                    if th:
                        events_out.append({"type": "thought", "text": th + "\n"})
                    for tc in step.get("tool_calls") or []:
                        t_name = str(tc.get("name") or "tool")
                        events_out.append({"type": "tool", "name": t_name, "args": tc.get("args") or {}})
                    content_txt = str(step.get("content") or "").strip()
                    if content_txt:
                        chunk = ("\n\n" + content_txt) if emitted_text_parts else content_txt
                        emitted_text_parts.append(content_txt)
                        events_out.append({"type": "token", "text": chunk})
            return events_out, has_running_step

        try:
            for _tick in range(1200):
                if cancel_event is not None:
                    if cancel_event.is_set():
                        yield {"type": "stopped", "message": "已手动停止反重力思考，后台会话已同步刹车"}
                        return
                    sleep_t = asyncio.create_task(asyncio.sleep(0.45))
                    wait_c = asyncio.create_task(cancel_event.wait())
                    _done_s, pend_s = await asyncio.wait({sleep_t, wait_c}, return_when=asyncio.FIRST_COMPLETED)
                    for pt in pend_s:
                        pt.cancel()
                    if cancel_event.is_set():
                        yield {"type": "stopped", "message": "已手动停止反重力思考，后台会话已同步刹车"}
                        return
                else:
                    await asyncio.sleep(0.45)

                if _tick > 0 and _tick % 8 == 0 and not emitted_text_parts:
                    yield {"type": "status", "text": f"正在研读挂载资料并思考 ({int(_tick * 0.45)}s)..."}

                ev_batch, has_running_step = _drain_transcript()
                for ev_item in ev_batch:
                    yield ev_item

                if fatal_model_error and not emitted_text_parts:
                    yield {"type": "error", "message": fatal_model_error}
                    return

                try:
                    st_resp = await asyncio.to_thread(self._ls_post, "GetConversation", {"conversationId": conv_id}, 8.0)
                    run_state = ((st_resp.get("state") or st_resp.get("conversation", {}).get("state") or {}).get("runState")) or ""
                except Exception:
                    run_state = ""
                if run_state:
                    last_run_state = run_state

                # Guard against premature archiving while a background command/tool step is still RUNNING!
                if has_running_step or (run_state and run_state not in ("RUN_STATE_IDLE", "RUN_STATE_UNSPECIFIED")):
                    saw_active_work = True
                    idle_polls_after_active = 0
                elif run_state == "RUN_STATE_IDLE":
                    if saw_active_work or emitted_text_parts or _tick >= 24:
                        idle_polls_after_active += 1
                        if (emitted_text_parts and idle_polls_after_active >= 2) or idle_polls_after_active >= 6:
                            ev_final, still_running = _drain_transcript()
                            for ev_item in ev_final:
                                yield ev_item
                            if still_running:
                                idle_polls_after_active = 0
                                continue
                            if fatal_model_error and not emitted_text_parts:
                                yield {"type": "error", "message": fatal_model_error}
                            break

            if not emitted_text_parts and not fatal_model_error and not (cancel_event and cancel_event.is_set()):
                if saw_active_work or last_run_state == "RUN_STATE_RUNNING":
                    yield {
                        "type": "error",
                        "message": (
                            f"本次深度分析耗时较长，已超过单次等待上限（9 分钟，模型={tier}）。"
                            "建议缩小挂载范围、开启省流直答模式，或点击右上角切换更快的模型/引擎后重试。"
                        ),
                    }
                else:
                    yield {
                        "type": "error",
                        "message": (
                            f"本地反重力内置会话 ({tier}) 未能启动首轮模型思考（初始状态={init_run_state or '未知'}，"
                            f"最终状态={last_run_state or 'RUN_STATE_IDLE'}）。"
                            "请稍后点击发送重试，或点击右上角【设置】一键切换 DeepSeek / 其他引擎。"
                        ),
                    }
        finally:
            self._active_conv_ids.discard(conv_id)
            # Archive after finish OR immediately upon manual Stop (archiving cancels an active LS turn cleanly!)
            try:
                await asyncio.to_thread(
                    self._ls_post,
                    "UpdateConversation",
                    {"conversationId": conv_id, "annotations": {"archived": True, "title": "🎲 Trpg is all you need 内置讨论"}},
                    8.0,
                )
            except Exception:
                pass

    # ---------------- Unified Streaming Entry ----------------
    async def stream_chat(
        self,
        user_message: str,
        context_blocks: list[dict[str, str]],
        image_paths: list[str] | None = None,
        eco_mode: bool = True,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        if cancel_event is not None:
            self._active_cancel_events.add(cancel_event)
        try:
            async with self._lock:
                if cancel_event is not None and cancel_event.is_set():
                    yield {"type": "stopped", "message": "已手动停止生成"}
                    return
                valid_imgs: list[Path] = []
                for raw_p in image_paths or []:
                    p = Path(raw_p)
                    if _is_valid_image_by_magic(p):
                        valid_imgs.append(p)
                    if len(valid_imgs) >= 10:
                        break

                context_blocks = [
                    {
                        "title": _sanitize_clean_text(cb.get("title") or "参考资料"),
                        "content": _sanitize_clean_text(cb.get("content") or ""),
                    }
                    for cb in context_blocks
                ]
                user_message = _sanitize_clean_text(user_message)
                prompt_parts: list[str] = []
                if context_blocks:
                    prompt_parts.append("【当前跑团工作台已挂载的实时上下文（无需用户切窗口，已自动同步）】")
                    for idx, cb in enumerate(context_blocks, 1):
                        prompt_parts.append(f"--- 挂载资料 #{idx}: {cb['title']} ---\n{cb['content']}\n")
                if valid_imgs:
                    img_list_s = "\n".join(f"- {p.as_posix()}" for p in valid_imgs)
                    prompt_parts.append(f"--- 用户勾选附带的本地群聊原图路径（如需看图请调用 read_file 读取） ---\n{img_list_s}\n")
                if context_blocks or valid_imgs:
                    prompt_parts.append("--- 以上为挂载资料，请直接回答用户的以下问题或指令 ---\n")
                prompt_parts.append(user_message)
                full_prompt = "\n".join(prompt_parts)

                mounted_titles = [cb["title"] for cb in context_blocks]
                if valid_imgs:
                    mounted_titles.append(f"附带原图 ×{len(valid_imgs)}")

                self.history.append({"role": "user", "text": user_message, "mounted": mounted_titles})

                cfg = self.load_settings()
                provider = cfg.get("provider", "antigravity_desktop")

                # Path 1: Zero-Key Local Antigravity Desktop RPC
                if provider == "antigravity_desktop":
                    if not self._ping_local_antigravity():
                        err_msg = (
                            "未能连接本地反重力客户端会话（可能反重力主程序已重启）。"
                            "你可以在反重力聊天框说一句“重启跑团工作台后台”，或在右上角切换为 DeepSeek Harness / 独立 API Key 模式。"
                        )
                        self.history.append({"role": "assistant", "text": f"⚠️ {err_msg}", "error": True})
                        yield {"type": "error", "message": err_msg}
                        return

                    collected_tokens: list[str] = []
                    collected_thoughts: list[str] = []
                    collected_tools: list[dict[str, Any]] = []
                    was_stopped = False
                    try:
                        async for ev in self._stream_via_desktop_ls(
                            user_message,
                            context_blocks,
                            valid_imgs,
                            str(cfg.get("model") or "flash"),
                            eco_mode=eco_mode,
                            cancel_event=cancel_event,
                        ):
                            if ev["type"] == "token":
                                collected_tokens.append(ev["text"])
                            elif ev["type"] == "thought":
                                collected_thoughts.append(ev["text"])
                            elif ev["type"] == "tool":
                                collected_tools.append(ev)
                            elif ev["type"] == "stopped":
                                was_stopped = True
                            elif ev["type"] == "error":
                                self.history.append({"role": "assistant", "text": f"⚠️ {ev['message']}", "error": True})
                            yield ev
                    except asyncio.CancelledError:
                        was_stopped = True
                        yield {"type": "stopped", "message": "已手动停止生成"}
                    except Exception as exc:
                        yield {"type": "error", "message": f"本地反重力调用异常: {type(exc).__name__}: {exc}"}
                        return

                    final_text = "".join(collected_tokens).strip()
                    if final_text:
                        self.history.append(
                            {
                                "role": "assistant",
                                "engine": "antigravity_desktop",
                                "text": final_text,
                                "thoughts": "".join(collected_thoughts),
                                "tools": collected_tools,
                            }
                        )
                    yield {"type": "done", "full_text": final_text, "stopped": was_stopped}
                    return

                # Path 2: Official DeepSeek Harness (`deepseek_harness` SDK driving host-installed `dsh`, with HTTP fallback)
                if provider == "deepseek_harness":
                    dsh_ok, _ = _probe_dsh_runtime()
                    if not dsh_ok and self._resolve_api_key(cfg, "deepseek_harness"):
                        yield {"type": "status", "text": "本机未安装外部 dsh 运行时，已自动回退使用 DeepSeek 官方开放平台直连..."}
                        fb_model = str(cfg.get("dsh_model") or "deepseek-chat")
                        if fb_model not in ("deepseek-chat", "deepseek-reasoner"):
                            fb_model = "deepseek-chat"
                        fb_cfg = {**cfg, "provider": "deepseek_api", "model": fb_model}
                        collected_tokens = []
                        collected_thoughts = []
                        was_stopped = False
                        async for ev in self._stream_via_direct_http_api(full_prompt, fb_cfg, valid_imgs, cancel_event=cancel_event):
                            if ev["type"] == "token":
                                collected_tokens.append(ev["text"])
                            elif ev["type"] == "thought":
                                collected_thoughts.append(ev["text"])
                            elif ev["type"] == "stopped":
                                was_stopped = True
                            elif ev["type"] == "error":
                                self.history.append({"role": "assistant", "text": f"⚠️ {ev['message']}", "error": True})
                            yield ev
                        final_text = "".join(collected_tokens).strip()
                        if final_text:
                            self.history.append({"role": "assistant", "engine": "deepseek_api", "text": final_text, "thoughts": "".join(collected_thoughts), "tools": []})
                        yield {"type": "done", "full_text": final_text, "stopped": was_stopped}
                        return
                    collected_tokens = []
                    collected_thoughts = []
                    collected_tools = []
                    was_stopped = False
                    async for ev in self._stream_via_deepseek_harness(full_prompt, cfg, cancel_event=cancel_event):
                        if ev["type"] == "token":
                            collected_tokens.append(ev["text"])
                        elif ev["type"] == "thought":
                            collected_thoughts.append(ev["text"])
                        elif ev["type"] == "tool":
                            collected_tools.append(ev)
                        elif ev["type"] == "stopped":
                            was_stopped = True
                        elif ev["type"] == "error":
                            self.history.append({"role": "assistant", "text": f"⚠️ {ev['message']}", "error": True})
                        yield ev

                    final_text = "".join(collected_tokens).strip()
                    if final_text:
                        self.history.append(
                            {
                                "role": "assistant",
                                "engine": "deepseek_harness",
                                "text": final_text,
                                "thoughts": "".join(collected_thoughts),
                                "tools": collected_tools,
                            }
                        )
                    yield {"type": "done", "full_text": final_text, "stopped": was_stopped}
                    return

                # Path 3: Zero-SDK Direct HTTP SSE Engine (DeepSeek API, Zhipu GLM, SiliconFlow, Kimi, Qwen, Doubao, Ollama, LM Studio, Gemini, OpenAI-Compat)
                collected_tokens = []
                collected_thoughts = []
                collected_tools = []
                was_stopped = False
                async for ev in self._stream_via_direct_http_api(full_prompt, cfg, valid_imgs, cancel_event=cancel_event):
                    if ev["type"] == "token":
                        collected_tokens.append(ev["text"])
                    elif ev["type"] == "thought":
                        collected_thoughts.append(ev["text"])
                    elif ev["type"] == "stopped":
                        was_stopped = True
                    elif ev["type"] == "error":
                        self.history.append({"role": "assistant", "text": f"⚠️ {ev['message']}", "error": True})
                    yield ev

                final_text = "".join(collected_tokens).strip()
                if final_text:
                    self.history.append(
                        {
                            "role": "assistant",
                            "engine": provider,
                            "text": final_text,
                            "thoughts": "".join(collected_thoughts),
                            "tools": collected_tools,
                        }
                    )
                yield {"type": "done", "full_text": final_text, "stopped": was_stopped}
        finally:
            if cancel_event is not None:
                self._active_cancel_events.discard(cancel_event)
