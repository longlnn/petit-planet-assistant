const state = {
  status: null,
  config: null,
  companion: null,
  flowers: null,
  recommendedTemplates: [],
  installedTemplates: [],
  calibImage: null,
  cropRect: null, // normalized [x, y, w, h]
  dragging: false,
  dragStart: null,
  lastSnapshotSeq: 0,
  activeSnapshotId: null,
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

// ---------- Tabs ----------
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

function switchLogTab(which) {
  const showLogs = which !== "actions";
  document.getElementById("live-logs").classList.toggle("hidden", !showLogs);
  document.getElementById("recent-actions").classList.toggle("hidden", showLogs);
  document.getElementById("subtab-logs").classList.toggle("active", showLogs);
  document.getElementById("subtab-actions").classList.toggle("active", !showLogs);
}

// ---------- Topbar controls ----------
document.getElementById("dry-run-toggle").addEventListener("change", async (e) => {
  try {
    const data = await api("/api/bot/dry-run", {
      method: "POST",
      body: JSON.stringify({ enabled: e.target.checked }),
    });
    renderStatus(data);
    showToast(e.target.checked ? "Đã bật Dry-Run (an toàn, chỉ mô phỏng)." : "Đã TẮT Dry-Run — cẩn trọng khi chạy trên game thật!");
  } catch (err) {
    showToast("Lỗi đổi chế độ: " + err.message);
  }
});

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
  if (!confirm("Bạn muốn tắt hẳn tiến trình nền của Petit Planet Assistant?")) return;
  try {
    await api("/api/system/shutdown", { method: "POST", body: "{}" });
    document.getElementById("status-pill").textContent = "Đã tắt trợ lý";
    document.getElementById("status-pill").className = "pill pill-muted";
    document.getElementById("status-message").textContent =
      "Tiến trình nền đã dừng hoàn toàn. Bạn có thể đóng tab trình duyệt này.";
    showToast("Đã tắt trợ lý thành công. Bạn có thể đóng tab này.");
  } catch (err) {
    showToast("Lỗi khi tắt trợ lý: " + err.message);
  }
});

window.addEventListener("keydown", (e) => {
  if (e.key === "F12") {
    document.getElementById("btn-emergency-stop").click();
  }
});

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
  if (badge) badge.textContent = `F7: ${count}/${chks.length} mục`;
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
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ feedback: { hud_tasks: selected } }),
    });
    showToast(`Đã cập nhật danh sách HUD & F7 (${selected.length} mục).`);
    await refreshStatus();
  } catch (err) {
    showToast("Lỗi lưu danh sách HUD/F7: " + err.message);
  }
}

async function startSelectedTask() {
  if (selectedQuickTask === "fishing") return saveAndStartFishing();
  if (selectedQuickTask === "beachcombing") return saveAndStartBeach();
  if (selectedQuickTask === "farming") return saveAndStartFarming();
  if (selectedQuickTask === "cooking") return saveAndStartCooking();
  if (selectedQuickTask === "explore_assist") return saveAndStartExplore();
  if (selectedQuickTask === "beacon_nav") return saveAndStartBeacon();
  return startTask(selectedQuickTask || "daily_neighbors");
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

async function saveAndStartExplore() {
  try {
    const parseList = (str) =>
      String(str || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    await api("/api/config", {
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
            pickup_ocr_enabled: document.getElementById("exp-pickup-ocr").checked,
            auto_dialogue: document.getElementById("exp-auto-dialogue").checked,
            auto_eat_stamina: document.getElementById("exp-auto-eat").checked,
            route_loop: document.getElementById("exp-route-loop").checked,
            food_hotkey: document.getElementById("exp-food-key").value.trim() || "z",
            pickup_blacklist: parseList(document.getElementById("exp-blacklist").value),
            pickup_whitelist: parseList(document.getElementById("exp-whitelist").value),
          },
        },
      }),
    });
    await startTask("explore_assist");
  } catch (err) {
    showToast("Không thể bật Trợ lý Thám hiểm: " + err.message);
  }
}

async function saveAndStartBeacon() {
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          beacon_nav: {
            step_ms: Number(document.getElementById("bcn-step-ms").value) || 520,
            arrival_miss_sec: Number(document.getElementById("bcn-arrival-sec").value) || 3.0,
            sprint_enabled: document.getElementById("bcn-sprint").checked,
            auto_jump_obstacles: document.getElementById("bcn-jump").checked,
            auto_interact_on_arrive: document.getElementById("bcn-interact").checked,
          },
        },
      }),
    });
    await startTask("beacon_nav");
  } catch (err) {
    showToast("Không thể chạy Pin bản đồ 3D: " + err.message);
  }
}

async function saveAndStartCooking() {
  try {
    const mode = document.getElementById("cook-mode").value;
    const rawTarget = Number(document.getElementById("cook-target").value);
    const targetCount = Number.isFinite(rawTarget) ? Math.max(0, rawTarget) : 0;
    const targetDish = (document.getElementById("cook-target-dish")?.value || "").trim();
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          cooking: {
            mode,
            target_dish_template: targetDish,
            target_count: targetCount,
            open_kitchen_with_f: document.getElementById("cook-open-f").checked,
            open_kitchen_wait_sec: Number(document.getElementById("cook-open-wait").value) || 1.2,
            cook_anim_sec: Number(document.getElementById("cook-anim-sec").value) || 3.5,
            esc_to_summary_sec: Number(document.getElementById("cook-esc-wait").value) || 0.9,
            confirm_action: document.getElementById("cook-confirm-action").value,
            confirm_wait_sec: Number(document.getElementById("cook-confirm-wait").value) || 1.0,
            stop_on_ocr_empty: document.getElementById("cook-stop-ocr").checked,
            stop_on_static_screen: document.getElementById("cook-stop-static").checked,
          },
        },
      }),
    });
    await startTask("cooking");
  } catch (err) {
    showToast("Không thể chạy Nấu ăn: " + err.message);
  }
}

