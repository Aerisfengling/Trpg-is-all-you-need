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
  b3WysiwygActive: false,
  b3ChronicleOpen: false,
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

function splitCardNameAndStats(fullCard) {
  const s = String(fullCard || "").trim();
  const m = s.match(/(?<![A-Za-z0-9])(HP|MP|SAN|IP|FP|PD|MD|生命|魔力)\s*[:：]?\s*-?\d+/i);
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
  // Pain point #10: Clickable PDF rulebook page citations `[PDF:规则书.pdf#p142]` or `【PDF:规则书.pdf#p142】`
  s = s.replace(/(?:\[|【)PDF\s*[:：]\s*([^\]】#]+?)\s*#(?:p|page=?)(\d+)\s*(?:\]|】)/gi, (_m, pdfName, pageStr) => {
    const cleanName = pdfName.trim();
    const pNum = parseInt(pageStr, 10) || 1;
    return `<span class="pdf-cite-chip" data-pdf-name="${cleanName}" data-pdf-page="${pNum}" onclick="jumpToPdfCitation(this.dataset.pdfName, Number(this.dataset.pdfPage))" title="点击在左侧阅读器直接翻到《${cleanName}》第 ${pNum} 页">📘 ${cleanName} · P.${pNum}</span>`;
  });
  s = s.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (_m, alt, url) => {
    const realSrc = resolveMdImageUrl(unescHtml(url));
    const escSrc = escHtml(realSrc);
    return `<img src="${escSrc}" alt="${alt}" data-md-src="${url}" data-lb-src="${escSrc}" onclick="openLightbox(this.dataset.lbSrc)" style="cursor:zoom-in;max-height:340px;" loading="lazy" />`;
  });
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_m, label, url) => {
    const safeHref = escHtml(sanitizeLinkHref(url));
    return `<a href="${safeHref}" target="_blank" rel="noopener noreferrer" style="color:var(--qq-blue);">${label}</a>`;
  });
  s = s.replace(/\[\[([^\]]+)\]\]/g, (_m, target) => {
    return `<span class="wiki-chip" data-wiki-target="${target}" onclick="jumpToWikiEntry(this.dataset.wikiTarget)">${target}</span>`;
  });
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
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
      <div>
        <div style="font-size:14px;font-weight:800;color:var(--text-primary);">⏳ 【命刻】${escHtml(clockName)}</div>
        <div style="font-size:12.5px;font-weight:700;color:${filled >= total ? "var(--red)" : "var(--qq-blue)"};">
          进度：${filled} / ${total} ${filled >= total ? "（已满格触发！）" : "（左键 +1 · 右键 -1）"}
        </div>
      </div>
    </div>`;
}

function renderMarkdown(md) {
  if (!md) return "";
  let source = String(md);
  let capNotice = "";
  if (source.length > 120000) {
    capNotice = `<p style="color:var(--amber);font-size:12.5px;">（文档共 ${(source.length / 1000).toFixed(1)}k 字，实时预览仅渲染前 12 万字以保证丝滑流畅）</p>`;
    source = source.slice(0, 120000);
  }

  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let inCode = false, codeStartLine = 1, codeBuf = [], inList = false, tableBuf = [], tableStartLine = 1;

  function flushList() { if (inList) { html.push("</ul>"); inList = false; } }
  function flushTable() {
    if (!tableBuf.length) return;
    let out = `<table data-src-line="${tableStartLine}">`;
    tableBuf.forEach((row, idx) => {
      if (idx === 1 && /^[\s|:-]+$/.test(row)) return;
      const cells = row.replace(/^\||\|$/g, "").split("|");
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
      if (!inCode) { inCode = true; codeStartLine = lnNo; codeBuf = []; }
      else { html.push(`<pre data-src-line="${codeStartLine}"><code>${escHtml(codeBuf.join("\n"))}</code></pre>`); inCode = false; }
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
    // Pain point #12: Interactive SVG Circular Fate Clock (`【命刻】名称 2 / 6`)
    const clockM = trim.match(/^(?:#{1,4}\s*)?[-*+]?\s*【命刻】\s*([^`0-9\n]+?)\s*`?(\d+)\s*\/\s*(\d+)`?\s*$/);
    if (clockM) {
      flushList();
      html.push(buildInteractiveFateClockHtml(clockM[1].trim(), parseInt(clockM[2], 10), parseInt(clockM[3], 10), i));
      continue;
    }
    if (/^---+$/.test(trim)) { flushList(); html.push('<hr style="border:none;border-top:1px solid var(--border);margin:16px 0;"/>'); continue; }
    if (trim.startsWith("### ")) { flushList(); html.push(`<h3 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="3">${renderInlineMd(trim.slice(4))}</h3>`); continue; }
    if (trim.startsWith("## ")) { flushList(); html.push(`<h2 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="2">${renderInlineMd(trim.slice(3))}</h2>`); continue; }
    if (trim.startsWith("# ")) { flushList(); html.push(`<h1 id="md-sec-${lnNo}" data-src-line="${lnNo}" data-toc-lvl="1">${renderInlineMd(trim.slice(2))}</h1>`); continue; }
    if (trim.startsWith("> ")) { flushList(); html.push(`<blockquote data-src-line="${lnNo}">${renderInlineMd(trim.slice(2))}</blockquote>`); continue; }
    if (/^[-*+]\s+/.test(trim)) {
      if (!inList) { html.push("<ul>"); inList = true; }
      html.push(`<li data-src-line="${lnNo}">${renderInlineMd(trim.replace(/^[-*+]\s+/, ""))}</li>`);
      continue;
    }
    flushList();
    html.push(`<p data-src-line="${lnNo}">${renderInlineMd(raw)}</p>`);
  }
  flushList(); flushTable();
  if (inCode) html.push(`<pre data-src-line="${codeStartLine}"><code>${escHtml(codeBuf.join("\n"))}</code></pre>`);
  return html.join("\n") + capNotice;
}

// ==================== Navigation & Resizable Split ====================
function switchBlock(blockId) {
  document.querySelectorAll(".rail-btn[data-block]").forEach(b => {
    b.classList.toggle("active", b.dataset.block === blockId);
  });
  document.querySelectorAll(".block-view").forEach(sec => {
    sec.classList.toggle("active", sec.id === blockId);
  });
  if (blockId === "block2" && STATE.activeSession) loadProfileAndPreview();
  if (blockId === "block3") loadWorkspaceTree();
  if (blockId === "blockAbout") loadAboutPanel();
}

function toggleRightPane() {
  const rp = document.getElementById("rightStage");
  const sp = document.getElementById("mainSplitter");
  const hidden = rp.classList.toggle("collapsed");
  sp.style.display = hidden ? "none" : "block";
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

// ==================== [SECTION 1 · 板块一] NTQQ Group List & Light Chat Stream (对应 backend/block1_qq_routes.py) ====================
async function checkQQStatus() {
  const pill = document.getElementById("qqStatusPill");
  try {
    const r = await fetch("/api/qq/status");
    const d = await r.json();
    STATE.qqStatusInfo = d;
    if (d.ok || d.uin) {
      pill.textContent = `● 已连接 ${d.uin || "QQ"}`;
      pill.style.color = "var(--green)";
    } else {
      pill.textContent = "⚙ 点此配路径";
      pill.style.color = "var(--amber)";
      if (!localStorage.getItem("trpg_env_doctor_seen_v1")) {
        localStorage.setItem("trpg_env_doctor_seen_v1", "1");
        openEnvDoctorModal();
      }
    }
  } catch (_e) {
    pill.textContent = "离线";
    pill.style.color = "var(--red)";
  }
}

async function restoreActiveSessionIfLoaded() {
  try {
    const r = await fetch("/api/qq/active-session");
    const d = await r.json();
    if (d.ok && d.loaded) {
      applyFetchedSession(d, false);
    }
  } catch (_e) {}
}

async function loadQQGroups(queryOverride, forceRefresh) {
  const box = document.getElementById("qqGroupList");
  const q = queryOverride !== undefined
    ? queryOverride
    : (document.getElementById("groupSearchInput")?.value || "").trim();
  if (forceRefresh) {
    if (STATE._failedAvatarIds) STATE._failedAvatarIds.clear();
  }
  try {
    const refParam = forceRefresh ? "&refresh=1" : "";
    const r = await fetch(`/api/qq/groups?type=${encodeURIComponent(STATE.b1ChatType)}&limit=200&q=${encodeURIComponent(q)}${refParam}`);
    const d = await r.json();
    STATE.allGroups = d.sessions || [];
    STATE.allGroups.forEach(g => {
      STATE.selectedChatMetaMap.set(String(g.chat_id), {
        name: g.name || String(g.chat_id),
        is_group: Boolean(g.is_group),
        bookmark: g.bookmark || null,
      });
    });
    if (d.last_global_sync_ts) STATE.lastGlobalSyncTs = d.last_global_sync_ts;
    updateAutoSyncButtonBadge(d.auto_sync_count || 0);
    if (STATE.selectedChats.size === 0 && STATE.allGroups.length > 0) {
      const defaultChat = STATE.allGroups.find(g => g.pinned) || STATE.allGroups[0];
      if (defaultChat) STATE.selectedChats.add(String(defaultChat.chat_id));
    }
    renderGroupList();
    renderSelectedChatsCapsuleBar();
  } catch (e) {
    box.innerHTML = `<div style="padding:16px;color:var(--red);">读取会话列表失败</div>`;
  }
}

function setB1ChatTypeFilter(t) {
  STATE.b1ChatType = t;
  document.querySelectorAll("[data-qtype]").forEach(b => b.classList.toggle("active", b.dataset.qtype === t));
  loadQQGroups();
}

function onGroupSearchInput() {
  renderGroupList();
  clearTimeout(STATE._searchTimer);
  const q = (document.getElementById("groupSearchInput").value || "").trim();
  STATE._searchTimer = setTimeout(() => {
    loadQQGroups(q);
  }, 240);
}

function formatSyncIntervalShort(mins) {
  const m = Number(mins) || 0;
  if (m <= 0) return "";
  if (m % 60 === 0) return `${m / 60}h`;
  return `${m}m`;
}

function updateAutoSyncButtonBadge(cnt) {
  const btn = document.getElementById("b1AutoSyncBtn");
  if (!btn) return;
  btn.textContent = cnt > 0 ? `⏱ 定时同步(${cnt})` : "⏱ 定时同步";
  btn.classList.toggle("accent", cnt > 0);
}

function renderGroupList() {
  const q = (document.getElementById("groupSearchInput").value || "").trim().toLowerCase();
  const box = document.getElementById("qqGroupList");
  const list = STATE.allGroups.filter(g => {
    if (STATE.b1ChatType === "group" && !g.is_group) return false;
    if (STATE.b1ChatType === "private" && g.is_group) return false;
    return !q || String(g.name || "").toLowerCase().includes(q) || String(g.chat_id || "").includes(q);
  });
  if (!list.length) {
    box.innerHTML = `<div style="padding:20px;color:var(--text-muted);text-align:center;">未找到匹配的群聊或个人会话</div>`;
    return;
  }
  box.innerHTML = list.map(g => {
    const cid = String(g.chat_id);
    const sel = STATE.selectedChats.has(cid);
    const gname = g.name || cid;
    const isGrp = Boolean(g.is_group);
    const isPinned = Boolean(g.pinned);
    const syncMin = g.auto_sync && g.auto_sync.enabled ? Number(g.auto_sync.interval_minutes || 0) : 0;
    const bg = pickAvatarColor(cid);
    const ch = pickAvatarChar(gname);
    const avUrl = g.avatar_url || `/api/qq/avatar?type=${isGrp ? "group" : "private"}&id=${encodeURIComponent(cid)}`;

    return `
      <div class="qq-group-row ${sel ? "selected" : ""} ${isPinned ? "pinned-row" : ""}"
        data-ctx-kind="qq-chat-row"
        data-chat-id="${escHtml(cid)}"
        data-chat-name="${escHtml(gname)}"
        data-is-group="${isGrp ? "1" : "0"}"
        data-pinned="${isPinned ? "1" : "0"}"
        data-sync-min="${syncMin}"
        onclick="toggleSelectGroup('${escHtml(cid)}')">
        <div class="g-avatar-wrap">
          <img class="g-avatar-img" src="${escHtml(avUrl)}" alt="" loading="lazy"
            onerror="this.style.display='none';this.nextElementSibling.style.display='flex';" />
          <div class="g-avatar" style="background:${bg};display:none;">${escHtml(ch)}</div>
        </div>
        <div class="g-info">
          <div style="display:flex;align-items:center;gap:5px;min-width:0;">
            ${isPinned ? `<span class="g-pin-badge" title="已置顶">置顶</span>` : ""}
            ${!isGrp ? `<span class="g-dm-badge">个人</span>` : ""}
            <div class="g-title">${escHtml(gname)}</div>
          </div>
          <div class="g-sub" style="display:flex;align-items:center;gap:6px;">
            <span>${escHtml(cid)}</span>
            ${syncMin > 0 ? `<span class="g-sync-badge" title="定时自动同步运行中">⏱ ${formatSyncIntervalShort(syncMin)}</span>` : ""}
          </div>
        </div>
        <div class="g-check">✓</div>
      </div>
    `;
  }).join("");
}

async function togglePinQQChat(chatId, chatName, isGroup, wantPin) {
  const r = await fetch("/api/qq/pin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, chat_name: chatName, is_group: isGroup, pinned: wantPin }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("置顶操作失败：" + d.error);
    return;
  }
  await loadQQGroups();
  showToast(wantPin ? `已置顶「${chatName}」` : `已取消置顶「${chatName}」`);
}

// ==================== Scheduled Auto-Sync (Max 48h) ====================
async function openAutoSyncModal(prefillChatId, prefillChatName, prefillIsGroup, prefillSyncMin) {
  const sel = document.getElementById("autoSyncTargetSelect");
  const pool = [...STATE.allGroups];
  if (prefillChatId && !pool.some(x => String(x.chat_id) === String(prefillChatId))) {
    pool.unshift({ chat_id: prefillChatId, name: prefillChatName || prefillChatId, is_group: prefillIsGroup !== false });
  }
  const chosenId = prefillChatId || (Array.from(STATE.selectedChats)[0]) || (pool[0] ? String(pool[0].chat_id) : "");

  sel.innerHTML = pool.map(g => {
    const cid = String(g.chat_id);
    const tag = g.is_group ? "群聊" : "个人";
    return `<option value="${escHtml(cid)}" data-cname="${escHtml(g.name || cid)}" data-isgrp="${g.is_group ? "1" : "0"}" ${cid === String(chosenId) ? "selected" : ""}>[${tag}] ${escHtml(g.name || cid)} (${escHtml(cid)})</option>`;
  }).join("");

  if (prefillSyncMin && prefillSyncMin > 0) {
    if (prefillSyncMin % 60 === 0) {
      document.getElementById("autoSyncValInput").value = String(prefillSyncMin / 60);
      document.getElementById("autoSyncUnitSelect").value = "hours";
    } else {
      document.getElementById("autoSyncValInput").value = String(prefillSyncMin);
      document.getElementById("autoSyncUnitSelect").value = "minutes";
    }
  }

  document.getElementById("autoSyncModal").classList.add("open");
  await refreshAutoSyncActiveList();
}

function closeAutoSyncModal() {
  document.getElementById("autoSyncModal")?.classList.remove("open");
}

function fillAutoSyncPreset(val, unit) {
  document.getElementById("autoSyncValInput").value = String(val);
  document.getElementById("autoSyncUnitSelect").value = unit;
}

async function refreshAutoSyncActiveList() {
  const box = document.getElementById("autoSyncActiveList");
  if (!box) return;
  try {
    const r = await fetch("/api/qq/auto-sync");
    const d = await r.json();
    if (!d.ok) return;
    const list = (d.schedules || []).filter(s => s && s.enabled);
    updateAutoSyncButtonBadge(list.length);
    if (!list.length) {
      box.innerHTML = `<div style="padding:12px;text-align:center;color:var(--text-muted);font-size:12.5px;background:var(--bg-sidebar);border-radius:8px;">暂无定时同步任务（可在上方选择会话或右键左侧任意群聊/个人会话开启）</div>`;
      return;
    }
    box.innerHTML = list.map(s => {
      const ivTxt = s.interval_minutes % 60 === 0 ? `每 ${s.interval_minutes / 60} 小时` : `每 ${s.interval_minutes} 分钟`;
      const escId = String(s.chat_id).replace(/'/g, "\\'");
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 11px;border:1px solid var(--border);border-radius:9px;background:var(--bg-sidebar);font-size:12.5px;">
          <div style="min-width:0;flex:1;">
            <div style="font-weight:700;color:var(--text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
              [${s.is_group ? "群" : "私"}] ${escHtml(s.chat_name)} <span style="color:var(--green);font-weight:600;">· ${ivTxt}</span>
            </div>
            <div style="font-size:11.5px;color:var(--text-muted);">
              最近同步：${escHtml(s.last_sync_str || "待同步")}（${s.last_msg_count || 0} 条）
            </div>
          </div>
          <div style="display:flex;gap:4px;flex-shrink:0;">
            <button type="button" class="btn-ghost" style="height:24px;padding:0 7px;font-size:11.5px;color:var(--red);" onclick="removeAutoSyncSchedule('${escId}')">关闭</button>
          </div>
        </div>
      `;
    }).join("");
  } catch (_e) {}
}

async function saveAutoSyncSchedule() {
  const sel = document.getElementById("autoSyncTargetSelect");
  const opt = sel.options[sel.selectedIndex];
  if (!opt) {
    showToast("请先选择一个群聊或个人会话");
    return;
  }
  const rawVal = parseFloat(document.getElementById("autoSyncValInput").value || "0");
  const unit = document.getElementById("autoSyncUnitSelect").value;
  if (!rawVal || rawVal <= 0) {
    showToast("请输入大于 0 的时间间隔");
    return;
  }
  const totalMinutes = Math.round(unit === "hours" ? rawVal * 60 : rawVal);
  if (totalMinutes < 1) {
    showToast("同步间隔不能少于 1 分钟");
    return;
  }
  if (totalMinutes > 48 * 60) {
    showToast("定时同步间隔上限为 48 小时（2880 分钟）！");
    return;
  }

  const btn = document.getElementById("autoSyncSaveBtn");
  btn.disabled = true;
  btn.textContent = "正在同步并开启...";
  try {
    const r = await fetch("/api/qq/auto-sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: opt.value,
        chat_name: opt.dataset.cname || opt.value,
        is_group: opt.dataset.isgrp !== "0",
        interval_minutes: totalMinutes,
        enabled: true,
        run_now: true,
      }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("设置失败：" + d.error);
      return;
    }
    await Promise.all([refreshAutoSyncActiveList(), loadQQGroups(), loadWorkspaceTree(), loadLogMountOptions()]);
    showToast(`已开启「${d.schedule.chat_name}」定时自动同步！`);
  } finally {
    btn.disabled = false;
    btn.textContent = "开启 / 更新定时同步";
  }
}

async function removeAutoSyncSchedule(chatId) {
  const r = await fetch(`/api/qq/auto-sync?chat_id=${encodeURIComponent(chatId)}`, { method: "DELETE" });
  const d = await r.json();
  if (d.ok) {
    await Promise.all([refreshAutoSyncActiveList(), loadQQGroups()]);
    showToast("已关闭该会话的定时自动同步");
  }
}

function renderSelectedChatsCapsuleBar() {
  const bar = document.getElementById("b1SelectedCapsulesBar");
  const fetchBtn = document.getElementById("b1FetchBtn");
  const ids = Array.from(STATE.selectedChats);
  if (fetchBtn && !fetchBtn.disabled) {
    fetchBtn.textContent = ids.length > 0 ? `提取选中会话记录 (${ids.length})` : "提取选中会话记录";
  }
  if (!bar) return;
  if (!ids.length) {
    bar.style.display = "none";
    bar.innerHTML = "";
    return;
  }
  bar.style.display = "flex";
  const chipsHtml = ids.map(cid => {
    const meta = STATE.selectedChatMetaMap.get(cid) || { name: cid, is_group: true };
    const escId = cid.replace(/'/g, "\\'");
    const prefix = meta.is_group ? "" : "私:";
    return `
      <span class="sel-chat-chip" title="${escHtml(meta.name)} (${escHtml(cid)})">
        <span>${prefix}${escHtml(meta.name)}</span>
        <button type="button" onclick="removeSelectedChatCapsule('${escId}')" title="取消勾选">×</button>
      </span>`;
  }).join("");
  const clearHtml = ids.length > 1
    ? `<button type="button" class="f-mini-btn" style="font-size:11px;" onclick="clearAllSelectedChatCapsules()">清空</button>`
    : "";
  bar.innerHTML = chipsHtml + clearHtml;
}

function removeSelectedChatCapsule(cid) {
  STATE.selectedChats.delete(String(cid));
  renderGroupList();
  renderSelectedChatsCapsuleBar();
}

function clearAllSelectedChatCapsules() {
  STATE.selectedChats.clear();
  renderGroupList();
  renderSelectedChatsCapsuleBar();
}

function toggleSelectGroup(cid) {
  const key = String(cid);
  if (STATE.selectedChats.has(key)) STATE.selectedChats.delete(key);
  else STATE.selectedChats.add(key);
  renderGroupList();
  renderSelectedChatsCapsuleBar();
}

function selectPeriod(el, period) {
  STATE.selectedPeriod = period;
  document.querySelectorAll("#periodChips .t-pill").forEach(c => c.classList.remove("active"));
  el.classList.add("active");
}

function switchB1Tab(tab) {
  document.getElementById("b1PaneChat").style.display = tab === "chat" ? "block" : "none";
  document.getElementById("b1PaneStates").style.display = tab === "states" ? "block" : "none";
  document.getElementById("b1PaneImages").style.display = tab === "images" ? "block" : "none";
  document.getElementById("b1PaneRaw").style.display = tab === "raw" ? "block" : "none";
  document.getElementById("b1SegChat").classList.toggle("active", tab === "chat");
  document.getElementById("b1SegStates").classList.toggle("active", tab === "states");
  document.getElementById("b1SegImages").classList.toggle("active", tab === "images");
  document.getElementById("b1SegRaw").classList.toggle("active", tab === "raw");
}

async function fetchQQLog() {
  if (STATE.selectedChats.size === 0) {
    showToast("请先在左侧点击选择至少一个群聊");
    return;
  }
  const btn = document.getElementById("b1FetchBtn");
  btn.disabled = true;
  btn.textContent = "提取中...";

  try {
    const r = await fetch("/api/qq/fetch-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chats: Array.from(STATE.selectedChats),
        period: STATE.selectedPeriod,
        start_time: document.getElementById("b1StartTime").value.trim(),
        end_time: document.getElementById("b1EndTime").value.trim(),
        limit: parseInt(document.getElementById("b1Limit").value || "800", 10),
        auto_slice_log: document.getElementById("b1AutoSlice").checked,
      }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("提取失败：" + d.error);
      return;
    }
    applyFetchedSession(d, true);
  } catch (e) {
    showToast("请求失败：" + e.message);
  } finally {
    btn.disabled = false;
    renderSelectedChatsCapsuleBar();
  }
}

function renderNtForwardCard(fwd) {
  if (!fwd || typeof fwd !== "object") return "";
  const title = fwd.title || "合并转发的聊天记录";
  const subMsgs = fwd.messages || [];
  const prevLines = (fwd.preview_lines && fwd.preview_lines.length)
    ? fwd.preview_lines.slice(0, 4)
    : subMsgs.slice(0, 4).map(sm => `${sm.sender_name || "群成员"}: ${String(sm.text || "").slice(0, 55)}`);
  const count = fwd.count || subMsgs.length || prevLines.length;

  const prevHtml = prevLines.map(l => `<div>${escHtml(l)}</div>`).join("");
  const listHtml = subMsgs.length
    ? subMsgs.map(sm => {
        const sp = splitCardNameAndStats(sm.sender_name || sm.sender_uin || "群成员");
        const stxt = String(sm.text || "").replace(/\[(?:图片|表情图)#\d+[^\]]*\]/g, "").replace(/\[合并转发[^\]]*\]/g, "").trim();
        const simgs = (sm.images || []).map(im => {
          if (!im.local_path) return `<div style="font-size:11.5px;color:var(--text-muted);">[未缓存原图]</div>`;
          const ssrc = `/api/local-image?path=${encodeURIComponent(im.local_path)}`;
          return `<img src="${escHtml(ssrc)}" data-lb-src="${escHtml(ssrc)}" loading="lazy" onclick="openLightbox(this.dataset.lbSrc)" style="max-width:260px;margin-top:5px;border-radius:8px;cursor:zoom-in;" />`;
        }).join("");
        const nested = sm.forward ? renderNtForwardCard(sm.forward) : "";
        return `
          <div class="nt-fwd-row">
            <div class="nt-fwd-row-head">
              <span>${escHtml(sp.name)}</span>
              <span style="font-weight:400;color:var(--text-muted);">${escHtml((sm.time || "").split(" ")[1] || sm.time || "")}</span>
            </div>
            ${stxt ? `<div style="color:var(--text-primary);line-height:1.6;">${escHtml(stxt).replace(/\n/g, "<br>")}</div>` : ""}
            ${simgs}${nested}
          </div>`;
      }).join("")
    : prevLines.map(l => `<div class="nt-fwd-row">${escHtml(l)}</div>`).join("");

  return `
    <details class="nt-fwd-card">
      <summary>
        <div class="nt-fwd-title">💬 ${escHtml(title)}</div>
        <div class="nt-fwd-prev">${prevHtml}</div>
        <div class="nt-fwd-foot">
          <span>共 ${count} 条内置对话</span>
          <span class="nt-fwd-hint"></span>
        </div>
      </summary>
      <div class="nt-fwd-list">${listHtml}</div>
    </details>`;
}
function renderB1BookmarkBanner() {
  const bar = document.getElementById("b1BookmarkBanner");
  if (!bar) return;
  const sess = STATE.activeSession;
  if (!sess) {
    bar.style.display = "none";
    return;
  }
  const cid = String(sess.chat_id || "");
  const meta = STATE.selectedChatMetaMap.get(cid);
  const bm = meta && meta.bookmark;
  if (!bm || !bm.msg_id) {
    bar.style.display = "none";
    return;
  }
  const escMid = String(bm.msg_id).replace(/'/g, "\\'");
  bar.style.display = "flex";
  bar.innerHTML = `
    <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
      <b>📍 带团进度书签：</b>
      <span style="color:var(--text-secondary);">[${escHtml(bm.msg_time || "")}] ${escHtml(bm.sender_name || "")}：${escHtml(bm.preview || "")}</span>
    </div>
    <div style="display:flex;gap:6px;flex-shrink:0;">
      <button type="button" class="btn-action" style="height:24px;padding:0 9px;font-size:11.5px;" onclick="scrollToBookmarkedMsg('${escMid}')">定位到书签</button>
      <button type="button" class="btn-ghost" style="height:24px;padding:0 6px;font-size:11.5px;" onclick="clearChatBookmark('${cid.replace(/'/g, "\\'")}')">清除</button>
    </div>`;
}

function onChatAvatarError(imgEl, avKey) {
  if (!STATE._failedAvatarIds) STATE._failedAvatarIds = new Set();
  if (avKey) STATE._failedAvatarIds.add(avKey);
  imgEl.style.display = "none";
  if (imgEl.nextElementSibling) imgEl.nextElementSibling.style.display = "flex";
}

function flushPendingChatBubblesSync() {
  if (STATE._chatProgressiveRaf) {
    cancelAnimationFrame(STATE._chatProgressiveRaf);
    STATE._chatProgressiveRaf = null;
  }
  if (typeof STATE._flushOlderBubblesFn === "function") {
    const fn = STATE._flushOlderBubblesFn;
    STATE._flushOlderBubblesFn = null;
    fn();
  }
}

function scrollToBookmarkedMsg(msgId) {
  switchB1Tab("chat");
  // Safeguard: synchronously flush any deferred older message batches before looking up `#b1Msg_<id>`!
  flushPendingChatBubblesSync();
  const el = document.getElementById(`b1Msg_${msgId}`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.add("bookmarked-msg");
  } else {
    showToast("书签消息不在当前预览区间内（可调大提取条数或时间范围）");
  }
}

async function setChatBookmark(chatId, msgId, msgTime, senderName, previewTxt) {
  const cid = String(chatId || (STATE.activeSession && STATE.activeSession.chat_id) || "").split(",")[0];
  if (!cid) return;
  const r = await fetch("/api/qq/bookmark", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: cid,
      msg_id: String(msgId),
      msg_time: msgTime,
      sender_name: senderName,
      preview: String(previewTxt || "").slice(0, 80),
    }),
  });
  const d = await r.json();
  if (d.ok) {
    const cur = STATE.selectedChatMetaMap.get(cid) || { name: cid, is_group: true };
    cur.bookmark = d.bookmark;
    STATE.selectedChatMetaMap.set(cid, cur);
    document.querySelectorAll(".nt-msg-item.bookmarked-msg").forEach(x => x.classList.remove("bookmarked-msg"));
    const el = document.getElementById(`b1Msg_${msgId}`);
    if (el) el.classList.add("bookmarked-msg");
    renderB1BookmarkBanner();
    showToast("📍 已在此处设下带团进度书签！");
  }
}

async function clearChatBookmark(chatId) {
  const r = await fetch("/api/qq/bookmark", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, clear: true }),
  });
  const d = await r.json();
  if (d.ok) {
    const cur = STATE.selectedChatMetaMap.get(String(chatId));
    if (cur) cur.bookmark = null;
    document.querySelectorAll(".nt-msg-item.bookmarked-msg").forEach(x => x.classList.remove("bookmarked-msg"));
    renderB1BookmarkBanner();
    showToast("已清除进度书签");
  }
}

