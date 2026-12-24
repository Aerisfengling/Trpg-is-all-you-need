/* ===========================================================================
 * [独立按需房间 · ROOM BLOCK 3] 板块三：多级世界书目录树、多选批量删除、所见即所得写作、命刻、时光机与全局搜索
 * 首屏启动时不加载重型编辑器与历史引擎，点进「写作」或按 Ctrl+K 时毫秒级按需点亮
 * =========================================================================== */

// ==================== [SECTION 3 · 板块三] Clean Notion/Typora Writing & Categorized Worldbook Studio (对应 backend/block3_writing_routes.py) ====================
async function loadWorkspaceTree(opts) {
  const r = await fetch("/api/workspace/tree");
  const d = await r.json();
  if (!d.ok) return;
  STATE.workspaceModules = d.modules || [];
  // Reconcile `STATE.checkedWorkspacePaths` against live workspace files so deleted/moved docs never leave stale AI mounts
  const liveFileSet = new Set();
  STATE.workspaceModules.forEach(m => (m.files || []).forEach(f => liveFileSet.add(f.rel_path)));
  let prunedAny = false;
  for (const p of Array.from(STATE.checkedWorkspacePaths)) {
    if (!liveFileSet.has(p)) {
      STATE.checkedWorkspacePaths.delete(p);
      prunedAny = true;
    }
  }
  renderB3Sidebar();
  STUDIO_BUS.emit('workspace:tree-updated', STATE.workspaceModules);
  if (STUDIO_BUS.isRoomLoaded('block4') && typeof renderB4LoreQuickList === 'function') renderB4LoreQuickList();
  if (prunedAny && typeof updateComposerMountHint === 'function') updateComposerMountHint();
  if (!(opts && opts.skipAutoOpen) && !STATE.currentDocPath) {
    const mod = STATE.workspaceModules.find(m => m.id === STATE.currentModule) || STATE.workspaceModules[0];
    if (mod && mod.files && mod.files.length) {
      await openWorkspaceDoc(mod.files[0].rel_path);
    }
  }
}

function resetB3TargetSubdir() {
  STATE.b3SelectedFolderRel = "";
  renderB3Sidebar();
}

function pruneB3MultiSelection() {
  const allFileSet = new Set();
  const allFolderSet = new Set();
  (STATE.workspaceModules || []).forEach(m => {
    (m.files || []).forEach(f => allFileSet.add(f.rel_path));
    (m.folders || []).forEach(fd => allFolderSet.add(fd.rel_path));
  });
  for (const fp of Array.from(STATE.b3MultiSelectedFiles)) {
    if (!allFileSet.has(fp)) STATE.b3MultiSelectedFiles.delete(fp);
  }
  for (const dp of Array.from(STATE.b3MultiSelectedFolders)) {
    if (!allFolderSet.has(dp) || _PROTECTED_B3_FOLDERS.has(dp)) {
      STATE.b3MultiSelectedFolders.delete(dp);
    }
  }
}

function updateB3BatchBarUI() {
  const msBtn = document.getElementById("b3MultiSelectBtn");
  const bar = document.getElementById("b3BatchBar");
  if (msBtn) {
    msBtn.classList.toggle("ms-active", Boolean(STATE.b3MultiMode));
    msBtn.textContent = STATE.b3MultiMode ? "退出多选" : "多选";
  }
  if (!bar) return;
  if (!STATE.b3MultiMode) {
    bar.style.display = "none";
    return;
  }
  bar.style.display = "flex";
  const fCnt = STATE.b3MultiSelectedFiles.size;
  const dCnt = STATE.b3MultiSelectedFolders.size;
  const total = fCnt + dCnt;
  const countEl = document.getElementById("b3BatchCountLabel");
  if (countEl) {
    if (fCnt > 0 && dCnt > 0) countEl.textContent = `已选 ${fCnt} 文档 + ${dCnt} 文件夹`;
    else if (dCnt > 0) countEl.textContent = `已选 ${dCnt} 个文件夹`;
    else countEl.textContent = `已选 ${fCnt} 篇文档`;
  }
  const vis = STATE.b3VisibleOrderedFiles || [];
  const allVisChecked = vis.length > 0 && vis.every(p => STATE.b3MultiSelectedFiles.has(p));
  const selAllBtn = document.getElementById("b3BatchSelectAllBtn");
  if (selAllBtn) selAllBtn.textContent = allVisChecked ? "取消全选" : "全选";

  const delBtn = document.getElementById("b3BatchDeleteBtn");
  if (delBtn) {
    delBtn.disabled = total === 0;
    delBtn.textContent = total > 0 ? `🗑️ 批量删除 (${total})` : "🗑️ 批量删除";
  }
  const mountBtn = document.getElementById("b3BatchMountAiBtn");
  if (mountBtn) {
    mountBtn.disabled = total === 0;
    mountBtn.textContent = total > 0 ? `🤖 挂载AI (${total})` : "🤖 挂载至 AI";
  }
}

function toggleB3MultiSelectMode(initialFileRel = "", initialFolderRel = "") {
  if (STATE.b3MultiMode && !initialFileRel && !initialFolderRel) {
    exitB3MultiSelectMode();
    return;
  }
  STATE.b3MultiMode = true;
  if (initialFileRel) {
    STATE.b3MultiSelectedFiles.add(initialFileRel);
    STATE.b3LastClickedFileRel = initialFileRel;
  }
  if (initialFolderRel && !_PROTECTED_B3_FOLDERS.has(initialFolderRel)) {
    STATE.b3MultiSelectedFolders.add(initialFolderRel);
  }
  renderB3Sidebar();
}

function exitB3MultiSelectMode() {
  STATE.b3MultiMode = false;
  STATE.b3MultiSelectedFiles.clear();
  STATE.b3MultiSelectedFolders.clear();
  renderB3Sidebar();
}

function toggleB3SelectAllVisible() {
  STATE.b3MultiMode = true;
  const vis = STATE.b3VisibleOrderedFiles || [];
  if (!vis.length) {
    showToast("当前列表暂无可选文档");
    return;
  }
  const allChecked = vis.every(p => STATE.b3MultiSelectedFiles.has(p));
  if (allChecked) {
    vis.forEach(p => STATE.b3MultiSelectedFiles.delete(p));
  } else {
    vis.forEach(p => STATE.b3MultiSelectedFiles.add(p));
  }
  renderB3Sidebar();
}

function selectAllFilesInB3Folder(folderRel) {
  const curMod = STATE.workspaceModules.find(m => m.id === STATE.currentModule);
  const files = curMod ? (curMod.files || []) : [];
  const prefix = folderRel + "/";
  const matched = files.filter(f => f.rel_path.startsWith(prefix)).map(f => f.rel_path);
  STATE.collapsedFolders.delete(folderRel);
  STATE.b3MultiMode = true;
  if (!matched.length) {
    if (!_PROTECTED_B3_FOLDERS.has(folderRel)) {
      STATE.b3MultiSelectedFolders.add(folderRel);
      renderB3Sidebar();
      showToast("该文件夹为空，已为您勾选该文件夹以便批量删除");
    } else {
      renderB3Sidebar();
      showToast("该内置文件夹内暂无文档");
    }
    return;
  }
  matched.forEach(p => STATE.b3MultiSelectedFiles.add(p));
  STATE.b3LastClickedFileRel = matched[matched.length - 1];
  renderB3Sidebar();
  showToast(`已勾选「${folderRel.split("/").pop()}」内共 ${matched.length} 篇文档`);
}

