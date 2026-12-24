/* ===========================================================================
 * [独立按需房间 · ROOM SETTINGS & DICE] 全局设置弹窗 + 暗骰浮窗 + AI 润色 + 环境医生
 * 由 STUDIO_BUS 按需加载
 * =========================================================================== */

// ==================== Global Studio Settings (`⚙ 设置`: Theme, Font Scale, Auto-Save, Tray, Backup, Custom Keywords) ====================
const _DEFAULT_STAT_KW = "HP, MP, SAN, IP, FP, PD, MD, AC, DC, STA, 生命, 体力, 魔力, 理智, 护甲, 精神, 灵力, 污染度, 压力, 希望, 恐惧";
const _DEFAULT_DICE_KW = "大成功, 大失败, 极难成功, 困难成功, 成功, 失败, 检定, 豁免, 先攻, 暗骰, Critical, Fumble, Hope, Fear";

function applyStudioSettingsToUI(st) {
  const prevTheme = document.documentElement.getAttribute("data-theme") || "";
  const prevFontScale = document.documentElement.getAttribute("data-font-scale") || "";
  const prevAutoSave = STATE._appliedAutoSaveMinutes;
  const next = {
    auto_save_minutes: st.auto_save_minutes !== undefined ? Number(st.auto_save_minutes) : 2,
    close_to_minimize: Boolean(st.close_to_minimize),
    minimize_to_tray: Boolean(st.minimize_to_tray),
    theme_mode: st.theme_mode || "light",
    font_scale: st.font_scale || "normal",
    stat_keywords: st.stat_keywords !== undefined ? String(st.stat_keywords) : _DEFAULT_STAT_KW,
    dice_keywords: st.dice_keywords !== undefined ? String(st.dice_keywords) : _DEFAULT_DICE_KW,
  };
  STATE.studioSettings = next;

  const themeChanged = prevTheme !== next.theme_mode;
  const fontScaleChanged = prevFontScale !== next.font_scale;
  const autoSaveChanged = prevAutoSave !== next.auto_save_minutes;

  if (themeChanged) {
    document.documentElement.setAttribute("data-theme", next.theme_mode);
  }
  if (fontScaleChanged) {
    document.documentElement.setAttribute("data-font-scale", next.font_scale);
  }

  document.querySelectorAll("#settingsThemeGrid .theme-card").forEach(b => {
    const active = b.dataset.tmode === next.theme_mode;
    if (b.classList.contains("active") !== active) b.classList.toggle("active", active);
  });
  document.querySelectorAll("#settingsFontScalePills .as-pill").forEach(b => {
    const active = b.dataset.fscale === next.font_scale;
    if (b.classList.contains("active") !== active) b.classList.toggle("active", active);
  });
  document.querySelectorAll("#settingsAutoSavePills .as-pill").forEach(b => {
    const active = Number(b.dataset.asmin) === next.auto_save_minutes;
    if (b.classList.contains("active") !== active) b.classList.toggle("active", active);
  });
  const ck = document.getElementById("cfgCloseToMinimize");
  if (ck && ck.checked !== next.close_to_minimize) ck.checked = next.close_to_minimize;
  const ckTray = document.getElementById("cfgMinimizeToTray");
  if (ckTray && ckTray.checked !== next.minimize_to_tray) ckTray.checked = next.minimize_to_tray;
  const skEl = document.getElementById("cfgStatKeywords");
  if (skEl && skEl.value !== next.stat_keywords) skEl.value = next.stat_keywords;
  const dkEl = document.getElementById("cfgDiceKeywords");
  if (dkEl && dkEl.value !== next.dice_keywords) dkEl.value = next.dice_keywords;

  if (autoSaveChanged) {
    STATE._appliedAutoSaveMinutes = next.auto_save_minutes;
    restartAutoSaveTimer();
  }
  if (themeChanged) {
    if (prevTheme) {
      if (typeof window.markRoomCacheDirty === "function") window.markRoomCacheDirty("block2");
      const b2Active = document.getElementById("block2")?.classList.contains("active");
      if (b2Active && STATE.activeSession && typeof refreshB2Preview === "function") {
        refreshB2Preview();
      }
    }
    if (typeof notifyActiveExtensionThemeChanged === "function") {
      notifyActiveExtensionThemeChanged(next.theme_mode);
    }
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
  if (document.getElementById("settingsExtensionBayDetails")?.open) {
    loadExtensionsAndOptionalFeatures({ force: false });
  }
}

function closeStudioSettingsModal() {
  document.getElementById("studioSettingsModal")?.classList.remove("open");
}

async function selectStudioTheme(mode) {
  STATE.studioSettings.theme_mode = mode;
  applyStudioSettingsToUI(STATE.studioSettings);
  await saveStudioSettingsImmediate();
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
    if (r.ok && d && d.ok) {
      applyStudioSettingsToUI(d);
      if (toastKeywords) showToast("✓ 自定义规则属性词与检定关键词已保存生效！");
    } else {
      showToast("保存设置失败：" + ((d && d.error) || `HTTP ${r.status}`), 3800);
    }
  } catch (err) {
    showToast("保存设置失败：" + (err?.message || "网络异常"), 3800);
  }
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
  if (typeof loadExtensionsAndOptionalFeatures === "function") refreshTasks.push(loadExtensionsAndOptionalFeatures({ force: true }));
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

  const _bindDiceDrag = () => {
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
  };
  if (document.readyState === "loading") {
    window.addEventListener("DOMContentLoaded", _bindDiceDrag);
  } else {
    _bindDiceDrag();
  }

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
  const inp = document.getElementById("gmCustomDiceExpr");
  const expr = (inp?.value || "").trim();
  if (!expr) {
    showToast("请输入骰子表达式，例如：1d20、1d100、2d20kh1+5");
    inp?.focus();
    return;
  }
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