function formatDishLabel(filename) {
  if (!filename) return "Món đầu tiên";
  if (filename === "cook_first_recipe.png") return "Món đầu (mẫu)";
  const stem = filename.replace(/^dish_/i, "").replace(/\.png$/i, "");
  return stem.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) || filename;
}

function renderDishGallery() {
  const wrap = document.getElementById("cook-dish-gallery");
  const hiddenInput = document.getElementById("cook-target-dish");
  if (!wrap || !hiddenInput) return;
  const selected = (hiddenInput.value || "").trim();
  const dishFiles = (state.installedTemplates || []).filter(
    (name) => name.startsWith("dish_") || name === "cook_first_recipe.png"
  );
  const tiles = [
    `<div class="dish-tile ${selected === "" ? "selected" : ""}" onclick="selectDishTemplate('')">
       <div class="dish-thumb">⭐</div>
       <div class="dish-label" title="Món đầu tiên mặc định">Món đầu tiên</div>
     </div>`,
  ];
  const bust = Date.now();
  for (const fname of dishFiles) {
    const isSel = selected === fname;
    const label = formatDishLabel(fname);
    const delBtn = fname.startsWith("dish_")
      ? `<button class="dish-del-btn" title="Xóa ảnh món này" onclick="deleteDishTemplate(event, '${escapeHtml(fname)}')">✕</button>`
      : "";
    tiles.push(
      `<div class="dish-tile ${isSel ? "selected" : ""}" onclick="selectDishTemplate('${escapeHtml(fname)}')">
         ${delBtn}
         <img class="dish-thumb" src="/api/templates/${encodeURIComponent(fname)}?t=${bust}" alt="${escapeHtml(label)}" />
         <div class="dish-label" title="${escapeHtml(fname)}">${escapeHtml(label)}</div>
       </div>`
    );
  }
  wrap.innerHTML = tiles.join("");
}

async function selectDishTemplate(filename) {
  const hiddenInput = document.getElementById("cook-target-dish");
  if (hiddenInput) hiddenInput.value = filename || "";
  renderDishGallery();
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ tasks: { cooking: { target_dish_template: filename || "" } } }),
    });
    const label = formatDishLabel(filename);
    showToast(`Đã chọn món để nấu: ${label}`);
  } catch (err) {
    showToast("Lỗi chọn món ăn: " + err.message);
  }
}

async function deleteDishTemplate(ev, filename) {
  ev.stopPropagation();
  try {
    await api(`/api/templates/${encodeURIComponent(filename)}`, { method: "DELETE" });
    await loadConfig();
    showToast(`Đã xóa ảnh món ${formatDishLabel(filename)}.`);
  } catch (err) {
    showToast("Không xóa được ảnh món: " + err.message);
  }
}

function openNewDishCalibrator() {
  const raw = window.prompt("Nhập tên ngắn cho món ăn mới (không dấu, vd: sup_nam, ca_nuong, sinh_to):", "mon_an_1");
  if (raw === null) return;
  const slug = raw
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/gi, "d")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "") || "mon_an_1";
  const dishInput = document.getElementById("calib-custom-dish-name");
  if (dishInput) dishInput.value = slug;
  const tabBtn = document.querySelector('.tab[data-tab="calibration"]');
  if (tabBtn) tabBtn.click();
  showToast(`Hãy nhấn F10 (hoặc 📸 Chụp ngay) khi đang mở bếp, khoanh ảnh món '${slug}' rồi bấm '🍳 Lưu ảnh món ăn'!`);
}

async function saveCroppedDishTemplate() {
  if (!state.cropRect || state.cropRect[2] < 0.005 || state.cropRect[3] < 0.005) {
    showToast("Hãy kéo chuột khoanh hình món ăn trên ảnh chụp trước.");
    return;
  }
  const input = document.getElementById("calib-custom-dish-name");
  const raw = (input?.value || "").trim();
  if (!raw) {
    showToast("Hãy nhập tên ngắn cho món ăn (vd: sup_nam, ca_nuong) trước khi lưu.");
    if (input) input.focus();
    return;
  }
  const slug = raw
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/gi, "d")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!slug) {
    showToast("Tên món ăn không hợp lệ — hãy dùng chữ cái hoặc số (vd: sup_nam).");
    return;
  }
  const filename = slug.startsWith("dish_") ? `${slug}.png` : `dish_${slug}.png`;
  try {
    await api("/api/calibrate/crop", {
      method: "POST",
      body: JSON.stringify({
        template_name: filename,
        norm_box: state.cropRect,
        snapshot_id: state.activeSnapshotId,
      }),
    });
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ tasks: { cooking: { target_dish_template: filename } } }),
    });
    if (input) input.value = "";
    await loadConfig();
    showToast(`🍳 Đã lưu ảnh món '${formatDishLabel(filename)}' và tự chọn sẵn để nấu!`);
  } catch (err) {
    showToast("Không thể lưu ảnh món ăn: " + err.message);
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

async function saveAndStartFishing() {
  try {
    const fKey = document.getElementById("fish-key").value;
    const redPct = Number(document.getElementById("fish-red-pct").value) || 0.22;
    const redRatio = Math.max(0.0005, redPct / 100.0);
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        keybinds: {
          cast_rod: fKey,
          reel: fKey,
        },
        tasks: {
          fishing: {
            fishing_mode: document.getElementById("fish-op-mode").value,
            reel_mode: document.getElementById("fish-reel-mode").value,
            tired_pull_style: document.getElementById("fish-pull-style").value,
            bite_detect_mode: document.getElementById("fish-bite-mode").value,
            cast_settle_sec: Number(document.getElementById("fish-settle-sec").value) || 2.0,
            initial_lift_sec: Number.isFinite(parseFloat(document.getElementById("fish-lift-sec").value)) ? parseFloat(document.getElementById("fish-lift-sec").value) : 1.10,
            use_geometric_red_line: document.getElementById("fish-geo-red").checked,
            mash_burst_clicks: Number(document.getElementById("fish-burst-clicks").value) || 3,
            use_splash_analysis: document.getElementById("fish-splash-ai").checked,
            red_line_threshold: redRatio,
            red_line_safe_ratio: Math.max(0.0002, redRatio * 0.45),
            detect_fish_shadow: document.getElementById("fish-detect-shadow").checked,
            aim_at_fish_shadow: document.getElementById("fish-detect-shadow").checked,
            max_retries_per_spot: Number(document.getElementById("fish-max-retries").value) || 4,
            empty_spot_timeouts: Number(document.getElementById("fish-empty-timeouts").value) || 2,
            auto_move_spots: document.getElementById("fish-auto-move").checked,
            use_recorded_route: document.getElementById("fish-use-route").checked,
            golden_shadow_priority: document.getElementById("fish-golden-priority").checked,
            auto_eat_stamina: document.getElementById("fish-auto-eat").checked,
            food_hotkey: document.getElementById("fish-food-key").value.trim() || "1",
            spot_move_axis: document.getElementById("fish-spot-axis").value,
            spot_face_water_key: document.getElementById("fish-face-key").value,
          },
        },
      }),
    });
    await startTask("fishing");
  } catch (err) {
    showToast("Không thể chạy Câu cá: " + err.message);
  }
}

