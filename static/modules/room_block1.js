/* ===========================================================================
 * [独立按需房间 · ROOM BLOCK 1] 板块一：QQ 会话提取、合并转发、血条、图廊与 48h 定时同步
 * 由 `STUDIO_BUS.ensureRoomLoaded('block1')` 按需加载并通过传话总线与主底座协同
 * =========================================================================== */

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
  const reqSeq = (STATE._qqGroupsReqSeq = (STATE._qqGroupsReqSeq || 0) + 1);
  if (STATE._qqGroupsAbort) {
    try { STATE._qqGroupsAbort.abort(); } catch (_e) {}
  }
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  STATE._qqGroupsAbort = ac;
  let timedOut = false;
  const timeoutId = ac ? setTimeout(() => {
    if (reqSeq === STATE._qqGroupsReqSeq) {
      timedOut = true;
      try { ac.abort(); } catch (_e) {}
    }
  }, 20000) : null;
  if (forceRefresh) {
    if (STATE._failedAvatarIds) STATE._failedAvatarIds.clear();
  }
  if (box && (!STATE.allGroups.length || forceRefresh)) {
    box.innerHTML = `<div style="padding:16px;color:var(--text-muted);text-align:center;">正在读取会话列表…</div>`;
  }
  try {
    const refParam = forceRefresh ? "&refresh=1" : "";
    const r = await fetch(
      `/api/qq/groups?type=${encodeURIComponent(STATE.b1ChatType)}&limit=200&q=${encodeURIComponent(q)}${refParam}`,
      ac ? { signal: ac.signal } : undefined
    );
    const d = await r.json();
    if (reqSeq !== STATE._qqGroupsReqSeq) return;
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
    renderGroupList();
    renderSelectedChatsCapsuleBar();
  } catch (e) {
    if (reqSeq !== STATE._qqGroupsReqSeq) return;
    if (timedOut) {
      if (box) box.innerHTML = `<div style="padding:16px;color:var(--amber);text-align:center;line-height:1.7;">读取会话列表超时（后台可能正忙）<br/><button type="button" class="btn-mini" style="margin-top:8px;" onclick="loadQQGroups(undefined, true)">🔄 点此重试</button></div>`;
      return;
    }
    if (e && e.name === "AbortError") return;
    if (box) box.innerHTML = `<div style="padding:16px;color:var(--red);text-align:center;line-height:1.7;">读取会话列表失败<br/><button type="button" class="btn-mini" style="margin-top:8px;" onclick="loadQQGroups(undefined, true)">🔄 点此重试</button></div>`;
  } finally {
    if (timeoutId !== null) clearTimeout(timeoutId);
    if (ac && STATE._qqGroupsAbort === ac) STATE._qqGroupsAbort = null;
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
  if (el) el.classList.add("active");
  const sEl = document.getElementById("b1StartTime");
  const eEl = document.getElementById("b1EndTime");
  if (sEl) sEl.value = "";
  if (eEl) eEl.value = "";
}

