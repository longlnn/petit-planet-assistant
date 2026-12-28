const state = {
  status: null,
  config: null,
  companion: null,
  flowers: null,
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.message || `HTTP ${res.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("vi-VN", { hour12: false });
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}g ${String(m).padStart(2, "0")}p ${String(r).padStart(2, "0")}s`;
  return `${m}p ${String(r).padStart(2, "0")}s`;
}

// ---------- Theme (Dark / Light Desktop Mode) ----------
function applyTheme(theme) {
  const mode = theme === "light" ? "light" : "dark";
  if (mode === "light") {
    document.documentElement.setAttribute("data-theme", "light");
  } else {
    document.documentElement.removeAttribute("data-theme");
  }
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) btn.textContent = mode === "light" ? "🌙 Giao diện Tối" : "☀️ Giao diện Sáng";
  try {
    localStorage.setItem("pp_theme", mode);
  } catch (_) {}
}

function toggleTheme() {
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  applyTheme(isLight ? "dark" : "light");
}

try {
  applyTheme(localStorage.getItem("pp_theme") || "dark");
} catch (_) {}

// ---------- Tabs ----------
function switchMainTab(tabName) {
  const targetBtn = document.querySelector(`.tab[data-tab="${tabName}"]`);
  const targetPanel = document.getElementById(`tab-${tabName}`);
  if (!targetBtn || !targetPanel) return;
  document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
  targetBtn.classList.add("active");
  targetPanel.classList.add("active");
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchMainTab(btn.dataset.tab));
});

function switchLogTab(which) {
  const showLogs = which !== "actions";
  document.getElementById("live-logs").classList.toggle("hidden", !showLogs);
  document.getElementById("recent-actions").classList.toggle("hidden", showLogs);
  document.getElementById("subtab-logs").classList.toggle("active", showLogs);
  document.getElementById("subtab-actions").classList.toggle("active", !showLogs);
}

// ---------- Topbar controls ----------
document.getElementById("btn-emergency-stop").addEventListener("click", async () => {
  try {
    const data = await api("/api/bot/stop", {
      method: "POST",
      body: JSON.stringify({ emergency: true }),
    });
    renderStatus(data);
    showToast("ĐÃ DỪNG KHẨN CẤP và nhả toàn bộ phím/chuột!");
  } catch (err) {
    showToast("Lỗi dừng khẩn cấp: " + err.message);
  }
});

document.getElementById("btn-shutdown").addEventListener("click", async () => {
  if (!confirm("Tắt hoàn toàn Petit Planet Assistant (đóng cửa sổ app, tắt HUD và End Task mọi tiến trình nền)?")) return;
  try {
    if (window.__pollTimer) clearInterval(window.__pollTimer);
    if (window.__countdownTimer) clearInterval(window.__countdownTimer);
    await api("/api/system/shutdown", { method: "POST", body: "{}" });
    document.getElementById("status-pill").textContent = "Đã tắt hoàn toàn";
    document.getElementById("status-pill").className = "pill pill-muted";
    const statusMsg = document.getElementById("status-message");
    if (statusMsg) {
      statusMsg.textContent = "Đã tắt toàn bộ ứng dụng, HUD và tiến trình nền. Cửa sổ sẽ tự đóng ngay...";
    }
    showToast("Đã tắt hoàn toàn ứng dụng!");
    setTimeout(() => {
      try {
        window.close();
        window.open("", "_self");
        window.close();
      } catch (_) {}
    }, 120);
  } catch (err) {
    showToast("Lỗi khi tắt trợ lý: " + err.message);
  }
});

window.addEventListener("keydown", (e) => {
  if (hotkeyCaptureTarget) return;
  const stopKey = String(state.config?.safety?.emergency_stop_key || "F12").toLowerCase();
  if (String(e.key || "").toLowerCase() === stopKey) {
    document.getElementById("btn-emergency-stop")?.click();
  }
});

// ---------- Custom Hotkeys Tab (Click-to-Capture + Live Reload) ----------
const HOTKEY_OPTIONS = [
  ["F1", "Phím F1"],
  ["F2", "Phím F2"],
  ["F3", "Phím F3"],
  ["F4", "Phím F4"],
  ["F5", "Phím F5"],
  ["F6", "Phím F6"],
  ["F7", "Phím F7"],
  ["F8", "Phím F8"],
  ["F9", "Phím F9"],
  ["F10", "Phím F10"],
  ["F11", "Phím F11"],
  ["F12", "Phím F12"],
  ["mouse_x1", "Mouse4 (Nút hông lùi)"],
  ["mouse_x2", "Mouse5 (Nút hông tiến)"],
  ["mouse_middle", "Chuột giữa (Middle)"],
  ["Insert", "Phím Insert"],
  ["Home", "Phím Home"],
  ["End", "Phím End"],
  ["PageUp", "Phím PageUp"],
  ["PageDown", "Phím PageDown"],
  ["Pause", "Phím Pause"],
  ["PrintScreen", "Phím PrintScreen"],
  ["Numpad0", "Numpad 0"],
  ["Numpad1", "Numpad 1"],
  ["Numpad2", "Numpad 2"],
  ["Numpad3", "Numpad 3"],
  ["Numpad4", "Numpad 4"],
  ["Numpad5", "Numpad 5"],
  ["Numpad6", "Numpad 6"],
  ["Numpad7", "Numpad 7"],
  ["Numpad8", "Numpad 8"],
  ["Numpad9", "Numpad 9"],
];

let hotkeyCaptureTarget = null;

function _prettyHotkeyLabel(keyVal) {
  const k = String(keyVal || "").trim();
  const low = k.toLowerCase();
  if (low === "mouse_x1") return "Mouse4";
  if (low === "mouse_x2") return "Mouse5";
  if (low === "mouse_middle") return "Middle";
  return k.toUpperCase();
}

function _ensureSelectHasValue(sel, val) {
  if (!sel || !val) return;
  const v = String(val).trim();
  const found = Array.from(sel.options).some((o) => o.value.toLowerCase() === v.toLowerCase());
  if (!found) {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = `Phím ${v.toUpperCase()}`;
    sel.appendChild(opt);
  }
  const exact = Array.from(sel.options).find((o) => o.value.toLowerCase() === v.toLowerCase());
  if (exact) sel.value = exact.value;
}

function initHotkeySelectors() {
  document.querySelectorAll(".hk-select").forEach((sel) => {
    if (sel.options.length > 0) return;
    sel.innerHTML = HOTKEY_OPTIONS.map(
      ([val, lbl]) => `<option value="${escapeHtml(val)}">${escapeHtml(lbl)}</option>`
    ).join("");
  });
}

function _syncHotkeyLabels(hotkeys) {
  const hk = hotkeys || {};
  const toggleK = _prettyHotkeyLabel(hk.toggle || state.config?.safety?.toggle_hotkey || "F9");
  const switchK = _prettyHotkeyLabel(hk.switch || state.config?.safety?.switch_task_hotkey || "F7");
  const stopK = _prettyHotkeyLabel(hk.stop || state.config?.safety?.emergency_stop_key || "F12");

  const startEl = document.getElementById("btn-start-hk");
  if (startEl) startEl.textContent = toggleK;
  const stopEl = document.getElementById("btn-stop-hk");
  if (stopEl) stopEl.textContent = stopK;
  const swEl = document.getElementById("lbl-switch-key");
  if (swEl) swEl.textContent = switchK;
  const badge = document.getElementById("f7-count-badge");
  if (badge) {
    const curTxt = badge.textContent || "";
    const m = curTxt.match(/(\d+\/\d+\s*mục)/);
    if (m) badge.textContent = `${switchK}: ${m[1]}`;
  }
}

function syncHotkeyControls(cfg) {
  initHotkeySelectors();
  const sf = cfg?.safety || {};
  const kb = cfg?.keybinds || {};
  const ae = cfg?.auto_eat || {};
  _ensureSelectHasValue(document.getElementById("hk-toggle"), sf.toggle_hotkey || "F9");
  _ensureSelectHasValue(document.getElementById("hk-switch"), sf.switch_task_hotkey || "F7");
  _ensureSelectHasValue(document.getElementById("hk-resident"), sf.resident_hotkey || "mouse_x1");
  _ensureSelectHasValue(document.getElementById("hk-capture"), sf.capture_hotkey || "F10");
  _ensureSelectHasValue(document.getElementById("hk-stop"), sf.emergency_stop_key || "F12");
  if (document.getElementById("hk-interact")) {
    document.getElementById("hk-interact").value = kb.interact || "f";
  }
  if (document.getElementById("hk-food")) {
    document.getElementById("hk-food").value = ae.food_key || "z";
  }
  _syncHotkeyLabels({
    toggle: sf.toggle_hotkey || "F9",
    switch: sf.switch_task_hotkey || "F7",
    stop: sf.emergency_stop_key || "F12",
  });
}

function _stopHotkeyCapture() {
  hotkeyCaptureTarget = null;
  document.querySelectorAll(".hk-capture-btn").forEach((b) => {
    b.classList.remove("capturing");
    b.textContent = "🎯 Gán phím";
  });
  const banner = document.getElementById("hk-capture-banner");
  if (banner) banner.classList.add("hidden");
  window.removeEventListener("keydown", _onHotkeyKeydown, true);
  window.removeEventListener("mousedown", _onHotkeyMousedown, true);
}

function _normalizeCapturedKey(e) {
  const k = String(e.key || "");
  const code = String(e.code || "");
  if (/^F([1-9]|1[0-2])$/i.test(k)) return k.toUpperCase();
  if (/^Numpad[0-9]$/.test(code)) return code;
  if (["Insert", "Home", "End", "PageUp", "PageDown", "Pause", "PrintScreen", "Delete", "Tab", "Space"].includes(k)) {
    return k;
  }
  if (k === " ") return "space";
  if (/^[a-zA-Z0-9]$/.test(k)) return k.toLowerCase();
  return "";
}

function _applyCapturedKey(keyName) {
  const targetId = hotkeyCaptureTarget;
  _stopHotkeyCapture();
  if (!targetId || !keyName) return;
  const el = document.getElementById(targetId);
  if (!el) return;
  if (el.tagName === "SELECT") {
    _ensureSelectHasValue(el, keyName);
  } else {
    el.value = keyName.toLowerCase();
  }
  showToast(`🎯 Đã chọn phím ${_prettyHotkeyLabel(keyName)} — bấm "💾 Lưu phím tắt" để áp dụng ngay!`);
}

function _onHotkeyKeydown(e) {
  if (!hotkeyCaptureTarget) return;
  e.preventDefault();
  e.stopPropagation();
  if (e.key === "Escape") {
    _stopHotkeyCapture();
    showToast("Đã hủy gán phím.");
    return;
  }
  const norm = _normalizeCapturedKey(e);
  if (!norm) {
    showToast("Phím này chưa được hỗ trợ — hãy chọn phím F1–F12, chữ/số, Insert/Home/End hoặc nút hông chuột.");
    return;
  }
  _applyCapturedKey(norm);
}

function _onHotkeyMousedown(e) {
  if (!hotkeyCaptureTarget) return;
  // Ignore left-click on the capture button itself; capture Middle (1), Mouse4 (3), Mouse5 (4)
  let mouseKey = "";
  if (e.button === 1) mouseKey = "mouse_middle";
  else if (e.button === 3) mouseKey = "mouse_x1";
  else if (e.button === 4) mouseKey = "mouse_x2";
  if (!mouseKey) return;
  e.preventDefault();
  e.stopPropagation();
  _applyCapturedKey(mouseKey);
}

function startHotkeyCapture(targetInputId) {
  if (hotkeyCaptureTarget === targetInputId) {
    _stopHotkeyCapture();
    return;
  }
  _stopHotkeyCapture();
  hotkeyCaptureTarget = targetInputId;
  const btn = document.querySelector(`.hk-capture-btn[data-hk-target="${targetInputId}"]`);
  if (btn) {
    btn.classList.add("capturing");
    btn.textContent = "⏳ Bấm phím...";
  }
  const banner = document.getElementById("hk-capture-banner");
  if (banner) banner.classList.remove("hidden");
  window.addEventListener("keydown", _onHotkeyKeydown, true);
  window.addEventListener("mousedown", _onHotkeyMousedown, true);
}

async function saveHotkeysConfig() {
  _stopHotkeyCapture();
  const toggleK = (document.getElementById("hk-toggle")?.value || "F9").trim();
  const switchK = (document.getElementById("hk-switch")?.value || "F7").trim();
  const residentK = (document.getElementById("hk-resident")?.value || "mouse_x1").trim();
  const captureK = (document.getElementById("hk-capture")?.value || "F10").trim();
  const stopK = (document.getElementById("hk-stop")?.value || "F12").trim();
  const interactK = (document.getElementById("hk-interact")?.value || "f").trim().toLowerCase() || "f";
  const foodK = (document.getElementById("hk-food")?.value || "z").trim().toLowerCase() || "z";

  const globalList = [toggleK, switchK, residentK, captureK, stopK].map((k) => k.toLowerCase());
  if (new Set(globalList).size !== globalList.length) {
    showToast("⚠️ Có 2 chức năng đang dùng trùng cùng một phím tắt — hãy đổi phím khác nhau trước khi lưu!");
    return;
  }

  try {
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        safety: {
          toggle_hotkey: toggleK,
          switch_task_hotkey: switchK,
          resident_hotkey: residentK,
          capture_hotkey: captureK,
          emergency_stop_key: stopK,
        },
        keybinds: { interact: interactK },
        auto_eat: { food_key: foodK },
      }),
    });
    if (res && res.config) {
      state.config = res.config;
      syncHotkeyControls(res.config);
      if (document.getElementById("exp-hotkey")) {
        _ensureSelectHasValue(document.getElementById("exp-hotkey"), residentK);
      }
      if (document.getElementById("cfg-interact")) document.getElementById("cfg-interact").value = interactK;
      if (document.getElementById("ae-key")) document.getElementById("ae-key").value = foodK;
    }
    showToast(`✅ Đã lưu phím tắt! (Chạy: ${_prettyHotkeyLabel(toggleK)} · Đổi: ${_prettyHotkeyLabel(switchK)} · Dừng: ${_prettyHotkeyLabel(stopK)})`);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi lưu phím tắt: " + err.message);
  }
}

async function resetHotkeysDefault() {
  _stopHotkeyCapture();
  _ensureSelectHasValue(document.getElementById("hk-toggle"), "F9");
  _ensureSelectHasValue(document.getElementById("hk-switch"), "F7");
  _ensureSelectHasValue(document.getElementById("hk-resident"), "mouse_x1");
  _ensureSelectHasValue(document.getElementById("hk-capture"), "F10");
  _ensureSelectHasValue(document.getElementById("hk-stop"), "F12");
  if (document.getElementById("hk-interact")) document.getElementById("hk-interact").value = "f";
  if (document.getElementById("hk-food")) document.getElementById("hk-food").value = "z";
  await saveHotkeysConfig();
}

// ---------- Bot Control ----------
let selectedQuickTask = "fishing";

function highlightSelectedTask(taskName) {
  selectedQuickTask = taskName || "fishing";
  document.querySelectorAll(".mode-pill").forEach((btn) => {
    btn.classList.toggle("selected", btn.dataset.modePick === selectedQuickTask);
  });
  document.querySelectorAll(".task-card").forEach((card) => {
    card.classList.toggle("selected-card", card.dataset.task === selectedQuickTask);
  });
}

async function selectQuickTask(taskName) {
  highlightSelectedTask(taskName);
  try {
    const data = await api("/api/bot/select", {
      method: "POST",
      body: JSON.stringify({ task: taskName }),
    });
    renderStatus(data);
    showToast(`Đã chọn chế độ: ${taskName} — bấm ▶ BẮT ĐẦU hoặc nhấn F9 trong game!`);
  } catch (err) {
    showToast("Lỗi chọn chế độ: " + err.message);
  }
}

function syncHudTaskCheckboxes(hudTasks) {
  const chks = Array.from(document.querySelectorAll(".f7-pin-chk"));
  if (!chks.length) return;
  const activeSet = new Set(Array.isArray(hudTasks) && hudTasks.length ? hudTasks : chks.map((c) => c.value));
  let count = 0;
  chks.forEach((chk) => {
    const on = activeSet.has(chk.value);
    chk.checked = on;
    if (on) count += 1;
    const row = chk.closest(".mode-row");
    const pill = row ? row.querySelector(".mode-pill") : null;
    if (pill) pill.classList.toggle("f7-off", !on);
  });
  const badge = document.getElementById("f7-count-badge");
  const swKey = _prettyHotkeyLabel(state.config?.safety?.switch_task_hotkey || "F7");
  if (badge) badge.textContent = `${swKey}: ${count}/${chks.length} mục`;
}

async function saveHudTasks() {
  const chks = Array.from(document.querySelectorAll(".f7-pin-chk"));
  let selected = chks.filter((c) => c.checked).map((c) => c.value);
  if (!selected.length && chks.length) {
    // Keep at least 1 task selected so F7 always has a target
    chks[0].checked = true;
    selected = [chks[0].value];
    showToast("Cần giữ ít nhất 1 chế độ trong danh sách HUD / F7.");
  }
  syncHudTaskCheckboxes(selected);
  state._f7Saving = true;
  try {
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ feedback: { hud_tasks: selected } }),
    });
    if (res && res.config) state.config = res.config;
    showToast(`✅ Đã lưu danh sách HUD & F7 (${selected.length} mục).`);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi lưu danh sách HUD/F7: " + err.message);
  } finally {
    state._f7Saving = false;
  }
}

