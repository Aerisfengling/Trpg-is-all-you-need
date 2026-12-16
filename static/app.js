/*
===============================================================================
  Trpg is all you need — 单窗口前端总控脚本 (static/app.js)
  维护切分导航（严格对应后端五大模块）：
    - [SECTION 0] 全局状态 STATE、通用工具、Markdown 安全渲染器、分栏拖拽导航
    - [SECTION 1] 板块一：QQ 群列表、NTQQ 聊天流、合并转发内置对话卡片、角色血条、图片库
    - [SECTION 2] 板块二：按群角色染色配置保存、实时排版预览与双版/动图/Word/TXT 导出
    - [SECTION 3] 板块三：多模块 Markdown 写作器、多级世界书目录树（增删改）、QQ 血条同步
    - [SECTION 4] 板块四：挂载 Log 选择栏（单选/多选）、世界书整夹挂载、双引擎 AI 流式对话
    - [SECTION 5] 关于与系统维护栏：左上角自定义图标三端同步、GitHub 预留接口、更新日志与系统日志查看器
===============================================================================
*/

const _STUDIO_CSRF_TOKEN = (document.querySelector('meta[name="studio-token"]')?.getAttribute("content") || "").trim();
if (_STUDIO_CSRF_TOKEN && typeof window.fetch === "function") {
  const _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const urlStr = typeof input === "string" ? input : (input && input.url ? String(input.url) : "");
    if (urlStr.startsWith("/api/") || urlStr.startsWith(window.location.origin + "/api/")) {
      init = Object.assign({}, init);
      const hdrs = new Headers(init.headers || {});
      if (!hdrs.has("X-Studio-Token")) hdrs.set("X-Studio-Token", _STUDIO_CSRF_TOKEN);
      init.headers = hdrs;
    }
    return _origFetch(input, init);
  };
}

const AVATAR_COLORS = [
  "#0099ff", "#3b82f6", "#6366f1", "#8b5cf6", "#ec4899",
  "#f43f5e", "#f97316", "#10b981", "#14b8a6", "#0ea5e9"
];

const MODULE_CLEAN_NAMES = {
  lore: "世界书与设定集",
  rulebooks: "规则书资料",
  drafts: "模组与草稿",
  characters: "角色与状态卡",
  clocks: "命刻与伏笔",
  logs: "归档 Log"
};

const STATE = {
  allGroups: [],
  b1ChatType: "all",
  lastGlobalSyncTs: 0,
  selectedChats: new Set(),
  selectedChatMetaMap: new Map(),
  selectedGalleryPaths: new Set(),
  selectedPeriod: "",
  activeSession: null,
  qqStatusInfo: null,
  b2FilterMode: "ic_only",
  speakerColors: {},
  lastRenderedHtml: "",
  lastExportedRelPath: "",
  workspaceModules: [],
  currentModule: "lore",
  b3SelectedFolderRel: "",
  b3SidebarCollapsed: false,
  b3TocOpen: false,
  b3WysiwygActive: true,
  b3ChronicleOpen: false,
  b3MultiMode: false,
  b3MultiSelectedFiles: new Set(),
  b3MultiSelectedFolders: new Set(),
  b3LastClickedFileRel: "",
  b3VisibleOrderedFiles: [],
  collapsedFolders: new Set(),
  collapsedB4LoreGroups: new Set(),
  currentDocPath: "",
  currentDocIsRichHtml: false,
  b3ViewMode: "preview",
  editorDirty: false,
  studioSettings: {
    auto_save_minutes: 2,
    close_to_minimize: false,
    minimize_to_tray: false,
    theme_mode: "light",
    font_scale: "normal",
    stat_keywords: "",
    dice_keywords: "",
  },
  diceHistory: [],
  latestDiceText: "",
  gSearchHits: [],
  gSearchIdx: 0,
  historySnapshots: [],
  selectedHistoryId: "",
  selectedHistoryContent: "",
  inlinePolishCtx: null,
  _autoSaveTimer: null,
  _searchTimer: null,
  _gSearchTimer: null,
  _scrollSaveTimer: null,
  ctxQQ: true,
  ctxImgs: false,
  ctxMd: true,
  logMountOptions: { active: null, history: [], workspace_logs: [], uploaded_logs: [] },
  primaryLogRef: "active",
  extraLogRefs: new Set(),
  uploads: [],
  checkedUploads: new Set(),
  checkedWorkspacePaths: new Set(),
  agyConfig: null,
  agyStreaming: false,
  _mdTimer: null,
  _wsModalCtx: null,
};

// ==================== Helpers ====================
function showToast(msg, duration = 2800) {
  const el = document.getElementById("toastBox");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.style.display = "none"; }, duration);
}

function escHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function unescHtml(s) {
  return String(s ?? "")
    .replace(/&#39;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, ">")
    .replace(/&lt;/g, "<")
    .replace(/&amp;/g, "&");
}

function sanitizeLinkHref(rawEscapedUrl) {
  const raw = unescHtml(rawEscapedUrl).trim();
  const compact = raw.replace(/[\x00-\x20]+/g, "").toLowerCase();
  if (compact.startsWith("javascript:") || compact.startsWith("vbscript:")) return "#";
  if (compact.startsWith("data:") && !compact.startsWith("data:image/")) return "#";
  return raw;
}

function pickAvatarColor(seedStr) {
  let h = 0;
  const s = String(seedStr || "Q");
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
  return AVATAR_COLORS[Math.abs(h) % AVATAR_COLORS.length];
}

function pickAvatarChar(name) {
  const clean = String(name || "群").replace(/^\[[^\]]+\]\s*/, "").replace(/[【】《》()（）\s]/g, "");
  return (clean[0] || "群").toUpperCase();
}

const _DEFAULT_STAT_KW_STR = "HP, MP, SAN, IP, FP, PD, MD, AC, DC, 生命, 体力, 魔力, 理智, 护甲, 信用点, 希望, 恐惧, 压力, 金币, 经验, 物防, 魔防";
let _CACHED_STAT_KW_SRC = "";
let _CACHED_STAT_KW_RE = null;

function _getDynamicStatCardRegex() {
  const kwRaw = String((STATE.studioSettings && STATE.studioSettings.stat_keywords) || _DEFAULT_STAT_KW_STR);
  if (_CACHED_STAT_KW_RE && kwRaw === _CACHED_STAT_KW_SRC) return _CACHED_STAT_KW_RE;
  const parts = Array.from(new Set(
    (kwRaw + "," + _DEFAULT_STAT_KW_STR)
      .split(/[,，、;\n]+/)
      .map(s => s.trim())
      .filter(Boolean)
  )).sort((a, b) => b.length - a.length);
  const esc = parts.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  _CACHED_STAT_KW_SRC = kwRaw;
  _CACHED_STAT_KW_RE = new RegExp(`(?<![A-Za-z0-9])(${esc})\\s*[:：=]?\\s*-?\\d+`, "i");
  return _CACHED_STAT_KW_RE;
}

function splitCardNameAndStats(fullCard) {
  const s = String(fullCard || "").trim();
  const m = s.match(_getDynamicStatCardRegex());
  if (!m) return { name: s || "未知", stats: "" };
  const base = s.slice(0, m.index).replace(/[\s\-_|/·:：[\]【】()]+$/, "").trim();
  const stats = s.slice(m.index).trim();
  return { name: base || s, stats };
}

function openLightbox(src) {
  const modal = document.getElementById("imgLightbox");
  document.getElementById("imgLightboxTarget").src = src;
  modal.classList.add("open");
}

async function openExternalPath(relPath, mode) {
  await fetch("/api/workspace/open-external", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rel_path: relPath || "logs", mode: mode || "reveal" }),
  });
}

function openDocInSystemBrowser(relPath) {
  if (!relPath) return;
  window.open(`/api/workspace/raw-html?path=${encodeURIComponent(relPath)}`, "_blank");
}

// ==================== Fast, Safe Markdown Renderer (With Source-Line Sync, SVG Fate Clocks & PDF Page Chips) ====================
function resolveMdImageUrl(rawUrl) {
  const u = (rawUrl || "").trim();
  if (u.startsWith("http://") || u.startsWith("https://") || u.startsWith("data:") || u.startsWith("/api/")) return u;
  if (u.startsWith("file:///")) return "/api/local-image?path=" + encodeURIComponent(u.slice(8));
  if (/^[A-Za-z]:[\\/]/.test(u)) return "/api/local-image?path=" + encodeURIComponent(u);
  // Resolve workspace-relative paths (`assets/...`, `../assets/...`, `../../assets/...`)
  const strippedUp = u.replace(/^(\.\.\/)+/, "");
  if (strippedUp.startsWith("assets/")) {
    return "/api/workspace/raw-file?path=" + encodeURIComponent(strippedUp);
  }
  if (STATE.currentDocPath && !u.startsWith("/")) {
    const baseParts = STATE.currentDocPath.split("/").slice(0, -1);
    for (const seg of u.split("/")) {
      if (!seg || seg === ".") continue;
      if (seg === "..") baseParts.pop();
      else baseParts.push(seg);
    }
    return "/api/workspace/raw-file?path=" + encodeURIComponent(baseParts.join("/"));
  }
  return "/api/workspace/raw-file?path=" + encodeURIComponent(u);
}

function renderInlineMd(line) {
  let s = escHtml(line);
  // Protect inline code spans first so `*`, `[[wiki]]`, `[PDF:...]`, `~~del~~`, and links inside backticks stay literal!
  const codeSpans = [];
  s = s.replace(/`([^`]+)`/g, (_m, codeInner) => {
    const idx = codeSpans.length;
    codeSpans.push(codeInner);
    return `\x00C${idx}\x00`;
  });
  // Pain point #10: Clickable PDF rulebook page citations `[PDF:规则书.pdf#p142]` or `【PDF:规则书.pdf#p142】`
  s = s.replace(/(?:\[|【)PDF\s*[:：]\s*([^\]】#]+?)\s*#(?:p|page=?)(\d+)\s*(?:\]|】)/gi, (_m, pdfName, pageStr) => {
    const cleanName = pdfName.trim();
    const pNum = parseInt(pageStr, 10) || 1;
    return `<span class="pdf-cite-chip" data-pdf-name="${cleanName}" data-pdf-page="${pNum}" onclick="jumpToPdfCitation(this.dataset.pdfName, Number(this.dataset.pdfPage))" title="点击在左侧阅读器直接翻到《${cleanName}》第 ${pNum} 页">📘 ${cleanName} · P.${pNum}</span>`;
  });
  s = s.replace(/!\[([^\]]*)\]\(((?:[^()]+|\([^()]*\))+)\)/g, (_m, alt, url) => {
    const realSrc = resolveMdImageUrl(unescHtml(url));
    const escSrc = escHtml(realSrc);
    return `<img src="${escSrc}" alt="${alt}" data-md-src="${url}" data-lb-src="${escSrc}" onclick="openLightbox(this.dataset.lbSrc)" style="cursor:zoom-in;max-height:340px;" loading="lazy" />`;
  });
  s = s.replace(/\[([^\]]+)\]\(((?:[^()\s]+|\([^()\s]*\))+)\)/g, (_m, label, url) => {
    const safeHref = escHtml(sanitizeLinkHref(url));
    return `<a href="${safeHref}" target="_blank" rel="noopener noreferrer" style="color:var(--qq-blue);">${label}</a>`;
  });
  s = s.replace(/\[\[([^\]]+)\]\]/g, (_m, rawInner) => {
    const barIdx = rawInner.indexOf("|");
    const rawTarget = (barIdx >= 0 ? rawInner.slice(0, barIdx) : rawInner).trim();
    const rawAlias = (barIdx >= 0 ? rawInner.slice(barIdx + 1) : "").trim();
    return `<span class="wiki-chip" data-wiki-target="${rawTarget}" data-wiki-alias="${rawAlias}" onclick="jumpToWikiEntry(this.dataset.wikiTarget)">${rawAlias || rawTarget}</span>`;
  });
  s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  if (codeSpans.length) {
    s = s.replace(/\x00C(\d+)\x00/g, (_m, idxStr) => `<code>${codeSpans[Number(idxStr)]}</code>`);
  }
  return s;
}

function buildInteractiveFateClockHtml(clockName, curVal, maxVal, lineIdx) {
  const total = Math.max(2, Math.min(24, Number(maxVal) || 6));
  const filled = Math.max(0, Math.min(total, Number(curVal) || 0));
  const cx = 28, cy = 28, r = 24;
  let slices = "";
  for (let k = 0; k < total; k++) {
    const a0 = ((k / total) * Math.PI * 2) - Math.PI / 2;
    const a1 = (((k + 1) / total) * Math.PI * 2) - Math.PI / 2;
    const x0 = (cx + r * Math.cos(a0)).toFixed(2);
    const y0 = (cy + r * Math.sin(a0)).toFixed(2);
    const x1 = (cx + r * Math.cos(a1)).toFixed(2);
    const y1 = (cy + r * Math.sin(a1)).toFixed(2);
    const largeArc = total === 1 ? 1 : 0;
    const isOn = k < filled;
    const fillCol = isOn ? (filled >= total ? "#e11d48" : "var(--qq-blue)") : "var(--bg-canvas)";
    slices += `<path d="M ${cx} ${cy} L ${x0} ${y0} A ${r} ${r} 0 ${largeArc} 1 ${x1} ${y1} Z" fill="${fillCol}" stroke="var(--border-strong)" stroke-width="1.4" />`;
  }
  return `
    <div class="fate-clock-widget" data-src-line="${lineIdx + 1}"
      onclick="stepFateClockAtLine(${lineIdx}, 1)"
      oncontextmenu="event.preventDefault();event.stopPropagation();stepFateClockAtLine(${lineIdx}, -1);"
      title="左键点击命刻 +1 格 · 右键点击 -1 格（自动保存）">
      <svg width="56" height="56" viewBox="0 0 56 56" style="flex-shrink:0;">${slices}</svg>
      <div style="min-width:0;max-width:100%;overflow-wrap:anywhere;">
        <div style="font-size:14px;font-weight:800;color:var(--text-primary);overflow-wrap:anywhere;">⏳ 【命刻】${escHtml(clockName)}</div>
        <div style="font-size:12.5px;font-weight:700;color:${filled >= total ? "var(--red)" : "var(--qq-blue)"};">
          进度：${filled} / ${total} ${filled >= total ? "（已满格触发！）" : "（左键 +1 · 右键 -1）"}
        </div>
      </div>
    </div>`;
}