function onB3FileRowClick(ev, fileRel) {
  if (!fileRel) return;
  const wantMulti = STATE.b3MultiMode || (ev && (ev.ctrlKey || ev.metaKey || ev.shiftKey));
  if (!wantMulti) {
    STATE.b3LastClickedFileRel = fileRel;
    openWorkspaceDoc(fileRel);
    return;
  }
  if (ev) {
    ev.preventDefault();
    ev.stopPropagation();
  }
  const wasMulti = STATE.b3MultiMode;
  STATE.b3MultiMode = true;

  if (ev && ev.shiftKey) {
    const vis = STATE.b3VisibleOrderedFiles || [];
    const anchor = STATE.b3LastClickedFileRel || STATE.currentDocPath || fileRel;
    const idxA = vis.indexOf(anchor);
    const idxB = vis.indexOf(fileRel);
    if (idxA !== -1 && idxB !== -1) {
      const lo = Math.min(idxA, idxB);
      const hi = Math.max(idxA, idxB);
      for (let i = lo; i <= hi; i++) {
        STATE.b3MultiSelectedFiles.add(vis[i]);
      }
    } else {
      STATE.b3MultiSelectedFiles.add(fileRel);
    }
  } else {
    if (!wasMulti && STATE.currentDocPath && STATE.currentDocPath !== fileRel && STATE.currentDocPath.startsWith(STATE.currentModule + "/") && STATE.b3MultiSelectedFiles.size === 0) {
      STATE.b3MultiSelectedFiles.add(STATE.currentDocPath);
    }
    if (STATE.b3MultiSelectedFiles.has(fileRel)) {
      STATE.b3MultiSelectedFiles.delete(fileRel);
    } else {
      STATE.b3MultiSelectedFiles.add(fileRel);
    }
  }
  STATE.b3LastClickedFileRel = fileRel;
  renderB3Sidebar();
}

function onB3FolderCheckClick(ev, folderRel) {
  if (ev) {
    ev.preventDefault();
    ev.stopPropagation();
  }
  if (!folderRel) return;
  if (_PROTECTED_B3_FOLDERS.has(folderRel)) {
    showToast("「规则书资料」内置体系文件夹受系统保护，可展开多选其内部文档");
    return;
  }
  STATE.b3MultiMode = true;
  if (STATE.b3MultiSelectedFolders.has(folderRel)) {
    STATE.b3MultiSelectedFolders.delete(folderRel);
  } else {
    STATE.b3MultiSelectedFolders.add(folderRel);
  }
  renderB3Sidebar();
}

function resetB3EditorAfterDelete() {
  STATE.currentDocPath = "";
  STATE.currentDocIsRichHtml = false;
  STATE.currentDocReadOnly = false;
  STATE.editorDirty = false;
  document.getElementById("b3DocPathInput").value = "";
  const ed = document.getElementById("b3Editor");
  if (ed) {
    ed.readOnly = false;
    ed.value = "";
  }
  const wys = document.getElementById("b3WysiwygEditor");
  if (wys) {
    wys.innerHTML = "";
    wys.contentEditable = "true";
  }
  const rf = document.getElementById("b3RichDocFrame");
  if (rf) {
    rf.style.display = "none";
    rf.removeAttribute("src");
    rf.setAttribute("sandbox", "allow-scripts allow-popups");
  }
  const rb = document.getElementById("b3RichDocBanner");
  if (rb) rb.style.display = "none";
  document.getElementById("b3FormatBar").style.display = "flex";
  document.getElementById("b3ModeSegmented").style.visibility = "visible";
  document.getElementById("b3SaveBtn").style.display = "inline-flex";
  const wToggle = document.getElementById("b3WysiwygToggleBtn");
  if (wToggle) wToggle.style.display = "inline-flex";
  const histBtn = document.getElementById("b3HistoryBtn");
  if (histBtn) histBtn.style.display = "inline-flex";
  const pdfBtn = document.getElementById("b3ExportPdfBtn");
  if (pdfBtn) pdfBtn.style.display = "inline-flex";
  document.getElementById("b3PreviewInner").innerHTML = "";
  document.getElementById("b3SaveHint").textContent = "";
  const backBox = document.getElementById("b3BacklinksBox");
  if (backBox) {
    backBox.style.display = "none";
    backBox.innerHTML = "";
  }
  updateB3WordCountBadge("");
  applyB3ViewVisibility();
}

function batchMountB3SelectedToAi() {
  pruneB3MultiSelection();
  const toMount = new Set(STATE.b3MultiSelectedFiles);
  const selectedFolders = Array.from(STATE.b3MultiSelectedFolders);
  if (selectedFolders.length) {
    (STATE.workspaceModules || []).forEach(mod => {
      (mod.files || []).forEach(f => {
        if (selectedFolders.some(fd => f.rel_path.startsWith(fd + "/"))) {
          toMount.add(f.rel_path);
        }
      });
    });
  }
  const files = Array.from(toMount);
  if (!files.length) {
    showToast(selectedFolders.length ? "所勾选的文件夹内暂无可挂载的文档" : "请先勾选需要挂载至 AI 的文档或文件夹");
    return;
  }
  files.forEach(p => STATE.checkedWorkspacePaths.add(p));
  renderB4LoreQuickList();
  updateComposerMountHint();
  showToast(`🤖 已将选中的 ${files.length} 篇文档挂载至右侧 AI 讨论上下文！`);
}

async function batchDeleteB3Selected() {
  pruneB3MultiSelection();
  const files = Array.from(STATE.b3MultiSelectedFiles);
  const folders = Array.from(STATE.b3MultiSelectedFolders);
  const total = files.length + folders.length;
  if (total === 0) {
    showToast("请先勾选要删除的文档或文件夹");
    return;
  }
  const parts = [];
  if (files.length) parts.push(`${files.length} 篇文档`);
  if (folders.length) parts.push(`${folders.length} 个文件夹（含其内部所有子文件）`);
  const previewNames = [...folders.map(d => `[文件夹] ${d.split("/").pop()}`), ...files.map(f => f.split("/").pop())].slice(0, 6);
  const moreHint = total > 6 ? `\n…等共 ${total} 项` : "";
  const msg = `确定批量删除已选中的 ${parts.join(" 与 ")} 吗？\n\n${previewNames.map(n => "• " + n).join("\n")}${moreHint}\n\n（注意：删除后不可撤销）`;
  if (!confirm(msg)) return;

  try {
    const r = await fetch("/api/workspace/batch-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ files, folders }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("批量删除失败：" + (d.error || "未知错误"), 4000);
      return;
    }
    const delFiles = new Set(d.deleted_files || []);
    const delFolders = d.deleted_folders || [];

    // Clean up editor (including Rich HTML / PDF / ReadOnly / WYSIWYG views) if currently open document was deleted
    if (
      STATE.currentDocPath &&
      (delFiles.has(STATE.currentDocPath) || delFolders.some(df => STATE.currentDocPath.startsWith(df + "/")))
    ) {
      resetB3EditorAfterDelete();
    }
    if (
      STATE.b3SelectedFolderRel &&
      delFolders.some(df => STATE.b3SelectedFolderRel === df || STATE.b3SelectedFolderRel.startsWith(df + "/"))
    ) {
      STATE.b3SelectedFolderRel = "";
    }
    // Clean up AI mounted workspace paths
    for (const p of Array.from(STATE.checkedWorkspacePaths)) {
      if (delFiles.has(p) || delFolders.some(df => p.startsWith(df + "/"))) {
        STATE.checkedWorkspacePaths.delete(p);
      }
    }

    STATE.b3MultiSelectedFiles.clear();
    STATE.b3MultiSelectedFolders.clear();
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
    renderB4LoreQuickList();
    updateComposerMountHint();

    const curMod = STATE.workspaceModules.find(m => m.id === STATE.currentModule);
    const remainCnt = curMod ? ((curMod.files || []).length + (curMod.folders || []).length) : 0;
    if (remainCnt === 0) {
      STATE.b3MultiMode = false;
    }
    renderB3Sidebar();

    const summary = [];
    if (d.deleted_file_count) summary.push(`${d.deleted_file_count} 篇文档`);
    if (d.deleted_folder_count) summary.push(`${d.deleted_folder_count} 个文件夹`);
    const skipMsg = (d.skipped && d.skipped.length) ? `（另有 ${d.skipped.length} 项受保护已跳过）` : "";
    showToast(`🗑️ 已批量删除 ${summary.join("、") || "选中项"}${skipMsg}`);
  } catch (err) {
    showToast("批量删除请求异常：" + err.message, 4000);
  }
}

