"""Background TaskOrchestrator: runs selected task loop with SafetyGuard and live telemetry."""

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any

from ..config import ConfigManager
from ..core.adaptive_ai import AdaptiveAIStore
from ..core.capture import MockScreenCapture, MssScreenCapture, ScreenCapture
from ..core.feedback import SoundNotifier
from ..core.input_ctrl import InputController, MockInputController, WindowsSendInputController
from ..core.maafw_bridge import HAS_MAAFW, MAAFW_VERSION, MaaWin32Capture
from ..core.models import BotStatus, Frame, TaskLogEntry
from ..core.route_recorder import RouteRecorder
from ..core.safety import SafetyGuard
from ..core.vision import VisionEngine
from ..core.window_win import (
    IS_WINDOWS,
    MockWindowManager,
    WindowManager,
    is_user_admin,
    key_name_to_vk,
)
from .base import BaseTask
from .beachcombing import BeachcombingTask
from .cooking import CookingTask
from .daily_neighbors import DailyNeighborsTask
from .explore_assist import ExploreAssistTask
from .farming import FarmingTask
from .fishing import FishingTask
from .music_player import MusicPlayerTask
from .rhythm_dance import RhythmDanceTask
from .uno_auto import UnoAutoTask
from .wood_chopping import WoodChoppingTask


TASK_ORDER = (
    "fishing",
    "cooking",
    "explore_assist",
    "rhythm_dance",
    "wood_chop",
    "uno_auto",
    "music_player",
)
LEGACY_TASK_ALIASES = {
    "home_gather": "explore_assist",
    "beacon_nav": "explore_assist",
}
HUNGRY_OCR_KEYWORDS = (
    "没有力气",
    "无法使用工具",
    "食用食物",
    "体力不足",
    "饱食度不足",
    "out of stamina",
    "no stamina",
    "no energy",
    "hungry",
    "hết thể lực",
)
TASK_ROUTE_MAP = {
    "fishing": "fishing_coast",
    "beachcombing": "beach",
    "explore_assist": "home_gather",
    "farming": "flower_garden",
    "daily_neighbors": "home_gather",
    "wood_chop": "wood_forest",
}