function renderMarkdown(md, opts) {
  if (!md) return "";
  let source = String(md);
  let capNotice = "";
  const noCap = Boolean(opts && opts.noCap);
  if (!noCap && source.length > 120000) {
    capNotice = `<p style="color:var(--amber);font-size:12.5px;">（文档共 ${(source.length / 1000).toFixed(1)}k 字，实时预览仅渲染前 12 万字以保证丝滑流畅）</p>`;
    source = source.slice(0, 120000);
  }

  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let inCode = false, codeStartLine = 1, codeLang = "", codeBuf = [], inList = false, inOl = false, tableBuf = [], tableStartLine = 1;

  function flushList() {
    if (inList) { html.push("</ul>"); inList = false; }
    if (inOl) { html.push("</ol>"); inOl = false; }
  }
  function splitTableRowCells(row) {
    const body = row.replace(/^\||\|$/g, "");
    const out = [];
    let cur = "";
    let inWiki = false;
    for (let k = 0; k < body.length; k++) {
      if (body[k] === "\\" && body[k + 1] === "|") {
        cur += "|";
        k++;
        continue;
      }
      if (!inWiki && body[k] === "[" && body[k + 1] === "[") {
        inWiki = true;
        cur += "[[";
        k++;
        continue;
      }
      if (inWiki && body[k] === "]" && body[k + 1] === "]") {
        inWiki = false;
        cur += "]]";
        k++;
        continue;
      }
      if (!inWiki && body[k] === "|") {
        out.push(cur);
        cur = "";
        continue;
      }
      cur += body[k];
    }
    out.push(cur);
    return out;
  }
  function flushTable() {
    if (!tableBuf.length) return;
    let out = `<table data-src-line="${tableStartLine}">`;
    tableBuf.forEach((row, idx) => {
      if (idx === 1 && /^[\s|:-]+$/.test(row)) return;
      const cells = splitTableRowCells(row);
      const tag = idx === 0 ? "th" : "td";
      out += "<tr>" + cells.map(c => `<${tag}>${renderInlineMd(c.trim())}</${tag}>`).join("") + "</tr>";
    });
    out += "</table>";
    html.push(out);
    tableBuf = [];
  }

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const trim = raw.trim();
    const lnNo = i + 1;
    if (trim.startsWith("```")) {
      flushList(); flushTable();
      if (!inCode) { inCode = true; codeStartLine = lnNo; codeLang = trim.slice(3).trim(); codeBuf = []; }
      else {
        const langAttr = codeLang ? ` data-code-lang="${escHtml(codeLang)}"` : "";
        html.push(`<pre data-src-line="${codeStartLine}"${langAttr}><code>${escHtml(codeBuf.join("\n"))}</code></pre>`);
        inCode = false;
        codeLang = "";
      }
      continue;
    }
    if (inCode) { codeBuf.push(raw); continue; }

    if (trim.startsWith("|") && trim.endsWith("|")) {
      flushList();
      if (!tableBuf.length) tableStartLine = lnNo;
      tableBuf.push(trim);
      continue;
    } else {
      flushTable();
    }

    if (!trim) { flushList(); continue; }
    if (trim === "<details>") { flushList(); html.push(`<details class="md-fwd-details" data-src-line="${lnNo}">`); continue; }
    if (trim === "</details>") { flushList(); html.push("</details>"); continue; }
    if (trim.startsWith("<summary>") && trim.endsWith("</summary>")) {
      flushList();
      const inner = trim.slice(9, -10).replace(/<\/?b>/gi, "**");
      html.push(`<summary>${renderInlineMd(inner)}</summary>`);
      continue;
    }
    // Pain point #12: Interactive SVG Circular Fate Clock (`【命刻】名称 2 / 6`, allows digits in title)
    const clockM = trim.match(/^(?:#{1,6}\s*)?[-*+]?\s*【命刻】\s*(.+?)(?:\s+|(?=`))`?(\d+)\s*\/\s*(\d+)`?\s*$/);
    if (clockM) {
      flushList();
      html.push(buildInteractiveFateClockHtml(clockM[1].trim(), parseInt(clockM[2], 10), parseInt(clockM[3], 10), i));
      continue;
    }
    if (/^---+$/.test(trim)) { flushList(); html.push('<hr style="border:none;border-top:1px solid var(--border);margin:16px 0;"/>'); continue; }
    if (trim.startsWith("###### ")) { flushList(); html.push(`<h6 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="6">${renderInlineMd(trim.slice(7))}</h6>`); continue; }
    if (trim.startsWith("##### ")) { flushList(); html.push(`<h5 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="5">${renderInlineMd(trim.slice(6))}</h5>`); continue; }
    if (trim.startsWith("#### ")) { flushList(); html.push(`<h4 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="4">${renderInlineMd(trim.slice(5))}</h4>`); continue; }
    if (trim.startsWith("### ")) { flushList(); html.push(`<h3 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="3">${renderInlineMd(trim.slice(4))}</h3>`); continue; }
    if (trim.startsWith("## ")) { flushList(); html.push(`<h2 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="2">${renderInlineMd(trim.slice(3))}</h2>`); continue; }
    if (trim.startsWith("# ")) { flushList(); html.push(`<h1 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="1">${renderInlineMd(trim.slice(2))}</h1>`); continue; }
    if (trim.startsWith("> ")) { flushList(); html.push(`<blockquote data-src-line="${lnNo}">${renderInlineMd(trim.slice(2))}</blockquote>`); continue; }
    if (/^[-*+]\s+/.test(trim)) {
      if (inOl) { html.push("</ol>"); inOl = false; }
      if (!inList) { html.push("<ul>"); inList = true; }
      const leadSpaces = (raw.match(/^([ \t]*)/)?.[1] || "").replace(/\t/g, "  ").length;
      const listDepth = Math.min(6, Math.floor(leadSpaces / 2));
      const depthStyle = listDepth ? ` style="margin-left:${listDepth * 20}px;"` : "";
      html.push(`<li data-src-line="${lnNo}" data-list-depth="${listDepth}"${depthStyle}>${renderInlineMd(trim.replace(/^[-*+]\s+/, ""))}</li>`);
      continue;
    }
    const olM = trim.match(/^(\d+)\.\s+(.*)$/);
    if (olM) {
      if (inList) { html.push("</ul>"); inList = false; }
      if (!inOl) {
        const startAttr = olM[1] !== "1" ? ` start="${olM[1]}"` : "";
        html.push(`<ol${startAttr}>`);
        inOl = true;
      }
      const leadSpaces = (raw.match(/^([ \t]*)/)?.[1] || "").replace(/\t/g, "  ").length;
      const listDepth = Math.min(6, Math.floor(leadSpaces / 2));
      const depthStyle = listDepth ? ` style="margin-left:${listDepth * 20}px;"` : "";
      html.push(`<li data-src-line="${lnNo}" data-list-depth="${listDepth}"${depthStyle}>${renderInlineMd(olM[2])}</li>`);
      continue;
    }
    flushList();
    html.push(`<p data-src-line="${lnNo}">${renderInlineMd(raw)}</p>`);
  }
  flushList(); flushTable();
  if (inCode) {
    const langAttr = codeLang ? ` data-code-lang="${escHtml(codeLang)}"` : "";
    html.push(`<pre data-src-line="${codeStartLine}"${langAttr}><code>${escHtml(codeBuf.join("\n"))}</code></pre>`);
  }
  return html.join("\n") + capNotice;
}


// ==================== [分房通电底座 · STUDIO_BUS] 按需房间懒加载器 + 跨房间标准传话总线 ====================
const _STUDIO_ASSET_VER = (document.querySelector('meta[name="studio-asset-ver"]')?.getAttribute("content") || String(Date.now())).trim();

const STUDIO_BUS = (() => {
  const _listeners = new Map();
  const _loadedRooms = new Set();
  const _inflightRooms = new Map();
  const _roomFiles = {
    block1: "/static/modules/room_block1.js",
    block2: "/static/modules/room_block2.js",
    block3: "/static/modules/room_block3.js",
    block4: "/static/modules/room_block4.js",
    about: "/static/modules/room_about.js",
  };
  const _roomLabels = {
    block1: "会话提取",
    block2: "染色导出",
    block3: "写作世界书",
    block4: "AI 讨论栏",
    about: "关于与维护",
  };

  function on(eventName, handler) {
    if (!_listeners.has(eventName)) _listeners.set(eventName, new Set());
    _listeners.get(eventName).add(handler);
    return () => off(eventName, handler);
  }

  function off(eventName, handler) {
    _listeners.get(eventName)?.delete(handler);
  }

  function emit(eventName, payload) {
    const set = _listeners.get(eventName);
    if (!set) return;
    for (const fn of Array.from(set)) {
      try { fn(payload); } catch (err) { console.warn("[STUDIO_BUS]", eventName, err); }
    }
  }

  function isRoomLoaded(roomId) {
    return _loadedRooms.has(roomId);
  }

  function getLoadedRoomsSummary() {
    return Array.from(_loadedRooms).map(id => _roomLabels[id] || id);
  }

  function markRoomReady(roomId) {
    _loadedRooms.add(roomId);
    emit("room:ready", roomId);
  }

  async function ensureRoomLoaded(roomId) {
    if (_loadedRooms.has(roomId)) return true;
    const srcPath = _roomFiles[roomId];
    if (!srcPath) throw new Error("未知的功能房间: " + roomId);
    if (_inflightRooms.has(roomId)) return _inflightRooms.get(roomId);

    const p = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = `${srcPath}?v=${encodeURIComponent(_STUDIO_ASSET_VER)}`;
      s.async = true;
      s.onload = () => {
        _loadedRooms.add(roomId);
        _inflightRooms.delete(roomId);
        resolve(true);
      };
      s.onerror = () => {
        _inflightRooms.delete(roomId);
        s.remove();
        showToast(`加载「${_roomLabels[roomId] || roomId}」模块失败，请按 F5 刷新重试`, 4000);
        reject(new Error(`Failed to load room script: ${srcPath}`));
      };
      document.head.appendChild(s);
    });
    _inflightRooms.set(roomId, p);
    return p;
  }

  return { on, off, emit, isRoomLoaded, getLoadedRoomsSummary, markRoomReady, ensureRoomLoaded };
})();

// Shared synchronous micro-helpers available immediately in Core Shell before rooms wake up
const _PROTECTED_B3_FOLDERS = new Set([
  "rulebooks/DND5",
  "rulebooks/COC7th",
  "rulebooks/无限",
  "rulebooks/FU",
  "rulebooks/匕首之心",
  "rulebooks/写作学习资源",
]);

function getCategoryDisplayName(modId) {
  const m = (STATE.workspaceModules || []).find(x => x.id === modId);
  if (m && m.label) return m.label;
  return MODULE_CLEAN_NAMES[modId] || modId;
}

function getEffectiveTargetFolder() {
  if (STATE.b3SelectedFolderRel && STATE.b3SelectedFolderRel.startsWith(STATE.currentModule + "/")) {
    return STATE.b3SelectedFolderRel;
  }
  return STATE.currentModule;
}

function getB3MultiTotalCount() {
  return (STATE.b3MultiSelectedFiles ? STATE.b3MultiSelectedFiles.size : 0) +
         (STATE.b3MultiSelectedFolders ? STATE.b3MultiSelectedFolders.size : 0);
}

function formatSyncIntervalShort(mins) {
  const n = Number(mins || 0);
  if (n >= 60 && n % 60 === 0) return `${n / 60}h`;
  if (n >= 60) return `${(n / 60).toFixed(1)}h`;
  return `${n}m`;
}

function unwrapOuterMarkdownFence(text) {
  const s = (text || "").trim();
  const m = s.match(/^```(?:markdown|md)?\s*\n([\s\S]*?)\n```$/i);
  return m ? m[1].trim() : s;
}

function syncWysiwygToEditor() {
  // Fast no-op when Block 3 WYSIWYG editor hasn't been loaded/activated yet
  if (!STATE.b3WysiwygActive) return;
}

async function fetchWorkspaceTreeLite() {
  // Lightweight metadata fetch for AI worldbook mount list when Block 3 Writing Room is still sleeping
  if (STUDIO_BUS.isRoomLoaded("block3") && typeof window.loadWorkspaceTree === "function" && !window.loadWorkspaceTree.__isLazyRoomStub) {
    return window.loadWorkspaceTree();
  }
  try {
    const r = await fetch("/api/workspace/tree");
    const d = await r.json();
    if (d.ok) {
      STATE.workspaceModules = d.modules || [];
      if (STUDIO_BUS.isRoomLoaded("block4") && typeof renderB4LoreQuickList === "function" && !renderB4LoreQuickList.__isLazyRoomStub) {
        renderB4LoreQuickList();
      }
    }
  } catch (_e) {}
}

// Register transparent lazy-proxy stubs so clicking any UI button or shortcut before its room wakes up
// automatically loads that room in <10ms and forwards the call cleanly!
const _LAZY_ROOM_EXPORTS = {
  "block1": [
    "checkQQStatus",
    "restoreActiveSessionIfLoaded",
    "loadQQGroups",
    "setB1ChatTypeFilter",
    "onGroupSearchInput",
    "formatSyncIntervalShort",
    "updateAutoSyncButtonBadge",
    "renderGroupList",
    "togglePinQQChat",
    "openAutoSyncModal",
    "closeAutoSyncModal",
    "fillAutoSyncPreset",
    "refreshAutoSyncActiveList",
    "saveAutoSyncSchedule",
    "removeAutoSyncSchedule",
    "renderSelectedChatsCapsuleBar",
    "removeSelectedChatCapsule",
    "clearAllSelectedChatCapsules",
    "toggleSelectGroup",
    "selectPeriod",
    "switchB1Tab",
    "fetchQQLog",
    "renderNtForwardCard",
    "_resolveSessionBookmarkInfo",
    "renderB1BookmarkBanner",
    "onChatAvatarError",
    "flushPendingChatBubblesSync",
    "scrollToBookmarkedMsg",
    "setChatBookmark",
    "clearChatBookmark",
    "applyFetchedSession",
    "renderB1GalleryGrid",
    "toggleSelectGalleryImg",
    "selectAllGalleryImages",
    "batchGalleryAction",
    "copyExportedFileToClipboard",
    "copyLastExportFileToClipboard",
    "exportBaseLog"
  ],
  "block2": [
    "setB2FilterMode",
    "loadProfileAndPreview",
    "renderColorPickers",
    "onSpeakerColorChange",
    "getB2RenderOptionsPayload",
    "saveProfileAndRefresh",
    "refreshB2Preview",
    "selectB2ExportFormat",
    "confirmB2SelectedExport",
    "exportRenderedLog",
    "openLastExportedInBrowser",
    "openLastExportedInB3"
  ],
  "block3": [
    "loadWorkspaceTree",
    "getEffectiveTargetFolder",
    "resetB3TargetSubdir",
    "getCategoryDisplayName",
    "pruneB3MultiSelection",
    "getB3MultiTotalCount",
    "updateB3BatchBarUI",
    "toggleB3MultiSelectMode",
    "exitB3MultiSelectMode",
    "toggleB3SelectAllVisible",
    "selectAllFilesInB3Folder",
    "onB3FileRowClick",
    "onB3FolderCheckClick",
    "resetB3EditorAfterDelete",
    "batchMountB3SelectedToAi",
    "batchDeleteB3Selected",
    "renderB3Sidebar",
    "onFolderRowClick",
    "selectB3Module",
    "toggleB3Sidebar",
    "updateB3WordCountBadge",
    "refreshB3TocOutline",
    "toggleB3TocOutline",
    "scrollToTocHeading",
    "loadDocBacklinks",
    "stepFateClockAtLine",
    "getDocScrollMap",
    "onB3PreviewScroll",
    "scrollEditorToLine",
    "getTopVisiblePreviewLine",
    "openWorkspaceDoc",
    "setB3ViewMode",
    "applyB3ViewVisibility",
    "syncEditorToWysiwyg",
    "wysiwygDomNodeToMd",
    "syncWysiwygToEditor",
    "toggleB3WysiwygMode",
    "onWysiwygInput",
    "onEditorInput",
    "saveCurrentDoc",
    "openCreateFolderModal",
    "openCreateDocModal",
    "openRenameFolderModal",
    "openEditCategoryModal",
    "openAddCategoryModal",
    "deleteCustomCategory",
    "closeWsCreateModal",
    "confirmWsCreateModal",
    "deleteWorkspaceFolder",
    "deleteCurrentDoc",
    "insertRawTextIntoB3Editor",
    "insertMdSyntax",
    "insertClockTemplate",
    "openDocHistoryModal",
    "closeDocHistoryModal",
    "previewHistorySnapshot",
    "restoreSelectedHistorySnapshot",
    "exportCurrentDocPdf",
    "toggleB3ChronicleView",
    "openGlobalSearchModal",
    "closeGlobalSearchModal",
    "onGlobalSearchInput",
    "renderGlobalSearchResults",
    "jumpToSearchHit",
    "toggleB3RefDrawer",
    "syncPCStatesFromQQ",
    "jumpToWikiEntry"
  ],
  "block4": [
    "loadLogMountOptions",
    "getAllSelectableLogItems",
    "renderLogMountBar",
    "onPrimaryLogSelectChange",
    "toggleMultiLogDrawer",
    "toggleExtraLogRef",
    "clearExtraMountedLogs",
    "getEffectiveSelectedLogRefs",
    "getLogRefShortLabel",
    "toggleCtxPill",
    "renderCtxPills",
    "updateComposerMountHint",
    "toggleLibraryDrawer",
    "loadUploads",
    "handleUploadFiles",
    "renderB4LoreQuickList",
    "toggleB4LoreGroupCollapse",
    "toggleCollapseAllB4LoreGroups",
    "toggleWholeLoreFolder",
    "toggleWorkspaceCtx",
    "renderUploadedList",
    "detectSharePlatformPreview",
    "onCloudShareInputPreview",
    "openCloudDocModal",
    "closeCloudDocModal",
    "submitCloudDocImport",
    "syncCloudDocToWorldbook",
    "refreshCloudDocInPlace",
    "jumpToPdfCitation",
    "toggleCheckUpload",
    "deleteUpload",
    "renderAiPresetCards",
    "selectAiPresetCard",
    "sniffLocalAiEnvironments",
    "loadAgyConfig",
    "syncApplyKeyLinkUI",
    "updateAgyBadge",
    "quickSwitchEngine",
    "openAgySettingsModal",
    "closeAgySettingsModal",
    "onProviderChange",
    "testAgyConnectionNow",
    "exportMountedPromptForWebAi",
    "saveAgySettings",
    "resetAgyChat",
    "fillQuickPrompt",
    "onB4SendOrStopClick",
    "stopAgyGeneration",
    "toggleB4EcoMode",
    "syncB4EcoModeUI",
    "sendAgyMessage",
    "unwrapOuterMarkdownFence",
    "insertReplyAtCursor",
    "appendReplyToEditor",
    "saveReplyAsNewDoc",
    "copyReplyText"
  ],
  "about": [
    "triggerIconUploadForTarget",
    "onUnifiedIconFileChosen",
    "startIconFileFlow",
    "cancelIconCropFlow",
    "onCropAskChoice",
    "openInteractiveIconCropper",
    "clampCropBox",
    "onCropSizeSliderInput",
    "renderIconCropperCanvas",
    "confirmCroppedIconUpload",
    "uploadAndApplyIconBlob",
    "openIconLibraryModal",
    "closeIconLibraryModal",
    "triggerNewUploadFromLibraryModal",
    "refreshIconLibraryGrid",
    "applyIconFromLibrary",
    "clearCurrentTargetCustomIcon",
    "setTargetCustomIconFile",
    "deleteIconFromLibrary",
    "openLocalIconLibraryFolder",
    "loadAboutPanel",
    "switchAboutSubTab",
    "openCommunityPortalModal",
    "closeCommunityPortalModal",
    "_setCommPortalHint",
    "unlockAndCopyOfficialGroup",
    "triggerProtectedCommunityOpen",
    "copySanitizedDiagForFeedback",
    "saveGithubConfig",
    "openGithubLink",
    "checkGithubUpdate",
    "loadSystemLogs",
    "openSystemLogsFolder"
  ]
};
(function installAllLazyRoomStubs() {
  const preDefinedSync = new Set([
    "getCategoryDisplayName",
    "getEffectiveTargetFolder",
    "getB3MultiTotalCount",
    "formatSyncIntervalShort",
    "unwrapOuterMarkdownFence",
    "syncWysiwygToEditor",
  ]);
  for (const [roomId, fnList] of Object.entries(_LAZY_ROOM_EXPORTS)) {
    for (const fnName of fnList) {
      if (fnName === "loadWorkspaceTree") {
        // While Block 3 is asleep, loadWorkspaceTree uses lightweight metadata sync without waking 1,650-line editor!
        const liteStub = async function (...args) {
          if (STUDIO_BUS.isRoomLoaded("block3") && window.loadWorkspaceTree !== liteStub) {
            return window.loadWorkspaceTree.apply(this, args);
          }
          return fetchWorkspaceTreeLite();
        };
        liteStub.__isLazyRoomStub = "block3";
        window.loadWorkspaceTree = liteStub;
        continue;
      }
      if (preDefinedSync.has(fnName) || typeof window[fnName] === "function") continue;
      const stub = async function (...args) {
        await STUDIO_BUS.ensureRoomLoaded(roomId);
        const realFn = window[fnName];
        if (typeof realFn === "function" && realFn !== stub) {
          return realFn.apply(this, args);
        }
      };
      stub.__isLazyRoomStub = roomId;
      window[fnName] = stub;
    }
  }
})();