function renderB3Sidebar() {
  pruneB3MultiSelection();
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
        onclick="selectB3Module(this.dataset.catId)">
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
  STATE.b3VisibleOrderedFiles = [];

  if (!folders.length && !files.length) {
    updateB3BatchBarUI();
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

  function renderFileItem(f, isRootLevel) {
    STATE.b3VisibleOrderedFiles.push(f.rel_path);
    const padLeft = isRootLevel ? 10 : 8;
    const isChecked = STATE.b3MultiSelectedFiles.has(f.rel_path);
    const active = (!STATE.b3MultiMode && f.rel_path === STATE.currentDocPath) ? "active" : "";
    const msCls = STATE.b3MultiMode ? `ms-row ${isChecked ? "ms-selected" : ""}` : (isChecked ? "ms-selected" : "");
    const checkHtml = STATE.b3MultiMode
      ? `<span class="b3-ms-check ${isChecked ? "checked" : ""}" aria-hidden="true">${isChecked ? "✓" : ""}</span>`
      : "";
    return `
      <div class="file-row ${active} ${msCls}"
        data-ctx-kind="b3-file"
        data-file-rel="${escHtml(f.rel_path)}"
        data-file-name="${escHtml(f.name)}"
        title="${STATE.b3MultiMode ? "点击勾选/取消（按住 Shift 可连选区间）" : "左键打开文档 · Ctrl/Shift+左键直接开启多选 · 右键更多操作"}"
        style="padding-left:${padLeft}px;"
        onclick="onB3FileRowClick(event, this.dataset.fileRel)">
        ${checkHtml}
        <div style="min-width:0;flex:1;">
          <div class="f-title">${escHtml(f.name)}</div>
          <div class="f-meta">${escHtml(f.mtime)} · ${(f.size / 1024).toFixed(1)} KB</div>
        </div>
      </div>`;
  }

  function renderFolderNode(fd) {
    const collapsed = STATE.collapsedFolders.has(fd.rel_path);
    const isSel = STATE.b3SelectedFolderRel === fd.rel_path;
    const isProtected = _PROTECTED_B3_FOLDERS.has(fd.rel_path);
    const isFolderChecked = STATE.b3MultiSelectedFolders.has(fd.rel_path);
    const arrow = collapsed ? "▸" : "▾";
    const folderIconHtml = fd.icon_url
      ? `<img class="folder-custom-icon" src="${escHtml(fd.icon_url)}" alt="" />`
      : `<span style="flex-shrink:0;">📁</span>`;
    const folderCheckHtml = STATE.b3MultiMode
      ? (isProtected
          ? `<span class="b3-ms-check locked" data-folder-rel="${escHtml(fd.rel_path)}" title="内置标准规则体系文件夹受系统保护不可删除（可展开多选内部文档）" onclick="onB3FolderCheckClick(event, this.dataset.folderRel)">🔒</span>`
          : `<span class="b3-ms-check ${isFolderChecked ? "checked" : ""}" data-folder-rel="${escHtml(fd.rel_path)}" title="勾选整个文件夹进行批量删除或挂载 AI" onclick="onB3FolderCheckClick(event, this.dataset.folderRel)">${isFolderChecked ? "✓" : ""}</span>`)
      : "";
    let htmlOut = `
      <div class="folder-row ${isSel ? "selected-dir" : ""} ${isFolderChecked ? "ms-selected" : ""}"
        data-ctx-kind="b3-folder"
        data-folder-rel="${escHtml(fd.rel_path)}"
        data-folder-name="${escHtml(fd.name)}"
        data-folder-icon="${escHtml(fd.icon || "")}"
        title="${escHtml(fd.sub_dir)}（点击展开/收起 · Ctrl+左键勾选文件夹 · 右键可一键多选夹内全部文档）"
        style="padding-left:6px;"
        onclick="onFolderRowClick(this.dataset.folderRel, event)">
        <div class="folder-row-left">
          ${folderCheckHtml}
          <span style="font-size:11px;color:var(--text-muted);width:10px;flex-shrink:0;">${arrow}</span>
          ${folderIconHtml}
          <span class="folder-row-name">${escHtml(fd.name)}</span>
          <span style="font-size:11px;color:var(--text-muted);font-weight:400;flex-shrink:0;">(${fd.total_file_count || 0})</span>
        </div>
      </div>`;
    if (!collapsed) {
      const subFiles = filesByFolder[fd.rel_path] || [];
      const subFolders = childrenFoldersByParent[fd.rel_path] || [];
      const railMargin = fd.depth >= 4 ? 4 : 10;
      if (subFiles.length || subFolders.length) {
        htmlOut += `<div class="b3-folder-children" style="border-left:1px solid rgba(148,163,184,0.24);margin-left:${railMargin}px;padding-left:2px;">`;
        subFiles.forEach(f => { htmlOut += renderFileItem(f, false); });
        subFolders.forEach(sf => { htmlOut += renderFolderNode(sf); });
        htmlOut += `</div>`;
      } else {
        htmlOut += `<div style="padding:4px 10px 6px 18px;font-size:11.5px;color:var(--text-muted);">空文件夹（右键新建文档或子文件夹）</div>`;
      }
    }
    return htmlOut;
  }

  let treeHtml = "";
  (childrenFoldersByParent[STATE.currentModule] || []).forEach(fd => {
    treeHtml += renderFolderNode(fd);
  });
  (filesByFolder[STATE.currentModule] || []).forEach(f => {
    treeHtml += renderFileItem(f, true);
  });
  filesBox.innerHTML = treeHtml;
  updateB3BatchBarUI();
}

function onFolderRowClick(folderRel, ev) {
  if (ev && (ev.ctrlKey || ev.metaKey)) {
    onB3FolderCheckClick(ev, folderRel);
    return;
  }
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
  const raw = String(document.getElementById("b3Editor")?.value || "");
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const headings = [];
  let inFence = false;
  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim();
    if (/^```/.test(trimmed)) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const m = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (m) {
      const cleanTitle = m[2].replace(/\s+#+\s*$/, "").replace(/[*_`~]/g, "").trim();
      if (cleanTitle) {
        headings.push({ level: m[1].length, lineNo: i + 1, text: cleanTitle });
      }
    }
  }
  if (!headings.length) {
    listEl.innerHTML = `<div style="padding:12px 8px;font-size:12px;color:var(--text-muted);">使用 # / ## / ### 标题后自动生成章节大纲</div>`;
    return;
  }
  listEl.innerHTML = headings.map(h => {
    const pad = (h.level - 1) * 12 + 6;
    return `<button type="button" class="toc-entry" style="padding-left:${pad}px;font-weight:${h.level === 1 ? 700 : 500};" onclick="scrollToTocHeading(${h.lineNo})">${escHtml(h.text)}</button>`;
  }).join("");
}

function toggleB3TocOutline() {
  STATE.b3TocOpen = !STATE.b3TocOpen;
  const panel = document.getElementById("b3TocPanel");
  if (panel) panel.style.display = (STATE.b3TocOpen && !STATE.currentDocIsRichHtml && !STATE.b3ChronicleOpen) ? "flex" : "none";
  if (STATE.b3TocOpen) refreshB3TocOutline();
}

