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
  selectedPeriod: "recent",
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
const _STUDIO_APP_VER = "1.0.5";
const _STUDIO_ASSET_VER = (document.querySelector('meta[name="studio-asset-ver"]')?.getAttribute("content") || _STUDIO_APP_VER).trim();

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
    context_menu: "/static/modules/room_context_menu.js",
    settings_dice: "/static/modules/room_settings_dice.js",
    extensions: "/static/modules/room_extensions.js",
  };
  const _roomLabels = {
    block1: "会话提取",
    block2: "染色导出",
    block3: "写作世界书",
    block4: "AI 讨论栏",
    about: "关于与维护",
    context_menu: "右键菜单",
    settings_dice: "设置与暗骰",
    extensions: "扩展仓与开关",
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
    "openLastExportedInB3",
    "syncB2ReplayStudioBtnVisibility",
    "openB2ExternalLogModal",
    "closeB2ExternalLogModal",
    "clearB2ExternalLogFile",
    "onB2ExternalLogDrop",
    "onB2ExternalLogFilePicked",
    "submitB2ExternalLogImport",
    "sendB2SessionToReplayStudio"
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
  ],
  context_menu: [
      "_isVersionGreater",
      "_parseSemverArr",
      "hideAppContextMenu",
      "onGithubUpdatePromptChoice",
      "openGithubUpdatePromptModal",
      "runAutoGithubUpdateCheck",
      "runCtxMenuAction",
      "showAppContextMenu"
    ],
    settings_dice: [
      "_locateRenderedTextInMarkdown",
      "applyAiInlinePolish",
      "applySavedOrDefaultGmDicePosition",
      "applyStudioSettingsToUI",
      "clampGmDicePosition",
      "clearGmDiceHistory",
      "closeAiInlinePolishModal",
      "closeEnvDoctorModal",
      "closeStudioSettingsModal",
      "createDesktopShortcutNow",
      "downloadFullBackupZip",
      "evalAndRecordDiceExpr",
      "forceExitStudioWindow",
      "handleRestoreBackupZip",
      "insertLatestDiceToEditor",
      "loadStudioSettings",
      "openAiInlinePolishModal",
      "openEnvDoctorModal",
      "openStudioSettingsModal",
      "recordGmDiceRoll",
      "resetCustomRuleKeywords",
      "resetGmDiceWindowPos",
      "restartAutoSaveTimer",
      "rollCustomGmDice",
      "rollDaggerheartDualD12",
      "rollQuickGmDice",
      "saveCustomQqDbPath",
      "saveStudioSettingsImmediate",
      "selectAutoSaveMinutes",
      "selectStudioFontScale",
      "selectStudioTheme",
      "toggleFoldGmDiceWindow",
      "toggleGmDicePopover"
    ],
    extensions: [
      "_allowExtActionRate",
      "_buildSanitizedReplayBridgePayload",
      "_buildUniqueDraftRelPath",
      "_copyTextWithFallback",
      "_renderExtensionIconHtml",
      "_sanitizeExtOutputFilename",
      "applyOptionalFeatureSwitchesToRail",
      "handleInstallExtensionZip",
      "loadExtensionsAndOptionalFeatures",
      "notifyActiveExtensionDiceRolled",
      "notifyActiveExtensionThemeChanged",
      "openExtensionBayInSettings",
      "openExtensionRoom",
      "pushReplayContextToActiveExtension",
      "reloadActiveExtensionSandbox",
      "renderExtensionBaySettingsUI",
      "renderRailExtensionsSlot",
      "toggleInstalledExtension",
      "toggleOptionalStudioFeature",
      "uninstallExtensionModule"
    ],
  };
