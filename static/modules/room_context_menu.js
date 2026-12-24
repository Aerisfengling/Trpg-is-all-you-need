/* ===========================================================================
 * [独立按需房间 · ROOM CONTEXT MENU] 软件原生右键菜单 + 后台更新提示弹窗
 * 首次右键或触发更新检查时由 STUDIO_BUS 毫秒级按需加载
 * =========================================================================== */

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

  window._handleGlobalAppContextMenu = (e) => {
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
            } else {
              showToast("当前文档为只读或富文本 HTML 视图，无法直接插入 Markdown 引用，请先切换或新建可编辑的 .md 文档");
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
  };
  window.addEventListener("contextmenu", window._handleGlobalAppContextMenu);
})();

let _PENDING_UPDATE_INFO = null;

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