function onManualDateInput() {
  const sVal = (document.getElementById("b1StartTime")?.value || "").trim();
  const eVal = (document.getElementById("b1EndTime")?.value || "").trim();
  if (sVal || eVal) {
    STATE.selectedPeriod = "";
    document.querySelectorAll("#periodChips .t-pill").forEach(c => c.classList.remove("active"));
  }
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
  const rawLimStr = String(document.getElementById("b1Limit").value || "").trim();
  const parsedLim = rawLimStr ? parseInt(rawLimStr, 10) : 0;
  const startTime = (document.getElementById("b1StartTime")?.value || "").trim();
  const endTime = (document.getElementById("b1EndTime")?.value || "").trim();
  const effectivePeriod = (startTime || endTime) ? "" : (STATE.selectedPeriod || "");
  const defaultLimit = effectivePeriod === "recent" ? 500 : 50000;
  const safeLim = (rawLimStr && Number.isFinite(parsedLim) && parsedLim > 0) ? parsedLim : defaultLimit;
  const isLargeBatch = (effectivePeriod === "all" || (!effectivePeriod && !startTime && !endTime)) && safeLim > 5000;
  btn.disabled = true;
  btn.textContent = isLargeBatch ? "大批量提取中..." : "提取中...";

  const ctrl = new AbortController();
  const timeoutId = setTimeout(() => ctrl.abort(), 240000);
  try {
    const r = await fetch("/api/qq/fetch-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ctrl.signal,
      body: JSON.stringify({
        chats: Array.from(STATE.selectedChats),
        period: STATE.selectedPeriod,
        start_time: startTime,
        end_time: endTime,
        limit: safeLim,
        auto_slice_log: document.getElementById("b1AutoSlice").checked,
      }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("提取失败：" + d.error);
      return;
    }
    applyFetchedSession(d, true);
    if (d.capped_notice) {
      showToast(d.capped_notice, 5000);
    }
  } catch (e) {
    if (e && e.name === "AbortError") {
      showToast("提取超时（已自动中止），建议配合日期范围分段提取或缩小条数重试");
    } else {
      showToast("请求失败：" + e.message);
    }
  } finally {
    clearTimeout(timeoutId);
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
function _resolveSessionBookmarkInfo(sess) {
  if (!sess) return { cid: "", bm: null };
  const cid = String(sess.chat_id || "");
  const exactMeta = STATE.selectedChatMetaMap.get(cid);
  if (exactMeta && exactMeta.bookmark && exactMeta.bookmark.msg_id) {
    return { cid, bm: exactMeta.bookmark };
  }
  if (cid.includes(",")) {
    for (const subId of cid.split(",").map(s => s.trim()).filter(Boolean)) {
      const subMeta = STATE.selectedChatMetaMap.get(subId);
      if (subMeta && subMeta.bookmark && subMeta.bookmark.msg_id) {
        return { cid: subId, bm: subMeta.bookmark };
      }
    }
  }
  if (sess.bookmark && sess.bookmark.msg_id) {
    return { cid: String(sess.bookmark_chat_id || cid), bm: sess.bookmark };
  }
  return { cid, bm: null };
}

function renderB1BookmarkBanner() {
  const bar = document.getElementById("b1BookmarkBanner");
  if (!bar) return;
  const sess = STATE.activeSession;
  if (!sess) {
    bar.style.display = "none";
    return;
  }
  const { cid: bmCid, bm } = _resolveSessionBookmarkInfo(sess);
  if (!bm || !bm.msg_id) {
    bar.style.display = "none";
    return;
  }
  const bmTime = bm.msg_time || bm.time || "";
  const bmSender = bm.sender_name || bm.sender || "";
  bar.style.display = "flex";
  bar.innerHTML = `
    <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
      <b>📍 带团进度书签：</b>
      <span style="color:var(--text-secondary);">[${escHtml(bmTime)}] ${escHtml(bmSender)}：${escHtml(bm.preview || "")}</span>
    </div>
    <div style="display:flex;gap:6px;flex-shrink:0;">
      <button type="button" class="btn-action" style="height:24px;padding:0 9px;font-size:11.5px;" data-bm-mid="${escHtml(String(bm.msg_id))}" onclick="scrollToBookmarkedMsg(this.dataset.bmMid)">定位到书签</button>
      <button type="button" class="btn-ghost" style="height:24px;padding:0 6px;font-size:11.5px;" data-bm-cid="${escHtml(bmCid)}" onclick="clearChatBookmark(this.dataset.bmCid)">清除</button>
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
    if (STATE.activeSession && (!STATE.activeSession.bookmark_chat_id || String(STATE.activeSession.bookmark_chat_id) === String(chatId) || String(STATE.activeSession.chat_id) === String(chatId))) {
      STATE.activeSession.bookmark = null;
    }
    document.querySelectorAll(".nt-msg-item.bookmarked-msg").forEach(x => x.classList.remove("bookmarked-msg"));
    renderB1BookmarkBanner();
    showToast("已清除进度书签");
  }
}

function applyFetchedSession(d, toastIt) {
  flushPendingChatBubblesSync();
  if (!STATE._failedAvatarIds) STATE._failedAvatarIds = new Set();
  if (d && typeof d === "object") {
    d._clientFetchSeq = (STATE._clientFetchSeq = (STATE._clientFetchSeq || 0) + 1);
  }
  STATE.activeSession = d;
  STATE.selectedGalleryPaths.clear();
  if (typeof window.markRoomCacheDirty === "function") {
    window.markRoomCacheDirty("block2");
  }
  const b2Frame = document.getElementById("b2PreviewFrame");
  if (b2Frame) {
    b2Frame.srcdoc = "";
  }
  document.getElementById("b1HeaderTitle").textContent = d.chat_name;
  document.getElementById("b1HeaderSub").textContent =
    `${d.period_label} · 共 ${d.total_messages} 条消息 · ${(d.character_states || []).length} 名角色血条 · ${(d.status_changes || []).length} 次状态变更`;
  document.getElementById("b1ImgCount").textContent = (d.unique_images || []).length;

  const curBmId = String(_resolveSessionBookmarkInfo(d).bm?.msg_id || "");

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

  if (STUDIO_BUS.isRoomLoaded("block4") && typeof loadLogMountOptions === "function") {
    loadLogMountOptions();
  }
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
      await switchBlock("block3");
      if (STATE.currentDocIsRichHtml || STATE.currentDocReadOnly) {
        showToast(`已存入素材库：${saved[0].asset_rel}（请先打开一篇 Markdown 文档再插入）`);
        return;
      }
      const mdLines = saved.map(s => `![跑团群图](${s.md_href || s.asset_rel})`).join("\n");
      insertRawTextIntoB3Editor("\n" + mdLines + "\n");
      showToast(`📝 已存入世界书素材库并插入当前写作文档！`);
    } else {
      showToast(`📁 已将 ${saved.length} 张群图永久存入 workspace/assets/ 素材库！`);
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
  if (STATE._b1ExportingLock) return;
  if (!STATE.activeSession) { showToast("请先提取群聊记录"); return; }
  STATE._b1ExportingLock = true;
  const exportBtns = Array.from(document.querySelectorAll('#block1 button[onclick*="exportBaseLog"]'));
  exportBtns.forEach(b => { b.disabled = true; });
  try {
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
    } else {
      showToast("导出失败：" + (d.error || "未知原因"), 3800);
    }
  } catch (err) {
    showToast("导出失败：" + (err?.message || "网络异常"), 3800);
  } finally {
    STATE._b1ExportingLock = false;
    exportBtns.forEach(b => { b.disabled = false; });
  }
}

let _b1MembersCache = [];
const _b1SelectedMemberUins = new Set();

async function openB1ExportMembersModal() {
  if (!STATE.activeSession) {
    showToast("请先提取群聊记录");
    return;
  }
  const modal = document.getElementById("b1ExportMembersModal");
  if (!modal) return;
  const listBox = document.getElementById("b1MembersChecklist");
  if (listBox) listBox.innerHTML = `<div style="padding:14px;text-align:center;color:var(--text-muted);font-size:12.5px;">正在按 QQ 号聚合发言成员...</div>`;
  modal.classList.add("open");
  _b1SelectedMemberUins.clear();
  const sIn = document.getElementById("b1MemberSearchInput");
  if (sIn) sIn.value = "";
  const fIn = document.getElementById("b1MemberExportFileName");
  if (fIn) fIn.value = "";

  try {
    const r = await fetch("/api/qq/session-members");
    const d = await r.json();
    if (!d.ok) {
      showToast("读取成员列表失败：" + (d.error || "未知错误"));
      closeB1ExportMembersModal();
      return;
    }
    _b1MembersCache = d.members || [];
    renderB1ExportMembersList();
  } catch (e) {
    showToast("读取成员列表失败：" + e.message);
    closeB1ExportMembersModal();
  }
}

function closeB1ExportMembersModal() {
  const modal = document.getElementById("b1ExportMembersModal");
  if (modal) modal.classList.remove("open");
}

function _getFilteredB1Members() {
  const q = String(document.getElementById("b1MemberSearchInput")?.value || "").trim().toLowerCase();
  if (!q) return _b1MembersCache;
  return _b1MembersCache.filter(m =>
    String(m.uin || "").toLowerCase().includes(q) ||
    (m.names || []).some(nm => String(nm).toLowerCase().includes(q))
  );
}

function _updateB1MemberSummary() {
  const el = document.getElementById("b1MemberSelectedSummary");
  if (!el) return;
  let totalMsgs = 0;
  _b1MembersCache.forEach(m => {
    if (_b1SelectedMemberUins.has(m.uin)) totalMsgs += Number(m.count || 0);
  });
  el.textContent = `已选 ${_b1SelectedMemberUins.size} 位成员（共 ${totalMsgs} 条发言）`;
}

function toggleB1MemberSelection(uin, checked) {
  if (checked) _b1SelectedMemberUins.add(uin);
  else _b1SelectedMemberUins.delete(uin);
  _updateB1MemberSummary();
}

function selectAllB1Members(checked) {
  const items = _getFilteredB1Members();
  items.forEach(m => {
    if (checked) _b1SelectedMemberUins.add(m.uin);
    else _b1SelectedMemberUins.delete(m.uin);
  });
  renderB1ExportMembersList();
}

function renderB1ExportMembersList() {
  const box = document.getElementById("b1MembersChecklist");
  if (!box) return;
  const items = _getFilteredB1Members();
  if (!items.length) {
    box.innerHTML = `<div style="padding:14px;text-align:center;color:var(--text-muted);font-size:12.5px;">未匹配到符合条件的成员</div>`;
    _updateB1MemberSummary();
    return;
  }
  box.innerHTML = items.map(m => {
    const ck = _b1SelectedMemberUins.has(m.uin) ? "checked" : "";
    const aliases = (m.names || [m.primary_name]).join(" / ");
    return `
      <label style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:6px 6px;border-bottom:1px solid var(--border);cursor:pointer;font-size:12.5px;">
        <span style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1;">
          <input type="checkbox" ${ck} data-muin="${escHtml(m.uin)}" onchange="toggleB1MemberSelection(this.dataset.muin, this.checked)" style="margin-top:3px;flex-shrink:0;" />
          <span style="min-width:0;overflow-wrap:anywhere;">
            <strong style="color:var(--text-primary);">${escHtml(aliases)}</strong>
            <span style="display:block;font-size:11.5px;color:var(--text-muted);">QQ: ${escHtml(m.uin)}</span>
          </span>
        </span>
        <span style="flex-shrink:0;font-size:11.5px;font-weight:700;color:var(--qq-blue);padding-top:2px;">${Number(m.count || 0)} 条</span>
      </label>`;
  }).join("");
  _updateB1MemberSummary();
}

async function confirmB1ExportMembers() {
  if (_b1SelectedMemberUins.size === 0) {
    showToast("请至少勾选一位成员");
    return;
  }
  const btn = document.getElementById("b1MemberExportConfirmBtn");
  if (btn) { btn.disabled = true; btn.textContent = "导出中..."; }
  try {
    const r = await fetch("/api/qq/export-by-members", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        uins: Array.from(_b1SelectedMemberUins),
        include_quoted: document.getElementById("b1MemberIncludeQuoted")?.checked !== false,
        include_qq_uin: document.getElementById("b1MemberIncludeUin")?.checked !== false,
        file_name: document.getElementById("b1MemberExportFileName")?.value?.trim() || "",
      }),
    });
    const d = await r.json();
    if (!d.ok) {
      showToast("导出失败：" + (d.error || "未知错误"));
      return;
    }
    STATE.lastExportedRelPath = d.rel_path;
    const copyBtn = document.getElementById("b1CopyExportBtn");
    if (copyBtn) copyBtn.style.display = "inline-flex";
    closeB1ExportMembersModal();
    showToast(`👤 已导出 ${d.member_count} 位成员共 ${d.message_count} 条专属发言至 ${d.rel_path}`, 4800);
    await Promise.all([loadWorkspaceTree(), loadLogMountOptions()]);
  } catch (e) {
    showToast("导出请求失败：" + e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "导出专属 .md"; }
  }
}


STUDIO_BUS.markRoomReady('block1');