class TaskOrchestrator:
    """Coordinates vision, safety checks, input control, and active automation task."""

    def __init__(
        self,
        config_manager: ConfigManager,
        companion_db: Any = None,
        window_manager: WindowManager | None = None,
        capture: ScreenCapture | None = None,
        input_ctrl: InputController | None = None,
        vision: VisionEngine | None = None,
        use_mock: bool | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.companion_db = companion_db

        cfg = self.config_manager.data
        safety_cfg = cfg.get("safety", {})
        win_cfg = cfg.get("window", {})
        maafw_cfg = cfg.get("maafw", {})
        maafw_enabled = bool(maafw_cfg.get("enabled", True))
        maafw_use_capture = maafw_enabled and bool(maafw_cfg.get("use_for_capture", True))
        maafw_use_reco = maafw_enabled and bool(maafw_cfg.get("use_for_recognition", True))
        maafw_method = str(maafw_cfg.get("screencap_method", "framepool") or "framepool")

        if use_mock is None:
            use_mock = not IS_WINDOWS

        self.is_mock_mode = bool(use_mock)

        if window_manager is not None:
            self.window_manager = window_manager
        elif self.is_mock_mode:
            self.window_manager = MockWindowManager()
        else:
            self.window_manager = WindowManager(
                win_cfg.get("title_keywords", ["Petit Planet", "PetitPlanet", "星布谷地"]),
                exclude_keywords=win_cfg.get("exclude_title_keywords"),
                pinned_title=str(win_cfg.get("pinned_title", "")),
            )

        self.maafw_capture: MaaWin32Capture | None = None
        if capture is not None:
            self.capture = capture
        elif self.is_mock_mode:
            self.capture = MockScreenCapture()
        else:
            try:
                mss_cap = MssScreenCapture()
                if HAS_MAAFW:
                    self.maafw_capture = MaaWin32Capture(
                        self.window_manager,
                        fallback=mss_cap,
                        enabled=maafw_use_capture,
                        screencap_method=maafw_method,
                    )
                    self.capture = self.maafw_capture
                else:
                    self.capture = mss_cap
            except Exception:
                self.capture = MockScreenCapture()
                self.is_mock_mode = True

        if input_ctrl is not None:
            self.input_ctrl = input_ctrl
        elif self.is_mock_mode:
            self.input_ctrl = MockInputController(
                dry_run=bool(safety_cfg.get("dry_run", False)),
                min_interval_ms=int(safety_cfg.get("min_action_interval_ms", 180)),
                jitter_ms=int(safety_cfg.get("action_jitter_ms", 90)),
            )
        else:
            # Always start LIVE on Windows (Dry-Run removed from UI so stale user_config never blocks input!)
            self.input_ctrl = WindowsSendInputController(
                dry_run=False,
                min_interval_ms=int(safety_cfg.get("min_action_interval_ms", 180)),
                jitter_ms=int(safety_cfg.get("action_jitter_ms", 90)),
            )

        if vision is not None:
            self.vision = vision
        else:
            res_rel = str(maafw_cfg.get("resource_dir", "data/maafw_resource") or "data/maafw_resource")
            res_path = Path(res_rel)
            if not res_path.is_absolute():
                res_path = self.config_manager.user_path.parent.parent / res_path
            self.vision = VisionEngine(
                templates_dir=self.config_manager.resolve_path("templates_dir"),
                reference_width=int(win_cfg.get("reference_width", 1920)),
                reference_height=int(win_cfg.get("reference_height", 1080)),
                maafw_enabled=maafw_use_reco,
                maafw_resource_dir=res_path,
                maafw_log_dir=self.config_manager.resolve_path("logs_dir") / "maafw",
            )

        self.safety = SafetyGuard(self.config_manager, self.window_manager, self.vision)
        fb_cfg = cfg.get("feedback", {})
        self.sound = SoundNotifier(enabled=bool(fb_cfg.get("sound_enabled", True)))
        self.route_recorder = RouteRecorder(
            route_path=self.config_manager.user_path.parent / "beach_route.json",
            window_manager=self.window_manager,
        )
        self.adaptive_ai = AdaptiveAIStore(
            storage_path=self.config_manager.user_path.parent / "adaptive_ai.json",
        )

        self.tasks: dict[str, BaseTask] = {
            "fishing": FishingTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
                route_recorder=self.route_recorder,
            ),
            "beachcombing": BeachcombingTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
                route_recorder=self.route_recorder,
            ),
            "farming": FarmingTask(config_manager, self.vision, self.input_ctrl, self.add_log, companion_db),
            "cooking": CookingTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
                window_manager=self.window_manager,
                adaptive_ai=self.adaptive_ai,
            ),
            "explore_assist": ExploreAssistTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
                route_recorder=self.route_recorder,
            ),
            "rhythm_dance": RhythmDanceTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
            ),
            "wood_chop": WoodChoppingTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
                route_recorder=self.route_recorder,
            ),
            "uno_auto": UnoAutoTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
            ),
            "music_player": MusicPlayerTask(
                config_manager,
                self.vision,
                self.input_ctrl,
                self.add_log,
                companion_db,
            ),
            "daily_neighbors": DailyNeighborsTask(
                config_manager, self.vision, self.input_ctrl, self.add_log, companion_db
            ),
        }

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hotkey_stop = threading.Event()
        self._hotkey_thread: threading.Thread | None = None
        self.active_task_name: str | None = None
        self.last_selected_task: str = "fishing"
        self._routine_queue: list[str] = []
        self.routine_total: int = 0
        self.routine_step_index: int = 0
        self.auto_eat_count: int = 0
        self._last_auto_eat_ts: float = 0.0
        self._last_hungry_ocr_ts: float = 0.0
        self._auto_eat_consec_fails: int = 0
        self._was_hungry_prev_eat: bool = False
        self._last_music_safety_ts: float = 0.0
        self.status: BotStatus = BotStatus.IDLE
        self.status_message: str = "Sẵn sàng (Nhấn F9 để bật/tắt, F12 dừng khẩn cấp)."
        self._last_hud_state: dict[str, str] = {
            "color": "#9aa7cc",
            "headline": "TẮT · CÂU CÁ",
            "detail": "F9 Chạy · F7 Đổi · F12 Dừng",
        }
        self.logs: list[TaskLogEntry] = []
        self.last_frame: Frame | None = None
        self.snapshots: list[dict[str, Any]] = []
        self._snapshot_seq: int = 0
        self.tick_interval_sec: float = 0.08

    def start_hotkey_listener(self) -> None:
        """Start background global Windows hotkey listener (F9 toggle, F12 emergency stop)."""
        if not IS_WINDOWS or (self._hotkey_thread and self._hotkey_thread.is_alive()):
            return
        self._hotkey_stop.clear()
        self._hotkey_thread = threading.Thread(target=self._hotkey_loop, name="hotkey-listener", daemon=True)
        self._hotkey_thread.start()

    def stop_hotkey_listener(self) -> None:
        self._hotkey_stop.set()

    def _resolve_task_name(self, task_name: str) -> str:
        name = str(task_name or "").strip()
        return LEGACY_TASK_ALIASES.get(name, name)

    def get_f7_tasks(self) -> list[str]:
        """Return the ordered list of tasks enabled for HUD / F7 quick-cycling."""
        raw = self.config_manager.data.get("feedback", {}).get("hud_tasks")
        if isinstance(raw, list):
            seen: set[str] = set()
            valid: list[str] = []
            for item in raw:
                resolved = self._resolve_task_name(str(item))
                if resolved in TASK_ORDER and resolved not in seen:
                    seen.add(resolved)
                    valid.append(resolved)
            if valid:
                # Preserve clean TASK_ORDER ordering
                return [t for t in TASK_ORDER if t in seen]
        return list(TASK_ORDER)

    def select_task(self, task_name: str) -> dict[str, Any]:
        """Select which task F9 / Quick Start will run (without starting it yet)."""
        with self._lock:
            resolved = self._resolve_task_name(task_name)
            if resolved not in self.tasks:
                raise ValueError(f"Unknown task: {task_name}")
            self.last_selected_task = resolved
            if not (self._thread and self._thread.is_alive()):
                self.active_task_name = resolved
            label = self.tasks[resolved].display_name
            f7_list = self.get_f7_tasks()
            pos_txt = (
                f" [{f7_list.index(resolved) + 1}/{len(f7_list)} F7]"
                if resolved in f7_list
                else ""
            )
            self.add_log("info", "system", f"Đã chọn chế độ: {label}{pos_txt} (nhấn F9 hoặc ▶ để chạy).")
            self.sound.play("switch")
            return self.get_status()

    def cycle_task(self) -> dict[str, Any]:
        """Cycle ONLY through the user's selected HUD/F7 tasks (bound to F7 in-game)."""
        was_running = bool(self._thread and self._thread.is_alive())
        if was_running:
            self.stop_task(emergency=False)
        with self._lock:
            cycle_list = self.get_f7_tasks()
            cur = self._resolve_task_name(self.last_selected_task)
            if cur in cycle_list:
                nxt = cycle_list[(cycle_list.index(cur) + 1) % len(cycle_list)]
            else:
                nxt = cycle_list[0]
        return self.select_task(nxt)

    def _trigger_hotkey_action(self, action_id: str, key_label: str) -> None:
        """Execute a global hotkey action cleanly."""
        if action_id == "stop":
            if self.route_recorder.is_recording:
                self.stop_route_recording()
            if self._thread and self._thread.is_alive():
                self.stop_task(emergency=True)
            else:
                self.input_ctrl.release_all()
            return
        if action_id == "switch":
            self.cycle_task()
            return
        if action_id == "toggle":
            is_running = bool(self._thread and self._thread.is_alive())
            if is_running:
                self.add_log("info", "hotkey", f"Nhấn {key_label} -> Tạm dừng tác vụ.")
                self.stop_task(emergency=False)
            else:
                target = self.last_selected_task or self.active_task_name or "fishing"
                self.add_log("info", "hotkey", f"Nhấn {key_label} -> Bắt đầu {target}.")
                self.start_task(target, focus_game=False)
            return
        if action_id == "resident":
            is_running = bool(self._thread and self._thread.is_alive())
            if is_running and self.active_task_name == "explore_assist":
                self.add_log("info", "hotkey", f"Nhấn {key_label} -> Tắt Trợ lý Thám hiểm.")
                self.stop_task(emergency=False)
            else:
                self.add_log("info", "hotkey", f"Nhấn {key_label} -> BẬT Trợ lý Thám hiểm & Nhặt đồ!")
                self.start_task("explore_assist", focus_game=False)
            return
        if action_id == "capture":
            self.capture_in_game_snapshot(source=f"phím {key_label}")

    def _hotkey_loop(self) -> None:
        """Dual-layer Windows global hotkey listener: Win32 RegisterHotKey (WM_HOTKEY) + 20ms GetAsyncKeyState.

        - RegisterHotKey captures customizable global hotkeys instantaneously across the game AND Desktop App window
          (preventing Edge/Chrome from swallowing F-keys).
        - Fast 20ms GetAsyncKeyState with (0x8000 | 0x0001) captures Mouse4/Mouse5 and serves as fallback
          for any key another program already registered.
        """
        import ctypes
        from ..core import window_win as _ww

        id_to_action = {
            1: "switch",
            3: "toggle",
            4: "capture",
            5: "stop",
            6: "resident",
        }
        registered_keys: dict[int, str] = {}
        was_down: dict[str, bool] = {a: False for a in id_to_action.values()}
        last_fired: dict[str, float] = {a: 0.0 for a in id_to_action.values()}
        last_err_log = 0.0

        def _get_bindings() -> dict[str, str]:
            safety_cfg = self.config_manager.data.get("safety", {})
            return {
                "switch": str(safety_cfg.get("switch_task_hotkey", "F7")).strip(),
                "toggle": str(safety_cfg.get("toggle_hotkey", "F9")).strip(),
                "capture": str(safety_cfg.get("capture_hotkey", "F10")).strip(),
                "stop": str(safety_cfg.get("emergency_stop_key", "F12")).strip(),
                "resident": str(safety_cfg.get("resident_hotkey", "mouse_x1")).strip(),
            }

        def _sync_register_hotkeys(bindings: dict[str, str]) -> None:
            if not IS_WINDOWS:
                return
            for hk_id, action in id_to_action.items():
                key_name = bindings.get(action, "")
                if registered_keys.get(hk_id) == key_name:
                    continue
                if hk_id in registered_keys:
                    try:
                        _ww.user32.UnregisterHotKey(None, hk_id)
                    except Exception:
                        pass
                    registered_keys.pop(hk_id, None)
                if not key_name or key_name.lower().startswith("mouse_"):
                    continue
                try:
                    vk = key_name_to_vk(key_name)
                    if _ww.user32.RegisterHotKey(None, hk_id, _ww.MOD_NOREPEAT, vk):
                        registered_keys[hk_id] = key_name
                except Exception:
                    pass

        def _fire_debounced(action: str, key_label: str) -> None:
            now = time.monotonic()
            min_gap = 0.22 if action == "stop" else 0.28
            if (now - last_fired.get(action, 0.0)) < min_gap:
                return
            last_fired[action] = now
            self._trigger_hotkey_action(action, key_label)

        # Initial registration & drain stale GetAsyncKeyState 0x0001 bits before entering loop
        init_bindings = _get_bindings()
        _sync_register_hotkeys(init_bindings)
        for key_name in init_bindings.values():
            if key_name:
                self.window_manager.poll_key_state(key_name)
        reg_summary = ", ".join(f"{v}" for v in init_bindings.values() if v)
        self.add_log("info", "hotkey", f"Phím tắt toàn cục đã sẵn sàng: {reg_summary}")

        msg = _ww._MSG() if IS_WINDOWS else None
        try:
            while not self._hotkey_stop.is_set():
                try:
                    bindings = _get_bindings()
                    _sync_register_hotkeys(bindings)

                    # 1. Drain native Win32 WM_HOTKEY messages (instant, zero missed taps)
                    if IS_WINDOWS and msg is not None:
                        while _ww.user32.PeekMessageW(
                            ctypes.byref(msg), None, _ww.WM_HOTKEY, _ww.WM_HOTKEY, _ww.PM_REMOVE
                        ):
                            hk_id = int(msg.wParam)
                            action = id_to_action.get(hk_id)
                            if action:
                                _fire_debounced(action, bindings.get(action, action))

                    # 2. Fast 20ms GetAsyncKeyState polling (handles Mouse4/Mouse5 + unregistered fallback keys)
                    registered_actions = {id_to_action[hid] for hid in registered_keys}
                    for action, key_name in bindings.items():
                        if not key_name:
                            continue
                        is_down, was_pressed = self.window_manager.poll_key_state(key_name)
                        prev = was_down.get(action, False)
                        was_down[action] = is_down
                        # If WM_HOTKEY already owns this key, only fall back if pressed (debounce prevents double fire)
                        if action in registered_actions and not (is_down and not prev):
                            continue
                        if (is_down and not prev) or (was_pressed and not prev):
                            _fire_debounced(action, key_name)
                except Exception as exc:
                    now = time.monotonic()
                    if now - last_err_log >= 5.0:
                        last_err_log = now
                        self.add_log("warning", "hotkey", f"Lỗi lắng nghe phím tắt: {exc}")
                self._hotkey_stop.wait(0.02)
        finally:
            if IS_WINDOWS:
                for hk_id in list(registered_keys.keys()):
                    try:
                        _ww.user32.UnregisterHotKey(None, hk_id)
                    except Exception:
                        pass

    def _default_route_for_selected_task(self) -> str:
        task_name = self._resolve_task_name(self.last_selected_task or "beachcombing")
        return TASK_ROUTE_MAP.get(task_name, "beach")

    def start_route_recording(self, route_name: str | None = None, focus_game: bool = True) -> dict[str, Any]:
        slot = route_name or self._default_route_for_selected_task()
        if self._thread and self._thread.is_alive():
            self.stop_task(emergency=False)
        if focus_game and not self.is_mock_mode:
            win = self.window_manager.find_game_window()
            if win is not None and not win.is_foreground:
                self.window_manager.focus_window(win.hwnd)
        info = self.route_recorder.start(route_name=slot)
        self.add_log(
            "info",
            "route",
            f"🔴 Đang GHI lộ trình [{info['route_name']}] (WASD + chuột camera)! Đi 1 vòng rồi nhấn F8 để lưu.",
        )
        return info

    def stop_route_recording(self) -> dict[str, Any]:
        info = self.route_recorder.stop()
        rname = info.get("route_name", "beach")
        if info.get("has_route"):
            if rname == "beach":
                self.config_manager.save_user_overrides({"tasks": {"beachcombing": {"mode": "recorded_route"}}})
            elif rname == "home_gather":
                self.config_manager.save_user_overrides({"tasks": {"explore_assist": {"mode": "explore_route"}}})
            elif rname == "flower_garden":
                self.config_manager.save_user_overrides({"tasks": {"explore_assist": {"mode": "explore_route"}}})
            elif rname == "fishing_coast":
                self.config_manager.save_user_overrides({"tasks": {"fishing": {"use_recorded_route": True}}})
            self.add_log(
                "info",
                "route",
                f"✅ Đã lưu lộ trình [{rname}] ({info['segment_count']} đoạn · {info['total_duration_sec']}s)!",
            )
        else:
            self.add_log("warning", "route", f"Đã dừng ghi lộ trình [{rname}] (chưa ghi được phím/chuột nào).")
        return info

    def clear_route(self, route_name: str = "beach") -> dict[str, Any]:
        self.route_recorder.clear_route(route_name=route_name)
        self.add_log("info", "route", f"Đã xóa lộ trình [{route_name}] đã lưu.")
        return self.route_recorder.get_info(route_name=route_name)

    def add_log(self, level: str, task: str, message: str) -> None:
        with self._lock:
            self.logs.append(TaskLogEntry(timestamp=time.time(), level=level, task=task, message=message))
            if len(self.logs) > 250:
                self.logs = self.logs[-250:]

    def set_dry_run(self, enabled: bool) -> None:
        with self._lock:
            self.input_ctrl.set_dry_run(enabled)
            self.config_manager.save_user_overrides({"safety": {"dry_run": bool(enabled)}})
            mode_txt = "BẬT (chỉ mô phỏng, không gửi phím)" if enabled else "TẮT (gửi thao tác thật tới Windows)"
            self.add_log("warning" if not enabled else "info", "system", f"Chế độ Dry-Run: {mode_txt}")

    def start_task(self, task_name: str, focus_game: bool | None = None) -> dict[str, Any]:
        return self._start_task_internal(task_name, focus_game=focus_game, clear_routine=True)

    def start_routine(self, task_names: list[str], focus_game: bool | None = None) -> dict[str, Any]:
        """One-Click Chained Routine: runs tasks sequentially as each completes."""
        cleaned: list[str] = []
        for raw in task_names:
            name = self._resolve_task_name(str(raw))
            if name not in self.tasks:
                raise ValueError(f"Unknown task in routine: {name}")
            if name not in cleaned:
                cleaned.append(name)
        if not cleaned:
            raise ValueError("Danh sách chuỗi tác vụ trống.")
        if self._thread and self._thread.is_alive():
            self.stop_task()
        with self._lock:
            self._routine_queue = list(cleaned[1:])
            self.routine_total = len(cleaned)
            self.routine_step_index = 1
            labels = " → ".join(self.tasks[n].display_name for n in cleaned)
            self.add_log("info", "routine", f"🚀 Bắt đầu Chuỗi Việc Một Chạm ({len(cleaned)} bước): {labels}")
        return self._start_task_internal(cleaned[0], focus_game=focus_game, clear_routine=False)

    def _start_task_internal(
        self,
        task_name: str,
        focus_game: bool | None = None,
        clear_routine: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            task_name = self._resolve_task_name(task_name)
            if task_name not in self.tasks:
                raise ValueError(f"Unknown task: {task_name}")
            if self._thread and self._thread.is_alive():
                self.stop_task()
            if clear_routine:
                self._routine_queue = []
                self.routine_total = 0
                self.routine_step_index = 0
            self.safety.start_session()
            self._auto_eat_consec_fails = 0
            self._was_hungry_prev_eat = False
            self._last_auto_eat_ts = 0.0
            self.active_task_name = task_name
            self.last_selected_task = task_name
            task = self.tasks[task_name]
            task.reset()
            self._stop_event.clear()
            self.status = BotStatus.RUNNING
            self.status_message = f"Đang chạy: {task.display_name}"
            self.add_log(
                "info",
                task_name,
                f"Bắt đầu {task.display_name} (Dry-Run={self.input_ctrl.dry_run}, Mock={self.is_mock_mode}).",
            )
            should_focus = (
                bool(self.config_manager.data.get("window", {}).get("auto_focus_on_start", True))
                if focus_game is None
                else bool(focus_game)
            )
            if should_focus and not self.is_mock_mode:
                win = self.window_manager.find_game_window()
                if win is not None and not win.is_foreground:
                    self.window_manager.focus_window(win.hwnd)
                    self.add_log("info", "system", f"Đã tự động chuyển sang cửa sổ game '{win.title}'.")
            self._thread = threading.Thread(target=self._run_loop, name=f"task-{task_name}", daemon=True)
            self._thread.start()
            self.sound.play("start")
            return self.get_status()

    def focus_game_window(self) -> tuple[bool, str]:
        win = self.window_manager.find_game_window()
        if win is None:
            return False, "Không tìm thấy cửa sổ game. Hãy mở Petit Planet hoặc chọn cửa sổ ở tab Hiệu chỉnh."
        ok = self.window_manager.focus_window(win.hwnd)
        if ok:
            return True, f"Đã chuyển sang cửa sổ game '{win.title}'."
        return False, f"Không thể tự chuyển focus sang '{win.title}' (nếu game chạy quyền Admin, hãy Alt+Tab thủ công hoặc chạy trợ lý bằng Run as administrator)."

    def stop_task(self, emergency: bool = False) -> dict[str, Any]:
        with self._lock:
            if emergency:
                self.safety.trigger_emergency_stop()
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._routine_queue = []
            self.routine_total = 0
            self.routine_step_index = 0
            if self.active_task_name and self.active_task_name in self.tasks:
                self.tasks[self.active_task_name].on_stop()
            self.input_ctrl.release_all()
            if emergency:
                self.status = BotStatus.STOPPED_EMERGENCY
                self.status_message = "Đã dừng khẩn cấp và nhả toàn bộ phím/chuột."
                self.add_log("warning", "safety", self.status_message)
                self.sound.play("emergency")
            else:
                self.status = BotStatus.IDLE
                self.status_message = "Đã dừng tác vụ."
                self.add_log("info", "system", "Đã dừng tác vụ an toàn.")
                self.sound.play("stop")
            return self.get_status()

    def step_once(self) -> BotStatus:
        """Run a single orchestration tick (useful for deterministic testing)."""
        with self._lock:
            task_name = self.active_task_name
            if not task_name or task_name not in self.tasks:
                return BotStatus.IDLE
            task = self.tasks[task_name]

        # Ultra-low-latency path for `music_player`: avoids 25-40ms screenshot overhead on every 4ms musical tick!
        if task_name == "music_player":
            now_m = time.monotonic()
            if (now_m - self._last_music_safety_ts) >= 0.40:
                self._last_music_safety_ts = now_m
                window = self.window_manager.find_game_window()
                frame = Frame(width=1280, height=720)
                modal_roi = self.config_manager.get_roi("center_modal", frame.width, frame.height)
                safety_res = self.safety.check(window, frame, center_modal_roi=modal_roi)
                if not safety_res.allowed:
                    self.input_ctrl.release_all()
                    with self._lock:
                        prev_status = self.status
                        self.status = safety_res.status
                        self.status_message = safety_res.reason
                        if prev_status != safety_res.status:
                            self.add_log("warning", "safety", safety_res.reason)
                        if safety_res.status in (
                            BotStatus.STOPPED_EMERGENCY,
                            BotStatus.STOPPED_TIME_LIMIT,
                            BotStatus.PAUSED_VERIFICATION,
                        ):
                            task.on_stop()
                            self._stop_event.set()
                            self.sound.play("emergency")
                    return safety_res.status
            else:
                # Still check F12 emergency hotkey instantaneously on every 4ms tick
                ekey = str(self.config_manager.data.get("safety", {}).get("emergency_stop_key", "F12"))
                if self.window_manager.is_key_pressed(ekey):
                    self.stop_task(emergency=True)
                    return BotStatus.STOPPED_EMERGENCY
                frame = Frame(width=1280, height=720)
        else:
            window = self.window_manager.find_game_window()
            frame = self.capture.grab(window.client_rect if window else None)
            self.last_frame = frame
            modal_roi = self.config_manager.get_roi("center_modal", frame.width, frame.height)

            safety_res = self.safety.check(window, frame, center_modal_roi=modal_roi)
            if not safety_res.allowed:
                self.input_ctrl.release_all()
                with self._lock:
                    prev_status = self.status
                    self.status = safety_res.status
                    self.status_message = safety_res.reason
                    if prev_status != safety_res.status:
                        self.add_log("warning", "safety", safety_res.reason)
                    if safety_res.status in (
                        BotStatus.STOPPED_EMERGENCY,
                        BotStatus.STOPPED_TIME_LIMIT,
                        BotStatus.PAUSED_VERIFICATION,
                    ):
                        task.on_stop()
                        self._stop_event.set()
                        self.sound.play("emergency")
                return safety_res.status

        with self._lock:
            self.status = BotStatus.RUNNING
            self.status_message = f"Đang chạy: {task.display_name}"

        eat_res = self._check_and_auto_eat(frame, task_name)
        if eat_res == "out_of_food_stop":
            self.input_ctrl.release_all()
            with self._lock:
                task.on_stop()
                self.status = BotStatus.IDLE
                self.status_message = "Đã dừng an toàn vì hết thức ăn hồi thể lực."
                self._stop_event.set()
            self.sound.play("stop")
            return BotStatus.IDLE
        if eat_res == "ate":
            return BotStatus.RUNNING

        task_state = task.step(frame)
        if task_state == "completed":
            self.input_ctrl.release_all()
            with self._lock:
                if self._routine_queue:
                    nxt_name = self._routine_queue.pop(0)
                    self.routine_step_index += 1
                    self.active_task_name = nxt_name
                    self.last_selected_task = nxt_name
                    nxt_task = self.tasks[nxt_name]
                    nxt_task.reset()
                    self.status = BotStatus.RUNNING
                    self.status_message = f"Chuỗi [{self.routine_step_index}/{self.routine_total}]: {nxt_task.display_name}"
                    self.add_log(
                        "info",
                        "routine",
                        f"⏭️ Xong {task.display_name} -> chuyển sang bước [{self.routine_step_index}/{self.routine_total}]: {nxt_task.display_name}!",
                    )
                    self.sound.play("switch")
                    return BotStatus.RUNNING
                self.routine_total = 0
                self.routine_step_index = 0
                self.status = BotStatus.IDLE
                self.status_message = f"Đã hoàn thành: {task.display_name}"
                self._stop_event.set()
            self.sound.play("complete")
            return BotStatus.IDLE
        return BotStatus.RUNNING

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.step_once()
            except Exception as exc:
                import traceback

                tb = traceback.extract_tb(exc.__traceback__)
                loc = f" ({Path(tb[-1].filename).name}:{tb[-1].lineno})" if tb else ""
                err_txt = f"{type(exc).__name__}: {exc}{loc}"
                self.input_ctrl.release_all()
                with self._lock:
                    self.status = BotStatus.ERROR
                    self.status_message = f"Lỗi runtime: {err_txt}"
                    self.add_log("error", self.active_task_name or "system", err_txt)
                    self._stop_event.set()
                break
            # 250 Hz studio precision for music_player (<4ms jitter), 60 FPS for rhythm dance, 40-45 FPS for others!
            wait_sec = self.tick_interval_sec
            if self.active_task_name == "music_player":
                wait_sec = 0.004
            elif self.active_task_name == "rhythm_dance":
                wait_sec = 0.016
            elif self.active_task_name == "cooking":
                cstate = getattr(self.tasks["cooking"], "state", "")
                if cstate in ("waiting_anim", "pressing_esc", "confirming", "cooldown", "post_select_cook"):
                    wait_sec = 0.016
                else:
                    wait_sec = 0.022
            elif self.active_task_name in ("explore_assist", "wood_chop"):
                wait_sec = 0.025
            elif self.active_task_name == "fishing":
                fstate = getattr(self.tasks["fishing"], "state", "")
                if fstate == "reeling":
                    wait_sec = 0.022
                elif fstate in ("aiming_cast", "waiting_bite", "watching_bite"):
                    wait_sec = 0.030
            self._stop_event.wait(wait_sec)

    def _check_and_auto_eat(self, frame: Frame, task_name: str) -> str:
        """Global Auto-Eat guard + Self-Learning Eating AI across all overworld auto tasks."""
        ae_cfg = self.config_manager.data.get("auto_eat", {})
        enabled = bool(ae_cfg.get("enabled", True))
        ai_learning = bool(ae_cfg.get("ai_learning_enabled", True))
        if not enabled and not ai_learning:
            return "none"
        if task_name in ("cooking", "rhythm_dance", "uno_auto", "music_player"):
            return "none"
        if task_name == "fishing" and getattr(self.tasks["fishing"], "state", "") == "reeling":
            return "none"

        now = time.monotonic()
        food_key = str(ae_cfg.get("food_key", "z")).strip() or "z"
        hunger_roi = self.config_manager.get_roi("hunger_zero_area", frame.width, frame.height)
        slot_roi = self.config_manager.get_roi("food_slot_area", frame.width, frame.height)
        stamina_roi = self.config_manager.get_roi("stamina_bar_area", frame.width, frame.height)

        is_hungry, reason = self.vision.detect_hunger_zero(
            frame,
            roi=hunger_roi,
            check_orange_zero=bool(ae_cfg.get("check_orange_zero", True)),
        )

        if not is_hungry and bool(ae_cfg.get("check_ocr_toast", True)) and ("ocr_text" in frame.mock_signals):
            modal_roi = self.config_manager.get_roi("center_modal", frame.width, frame.height)
            txt = self.vision.read_text(frame, roi=modal_roi).lower()
            if txt and any(kw in txt for kw in HUNGRY_OCR_KEYWORDS):
                is_hungry = True
                reason = "thông báo hết thể lực"

        empty_match = (
            self.vision.detect_food_slot_empty_pixel(frame, roi=slot_roi)
            if hasattr(self.vision, "detect_food_slot_empty_pixel")
            else self.vision.match_template(frame, "food_empty.png", roi=slot_roi, threshold=0.76)
        )

        # Self-learning Eating AI: passively observe stamina/food-slot & manual `[Z]` eats on live/mock frames!
        features: dict[str, Any] = {"stamina_ratio": None, "slot_vec": None, "has_valid_hud": False}
        eat_ai = self.adaptive_ai.auto_eat if ai_learning else None
        if eat_ai is not None:
            features = eat_ai.extract_eat_features(frame, food_slot_roi=slot_roi, stamina_roi=stamina_roi)
            manual_pressed = bool(frame.mock_signals.get("manual_food_key_pressed", False))
            if not manual_pressed and IS_WINDOWS and hasattr(self.window_manager, "is_key_pressed"):
                vk = key_name_to_vk(food_key)
                if vk:
                    try:
                        manual_pressed = bool(self.window_manager.is_key_pressed(vk))
                    except Exception:
                        manual_pressed = False
            obs = eat_ai.observe_frame(
                task_name=task_name,
                features=features,
                is_hungry=is_hungry,
                pixel_empty_slot=bool(empty_match.found),
                manual_food_key_pressed=manual_pressed,
                now=now,
            )
            if obs.get("event"):
                self.adaptive_ai.save()
                if obs.get("message"):
                    self.add_log("info", "auto_eat", str(obs["message"]))

        if not enabled:
            return "none"

        cfg_cooldown = max(2.0, float(ae_cfg.get("cooldown_sec", 6.0)))
        if eat_ai is not None and eat_ai.auto_eats_learned >= 1:
            cooldown = min(cfg_cooldown, max(2.2, eat_ai.learned_cooldown_sec))
        else:
            cooldown = cfg_cooldown
        if self._last_auto_eat_ts > 0.0 and (now - self._last_auto_eat_ts) < cooldown:
            return "none"

        # AI Proactive Stamina Eat: eat smoothly BEFORE hitting 0 stamina based on learned habits!
        if not is_hungry and eat_ai is not None and bool(ae_cfg.get("proactive_stamina_eat", True)):
            proactive_hit, proactive_reason = eat_ai.should_proactive_eat(features, enabled=True)
            if proactive_hit:
                is_hungry = True
                reason = proactive_reason

        if not is_hungry:
            self._auto_eat_consec_fails = 0
            self._was_hungry_prev_eat = False
            return "none"

        learned_empty = False
        if eat_ai is not None and not empty_match.found:
            learned_empty, _ = eat_ai.is_slot_empty_learned(features.get("slot_vec"))

        max_fails = max(1, int(ae_cfg.get("max_consecutive_fails", 3)))
        if self._was_hungry_prev_eat:
            self._auto_eat_consec_fails += 1

        if empty_match.found or learned_empty or self._auto_eat_consec_fails >= max_fails:
            self.add_log(
                "warning",
                "auto_eat",
                f"⚠️ Phát hiện hết thức ăn ở ô phím tắt [{food_key.upper()}] — hãy gắn thêm đồ ăn!",
            )
            self._last_auto_eat_ts = now
            if bool(ae_cfg.get("stop_when_out_of_food", False)):
                return "out_of_food_stop"
            return "none"

        hold_ms = eat_ai.learned_food_hold_ms if eat_ai is not None else 80
        self.input_ctrl.release_all()
        self.input_ctrl.press(food_key, hold_ms=hold_ms)
        self._last_auto_eat_ts = now
        self._was_hungry_prev_eat = True
        self.auto_eat_count += 1
        if eat_ai is not None:
            eat_ai.begin_auto_eat(task_name=task_name, features=features, is_hungry=is_hungry, now=now)
            self.adaptive_ai.save()
        self.add_log(
            "info",
            "auto_eat",
            f"🍱 Phát hiện bị đói ({reason}) -> tự nhấn [{food_key.upper()}] ({hold_ms}ms) ăn hồi lực! (lần #{self.auto_eat_count})",
        )
        return "ate"

    def _play_capture_beep(self) -> None:
        self.sound.play("capture")

    def run_pixel_diagnostics_now(self, switch_to_game: bool = False) -> dict[str, Any]:
        """Capture the current game window (or latest frame) and benchmark all pure-pixel detectors."""
        win = self.window_manager.find_game_window()
        if win is not None and win.client_rect.width > 0 and win.client_rect.height > 0:
            prev_fg = self.window_manager.get_foreground_hwnd()
            switched = False
            if switch_to_game and not win.is_foreground:
                switched = self.window_manager.focus_window(win.hwnd)
                time.sleep(0.35)
            try:
                frame = self.capture.grab(win.client_rect)
                self.last_frame = frame
            finally:
                if switched and prev_fg and prev_fg != win.hwnd:
                    time.sleep(0.05)
                    self.window_manager.focus_window(prev_fg)
        elif self.last_frame is not None:
            frame = self.last_frame
        else:
            return {
                "ok": False,
                "error": "Không tìm thấy cửa sổ game Petit Planet! Hãy mở game rồi bấm kiểm tra lại.",
                "checks": [],
            }
        return self.vision.run_pixel_diagnostics(frame)

    def get_hud_state(self) -> dict[str, Any]:
        """Non-blocking real-time state dictionary (auto-hides floating HUD while tasks are running)."""
        task_labels = {
            "fishing": "CÂU CÁ",
            "cooking": "NẤU ĂN",
            "explore_assist": "THÁM HIỂM",
            "rhythm_dance": "NHẢY NHỊP",
            "wood_chop": "CHẶT GỖ",
            "uno_auto": "AI UNO",
            "music_player": "ĐÀN NHẠC",
            "beachcombing": "BÃI BIỂN",
            "farming": "TRỒNG TRỌT",
            "daily_neighbors": "HẰNG NGÀY",
        }
        # Never block the HUD Win32 UI thread if a worker thread temporarily holds self._lock
        if not self._lock.acquire(blocking=False):
            return dict(self._last_hud_state)
        try:
            safety_cfg = self.config_manager.data.get("safety", {})
            fb_cfg = self.config_manager.data.get("feedback", {})
            hide_while_running = bool(fb_cfg.get("hide_hud_while_running", True))
            hk_switch = str(safety_cfg.get("switch_task_hotkey", "F7")).strip() or "F7"
            hk_toggle = str(safety_cfg.get("toggle_hotkey", "F9")).strip() or "F9"
            hk_stop = str(safety_cfg.get("emergency_stop_key", "F12")).strip() or "F12"

            mode_tag = "DRY-RUN" if self.input_ctrl.dry_run else "LIVE"
            tname = task_labels.get(self.active_task_name or "", "")
            metrics = (
                self.tasks[self.active_task_name].metrics
                if self.active_task_name and self.active_task_name in self.tasks
                else None
            )
            if self.status == BotStatus.RUNNING and metrics is not None:
                color = "#ffbe5c" if self.input_ctrl.dry_run else "#5be49b"
                prefix = (
                    f"CHUỖI [{self.routine_step_index}/{self.routine_total}]: {tname}"
                    if self.routine_total > 1
                    else f"CHẠY: {tname}"
                )
                headline = f"{prefix} · {metrics.cycles_completed} lượt"
                detail = metrics.last_action or metrics.last_detection or f"Trạng thái: {metrics.state}"
                res: dict[str, Any] = {
                    "color": color,
                    "headline": headline,
                    "detail": detail,
                    "visible": not hide_while_running,
                }
                self._last_hud_state = res
                return res
            if self.status == BotStatus.PAUSED_FOCUS:
                res = {
                    "color": "#ffbe5c",
                    "headline": f"CHỜ GAME: {tname} [{mode_tag}]",
                    "detail": f"Alt+Tab vào game để tự chạy tiếp · {hk_toggle} Tắt",
                    "visible": not hide_while_running,
                }
                self._last_hud_state = res
                return res
            if self.status in (BotStatus.PAUSED_VERIFICATION, BotStatus.STOPPED_EMERGENCY, BotStatus.ERROR):
                res = {
                    "color": "#ff5d73",
                    "headline": "ĐÃ DỪNG KHẨN CẤP / CẢNH BÁO",
                    "detail": self.status_message[:54],
                    "visible": True,
                }
                self._last_hud_state = res
                return res
            f7_list = self.get_f7_tasks()
            cur_sel = self._resolve_task_name(self.last_selected_task)
            last_label = task_labels.get(cur_sel, "CÂU CÁ")
            f7_pos = f"{f7_list.index(cur_sel) + 1}/{len(f7_list)}" if cur_sel in f7_list else f"0/{len(f7_list)}"
            res = {
                "color": "#9aa7cc",
                "headline": f"TẮT · {last_label} [{f7_pos} {hk_switch}]",
                "detail": f"{hk_toggle} Chạy · {hk_switch} Đổi ({len(f7_list)} mục) · {hk_stop} Dừng",
                "visible": True,
            }
            self._last_hud_state = res
            return res
        finally:
            self._lock.release()

    def _store_snapshot(self, frame: Frame, jpeg_bytes: bytes | None, source: str) -> dict[str, Any]:
        with self._lock:
            self._snapshot_seq += 1
            entry = {
                "id": self._snapshot_seq,
                "timestamp": frame.timestamp,
                "width": frame.width,
                "height": frame.height,
                "source": source,
                "frame": frame,
                "jpeg": jpeg_bytes,
            }
            self.last_frame = frame
            self.snapshots.append(entry)
            if len(self.snapshots) > 8:
                self.snapshots = self.snapshots[-8:]
            return entry

    def capture_in_game_snapshot(self, source: str = "hotkey") -> dict[str, Any]:
        """Immediately grab the game window (or primary screen fallback) without switching windows."""
        win = self.window_manager.find_game_window()
        region = (
            win.client_rect
            if (win is not None and win.client_rect.width > 0 and win.client_rect.height > 0)
            else None
        )
        frame = self.capture.grab(region)
        jpg = self.capture.encode_jpeg(frame)
        entry = self._store_snapshot(frame, jpg, source=source)
        self.add_log(
            "info",
            "calibrate",
            f"Đã chụp ảnh mẫu #{entry['id']} ({frame.width}x{frame.height}) qua {source}.",
        )
        self._play_capture_beep()
        return {
            "id": entry["id"],
            "timestamp": entry["timestamp"],
            "width": entry["width"],
            "height": entry["height"],
            "source": entry["source"],
            "has_image": jpg is not None,
        }

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "id": s["id"],
                    "timestamp": s["timestamp"],
                    "width": s["width"],
                    "height": s["height"],
                    "source": s["source"],
                    "has_image": s["jpeg"] is not None,
                }
                for s in reversed(self.snapshots)
            ]

    def get_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        with self._lock:
            for s in self.snapshots:
                if s["id"] == snapshot_id:
                    return s
            return None

    def capture_preview_jpeg(
        self,
        switch_to_game: bool = True,
        delay_sec: float = 0.0,
    ) -> tuple[bytes | None, str | None]:
        """Capture the game window as JPEG.

        On Windows single-screen setups, optionally switches focus to the game window,
        waits briefly for Windows DWM to paint it, captures the client area, and restores
        the user's previous foreground window (the Dashboard browser).
        """
        if delay_sec > 0:
            time.sleep(min(10.0, float(delay_sec)))

        window = self.window_manager.find_game_window()
        if window is None:
            return (
                None,
                "Không tìm thấy cửa sổ game Petit Planet! Hãy mở game hoặc chọn đúng cửa sổ game ở danh sách bên dưới.",
            )

        prev_fg = self.window_manager.get_foreground_hwnd()
        switched = False
        if switch_to_game and not window.is_foreground:
            switched = self.window_manager.focus_window(window.hwnd)
            # Allow Windows/DirectX to render the restored/focused frame
            time.sleep(0.45)
            refreshed = self.window_manager.find_game_window()
            if refreshed is not None:
                window = refreshed

        try:
            if window.client_rect.width <= 0 or window.client_rect.height <= 0:
                return (
                    None,
                    f"Cửa sổ '{window.title}' đang bị thu nhỏ (minimized). Hãy mở lại cửa sổ game rồi thử chụp lại.",
                )
            frame = self.capture.grab(window.client_rect)
            jpg = self.capture.encode_jpeg(frame)
            self._store_snapshot(frame, jpg, source="nút chụp Dashboard")
            if jpg is None:
                return (
                    None,
                    "Chưa có khung hình OpenCV (đang chạy Mock hoặc chưa cài opencv-python trên Windows).",
                )
            return jpg, None
        finally:
            if switched and prev_fg and prev_fg != window.hwnd:
                time.sleep(0.05)
                self.window_manager.focus_window(prev_fg)

    def test_game_input(self, key: str = "d", hold_ms: int = 300) -> dict[str, Any]:
        """Diagnostic helper: switches to game window and sends 1 real test key (even if dry_run is checked, reports clearly)."""
        win = self.window_manager.find_game_window()
        if win is None:
            return {
                "ok": False,
                "message": "Không tìm thấy cửa sổ game Petit Planet! Hãy mở game trước khi test phím.",
            }
        prev_fg = self.window_manager.get_foreground_hwnd()
        if not win.is_foreground:
            self.window_manager.focus_window(win.hwnd)
            time.sleep(0.35)

        was_dry = self.input_ctrl.dry_run
        before_blocked = self.input_ctrl.blocked_count
        try:
            # Always test live OS SendInput during explicit user input test
            self.input_ctrl.dry_run = False
            self.input_ctrl.press(key, hold_ms=max(80, min(1000, int(hold_ms))))
        finally:
            self.input_ctrl.dry_run = was_dry

        blocked_now = self.input_ctrl.blocked_count > before_blocked
        if blocked_now:
            msg = self.input_ctrl.last_error or "Windows đã chặn SendInput (hãy chạy bằng Run as administrator)."
            self.add_log("error", "test", msg)
            return {"ok": False, "blocked": True, "is_admin": is_user_admin(), "message": msg}

        if prev_fg and prev_fg != win.hwnd:
            time.sleep(0.15)
            self.window_manager.focus_window(prev_fg)

        msg = (
            f"Windows ĐÃ CHẤP NHẬN lệnh gửi phím '{key.upper()}' ({hold_ms}ms) vào '{win.title}'! "
            "Nếu nhân vật trong game vẫn KHÔNG nhúc nhích dù đã chạy quyền Admin, có thể game chỉ nhận phần cứng thật (anti-cheat chặn SendInput ảo)."
        )
        self.add_log("info", "test", msg)
        return {"ok": True, "blocked": False, "is_admin": is_user_admin(), "message": msg}

    def apply_maafw_config(self, maafw_cfg: dict[str, Any]) -> None:
        """Apply updated MaaFramework capture & recognition settings live without restarting."""
        enabled = bool(maafw_cfg.get("enabled", True))
        use_cap = enabled and bool(maafw_cfg.get("use_for_capture", True))
        use_reco = enabled and bool(maafw_cfg.get("use_for_recognition", True))
        method = str(maafw_cfg.get("screencap_method", "framepool") or "framepool")
        if self.maafw_capture is not None:
            self.maafw_capture.configure(enabled=use_cap, screencap_method=method)
        if hasattr(self.vision, "maafw") and self.vision.maafw is not None:
            self.vision.maafw.set_enabled(use_reco)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            win = self.window_manager.find_game_window()
            active_metrics = (
                self.tasks[self.active_task_name].metrics.to_dict()
                if self.active_task_name and self.active_task_name in self.tasks
                else None
            )
            maafw_cfg = self.config_manager.data.get("maafw", {})
            cap_info = (
                self.maafw_capture.get_info()
                if self.maafw_capture is not None
                else {
                    "available": HAS_MAAFW,
                    "enabled": bool(maafw_cfg.get("enabled", True) and maafw_cfg.get("use_for_capture", True)),
                    "connected": False,
                    "bound_hwnd": 0,
                    "screencap_method": str(maafw_cfg.get("screencap_method", "framepool")),
                    "active_backend": "mock" if self.is_mock_mode else "mss",
                    "last_error": "",
                }
            )
            reco_info = (
                self.vision.maafw.get_info()
                if hasattr(self.vision, "maafw") and self.vision.maafw is not None
                else {"available": HAS_MAAFW, "enabled": False, "ready": False, "version": MAAFW_VERSION}
            )
            return {
                "status": self.status.value,
                "status_message": self.status_message,
                "active_task": self.active_task_name,
                "selected_task": self._resolve_task_name(self.last_selected_task),
                "f7_tasks": self.get_f7_tasks(),
                "routine_queue": list(self._routine_queue),
                "routine_total": self.routine_total,
                "routine_step_index": self.routine_step_index,
                "resident_hotkey": str(self.config_manager.data.get("safety", {}).get("resident_hotkey", "mouse_x1")),
                "hotkeys": {
                    "toggle": str(self.config_manager.data.get("safety", {}).get("toggle_hotkey", "F9")),
                    "switch": str(self.config_manager.data.get("safety", {}).get("switch_task_hotkey", "F7")),
                    "resident": str(self.config_manager.data.get("safety", {}).get("resident_hotkey", "mouse_x1")),
                    "capture": str(self.config_manager.data.get("safety", {}).get("capture_hotkey", "F10")),
                    "stop": str(self.config_manager.data.get("safety", {}).get("emergency_stop_key", "F12")),
                },
                "auto_eat_count": self.auto_eat_count,
                "auto_eat": self.config_manager.data.get("auto_eat", {"enabled": True, "food_key": "z", "stop_when_out_of_food": False}),
                "adaptive_ai": self.adaptive_ai.get_summary(),
                "dry_run": self.input_ctrl.dry_run,
                "is_mock_mode": self.is_mock_mode,
                "is_windows": IS_WINDOWS,
                "is_admin": is_user_admin(),
                "last_input_error": self.input_ctrl.last_error,
                "blocked_input_count": self.input_ctrl.blocked_count,
                "has_opencv": self.vision.has_opencv,
                "has_ocr": self.vision.has_ocr,
                "has_maafw": bool(HAS_MAAFW or reco_info.get("available")),
                "maafw_version": str(reco_info.get("version") or MAAFW_VERSION),
                "capture_backend": str(cap_info.get("active_backend", "mss")),
                "recognition_backend": (
                    "MaaFramework C++ + Pixel CV"
                    if reco_info.get("available") and reco_info.get("enabled")
                    else "Pure-Pixel CV"
                ),
                "maafw": {
                    "available": bool(HAS_MAAFW or reco_info.get("available")),
                    "version": str(reco_info.get("version") or MAAFW_VERSION),
                    "enabled": bool(maafw_cfg.get("enabled", True)),
                    "capture": cap_info,
                    "recognition": reco_info,
                },
                "capture_hotkey": str(self.config_manager.data.get("safety", {}).get("capture_hotkey", "F10")),
                "feedback": self.config_manager.data.get("feedback", {"hud_enabled": True, "hide_hud_while_running": True, "hud_corner": "top-center", "sound_enabled": True}),
                "hud_preview": self.get_hud_state(),
                "beach_route": self.route_recorder.get_info("beach"),
                "routes": self.route_recorder.get_all_routes_info(),
                "snapshot_seq": self._snapshot_seq,
                "snapshots": self.list_snapshots(),
                "templates": self.vision.list_templates(),
                "window": (
                    {
                        "title": win.title,
                        "is_foreground": win.is_foreground,
                        "rect": win.client_rect.to_dict(),
                    }
                    if win
                    else None
                ),
                "active_metrics": active_metrics,
                "tasks": {
                    k: {"name": t.name, "display_name": t.display_name, "metrics": t.metrics.to_dict()}
                    for k, t in self.tasks.items()
                },
                "recent_actions": self.input_ctrl.history[-20:],
                "logs": [entry.to_dict() for entry in self.logs[-60:]],
            }