(function installAllLazyRoomStubs() {
  const preDefinedSync = new Set([
    "getCategoryDisplayName",
    "getEffectiveTargetFolder",
    "getB3MultiTotalCount",
    "formatSyncIntervalShort",
    "unwrapOuterMarkdownFence",
  ]);
  for (const [roomId, fnList] of Object.entries(_LAZY_ROOM_EXPORTS)) {
    for (const fnName of fnList) {
      if (fnName === "loadWorkspaceTree") {
        // While Block 3 is asleep, loadWorkspaceTree uses lightweight metadata sync without waking 1,650-line editor!
        const liteStub = async function (...args) {
          if (STUDIO_BUS.isRoomLoaded("block3") && window.loadWorkspaceTree !== liteStub) {
            return window.loadWorkspaceTree.apply(this, args);
          }
          if (typeof window.markRoomCacheDirty === "function") window.markRoomCacheDirty("block3");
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

// Bug #143: Lightweight room switch cache so pure tab switches are instant without redundant API storms
const _ROOM_SWITCH_CACHE = {
  block2SessionKey: "",
  block2Dirty: true,
  block3Loaded: false,
  block3Dirty: true,
  aboutLoadedAt: 0,
};
window.markRoomCacheDirty = function markRoomCacheDirty(room) {
  if (!room || room === "all") {
    _ROOM_SWITCH_CACHE.block2Dirty = true;
    _ROOM_SWITCH_CACHE.block3Dirty = true;
    _ROOM_SWITCH_CACHE.aboutLoadedAt = 0;
    return;
  }
  if (room === "block2") _ROOM_SWITCH_CACHE.block2Dirty = true;
  if (room === "block3") _ROOM_SWITCH_CACHE.block3Dirty = true;
  if (room === "about" || room === "blockAbout") _ROOM_SWITCH_CACHE.aboutLoadedAt = 0;
};

function _getBlock2SessionKey() {
  const s = STATE.activeSession;
  if (!s) return "";
  return `${s.chat_id || ""}|${s.session_id || ""}|${s.period_label || ""}|${s.total_messages || s.message_count || s.count || 0}|${s._clientFetchSeq || ""}`;
}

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
  const justLoaded = Boolean(targetRoom && !STUDIO_BUS.isRoomLoaded(targetRoom));
  if (justLoaded) {
    await STUDIO_BUS.ensureRoomLoaded(targetRoom);
    if (targetRoom === "block3" && typeof applyB3ViewVisibility === "function") {
      applyB3ViewVisibility();
    }
  }

  const forceRefresh = Boolean(opts && opts.force);
  if (blockId === "block2" && STATE.activeSession) {
    const curKey = _getBlock2SessionKey();
    if (justLoaded || forceRefresh || _ROOM_SWITCH_CACHE.block2Dirty || curKey !== _ROOM_SWITCH_CACHE.block2SessionKey) {
      _ROOM_SWITCH_CACHE.block2SessionKey = curKey;
      _ROOM_SWITCH_CACHE.block2Dirty = false;
      await loadProfileAndPreview();
    }
  }
  if (blockId === "block3") {
    if (justLoaded || forceRefresh || !_ROOM_SWITCH_CACHE.block3Loaded || _ROOM_SWITCH_CACHE.block3Dirty) {
      _ROOM_SWITCH_CACHE.block3Loaded = true;
      _ROOM_SWITCH_CACHE.block3Dirty = false;
      await loadWorkspaceTree(opts);
    }
  }
  if (blockId === "blockAbout") {
    const ageMs = Date.now() - _ROOM_SWITCH_CACHE.aboutLoadedAt;
    if (justLoaded || forceRefresh || !_ROOM_SWITCH_CACHE.aboutLoadedAt) {
      _ROOM_SWITCH_CACHE.aboutLoadedAt = Date.now();
      // Do not block UI switch on slow runtime checks; loadAboutPanel fills asynchronously
      loadAboutPanel();
    } else if (ageMs > 30000) {
      _ROOM_SWITCH_CACHE.aboutLoadedAt = Date.now();
      loadAboutPanel();
    }
  }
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


function _getModalCloseFn(id) {
  switch (id) {
    case "globalSearchModal": return () => typeof closeGlobalSearchModal === "function" ? closeGlobalSearchModal() : document.getElementById(id)?.classList.remove("open");
    case "docHistoryModal": return () => typeof closeDocHistoryModal === "function" ? closeDocHistoryModal() : document.getElementById(id)?.classList.remove("open");
    case "cloudDocModal": return () => typeof closeCloudDocModal === "function" ? closeCloudDocModal() : document.getElementById(id)?.classList.remove("open");
    case "agySettingsModal": return () => typeof closeAgySettingsModal === "function" ? closeAgySettingsModal() : document.getElementById(id)?.classList.remove("open");
    case "wsCreateModal": return () => typeof closeWsCreateModal === "function" ? closeWsCreateModal() : document.getElementById(id)?.classList.remove("open");
    case "b1ExportMembersModal": return () => typeof closeB1ExportMembersModal === "function" ? closeB1ExportMembersModal() : document.getElementById(id)?.classList.remove("open");
    case "iconLibraryModal": return () => typeof closeIconLibraryModal === "function" ? closeIconLibraryModal() : document.getElementById(id)?.classList.remove("open");
    case "studioSettingsModal": return () => typeof closeStudioSettingsModal === "function" ? closeStudioSettingsModal() : document.getElementById(id)?.classList.remove("open");
    case "autoSyncModal": return () => typeof closeAutoSyncModal === "function" ? closeAutoSyncModal() : document.getElementById(id)?.classList.remove("open");
    case "aiInlinePolishModal": return () => typeof closeAiInlinePolishModal === "function" ? closeAiInlinePolishModal() : document.getElementById(id)?.classList.remove("open");
    case "envDoctorModal": return () => typeof closeEnvDoctorModal === "function" ? closeEnvDoctorModal() : document.getElementById(id)?.classList.remove("open");
    case "communityPortalModal": return () => typeof closeCommunityPortalModal === "function" ? closeCommunityPortalModal() : document.getElementById(id)?.classList.remove("open");
    case "b2ImportExtModal": return () => typeof closeB2ExternalLogModal === "function" ? closeB2ExternalLogModal() : document.getElementById(id)?.classList.remove("open");
    case "iconCropAskModal": return () => typeof cancelIconCropAsk === "function" ? cancelIconCropAsk() : document.getElementById(id)?.classList.remove("open");
    case "iconCropEditorModal": return () => document.getElementById(id)?.classList.remove("open");
    case "githubUpdatePromptModal": return () => document.getElementById(id)?.classList.remove("open");
    default: return () => document.getElementById(id)?.classList.remove("open");
  }
}

function closeTopmostOpenModal() {
  const openMasks = Array.from(document.querySelectorAll(".modal-mask.open"));
  if (!openMasks.length) return false;
  const top = openMasks[openMasks.length - 1];
  const fn = _getModalCloseFn(top.id);
  fn();
  return true;
}

(function bindNonBlockingModalBackdropClose() {
  const nonConfirmIds = [
    "agySettingsModal",
    "cloudDocModal",
    "wsCreateModal",
    "b1ExportMembersModal",
    "iconLibraryModal",
    "studioSettingsModal",
    "autoSyncModal",
    "aiInlinePolishModal",
    "communityPortalModal",
  ];
  nonConfirmIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el && !el.dataset.backdropCloseBound) {
      el.dataset.backdropCloseBound = "1";
      el.addEventListener("click", (ev) => {
        if (ev.target === el) _getModalCloseFn(id)();
      });
    }
  });
})();

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (closeTopmostOpenModal()) {
      e.preventDefault();
      return;
    }
    const pop = document.getElementById("gmDicePopover");
    if (pop && pop.style.display !== "none") {
      toggleGmDicePopover();
    }
    return;
  }
  if (document.querySelector(".modal-mask.open")) return;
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

// Lightweight lazy-trigger proxy for global right-click context menu (loads room_context_menu.js on first right-click)
const OFFICIAL_GITHUB_REPO_URL = "https://github.com/Aerisfengling/Trpg-is-all-you-need";
const AUTO_UPDATE_INTERVAL_MS = 24 * 60 * 60 * 1000;
let _LAST_AUTO_UPDATE_CHECK_MS = 0;
STATE.optionalFeatures = { rail_search: true, rail_dice: true, rail_feedback: true };
STATE.installedExtensions = [];
STATE.activeExtensionId = "";

document.addEventListener("contextmenu", async (e) => {
  if (STUDIO_BUS.isRoomLoaded("context_menu")) return;
  if (e.target && e.target.closest && e.target.closest("#extSandboxFrame")) return;
  e.preventDefault();
  try {
    await STUDIO_BUS.ensureRoomLoaded("context_menu");
    if (typeof window._handleGlobalAppContextMenu === "function") {
      await window._handleGlobalAppContextMenu(e);
    }
  } catch (_err) {}
});

// Poll background auto-sync updates quietly every 20s (Bug #143: non-overlapping lock + skip when tab hidden)
let _autoSyncPollInFlight = false;
setInterval(async () => {
  if (document.hidden || _autoSyncPollInFlight) return;
  _autoSyncPollInFlight = true;
  try {
    const r = await fetch("/api/qq/auto-sync");
    const d = await r.json();
    if (d.ok && d.last_global_sync_ts && d.last_global_sync_ts > STATE.lastGlobalSyncTs) {
      STATE.lastGlobalSyncTs = d.last_global_sync_ts;
      window.markRoomCacheDirty("block3");
      const tasks = [fetchWorkspaceTreeLite()];
      if (STUDIO_BUS.isRoomLoaded("block4")) tasks.push(loadLogMountOptions());
      if (STUDIO_BUS.isRoomLoaded("block1")) tasks.push(loadQQGroups());
      await Promise.all(tasks);
    }
  } catch (_e) {
  } finally {
    _autoSyncPollInFlight = false;
  }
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

  // Quietly preload settings & extension rooms during browser idle so opening `⚙ 设置` has zero cold-load stall
  (function scheduleIdlePreloadSettingsRooms() {
    const _preload = () => {
      if (!STUDIO_BUS.isRoomLoaded("settings_dice")) {
        STUDIO_BUS.ensureRoomLoaded("settings_dice").catch(() => {});
      }
      if (!STUDIO_BUS.isRoomLoaded("extensions")) {
        STUDIO_BUS.ensureRoomLoaded("extensions").catch(() => {});
      }
    };
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(_preload, { timeout: 2000 });
    } else {
      setTimeout(_preload, 800);
    }
  })();

  // Check GitHub release update automatically on every startup (~1.2s non-blocking delay) and every 24 hours!
  setTimeout(() => { runAutoGithubUpdateCheck("startup"); }, 1200);
  setInterval(() => {
    if (Date.now() - _LAST_AUTO_UPDATE_CHECK_MS >= AUTO_UPDATE_INTERVAL_MS) {
      runAutoGithubUpdateCheck("24h_timer");
    }
  }, 15 * 60 * 1000);
});
