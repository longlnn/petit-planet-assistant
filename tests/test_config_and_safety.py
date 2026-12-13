"""Tests for ConfigManager, InputController, and SafetyGuard."""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from petit_assistant.config import ConfigManager, DEFAULT_CONFIG_PATH
from petit_assistant.core.input_ctrl import MockInputController
from petit_assistant.core.models import BotStatus, Frame
from petit_assistant.core.safety import SafetyGuard
from petit_assistant.core.vision import VisionEngine
from petit_assistant.core.window_win import DEFAULT_EXCLUDE_KEYWORDS, MockWindowManager, matches_game_title


class TestConfigAndSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.user_cfg_path = Path(self.tmpdir.name) / "user_config.json"
        self.cfg = ConfigManager(default_path=DEFAULT_CONFIG_PATH, user_path=self.user_cfg_path)
        self.wm = MockWindowManager(width=1920, height=1080, is_foreground=True)
        self.vision = VisionEngine(templates_dir=Path(self.tmpdir.name) / "templates", enable_ocr=False)
        self.guard = SafetyGuard(self.cfg, self.wm, self.vision)
        self.guard.start_session()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_roi_conversion_and_overrides(self) -> None:
        roi = self.cfg.get_roi("fishing_bobber", 1920, 1080)
        norm = self.cfg.data["rois"]["fishing_bobber"]
        self.assertEqual(roi.width, int(round(norm[2] * 1920)))
        self.assertEqual(roi.height, int(round(norm[3] * 1080)))
        self.cfg.save_user_overrides({"safety": {"max_session_minutes": 30}})
        reloaded = ConfigManager(default_path=DEFAULT_CONFIG_PATH, user_path=self.user_cfg_path)
        self.assertEqual(reloaded.data["safety"]["max_session_minutes"], 30)
        # Unchanged nested key preserved
        self.assertEqual(reloaded.data["safety"]["emergency_stop_key"], "F12")

    def test_1366x768_roi_and_reference_sync(self) -> None:
        roi = self.cfg.get_roi("fishing_bobber", 1366, 768)
        self.assertGreater(roi.width, 0)
        self.assertLessEqual(roi.right, 1366)
        self.assertLessEqual(roi.bottom, 768)
        self.vision.set_reference_size(1366, 768)
        self.assertEqual((self.vision.reference_width, self.vision.reference_height), (1366, 768))

    def test_window_title_matcher_excludes_browser_and_assistant(self) -> None:
        inc = ["petit planet", "petitplanet", "星布谷地"]
        self.assertTrue(matches_game_title("Petit Planet", inc, DEFAULT_EXCLUDE_KEYWORDS))
        self.assertTrue(matches_game_title("PetitPlanet", inc, DEFAULT_EXCLUDE_KEYWORDS))
        self.assertTrue(matches_game_title("星布谷地", inc, DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(matches_game_title("Petit Planet Assistant - Google Chrome", inc, DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(matches_game_title("Petit Planet Assistant", inc, DEFAULT_EXCLUDE_KEYWORDS))
        self.assertFalse(matches_game_title("Petit Planet Wiki - Microsoft Edge", inc, DEFAULT_EXCLUDE_KEYWORDS))

    def test_safety_allows_normal_foreground_frame(self) -> None:
        win = self.wm.find_game_window()
        frame = Frame(width=1920, height=1080)
        res = self.guard.check(win, frame)
        self.assertTrue(res.allowed)
        self.assertEqual(res.status, BotStatus.RUNNING)

    def test_safety_pauses_when_window_not_foreground(self) -> None:
        self.wm.set_foreground(False)
        res = self.guard.check(self.wm.find_game_window(), Frame(1920, 1080))
        self.assertFalse(res.allowed)
        self.assertEqual(res.status, BotStatus.PAUSED_FOCUS)

        # Updating ConfigManager live should immediately apply to SafetyGuard
        self.cfg.save_user_overrides({"window": {"require_foreground": False}})
        res_after = self.guard.check(self.wm.find_game_window(), Frame(1920, 1080))
        self.assertTrue(res_after.allowed)
        self.assertEqual(res_after.status, BotStatus.RUNNING)

    def test_safety_stops_on_f12_emergency_hotkey(self) -> None:
        self.wm.pressed_keys.add("f12")
        res = self.guard.check(self.wm.find_game_window(), Frame(1920, 1080))
        self.assertFalse(res.allowed)
        self.assertEqual(res.status, BotStatus.STOPPED_EMERGENCY)
        self.assertTrue(res.requires_manual_action)

    def test_safety_pauses_on_captcha_template_and_ocr(self) -> None:
        # Template detection
        frame_tmpl = Frame(1920, 1080, mock_signals={"templates": {"captcha_alert.png": 0.92}})
        res1 = self.guard.check(self.wm.find_game_window(), frame_tmpl)
        self.assertFalse(res1.allowed)
        self.assertEqual(res1.status, BotStatus.PAUSED_VERIFICATION)

        # OCR detection
        frame_ocr = Frame(1920, 1080, mock_signals={"ocr_text": "Please complete Security Check to verify human"})
        res2 = self.guard.check(self.wm.find_game_window(), frame_ocr)
        self.assertFalse(res2.allowed)
        self.assertEqual(res2.status, BotStatus.PAUSED_VERIFICATION)

    def test_safety_stops_on_session_time_limit(self) -> None:
        self.guard.session_started_at = time.monotonic() - (61 * 60)
        res = self.guard.check(self.wm.find_game_window(), Frame(1920, 1080))
        self.assertFalse(res.allowed)
        self.assertEqual(res.status, BotStatus.STOPPED_TIME_LIMIT)

    def test_input_dry_run_and_release_all(self) -> None:
        ctrl = MockInputController(dry_run=True)
        ctrl.press("f", hold_ms=10)
        self.assertEqual(len(ctrl.raw_events), 0)
        self.assertEqual(len(ctrl.history), 1)
        self.assertTrue(ctrl.history[0]["dry_run"])

        ctrl.set_dry_run(False)
        ctrl.hold_start("mouse_left")
        self.assertIn("mouse_left", ctrl.held_inputs)
        ctrl.release_all()
        self.assertEqual(len(ctrl.held_inputs), 0)
        self.assertEqual(ctrl.raw_events[-1], ("up", "mouse_left"))

    def test_seed_builtin_templates_preserves_user_crops(self) -> None:
        from petit_assistant.config import seed_builtin_templates

        builtin_dir = Path(self.tmpdir.name) / "builtin"
        target_dir = Path(self.tmpdir.name) / "user_templates"
        builtin_dir.mkdir(parents=True, exist_ok=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        (builtin_dir / "fishing_bite.png").write_bytes(b"BUILTIN_BITE")
        (builtin_dir / "cook_button.png").write_bytes(b"BUILTIN_COOK")
        # User already has their own custom fishing_bite.png -> must NOT be overwritten!
        (target_dir / "fishing_bite.png").write_bytes(b"USER_CUSTOM_BITE")

        copied = seed_builtin_templates(target_dir, builtin_dir=builtin_dir, overwrite=False)
        self.assertEqual(copied, ["cook_button.png"])
        self.assertEqual((target_dir / "fishing_bite.png").read_bytes(), b"USER_CUSTOM_BITE")
        self.assertEqual((target_dir / "cook_button.png").read_bytes(), b"BUILTIN_COOK")

    def test_hotkey_actions_switch_toggle_resident_and_stop(self) -> None:
        from petit_assistant.tasks.runner import TaskOrchestrator

        orch = TaskOrchestrator(self.cfg, use_mock=True)
        try:
            self.assertEqual(orch.last_selected_task, "fishing")
            # F7 cycles fishing -> cooking -> explore_assist -> rhythm_dance -> wood_chop -> uno_auto -> fishing
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "cooking")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "explore_assist")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "rhythm_dance")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "wood_chop")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "uno_auto")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "music_player")
            orch._trigger_hotkey_action("switch", "F7")
            self.assertEqual(orch.last_selected_task, "fishing")

            # F9 starts selected task, then F9 stops it
            orch._trigger_hotkey_action("toggle", "F9")
            self.assertEqual(orch.status, BotStatus.RUNNING)
            self.assertEqual(orch.active_task_name, "fishing")
            orch._trigger_hotkey_action("toggle", "F9")
            self.assertEqual(orch.status, BotStatus.IDLE)

            # Mouse4 activates explore_assist, F12 emergency stops it
            orch._trigger_hotkey_action("resident", "mouse_x1")
            self.assertEqual(orch.status, BotStatus.RUNNING)
            self.assertEqual(orch.active_task_name, "explore_assist")
            orch._trigger_hotkey_action("stop", "F12")
            self.assertEqual(orch.status, BotStatus.STOPPED_EMERGENCY)
        finally:
            orch.stop_task()


if __name__ == "__main__":
    unittest.main()