function scrollToTocHeading(lineNo) {
  if (STATE.b3ViewMode === "edit" || STATE.b3ViewMode === "split") {
    if (STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive) {
      const wys = document.getElementById("b3WysiwygEditor");
      const target = wys?.querySelector(`[data-src-line="${lineNo}"]`) || wys?.querySelector(`#md-sec-${lineNo}`);
      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      setB3ViewMode("edit", true, { forceSource: true });
    }
    scrollEditorToLine(lineNo, true);
    return;
  }
  const sec = document.getElementById(`md-sec-${lineNo}`) || document.querySelector(`#b3PreviewInner [data-src-line="${lineNo}"]`);
  if (sec) {
    sec.scrollIntoView({ behavior: "smooth", block: "start" });
  } else if (!STATE.currentDocReadOnly) {
    setB3ViewMode("edit", true, { forceSource: true });
    setTimeout(() => scrollEditorToLine(lineNo, true), 30);
    showToast("该章节位于 12 万字预览上限之后，已为你定位到对应编辑行", 3400);
  } else {
    showToast("该章节位于超长只读文档的流畅截断区之后，可右键用本机程序查看完整全文", 3800);
  }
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
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    showToast("当前为只读视图，不可修改命刻");
    return;
  }
  const ta = document.getElementById("b3Editor");
  const lines = ta.value.replace(/\r\n/g, "\n").split("\n");
  if (lineIdx < 0 || lineIdx >= lines.length) return;
  const ln = lines[lineIdx];
  const m = ln.match(/^(.*【命刻】.+?(?:\s+|(?=`))`?)(\d+)(\s*\/\s*)(\d+)(`?\s*)$/);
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
  // #97 [S+]: Flush pending WYSIWYG edits of old doc A BEFORE checking dirty/saving & BEFORE fetching doc B
  if (
    STATE.currentDocPath &&
    STATE.currentDocPath !== relPath &&
    !STATE.currentDocIsRichHtml &&
    !STATE.currentDocReadOnly
  ) {
    flushWysiwygIfActive();
  }
  if (
    STATE.editorDirty &&
    STATE.currentDocPath &&
    STATE.currentDocPath !== relPath &&
    !STATE.currentDocIsRichHtml &&
    !STATE.currentDocReadOnly
  ) {
    await saveCurrentDoc({ silent: true });
  }
  STATE._openDocSeq = (STATE._openDocSeq || 0) + 1;
  const mySeq = STATE._openDocSeq;
  const r = await fetch(`/api/workspace/file?path=${encodeURIComponent(relPath)}`);
  const d = await r.json();
  if (mySeq !== STATE._openDocSeq) return;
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
    STATE.currentDocReadOnly = true;
    STATE.editorDirty = false;
    editor.value = "";
    editor.style.display = "none";
    if (wys) wys.style.display = "none";
    preview.style.display = "none";
    document.getElementById("b3TocPanel").style.display = "none";
    formatBar.style.display = "none";
    modeSeg.style.visibility = "hidden";
    saveBtn.style.display = "none";
    const wTogglePdf = document.getElementById("b3WysiwygToggleBtn");
    if (wTogglePdf) wTogglePdf.style.display = "none";
    if (histBtn) histBtn.style.display = "none";
    if (pdfBtn) pdfBtn.style.display = "none";
    richBanner.style.display = "flex";
    richFrame.removeAttribute("sandbox");
    richFrame.style.display = "block";
    const pageHash = (opts && opts.pdfPage) ? `#page=${opts.pdfPage}` : "";
    richFrame.src = `/api/workspace/raw-file?path=${encodeURIComponent(relPath)}${pageHash}`;
    document.getElementById("b3SaveHint").textContent = `PDF 规则书阅读 (${(d.size / 1024 / 1024).toFixed(1)} MB)`;
    updateB3WordCountBadge("");
  } else if (d.rich_html_only) {
    STATE.currentDocIsRichHtml = true;
    STATE.currentDocReadOnly = true;
    STATE.editorDirty = false;
    editor.value = "";
    editor.style.display = "none";
    if (wys) wys.style.display = "none";
    preview.style.display = "none";
    document.getElementById("b3TocPanel").style.display = "none";
    formatBar.style.display = "none";
    modeSeg.style.visibility = "hidden";
    saveBtn.style.display = "none";
    const wTogglePdf = document.getElementById("b3WysiwygToggleBtn");
    if (wTogglePdf) wTogglePdf.style.display = "none";
    if (histBtn) histBtn.style.display = "none";
    if (pdfBtn) pdfBtn.style.display = "none";
    richBanner.style.display = "flex";
    richFrame.setAttribute("sandbox", "allow-scripts allow-popups");
    richFrame.style.display = "block";
    richFrame.src = `/api/workspace/raw-html?path=${encodeURIComponent(relPath)}`;
    document.getElementById("b3SaveHint").textContent = `富文本预览 (${(d.size / 1024).toFixed(0)} KB)`;
    updateB3WordCountBadge("");
  } else {
    const isRo = Boolean(d.readonly_binary || d.truncated);
    STATE.currentDocIsRichHtml = false;
    STATE.currentDocReadOnly = isRo;
    STATE.editorDirty = false;
    editor.readOnly = isRo;
    if (wys) wys.contentEditable = isRo ? "false" : "true";
    richBanner.style.display = "none";
    richFrame.style.display = "none";
    richFrame.removeAttribute("src");
    formatBar.style.display = isRo ? "none" : "flex";
    modeSeg.style.visibility = d.readonly_binary ? "hidden" : "visible";
    saveBtn.style.display = isRo ? "none" : "inline-flex";
    const wToggle = document.getElementById("b3WysiwygToggleBtn");
    if (wToggle) wToggle.style.display = isRo ? "none" : "inline-flex";
    if (histBtn) histBtn.style.display = isRo ? "none" : "inline-flex";
    if (pdfBtn) pdfBtn.style.display = "inline-flex";
    editor.value = d.content || "";
    if (wys) wys.innerHTML = "";
    updateB3WordCountBadge(editor.value);
    document.getElementById("b3SaveHint").textContent = d.readonly_binary
      ? "只读解析视图（受保护不可覆盖原二进制文件）"
      : (d.truncated ? "超大文件只读截断预览（受保护不可覆盖原文件）" : "已保存");
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(editor.value);
    STATE._lastWysiwygRange = null;
    STATE.b3WysiwygActive = canDocUseWysiwyg(relPath, editor.value);
    refreshB3TocOutline();
    loadDocBacklinks(relPath);

    // Requirement 1: Opening any document enters "阅读" (preview) view first!
    // #97 [S+]: Pass skipFlush so stale WYSIWYG DOM never overwrites newly loaded `editor.value`
    setB3ViewMode("preview", true, { skipFlush: true });
    if (opts && opts.jumpToLine && opts.jumpToLine > 1) {
      setTimeout(() => {
        const targetEl = preview.querySelector(`[data-src-line="${opts.jumpToLine}"]`) ||
          Array.from(preview.querySelectorAll("[data-src-line]")).find(el => parseInt(el.getAttribute("data-src-line") || "0", 10) >= opts.jumpToLine);
        if (targetEl) {
          targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
        } else if (d.truncated) {
          showToast(`第 ${opts.jumpToLine} 行位于前 30 万字流畅截断区之外，可右键用本机程序打开查看完整全文`, 4200);
        } else if (!isRo) {
          setB3ViewMode("edit", true, { forceSource: true });
          setTimeout(() => scrollEditorToLine(opts.jumpToLine, true), 30);
        }
      }, 45);
    } else {
      const savedTop = getDocScrollMap()[relPath] || 0;
      preview.scrollTop = savedTop;
    }
  }
  renderB3Sidebar();
  updateComposerMountHint();
}

function canDocUseWysiwyg(relPath, content) {
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) return false;
  const p = String(relPath !== undefined ? relPath : (STATE.currentDocPath || document.getElementById("b3DocPathInput")?.value || "")).trim().toLowerCase();
  const nonMdExts = [".json", ".csv", ".txt", ".xml", ".ini", ".yaml", ".yml", ".log"];
  if (nonMdExts.some(ext => p.endsWith(ext))) return false;
  const txt = content !== undefined ? String(content || "") : String(document.getElementById("b3Editor")?.value || "");
  if (txt.length > 100000) return false;
  return true;
}

function flushWysiwygIfActive() {
  if (STATE.b3WysiwygActive && STATE.b3ViewMode === "edit" && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly) {
    clearTimeout(STATE._mdTimer);
    syncWysiwygToEditor();
  }
}

function updateB3SourceBtnUI() {
  const btn = document.getElementById("b3WysiwygToggleBtn");
  if (!btn) return;
  const inSourceEdit = STATE.b3ViewMode === "edit" && !STATE.b3WysiwygActive;
  btn.style.color = inSourceEdit ? "var(--qq-blue)" : "";
  btn.style.fontWeight = inSourceEdit ? "700" : "";
  btn.style.background = inSourceEdit ? "var(--qq-blue-soft)" : "";
  btn.textContent = inSourceEdit ? "</> 源码中" : "</> 源码";
  btn.title = inSourceEdit
    ? "当前为 Markdown 源码模式，再次点击或点「编辑」切回所见即所得"
    : "切换 Markdown 纯源码编辑模式（点击「编辑」默认为所见即所得）";
}

function setB3ViewMode(mode, skipScrollSync, opts) {
  const prevMode = STATE.b3ViewMode;
  const forceSource = Boolean(opts && opts.forceSource);
  const skipFlush = Boolean(opts && opts.skipFlush);
  let anchorLine = 1;
  if (!skipScrollSync && !STATE.currentDocIsRichHtml && prevMode === "preview" && (mode === "edit" || mode === "split")) {
    anchorLine = getTopVisiblePreviewLine();
  }
  // #79 & #97: Flush pending WYSIWYG edits before leaving WYSIWYG (unless explicitly loading a new document)
  if (!skipFlush && STATE.b3WysiwygActive && prevMode === "edit" && (mode !== "edit" || forceSource)) {
    flushWysiwygIfActive();
  }
  if (mode === "edit") {
    if (forceSource) {
      STATE.b3WysiwygActive = false;
    } else if (canDocUseWysiwyg()) {
      STATE.b3WysiwygActive = true;
    } else {
      STATE.b3WysiwygActive = false;
      const taVal = document.getElementById("b3Editor")?.value || "";
      if (taVal.length > 100000) {
        showToast("当前长文档超过 10 万字，为保证编辑流畅与全文完整，已自动使用源码编辑模式", 4200);
      }
    }
  }
  STATE.b3ViewMode = mode;
  document.querySelectorAll("[data-vmode]").forEach(b => b.classList.toggle("active", b.dataset.vmode === mode));
  applyB3ViewVisibility();
  if (mode === "preview" && prevMode !== "preview" && !STATE.currentDocIsRichHtml) {
    document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(document.getElementById("b3Editor").value);
    refreshB3TocOutline();
  }
  if (anchorLine > 1 && !(mode === "edit" && STATE.b3WysiwygActive)) {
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
  const useWysiwygPane = STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive && Boolean(wys);
  const editTools = document.getElementById("b3EditToolsGroup");
  if (editTools) editTools.style.display = showEditPane ? "flex" : "none";
  if (useWysiwygPane) {
    editor.style.display = "none";
    wys.style.display = "block";
    syncEditorToWysiwyg();
  } else {
    if (wys) wys.style.display = "none";
    editor.style.display = showEditPane ? "block" : "none";
  }
  preview.style.display = STATE.b3ViewMode === "edit" ? "none" : "block";
  if (tocPanel) tocPanel.style.display = (STATE.b3TocOpen && STATE.b3ViewMode !== "edit") ? "flex" : "none";
  updateB3SourceBtnUI();
}

// Pain point #27: Optional Typora-like WYSIWYG Visual Editing Mode
function syncEditorToWysiwyg() {
  const wys = document.getElementById("b3WysiwygEditor");
  const ta = document.getElementById("b3Editor");
  if (!wys || !ta) return;
  wys.innerHTML = renderMarkdown(ta.value, { noCap: true });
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
  if (node.classList && node.classList.contains("pdf-cite-chip")) {
    const pName = (node.getAttribute("data-pdf-name") || "").trim();
    const pPage = (node.getAttribute("data-pdf-page") || "1").trim();
    if (pName) return `[PDF:${pName}#p${pPage}]`;
  }
  if (node.classList && node.classList.contains("wiki-chip")) {
    const wTarget = (node.getAttribute("data-wiki-target") || node.textContent || "").trim();
    const wAlias = (node.getAttribute("data-wiki-alias") || "").trim();
    return wAlias && wAlias !== wTarget ? `[[${wTarget}|${wAlias}]]` : `[[${wTarget}]]`;
  }
  if (tag === "OL") {
    let idx = parseInt(node.getAttribute("start") || "1", 10) || 1;
    const items = Array.from(node.children)
      .filter(ch => (ch.tagName || "").toUpperCase() === "LI")
      .map(li => {
        const d = Math.max(0, Math.min(6, parseInt(li.getAttribute("data-list-depth") || "0", 10) || 0));
        const indent = "  ".repeat(d);
        return `${indent}${idx++}. ${Array.from(li.childNodes).map(wysiwygDomNodeToMd).join("").trim()}\n`;
      })
      .join("");
    return `\n${items}\n`;
  }
  if (tag === "UL") {
    const items = Array.from(node.children)
      .filter(ch => (ch.tagName || "").toUpperCase() === "LI")
      .map(li => {
        const d = Math.max(0, Math.min(6, parseInt(li.getAttribute("data-list-depth") || "0", 10) || 0));
        const indent = "  ".repeat(d);
        return `${indent}- ${Array.from(li.childNodes).map(wysiwygDomNodeToMd).join("").trim()}\n`;
      })
      .join("");
    return `\n${items}\n`;
  }
  const inner = Array.from(node.childNodes).map(wysiwygDomNodeToMd).join("");
  if (/^H[1-6]$/.test(tag)) {
    const lvl = parseInt(tag.slice(1), 10) || 1;
    return `\n${"#".repeat(lvl)} ${inner.trim()}\n`;
  }
  if (tag === "STRONG" || tag === "B") return `**${inner}**`;
  if (tag === "EM" || tag === "I") return `*${inner}*`;
  if (tag === "DEL" || tag === "S" || tag === "STRIKE") return `~~${inner}~~`;
  if (tag === "CODE" && (!node.parentElement || node.parentElement.tagName.toUpperCase() !== "PRE")) return `\`${inner}\``;
  if (tag === "PRE") {
    const lang = (node.getAttribute("data-code-lang") || "").trim();
    const extractPreCodeText = (el) => {
      let buf = "";
      const children = Array.from(el.childNodes);
      for (let i = 0; i < children.length; i++) {
        const ch = children[i];
        if (ch.nodeType === Node.TEXT_NODE) {
          buf += (ch.nodeValue || "").replace(/\u00a0/g, " ");
        } else if (ch.nodeType === Node.ELEMENT_NODE) {
          const ctag = (ch.tagName || "").toUpperCase();
          if (ctag === "BR") {
            buf += "\n";
          } else if (ctag === "DIV" || ctag === "P") {
            const sub = extractPreCodeText(ch);
            if (buf && !buf.endsWith("\n")) buf += "\n";
            buf += sub;
            if (i < children.length - 1 && !buf.endsWith("\n")) buf += "\n";
          } else {
            buf += extractPreCodeText(ch);
          }
        }
      }
      return buf;
    };
    const rawCode = extractPreCodeText(node).replace(/^\r?\n|\r?\n$/g, "");
    return `\n\`\`\`${lang}\n${rawCode}\n\`\`\`\n`;
  }
  if (tag === "BLOCKQUOTE") return `\n> ${inner.trim().replace(/\n/g, "\n> ")}\n`;
  if (tag === "SUMMARY") return `<summary>${inner.trim()}</summary>\n`;
  if (tag === "DETAILS") return `\n<details>\n${inner.trim()}\n</details>\n`;
  if (tag === "LI") {
    const d = Math.max(0, Math.min(6, parseInt(node.getAttribute("data-list-depth") || "0", 10) || 0));
    return `${"  ".repeat(d)}- ${inner.trim()}\n`;
  }
  if (tag === "HR") return `\n---\n`;
  if (tag === "BR") return "\n";
  if (tag === "IMG") {
    const mdSrc = node.getAttribute("data-md-src") || node.getAttribute("src") || "";
    const alt = node.getAttribute("alt") || "配图";
    return `![${alt}](${mdSrc})`;
  }
  if (tag === "A") return `[${inner}](${node.getAttribute("href") || ""})`;
  if (tag === "TABLE") {
    const escTableCell = (rawMd) => {
      let out = "";
      let inWiki = false;
      for (let k = 0; k < rawMd.length; k++) {
        if (!inWiki && rawMd[k] === "[" && rawMd[k + 1] === "[") {
          inWiki = true;
          out += "[[";
          k++;
          continue;
        }
        if (inWiki && rawMd[k] === "]" && rawMd[k + 1] === "]") {
          inWiki = false;
          out += "]]";
          k++;
          continue;
        }
        if (!inWiki && rawMd[k] === "|" && (k === 0 || rawMd[k - 1] !== "\\")) {
          out += "\\|";
          continue;
        }
        out += rawMd[k];
      }
      return out;
    };
    const rows = Array.from(node.querySelectorAll("tr")).map(tr =>
      Array.from(tr.querySelectorAll("th, td")).map(c =>
        escTableCell(Array.from(c.childNodes).map(wysiwygDomNodeToMd).join("").replace(/\s*\n+\s*/g, " ").trim())
      )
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
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    showToast("当前为只读视图，不可切换编辑模式");
    return;
  }
  const inSourceEdit = STATE.b3ViewMode === "edit" && !STATE.b3WysiwygActive;
  if (inSourceEdit) {
    if (!canDocUseWysiwyg()) {
      const taVal = document.getElementById("b3Editor")?.value || "";
      if (taVal.length > 100000) {
        showToast("当前长文档超过 10 万字，为保证编辑流畅与全文完整，已保持源码编辑模式", 4200);
      } else {
        showToast("当前文件格式为纯文本/数据文件，为防止破坏结构已保持源码编辑模式", 3600);
      }
      return;
    }
    setB3ViewMode("edit", false, { forceSource: false });
  } else {
    setB3ViewMode("edit", false, { forceSource: true });
  }
}

function onWysiwygInput() {
  if (STATE.currentDocReadOnly) return;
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
  if (STATE.currentDocReadOnly) return;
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
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    if (!silent && STATE.currentDocReadOnly) {
      showToast("当前为只读解析视图或超大文件截断预览，已禁止覆盖保存以保护原文件");
    }
    return;
  }
  if (STATE._b3SavingLock) {
    // Coalesce concurrent save triggers so the latest edit is persisted right after current write finishes
    STATE._b3SavePendingOpts = { silent: Boolean(STATE._b3SavePendingOpts ? (STATE._b3SavePendingOpts.silent && silent) : silent) };
    return;
  }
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
  if (!silent && relPath !== STATE.currentDocPath) {
    const normalizedTarget = /\.[A-Za-z0-9]+$/.test(relPath) ? relPath : `${relPath}.md`;
    const existsInTree = (STATE.workspaceModules || []).some(m =>
      (m.files || []).some(f => f.rel_path === normalizedTarget)
    );
    if (existsInTree && !confirm(`目标路径「${normalizedTarget}」已存在，确定覆盖该文档吗？`)) {
      return;
    }
  }
  STATE._b3SavingLock = true;
  try {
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
    if (r.ok && d.ok) {
      STATE.editorDirty = false;
      STATE.currentDocPath = d.rel_path;
      document.getElementById("b3DocPathInput").value = d.rel_path;
      const nowStr = new Date().toTimeString().slice(0, 8);
      document.getElementById("b3SaveHint").textContent = silent ? `✓ 已自动保存 ${nowStr}` : "已保存";
      await Promise.all([loadWorkspaceTree(), STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve()]);
      loadDocBacklinks(d.rel_path);
      if (!silent) showToast("已保存文档（已记入时光机历史版本）");
    } else {
      const errMsg = (d && d.error) || `HTTP ${r.status}`;
      document.getElementById("b3SaveHint").textContent = "保存失败";
      if (!silent) showToast("保存失败：" + errMsg, 4000);
    }
  } catch (err) {
    document.getElementById("b3SaveHint").textContent = "保存失败";
    if (!silent) showToast("保存失败：" + (err?.message || "网络异常"), 4000);
  } finally {
    STATE._b3SavingLock = false;
    if (STATE._b3SavePendingOpts) {
      const pending = STATE._b3SavePendingOpts;
      STATE._b3SavePendingOpts = null;
      await saveCurrentDoc(pending);
    }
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
  if (STATE.currentDocPath && STATE.currentDocPath.startsWith(catId + "/")) {
    resetB3EditorAfterDelete();
  }
  if (STATE.currentModule === catId) {
    STATE.currentModule = "lore";
    STATE.b3SelectedFolderRel = "";
  }
  await Promise.all([
    loadWorkspaceTree({ skipAutoOpen: true }),
    STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve(),
  ]);
  updateComposerMountHint();
  showToast(`已删除栏目「${catLabel}」`);
}

function closeWsCreateModal() {
  document.getElementById("wsCreateModal").classList.remove("open");
  STATE._wsModalCtx = null;
}

async function confirmWsCreateModal() {
  if (STATE._wsModalSubmitting) return;
  const ctx = STATE._wsModalCtx;
  if (!ctx) return;
  const val = document.getElementById("wsCreateInput").value.trim();
  if (!val) { showToast("请输入名称"); return; }

  const confirmBtn = document.getElementById("wsCreateConfirmBtn");
  STATE._wsModalSubmitting = true;
  if (confirmBtn) confirmBtn.disabled = true;
  try {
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
    // Migrate AI mounted paths, multi-select sets & collapsed folder state to the renamed prefix
    const _migratePathSet = (setObj, includeExact) => {
      const nextItems = [];
      for (const p of Array.from(setObj)) {
        if (includeExact && p === ctx.relPath) {
          setObj.delete(p);
          nextItems.push(d.rel_path);
        } else if (p.startsWith(ctx.relPath + "/")) {
          setObj.delete(p);
          nextItems.push(d.rel_path + p.slice(ctx.relPath.length));
        }
      }
      nextItems.forEach(np => setObj.add(np));
    };
    _migratePathSet(STATE.checkedWorkspacePaths, false);
    _migratePathSet(STATE.b3MultiSelectedFiles, false);
    _migratePathSet(STATE.b3MultiSelectedFolders, true);
    _migratePathSet(STATE.collapsedFolders, true);

    closeWsCreateModal();
    await Promise.all([
      loadWorkspaceTree({ skipAutoOpen: true }),
      STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve(),
    ]);
    updateComposerMountHint();
    showToast(`已重命名为：${d.name}`);
  } else if (ctx.kind === "create_doc") {
    if (/[<>:"/\\|?*]/.test(val) || /^\.+$/.test(val)) {
      showToast("文件名不能包含 <>:\"/\\|?* 等非法字符", 3600);
      return;
    }
    const clean = /\.(md|txt)$/i.test(val) ? val : val + ".md";
    const rel = `${ctx.targetDir}/${clean}`;
    const existsInTree = (STATE.workspaceModules || []).some(m =>
      (m.files || []).some(f => f.rel_path === rel)
    );
    if (existsInTree && !confirm(`目标路径「${rel}」已存在，确定覆盖该文档吗？`)) {
      return;
    }
    if (
      STATE.editorDirty &&
      STATE.currentDocPath &&
      !STATE.currentDocIsRichHtml &&
      !STATE.currentDocReadOnly
    ) {
      await saveCurrentDoc({ silent: true });
    }
    const initialContent = `# ${clean.replace(/\.(md|txt)$/i, "")}\n\n`;
    try {
      const r = await fetch("/api/workspace/file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rel_path: rel,
          content: initialContent,
          force_snapshot: true,
        }),
      });
      const d = await r.json();
      if (!r.ok || !d || !d.ok) {
        showToast("新建文档失败：" + ((d && d.error) || `HTTP ${r.status}`), 4000);
        return;
      }
      closeWsCreateModal();
      resetB3EditorAfterDelete();
      STATE.editorDirty = false;
      STATE.currentDocPath = d.rel_path || rel;
      STATE.b3SelectedFolderRel = ctx.targetDir.includes("/") ? ctx.targetDir : "";
      document.getElementById("b3DocPathInput").value = STATE.currentDocPath;
      const edEl = document.getElementById("b3Editor");
      edEl.value = initialContent;
      setB3ViewMode("edit", true);
      document.getElementById("b3PreviewInner").innerHTML = renderMarkdown(initialContent);
      document.getElementById("b3SaveHint").textContent = "已保存";
      await Promise.all([loadWorkspaceTree(), STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve()]);
      loadDocBacklinks(STATE.currentDocPath);
      showToast("已新建并保存文档");
    } catch (err) {
      showToast("新建文档失败：" + (err?.message || "网络异常"), 4000);
    }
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
  } finally {
    STATE._wsModalSubmitting = false;
    if (confirmBtn) confirmBtn.disabled = false;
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
    resetB3EditorAfterDelete();
  }
  const folderPrefix = relPath + "/";
  Array.from(STATE.checkedWorkspacePaths || []).forEach(p => {
    if (p === relPath || p.startsWith(folderPrefix)) STATE.checkedWorkspacePaths.delete(p);
  });
  Array.from(STATE.b3MultiSelectedFiles || []).forEach(p => {
    if (p === relPath || p.startsWith(folderPrefix)) STATE.b3MultiSelectedFiles.delete(p);
  });
  await Promise.all([
    loadWorkspaceTree({ skipAutoOpen: true }),
    STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve(),
  ]);
  if (STUDIO_BUS.isRoomLoaded("block4") && typeof renderB4LoreQuickList === "function") {
    renderB4LoreQuickList();
  }
  updateComposerMountHint();
  showToast("已删除文件夹");
}

async function deleteCurrentDoc() {
  const rel = document.getElementById("b3DocPathInput").value.trim();
  if (!rel) return;
  if (rel.startsWith("[上传规则书]") || !rel.includes("/")) {
    showToast("外部上传规则书请在右侧 AI 资料库中移除");
    return;
  }
  if (!confirm(`确定删除文档「${rel}」吗？`)) return;
  const r = await fetch(`/api/workspace/file?path=${encodeURIComponent(rel)}`, { method: "DELETE" });
  const d = await r.json();
  if (!d.ok) {
    showToast("删除失败：" + (d.error || "未知错误"));
    return;
  }
  if (STATE.checkedWorkspacePaths) STATE.checkedWorkspacePaths.delete(rel);
  if (STATE.b3MultiSelectedFiles) STATE.b3MultiSelectedFiles.delete(rel);
  resetB3EditorAfterDelete();
  await Promise.all([
    loadWorkspaceTree({ skipAutoOpen: true }),
    STUDIO_BUS.isRoomLoaded("block4") ? loadLogMountOptions() : Promise.resolve(),
  ]);
  if (STUDIO_BUS.isRoomLoaded("block4") && typeof renderB4LoreQuickList === "function") {
    renderB4LoreQuickList();
  }
  updateComposerMountHint();
  showToast("文档已删除");
}

// #80: Track last valid cursor/selection Range inside WYSIWYG editor so toolbar buttons, Ctrl+V images & AI insert hit exact cursor!
(function initWysiwygRangeTracker() {
  const wys = document.getElementById("b3WysiwygEditor");
  if (!wys) return;
  const saveRange = () => {
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0) {
      const r = sel.getRangeAt(0);
      if (wys.contains(r.commonAncestorContainer)) {
        STATE._lastWysiwygRange = r.cloneRange();
      }
    }
  };
  wys.addEventListener("keyup", saveRange);
  wys.addEventListener("mouseup", saveRange);
  wys.addEventListener("blur", saveRange);
})();

