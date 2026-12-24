/* ===========================================================================
 * [独立按需房间 · ROOM EXTENSIONS] 乐高开关 & 独立沙盒扩展仓总控
 * 由 STUDIO_BUS 按需加载
 * =========================================================================== */

// ==================== [乐高开关 & 独立沙盒扩展仓总控] (对应 backend/extension_manager.py) ====================
STATE.optionalFeatures = STATE.optionalFeatures || { rail_search: true, rail_dice: true, rail_feedback: true };
STATE.installedExtensions = STATE.installedExtensions || [];
STATE.activeExtensionId = STATE.activeExtensionId || "";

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

let _lastExtensionsFetchTs = 0;
let _lastExtensionsPayload = null;
const _EXTENSIONS_CACHE_TTL_MS = 15000;

async function loadExtensionsAndOptionalFeatures(opts) {
  const force = Boolean(opts && opts.force);
  const refreshLogs = Boolean(opts && opts.refreshLogs);
  if (!force && _lastExtensionsPayload && (Date.now() - _lastExtensionsFetchTs) < _EXTENSIONS_CACHE_TTL_MS) {
    renderExtensionBaySettingsUI(_lastExtensionsPayload);
    return _lastExtensionsPayload;
  }
  try {
    const r = await fetch(force ? "/api/app/extensions?force=1" : "/api/app/extensions");
    const d = await r.json();
    if (!d.ok) return;
    _lastExtensionsFetchTs = Date.now();
    _lastExtensionsPayload = d;
    STATE.installedExtensions = d.extensions || [];
    applyOptionalFeatureSwitchesToRail(d.optional_features);
    renderRailExtensionsSlot();
    renderExtensionBaySettingsUI(d);
    if (typeof syncB2ReplayStudioBtnVisibility === "function") {
      syncB2ReplayStudioBtnVisibility();
    }
    if (refreshLogs && typeof STUDIO_BUS !== "undefined" && STUDIO_BUS.isRoomLoaded("block4") && typeof loadLogMountOptions === "function") {
      loadLogMountOptions();
    }
    return d;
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
    if (r.ok && d && d.ok) {
      if (_lastExtensionsPayload) _lastExtensionsPayload.optional_features = d.optional_features;
      applyOptionalFeatureSwitchesToRail(d.optional_features);
      showToast(enabled ? "已开启侧栏快捷工具" : "已隐藏侧栏快捷工具（界面更精简）");
    } else {
      showToast("切换失败：" + ((d && d.error) || `HTTP ${r.status}`), 3800);
      await loadExtensionsAndOptionalFeatures({ force: true });
    }
  } catch (err) {
    showToast("切换失败：" + (err?.message || "网络异常"), 3800);
    await loadExtensionsAndOptionalFeatures({ force: true });
  }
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
  await loadExtensionsAndOptionalFeatures({ force: true, refreshLogs: true });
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
      await loadExtensionsAndOptionalFeatures({ force: true });
      return;
    }
    if (!enabled && STATE.activeExtensionId === extId) {
      STATE.activeExtensionId = "";
      const tEl = document.getElementById("extActiveTitle");
      const vEl = document.getElementById("extActiveVer");
      if (tEl) tEl.textContent = "扩展模块";
      if (vEl) vEl.textContent = "";
      const frame = document.getElementById("extSandboxFrame");
      if (frame) {
        frame.src = "about:blank";
        frame.removeAttribute("src");
      }
      await switchBlock("block1");
    }
    await loadExtensionsAndOptionalFeatures({ force: true, refreshLogs: true });
    showToast(enabled ? "已启用扩展模块" : "已停用扩展模块（已释放沙盒资源）");
  } catch (err) {
    showToast("切换失败：" + (err?.message || "网络异常"), 3800);
    await loadExtensionsAndOptionalFeatures({ force: true });
  }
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
      const tEl = document.getElementById("extActiveTitle");
      const vEl = document.getElementById("extActiveVer");
      if (tEl) tEl.textContent = "扩展模块";
      if (vEl) vEl.textContent = "";
      const frame = document.getElementById("extSandboxFrame");
      if (frame) {
        frame.src = "about:blank";
        frame.removeAttribute("src");
      }
      await switchBlock("block1");
    }
    await loadExtensionsAndOptionalFeatures({ force: true, refreshLogs: true });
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
  } catch (err) {
    showToast("卸载失败：" + (err?.message || "网络异常"), 3800);
    await loadExtensionsAndOptionalFeatures({ force: true });
  }
}