async function saveAndStartFarming() {
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        tasks: {
          farming: {
            mode: document.getElementById("farm-mode").value,
            action_type: document.getElementById("farm-action").value,
            tool_key: document.getElementById("farm-tool-key").value,
            grid_cols: Number(document.getElementById("farm-cols").value) || 4,
            grid_rows: Number(document.getElementById("farm-rows").value) || 3,
            step_move_ms: Number(document.getElementById("farm-step-ms").value) || 320,
            action_wait_sec: Number(document.getElementById("farm-wait-sec").value) || 1.1,
          },
        },
      }),
    });
    await startTask("farming");
  } catch (err) {
    showToast("Không thể chạy Trồng trọt: " + err.message);
  }
}

async function saveAndStartBeach() {
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        keybinds: {
          interact: document.getElementById("beach-key").value,
        },
        tasks: {
          beachcombing: {
            mode: document.getElementById("beach-mode").value,
            sweep_axis: document.getElementById("beach-axis").value,
            sweep_steps: Number(document.getElementById("beach-sweep-steps").value) || 12,
            patrol_step_ms: Number(document.getElementById("beach-step-ms").value) || 750,
            blind_interact_on_patrol: document.getElementById("beach-blind").checked,
            route_loop: document.getElementById("beach-loop").checked,
            patrol_enabled: true,
          },
        },
      }),
    });
    await startTask("beachcombing");
  } catch (err) {
    showToast("Không thể chạy Bãi biển: " + err.message);
  }
}

async function startRouteRecord(routeName = "beach") {
  try {
    await api("/api/route/start", { method: "POST", body: JSON.stringify({ route_name: routeName }) });
    showToast(`🔴 Đang GHI lộ trình [${routeName}]! Đi 1 vòng bằng WASD + chuột rồi nhấn F8 để lưu.`);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi bắt đầu ghi lộ trình: " + err.message);
  }
}

async function stopRouteRecord() {
  try {
    const info = await api("/api/route/stop", { method: "POST", body: "{}" });
    showToast(
      info.has_route
        ? `✅ Đã lưu lộ trình [${info.route_name}] (${info.segment_count} đoạn · ${info.total_duration_sec}s)!`
        : "Đã dừng ghi lộ trình."
    );
    await Promise.all([pollStatus(), loadConfig()]);
  } catch (err) {
    showToast("Lỗi lưu lộ trình: " + err.message);
  }
}

async function clearRoute(routeName = "beach") {
  try {
    await api(`/api/route?name=${encodeURIComponent(routeName)}`, { method: "DELETE" });
    showToast(`Đã xóa lộ trình [${routeName}].`);
    await pollStatus();
  } catch (err) {
    showToast("Lỗi xóa lộ trình: " + err.message);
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
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        auto_eat: {
          enabled: document.getElementById("ae-enabled").checked,
          food_key: foodKey,
          stop_when_out_of_food: document.getElementById("ae-stop-empty").checked,
        },
      }),
    });
    showToast(`Đã lưu Tự ăn khi đói (phím ${foodKey.toUpperCase()}) cho toàn bộ chế độ auto!`);
  } catch (err) {
    showToast("Lỗi lưu Tự ăn khi đói: " + err.message);
  }
}