function _insertIntoWysiwygAtCursor(rawTxt, wrapPrefix, wrapSuffix) {
  const wys = document.getElementById("b3WysiwygEditor");
  const ta = document.getElementById("b3Editor");
  if (!wys || !ta) return false;

  let activeRange = null;
  const sel = window.getSelection();
  if (sel && sel.rangeCount > 0) {
    const r = sel.getRangeAt(0);
    if (wys.contains(r.commonAncestorContainer)) activeRange = r.cloneRange();
  }
  if (!activeRange && STATE._lastWysiwygRange && wys.contains(STATE._lastWysiwygRange.commonAncestorContainer)) {
    activeRange = STATE._lastWysiwygRange.cloneRange();
  }

  if (activeRange) {
    const selectedTxt = activeRange.toString();
    const marker = `\u2063__TRPG_INS_${Date.now()}_${Math.random().toString(36).slice(2, 6)}__\u2063`;
    activeRange.deleteContents();
    activeRange.insertNode(document.createTextNode(marker));
    clearTimeout(STATE._mdTimer);
    syncWysiwygToEditor();
    const replacement = wrapPrefix !== null && wrapPrefix !== undefined
      ? `${wrapPrefix}${selectedTxt || "内容"}${wrapSuffix || ""}`
      : String(rawTxt || "");
    if (ta.value.includes(marker)) {
      ta.value = ta.value.replace(marker, replacement);
    } else {
      ta.value = (ta.value ? ta.value.trimEnd() + "\n\n" : "") + replacement + "\n";
    }
    STATE._lastWysiwygRange = null;
    syncEditorToWysiwyg();
    onEditorInput();
    return true;
  }

  // Fallback when editor was never focused: append safely at end instead of clobbering index 0 title
  clearTimeout(STATE._mdTimer);
  syncWysiwygToEditor();
  const replacement = wrapPrefix !== null && wrapPrefix !== undefined
    ? `${wrapPrefix}内容${wrapSuffix || ""}`
    : String(rawTxt || "");
  ta.value = (ta.value ? ta.value.trimEnd() + "\n\n" : "") + replacement + "\n";
  syncEditorToWysiwyg();
  onEditorInput();
  return true;
}