async function startSelectedTask() {
  if (selectedQuickTask === "fishing") return saveAndStartFishing();
  if (selectedQuickTask === "cooking") return saveAndStartCooking();
  if (selectedQuickTask === "explore_assist") return saveAndStartExplore();
  if (selectedQuickTask === "rhythm_dance") return saveAndStartRhythm();
  if (selectedQuickTask === "wood_chop") return saveAndStartWood();
  if (selectedQuickTask === "uno_auto") return saveAndStartUno();
  if (selectedQuickTask === "music_player") return saveAndStartMusic();
  return startTask(selectedQuickTask || "fishing");
}

async function startRoutine() {
  const checked = Array.from(document.querySelectorAll(".routine-chk:checked")).map((el) => el.value);
  if (!checked.length) {
    showToast("Hãy tích chọn ít nhất 1 hoạt động trong Chuỗi Việc Một Chạm!");
    return;
  }
  try {
    const data = await api("/api/bot/routine", {
      method: "POST",
      body: JSON.stringify({ tasks: checked }),
    });
    renderStatus(data);
    showToast(`🚀 Đã chạy Chuỗi Việc Một Chạm (${checked.length} bước): ${checked.join(" → ")}`);
  } catch (err) {
    showToast("Không thể chạy Chuỗi Việc: " + err.message);
  }
}