async function saveFeedbackSettings() {
  try {
    await api("/api/ui/feedback", {
      method: "POST",
      body: JSON.stringify({
        hud_enabled: document.getElementById("fb-hud").checked,
        hud_corner: document.getElementById("fb-corner").value,
        sound_enabled: document.getElementById("fb-sound").checked,
      }),
    });
    showToast("Đã cập nhật tín hiệu HUD & Âm thanh trong game!");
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

  const dryToggle = document.getElementById("dry-run-toggle");
  dryToggle.checked = Boolean(data.dry_run);
  document.getElementById("dry-run-label").textContent = data.dry_run ? "Dry-Run (An toàn)" : "LIVE INPUT";

  const capKey = data.capture_hotkey || "F10";
  const bCap = document.getElementById("badge-cap-hotkey");
  const iCap = document.getElementById("inline-cap-hotkey");
  if (bCap) bCap.textContent = capKey;
  if (iCap) iCap.textContent = capKey;

  if (data.hud_preview) {
    const hp = document.getElementById("hud-preview-pill");
    if (hp) {
      hp.innerHTML = `<span style="color:${escapeHtml(data.hud_preview.color)}">●</span> ${escapeHtml(data.hud_preview.headline)}`;
    }
  }
  const aeBadge = document.getElementById("ae-count-badge");
  if (aeBadge) {
    aeBadge.textContent = `Đã ăn: ${data.auto_eat_count || 0}`;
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

  const rt = data.beach_route;
  const rtText = document.getElementById("route-status-text");
  const btnRtStart = document.getElementById("btn-route-start");
  const btnRtStop = document.getElementById("btn-route-stop");
  if (rt && rtText) {
    if (rt.is_recording) {
      rtText.innerHTML = `🔴 <strong>ĐANG GHI LỘ TRÌNH (${rt.recording_elapsed_sec}s)...</strong> Hãy đi hết bờ biển rồi nhấn <code>F8</code>!`;
      btnRtStart.classList.add("hidden");
      btnRtStop.classList.remove("hidden");
      state._wasRecordingRoute = true;
    } else if (rt.has_route) {
      const camTag = rt.has_mouse_turns ? " · 🖱️ có xoay camera" : " · ⚠️ bản cũ chưa có chuột (nên ghi lại bằng F8)";
      rtText.innerHTML = `✅ Đã lưu lộ trình toàn bờ biển: <strong>${rt.segment_count} đoạn · ${rt.total_duration_sec}s${camTag}</strong>`;
      btnRtStart.classList.remove("hidden");
      btnRtStop.classList.add("hidden");
      if (state._wasRecordingRoute) {
        state._wasRecordingRoute = false;
        const bm = document.getElementById("beach-mode");
        if (bm) bm.value = "recorded_route";
      }
    } else {
      rtText.innerHTML = `Lộ trình bờ biển: <strong>Chưa ghi</strong> (đứng đầu bờ biển rồi nhấn <code>F8</code> để ghi 1 vòng)`;
      btnRtStart.classList.remove("hidden");
      btnRtStop.classList.add("hidden");
      state._wasRecordingRoute = false;
    }
  }

  const allRoutes = data.routes || {};
  const renderNamedRoute = (info, label, textId, startId, stopId) => {
    const tEl = document.getElementById(textId);
    const sBtn = document.getElementById(startId);
    const eBtn = document.getElementById(stopId);
    if (!info || !tEl) return;
    if (info.is_recording) {
      tEl.innerHTML = `🔴 <strong>ĐANG GHI ${label} (${info.recording_elapsed_sec}s)...</strong> Nhấn <code>F8</code> để lưu`;
      if (sBtn) sBtn.classList.add("hidden");
      if (eBtn) eBtn.classList.remove("hidden");
    } else if (info.has_route) {
      const cam = info.has_mouse_turns ? " · 🖱️ có camera" : "";
      tEl.innerHTML = `✅ ${label}: <strong>${info.segment_count} đoạn · ${info.total_duration_sec}s${cam}</strong>`;
      if (sBtn) sBtn.classList.remove("hidden");
      if (eBtn) eBtn.classList.add("hidden");
    } else {
      tEl.innerHTML = `${label}: <strong>Chưa ghi</strong>`;
      if (sBtn) sBtn.classList.remove("hidden");
      if (eBtn) eBtn.classList.add("hidden");
    }
  };
  renderNamedRoute(allRoutes.home_gather, "Lộ trình Thám hiểm", "route-explore-text", "btn-explore-rec-start", "btn-explore-rec-stop");

  renderSnapshotSelector(data.snapshots || []);
  if ((data.snapshot_seq || 0) > state.lastSnapshotSeq) {
    state.lastSnapshotSeq = data.snapshot_seq;
    const newest = (data.snapshots || [])[0];
    if (newest && newest.has_image && newest.id !== state.activeSnapshotId) {
      loadSnapshotById(newest.id, true);
    }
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
    if (key === "daily_neighbors") {
      const hintBox = document.getElementById("neighbor-live-hint");
      const nb = info.metrics.extra?.detected_neighbor;
      const gifts = info.metrics.extra?.recommended_gifts || [];
      if (nb) {
        hintBox.classList.remove("hidden");
        hintBox.innerHTML = `💡 Đang gặp <strong>${escapeHtml(nb)}</strong> — Quà gợi ý: <strong>${escapeHtml(gifts.join(", "))}</strong>`;
      } else {
        hintBox.classList.add("hidden");
      }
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
    .map((a) => `<div class="log-line">[${fmtTime(a.timestamp)}] ${a.dry_run ? "[DRY]" : "[LIVE]"} ${escapeHtml(a.action)} → <strong>${escapeHtml(a.target)}</strong></div>`)
    .join("") || '<div class="muted">Chưa có thao tác nào được ghi nhận.</div>';
}

// ---------- Calibration & Config ----------
async function loadConfig() {
  const data = await api("/api/config");
  state.config = data.config;
  state.recommendedTemplates = data.recommended_templates || [];
  state.installedTemplates = data.installed_templates || [];

  const sel = document.getElementById("calib-template-select");
  sel.innerHTML = state.recommendedTemplates
    .map((t) => `<option value="${escapeHtml(t.file)}">${escapeHtml(t.file)} — ${escapeHtml(t.desc)}</option>`)
    .join("");

  const checklist = document.getElementById("template-checklist");
  checklist.innerHTML = state.recommendedTemplates
    .map((t) => {
      const ok = state.installedTemplates.includes(t.file);
      return `
        <div class="item-row">
          <div>
            <div class="item-title"><code>${escapeHtml(t.file)}</code></div>
            <div class="item-sub">${escapeHtml(t.desc)} (ROI: <code>${escapeHtml(t.roi)}</code>)</div>
          </div>
          <span class="badge ${ok ? "badge-ready" : "badge-miss"}">${ok ? "Đã có" : "Chưa cắt"}</span>
        </div>
      `;
    })
    .join("");

  const kb = state.config.keybinds || {};
  const sf = state.config.safety || {};
  const fb = state.config.feedback || {};
  const ae = state.config.auto_eat || {};
  const sn = state.config.smart_nav || {};
  const fi = state.config.tasks?.fishing || {};
  const fm = state.config.tasks?.farming || {};
  const bc = state.config.tasks?.beachcombing || {};
  const ck = state.config.tasks?.cooking || {};
  const wn = state.config.window || {};

  if (document.getElementById("fb-hud")) {
    document.getElementById("fb-hud").checked = fb.hud_enabled !== false;
    document.getElementById("fb-corner").value = fb.hud_corner || "top-center";
    document.getElementById("fb-sound").checked = fb.sound_enabled !== false;
  }
  syncHudTaskCheckboxes(fb.hud_tasks);
  if (document.getElementById("ae-enabled")) {
    document.getElementById("ae-enabled").checked = ae.enabled !== false;
    document.getElementById("ae-key").value = ae.food_key || "z";
    document.getElementById("ae-stop-empty").checked = Boolean(ae.stop_when_out_of_food);
  }
  if (document.getElementById("sn-stuck")) {
    document.getElementById("sn-stuck").checked = sn.anti_stuck_enabled !== false;
    document.getElementById("sn-aim").checked = sn.smart_camera_aim !== false;
    document.getElementById("sn-seek").checked = sn.smart_seek_items !== false;
  }

  document.getElementById("cfg-interact").value = kb.interact || "f";
  document.getElementById("cfg-water").value = kb.water_can || "e";
  document.getElementById("cfg-plant").value = kb.plant_seed || "r";
  document.getElementById("cfg-max-min").value = sf.max_session_minutes || 60;
  if (document.getElementById("cfg-capture-hotkey")) {
    document.getElementById("cfg-capture-hotkey").value = sf.capture_hotkey || "F10";
  }
  document.getElementById("cfg-crop-name").value = fm.default_crop_name || "Starberry";
  document.getElementById("cfg-crop-min").value = fm.default_crop_growth_minutes || 45;
  document.getElementById("cfg-patrol").checked = Boolean(bc.patrol_enabled);
  document.getElementById("cfg-foreground").checked = Boolean(wn.require_foreground);
  document.getElementById("cfg-autofocus").checked = wn.auto_focus_on_start !== false;

  // Sync inline Fishing controls
  if (document.getElementById("fish-key")) {
    document.getElementById("fish-op-mode").value = fi.fishing_mode || "full_auto";
    document.getElementById("fish-key").value = kb.cast_rod || "mouse_left";
    document.getElementById("fish-reel-mode").value = fi.reel_mode || "maapetit_smart";
    document.getElementById("fish-pull-style").value = fi.tired_pull_style || "hold_pull";
    document.getElementById("fish-bite-mode").value = fi.bite_detect_mode || "auto";
    document.getElementById("fish-settle-sec").value = fi.cast_settle_sec ?? 2.0;
    document.getElementById("fish-lift-sec").value = fi.initial_lift_sec ?? 1.10;
    document.getElementById("fish-geo-red").checked = fi.use_geometric_red_line !== false;
    document.getElementById("fish-burst-clicks").value = fi.mash_burst_clicks ?? 3;
    document.getElementById("fish-splash-ai").checked = fi.use_splash_analysis !== false;
    document.getElementById("fish-red-pct").value = Number(((fi.red_line_threshold || 0.0022) * 100).toFixed(2));
    document.getElementById("fish-max-retries").value = fi.max_retries_per_spot || 4;
    document.getElementById("fish-empty-timeouts").value = fi.empty_spot_timeouts || 2;
    document.getElementById("fish-detect-shadow").checked = fi.detect_fish_shadow !== false;
    document.getElementById("fish-auto-move").checked = fi.auto_move_spots !== false;
    document.getElementById("fish-use-route").checked = Boolean(fi.use_recorded_route);
    document.getElementById("fish-golden-priority").checked = fi.golden_shadow_priority !== false;
    document.getElementById("fish-auto-eat").checked = Boolean(fi.auto_eat_stamina);
    document.getElementById("fish-food-key").value = fi.food_hotkey || "1";
    document.getElementById("fish-spot-axis").value = fi.spot_move_axis || "horizontal";
    document.getElementById("fish-face-key").value = fi.spot_face_water_key || "";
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
    document.getElementById("exp-auto-dialogue").checked = ex.auto_dialogue !== false;
    document.getElementById("exp-auto-eat").checked = Boolean(ex.auto_eat_stamina);
    document.getElementById("exp-route-loop").checked = Boolean(ex.route_loop);
  }
  // Sync inline Beacon Nav controls
  const bn = state.config.tasks?.beacon_nav || {};
  if (document.getElementById("bcn-step-ms")) {
    document.getElementById("bcn-step-ms").value = bn.step_ms || 520;
    document.getElementById("bcn-arrival-sec").value = bn.arrival_miss_sec || 3.0;
    document.getElementById("bcn-sprint").checked = bn.sprint_enabled !== false;
    document.getElementById("bcn-jump").checked = bn.auto_jump_obstacles !== false;
    document.getElementById("bcn-interact").checked = Boolean(bn.auto_interact_on_arrive);
  }
  // Sync inline Beachcombing controls
  if (document.getElementById("beach-mode")) {
    document.getElementById("beach-mode").value = bc.mode || "long_sweep";
    document.getElementById("beach-axis").value = bc.sweep_axis || "horizontal";
    document.getElementById("beach-sweep-steps").value = bc.sweep_steps || 12;
    document.getElementById("beach-step-ms").value = bc.patrol_step_ms || 750;
    document.getElementById("beach-blind").checked = bc.blind_interact_on_patrol !== false;
    document.getElementById("beach-loop").checked = Boolean(bc.route_loop);
    document.getElementById("beach-key").value = kb.interact || "f";
  }
  // Sync inline Cooking controls
  if (document.getElementById("cook-mode")) {
    document.getElementById("cook-mode").value = ck.mode || "petit_loop";
    document.getElementById("cook-target").value = ck.target_count ?? 0;
    document.getElementById("cook-anim-sec").value = ck.cook_anim_sec || 3.5;
    document.getElementById("cook-confirm-action").value = ck.confirm_action || "esc_then_click";
    document.getElementById("cook-open-f").checked = ck.open_kitchen_with_f !== false;
    document.getElementById("cook-stop-ocr").checked = ck.stop_on_ocr_empty !== false;
    document.getElementById("cook-open-wait").value = ck.open_kitchen_wait_sec ?? 1.2;
    document.getElementById("cook-esc-wait").value = ck.esc_to_summary_sec ?? 0.9;
    document.getElementById("cook-confirm-wait").value = ck.confirm_wait_sec ?? 1.0;
    document.getElementById("cook-stop-static").checked = ck.stop_on_static_screen !== false;
    if (document.getElementById("cook-target-dish")) {
      document.getElementById("cook-target-dish").value = ck.target_dish_template || "";
    }
    renderDishGallery();
  }
  // Sync inline Farming controls
  if (document.getElementById("farm-mode")) {
    document.getElementById("farm-mode").value = fm.mode || "grid_auto";
    document.getElementById("farm-action").value = fm.action_type || "water";
    document.getElementById("farm-tool-key").value = fm.tool_key || "mouse_left";
    document.getElementById("farm-cols").value = fm.grid_cols || 4;
    document.getElementById("farm-rows").value = fm.grid_rows || 3;
    document.getElementById("farm-step-ms").value = fm.step_move_ms || 320;
    document.getElementById("farm-wait-sec").value = fm.action_wait_sec || 1.1;
  }
  drawCalibCanvas();
}

async function saveQuickConfig(e) {
  e.preventDefault();
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        keybinds: {
          interact: document.getElementById("cfg-interact").value.trim(),
          water_can: document.getElementById("cfg-water").value.trim(),
          plant_seed: document.getElementById("cfg-plant").value.trim(),
        },
        safety: {
          max_session_minutes: Number(document.getElementById("cfg-max-min").value),
        },
        window: {
          require_foreground: document.getElementById("cfg-foreground").checked,
          auto_focus_on_start: document.getElementById("cfg-autofocus").checked,
        },
        tasks: {
          farming: {
            default_crop_name: document.getElementById("cfg-crop-name").value.trim(),
            default_crop_growth_minutes: Number(document.getElementById("cfg-crop-min").value),
          },
          beachcombing: {
            patrol_enabled: document.getElementById("cfg-patrol").checked,
          },
        },
      }),
    });
    await loadConfig();
    showToast("Đã lưu cấu hình vào config/user_config.json!");
  } catch (err) {
    showToast("Lỗi lưu cấu hình: " + err.message);
  }
}