function applyFetchedSession(d, toastIt) {
  flushPendingChatBubblesSync();
  if (!STATE._failedAvatarIds) STATE._failedAvatarIds = new Set();
  STATE.activeSession = d;
  STATE.selectedGalleryPaths.clear();
  document.getElementById("b1HeaderTitle").textContent = d.chat_name;
  document.getElementById("b1HeaderSub").textContent =
    `${d.period_label} · 共 ${d.total_messages} 条消息 · ${(d.character_states || []).length} 名角色血条 · ${(d.status_changes || []).length} 次状态变更`;
  document.getElementById("b1ImgCount").textContent = (d.unique_images || []).length;

  const curCid = String(d.chat_id || "");
  const curBmId = (STATE.selectedChatMetaMap.get(curCid)?.bookmark?.msg_id) || "";

  // Render NTQQ White Chat Stream progressively: latest 55 bubbles in Frame 1, older bubbles via rAF
  const chatPane = document.getElementById("b1PaneChat");
  const msgs = d.preview_messages || [];
  const evById = {};
  (d.status_changes || []).forEach(ev => { evById[String(ev.msg_id)] = ev; });

  function buildMsgHtml(m) {
    const midStr = String(m.msg_id || "");
    const ev = evById[midStr];
    const srcTag = ev && ev.source === "inline_st" ? " [正文.st]" : "";
    const sysHtml = ev
      ? `<div class="nt-sys-event"><span>状态变更${srcTag} · ${escHtml(ev.character)}：${escHtml((ev.deltas || []).join("，") || ev.new_card)}</span></div>`
      : "";
    const parsed = splitCardNameAndStats(m.sender_name || m.sender_uin);
    const hasFwd = Boolean(m.forward);
    let cleanTxt = String(m.text || "").replace(/\[(?:图片|表情图)#\d+[^\]]*\]/g, "");
    if (hasFwd) cleanTxt = cleanTxt.replace(/\[合并转发[^\]]*\]/g, "");
    cleanTxt = cleanTxt.trim();
    const isOoc = !hasFwd && /^[（(][^）)]*[）)]$/.test(cleanTxt);
    const isWhisper = Boolean(m.is_private_chat);
    const isBookmarked = curBmId && curBmId === midStr;
    const avBg = pickAvatarColor(parsed.name);
    const avCh = pickAvatarChar(parsed.name);
    const uinDigits = String(m.sender_uin || "").replace(/[^0-9]/g, "");
    const avKey = `u_${uinDigits}`;
    const senderAvHtml = (uinDigits.length >= 5 && !STATE._failedAvatarIds.has(avKey))
      ? `<img class="nt-avatar-img" src="/api/qq/avatar?type=private&id=${uinDigits}" alt="" loading="lazy" decoding="async" onerror="onChatAvatarError(this, '${avKey}')" /><div class="nt-avatar" style="background:${avBg};display:none;">${escHtml(avCh)}</div>`
      : `<div class="nt-avatar" style="background:${avBg};">${escHtml(avCh)}</div>`;
    const imgsHtml = (m.images || []).map(im => {
      if (!im.local_path) return `<div style="font-size:12px;color:var(--text-muted);margin-top:4px;">[本地未缓存原图]</div>`;
      const src = `/api/local-image?path=${encodeURIComponent(im.local_path)}`;
      return `<img src="${escHtml(src)}" data-lb-src="${escHtml(src)}" loading="lazy" decoding="async" onclick="openLightbox(this.dataset.lbSrc)" />`;
    }).join("");
    const fwdHtml = hasFwd ? renderNtForwardCard(m.forward) : "";
    const whisperTag = isWhisper
      ? `<span class="whisper-pill">✉️ 私聊暗线${m.source_chat_name ? " · " + escHtml(m.source_chat_name) : ""}</span>`
      : "";

    return `
      ${sysHtml}
      <div class="nt-msg-item ${isWhisper ? "whisper-msg" : ""} ${isBookmarked ? "bookmarked-msg" : ""}"
        id="b1Msg_${escHtml(midStr)}"
        data-ctx-kind="b1-chat-msg"
        data-msg-id="${escHtml(midStr)}"
        data-msg-time="${escHtml(m.time || "")}"
        data-msg-sender="${escHtml(parsed.name)}"
        data-msg-preview="${escHtml(cleanTxt.slice(0, 70))}">
        ${senderAvHtml}
        <div class="nt-msg-col">
          <div class="nt-sender-line">
            ${whisperTag}
            <span class="nt-sender-name">${escHtml(parsed.name)}</span>
            ${parsed.stats ? `<span class="nt-stat-tag">${escHtml(parsed.stats)}</span>` : ""}
            <span class="nt-time">${escHtml((m.time || "").split(" ")[1] || m.time)}</span>
          </div>
          <div class="nt-bubble ${isOoc ? "ooc" : ""}">${cleanTxt ? escHtml(cleanTxt).replace(/\n/g, "<br>") : ""}${imgsHtml}${fwdHtml}</div>
        </div>
      </div>
    `;
  }

  if (!msgs.length) {
    chatPane.innerHTML = `<div class="empty-placeholder"><h3>该时间段内暂无消息</h3><p>可切换为「最近消息」或扩大时间范围重试。</p></div>`;
  } else {
    const headNote = d.total_messages > msgs.length
      ? `<div class="nt-sys-event"><span>为保证界面流畅，对话流展示最近 ${msgs.length} 条（全部 ${d.total_messages} 条已完整载入内存供染色导出与 AI 分析 · 右键任意气泡可设带团书签）</span></div>`
      : "";
    const FIRST_PAINT_COUNT = 55;
    if (msgs.length <= FIRST_PAINT_COUNT) {
      chatPane.innerHTML = headNote + msgs.map(buildMsgHtml).join("");
      chatPane.scrollTop = chatPane.scrollHeight;
    } else {
      const olderMsgs = msgs.slice(0, msgs.length - FIRST_PAINT_COUNT);
      const tailMsgs = msgs.slice(msgs.length - FIRST_PAINT_COUNT);
      chatPane.innerHTML = `${headNote}<div id="b1OlderMountSlot"></div>${tailMsgs.map(buildMsgHtml).join("")}`;
      chatPane.scrollTop = chatPane.scrollHeight;

      let cursor = olderMsgs.length;
      const BATCH_SZ = 65;

      STATE._flushOlderBubblesFn = () => {
        const slot = document.getElementById("b1OlderMountSlot");
        if (!slot) return;
        if (cursor > 0) {
          const prevHeight = chatPane.scrollHeight;
          const prevTop = chatPane.scrollTop;
          slot.insertAdjacentHTML("afterend", olderMsgs.slice(0, cursor).map(buildMsgHtml).join(""));
          cursor = 0;
          chatPane.scrollTop = prevTop + (chatPane.scrollHeight - prevHeight);
        }
        slot.remove();
      };

      const pumpBatch = () => {
        const slot = document.getElementById("b1OlderMountSlot");
        if (!slot || cursor <= 0) {
          if (slot) slot.remove();
          STATE._flushOlderBubblesFn = null;
          STATE._chatProgressiveRaf = null;
          return;
        }
        const start = Math.max(0, cursor - BATCH_SZ);
        const chunkHtml = olderMsgs.slice(start, cursor).map(buildMsgHtml).join("");
        cursor = start;
        const prevHeight = chatPane.scrollHeight;
        const prevTop = chatPane.scrollTop;
        slot.insertAdjacentHTML("afterend", chunkHtml);
        chatPane.scrollTop = prevTop + (chatPane.scrollHeight - prevHeight);
        if (cursor > 0) {
          STATE._chatProgressiveRaf = requestAnimationFrame(pumpBatch);
        } else {
          slot.remove();
          STATE._flushOlderBubblesFn = null;
          STATE._chatProgressiveRaf = null;
        }
      };
      STATE._chatProgressiveRaf = requestAnimationFrame(pumpBatch);
    }
  }
  renderB1BookmarkBanner();

  // Defer secondary hidden tabs slightly so first-paint chat bubbles render with 0ms frame block
  const renderSecondaryTabs = () => {
    const statesBox = document.getElementById("b1StatesContent");
    const states = d.character_states || [];
    const changes = d.status_changes || [];
    let stHtml = "";
    if (!states.length) {
      stHtml = `<div class="empty-placeholder"><h3>暂未检测到带数值的角色名片或 .st 变动</h3><p>当群名片或聊天消息包含 HP / MP / SAN / PD / MD（或自定义属性词）时将自动汇总状态卡片。</p></div>`;
    } else {
      stHtml += `<h3 style="font-size:15px;margin-bottom:12px;">角色实时群名片与 .st 状态汇总 (${states.length} 人)</h3>`;
      stHtml += `<div class="pc-grid">` + states.map(cs => `
        <div class="pc-card">
          <div class="pc-card-head">
            <span class="pc-card-name">${escHtml(cs.character)}</span>
            <span style="font-size:12px;color:var(--text-muted);">${escHtml(cs.sender_uin)}</span>
          </div>
          <div class="pc-card-bar">${escHtml(cs.final_card)}</div>
          <div class="pc-card-delta">${cs.net_deltas && cs.net_deltas.length ? "本场净变化：" + escHtml(cs.net_deltas.join(" · ")) : "本场数值无增减"}</div>
        </div>
      `).join("") + `</div>`;
    }
    if (changes.length) {
      stHtml += `<h3 style="font-size:15px;margin-bottom:10px;">血条与资源变动时间轴 (${changes.length} 次)</h3>`;
      stHtml += `<div style="border:1px solid var(--border);border-radius:12px;padding:10px 16px;background:var(--bg-sidebar);">` +
        changes.map(ev => `
          <div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:13px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
            <span style="color:var(--text-muted);font-family:Consolas,monospace;">${escHtml(ev.time)}</span>
            ${ev.source === "inline_st" ? `<span style="font-size:10.5px;padding:1px 6px;border-radius:5px;background:var(--amber-soft);color:var(--amber);font-weight:700;">.st回执</span>` : ""}
            <b style="color:var(--text-primary);">${escHtml(ev.character)}</b>
            <span style="color:var(--qq-blue);font-weight:600;">${escHtml((ev.deltas || []).join("，") || ev.new_card)}</span>
            <span style="color:var(--text-muted);">${escHtml(ev.message_preview || "")}</span>
          </div>
        `).join("") + `</div>`;
    }
    statesBox.innerHTML = stHtml;
    renderB1GalleryGrid();
    document.getElementById("b1RawTranscriptBox").textContent = d.raw_transcript_preview || "（无文本记录）";
  };

  if (document.getElementById("b1PaneChat").style.display !== "none") {
    requestAnimationFrame(() => setTimeout(renderSecondaryTabs, 0));
  } else {
    renderSecondaryTabs();
  }

  loadLogMountOptions();
  updateComposerMountHint();
  if (toastIt) showToast(`已提取 ${d.total_messages} 条消息与 ${(d.unique_images || []).length} 张图片`);
}

function renderB1GalleryGrid() {
  const gal = document.getElementById("b1ImageGallery");
  const batchBar = document.getElementById("b1GalleryBatchBar");
  const imgs = (STATE.activeSession && STATE.activeSession.unique_images) || [];
  const localImgs = imgs.filter(im => Boolean(im.local_path));
  if (batchBar) {
    batchBar.style.display = localImgs.length ? "flex" : "none";
    const cntEl = document.getElementById("b1GalSelCount");
    if (cntEl) cntEl.textContent = String(STATE.selectedGalleryPaths.size);
  }
  gal.innerHTML = imgs.length ? imgs.map(im => {
    const hasLocal = Boolean(im.local_path);
    const lp = im.local_path || "";
    const escLp = lp.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    const isSel = hasLocal && STATE.selectedGalleryPaths.has(lp);
    const src = hasLocal ? `/api/local-image?path=${encodeURIComponent(lp)}` : "";
    return `
      <div class="gal-card ${isSel ? "selected" : ""}"
        ${hasLocal ? `data-ctx-kind="b1-gallery-img" data-local-path="${escHtml(lp)}" data-sender="${escHtml(im.first_sender || "群图")}"` : ""}>
        ${hasLocal ? `
          <label class="gal-select-box" onclick="event.stopPropagation()">
            <input type="checkbox" ${isSel ? "checked" : ""} data-local-path="${escHtml(lp)}" onchange="toggleSelectGalleryImg(this.dataset.localPath, this.checked)" />
          </label>
          <img src="${escHtml(src)}" data-lb-src="${escHtml(src)}" loading="lazy" onclick="openLightbox(this.dataset.lbSrc)" />`
          : `<div style="height:140px;display:flex;align-items:center;justify-content:center;color:var(--text-muted);font-size:12px;background:var(--bg-subtle);">未缓存原图</div>`}
        <div class="gal-meta">
          <div style="font-weight:600;color:var(--text-primary);">${escHtml(im.first_sender)}${im.is_gif ? '<span class="gif-tag">GIF动图</span>' : ""}</div>
          <div>${im.width}×${im.height} · ${(im.first_time || "").split(" ")[1] || ""}</div>
        </div>
      </div>`;
  }).join("") : `<div class="empty-placeholder"><h3>当前记录中暂无图片</h3></div>`;
}

function toggleSelectGalleryImg(localPath, checked) {
  if (checked) STATE.selectedGalleryPaths.add(localPath);
  else STATE.selectedGalleryPaths.delete(localPath);
  renderB1GalleryGrid();
}

function selectAllGalleryImages(selectAll) {
  STATE.selectedGalleryPaths.clear();
  if (selectAll && STATE.activeSession) {
    (STATE.activeSession.unique_images || []).forEach(im => {
      if (im.local_path) STATE.selectedGalleryPaths.add(im.local_path);
    });
  }
  renderB1GalleryGrid();
}

async function batchGalleryAction(actionKind, singlePathOverride, insertIntoEditor) {
  const paths = singlePathOverride ? [singlePathOverride] : Array.from(STATE.selectedGalleryPaths);
  if (!paths.length) {
    showToast("请先勾选至少一张群聊图片");
    return;
  }
  const r = await fetch("/api/qq/gallery-action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      action: actionKind,
      image_paths: paths,
      doc_rel_path: STATE.currentDocPath || "",
    }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("图片操作失败：" + d.error);
    return;
  }
  if (actionKind === "copy_clipboard") {
    showToast("📋 已将图片文件复制到系统剪贴板，切到 QQ 可直接 Ctrl+V 发送！");
    return;
  }
  if (actionKind === "batch_export") {
    showToast(`📦 已批量导出 ${d.count} 张图片至 ${d.folder_rel}`);
    openExternalPath(d.folder_rel);
    return;
  }
  if (actionKind === "to_assets") {
    const saved = d.saved || [];
    if (insertIntoEditor && saved.length) {
      switchBlock("block3");
      if (STATE.currentDocIsRichHtml) {
        showToast(`已存入素材库：${saved[0].asset_rel}（请先打开一篇 Markdown 文档再插入）`);
        return;
      }
      const mdLines = saved.map(s => `![跑团群图](${s.md_href || s.asset_rel})`).join("\n");
      insertRawTextIntoB3Editor("\n" + mdLines + "\n");
      showToast(`📝 已存入世界书素材库并插入当前写作文档！`);
    } else {
      showToast(`📁 已将 ${saved.length} 张群图永久存入 workspace/assets/group_gallery/ 素材库！`);
    }
  }
}

async function copyExportedFileToClipboard(relPath) {
  const targetRel = relPath || STATE.lastExportedRelPath;
  if (!targetRel) {
    showToast("暂无刚导出的文件可复制");
    return;
  }
  const r = await fetch("/api/app/copy-file-clipboard", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rel_path: targetRel }),
  });
  const d = await r.json();
  if (d.ok) {
    showToast(`📋 已复制文件《${d.file_name}》！切到 QQ 群聊天框直接按 Ctrl + V 即可发出`, 4200);
  } else {
    showToast("复制文件失败：" + (d.error || "未知原因"));
  }
}

function copyLastExportFileToClipboard() {
  copyExportedFileToClipboard(STATE.lastExportedRelPath);
}

async function exportBaseLog(fmt) {
  if (!STATE.activeSession) { showToast("请先提取群聊记录"); return; }
  const r = await fetch("/api/qq/export-base", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ format: fmt }),
  });
  const d = await r.json();
  if (d.ok) {
    STATE.lastExportedRelPath = d.rel_path;
    const copyBtn = document.getElementById("b1CopyExportBtn");
    if (copyBtn) copyBtn.style.display = "inline-flex";
    showToast(`已导出至 ${d.rel_path}（可点右上角「📋 复制发群」直发 QQ）`);
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
  }
}

// ==================== [SECTION 2 · 板块二] Coloring Preview & Multi-Format Export (对应 backend/block2_render_routes.py) ====================
function setB2FilterMode(mode) {
  STATE.b2FilterMode = mode;
  document.querySelectorAll("[data-fmode]").forEach(b => b.classList.toggle("active", b.dataset.fmode === mode));
  refreshB2Preview();
}

async function loadProfileAndPreview() {
  if (!STATE.activeSession) return;
  const cid = STATE.activeSession.chat_id || "default";
  try {
    const r = await fetch(`/api/profiles/${encodeURIComponent(cid)}`);
    const d = await r.json();
    if (d.ok && d.profile) {
      const p = d.profile;
      STATE.speakerColors = p.speaker_colors || {};
      if (p.unfiltered_senders) {
        document.getElementById("b2ExemptInput").value = Array.isArray(p.unfiltered_senders)
          ? p.unfiltered_senders.join(", ")
          : p.unfiltered_senders;
      }
      if (p.speaker_style) document.getElementById("b2SpeakerStyle").value = p.speaker_style;
      document.getElementById("b2InjectStatus").checked = p.inject_status_events !== false;
      document.getElementById("b2DarkTheme").checked = Boolean(p.dark_theme);
      if (document.getElementById("b2HideRawCmds")) document.getElementById("b2HideRawCmds").checked = Boolean(p.hide_raw_commands);
      if (document.getElementById("b2HideTimestamps")) document.getElementById("b2HideTimestamps").checked = Boolean(p.hide_timestamps);
      if (document.getElementById("b2DiceBadges")) document.getElementById("b2DiceBadges").checked = p.highlight_dice_badges !== false;
      if (document.getElementById("b2NormPunct")) document.getElementById("b2NormPunct").checked = Boolean(p.normalize_cn_punct);
      if (document.getElementById("b2IncludeWhispers")) document.getElementById("b2IncludeWhispers").checked = p.include_private_whispers !== false;
    }
  } catch (_e) {}
  await refreshB2Preview();
}

function renderColorPickers() {
  const box = document.getElementById("b2ColorPickers");
  const entries = Object.entries(STATE.speakerColors);
  if (!entries.length) return;
  box.innerHTML = entries.map(([spk, hex]) => `
    <div class="color-item">
      <span style="color:${escHtml(hex)};">${escHtml(spk)}</span>
      <input type="color" value="${escHtml(hex)}" onchange="onSpeakerColorChange('${spk.replace(/'/g, "\\'")}', this.value)" />
    </div>
  `).join("");
}

function onSpeakerColorChange(spk, hex) {
  STATE.speakerColors[spk] = hex;
  saveProfileAndRefresh();
}

function getB2RenderOptionsPayload() {
  const darkCk = document.getElementById("b2DarkTheme").checked || STATE.studioSettings.theme_mode === "dark";
  const warmCk = !darkCk && STATE.studioSettings.theme_mode === "warm";
  return {
    filter_mode: STATE.b2FilterMode,
    unfiltered_senders: document.getElementById("b2ExemptInput").value,
    speaker_colors: STATE.speakerColors,
    speaker_style: document.getElementById("b2SpeakerStyle").value,
    inject_status_events: document.getElementById("b2InjectStatus").checked,
    dark_theme: darkCk,
    warm_theme: warmCk,
    expand_forwards: document.getElementById("b2ExpandForwards")?.checked || false,
    hide_raw_commands: document.getElementById("b2HideRawCmds")?.checked || false,
    hide_timestamps: document.getElementById("b2HideTimestamps")?.checked || false,
    highlight_dice_badges: document.getElementById("b2DiceBadges") ? document.getElementById("b2DiceBadges").checked : true,
    normalize_cn_punct: document.getElementById("b2NormPunct")?.checked || false,
    include_private_whispers: document.getElementById("b2IncludeWhispers") ? document.getElementById("b2IncludeWhispers").checked : true,
  };
}