async function saveExploreConfig(silent = false) {
  try {
    const parseList = (str) =>
      String(str || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    const autoDialogue = document.getElementById("exp-auto-dialogue").checked;
    const pickupOcr = document.getElementById("exp-pickup-ocr").checked;
    const pickupAction = document.getElementById("exp-pickup-action")?.value || "hold_vacuum";
    const holdPickup = pickupAction !== "quick_tap";
    const holdMs = Math.max(400, Math.min(2500, Math.round(Number(document.getElementById("exp-hold-ms")?.value) || 1000)));
    const autoHook = document.getElementById("exp-auto-hook")?.checked !== false;
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        safety: {
          resident_hotkey: document.getElementById("exp-hotkey").value,
        },
        tasks: {
          explore_assist: {
            mode: document.getElementById("exp-mode").value,
            auto_pickup: document.getElementById("exp-auto-pickup").checked,
            pickup_all: document.getElementById("exp-pickup-all").checked,
            pickup_ocr_enabled: pickupOcr,
            pickup_action: pickupAction,
            hold_pickup_enabled: holdPickup,
            hold_pickup_ms: holdMs,
            auto_dialogue: autoDialogue,
            auto_hook_bite: autoHook,
            auto_eat_stamina: Boolean(document.getElementById("exp-auto-eat")?.checked),
            food_hotkey: document.getElementById("exp-food-key").value.trim() || "z",
            pickup_blacklist: parseList(document.getElementById("exp-blacklist").value),
            pickup_whitelist: parseList(document.getElementById("exp-whitelist").value),
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      showToast(`✅ Đã lưu cài đặt Thám hiểm (Tự qua thoại NPC: ${autoDialogue ? "BẬT" : "TẮT"})`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu cài đặt Thám hiểm: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartExplore() {
  try {
    await saveExploreConfig(true);
    await startTask("explore_assist");
  } catch (err) {
    showToast("Không thể bật Trợ lý Thám hiểm: " + err.message);
  }
}

// ---------- Rhythm Dance (Galactic Bazaar Beat & Boogie) Config & Inline Visual Zone Picker ----------
const RHYTHM_DEFAULTS_3 = {
  left: [0.365, 0.805, 0.052],
  up: [0.500, 0.775, 0.052],
  right: [0.635, 0.805, 0.052],
};
const RHYTHM_DEFAULTS_4 = {
  left: [0.340, 0.805, 0.048],
  up: [0.447, 0.805, 0.048],
  down: [0.553, 0.805, 0.048],
  right: [0.660, 0.805, 0.048],
};
const RHYTHM_DIFF_MAP = {
  easy: { min_gap_ms: 180, hold_ms: 48, sensitivity: 0.52 },
  medium: { min_gap_ms: 135, hold_ms: 38, sensitivity: 0.58 },
  hard: { min_gap_ms: 95, hold_ms: 28, sensitivity: 0.64 },
};
const RHYTHM_LANE_COLORS = {
  left: { stroke: "#4cc9f0", label: "A" },
  up: { stroke: "#ffd154", label: "W" },
  down: { stroke: "#72efdd", label: "S" },
  right: { stroke: "#ff6b9d", label: "D" },
};

const rhythmCalibState = {
  img: null,
  pickLane: "left",
  zones: { left: [...RHYTHM_DEFAULTS_3.left], up: [...RHYTHM_DEFAULTS_3.up], right: [...RHYTHM_DEFAULTS_3.right] },
  wired: false,
};

function _rhythmIs4Key() {
  const k = document.getElementById("rhythm-keys")?.value || "awd";
  return k === "awsd" || k === "arrows4";
}

function _rhythmActiveLaneIds() {
  return _rhythmIs4Key() ? ["left", "up", "down", "right"] : ["left", "up", "right"];
}

function _syncRhythmZoneButtons() {
  const is4 = _rhythmIs4Key();
  const downBtn = document.getElementById("btn-rlane-down");
  if (downBtn) downBtn.classList.toggle("hidden", !is4);
  for (const id of ["left", "up", "down", "right"]) {
    const b = document.getElementById(`btn-rlane-${id}`);
    if (!b) continue;
    const active = rhythmCalibState.pickLane === id;
    b.classList.toggle("btn-primary", active);
    b.classList.toggle("btn-secondary", !active);
  }
  const badge = document.getElementById("rhythm-zones-badge");
  if (badge) {
    const ids = _rhythmActiveLaneIds();
    badge.textContent = ids.map((k) => RHYTHM_LANE_COLORS[k].label).join(" / ") + " sẵn sàng";
  }
}

function setRhythmPickLane(laneId) {
  rhythmCalibState.pickLane = laneId;
  _syncRhythmZoneButtons();
  _redrawRhythmCanvas();
}

function _redrawRhythmCanvas() {
  const canvas = document.getElementById("rhythm-calib-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (rhythmCalibState.img) {
    canvas.width = rhythmCalibState.img.naturalWidth || 960;
    canvas.height = rhythmCalibState.img.naturalHeight || 540;
    ctx.drawImage(rhythmCalibState.img, 0, 0, canvas.width, canvas.height);
  } else {
    canvas.width = 960;
    canvas.height = 540;
    ctx.fillStyle = "#111522";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }
  const ids = _rhythmActiveLaneIds();
  for (const id of ids) {
    const spec = rhythmCalibState.zones[id] || (_rhythmIs4Key() ? RHYTHM_DEFAULTS_4[id] : RHYTHM_DEFAULTS_3[id]);
    if (!spec) continue;
    const cx = spec[0] * canvas.width;
    const cy = spec[1] * canvas.height;
    const rad = (spec[2] || 0.052) * canvas.width;
    const meta = RHYTHM_LANE_COLORS[id];
    const isPick = rhythmCalibState.pickLane === id;
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, rad, 0, Math.PI * 2);
    ctx.fillStyle = isPick ? "rgba(255, 209, 84, 0.22)" : "rgba(255, 255, 255, 0.10)";
    ctx.fill();
    ctx.lineWidth = isPick ? 4 : 2.5;
    ctx.strokeStyle = meta.stroke;
    ctx.stroke();
    ctx.font = `bold ${Math.max(16, Math.round(rad * 0.65))}px sans-serif`;
    ctx.fillStyle = meta.stroke;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(meta.label, cx, cy);
    ctx.restore();
  }
}

function _wireRhythmCanvas() {
  const canvas = document.getElementById("rhythm-calib-canvas");
  if (!canvas || rhythmCalibState.wired) return;
  rhythmCalibState.wired = true;
  canvas.addEventListener("click", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const nx = Math.max(0.03, Math.min(0.97, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    const ny = Math.max(0.03, Math.min(0.97, (ev.clientY - rect.top) / Math.max(1, rect.height)));
    const lane = rhythmCalibState.pickLane || "left";
    const oldRad = (rhythmCalibState.zones[lane] && rhythmCalibState.zones[lane][2]) || 0.052;
    rhythmCalibState.zones[lane] = [Number(nx.toFixed(4)), Number(ny.toFixed(4)), Number(oldRad.toFixed(4))];

    const ids = _rhythmActiveLaneIds();
    const curIdx = ids.indexOf(lane);
    const nextLane = curIdx >= 0 && curIdx < ids.length - 1 ? ids[curIdx + 1] : ids[0];
    const statusEl = document.getElementById("rhythm-calib-status");
    if (statusEl) {
      statusEl.textContent = `✅ Đã chấm ô ${RHYTHM_LANE_COLORS[lane].label} tại (${(nx * 100).toFixed(1)}%, ${(ny * 100).toFixed(1)}%). Tiếp theo click ô ${RHYTHM_LANE_COLORS[nextLane].label} hoặc bấm "💾 Lưu vị trí A / W / D".`;
    }
    rhythmCalibState.pickLane = nextLane;
    _syncRhythmZoneButtons();
    _redrawRhythmCanvas();
  });
}

function toggleRhythmCalib(forceOpen = null) {
  const box = document.getElementById("rhythm-calib-box");
  if (!box) return;
  const open = forceOpen === null ? box.classList.contains("hidden") : Boolean(forceOpen);
  box.classList.toggle("hidden", !open);
  if (open) {
    _wireRhythmCanvas();
    _syncRhythmZoneButtons();
    _redrawRhythmCanvas();
  }
}

async function captureRhythmPreview(switchToGame = true) {
  const statusEl = document.getElementById("rhythm-calib-status");
  if (statusEl) {
    statusEl.textContent = switchToGame
      ? "⏳ Đang chuyển sang Petit Planet để chụp sân khấu Chợ Ngân Hà..."
      : "⏳ Đang chụp nhanh cửa sổ game...";
  }
  _wireRhythmCanvas();
  try {
    const resp = await fetch(`/api/preview.jpg?switch=${switchToGame ? 1 : 0}&delay=${switchToGame ? 0.35 : 0}&t=${Date.now()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(objUrl);
      rhythmCalibState.img = img;
      rhythmCalibState.pickLane = "left";
      _syncRhythmZoneButtons();
      _redrawRhythmCanvas();
      if (statusEl) {
        statusEl.textContent = `📸 Đã chụp sân khấu (${img.naturalWidth}×${img.naturalHeight}). Click lần lượt vào tâm ô A → W → D rồi bấm "💾 Lưu vị trí A / W / D"!`;
      }
    };
    img.src = objUrl;
  } catch (err) {
    if (statusEl) statusEl.textContent = "❌ Chụp thất bại: " + err.message;
    showToast("Lỗi chụp màn hình sân khấu: " + err.message);
  }
}

async function resetRhythmZones() {
  const defs = _rhythmIs4Key() ? RHYTHM_DEFAULTS_4 : RHYTHM_DEFAULTS_3;
  rhythmCalibState.zones = {};
  for (const [k, v] of Object.entries(defs)) rhythmCalibState.zones[k] = [...v];
  _syncRhythmZoneButtons();
  _redrawRhythmCanvas();
  await saveRhythmConfig(false);
}

function onRhythmKeysChange() {
  if (_rhythmIs4Key() && !rhythmCalibState.zones.down) {
    rhythmCalibState.zones.down = [...RHYTHM_DEFAULTS_4.down];
  }
  _syncRhythmZoneButtons();
  _redrawRhythmCanvas();
  saveRhythmConfig(false);
}

function onRhythmDiffChange() {
  const diff = document.getElementById("rhythm-diff")?.value || "medium";
  const prof = RHYTHM_DIFF_MAP[diff] || RHYTHM_DIFF_MAP.medium;
  const sensEl = document.getElementById("rhythm-sens");
  if (sensEl) sensEl.value = prof.sensitivity;
  saveRhythmConfig(false);
}

async function saveRhythmConfig(silent = false) {
  try {
    const mode = document.getElementById("rhythm-mode")?.value || "lane_pulse";
    const keyPreset = document.getElementById("rhythm-keys")?.value || "awd";
    const diff = document.getElementById("rhythm-diff")?.value || "medium";
    const prof = RHYTHM_DIFF_MAP[diff] || RHYTHM_DIFF_MAP.medium;
    const sens = Number(document.getElementById("rhythm-sens")?.value);
    const offsetMs = Number(document.getElementById("rhythm-offset")?.value);
    const autoCont = document.getElementById("rhythm-auto-continue")?.checked !== false;
    const zonesPayload = {};
    for (const id of _rhythmActiveLaneIds()) {
      const defs = _rhythmIs4Key() ? RHYTHM_DEFAULTS_4 : RHYTHM_DEFAULTS_3;
      zonesPayload[id] = rhythmCalibState.zones[id] || defs[id];
    }
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          rhythm_dance: {
            mode,
            key_preset: keyPreset,
            difficulty: diff,
            sensitivity: Number.isFinite(sens) ? Math.max(0.15, Math.min(0.92, sens)) : prof.sensitivity,
            min_gap_ms: prof.min_gap_ms,
            hold_ms: prof.hold_ms,
            timing_offset_ms: Number.isFinite(offsetMs) ? Math.max(-100, Math.min(150, Math.round(offsetMs))) : 0,
            auto_continue: autoCont,
            lane_zones: zonesPayload,
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    _syncRhythmZoneButtons();
    if (!silent) {
      showToast(`✅ Đã lưu Nhảy nhịp điệu (${keyPreset.toUpperCase()} · ${diff})`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu Nhảy nhịp điệu: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartRhythm() {
  try {
    await saveRhythmConfig(true);
    await startTask("rhythm_dance");
  } catch (err) {
    showToast("Không thể bật Nhảy nhịp điệu: " + err.message);
  }
}

// ---------- Wood Chopping & Hold-F Vacuum Multi-Pickup Config ----------
async function saveWoodConfig(silent = false) {
  try {
    const mode = document.getElementById("wood-mode")?.value || "spot_assist";
    const pickupMode = document.getElementById("wood-pickup-mode")?.value || "proactive_scan";
    const scanAround = document.getElementById("wood-scan-around")?.checked !== false;
    const inputMode = document.getElementById("wood-input-mode")?.value || "tap";
    const swings = Math.max(1, Math.min(12, Math.round(Number(document.getElementById("wood-swings")?.value) || 3)));
    const holdF = Math.max(400, Math.min(3000, Math.round(Number(document.getElementById("wood-hold-f")?.value) || 1200)));
    const extraVac = document.getElementById("wood-extra-vac")?.checked !== false;
    const nextWait = Number(document.getElementById("wood-next-wait")?.value);
    const targetTrees = Math.max(0, Math.round(Number(document.getElementById("wood-target")?.value) || 0));
    const gridCols = Math.max(1, Math.min(20, Math.round(Number(document.getElementById("wood-grid-cols")?.value) || 4)));
    const gridRows = Math.max(1, Math.min(20, Math.round(Number(document.getElementById("wood-grid-rows")?.value) || 3)));
    const stepMs = Math.max(150, Math.min(3000, Math.round(Number(document.getElementById("wood-step-ms")?.value) || 650)));
    const swingSec = Number(document.getElementById("wood-swing-sec")?.value);
    const settleSec = Number(document.getElementById("wood-settle-sec")?.value);
    const routeLoop = Boolean(document.getElementById("wood-route-loop")?.checked);
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          wood_chop: {
            mode,
            pickup_mode: pickupMode,
            scan_around_enabled: scanAround,
            chop_input_mode: inputMode,
            swings_per_tree: swings,
            hold_pickup_ms: holdF,
            auto_extra_vacuum: extraVac,
            next_tree_wait_sec: Number.isFinite(nextWait) ? Math.max(0.4, Math.min(6.0, nextWait)) : 1.8,
            target_trees: targetTrees,
            grid_cols: gridCols,
            grid_rows: gridRows,
            step_move_ms: stepMs,
            swing_interval_sec: Number.isFinite(swingSec) ? Math.max(0.35, Math.min(2.5, swingSec)) : 1.15,
            drop_settle_sec: Number.isFinite(settleSec) ? Math.max(0.2, Math.min(2.0, settleSec)) : 0.95,
            route_loop: routeLoop,
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      showToast(`✅ Đã lưu Chặt gỗ (${swings} nhát · nhịp ${Number.isFinite(swingSec) ? swingSec : 1.15}s · giữ F ${holdF}ms)`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu cài đặt Chặt gỗ: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartWood() {
  try {
    await saveWoodConfig(true);
    await startTask("wood_chop");
  } catch (err) {
    showToast("Không thể bật Chặt gỗ: " + err.message);
  }
}

// ---------- AI UNO (Amira) Config & Visual Table Point Calibrator ----------
const UNO_DEFAULT_POINTS = {
  discard: [0.535, 0.455],
  draw: [0.435, 0.455],
  uno_btn: [0.765, 0.620],
  color_red: [0.445, 0.430],
  color_yellow: [0.555, 0.430],
  color_green: [0.445, 0.540],
  color_blue: [0.555, 0.540],
};
const UNO_PT_META = {
  discard: { color: "#ffd154", label: "Đánh" },
  draw: { color: "#a5b4fc", label: "Rút" },
  uno_btn: { color: "#ff9f1c", label: "UNO!" },
  color_red: { color: "#ff5c72", label: "Đỏ" },
  color_yellow: { color: "#ffe066", label: "Vàng" },
  color_green: { color: "#52e58e", label: "Lá" },
  color_blue: { color: "#4cc9f0", label: "Dương" },
};
const UNO_PT_ORDER = ["discard", "draw", "uno_btn", "color_red", "color_yellow", "color_green", "color_blue"];

const unoCalibState = {
  img: null,
  pickKey: "discard",
  points: Object.fromEntries(Object.entries(UNO_DEFAULT_POINTS).map(([k, v]) => [k, [...v]])),
  wired: false,
};

function _syncUnoPickButtons() {
  for (const k of UNO_PT_ORDER) {
    const b = document.getElementById(`btn-upt-${k}`);
    if (!b) continue;
    const on = unoCalibState.pickKey === k;
    b.classList.toggle("btn-primary", on);
    b.classList.toggle("btn-secondary", !on);
  }
}

function setUnoPickPoint(key) {
  unoCalibState.pickKey = key;
  _syncUnoPickButtons();
  _redrawUnoCanvas();
}

function _redrawUnoCanvas() {
  const canvas = document.getElementById("uno-calib-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (unoCalibState.img) {
    canvas.width = unoCalibState.img.naturalWidth || 960;
    canvas.height = unoCalibState.img.naturalHeight || 540;
    ctx.drawImage(unoCalibState.img, 0, 0, canvas.width, canvas.height);
  } else {
    canvas.width = 960;
    canvas.height = 540;
    ctx.fillStyle = "#111522";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }
  // Draw bottom hand scan band
  ctx.save();
  ctx.strokeStyle = "rgba(130, 170, 255, 0.7)";
  ctx.setLineDash([8, 6]);
  ctx.lineWidth = 2;
  ctx.strokeRect(0.16 * canvas.width, 0.72 * canvas.height, 0.68 * canvas.width, 0.25 * canvas.height);
  ctx.restore();

  for (const k of UNO_PT_ORDER) {
    const pt = unoCalibState.points[k] || UNO_DEFAULT_POINTS[k];
    const meta = UNO_PT_META[k];
    const cx = pt[0] * canvas.width;
    const cy = pt[1] * canvas.height;
    const isPick = unoCalibState.pickKey === k;
    const r = Math.max(15, Math.round(canvas.width * 0.022));
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = isPick ? "rgba(255, 209, 84, 0.28)" : "rgba(0, 0, 0, 0.45)";
    ctx.fill();
    ctx.lineWidth = isPick ? 3.5 : 2;
    ctx.strokeStyle = meta.color;
    ctx.stroke();
    ctx.font = `bold ${Math.max(11, Math.round(r * 0.58))}px sans-serif`;
    ctx.fillStyle = meta.color;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(meta.label, cx, cy);
    ctx.restore();
  }
}

function _wireUnoCanvas() {
  const canvas = document.getElementById("uno-calib-canvas");
  if (!canvas || unoCalibState.wired) return;
  unoCalibState.wired = true;
  canvas.addEventListener("click", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const nx = Math.max(0.02, Math.min(0.98, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    const ny = Math.max(0.02, Math.min(0.98, (ev.clientY - rect.top) / Math.max(1, rect.height)));
    const cur = unoCalibState.pickKey || "discard";
    unoCalibState.points[cur] = [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
    const idx = UNO_PT_ORDER.indexOf(cur);
    const nxt = idx >= 0 && idx < UNO_PT_ORDER.length - 1 ? UNO_PT_ORDER[idx + 1] : UNO_PT_ORDER[0];
    const st = document.getElementById("uno-calib-status");
    if (st) {
      st.textContent = `✅ Đã chấm "${UNO_PT_META[cur].label}" (${(nx * 100).toFixed(1)}%, ${(ny * 100).toFixed(1)}%). Tiếp theo click "${UNO_PT_META[nxt].label}" hoặc bấm "💾 Lưu vị trí bàn bài".`;
    }
    unoCalibState.pickKey = nxt;
    _syncUnoPickButtons();
    _redrawUnoCanvas();
  });
}

function toggleUnoCalib(forceOpen = null) {
  const box = document.getElementById("uno-calib-box");
  if (!box) return;
  const open = forceOpen === null ? box.classList.contains("hidden") : Boolean(forceOpen);
  box.classList.toggle("hidden", !open);
  if (open) {
    _wireUnoCanvas();
    _syncUnoPickButtons();
    _redrawUnoCanvas();
  }
}

async function captureUnoPreview(switchToGame = true) {
  const st = document.getElementById("uno-calib-status");
  if (st) st.textContent = switchToGame ? "⏳ Đang chụp bàn bài Amira từ Petit Planet..." : "⏳ Đang chụp nhanh...";
  _wireUnoCanvas();
  try {
    const resp = await fetch(`/api/preview.jpg?switch=${switchToGame ? 1 : 0}&delay=${switchToGame ? 0.35 : 0}&t=${Date.now()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(objUrl);
      unoCalibState.img = img;
      unoCalibState.pickKey = "discard";
      _syncUnoPickButtons();
      _redrawUnoCanvas();
      if (st) st.textContent = `📸 Đã chụp bàn bài (${img.naturalWidth}×${img.naturalHeight}). Click lần lượt các nút để chấm tọa độ rồi bấm Lưu!`;
    };
    img.src = objUrl;
  } catch (err) {
    if (st) st.textContent = "❌ Chụp thất bại: " + err.message;
    showToast("Lỗi chụp màn hình bàn bài: " + err.message);
  }
}

async function resetUnoPoints() {
  unoCalibState.points = Object.fromEntries(Object.entries(UNO_DEFAULT_POINTS).map(([k, v]) => [k, [...v]]));
  _syncUnoPickButtons();
  _redrawUnoCanvas();
  await saveUnoConfig(false);
}

async function saveUnoConfig(silent = false) {
  try {
    const engine = document.getElementById("uno-engine")?.value || "local_ai";
    const style = document.getElementById("uno-style")?.value || "balanced";
    const gkey = (document.getElementById("uno-gemini-key")?.value || "").trim();
    const autoPlay = document.getElementById("uno-autoplay")?.checked !== false;
    const allowStack = document.getElementById("uno-stack")?.checked !== false;
    const autoShout = document.getElementById("uno-shout")?.checked !== false;
    const playGesture = document.getElementById("uno-play-gesture")?.value || "drag_to_discard";
    const dragMs = Number(document.getElementById("uno-drag-ms")?.value);
    const delay = Number(document.getElementById("uno-delay")?.value);
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          uno_auto: {
            ai_engine: engine,
            playstyle: style,
            gemini_api_key: gkey,
            auto_play: autoPlay,
            allow_stack_draw: allowStack,
            auto_shout_uno: autoShout,
            play_gesture: playGesture,
            drag_duration_ms: Number.isFinite(dragMs) ? Math.max(140, Math.min(900, Math.round(dragMs))) : 340,
            double_click_play: playGesture === "double_click",
            turn_delay_sec: Number.isFinite(delay) ? Math.max(0.4, Math.min(4.0, delay)) : 1.2,
            table_points: unoCalibState.points,
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      showToast(`✅ Đã lưu AI UNO (${engine === "gemini_hybrid" ? "Gemini Vision" : "AI Cục bộ"} · ${style})`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu cài đặt AI UNO: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartUno() {
  try {
    await saveUnoConfig(true);
    await startTask("uno_auto");
  } catch (err) {
    showToast("Không thể bật AI Đánh bài UNO: " + err.message);
  }
}

// ---------- Auto Instrument Music Player (Online Chord Search & Petit Planet Keymap) ----------
const musicState = {
  presets: [],
  searchResults: [],
  keys: ["a", "s", "d", "f", "j", "k", "l"],
  guitarSlots: ["C", "Dm", "Em", "F", "G", "Am", "G7"],
  recorderSlots: ["C", "D", "E", "F", "G", "A", "B"],
};

function renderMusicKeymapBar() {
  const bar = document.getElementById("music-keymap-bar");
  if (!bar) return;
  const inst = document.getElementById("music-instrument")?.value || "guitar_chords";
  const slots = inst === "recorder_notes" ? musicState.recorderSlots : musicState.guitarSlots;
  bar.innerHTML = slots
    .map((slot, i) => {
      const k = (musicState.keys[i] || "").toUpperCase();
      return `<span class="music-key-chip"><kbd>${escapeHtml(k)}</kbd> ${escapeHtml(slot)}</span>`;
    })
    .join("");
}

function onMusicInstrumentChange() {
  renderMusicKeymapBar();
  const inst = document.getElementById("music-instrument")?.value || "guitar_chords";
  if (inst === "recorder_notes" && document.getElementById("music-beats")) {
    const cur = Number(document.getElementById("music-beats").value);
    if (cur >= 3) document.getElementById("music-beats").value = 1;
  }
  previewMusicSheet();
  saveMusicConfig(true);
}

async function loadMusicPresets() {
  try {
    const data = await api("/api/music/presets");
    musicState.presets = data.songs || [];
    if (Array.isArray(data.default_keys) && data.default_keys.length >= 7) {
      musicState.keys = data.default_keys;
    }
    const sel = document.getElementById("music-preset-select");
    if (sel) {
      const groupMeta = [
        { key: "vpop", label: "🇻🇳 Nhạc Việt — 100% khớp 7 hợp âm đàn game" },
        { key: "usuk", label: "🌍 US-UK / Acoustic — 100% khớp 7 hợp âm" },
        { key: "anime", label: "🌸 Anime / Ghibli — 100% khớp 7 hợp âm" },
        { key: "recorder", label: "🪈 Sáo 7 nốt (Melody Recorder) — 100% nốt trắng" },
      ];
      let optsHtml = `<option value="">-- Chọn từ ${musicState.presets.length} bài 100% khớp đàn game --</option>`;
      for (const gm of groupMeta) {
        const items = musicState.presets.filter((s) => (s.category || "vpop") === gm.key);
        if (!items.length) continue;
        optsHtml += `<optgroup label="${escapeHtml(gm.label)}">`;
        optsHtml += items
          .map(
            (s) =>
              `<option value="${escapeHtml(s.id)}">${s.instrument === "recorder_notes" ? "🪈" : "🎸"} ${escapeHtml(s.title)} — ${escapeHtml(s.artist)} (${s.bpm} BPM)</option>`
          )
          .join("");
        optsHtml += "</optgroup>";
      }
      sel.innerHTML = optsHtml;
    }
    renderMusicKeymapBar();
  } catch (_) {}
}

function loadSongIntoMusicEditor(song) {
  if (!song) return;
  if (document.getElementById("music-title")) document.getElementById("music-title").value = song.title || "Bài hát";
  if (document.getElementById("music-instrument")) {
    document.getElementById("music-instrument").value = song.instrument || "guitar_chords";
  }
  if (document.getElementById("music-bpm")) document.getElementById("music-bpm").value = song.bpm || 96;
  if (document.getElementById("music-beats")) document.getElementById("music-beats").value = song.beats_per_chord ?? 4;
  if (document.getElementById("music-strum") && song.strum_pattern) {
    document.getElementById("music-strum").value = song.strum_pattern;
  }
  if (document.getElementById("music-sheet")) document.getElementById("music-sheet").value = song.sheet || "";
  renderMusicKeymapBar();
  previewMusicSheet();
  saveMusicConfig(true);
  showToast(`🎶 Đã nạp "${song.title}" (${song.bpm || 96} BPM) — bấm ▶ Bắt đầu Đàn nhạc!`);
}

function applyMusicPreset() {
  const id = document.getElementById("music-preset-select")?.value || "";
  if (!id) return;
  const found = musicState.presets.find((s) => s.id === id);
  if (found) loadSongIntoMusicEditor(found);
}

function pickOnlineMusicResult(idx) {
  const song = musicState.searchResults[idx];
  if (song) loadSongIntoMusicEditor(song);
}

async function searchMusicOnline() {
  const q = (document.getElementById("music-search-input")?.value || "").trim();
  const badge = document.getElementById("music-search-badge");
  const listEl = document.getElementById("music-search-results");
  if (!q) {
    showToast("Hãy nhập tên bài hát cần tìm hợp âm!");
    return;
  }
  if (badge) {
    badge.textContent = "⏳ Đang tìm trên mạng...";
    badge.className = "badge";
  }
  if (listEl) {
    listEl.classList.remove("hidden");
    listEl.innerHTML = '<div class="muted small">Đang tìm hợp âm trên Hợp Âm Chuẩn / Hợp Âm Việt / Thư viện...</div>';
  }
  try {
    const res = await api("/api/music/search", {
      method: "POST",
      body: JSON.stringify({ query: q, allow_network: true }),
    });
    const rows = res.results || [];
    musicState.searchResults = rows;
    if (badge) {
      badge.textContent = rows.length ? `✅ Tìm thấy ${rows.length} bản` : "Không thấy";
      badge.className = rows.length ? "badge badge-ready" : "badge";
    }
    if (!rows.length) {
      if (listEl) {
        listEl.innerHTML =
          '<div class="muted small">Không tìm thấy trên mạng — bạn có thể copy hợp âm từ Google/Hợp Âm Chuẩn rồi dán thẳng vào khung bên dưới!</div>';
      }
      return;
    }
    if (listEl) {
      listEl.innerHTML = rows
        .map(
          (r, i) => {
            const fit = r.fit_score ?? 100;
            const fitCls = fit >= 95 ? "badge-ready" : "";
            const fitIcon = fit >= 95 ? "✅" : fit >= 80 ? "🟡" : "⚠️";
            const missTxt =
              Array.isArray(r.approximated_chords) && r.approximated_chords.length
                ? ` · Đàn thiếu: ${r.approximated_chords.join(", ")}`
                : "";
            return `
          <div class="item-row">
            <div style="min-width:0;flex:1;">
              <div class="item-title">${escapeHtml(r.title)} <span class="badge ${fitCls}">${fitIcon} ${fit}% khớp đàn</span> <span class="badge">${escapeHtml(r.source || "")}</span></div>
              <div class="item-sub">${escapeHtml(r.artist || "")} · ${r.event_count || 0} hợp âm · Tông gốc ${escapeHtml(r.original_key || "C")}${r.transposed_semitones ? ` (dịch ${r.transposed_semitones > 0 ? "+" : ""}${r.transposed_semitones})` : ""}${escapeHtml(missTxt)}</div>
              <div class="item-sub" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(r.preview || "")}</div>
            </div>
            <button class="btn btn-primary btn-sm" onclick="pickOnlineMusicResult(${i})">📥 Nạp bài</button>
          </div>
        `;
          }
        )
        .join("");
    }
  } catch (err) {
    if (badge) badge.textContent = "Lỗi tìm kiếm";
    if (listEl) listEl.innerHTML = `<div class="muted small">Lỗi tìm hợp âm: ${escapeHtml(err.message)}</div>`;
  }
}

async function previewMusicSheet() {
  const box = document.getElementById("music-parse-preview");
  if (!box) return;
  const text = (document.getElementById("music-sheet")?.value || "").trim();
  if (!text) {
    box.textContent = "Chưa có hợp âm — hãy tìm trên mạng, chọn bài mẫu hoặc dán hợp âm vào ô trên.";
    return;
  }
  try {
    const res = await api("/api/music/parse", {
      method: "POST",
      body: JSON.stringify({
        text,
        title: document.getElementById("music-title")?.value || "Bài hát",
        instrument: document.getElementById("music-instrument")?.value || "guitar_chords",
        bpm: Number(document.getElementById("music-bpm")?.value) || 96,
        beats_per_chord: Number(document.getElementById("music-beats")?.value) || 4,
        auto_transpose: document.getElementById("music-transpose")?.checked !== false,
      }),
    });
    const p = res.parsed || {};
    if (!p.event_count) {
      box.textContent = "⚠️ Chưa nhận diện được hợp âm hợp lệ (hãy nhập dạng C G Am F hoặc [C] lời [G] lời).";
      return;
    }
    const shiftTxt = p.transposed_semitones
      ? ` · Tự dịch tông ${p.transposed_semitones > 0 ? "+" : ""}${p.transposed_semitones} cung về C`
      : "";
    const fit = p.fit_score ?? 100;
    const fitTag =
      fit >= 95
        ? `<span class="badge badge-ready">✅ ${fit}% khớp 7 hợp âm đàn game</span>`
        : `<span class="badge">${fit >= 80 ? "🟡" : "⚠️"} ${fit}% khớp đàn${Array.isArray(p.approximated_chords) && p.approximated_chords.length ? " (đàn game không có: " + escapeHtml(p.approximated_chords.join(", ")) + ")" : ""}</span>`;
    box.innerHTML = `${fitTag} <strong>${p.event_count} hợp âm/nốt</strong> (tông gốc ${escapeHtml(p.original_key || "C")}${escapeHtml(shiftTxt)}):<div class="mt-8"><code>${escapeHtml(p.preview || "")}</code></div>`;
  } catch (err) {
    box.textContent = "Lỗi đọc hợp âm: " + err.message;
  }
}

async function saveMusicConfig(silent = false) {
  try {
    const inst = document.getElementById("music-instrument")?.value || "guitar_chords";
    const title = (document.getElementById("music-title")?.value || "Bài hát tùy chỉnh").trim();
    const sheet = (document.getElementById("music-sheet")?.value || "").trim();
    const bpm = Math.max(40, Math.min(200, Math.round(Number(document.getElementById("music-bpm")?.value) || 96)));
    const beats = Number(document.getElementById("music-beats")?.value);
    const strum = document.getElementById("music-strum")?.value || "ballad_quat";
    const transpose = document.getElementById("music-transpose")?.checked !== false;
    const loopSong = Boolean(document.getElementById("music-loop")?.checked);
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          music_player: {
            instrument: inst,
            song_title: title,
            song_sheet: sheet,
            bpm,
            beats_per_chord: Number.isFinite(beats) ? Math.max(0.5, Math.min(8, beats)) : 4,
            strum_pattern: strum,
            auto_transpose: transpose,
            loop_song: loopSong,
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      showToast(`✅ Đã lưu Đàn nhạc ("${title}" · ${bpm} BPM)`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu Đàn nhạc: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartMusic() {
  try {
    await saveMusicConfig(true);
    await startTask("music_player");
  } catch (err) {
    showToast("Không thể bắt đầu Đàn nhạc: " + err.message);
  }
}

// ---------- Cooking Dish & Cook-Button Photo Picker + Inline Cropper ----------
let cookCropState = {
  targetMode: "dish", // "dish" | "cook_button" | "cook_esc"
  img: null,
  dragging: false,
  startX: 0,
  startY: 0,
  box: null, // [nx, ny, nw, nh]
  wired: false,
};

function _prettyDishLabel(filename) {
  return String(filename || "")
    .replace(/^dish_/i, "")
    .replace(/\.png$/i, "")
    .replace(/[_-]+/g, " ")
    .trim() || "Món ăn";
}

function renderDishGallery() {
  const gallery = document.getElementById("cook-dish-gallery");
  const badge = document.getElementById("cook-dish-active-badge");
  if (!gallery) return;

  const selected = String(state.selectedDishTemplate || "").trim();
  const dishes = (state.installedTemplates || []).filter((t) => /^dish_.*\.png$/i.test(t));

  if (badge) {
    badge.textContent = selected ? `🍲 ${_prettyDishLabel(selected)}` : "Món đang chọn sẵn";
    badge.className = selected ? "badge badge-ready" : "badge";
  }

  const ts = Date.now();
  let html = `
    <div class="dish-tile ${selected === "" ? "selected" : ""}" onclick="selectCookDish('')" title="Bỏ qua tìm ảnh — bấm thẳng nút Nấu Ăn của món đang chọn sẵn trong bếp">
      <div class="dish-thumb">⚡</div>
      <div class="dish-label">Chọn sẵn</div>
    </div>
  `;
  for (const fname of dishes) {
    const isSel = selected === fname;
    const label = escapeHtml(_prettyDishLabel(fname));
    const safeName = escapeHtml(fname);
    html += `
      <div class="dish-tile ${isSel ? "selected" : ""}" onclick="selectCookDish('${safeName}')" title="Tìm &amp; chọn món ${label} (${safeName})">
        <button class="dish-del-btn" onclick="deleteCookDish('${safeName}', event)" title="Xóa ảnh món này">×</button>
        <img class="dish-thumb" src="/api/templates/${encodeURIComponent(fname)}?t=${ts}" alt="${label}" />
        <div class="dish-label">${label}</div>
      </div>
    `;
  }
  gallery.innerHTML = html;
  renderCookButtonPreview();
  renderCookEscPreview();
  renderCookConfirmPreview();
}

function renderCookButtonPreview() {
  const thumb = document.getElementById("cook-btn-thumb");
  const badge = document.getElementById("cook-btn-status-badge");
  const delBtn = document.getElementById("btn-del-cookbtn");
  const hasBtn = (state.installedTemplates || []).includes("cook_button.png");
  if (thumb) {
    if (hasBtn) {
      thumb.src = `/api/templates/cook_button.png?t=${Date.now()}`;
      thumb.classList.remove("hidden");
    } else {
      thumb.classList.add("hidden");
      thumb.removeAttribute("src");
    }
  }
  if (badge) {
    badge.textContent = hasBtn ? "✅ Đã có ảnh đối chiếu" : "Chưa có (dùng quét pixel)";
    badge.className = hasBtn ? "badge badge-ready" : "badge";
  }
  if (delBtn) {
    delBtn.classList.toggle("hidden", !hasBtn);
  }
}

function renderCookEscPreview() {
  const thumb = document.getElementById("cook-esc-thumb");
  const badge = document.getElementById("cook-esc-status-badge");
  const delBtn = document.getElementById("btn-del-cookesc");
  const tmpls = state.installedTemplates || [];
  const hasEsc = tmpls.includes("cook_esc_prompt.png");
  const hasSkipIcon = tmpls.includes("cook_skip_icon.png");
  if (thumb) {
    if (hasEsc) {
      thumb.src = `/api/templates/cook_esc_prompt.png?t=${Date.now()}`;
      thumb.classList.remove("hidden");
    } else {
      thumb.classList.add("hidden");
      thumb.removeAttribute("src");
    }
  }
  if (badge) {
    if (hasEsc) {
      badge.textContent = hasSkipIcon ? "✅ Đã có ảnh Esc + icon ⏭" : "✅ Đã có ảnh Esc Bỏ qua";
      badge.className = "badge badge-ready";
    } else if (hasSkipIcon) {
      badge.textContent = "✅ Đang dùng icon ⏭ + pixel";
      badge.className = "badge badge-ready";
    } else {
      badge.textContent = "Chưa có (dùng quét pixel + OCR)";
      badge.className = "badge";
    }
  }
  if (delBtn) {
    delBtn.classList.toggle("hidden", !hasEsc);
  }
}

async function deleteCookEscTemplate() {
  if (!confirm("Xóa ảnh Esc Bỏ qua (cook_esc_prompt.png)? Bot vẫn giữ icon ⏭ + quét pixel + OCR góc trên-phải.")) return;
  try {
    const res = await api("/api/templates/cook_esc_prompt.png", { method: "DELETE" });
    state.installedTemplates = res.templates || [];
    renderDishGallery();
    showToast("🗑 Đã xóa ảnh Esc Bỏ qua (cook_esc_prompt.png).");
  } catch (err) {
    showToast("Lỗi xóa ảnh Esc Bỏ qua: " + err.message);
  }
}

function renderCookConfirmPreview() {
  const thumb = document.getElementById("cook-confirm-thumb");
  const badge = document.getElementById("cook-confirm-status-badge");
  const delBtn = document.getElementById("btn-del-cookconfirm");
  const hasConfirm = (state.installedTemplates || []).includes("cook_confirm.png");
  if (thumb) {
    if (hasConfirm) {
      thumb.src = `/api/templates/cook_confirm.png?t=${Date.now()}`;
      thumb.classList.remove("hidden");
    } else {
      thumb.classList.add("hidden");
      thumb.removeAttribute("src");
    }
  }
  if (badge) {
    badge.textContent = hasConfirm ? "✅ Đã có ảnh màn sản phẩm + Pixel/AI" : "✅ Đang dùng Pixel 0.35ms + AI";
    badge.className = "badge badge-ready";
  }
  if (delBtn) {
    delBtn.classList.toggle("hidden", !hasConfirm);
  }
}

async function deleteCookConfirmTemplate() {
  if (!confirm("Xóa ảnh màn hình sản phẩm (cook_confirm.png)? Bot vẫn tự nhận diện màn sản phẩm bằng quét pixel <0.35ms & AI.")) return;
  try {
    const res = await api("/api/templates/cook_confirm.png", { method: "DELETE" });
    state.installedTemplates = res.templates || [];
    renderDishGallery();
    showToast("🗑 Đã xóa ảnh màn hình sản phẩm (cook_confirm.png).");
  } catch (err) {
    showToast("Lỗi xóa ảnh màn hình sản phẩm: " + err.message);
  }
}

async function deleteCookButtonTemplate() {
  if (!confirm("Xóa ảnh nút Nấu Ăn (cook_button.png)? Bot sẽ quay về quét pixel & OCR dự phòng.")) return;
  try {
    const res = await api("/api/templates/cook_button.png", { method: "DELETE" });
    state.installedTemplates = res.templates || [];
    renderDishGallery();
    showToast("🗑 Đã xóa ảnh nút Nấu Ăn (cook_button.png).");
  } catch (err) {
    showToast("Lỗi xóa ảnh nút Nấu Ăn: " + err.message);
  }
}

async function selectCookDish(templateName) {
  state.selectedDishTemplate = String(templateName || "").trim();
  renderDishGallery();
  await saveCookingConfig(false);
}

async function deleteCookDish(templateName, ev) {
  if (ev) ev.stopPropagation();
  if (!confirm(`Xóa ảnh món ăn "${_prettyDishLabel(templateName)}"?`)) return;
  try {
    const res = await api(`/api/templates/${encodeURIComponent(templateName)}`, { method: "DELETE" });
    state.installedTemplates = res.templates || [];
    if (state.selectedDishTemplate === templateName) {
      state.selectedDishTemplate = "";
    }
    renderDishGallery();
    await saveCookingConfig(true);
    showToast(`🗑 Đã xóa ảnh món "${_prettyDishLabel(templateName)}".`);
  } catch (err) {
    showToast("Lỗi xóa ảnh món: " + err.message);
  }
}

function _redrawCookCropCanvas() {
  const canvas = document.getElementById("cook-crop-canvas");
  if (!canvas || !cookCropState.img) return;
  const ctx = canvas.getContext("2d");
  const img = cookCropState.img;
  canvas.width = img.naturalWidth || img.width || 960;
  canvas.height = img.naturalHeight || img.height || 540;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);

  if (cookCropState.box) {
    const [nx, ny, nw, nh] = cookCropState.box;
    const rx = nx * canvas.width;
    const ry = ny * canvas.height;
    const rw = nw * canvas.width;
    const rh = nh * canvas.height;
    ctx.save();
    ctx.fillStyle = "rgba(0, 0, 0, 0.35)";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.clearRect(rx, ry, rw, rh);
    ctx.drawImage(img, rx, ry, rw, rh, rx, ry, rw, rh);
    ctx.strokeStyle = "#ffd154";
    ctx.lineWidth = Math.max(2, Math.round(canvas.width / 420));
    ctx.strokeRect(rx, ry, rw, rh);
    ctx.restore();
    const statusEl = document.getElementById("cook-crop-status");
    if (statusEl) {
      if (cookCropState.targetMode === "cook_button") {
        statusEl.textContent = `✅ Đã khoanh vùng nút Nấu Ăn (${Math.round(rw)}×${Math.round(rh)} px) — bấm "💾 Lưu ảnh nút Nấu Ăn" để áp dụng ngay.`;
      } else if (cookCropState.targetMode === "cook_esc") {
        statusEl.textContent = `✅ Đã khoanh vùng Esc Bỏ qua (${Math.round(rw)}×${Math.round(rh)} px) — bấm "💾 Lưu ảnh Esc Bỏ qua" để bot bấm Esc ngay lập tức khi thấy!`;
      } else if (cookCropState.targetMode === "cook_confirm") {
        statusEl.textContent = `✅ Đã khoanh vùng màn hình sản phẩm (${Math.round(rw)}×${Math.round(rh)} px) — bấm "💾 Lưu ảnh màn sản phẩm" để bỏ qua tức thì ngay sau Esc!`;
      } else {
        statusEl.textContent = `✅ Đã khoanh vùng món ăn (${Math.round(rw)}×${Math.round(rh)} px) — nhập tên món rồi bấm "💾 Lưu & Chọn món".`;
      }
    }
  }
}

function _wireCookCropCanvas() {
  const canvas = document.getElementById("cook-crop-canvas");
  if (!canvas || cookCropState.wired) return;
  cookCropState.wired = true;

  const getNormPt = (ev) => {
    const rect = canvas.getBoundingClientRect();
    const nx = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    const ny = Math.max(0, Math.min(1, (ev.clientY - rect.top) / Math.max(1, rect.height)));
    return [nx, ny];
  };

  canvas.addEventListener("mousedown", (ev) => {
    if (!cookCropState.img) return;
    const [nx, ny] = getNormPt(ev);
    cookCropState.dragging = true;
    cookCropState.startX = nx;
    cookCropState.startY = ny;
    cookCropState.box = [nx, ny, 0.001, 0.001];
    _redrawCookCropCanvas();
  });

  window.addEventListener("mousemove", (ev) => {
    if (!cookCropState.dragging || !cookCropState.img) return;
    const [nx, ny] = getNormPt(ev);
    const x1 = Math.min(cookCropState.startX, nx);
    const y1 = Math.min(cookCropState.startY, ny);
    const w = Math.abs(nx - cookCropState.startX);
    const h = Math.abs(ny - cookCropState.startY);
    cookCropState.box = [x1, y1, w, h];
    _redrawCookCropCanvas();
  });

  window.addEventListener("mouseup", () => {
    if (!cookCropState.dragging) return;
    cookCropState.dragging = false;
    _redrawCookCropCanvas();
  });
}

function setCookCropMode(mode = "dish") {
  cookCropState.targetMode =
    mode === "cook_button"
      ? "cook_button"
      : mode === "cook_esc"
        ? "cook_esc"
        : mode === "cook_confirm"
          ? "cook_confirm"
          : "dish";
  cookCropState.box = null;
  const isBtn = cookCropState.targetMode === "cook_button";
  const isEsc = cookCropState.targetMode === "cook_esc";
  const isConfirm = cookCropState.targetMode === "cook_confirm";
  const isDish = !isBtn && !isEsc && !isConfirm;

  const dishBtn = document.getElementById("btn-crop-mode-dish");
  const cookBtn = document.getElementById("btn-crop-mode-cookbtn");
  const escBtn = document.getElementById("btn-crop-mode-cookesc");
  const confirmBtn = document.getElementById("btn-crop-mode-cookconfirm");
  if (dishBtn) {
    dishBtn.classList.toggle("btn-primary", isDish);
    dishBtn.classList.toggle("btn-secondary", !isDish);
  }
  if (cookBtn) {
    cookBtn.classList.toggle("btn-primary", isBtn);
    cookBtn.classList.toggle("btn-secondary", !isBtn);
  }
  if (escBtn) {
    escBtn.classList.toggle("btn-primary", isEsc);
    escBtn.classList.toggle("btn-secondary", !isEsc);
  }
  if (confirmBtn) {
    confirmBtn.classList.toggle("btn-primary", isConfirm);
    confirmBtn.classList.toggle("btn-secondary", !isConfirm);
  }

  const nameInput = document.getElementById("cook-dish-name");
  if (nameInput) nameInput.classList.toggle("hidden", !isDish);

  const saveBtn = document.getElementById("btn-save-dish-crop");
  if (saveBtn) {
    saveBtn.textContent = isBtn
      ? "💾 Lưu ảnh nút Nấu Ăn"
      : isEsc
        ? "💾 Lưu ảnh Esc Bỏ qua"
        : isConfirm
          ? "💾 Lưu ảnh màn sản phẩm"
          : "💾 Lưu & Chọn món";
  }

  const tipEl = document.getElementById("cook-crop-tip");
  if (tipEl) {
    if (isBtn) {
      tipEl.innerHTML = `1. Mở sẵn giao diện <strong>Bếp</strong> đang sáng nút <strong>Nấu Ăn</strong> màu vàng → 2. Bấm <strong>Chụp màn hình game</strong> (hoặc dùng luôn ảnh vừa chụp) → 3. <strong>Kéo chuột</strong> khoanh gọn quanh nút <strong>Nấu Ăn</strong> → 4. Bấm <strong>Lưu ảnh nút Nấu Ăn</strong>.`;
    } else if (isEsc) {
      tipEl.innerHTML = `1. Bấm <strong>⏱️ Chụp sau 3s (bắt Esc)</strong> → 2. Trong 3 giây đó bấm nút <strong>Nấu Ăn</strong> trong game để hiện góc trên-phải <code>[Esc] Bỏ qua ⏭</code> → 3. <strong>Kéo chuột</strong> khoanh gọn quanh chữ <strong>Esc Bỏ qua</strong> → 4. Bấm <strong>Lưu ảnh Esc Bỏ qua</strong>.`;
    } else if (isConfirm) {
      tipEl.innerHTML = `1. Nấu 1 món và bấm <code>Esc</code> để dừng lại đúng <strong>màn hình hiển thị các sản phẩm được nấu</strong> → 2. Bấm <strong>Chụp màn hình game</strong> (hoặc <strong>⏱️ Chụp sau 3s</strong>) → 3. <strong>Kéo chuột</strong> khoanh dòng <em>"Nhấn vào màn hình để tiếp tục"</em> ở dưới cùng → 4. Bấm <strong>Lưu ảnh màn sản phẩm</strong>.`;
    } else {
      tipEl.innerHTML = `1. Mở sẵn giao diện <strong>Bếp</strong> trong game → 2. Bấm <strong>Chụp màn hình game</strong> → 3. <strong>Kéo chuột</strong> khoanh ô món ăn muốn nấu → 4. Đặt tên &amp; bấm <strong>Lưu &amp; Chọn món</strong>.`;
    }
  }

  const statusEl = document.getElementById("cook-crop-status");
  if (statusEl) {
    if (cookCropState.img) {
      statusEl.textContent = isBtn
        ? `📸 Đã có ảnh bếp (${cookCropState.img.naturalWidth}×${cookCropState.img.naturalHeight}). Hãy KÉO CHUỘT khoanh quanh nút Nấu Ăn màu vàng!`
        : isEsc
          ? `📸 Đã có ảnh màn hình (${cookCropState.img.naturalWidth}×${cookCropState.img.naturalHeight}). Hãy KÉO CHUỘT khoanh gọn quanh góc trên-phải [Esc] Bỏ qua!`
          : isConfirm
            ? `📸 Đã có ảnh màn hình (${cookCropState.img.naturalWidth}×${cookCropState.img.naturalHeight}). Hãy KÉO CHUỘT khoanh dòng "Nhấn vào màn hình để tiếp tục" hoặc tiêu đề màn sản phẩm!`
            : `📸 Đã có ảnh bếp (${cookCropState.img.naturalWidth}×${cookCropState.img.naturalHeight}). Hãy KÉO CHUỘT khoanh quanh biểu tượng món ăn cần nấu!`;
    } else {
      statusEl.textContent = isEsc
        ? `Chưa chụp ảnh — bấm "⏱️ Chụp sau 3s (bắt Esc)" rồi bấm Nấu Ăn trong game để chụp đúng nút Esc Bỏ qua!`
        : isConfirm
          ? `Chưa chụp ảnh — bấm "📸 Chụp màn hình game" khi đang đứng ở màn hình hiển thị sản phẩm được nấu sau khi bấm Esc!`
          : `Chưa chụp ảnh — bấm "📸 Chụp màn hình game" để lấy ảnh từ Petit Planet.`;
    }
  }
  _redrawCookCropCanvas();
}

function openCookCropper(mode = "dish") {
  const box = document.getElementById("cook-cropper-box");
  if (!box) return;
  box.classList.remove("hidden");
  _wireCookCropCanvas();
  setCookCropMode(mode);
}

function toggleDishCropper(forceOpen = null) {
  const box = document.getElementById("cook-cropper-box");
  if (!box) return;
  const shouldOpen = forceOpen === null ? box.classList.contains("hidden") : Boolean(forceOpen);
  box.classList.toggle("hidden", !shouldOpen);
  if (shouldOpen) {
    _wireCookCropCanvas();
    setCookCropMode(cookCropState.targetMode || "dish");
  }
}

async function captureDishPreview(switchToGame = true, delaySec = null) {
  const statusEl = document.getElementById("cook-crop-status");
  const delayVal =
    delaySec !== null && Number.isFinite(Number(delaySec))
      ? Math.max(0, Math.min(10, Number(delaySec)))
      : switchToGame
        ? 0.4
        : 0;
  if (statusEl) {
    if (delayVal >= 1.5) {
      statusEl.textContent = `⏱️ Đang chuyển sang game và chờ ${delayVal}s — hãy bấm Nấu Ăn ngay để hiện [Esc] Bỏ qua góc trên-phải!`;
    } else {
      statusEl.textContent = switchToGame
        ? "⏳ Đang chuyển sang cửa sổ Petit Planet để chụp màn hình bếp..."
        : "⏳ Đang chụp nhanh cửa sổ game...";
    }
  }
  _wireCookCropCanvas();
  try {
    const url = `/api/preview.jpg?switch=${switchToGame ? 1 : 0}&delay=${delayVal}&t=${Date.now()}`;
    const resp = await fetch(url);
    if (!resp.ok) {
      let errMsg = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        if (j.error) errMsg = j.error;
      } catch (_) {}
      throw new Error(errMsg);
    }
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(objUrl);
      cookCropState.img = img;
      cookCropState.box = null;
      _redrawCookCropCanvas();
      if (statusEl) {
        statusEl.textContent =
          cookCropState.targetMode === "cook_button"
            ? `📸 Đã chụp màn hình (${img.naturalWidth}×${img.naturalHeight}). Hãy KÉO CHUỘT khoanh quanh nút Nấu Ăn màu vàng!`
            : cookCropState.targetMode === "cook_esc"
              ? `📸 Đã chụp màn hình (${img.naturalWidth}×${img.naturalHeight}). Hãy KÉO CHUỘT khoanh gọn quanh góc trên-phải [Esc] Bỏ qua!`
              : `📸 Đã chụp màn hình (${img.naturalWidth}×${img.naturalHeight}). Hãy KÉO CHUỘT khoanh quanh biểu tượng món ăn cần nấu!`;
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(objUrl);
      if (statusEl) statusEl.textContent = "❌ Không thể hiển thị ảnh chụp màn hình game.";
    };
    img.src = objUrl;
  } catch (err) {
    if (statusEl) statusEl.textContent = "❌ Chụp màn hình thất bại: " + err.message;
    showToast("Lỗi chụp màn hình game: " + err.message);
  }
}

async function saveDishCrop() {
  const isBtn = cookCropState.targetMode === "cook_button";
  const isEsc = cookCropState.targetMode === "cook_esc";
  const isConfirm = cookCropState.targetMode === "cook_confirm";
  if (!cookCropState.img || !cookCropState.box) {
    showToast(
      isBtn
        ? "Hãy chụp màn hình game và kéo chuột khoanh vùng nút Nấu Ăn trước khi lưu!"
        : isEsc
          ? "Hãy chụp màn hình game và kéo chuột khoanh vùng [Esc] Bỏ qua trước khi lưu!"
          : isConfirm
            ? "Hãy chụp màn hình game và kéo chuột khoanh vùng màn hình sản phẩm trước khi lưu!"
            : "Hãy chụp màn hình game và kéo chuột khoanh vùng món ăn trước khi lưu!"
    );
    return;
  }
  const [nx, ny, nw, nh] = cookCropState.box;
  if (nw < 0.008 || nh < 0.008) {
    showToast(
      isBtn
        ? "Vùng khoanh nút Nấu Ăn quá nhỏ — hãy kéo khung gọn quanh nút Nấu Ăn."
        : isEsc
          ? "Vùng khoanh Esc Bỏ qua quá nhỏ — hãy kéo khung gọn quanh [Esc] Bỏ qua ở góc trên-phải."
          : isConfirm
            ? "Vùng khoanh màn hình sản phẩm quá nhỏ — hãy kéo khung gọn quanh dòng tiếp tục hoặc bảng sản phẩm."
            : "Vùng khoanh món ăn quá nhỏ — hãy kéo khung lớn hơn quanh ô món ăn."
    );
    return;
  }

  let fname = "cook_button.png";
  if (isEsc) {
    fname = "cook_esc_prompt.png";
  } else if (isConfirm) {
    fname = "cook_confirm.png";
  } else if (!isBtn) {
    const rawName = (document.getElementById("cook-dish-name")?.value || "").trim();
    const slug = rawName
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/gi, "d")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
    fname = `dish_${slug || ("mon_" + String(Date.now()).slice(-4))}.png`;
  }

  try {
    const res = await api("/api/calibrate/crop", {
      method: "POST",
      body: JSON.stringify({
        template_name: fname,
        norm_box: [
          Number(nx.toFixed(4)),
          Number(ny.toFixed(4)),
          Number(nw.toFixed(4)),
          Number(nh.toFixed(4)),
        ],
      }),
    });
    state.installedTemplates = res.templates || [];
    cookCropState.box = null;
    if (isBtn) {
      renderDishGallery();
      _redrawCookCropCanvas();
      toggleDishCropper(false);
      showToast("✅ Đã lưu ảnh nút Nấu Ăn (cook_button.png) — bot sẽ đối chiếu tìm chính xác nút này!");
    } else if (isEsc) {
      renderDishGallery();
      _redrawCookCropCanvas();
      toggleDishCropper(false);
      showToast("✅ Đã lưu ảnh Esc Bỏ qua (cook_esc_prompt.png) — hễ thấy ảnh này bot bấm Esc ngay lập tức!");
    } else if (isConfirm) {
      renderDishGallery();
      _redrawCookCropCanvas();
      toggleDishCropper(false);
      showToast("✅ Đã lưu ảnh màn hình sản phẩm (cook_confirm.png) — hễ hiện sau Esc bot click bỏ qua ngay tức thì!");
    } else {
      state.selectedDishTemplate = res.saved || fname;
      if (document.getElementById("cook-dish-name")) {
        document.getElementById("cook-dish-name").value = "";
      }
      renderDishGallery();
      await saveCookingConfig(true);
      toggleDishCropper(false);
      showToast(`✅ Đã lưu & chọn ảnh món "${_prettyDishLabel(state.selectedDishTemplate)}"!`);
    }
  } catch (err) {
    showToast(
      (isBtn ? "Lỗi lưu ảnh nút Nấu Ăn: " : isEsc ? "Lỗi lưu ảnh Esc Bỏ qua: " : isConfirm ? "Lỗi lưu ảnh màn hình sản phẩm: " : "Lỗi lưu ảnh món ăn: ") +
        err.message
    );
  }
}

async function saveCookingConfig(silent = false) {
  try {
    const mode = document.getElementById("cook-mode").value;
    const rawTarget = Number(document.getElementById("cook-target").value);
    const targetCount = Number.isFinite(rawTarget) ? Math.max(0, Math.round(rawTarget)) : 0;
    const dishTmpl = String(state.selectedDishTemplate || "").trim();
    const stepDelay = Number(document.getElementById("cook-step-delay")?.value);
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          cooking: {
            mode,
            target_dish_template: dishTmpl,
            target_count: targetCount,
            step_delay_sec: Number.isFinite(stepDelay) ? Math.max(0.1, Math.min(5.0, stepDelay)) : 0.35,
            open_kitchen_with_f: document.getElementById("cook-open-f").checked,
            open_kitchen_wait_sec: Number(document.getElementById("cook-open-wait").value) || 0.8,
            cook_anim_sec: Number(document.getElementById("cook-anim-sec").value) || 4.0,
            esc_to_summary_sec: Number(document.getElementById("cook-esc-wait").value) || 0.5,
            confirm_action: document.getElementById("cook-confirm-action").value,
            confirm_wait_sec: Number(document.getElementById("cook-confirm-wait").value) || 0.5,
            stop_on_ocr_empty: document.getElementById("cook-stop-ocr").checked,
            stop_on_static_screen: document.getElementById("cook-stop-static").checked,
            fast_skip_showcase: document.getElementById("cook-fast-skip")?.checked !== false,
            ai_adaptive_enabled: document.getElementById("cook-ai-adaptive")?.checked !== false,
            stage2_rapid_esc: document.getElementById("cook-stage2-rapid-esc")?.checked !== false,
            protect_rare_ingredients: Boolean(document.getElementById("cook-protect-rare")?.checked),
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      const dishTxt = dishTmpl ? `món "${_prettyDishLabel(dishTmpl)}"` : "món đang chọn sẵn";
      const loopTxt = targetCount > 0 ? `${targetCount} vòng` : "đến hết nguyên liệu";
      showToast(`✅ Đã lưu Nấu ăn (${dishTxt} · ${loopTxt})`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu cài đặt Nấu ăn: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartCooking() {
  try {
    await saveCookingConfig(true);
    await startTask("cooking");
  } catch (err) {
    showToast("Không thể chạy Nấu ăn: " + err.message);
  }
}

async function startTask(taskName) {
  try {
    const data = await api("/api/bot/start", {
      method: "POST",
      body: JSON.stringify({ task: taskName }),
    });
    renderStatus(data);
    showToast(`Đã khởi chạy module: ${taskName}`);
  } catch (err) {
    showToast("Không thể chạy: " + err.message);
  }
}

const FISHING_MODE_INFO = {
  stationary: {
    label: "📍 Câu tại chỗ",
    desc: "Đứng yên 1 chỗ (không di chuyển), liên tục quét bóng cá trước mặt, ngắm & tự câu.",
  },
  manual_cast: {
    label: "🖐️ Câu chủ động",
    desc: "Bạn tự chọn chỗ & quăng cần; bot chỉ canh cá cắn rồi tự giật & kéo cá (buông khi đỏ).",
  },
  beach_patrol: {
    label: "🏖️ Tự động quét bãi biển",
    desc: "Quay camera 3 góc + đi dọc bãi biển tìm bóng cá; thấy cá lập tức dừng lại câu, câu xong đi tìm tiếp.",
  },
};

function updateFishingModeHint(mode) {
  const el = document.getElementById("fish-mode-desc");
  const info = FISHING_MODE_INFO[mode] || FISHING_MODE_INFO.beach_patrol;
  if (el) el.textContent = info.desc;
}

async function saveFishingConfig(silent = false) {
  try {
    const mode = document.getElementById("fish-mode")?.value || "beach_patrol";
    updateFishingModeHint(mode);
    const autoCast = mode !== "manual_cast";
    const autoMove = mode === "beach_patrol";
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        keybinds: {
          cast_rod: "mouse_left",
          reel: "mouse_left",
        },
        tasks: {
          fishing: {
            fishing_mode: mode,
            auto_equip_rod: Boolean(document.getElementById("fish-auto-equip-rod")?.checked ?? true),
            auto_cast: autoCast,
            auto_move_spots: autoMove,
            target_quality: document.getElementById("fish-target-quality")?.value || "gold_priority",
            red_strategy: document.getElementById("fish-red-strategy")?.value || "pulse_78",
            initial_lift_sec: (document.getElementById("fish-red-strategy")?.value || "pulse_78") === "release_hold" ? 0.25 : 1.10,
            hdr_guard: Boolean(document.getElementById("fish-hdr-guard")?.checked),
          },
        },
      }),
    });
    if (res && res.config) state.config = res.config;
    if (!silent) {
      const info = FISHING_MODE_INFO[mode] || FISHING_MODE_INFO.beach_patrol;
      showToast(`✅ Đã lưu Câu cá (${info.label})!`);
    }
    return true;
  } catch (err) {
    if (!silent) showToast("Lỗi lưu cài đặt Câu cá: " + err.message);
    else throw err;
    return false;
  }
}

async function saveAndStartFishing() {
  try {
    await saveFishingConfig(true);
    await startTask("fishing");
  } catch (err) {
    showToast("Không thể chạy Câu cá: " + err.message);
  }
}

async function saveSmartNavSettings() {
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        smart_nav: {
          anti_stuck_enabled: document.getElementById("sn-stuck").checked,
          smart_camera_aim: document.getElementById("sn-aim").checked,
          smart_seek_items: document.getElementById("sn-seek").checked,
        },
      }),
    });
    showToast("Đã cập nhật cài đặt Điều hướng thông minh!");
  } catch (err) {
    showToast("Lỗi lưu Điều hướng thông minh: " + err.message);
  }
}

async function saveAutoEatSettings() {
  try {
    const foodKey = (document.getElementById("ae-key").value || "z").trim() || "z";
    const aiLearn = document.getElementById("ae-ai-learn") ? document.getElementById("ae-ai-learn").checked : true;
    const proactive = document.getElementById("ae-proactive") ? document.getElementById("ae-proactive").checked : true;
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        auto_eat: {
          enabled: document.getElementById("ae-enabled").checked,
          food_key: foodKey,
          stop_when_out_of_food: document.getElementById("ae-stop-empty").checked,
          ai_learning_enabled: aiLearn,
          proactive_stamina_eat: proactive,
        },
      }),
    });
    showToast(`Đã lưu Tự ăn khi đói (phím ${foodKey.toUpperCase()} · AI Tự học: ${aiLearn ? "BẬT" : "TẮT"})!`);
  } catch (err) {
    showToast("Lỗi lưu Tự ăn khi đói: " + err.message);
  }
}

async function resetAdaptiveAI(scope = "all") {
  const label = scope === "cooking" ? "AI Nấu ăn" : scope === "auto_eat" ? "AI Tự học ăn" : "toàn bộ AI Tự học";
  if (!confirm(`Đặt lại bộ nhớ ${label} để học lại từ đầu?`)) return;
  try {
    const res = await api("/api/ai/reset", {
      method: "POST",
      body: JSON.stringify({ scope }),
    });
    if (res && res.adaptive_ai) {
      renderAdaptiveAIStatus(res.adaptive_ai);
    }
    showToast(`🧠 Đã đặt lại bộ nhớ ${label}!`);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi đặt lại AI: " + err.message);
  }
}

function renderAdaptiveAIStatus(ai) {
  if (!ai) return;
  const ck = ai.cooking || {};
  const ae = ai.auto_eat || {};

  const ckBadge = document.getElementById("ai-cook-badge");
  const ckDetail = document.getElementById("ai-cook-detail");
  if (ckBadge) {
    if ((ck.dishes_learned || 0) > 0) {
      const savedTxt = (ck.time_saved_pct || 0) > 0 ? ` · +${ck.time_saved_pct}% nhanh` : "";
      ckBadge.textContent = `🧠 Đã học ${ck.dishes_learned} món · ${ck.avg_cycle_sec || 0}s/món${savedTxt}`;
      ckBadge.className = "badge badge-ready";
    } else {
      ckBadge.textContent = "🧠 Sẵn sàng tự học (60 FPS)";
      ckBadge.className = "badge";
    }
  }
  if (ckDetail) {
    if ((ck.dishes_learned || 0) > 0 || (ck.learned_states || 0) > 0) {
      ckDetail.textContent =
        `Độ trễ Esc tối ưu: ${ck.learned_esc_delay_ms || 320}ms · Nhịp skip: ${ck.learned_stage2_pulse_ms || 65}ms · ` +
        `Đã nhớ ${ck.learned_states || 0} trạng thái (${ck.showcase_patterns || 0} mẫu thành phẩm) · ` +
        `Bắt nhanh nút Nấu: ${ck.fast_hits || 0} lượt`;
    } else {
      ckDetail.textContent =
        "Tự động học vị trí nút Nấu Ăn (<0.15ms), độ trễ xuất hiện Esc và các màn hình thành phẩm để càng nấu càng nhanh mượt hơn.";
    }
  }

  const aeEl = document.getElementById("ae-ai-status");
  if (aeEl) {
    const total = ae.total_eats_learned || 0;
    if (total > 0) {
      const accTxt = ae.eat_success_rate_pct ? ` · ${ae.eat_success_rate_pct}% chuẩn` : "";
      const intTxt = ae.avg_eat_interval_sec > 0 ? ` · ~${Math.round(ae.avg_eat_interval_sec)}s/lần` : "";
      aeEl.textContent =
        `🧠 AI đã học ${total} lần ăn (${ae.manual_eats_learned || 0} thủ công)${accTxt} · ` +
        `ngưỡng ${ae.learned_proactive_pct || 16}% · giữ ${ae.learned_food_hold_ms || 80}ms${intTxt}`;
    } else {
      aeEl.textContent = "🧠 AI Tự học ăn: tự quan sát cả lúc bạn ăn [Z] lẫn auto-ăn để nâng cấp độ chính xác.";
    }
  }
}

async function saveFeedbackSettings() {
  try {
    await api("/api/ui/feedback", {
      method: "POST",
      body: JSON.stringify({
        hud_enabled: document.getElementById("fb-hud").checked,
        hide_hud_while_running: document.getElementById("fb-hide-running")
          ? document.getElementById("fb-hide-running").checked
          : true,
        hud_corner: document.getElementById("fb-corner").value,
        sound_enabled: document.getElementById("fb-sound").checked,
      }),
    });
    showToast("Đã cập nhật cài đặt HUD & Âm thanh!");
  } catch (err) {
    showToast("Lỗi lưu cài đặt tín hiệu: " + err.message);
  }
}

async function testGameInput() {
  showToast("Đang chuyển sang game và gửi thử phím D (300ms)...");
  try {
    const res = await api("/api/bot/test-input", {
      method: "POST",
      body: JSON.stringify({ key: "d", hold_ms: 300 }),
    });
    showToast(res.message);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi test phím: " + err.message);
    await pollStatus();
  }
}

async function focusGameWindow() {
  try {
    const res = await api("/api/window/focus", { method: "POST", body: "{}" });
    showToast(res.message || "Đã chuyển sang cửa sổ game!");
  } catch (err) {
    showToast(err.message);
  }
}

async function stopTask() {
  try {
    const data = await api("/api/bot/stop", {
      method: "POST",
      body: JSON.stringify({ emergency: false }),
    });
    renderStatus(data);
    showToast("Đã dừng tác vụ.");
  } catch (err) {
    showToast("Lỗi dừng tác vụ: " + err.message);
  }
}

function renderStatus(data) {
  state.status = data;
  if (data.selected_task) {
    highlightSelectedTask(data.selected_task);
  }
  const pill = document.getElementById("status-pill");
  const statusMap = {
    idle: ["Sẵn sàng", "pill-idle"],
    running: ["Đang chạy", "pill-running"],
    paused_focus: ["Chờ vào cửa sổ game", "pill-warn"],
    paused_verification: ["DỪNG: Cần xác minh!", "pill-danger"],
    stopped_emergency: ["DỪNG KHẨN CẤP", "pill-danger"],
    stopped_time_limit: ["Hết thời gian phiên", "pill-warn"],
    error: ["Lỗi", "pill-danger"],
  };
  const [label, cls] = statusMap[data.status] || [data.status, "pill-idle"];
  pill.textContent = label;
  pill.className = `pill ${cls}`;

  const envPill = document.getElementById("env-pill");
  envPill.textContent = data.is_windows
    ? (data.is_mock_mode ? "Windows (Mock)" : "Windows PC Live")
    : "Chế độ Preview / Mock (Non-Windows)";

  document.getElementById("status-message").textContent = data.status_message || "";
  document.getElementById("opencv-info").textContent = data.has_opencv ? "Sẵn sàng" : "Chưa cài";
  document.getElementById("ocr-info").textContent = data.has_ocr ? "Sẵn sàng" : "Tùy chọn";
  const maaInfoEl = document.getElementById("maafw-info");
  if (maaInfoEl) {
    maaInfoEl.textContent = data.has_maafw ? `v${data.maafw_version || "5.x"}` : "Fallback CV";
  }
  const maaBadgeEl = document.getElementById("maafw-status-badge");
  if (maaBadgeEl) {
    if (data.has_maafw) {
      maaBadgeEl.textContent = `MaaFW v${data.maafw_version || "5.x"} · Sẵn sàng`;
      maaBadgeEl.className = "badge badge-ready";
    } else {
      maaBadgeEl.textContent = "Chưa cài MaaFw (Fallback Pixel CV)";
      maaBadgeEl.className = "badge";
    }
  }
  const maaDetailEl = document.getElementById("maafw-backend-detail");
  if (maaDetailEl) {
    const capBk = data.capture_backend || "mss";
    const recoBk = data.recognition_backend || "Pure-Pixel CV";
    maaDetailEl.innerHTML = `Backend chụp: <strong>${escapeHtml(capBk)}</strong> · Nhận diện: <strong>${escapeHtml(recoBk)}</strong>`;
  }
  const admEl = document.getElementById("admin-info");
  if (admEl) {
    admEl.textContent = data.is_windows ? (data.is_admin ? "Có (OK)" : "Chưa (nên chạy Admin)") : "N/A";
  }
  const errBanner = document.getElementById("input-error-banner");
  if (errBanner) {
    if (data.last_input_error) {
      errBanner.textContent = "⚠️ " + data.last_input_error;
      errBanner.classList.remove("hidden");
    } else {
      errBanner.classList.add("hidden");
    }
  }

  const winEl = document.getElementById("window-info");
  if (data.window) {
    winEl.textContent = `${data.window.title} (${data.window.rect.width}x${data.window.rect.height}${data.window.is_foreground ? ", Active" : ", Nền"})`;
  } else {
    winEl.textContent = "Chưa tìm thấy cửa sổ Petit Planet";
  }

  const adminPill = document.getElementById("admin-status-pill");
  if (adminPill) {
    if (!data.is_windows || data.is_admin) {
      adminPill.textContent = data.is_windows ? "🛡️ Admin" : "🖥️ Preview";
      adminPill.className = "pill pill-running";
    } else {
      adminPill.textContent = "⚠️ Chưa Admin";
      adminPill.className = "pill pill-warn";
    }
  }

  if (data.hud_preview) {
    const hp = document.getElementById("hud-preview-pill");
    if (hp) {
      hp.innerHTML = `<span style="color:${escapeHtml(data.hud_preview.color)}">●</span> ${escapeHtml(data.hud_preview.headline)}`;
    }
  }
  if (!state._f7Saving && Array.isArray(data.f7_tasks) && data.f7_tasks.length) {
    syncHudTaskCheckboxes(data.f7_tasks);
  }

  const aeBadge = document.getElementById("ae-count-badge");
  if (aeBadge) {
    aeBadge.textContent = `Đã ăn: ${data.auto_eat_count || 0}`;
  }
  if (data.adaptive_ai) {
    renderAdaptiveAIStatus(data.adaptive_ai);
  }
  const rBadge = document.getElementById("routine-status-badge");
  if (rBadge) {
    if ((data.routine_total || 0) > 1 && data.status === "running") {
      rBadge.textContent = `Chuỗi ${data.routine_step_index}/${data.routine_total} · còn ${(data.routine_queue || []).length}`;
      rBadge.classList.remove("hidden");
    } else {
      rBadge.classList.add("hidden");
    }
  }

  if (data.hotkeys) {
    _syncHotkeyLabels(data.hotkeys);
  }

  for (const [key, info] of Object.entries(data.tasks || {})) {
    const stEl = document.getElementById(`state-${key}`);
    const mEl = document.getElementById(`metrics-${key}`);
    if (stEl) stEl.textContent = info.metrics.state || "idle";
    if (mEl) {
      const m = info.metrics;
      mEl.innerHTML = `
        <span class="metric-chip">Chu kỳ: <strong>${m.cycles_completed}</strong></span>
        <span class="metric-chip">Thao tác: <strong>${m.actions_performed}</strong></span>
        ${m.last_detection ? `<span class="metric-chip">Nhận diện: ${escapeHtml(m.last_detection)}</span>` : ""}
        ${m.last_action ? `<span class="metric-chip">Gần nhất: ${escapeHtml(m.last_action)}</span>` : ""}
      `;
    }
  }

  const logBox = document.getElementById("live-logs");
  logBox.innerHTML = (data.logs || [])
    .slice()
    .reverse()
    .map((l) => `<div class="log-line log-${escapeHtml(l.level)}">[${fmtTime(l.timestamp)}] [${escapeHtml(l.task)}] ${escapeHtml(l.message)}</div>`)
    .join("") || '<div class="muted">Chưa có nhật ký nào.</div>';

  const actBox = document.getElementById("recent-actions");
  actBox.innerHTML = (data.recent_actions || [])
    .slice()
    .reverse()
    .map((a) => `<div class="log-line">[${fmtTime(a.timestamp)}] ${escapeHtml(a.action)} → <strong>${escapeHtml(a.target)}</strong></div>`)
    .join("") || '<div class="muted">Chưa có thao tác nào được ghi nhận.</div>';
}

// ---------- Config & Pure-Pixel Diagnostics ----------
async function loadConfig() {
  const data = await api("/api/config");
  state.config = data.config;
  state.installedTemplates = data.installed_templates || [];

  const kb = state.config.keybinds || {};
  const sf = state.config.safety || {};
  const fb = state.config.feedback || {};
  const ae = state.config.auto_eat || {};
  const sn = state.config.smart_nav || {};
  const fi = state.config.tasks?.fishing || {};
  const ck = state.config.tasks?.cooking || {};
  const wn = state.config.window || {};

  if (document.getElementById("fb-hud")) {
    document.getElementById("fb-hud").checked = fb.hud_enabled !== false;
    if (document.getElementById("fb-hide-running")) {
      document.getElementById("fb-hide-running").checked = fb.hide_hud_while_running !== false;
    }
    document.getElementById("fb-corner").value = fb.hud_corner || "top-center";
    document.getElementById("fb-sound").checked = fb.sound_enabled !== false;
  }
  syncHotkeyControls(state.config);
  syncHudTaskCheckboxes(fb.hud_tasks);
  if (document.getElementById("ae-enabled")) {
    document.getElementById("ae-enabled").checked = ae.enabled !== false;
    document.getElementById("ae-key").value = ae.food_key || "z";
    document.getElementById("ae-stop-empty").checked = Boolean(ae.stop_when_out_of_food);
    if (document.getElementById("ae-ai-learn")) {
      document.getElementById("ae-ai-learn").checked = ae.ai_learning_enabled !== false;
    }
    if (document.getElementById("ae-proactive")) {
      document.getElementById("ae-proactive").checked = ae.proactive_stamina_eat !== false;
    }
  }
  if (document.getElementById("sn-stuck")) {
    document.getElementById("sn-stuck").checked = sn.anti_stuck_enabled !== false;
    document.getElementById("sn-aim").checked = sn.smart_camera_aim !== false;
    document.getElementById("sn-seek").checked = sn.smart_seek_items !== false;
  }

  document.getElementById("cfg-interact").value = kb.interact || "f";
  document.getElementById("cfg-max-min").value = sf.max_session_minutes || 60;
  document.getElementById("cfg-foreground").checked = Boolean(wn.require_foreground);
  document.getElementById("cfg-autofocus").checked = wn.auto_focus_on_start !== false;

  // Sync streamlined 3-mode Fishing controls
  if (document.getElementById("fish-mode")) {
    let fmode = fi.fishing_mode;
    if (!["stationary", "manual_cast", "beach_patrol"].includes(fmode)) {
      const autoCast = fi.auto_cast !== undefined ? Boolean(fi.auto_cast) : fi.fishing_mode !== "assist_reel_only";
      if (!autoCast) fmode = "manual_cast";
      else if (fi.auto_move_spots === false) fmode = "stationary";
      else fmode = "beach_patrol";
    }
    document.getElementById("fish-mode").value = fmode;
    updateFishingModeHint(fmode);
    if (document.getElementById("fish-auto-equip-rod")) {
      document.getElementById("fish-auto-equip-rod").checked = fi.auto_equip_rod !== false;
    }
    if (document.getElementById("fish-target-quality")) {
      document.getElementById("fish-target-quality").value = fi.target_quality || "gold_priority";
    }
    if (document.getElementById("fish-red-strategy")) {
      document.getElementById("fish-red-strategy").value = fi.red_strategy || "pulse_78";
    }
    if (document.getElementById("fish-hdr-guard")) {
      document.getElementById("fish-hdr-guard").checked = Boolean(fi.hdr_guard);
    }
  }
  // Sync inline Explore Assist controls
  const ex = state.config.tasks?.explore_assist || {};
  if (document.getElementById("exp-hotkey")) {
    document.getElementById("exp-mode").value = ex.mode || "resident";
    document.getElementById("exp-hotkey").value = sf.resident_hotkey || "mouse_x1";
    document.getElementById("exp-food-key").value = ex.food_hotkey || "z";
    document.getElementById("exp-blacklist").value = (ex.pickup_blacklist || []).join(", ");
    document.getElementById("exp-whitelist").value = (ex.pickup_whitelist || []).join(", ");
    document.getElementById("exp-auto-pickup").checked = ex.auto_pickup !== false;
    document.getElementById("exp-pickup-all").checked = ex.pickup_all !== false;
    document.getElementById("exp-pickup-ocr").checked = ex.pickup_ocr_enabled !== false;
    if (document.getElementById("exp-pickup-action")) {
      document.getElementById("exp-pickup-action").value = ex.pickup_action || "hold_vacuum";
    }
    if (document.getElementById("exp-hold-ms")) {
      document.getElementById("exp-hold-ms").value = ex.hold_pickup_ms ?? 1000;
    }
    document.getElementById("exp-auto-dialogue").checked = ex.auto_dialogue !== false;
    if (document.getElementById("exp-auto-hook")) {
      document.getElementById("exp-auto-hook").checked = ex.auto_hook_bite !== false;
    }
    document.getElementById("exp-auto-eat").checked = Boolean(ex.auto_eat_stamina);
    if (document.getElementById("exp-route-loop")) {
      document.getElementById("exp-route-loop").checked = Boolean(ex.route_loop);
    }
  }
  // Sync inline Cooking controls & dish photo gallery
  state.selectedDishTemplate = ck.target_dish_template || "";
  if (document.getElementById("cook-mode")) {
    document.getElementById("cook-mode").value = ck.mode || "petit_loop";
    document.getElementById("cook-target").value = ck.target_count ?? 0;
    if (document.getElementById("cook-step-delay")) {
      document.getElementById("cook-step-delay").value = ck.step_delay_sec ?? 0.35;
    }
    document.getElementById("cook-anim-sec").value = ck.cook_anim_sec || 4.0;
    document.getElementById("cook-confirm-action").value = ck.confirm_action || "esc_then_click";
    document.getElementById("cook-open-f").checked = ck.open_kitchen_with_f !== false;
    document.getElementById("cook-stop-ocr").checked = ck.stop_on_ocr_empty !== false;
    if (document.getElementById("cook-fast-skip")) {
      document.getElementById("cook-fast-skip").checked = ck.fast_skip_showcase !== false;
    }
    if (document.getElementById("cook-ai-adaptive")) {
      document.getElementById("cook-ai-adaptive").checked = ck.ai_adaptive_enabled !== false;
    }
    if (document.getElementById("cook-stage2-rapid-esc")) {
      document.getElementById("cook-stage2-rapid-esc").checked = ck.stage2_rapid_esc !== false;
    }
    if (document.getElementById("cook-protect-rare")) {
      document.getElementById("cook-protect-rare").checked = Boolean(ck.protect_rare_ingredients);
    }
    document.getElementById("cook-open-wait").value = ck.open_kitchen_wait_sec ?? 0.8;
    document.getElementById("cook-esc-wait").value = ck.esc_to_summary_sec ?? 0.5;
    document.getElementById("cook-confirm-wait").value = ck.confirm_wait_sec ?? 0.5;
    document.getElementById("cook-stop-static").checked = ck.stop_on_static_screen !== false;
  }
  renderDishGallery();
  // Sync Rhythm Dance (Galactic Bazaar) controls & calibrated lane zones
  const rd = state.config.tasks?.rhythm_dance || {};
  if (document.getElementById("rhythm-mode")) {
    document.getElementById("rhythm-mode").value = rd.mode || "lane_pulse";
    document.getElementById("rhythm-keys").value = rd.key_preset || "awd";
    document.getElementById("rhythm-diff").value = rd.difficulty || "medium";
    document.getElementById("rhythm-sens").value = rd.sensitivity ?? 0.58;
    document.getElementById("rhythm-offset").value = rd.timing_offset_ms ?? 0;
    document.getElementById("rhythm-auto-continue").checked = rd.auto_continue !== false;
    const savedZones = rd.lane_zones && typeof rd.lane_zones === "object" ? rd.lane_zones : null;
    if (savedZones) {
      rhythmCalibState.zones = {};
      for (const [k, v] of Object.entries(savedZones)) {
        if (Array.isArray(v) && v.length >= 2) rhythmCalibState.zones[k] = v.map(Number);
      }
    }
    _syncRhythmZoneButtons();
  }
  // Sync Wood Chopping controls
  const wc = state.config.tasks?.wood_chop || {};
  if (document.getElementById("wood-mode")) {
    document.getElementById("wood-mode").value = wc.mode || "spot_assist";
    if (document.getElementById("wood-pickup-mode")) {
      document.getElementById("wood-pickup-mode").value = wc.pickup_mode || "proactive_scan";
    }
    if (document.getElementById("wood-scan-around")) {
      document.getElementById("wood-scan-around").checked = wc.scan_around_enabled !== false;
    }
    if (document.getElementById("wood-input-mode")) {
      document.getElementById("wood-input-mode").value = wc.chop_input_mode || "tap";
    }
    document.getElementById("wood-swings").value = wc.swings_per_tree ?? 3;
    document.getElementById("wood-hold-f").value = wc.hold_pickup_ms ?? 1200;
    document.getElementById("wood-extra-vac").checked = wc.auto_extra_vacuum !== false;
    document.getElementById("wood-next-wait").value = wc.next_tree_wait_sec ?? 1.8;
    document.getElementById("wood-target").value = wc.target_trees ?? 0;
    document.getElementById("wood-grid-cols").value = wc.grid_cols ?? 4;
    document.getElementById("wood-grid-rows").value = wc.grid_rows ?? 3;
    document.getElementById("wood-step-ms").value = wc.step_move_ms ?? 650;
    document.getElementById("wood-swing-sec").value = wc.swing_interval_sec ?? 1.15;
    if (document.getElementById("wood-settle-sec")) {
      document.getElementById("wood-settle-sec").value = wc.drop_settle_sec ?? 0.95;
    }
    document.getElementById("wood-route-loop").checked = Boolean(wc.route_loop);
  }
  // Sync AI UNO (Amira) controls
  const un = state.config.tasks?.uno_auto || {};
  if (document.getElementById("uno-engine")) {
    document.getElementById("uno-engine").value = un.ai_engine || "local_ai";
    document.getElementById("uno-style").value = un.playstyle || "balanced";
    document.getElementById("uno-gemini-key").value = un.gemini_api_key || "";
    document.getElementById("uno-autoplay").checked = un.auto_play !== false;
    document.getElementById("uno-stack").checked = un.allow_stack_draw !== false;
    document.getElementById("uno-shout").checked = un.auto_shout_uno !== false;
    const gestureVal = un.play_gesture || (un.double_click_play ? "double_click" : "drag_to_discard");
    if (document.getElementById("uno-play-gesture")) {
      document.getElementById("uno-play-gesture").value = gestureVal;
    }
    if (document.getElementById("uno-drag-ms")) {
      document.getElementById("uno-drag-ms").value = un.drag_duration_ms ?? 340;
    }
    document.getElementById("uno-delay").value = un.turn_delay_sec ?? 1.2;
    if (un.table_points && typeof un.table_points === "object") {
      for (const k of UNO_PT_ORDER) {
        if (Array.isArray(un.table_points[k]) && un.table_points[k].length >= 2) {
          unoCalibState.points[k] = un.table_points[k].map(Number);
        }
      }
    }
    _syncUnoPickButtons();
  }
  // Sync Auto Instrument Music Player controls
  const mp = state.config.tasks?.music_player || {};
  if (document.getElementById("music-instrument")) {
    document.getElementById("music-instrument").value = mp.instrument || "guitar_chords";
    document.getElementById("music-title").value = mp.song_title || "Nơi Này Có Anh";
    document.getElementById("music-sheet").value = mp.song_sheet || "";
    document.getElementById("music-bpm").value = mp.bpm ?? 96;
    document.getElementById("music-beats").value = mp.beats_per_chord ?? 4;
    const strumAlias = { ballad_2: "slow_surf", pop_4: "ballad_quat" };
    document.getElementById("music-strum").value = strumAlias[mp.strum_pattern] || mp.strum_pattern || "slow_surf";
    document.getElementById("music-transpose").checked = mp.auto_transpose !== false;
    document.getElementById("music-loop").checked = Boolean(mp.loop_song);
    renderMusicKeymapBar();
    previewMusicSheet();
  }
  // Sync MaaFramework Engine controls
  const mf = state.config.maafw || {};
  if (document.getElementById("maafw-screencap-method")) {
    document.getElementById("maafw-screencap-method").value = mf.screencap_method || "framepool";
    document.getElementById("maafw-capture-toggle").checked = mf.enabled !== false && mf.use_for_capture !== false;
    document.getElementById("maafw-reco-toggle").checked = mf.enabled !== false && mf.use_for_recognition !== false;
  }
}

async function saveMaafwConfig() {
  try {
    const useCap = Boolean(document.getElementById("maafw-capture-toggle")?.checked);
    const useReco = Boolean(document.getElementById("maafw-reco-toggle")?.checked);
    const method = document.getElementById("maafw-screencap-method")?.value || "framepool";
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        maafw: {
          enabled: useCap || useReco,
          use_for_capture: useCap,
          use_for_recognition: useReco,
          screencap_method: method,
        },
      }),
    });
    await Promise.all([loadConfig(), pollStatus()]);
    showToast(`⚡ Đã áp dụng MaaFramework (${method}, capture=${useCap ? "ON" : "OFF"}, C++ reco=${useReco ? "ON" : "OFF"})!`);
  } catch (err) {
    showToast("Lỗi lưu cấu hình MaaFramework: " + err.message);
  }
}

