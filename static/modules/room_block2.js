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
  syncB2ReplayStudioBtnVisibility();
  if (!STATE.activeSession) return;
  const cid = STATE.activeSession.chat_id || "default";
  try {
    const r = await fetch(`/api/profiles/${encodeURIComponent(cid)}`);
    const d = await r.json();
    const exEl = document.getElementById("b2ExemptInput");
    if (d.ok && d.profile) {
      const p = d.profile;
      STATE.speakerColors = p.speaker_colors || {};
      if (exEl) {
        exEl.value = Array.isArray(p.unfiltered_senders)
          ? p.unfiltered_senders.join(", ")
          : String(p.unfiltered_senders || "");
      }
      if (p.speaker_style) document.getElementById("b2SpeakerStyle").value = p.speaker_style;
      document.getElementById("b2InjectStatus").checked = p.inject_status_events !== false;
      document.getElementById("b2DarkTheme").checked = Boolean(p.dark_theme);
      if (document.getElementById("b2HideRawCmds")) document.getElementById("b2HideRawCmds").checked = Boolean(p.hide_raw_commands);
      if (document.getElementById("b2HideDiceBot")) document.getElementById("b2HideDiceBot").checked = Boolean(p.hide_dice_bot);
      if (document.getElementById("b2HideTimestamps")) document.getElementById("b2HideTimestamps").checked = Boolean(p.hide_timestamps);
      if (document.getElementById("b2HideQqUin")) document.getElementById("b2HideQqUin").checked = p.hide_qq_uin !== false;
      if (document.getElementById("b2DiceBadges")) document.getElementById("b2DiceBadges").checked = p.highlight_dice_badges !== false;
      if (document.getElementById("b2NormPunct")) document.getElementById("b2NormPunct").checked = Boolean(p.normalize_cn_punct);
      if (document.getElementById("b2IncludeWhispers")) document.getElementById("b2IncludeWhispers").checked = p.include_private_whispers !== false;
    } else {
      STATE.speakerColors = {};
      if (exEl) exEl.value = "";
    }
  } catch (_e) {}
  await refreshB2Preview();
}