async function saveProfileAndRefresh() {
  if (STATE.activeSession) {
    const cid = STATE.activeSession.chat_id || "default";
    fetch(`/api/profiles/${encodeURIComponent(cid)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        speaker_colors: STATE.speakerColors,
        unfiltered_senders: document.getElementById("b2ExemptInput").value,
        speaker_style: document.getElementById("b2SpeakerStyle").value,
        inject_status_events: document.getElementById("b2InjectStatus").checked,
        dark_theme: document.getElementById("b2DarkTheme").checked,
        hide_raw_commands: document.getElementById("b2HideRawCmds")?.checked || false,
        hide_timestamps: document.getElementById("b2HideTimestamps")?.checked || false,
        highlight_dice_badges: document.getElementById("b2DiceBadges") ? document.getElementById("b2DiceBadges").checked : true,
        normalize_cn_punct: document.getElementById("b2NormPunct")?.checked || false,
        include_private_whispers: document.getElementById("b2IncludeWhispers") ? document.getElementById("b2IncludeWhispers").checked : true,
      }),
    }).catch(() => {});
  }
  await refreshB2Preview();
}

async function refreshB2Preview() {
  if (!STATE.activeSession) return;
  const r = await fetch("/api/log/render-preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(getB2RenderOptionsPayload()),
  });
  const d = await r.json();
  if (!d.ok) return;
  STATE.speakerColors = d.speaker_colors || STATE.speakerColors;
  STATE.lastRenderedHtml = d.html;
  renderColorPickers();
  document.getElementById("b2PreviewFrame").srcdoc = d.html;
  const refDr = document.getElementById("b3RefDrawer");
  if (refDr && refDr.classList.contains("open")) {
    document.getElementById("b3RefFrame").srcdoc = d.html;
  }
  const extraFiltered = (d.filtered_cmd_count ? ` · 隐藏指令 ${d.filtered_cmd_count} 条` : "") +
    (d.filtered_whisper_count ? ` · 隐藏私聊暗线 ${d.filtered_whisper_count} 条` : "");
  document.getElementById("b2StatsBadge").textContent =
    `全量 ${d.full_count} 条 · 当前排版 ${d.clean_count} 条（过滤纯括号闲聊 ${d.filtered_ooc_count} 条${extraFiltered}）`;
}

const B2_EXPORT_FORMATS_META = {
  dual_md: {
    btnLabel: "双版本 (.md)",
    desc: "同时保存「有括号有图」与「无括号有图」两份 Markdown，可直接收入世界书或挂载右侧 AI 分析。",
  },
  rich_html: {
    btnLabel: "动图网页 (.html)",
    desc: "单文件离线彩色网页：完整保留全部 GIF 动图播放与可展开合并转发，发群后双击浏览器即看。",
  },
  print_pdf: {
    btnLabel: "印刷级 (.pdf)",
    desc: "A4 书籍级矢量排版 + 自动页码页脚，发到手机 QQ 或平板免解压直接点开阅读。",
  },
  word_doc: {
    btnLabel: "Word 文档 (.doc)",
    desc: "Office / WPS 兼容多部件排版文档（注：Word 自身会将动图定格首帧，看动图请选 .html）。",
  },
  replay_xlsx: {
    btnLabel: "视频台本 (.xlsx)",
    desc: "专为 B 站跑团 Replay 视频 UP 主设计的 6 列标准配音台词、立绘差分与音效备注工程表。",
  },
  sealdice_txt: {
    btnLabel: "海豹标准 (.txt)",
    desc: "海豹骰官方染色器兼容纯文本格式，方便导入任意第三方跑团工具链。",
  },
};

function selectB2ExportFormat(kind) {
  const meta = B2_EXPORT_FORMATS_META[kind] || B2_EXPORT_FORMATS_META.dual_md;
  STATE.b2SelectedExportKind = kind;
  document.querySelectorAll("#b2ExportFmtGrid .export-fmt-option").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.ekind === kind);
  });
  const descEl = document.getElementById("b2ExportFmtDesc");
  if (descEl) descEl.textContent = meta.desc;
  const confirmBtn = document.getElementById("b2ConfirmExportBtn");
  if (confirmBtn && !STATE._exportingLock) {
    confirmBtn.textContent = `📥 确认导出：${meta.btnLabel}`;
  }
}

function confirmB2SelectedExport() {
  exportRenderedLog(STATE.b2SelectedExportKind || "dual_md");
}

async function exportRenderedLog(kind) {
  if (!STATE.activeSession) { showToast("请先在「会话」页提取记录"); return; }
  if (STATE._exportingLock) { showToast("正在流式生成上一份导出文件，请稍候..."); return; }
  STATE._exportingLock = true;
  const confirmBtn = document.getElementById("b2ConfirmExportBtn");
  const meta = B2_EXPORT_FORMATS_META[kind] || B2_EXPORT_FORMATS_META.dual_md;
  if (confirmBtn) {
    confirmBtn.disabled = true;
    confirmBtn.textContent = `⏳ 正在导出 ${meta.btnLabel}...`;
  }
  try {
    showToast(kind === "print_pdf" ? "正在低内存流式渲染 A4 印刷级矢量 PDF..." : "正在流式生成导出文件...");
    const opts = getB2RenderOptionsPayload();
    // When exporting file, respect explicit b2DarkTheme checkbox rather than dark UI chrome unless checked
    opts.dark_theme = document.getElementById("b2DarkTheme").checked;
    opts.warm_theme = !opts.dark_theme && STATE.studioSettings.theme_mode === "warm";
    const r = await fetch("/api/log/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...opts,
        export_kind: kind,
        archive_images: document.getElementById("b2ArchiveImgs").checked,
        compress_images: document.getElementById("b2CompressImgs") ? document.getElementById("b2CompressImgs").checked : true,
        file_stem: document.getElementById("b2FileStem").value.trim(),
      }),
    });
    const d = await r.json();
    if (!d.ok) { showToast("导出失败：" + d.error); return; }
    const files = d.saved_files || [];
    if (files.length) {
      STATE.lastExportedRelPath = files[files.length - 1].rel_path;
      document.getElementById("b2OpenInB3Btn").style.display = "inline-flex";
      const copyBtn = document.getElementById("b2CopyFileBtn");
      if (copyBtn) copyBtn.style.display = "inline-flex";
      const bBtn = document.getElementById("b2OpenBrowserBtn");
      if (bBtn) {
        bBtn.style.display = /\.(html|doc|pdf|xlsx)$/i.test(STATE.lastExportedRelPath) ? "inline-flex" : "none";
        bBtn.textContent = /\.xlsx$/i.test(STATE.lastExportedRelPath) ? "用表格软件打开" : (/\.pdf$/i.test(STATE.lastExportedRelPath) ? "打开 PDF" : "浏览器打开看动图");
      }
    }
    showToast(`已导出 ${files.map(f => f.rel_path).join(" 、 ")}（点右上角「📋 复制文件发群」可直接粘到 QQ）`, 4200);
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
  } catch (err) {
    showToast("导出异常：" + (err.message || err));
  } finally {
    STATE._exportingLock = false;
    if (confirmBtn) {
      confirmBtn.disabled = false;
      const curMeta = B2_EXPORT_FORMATS_META[STATE.b2SelectedExportKind || "dual_md"] || B2_EXPORT_FORMATS_META.dual_md;
      confirmBtn.textContent = `📥 确认导出：${curMeta.btnLabel}`;
    }
  }
}

function openLastExportedInBrowser() {
  if (!STATE.lastExportedRelPath) return;
  if (/\.(html|pdf|xlsx)$/i.test(STATE.lastExportedRelPath)) {
    openExternalPath(STATE.lastExportedRelPath, "direct");
  } else {
    openDocInSystemBrowser(STATE.lastExportedRelPath);
  }
}

async function openLastExportedInB3() {
  if (!STATE.lastExportedRelPath) return;
  switchBlock("block3");
  STATE.currentModule = "logs";
  await loadWorkspaceTree();
  await openWorkspaceDoc(STATE.lastExportedRelPath);
}

// ==================== [SECTION 3 · 板块三] Clean Notion/Typora Writing & Categorized Worldbook Studio (对应 backend/block3_writing_routes.py) ====================
async function loadWorkspaceTree() {
  const r = await fetch("/api/workspace/tree");
  const d = await r.json();
  if (!d.ok) return;
  STATE.workspaceModules = d.modules || [];
  renderB3Sidebar();
  renderB4LoreQuickList();
  if (!STATE.currentDocPath) {
    const mod = STATE.workspaceModules.find(m => m.id === STATE.currentModule) || STATE.workspaceModules[0];
    if (mod && mod.files && mod.files.length) {
      openWorkspaceDoc(mod.files[0].rel_path);
    }
  }
}

function getEffectiveTargetFolder() {
  if (STATE.b3SelectedFolderRel && STATE.b3SelectedFolderRel.startsWith(STATE.currentModule + "/")) {
    return STATE.b3SelectedFolderRel;
  }
  return STATE.currentModule;
}

function resetB3TargetSubdir() {
  STATE.b3SelectedFolderRel = "";
  renderB3Sidebar();
}

function getCategoryDisplayName(modId) {
  const m = STATE.workspaceModules.find(x => x.id === modId);
  if (m && m.label) return m.label;
  return MODULE_CLEAN_NAMES[modId] || modId;
}

function renderB3Sidebar() {
  const tabsBox = document.getElementById("b3ModuleTabs");
  tabsBox.dataset.ctxKind = "b3-cats-area";
  tabsBox.innerHTML = STATE.workspaceModules.map(m => {
    const iconHtml = m.icon_url
      ? `<img class="cat-custom-icon" src="${escHtml(m.icon_url)}" alt="" />`
      : "";
    return `
      <button class="cat-item ${m.id === STATE.currentModule ? "active" : ""}"
        data-ctx-kind="b3-category"
        data-cat-id="${escHtml(m.id)}"
        data-cat-label="${escHtml(m.label)}"
        data-cat-icon="${escHtml(m.icon || "")}"
        data-cat-builtin="${m.builtin ? "1" : "0"}"
        onclick="selectB3Module('${m.id.replace(/'/g, "\\'")}')">
        <span class="cat-item-left">
          ${iconHtml}
          <span class="cat-item-label">${escHtml(m.label)}</span>
        </span>
        <span class="cat-count">${(m.files || []).length}</span>
      </button>
    `;
  }).join("");

  const curMod = STATE.workspaceModules.find(m => m.id === STATE.currentModule);
  const folders = curMod ? (curMod.folders || []) : [];
  const files = curMod ? (curMod.files || []) : [];

  // Target directory breadcrumb bar
  const effDir = getEffectiveTargetFolder();
  const curCatName = getCategoryDisplayName(STATE.currentModule);
  const prettyDir = effDir === STATE.currentModule
    ? curCatName
    : `${curCatName} / ${effDir.slice(STATE.currentModule.length + 1)}`;
  const dirLabel = document.getElementById("b3TargetDirLabel");
  const resetBtn = document.getElementById("b3ResetDirBtn");
  const chronBtn = document.getElementById("b3ChronicleBtn");
  if (dirLabel) dirLabel.textContent = `当前目录: ${prettyDir}`;
  if (resetBtn) resetBtn.style.display = effDir !== STATE.currentModule ? "inline-block" : "none";
  if (chronBtn) {
    chronBtn.style.display = STATE.currentModule === "logs" ? "inline-block" : "none";
    chronBtn.textContent = STATE.b3ChronicleOpen ? "📄 文档视图" : "🗓️ 时间轴";
  }

  const filesBox = document.getElementById("b3FileList");
  filesBox.dataset.ctxKind = "b3-files-area";
  if (!folders.length && !files.length) {
    filesBox.innerHTML = `<div style="padding:18px 10px;font-size:12.5px;color:var(--text-muted);text-align:center;">暂无内容，点击上方「+ 新建文档」或「+ 文件夹」，也可右键栏目或文件夹进行设置</div>`;
    return;
  }

  const childrenFoldersByParent = {};
  folders.forEach(fd => {
    (childrenFoldersByParent[fd.parent_rel] = childrenFoldersByParent[fd.parent_rel] || []).push(fd);
  });
  const filesByFolder = {};
  files.forEach(f => {
    const fdir = f.folder_rel || STATE.currentModule;
    (filesByFolder[fdir] = filesByFolder[fdir] || []).push(f);
  });

  function renderFileItem(f, depth) {
    const padLeft = 10 + depth * 14;
    const active = f.rel_path === STATE.currentDocPath ? "active" : "";
    return `
      <div class="file-row ${active}"
        data-ctx-kind="b3-file"
        data-file-rel="${escHtml(f.rel_path)}"
        data-file-name="${escHtml(f.name)}"
        style="padding-left:${padLeft}px;"
        onclick="openWorkspaceDoc(this.dataset.fileRel)">
        <div class="f-title">${escHtml(f.name)}</div>
        <div class="f-meta">${escHtml(f.mtime)} · ${(f.size / 1024).toFixed(1)} KB</div>
      </div>`;
  }

  function renderFolderNode(fd) {
    const collapsed = STATE.collapsedFolders.has(fd.rel_path);
    const isSel = STATE.b3SelectedFolderRel === fd.rel_path;
    const padLeft = 8 + (fd.depth - 1) * 14;
    const escRel = fd.rel_path.replace(/'/g, "\\'");
    const arrow = collapsed ? "▸" : "▾";
    const folderIconHtml = fd.icon_url
      ? `<img class="folder-custom-icon" src="${escHtml(fd.icon_url)}" alt="" />`
      : `<span style="flex-shrink:0;">📁</span>`;
    let htmlOut = `
      <div class="folder-row ${isSel ? "selected-dir" : ""}"
        data-ctx-kind="b3-folder"
        data-folder-rel="${escHtml(fd.rel_path)}"
        data-folder-name="${escHtml(fd.name)}"
        data-folder-icon="${escHtml(fd.icon || "")}"
        title="${escHtml(fd.sub_dir)}（右键新建文档、子文件夹、换图标或重命名）"
        style="padding-left:${padLeft}px;"
        onclick="onFolderRowClick(this.dataset.folderRel)">
        <div class="folder-row-left">
          <span style="font-size:11px;color:var(--text-muted);width:10px;flex-shrink:0;">${arrow}</span>
          ${folderIconHtml}
          <span class="folder-row-name">${escHtml(fd.name)}</span>
          <span style="font-size:11px;color:var(--text-muted);font-weight:400;flex-shrink:0;">(${fd.total_file_count || 0})</span>
        </div>
      </div>`;
    if (!collapsed) {
      const subFolders = childrenFoldersByParent[fd.rel_path] || [];
      subFolders.forEach(sf => { htmlOut += renderFolderNode(sf); });
      const subFiles = filesByFolder[fd.rel_path] || [];
      subFiles.forEach(f => { htmlOut += renderFileItem(f, fd.depth); });
      if (!subFolders.length && !subFiles.length) {
        htmlOut += `<div style="padding:4px 10px 6px ${padLeft + 22}px;font-size:11.5px;color:var(--text-muted);">空文件夹（右键新建文档或子文件夹）</div>`;
      }
    }
    return htmlOut;
  }

  let treeHtml = "";
  (childrenFoldersByParent[STATE.currentModule] || []).forEach(fd => {
    treeHtml += renderFolderNode(fd);
  });
  (filesByFolder[STATE.currentModule] || []).forEach(f => {
    treeHtml += renderFileItem(f, 0);
  });
  filesBox.innerHTML = treeHtml;
}

function onFolderRowClick(folderRel) {
  if (STATE.b3SelectedFolderRel === folderRel) {
    if (STATE.collapsedFolders.has(folderRel)) STATE.collapsedFolders.delete(folderRel);
    else STATE.collapsedFolders.add(folderRel);
  } else {
    STATE.b3SelectedFolderRel = folderRel;
    STATE.collapsedFolders.delete(folderRel);
  }
  renderB3Sidebar();
}

function selectB3Module(modId) {
  STATE.currentModule = modId;
  if (modId !== "logs" && STATE.b3ChronicleOpen) {
    STATE.b3ChronicleOpen = false;
    applyB3ViewVisibility();
  }
  if (!STATE.b3SelectedFolderRel.startsWith(modId + "/")) {
    STATE.b3SelectedFolderRel = "";
  }
  renderB3Sidebar();
}

function toggleB3Sidebar() {
  STATE.b3SidebarCollapsed = !STATE.b3SidebarCollapsed;
  const sb = document.getElementById("b3Sidebar");
  const btn = document.getElementById("b3ToggleSidebarBtn");
  if (sb) sb.classList.toggle("collapsed", STATE.b3SidebarCollapsed);
  if (btn) btn.textContent = STATE.b3SidebarCollapsed ? "»" : "«";
}

function updateB3WordCountBadge(text) {
  const el = document.getElementById("b3WordCountBadge");
  if (!el) return;
  const raw = String(text || "");
  const nonWs = raw.replace(/\s+/g, "").length;
  const mins = Math.max(1, Math.ceil(nonWs / 420));
  el.textContent = nonWs > 0 ? `${nonWs.toLocaleString()} 字 · 约 ${mins} 分钟` : "0 字";
}

function refreshB3TocOutline() {
  const listEl = document.getElementById("b3TocList");
  if (!listEl) return;
  const previewInner = document.getElementById("b3PreviewInner");
  const headings = previewInner ? Array.from(previewInner.querySelectorAll("h1, h2, h3")) : [];
  if (!headings.length) {
    listEl.innerHTML = `<div style="padding:12px 8px;font-size:12px;color:var(--text-muted);">使用 # / ## / ### 标题后自动生成章节大纲</div>`;
    return;
  }
  listEl.innerHTML = headings.map(h => {
    const lvl = parseInt((h.tagName || "H2").slice(1), 10) || 2;
    const ln = parseInt(h.getAttribute("data-src-line") || "1", 10);
    const pad = (lvl - 1) * 12 + 6;
    return `<button type="button" class="toc-entry" style="padding-left:${pad}px;font-weight:${lvl === 1 ? 700 : 500};" onclick="scrollToTocHeading(${ln})">${escHtml(h.textContent || "")}</button>`;
  }).join("");
}

function toggleB3TocOutline() {
  STATE.b3TocOpen = !STATE.b3TocOpen;
  const panel = document.getElementById("b3TocPanel");
  if (panel) panel.style.display = (STATE.b3TocOpen && !STATE.currentDocIsRichHtml && !STATE.b3ChronicleOpen) ? "flex" : "none";
  if (STATE.b3TocOpen) refreshB3TocOutline();
}