async function saveQuickConfig(e) {
  e.preventDefault();
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        keybinds: {
          interact: document.getElementById("cfg-interact").value.trim(),
        },
        safety: {
          max_session_minutes: Number(document.getElementById("cfg-max-min").value),
        },
        window: {
          require_foreground: document.getElementById("cfg-foreground").checked,
          auto_focus_on_start: document.getElementById("cfg-autofocus").checked,
        },
      }),
    });
    await loadConfig();
    showToast("Đã lưu cấu hình vào config/user_config.json!");
  } catch (err) {
    showToast("Lỗi lưu cấu hình: " + err.message);
  }
}

async function runPixelDiagnostics(switchToGame = true) {
  const listEl = document.getElementById("pixel-diag-list");
  const sumEl = document.getElementById("pixel-diag-summary");
  if (sumEl) sumEl.textContent = "Đang quét 11 cảm biến pixel trực tiếp trên khung hình game...";
  try {
    const data = await api(`/api/pixel/diagnostics?switch=${switchToGame ? 1 : 0}`);
    if (!data.ok) {
      if (sumEl) sumEl.textContent = data.error || "Chưa quét được pixel.";
      if (listEl) listEl.innerHTML = `<div class="muted">${escapeHtml(data.error || "Chưa có khung hình game.")}</div>`;
      showToast(data.error || "Chưa có khung hình game.");
      return;
    }
    const checks = data.checks || [];
    const hits = checks.filter((c) => c.found).length;
    if (sumEl) {
      sumEl.textContent = `⚡ Quét xong ${checks.length} cảm biến pixel (${data.width}×${data.height}) trong ${data.total_ms}ms · Phát hiện ${hits} tín hiệu!`;
    }
    if (listEl) {
      listEl.innerHTML = checks
        .map((c) => `
          <div class="item-row">
            <div>
              <div class="item-title">${escapeHtml(c.label)}</div>
              <div class="item-sub">${escapeHtml(c.detail)} · <strong>${c.ms}ms</strong></div>
            </div>
            <span class="badge ${c.found ? "badge-ready" : ""}">${c.found ? `THẤY (${Math.round((c.confidence || 0) * 100)}%)` : `${c.ms}ms`}</span>
          </div>
        `)
        .join("");
    }
    showToast(`⚡ Quét ${checks.length} cảm biến pixel xong trong ${data.total_ms}ms!`);
  } catch (err) {
    if (sumEl) sumEl.textContent = "Lỗi quét pixel: " + err.message;
    showToast("Lỗi quét pixel: " + err.message);
  }
}

