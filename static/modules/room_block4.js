/* ===========================================================================
 * [独立按需房间 · ROOM BLOCK 4] 板块四：挂载选择栏、多层云文档直读刷新与 12 平台 AI 流式对话
 * 若右侧 AI 讨论栏处于收起状态则启动时不加载，展开时按需点亮
 * =========================================================================== */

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
  for (const ref of Array.from(STATE.extraLogRefs)) {
    if (!validRefs.has(ref) || ref === STATE.primaryLogRef) {
      STATE.extraLogRefs.delete(ref);
    }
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
  const ekBadge = document.getElementById("b4ExtKnowledgeBadge");
  if (ekBadge) {
    const ekList = (STATE.logMountOptions && Array.isArray(STATE.logMountOptions.active_extension_knowledge))
      ? STATE.logMountOptions.active_extension_knowledge
      : [];
    if (ekList.length > 0) {
      ekBadge.style.display = "inline-flex";
      ekBadge.textContent = `插件知识 ×${ekList.length}`;
      ekBadge.title = "已自动注入以下启用插件的内置 AI 知识：\n" + ekList.map(x => `- ${x.ext_name}（${x.chars} 字）`).join("\n");
    } else {
      ekBadge.style.display = "none";
      ekBadge.textContent = "";
      ekBadge.title = "";
    }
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
  st.style.background = "";
  st.style.color = "";
  st.className = "cloud-import-status is-loading";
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
      st.style.background = "";
      st.style.color = "";
      st.className = "cloud-import-status is-error";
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
  await switchBlock("block3", { skipAutoOpen: true });
  if (d.source === "workspace" && d.rel_path) {
    await openWorkspaceDoc(d.rel_path, { pdfPage: pageNum });
    showToast(`📘 已翻开《${d.name}》第 ${pageNum} 页`);
    return;
  }
  // Uploaded raw PDF (`uploads_raw/`) -> open straight inside `#b3RichDocFrame`!
  STATE._openDocSeq = (STATE._openDocSeq || 0) + 1;
  STATE.b3ChronicleOpen = false;
  STATE.currentDocIsRichHtml = true;
  STATE.currentDocReadOnly = true;
  STATE.editorDirty = false;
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
  const histBtn = document.getElementById("b3HistoryBtn");
  if (histBtn) histBtn.style.display = "none";
  const pdfBtn = document.getElementById("b3ExportPdfBtn");
  if (pdfBtn) pdfBtn.style.display = "none";
  document.getElementById("b3RichDocBanner").style.display = "flex";
  const richFrame = document.getElementById("b3RichDocFrame");
  richFrame.removeAttribute("sandbox");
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

let _lastLocalAiSniffTs = 0;
let _lastLocalAiSniffData = null;
const _LOCAL_AI_SNIFF_TTL_MS = 30000;
let _agySettingsModalDirty = false;

function _renderLocalAiDetectBanner(d) {
  const banner = document.getElementById("aiLocalDetectBanner");
  const found = [];
  if (d.antigravity_desktop && d.antigravity_desktop.available) found.push("反重力客户端(免Key)");
  if (d.deepseek_harness && d.deepseek_harness.user_logged_in) found.push("DeepSeek Harness(~/.dsh已登录)");
  if (d.ollama_local && d.ollama_local.available) found.push(`本地 Ollama(${(d.ollama_local.models || []).slice(0, 2).join(",") || "在线"})`);
  if (d.lmstudio_local && d.lmstudio_local.available) found.push("本地 LM Studio");
  if (banner) {
    if (found.length) {
      banner.style.display = "block";
      banner.style.background = "";
      banner.style.color = "";
      banner.textContent = `✨ 已自动嗅探到本机可用免 Key 环境：${found.join(" · ")}`;
    } else {
      banner.style.display = "block";
      banner.style.background = "var(--qq-blue-soft)";
      banner.style.color = "var(--qq-blue)";
      banner.textContent = "💡 本机未开启反重力或 Ollama：直接点选下方「智谱清言 GLM（永久免费）」或「硅基流动 / DeepSeek」粘贴 Key 即可秒连！";
    }
  }
  return found;
}

async function sniffLocalAiEnvironments(toastIt, force) {
  const isForce = Boolean(force || toastIt);
  if (!isForce && _lastLocalAiSniffData && (Date.now() - _lastLocalAiSniffTs) < _LOCAL_AI_SNIFF_TTL_MS) {
    _renderLocalAiDetectBanner(_lastLocalAiSniffData);
    return;
  }
  try {
    const r = await fetch(isForce ? "/api/agy/detect-local?force=1" : "/api/agy/detect-local");
    const d = await r.json();
    if (!d.ok) return;
    _lastLocalAiSniffTs = Date.now();
    _lastLocalAiSniffData = d;
    const found = _renderLocalAiDetectBanner(d);
    if (toastIt) showToast(found.length ? `扫描到本机服务：${found.join("、")}` : "未检测到本机离线模型，推荐使用智谱免费 GLM 或 DeepSeek API");
  } catch (_e) {}
}

function _applyAgyConfigToSettingsForm(d) {
  if (!d) return;
  const provEl = document.getElementById("cfgProvider");
  const modelEl = document.getElementById("cfgModel");
  const baseUrlEl = document.getElementById("cfgBaseUrl");
  if (provEl) provEl.value = d.provider || "antigravity_desktop";
  if (modelEl) modelEl.value = d.model || "flash";
  if (baseUrlEl) baseUrlEl.value = d.base_url || "";
  if (document.getElementById("cfgDshProvider")) {
    document.getElementById("cfgDshProvider").value = d.dsh_provider || "deepseek-official";
    document.getElementById("cfgDshEffort").value = d.dsh_reasoning_effort || "medium";
    document.getElementById("dshExtraFields").style.display = d.provider === "deepseek_harness" ? "block" : "none";
    document.getElementById("dshRuntimeStatusLine").textContent = d.dsh_installed
      ? `✓ 已内置官方 DeepSeek Harness Windows 原生运行时 (dsh v${d.dsh_version || "0.2.3"})${d.dsh_user_login ? " · 已检测到 ~/.dsh 登录态" : ""}`
      : "⚠ 未检测到 deepseek-harness-sdk 运行时（可改选「DeepSeek 官方 API」纯 HTTP 直连，无需运行时！）";
  }
  const maskEl = document.getElementById("cfgKeyMaskHint");
  if (maskEl) maskEl.textContent = d.masked_key ? `已保存密钥 (${d.masked_key})` : "";
  renderAiPresetCards(d.provider);
  syncApplyKeyLinkUI(d.provider);
}

async function loadAgyConfig(opts) {
  const preserveIfModalDirty = Boolean(opts && opts.preserveIfModalDirty);
  const r = await fetch("/api/agy/config");
  const d = await r.json();
  if (!d.ok) return;
  STATE.agyConfig = d;
  updateAgyBadge(d);
  const modalOpen = Boolean(document.getElementById("agySettingsModal")?.classList.contains("open"));
  if (preserveIfModalDirty && modalOpen && _agySettingsModalDirty) {
    const statusEl = document.getElementById("dshRuntimeStatusLine");
    if (statusEl) {
      statusEl.textContent = d.dsh_installed
        ? `✓ 已内置官方 DeepSeek Harness Windows 原生运行时 (dsh v${d.dsh_version || "0.2.3"})${d.dsh_user_login ? " · 已检测到 ~/.dsh 登录态" : ""}`
        : "⚠ 未检测到 deepseek-harness-sdk 运行时（可改选「DeepSeek 官方 API」纯 HTTP 直连，无需运行时！）";
    }
    return;
  }
  _applyAgyConfigToSettingsForm(d);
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
      badge.textContent = `● 直连 (${d.model || "flash"})`;
      badge.title = d.badge_hint || `已免 Key 直连本机反重力客户端（当前模型：${d.model || "flash"}），点此切换引擎或模型`;
      badge.style.color = "var(--green)";
      badge.style.background = "var(--green-soft)";
    } else {
      badge.textContent = "● 选免费AI";
      badge.title = d.badge_hint || "未检测到本机反重力客户端，点此一键切换智谱 GLM（免费）/ DeepSeek / 硅基流动等引擎";
      badge.style.color = "var(--amber)";
      badge.style.background = "var(--amber-soft)";
    }
  } else if (d.has_api_key || d.provider === "ollama_local" || d.provider === "lmstudio_local") {
    badge.textContent = `● ${d.model || "已就绪"}`;
    badge.title = d.badge_hint || `当前 AI 引擎已就绪（模型：${d.model || "默认"}），点此修改配置`;
    badge.style.color = "var(--green)";
    badge.style.background = "var(--green-soft)";
  } else {
    badge.textContent = "● 点此填Key";
    badge.title = d.badge_hint || "尚未配置当前 AI 引擎的 API Key，点此填写激活";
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
  _agySettingsModalDirty = false;
  ["cfgModel", "cfgBaseUrl", "cfgApiKey"].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.dataset.dirtyBound !== "1") {
      el.dataset.dirtyBound = "1";
      el.addEventListener("input", () => {
        if (document.getElementById("agySettingsModal")?.classList.contains("open")) {
          _agySettingsModalDirty = true;
        }
      });
    }
  });
  ["cfgDshProvider", "cfgDshEffort"].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.dataset.dirtyBound !== "1") {
      el.dataset.dirtyBound = "1";
      el.addEventListener("change", () => {
        if (document.getElementById("agySettingsModal")?.classList.contains("open")) {
          _agySettingsModalDirty = true;
        }
      });
    }
  });
  document.getElementById("cfgApiKey").value = "";
  const resBox = document.getElementById("agyConnTestResult");
  if (resBox) resBox.style.display = "none";
  if (STATE.agyConfig) {
    _applyAgyConfigToSettingsForm(STATE.agyConfig);
  }
  if (_lastLocalAiSniffData) {
    _renderLocalAiDetectBanner(_lastLocalAiSniffData);
  }
  document.getElementById("agySettingsModal").classList.add("open");
  loadAgyConfig({ preserveIfModalDirty: true });
  sniffLocalAiEnvironments(false, false);
}