function scrollToTocHeading(lineNo) {
  if (STATE.b3ViewMode === "edit") {
    scrollEditorToLine(lineNo, true);
    return;
  }
  const sec = document.getElementById(`md-sec-${lineNo}`);
  if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function loadDocBacklinks(relPath) {
  const box = document.getElementById("b3BacklinksBox");
  if (!box) return;
  if (!relPath || STATE.currentDocIsRichHtml) {
    box.style.display = "none";
    return;
  }
  try {
    const r = await fetch(`/api/workspace/backlinks?path=${encodeURIComponent(relPath)}`);
    const d = await r.json();
    const links = (d.ok && d.backlinks) ? d.backlinks : [];
    if (!links.length) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    box.style.display = "block";
    box.innerHTML = `
      <div style="font-size:12.5px;font-weight:700;color:var(--text-secondary);">🔗 提及本词条的反向链接 (${links.length})</div>
      ${links.map(bl => {
        return `
          <div class="backlink-card" data-doc-rel="${escHtml(bl.rel_path)}" data-jump-line="${bl.line_no || 1}" onclick="openWorkspaceDoc(this.dataset.docRel, { jumpToLine: Number(this.dataset.jumpLine) })">
            <div style="display:flex;align-items:center;justify-content:space-between;font-size:12.5px;">
              <b style="color:var(--qq-blue);">${bl.is_wikilink ? "[[双链]] " : ""}${escHtml(bl.name)}</b>
              <span style="font-size:11px;color:var(--text-muted);">${escHtml(bl.category_label)} · 第 ${bl.line_no || 1} 行</span>
            </div>
            ${bl.snippet ? `<div style="font-size:12px;color:var(--text-secondary);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(bl.snippet)}</div>` : ""}
          </div>`;
      }).join("")}
    `;
  } catch (_e) {
    box.style.display = "none";
  }
}

async function stepFateClockAtLine(lineIdx, delta) {
  if (STATE.currentDocIsRichHtml) return;
  const ta = document.getElementById("b3Editor");
  const lines = ta.value.replace(/\r\n/g, "\n").split("\n");
  if (lineIdx < 0 || lineIdx >= lines.length) return;
  const ln = lines[lineIdx];
  const m = ln.match(/^(.*【命刻】[^`0-9\n]+?`?)(\d+)(\s*\/\s*)(\d+)(`?\s*)$/);
  if (!m) return;
  const cur = parseInt(m[2], 10);
  const max = Math.max(1, parseInt(m[4], 10));
  const nextVal = Math.max(0, Math.min(max, cur + delta));
  if (nextVal === cur) return;
  lines[lineIdx] = `${m[1]}${nextVal}${m[3]}${max}${m[5]}`;
  ta.value = lines.join("\n");
  document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(ta.value);
  if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
  updateB3WordCountBadge(ta.value);
  STATE.editorDirty = true;
  await saveCurrentDoc({ silent: true });
  showToast(`⏳ 命刻进度已更新为 ${nextVal} / ${max}`);
}

function getDocScrollMap() {
  try {
    return JSON.parse(localStorage.getItem("trpg_doc_scroll_v1") || "{}");
  } catch (_e) {
    return {};
  }
}

function onB3PreviewScroll() {
  if (!STATE.currentDocPath || STATE.currentDocIsRichHtml) return;
  clearTimeout(STATE._scrollSaveTimer);
  STATE._scrollSaveTimer = setTimeout(() => {
    const pv = document.getElementById("b3Preview");
    if (!pv) return;
    const map = getDocScrollMap();
    map[STATE.currentDocPath] = Math.round(pv.scrollTop);
    const keys = Object.keys(map);
    if (keys.length > 80) delete map[keys[0]];
    localStorage.setItem("trpg_doc_scroll_v1", JSON.stringify(map));
  }, 220);
}

function scrollEditorToLine(lineNo, focusIt) {
  const ta = document.getElementById("b3Editor");
  if (!ta || lineNo <= 1) {
    if (ta && focusIt) ta.focus();
    return;
  }
  const lines = ta.value.split("\n");
  const targetIdx = Math.min(lines.length - 1, Math.max(0, lineNo - 1));
  let charPos = 0;
  for (let i = 0; i < targetIdx; i++) charPos += lines[i].length + 1;
  const lineHeightPx = 27.5;
  ta.scrollTop = Math.max(0, (targetIdx - 3) * lineHeightPx);
  if (focusIt) {
    ta.focus();
    ta.setSelectionRange(charPos, charPos + (lines[targetIdx] || "").length);
  }
}

function getTopVisiblePreviewLine() {
  const pv = document.getElementById("b3Preview");
  if (!pv || pv.scrollTop < 20) return 1;
  const pvRect = pv.getBoundingClientRect();
  const blocks = pv.querySelectorAll("[data-src-line]");
  for (const b of blocks) {
    const r = b.getBoundingClientRect();
    if (r.bottom >= pvRect.top + 24) {
      return parseInt(b.getAttribute("data-src-line") || "1", 10) || 1;
    }
  }
  return 1;
}

async function openWorkspaceDoc(relPath, opts) {
  const r = await fetch(`/api/workspace/file?path=${encodeURIComponent(relPath)}`);
  const d = await r.json();
  if (!d.ok) { showToast("打开失败：" + d.error); return; }

  STATE.b3ChronicleOpen = false;
  const chronPane = document.getElementById("b3ChroniclePane");
  if (chronPane) chronPane.style.display = "none";

  STATE.currentDocPath = relPath;
  const parts = relPath.split("/");
  const folder = parts[0];
  if (folder) STATE.currentModule = folder;
  if (parts.length > 2) {
    STATE.b3SelectedFolderRel = parts.slice(0, -1).join("/");
  }
  document.getElementById("b3DocPathInput").value = relPath;

  const editor = document.getElementById("b3Editor");
  const wys = document.getElementById("b3WysiwygEditor");
  const preview = document.getElementById("b3Preview");
  const richFrame = document.getElementById("b3RichDocFrame");
  const formatBar = document.getElementById("b3FormatBar");
  const richBanner = document.getElementById("b3RichDocBanner");
  const modeSeg = document.getElementById("b3ModeSegmented");
  const saveBtn = document.getElementById("b3SaveBtn");
  const histBtn = document.getElementById("b3HistoryBtn");
  const pdfBtn = document.getElementById("b3ExportPdfBtn");

  // Safe rich HTML / Word .doc / embedded PDF viewer — NEVER put Base64 HTML or PDF bytes into <textarea>!
  if (d.pdf_embed_only) {
    STATE.currentDocIsRichHtml = true;
    STATE.editorDirty = false;
    editor.value = "";
    editor.style.display = "none";
    if (wys) wys.style.display = "none";
    preview.style.display = "none";
    document.getElementById("b3TocPanel").style.display = "none";
    formatBar.style.display = "none";
    modeSeg.style.visibility = "hidden";
    saveBtn.style.display = "none";
    if (histBtn) histBtn.style.display = "none";
    if (pdfBtn) pdfBtn.style.display = "none";
    richBanner.style.display = "flex";
    richFrame.style.display = "block";
    const pageHash = (opts && opts.pdfPage) ? `#page=${opts.pdfPage}` : "";
    richFrame.src = `/api/workspace/raw-file?path=${encodeURIComponent(relPath)}${pageHash}`;
    document.getElementById("b3SaveHint").textContent = `PDF 规则书阅读 (${(d.size / 1024 / 1024).toFixed(1)} MB)`;
    updateB3WordCountBadge("");
  } else if (d.rich_html_only) {
    STATE.currentDocIsRichHtml = true;
    STATE.editorDirty = false;
    editor.value = "";
    editor.style.display = "none";
    if (wys) wys.style.display = "none";
    preview.style.display = "none";
    document.getElementById("b3TocPanel").style.display = "none";
    formatBar.style.display = "none";
    modeSeg.style.visibility = "hidden";
    saveBtn.style.display = "none";
    if (histBtn) histBtn.style.display = "none";
    if (pdfBtn) pdfBtn.style.display = "none";
    richBanner.style.display = "flex";
    richFrame.style.display = "block";
    richFrame.src = `/api/workspace/raw-html?path=${encodeURIComponent(relPath)}`;
    document.getElementById("b3SaveHint").textContent = `富文本预览 (${(d.size / 1024).toFixed(0)} KB)`;
    updateB3WordCountBadge("");
  } else {
    STATE.currentDocIsRichHtml = false;
    STATE.editorDirty = false;
    richBanner.style.display = "none";
    richFrame.style.display = "none";
    richFrame.removeAttribute("src");
    formatBar.style.display = d.readonly_binary ? "none" : "flex";
    modeSeg.style.visibility = d.readonly_binary ? "hidden" : "visible";
    saveBtn.style.display = d.readonly_binary ? "none" : "inline-flex";
    if (histBtn) histBtn.style.display = d.readonly_binary ? "none" : "inline-flex";
    if (pdfBtn) pdfBtn.style.display = "inline-flex";
    editor.value = d.content || "";
    updateB3WordCountBadge(editor.value);
    document.getElementById("b3SaveHint").textContent = d.readonly_binary ? "只读解析视图" : (d.truncated ? "大文件安全截断预览" : "已保存");
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(editor.value);
    if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
    refreshB3TocOutline();
    loadDocBacklinks(relPath);

    // Requirement 1: Opening any document enters "阅读" (preview) view first!
    setB3ViewMode("preview", true);
    if (opts && opts.jumpToLine && opts.jumpToLine > 1) {
      setTimeout(() => {
        const targetEl = preview.querySelector(`[data-src-line="${opts.jumpToLine}"]`) ||
          Array.from(preview.querySelectorAll("[data-src-line]")).find(el => parseInt(el.getAttribute("data-src-line") || "0", 10) >= opts.jumpToLine);
        if (targetEl) targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 45);
    } else {
      const savedTop = getDocScrollMap()[relPath] || 0;
      preview.scrollTop = savedTop;
    }
  }
  renderB3Sidebar();
  updateComposerMountHint();
}

function setB3ViewMode(mode, skipScrollSync) {
  const prevMode = STATE.b3ViewMode;
  let anchorLine = 1;
  if (!skipScrollSync && !STATE.currentDocIsRichHtml && prevMode === "preview" && (mode === "edit" || mode === "split")) {
    anchorLine = getTopVisiblePreviewLine();
  }
  if (STATE.b3WysiwygActive && prevMode !== "preview" && mode === "preview") {
    syncWysiwygToEditor();
  }
  STATE.b3ViewMode = mode;
  document.querySelectorAll("[data-vmode]").forEach(b => b.classList.toggle("active", b.dataset.vmode === mode));
  applyB3ViewVisibility();
  if (anchorLine > 1 && !STATE.b3WysiwygActive) {
    setTimeout(() => scrollEditorToLine(anchorLine, mode === "edit"), 20);
  }
}

function applyB3ViewVisibility() {
  const chronPane = document.getElementById("b3ChroniclePane");
  const editor = document.getElementById("b3Editor");
  const wys = document.getElementById("b3WysiwygEditor");
  const preview = document.getElementById("b3Preview");
  const tocPanel = document.getElementById("b3TocPanel");
  if (STATE.b3ChronicleOpen) {
    editor.style.display = "none";
    if (wys) wys.style.display = "none";
    preview.style.display = "none";
    if (tocPanel) tocPanel.style.display = "none";
    if (chronPane) chronPane.style.display = "block";
    return;
  }
  if (chronPane) chronPane.style.display = "none";
  if (STATE.currentDocIsRichHtml) return;

  const showEditPane = STATE.b3ViewMode !== "preview";
  const editTools = document.getElementById("b3EditToolsGroup");
  if (editTools) editTools.style.display = showEditPane ? "flex" : "none";
  if (STATE.b3WysiwygActive && wys) {
    editor.style.display = "none";
    wys.style.display = showEditPane ? "block" : "none";
    if (showEditPane) syncEditorToWysiwyg();
  } else {
    if (wys) wys.style.display = "none";
    editor.style.display = showEditPane ? "block" : "none";
  }
  preview.style.display = STATE.b3ViewMode === "edit" ? "none" : "block";
  if (tocPanel) tocPanel.style.display = (STATE.b3TocOpen && STATE.b3ViewMode !== "edit") ? "flex" : "none";
}

// Pain point #27: Optional Typora-like WYSIWYG Visual Editing Mode
function syncEditorToWysiwyg() {
  const wys = document.getElementById("b3WysiwygEditor");
  const ta = document.getElementById("b3Editor");
  if (!wys || !ta) return;
  wys.innerHTML = renderMarkdown(ta.value);
}

function wysiwygDomNodeToMd(node) {
  if (node.nodeType === Node.TEXT_NODE) return node.nodeValue || "";
  if (node.nodeType !== Node.ELEMENT_NODE) return "";
  const tag = (node.tagName || "").toUpperCase();
  if (node.classList && node.classList.contains("fate-clock-widget")) {
    const txt = node.textContent || "";
    const m = txt.match(/【命刻】([^\n]+?)\s*进度：(\d+)\s*\/\s*(\d+)/);
    if (m) return `\n### 【命刻】${m[1].trim()} \`${m[2]} / ${m[3]}\`\n`;
  }
  if (node.classList && node.classList.contains("wiki-chip")) {
    return `[[${(node.textContent || "").trim()}]]`;
  }
  const inner = Array.from(node.childNodes).map(wysiwygDomNodeToMd).join("");
  if (tag === "H1") return `\n# ${inner.trim()}\n`;
  if (tag === "H2") return `\n## ${inner.trim()}\n`;
  if (tag === "H3") return `\n### ${inner.trim()}\n`;
  if (tag === "STRONG" || tag === "B") return `**${inner}**`;
  if (tag === "EM" || tag === "I") return `*${inner}*`;
  if (tag === "CODE" && (!node.parentElement || node.parentElement.tagName.toUpperCase() !== "PRE")) return `\`${inner}\``;
  if (tag === "PRE") return `\n\`\`\`\n${(node.textContent || "").trim()}\n\`\`\`\n`;
  if (tag === "BLOCKQUOTE") return `\n> ${inner.trim().replace(/\n/g, "\n> ")}\n`;
  if (tag === "LI") return `- ${inner.trim()}\n`;
  if (tag === "UL" || tag === "OL") return `\n${inner}\n`;
  if (tag === "HR") return `\n---\n`;
  if (tag === "BR") return "\n";
  if (tag === "IMG") {
    const mdSrc = node.getAttribute("data-md-src") || node.getAttribute("src") || "";
    const alt = node.getAttribute("alt") || "配图";
    return `![${alt}](${mdSrc})`;
  }
  if (tag === "A") return `[${inner}](${node.getAttribute("href") || ""})`;
  if (tag === "TABLE") {
    const rows = Array.from(node.querySelectorAll("tr")).map(tr =>
      Array.from(tr.querySelectorAll("th, td")).map(c => (c.textContent || "").trim().replace(/\|/g, "\\|"))
    ).filter(r => r.length > 0);
    if (!rows.length) return "";
    const cols = Math.max(...rows.map(r => r.length));
    let tOut = "\n| " + rows[0].join(" | ") + " |\n| " + Array(cols).fill("---").join(" | ") + " |\n";
    for (let i = 1; i < rows.length; i++) tOut += "| " + rows[i].join(" | ") + " |\n";
    return tOut + "\n";
  }
  if (tag === "P" || tag === "DIV") return `${inner.trim()}\n\n`;
  return inner;
}

function syncWysiwygToEditor() {
  const wys = document.getElementById("b3WysiwygEditor");
  const ta = document.getElementById("b3Editor");
  if (!wys || !ta) return;
  const md = Array.from(wys.childNodes).map(wysiwygDomNodeToMd).join("").replace(/\n{3,}/g, "\n\n").trim() + "\n";
  ta.value = md;
  updateB3WordCountBadge(ta.value);
}

function toggleB3WysiwygMode() {
  if (STATE.currentDocIsRichHtml) return;
  if (STATE.b3WysiwygActive) {
    syncWysiwygToEditor();
    STATE.b3WysiwygActive = false;
  } else {
    STATE.b3WysiwygActive = true;
    if (STATE.b3ViewMode === "preview") STATE.b3ViewMode = "edit";
    document.querySelectorAll("[data-vmode]").forEach(b => b.classList.toggle("active", b.dataset.vmode === STATE.b3ViewMode));
  }
  const btn = document.getElementById("b3WysiwygToggleBtn");
  if (btn) {
    btn.style.color = STATE.b3WysiwygActive ? "var(--qq-blue)" : "";
    btn.style.fontWeight = STATE.b3WysiwygActive ? "700" : "";
    btn.textContent = STATE.b3WysiwygActive ? "✓ 所见即所得(点此回源码)" : "✨ 所见即所得";
  }
  applyB3ViewVisibility();
  document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(document.getElementById("b3Editor").value);
}

function onWysiwygInput() {
  STATE.editorDirty = true;
  document.getElementById("b3SaveHint").textContent = "● 未保存";
  clearTimeout(STATE._mdTimer);
  STATE._mdTimer = setTimeout(() => {
    syncWysiwygToEditor();
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(document.getElementById("b3Editor").value);
    refreshB3TocOutline();
  }, 220);
}

function onEditorInput() {
  STATE.editorDirty = true;
  document.getElementById("b3SaveHint").textContent = "● 未保存";
  const val = document.getElementById("b3Editor").value;
  updateB3WordCountBadge(val);
  clearTimeout(STATE._mdTimer);
  STATE._mdTimer = setTimeout(() => {
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(val);
    refreshB3TocOutline();
  }, 120);
}

async function saveCurrentDoc(opts) {
  const silent = Boolean(opts && opts.silent);
  if (STATE.currentDocIsRichHtml) return;
  if (STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") {
    syncWysiwygToEditor();
  }
  const targetDir = getEffectiveTargetFolder();
  let relPath = document.getElementById("b3DocPathInput").value.trim().replace(/\\/g, "/");
  if (!relPath) {
    if (silent) return;
    relPath = `${targetDir}/新世界书词条_${Date.now()}.md`;
  }
  if (!relPath.includes("/")) relPath = `${targetDir}/${relPath}`;
  const r = await fetch("/api/workspace/file", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      rel_path: relPath,
      content: document.getElementById("b3Editor").value,
      force_snapshot: !silent,
    }),
  });
  const d = await r.json();
  if (d.ok) {
    STATE.editorDirty = false;
    STATE.currentDocPath = d.rel_path;
    document.getElementById("b3DocPathInput").value = d.rel_path;
    const nowStr = new Date().toTimeString().slice(0, 8);
    document.getElementById("b3SaveHint").textContent = silent ? `✓ 已自动保存 ${nowStr}` : "已保存";
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
    loadDocBacklinks(d.rel_path);
    if (!silent) showToast("已保存文档（已记入时光机历史版本）");
  }
}

function openCreateFolderModal(parentOverride) {
  const parentDir = parentOverride || getEffectiveTargetFolder();
  STATE._wsModalCtx = { kind: "create_folder", parentDir };
  document.getElementById("wsCreateModalTitle").textContent = "新建分类文件夹（支持多级世界书）";
  document.getElementById("wsCreateModalDesc").textContent = `将在「${parentDir}」下创建新文件夹；输入如“西征·殇天环雨/神明与教会”可一次建多级目录。`;
  document.getElementById("wsCreateInputLabel").textContent = "文件夹名称";
  document.getElementById("wsCreateConfirmBtn").textContent = "创建";
  const inp = document.getElementById("wsCreateInput");
  inp.value = "";
  inp.placeholder = "例如：西征·殇天环雨 或 势力与国家";
  document.getElementById("wsCreateModal").classList.add("open");
  setTimeout(() => inp.focus(), 40);
}

function openCreateDocModal(folderOverride) {
  const targetDir = folderOverride || getEffectiveTargetFolder();
  STATE._wsModalCtx = { kind: "create_doc", targetDir };
  document.getElementById("wsCreateModalTitle").textContent = "新建世界书词条 / 创作文档";
  document.getElementById("wsCreateModalDesc").textContent = `文档将保存在目录：「${targetDir}」`;
  document.getElementById("wsCreateInputLabel").textContent = "文档标题";
  document.getElementById("wsCreateConfirmBtn").textContent = "创建";
  const inp = document.getElementById("wsCreateInput");
  inp.value = "";
  inp.placeholder = "例如：荒原蒸汽城邦设定.md";
  document.getElementById("wsCreateModal").classList.add("open");
  setTimeout(() => inp.focus(), 40);
}

function openRenameFolderModal(relPath, curName) {
  STATE._wsModalCtx = { kind: "rename_folder", relPath };
  document.getElementById("wsCreateModalTitle").textContent = "重命名文件夹";
  document.getElementById("wsCreateModalDesc").textContent = `原路径：${relPath}`;
  document.getElementById("wsCreateInputLabel").textContent = "新文件夹名称";
  document.getElementById("wsCreateConfirmBtn").textContent = "保存重命名";
  const inp = document.getElementById("wsCreateInput");
  inp.value = curName || "";
  document.getElementById("wsCreateModal").classList.add("open");
  setTimeout(() => inp.focus(), 40);
}

function openEditCategoryModal(catId, curLabel) {
  STATE._wsModalCtx = { kind: "edit_category", catId };
  document.getElementById("wsCreateModalTitle").textContent = "编辑栏目名称";
  document.getElementById("wsCreateModalDesc").textContent = `修改写作区栏目「${curLabel}」的显示名称：`;
  document.getElementById("wsCreateInputLabel").textContent = "栏目名称";
  document.getElementById("wsCreateConfirmBtn").textContent = "保存";
  const inp = document.getElementById("wsCreateInput");
  inp.value = curLabel || "";
  inp.placeholder = "例如：世界书与设定集";
  document.getElementById("wsCreateModal").classList.add("open");
  setTimeout(() => { inp.focus(); inp.select(); }, 40);
}

function openAddCategoryModal() {
  STATE._wsModalCtx = { kind: "add_category" };
  document.getElementById("wsCreateModalTitle").textContent = "增加新的写作栏目";
  document.getElementById("wsCreateModalDesc").textContent = "将在写作区左侧栏目栏新增一个独立分类目录，之后也可右键为它设置专属图标。";
  document.getElementById("wsCreateInputLabel").textContent = "新栏目名称";
  document.getElementById("wsCreateConfirmBtn").textContent = "创建栏目";
  const inp = document.getElementById("wsCreateInput");
  inp.value = "";
  inp.placeholder = "例如：怪物与BOSS图鉴 / 奇物与装备库";
  document.getElementById("wsCreateModal").classList.add("open");
  setTimeout(() => inp.focus(), 40);
}

async function deleteCustomCategory(catId, catLabel) {
  let r = await fetch(`/api/workspace/category?id=${encodeURIComponent(catId)}`, { method: "DELETE" });
  let d = await r.json();
  if (r.status === 409 && d.non_empty) {
    if (!confirm(`自定义栏目「${catLabel}」内含有文档，确定连同内部所有文档一并删除吗？`)) return;
    r = await fetch(`/api/workspace/category?id=${encodeURIComponent(catId)}&force=1`, { method: "DELETE" });
    d = await r.json();
  }
  if (!d.ok) {
    showToast("删除栏目失败：" + d.error);
    return;
  }
  if (STATE.currentModule === catId) {
    STATE.currentModule = "lore";
    STATE.b3SelectedFolderRel = "";
  }
  await loadWorkspaceTree();
  showToast(`已删除栏目「${catLabel}」`);
}

function closeWsCreateModal() {
  document.getElementById("wsCreateModal").classList.remove("open");
  STATE._wsModalCtx = null;
}

async function confirmWsCreateModal() {
  const ctx = STATE._wsModalCtx;
  if (!ctx) return;
  const val = document.getElementById("wsCreateInput").value.trim();
  if (!val) { showToast("请输入名称"); return; }

  if (ctx.kind === "create_folder") {
    const r = await fetch("/api/workspace/folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent_rel: ctx.parentDir, folder_name: val }),
    });
    const d = await r.json();
    if (!d.ok) { showToast("创建失败：" + d.error); return; }
    STATE.b3SelectedFolderRel = d.rel_path;
    STATE.collapsedFolders.delete(d.rel_path);
    closeWsCreateModal();
    await loadWorkspaceTree();
    showToast(`已创建文件夹：${d.rel_path}`);
  } else if (ctx.kind === "rename_folder") {
    const r = await fetch("/api/workspace/folder", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: ctx.relPath, new_name: val }),
    });
    const d = await r.json();
    if (!d.ok) { showToast("重命名失败：" + d.error); return; }
    if (STATE.b3SelectedFolderRel === ctx.relPath) {
      STATE.b3SelectedFolderRel = d.rel_path;
    } else if (STATE.b3SelectedFolderRel && STATE.b3SelectedFolderRel.startsWith(ctx.relPath + "/")) {
      STATE.b3SelectedFolderRel = d.rel_path + STATE.b3SelectedFolderRel.slice(ctx.relPath.length);
    }
    if (STATE.currentDocPath && STATE.currentDocPath.startsWith(ctx.relPath + "/")) {
      const nextDocRel = d.rel_path + STATE.currentDocPath.slice(ctx.relPath.length);
      STATE.currentDocPath = nextDocRel;
      document.getElementById("b3DocPathInput").value = nextDocRel;
    }
    closeWsCreateModal();
    await loadWorkspaceTree();
    showToast(`已重命名为：${d.name}`);
  } else if (ctx.kind === "create_doc") {
    const clean = /\.(md|txt)$/i.test(val) ? val : val + ".md";
    const rel = `${ctx.targetDir}/${clean}`;
    closeWsCreateModal();
    STATE.currentDocIsRichHtml = false;
    STATE.currentDocPath = rel;
    STATE.b3SelectedFolderRel = ctx.targetDir.includes("/") ? ctx.targetDir : "";
    document.getElementById("b3DocPathInput").value = rel;
    document.getElementById("b3FormatBar").style.display = "flex";
    document.getElementById("b3RichDocBanner").style.display = "none";
    document.getElementById("b3RichDocFrame").style.display = "none";
    document.getElementById("b3ModeSegmented").style.visibility = "visible";
    document.getElementById("b3SaveBtn").style.display = "inline-flex";
    document.getElementById("b3Editor").value = `# ${clean.replace(/\.(md|txt)$/i, "")}\n\n`;
    applyB3ViewVisibility();
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(document.getElementById("b3Editor").value);
    await saveCurrentDoc();
  } else if (ctx.kind === "edit_category") {
    const r = await fetch("/api/workspace/category", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: ctx.catId, label: val }),
    });
    const d = await r.json();
    if (!d.ok) { showToast("修改失败：" + d.error); return; }
    closeWsCreateModal();
    await loadWorkspaceTree();
    showToast(`栏目已更名为「${val}」`);
  } else if (ctx.kind === "add_category") {
    const r = await fetch("/api/workspace/category", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label: val }),
    });
    const d = await r.json();
    if (!d.ok) { showToast("创建栏目失败：" + d.error); return; }
    closeWsCreateModal();
    STATE.currentModule = d.category.id;
    STATE.b3SelectedFolderRel = "";
    await loadWorkspaceTree();
    showToast(`已新增栏目「${d.category.label}」`);
  }
}

document.getElementById("wsCreateInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    confirmWsCreateModal();
  }
});

async function deleteWorkspaceFolder(relPath) {
  let r = await fetch(`/api/workspace/folder?path=${encodeURIComponent(relPath)}`, { method: "DELETE" });
  let d = await r.json();
  if (r.status === 409 && d.non_empty) {
    if (!confirm(`文件夹「${relPath}」内含有文档，确定连同内部所有文档一并删除吗？`)) return;
    r = await fetch(`/api/workspace/folder?path=${encodeURIComponent(relPath)}&force=1`, { method: "DELETE" });
    d = await r.json();
  }
  if (!d.ok) { showToast("删除失败：" + d.error); return; }
  if (STATE.b3SelectedFolderRel === relPath || STATE.b3SelectedFolderRel.startsWith(relPath + "/")) {
    STATE.b3SelectedFolderRel = "";
  }
  if (STATE.currentDocPath && STATE.currentDocPath.startsWith(relPath + "/")) {
    STATE.currentDocPath = "";
    STATE.editorDirty = false;
    document.getElementById("b3DocPathInput").value = "";
    document.getElementById("b3Editor").value = "";
    document.getElementById("b3PreviewInner").innerHTML = "";
    document.getElementById("b3SaveHint").textContent = "";
  }
  await loadWorkspaceTree();
  showToast("已删除文件夹");
}

async function deleteCurrentDoc() {
  const rel = document.getElementById("b3DocPathInput").value.trim();
  if (!rel || !confirm(`确定删除文档「${rel}」吗？`)) return;
  await fetch(`/api/workspace/file?path=${encodeURIComponent(rel)}`, { method: "DELETE" });
  STATE.currentDocPath = "";
  document.getElementById("b3DocPathInput").value = "";
  document.getElementById("b3Editor").value = "";
  document.getElementById("b3PreviewInner").innerHTML = "";
  await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
  showToast("文档已删除");
}

function insertRawTextIntoB3Editor(rawTxt) {
  if (STATE.currentDocIsRichHtml) return;
  const ta = document.getElementById("b3Editor");
  if (STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") {
    syncWysiwygToEditor();
  }
  const s = ta.selectionStart ?? ta.value.length;
  const e = ta.selectionEnd ?? ta.value.length;
  ta.value = ta.value.substring(0, s) + rawTxt + ta.value.substring(e);
  const nextPos = s + rawTxt.length;
  ta.selectionStart = nextPos;
  ta.selectionEnd = nextPos;
  if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
  onEditorInput();
}

function insertMdSyntax(prefix, suffix) {
  if (STATE.currentDocIsRichHtml) return;
  if (STATE.b3WysiwygActive) syncWysiwygToEditor();
  if (STATE.b3ViewMode === "preview") setB3ViewMode("edit");
  const ta = document.getElementById("b3Editor");
  const s = ta.selectionStart, e = ta.selectionEnd;
  const sel = ta.value.substring(s, e) || "内容";
  ta.value = ta.value.substring(0, s) + prefix + sel + suffix + ta.value.substring(e);
  if (STATE.b3WysiwygActive) {
    syncEditorToWysiwyg();
  } else {
    ta.focus();
    ta.selectionStart = s + prefix.length;
    ta.selectionEnd = s + prefix.length + sel.length;
  }
  onEditorInput();
}

function insertClockTemplate() {
  insertMdSyntax("\n### 【命刻】事件名称 `0 / 6`\n- **触发条件**：\n- **满格后果**：\n", "");
}

// Pain point #28: Double-click any paragraph in Reading/Split preview to jump directly to editing that exact line
(function initPreviewDblClickJump() {
  const pv = document.getElementById("b3PreviewInner");
  if (!pv) return;
  pv.addEventListener("dblclick", (e) => {
    if (STATE.currentDocIsRichHtml) return;
    if (e.target.closest(".fate-clock-widget, .wiki-chip, .pdf-cite-chip, a, img")) return;
    const blk = e.target.closest("[data-src-line]");
    const ln = blk ? parseInt(blk.getAttribute("data-src-line") || "1", 10) : 1;
    if (STATE.b3ViewMode === "preview") {
      setB3ViewMode("edit", true);
    }
    if (!STATE.b3WysiwygActive) {
      setTimeout(() => scrollEditorToLine(ln, true), 25);
    }
  });
})();

// Pain point #04: Direct Ctrl+V Clipboard Screenshot Paste into Markdown Editor
(function initEditorPasteImage() {
  async function handlePasteEv(e) {
    if (STATE.currentDocIsRichHtml) return;
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    let imgFile = null;
    for (const it of items) {
      if (it.type && it.type.startsWith("image/")) {
        imgFile = it.getAsFile();
        break;
      }
    }
    if (!imgFile) return;
    e.preventDefault();
    showToast("🖼️ 正在保存剪贴板截图至本地素材库...");
    const fd = new FormData();
    fd.append("file", imgFile, imgFile.name || "paste.png");
    fd.append("doc_rel_path", STATE.currentDocPath || document.getElementById("b3DocPathInput").value || "");
    try {
      const r = await fetch("/api/workspace/paste-image", { method: "POST", body: fd });
      const d = await r.json();
      if (!d.ok) {
        showToast("贴图失败：" + d.error);
        return;
      }
      insertRawTextIntoB3Editor(d.markdown);
      showToast(`✓ 已贴入截图 (${d.asset_rel})`);
    } catch (err) {
      showToast("贴图异常：" + err.message);
    }
  }
  document.getElementById("b3Editor")?.addEventListener("paste", handlePasteEv);
  document.getElementById("b3WysiwygEditor")?.addEventListener("paste", handlePasteEv);
})();