async function refreshWindowsList() {
  try {
    const data = await api("/api/windows");
    const sel = document.getElementById("window-select");
    const list = data.windows || [];
    if (!list.length) {
      sel.innerHTML = '<option value="">(Không có danh sách cửa sổ — đang chạy Mock/Non-Windows)</option>';
      return;
    }
    sel.innerHTML = list
      .map((w) => {
        const selected = w.hwnd === data.matched_hwnd ? "selected" : "";
        const mark = w.hwnd === data.matched_hwnd ? "★ " : "";
        return `<option value="${escapeHtml(w.title)}" ${selected}>${mark}${escapeHtml(w.title)} (${w.width}x${w.height})</option>`;
      })
      .join("");
  } catch (err) {
    showToast("Không quét được cửa sổ: " + err.message);
  }
}

async function selectGameWindow() {
  const title = document.getElementById("window-select").value;
  if (!title) {
    showToast("Hãy chọn một cửa sổ game trong danh sách.");
    return;
  }
  try {
    const res = await api("/api/window/select", {
      method: "POST",
      body: JSON.stringify({ title }),
    });
    if (res.status) renderStatus(res.status);
    await refreshWindowsList();
    showToast(`Đã đặt cửa sổ game: ${title}`);
  } catch (err) {
    showToast("Lỗi đặt cửa sổ game: " + err.message);
  }
}