// ==================== Navigation & On-Demand Room Activation ====================
const _BLOCK_TO_ROOM = {
  block1: "block1",
  block2: "block2",
  block3: "block3",
  blockAbout: "about",
};

async function switchBlock(blockId, opts) {
  document.querySelectorAll(".rail-btn[data-block]").forEach(b => {
    b.classList.toggle("active", b.dataset.block === blockId);
  });
  document.querySelectorAll("#railExtensionsSlot .rail-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.extBlock === blockId);
  });
  const targetViewId = blockId.startsWith("ext:") ? "blockExtensionView" : blockId;
  document.querySelectorAll(".block-view").forEach(sec => {
    sec.classList.toggle("active", sec.id === targetViewId);
  });

  // Unload backgrounded extension sandbox iframe cleanly when switching away so it cannot poll snapshots or burn RAM in background
  if (!blockId.startsWith("ext:")) {
    const extFrame = document.getElementById("extSandboxFrame");
    if (extFrame && extFrame.getAttribute("src")) {
      extFrame.src = "about:blank";
      extFrame.removeAttribute("src");
    }
  }

  const targetRoom = _BLOCK_TO_ROOM[blockId];
  if (targetRoom && !STUDIO_BUS.isRoomLoaded(targetRoom)) {
    await STUDIO_BUS.ensureRoomLoaded(targetRoom);
    if (targetRoom === "block3" && typeof applyB3ViewVisibility === "function") {
      applyB3ViewVisibility();
    }
  }

  if (blockId === "block2" && STATE.activeSession) await loadProfileAndPreview();
  if (blockId === "block3") await loadWorkspaceTree(opts);
  if (blockId === "blockAbout") await loadAboutPanel();
}

async function toggleRightPane() {
  const rp = document.getElementById("rightStage");
  const sp = document.getElementById("mainSplitter");
  const hidden = rp.classList.toggle("collapsed");
  sp.style.display = hidden ? "none" : "block";
  if (!hidden && !STUDIO_BUS.isRoomLoaded("block4")) {
    await STUDIO_BUS.ensureRoomLoaded("block4");
    await Promise.all([loadUploads(), loadLogMountOptions(), loadAgyConfig()]);
    renderB4LoreQuickList();
    renderCtxPills();
  }
}

(function initSplitter() {
  const splitter = document.getElementById("mainSplitter");
  const rightStage = document.getElementById("rightStage");
  let dragging = false;
  splitter.addEventListener("mousedown", () => {
    dragging = true;
    splitter.classList.add("dragging");
    document.body.style.cursor = "col-resize";
    document.querySelectorAll("iframe").forEach(f => f.style.pointerEvents = "none");
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const w = Math.min(window.innerWidth * 0.56, Math.max(330, window.innerWidth - e.clientX));
    rightStage.style.width = w + "px";
  });
  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    splitter.classList.remove("dragging");
    document.body.style.cursor = "";
    document.querySelectorAll("iframe").forEach(f => f.style.pointerEvents = "");
  });
})();


window.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    if (document.getElementById("block3").classList.contains("active")) {
      e.preventDefault();
      saveCurrentDoc();
    }
  } else if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === "k" || e.key.toLowerCase() === "p")) {
    e.preventDefault();
    openGlobalSearchModal();
  } else if ((e.ctrlKey || e.metaKey) && e.key === "\\") {
    if (document.getElementById("block3").classList.contains("active")) {
      e.preventDefault();
      toggleB3Sidebar();
    }
  } else if (e.key === "Escape") {
    document.getElementById("globalSearchModal")?.classList.remove("open");
    const pop = document.getElementById("gmDicePopover");
    if (pop && pop.style.display !== "none") {
      toggleGmDicePopover();
    }
  }
});

function refreshBrowserIconLinks(ver) {
  const v = ver || Date.now();
  const img = document.getElementById("navAppIconImg");
  if (img) img.src = `/api/app/icon.png?v=${v}`;
  const heroImg = document.getElementById("aboutHeroIcon");
  if (heroImg) heroImg.src = `/api/app/icon.png?v=${v}`;
  const fIco = document.getElementById("appFaviconIco");
  if (fIco) fIco.href = `/api/app/icon.ico?v=${v}`;
  const fPng = document.getElementById("appFaviconPng");
  if (fPng) fPng.href = `/api/app/icon.png?v=${v}`;
  // Re-assert crisp straight-alpha Win32 HICON after Chromium finishes loading favicon links
  setTimeout(() => { fetch("/api/app/sync-window-icon", { method: "POST" }).catch(() => {}); }, 350);
  setTimeout(() => { fetch("/api/app/sync-window-icon", { method: "POST" }).catch(() => {}); }, 1100);
}

async function loadAppIconMeta() {
  try {
    const r = await fetch("/api/app/icon-meta");
    const d = await r.json();
    if (d.ok && d.version) refreshBrowserIconLinks(d.version);
  } catch (_e) {}
}

async function handleAppIconUpload(fileList) {
  if (!fileList || !fileList.length) return;
  startIconFileFlow(fileList[0], { type: "app", id: "app", label: "软件主图标（同步快捷方式与任务栏）" });
  const inp = document.getElementById("appIconFileInput");
  if (inp) inp.value = "";
}

(function initLogoDrop() {
  const box = document.getElementById("appLogoBox");
  if (!box) return;
  box.addEventListener("dragover", (e) => { e.preventDefault(); });
  box.addEventListener("drop", (e) => {
    e.preventDefault();
    if (e.dataTransfer.files && e.dataTransfer.files.length) {
      startIconFileFlow(e.dataTransfer.files[0], { type: "app", id: "app", label: "软件主图标（同步快捷方式与任务栏）" });
    }
  });
})();

// ==================== Software-Native Right-Click Context Menu (`#appContextMenu`) ====================
let _CTX_MENU_ACTIONS = [];

function hideAppContextMenu() {
  const menu = document.getElementById("appContextMenu");
  if (menu) menu.classList.remove("open");
}

function showAppContextMenu(clientX, clientY, headerTitle, items) {
  const menu = document.getElementById("appContextMenu");
  if (!menu) return;
  _CTX_MENU_ACTIONS = [];

  let html = "";
  if (headerTitle) {
    html += `<div class="ctx-menu-header">${escHtml(headerTitle)}</div>`;
  }
  items.forEach(it => {
    if (it.sep) {
      html += `<div class="ctx-menu-sep"></div>`;
      return;
    }
    const idx = _CTX_MENU_ACTIONS.length;
    _CTX_MENU_ACTIONS.push(it.onClick);
    html += `
      <button type="button" class="ctx-menu-item ${it.danger ? "danger" : ""}" onclick="runCtxMenuAction(${idx})">
        <span class="ctx-menu-icon">${it.icon || "•"}</span>
        <span>${escHtml(it.label)}</span>
      </button>
    `;
  });

  menu.innerHTML = html;
  menu.classList.add("open");

  // Clamp menu coordinates cleanly within window viewport
  const rect = menu.getBoundingClientRect();
  let x = clientX;
  let y = clientY;
  if (x + rect.width > window.innerWidth - 8) x = Math.max(8, window.innerWidth - rect.width - 8);
  if (y + rect.height > window.innerHeight - 8) y = Math.max(8, window.innerHeight - rect.height - 8);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
}

function runCtxMenuAction(idx) {
  hideAppContextMenu();
  const fn = _CTX_MENU_ACTIONS[idx];
  if (typeof fn === "function") fn();
}