// Pain point #02: Time-Machine Document History Modal
async function openDocHistoryModal() {
  const rel = STATE.currentDocPath || document.getElementById("b3DocPathInput").value.trim();
  if (!rel || STATE.currentDocIsRichHtml) {
    showToast("请先打开一篇可编辑的 Markdown / 文本设定文档");
    return;
  }
  document.getElementById("docHistoryPathLabel").textContent = rel;
  document.getElementById("docHistoryPreview").textContent = "加载历史版本中...";
  document.getElementById("docHistoryRestoreBtn").disabled = true;
  STATE.selectedHistoryId = "";
  STATE.selectedHistoryContent = "";
  document.getElementById("docHistoryModal").classList.add("open");

  const r = await fetch(`/api/workspace/history?path=${encodeURIComponent(rel)}`);
  const d = await r.json();
  const snaps = (d.ok && d.snapshots) ? d.snapshots : [];
  STATE.historySnapshots = snaps;
  const listEl = document.getElementById("docHistoryList");
  if (!snaps.length) {
    listEl.innerHTML = `<div style="padding:16px 10px;text-align:center;color:var(--text-muted);font-size:12px;">暂无历史快照（每次按保存或自动保存产生有效改动后将自动归档最近 20 版）</div>`;
    document.getElementById("docHistoryPreview").textContent = "暂无可回溯的历史快照。";
    return;
  }
  listEl.innerHTML = snaps.map((s, idx) => {
    const escId = s.id.replace(/'/g, "\\'");
    return `
      <div class="hist-snap-item ${idx === 0 ? "active" : ""}" data-hid="${escHtml(s.id)}" onclick="previewHistorySnapshot('${escId}')">
        <div style="font-weight:700;color:var(--text-primary);">${escHtml(s.time)}</div>
        <div style="color:var(--text-muted);font-size:11px;">${s.char_count} 字 · ${s.line_count} 行</div>
      </div>`;
  }).join("");
  await previewHistorySnapshot(snaps[0].id);
}

function closeDocHistoryModal() {
  document.getElementById("docHistoryModal")?.classList.remove("open");
}

async function previewHistorySnapshot(snapId) {
  const rel = STATE.currentDocPath || document.getElementById("b3DocPathInput").value.trim();
  document.querySelectorAll("#docHistoryList .hist-snap-item").forEach(el => {
    el.classList.toggle("active", el.dataset.hid === snapId);
  });
  const r = await fetch(`/api/workspace/history-content?path=${encodeURIComponent(rel)}&id=${encodeURIComponent(snapId)}`);
  const d = await r.json();
  if (d.ok) {
    STATE.selectedHistoryId = snapId;
    STATE.selectedHistoryContent = d.content || "";
    document.getElementById("docHistoryPreview").textContent = STATE.selectedHistoryContent;
    document.getElementById("docHistoryRestoreBtn").disabled = false;
  }
}

async function restoreSelectedHistorySnapshot() {
  if (!STATE.selectedHistoryId) return;
  const ta = document.getElementById("b3Editor");
  ta.value = STATE.selectedHistoryContent;
  if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
  onEditorInput();
  closeDocHistoryModal();
  await saveCurrentDoc();
  showToast("🕒 已回溯并恢复到所选历史版本！");
}

// Pain point #25: Export Block 3 Markdown Document as A4 Print PDF
async function exportCurrentDocPdf() {
  if (STATE.currentDocIsRichHtml) {
    showToast("当前文件已是富文本或 PDF，无需转换");
    return;
  }
  if (STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") syncWysiwygToEditor();
  const content = document.getElementById("b3Editor").value;
  if (!content.trim()) {
    showToast("当前文档内容为空");
    return;
  }
  showToast("🖨️ 正在排版生成 A4 印刷级矢量 PDF...");
  const r = await fetch("/api/workspace/export-pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      rel_path: STATE.currentDocPath || document.getElementById("b3DocPathInput").value.trim(),
      content,
    }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("导出 PDF 失败：" + d.error);
    return;
  }
  STATE.lastExportedRelPath = d.rel_path;
  const copyBtn = document.getElementById("b3CopyPdfBtn");
  if (copyBtn) copyBtn.style.display = "inline-flex";
  await loadWorkspaceTree();
  showToast(`✓ 已导出印刷级 PDF：${d.rel_path}（可点右上角「📋 发群」直接 Ctrl+V 发到 QQ）`, 4200);
}

// Pain point #20: Campaign Chronicle Timeline View for `归档 Log`
async function toggleB3ChronicleView() {
  STATE.b3ChronicleOpen = !STATE.b3ChronicleOpen;
  renderB3Sidebar();
  applyB3ViewVisibility();
  if (!STATE.b3ChronicleOpen) return;

  const pane = document.getElementById("b3ChroniclePane");
  pane.innerHTML = `<div style="padding:28px;text-align:center;color:var(--text-muted);">正在梳理战役编年史时间轴...</div>`;
  const r = await fetch("/api/workspace/chronicle");
  const d = await r.json();
  const campaigns = (d.ok && d.campaigns) ? d.campaigns : [];
  if (!campaigns.length) {
    pane.innerHTML = `<div class="empty-placeholder"><h3>暂无归档跑团 Log</h3><p>在板块一或板块二导出跑团记录后，这里将按战役/群聊自动生成编年史时间轴。</p></div>`;
    return;
  }
  pane.innerHTML = `
    <div style="max-width:820px;margin:0 auto;">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;">
        <div>
          <h2 style="font-size:19px;margin:0;">🗓️ 跑团战役编年史时间轴</h2>
          <div style="font-size:12.5px;color:var(--text-muted);margin-top:3px;">共 ${campaigns.length} 条战役线 · ${d.total || 0} 份归档记录</div>
        </div>
        <button type="button" class="btn-action" onclick="toggleB3ChronicleView()">返回文档阅读</button>
      </div>
      ${campaigns.map(c => `
        <div class="chronicle-campaign-box">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
            <b style="font-size:15px;color:var(--text-primary);">⚔️ ${escHtml(c.campaign)}</b>
            <span class="ver-pill" style="font-size:11px;">${c.count} 份记录 · 最近 ${escHtml(c.latest_date)}</span>
          </div>
          ${(c.items || []).map(it => {
            return `
              <div class="chronicle-node" data-doc-rel="${escHtml(it.rel_path)}" onclick="openWorkspaceDoc(this.dataset.docRel)">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <span style="font-family:Consolas,monospace;font-size:12px;color:var(--qq-blue);font-weight:700;">${escHtml(it.date)}</span>
                  <b style="font-size:13.5px;color:var(--text-primary);">${escHtml(it.name)}</b>
                  <span style="font-size:11px;padding:1px 6px;border-radius:5px;background:var(--bg-canvas);border:1px solid var(--border);color:var(--text-secondary);">${escHtml(it.variant)} · ${it.size_kb} KB</span>
                </div>
                <div style="font-size:12px;color:var(--text-muted);margin-top:3px;">${escHtml(it.summary || "")}</div>
              </div>`;
          }).join("")}
        </div>
      `).join("")}
    </div>`;
}

// Pain point #06: Global Ctrl+K / Ctrl+P Full-Text & Title Fuzzy Search Modal
function openGlobalSearchModal() {
  const modal = document.getElementById("globalSearchModal");
  if (!modal) return;
  modal.classList.add("open");
  const inp = document.getElementById("globalSearchInput");
  setTimeout(() => { inp.focus(); inp.select(); }, 30);
  if (inp.value.trim()) onGlobalSearchInput();
}

function closeGlobalSearchModal() {
  document.getElementById("globalSearchModal")?.classList.remove("open");
}

function onGlobalSearchInput() {
  clearTimeout(STATE._gSearchTimer);
  const q = (document.getElementById("globalSearchInput").value || "").trim();
  const box = document.getElementById("globalSearchResults");
  if (!q) {
    STATE.gSearchHits = [];
    document.getElementById("globalSearchElapsed").textContent = "";
    box.innerHTML = `<div style="padding:26px;text-align:center;color:var(--text-muted);font-size:13px;">输入任意角色名、地点、伏笔或规则词条，即时全文检索</div>`;
    return;
  }
  STATE._gSearchTimer = setTimeout(async () => {
    const r = await fetch(`/api/workspace/search?q=${encodeURIComponent(q)}`);
    const d = await r.json();
    if (!d.ok) return;
    STATE.gSearchHits = d.results || [];
    STATE.gSearchIdx = 0;
    document.getElementById("globalSearchElapsed").textContent = `${STATE.gSearchHits.length} 条结果 (${d.elapsed_ms}ms)`;
    renderGlobalSearchResults();
  }, 110);
}

function renderGlobalSearchResults() {
  const box = document.getElementById("globalSearchResults");
  const hits = STATE.gSearchHits;
  if (!hits.length) {
    box.innerHTML = `<div style="padding:24px;text-align:center;color:var(--text-muted);font-size:13px;">未找到匹配的文档或正文段落</div>`;
    return;
  }
  box.innerHTML = hits.map((h, idx) => `
    <div class="gsearch-item ${idx === STATE.gSearchIdx ? "active" : ""}" onclick="jumpToSearchHit(${idx})">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <b style="font-size:13.5px;color:var(--text-primary);">${h.match_type === "title" ? "📄 " : "🔎 "}${escHtml(h.name)}</b>
        <span style="font-size:11px;color:var(--qq-blue);background:var(--qq-blue-soft);padding:1px 7px;border-radius:99px;font-weight:600;">${escHtml(h.category_label)} · 第 ${h.line_no} 行</span>
      </div>
      <div style="font-size:12px;color:var(--text-secondary);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(h.snippet || h.rel_path)}</div>
    </div>
  `).join("");
}

async function jumpToSearchHit(idx) {
  const hit = STATE.gSearchHits[idx];
  if (!hit) return;
  closeGlobalSearchModal();
  switchBlock("block3");
  await openWorkspaceDoc(hit.rel_path, { jumpToLine: hit.line_no || 1 });
}

document.getElementById("globalSearchInput")?.addEventListener("keydown", (e) => {
  if (!STATE.gSearchHits.length) return;
  if (e.key === "ArrowDown") {
    e.preventDefault();
    STATE.gSearchIdx = (STATE.gSearchIdx + 1) % STATE.gSearchHits.length;
    renderGlobalSearchResults();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    STATE.gSearchIdx = (STATE.gSearchIdx - 1 + STATE.gSearchHits.length) % STATE.gSearchHits.length;
    renderGlobalSearchResults();
  } else if (e.key === "Enter") {
    e.preventDefault();
    jumpToSearchHit(STATE.gSearchIdx);
  }
});

async function toggleB3RefDrawer() {
  const dr = document.getElementById("b3RefDrawer");
  const rf = document.getElementById("b3RefFrame");
  const open = dr.classList.toggle("open");
  if (open) {
    if (!STATE.lastRenderedHtml && STATE.activeSession) {
      await refreshB2Preview();
    } else if (rf && STATE.lastRenderedHtml) {
      rf.srcdoc = STATE.lastRenderedHtml;
    }
  } else if (rf) {
    rf.removeAttribute("srcdoc");
    rf.src = "about:blank";
  }
}

async function syncPCStatesFromQQ() {
  const r = await fetch("/api/workspace/sync-pc-states", { method: "POST" });
  const d = await r.json();
  if (!d.ok) { showToast(d.error); return; }
  STATE.currentModule = "characters";
  await loadWorkspaceTree();
  await openWorkspaceDoc(d.rel_path);
  showToast(`已同步 ${d.count} 名角色的实时群名片血条`);
}

async function jumpToWikiEntry(keyword) {
  for (const m of STATE.workspaceModules) {
    for (const f of m.files || []) {
      const stem = f.name.replace(/\.md$/i, "");
      if (stem.includes(keyword) || keyword.includes(stem)) {
        await openWorkspaceDoc(f.rel_path);
        return;
      }
    }
  }
  showToast(`未找到「${keyword}」，已为你准备新建词条`);
  STATE.currentDocIsRichHtml = false;
  document.getElementById("b3DocPathInput").value = `lore/${keyword}.md`;
  document.getElementById("b3Editor").value = `# ${keyword}\n\n`;
  applyB3ViewVisibility();
  onEditorInput();
}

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
    closeGlobalSearchModal();
    const pop = document.getElementById("gmDicePopover");
    if (pop && pop.style.display !== "none") {
      toggleGmDicePopover();
    }
  }
});

// ==================== [SECTION 4 · 板块四] Log Mount Bar, Categorized Worldbooks & Dual-Engine AI (对应 backend/block4_ai_routes.py) ====================
async function loadLogMountOptions() {
  try {
    const r = await fetch("/api/logs/mount-options");
    const d = await r.json();
    if (!d.ok) return;
    STATE.logMountOptions = d;
    renderLogMountBar();
  } catch (_e) {}
}

function getAllSelectableLogItems() {
  const opts = STATE.logMountOptions || {};
  const list = [];
  if (opts.active) {
    list.push({ ref: "active", group: "实时提取与缓存", label: opts.active.label });
  } else {
    list.push({ ref: "active", group: "实时提取与缓存", label: "当前实时提取的群聊记录（尚未提取）" });
  }
  (opts.history || []).forEach(h => list.push({ ref: h.ref, group: "实时提取与缓存", label: h.label }));
  (opts.workspace_logs || []).forEach(w => list.push({ ref: w.ref, group: "工作台归档 Log (logs/)", label: w.label }));
  (opts.uploaded_logs || []).forEach(u => list.push({ ref: u.ref, group: "外部上传 Log", label: u.label }));
  return list;
}

function renderLogMountBar() {
  const sel = document.getElementById("b4PrimaryLogSelect");
  const multiBox = document.getElementById("b4MultiLogCheckList");
  if (!sel) return;
  const allItems = getAllSelectableLogItems();
  const validRefs = new Set(allItems.map(i => i.ref));
  if (!validRefs.has(STATE.primaryLogRef)) {
    // If active session isn't loaded yet, but there is an archived workspace log, keep "active" unless user picks one
    STATE.primaryLogRef = "active";
  }

  const byGroup = {};
  allItems.forEach(it => {
    (byGroup[it.group] = byGroup[it.group] || []).push(it);
  });

  sel.innerHTML = Object.entries(byGroup).map(([gName, items]) => `
    <optgroup label="${escHtml(gName)}">
      ${items.map(it => `<option value="${escHtml(it.ref)}" ${it.ref === STATE.primaryLogRef ? "selected" : ""}>${escHtml(it.label)}</option>`).join("")}
    </optgroup>
  `).join("");

  if (multiBox) {
    const extraCandidates = allItems.filter(it => it.ref !== STATE.primaryLogRef && !(it.ref === "active" && !STATE.activeSession));
    multiBox.innerHTML = extraCandidates.length
      ? extraCandidates.map(it => {
          const ck = STATE.extraLogRefs.has(it.ref);
          return `
            <div class="lib-check-row">
              <label>
                <input type="checkbox" ${ck ? "checked" : ""} onchange="toggleExtraLogRef('${it.ref.replace(/'/g, "\\'")}', this.checked)" />
                <span>${escHtml(it.label)}</span>
              </label>
            </div>`;
        }).join("")
      : `<div style="color:var(--text-muted);padding:4px 0;">提取或导出更多场次 Log 后可在此多选跨场对比</div>`;
  }

  const mBtn = document.getElementById("b4MultiLogToggleBtn");
  if (mBtn) {
    const exCnt = STATE.extraLogRefs.size;
    mBtn.textContent = exCnt > 0 ? `+多份(${exCnt})` : "+多份";
    mBtn.style.color = exCnt > 0 ? "var(--qq-blue)" : "";
  }
  updateComposerMountHint();
}

function onPrimaryLogSelectChange() {
  const val = document.getElementById("b4PrimaryLogSelect").value;
  STATE.primaryLogRef = val;
  STATE.extraLogRefs.delete(val);
  if (!STATE.ctxQQ) {
    STATE.ctxQQ = true;
  }
  renderLogMountBar();
  renderCtxPills();
}

function toggleMultiLogDrawer() {
  document.getElementById("b4MultiLogDrawer").classList.toggle("open");
}

function toggleExtraLogRef(ref, checked) {
  if (checked) STATE.extraLogRefs.add(ref);
  else STATE.extraLogRefs.delete(ref);
  renderLogMountBar();
}

function clearExtraMountedLogs() {
  STATE.extraLogRefs.clear();
  renderLogMountBar();
}

function getEffectiveSelectedLogRefs() {
  if (!STATE.ctxQQ) return [];
  const refs = [];
  if (STATE.primaryLogRef === "active") {
    if (STATE.activeSession) refs.push("active");
  } else if (STATE.primaryLogRef) {
    refs.push(STATE.primaryLogRef);
  }
  STATE.extraLogRefs.forEach(r => {
    if (!refs.includes(r)) refs.push(r);
  });
  return refs;
}

function getLogRefShortLabel(ref) {
  if (ref === "active") return STATE.activeSession ? `实时:${STATE.activeSession.chat_name}` : "";
  if (ref.startsWith("ws:")) return ref.slice(3).replace(/^logs\//, "");
  const found = getAllSelectableLogItems().find(i => i.ref === ref);
  return found ? found.label.split(" (")[0] : ref;
}

function toggleCtxPill(which) {
  if (which === "qq") STATE.ctxQQ = !STATE.ctxQQ;
  if (which === "imgs") STATE.ctxImgs = !STATE.ctxImgs;
  if (which === "md") STATE.ctxMd = !STATE.ctxMd;
  renderCtxPills();
}

function renderCtxPills() {
  const pQQ = document.getElementById("pillQQLog");
  const pIm = document.getElementById("pillQQImgs");
  const pMd = document.getElementById("pillActiveMd");
  const logBar = document.getElementById("b4LogMountBar");
  pQQ.classList.toggle("on", STATE.ctxQQ);
  pQQ.textContent = (STATE.ctxQQ ? "✓ " : "+ ") + "挂载Log";
  pIm.classList.toggle("on", STATE.ctxImgs);
  pIm.textContent = (STATE.ctxImgs ? "✓ " : "+ ") + "群图识图";
  pMd.classList.toggle("on", STATE.ctxMd);
  pMd.textContent = (STATE.ctxMd ? "✓ " : "+ ") + "当前文档";
  if (logBar) logBar.classList.toggle("disabled", !STATE.ctxQQ);
  updateComposerMountHint();
}

function updateComposerMountHint() {
  const parts = [];
  const logRefs = getEffectiveSelectedLogRefs();
  if (logRefs.length === 1) {
    const lb = getLogRefShortLabel(logRefs[0]);
    if (lb) parts.push(`Log(${lb})`);
  } else if (logRefs.length > 1) {
    parts.push(`Log×${logRefs.length}份`);
  }
  if (STATE.ctxImgs && STATE.activeSession) parts.push("群原图");
  if (STATE.ctxMd && !STATE.currentDocIsRichHtml && document.getElementById("b3DocPathInput").value) parts.push("当前文档");
  const libCnt = STATE.checkedUploads.size + STATE.checkedWorkspacePaths.size;
  if (libCnt > 0) parts.push(`世界书/资料×${libCnt}`);
  document.getElementById("libCountBadge").textContent = libCnt > 0 ? `(${libCnt})` : "";
  document.getElementById("pillLibrary").classList.toggle("on", libCnt > 0);
  document.getElementById("composerMountHint").textContent = parts.length ? `已挂载：${parts.join(" · ")}` : "未挂载额外资料（纯对话）";
}

function toggleLibraryDrawer() {
  document.getElementById("b4LibraryDrawer").classList.toggle("open");
}

(function initUploadDropzone() {
  const dz = document.getElementById("b4Dropzone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files.length) handleUploadFiles(e.dataTransfer.files);
  });
})();

async function loadUploads() {
  const r = await fetch("/api/uploads");
  const d = await r.json();
  if (d.ok) {
    STATE.uploads = d.uploads || [];
    renderUploadedList();
  }
}

async function handleUploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);
  showToast(`正在解析 ${fileList.length} 份文件...`);
  const r = await fetch("/api/uploads", { method: "POST", body: fd });
  const d = await r.json();
  if (!d.ok) { showToast("解析失败：" + d.error); return; }
  STATE.uploads = d.uploads || [];
  (d.added || []).forEach(u => STATE.checkedUploads.add(u.id));
  renderUploadedList();
  await loadLogMountOptions();
  updateComposerMountHint();
  showToast(`已解析并挂载 ${(d.added || []).length} 份资料`);
}

function renderB4LoreQuickList() {
  const box = document.getElementById("b4LoreQuickList");
  if (!box) return;
  const loreMod = STATE.workspaceModules.find(m => m.id === "lore");
  const ruleMod = STATE.workspaceModules.find(m => m.id === "rulebooks");
  const clocksMod = STATE.workspaceModules.find(m => m.id === "clocks");
  const customMods = STATE.workspaceModules.filter(m => !m.builtin);
  const loreFiles = loreMod?.files || [];
  const ruleFiles = ruleMod?.files || [];
  const clockFiles = clocksMod?.files || [];

  // Group worldbook (`lore/`), rulebooks (`rulebooks/`), clocks & custom category files by folder!
  const groups = {};
  const loreTitle = loreMod?.label || "世界书";
  loreFiles.forEach(f => {
    const gKey = f.sub_dir ? `📁 ${loreTitle} / ${f.sub_dir}` : `🌍 ${loreTitle}`;
    (groups[gKey] = groups[gKey] || []).push(f);
  });
  const ruleTitle = ruleMod?.label || "规则书资料";
  ruleFiles.forEach(f => {
    const gKey = f.sub_dir ? `📘 ${ruleTitle} / ${f.sub_dir}` : `📘 ${ruleTitle}`;
    (groups[gKey] = groups[gKey] || []).push(f);
  });
  if (clockFiles.length) {
    groups[`⏳ ${clocksMod?.label || "命刻与伏笔"}`] = clockFiles;
  }
  customMods.forEach(cm => {
    (cm.files || []).forEach(f => {
      const gKey = f.sub_dir ? `📁 ${cm.label} / ${f.sub_dir}` : `📚 ${cm.label}`;
      (groups[gKey] = groups[gKey] || []).push(f);
    });
  });

  const entries = Object.entries(groups);
  STATE._b4AllLoreGroupKeys = entries.map(([k]) => k);
  if (!entries.length) {
    box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:4px 0;">暂无世界书或规则资料，可在左侧「写作」创建文件夹与词条</div>`;
    return;
  }

  box.innerHTML = entries.map(([gTitle, gFiles]) => {
    const isCollapsed = STATE.collapsedB4LoreGroups.has(gTitle);
    const arrow = isCollapsed ? "▸" : "▾";
    const checkedCnt = gFiles.filter(f => STATE.checkedWorkspacePaths.has(f.rel_path)).length;
    const allChecked = gFiles.length > 0 && checkedCnt === gFiles.length;
    const pathsJson = escHtml(JSON.stringify(gFiles.map(f => f.rel_path)));
    const escKey = gTitle.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    const rows = isCollapsed ? "" : gFiles.map(f => {
      const ck = STATE.checkedWorkspacePaths.has(f.rel_path);
      return `
        <div class="lib-check-row" style="padding:3px 2px;">
          <label>
            <input type="checkbox" ${ck ? "checked" : ""} data-doc-rel="${escHtml(f.rel_path)}" onchange="toggleWorkspaceCtx(this.dataset.docRel, this.checked)" />
            <span>${escHtml(f.name)}</span>
          </label>
        </div>`;
    }).join("");
    return `
      <div class="lore-folder-group">
        <div class="lore-folder-head" style="cursor:pointer;user-select:none;" data-lore-group="${escHtml(gTitle)}" onclick="toggleB4LoreGroupCollapse(this.dataset.loreGroup)" title="点击收起或展开此文件夹">
          <span style="display:flex;align-items:center;gap:5px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
            <span style="font-size:11px;color:var(--text-muted);width:10px;display:inline-block;">${arrow}</span>
            <span>${escHtml(gTitle)} (${checkedCnt ? `${checkedCnt}/` : ""}${gFiles.length})</span>
          </span>
          <label onclick="event.stopPropagation()" style="font-weight:500;color:var(--qq-blue);cursor:pointer;display:flex;align-items:center;gap:4px;flex-shrink:0;">
            <input type="checkbox" ${allChecked ? "checked" : ""} data-paths="${pathsJson}" onchange="toggleWholeLoreFolder(JSON.parse(this.dataset.paths), this.checked)" />
            <span>整夹挂载</span>
          </label>
        </div>
        ${rows}
      </div>`;
  }).join("");
}

function toggleB4LoreGroupCollapse(groupKey) {
  if (STATE.collapsedB4LoreGroups.has(groupKey)) STATE.collapsedB4LoreGroups.delete(groupKey);
  else STATE.collapsedB4LoreGroups.add(groupKey);
  renderB4LoreQuickList();
}

function toggleCollapseAllB4LoreGroups() {
  const keys = STATE._b4AllLoreGroupKeys || [];
  if (!keys.length) return;
  const allCollapsed = keys.every(k => STATE.collapsedB4LoreGroups.has(k));
  if (allCollapsed) {
    STATE.collapsedB4LoreGroups.clear();
  } else {
    keys.forEach(k => STATE.collapsedB4LoreGroups.add(k));
  }
  renderB4LoreQuickList();
}

function toggleWholeLoreFolder(relPaths, checked) {
  (relPaths || []).forEach(rp => {
    if (checked) STATE.checkedWorkspacePaths.add(rp);
    else STATE.checkedWorkspacePaths.delete(rp);
  });
  renderB4LoreQuickList();
  updateComposerMountHint();
}

function toggleWorkspaceCtx(relPath, checked) {
  if (checked) STATE.checkedWorkspacePaths.add(relPath);
  else STATE.checkedWorkspacePaths.delete(relPath);
  renderB4LoreQuickList();
  updateComposerMountHint();
}