const canvas = document.getElementById("calib-canvas");
const ctx = canvas.getContext("2d");

function drawCalibCanvas() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (state.calibImage) {
    ctx.drawImage(state.calibImage, 0, 0, canvas.width, canvas.height);
  } else {
    ctx.fillStyle = "#10162b";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#9aa7cc";
    ctx.font = "14px sans-serif";
    ctx.fillText("Bấm 'Chụp màn hình game' trên Windows PC để hiển thị khung hình Petit Planet.", 24, 180);
  }
  // Draw current search ROI for the selected template (dashed amber box)
  const selEl = document.getElementById("calib-template-select");
  if (selEl && state.config?.rois) {
    const rec = state.recommendedTemplates.find((t) => t.file === selEl.value);
    const roi = rec ? state.config.rois[rec.roi] : null;
    if (Array.isArray(roi) && roi.length === 4) {
      const [rx, ry, rw, rh] = roi;
      ctx.save();
      ctx.setLineDash([6, 4]);
      ctx.strokeStyle = "#ffbe5c";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(rx * canvas.width, ry * canvas.height, rw * canvas.width, rh * canvas.height);
      ctx.restore();
    }
  }
  if (state.cropRect) {
    const [nx, ny, nw, nh] = state.cropRect;
    ctx.strokeStyle = "#7ce0c3";
    ctx.lineWidth = 2;
    ctx.strokeRect(nx * canvas.width, ny * canvas.height, nw * canvas.width, nh * canvas.height);
    ctx.fillStyle = "rgba(124, 224, 195, 0.18)";
    ctx.fillRect(nx * canvas.width, ny * canvas.height, nw * canvas.width, nh * canvas.height);
  }
}