function insertRawTextIntoB3Editor(rawTxt) {
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) return;
  if (STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive) {
    _insertIntoWysiwygAtCursor(rawTxt, null, null);
    return;
  }
  const ta = document.getElementById("b3Editor");
  const s = ta.selectionStart ?? ta.value.length;
  const e = ta.selectionEnd ?? ta.value.length;
  ta.value = ta.value.substring(0, s) + rawTxt + ta.value.substring(e);
  const nextPos = s + rawTxt.length;
  ta.selectionStart = nextPos;
  ta.selectionEnd = nextPos;
  onEditorInput();
}

function insertMdSyntax(prefix, suffix) {
  if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
    showToast("当前为只读视图，不可插入格式");
    return;
  }
  if (STATE.b3ViewMode === "preview") setB3ViewMode("edit");
  if (STATE.b3ViewMode === "edit" && STATE.b3WysiwygActive) {
    _insertIntoWysiwygAtCursor("", prefix, suffix);
    return;
  }
  const ta = document.getElementById("b3Editor");
  const s = ta.selectionStart, e = ta.selectionEnd;
  const sel = ta.value.substring(s, e) || "内容";
  ta.value = ta.value.substring(0, s) + prefix + sel + suffix + ta.value.substring(e);
  ta.focus();
  ta.selectionStart = s + prefix.length;
  ta.selectionEnd = s + prefix.length + sel.length;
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
    if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) return;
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
    if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) return;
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

  const listEl = document.getElementById("docHistoryList");
  try {
    const r = await fetch(`/api/workspace/history?path=${encodeURIComponent(rel)}`);
    const d = await r.json();
    if (!r.ok || !d || !d.ok) {
      const errMsg = (d && d.error) || `HTTP ${r.status}`;
      listEl.innerHTML = `<div style="padding:16px 10px;text-align:center;color:var(--red);font-size:12px;">加载失败：${escHtml(errMsg)}</div>`;
      document.getElementById("docHistoryPreview").textContent = "加载历史版本失败：" + errMsg;
      showToast("加载历史版本失败：" + errMsg, 4000);
      return;
    }
    const snaps = d.snapshots || [];
    STATE.historySnapshots = snaps;
    if (!snaps.length) {
      listEl.innerHTML = `<div style="padding:16px 10px;text-align:center;color:var(--text-muted);font-size:12px;">暂无历史快照（每次按保存或自动保存产生有效改动后将自动归档最近 20 版）</div>`;
      document.getElementById("docHistoryPreview").textContent = "暂无可回溯的历史快照。";
      return;
    }
    listEl.innerHTML = snaps.map((s, idx) => {
      return `
        <div class="hist-snap-item ${idx === 0 ? "active" : ""}" data-hid="${escHtml(s.id)}" onclick="previewHistorySnapshot(this.dataset.hid)">
          <div style="font-weight:700;color:var(--text-primary);">${escHtml(s.time)}</div>
          <div style="color:var(--text-muted);font-size:11px;">${s.char_count} 字 · ${s.line_count} 行</div>
        </div>`;
    }).join("");
    await previewHistorySnapshot(snaps[0].id);
  } catch (err) {
    const errMsg = err?.message || "网络异常";
    listEl.innerHTML = `<div style="padding:16px 10px;text-align:center;color:var(--red);font-size:12px;">加载失败：${escHtml(errMsg)}</div>`;
    document.getElementById("docHistoryPreview").textContent = "加载历史版本失败：" + errMsg;
    showToast("加载历史版本失败：" + errMsg, 4000);
  }
}