function renderUploadedList() {
  const box = document.getElementById("b4UploadedList");
  box.innerHTML = STATE.uploads.map(u => {
    const ck = STATE.checkedUploads.has(u.id);
    let kindTag = "外部文档";
    if (u.is_cloud_doc) {
      const layerBadge = (u.layer_count > 1 || u.page_count > 1) ? `·${u.layer_count || 1}层${u.page_count || 1}页` : "";
      kindTag = `${u.platform_label || "云文档"}${layerBadge}`;
    } else if (u.doc_kind === "pdf_rulebook") {
      kindTag = `PDF(${u.page_count}页)`;
    } else if (u.doc_kind === "xlsx_sheet") {
      kindTag = "Excel角色卡";
    }
    const cloudActions = u.is_cloud_doc
      ? `<button class="btn-ghost" style="height:22px;padding:0 5px;font-size:11.5px;color:var(--green);" title="从原分享链接一键重新拉取最新改动（若已绑定世界书将同步刷新）" onclick="refreshCloudDocInPlace('${u.id}')">🔄刷新</button>` +
        `<button class="btn-ghost" style="height:22px;padding:0 5px;font-size:11.5px;color:var(--qq-blue);" title="按云文档多层目录结构转存到左侧【世界书】文件夹" onclick="syncCloudDocToWorldbook('${u.id}')">${u.worldbook_folder ? "已存世界书" : "存世界书"}</button>`
      : "";
    return `
      <div class="lib-check-row">
        <label title="${escHtml(u.source_url || u.file_name)}">
          <input type="checkbox" ${ck ? "checked" : ""} onchange="toggleCheckUpload('${u.id}', this.checked)" />
          <span>[${escHtml(kindTag)}] ${escHtml(u.file_name)}</span>
        </label>
        <div style="display:flex;align-items:center;gap:2px;flex-shrink:0;">
          ${cloudActions}
          <button class="btn-ghost" style="height:22px;padding:0 6px;color:var(--text-muted);" onclick="deleteUpload('${u.id}')">移除</button>
        </div>
      </div>`;
  }).join("");
}

function detectSharePlatformPreview(raw) {
  const txt = (raw || "").trim();
  if (!txt) return "";
  const urlMatch = txt.match(/https?:\/\/[^\s<>"'“”‘’）】》\]]+/i);
  if (!urlMatch) return "未检测到 http/https 链接";
  const allUrls = txt.match(/https?:\/\/[^\s<>"'“”‘’）】》\]]+/gi) || [];
  const u = urlMatch[0].toLowerCase();
  let plat = "在线云文档";
  if (u.includes("docs.qq.com/aio/")) plat = "腾讯多层智能文档";
  else if (u.includes("docs.qq.com/sheet/") || u.includes("docs.qq.com/smartsheet/")) plat = "腾讯在线表格";
  else if (u.includes("docs.qq.com/")) plat = "腾讯在线文档";
  else if (u.includes("feishu.cn/") || u.includes("larksuite.com/")) plat = u.includes("/wiki/") ? "飞书多页知识库" : "飞书云文档";
  else if (u.includes("kdocs.cn/") || u.includes("wps.cn/")) plat = "金山 WPS 云文档";
  else if (u.includes("yuque.com/")) plat = "语雀知识库";
  else if (u.includes("notion.site/") || u.includes("notion.so/")) plat = "Notion 云文档";
  else if (u.includes("shimo.im/")) plat = "石墨文档";
  else if (u.includes("docs.google.com/spreadsheets/")) plat = "Google Sheets";
  else if (u.includes("docs.google.com/")) plat = "Google Docs";
  else if (u.includes("weizaima.com/")) plat = "海豹在线跑团 Log";

  const titleM = txt.match(/【[^】]{1,24}】\s*([^\r\n]+)/);
  let titlePart = "";
  if (titleM) {
    const tClean = titleM[1].replace(/https?:\/\/\S+/gi, "").trim();
    if (tClean) titlePart = `《${tClean.slice(0, 22)}》`;
  }
  const multiSuffix = allUrls.length > 1 ? ` 等 ${allUrls.length} 条链接` : "";
  return `已识别：${plat}${titlePart}${multiSuffix}`;
}

function onCloudShareInputPreview() {
  const inp = document.getElementById("cloudShareInput");
  const hint = document.getElementById("cloudDetectHint");
  if (inp && hint) {
    hint.textContent = detectSharePlatformPreview(inp.value);
  }
}

function openCloudDocModal() {
  const modal = document.getElementById("cloudDocModal");
  if (!modal) return;
  const st = document.getElementById("cloudImportStatusBox");
  st.style.display = "none";
  st.textContent = "";
  document.getElementById("cloudSubmitBtn").disabled = false;
  document.getElementById("cloudSubmitBtn").textContent = "解析并挂载至 AI";
  modal.classList.add("open");
  onCloudShareInputPreview();
  setTimeout(() => document.getElementById("cloudShareInput")?.focus(), 40);
}

function closeCloudDocModal() {
  document.getElementById("cloudDocModal")?.classList.remove("open");
}

async function submitCloudDocImport() {
  const rawText = (document.getElementById("cloudShareInput").value || "").trim();
  if (!rawText) {
    showToast("请先粘贴云文档分享信息或链接");
    return;
  }
  const crawlLayers = document.getElementById("cloudCrawlLayers").checked;
  const localizeImages = document.getElementById("cloudLocalizeImgs") ? document.getElementById("cloudLocalizeImgs").checked : true;
  const syncWb = document.getElementById("cloudSyncWorldbook").checked;
  const wbFolder = (document.getElementById("cloudWbFolderInput").value || "").trim();

  const btn = document.getElementById("cloudSubmitBtn");
  const st = document.getElementById("cloudImportStatusBox");
  btn.disabled = true;
  btn.textContent = "正在读取云文档...";
  st.style.display = "block";
  st.style.background = "var(--qq-blue-soft)";
  st.style.color = "#005bb5";
  st.textContent = crawlLayers
    ? "正在打开分享链接并递归遍历多层嵌套子页面与表格，请稍候（通常需 3~10 秒）..."
    : "正在读取云文档分享内容，请稍候...";

  try {
    const r = await fetch("/api/cloud-docs/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        share_text: rawText,
        crawl_layers: crawlLayers,
        localize_images: localizeImages,
        sync_to_worldbook: syncWb,
        worldbook_folder: wbFolder,
      }),
    });
    const d = await r.json();
    if (!d.ok) {
      st.style.background = "#fef2f2";
      st.style.color = "#b91c1c";
      st.textContent = "导入未成功：" + (d.error || "未知错误");
      btn.disabled = false;
      btn.textContent = "重试导入";
      return;
    }

    STATE.uploads = d.uploads || [];
    const added = d.added || [];
    added.forEach(u => {
      if (u.doc_kind === "cloud_trpg_log") {
        STATE.primaryLogRef = `up:${u.id}`;
        STATE.ctxQQ = true;
      } else {
        STATE.checkedUploads.add(u.id);
      }
    });

    renderUploadedList();
    renderCtxPills();
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
    updateComposerMountHint();

    document.getElementById("b4LibraryDrawer").classList.add("open");
    document.getElementById("cloudShareInput").value = "";
    document.getElementById("cloudDetectHint").textContent = "";
    closeCloudDocModal();

    if (added.length === 1) {
      const u0 = added[0];
      const wbMsg = (d.worldbook_synced && d.worldbook_synced.length)
        ? `，并已同步 ${d.worldbook_synced[0].file_count} 篇词条至世界书`
        : "";
      showToast(`已导入《${u0.file_name}》（${u0.layer_count || 1}层/${u0.page_count || 1}页，${u0.char_count}字）并自动挂载${wbMsg}！`);
    } else {
      showToast(`成功导入并挂载 ${added.length} 份云文档！`);
    }
  } catch (err) {
    st.style.background = "#fef2f2";
    st.style.color = "#b91c1c";
    st.textContent = "请求异常：" + err;
  } finally {
    btn.disabled = false;
    btn.textContent = "解析并挂载至 AI";
  }
}

async function syncCloudDocToWorldbook(docId) {
  showToast("正在按云文档多层结构转存至左侧世界书...");
  const r = await fetch("/api/cloud-docs/sync-worldbook", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ doc_id: docId }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("转存失败：" + d.error);
    return;
  }
  STATE.uploads = d.uploads || STATE.uploads;
  renderUploadedList();
  await loadWorkspaceTree();
  showToast(`已按多层结构生成世界书：${d.worldbook.folder_rel}（共 ${d.worldbook.file_count} 篇）`);
}

async function refreshCloudDocInPlace(docId) {
  showToast("🔄 正在从原链接增量拉取最新云文档内容...");
  const r = await fetch("/api/cloud-docs/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ doc_id: docId }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("云文档刷新失败：" + d.error);
    return;
  }
  STATE.uploads = d.uploads || STATE.uploads;
  renderUploadedList();
  await loadWorkspaceTree();
  const deltaStr = d.char_delta ? `（字数变动 ${d.char_delta > 0 ? "+" : ""}${d.char_delta}）` : "";
  const wbStr = d.worldbook_synced ? `，并已同步刷新世界书 ${d.worldbook_synced.file_count} 篇` : "";
  showToast(`✓ 已刷新《${d.updated.file_name}》${deltaStr}${wbStr}！`);
}

// Pain point #10: Jump directly to cited PDF page in Block 3 viewer
async function jumpToPdfCitation(pdfName, pageNum) {
  const r = await fetch(`/api/pdf/locate?name=${encodeURIComponent(pdfName)}`);
  const d = await r.json();
  if (!d.ok) {
    showToast(d.error || `未找到引用的 PDF《${pdfName}》`);
    return;
  }
  switchBlock("block3");
  if (d.source === "workspace" && d.rel_path) {
    await openWorkspaceDoc(d.rel_path, { pdfPage: pageNum });
    showToast(`📘 已翻开《${d.name}》第 ${pageNum} 页`);
    return;
  }
  // Uploaded raw PDF (`uploads_raw/`) -> open straight inside `#b3RichDocFrame`!
  STATE.b3ChronicleOpen = false;
  STATE.currentDocIsRichHtml = true;
  STATE.currentDocPath = d.name;
  document.getElementById("b3DocPathInput").value = `[上传规则书] ${d.name} (P.${pageNum})`;
  document.getElementById("b3Editor").style.display = "none";
  document.getElementById("b3WysiwygEditor").style.display = "none";
  document.getElementById("b3Preview").style.display = "none";
  document.getElementById("b3ChroniclePane").style.display = "none";
  document.getElementById("b3TocPanel").style.display = "none";
  document.getElementById("b3FormatBar").style.display = "none";
  document.getElementById("b3ModeSegmented").style.visibility = "hidden";
  document.getElementById("b3SaveBtn").style.display = "none";
  document.getElementById("b3RichDocBanner").style.display = "flex";
  const richFrame = document.getElementById("b3RichDocFrame");
  richFrame.style.display = "block";
  richFrame.src = `${d.pdf_url}#page=${pageNum}`;
  document.getElementById("b3SaveHint").textContent = `PDF 规则书定位 · 第 ${pageNum} 页`;
  showToast(`📘 已翻开上传规则书《${d.name}》第 ${pageNum} 页`);
}

function toggleCheckUpload(id, checked) {
  if (checked) STATE.checkedUploads.add(id);
  else STATE.checkedUploads.delete(id);
  updateComposerMountHint();
}

async function deleteUpload(id) {
  STATE.checkedUploads.delete(id);
  const r = await fetch(`/api/uploads/${encodeURIComponent(id)}`, { method: "DELETE" });
  const d = await r.json();
  if (d.ok) {
    STATE.uploads = d.uploads || [];
    renderUploadedList();
    updateComposerMountHint();
  }
}

// 4-Tier Zero-Barrier AI Connection Wizard & Chat Streaming
function renderAiPresetCards(activeProvider) {
  const grid = document.getElementById("aiPresetCardsGrid");
  if (!grid || !STATE.agyConfig) return;
  const presets = STATE.agyConfig.provider_presets || {};
  const savedProviders = new Set(STATE.agyConfig.providers_with_saved_keys || []);
  const order = [
    "zhipu",
    "siliconflow",
    "deepseek_api",
    "deepseek_harness",
    "antigravity_desktop",
    "kimi",
    "qwen",
    "doubao",
    "ollama_local",
    "lmstudio_local",
    "gemini",
    "openai_compat",
  ];
  grid.innerHTML = order.filter(k => presets[k]).map(pid => {
    const p = presets[pid];
    const isAct = pid === activeProvider;
    const hasSaved = savedProviders.has(pid) || (pid === "antigravity_desktop" && STATE.agyConfig.ls_alive);
    return `
      <button type="button" class="ai-preset-card ${isAct ? "active" : ""}" onclick="selectAiPresetCard('${pid}')">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;">
          <b style="font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(p.label.split("（")[0])}</b>
          <span class="ai-preset-badge">${hasSaved ? "已就绪" : escHtml(p.badge || "")}</span>
        </div>
        <span style="font-size:10.5px;color:var(--text-muted);line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${escHtml(p.free_tip || "")}</span>
      </button>`;
  }).join("");
}

function selectAiPresetCard(pid) {
  const sel = document.getElementById("cfgProvider");
  if (sel) sel.value = pid;
  onProviderChange(true);
}

async function sniffLocalAiEnvironments(toastIt) {
  const banner = document.getElementById("aiLocalDetectBanner");
  try {
    const r = await fetch("/api/agy/detect-local");
    const d = await r.json();
    if (!d.ok) return;
    const found = [];
    if (d.antigravity_desktop && d.antigravity_desktop.available) found.push("反重力客户端(免Key)");
    if (d.deepseek_harness && d.deepseek_harness.user_logged_in) found.push("DeepSeek Harness(~/.dsh已登录)");
    if (d.ollama_local && d.ollama_local.available) found.push(`本地 Ollama(${(d.ollama_local.models || []).slice(0, 2).join(",") || "在线"})`);
    if (d.lmstudio_local && d.lmstudio_local.available) found.push("本地 LM Studio");
    if (banner) {
      if (found.length) {
        banner.style.display = "block";
        banner.textContent = `✨ 已自动嗅探到本机可用免 Key 环境：${found.join(" · ")}`;
      } else {
        banner.style.display = "block";
        banner.style.background = "var(--qq-blue-soft)";
        banner.style.color = "var(--qq-blue)";
        banner.textContent = "💡 本机未开启反重力或 Ollama：直接点选下方「智谱清言 GLM（永久免费）」或「硅基流动 / DeepSeek」粘贴 Key 即可秒连！";
      }
    }
    if (toastIt) showToast(found.length ? `扫描到本机服务：${found.join("、")}` : "未检测到本机离线模型，推荐使用智谱免费 GLM 或 DeepSeek API");
  } catch (_e) {}
}

async function loadAgyConfig() {
  const r = await fetch("/api/agy/config");
  const d = await r.json();
  if (!d.ok) return;
  STATE.agyConfig = d;
  updateAgyBadge(d);
  document.getElementById("cfgProvider").value = d.provider || "antigravity_desktop";
  document.getElementById("cfgModel").value = d.model || "flash";
  document.getElementById("cfgBaseUrl").value = d.base_url || "";
  if (document.getElementById("cfgDshProvider")) {
    document.getElementById("cfgDshProvider").value = d.dsh_provider || "deepseek-official";
    document.getElementById("cfgDshEffort").value = d.dsh_reasoning_effort || "medium";
    document.getElementById("dshExtraFields").style.display = d.provider === "deepseek_harness" ? "block" : "none";
    document.getElementById("dshRuntimeStatusLine").textContent = d.dsh_installed
      ? `✓ 已内置官方 DeepSeek Harness Windows 原生运行时 (dsh v${d.dsh_version || "0.2.3"})${d.dsh_user_login ? " · 已检测到 ~/.dsh 登录态" : ""}`
      : "⚠ 未检测到 deepseek-harness-sdk 运行时（可改选「DeepSeek 官方 API」纯 HTTP 直连，无需运行时！）";
  }
  document.getElementById("cfgKeyMaskHint").textContent = d.masked_key ? `已保存密钥 (${d.masked_key})` : "";
  renderAiPresetCards(d.provider);
  syncApplyKeyLinkUI(d.provider);
}

function syncApplyKeyLinkUI(providerId) {
  const presets = (STATE.agyConfig && STATE.agyConfig.provider_presets) || {};
  const p = presets[providerId] || {};
  const linkEl = document.getElementById("cfgApplyKeyLink");
  if (linkEl) {
    if (p.apply_url) {
      linkEl.href = p.apply_url;
      linkEl.style.display = "inline";
      linkEl.textContent = p.needs_key ? `🎁 去「${p.label.split("（")[0]}」官网获取免费额度 / API Key ↗` : `查看官网说明 ↗`;
    } else {
      linkEl.style.display = "none";
    }
  }
}

function updateAgyBadge(d) {
  const badge = document.getElementById("agyKeyBadge");
  const tabAgy = document.getElementById("engTabAgy");
  const tabDsh = document.getElementById("engTabDsh");
  if (tabAgy && tabDsh) {
    const isDs = d.provider === "deepseek_harness" || d.provider === "deepseek_api";
    tabAgy.classList.toggle("active", !isDs);
    tabDsh.classList.toggle("active", isDs);
    if (!isDs && d.provider !== "antigravity_desktop") {
      const shortLbl = ((d.provider_presets && d.provider_presets[d.provider]?.label) || d.provider).split("（")[0].slice(0, 5);
      tabAgy.textContent = shortLbl;
    } else {
      tabAgy.textContent = "反重力";
    }
  }

  if (d.provider === "antigravity_desktop") {
    if (d.ls_alive) {
      badge.textContent = `● 本地直连 (${d.model || "flash"})`;
      badge.style.color = "var(--green)";
      badge.style.background = "var(--green-soft)";
    } else {
      badge.textContent = "● 点此选免费AI";
      badge.style.color = "var(--amber)";
      badge.style.background = "var(--amber-soft)";
    }
  } else if (d.has_api_key || d.provider === "ollama_local" || d.provider === "lmstudio_local") {
    badge.textContent = `● ${d.model || "已就绪"}`;
    badge.style.color = "var(--green)";
    badge.style.background = "var(--green-soft)";
  } else {
    badge.textContent = "● 点此填Key激活";
    badge.style.color = "var(--amber)";
    badge.style.background = "var(--amber-soft)";
  }
}

async function quickSwitchEngine(targetProvider) {
  const cur = STATE.agyConfig && STATE.agyConfig.provider;
  let nextProv = targetProvider;
  if (targetProvider === "antigravity_desktop" && STATE.agyConfig && !STATE.agyConfig.ls_alive) {
    // If friend doesn't have Antigravity installed, open the 4-tier wizard directly!
    openAgySettingsModal();
    return;
  }
  if (targetProvider === "deepseek_harness" && STATE.agyConfig && !STATE.agyConfig.dsh_installed) {
    nextProv = "deepseek_api";
  }
  const r = await fetch("/api/agy/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider: nextProv }),
  });
  const d = await r.json();
  if (d.ok) {
    STATE.agyConfig = d;
    updateAgyBadge(d);
    if (!d.has_api_key && nextProv !== "antigravity_desktop") {
      showToast("请粘贴 API Key（或点选智谱免费 GLM）即可激活连接");
      openAgySettingsModal();
    } else {
      showToast(`已切换至 ${d.provider_label || nextProv}`);
    }
  }
}

function openAgySettingsModal() {
  loadAgyConfig();
  sniffLocalAiEnvironments(false);
  document.getElementById("cfgApiKey").value = "";
  const resBox = document.getElementById("agyConnTestResult");
  if (resBox) resBox.style.display = "none";
  document.getElementById("agySettingsModal").classList.add("open");
}

function closeAgySettingsModal() {
  document.getElementById("agySettingsModal").classList.remove("open");
}

function onProviderChange(fromCard) {
  const p = document.getElementById("cfgProvider").value;
  const m = document.getElementById("cfgModel");
  const bu = document.getElementById("cfgBaseUrl");
  const dshBox = document.getElementById("dshExtraFields");
  if (dshBox) dshBox.style.display = p === "deepseek_harness" ? "block" : "none";

  const presets = (STATE.agyConfig && STATE.agyConfig.provider_presets) || {};
  const meta = presets[p];
  if (meta) {
    if (meta.default_model) m.value = meta.default_model;
    if (bu) bu.value = meta.base_url || "";
  }
  renderAiPresetCards(p);
  syncApplyKeyLinkUI(p);
  const resBox = document.getElementById("agyConnTestResult");
  if (resBox) resBox.style.display = "none";
  if (fromCard && meta && meta.needs_key) {
    document.getElementById("cfgApiKey")?.focus();
  }
}

async function testAgyConnectionNow() {
  const btn = document.getElementById("btnTestAgyConn");
  const box = document.getElementById("agyConnTestResult");
  btn.disabled = true;
  btn.textContent = "⏳ 正在连通测速...";
  box.style.display = "block";
  box.style.background = "var(--qq-blue-soft)";
  box.style.color = "var(--qq-blue)";
  box.textContent = "正在向目标模型发送极简握手测试并测量网络延迟...";
  try {
    const r = await fetch("/api/agy/test-connection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: document.getElementById("cfgProvider").value,
        model: document.getElementById("cfgModel").value.trim(),
        base_url: document.getElementById("cfgBaseUrl").value.trim(),
        api_key: document.getElementById("cfgApiKey").value.trim(),
        dsh_provider: document.getElementById("cfgDshProvider")?.value,
      }),
    });
    const d = await r.json();
    if (d.ok) {
      box.style.background = "var(--green-soft)";
      box.style.color = "var(--green)";
      box.textContent = `${d.diagnosis}（模型回复：「${d.reply_preview || "OK"}」）`;
    } else {
      box.style.background = "var(--red-soft)";
      box.style.color = "var(--red)";
      box.textContent = d.diagnosis || "连接未通过，请检查 API Key 或网络";
    }
  } catch (err) {
    box.style.background = "var(--red-soft)";
    box.style.color = "var(--red)";
    box.textContent = "测速请求异常：" + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ 测试连接与延迟";
  }
}

async function exportMountedPromptForWebAi() {
  const ta = document.getElementById("b4ChatInput");
  const selectedLogRefs = getEffectiveSelectedLogRefs();
  const editorVal = STATE.currentDocIsRichHtml ? "" : document.getElementById("b3Editor").value;
  showToast("📋 正在打包当前勾选的跑团 Log、世界书与提问...");
  const r = await fetch("/api/agy/export-web-prompt", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message: ta.value.trim(),
      mount_qq_log: STATE.ctxQQ && selectedLogRefs.length > 0,
      selected_log_refs: selectedLogRefs,
      qq_log_version: document.getElementById("ctxQQLogVer").value,
      mount_active_md: STATE.ctxMd && Boolean(editorVal.trim()),
      active_md_title: document.getElementById("b3DocPathInput").value.trim(),
      active_md_content: editorVal,
      upload_ids: Array.from(STATE.checkedUploads),
      workspace_paths: Array.from(STATE.checkedWorkspacePaths),
    }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("打包失败：" + (d.error || "未知错误"));
    return;
  }
  await navigator.clipboard.writeText(d.compiled_prompt || "");
  const fileNote = d.saved_rel_path ? `（因超过 4.5 万字，同时已落盘至 ${d.saved_rel_path} 可直接作为附件拖进网页版 AI）` : "";
  showToast(`📋 已打包 ${d.block_count} 份资料（共 ${d.char_count.toLocaleString()} 字）至剪贴板！可直接 Ctrl+V 粘贴到网页版 DeepSeek / 豆包 / Kimi${fileNote}`, 4800);
}

async function saveAgySettings() {
  const r = await fetch("/api/agy/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      provider: document.getElementById("cfgProvider").value,
      model: document.getElementById("cfgModel").value.trim(),
      base_url: document.getElementById("cfgBaseUrl").value.trim(),
      api_key: document.getElementById("cfgApiKey").value.trim(),
      dsh_provider: document.getElementById("cfgDshProvider") ? document.getElementById("cfgDshProvider").value : undefined,
      dsh_reasoning_effort: document.getElementById("cfgDshEffort") ? document.getElementById("cfgDshEffort").value : undefined,
    }),
  });
  const d = await r.json();
  if (d.ok) {
    STATE.agyConfig = d;
    updateAgyBadge(d);
    closeAgySettingsModal();
    showToast("引擎连接设置已保存");
  }
}

async function resetAgyChat() {
  await fetch("/api/agy/reset", { method: "POST" });
  document.getElementById("b4ChatList").innerHTML = `
    <div class="bubble-ai"><div class="md-prose"><p style="margin:0;">已开启新对话，上方已勾选的挂载资料仍保持自动同步。</p></div></div>
  `;
}

function fillQuickPrompt(txt) {
  const ta = document.getElementById("b4ChatInput");
  ta.value = txt;
  ta.focus();
}

document.getElementById("b4ChatInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendAgyMessage();
  }
});