(function initSoftwareContextMenu() {
  window.addEventListener("click", (e) => {
    if (!e.target.closest("#appContextMenu")) hideAppContextMenu();
  });
  window.addEventListener("resize", hideAppContextMenu);
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideAppContextMenu();
  });

  window.addEventListener("contextmenu", (e) => {
    e.preventDefault();

    // 1. Editable input / textarea -> clean software-styled Edit context menu (+ #07 AI Selection Polish for #b3Editor!)
    const editable = e.target.closest("input[type='text'], input[type='password'], input:not([type]), textarea");
    if (editable) {
      const sPos = editable.selectionStart || 0;
      const ePos = editable.selectionEnd || 0;
      const selStr = editable.value.substring(sPos, ePos);
      const editItems = [];
      if (editable.id === "b3Editor" && selStr.trim().length >= 2) {
        editItems.push(
          { icon: "✨", label: "AI 扩写环境与动作细节", onClick: () => openAiInlinePolishModal("expand", selStr, sPos, ePos) },
          { icon: "🖋️", label: "AI 润色成跑团小说体", onClick: () => openAiInlinePolishModal("novel", selStr, sPos, ePos) },
          { icon: "📝", label: "AI 精简提炼为设定摘要", onClick: () => openAiInlinePolishModal("concise", selStr, sPos, ePos) },
          { icon: "🔍", label: "AI 核查与世界书设定冲突", onClick: () => openAiInlinePolishModal("conflict", selStr, sPos, ePos) },
          { sep: true },
        );
      }
      editItems.push(
        {
          icon: "📋",
          label: "复制选中内容",
          onClick: () => {
            if (selStr) navigator.clipboard.writeText(selStr);
          },
        },
        {
          icon: "✂️",
          label: "剪切",
          onClick: () => {
            if (selStr && !editable.readOnly) {
              navigator.clipboard.writeText(selStr);
              editable.setRangeText("", sPos, ePos, "end");
              editable.dispatchEvent(new Event("input", { bubbles: true }));
            }
          },
        },
        {
          icon: "📥",
          label: "粘贴文本",
          onClick: async () => {
            try {
              const txt = await navigator.clipboard.readText();
              if (txt && !editable.readOnly) {
                editable.setRangeText(txt, sPos, ePos, "end");
                editable.dispatchEvent(new Event("input", { bubbles: true }));
              }
            } catch (_err) {}
          },
        },
        { sep: true },
        {
          icon: "▣",
          label: "全选",
          onClick: () => { editable.focus(); editable.select(); },
        },
      );
      showAppContextMenu(e.clientX, e.clientY, editable.id === "b3Editor" && selStr.trim() ? "AI 选区润色与编辑" : "编辑操作", editItems);
      return;
    }

    // 1.5 Block 1 Chat Message Bubble (`#17` Set Session Progress Bookmark)
    const msgEl = e.target.closest("[data-ctx-kind='b1-chat-msg']");
    if (msgEl) {
      const mid = msgEl.dataset.msgId;
      const mtime = msgEl.dataset.msgTime || "";
      const msender = msgEl.dataset.msgSender || "";
      const mprev = msgEl.dataset.msgPreview || "";
      const selTxtMsg = (window.getSelection && window.getSelection().toString()) || "";
      const msgItems = [
        {
          icon: "📍",
          label: "设为本群带团进度书签（下次一键定位）",
          onClick: () => setChatBookmark(STATE.activeSession?.chat_id, mid, mtime, msender, mprev),
        },
        {
          icon: "📋",
          label: selTxtMsg.trim() ? "复制选中文字" : "复制此条发言",
          onClick: () => navigator.clipboard.writeText(selTxtMsg.trim() || `${msender}: ${mprev}`).then(() => showToast("已复制发言")),
        },
        {
          icon: "📝",
          label: "引用此条台词插入写作区",
          onClick: async () => {
            await switchBlock("block3");
            if (!STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly) {
              insertRawTextIntoB3Editor(`\n> **${msender}**（${mtime}）：${mprev}\n`);
              showToast("已引用台词至当前写作文档");
            }
          },
        },
      ];
      showAppContextMenu(e.clientX, e.clientY, `${msender} · ${mtime.split(" ")[1] || mtime}`, msgItems);
      return;
    }

    // 1.6 Block 1 Gallery Image Card (`#13` Insert into Document / Save to Worldbook Assets / Copy File)
    const galEl = e.target.closest("[data-ctx-kind='b1-gallery-img']");
    if (galEl) {
      const lp = galEl.dataset.localPath;
      const sender = galEl.dataset.sender || "群图";
      const srcUrl = `/api/local-image?path=${encodeURIComponent(lp)}`;
      showAppContextMenu(e.clientX, e.clientY, `群图（来自 ${sender}）`, [
        { icon: "📝", label: "存入素材库并插入当前写作文档", onClick: () => batchGalleryAction("to_assets", lp, true) },
        { icon: "📁", label: "存入世界书本地素材库 (assets/)", onClick: () => batchGalleryAction("to_assets", lp, false) },
        { icon: "📋", label: "复制图片文件实体（可直粘发群）", onClick: () => batchGalleryAction("copy_clipboard", lp, false) },
        { sep: true },
        { icon: "🔍", label: "放大查看原图", onClick: () => openLightbox(srcUrl) },
      ]);
      return;
    }

    // 2. Writing Category Item (`.cat-item` in Block 3)
    const catEl = e.target.closest("[data-ctx-kind='b3-category']");
    if (catEl) {
      const catId = catEl.dataset.catId;
      const catLabel = catEl.dataset.catLabel || catId;
      const catIcon = catEl.dataset.catIcon || "";
      const isBuiltin = catEl.dataset.catBuiltin === "1";
      const items = [
        {
          icon: "🔄",
          label: "刷新",
          onClick: async () => { await loadWorkspaceTree(); showToast("已刷新写作栏目与目录树"); },
        },
        {
          icon: "✏️",
          label: "编辑栏目名称",
          onClick: () => openEditCategoryModal(catId, catLabel),
        },
        {
          icon: "➕",
          label: "增加新的栏目",
          onClick: () => openAddCategoryModal(),
        },
        {
          icon: "🖼️",
          label: "设置栏目图标",
          onClick: () => openIconLibraryModal({ type: "category", id: catId, label: `栏目「${catLabel}」`, hasIcon: Boolean(catIcon) }),
        },
      ];
      if (catIcon) {
        items.push({
          icon: "🧹",
          label: "清除栏目自定义图标",
          onClick: () => setTargetCustomIconFile("category", catId, "", `栏目「${catLabel}」`),
        });
      }
      items.push({ sep: true });
      items.push({
        icon: "🗂️",
        label: "打开图标库",
        onClick: () => openIconLibraryModal({ type: "category", id: catId, label: `栏目「${catLabel}」`, hasIcon: Boolean(catIcon) }),
      });
      if (!isBuiltin) {
        items.push({ sep: true });
        items.push({
          icon: "🗑️",
          label: "删除此自定义栏目",
          danger: true,
          onClick: () => deleteCustomCategory(catId, catLabel),
        });
      }
      showAppContextMenu(e.clientX, e.clientY, `栏目：${catLabel}`, items);
      return;
    }

    // 3. Blank area of `#b3ModuleTabs`
    if (e.target.closest("[data-ctx-kind='b3-cats-area']")) {
      const curCat = STATE.workspaceModules.find(m => m.id === STATE.currentModule);
      const curLabel = curCat ? curCat.label : STATE.currentModule;
      showAppContextMenu(e.clientX, e.clientY, "写作栏目管理", [
        { icon: "🔄", label: "刷新", onClick: async () => { await loadWorkspaceTree(); showToast("已刷新栏目列表"); } },
        { icon: "✏️", label: `编辑当前栏目名称 (${curLabel})`, onClick: () => openEditCategoryModal(STATE.currentModule, curLabel) },
        { icon: "➕", label: "增加新的栏目", onClick: () => openAddCategoryModal() },
        { icon: "🖼️", label: `设置当前栏目图标`, onClick: () => openIconLibraryModal({ type: "category", id: STATE.currentModule, label: `栏目「${curLabel}」` }) },
        { sep: true },
        { icon: "🗂️", label: "打开本地「图标库」文件夹", onClick: () => openLocalIconLibraryFolder() },
      ]);
      return;
    }

    // 4. Folder Row (`.folder-row` in Block 3)
    const folderEl = e.target.closest("[data-ctx-kind='b3-folder']");
    if (folderEl) {
      const fRel = folderEl.dataset.folderRel;
      const fName = folderEl.dataset.folderName || fRel;
      const fIcon = folderEl.dataset.folderIcon || "";
      const isProtFolder = _PROTECTED_B3_FOLDERS.has(fRel);
      const totalSel = getB3MultiTotalCount();
      const items = [];
      if (STATE.b3MultiMode && totalSel > 0) {
        items.push(
          { icon: "🗑️", label: `批量删除已选 (${totalSel} 项)`, danger: true, onClick: () => batchDeleteB3Selected() },
          { icon: "✖️", label: "退出多选模式", onClick: () => exitB3MultiSelectMode() },
          { sep: true },
        );
      }
      items.push(
        { icon: "📄", label: "在此新建文档", onClick: () => openCreateDocModal(fRel) },
        { icon: "📁", label: "在此新建子文件夹", onClick: () => openCreateFolderModal(fRel) },
        { icon: "☑️", label: "多选此文件夹内全部文档", onClick: () => selectAllFilesInB3Folder(fRel) },
      );
      if (!isProtFolder) {
        const isFldSel = STATE.b3MultiSelectedFolders.has(fRel);
        items.push({
          icon: isFldSel ? "⬜" : "☑️",
          label: isFldSel ? "从多选列表中移除此文件夹" : "勾选此文件夹（加入多选批量删除）",
          onClick: () => {
            if (isFldSel) {
              STATE.b3MultiSelectedFolders.delete(fRel);
              renderB3Sidebar();
            } else {
              toggleB3MultiSelectMode("", fRel);
            }
          },
        });
      }
      items.push(
        { sep: true },
        {
          icon: "🖼️",
          label: "设置文件夹图标",
          onClick: () => openIconLibraryModal({ type: "folder", id: fRel, label: `文件夹「${fName}」`, hasIcon: Boolean(fIcon) }),
        },
      );
      if (fIcon) {
        items.push({
          icon: "🧹",
          label: "恢复默认文件夹图标",
          onClick: () => setTargetCustomIconFile("folder", fRel, "", `文件夹「${fName}」`),
        });
      }
      items.push(
        { icon: "✏️", label: "重命名文件夹", onClick: () => openRenameFolderModal(fRel, fName) },
        { icon: "🔄", label: "刷新", onClick: async () => { await loadWorkspaceTree(); showToast("已刷新目录树"); } },
        { icon: "📂", label: "在资源管理器中打开", onClick: () => openExternalPath(fRel) },
        { sep: true },
        { icon: "🗑️", label: "删除文件夹", danger: true, onClick: () => deleteWorkspaceFolder(fRel) },
      );
      showAppContextMenu(e.clientX, e.clientY, STATE.b3MultiMode && totalSel > 0 ? `文件夹：${fName}（已选 ${totalSel} 项）` : `文件夹：${fName}`, items);
      return;
    }

    // 5. Document File Row (`.file-row` in Block 3)
    const fileEl = e.target.closest("[data-ctx-kind='b3-file']");
    if (fileEl) {
      const fileRel = fileEl.dataset.fileRel;
      const fileName = fileEl.dataset.fileName || fileRel;
      const isThisChecked = STATE.b3MultiSelectedFiles.has(fileRel);
      const totalSel = getB3MultiTotalCount();

      if (STATE.b3MultiMode && isThisChecked && totalSel > 0) {
        showAppContextMenu(e.clientX, e.clientY, `已多选 ${totalSel} 项`, [
          { icon: "🗑️", label: `批量删除已选 (${totalSel} 项)`, danger: true, onClick: () => batchDeleteB3Selected() },
          { icon: "🤖", label: `批量挂载已选文档至 AI (${STATE.b3MultiSelectedFiles.size} 篇)`, onClick: () => batchMountB3SelectedToAi() },
          { sep: true },
          { icon: "☑️", label: "全选 / 取消全选当前列表文档", onClick: () => toggleB3SelectAllVisible() },
          { icon: "📖", label: `单独打开「${fileName}」`, onClick: () => openWorkspaceDoc(fileRel) },
          { icon: "✖️", label: "退出多选模式", onClick: () => exitB3MultiSelectMode() },
        ]);
        return;
      }

      const fileItems = [
        { icon: "📖", label: "打开文档", onClick: () => openWorkspaceDoc(fileRel) },
        {
          icon: "☑️",
          label: STATE.b3MultiMode ? "勾选此文档加入多选" : "多选文档 / 批量删除",
          onClick: () => toggleB3MultiSelectMode(fileRel, ""),
        },
      ];
      if (STATE.b3MultiMode && totalSel > 0) {
        fileItems.push({
          icon: "🗑️",
          label: `批量删除当前已选 (${totalSel} 项)`,
          danger: true,
          onClick: () => batchDeleteB3Selected(),
        });
      }
      const isMounted = STATE.checkedWorkspacePaths.has(fileRel);
      fileItems.push(
        {
          icon: "🤖",
          label: isMounted ? "从右侧 AI 取消挂载此文档" : "勾选挂载至右侧 AI 讨论",
          onClick: () => {
            if (isMounted) STATE.checkedWorkspacePaths.delete(fileRel);
            else STATE.checkedWorkspacePaths.add(fileRel);
            renderB4LoreQuickList();
            updateComposerMountHint();
            showToast(isMounted ? "已从 AI 取消挂载" : "🤖 已挂载至右侧 AI 讨论上下文");
          },
        },
        { icon: "🔄", label: "刷新", onClick: async () => { await loadWorkspaceTree(); showToast("已刷新列表"); } },
        { icon: "📂", label: "在资源管理器中定位", onClick: () => openExternalPath(fileRel) },
        { sep: true },
        {
          icon: "🗑️",
          label: "删除文档",
          danger: true,
          onClick: async () => {
            if (!confirm(`确定删除文档「${fileName}」吗？`)) return;
            await fetch(`/api/workspace/file?path=${encodeURIComponent(fileRel)}`, { method: "DELETE" });
            STATE.b3MultiSelectedFiles.delete(fileRel);
            STATE.checkedWorkspacePaths.delete(fileRel);
            if (STATE.currentDocPath === fileRel) {
              resetB3EditorAfterDelete();
            }
            await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
            showToast("已删除文档");
          },
        },
      );
      showAppContextMenu(e.clientX, e.clientY, `文档：${fileName}`, fileItems);
      return;
    }

    // 6. Blank area inside Block 3 sidebar / file list
    if (e.target.closest(".b3-sidebar")) {
      const totalSel = getB3MultiTotalCount();
      const blankItems = [
        { icon: "🔄", label: "刷新", onClick: async () => { await loadWorkspaceTree(); showToast("已刷新写作目录"); } },
        { icon: "📄", label: "新建文档", onClick: () => openCreateDocModal() },
        { icon: "📁", label: "新建文件夹", onClick: () => openCreateFolderModal() },
        {
          icon: STATE.b3MultiMode ? "✖️" : "☑️",
          label: STATE.b3MultiMode ? "退出多选模式" : "开启多选 / 批量删除",
          onClick: () => toggleB3MultiSelectMode(),
        },
      ];
      if (STATE.b3MultiMode && totalSel > 0) {
        blankItems.push({
          icon: "🗑️",
          label: `批量删除已选 (${totalSel} 项)`,
          danger: true,
          onClick: () => batchDeleteB3Selected(),
        });
      }
      blankItems.push(
        { icon: "➕", label: "增加新的栏目", onClick: () => openAddCategoryModal() },
        { sep: true },
        { icon: "🗂️", label: "图标库管理", onClick: () => openIconLibraryModal({ type: "library_only", id: "", label: "本地图标库" }) },
      );
      showAppContextMenu(e.clientX, e.clientY, "写作空间目录", blankItems);
      return;
    }

    // 7. Top-left App Icon (`#appLogoBox`)
    if (e.target.closest("[data-ctx-kind='app-logo']")) {
      showAppContextMenu(e.clientX, e.clientY, "软件图标设置", [
        {
          icon: "🖼️",
          label: "选择新图片更换图标",
          onClick: () => triggerIconUploadForTarget({ type: "app", id: "app", label: "软件主图标（同步快捷方式与任务栏）" }),
        },
        {
          icon: "🗂️",
          label: "从「图标库」选用图标",
          onClick: () => openIconLibraryModal({ type: "app", id: "app", label: "软件主图标（同步快捷方式与任务栏）" }),
        },
        {
          icon: "📂",
          label: "打开本地「图标库」文件夹",
          onClick: () => openLocalIconLibraryFolder(),
        },
      ]);
      return;
    }

    // 7.5 QQ Group / Personal Chat Row (`.qq-group-row` in Block 1)
    const qqRow = e.target.closest("[data-ctx-kind='qq-chat-row']");
    if (qqRow) {
      const cid = qqRow.dataset.chatId;
      const cname = qqRow.dataset.chatName || cid;
      const isGrp = qqRow.dataset.isGroup === "1";
      const isPinned = qqRow.dataset.pinned === "1";
      const syncMin = Number(qqRow.dataset.syncMin || "0");
      const items = [
        {
          icon: isPinned ? "📍" : "📌",
          label: isPinned ? "取消置顶" : (isGrp ? "置顶此群聊" : "置顶此个人会话"),
          onClick: () => togglePinQQChat(cid, cname, isGrp, !isPinned),
        },
        {
          icon: "⏱️",
          label: syncMin > 0 ? `修改定时同步 (当前:${formatSyncIntervalShort(syncMin)})` : "设置定时自动同步 (上限48h)...",
          onClick: () => openAutoSyncModal(cid, cname, isGrp, syncMin),
        },
      ];
      if (syncMin > 0) {
        items.push({
          icon: "⏹️",
          label: "关闭定时自动同步",
          danger: true,
          onClick: () => removeAutoSyncSchedule(cid),
        });
      }
      items.push(
        { sep: true },
        {
          icon: "⚡",
          label: "立即提取此会话记录",
          onClick: async () => {
            STATE.selectedChats.clear();
            STATE.selectedChats.add(cid);
            renderGroupList();
            await fetchQQLog();
          },
        },
        {
          icon: "🔄",
          label: "刷新会话列表与头像缓存",
          onClick: async () => { await loadQQGroups(undefined, true); showToast("已刷新会话列表并重置头像/图片缓存"); },
        },
      );
      showAppContextMenu(e.clientX, e.clientY, `${isGrp ? "群聊" : "个人"}：${cname}`, items);
      return;
    }

    // 8. Default App-Wide Software Context Menu (suppresses ugly browser right-click everywhere!)
    const selTxt = (window.getSelection && window.getSelection().toString()) || "";
    const globalItems = [];
    if (selTxt.trim()) {
      const inB3Doc = Boolean(e.target.closest("#b3WysiwygEditor, #b3PreviewInner")) && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly;
      if (inB3Doc && selTxt.trim().length >= 2) {
        const fromWys = Boolean(e.target.closest("#b3WysiwygEditor")) && STATE.b3WysiwygActive && STATE.b3ViewMode === "edit";
        const curSelObj = window.getSelection ? window.getSelection() : null;
        const savedRange = (fromWys && curSelObj && curSelObj.rangeCount > 0) ? curSelObj.getRangeAt(0).cloneRange() : null;
        const launchPolishFromPreview = (pMode) => {
          if (STATE.b3WysiwygActive && STATE.b3ViewMode === "edit") {
            clearTimeout(STATE._mdTimer);
            syncWysiwygToEditor();
          }
          const fullSrc = document.getElementById("b3Editor").value;
          const cleanSel = selTxt.trim();
          const hitPos = fullSrc.indexOf(cleanSel);
          let sIdx = hitPos >= 0 ? hitPos : -1;
          let eIdx = hitPos >= 0 ? hitPos + cleanSel.length : -1;
          if (sIdx < 0) {
            const mapped = _locateRenderedTextInMarkdown(fullSrc, cleanSel);
            if (mapped) {
              sIdx = mapped.start;
              eIdx = mapped.end;
            } else {
              sIdx = fullSrc.length;
              eIdx = fullSrc.length;
            }
          }
          openAiInlinePolishModal(pMode, cleanSel, sIdx, eIdx, { fromWysiwyg: fromWys, wysRange: savedRange });
        };
        globalItems.push(
          { icon: "✨", label: "AI 扩写环境与动作细节", onClick: () => launchPolishFromPreview("expand") },
          { icon: "🖋️", label: "AI 润色成跑团小说体", onClick: () => launchPolishFromPreview("novel") },
          { icon: "📝", label: "AI 精简提炼为设定摘要", onClick: () => launchPolishFromPreview("concise") },
          { icon: "🔍", label: "AI 核查与世界书设定冲突", onClick: () => launchPolishFromPreview("conflict") },
          { sep: true },
        );
      }
      globalItems.push({
        icon: "📋",
        label: "复制选中文本",
        onClick: () => navigator.clipboard.writeText(selTxt).then(() => showToast("已复制选中文本")),
      });
      globalItems.push({ sep: true });
    }
    globalItems.push(
      {
        icon: "🔄",
        label: "刷新当前数据",
        onClick: async () => {
          await Promise.all([loadQQGroups(), loadWorkspaceTree(), loadUploads(), loadLogMountOptions()]);
          if (document.getElementById("blockAbout").classList.contains("active")) await loadAboutPanel();
          showToast("界面数据已刷新");
        },
      },
      {
        icon: "☁️",
        label: "导入云文档",
        onClick: () => openCloudDocModal(),
      },
      {
        icon: "🗂️",
        label: "打开图标库",
        onClick: () => openIconLibraryModal({ type: "library_only", id: "", label: "本地图标库" }),
      },
      {
        icon: "ⓘ",
        label: "关于《Trpg is all you need》",
        onClick: () => switchBlock("blockAbout"),
      },
    );
    showAppContextMenu(e.clientX, e.clientY, "Trpg is all you need", globalItems);
  });
})();

const OFFICIAL_GITHUB_REPO_URL = "https://github.com/Aerisfengling/Trpg-is-all-you-need";
const AUTO_UPDATE_INTERVAL_MS = 24 * 60 * 60 * 1000;
let _PENDING_UPDATE_INFO = null;
let _LAST_AUTO_UPDATE_CHECK_MS = 0;

function _parseSemverArr(v) {
  const clean = String(v || "").trim().replace(/^[vV]/, "").split("-")[0];
  const nums = (clean.match(/\d+/g) || []).map(n => parseInt(n, 10));
  while (nums.length < 3) nums.push(0);
  return nums.slice(0, 4);
}

function _isVersionGreater(vA, vB) {
  const a = _parseSemverArr(vA);
  const b = _parseSemverArr(vB);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const na = a[i] || 0, nb = b[i] || 0;
    if (na !== nb) return na > nb;
  }
  return false;
}

function openGithubUpdatePromptModal(upd) {
  if (!upd || !upd.has_update) return;
  _PENDING_UPDATE_INFO = upd;
  const latest = String(upd.latest_version || "").replace(/^[vV]/, "");
  const cur = String(upd.current_version || "").replace(/^[vV]/, "");
  const badge = document.getElementById("updModalVerBadge");
  if (badge) badge.textContent = `v${cur} → v${latest}`;
  const head = document.getElementById("updModalHeadline");
  if (head) {
    head.textContent = upd.release_title
      ? `发现新版本：${upd.release_title}，是否现在前往 GitHub 下载更新？`
      : `检测到官方 GitHub 发布了新版本 v${latest}（当前 v${cur}），是否前往下载更新？`;
  }
  const notesBox = document.getElementById("updModalNotesBox");
  if (notesBox) {
    const rawNotes = String(upd.release_notes || "").trim();
    notesBox.textContent = rawNotes || `最新版本 v${latest} 已在官方 GitHub Releases 发布，包含最新功能优化与问题修复。`;
  }
  const modal = document.getElementById("githubUpdatePromptModal");
  if (modal) modal.classList.add("open");
}