function _ensureExtensionFrameThemeLoadHook(frame) {
  if (!frame || frame.dataset.themeLoadBound === "1") return;
  frame.dataset.themeLoadBound = "1";
  frame.addEventListener("load", () => {
    if (STATE.activeExtensionId && frame.getAttribute("src") && frame.getAttribute("src") !== "about:blank") {
      notifyActiveExtensionThemeChanged(STATE.studioSettings?.theme_mode || "light");
    }
  });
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
  _ensureExtensionFrameThemeLoadHook(frame);
  if (STATE.activeExtensionId !== ext.id || !frame.getAttribute("src")) {
    STATE.activeExtensionId = ext.id;
    frame.src = `${ext.sandbox_url}?v=${Date.now()}`;
  } else {
    notifyActiveExtensionThemeChanged(STATE.studioSettings?.theme_mode || "light");
  }
}

function reloadActiveExtensionSandbox() {
  if (!STATE.activeExtensionId) return;
  const ext = (STATE.installedExtensions || []).find(x => x.id === STATE.activeExtensionId);
  const frame = document.getElementById("extSandboxFrame");
  if (ext && frame) {
    _ensureExtensionFrameThemeLoadHook(frame);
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
  "open_global_search",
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
  const reply = (ok, extra = {}, transferables = []) => {
    const curView = document.getElementById("blockExtensionView");
    const curFrame = document.getElementById("extSandboxFrame");
    if (
      STATE.activeExtensionId === extId &&
      curView && curView.classList.contains("active") &&
      curFrame && curFrame.contentWindow && curFrame.contentWindow === expectedSource
    ) {
      const payloadMsg = { type: "TRPG_EXT_RESPONSE", reqId, ok: Boolean(ok), ...extra };
      if (Array.isArray(transferables) && transferables.length > 0) {
        curFrame.contentWindow.postMessage(payloadMsg, "*", transferables);
      } else {
        curFrame.contentWindow.postMessage(payloadMsg, "*");
      }
    }
  };

  if (action === "get_capabilities") {
    reply(true, { payload: { bridge_version: "1.1", ext_id: extId, actions: _EXT_BRIDGE_CAPABILITIES } });
  } else if (action === "get_replay_snapshot") {
    const snap = await _buildSanitizedReplayBridgePayload({ offset: msg.offset, limit: msg.limit });
    reply(true, { payload: snap });
  } else if (action === "get_theme") {
    reply(true, { payload: { theme_mode: STATE.studioSettings?.theme_mode || "light" } });
  } else if (action === "open_global_search") {
    if (_allowExtActionRate(extId, "open_global_search", 250) && typeof openGlobalSearchModal === "function") {
      openGlobalSearchModal();
    }
    reply(true);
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
  } else if (action === "replay_studio_api" && extId === "replay_studio") {
    // Controlled confidential bridge for Replay Studio plugin (zero token/port exposure to sandbox iframe)
    const ep = String(msg.endpoint || "").trim();
    const method = String(msg.method || "GET").toUpperCase();
    if (!ep.startsWith("/api/replay-studio/") || ep.includes("..") || !["GET", "POST", "DELETE"].includes(method)) {
      reply(false, { error: "非法或未授权的剧场工坊接口路径" });
      return;
    }
    try {
      const fetchOpts = { method, headers: {} };
      if (method === "POST") {
        fetchOpts.headers["Content-Type"] = "application/json";
        fetchOpts.body = JSON.stringify(msg.body || {});
      }
      const r = await fetch(ep, fetchOpts);
      const rawText = await r.text();
      let d = null;
      try {
        d = rawText ? JSON.parse(rawText) : null;
      } catch (_parseErr) {
        d = null;
      }
      if (r.status === 404 || !d) {
        reply(false, {
          error: r.status === 404
            ? "检测到后台服务为旧版或扩展未加载，请关闭工作台窗口稍等 3 秒后重新打开（若在设置中开启了最小化到托盘，请右键托盘退出）。"
            : `剧场工坊接口返回了非预期内容 (HTTP ${r.status})，请关闭工作台窗口稍等 3 秒后重新打开。`,
        });
      } else if (!r.ok || d.ok === false) {
        reply(false, { error: d.error || `请求失败 (HTTP ${r.status})`, payload: d });
      } else {
        reply(true, { payload: d });
      }
    } catch (err) {
      reply(false, { error: "本地剧场桥接通信失败，请稍后重试" });
    }
  } else if (action === "replay_studio_upload_media" && extId === "replay_studio") {
    // Streaming multipart upload bridge for images (30MB) / audio incl. FLAC (100MB) / video (200MB)
    // Prefer zero-copy Transferable ArrayBuffer from opaque-origin sandbox iframe (avoids Chromium cross-origin File read failure)
    const hasBuf = msg.buffer instanceof ArrayBuffer || ArrayBuffer.isView(msg.buffer);
    const fileObj = hasBuf
      ? new Blob([msg.buffer], { type: String(msg.mime || "application/octet-stream") })
      : msg.file;
    const category = String(msg.category || "misc").trim().toLowerCase();
    const rawName = String(msg.filename || (msg.file && msg.file.name) || "asset.bin").trim();
    if (!(fileObj instanceof Blob)) {
      reply(false, { error: "未收到有效的媒体文件" });
      return;
    }
    const isVideo = category === "video" || /\.(mp4|webm)$/i.test(rawName);
    const isAudio = ["audio", "bgm", "sfx"].includes(category) || /\.(wav|mp3|ogg|flac|m4a|aac)$/i.test(rawName);
    const maxBytes = isVideo ? 200 * 1024 * 1024 : (isAudio ? 100 * 1024 * 1024 : 30 * 1024 * 1024);
    const maxLabel = isVideo ? "200 MB（视频）" : (isAudio ? "100 MB（音频）" : "30 MB（图片）");
    if (fileObj.size > maxBytes) {
      reply(false, { error: `该文件超过单个 ${maxLabel} 上限，请压缩或裁剪后再导入。` });
      return;
    }
    try {
      const form = new FormData();
      form.append("category", category);
      form.append("filename", rawName);
      form.append("file", fileObj, rawName);
      const r = await fetch("/api/replay-studio/media/upload", { method: "POST", body: form });
      const rawText = await r.text();
      let d = null;
      try { d = rawText ? JSON.parse(rawText) : null; } catch (_e) { d = null; }
      if (!r.ok || !d || d.ok === false) {
        reply(false, { error: (d && d.error) || `素材上传失败 (HTTP ${r.status})` });
      } else {
        reply(true, { payload: d });
      }
    } catch (err) {
      const errCode = (err && err.name) ? String(err.name).replace(/[^A-Za-z0-9_]/g, "").slice(0, 32) : "FetchError";
      reply(false, { error: `素材上传通信失败（${errCode}），请稍后重试` });
    }
  } else if (action === "replay_studio_read_media_blob" && extId === "replay_studio") {
    // Binary streaming read bridge (zero-copy Transferable ArrayBuffer back to opaque-origin sandbox iframe)
    const key = String(msg.key || "").trim();
    if (!key || key.includes("..")) {
      reply(false, { error: "非法的素材标识" });
      return;
    }
    try {
      const r = await fetch(`/api/replay-studio/media/stream?key=${encodeURIComponent(key)}`);
      if (!r.ok) {
        reply(false, { error: `读取素材失败 (HTTP ${r.status})` });
        return;
      }
      const mime = String(r.headers.get("content-type") || "application/octet-stream").split(";", 1)[0].trim();
      const ab = await r.arrayBuffer();
      reply(true, { payload: { key, mime, buffer: ab } }, [ab]);
    } catch (err) {
      const errCode = (err && err.name) ? String(err.name).replace(/[^A-Za-z0-9_]/g, "").slice(0, 32) : "StreamError";
      reply(false, { error: `读取素材流失败（${errCode}）` });
    }
  } else if (action === "replay_studio_upload_voice_pack" && extId === "replay_studio") {
    // Confidential streaming multipart upload bridge (Transferable ArrayBuffer preferred, Blob fallback)
    const hasBuf = msg.buffer instanceof ArrayBuffer || ArrayBuffer.isView(msg.buffer);
    const fileObj = hasBuf
      ? new Blob([msg.buffer], { type: String(msg.mime || "application/octet-stream") })
      : msg.file;
    const rawName = String(msg.filename || (msg.file && msg.file.name) || "voice_pack.zip").trim();
    const displayName = String(msg.display_name || "").trim();
    if (!(fileObj instanceof Blob)) {
      reply(false, { error: "未收到有效的声音包文件" });
      return;
    }
    if (!/\.(zip|tar\.bz2|tar\.gz|tgz)$/i.test(rawName)) {
      reply(false, { error: "仅支持 .zip / .tar.bz2 / .tar.gz / .tgz 格式的声音包" });
      return;
    }
    if (fileObj.size > 100 * 1024 * 1024) {
      reply(false, { error: "该声音包超过 100 MB，请点「打开目录」手动拷入，再点「刷新」识别！" });
      return;
    }
    try {
      const form = new FormData();
      form.append("file", fileObj, rawName);
      if (displayName) form.append("display_name", displayName);
      const r = await fetch("/api/replay-studio/tts/voice-packs/import", { method: "POST", body: form });
      const rawText = await r.text();
      let d = null;
      try { d = rawText ? JSON.parse(rawText) : null; } catch (_e) { d = null; }
      if (!r.ok || !d || d.ok === false) {
        reply(false, { error: (d && d.error) || `声音包导入失败 (HTTP ${r.status})` });
      } else {
        reply(true, { payload: d });
      }
    } catch (err) {
      const errCode = (err && err.name) ? String(err.name).replace(/[^A-Za-z0-9_]/g, "").slice(0, 32) : "FetchError";
      reply(false, { error: `声音包上传通信失败（${errCode}），请重试或手动拷入目录` });
    }
  } else if (action === "replay_studio_download_mp4" && extId === "replay_studio") {
    const fname = String(msg.filename || "").trim();
    if (!/^[a-zA-Z0-9\u4e00-\u9fff_.-]{1,120}\.(mp4|zip)$/i.test(fname)) {
      reply(false, { error: "非法的导出文件名（仅允许 .mp4 或 .zip）" });
      return;
    }
    try {
      const a = document.createElement("a");
      a.href = `/api/replay-studio/export/download/${encodeURIComponent(fname)}`;
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      const isZip = fname.toLowerCase().endsWith(".zip");
      showToast(isZip ? `已开始下载剪辑工程包：${fname}` : `已开始下载 MP4 成片：${fname}`);
      reply(true, { payload: { filename: fname } });
    } catch (err) {
      reply(false, { error: "下载导出文件失败，请稍后重试" });
    }
  } else {
    reply(false, { error: "Unsupported sandbox action" });
  }
});

(function initExtensionDropZone() {
  const _bindDropZone = () => {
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
  };
  if (document.readyState === "loading") window.addEventListener("DOMContentLoaded", _bindDropZone); else _bindDropZone();
})();