async function sendAgyMessage() {
  if (STATE.agyStreaming) return;
  const ta = document.getElementById("b4ChatInput");
  const msg = ta.value.trim();
  if (!msg) return;
  ta.value = "";
  document.getElementById("b4LibraryDrawer").classList.remove("open");

  const chatList = document.getElementById("b4ChatList");
  const selectedLogRefs = getEffectiveSelectedLogRefs();
  const mountQQ = STATE.ctxQQ && selectedLogRefs.length > 0;
  const mountImgs = STATE.ctxImgs && Boolean(STATE.activeSession);
  const editorVal = STATE.currentDocIsRichHtml ? "" : document.getElementById("b3Editor").value;
  const mountMd = STATE.ctxMd && Boolean(editorVal.trim());
  const uploadIds = Array.from(STATE.checkedUploads);
  const wsPaths = Array.from(STATE.checkedWorkspacePaths);

  const tags = [];
  selectedLogRefs.forEach(ref => {
    const lb = getLogRefShortLabel(ref);
    if (lb) tags.push(lb);
  });
  if (mountImgs) tags.push("群原图");
  if (mountMd) tags.push(document.getElementById("b3DocPathInput").value || "当前文档");
  if (wsPaths.length) tags.push(`世界书×${wsPaths.length}`);
  if (uploadIds.length) tags.push(`上传资料×${uploadIds.length}`);

  const userDiv = document.createElement("div");
  userDiv.className = "bubble-user";
  userDiv.innerHTML = `
    ${tags.length ? `<div class="u-tags">${tags.map(t => `<span class="u-tag">${escHtml(t)}</span>`).join("")}</div>` : ""}
    <div style="white-space:pre-wrap;">${escHtml(msg)}</div>
  `;
  chatList.appendChild(userDiv);

  const botDiv = document.createElement("div");
  botDiv.className = "bubble-ai";
  botDiv.innerHTML = `
    <div class="thought-area"></div>
    <div class="tools-area"></div>
    <div class="md-prose reply-body"><span style="color:var(--text-muted);">正在思考...</span></div>
    <div class="bubble-footer" style="display:none;"></div>
  `;
  chatList.appendChild(botDiv);
  chatList.scrollTop = chatList.scrollHeight;

  STATE.agyStreaming = true;
  document.getElementById("b4SendBtn").disabled = true;

  let fullTokens = "";
  let fullThoughts = "";
  let gotError = false;
  let gotDone = false;
  let currentJobId = "";

  function attachReplyFooter() {
    if (!fullTokens.trim()) return;
    const foot = botDiv.querySelector(".bubble-footer");
    foot.style.display = "flex";
    foot._rawMd = fullTokens;
    foot.innerHTML = `
      <button class="btn-ghost" style="color:var(--qq-blue);font-weight:600;" onclick="insertReplyAtCursor(this)" title="将回复插入到左侧编辑器当前光标位置">⤓ 插入光标处</button>
      <button class="btn-ghost" onclick="appendReplyToEditor(this)">追加到文末</button>
      <button class="btn-ghost" onclick="saveReplyAsNewDoc(this)">存为新文档</button>
      <button class="btn-ghost" onclick="copyReplyText(this)">复制</button>
    `;
  }

  async function pollJobUntilDone(jid) {
    for (let tick = 0; tick < 200; tick++) {
      await new Promise(res => setTimeout(res, 600));
      try {
        const jr = await fetch(`/api/agy/job/${encodeURIComponent(jid)}`);
        const jd = await jr.json();
        if (!jd.ok) break;
        if (jd.thoughts && jd.thoughts.length > fullThoughts.length) {
          fullThoughts = jd.thoughts;
          botDiv.querySelector(".thought-area").innerHTML =
            `<details class="thought-fold"><summary style="cursor:pointer;">查看思考过程</summary><div style="white-space:pre-wrap;margin-top:6px;">${escHtml(fullThoughts)}</div></details>`;
        }
        if (jd.text) {
          fullTokens = jd.text;
          botDiv.querySelector(".reply-body").innerHTML = renderMarkdown(fullTokens);
          chatList.scrollTop = chatList.scrollHeight;
        } else if (jd.status && !jd.error) {
          botDiv.querySelector(".reply-body").innerHTML = `<span style="color:var(--text-muted);">${escHtml(jd.status)}</span>`;
        }
        if (jd.error) {
          gotError = true;
          botDiv.querySelector(".reply-body").innerHTML =
            `<div style="color:var(--red);margin-bottom:8px;">${escHtml(jd.error)}</div>` +
            `<button class="btn-action" onclick="openAgySettingsModal()">打开连接设置</button>`;
        }
        if (jd.done) {
          gotDone = true;
          break;
        }
      } catch (_pe) {}
    }
  }

  try {
    const resp = await fetch("/api/agy/chat-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: msg,
        mount_qq_log: mountQQ,
        selected_log_refs: selectedLogRefs,
        qq_log_version: document.getElementById("ctxQQLogVer").value,
        mount_qq_images: mountImgs,
        mount_active_md: mountMd,
        active_md_title: document.getElementById("b3DocPathInput").value.trim(),
        active_md_content: editorVal,
        upload_ids: uploadIds,
        workspace_paths: wsPaths,
      }),
    });
    currentJobId = resp.headers.get("X-Chat-Job-Id") || "";

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    function handleSseBlock(block) {
      const dataLine = block.split(/\r?\n/).find(l => l.startsWith("data:"));
      if (!dataLine) return;
      let ev;
      try { ev = JSON.parse(dataLine.slice(5).trim()); } catch (_e) { return; }

      if (ev.type === "job") {
        if (ev.job_id) currentJobId = ev.job_id;
        if (!fullTokens && ev.text) {
          botDiv.querySelector(".reply-body").innerHTML = `<span style="color:var(--text-muted);">${escHtml(ev.text)}</span>`;
        }
      } else if (ev.type === "status") {
        if (!fullTokens) {
          botDiv.querySelector(".reply-body").innerHTML = `<span style="color:var(--text-muted);">${escHtml(ev.text || "正在思考...")}</span>`;
        }
      } else if (ev.type === "thought") {
        fullThoughts += ev.text || "";
        botDiv.querySelector(".thought-area").innerHTML =
          `<details class="thought-fold"><summary style="cursor:pointer;">查看思考过程</summary><div style="white-space:pre-wrap;margin-top:6px;">${escHtml(fullThoughts)}</div></details>`;
      } else if (ev.type === "tool") {
        const pill = document.createElement("span");
        pill.className = "tool-tag";
        pill.textContent = `调用工具: ${ev.name}`;
        botDiv.querySelector(".tools-area").appendChild(pill);
      } else if (ev.type === "token") {
        fullTokens += ev.text || "";
        botDiv.querySelector(".reply-body").innerHTML = renderMarkdown(fullTokens);
        chatList.scrollTop = chatList.scrollHeight;
      } else if (ev.type === "done") {
        gotDone = true;
        if (!fullTokens && ev.full_text) {
          fullTokens = ev.full_text;
          botDiv.querySelector(".reply-body").innerHTML = renderMarkdown(fullTokens);
        }
      } else if (ev.type === "error") {
        gotError = true;
        gotDone = true;
        botDiv.querySelector(".reply-body").innerHTML =
          `<div style="color:var(--red);margin-bottom:8px;">${escHtml(ev.message)}</div>` +
          `<button class="btn-action" onclick="openAgySettingsModal()">打开连接设置</button>`;
      }
    }

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          buf += decoder.decode();
          if (buf.trim()) buf.split(/\r?\n\r?\n/).forEach(handleSseBlock);
          break;
        }
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split(/\r?\n\r?\n/);
        buf = parts.pop() || "";
        for (const b of parts) handleSseBlock(b);
      }
    } catch (_streamAbortErr) {
      // Fall through to currentJobId recovery below!
    }

    if (!gotDone && currentJobId) {
      await pollJobUntilDone(currentJobId);
    }

    if (fullTokens.trim()) {
      attachReplyFooter();
    } else if (!gotError) {
      botDiv.querySelector(".reply-body").innerHTML =
        `<span style="color:var(--amber);">本次响应未返回文本，请点击发送重试。</span>`;
    }
  } catch (e) {
    if (currentJobId && !gotDone) {
      await pollJobUntilDone(currentJobId);
    }
    if (fullTokens.trim()) {
      attachReplyFooter();
    } else if (!gotError) {
      gotError = true;
      botDiv.querySelector(".reply-body").innerHTML = `<span style="color:var(--red);">连接中断：${escHtml(e.message)}</span>`;
    }
  } finally {
    STATE.agyStreaming = false;
    document.getElementById("b4SendBtn").disabled = false;
  }
}

function unwrapOuterMarkdownFence(text) {
  const s = String(text || "").trim();
  const m = s.match(/^```(?:markdown|md)\s*\r?\n([\s\S]*?)\r?\n```$/i);
  return m ? m[1].trim() : s;
}

async function insertReplyAtCursor(btn) {
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  switchBlock("block3");
  if (STATE.currentDocIsRichHtml) {
    await saveReplyAsNewDoc(btn);
    return;
  }
  if (STATE.b3ViewMode === "preview") setB3ViewMode("edit");
  insertRawTextIntoB3Editor(md);
  showToast("⤓ 已精准插入当前光标处！");
}

async function appendReplyToEditor(btn) {
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  switchBlock("block3");
  if (STATE.currentDocIsRichHtml) {
    await saveReplyAsNewDoc(btn);
    return;
  }
  const ta = document.getElementById("b3Editor");
  ta.value = (ta.value ? ta.value.trimEnd() + "\n\n" : "") + md + "\n";
  if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
  onEditorInput();
  showToast("已追加至写作区，记得按 Ctrl + S 保存");
}

async function saveReplyAsNewDoc(btn) {
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  const targetDir = getEffectiveTargetFolder() || "drafts";
  const title = prompt(`保存至「${targetDir}」的文档标题：`, `跑团纪要_${new Date().toISOString().slice(5, 16).replace(/[:T]/g, "-")}.md`);
  if (!title) return;
  const rel = `${targetDir}/${title.endsWith(".md") ? title : title + ".md"}`;
  switchBlock("block3");
  STATE.currentDocIsRichHtml = false;
  document.getElementById("b3DocPathInput").value = rel;
  document.getElementById("b3Editor").value = md;
  applyB3ViewVisibility();
  onEditorInput();
  await saveCurrentDoc();
}

function copyReplyText(btn) {
  navigator.clipboard.writeText(btn.parentElement._rawMd || "").then(() => showToast("已复制到剪贴板"));
}

// ==================== [SECTION 5 · 关于与系统维护栏] Custom Icon Sync, GitHub Reserved Interface, Changelog & System Logs (对应 backend/about_routes.py) ====================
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

// ==================== Unified Icon Library (`图标库`), Crop Ask ("否"=White / "是"=Blue) & 1:1 Cropper ====================
const _ICON_FLOW = {
  target: null,       // { type: 'app' | 'category' | 'folder' | 'library_only', id: string, label: string, hasIcon?: boolean }
  pendingFile: null,
  objectUrl: "",
  imgEl: null,
  imgX: 0,
  imgY: 0,
  drawW: 0,
  drawH: 0,
  scale: 1,
  boxX: 0,
  boxY: 0,
  boxSize: 200,
  dragMode: "",
  dragStartX: 0,
  dragStartY: 0,
  origBox: null,
};

function triggerIconUploadForTarget(target) {
  _ICON_FLOW.target = target || { type: "library_only", id: "", label: "本地图标库" };
  const inp = document.getElementById("unifiedIconFileInput");
  if (inp) {
    inp.value = "";
    inp.click();
  }
}

function onUnifiedIconFileChosen(fileList) {
  if (!fileList || !fileList.length) return;
  const f = fileList[0];
  document.getElementById("unifiedIconFileInput").value = "";
  startIconFileFlow(f, _ICON_FLOW.target || { type: "library_only", id: "", label: "本地图标库" });
}

function startIconFileFlow(file, target) {
  if (!file) return;
  if (_ICON_FLOW.objectUrl) {
    URL.revokeObjectURL(_ICON_FLOW.objectUrl);
    _ICON_FLOW.objectUrl = "";
  }
  _ICON_FLOW.target = target || { type: "library_only", id: "", label: "本地图标库" };
  _ICON_FLOW.pendingFile = file;
  _ICON_FLOW.objectUrl = URL.createObjectURL(file);

  const prevImg = document.getElementById("iconCropAskPreviewImg");
  prevImg.src = _ICON_FLOW.objectUrl;
  document.getElementById("iconCropAskTargetHint").textContent =
    `应用目标：${_ICON_FLOW.target.label}。选择「是」可框选截取画面；选择「否」直接按原图上传并归档至图标库。`;
  document.getElementById("iconCropAskModal").classList.add("open");
}

function cancelIconCropFlow() {
  document.getElementById("iconCropAskModal")?.classList.remove("open");
  document.getElementById("iconCropEditorModal")?.classList.remove("open");
  if (_ICON_FLOW.objectUrl) {
    URL.revokeObjectURL(_ICON_FLOW.objectUrl);
    _ICON_FLOW.objectUrl = "";
  }
  _ICON_FLOW.pendingFile = null;
  _ICON_FLOW.imgEl = null;
}

async function onCropAskChoice(wantCrop) {
  document.getElementById("iconCropAskModal").classList.remove("open");
  if (!wantCrop) {
    // "否" (White button) -> Directly upload original file & archive to `图标库`
    const file = _ICON_FLOW.pendingFile;
    const target = _ICON_FLOW.target;
    if (file) {
      await uploadAndApplyIconBlob(file, file.name || "自定义图标.png", target);
    }
    cancelIconCropFlow();
    return;
  }
  // "是" (Blue button) -> Open interactive 1:1 image cropper!
  openInteractiveIconCropper();
}

function openInteractiveIconCropper() {
  if (!_ICON_FLOW.objectUrl) return;
  const img = new Image();
  img.onload = () => {
    _ICON_FLOW.imgEl = img;
    const CW = 340, CH = 340, pad = 14;
    const nw = Math.max(1, img.naturalWidth);
    const nh = Math.max(1, img.naturalHeight);
    const sc = Math.min((CW - pad * 2) / nw, (CH - pad * 2) / nh);
    _ICON_FLOW.scale = sc;
    _ICON_FLOW.drawW = nw * sc;
    _ICON_FLOW.drawH = nh * sc;
    _ICON_FLOW.imgX = (CW - _ICON_FLOW.drawW) / 2;
    _ICON_FLOW.imgY = (CH - _ICON_FLOW.drawH) / 2;

    const minSide = Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH);
    _ICON_FLOW.boxSize = Math.max(24, minSide * 0.82);
    _ICON_FLOW.boxX = _ICON_FLOW.imgX + (_ICON_FLOW.drawW - _ICON_FLOW.boxSize) / 2;
    _ICON_FLOW.boxY = _ICON_FLOW.imgY + (_ICON_FLOW.drawH - _ICON_FLOW.boxSize) / 2;

    const slider = document.getElementById("cropSizeSlider");
    if (slider) slider.value = "82";
    document.getElementById("iconCropEditorModal").classList.add("open");
    renderIconCropperCanvas();
  };
  img.onerror = () => {
    showToast("无法读取该图片格式进行裁剪，已改用原图上传");
    if (_ICON_FLOW.pendingFile) {
      uploadAndApplyIconBlob(_ICON_FLOW.pendingFile, _ICON_FLOW.pendingFile.name, _ICON_FLOW.target);
    }
    cancelIconCropFlow();
  };
  img.src = _ICON_FLOW.objectUrl;
}

function clampCropBox() {
  const minSide = Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH);
  const minAllowed = Math.min(minSide, Math.max(18, minSide * 0.12));
  _ICON_FLOW.boxSize = Math.max(minAllowed, Math.min(minSide, _ICON_FLOW.boxSize));
  _ICON_FLOW.boxX = Math.max(_ICON_FLOW.imgX, Math.min(_ICON_FLOW.imgX + _ICON_FLOW.drawW - _ICON_FLOW.boxSize, _ICON_FLOW.boxX));
  _ICON_FLOW.boxY = Math.max(_ICON_FLOW.imgY, Math.min(_ICON_FLOW.imgY + _ICON_FLOW.drawH - _ICON_FLOW.boxSize, _ICON_FLOW.boxY));
  const slider = document.getElementById("cropSizeSlider");
  if (slider && minSide > 0) {
    slider.value = String(Math.round((_ICON_FLOW.boxSize / minSide) * 100));
  }
}

function onCropSizeSliderInput(pctVal) {
  if (!_ICON_FLOW.imgEl) return;
  const minSide = Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH);
  const cx = _ICON_FLOW.boxX + _ICON_FLOW.boxSize / 2;
  const cy = _ICON_FLOW.boxY + _ICON_FLOW.boxSize / 2;
  const newSize = minSide * (Math.max(12, Math.min(100, Number(pctVal) || 80)) / 100);
  _ICON_FLOW.boxSize = newSize;
  _ICON_FLOW.boxX = cx - newSize / 2;
  _ICON_FLOW.boxY = cy - newSize / 2;
  clampCropBox();
  renderIconCropperCanvas();
}

function renderIconCropperCanvas() {
  const cv = document.getElementById("iconCropCanvas");
  const img = _ICON_FLOW.imgEl;
  if (!cv || !img) return;
  const ctx = cv.getContext("2d");
  const CW = cv.width, CH = cv.height;
  ctx.clearRect(0, 0, CW, CH);

  ctx.drawImage(img, _ICON_FLOW.imgX, _ICON_FLOW.imgY, _ICON_FLOW.drawW, _ICON_FLOW.drawH);

  const bx = _ICON_FLOW.boxX, by = _ICON_FLOW.boxY, bs = _ICON_FLOW.boxSize;
  ctx.fillStyle = "rgba(15, 23, 42, 0.54)";
  ctx.fillRect(0, 0, CW, by);
  ctx.fillRect(0, by + bs, CW, CH - (by + bs));
  ctx.fillRect(0, by, bx, bs);
  ctx.fillRect(bx + bs, by, CW - (bx + bs), bs);

  // Rule of thirds lines
  ctx.strokeStyle = "rgba(255, 255, 255, 0.45)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(bx + bs / 3, by); ctx.lineTo(bx + bs / 3, by + bs);
  ctx.moveTo(bx + (bs * 2) / 3, by); ctx.lineTo(bx + (bs * 2) / 3, by + bs);
  ctx.moveTo(bx, by + bs / 3); ctx.lineTo(bx + bs, by + bs / 3);
  ctx.moveTo(bx, by + (bs * 2) / 3); ctx.lineTo(bx + bs, by + (bs * 2) / 3);
  ctx.stroke();

  // Main blue crop border
  ctx.strokeStyle = "#0099ff";
  ctx.lineWidth = 2;
  ctx.strokeRect(bx, by, bs, bs);

  // 4 corner handles
  const hs = 8;
  const corners = [
    [bx - hs / 2, by - hs / 2],
    [bx + bs - hs / 2, by - hs / 2],
    [bx - hs / 2, by + bs - hs / 2],
    [bx + bs - hs / 2, by + bs - hs / 2],
  ];
  corners.forEach(([hx, hy]) => {
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(hx, hy, hs, hs);
    ctx.strokeStyle = "#0099ff";
    ctx.lineWidth = 2;
    ctx.strokeRect(hx, hy, hs, hs);
  });

  // Live 1:1 previews
  const sx = Math.max(0, (bx - _ICON_FLOW.imgX) / _ICON_FLOW.scale);
  const sy = Math.max(0, (by - _ICON_FLOW.imgY) / _ICON_FLOW.scale);
  const sSize = Math.max(1, bs / _ICON_FLOW.scale);

  ["cropPreviewLarge", "cropPreviewSmall"].forEach(cid => {
    const pcv = document.getElementById(cid);
    if (!pcv) return;
    const pctx = pcv.getContext("2d");
    pctx.clearRect(0, 0, pcv.width, pcv.height);
    pctx.drawImage(img, sx, sy, sSize, sSize, 0, 0, pcv.width, pcv.height);
  });
}

(function initCropperCanvasEvents() {
  const cv = document.getElementById("iconCropCanvas");
  if (!cv) return;

  function getPos(e) {
    const r = cv.getBoundingClientRect();
    return {
      x: ((e.clientX - r.left) / r.width) * cv.width,
      y: ((e.clientY - r.top) / r.height) * cv.height,
    };
  }

  function hitCorner(px, py) {
    const bx = _ICON_FLOW.boxX, by = _ICON_FLOW.boxY, bs = _ICON_FLOW.boxSize;
    const tol = 13;
    if (Math.hypot(px - bx, py - by) <= tol) return "nw";
    if (Math.hypot(px - (bx + bs), py - by) <= tol) return "ne";
    if (Math.hypot(px - bx, py - (by + bs)) <= tol) return "sw";
    if (Math.hypot(px - (bx + bs), py - (by + bs)) <= tol) return "se";
    return "";
  }

  cv.addEventListener("mousedown", (e) => {
    if (!_ICON_FLOW.imgEl) return;
    e.preventDefault();
    const p = getPos(e);
    const c = hitCorner(p.x, p.y);
    _ICON_FLOW.dragStartX = p.x;
    _ICON_FLOW.dragStartY = p.y;
    if (c) {
      _ICON_FLOW.dragMode = c;
    } else if (
      p.x >= _ICON_FLOW.boxX && p.x <= _ICON_FLOW.boxX + _ICON_FLOW.boxSize &&
      p.y >= _ICON_FLOW.boxY && p.y <= _ICON_FLOW.boxY + _ICON_FLOW.boxSize
    ) {
      _ICON_FLOW.dragMode = "move";
    } else {
      _ICON_FLOW.boxX = p.x - _ICON_FLOW.boxSize / 2;
      _ICON_FLOW.boxY = p.y - _ICON_FLOW.boxSize / 2;
      clampCropBox();
      renderIconCropperCanvas();
      _ICON_FLOW.dragMode = "move";
    }
    _ICON_FLOW.origBox = { x: _ICON_FLOW.boxX, y: _ICON_FLOW.boxY, size: _ICON_FLOW.boxSize };
  });

  window.addEventListener("mousemove", (e) => {
    if (!_ICON_FLOW.dragMode || !_ICON_FLOW.imgEl || !_ICON_FLOW.origBox) return;
    const p = getPos(e);
    const dx = p.x - _ICON_FLOW.dragStartX;
    const dy = p.y - _ICON_FLOW.dragStartY;
    const ob = _ICON_FLOW.origBox;

    if (_ICON_FLOW.dragMode === "move") {
      _ICON_FLOW.boxX = ob.x + dx;
      _ICON_FLOW.boxY = ob.y + dy;
    } else if (_ICON_FLOW.dragMode === "se") {
      const delta = Math.max(dx, dy);
      _ICON_FLOW.boxSize = ob.size + delta;
      _ICON_FLOW.boxX = ob.x;
      _ICON_FLOW.boxY = ob.y;
    } else if (_ICON_FLOW.dragMode === "nw") {
      const delta = Math.min(dx, dy);
      const ns = Math.max(20, Math.min(Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH), ob.size - delta));
      _ICON_FLOW.boxX = ob.x + ob.size - ns;
      _ICON_FLOW.boxY = ob.y + ob.size - ns;
      _ICON_FLOW.boxSize = ns;
    } else if (_ICON_FLOW.dragMode === "ne") {
      const delta = Math.max(dx, -dy);
      const ns = Math.max(20, Math.min(Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH), ob.size + delta));
      _ICON_FLOW.boxX = ob.x;
      _ICON_FLOW.boxY = ob.y + ob.size - ns;
      _ICON_FLOW.boxSize = ns;
    } else if (_ICON_FLOW.dragMode === "sw") {
      const delta = Math.max(-dx, dy);
      const ns = Math.max(20, Math.min(Math.min(_ICON_FLOW.drawW, _ICON_FLOW.drawH), ob.size + delta));
      _ICON_FLOW.boxX = ob.x + ob.size - ns;
      _ICON_FLOW.boxY = ob.y;
      _ICON_FLOW.boxSize = ns;
    }
    clampCropBox();
    renderIconCropperCanvas();
  });

  window.addEventListener("mouseup", () => {
    _ICON_FLOW.dragMode = "";
  });

  cv.addEventListener("wheel", (e) => {
    if (!_ICON_FLOW.imgEl) return;
    e.preventDefault();
    const cx = _ICON_FLOW.boxX + _ICON_FLOW.boxSize / 2;
    const cy = _ICON_FLOW.boxY + _ICON_FLOW.boxSize / 2;
    const factor = e.deltaY < 0 ? 0.92 : 1.08;
    _ICON_FLOW.boxSize *= factor;
    _ICON_FLOW.boxX = cx - _ICON_FLOW.boxSize / 2;
    _ICON_FLOW.boxY = cy - _ICON_FLOW.boxSize / 2;
    clampCropBox();
    renderIconCropperCanvas();
  }, { passive: false });
})();

async function confirmCroppedIconUpload() {
  const img = _ICON_FLOW.imgEl;
  if (!img) return;
  const sx = Math.max(0, (_ICON_FLOW.boxX - _ICON_FLOW.imgX) / _ICON_FLOW.scale);
  const sy = Math.max(0, (_ICON_FLOW.boxY - _ICON_FLOW.imgY) / _ICON_FLOW.scale);
  const sSize = Math.max(1, _ICON_FLOW.boxSize / _ICON_FLOW.scale);

  const off = document.createElement("canvas");
  off.width = 512;
  off.height = 512;
  const octx = off.getContext("2d");
  octx.drawImage(img, sx, sy, sSize, sSize, 0, 0, 512, 512);

  const origStem = (_ICON_FLOW.pendingFile?.name || "图标").replace(/\.[^.]+$/, "");
  const target = _ICON_FLOW.target;

  off.toBlob(async (blob) => {
    if (!blob) {
      showToast("生成截取图像失败");
      return;
    }
    document.getElementById("iconCropEditorModal").classList.remove("open");
    await uploadAndApplyIconBlob(blob, `${origStem}_截取.png`, target);
    cancelIconCropFlow();
  }, "image/png");
}