function getCanvasNormPos(evt) {
  const rect = canvas.getBoundingClientRect();
  return [
    Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width)),
    Math.max(0, Math.min(1, (evt.clientY - rect.top) / rect.height)),
  ];
}

canvas.addEventListener("mousedown", (e) => {
  state.dragging = true;
  state.dragStart = getCanvasNormPos(e);
  state.cropRect = [state.dragStart[0], state.dragStart[1], 0.01, 0.01];
  drawCalibCanvas();
});

canvas.addEventListener("mousemove", (e) => {
  if (!state.dragging || !state.dragStart) return;
  const [cx, cy] = getCanvasNormPos(e);
  const [sx, sy] = state.dragStart;
  const x = Math.min(sx, cx);
  const y = Math.min(sy, cy);
  const w = Math.abs(cx - sx);
  const h = Math.abs(cy - sy);
  state.cropRect = [x, y, w, h];
  document.getElementById("calib-coords").textContent =
    `ROI chuẩn hóa: [${x.toFixed(3)}, ${y.toFixed(3)}, ${w.toFixed(3)}, ${h.toFixed(3)}]`;
  drawCalibCanvas();
});

window.addEventListener("mouseup", () => { state.dragging = false; });
document.getElementById("calib-template-select").addEventListener("change", drawCalibCanvas);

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