// ---------- Companion Data ----------
async function loadCompanion() {
  const data = await api("/api/companion/summary");
  state.companion = data;
  renderCompanion();
}

function renderCompanion() {
  const c = state.companion;
  if (!c) return;

  // Daily tasks
  const pct = c.daily_total > 0 ? Math.round((c.daily_completed / c.daily_total) * 100) : 0;
  document.getElementById("daily-progress").textContent = `${c.daily_completed} / ${c.daily_total} (${pct}%)`;
  document.getElementById("daily-progress-fill").style.width = `${pct}%`;

  document.getElementById("daily-list").innerHTML = c.daily_tasks
    .map((t) => `
      <div class="item-row ${t.completed ? "done" : ""}">
        <label style="display:flex;align-items:center;gap:10px;cursor:pointer;flex:1;">
          <input type="checkbox" ${t.completed ? "checked" : ""} onchange="toggleDaily(${t.id})" />
          <div>
            <div class="item-title">${escapeHtml(t.title)}</div>
            <div class="item-sub">${escapeHtml(t.category)} ${t.notes ? "· " + escapeHtml(t.notes) : ""}</div>
          </div>
        </label>
        <button class="btn btn-secondary btn-sm" onclick="deleteCompanion('daily', ${t.id})">✕</button>
      </div>
    `)
    .join("");

  // Crop timers
  renderCropsOnly();
}