async function onGithubUpdatePromptChoice(acceptUpdate) {
  const modal = document.getElementById("githubUpdatePromptModal");
  if (modal) modal.classList.remove("open");
  const info = _PENDING_UPDATE_INFO;
  _PENDING_UPDATE_INFO = null;
  if (!info) return;
  const latest = String(info.latest_version || "").replace(/^[vV]/, "");

  if (acceptUpdate) {
    const targetUrl = info.release_url || `${OFFICIAL_GITHUB_REPO_URL}/releases/latest`;
    window.open(targetUrl, "_blank", "noopener");
    return;
  }

  // User clicked "否": remember this exact version so we won't auto-popup again until an even newer version (> latest) is released!
  if (latest) {
    try { localStorage.setItem("trpg_dismissed_update_ver", latest); } catch (_e) {}
    try {
      await fetch("/api/app/dismiss-update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: latest }),
      });
    } catch (_e) {}
    showToast(`已记住选择：在高于 v${latest} 的新版本发布前不再自动弹窗`);
  }
}

async function runAutoGithubUpdateCheck(source = "startup") {
  _LAST_AUTO_UPDATE_CHECK_MS = Date.now();
  try {
    const r = await fetch("/api/app/check-update?auto=1");
    const d = await r.json();
    if (!d || !d.ok || !d.has_update) return;
    const latest = String(d.latest_version || "").replace(/^[vV]/, "");
    let localDismissed = "";
    try { localDismissed = (localStorage.getItem("trpg_dismissed_update_ver") || "").replace(/^[vV]/, ""); } catch (_e) {}
    const serverDismissed = String(d.dismissed_update_version || "").replace(/^[vV]/, "");

    // Suppress automatic popup if either server settings or localStorage recorded "否" for >= this version
    if (localDismissed && !_isVersionGreater(latest, localDismissed)) return;
    if (serverDismissed && !_isVersionGreater(latest, serverDismissed)) return;
    if (d.should_popup === false) return;

    openGithubUpdatePromptModal(d);
  } catch (_e) {
    // Silent on offline / network unavailable during background auto-check
  }
}


// ==================== Global Studio Settings (`⚙ 设置`: Theme, Font Scale, Auto-Save, Tray, Backup, Custom Keywords) ====================
const _DEFAULT_STAT_KW = "HP, MP, SAN, IP, FP, PD, MD, AC, DC, STA, 生命, 体力, 魔力, 理智, 护甲, 精神, 灵力, 污染度, 压力, 希望, 恐惧";
const _DEFAULT_DICE_KW = "大成功, 大失败, 极难成功, 困难成功, 成功, 失败, 检定, 豁免, 先攻, 暗骰, Critical, Fumble, Hope, Fear";

function applyStudioSettingsToUI(st) {
  STATE.studioSettings = {
    auto_save_minutes: st.auto_save_minutes !== undefined ? Number(st.auto_save_minutes) : 2,
    close_to_minimize: Boolean(st.close_to_minimize),
    minimize_to_tray: Boolean(st.minimize_to_tray),
    theme_mode: st.theme_mode || "light",
    font_scale: st.font_scale || "normal",
    stat_keywords: st.stat_keywords !== undefined ? String(st.stat_keywords) : _DEFAULT_STAT_KW,
    dice_keywords: st.dice_keywords !== undefined ? String(st.dice_keywords) : _DEFAULT_DICE_KW,
  };
  document.documentElement.setAttribute("data-theme", STATE.studioSettings.theme_mode);
  document.documentElement.setAttribute("data-font-scale", STATE.studioSettings.font_scale);

  document.querySelectorAll("#settingsThemeGrid .theme-card").forEach(b => {
    b.classList.toggle("active", b.dataset.tmode === STATE.studioSettings.theme_mode);
  });
  document.querySelectorAll("#settingsFontScalePills .as-pill").forEach(b => {
    b.classList.toggle("active", b.dataset.fscale === STATE.studioSettings.font_scale);
  });
  document.querySelectorAll("#settingsAutoSavePills .as-pill").forEach(b => {
    b.classList.toggle("active", Number(b.dataset.asmin) === STATE.studioSettings.auto_save_minutes);
  });
  const ck = document.getElementById("cfgCloseToMinimize");
  if (ck) ck.checked = STATE.studioSettings.close_to_minimize;
  const ckTray = document.getElementById("cfgMinimizeToTray");
  if (ckTray) ckTray.checked = STATE.studioSettings.minimize_to_tray;
  const skEl = document.getElementById("cfgStatKeywords");
  if (skEl) skEl.value = STATE.studioSettings.stat_keywords;
  const dkEl = document.getElementById("cfgDiceKeywords");
  if (dkEl) dkEl.value = STATE.studioSettings.dice_keywords;

  restartAutoSaveTimer();
  if (typeof notifyActiveExtensionThemeChanged === "function") {
    notifyActiveExtensionThemeChanged(STATE.studioSettings.theme_mode);
  }
}

function restartAutoSaveTimer() {
  if (STATE._autoSaveTimer) {
    clearInterval(STATE._autoSaveTimer);
    STATE._autoSaveTimer = null;
  }
  const mins = Number(STATE.studioSettings.auto_save_minutes || 0);
  if (mins <= 0) return;
  STATE._autoSaveTimer = setInterval(() => {
    if (STATE.editorDirty && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly && STUDIO_BUS.isRoomLoaded("block3")) {
      saveCurrentDoc({ silent: true });
    }
  }, mins * 60 * 1000);
}

async function loadStudioSettings() {
  try {
    const r = await fetch("/api/app/settings");
    const d = await r.json();
    if (d.ok) applyStudioSettingsToUI(d);
  } catch (_e) {}
}

function openStudioSettingsModal() {
  applyStudioSettingsToUI(STATE.studioSettings);
  document.getElementById("studioSettingsModal").classList.add("open");
  loadExtensionsAndOptionalFeatures();
}

function closeStudioSettingsModal() {
  document.getElementById("studioSettingsModal")?.classList.remove("open");
}

async function selectStudioTheme(mode) {
  STATE.studioSettings.theme_mode = mode;
  applyStudioSettingsToUI(STATE.studioSettings);
  await saveStudioSettingsImmediate();
  if (STATE.activeSession && document.getElementById("block2").classList.contains("active")) {
    refreshB2Preview();
  }
}

async function selectStudioFontScale(scale) {
  STATE.studioSettings.font_scale = scale;
  applyStudioSettingsToUI(STATE.studioSettings);
  await saveStudioSettingsImmediate();
}

async function selectAutoSaveMinutes(mins) {
  STATE.studioSettings.auto_save_minutes = Number(mins);
  applyStudioSettingsToUI(STATE.studioSettings);
  await saveStudioSettingsImmediate();
  showToast(mins > 0 ? `已开启写作自动保存：每 ${mins} 分钟一次` : "已关闭写作自动保存");
}

function resetCustomRuleKeywords() {
  document.getElementById("cfgStatKeywords").value = _DEFAULT_STAT_KW;
  document.getElementById("cfgDiceKeywords").value = _DEFAULT_DICE_KW;
  saveStudioSettingsImmediate(true);
}

async function saveStudioSettingsImmediate(toastKeywords) {
  const ck = document.getElementById("cfgCloseToMinimize");
  if (ck) STATE.studioSettings.close_to_minimize = ck.checked;
  const ckTray = document.getElementById("cfgMinimizeToTray");
  if (ckTray) STATE.studioSettings.minimize_to_tray = ckTray.checked;
  const skEl = document.getElementById("cfgStatKeywords");
  if (skEl) STATE.studioSettings.stat_keywords = skEl.value.trim();
  const dkEl = document.getElementById("cfgDiceKeywords");
  if (dkEl) STATE.studioSettings.dice_keywords = dkEl.value.trim();
  try {
    const r = await fetch("/api/app/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(STATE.studioSettings),
    });
    const d = await r.json();
    if (d.ok) {
      applyStudioSettingsToUI(d);
      if (toastKeywords) showToast("✓ 自定义规则属性词与检定关键词已保存生效！");
    }
  } catch (_e) {}
}

// Pain point #21: Full Workspace & Config Backup (.zip) Export & Restore
function downloadFullBackupZip() {
  showToast("📦 正在打包全量世界书、归档 Log 与个性化配置...");
  window.open("/api/app/backup-export", "_blank");
}

async function handleRestoreBackupZip(files) {
  if (!files || !files.length) return;
  const f = files[0];
  document.getElementById("backupRestoreInput").value = "";
  if (!confirm(`确定导入备份包《${f.name}》吗？（将合并恢复世界书、归档 Log、图标库与配色设置，不会覆盖本机已绑定的 API Key）`)) return;
  const fd = new FormData();
  fd.append("file", f);
  showToast("📥 正在校验并恢复备份包...");
  const r = await fetch("/api/app/backup-restore", { method: "POST", body: fd });
  const d = await r.json();
  if (!d.ok) {
    showToast("恢复失败：" + d.error);
    return;
  }
  const refreshTasks = [loadStudioSettings(), loadWorkspaceTree(), loadUploads(), loadLogMountOptions()];
  if (typeof loadAppIconMeta === "function") refreshTasks.push(loadAppIconMeta());
  if (typeof loadExtensionsAndOptionalFeatures === "function") refreshTasks.push(loadExtensionsAndOptionalFeatures());
  await Promise.all(refreshTasks);
  showToast(`✓ 成功恢复 ${d.restored_files} 个文件！`);
}

function _locateRenderedTextInMarkdown(mdSrc, renderedNeedle) {
  const src = String(mdSrc || "");
  const needle = String(renderedNeedle || "").replace(/\s+/g, " ").trim();
  if (!src || !needle) return null;
  // Build a plain-text projection of Markdown with exact source start/end index per character
  const chars = [];
  const starts = [];
  const ends = [];
  let i = 0;
  while (i < src.length) {
    // Skip leading heading hashes / blockquote arrows at line start
    if (i === 0 || src[i - 1] === "\n") {
      const mLead = src.slice(i).match(/^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)/);
      if (mLead) {
        i += mLead[0].length;
        continue;
      }
    }
    // Wikilink [[target|alias]] or [[target]]
    if (src[i] === "[" && src[i + 1] === "[") {
      const closeIdx = src.indexOf("]]", i + 2);
      if (closeIdx > i + 2 && closeIdx - i < 120) {
        const inner = src.slice(i + 2, closeIdx);
        const bar = inner.indexOf("|");
        const disp = bar >= 0 ? inner.slice(bar + 1) : inner;
        for (let k = 0; k < disp.length; k++) {
          chars.push(disp[k]);
          starts.push(k === 0 ? i : i + 2 + (bar >= 0 ? bar + 1 : 0) + k);
          ends.push(k === disp.length - 1 ? closeIdx + 2 : i + 2 + (bar >= 0 ? bar + 1 : 0) + k + 1);
        }
        i = closeIdx + 2;
        continue;
      }
    }
    // Inline markdown emphasis / code / strike tokens (** __ ~~ * _ `)
    if (
      (src[i] === "*" && src[i + 1] === "*") ||
      (src[i] === "_" && src[i + 1] === "_") ||
      (src[i] === "~" && src[i + 1] === "~")
    ) {
      i += 2;
      continue;
    }
    if (src[i] === "*" || src[i] === "`") {
      i += 1;
      continue;
    }
    const ch = /\s/.test(src[i]) ? " " : src[i];
    if (ch === " " && chars.length && chars[chars.length - 1] === " ") {
      ends[ends.length - 1] = i + 1;
    } else {
      chars.push(ch);
      starts.push(i);
      ends.push(i + 1);
    }
    i += 1;
  }
  const plain = chars.join("");
  const pos = plain.indexOf(needle);
  if (pos < 0) return null;
  let sIdx = starts[pos];
  let eIdx = ends[pos + needle.length - 1];
  // Expand to include immediately wrapping or unpaired ** / ~~ / __ / * / ` delimiters so we never leave dangling markers
  for (const delim of ["**", "~~", "__", "*", "`"]) {
    const dl = delim.length;
    if (sIdx >= dl && src.slice(sIdx - dl, sIdx) === delim && src.slice(eIdx, eIdx + dl) === delim) {
      sIdx -= dl;
      eIdx += dl;
      continue;
    }
    const seg = src.slice(sIdx, eIdx);
    const count = seg.split(delim).length - 1;
    if (count % 2 === 1) {
      if (sIdx >= dl && src.slice(sIdx - dl, sIdx) === delim) {
        sIdx -= dl;
      } else if (src.slice(eIdx, eIdx + dl) === delim) {
        eIdx += dl;
      }
    }
  }
  return { start: sIdx, end: eIdx };
}

// Pain point #07: Selection AI Inline Expand / Novel-Polish / Concise / Conflict Check
async function openAiInlinePolishModal(mode, selectedText, selStart, selEnd, extraCtx) {
  const titles = {
    expand: "✨ AI 扩写环境渲染与动作细节",
    novel: "🖋️ AI 润色成跑团小说体",
    concise: "📝 AI 精简提炼为设定词条摘要",
    conflict: "🔍 AI 核查与当前挂载世界书设定冲突",
  };
  const prompts = {
    expand: `请保留原有事实与设定，为下面这段跑团草稿补充环境氛围、光影感官与角色神态细节（直接输出扩写后的正文，不要寒暄）：\n\n${selectedText}`,
    novel: `请将下面这段跑团口语/记录润色为文笔流畅、富有画面感的奇幻/悬疑小说叙事段落（直接输出润色后的正文，不要额外解释）：\n\n${selectedText}`,
    concise: `请将下面这段内容精炼为条理清晰、适合放入 Gm 世界书速查卡的要点摘要（直接输出结果）：\n\n${selectedText}`,
    conflict: `请结合已挂载的世界书设定与上下文，仔细核查下面这段草稿是否存在人名、战力、时间线或世界观设定前后矛盾之处，并给出修正建议：\n\n${selectedText}`,
  };
  STATE.inlinePolishCtx = {
    mode,
    selStart,
    selEnd,
    origText: selectedText,
    fromWysiwyg: Boolean(extraCtx && extraCtx.fromWysiwyg),
    wysRange: (extraCtx && extraCtx.wysRange) || null,
  };
  document.getElementById("aiPolishTitle").textContent = titles[mode] || "✨ AI 选区创作助手";
  document.getElementById("aiPolishOrigBox").textContent = selectedText;
  const resBox = document.getElementById("aiPolishResultBox");
  resBox.value = "";
  const stEl = document.getElementById("aiPolishStatus");
  stEl.textContent = "正在流式生成...";
  document.getElementById("aiPolishReplaceBtn").style.display = mode === "conflict" ? "none" : "inline-flex";
  document.getElementById("aiInlinePolishModal").classList.add("open");

  try {
    if (!STATE.currentDocIsRichHtml && STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") {
      syncWysiwygToEditor();
    }
    const resp = await fetch("/api/agy/chat-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: prompts[mode],
        mount_qq_log: false,
        selected_log_refs: [],
        mount_active_md: true,
        active_md_title: document.getElementById("b3DocPathInput").value.trim(),
        active_md_content: document.getElementById("b3Editor").value,
        upload_ids: Array.from(STATE.checkedUploads),
        workspace_paths: Array.from(STATE.checkedWorkspacePaths),
      }),
    });
    if (!resp.ok || !resp.body) {
      let errMsg = `请求失败 (HTTP ${resp.status})`;
      try {
        const errJson = await resp.json();
        if (errJson && errJson.error) errMsg = errJson.error;
      } catch (_je) {}
      stEl.textContent = "请求失败";
      resBox.value = errMsg;
      return;
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";
    let outTxt = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split(/\r?\n\r?\n/);
      buf = parts.pop() || "";
      for (const blk of parts) {
        const dl = blk.split(/\r?\n/).find(l => l.startsWith("data:"));
        if (!dl) continue;
        try {
          const ev = JSON.parse(dl.slice(5).trim());
          if (ev.type === "token") {
            outTxt += ev.text || "";
            resBox.value = unwrapOuterMarkdownFence(outTxt);
          } else if (ev.type === "done" && !outTxt && ev.full_text) {
            outTxt = ev.full_text;
            resBox.value = unwrapOuterMarkdownFence(outTxt);
          } else if (ev.type === "error") {
            resBox.value = "调用 AI 失败：" + (ev.message || "请先在右侧设置配置 AI 连接");
          }
        } catch (_e) {}
      }
    }
    stEl.textContent = "✓ 生成完毕";
  } catch (err) {
    stEl.textContent = "连接异常";
    resBox.value = "请求异常：" + err.message;
  }
}