function renderSnapshotSelector(snapshots) {
  const sel = document.getElementById("snapshot-select");
  if (!sel) return;
  if (!snapshots.length) {
    sel.innerHTML = '<option value="">(Chưa có ảnh chụp trong phiên này)</option>';
    return;
  }
  const current = String(state.activeSnapshotId || snapshots[0].id);
  sel.innerHTML = snapshots
    .map((s) => {
      const selected = String(s.id) === current ? "selected" : "";
      return `<option value="${s.id}" ${selected}>Ảnh #${s.id} · ${fmtTime(s.timestamp)} · ${escapeHtml(s.source)} (${s.width}x${s.height})</option>`;
    })
    .join("");
}

async function saveCaptureHotkey() {
  const key = document.getElementById("cfg-capture-hotkey").value;
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ safety: { capture_hotkey: key } }),
    });
    await pollStatus();
    showToast(`Đã gán phím chụp trong game: ${key}! Bạn có thể nhấn ${key} bất cứ lúc nào khi đang chơi.`);
  } catch (err) {
    showToast("Lỗi gán phím chụp: " + err.message);
  }
}

async function loadSnapshotById(snapId, silent = false) {
  try {
    const res = await fetch(`/api/snapshots/${snapId}.jpg?t=${Date.now()}`);
    if (!res.ok) return;
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      state.calibImage = img;
      state.activeSnapshotId = snapId;
      drawCalibCanvas();
      URL.revokeObjectURL(objUrl);
      if (silent) {
        showToast(`📸 Đã tự tải ảnh chụp mới #${snapId} từ trong game!`);
      }
    };
    img.src = objUrl;
  } catch (_) {}
}

function loadSelectedSnapshot() {
  const val = document.getElementById("snapshot-select").value;
  if (val) loadSnapshotById(Number(val), false);
}

async function refreshPreview(delaySec = 0) {
  if (delaySec > 0) {
    showToast(`Đếm ngược ${delaySec} giây — hãy Alt+Tab sang cửa sổ game Petit Planet ngay!`);
  } else {
    showToast("Đang tự chuyển sang cửa sổ game để chụp...");
  }
  try {
    const url = `/api/preview.jpg?switch=1&delay=${encodeURIComponent(delaySec)}&t=${Date.now()}`;
    const res = await fetch(url);
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.error || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      state.calibImage = img;
      drawCalibCanvas();
      URL.revokeObjectURL(objUrl);
      showToast("Đã chụp khung hình mới từ cửa sổ game!");
    };
    img.src = objUrl;
  } catch (err) {
    showToast("Không chụp được game: " + err.message);
  }
}