function renderCropsOnly() {
  const c = state.companion;
  if (!c) return;
  const nowSec = Date.now() / 1000;
  let readyCount = 0;
  const html = c.crop_timers
    .map((crop) => {
      const rem = Math.max(0, crop.ready_at - nowSec);
      const isReady = rem <= 0;
      if (isReady) readyCount++;
      return `
        <div class="item-row">
          <div>
            <div class="item-title">🌱 ${escapeHtml(crop.crop_name)} ${crop.plot_label ? `<span class="muted">(${escapeHtml(crop.plot_label)})</span>` : ""}</div>
            <div class="item-sub">Thu hoạch dự kiến: ${escapeHtml(crop.ready_at_iso)}</div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <span class="badge ${isReady ? "badge-ready" : ""}">${isReady ? "Sẵn sàng thu hoạch!" : fmtDuration(rem)}</span>
            <button class="btn btn-sm btn-primary" onclick="harvestCrop(${crop.id})">Thu hoạch</button>
          </div>
        </div>
      `;
    })
    .join("");
  document.getElementById("crops-list").innerHTML = html || '<div class="muted">Chưa có cây nào đang trồng. Hãy thêm cây mới bên dưới để đếm giờ.</div>';
  document.getElementById("crops-ready-badge").textContent = `${readyCount} sẵn sàng`;
}

// Companion mutations
async function toggleDaily(id) {
  await api(`/api/companion/daily/${id}/toggle`, { method: "POST", body: "{}" });
  await loadCompanion();
}
async function addDailyTask(e) {
  e.preventDefault();
  await api("/api/companion/daily", {
    method: "POST",
    body: JSON.stringify({
      title: document.getElementById("new-daily-title").value,
      category: document.getElementById("new-daily-cat").value,
    }),
  });
  document.getElementById("new-daily-title").value = "";
  await loadCompanion();
}
async function addCropTimer(e) {
  e.preventDefault();
  await api("/api/companion/crops", {
    method: "POST",
    body: JSON.stringify({
      crop_name: document.getElementById("new-crop-name").value,
      plot_label: document.getElementById("new-crop-plot").value,
      growth_minutes: Number(document.getElementById("new-crop-min").value),
    }),
  });
  document.getElementById("new-crop-name").value = "";
  document.getElementById("new-crop-plot").value = "";
  await loadCompanion();
}
async function harvestCrop(id) {
  await api(`/api/companion/crops/${id}/harvest`, { method: "POST", body: "{}" });
  await loadCompanion();
  showToast("Đã đánh dấu thu hoạch cây trồng!");
}
async function deleteCompanion(resource, id) {
  await api(`/api/companion/${resource}/${id}`, { method: "DELETE" });
  await loadCompanion();
}

// ---------- Live Reset & Market Countdowns ----------
function renderLiveCountdowns() {
  const el = document.getElementById("timer-reset-pill");
  if (!el) return;
  const now = new Date();
  const nextReset = new Date(now);
  nextReset.setHours(4, 0, 0, 0);
  if (nextReset <= now) nextReset.setDate(nextReset.getDate() + 1);
  const resetSec = Math.max(0, Math.floor((nextReset - now) / 1000));

  const marketHours = [4, 12, 20];
  let nextMarket = null;
  for (const hr of marketHours) {
    const cand = new Date(now);
    cand.setHours(hr, 0, 0, 0);
    if (cand > now) {
      nextMarket = cand;
      break;
    }
  }
  if (!nextMarket) {
    nextMarket = new Date(now);
    nextMarket.setDate(nextMarket.getDate() + 1);
    nextMarket.setHours(4, 0, 0, 0);
  }
  const marketSec = Math.max(0, Math.floor((nextMarket - now) / 1000));
  el.textContent = `⏳ Reset 04:00: ${fmtDuration(resetSec)} · 🛒 Chợ: ${fmtDuration(marketSec)}`;
}

// ---------- Flower Crossbreeding Workbench ----------
async function loadFlowerWorkbench() {
  try {
    const data = await api("/api/flowers/workbench");
    state.flowers = data;
    renderFlowerWorkbench();
  } catch (_) {}
}

function renderFlowerWorkbench() {
  const fw = state.flowers;
  if (!fw) return;
  const byId = Object.fromEntries(fw.catalog.map((f) => [f.id, f]));

  // Populate target hybrid dropdown
  const hybrids = fw.catalog.filter((f) => f.tier >= 1);
  const tSel = document.getElementById("flower-target-select");
  if (tSel && !tSel.options.length) {
    tSel.innerHTML = hybrids
      .map((f) => `<option value="${escapeHtml(f.id)}">${escapeHtml(f.name)} (F${f.tier} · ~${f.dough} Dough)</option>`)
      .join("");
  }

  // Populate simulator parent selectors
  const paSel = document.getElementById("sim-parent-a");
  const pbSel = document.getElementById("sim-parent-b");
  if (paSel && !paSel.options.length) {
    const opts = fw.catalog
      .map((f) => `<option value="${escapeHtml(f.id)}">${escapeHtml(f.name)} (${escapeHtml(f.family.split("(")[0].trim())})</option>`)
      .join("");
    paSel.innerHTML = opts;
    pbSel.innerHTML = opts;
    paSel.value = "rose_orange";
    pbSel.value = "rose_purple";
    generateFlowerLayout();
  }

  renderFlowerTargetRecipes();

  // All recipes list
  const allEl = document.getElementById("flower-all-recipes");
  if (allEl) {
    allEl.innerHTML = fw.recipes
      .map((r) => {
        const pa = byId[r.parent_a] || { name: r.parent_a, hex: "#888" };
        const pb = byId[r.parent_b] || { name: r.parent_b, hex: "#888" };
        const out = byId[r.offspring] || { name: r.offspring, hex: "#fff", dough: 12 };
        return `
          <div class="item-row">
            <div>
              <div class="item-title">
                <span class="flower-swatch" style="background:${escapeHtml(pa.hex)}"></span>${escapeHtml(pa.name)}
                +
                <span class="flower-swatch" style="background:${escapeHtml(pb.hex)}"></span>${escapeHtml(pb.name)}
                →
                <span class="flower-swatch" style="background:${escapeHtml(out.hex)}"></span><strong>${escapeHtml(out.name)}</strong>
              </div>
              <div class="item-sub">Tỷ lệ: ${escapeHtml(r.chance)} · Bán ~${out.dough} Dough · ${escapeHtml(r.tip)}</div>
            </div>
            <button class="btn btn-secondary btn-sm" onclick="applyRecipeToSimulator('${escapeHtml(r.parent_a)}','${escapeHtml(r.parent_b)}')">📐 Xếp vườn</button>
          </div>
        `;
      })
      .join("");
  }

  // Collection tracker
  const pct = fw.total_count > 0 ? Math.round((fw.collected_count / fw.total_count) * 100) : 0;
  const pBadge = document.getElementById("flower-coll-progress");
  const pFill = document.getElementById("flower-coll-fill");
  if (pBadge) pBadge.textContent = `${fw.collected_count} / ${fw.total_count} (${pct}%)`;
  if (pFill) pFill.style.width = `${pct}%`;

  const collGrid = document.getElementById("flower-collection-grid");
  if (collGrid) {
    collGrid.innerHTML = fw.families
      .map((fam) => {
        const items = fw.catalog.filter((f) => f.family === fam);
        return `
          <div class="neighbor-card">
            <div class="card-head"><strong>🌸 ${escapeHtml(fam)}</strong><span class="badge">${items.filter((i) => i.collected).length}/${items.length}</span></div>
            <div class="list-stack">
              ${items
                .map(
                  (f) => `
                  <label class="item-row ${f.collected ? "done" : ""}" style="cursor:pointer;">
                    <span style="display:flex;align-items:center;gap:6px;">
                      <input type="checkbox" ${f.collected ? "checked" : ""} onchange="toggleFlowerCollected('${escapeHtml(f.id)}')" />
                      <span class="flower-swatch" style="background:${escapeHtml(f.hex)}"></span>
                      <span class="item-title" style="font-size:13px;">${escapeHtml(f.name)}</span>
                    </span>
                    <span class="badge">${f.tier === 0 ? "Dại" : "F" + f.tier} · ${f.dough}D</span>
                  </label>
                `
                )
                .join("")}
            </div>
          </div>
        `;
      })
      .join("");
  }
}