function closeAiInlinePolishModal() {
  document.getElementById("aiInlinePolishModal")?.classList.remove("open");
  STATE.inlinePolishCtx = null;
}

function applyAiInlinePolish(how) {
  const ctx = STATE.inlinePolishCtx;
  const resultTxt = (document.getElementById("aiPolishResultBox").value || "").trim();
  if (!ctx || !resultTxt) {
    closeAiInlinePolishModal();
    return;
  }
  const ta = document.getElementById("b3Editor");
  const wys = document.getElementById("b3WysiwygEditor");
  let appliedViaWys = false;
  if (
    ctx.fromWysiwyg &&
    ctx.wysRange &&
    wys &&
    STATE.b3WysiwygActive &&
    STATE.b3ViewMode === "edit" &&
    wys.contains(ctx.wysRange.commonAncestorContainer)
  ) {
    try {
      const marker = `\u2063__TRPG_POLISH_${Date.now()}_${Math.random().toString(36).slice(2, 6)}__\u2063`;
      const rng = ctx.wysRange.cloneRange();
      if (how === "replace") {
        rng.deleteContents();
        rng.insertNode(document.createTextNode(marker));
      } else {
        rng.collapse(false);
        rng.insertNode(document.createTextNode(marker));
      }
      clearTimeout(STATE._mdTimer);
      syncWysiwygToEditor();
      if (ta.value.includes(marker)) {
        ta.value = ta.value.replace(marker, how === "replace" ? resultTxt : ("\n\n" + resultTxt));
        appliedViaWys = true;
      }
    } catch (_e) {
      appliedViaWys = false;
    }
  }
  if (!appliedViaWys) {
    if (how === "replace") {
      ta.value = ta.value.substring(0, ctx.selStart) + resultTxt + ta.value.substring(ctx.selEnd);
    } else {
      ta.value = ta.value.substring(0, ctx.selEnd) + "\n\n" + resultTxt + ta.value.substring(ctx.selEnd);
    }
  }
  if (STATE.b3WysiwygActive && STATE.b3ViewMode === "edit") syncEditorToWysiwyg();
  onEditorInput();
  closeAiInlinePolishModal();
  showToast(how === "replace" ? "✨ 已用 AI 润色文本替换选区！" : "✨ 已将 AI 结果插入原文下方！");
}

// Pain point #01: First-Run Environment Doctor & Custom QQNT DB Path Modal
async function openEnvDoctorModal() {
  document.getElementById("envDoctorModal").classList.add("open");
  const box = document.getElementById("envDoctorStatusCards");
  box.innerHTML = `<div style="padding:10px;color:var(--text-muted);font-size:12.5px;">正在体检本机环境...</div>`;
  try {
    const [qqR, aiR] = await Promise.all([fetch("/api/qq/status"), fetch("/api/agy/config")]);
    const qqD = await qqR.json();
    const aiD = await aiR.json();
    STATE.qqStatusInfo = qqD;
    document.getElementById("envCustomQqDbInput").value = qqD.custom_db_dir || "";

    const qqOk = Boolean(qqD.ok || qqD.uin);
    const aiOk = Boolean((aiD.provider === "antigravity_desktop" && aiD.ls_alive) || aiD.has_api_key || aiD.provider === "ollama_local");
    box.innerHTML = `
      <div style="padding:10px 12px;border-radius:9px;border:1px solid var(--border);background:var(--bg-sidebar);display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <div>
          <div style="font-size:13px;font-weight:700;color:${qqOk ? "var(--green)" : "var(--amber)"};">
            ${qqOk ? `✓ 本机 QQNT 数据库已连通（QQ: ${escHtml(String(qqD.uin || "已识别"))}）` : "⚠ 暂未在默认路径扫描到本机 QQNT 数据库"}
          </div>
          <div style="font-size:11.5px;color:var(--text-muted);margin-top:2px;">
            ${qqOk ? `路径：${escHtml(String(qqD.db_dir || "自动发现"))}` : escHtml(qqD.friendly_hint || "若你修改过 QQ 聊天文件保存位置，可在下方手动填入 nt_db 路径；不连 QQ 也可正常写世界书与用 AI")}
          </div>
        </div>
      </div>
      <div style="padding:10px 12px;border-radius:9px;border:1px solid var(--border);background:var(--bg-sidebar);display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <div>
          <div style="font-size:13px;font-weight:700;color:${aiOk ? "var(--green)" : "var(--qq-blue)"};">
            ${aiOk ? `✓ AI 副手已就绪（${escHtml(aiD.provider_label || aiD.provider)} · ${escHtml(aiD.model)}）` : "💡 AI 副手待连接（内置智谱 GLM 永久免费预设与网页版一键打包）"}
          </div>
          <div style="font-size:11.5px;color:var(--text-muted);margin-top:2px;">支持 12 款国内外平台卡片直连、本地 Ollama 离线推理或无 Key 打包去网页版 AI。</div>
        </div>
      </div>`;
  } catch (err) {
    box.innerHTML = `<div style="color:var(--red);font-size:12.5px;">体检读取失败：${escHtml(err.message)}</div>`;
  }
}

function closeEnvDoctorModal() {
  document.getElementById("envDoctorModal")?.classList.remove("open");
}

async function saveCustomQqDbPath() {
  const val = document.getElementById("envCustomQqDbInput").value.trim();
  const r = await fetch("/api/qq/db-path", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ db_dir: val }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("路径校验未通过：" + d.error);
    return;
  }
  await Promise.all([checkQQStatus(), loadQQGroups(), openEnvDoctorModal()]);
  showToast(d.uin ? `✓ 已成功连接 QQ ${d.uin} 数据库！` : "已更新数据库搜索目录");
}

async function createDesktopShortcutNow() {
  const r = await fetch("/api/app/create-shortcut", { method: "POST" });
  const d = await r.json();
  if (d.ok) showToast("🖥️ 已在桌面生成《Trpg is all you need》带专属图标的快捷方式！");
  else showToast("生成快捷方式失败：" + (d.error || ""));
}

// Pain point #26: Freely Draggable Floating GM Instant Secret Dice Roller Window
const _GM_DICE_POS_KEY = "trpg_gm_dice_pos_v1";

function clampGmDicePosition(leftPx, topPx) {
  const pop = document.getElementById("gmDicePopover");
  const w = (pop && pop.offsetWidth) || 292;
  const h = (pop && pop.offsetHeight) || 64;
  const maxL = Math.max(8, window.innerWidth - w - 8);
  const maxT = Math.max(8, window.innerHeight - h - 8);
  return {
    left: Math.min(maxL, Math.max(8, Math.round(leftPx))),
    top: Math.min(maxT, Math.max(8, Math.round(topPx))),
  };
}

function applySavedOrDefaultGmDicePosition() {
  const pop = document.getElementById("gmDicePopover");
  if (!pop) return;
  let targetL = 80;
  let targetT = Math.max(60, window.innerHeight - 360);
  try {
    const raw = localStorage.getItem(_GM_DICE_POS_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (typeof parsed.left === "number" && typeof parsed.top === "number") {
        targetL = parsed.left;
        targetT = parsed.top;
      }
    }
  } catch (_e) {}
  const clamped = clampGmDicePosition(targetL, targetT);
  pop.style.left = `${clamped.left}px`;
  pop.style.top = `${clamped.top}px`;
  pop.style.bottom = "auto";
  pop.style.right = "auto";
}

function resetGmDiceWindowPos() {
  const pop = document.getElementById("gmDicePopover");
  if (!pop) return;
  try { localStorage.removeItem(_GM_DICE_POS_KEY); } catch (_e) {}
  if (pop.classList.contains("folded")) toggleFoldGmDiceWindow(false);
  const clamped = clampGmDicePosition(80, Math.max(60, window.innerHeight - (pop.offsetHeight || 340) - 36));
  pop.style.left = `${clamped.left}px`;
  pop.style.top = `${clamped.top}px`;
  pop.style.bottom = "auto";
}

function toggleFoldGmDiceWindow(forceState) {
  const pop = document.getElementById("gmDicePopover");
  const body = document.getElementById("gmDiceBodyWrap");
  const btn = document.getElementById("gmDiceFoldBtn");
  if (!pop || !body) return;
  const wantFold = typeof forceState === "boolean" ? forceState : !pop.classList.contains("folded");
  pop.classList.toggle("folded", wantFold);
  body.style.display = wantFold ? "none" : "block";
  if (btn) btn.textContent = wantFold ? "▢" : "—";
  const rect = pop.getBoundingClientRect();
  const clamped = clampGmDicePosition(rect.left, rect.top);
  pop.style.left = `${clamped.left}px`;
  pop.style.top = `${clamped.top}px`;
}

function toggleGmDicePopover(ev) {
  if (ev) ev.stopPropagation();
  const pop = document.getElementById("gmDicePopover");
  if (!pop) return;
  const open = pop.style.display === "none";
  pop.style.display = open ? "block" : "none";
  const railBtn = document.getElementById("railDiceBtn");
  if (railBtn) railBtn.classList.toggle("active", open);
  if (open) {
    applySavedOrDefaultGmDicePosition();
  }
}

(function initDraggableGmDiceWindow() {
  let dragging = false;
  let offsetX = 0;
  let offsetY = 0;

  window.addEventListener("DOMContentLoaded", () => {
    const handle = document.getElementById("gmDiceDragHandle");
    const pop = document.getElementById("gmDicePopover");
    if (!handle || !pop) return;

    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      dragging = true;
      const rect = pop.getBoundingClientRect();
      offsetX = e.clientX - rect.left;
      offsetY = e.clientY - rect.top;
      pop.classList.add("dragging");
      try { handle.setPointerCapture(e.pointerId); } catch (_err) {}
      e.preventDefault();
    });

    handle.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const clamped = clampGmDicePosition(e.clientX - offsetX, e.clientY - offsetY);
      pop.style.left = `${clamped.left}px`;
      pop.style.top = `${clamped.top}px`;
      pop.style.bottom = "auto";
    });

    const finishDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      pop.classList.remove("dragging");
      try { handle.releasePointerCapture(e.pointerId); } catch (_err) {}
      const rect = pop.getBoundingClientRect();
      try {
        localStorage.setItem(_GM_DICE_POS_KEY, JSON.stringify({ left: Math.round(rect.left), top: Math.round(rect.top) }));
      } catch (_err) {}
    };

    handle.addEventListener("pointerup", finishDrag);
    handle.addEventListener("pointercancel", finishDrag);
    handle.addEventListener("dblclick", () => toggleFoldGmDiceWindow());
  });

  window.addEventListener("resize", () => {
    const pop = document.getElementById("gmDicePopover");
    if (!pop || pop.style.display === "none") return;
    const rect = pop.getBoundingClientRect();
    const clamped = clampGmDicePosition(rect.left, rect.top);
    pop.style.left = `${clamped.left}px`;
    pop.style.top = `${clamped.top}px`;
  });
})();

function recordGmDiceRoll(exprLabel, detailStr, totalStr) {
  const stamp = new Date().toTimeString().slice(0, 8);
  const line = `[暗骰 ${stamp}] ${exprLabel} = ${totalStr} (${detailStr})`;
  STATE.latestDiceText = `🎲 **【Gm暗骰】** \`${exprLabel}\` ➔ **${totalStr}** *(${detailStr})*`;
  STATE.diceHistory.unshift(line);
  if (STATE.diceHistory.length > 25) STATE.diceHistory.pop();
  document.getElementById("gmDiceLatestBanner").textContent = `${exprLabel} ➔ ${totalStr}  (${detailStr})`;
  document.getElementById("gmDiceHistoryList").innerHTML = STATE.diceHistory
    .map(h => `<div style="padding:3px 6px;border-radius:5px;background:var(--bg-sidebar);">${escHtml(h)}</div>`)
    .join("");
  if (typeof notifyActiveExtensionDiceRolled === "function") {
    notifyActiveExtensionDiceRolled({ expr: exprLabel, detail: detailStr, total: totalStr, time: stamp });
  }
}

function rollQuickGmDice(expr) {
  evalAndRecordDiceExpr(expr);
}

function rollCustomGmDice() {
  const expr = (document.getElementById("gmCustomDiceExpr").value || "").trim() || "1d20";
  evalAndRecordDiceExpr(expr);
}

function evalAndRecordDiceExpr(rawExpr) {
  const clean = String(rawExpr || "").replace(/\s+/g, "").toLowerCase();
  if (!clean) {
    showToast("请输入骰子表达式，例如：1d100、2d20kh1+5、3d6*2+4");
    return;
  }
  const termRe = /([+-]?)(?:(\d*)d(\d+)(?:(kh|kl|dh|dl|k)(\d+))?(?:([*/])(\d+))?|(\d+)(?:([*/])(\d+))?)/y;
  let pos = 0;
  let total = 0;
  const parts = [];
  let matchedAny = false;

  while (pos < clean.length) {
    termRe.lastIndex = pos;
    const m = termRe.exec(clean);
    if (!m || !m[0] || (pos > 0 && !m[1])) {
      showToast("表达式有误！支持：1d100、3d6+4、2d20kh1+5(优势)、2d20kl1(劣势)、2d6*2", 3600);
      return;
    }
    pos = termRe.lastIndex;
    matchedAny = true;
    const sign = m[1] === "-" ? -1 : 1;

    if (m[3] !== undefined) {
      const rawCnt = parseInt(m[2] || "1", 10);
      const rawFaces = parseInt(m[3], 10);
      if (!rawCnt || rawCnt < 1 || rawCnt > 100 || !rawFaces || rawFaces < 2 || rawFaces > 10000) {
        showToast("骰子数量范围 1~100，面数范围 2~10000");
        return;
      }
      const rolls = [];
      for (let i = 0; i < rawCnt; i++) rolls.push(Math.floor(Math.random() * rawFaces) + 1);

      let kept = rolls.slice();
      let keepNote = "";
      if (m[4]) {
        const mode = m[4] === "k" ? "kh" : m[4];
        const kNum = Math.min(rawCnt, Math.max(0, parseInt(m[5] || "1", 10)));
        const indexed = rolls.map((v, idx) => ({ v, idx }));
        if (mode === "kh") {
          const keepSet = new Set(indexed.slice().sort((a, b) => b.v - a.v).slice(0, kNum).map(x => x.idx));
          kept = rolls.filter((_, idx) => keepSet.has(idx));
          keepNote = `取高${kNum}`;
        } else if (mode === "kl") {
          const keepSet = new Set(indexed.slice().sort((a, b) => a.v - b.v).slice(0, kNum).map(x => x.idx));
          kept = rolls.filter((_, idx) => keepSet.has(idx));
          keepNote = `取低${kNum}`;
        } else if (mode === "dh") {
          const dropSet = new Set(indexed.slice().sort((a, b) => b.v - a.v).slice(0, kNum).map(x => x.idx));
          kept = rolls.filter((_, idx) => !dropSet.has(idx));
          keepNote = `去高${kNum}`;
        } else if (mode === "dl") {
          const dropSet = new Set(indexed.slice().sort((a, b) => a.v - b.v).slice(0, kNum).map(x => x.idx));
          kept = rolls.filter((_, idx) => !dropSet.has(idx));
          keepNote = `去低${kNum}`;
        }
      }

      let sub = kept.reduce((a, b) => a + b, 0);
      let mulNote = "";
      if (m[6]) {
        const factor = parseInt(m[7], 10);
        if (!factor || factor <= 0) {
          showToast("乘除系数必须为正整数");
          return;
        }
        sub = m[6] === "*" ? (sub * factor) : Math.floor(sub / factor);
        mulNote = `${m[6]}${factor}`;
      }
      total += sub * sign;
      const prefix = sign < 0 ? "-" : (parts.length ? "+" : "");
      const rollLabel = keepNote ? `[${rolls.join(",")}|${keepNote}➔${kept.join(",")}]` : `[${rolls.join(",")}]`;
      parts.push(`${prefix}${rollLabel}${mulNote}`);
    } else if (m[8] !== undefined) {
      let v = parseInt(m[8], 10) || 0;
      let mulNote = "";
      if (m[9]) {
        const factor = parseInt(m[10], 10);
        if (!factor || factor <= 0) {
          showToast("乘除系数必须为正整数");
          return;
        }
        v = m[9] === "*" ? (v * factor) : Math.floor(v / factor);
        mulNote = `${m[9]}${factor}`;
      }
      const signedV = v * sign;
      total += signedV;
      const prefix = signedV < 0 ? "-" : (parts.length ? "+" : "");
      parts.push(`${prefix}${Math.abs(signedV)}${mulNote ? `(${m[8]}${mulNote})` : ""}`);
    }
  }

  if (!matchedAny) {
    showToast("骰子表达式格式示例：1d100、3d6+4、2d20kh1+5");
    return;
  }
  recordGmDiceRoll(rawExpr.trim(), parts.join(""), String(total));
}

