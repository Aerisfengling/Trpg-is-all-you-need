/* ===========================================================================
 * [独立按需房间 · ROOM ABOUT] 关于与系统维护栏：1:1 图标交互裁剪画布、图标库、防爬保密社区通道与系统日志
 * 首屏启动时不加载裁剪画布与关于面板，点击「关于」「反馈」或换图标时按需点亮
 * =========================================================================== */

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

let _COMM_GROUP_REMASK_TIMER = null;

async function openCommunityPortalModal() {
  const modal = document.getElementById("communityPortalModal");
  if (!modal) return;
  const hint = document.getElementById("commPortalStatusHint");
  if (hint) {
    hint.style.display = "none";
    hint.textContent = "";
  }
  const box = document.getElementById("commGroupMaskedBox");
  if (box && !box.dataset.unlocked) {
    box.textContent = "群号保密中（点击右侧按钮复制）";
    box.style.color = "var(--text-primary)";
  }
  modal.classList.add("open");
  try {
    const r = await fetch("/api/app/community-portal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "meta", human_gesture: true }),
    });
    const d = await r.json();
    if (d.ok && d.masked_group && box && !box.dataset.unlocked) {
      box.textContent = `官方群：${d.masked_group}（点击复制解锁）`;
    }
  } catch (_e) {}
}

function closeCommunityPortalModal() {
  document.getElementById("communityPortalModal")?.classList.remove("open");
  if (_COMM_GROUP_REMASK_TIMER) {
    clearTimeout(_COMM_GROUP_REMASK_TIMER);
    _COMM_GROUP_REMASK_TIMER = null;
  }
  const box = document.getElementById("commGroupMaskedBox");
  if (box) {
    delete box.dataset.unlocked;
    box.textContent = "群号已重新隐藏保护";
    box.style.color = "var(--text-primary)";
  }
}

function _setCommPortalHint(msg, isError = false) {
  const hint = document.getElementById("commPortalStatusHint");
  if (!hint) return;
  hint.style.display = "block";
  hint.style.background = isError ? "rgba(239, 68, 68, 0.10)" : "var(--qq-blue-soft)";
  hint.style.color = isError ? "var(--red)" : "var(--qq-blue)";
  hint.textContent = msg;
}

async function unlockAndCopyOfficialGroup(wakeQq = false) {
  try {
    const r = await fetch("/api/app/community-portal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "unlock_qq_group", wake_qq: Boolean(wakeQq), human_gesture: true }),
    });
    const d = await r.json();
    if (!d.ok) {
      _setCommPortalHint(d.error || "解锁群号失败", true);
      showToast(d.error || "操作受限，请稍后再试");
      return;
    }
    const gid = String(d.group_code || "");
    if (gid) {
      try { await navigator.clipboard.writeText(gid); } catch (_e) {}
    }
    const box = document.getElementById("commGroupMaskedBox");
    if (box) {
      box.dataset.unlocked = "1";
      box.textContent = `✓ 已复制群号：${gid}`;
      box.style.color = "var(--qq-blue)";
      if (_COMM_GROUP_REMASK_TIMER) clearTimeout(_COMM_GROUP_REMASK_TIMER);
      _COMM_GROUP_REMASK_TIMER = setTimeout(() => {
        delete box.dataset.unlocked;
        box.textContent = `官方群：${d.masked_group || "已隐藏保护"}（点击复制解锁）`;
        box.style.color = "var(--text-primary)";
      }, (Number(d.auto_hide_seconds) || 15) * 1000);
    }
    const tip = wakeQq
      ? "✓ 已复制官方 QQ 群号并尝试拉起 QQ（也可直接在 QQ 搜索框粘贴加群）"
      : "✓ 官方 QQ 群号已复制到剪贴板，去 QQ 搜索框 Ctrl+V 即可加群！";
    _setCommPortalHint(tip, false);
    showToast(tip);
  } catch (err) {
    _setCommPortalHint("请求异常：" + err.message, true);
  }
}

async function triggerProtectedCommunityOpen(actionName) {
  const btnId = actionName === "open_feedback_form" ? "btnOpenProtectedForm" : "btnOpenProtectedBoard";
  const btn = document.getElementById(btnId);
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/app/community-portal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: actionName, human_gesture: true }),
    });
    const d = await r.json();
    if (!d.ok) {
      _setCommPortalHint(d.error || "唤起失败", true);
      showToast(d.error || "安全防刷冷却中，请稍候再点");
      return;
    }
    _setCommPortalHint("✓ " + (d.message || "已在默认浏览器中安全打开"), false);
    showToast(d.message || "已在默认浏览器安全打开");
  } catch (err) {
    _setCommPortalHint("唤起异常：" + err.message, true);
  } finally {
    setTimeout(() => { if (btn) btn.disabled = false; }, 2600);
  }
}

async function copySanitizedDiagForFeedback() {
  try {
    const r = await fetch("/api/app/community-portal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "diagnostic_summary", human_gesture: true }),
    });
    const d = await r.json();
    if (!d.ok || !d.diagnostic_text) {
      showToast(d.error || "生成排错摘要失败");
      return;
    }
    await navigator.clipboard.writeText(d.diagnostic_text);
    _setCommPortalHint("✓ 已复制脱敏排错摘要（个人用户名与号码均已自动抹除），打开反馈表后直接粘贴即可！", false);
    showToast("🩺 已复制脱敏排错摘要！");
  } catch (err) {
    showToast("复制失败：" + err.message);
  }
}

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


STUDIO_BUS.markRoomReady('about');