function closeAgySettingsModal() {
  document.getElementById("agySettingsModal").classList.remove("open");
}

function onProviderChange(fromCard) {
  if (document.getElementById("agySettingsModal")?.classList.contains("open")) {
    _agySettingsModalDirty = true;
  }
  const p = document.getElementById("cfgProvider").value;
  const m = document.getElementById("cfgModel");
  const bu = document.getElementById("cfgBaseUrl");
  const dshBox = document.getElementById("dshExtraFields");
  if (dshBox) dshBox.style.display = p === "deepseek_harness" ? "block" : "none";

  const presets = (STATE.agyConfig && STATE.agyConfig.provider_presets) || {};
  const savedEps = (STATE.agyConfig && STATE.agyConfig.endpoints_by_provider) || {};
  const maskedMap = (STATE.agyConfig && STATE.agyConfig.masked_keys_by_provider) || {};
  const meta = presets[p];
  const ep = savedEps[p] || {};
  if (meta || ep) {
    m.value = ep.model || (meta && meta.default_model) || "";
    if (bu) bu.value = (ep.base_url !== undefined && ep.base_url !== "") ? ep.base_url : ((meta && meta.base_url) || "");
  }
  const maskEl = document.getElementById("cfgKeyMaskHint");
  if (maskEl) {
    if (maskedMap[p]) {
      maskEl.textContent = `已保存密钥 (${maskedMap[p]})`;
    } else if (meta && !meta.needs_key) {
      maskEl.textContent = "免 API Key";
    } else {
      maskEl.textContent = "未保存密钥";
    }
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
  if (!STATE.currentDocIsRichHtml && STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") {
    syncWysiwygToEditor();
  }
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
  if (d.saved_rel_path && typeof loadWorkspaceTree === "function") {
    loadWorkspaceTree();
  }
  let copiedOk = false;
  try {
    await navigator.clipboard.writeText(d.compiled_prompt || "");
    copiedOk = true;
  } catch (_e) {
    copiedOk = false;
  }
  const fileNote = d.saved_rel_path ? `（因超过 4.5 万字，已同步落盘至 ${d.saved_rel_path}，可直接作为附件拖进网页版 AI）` : "";
  if (copiedOk) {
    showToast(`📋 已打包 ${d.block_count} 份资料（共 ${d.char_count.toLocaleString()} 字）至剪贴板！可直接 Ctrl+V 粘贴到网页版 DeepSeek / 豆包 / Kimi${fileNote}`, 4800);
  } else {
    showToast(`📋 已打包 ${d.block_count} 份资料（共 ${d.char_count.toLocaleString()} 字），当前窗口失焦未能自动写入剪贴板${fileNote || "，请切回窗口后重试复制"}`, 5200);
  }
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

STATE.b4EcoMode = (() => {
  try { return localStorage.getItem("trpg_b4_eco_mode") !== "0"; } catch (_e) { return true; }
})();

function syncB4EcoModeUI() {
  const btn = document.getElementById("b4EcoModeBtn");
  if (!btn) return;
  const isEco = STATE.b4EcoMode !== false;
  btn.classList.toggle("eco-on", isEco);
  btn.classList.toggle("eco-off", !isEco);
  btn.textContent = isEco ? "🍃 省流直答" : "🔍 深度翻文件";
  btn.title = isEco
    ? "省流直答模式（默认开启）：10万字以内直接贴正文一轮答完，严禁 AI 乱翻硬盘滚雪球烧额度；点击可切换为允许深度查文件模式"
    : "深度翻文件模式：允许 AI 调用本地工具翻硬盘/跑脚本做全库深查（消耗额度较高）；点击切回省流直答模式";
}

function toggleB4EcoMode() {
  STATE.b4EcoMode = !(STATE.b4EcoMode !== false);
  try { localStorage.setItem("trpg_b4_eco_mode", STATE.b4EcoMode ? "1" : "0"); } catch (_e) {}
  syncB4EcoModeUI();
  showToast(
    STATE.b4EcoMode
      ? "🍃 已切回「省流直答模式」：10万字内直接一轮作答，省 90%+ 额度！"
      : "🔍 已开启「深度翻文件模式」：允许 AI 调工具跨目录深查（额度消耗会更高）",
    3200
  );
}

function _setB4SendBtnStopping(isStopping) {
  const btn = document.getElementById("b4SendBtn");
  if (!btn) return;
  btn.disabled = false;
  btn.classList.toggle("stopping", Boolean(isStopping));
  btn.textContent = isStopping ? "⏹ 停止" : "发送";
  btn.title = isStopping ? "点击立即急刹停止 AI 思考并终止后台引擎消耗" : "发送消息 (Enter)";
}

function onB4SendOrStopClick() {
  if (STATE.agyStreaming) {
    stopAgyGeneration();
  } else {
    sendAgyMessage();
  }
}

async function stopAgyGeneration() {
  if (!STATE.agyStreaming && !STATE._agyCurrentJobId) return;
  STATE._agyManualStopped = true;
  const jid = STATE._agyCurrentJobId || "";
  if (STATE._agyAbortController) {
    try { STATE._agyAbortController.abort(); } catch (_e) {}
  }
  try {
    await fetch("/api/agy/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jid }),
    });
  } catch (_e) {}
  showToast("⏹ 已刹车停止 AI 思考，后台引擎已同步终止！");
}

async function resetAgyChat() {
  if (STATE.agyStreaming) {
    await stopAgyGeneration();
  }
  await fetch("/api/agy/reset", { method: "POST" });
  document.getElementById("b4ChatList").innerHTML = `
    <div class="bubble-ai"><div class="md-prose"><p style="margin:0;">已开启新对话，上方已勾选的挂载资料仍保持自动同步。</p></div></div>
  `;
}

syncB4EcoModeUI();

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
  if (!STATE.currentDocIsRichHtml && STATE.b3WysiwygActive && STATE.b3ViewMode !== "preview") {
    syncWysiwygToEditor();
  }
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
  STATE._agyManualStopped = false;
  STATE._agyCurrentJobId = "";
  const abortCtrl = new AbortController();
  STATE._agyAbortController = abortCtrl;
  _setB4SendBtnStopping(true);

  let fullTokens = "";
  let fullThoughts = "";
  let gotError = false;
  let gotDone = false;
  let gotStopped = false;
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
      if (STATE._agyManualStopped) {
        gotStopped = true;
        gotDone = true;
        break;
      }
      await new Promise(res => setTimeout(res, 600));
      if (STATE._agyManualStopped) {
        gotStopped = true;
        gotDone = true;
        break;
      }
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
        if (jd.stopped) {
          gotStopped = true;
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

  function renderStoppedEnding() {
    const bodyEl = botDiv.querySelector(".reply-body");
    if (fullTokens.trim()) {
      bodyEl.innerHTML =
        renderMarkdown(fullTokens) +
        `<div style="margin-top:8px;padding:6px 10px;border-radius:7px;background:var(--bg-subtle);font-size:12px;color:var(--amber);">⏹ 已手动停止生成（已保留上方输出，后台引擎已同步刹车）</div>`;
      attachReplyFooter();
    } else {
      bodyEl.innerHTML =
        `<span style="color:var(--amber);">⏹ 已手动停止 AI 思考（后台引擎已同步刹车，不再继续消耗额度）。</span>`;
    }
  }

  try {
    const resp = await fetch("/api/agy/chat-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abortCtrl.signal,
      body: JSON.stringify({
        message: msg,
        eco_mode: STATE.b4EcoMode !== false,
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
    if (currentJobId) STATE._agyCurrentJobId = currentJobId;
    if (!resp.ok || !resp.body) {
      let errMsg = `请求被拒绝 (HTTP ${resp.status})`;
      try {
        const errJson = await resp.json();
        if (errJson && errJson.error) errMsg = errJson.error;
      } catch (_je) {}
      gotError = true;
      gotDone = true;
      botDiv.querySelector(".reply-body").innerHTML =
        `<div style="color:var(--red);margin-bottom:8px;">${escHtml(errMsg)}</div>` +
        `<button class="btn-action" onclick="openAgySettingsModal()">打开连接设置</button>`;
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    function handleSseBlock(block) {
      const dataLine = block.split(/\r?\n/).find(l => l.startsWith("data:"));
      if (!dataLine) return;
      let ev;
      try { ev = JSON.parse(dataLine.slice(5).trim()); } catch (_e) { return; }

      if (ev.type === "job") {
        if (ev.job_id) {
          currentJobId = ev.job_id;
          STATE._agyCurrentJobId = currentJobId;
        }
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
      } else if (ev.type === "stopped") {
        gotStopped = true;
        gotDone = true;
      } else if (ev.type === "done") {
        gotDone = true;
        if (ev.stopped) gotStopped = true;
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
      if (STATE._agyManualStopped) {
        gotStopped = true;
        gotDone = true;
      }
    }

    if (!gotDone && !STATE._agyManualStopped && currentJobId) {
      await pollJobUntilDone(currentJobId);
    }

    if (gotStopped || STATE._agyManualStopped) {
      renderStoppedEnding();
    } else if (fullTokens.trim()) {
      attachReplyFooter();
    } else if (!gotError) {
      botDiv.querySelector(".reply-body").innerHTML =
        `<span style="color:var(--amber);">本次响应未返回文本，请点击发送重试。</span>`;
    }
  } catch (e) {
    if (STATE._agyManualStopped) {
      renderStoppedEnding();
      return;
    }
    if (currentJobId && !gotDone) {
      await pollJobUntilDone(currentJobId);
    }
    if (gotStopped || STATE._agyManualStopped) {
      renderStoppedEnding();
    } else if (fullTokens.trim()) {
      attachReplyFooter();
    } else if (!gotError) {
      gotError = true;
      botDiv.querySelector(".reply-body").innerHTML = `<span style="color:var(--red);">连接中断：${escHtml(e.message)}</span>`;
    }
  } finally {
    STATE.agyStreaming = false;
    STATE._agyAbortController = null;
    STATE._agyCurrentJobId = "";
    _setB4SendBtnStopping(false);
  }
}

async function insertReplyAtCursor(btn) {
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  await switchBlock("block3");
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    await saveReplyAsNewDoc(btn);
    return;
  }
  if (STATE.b3ViewMode === "preview") setB3ViewMode("edit");
  insertRawTextIntoB3Editor(md);
  showToast("⤓ 已精准插入当前光标处！");
}

async function appendReplyToEditor(btn) {
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  await switchBlock("block3");
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    await saveReplyAsNewDoc(btn);
    return;
  }
  if (STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive && typeof flushWysiwygIfActive === "function") {
    flushWysiwygIfActive();
  }
  const ta = document.getElementById("b3Editor");
  ta.value = (ta.value ? ta.value.trimEnd() + "\n\n" : "") + md + "\n";
  if (STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive) syncEditorToWysiwyg();
  onEditorInput();
  showToast("已追加至写作区，记得按 Ctrl + S 保存");
}

async function saveReplyAsNewDoc(btn) {
  if (btn && btn.dataset.saving === "1") return;
  const md = unwrapOuterMarkdownFence(btn.parentElement._rawMd || "");
  const targetDir = getEffectiveTargetFolder() || "drafts";
  const title = prompt(`保存至「${targetDir}」的文档标题：`, `跑团纪要_${new Date().toISOString().slice(5, 16).replace(/[:T]/g, "-")}.md`);
  if (!title) return;
  if (btn) {
    btn.disabled = true;
    btn.dataset.saving = "1";
  }
  try {
    const cleanTitle = title.replace(/[\\/:*?"<>|\x00-\x1f]+/g, "_").replace(/^[.\s]+|[.\s]+$/g, "") || "AI回复纪要";
    const rel = `${targetDir}/${/\.md$/i.test(cleanTitle) ? cleanTitle : cleanTitle + ".md"}`;
    await switchBlock("block3", { skipAutoOpen: true });
    if (STATE.editorDirty && STATE.currentDocPath && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly) {
      await saveCurrentDoc({ silent: true });
    }
    STATE._openDocSeq = (STATE._openDocSeq || 0) + 1;
    resetB3EditorAfterDelete();
    STATE.currentDocPath = rel;
    document.getElementById("b3DocPathInput").value = rel;
    document.getElementById("b3Editor").value = md;
    applyB3ViewVisibility();
    onEditorInput();
    await saveCurrentDoc();
  } finally {
    if (btn) {
      btn.disabled = false;
      delete btn.dataset.saving;
    }
  }
}

function copyReplyText(btn) {
  navigator.clipboard.writeText(btn.parentElement._rawMd || "").then(() => showToast("已复制到剪贴板"));
}


STUDIO_BUS.markRoomReady('block4');