function rollDaggerheartDualD12() {
  const hope = Math.floor(Math.random() * 12) + 1;
  const fear = Math.floor(Math.random() * 12) + 1;
  const sum = hope + fear;
  let outcome = hope > fear ? `带【希望】(${sum})` : (fear > hope ? `带【恐惧】(${sum})` : `🌟 关键成功 (${sum})`);
  recordGmDiceRoll("希望/恐惧 2d12", `希望${hope} vs 恐惧${fear}`, outcome);
}

function clearGmDiceHistory() {
  STATE.diceHistory = [];
  STATE.latestDiceText = "";
  document.getElementById("gmDiceLatestBanner").textContent = "点击上方骰子即时暗投";
  document.getElementById("gmDiceHistoryList").innerHTML = "";
}

async function insertLatestDiceToEditor() {
  if (!STATE.latestDiceText) {
    showToast("请先投一次骰子");
    return;
  }
  await switchBlock("block3");
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    navigator.clipboard.writeText(STATE.latestDiceText);
    showToast("当前为只读视图，暗骰结果已复制到剪贴板");
    return;
  }
  insertRawTextIntoB3Editor("\n" + STATE.latestDiceText + "\n");
  showToast("🎲 已将暗骰结果插入当前写作文档！");
}

async function forceExitStudioWindow() {
  if (STATE.editorDirty && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly && STUDIO_BUS.isRoomLoaded("block3")) {
    await saveCurrentDoc({ silent: true });
  }
  await fetch("/api/app/window-action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "force_close" }),
  });
}


// ==================== [乐高开关 & 独立沙盒扩展仓总控] (对应 backend/extension_manager.py) ====================
STATE.optionalFeatures = { rail_search: true, rail_dice: true, rail_feedback: true };
STATE.installedExtensions = [];
STATE.activeExtensionId = "";

function applyOptionalFeatureSwitchesToRail(opt) {
  const cfg = Object.assign({ rail_search: true, rail_dice: true, rail_feedback: true }, opt || {});
  STATE.optionalFeatures = cfg;
  const searchBtn = document.getElementById("railSearchBtn");
  if (searchBtn) searchBtn.style.display = cfg.rail_search ? "" : "none";
  const diceBtn = document.getElementById("railDiceBtn");
  if (diceBtn) {
    diceBtn.style.display = cfg.rail_dice ? "" : "none";
    if (!cfg.rail_dice) {
      const pop = document.getElementById("gmDicePopover");
      if (pop) pop.style.display = "none";
    }
  }
  const fbBtn = document.getElementById("railFeedbackBtn");
  if (fbBtn) fbBtn.style.display = cfg.rail_feedback ? "" : "none";
}