async function saveCroppedTemplate() {
  if (!state.cropRect || state.cropRect[2] < 0.005 || state.cropRect[3] < 0.005) {
    showToast("Hãy kéo chuột khoanh vùng biểu tượng trên ảnh trước.");
    return;
  }
  const templateName = document.getElementById("calib-template-select").value;
  try {
    await api("/api/calibrate/crop", {
      method: "POST",
      body: JSON.stringify({
        template_name: templateName,
        norm_box: state.cropRect,
        snapshot_id: state.activeSnapshotId,
      }),
    });
    await loadConfig();
    showToast(`Đã lưu template ${templateName} và tự căn chỉnh vùng quét ROI!`);
  } catch (err) {
    showToast("Không thể lưu template: " + err.message);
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

  // Neighbors
  document.getElementById("neighbors-grid").innerHTML = c.neighbors
    .map((n) => `
      <div class="neighbor-card">
        <div class="card-head">
          <strong>${escapeHtml(n.name)}</strong>
          <span class="badge">♥ Lv.${n.affinity_level}</span>
        </div>
        <div class="item-sub">${escapeHtml(n.notes || n.species)}</div>
        <div class="gift-tags">
          ${(n.favorite_gifts || []).map((g) => `<span class="tag-fav">🎁 ${escapeHtml(g)}</span>`).join("")}
          ${(n.disliked_gifts || []).map((g) => `<span class="tag-dis">✕ ${escapeHtml(g)}</span>`).join("")}
        </div>
        <div class="card-actions" style="flex-wrap:wrap;margin-top:4px;">
          <button class="btn btn-sm ${n.talked_today ? "btn-primary" : "btn-secondary"}"
            onclick="interactNeighbor(${n.id}, {talked_today: ${!n.talked_today}})">
            💬 ${n.talked_today ? "Đã trò chuyện" : "Trò chuyện"}
          </button>
          <button class="btn btn-sm ${n.gifted_today ? "btn-primary" : "btn-secondary"}"
            onclick="interactNeighbor(${n.id}, {gifted_today: ${!n.gifted_today}})">
            🎁 ${n.gifted_today ? "Đã tặng quà" : "Tặng quà"}
          </button>
          <button class="btn btn-sm btn-secondary"
            onclick="interactNeighbor(${n.id}, {affinity_level: ${n.affinity_level + 1}})">+1 ♥</button>
        </div>
      </div>
    `)
    .join("");

  // Recipes
  document.getElementById("recipes-list").innerHTML = c.recipes
    .map((r) => {
      const ingText = Object.entries(r.ingredients || {}).map(([k, v]) => `${k} ×${v}`).join(", ");
      const missText = Object.entries(r.missing || {}).map(([k, v]) => `thiếu ${v} ${k}`).join(", ");
      return `
        <div class="item-row">
          <div>
            <div class="item-title">${escapeHtml(r.name)} <span class="badge">${escapeHtml(r.category)}</span></div>
            <div class="item-sub">Nguyên liệu: ${escapeHtml(ingText)}</div>
            <div class="item-sub">${r.buff ? "✨ " + escapeHtml(r.buff) : ""} ${missText ? "· ⚠ " + escapeHtml(missText) : ""}</div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;">
            <button class="btn btn-sm ${r.can_cook ? "btn-primary" : "btn-secondary"}"
              ${r.can_cook ? "" : "disabled"} onclick="cookRecipe(${r.id})">🍳 Nấu</button>
            <button class="btn btn-sm btn-secondary" onclick="deleteCompanion('recipes', ${r.id})">✕</button>
          </div>
        </div>
      `;
    })
    .join("");

  // Inventory
  document.getElementById("inventory-list").innerHTML = c.inventory
    .map((i) => `
      <div class="item-row">
        <div>
          <div class="item-title">${escapeHtml(i.item_name)}</div>
          <div class="item-sub">${escapeHtml(i.category)}</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;">
          <button class="btn btn-sm btn-secondary" onclick="adjustInv('${escapeHtml(i.item_name)}', '${escapeHtml(i.category)}', ${Math.max(0, i.quantity - 1)})">-</button>
          <strong style="min-width:26px;text-align:center;">${i.quantity}</strong>
          <button class="btn btn-sm btn-secondary" onclick="adjustInv('${escapeHtml(i.item_name)}', '${escapeHtml(i.category)}', ${i.quantity + 1})">+</button>
        </div>
      </div>
    `)
    .join("");

  // Events
  document.getElementById("events-list").innerHTML = c.events
    .map((ev) => `
      <div class="item-row ${ev.done ? "done" : ""}">
        <label style="display:flex;align-items:center;gap:10px;cursor:pointer;flex:1;">
          <input type="checkbox" ${ev.done ? "checked" : ""} onchange="toggleEvent(${ev.id})" />
          <div>
            <div class="item-title">${escapeHtml(ev.title)}</div>
            <div class="item-sub">${escapeHtml(ev.schedule_text)} ${ev.notes ? "· " + escapeHtml(ev.notes) : ""}</div>
          </div>
        </label>
        <button class="btn btn-secondary btn-sm" onclick="deleteCompanion('events', ${ev.id})">✕</button>
      </div>
    `)
    .join("");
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
  document.getElementById("crops-list").innerHTML = html || '<div class="muted">Chưa có cây nào đang trồng. Hãy thêm cây mới hoặc chạy module Farming.</div>';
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
async function addNeighbor(e) {
  e.preventDefault();
  await api("/api/companion/neighbors", {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("nb-name").value,
      affinity_level: Number(document.getElementById("nb-aff").value),
      favorite_gifts: document.getElementById("nb-favs").value,
      disliked_gifts: document.getElementById("nb-dislikes").value,
      notes: document.getElementById("nb-notes").value,
    }),
  });
  e.target.reset();
  await loadCompanion();
  showToast("Đã thêm Neighbor mới!");
}
async function interactNeighbor(id, payload) {
  await api(`/api/companion/neighbors/${id}/interact`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  await loadCompanion();
}
async function addRecipe(e) {
  e.preventDefault();
  const ingRaw = document.getElementById("rec-ing").value;
  const ingredients = {};
  ingRaw.split(",").forEach((pair) => {
    const [k, v] = pair.split(":");
    if (k && k.trim()) ingredients[k.trim()] = Math.max(1, Number(v || 1));
  });
  await api("/api/companion/recipes", {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("rec-name").value,
      category: document.getElementById("rec-cat").value,
      ingredients,
      buff: document.getElementById("rec-buff").value,
    }),
  });
  e.target.reset();
  await loadCompanion();
  showToast("Đã thêm công thức mới!");
}
async function cookRecipe(id) {
  try {
    const res = await api(`/api/companion/recipes/${id}/cook`, { method: "POST", body: "{}" });
    showToast(res.message);
    await loadCompanion();
  } catch (err) {
    showToast(err.message);
  }
}
async function upsertInventory(e) {
  e.preventDefault();
  await api("/api/companion/inventory", {
    method: "POST",
    body: JSON.stringify({
      item_name: document.getElementById("inv-name").value,
      category: document.getElementById("inv-cat").value,
      quantity: Number(document.getElementById("inv-qty").value),
    }),
  });
  document.getElementById("inv-name").value = "";
  await loadCompanion();
}
async function adjustInv(name, cat, qty) {
  await api("/api/companion/inventory", {
    method: "POST",
    body: JSON.stringify({ item_name: name, category: cat, quantity: qty }),
  });
  await loadCompanion();
}
async function addEvent(e) {
  e.preventDefault();
  await api("/api/companion/events", {
    method: "POST",
    body: JSON.stringify({
      title: document.getElementById("ev-title").value,
      schedule_text: document.getElementById("ev-sched").value,
    }),
  });
  document.getElementById("ev-title").value = "";
  document.getElementById("ev-sched").value = "";
  await loadCompanion();
}
async function toggleEvent(id) {
  await api(`/api/companion/events/${id}/toggle`, { method: "POST", body: "{}" });
  await loadCompanion();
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

// ---------- Polling & Init ----------
async function pollStatus() {
  try {
    const data = await api("/api/status");
    renderStatus(data);
  } catch (_) {}
}

async function init() {
  drawCalibCanvas();
  renderLiveCountdowns();
  await Promise.all([pollStatus(), loadConfig(), loadCompanion(), loadFlowerWorkbench(), refreshWindowsList()]);
  setInterval(pollStatus, 1500);
  setInterval(() => {
    renderCropsOnly();
    renderLiveCountdowns();
  }, 1000);
}

init();
