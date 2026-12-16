/* ===========================================================================
 * [独立按需房间 · ROOM BLOCK 2] 板块二：按群角色染色、小说清洗预览与六格式流式导出
 * 首屏启动时不加载（0 内存占用），仅在点击「染色」或「去染色导出」时按需点亮
 * =========================================================================== */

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
      if (document.getElementById("b2HideQqUin")) document.getElementById("b2HideQqUin").checked = p.hide_qq_uin !== false;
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
      <input type="color" value="${escHtml(hex)}" data-spk-name="${escHtml(spk)}" onchange="onSpeakerColorChange(this.dataset.spkName, this.value)" />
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
    hide_qq_uin: document.getElementById("b2HideQqUin") ? document.getElementById("b2HideQqUin").checked : true,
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
        hide_qq_uin: document.getElementById("b2HideQqUin") ? document.getElementById("b2HideQqUin").checked : true,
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
  await switchBlock("block3", { skipAutoOpen: true });
  STATE.currentModule = "logs";
  await loadWorkspaceTree({ skipAutoOpen: true });
  await openWorkspaceDoc(STATE.lastExportedRelPath);
}


STUDIO_BUS.markRoomReady('block2');