function renderColorPickers() {
  const box = document.getElementById("b2ColorPickers");
  const entries = Object.entries(STATE.speakerColors);
  if (!entries.length) {
    box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:4px 0;">当前会话暂无说话人色盘</div>`;
    return;
  }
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
    hide_dice_bot: document.getElementById("b2HideDiceBot")?.checked || false,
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
        hide_dice_bot: document.getElementById("b2HideDiceBot")?.checked || false,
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
  try {
    const r = await fetch("/api/log/render-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(getB2RenderOptionsPayload()),
    });
    let d = null;
    try {
      d = await r.json();
    } catch (_e) {
      d = null;
    }
    if (!r.ok || !d || !d.ok) {
      const msg = (d && d.error) ? d.error : `染色预览渲染失败（HTTP ${r.status}）`;
      showToast(msg, 4200);
      return;
    }
    STATE.speakerColors = d.speaker_colors || STATE.speakerColors;
    STATE.lastRenderedHtml = d.html;
    renderColorPickers();
    document.getElementById("b2PreviewFrame").srcdoc = d.html;
    const refDr = document.getElementById("b3RefDrawer");
    if (refDr && refDr.classList.contains("open")) {
      document.getElementById("b3RefFrame").srcdoc = d.html;
    }
    const extraFiltered = (d.filtered_cmd_count ? ` · 隐藏指令 ${d.filtered_cmd_count} 条` : "") +
      (d.filtered_dice_count ? ` · 隐藏骰娘 ${d.filtered_dice_count} 条` : "") +
      (d.filtered_whisper_count ? ` · 隐藏私聊暗线 ${d.filtered_whisper_count} 条` : "");
    document.getElementById("b2StatsBadge").textContent =
      `全量 ${d.full_count} 条 · 当前排版 ${d.clean_count} 条（过滤纯括号闲聊 ${d.filtered_ooc_count} 条${extraFiltered}）`;
  } catch (err) {
    showToast("染色预览请求异常：" + (err.message || err), 4200);
  }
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
    btnLabel: "Word 文档 (.docx)",
    desc: "原生标准 Word/WPS 文档（图片内置无外链、秒开不白框；动图会定格首帧，看动图请选 .html）。",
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
        bBtn.style.display = /\.(html|doc|docx|pdf|xlsx)$/i.test(STATE.lastExportedRelPath) ? "inline-flex" : "none";
        bBtn.textContent = /\.xlsx$/i.test(STATE.lastExportedRelPath)
          ? "用表格软件打开"
          : (/\.pdf$/i.test(STATE.lastExportedRelPath)
            ? "打开 PDF"
            : (/\.docx$/i.test(STATE.lastExportedRelPath) ? "用 Word/WPS 打开" : "浏览器打开看动图"));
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
  if (/\.(html|pdf|xlsx|docx)$/i.test(STATE.lastExportedRelPath)) {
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

// ==================== External Log Import & Hot-Plug Send-to-Replay Bridge ====================
function syncB2ReplayStudioBtnVisibility() {
  const btn = document.getElementById("b2SendToReplayBtn");
  if (!btn) return;
  const exts = Array.isArray(STATE.installedExtensions) ? STATE.installedExtensions : [];
  const rs = exts.find(e => e && e.id === "replay_studio" && e.enabled && e.compatible !== false);
  btn.style.display = rs ? "inline-flex" : "none";
}

let _pickedExtLogText = "";
let _pickedExtLogFile = null;
let _pickedExtLogMeta = null;

function _fmtExtFileSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function clearB2ExternalLogFile() {
  _pickedExtLogText = "";
  _pickedExtLogFile = null;
  _pickedExtLogMeta = null;
  const inp = document.getElementById("b2ExtLogFileInput");
  if (inp) inp.value = "";
  const card = document.getElementById("b2ExtFileCard");
  if (card) card.style.display = "none";
  const dz = document.getElementById("b2ExtDropzone");
  if (dz) dz.style.display = "block";
}

function openB2ExternalLogModal() {
  const m = document.getElementById("b2ImportExtModal");
  if (m) m.classList.add("open");
}

function closeB2ExternalLogModal() {
  const m = document.getElementById("b2ImportExtModal");
  if (m) m.classList.remove("open");
  clearB2ExternalLogFile();
}

function onB2ExternalLogDrop(ev) {
  ev.preventDefault();
  ev.currentTarget?.classList?.remove("dragover");
  const files = ev.dataTransfer && ev.dataTransfer.files;
  if (files && files.length) onB2ExternalLogFilePicked(files);
}

async function onB2ExternalLogFilePicked(files) {
  const f = files && files[0];
  if (!f) return;
  const titleEl = document.getElementById("b2ExtLogTitle");
  if (titleEl && !titleEl.value.trim()) {
    titleEl.value = f.name.replace(/\.(json|md|txt|docx|doc|html|htm)$/i, "");
  }
  const showPickedCard = (desc) => {
    const nameEl = document.getElementById("b2ExtFileName");
    const sizeEl = document.getElementById("b2ExtFileSize");
    const card = document.getElementById("b2ExtFileCard");
    const dz = document.getElementById("b2ExtDropzone");
    if (nameEl) nameEl.textContent = f.name;
    if (sizeEl) sizeEl.textContent = `${_fmtExtFileSize(f.size)} · ${desc}`;
    if (card) card.style.display = "flex";
    if (dz) dz.style.display = "none";
  };

  let isZipMagic = false;
  try {
    const headBuf = new Uint8Array(await f.slice(0, 4).arrayBuffer());
    isZipMagic = headBuf.length >= 4 && headBuf[0] === 0x50 && headBuf[1] === 0x4b && headBuf[2] === 0x03 && headBuf[3] === 0x04;
  } catch (_e) {}

  if (/\.(docx|doc|html|htm)$/i.test(f.name) || isZipMagic) {
    _pickedExtLogFile = f;
    _pickedExtLogText = "";
    _pickedExtLogMeta = { name: f.name, size: f.size };
    showPickedCard("已就绪，点击下方按钮将由后端自动解析文档正文");
    return;
  }

  const reader = new FileReader();
  reader.onload = () => {
    const buf = reader.result;
    let text = "";
    try {
      text = new TextDecoder("utf-8", { fatal: true }).decode(buf);
    } catch (_e) {
      try {
        text = new TextDecoder("gb18030").decode(buf);
      } catch (_e2) {
        text = new TextDecoder("utf-8").decode(buf);
      }
    }
    // Keep large file text in memory ONLY — never dump hundreds of KB into <textarea>!
    _pickedExtLogFile = null;
    _pickedExtLogText = text;
    _pickedExtLogMeta = { name: f.name, size: f.size };
    showPickedCard("已安全载入内存，点击下方按钮即可高速解析");
  };
  reader.onerror = () => {
    showToast("读取本地 Log 文件失败，请重试");
  };
  reader.readAsArrayBuffer(f);
}

async function submitB2ExternalLogImport() {
  const pasteRaw = document.getElementById("b2ExtLogTextarea")?.value || "";
  const raw = _pickedExtLogText || pasteRaw;
  const title = document.getElementById("b2ExtLogTitle")?.value?.trim() || "";
  if (!_pickedExtLogFile && !raw.trim()) {
    showToast("请先拖入/选择 .json/.txt/.md/.docx 文件，或粘贴少量跑团文本");
    return;
  }
  const btn = document.getElementById("b2ExtImportSubmitBtn");
  const origLabel = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "解析导入中…";
  }
  try {
    let r;
    if (_pickedExtLogFile) {
      const form = new FormData();
      form.append("file", _pickedExtLogFile, _pickedExtLogFile.name);
      if (title) form.append("title", title);
      r = await fetch("/api/log/import-external", { method: "POST", body: form });
    } else {
      r = await fetch("/api/log/import-external", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raw_text: raw, title }),
      });
    }
    let d = null;
    try {
      d = await r.json();
    } catch (_e) {
      d = null;
    }
    if (!r.ok || !d || !d.ok) {
      showToast((d && d.error) || `外部 Log 解析失败（HTTP ${r.status}）`, 4000);
      return;
    }
    STATE.activeSession = d.session;
    clearB2ExternalLogFile();
    const ta = document.getElementById("b2ExtLogTextarea");
    if (ta) ta.value = "";
    const titleEl = document.getElementById("b2ExtLogTitle");
    if (titleEl) titleEl.value = "";
    closeB2ExternalLogModal();
    if (typeof window.markRoomCacheDirty === "function") window.markRoomCacheDirty("block2");
    await loadProfileAndPreview();
    syncB2ReplayStudioBtnVisibility();
    showToast(`已导入外部 Log「${d.session.chat_name}」（共 ${d.session.message_count} 条）`, 3200);
  } catch (err) {
    showToast("导入外部 Log 失败：" + (err.message || err));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origLabel || "开始导入并染色";
    }
  }
}

async function sendB2SessionToReplayStudio() {
  if (!STATE.activeSession) {
    showToast("请先提取群聊或导入外部 Log");
    return;
  }
  try {
    const payload = {
      title: STATE.activeSession.chat_name || "染色直通剧场",
      filter_mode: STATE.b2FilterMode || "ic_only",
      speaker_colors: STATE.speakerColors || {},
      hide_dice_bot: document.getElementById("b2HideDiceBot")?.checked || false,
    };
    const r = await fetch("/api/replay-studio/import-from-session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast(d.error || "送入 Replay 剧场失败");
      return;
    }
    showToast(`已送入 Replay 剧场（${d.project?.lines?.length || 0} 句台词），正在打开...`, 2800);
    if (typeof openExtensionRoom === "function") {
      await openExtensionRoom("replay_studio");
    }
  } catch (err) {
    showToast("送入剧场失败：" + (err.message || err));
  }
}

syncB2ReplayStudioBtnVisibility();
STUDIO_BUS.markRoomReady('block2');