async function uploadAndApplyIconBlob(blobOrFile, fileName, target) {
  const tgt = target || { type: "library_only", id: "", label: "图标库" };
  const fd = new FormData();
  fd.append("file", blobOrFile, fileName || "图标.png");
  fd.append("orig_name", fileName || "图标.png");
  fd.append("target_type", tgt.type || "");
  fd.append("target_id", tgt.id || "");

  showToast(tgt.type === "app" ? "正在同步软件图标、快捷方式与图标库..." : "正在保存至图标库并应用图标...");
  try {
    const r = await fetch("/api/icon-library/upload", { method: "POST", body: fd });
    const d = await r.json();
    if (!d.ok) {
      showToast("图标上传失败：" + d.error, 4000);
      return;
    }
    if (tgt.type === "app" && d.version) {
      refreshBrowserIconLinks(d.version);
      showToast("软件图标已更新（同步至快捷方式与任务栏，并已归档至图标库）！", 3600);
    } else if (tgt.type === "category" || tgt.type === "folder") {
      await loadWorkspaceTree();
      showToast(`已为${tgt.label}设置图标，并自动存入「图标库」！`);
    } else {
      showToast("新图标已存入「图标库」！");
    }
    if (document.getElementById("iconLibraryModal").classList.contains("open")) {
      await refreshIconLibraryGrid();
      closeIconLibraryModal();
    }
  } catch (err) {
    showToast("图标上传异常：" + err.message, 4000);
  }
}

async function openIconLibraryModal(target) {
  _ICON_FLOW.target = target || { type: "library_only", id: "", label: "本地图标库" };
  const titleEl = document.getElementById("iconLibModalTitle");
  const clearBtn = document.getElementById("iconLibClearBtn");
  if (_ICON_FLOW.target.type === "library_only") {
    titleEl.textContent = "图标库管理";
    clearBtn.style.display = "none";
  } else {
    titleEl.textContent = `设置图标 — ${_ICON_FLOW.target.label}`;
    clearBtn.style.display = (_ICON_FLOW.target.type === "category" || _ICON_FLOW.target.type === "folder") ? "inline-flex" : "none";
  }
  document.getElementById("iconLibraryModal").classList.add("open");
  await refreshIconLibraryGrid();
}

function closeIconLibraryModal() {
  document.getElementById("iconLibraryModal")?.classList.remove("open");
}

function triggerNewUploadFromLibraryModal() {
  triggerIconUploadForTarget(_ICON_FLOW.target || { type: "library_only", id: "", label: "本地图标库" });
}

async function refreshIconLibraryGrid() {
  const grid = document.getElementById("iconLibGrid");
  if (!grid) return;
  try {
    const r = await fetch("/api/icon-library");
    const d = await r.json();
    if (!d.ok) return;
    const icons = d.icons || [];
    if (!icons.length) {
      grid.innerHTML = `<div style="grid-column:1/-1;padding:24px 12px;text-align:center;color:var(--text-muted);font-size:12.5px;">「图标库」暂无已保存图标，点击上方「+ 选择新图片上传」后会自动归档于此，方便后续一键复用。</div>`;
      return;
    }
    grid.innerHTML = icons.map(ic => {
      return `
        <div class="icon-lib-tile" data-icon-fn="${escHtml(ic.file_name)}" title="点击直接应用：${escHtml(ic.label)}" onclick="applyIconFromLibrary(this.dataset.iconFn)">
          <button type="button" class="icon-lib-del" data-icon-fn="${escHtml(ic.file_name)}" title="从图标库删除此图标" onclick="event.stopPropagation(); deleteIconFromLibrary(this.dataset.iconFn)">×</button>
          <img src="${escHtml(ic.url)}" alt="${escHtml(ic.label)}" />
          <span class="icon-lib-tile-name">${escHtml(ic.label)}</span>
        </div>
      `;
    }).join("");
  } catch (_e) {}
}

async function applyIconFromLibrary(fileName) {
  const tgt = _ICON_FLOW.target || { type: "library_only", id: "", label: "本地图标库" };
  if (tgt.type === "library_only") {
    showToast(`图标库已就绪：右键任意写作栏目或文件夹即可一键套用「${fileName}」`);
    return;
  }
  const r = await fetch("/api/workspace/item-icon", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      target_type: tgt.type,
      target_id: tgt.id,
      icon_file: fileName,
    }),
  });
  const d = await r.json();
  if (!d.ok) {
    showToast("应用图标失败：" + d.error);
    return;
  }
  if (tgt.type === "app" && d.version) {
    refreshBrowserIconLinks(d.version);
    showToast("已从「图标库」一键更换软件主图标，快捷方式与任务栏已同步！");
  } else {
    await loadWorkspaceTree();
    showToast(`已从「图标库」直接为${tgt.label}应用图标！`);
  }
  closeIconLibraryModal();
}

async function clearCurrentTargetCustomIcon() {
  const tgt = _ICON_FLOW.target;
  if (!tgt || (tgt.type !== "category" && tgt.type !== "folder")) return;
  await setTargetCustomIconFile(tgt.type, tgt.id, "", tgt.label);
  closeIconLibraryModal();
}

async function setTargetCustomIconFile(targetType, targetId, iconFile, labelText) {
  const r = await fetch("/api/workspace/item-icon", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_type: targetType, target_id: targetId, icon_file: iconFile }),
  });
  const d = await r.json();
  if (d.ok) {
    await loadWorkspaceTree();
    showToast(iconFile ? `已更新${labelText || ""}图标` : `已恢复${labelText || ""}默认图标`);
  }
}

async function deleteIconFromLibrary(fileName) {
  if (!confirm(`确定从「图标库」中删除图标「${fileName}」吗？`)) return;
  const r = await fetch(`/api/icon-library/img/${encodeURIComponent(fileName)}`, { method: "DELETE" });
  const d = await r.json();
  if (d.ok) {
    await Promise.all([refreshIconLibraryGrid(), loadWorkspaceTree()]);
    showToast("已从图标库移除该图标");
  }
}

async function openLocalIconLibraryFolder() {
  await fetch("/api/icon-library/open-folder", { method: "POST" });
}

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
          onClick: () => {
            switchBlock("block3");
            if (!STATE.currentDocIsRichHtml) {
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
      const items = [
        { icon: "📄", label: "在此新建文档", onClick: () => openCreateDocModal(fRel) },
        { icon: "📁", label: "在此新建子文件夹", onClick: () => openCreateFolderModal(fRel) },
        { sep: true },
        {
          icon: "🖼️",
          label: "设置文件夹图标",
          onClick: () => openIconLibraryModal({ type: "folder", id: fRel, label: `文件夹「${fName}」`, hasIcon: Boolean(fIcon) }),
        },
      ];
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
      showAppContextMenu(e.clientX, e.clientY, `文件夹：${fName}`, items);
      return;
    }

    // 5. Document File Row (`.file-row` in Block 3)
    const fileEl = e.target.closest("[data-ctx-kind='b3-file']");
    if (fileEl) {
      const fileRel = fileEl.dataset.fileRel;
      const fileName = fileEl.dataset.fileName || fileRel;
      showAppContextMenu(e.clientX, e.clientY, `文档：${fileName}`, [
        { icon: "📖", label: "打开文档", onClick: () => openWorkspaceDoc(fileRel) },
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
            if (STATE.currentDocPath === fileRel) {
              STATE.currentDocPath = "";
              document.getElementById("b3DocPathInput").value = "";
              document.getElementById("b3Editor").value = "";
              document.getElementById("b3PreviewInner").innerHTML = "";
            }
            await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
            showToast("已删除文档");
          },
        },
      ]);
      return;
    }

    // 6. Blank area inside Block 3 sidebar / file list
    if (e.target.closest(".b3-sidebar")) {
      showAppContextMenu(e.clientX, e.clientY, "写作空间目录", [
        { icon: "🔄", label: "刷新", onClick: async () => { await loadWorkspaceTree(); showToast("已刷新写作目录"); } },
        { icon: "📄", label: "新建文档", onClick: () => openCreateDocModal() },
        { icon: "📁", label: "新建文件夹", onClick: () => openCreateFolderModal() },
        { icon: "➕", label: "增加新的栏目", onClick: () => openAddCategoryModal() },
        { sep: true },
        { icon: "🗂️", label: "图标库管理", onClick: () => openIconLibraryModal({ type: "library_only", id: "", label: "本地图标库" }) },
      ]);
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
      const inB3Doc = Boolean(e.target.closest("#b3WysiwygEditor, #b3PreviewInner")) && !STATE.currentDocIsRichHtml;
      if (inB3Doc && selTxt.trim().length >= 2) {
        const launchPolishFromPreview = (pMode) => {
          if (STATE.b3WysiwygActive) syncWysiwygToEditor();
          const fullSrc = document.getElementById("b3Editor").value;
          const hitPos = fullSrc.indexOf(selTxt.trim());
          const sIdx = hitPos >= 0 ? hitPos : fullSrc.length;
          const eIdx = hitPos >= 0 ? hitPos + selTxt.trim().length : fullSrc.length;
          openAiInlinePolishModal(pMode, selTxt.trim(), sIdx, eIdx);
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

let _ABOUT_DATA = null;

async function loadAboutPanel() {
  try {
    const r = await fetch("/api/app/about");
    const d = await r.json();
    if (!d.ok) return;
    _ABOUT_DATA = d;

    document.getElementById("aboutAppName").textContent = d.app_name || "Trpg is all you need";
    document.getElementById("aboutVerBadge").textContent = `v${d.version}`;
    document.getElementById("aboutSubtitle").textContent = d.app_subtitle || "";

    const rt = d.runtime || {};
    const pills = [
      `<span class="env-chip">Python ${escHtml(rt.python || "")} · ${escHtml(rt.os || "")}</span>`,
      rt.antigravity_ls_alive
        ? `<span class="env-chip ok">● 反重力本地会话在线</span>`
        : `<span class="env-chip">○ 反重力离线</span>`,
      rt.deepseek_harness_installed
        ? `<span class="env-chip ok">● DeepSeek Harness v${escHtml(rt.deepseek_harness_version || "0.2.3")} 就绪</span>`
        : `<span class="env-chip">○ DeepSeek Harness 未安装</span>`,
      `<span class="env-chip ok">● 分级轮转日志已启用</span>`,
      `<span class="env-chip ok">⚖️ ${escHtml((d.credits && d.credits.license_spdx) || "GPL-3.0")} 开源协议</span>`,
    ];
    document.getElementById("aboutEnvPills").innerHTML = pills.join("");

    const gh = d.github || {};
    const urlDisp = document.getElementById("aboutGithubUrlDisplay");
    if (urlDisp) urlDisp.textContent = gh.repo_url || "https://github.com/Aerisfengling/Trpg-is-all-you-need";
    const brDisp = document.getElementById("aboutGithubBranchDisplay");
    if (brDisp) brDisp.textContent = gh.branch || "main";

    // Render Project Introduction & Co-Creation Credits (Auto-synced from backend/version_info.py)
    const intro = d.project_intro || {};
    if (intro.headline) {
      document.getElementById("aboutIntroHeadline").textContent = intro.headline;
    }
    document.getElementById("aboutIntroSyncBadge").textContent = `功能说明已同步至 v${d.version}`;
    if (intro.summary) {
      document.getElementById("aboutIntroSummary").textContent = intro.summary;
    }
    if (Array.isArray(intro.features)) {
      document.getElementById("aboutIntroFeatures").innerHTML = intro.features.map(ft => `
        <div class="about-feat-box">
          <div class="about-feat-title">${escHtml(ft.title)}</div>
          <div class="about-feat-desc">${escHtml(ft.desc)}</div>
        </div>
      `).join("");
    }
    if (intro.sync_note) {
      document.getElementById("aboutIntroFoot").textContent = intro.sync_note;
    }

    // Render Open-Source License & Upstream Third-Party Credits
    const cr = d.credits || {};
    const licBadge = document.getElementById("aboutLicenseBadge");
    if (licBadge && cr.license_spdx) licBadge.textContent = cr.license_spdx;
    const crBody = document.getElementById("aboutCreditsBody");
    if (crBody) {
      const upHtml = (cr.upstream_projects || []).map(u => `
        <div style="margin-top:8px;padding:10px 12px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--border);">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px;">
            <b style="color:var(--text-primary);">${escHtml(u.name)}</b>
            <span class="env-chip" style="font-size:11px;padding:1px 7px;">${escHtml(u.license)}</span>
            <a href="${escHtml(u.url)}" target="_blank" rel="noopener" style="font-size:12px;color:var(--qq-blue);text-decoration:none;">${escHtml(u.url)} ↗</a>
          </div>
          <div style="font-size:12.5px;color:var(--text-secondary);">${escHtml(u.scope)}</div>
        </div>
      `).join("");
      crBody.innerHTML = `
        <div style="margin-bottom:6px;"><b style="color:var(--text-primary);">${escHtml(cr.license_name || "GNU General Public License v3.0 (GPL-3.0)")}</b> · ${escHtml(cr.copyright || "")}</div>
        <div style="font-size:12.5px;margin-bottom:8px;">${escHtml(cr.license_summary || "")}</div>
        ${upHtml}
        <div style="margin-top:9px;font-size:12px;color:var(--text-muted);"><b>开源运行库声明：</b>${escHtml(cr.runtime_libs || "")}</div>
        <div style="margin-top:4px;font-size:12px;color:var(--text-muted);">${escHtml(cr.ecosystem_note || "")}</div>
      `;
    }

    // Render Changelog
    const clBox = document.getElementById("aboutPaneChangelog");
    clBox.innerHTML = (d.changelog || []).map(item => `
      <div class="cl-item">
        <span class="cl-dot"></span>
        <div class="cl-head">
          <span class="cl-ver">v${escHtml(item.version)}</span>
          <span class="cl-date">${escHtml(item.date)}</span>
          <span class="cl-tag">${escHtml(item.tag)}</span>
        </div>
        <ul class="cl-list">
          ${(item.highlights || []).map(h => `<li>${escHtml(h)}</li>`).join("")}
        </ul>
      </div>
    `).join("");

    // Render 4-Block Architecture Map
    const archBox = document.getElementById("aboutPaneArch");
    archBox.innerHTML = `<div class="arch-grid">` + (d.architecture || []).map(m => `
      <div class="arch-row">
        <div class="arch-row-top">
          <b style="font-size:14px;color:var(--text-primary);">${escHtml(m.block)}</b>
          <span class="ver-pill" style="font-size:11px;">${escHtml(m.tag)}</span>
        </div>
        <div style="font-size:13px;color:var(--text-secondary);margin-bottom:4px;">${escHtml(m.desc)}</div>
        <div class="arch-code-line">后端：${escHtml(m.backend)}</div>
        <div class="arch-code-line">前端：${escHtml(m.frontend)}</div>
      </div>
    `).join("") + `</div>`;

    // Also load system logs if currently on syslog subtab
    if (document.getElementById("aboutPaneSyslog").style.display !== "none") {
      await loadSystemLogs();
    }
  } catch (_e) {}
}

function switchAboutSubTab(tabId) {
  document.querySelectorAll("[data-atab]").forEach(b => b.classList.toggle("active", b.dataset.atab === tabId));
  document.getElementById("aboutPaneChangelog").style.display = tabId === "changelog" ? "block" : "none";
  document.getElementById("aboutPaneSyslog").style.display = tabId === "syslog" ? "block" : "none";
  document.getElementById("aboutPaneArch").style.display = tabId === "arch" ? "block" : "none";
  document.getElementById("aboutSyslogControls").style.display = tabId === "syslog" ? "flex" : "none";
  if (tabId === "syslog") loadSystemLogs();
}

const OFFICIAL_GITHUB_REPO_URL = "https://github.com/Aerisfengling/Trpg-is-all-you-need";
const AUTO_UPDATE_INTERVAL_MS = 24 * 60 * 60 * 1000;
let _PENDING_UPDATE_INFO = null;
let _LAST_AUTO_UPDATE_CHECK_MS = 0;

async function saveGithubConfig() {
  showToast("官方 GitHub 仓库链接已永久固定，不支持修改");
}

function openGithubLink(which) {
  const gh = (_ABOUT_DATA && _ABOUT_DATA.github) || {};
  const base = gh.repo_url || OFFICIAL_GITHUB_REPO_URL;
  let url = base;
  if (which === "issues") url = gh.issues_url || `${base}/issues`;
  else if (which === "releases") url = gh.releases_url || `${base}/releases`;
  window.open(url, "_blank", "noopener");
}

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

async function checkGithubUpdate(fromManualBtn = true) {
  const bar = document.getElementById("aboutUpdateResultBar");
  if (bar) {
    bar.style.display = "block";
    bar.style.color = "var(--text-secondary)";
    bar.textContent = "正在连接官方 GitHub 仓库检查最新版本...";
  }
  try {
    const r = await fetch("/api/app/check-update");
    const d = await r.json();
    if (!d.ok) {
      if (bar) {
        bar.style.color = "var(--red)";
        bar.textContent = d.error || "检查更新失败";
      } else {
        showToast(d.error || "检查更新失败");
      }
      return;
    }
    if (bar) {
      bar.style.color = d.has_update ? "var(--qq-blue)" : "var(--text-secondary)";
      bar.innerHTML = escHtml(d.message || "") + (
        d.release_url ? ` <a href="${escHtml(d.release_url)}" target="_blank" rel="noopener" style="color:var(--qq-blue);font-weight:600;margin-left:8px;">查看 Release 详情 ↗</a>` : ""
      );
    }
    if (d.has_update && fromManualBtn) {
      openGithubUpdatePromptModal(d);
    }
  } catch (e) {
    if (bar) {
      bar.style.color = "var(--red)";
      bar.textContent = "检查失败：" + e.message;
    }
  }
}

async function loadSystemLogs() {
  const tag = document.getElementById("syslogTagFilter").value;
  const level = document.getElementById("syslogLevelFilter").value;
  try {
    const r = await fetch(`/api/app/system-logs?limit=160&tag=${encodeURIComponent(tag)}&level=${encodeURIComponent(level)}`);
    const d = await r.json();
    if (!d.ok) return;
    document.getElementById("syslogFilePathHint").textContent = `日志文件位置：${d.log_file}（自动按 5MB × 5 份轮转保存）`;
    const box = document.getElementById("syslogConsoleBox");
    box.textContent = (d.entries && d.entries.length)
      ? d.entries.map(e => e.formatted).join("\n")
      : "暂无匹配的运行日志记录。";
    box.scrollTop = box.scrollHeight;
  } catch (_e) {}
}

async function openSystemLogsFolder() {
  await fetch("/api/app/open-system-logs", { method: "POST" });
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
}

function restartAutoSaveTimer() {
  if (STATE._autoSaveTimer) {
    clearInterval(STATE._autoSaveTimer);
    STATE._autoSaveTimer = null;
  }
  const mins = Number(STATE.studioSettings.auto_save_minutes || 0);
  if (mins <= 0) return;
  STATE._autoSaveTimer = setInterval(() => {
    if (STATE.editorDirty && !STATE.currentDocIsRichHtml) {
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
  await Promise.all([loadStudioSettings(), loadWorkspaceTree(), loadUploads(), loadLogMountOptions()]);
  showToast(`✓ 成功恢复 ${d.restored_files} 个文件！`);
}

// Pain point #07: Selection AI Inline Expand / Novel-Polish / Concise / Conflict Check
async function openAiInlinePolishModal(mode, selectedText, selStart, selEnd) {
  const titles = {
    expand: "✨ AI 扩写环境渲染与动作细节",
    novel: "🖋️ AI 润色为沉浸跑团小说体",
    concise: "📝 AI 精简提炼为设定词条摘要",
    conflict: "🔍 AI 核查与当前挂载世界书设定冲突",
  };
  const prompts = {
    expand: `请保留原有事实与设定，为下面这段跑团草稿补充环境氛围、光影感官与角色神态细节（直接输出扩写后的正文，不要寒暄）：\n\n${selectedText}`,
    novel: `请将下面这段跑团口语/记录润色为文笔流畅、富有画面感的奇幻/悬疑小说叙事段落（直接输出润色后的正文，不要额外解释）：\n\n${selectedText}`,
    concise: `请将下面这段内容精炼为条理清晰、适合放入 Gm 世界书速查卡的要点摘要（直接输出结果）：\n\n${selectedText}`,
    conflict: `请结合已挂载的世界书设定与上下文，仔细核查下面这段草稿是否存在人名、战力、时间线或世界观设定前后矛盾之处，并给出修正建议：\n\n${selectedText}`,
  };
  STATE.inlinePolishCtx = { mode, selStart, selEnd, origText: selectedText };
  document.getElementById("aiPolishTitle").textContent = titles[mode] || "✨ AI 选区创作助手";
  document.getElementById("aiPolishOrigBox").textContent = selectedText;
  const resBox = document.getElementById("aiPolishResultBox");
  resBox.value = "";
  const stEl = document.getElementById("aiPolishStatus");
  stEl.textContent = "正在流式生成...";
  document.getElementById("aiPolishReplaceBtn").style.display = mode === "conflict" ? "none" : "inline-flex";
  document.getElementById("aiInlinePolishModal").classList.add("open");

  try {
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
  if (how === "replace") {
    ta.value = ta.value.substring(0, ctx.selStart) + resultTxt + ta.value.substring(ctx.selEnd);
  } else {
    ta.value = ta.value.substring(0, ctx.selEnd) + "\n\n" + resultTxt + ta.value.substring(ctx.selEnd);
  }
  if (STATE.b3WysiwygActive) syncEditorToWysiwyg();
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
}

function rollQuickGmDice(expr) {
  evalAndRecordDiceExpr(expr);
}

function rollCustomGmDice() {
  const expr = (document.getElementById("gmCustomDiceExpr").value || "").trim() || "1d20";
  evalAndRecordDiceExpr(expr);
}

function evalAndRecordDiceExpr(rawExpr) {
  const clean = rawExpr.replace(/\s+/g, "").toLowerCase();
  const termRe = /([+-]?)(\d*)d(\d+)|([+-]?\d+)/g;
  let m;
  let total = 0;
  const parts = [];
  let matchedAny = false;
  while ((m = termRe.exec(clean)) !== null) {
    if (!m[0]) break;
    matchedAny = true;
    if (m[3] !== undefined) {
      const sign = m[1] === "-" ? -1 : 1;
      const cnt = Math.min(100, Math.max(1, parseInt(m[2] || "1", 10)));
      const faces = Math.min(10000, Math.max(2, parseInt(m[3], 10)));
      const rolls = [];
      for (let i = 0; i < cnt; i++) rolls.push(Math.floor(Math.random() * faces) + 1);
      const sub = rolls.reduce((a, b) => a + b, 0) * sign;
      total += sub;
      parts.push(`${sign < 0 ? "-" : (parts.length ? "+" : "")}[${rolls.join(",")}]`);
    } else if (m[4] !== undefined) {
      const v = parseInt(m[4], 10) || 0;
      total += v;
      parts.push(v >= 0 && parts.length ? `+${v}` : `${v}`);
    }
  }
  if (!matchedAny) {
    showToast("骰子表达式格式示例：1d100、3d6+4、2d20-2");
    return;
  }
  recordGmDiceRoll(rawExpr, parts.join(""), String(total));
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

function insertLatestDiceToEditor() {
  if (!STATE.latestDiceText) {
    showToast("请先投一次骰子");
    return;
  }
  switchBlock("block3");
  if (STATE.currentDocIsRichHtml) {
    navigator.clipboard.writeText(STATE.latestDiceText);
    showToast("当前为只读视图，暗骰结果已复制到剪贴板");
    return;
  }
  insertRawTextIntoB3Editor("\n" + STATE.latestDiceText + "\n");
  showToast("🎲 已将暗骰结果插入当前写作文档！");
}

async function forceExitStudioWindow() {
  if (STATE.editorDirty && !STATE.currentDocIsRichHtml) {
    await saveCurrentDoc({ silent: true });
  }
  await fetch("/api/app/window-action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "force_close" }),
  });
}

// Poll background auto-sync updates quietly every 20s so UI & mount options stay fresh
setInterval(async () => {
  try {
    const r = await fetch("/api/qq/auto-sync");
    const d = await r.json();
    if (d.ok && d.last_global_sync_ts && d.last_global_sync_ts > STATE.lastGlobalSyncTs) {
      STATE.lastGlobalSyncTs = d.last_global_sync_ts;
      await Promise.all([loadWorkspaceTree(), loadLogMountOptions(), loadQQGroups()]);
    }
  } catch (_e) {}
}, 20000);

// ==================== Bootstrap ====================
window.addEventListener("DOMContentLoaded", async () => {
  applyB3ViewVisibility();
  checkQQStatus();
  await Promise.all([
    loadStudioSettings(),
    loadAppIconMeta(),
    loadQQGroups(),
    restoreActiveSessionIfLoaded(),
    loadWorkspaceTree(),
    loadUploads(),
    loadLogMountOptions(),
    loadAgyConfig(),
  ]);
  renderCtxPills();

  // Check GitHub release update automatically on every startup (~1.2s non-blocking delay) and every 24 hours!
  setTimeout(() => { runAutoGithubUpdateCheck("startup"); }, 1200);
  setInterval(() => {
    if (Date.now() - _LAST_AUTO_UPDATE_CHECK_MS >= AUTO_UPDATE_INTERVAL_MS) {
      runAutoGithubUpdateCheck("24h_timer");
    }
  }, 15 * 60 * 1000);
});