async function renderFlowerTargetRecipes() {
  const tSel = document.getElementById("flower-target-select");
  const outEl = document.getElementById("flower-target-result");
  if (!tSel || !outEl || !tSel.value) return;
  try {
    const data = await api(`/api/flowers/workbench?target=${encodeURIComponent(tSel.value)}`);
    const recs = data.target_recipes || [];
    if (!recs.length) {
      outEl.innerHTML = '<div class="muted">Hoa cơ bản (mua hạt giống hoặc hái hoa dại).</div>';
      return;
    }
    outEl.innerHTML = recs
      .map((r) => {
        const pre = (r.prerequisites || [])
          .map((p) => `<div>↳ Cần lai trước: <strong>${escapeHtml(p.offspring)}</strong> = ${escapeHtml(p.parent_a)} + ${escapeHtml(p.parent_b)}</div>`)
          .join("");
        return `
          <div class="hint-box" style="margin-top:0;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div>
                <span class="flower-swatch" style="background:${escapeHtml(r.parent_a.hex)}"></span><strong>${escapeHtml(r.parent_a.name)}</strong>
                +
                <span class="flower-swatch" style="background:${escapeHtml(r.parent_b.hex)}"></span><strong>${escapeHtml(r.parent_b.name)}</strong>
                →
                <span class="flower-swatch" style="background:${escapeHtml(r.offspring.hex)}"></span><strong>${escapeHtml(r.offspring.name)}</strong>
              </div>
              <button class="btn btn-primary btn-sm" onclick="applyRecipeToSimulator('${escapeHtml(r.parent_a.id)}','${escapeHtml(r.parent_b.id)}')">📐 Nạp vào Sơ đồ vườn</button>
            </div>
            <div class="item-sub" style="margin-top:4px;color:var(--text);">Tỷ lệ: <strong>${escapeHtml(r.chance)}</strong> · Giá bán: <strong>~${r.offspring.dough} Dough</strong> · ${escapeHtml(r.tip)}</div>
            ${pre ? `<div class="item-sub" style="margin-top:4px;color:var(--warn);">${pre}</div>` : ""}
          </div>
        `;
      })
      .join("");
  } catch (_) {}
}

function applyRecipeToSimulator(parentA, parentB) {
  const pa = document.getElementById("sim-parent-a");
  const pb = document.getElementById("sim-parent-b");
  if (pa) pa.value = parentA;
  if (pb) pb.value = parentB;
  generateFlowerLayout();
  showToast("Đã nạp cặp bố mẹ vào Trình mô phỏng sơ đồ vườn!");
}

async function generateFlowerLayout() {
  try {
    const res = await api("/api/flowers/layout", {
      method: "POST",
      body: JSON.stringify({
        rows: Number(document.getElementById("sim-rows").value) || 5,
        cols: Number(document.getElementById("sim-cols").value) || 5,
        parent_a: document.getElementById("sim-parent-a").value,
        parent_b: document.getElementById("sim-parent-b").value,
        pattern: document.getElementById("sim-pattern").value,
      }),
    });
    const st = res.stats;
    const expTxt = (res.expected_offspring || []).map((o) => o.name).join(", ") || "Tùy biến";
    document.getElementById("flower-sim-stats").innerHTML = `
      <span class="metric-chip">Hoa A: <strong>${st.parent_a_count}</strong></span>
      <span class="metric-chip">Hoa B: <strong>${st.parent_b_count}</strong></span>
      <span class="metric-chip">✨ Ô nảy mầm lai: <strong>${st.active_breeding_slots}</strong></span>
      <span class="metric-chip">Hiệu suất: <strong>${st.efficiency_pct}%</strong></span>
      <span class="metric-chip">Hoa con dự kiến: <strong>${escapeHtml(expTxt)}</strong></span>
    `;
    const gridEl = document.getElementById("flower-grid-view");
    gridEl.style.gridTemplateColumns = `repeat(${res.cols}, 52px)`;
    gridEl.innerHTML = res.grid
      .flat()
      .map((cell) => {
        if (cell.role === "A" || cell.role === "B") {
          return `<div class="flower-cell" title="${escapeHtml(cell.name)}"><span class="flower-dot" style="background:${escapeHtml(cell.hex)}"></span><span>${cell.role}</span></div>`;
        }
        return `<div class="flower-cell ${cell.active_slot ? "slot-active" : ""}" title="${escapeHtml(cell.name)}">${cell.active_slot ? "✨" : "·"}</div>`;
      })
      .join("");
  } catch (err) {
    showToast("Lỗi tạo sơ đồ vườn: " + err.message);
  }
}

async function toggleFlowerCollected(flowerId) {
  try {
    await api("/api/flowers/toggle", {
      method: "POST",
      body: JSON.stringify({ flower_id: flowerId }),
    });
    await loadFlowerWorkbench();
  } catch (err) {
    showToast("Lỗi cập nhật bộ sưu tập hoa: " + err.message);
  }
}

// ---------- System Tray Hide ----------
async function hideToTray() {
  try {
    const res = await api("/api/system/hide-to-tray", { method: "POST", body: "{}" });
    showToast(res.message || "📥 Đã ẩn xuống khay hệ thống! Nhấp chuột phải -> Open để mở lại.");
  } catch (err) {
    showToast("Không thể ẩn xuống khay: " + err.message);
  }
}

// ---------- GitHub Auto-Updater ----------
let updatePollTimer = null;

function renderUpdateStatus(st) {
  if (!st) return;
  const navBadge = document.getElementById("nav-update-badge");
  const badge = document.getElementById("upd-ver-badge");
  const curEl = document.getElementById("upd-current-ver");
  const latestEl = document.getElementById("upd-latest-ver");
  const assetEl = document.getElementById("upd-asset-meta");
  const notesEl = document.getElementById("upd-release-notes");
  const openRelEl = document.getElementById("btn-open-release");
  const msgEl = document.getElementById("upd-status-msg");
  const progWrap = document.getElementById("upd-progress-wrap");
  const progFill = document.getElementById("upd-progress-fill");
  const applyBtn = document.getElementById("btn-apply-update");
  const checkBtn = document.getElementById("btn-check-update");

  const cur = st.current_version || badge?.textContent || "v2.0.0";
  const latest = st.latest_version || "";
  if (curEl) curEl.textContent = cur;
  if (latestEl) latestEl.textContent = latest || (st.state === "checking" ? "Đang kiểm tra..." : cur);
  if (assetEl) {
    assetEl.textContent = st.asset_name
      ? `${st.asset_name}${st.total_mb ? ` (${st.total_mb} MB)` : ""}`
      : "—";
  }
  if (openRelEl && st.release_url) openRelEl.href = st.release_url;
  if (notesEl && st.release_notes) notesEl.textContent = st.release_notes;

  if (badge) {
    badge.textContent = st.update_available && latest ? `${cur} → ${latest}` : cur;
    badge.className = st.update_available ? "badge badge-ready" : "badge";
  }
  if (navBadge) {
    const busyNav = st.state === "downloading" || st.state === "extracting" || st.state === "applying";
    if (busyNav) {
      navBadge.textContent = `${st.progress_pct || 0}%`;
      navBadge.classList.remove("hidden");
    } else if (st.update_available && latest) {
      navBadge.textContent = latest;
      navBadge.classList.remove("hidden");
    } else {
      navBadge.classList.add("hidden");
    }
  }
  if (msgEl) msgEl.textContent = st.message || "";

  const busy = st.state === "downloading" || st.state === "extracting" || st.state === "applying";
  if (progWrap && progFill) {
    progWrap.classList.toggle("hidden", !busy);
    progFill.style.width = `${Math.max(0, Math.min(100, Number(st.progress_pct || 0)))}%`;
  }
  if (checkBtn) checkBtn.disabled = busy || st.state === "checking";
  if (applyBtn) {
    applyBtn.disabled = busy;
    applyBtn.textContent = busy
      ? `⏳ Đang cập nhật ${st.progress_pct || 0}%...`
      : st.update_available
        ? `⬇️ Tải & Cập nhật ${latest}`
        : "⬇️ Tải lại bản mới nhất";
  }

  if (busy && !updatePollTimer) {
    updatePollTimer = setInterval(pollUpdateStatus, 600);
  } else if (!busy && updatePollTimer) {
    clearInterval(updatePollTimer);
    updatePollTimer = null;
  }
}

async function pollUpdateStatus() {
  try {
    const st = await api("/api/update/status");
    renderUpdateStatus(st);
  } catch (_) {}
}

async function checkForUpdates(showNotify = false) {
  try {
    const st = await api("/api/update/check", { method: "POST", body: "{}" });
    renderUpdateStatus(st);
    if (showNotify && st.message) showToast(st.message);
  } catch (err) {
    if (showNotify) showToast("Lỗi kiểm tra cập nhật: " + err.message);
  }
}

async function applyAutoUpdate() {
  try {
    const curSt = await api("/api/update/status");
    const targetVer = curSt.latest_version || "mới nhất";
    if (
      !confirm(
        `Tự động tải phiên bản ${targetVer} từ GitHub, ghi đè ứng dụng cũ và tự khởi động lại?\n(Cài đặt, lịch sử và ảnh mẫu của bạn được giữ nguyên 100%)`
      )
    ) {
      return;
    }
    const st = await api("/api/update/apply", {
      method: "POST",
      body: JSON.stringify({ force: !curSt.update_available }),
    });
    renderUpdateStatus(st);
    showToast(st.message || "Đang tải bản cập nhật...");
  } catch (err) {
    showToast("Lỗi khi cập nhật: " + err.message);
  }
}

// ---------- Offline Planning Workbenches (N-P-K Compost + Reverse Recipe Finder) ----------
const wbState = {
  catalog: null,
  ownedIngredients: new Set(["wheat", "butter", "egg", "milk", "mushroom", "salt"]),
};

async function loadWorkbenches() {
  try {
    const cat = await api("/api/workbenches/catalog");
    wbState.catalog = cat;
    const presetBox = document.getElementById("compost-presets");
    if (presetBox && Array.isArray(cat.compost_presets)) {
      presetBox.innerHTML = cat.compost_presets
        .map(
          (p) =>
            `<button class="wb-chip" onclick="applyCompostPreset(${p.n}, ${p.p}, ${p.k}, ${p.max_items})">${escapeHtml(p.name)}</button>`
        )
        .join("");
    }
    renderWorkbenchIngredients();
    await Promise.all([solveCompostNow(), searchWorkbenchRecipes()]);
  } catch (_) {}
}

function applyCompostPreset(n, p, k, maxItems) {
  const elN = document.getElementById("wb-npk-n");
  const elP = document.getElementById("wb-npk-p");
  const elK = document.getElementById("wb-npk-k");
  const elM = document.getElementById("wb-npk-max");
  if (elN) elN.value = n;
  if (elP) elP.value = p;
  if (elK) elK.value = k;
  if (elM) elM.value = maxItems;
  solveCompostNow();
}

async function solveCompostNow() {
  const box = document.getElementById("compost-solutions");
  if (!box) return;
  try {
    const res = await api("/api/workbenches/compost", {
      method: "POST",
      body: JSON.stringify({
        n: Number(document.getElementById("wb-npk-n")?.value || 6),
        p: Number(document.getElementById("wb-npk-p")?.value || 6),
        k: Number(document.getElementById("wb-npk-k")?.value || 6),
        max_items: Number(document.getElementById("wb-npk-max")?.value || 6),
      }),
    });
    const sols = res.solutions || [];
    if (!sols.length) {
      box.innerHTML = `<div class="muted small">Không có tổ hợp nào đạt [${res.target_npk.join("-")}] trong tối đa ${res.max_items} món — hãy tăng số món tối đa.</div>`;
      return;
    }
    box.innerHTML = sols
      .map((s, idx) => {
        const itemsTxt = s.items.map((it) => `<strong>${it.qty}×</strong> ${escapeHtml(it.name)}`).join(" + ");
        const badge = s.zero_overflow
          ? `<span class="badge badge-ready">✅ 0 tràn</span>`
          : `<span class="badge">Tràn +${s.overflow}</span>`;
        return `
          <div class="wb-sol-row">
            <div>
              <div class="wb-sol-head">#${idx + 1} · N-P-K: <code>${s.result_npk.join("-")}</code> (${s.total_items} món) ${badge}</div>
              <div class="small">${itemsTxt}</div>
            </div>
          </div>
        `;
      })
      .join("");
  } catch (err) {
    box.innerHTML = `<div class="muted small">Lỗi tính phân bón: ${escapeHtml(err.message)}</div>`;
  }
}

function renderWorkbenchIngredients() {
  const box = document.getElementById("wb-ingredient-chips");
  if (!box || !wbState.catalog) return;
  box.innerHTML = (wbState.catalog.ingredients || [])
    .map((ing) => {
      const on = wbState.ownedIngredients.has(ing.id);
      return `<button class="wb-chip ${on ? "active" : ""}" onclick="toggleWorkbenchIngredient('${escapeHtml(ing.id)}')">${on ? "✓ " : ""}${escapeHtml(ing.name)}</button>`;
    })
    .join("");
}

function toggleWorkbenchIngredient(id) {
  if (wbState.ownedIngredients.has(id)) wbState.ownedIngredients.delete(id);
  else wbState.ownedIngredients.add(id);
  renderWorkbenchIngredients();
  searchWorkbenchRecipes();
}

function clearWorkbenchIngredients() {
  wbState.ownedIngredients.clear();
  renderWorkbenchIngredients();
  searchWorkbenchRecipes();
}

async function searchWorkbenchRecipes() {
  const box = document.getElementById("wb-recipe-results");
  const badge = document.getElementById("wb-recipe-summary");
  if (!box) return;
  try {
    const res = await api("/api/workbenches/recipes", {
      method: "POST",
      body: JSON.stringify({
        owned_ids: Array.from(wbState.ownedIngredients),
        buff_filter: document.getElementById("wb-recipe-buff")?.value || "all",
        query: document.getElementById("wb-recipe-query")?.value || "",
      }),
    });
    const nowList = res.craftable_now || [];
    const nearList = res.missing_one || [];
    if (badge) {
      badge.textContent = `✅ ${nowList.length} nấu ngay · 🟡 ${nearList.length} thiếu 1`;
      badge.className = nowList.length > 0 ? "badge badge-ready" : "badge";
    }
    const renderCard = (rec, isReady) => `
      <div class="wb-sol-row">
        <div>
          <div class="wb-sol-head">
            <strong>${escapeHtml(rec.name)}</strong>
            <span class="badge ${isReady ? "badge-ready" : ""}">${isReady ? "✅ Nấu ngay" : "🟡 Thiếu: " + escapeHtml(rec.missing.join(", "))}</span>
          </div>
          <div class="small muted">${escapeHtml(rec.station)} · ${escapeHtml(rec.buff_label)} · Cần: ${escapeHtml(rec.requires_labels.join(" + "))}</div>
        </div>
      </div>
    `;
    let html = "";
    if (nowList.length) html += nowList.map((r) => renderCard(r, true)).join("");
    if (nearList.length) html += nearList.map((r) => renderCard(r, false)).join("");
    if (!html) {
      html = `<div class="muted small">Hãy chọn thêm nguyên liệu phía trên để xem các món có thể nấu ngay hoặc chỉ thiếu 1 nguyên liệu.</div>`;
    }
    box.innerHTML = html;
  } catch (err) {
    box.innerHTML = `<div class="muted small">Lỗi tra cứu công thức: ${escapeHtml(err.message)}</div>`;
  }
}

// ---------- Polling & Init ----------
async function pollStatus() {
  try {
    const data = await api("/api/status");
    renderStatus(data);
  } catch (_) {}
}

async function init() {
  try {
    initHotkeySelectors();
    renderLiveCountdowns();
  } catch (_) {}
  await Promise.allSettled([
    pollStatus(),
    loadConfig(),
    loadMusicPresets(),
    loadCompanion(),
    loadFlowerWorkbench(),
    loadWorkbenches(),
    refreshWindowsList(),
    pollUpdateStatus(),
  ]);
  // Silently check GitHub Releases for a newer version 2.5s after app opens
  setTimeout(() => checkForUpdates(false), 2500);
  window.__pollTimer = setInterval(pollStatus, 1500);
  window.__countdownTimer = setInterval(() => {
    renderCropsOnly();
    renderLiveCountdowns();
  }, 1000);
}

init();