function closeDocHistoryModal() {
  document.getElementById("docHistoryModal")?.classList.remove("open");
}

async function previewHistorySnapshot(snapId) {
  const rel = STATE.currentDocPath || document.getElementById("b3DocPathInput").value.trim();
  document.querySelectorAll("#docHistoryList .hist-snap-item").forEach(el => {
    el.classList.toggle("active", el.dataset.hid === snapId);
  });
  document.getElementById("docHistoryRestoreBtn").disabled = true;
  try {
    const r = await fetch(`/api/workspace/history-content?path=${encodeURIComponent(rel)}&id=${encodeURIComponent(snapId)}`);
    const d = await r.json();
    if (r.ok && d && d.ok) {
      STATE.selectedHistoryId = snapId;
      STATE.selectedHistoryContent = d.content || "";
      document.getElementById("docHistoryPreview").textContent = STATE.selectedHistoryContent;
      document.getElementById("docHistoryRestoreBtn").disabled = false;
    } else {
      const errMsg = (d && d.error) || `HTTP ${r.status}`;
      document.getElementById("docHistoryPreview").textContent = "读取快照失败：" + errMsg;
      showToast("读取历史快照失败：" + errMsg, 4000);
    }
  } catch (err) {
    const errMsg = err?.message || "网络异常";
    document.getElementById("docHistoryPreview").textContent = "读取快照失败：" + errMsg;
    showToast("读取历史快照失败：" + errMsg, 4000);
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
  if (STATE.b3WysiwygActive && STATE.b3ViewMode === "edit" && typeof flushWysiwygIfActive === "function") {
    flushWysiwygIfActive();
  }
  const relPath = STATE.currentDocPath || document.getElementById("b3DocPathInput").value.trim();
  const useDiskFull = Boolean(STATE.currentDocReadOnly && relPath);
  const content = document.getElementById("b3Editor").value;
  if (!useDiskFull && !content.trim()) {
    showToast("当前文档内容为空");
    return;
  }
  showToast(useDiskFull ? "🖨️ 正在从磁盘读取完整原文生成 A4 印刷级矢量 PDF..." : "🖨️ 正在排版生成 A4 印刷级矢量 PDF...");
  const payload = useDiskFull ? { rel_path: relPath, use_disk_full: true } : { rel_path: relPath, content };
  const r = await fetch("/api/workspace/export-pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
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
  STATE._gSearchSeq = (STATE._gSearchSeq || 0) + 1;
  const mySeq = STATE._gSearchSeq;
  const q = (document.getElementById("globalSearchInput").value || "").trim();
  const box = document.getElementById("globalSearchResults");
  if (!q) {
    STATE.gSearchHits = [];
    document.getElementById("globalSearchElapsed").textContent = "";
    box.innerHTML = `<div style="padding:26px;text-align:center;color:var(--text-muted);font-size:13px;">输入任意角色名、地点、伏笔或规则词条，即时全文检索</div>`;
    return;
  }
  STATE._gSearchTimer = setTimeout(async () => {
    try {
      const r = await fetch(`/api/workspace/search?q=${encodeURIComponent(q)}`);
      const d = await r.json();
      if (mySeq !== STATE._gSearchSeq) return;
      if (!r.ok || !d || !d.ok) {
        STATE.gSearchHits = [];
        document.getElementById("globalSearchElapsed").textContent = "";
        box.innerHTML = `<div style="padding:24px;text-align:center;color:var(--red);font-size:13px;">搜索失败：${escHtml((d && d.error) || `HTTP ${r.status}`)}</div>`;
        return;
      }
      STATE.gSearchHits = d.results || [];
      STATE.gSearchIdx = 0;
      document.getElementById("globalSearchElapsed").textContent = `${STATE.gSearchHits.length} 条结果 (${d.elapsed_ms}ms)`;
      renderGlobalSearchResults();
    } catch (err) {
      if (mySeq !== STATE._gSearchSeq) return;
      STATE.gSearchHits = [];
      document.getElementById("globalSearchElapsed").textContent = "";
      box.innerHTML = `<div style="padding:24px;text-align:center;color:var(--red);font-size:13px;">搜索失败：${escHtml(err?.message || "网络或服务异常")}</div>`;
    }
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
  await switchBlock("block3", { skipAutoOpen: true });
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
  const kw = String(keyword || "").trim();
  // Pass 1: exact rel_path or exact stem match
  for (const m of STATE.workspaceModules) {
    for (const f of m.files || []) {
      const stem = f.name.replace(/\.md$/i, "");
      if (f.rel_path === kw || stem === kw) {
        await openWorkspaceDoc(f.rel_path);
        return;
      }
    }
  }
  // Pass 2: fuzzy substring match
  for (const m of STATE.workspaceModules) {
    for (const f of m.files || []) {
      const stem = f.name.replace(/\.md$/i, "");
      if (stem.includes(kw) || kw.includes(stem)) {
        await openWorkspaceDoc(f.rel_path);
        return;
      }
    }
  }
  if (STATE.editorDirty && STATE.currentDocPath && !STATE.currentDocIsRichHtml && !STATE.currentDocReadOnly) {
    await saveCurrentDoc({ silent: true });
  }
  const safeKw = String(keyword || "").replace(/[\\/:*?"<>|\x00-\x1f]+/g, "_").replace(/^[.\s]+|[.\s]+$/g, "") || "新词条";
  const newRel = `lore/${safeKw}.md`;
  showToast(`未找到「${keyword}」，已为你准备新建词条`);
  resetB3EditorAfterDelete();
  STATE.currentDocPath = newRel;
  document.getElementById("b3DocPathInput").value = newRel;
  document.getElementById("b3Editor").value = `# ${keyword}\n\n`;
  setB3ViewMode("edit", true);
  onEditorInput();
}

// Keyboard shortcuts for Block 3 Multi-Select (`Esc` to exit, `Delete` to batch-delete when not editing text)
window.addEventListener("keydown", (ev) => {
  if (!STATE.b3MultiMode) return;
  const b3 = document.getElementById("block3");
  if (!b3 || !b3.classList.contains("active")) return;
  if (document.querySelector(".modal-mask.open")) return;
  const act = document.activeElement;
  const inEditable = act && (act.tagName === "INPUT" || act.tagName === "TEXTAREA" || act.tagName === "SELECT" || act.isContentEditable);
  if (ev.key === "Escape") {
    exitB3MultiSelectMode();
  } else if (ev.key === "Delete" && !inEditable && getB3MultiTotalCount() > 0) {
    ev.preventDefault();
    batchDeleteB3Selected();
  }
});

STUDIO_BUS.markRoomReady('block3');