function _renderExtensionIconHtml(ext, sizePx = 20) {
  if (ext && ext.icon_type === "image" && ext.icon_url) {
    return `<img src="${escHtml(ext.icon_url)}" alt="" style="width:${sizePx}px;height:${sizePx}px;border-radius:5px;object-fit:cover;display:block;flex-shrink:0;" />`;
  }
  if (ext && ext.icon_type === "glyph" && ext.icon) {
    const fs = Math.max(14, sizePx - 1);
    return `<span style="width:${sizePx}px;height:${sizePx}px;display:inline-flex;align-items:center;justify-content:center;font-size:${fs}px;line-height:1;flex-shrink:0;">${escHtml(ext.icon)}</span>`;
  }
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" style="width:${sizePx}px;height:${sizePx}px;flex-shrink:0;">
    <path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/>
    <line x1="7" y1="7" x2="7.01" y2="7"/>
  </svg>`;
}

function renderRailExtensionsSlot() {
  const slot = document.getElementById("railExtensionsSlot");
  if (!slot) return;
  const enabledExts = (STATE.installedExtensions || []).filter(x => x.enabled && x.compatible);
  const extViewActive = Boolean(document.getElementById("blockExtensionView")?.classList.contains("active"));
  slot.innerHTML = enabledExts.map(ext => {
    const bKey = `ext:${ext.id}`;
    const isActive = extViewActive && STATE.activeExtensionId === ext.id;
    return `
      <button type="button" class="rail-btn ${isActive ? "active" : ""}" data-ext-block="${escHtml(bKey)}" data-ext-id="${escHtml(ext.id)}"
        title="${escHtml(ext.name)} v${escHtml(ext.version)}（独立安全沙盒扩展）"
        onclick="openExtensionRoom(this.dataset.extId)">
        ${_renderExtensionIconHtml(ext, 20)}
        <span>${escHtml(ext.short_label || "扩展")}</span>
      </button>
    `;
  }).join("");
}

function renderExtensionBaySettingsUI(data) {
  const teleBox = document.getElementById("archRuntimeStatusBox");
  if (teleBox) {
    const wb = (data && data.worker_bay) || {};
    const rooms = STUDIO_BUS.getLoadedRoomsSummary();
    const guardTxt = wb.job_object_guarded ? "Win32 内核防孤儿守护已激活" : "进程超时守护已激活";
    const lastTxt = wb.last_task_name ? ` · 最近隔离任务: ${escHtml(wb.last_task_name)} (${wb.last_elapsed_ms || 0}ms)` : "";
    teleBox.innerHTML =
      `<div>🏠 <b>前端按需房间</b>：当前仅点亮 <span style="color:var(--qq-blue);font-weight:700;">${escHtml(rooms.join("、") || "核心底座")}</span>（未点开的板块占 0 内存）</div>` +
      `<div style="margin-top:3px;">⚙️ <b>后台独立小车间</b>：<span style="color:var(--green);font-weight:700;">${escHtml(wb.state_label || "空闲睡眠中")}</span> · ${guardTxt} · 已隔离完成 ${Number(wb.total_completed || 0)} 次重活${lastTxt}</div>`;
  }

  const optBox = document.getElementById("optionalFeaturesList");
  if (optBox && data && Array.isArray(data.optional_catalog)) {
    const curOpt = data.optional_features || STATE.optionalFeatures;
    optBox.innerHTML = data.optional_catalog.map(item => {
      const checked = curOpt[item.id] !== false;
      return `
        <label class="ext-card-row" style="cursor:pointer;">
          <div style="min-width:0;">
            <div style="font-size:12.5px;font-weight:700;color:var(--text-primary);">${escHtml(item.name)}</div>
            <div style="font-size:11px;color:var(--text-muted);">${escHtml(item.desc)}</div>
          </div>
          <input type="checkbox" data-feat-id="${escHtml(item.id)}" ${checked ? "checked" : ""} onchange="toggleOptionalStudioFeature(this.dataset.featId, this.checked)" style="width:16px;height:16px;accent-color:var(--qq-blue);flex-shrink:0;" />
        </label>
      `;
    }).join("");
  }

  const extList = document.getElementById("installedExtensionsList");
  if (extList) {
    const exts = (data && data.extensions) || STATE.installedExtensions || [];
    const slots = (data && data.official_slots) || [];
    const rowsHtml = [];

    exts.forEach(ext => {
      const compatWarn = !ext.compatible
        ? `<div style="font-size:11px;color:var(--red);margin-top:2px;">⚠️ ${escHtml(ext.compat_message || "版本不匹配")}</div>`
        : "";
      const storageTag = Number(ext.storage_kb || 0) > 0
        ? `<span class="ver-pill" style="font-size:10px;opacity:0.88;">💾 存档 ${ext.storage_kb} KB</span>`
        : "";
      rowsHtml.push(`
        <div class="ext-card-row">
          <div style="min-width:0;flex:1;display:flex;align-items:flex-start;gap:9px;">
            <div style="margin-top:2px;">${_renderExtensionIconHtml(ext, 22)}</div>
            <div style="min-width:0;flex:1;">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <b style="font-size:12.5px;color:var(--text-primary);">${escHtml(ext.name)}</b>
                <span class="ver-pill" style="font-size:10.5px;">v${escHtml(ext.version)} · ${ext.size_kb} KB</span>
                ${storageTag}
              </div>
              <div style="font-size:11px;color:var(--text-muted);margin-top:2px;">${escHtml(ext.description || "独立安全沙盒扩展模块")}</div>
              ${compatWarn}
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
            ${ext.enabled && ext.compatible ? `<button type="button" class="btn-action accent" style="height:26px;font-size:11.5px;padding:0 9px;" data-ext-id="${escHtml(ext.id)}" onclick="closeStudioSettingsModal();openExtensionRoom(this.dataset.extId)">打开</button>` : ""}
            <input type="checkbox" title="启用或停用此扩展模块" data-ext-id="${escHtml(ext.id)}" ${ext.enabled ? "checked" : ""} ${!ext.compatible ? "disabled" : ""} onchange="toggleInstalledExtension(this.dataset.extId, this.checked)" style="width:16px;height:16px;accent-color:var(--qq-blue);" />
            <button type="button" class="btn-ghost" style="height:26px;font-size:11.5px;color:var(--red);padding:0 6px;" data-ext-id="${escHtml(ext.id)}" data-ext-name="${escHtml(ext.name)}" onclick="uninstallExtensionModule(this.dataset.extId, this.dataset.extName)">卸载</button>
          </div>
        </div>
      `);
    });

    slots.forEach(sl => {
      if (exts.some(x => x.id === sl.slot_id)) return;
      rowsHtml.push(`
        <div class="ext-card-row" style="background:var(--bg-subtle);border-style:dashed;">
          <div style="min-width:0;flex:1;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <b style="font-size:12.5px;color:var(--text-secondary);">${escHtml(sl.name)}</b>
              <span class="env-chip ok" style="font-size:10.5px;">${escHtml(sl.badge)}</span>
            </div>
            <div style="font-size:11px;color:var(--text-muted);margin-top:2px;">${escHtml(sl.desc)}</div>
          </div>
        </div>
      `);
    });

    extList.innerHTML = rowsHtml.join("");
  }
}

async function loadExtensionsAndOptionalFeatures() {
  try {
    const r = await fetch("/api/app/extensions");
    const d = await r.json();
    if (!d.ok) return;
    STATE.installedExtensions = d.extensions || [];
    applyOptionalFeatureSwitchesToRail(d.optional_features);
    renderRailExtensionsSlot();
    renderExtensionBaySettingsUI(d);
  } catch (_e) {}
}

function openExtensionBayInSettings() {
  openStudioSettingsModal();
  const det = document.getElementById("settingsExtensionBayDetails");
  if (det) {
    det.open = true;
    setTimeout(() => det.scrollIntoView({ behavior: "smooth", block: "nearest" }), 60);
  }
}

async function toggleOptionalStudioFeature(featureId, enabled) {
  try {
    const r = await fetch("/api/app/extensions/optional-toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature_id: featureId, enabled: Boolean(enabled) }),
    });
    const d = await r.json();
    if (d.ok) {
      applyOptionalFeatureSwitchesToRail(d.optional_features);
      showToast(enabled ? "已开启侧栏快捷工具" : "已隐藏侧栏快捷工具（界面更精简）");
    }
  } catch (_e) {}
}

async function handleInstallExtensionZip(fileList) {
  if (!fileList || !fileList.length) return;
  const files = Array.from(fileList);
  showToast(files.length > 1 ? `正在批量校验并安装 ${files.length} 个扩展包...` : "正在校验扩展包安全性与版本兼容...");
  const installedList = [];
  const failedList = [];
  for (const f of files) {
    const fd = new FormData();
    fd.append("file", f, f.name);
    try {
      const r = await fetch("/api/app/extensions/install", { method: "POST", body: fd });
      const d = await r.json();
      if (!d.ok) {
        failedList.push(`${f.name}: ${d.error || "校验未通过"}`);
      } else {
        installedList.push(d.installed);
      }
    } catch (err) {
      failedList.push(`${f.name}: ${err.message}`);
    }
  }
  await loadExtensionsAndOptionalFeatures();
  const extViewActive = Boolean(document.getElementById("blockExtensionView")?.classList.contains("active"));
  if (extViewActive && STATE.activeExtensionId && installedList.some(x => x && x.id === STATE.activeExtensionId)) {
    reloadActiveExtensionSandbox();
  }
  if (files.length === 1) {
    if (failedList.length) {
      showToast("扩展包安装拦截：" + failedList[0].replace(/^[^:]+:\s*/, ""), 4800);
      return;
    }
    const inst = installedList[0];
    if (inst && inst.upgraded_from) {
      showToast(`🧩 已将「${inst.name}」从 v${inst.upgraded_from} 无损升级至 v${inst.version}（已保留原有存档）！`, 4200);
    } else if (inst) {
      showToast(`🧩 已安全安装扩展「${inst.name} v${inst.version}」，左侧栏已挂载入口！`, 3600);
    }
    return;
  }
  const okMsg = installedList.length ? `成功安装/升级 ${installedList.length} 个扩展` : "";
  const errMsg = failedList.length ? `拦截 ${failedList.length} 个（${failedList[0]}）` : "";
  showToast(`🧩 批量处理完成：${[okMsg, errMsg].filter(Boolean).join("；")}`, 4800);
}

async function toggleInstalledExtension(extId, enabled) {
  try {
    const r = await fetch("/api/app/extensions/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: extId, enabled: Boolean(enabled) }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("切换失败：" + d.error, 3800);
      await loadExtensionsAndOptionalFeatures();
      return;
    }
    if (!enabled && STATE.activeExtensionId === extId) {
      STATE.activeExtensionId = "";
      const frame = document.getElementById("extSandboxFrame");
      if (frame) {
        frame.src = "about:blank";
        frame.removeAttribute("src");
      }
      await switchBlock("block1");
    }
    await loadExtensionsAndOptionalFeatures();
    showToast(enabled ? "已启用扩展模块" : "已停用扩展模块（已释放沙盒资源）");
  } catch (_e) {}
}

async function uninstallExtensionModule(extId, extName) {
  const displayName = extName || extId;
  if (!confirm(`确定卸载扩展模块「${displayName}」吗？`)) return;

  let hasData = false;
  let storageKb = 0;
  let extraFolders = [];
  try {
    const pr = await fetch(`/api/app/extensions/${encodeURIComponent(extId)}/uninstall-preview`);
    const pd = await pr.json();
    if (pd && pd.ok) {
      hasData = Boolean(pd.has_storage);
      storageKb = Number(pd.storage_kb || 0);
      extraFolders = Array.isArray(pd.extra_folders) ? pd.extra_folders : [];
    }
  } catch (_e) {
    const extObj = (STATE.installedExtensions || []).find(x => x.id === extId);
    hasData = Boolean(extObj && Number(extObj.storage_kb || 0) > 0);
    storageKb = extObj ? Number(extObj.storage_kb || 0) : 0;
    extraFolders = (extObj && Array.isArray(extObj.extra_folder_items)) ? extObj.extra_folder_items : [];
  }

  let clearData = false;
  if (hasData) {
    clearData = confirm(
      `检测到「${displayName}」留有 ${storageKb} KB 本地存档。\n\n` +
      `点「确定」彻底清空该扩展存档；\n` +
      `点「取消」仅卸载程序并保留存档（方便日后重装继续用）。`
    );
  }

  let deleteExtraFolders = false;
  if (extraFolders.length > 0) {
    const folderLines = extraFolders.map(
      fd => `• ${fd.rel_path}（${fd.file_count || 0} 个文件 · ${fd.size_kb || 0} KB）`
    ).join("\n");
    deleteExtraFolders = confirm(
      `检测到插件「${displayName}」额外生成了以下 ${extraFolders.length} 个文件夹：\n\n` +
      `${folderLines}\n\n` +
      `是否一同删除这些文件夹及其内部所有文件？\n` +
      `点「确定」＝ 一同彻底删除上述文件夹与内部文件；\n` +
      `点「取消」＝ 仅卸载插件，保留这些文件夹与文件。`
    );
  }

  try {
    const qs = new URLSearchParams();
    if (clearData) qs.set("clear_data", "1");
    if (deleteExtraFolders) qs.set("delete_extra_folders", "1");
    const qStr = qs.toString() ? `?${qs.toString()}` : "";
    const r = await fetch(`/api/app/extensions/${encodeURIComponent(extId)}${qStr}`, { method: "DELETE" });
    const d = await r.json();
    if (!d.ok) {
      showToast("卸载失败：" + d.error);
      return;
    }
    if (STATE.activeExtensionId === extId) {
      STATE.activeExtensionId = "";
      const frame = document.getElementById("extSandboxFrame");
      if (frame) {
        frame.src = "about:blank";
        frame.removeAttribute("src");
      }
      await switchBlock("block1");
    }
    await loadExtensionsAndOptionalFeatures();
    if (deleteExtraFolders && Array.isArray(d.deleted_extra_folders) && d.deleted_extra_folders.length > 0) {
      if (typeof loadWorkspaceTree === "function") {
        try { await loadWorkspaceTree({ skipAutoOpen: true }); } catch (_e) {}
      }
    }
    const notes = [];
    if (clearData) notes.push("已清空存档");
    if (deleteExtraFolders && d.deleted_extra_folders && d.deleted_extra_folders.length) {
      notes.push(`已一并清理 ${d.deleted_extra_folders.length} 个插件文件夹`);
    }
    showToast(notes.length ? `已卸载「${displayName}」（${notes.join("、")}）` : `已卸载扩展模块「${displayName}」`);
  } catch (_e) {}
}

async function openExtensionRoom(extId) {
  const ext = (STATE.installedExtensions || []).find(x => x.id === extId && x.enabled && x.compatible);
  if (!ext) {
    showToast("该扩展未启用或版本不兼容");
    return;
  }
  await switchBlock(`ext:${ext.id}`);
  document.getElementById("extActiveTitle").textContent = ext.name;
  document.getElementById("extActiveVer").textContent = `v${ext.version} · 独立无同源安全沙盒`;
  const frame = document.getElementById("extSandboxFrame");
  if (STATE.activeExtensionId !== ext.id || !frame.getAttribute("src")) {
    STATE.activeExtensionId = ext.id;
    frame.src = `${ext.sandbox_url}?v=${Date.now()}`;
  }
}

function reloadActiveExtensionSandbox() {
  if (!STATE.activeExtensionId) return;
  const ext = (STATE.installedExtensions || []).find(x => x.id === STATE.activeExtensionId);
  const frame = document.getElementById("extSandboxFrame");
  if (ext && frame) {
    frame.src = `${ext.sandbox_url}?v=${Date.now()}`;
    showToast(`已重载扩展模块「${ext.name}」`);
  }
}

async function _buildSanitizedReplayBridgePayload(opts = {}) {
  const offset = Math.max(0, Number(opts.offset || 0) || 0);
  const limit = Math.max(1, Math.min(5000, Number(opts.limit || 1500) || 1500));
  const r = await fetch(`/api/app/extensions/replay-snapshot?offset=${offset}&limit=${limit}`);
  const d = await r.json();
  return {
    theme_mode: STATE.studioSettings?.theme_mode || "light",
    speaker_colors: STATE.speakerColors || {},
    session: d.ok ? d : { loaded: false, total_lines: 0, offset: 0, limit: 0, has_more: false, next_offset: 0, lines: [], character_states: [] },
  };
}

function notifyActiveExtensionThemeChanged(themeMode) {
  const extView = document.getElementById("blockExtensionView");
  const frame = document.getElementById("extSandboxFrame");
  if (!STATE.activeExtensionId || !extView || !extView.classList.contains("active") || !frame || !frame.contentWindow) return;
  frame.contentWindow.postMessage({ type: "TRPG_THEME_CHANGED", payload: { theme_mode: themeMode || "light" } }, "*");
}

function notifyActiveExtensionDiceRolled(rollPayload) {
  const extView = document.getElementById("blockExtensionView");
  const frame = document.getElementById("extSandboxFrame");
  if (!STATE.activeExtensionId || !extView || !extView.classList.contains("active") || !frame || !frame.contentWindow) return;
  frame.contentWindow.postMessage({ type: "TRPG_DICE_ROLLED", payload: rollPayload }, "*");
}

async function pushReplayContextToActiveExtension() {
  const frame = document.getElementById("extSandboxFrame");
  if (!STATE.activeExtensionId || !frame || !frame.contentWindow) {
    showToast("当前没有正在运行的扩展模块");
    return;
  }
  const snap = await _buildSanitizedReplayBridgePayload();
  frame.contentWindow.postMessage({ type: "TRPG_STUDIO_SNAPSHOT", payload: snap }, "*");
  showToast("📤 已向沙盒扩展投递最新跑团对白与血条快照");
}

const _EXT_RATE_LAST_MS = Object.create(null);
function _allowExtActionRate(extId, bucket, minIntervalMs) {
  const key = `${extId}::${bucket}`;
  const now = Date.now();
  const prev = _EXT_RATE_LAST_MS[key] || 0;
  if (now - prev < minIntervalMs) return false;
  _EXT_RATE_LAST_MS[key] = now;
  return true;
}

const _SAFE_EXT_DOWNLOAD_EXTS = new Set([".json", ".md", ".txt", ".csv", ".srt", ".ass", ".vtt", ".xml", ".yaml", ".yml"]);
const _WIN_RESERVED_FILENAME_RE = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;
const _EXT_BRIDGE_CAPABILITIES = [
  "get_capabilities",
  "get_replay_snapshot",
  "get_theme",
  "toast",
  "storage_get",
  "storage_set",
  "read_package_text",
  "copy_text",
  "download_file",
  "save_markdown_draft",
];

function _sanitizeExtOutputFilename(rawName, defaultBase, fallbackExt) {
  let cleaned = String(rawName || "")
    .replace(/[<>:"/\\|?*\x00-\x1f]+/g, "_")
    .replace(/^\.+/, "")
    .replace(/[ .]+$/g, "")
    .trim()
    .slice(0, 80);
  if (!cleaned) cleaned = defaultBase + fallbackExt;
  const stem = cleaned.split(".")[0];
  if (_WIN_RESERVED_FILENAME_RE.test(stem)) {
    cleaned = "_" + cleaned;
  }
  return cleaned;
}

function _buildUniqueDraftRelPath(fname) {
  const baseRel = `drafts/${fname}`;
  const mods = Array.isArray(STATE.workspaceModules) ? STATE.workspaceModules : [];
  const draftMod = mods.find(m => m && m.id === "drafts");
  const existingFiles = (draftMod && Array.isArray(draftMod.files)) ? draftMod.files : [];
  const exists = existingFiles.some(f => f && String(f.rel_path || "").toLowerCase() === baseRel.toLowerCase());
  if (!exists) return { relPath: baseRel, renamed: false };
  const now = new Date();
  const pad = n => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const dot = fname.lastIndexOf(".");
  const stem = dot > 0 ? fname.slice(0, dot) : fname;
  const ext = dot > 0 ? fname.slice(dot) : ".md";
  return { relPath: `drafts/${stem.slice(0, 62)}_${stamp}${ext}`, renamed: true };
}

async function _copyTextWithFallback(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_e) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return Boolean(ok);
  } catch (_e) {
    return false;
  }
}

// Strict controlled `postMessage` broker for opaque-origin sandboxed extensions (active view only + rate limits + user consent!)
window.addEventListener("message", async (ev) => {
  const extView = document.getElementById("blockExtensionView");
  if (!extView || !extView.classList.contains("active")) return;
  const frame = document.getElementById("extSandboxFrame");
  if (!frame || !frame.contentWindow || ev.source !== frame.contentWindow) return;
  const extId = String(STATE.activeExtensionId || "").trim();
  if (!extId) return;
  const msg = ev.data;
  if (!msg || typeof msg !== "object" || msg.type !== "TRPG_EXT_REQUEST") return;
  const expectedSource = ev.source;
  const reqId = String(msg.reqId || "");
  const action = String(msg.action || "");
  const reply = (ok, extra = {}) => {
    const curView = document.getElementById("blockExtensionView");
    const curFrame = document.getElementById("extSandboxFrame");
    if (
      STATE.activeExtensionId === extId &&
      curView && curView.classList.contains("active") &&
      curFrame && curFrame.contentWindow && curFrame.contentWindow === expectedSource
    ) {
      curFrame.contentWindow.postMessage({ type: "TRPG_EXT_RESPONSE", reqId, ok: Boolean(ok), ...extra }, "*");
    }
  };

  if (action === "get_capabilities") {
    reply(true, { payload: { bridge_version: "1.1", ext_id: extId, actions: _EXT_BRIDGE_CAPABILITIES } });
  } else if (action === "get_replay_snapshot") {
    const snap = await _buildSanitizedReplayBridgePayload({ offset: msg.offset, limit: msg.limit });
    reply(true, { payload: snap });
  } else if (action === "get_theme") {
    reply(true, { payload: { theme_mode: STATE.studioSettings?.theme_mode || "light" } });
  } else if (action === "toast" && typeof msg.text === "string") {
    if (!_allowExtActionRate(extId, "toast", 400)) {
      reply(false, { error: "提示弹窗过于频繁，请稍后再试" });
      return;
    }
    showToast(`🧩 [${extId}] ${msg.text.slice(0, 80)}`);
    reply(true);
  } else if (action === "storage_get") {
    try {
      const keysArr = Array.isArray(msg.keys) ? msg.keys.map(k => String(k || "").trim()).filter(Boolean) : [];
      const q = keysArr.length ? `?keys=${encodeURIComponent(keysArr.join(","))}` : "";
      const r = await fetch(`/api/app/extensions/${encodeURIComponent(extId)}/storage${q}`);
      const d = await r.json();
      if (!d.ok) reply(false, { error: d.error || "读取存档失败" });
      else reply(true, { payload: d.data || {} });
    } catch (err) {
      reply(false, { error: err.message });
    }
  } else if (action === "storage_set") {
    if (!_allowExtActionRate(extId, "storage_set", 220)) {
      reply(false, { error: "存档写入过于频繁，请稍候" });
      return;
    }
    try {
      const r = await fetch(`/api/app/extensions/${encodeURIComponent(extId)}/storage`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: msg.mode || "merge",
          data: msg.data,
          keys: Array.isArray(msg.keys) ? msg.keys : undefined,
        }),
      });
      const d = await r.json();
      if (!d.ok) reply(false, { error: d.error || "保存存档失败" });
      else reply(true, { payload: { size_bytes: d.size_bytes, key_count: d.key_count } });
    } catch (err) {
      reply(false, { error: err.message });
    }
  } else if (action === "read_package_text") {
    try {
      const relPath = String(msg.path || "").trim();
      const r = await fetch(`/api/app/extensions/${encodeURIComponent(extId)}/asset-text?path=${encodeURIComponent(relPath)}`);
      const d = await r.json();
      if (!d.ok) reply(false, { error: d.error || "读取包内文件失败" });
      else reply(true, { payload: { path: d.path, text: d.text, json: d.json } });
    } catch (err) {
      reply(false, { error: err.message });
    }
  } else if (action === "copy_text") {
    if (!_allowExtActionRate(extId, "copy_text", 500)) {
      reply(false, { error: "复制频率过高，请稍候" });
      return;
    }
    const text = typeof msg.text === "string" ? msg.text : "";
    if (!text || text.length > 512 * 1024) {
      reply(false, { error: "待复制内容为空或超出 512KB 上限" });
      return;
    }
    const ok = await _copyTextWithFallback(text);
    if (ok) showToast(`📋 [${extId}] 已复制到系统剪贴板`);
    reply(ok, ok ? {} : { error: "剪贴板写入被拒绝" });
  } else if (action === "download_file") {
    if (!_allowExtActionRate(extId, "download_file", 1200)) {
      reply(false, { error: "文件下载过于频繁，请稍候" });
      return;
    }
    const content = typeof msg.content === "string" ? msg.content : "";
    if (!content || content.length > 8 * 1024 * 1024) {
      reply(false, { error: "导出内容为空或超出 8MB 安全上限" });
      return;
    }
    const safeName = _sanitizeExtOutputFilename(msg.filename, `${extId}_export`, ".txt");
    const dotIdx = safeName.lastIndexOf(".");
    const extLow = dotIdx >= 0 ? safeName.slice(dotIdx).toLowerCase() : "";
    if (!_SAFE_EXT_DOWNLOAD_EXTS.has(extLow)) {
      reply(false, { error: `安全拦截：不允许扩展下载「${extLow || "无后缀"}」类型文件（仅允许 .json/.md/.txt/.csv/.srt/.ass/.vtt 等纯数据文档）` });
      return;
    }
    try {
      const mime = extLow === ".json" ? "application/json;charset=utf-8" : "text/plain;charset=utf-8";
      const blob = new Blob([content], { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = safeName;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      showToast(`💾 [${extId}] 已安全导出文件：${safeName}`);
      reply(true, { payload: { filename: safeName } });
    } catch (err) {
      reply(false, { error: err.message });
    }
  } else if (action === "save_markdown_draft") {
    if (!_allowExtActionRate(extId, "save_markdown_draft", 1500)) {
      reply(false, { error: "保存草稿过于频繁，请稍候" });
      return;
    }
    const content = typeof msg.content === "string" ? msg.content : "";
    if (!content.trim() || content.length > 2 * 1024 * 1024) {
      reply(false, { error: "草稿内容为空或超出 2MB 上限" });
      return;
    }
    let fname = _sanitizeExtOutputFilename(msg.filename || msg.title, `${extId}_笔记`, ".md");
    if (!fname.toLowerCase().endsWith(".md")) fname += ".md";
    if (!Array.isArray(STATE.workspaceModules) || !STATE.workspaceModules.length) {
      await fetchWorkspaceTreeLite();
    }
    const { relPath, renamed } = _buildUniqueDraftRelPath(fname);
    const extObj = (STATE.installedExtensions || []).find(x => x.id === extId);
    const extLabel = (extObj && extObj.name) || extId;
    const renameHint = renamed ? "\n（检测到草稿箱已有同名文档，已自动追加时间戳避开重名，绝不覆盖旧稿）" : "";
    if (!confirm(`扩展模块「${extLabel}」请求将一段 ${content.length} 字的 Markdown 笔记保存到你的左侧写作草稿箱：\n\n目标路径：${relPath}${renameHint}\n\n是否同意保存？`)) {
      reply(false, { error: "用户已取消保存" });
      return;
    }
    try {
      const r = await fetch("/api/workspace/file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel_path: relPath, content }),
      });
      const d = await r.json();
      if (!d.ok) {
        reply(false, { error: d.error || "写入草稿箱失败" });
        return;
      }
      await loadWorkspaceTree();
      showToast(`📝 已同意「${extLabel}」存入草稿箱：${relPath}`, 3600);
      reply(true, { payload: { rel_path: relPath } });
    } catch (err) {
      reply(false, { error: err.message });
    }
  } else {
    reply(false, { error: "Unsupported sandbox action" });
  }
});

(function initExtensionDropZone() {
  window.addEventListener("DOMContentLoaded", () => {
    const dz = document.getElementById("extDropInstallZone");
    if (!dz) return;
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag-over"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("drag-over"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("drag-over");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        handleInstallExtensionZip(e.dataTransfer.files);
      }
    });
  });
})();

// Poll background auto-sync updates quietly every 20s (only refreshes already-awake rooms!)
setInterval(async () => {
  try {
    const r = await fetch("/api/qq/auto-sync");
    const d = await r.json();
    if (d.ok && d.last_global_sync_ts && d.last_global_sync_ts > STATE.lastGlobalSyncTs) {
      STATE.lastGlobalSyncTs = d.last_global_sync_ts;
      const tasks = [fetchWorkspaceTreeLite()];
      if (STUDIO_BUS.isRoomLoaded("block4")) tasks.push(loadLogMountOptions());
      if (STUDIO_BUS.isRoomLoaded("block1")) tasks.push(loadQQGroups());
      await Promise.all(tasks);
    }
  } catch (_e) {}
}, 20000);

// ==================== Modular Lazy Bootstrap ====================
window.addEventListener("DOMContentLoaded", async () => {
  const rightOpen = !document.getElementById("rightStage")?.classList.contains("collapsed");
  const bootRooms = [STUDIO_BUS.ensureRoomLoaded("block1")];
  if (rightOpen) bootRooms.push(STUDIO_BUS.ensureRoomLoaded("block4"));
  await Promise.all(bootRooms);

  checkQQStatus();
  const initTasks = [
    loadStudioSettings(),
    loadAppIconMeta(),
    loadExtensionsAndOptionalFeatures(),
    loadQQGroups(),
    restoreActiveSessionIfLoaded(),
    fetchWorkspaceTreeLite(),
  ];
  if (rightOpen) {
    initTasks.push(loadUploads(), loadLogMountOptions(), loadAgyConfig());
  }
  await Promise.all(initTasks);
  if (rightOpen && typeof renderCtxPills === "function") {
    renderCtxPills();
  }

  // Note: `room_block2.js` (染色), `room_block3.js` (写作与所见即所得), and `room_about.js` (关于/裁剪器/社区弹窗)
  // remain 100% sleeping on disk at startup (0 parse cost, 0 hidden DOM render) until opened!

  // Check GitHub release update automatically on every startup (~1.2s non-blocking delay) and every 24 hours!
  setTimeout(() => { runAutoGithubUpdateCheck("startup"); }, 1200);
  setInterval(() => {
    if (Date.now() - _LAST_AUTO_UPDATE_CHECK_MS >= AUTO_UPDATE_INTERVAL_MS) {
      runAutoGithubUpdateCheck("24h_timer");
    }
  }, 15 * 60 * 1000);
});
