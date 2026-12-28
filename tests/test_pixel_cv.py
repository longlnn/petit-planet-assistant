"""Unit tests for the 100% Pure-Pixel (ZERO templates) CV engine & task pipelines."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager
from petit_assistant.core import pixel_cv
from petit_assistant.core.capture import MockScreenCapture
from petit_assistant.core.input_ctrl import MockInputController
from petit_assistant.core.models import Frame
from petit_assistant.core.vision import VisionEngine
from petit_assistant.core.window_win import MockWindowManager
from petit_assistant.tasks.cooking import CookingTask
from petit_assistant.tasks.explore_assist import ExploreAssistTask
from petit_assistant.tasks.fishing import FishingTask
from petit_assistant.tasks.runner import TaskOrchestrator
from petit_assistant.web.server import AssistantWebApp


class TestPurePixelPipelines(unittest.TestCase):
    def _make_env(self) -> tuple[ConfigManager, VisionEngine, MockInputController, list[str]]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        cfg = ConfigManager(user_path=Path(td.name) / "user_config.json")
        # Intentionally point templates_dir to an EMPTY directory to prove ZERO templates are needed!
        empty_templates = Path(td.name) / "empty_templates"
        empty_templates.mkdir(parents=True, exist_ok=True)
        vision = VisionEngine(templates_dir=empty_templates)
        inp = MockInputController(dry_run=False, min_interval_ms=0, jitter_ms=0)
        logs: list[str] = []
        return cfg, vision, inp, logs

    def test_fishing_pure_pixel_bite_and_rod_hud_return_zero_templates(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        self.assertEqual(vision.list_templates(), [])

        task = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 100.0
        # 1. Scanning detects shadow -> casts immediately -> waiting_bite!
        self.assertEqual(
            task.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": {"rect": [620, 320, 40, 20]}}), now=t),
            "waiting_bite",
        )
        # 2. Pure-pixel golden bite triggers hookset immediately (no fishing_bite.png!)
        t += 0.6
        self.assertEqual(
            task.step(Frame(width=1280, height=720, mock_signals={"pixel_bite": True, "rod_action": "active"}), now=t),
            "reeling",
        )
        # 3. Rod active during reeling, then shifts back to idle (2 consecutive frames) -> catch complete!
        t += 0.5
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "active"}), now=t), "reeling")
        t += 0.8
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "idle"}), now=t), "reeling")
        t += 0.2
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "idle"}), now=t), "cooldown")
        self.assertEqual(task.metrics.extra["catches"], 1)

    def test_fishing_release_on_red_pixel_and_instant_resume_until_caught(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides({"tasks": {"fishing": {"red_strategy": "release_hold", "initial_lift_sec": 0.25}}})
        task = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 150.0
        # 1. Cast & hook fish
        self.assertEqual(
            task.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": {"rect": [620, 320, 40, 20]}}), now=t),
            "waiting_bite",
        )
        t += 0.6
        self.assertEqual(
            task.step(Frame(width=1280, height=720, mock_signals={"pixel_bite": True, "rod_action": "active"}), now=t),
            "reeling",
        )
        self.assertIn("mouse_left", inp.held_inputs)

        # 2. Cycle 1 struggle: RED pixel appears -> IMMEDIATELY releases LMB and sends ZERO clicks across multiple red frames!
        t += 0.35
        f_red = Frame(width=1280, height=720, mock_signals={"pixel_red_struggle": True, "rod_action": "active"})
        self.assertEqual(task.step(f_red, now=t), "reeling")
        self.assertNotIn("mouse_left", inp.held_inputs)
        actions_after_release = len(inp.history)
        for _ in range(4):
            t += 0.05
            self.assertEqual(task.step(f_red, now=t), "reeling")
            self.assertNotIn("mouse_left", inp.held_inputs)
        self.assertEqual(len(inp.history), actions_after_release)  # ZERO clicks sent while red is on screen!

        # 3. RED disappears -> IMMEDIATELY resumes holding LMB on very first clean frame!
        t += 0.05
        f_safe = Frame(width=1280, height=720, mock_signals={"pixel_red_struggle": False, "rod_action": "active"})
        self.assertEqual(task.step(f_safe, now=t), "reeling")
        self.assertIn("mouse_left", inp.held_inputs)

        # 4. Cycle 2 struggle: RED reappears -> releases LMB again with ZERO clicks; clears -> resumes immediately -> caught!
        t += 0.25
        self.assertEqual(task.step(f_red, now=t), "reeling")
        self.assertNotIn("mouse_left", inp.held_inputs)
        t += 0.15
        self.assertEqual(task.step(f_safe, now=t), "reeling")
        self.assertIn("mouse_left", inp.held_inputs)
        self.assertEqual(task.metrics.extra["tension_releases"], 2)

        t += 0.20
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "idle"}), now=t), "reeling")
        t += 0.05
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "idle"}), now=t), "cooldown")
        self.assertNotIn("mouse_left", inp.held_inputs)
        self.assertEqual(task.metrics.extra["catches"], 1)

    def test_fishing_auto_equip_rod_switches_via_tab_wheel_before_scanning(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        task = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 180.0

        # 1. Start fishing while NOT holding rod -> holds Tab and enters equipping_rod
        st = task.step(Frame(width=1280, height=720, mock_signals={"rod_equipped": False}), now=t)
        self.assertEqual(st, "equipping_rod")
        self.assertIn("tab", inp.held_inputs)

        # 2. Wheel opens, rod not highlighted yet -> steers mouse up to 12 o'clock
        t += 0.2
        st = task.step(Frame(width=1280, height=720, mock_signals={"rod_equipped": False, "wheel_rod_highlighted": False}), now=t)
        self.assertEqual(st, "equipping_rod")
        self.assertTrue(any(h["action"] == "move_relative" and h.get("dy", 0) < 0 for h in inp.history))

        # 3. Releases Tab to confirm selection
        t += 0.2
        st = task.step(Frame(width=1280, height=720, mock_signals={"rod_equipped": False, "wheel_rod_highlighted": True}), now=t)
        self.assertEqual(st, "equipping_rod")
        self.assertNotIn("tab", inp.held_inputs)

        # 4. Rod now detected as equipped -> transitions to scanning_spot, then scans fish shadow!
        t += 0.3
        st = task.step(Frame(width=1280, height=720, mock_signals={"rod_equipped": "equipped"}), now=t)
        self.assertEqual(st, "scanning_spot")
        self.assertEqual(task.metrics.extra.get("rod_auto_equipped"), 1)

        t += 0.1
        st = task.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": {"rect": [620, 320, 40, 20]}}), now=t)
        self.assertEqual(st, "waiting_bite")

    def test_fishing_never_skips_scanning_on_rod_action_active_and_casts_continuously(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        task = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 220.0

        # Even if bottom-right pixel heuristic reports rod_action="active" on bright beach sand,
        # scanning_spot MUST NOT skip into waiting_bite — it must keep scanning for fish shadows!
        st = task.step(Frame(width=1280, height=720, mock_signals={"rod_action": "active", "fish_shadow": False}), now=t)
        self.assertEqual(st, "scanning_spot")

        # As soon as a fish shadow appears on the ocean, it MUST aim & cast (not sit waiting without casting!)
        t += 0.3
        before_actions = len(inp.history)
        st2 = task.step(
            Frame(width=1280, height=720, mock_signals={"rod_action": "active", "fish_shadow": {"rect": [610, 310, 44, 22]}}),
            now=t,
        )
        self.assertEqual(st2, "waiting_bite")
        self.assertGreater(len(inp.history), before_actions)
        self.assertTrue(any(h["action"] in ("aim_and_cast", "press", "hold_start") for h in inp.history[before_actions:]))

    def test_fishing_three_modes_stationary_manual_cast_and_beach_patrol(self) -> None:
        # ---- MODE 1: Câu tại chỗ (`stationary`) ----
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {"tasks": {"fishing": {"fishing_mode": "stationary", "auto_cast": True, "auto_move_spots": False, "cooldown_sec": 0.4}}}
        )
        task = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        self.assertEqual(task.state, "scanning_spot")
        t = 100.0
        # Empty water for >3s -> stays scanning in place, NEVER steps WASD!
        for _ in range(4):
            st = task.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": False}), now=t)
            self.assertEqual(st, "scanning_spot")
            t += 1.0
        self.assertEqual(task.metrics.extra["spots_moved"], 0)
        self.assertFalse(any(h.get("target") in ("w", "a", "s", "d") for h in inp.history))
        # Fish shadow appears -> casts & waits bite cleanly at the exact standing spot!
        st = task.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": {"rect": [610, 310, 44, 22]}}), now=t)
        self.assertEqual(st, "waiting_bite")

        # ---- MODE 2: Câu chủ động (`manual_cast`) ----
        cfg2, vision2, inp2, logs2 = self._make_env()
        cfg2.save_user_overrides(
            {"tasks": {"fishing": {"fishing_mode": "manual_cast", "auto_cast": False, "auto_move_spots": False}}}
        )
        task2 = FishingTask(cfg2, vision2, inp2, lambda lv, t, m: logs2.append(m))
        task2.reset()
        self.assertEqual(task2.state, "watching_bite")
        t = 200.0
        # Even with fish shadows & not_equipped rod signal -> ZERO auto-cast, ZERO Tab wheel, ZERO WASD!
        st = task2.step(
            Frame(width=1280, height=720, mock_signals={"rod_status": "not_equipped", "fish_shadow": {"rect": [610, 310, 44, 22]}}),
            now=t,
        )
        self.assertEqual(st, "watching_bite")
        self.assertEqual(len(inp2.history), 0)
        # User casts manually -> golden bite hook appears -> bot hooks & reels -> catches -> returns to watching_bite!
        t += 0.5
        self.assertEqual(task2.step(Frame(width=1280, height=720, mock_signals={"pixel_bite": True}), now=t), "reeling")
        t += 1.3
        self.assertEqual(
            task2.step(Frame(width=1280, height=720, mock_signals={"catch_dialogue": True}), now=t),
            "watching_bite",
        )
        self.assertEqual(task2.metrics.extra["catches"], 1)

        # ---- MODE 3: Tự động quét bãi biển (`beach_patrol`) ----
        cfg3, vision3, inp3, logs3 = self._make_env()
        cfg3.save_user_overrides(
            {"tasks": {"fishing": {"fishing_mode": "beach_patrol", "auto_cast": True, "auto_move_spots": True, "cooldown_sec": 0.4}}}
        )
        task3 = FishingTask(cfg3, vision3, inp3, lambda lv, t, m: logs3.append(m))
        task3.reset()
        t = 300.0
        # Panoramic camera sweep across coastline (stages 0 -> 1 -> 2 -> 3) when no fish shadow is seen
        self.assertEqual(
            task3.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": False, "enable_patrol_camera": True}), now=t),
            "scanning_spot",
        )
        for dt in (0.50, 0.50, 0.45):
            t += dt
            self.assertEqual(
                task3.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": False, "enable_patrol_camera": True}), now=t),
                "scanning_spot",
            )
        rel_moves = [ev[1][0] for ev in inp3.raw_events if ev[0] == "move_rel"]
        self.assertGreaterEqual(len(rel_moves), 3)
        self.assertEqual(sum(rel_moves), 0)  # +140, -280, +140 -> returns facing ocean!
        # Full sweep empty -> transitions to moving_spot & walks along beach (`d`)!
        t += 0.25
        self.assertEqual(
            task3.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": False, "enable_patrol_camera": True}), now=t),
            "moving_spot",
        )
        t += 0.1
        self.assertEqual(task3.step(Frame(width=1280, height=720), now=t), "cooldown")
        self.assertEqual(task3.metrics.extra["spots_moved"], 1)
        self.assertEqual(inp3.history[-1]["target"], "d")
        # At new beach spot -> shadow spotted -> STOPS walking & casts immediately!
        t += 0.5
        self.assertEqual(task3.step(Frame(width=1280, height=720), now=t), "scanning_spot")
        t += 0.1
        self.assertEqual(
            task3.step(Frame(width=1280, height=720, mock_signals={"fish_shadow": {"rect": [610, 310, 44, 22]}}), now=t),
            "waiting_bite",
        )

    def test_explore_assist_pure_pixel_pickup_and_dialogue_guards_zero_templates(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        self.assertEqual(vision.list_templates(), [])

        task = ExploreAssistTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 200.0
        # 1. Pure-pixel `[F]` charcoal pill -> defaults to Hold-F vacuum (`hold_pickup_ms=1000`)!
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_pickup": True}), now=t)
        self.assertEqual(st, "picked")
        self.assertEqual(task.metrics.extra["picked_up"], 1)
        self.assertEqual(inp.history[-1]["target"], "f")
        self.assertEqual(inp.history[-1]["hold_ms"], 1000)

        # 2. Dialogue with NPC Choice pills -> MUST PAUSE (do not send Space!)
        t += 0.6
        before_actions = len(inp.history)
        st = task.step(Frame(width=1280, height=720, mock_signals={"dialogue_state": "choice"}), now=t)
        self.assertEqual(st, "resident_active")
        self.assertEqual(len(inp.history), before_actions)

        # 3. Dialogue with 3-dot wait wave -> MUST PAUSE
        t += 0.6
        st = task.step(Frame(width=1280, height=720, mock_signals={"dialogue_state": "waiting_dots"}), now=t)
        self.assertEqual(st, "resident_active")
        self.assertEqual(len(inp.history), before_actions)

        # 4. Normal cream dialogue bubble -> advances with Space!
        t += 0.6
        st = task.step(Frame(width=1280, height=720, mock_signals={"dialogue_state": "advance"}), now=t)
        self.assertEqual(st, "advancing_dialogue")
        self.assertEqual(inp.history[-1]["target"], "space")

    def test_explore_assist_respects_auto_dialogue_off_and_fast_pixel_pickup(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "explore_assist": {
                        "auto_pickup": True,
                        "pickup_all": True,
                        "auto_dialogue": False,
                    }
                }
            }
        )
        task = ExploreAssistTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 250.0

        # 1. With auto_dialogue=False, cream dialogue bubble MUST NOT press Space!
        st = task.step(Frame(width=1280, height=720, mock_signals={"dialogue_state": "advance"}), now=t)
        self.assertEqual(st, "resident_active")
        self.assertEqual(len(inp.history), 0)

        # 2. Pure-pixel `[F]` pickup fires immediately with ZERO OCR delay!
        t += 0.25
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_pickup": True}), now=t)
        self.assertEqual(st, "picked")
        self.assertEqual(inp.history[-1]["target"], "f")
        self.assertEqual(task.metrics.extra["picked_up"], 1)

    def test_cooking_pure_pixel_full_loop_zero_templates(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides({"tasks": {"cooking": {"mode": "petit_loop", "target_count": 1, "open_kitchen_with_f": True}}})
        self.assertEqual(vision.list_templates(), [])

        task = CookingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 300.0
        # Kitchen already open (golden Nấu Ăn pixel button visible) -> skips F straight to clicking_cook!
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_btn": {"rect": [960, 610, 168, 41]}}), now=t)
        self.assertEqual(st, "clicking_cook")
        t += 0.1
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_btn": {"rect": [960, 610, 168, 41]}}), now=t)
        self.assertEqual(st, "waiting_anim")
        # Pure-pixel Esc skip detected -> IMMEDIATELY presses Esc on the EXACT SAME tick (0ms delay!)
        t += 1.0
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_esc": True}), now=t)
        self.assertEqual(st, "pressing_esc")
        self.assertEqual(inp.history[-1]["target"], "escape")
        t += 0.1
        st = task.step(Frame(width=1280, height=720), now=t)
        self.assertEqual(st, "pressing_esc")
        self.assertEqual(inp.history[-1]["target"], "escape")
        # Pure-pixel reward screen -> confirming -> cooldown -> completed
        t += 0.5
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t)
        self.assertEqual(st, "confirming")
        t += 0.1
        st = task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t)
        self.assertEqual(st, "cooldown")
        t += 1.25
        st = task.step(Frame(width=1280, height=720), now=t)
        self.assertEqual(st, "completed")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

    def test_cooking_dish_photo_f_select_cook_skip_esc_continue_and_loop_count(self) -> None:
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "target_dish_template": "dish_banh_mi.png",
                        "target_count": 2,
                        "open_kitchen_with_f": True,
                        "open_kitchen_wait_sec": 0.6,
                        "confirm_wait_sec": 0.5,
                        "stage2_rapid_esc": False,
                    }
                }
            }
        )
        task = CookingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 400.0

        # Step 1: Outside kitchen -> presses F to enter kitchen
        self.assertEqual(task.step(Frame(width=1280, height=720), now=t), "opening_kitchen")
        self.assertEqual(inp.history[-1]["target"], "f")
        t += 0.7
        self.assertEqual(task.step(Frame(width=1280, height=720), now=t), "clicking_cook")

        # Step 2: Kitchen open with BOTH dish photo & golden Nấu Ăn button -> MUST click captured dish FIRST!
        f_kitchen = Frame(
            width=1280,
            height=720,
            mock_signals={
                "templates": {"dish_banh_mi.png": {"confidence": 0.94, "rect": [220, 260, 80, 64]}},
                "pixel_cook_btn": {"rect": [960, 610, 168, 41]},
            },
        )
        t += 0.1
        self.assertEqual(task.step(f_kitchen, now=t), "post_select_cook")
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (260, 292))

        # Step 3: After selecting dish -> clicks golden Nấu Ăn button!
        t += 0.45
        self.assertEqual(task.step(f_kitchen, now=t), "waiting_anim")
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (1044, 630))

        # Step 4 (Loop #1 WITH Esc + Stage 2 Showcase fast-skip -> Stage 3 Reward -> Back to Kitchen!):
        t += 0.8
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_esc": True}), now=t), "pressing_esc")
        t += 0.1
        self.assertEqual(task.step(Frame(width=1280, height=720), now=t), "pressing_esc")
        self.assertEqual(inp.history[-1]["target"], "escape")
        # Stage 2 Dish Showcase screen appears -> rapid safe-floor click advances straight through it!
        t += 0.25
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"showcase_screen": True}), now=t), "pressing_esc")
        self.assertEqual(inp.history[-1]["action"], "click_at")
        self.assertLess(abs(inp.history[-1]["x"] - 590), 5)
        self.assertLess(abs(inp.history[-1]["y"] - 660), 5)
        # Stage 3 Reward screen appears -> confirming -> cooldown!
        t += 0.25
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t), "confirming")
        t += 0.1
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t), "cooldown")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

        # Step 5 (Loop #2 WITHOUT Esc — direct reward banner!): clicks Nấu Ăn -> reward appears directly -> skips Esc & clicks continue -> stops at target_count=2!
        t += 0.6
        self.assertEqual(task.step(f_kitchen, now=t), "clicking_cook")
        t += 0.1
        self.assertEqual(task.step(f_kitchen, now=t), "waiting_anim")
        t += 1.0
        esc_count_before = sum(1 for h in inp.history if h.get("target") == "escape")
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t), "confirming")
        self.assertEqual(sum(1 for h in inp.history if h.get("target") == "escape"), esc_count_before)
        t += 0.1
        self.assertEqual(task.step(Frame(width=1280, height=720, mock_signals={"pixel_cook_reward": True}), now=t), "cooldown")
        t += 0.6
        self.assertEqual(task.step(Frame(width=1280, height=720), now=t), "completed")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 2)

    def test_auto_eat_pure_pixel_stamina_toast_and_empty_slot_zero_templates(self) -> None:
        cfg, vision, inp, _ = self._make_env()
        cfg.save_user_overrides({"auto_eat": {"enabled": True, "food_key": "z", "stop_when_out_of_food": True}})
        orch = TaskOrchestrator(
            cfg,
            window_manager=MockWindowManager(),
            capture=MockScreenCapture(),
            input_ctrl=inp,
            vision=vision,
            use_mock=True,
        )
        # 1. Top-center low-stamina toast + food configured -> eats Z!
        res = orch._check_and_auto_eat(Frame(width=1280, height=720, mock_signals={"low_stamina_toast": True}), "fishing")
        self.assertEqual(res, "ate")
        self.assertEqual(inp.history[-1]["target"], "z")

        # 2. Hunger zero + monochrome empty food slot -> stops safely!
        orch._last_auto_eat_ts = 0.0
        res2 = orch._check_and_auto_eat(
            Frame(width=1280, height=720, mock_signals={"hunger_zero": True, "food_slot_empty": True}),
            "fishing",
        )
        self.assertEqual(res2, "out_of_food_stop")

    def test_pixel_diagnostics_api_endpoint(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        cfg = ConfigManager(user_path=Path(td.name) / "user_config.json")
        db = CompanionDB(Path(td.name) / "companion.db")
        orch = TaskOrchestrator(cfg, companion_db=db, use_mock=True)
        app = AssistantWebApp(cfg, db, orch)
        code, ctype, raw = app.handle_request("GET", "/api/pixel/diagnostics")
        self.assertEqual(code, 200)
        self.assertIn("application/json", ctype)
        payload = json.loads(raw.decode("utf-8"))
        self.assertIn("checks", payload)

    @unittest.skipUnless(pixel_cv.HAS_CV2, "OpenCV/NumPy required for synthetic BGR image pixel tests")
    def test_synthetic_bgr_pure_pixel_detectors(self) -> None:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        # Base teal ocean/world 1280x720 frame
        base = np.full((720, 1280, 3), (140, 125, 85), dtype=np.uint8)
        self.assertFalse(pixel_cv.detect_bite_badge_pixel(base).found)
        self.assertFalse(pixel_cv.detect_interact_pickup_pixel(base).found)
        self.assertFalse(pixel_cv.detect_dialogue_state_pixel(base).active)
        self.assertFalse(pixel_cv.detect_cook_button_pixel(base).found)
        self.assertFalse(pixel_cv.detect_cook_esc_pixel(base).found)
        self.assertFalse(pixel_cv.detect_cook_reward_pixel(base).found)
        self.assertFalse(pixel_cv.detect_hunger_zero_pixel(base).found)
        self.assertFalse(pixel_cv.detect_low_stamina_toast_pixel(base).found)
        self.assertFalse(pixel_cv.detect_food_slot_empty_pixel(base).found)

        # 1. Golden fishing bite badge (synthetic + REAL `templates_builtin/fishing_bite.png` at 720p, 1080p, 1.5x, HDR!)
        f_bite = base.copy()
        cv2.circle(f_bite, (640, 320), 16, (86, 196, 238), -1)
        cv2.line(f_bite, (634, 314), (646, 326), (55, 70, 95), 3)
        hit_bite = pixel_cv.detect_bite_badge_pixel(f_bite)
        self.assertTrue(hit_bite.found)
        # Static scenery suppression rejects identical pre-existing gold patch
        static_mask = pixel_cv.build_static_gold_mask(f_bite)
        self.assertFalse(pixel_cv.detect_bite_badge_pixel(f_bite, static_gold_mask=static_mask).found)

        real_bite_path = Path(__file__).resolve().parents[1] / "templates_builtin" / "fishing_bite.png"
        if real_bite_path.is_file():
            real_bite = cv2.imread(str(real_bite_path))
            if real_bite is not None:
                bh_r, bw_r = real_bite.shape[:2]
                # 1a. Real `fishing_bite.png` at 1280x720
                f_720_rb = base.copy()
                f_720_rb[300 : 300 + bh_r, 620 : 620 + bw_r] = real_bite
                self.assertTrue(pixel_cv.detect_bite_badge_pixel(f_720_rb).found)

                # 1b. Real `fishing_bite.png` at 1920x1080 (both 1x native 32x32 AND 1.5x scaled 48x48 AND HDR dimmed 0.8x!)
                ocean_1080_bg = np.full((1080, 1920, 3), (185, 130, 35), dtype=np.uint8)
                f_1080_1x = ocean_1080_bg.copy()
                f_1080_1x[480 : 480 + bh_r, 940 : 940 + bw_r] = real_bite
                self.assertTrue(pixel_cv.detect_bite_badge_pixel(f_1080_1x).found)

                rb_15 = cv2.resize(real_bite, (int(bw_r * 1.5), int(bh_r * 1.5)), interpolation=cv2.INTER_CUBIC)
                f_1080_15x = ocean_1080_bg.copy()
                f_1080_15x[460 : 460 + rb_15.shape[0], 920 : 920 + rb_15.shape[1]] = rb_15
                self.assertTrue(pixel_cv.detect_bite_badge_pixel(f_1080_15x).found)

                rb_hdr = np.clip(real_bite.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
                f_1080_hdr = ocean_1080_bg.copy()
                f_1080_hdr[480 : 480 + bh_r, 940 : 940 + bw_r] = rb_hdr
                self.assertTrue(pixel_cv.detect_bite_badge_pixel(f_1080_hdr).found)

                # 1c. End-to-end Manual Cast (`fishing_mode="manual_cast"`) detects real 1080p bite & starts reeling!
                cfg_m, vis_m, inp_m, logs_m = self._make_env()
                cfg_m.save_user_overrides({"tasks": {"fishing": {"fishing_mode": "manual_cast", "auto_cast": False}}})
                mtask = FishingTask(cfg_m, vis_m, inp_m, lambda lv, t, m: logs_m.append(m))
                mtask.reset()
                self.assertEqual(mtask.step(Frame(width=1920, height=1080, image=ocean_1080_bg), now=700.0), "watching_bite")
                self.assertEqual(mtask.step(Frame(width=1920, height=1080, image=f_1080_1x), now=700.6), "reeling")
                self.assertEqual(mtask.metrics.extra["bites_detected"], 1)

        # 1b. Vivid danger-red struggle pixels (curved/short red line) + static shore red suppression
        f_red = base.copy()
        cv2.line(f_red, (500, 260), (570, 310), (35, 38, 242), 3)
        self.assertTrue(pixel_cv.detect_red_struggle_pixel(f_red).found)
        static_red = pixel_cv.build_static_red_mask(f_red)
        self.assertFalse(pixel_cv.detect_red_struggle_pixel(f_red, static_red_mask=static_red).found)

        # 2. `[F] Nhặt` charcoal pill + `[F]` keycap badge (both light keycap AND real Petit Planet dark keycap + night bg + 1080p!)
        f_pick = base.copy()
        # Bright `[F]` keycap on left
        cv2.rectangle(f_pick, (834, 412), (862, 440), (235, 240, 244), -1)
        cv2.line(f_pick, (844, 418), (844, 434), (45, 48, 55), 3)
        cv2.line(f_pick, (844, 418), (854, 418), (45, 48, 55), 3)
        # Dark charcoal pill on right with crisp white text strokes
        cv2.rectangle(f_pick, (872, 410), (968, 443), (46, 50, 56), -1)
        cv2.putText(f_pick, "Nhat", (884, 433), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (238, 242, 245), 2)
        hit_pick = pixel_cv.detect_interact_pickup_pixel(f_pick)
        self.assertTrue(hit_pick.found)

        # 2b. Real Petit Planet dark olive keycap + cream 'F' + real `pickup_label.png` on BOTH dark night bg AND 1920x1080!
        real_pickup_path = Path(__file__).resolve().parents[1] / "templates_builtin" / "pickup_label.png"
        if real_pickup_path.exists():
            real_pill = cv2.imdecode(np.fromfile(str(real_pickup_path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if real_pill is not None:
                ph_r, pw_r = real_pill.shape[:2]
                # Dark forest/night background (same darkness as pill — verifies Word-First anchoring!)
                f_night = np.full((720, 1280, 3), (42, 45, 52), dtype=np.uint8)
                self.assertFalse(pixel_cv.detect_interact_pickup_pixel(f_night).found)
                # Real dark olive keycap `(57, 72, 81)` BGR + cream 'F' `(218, 234, 241)` BGR
                cv2.rectangle(f_night, (832, 418), (858, 442), (57, 72, 81), -1)
                cv2.putText(f_night, "F", (839, 436), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (218, 234, 241), 2)
                f_night[414 : 414 + ph_r, 868 : 868 + pw_r] = real_pill
                self.assertTrue(pixel_cv.detect_interact_pickup_pixel(f_night).found)

                # 1920x1080 sunlit beach background with compact 64x33 Vietnamese `Nhặt` pill
                f_1080_pick = np.full((1080, 1920, 3), (175, 205, 222), dtype=np.uint8)
                self.assertFalse(pixel_cv.detect_interact_pickup_pixel(f_1080_pick).found)
                cv2.rectangle(f_1080_pick, (1248, 622), (1286, 658), (57, 72, 81), -1)
                cv2.putText(f_1080_pick, "F", (1258, 650), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (218, 234, 241), 2)
                f_1080_pick[620 : 620 + ph_r, 1300 : 1300 + pw_r] = real_pill
                self.assertTrue(pixel_cv.detect_interact_pickup_pixel(f_1080_pick).found)

        # 3. Cream dialogue bubble (advance vs choice pill vs 3 dots)
        f_dlg = base.copy()
        cv2.rectangle(f_dlg, (350, 530), (930, 685), (214, 235, 238), -1)
        cv2.putText(f_dlg, "Hello Petit Planet", (400, 600), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (60, 72, 88), 2)
        self.assertEqual(pixel_cv.detect_dialogue_state_pixel(f_dlg).action, "advance")
        # Add right-side charcoal choice pill -> pauses as "choice"
        f_choice = f_dlg.copy()
        cv2.rectangle(f_choice, (860, 350), (1020, 396), (43, 47, 54), -1)
        cv2.putText(f_choice, "Option 1", (880, 380), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (240, 240, 240), 2)
        self.assertEqual(pixel_cv.detect_dialogue_state_pixel(f_choice).action, "choice")

        # 4. Golden-amber "Nấu Ăn" button (synthetic + vivid yellow + REAL `cook_button.png` at 720p & 1080p!)
        f_cook = base.copy()
        cv2.rectangle(f_cook, (960, 610), (1128, 651), (82, 183, 227), -1)
        cv2.putText(f_cook, "Nau An", (995, 638), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (55, 45, 35), 2)
        hit_cook = pixel_cv.detect_cook_button_pixel(f_cook)
        self.assertTrue(hit_cook.found)

        # Real `templates_builtin/cook_button.png` pasted at bottom-center & bottom-right on 1920x1080 MUST match!
        real_cook_path = Path(__file__).resolve().parents[1] / "templates_builtin" / "cook_button.png"
        if real_cook_path.is_file():
            real_cook = cv2.imread(str(real_cook_path))
            if real_cook is not None:
                ch_r, cw_r = real_cook.shape[:2]
                f_1080_cook = np.full((1080, 1920, 3), (65, 68, 74), dtype=np.uint8)
                # Also draw a decoy golden bar higher up -> bottom "Nấu Ăn" button MUST win!
                cv2.rectangle(f_1080_cook, (1250, 560), (1440, 602), (65, 195, 240), -1)
                cv2.putText(f_1080_cook, "Tab", (1310, 588), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (45, 40, 35), 2)
                f_1080_cook[920 : 920 + ch_r, 876 : 876 + cw_r] = real_cook
                hit_1080 = pixel_cv.detect_cook_button_pixel(f_1080_cook)
                self.assertTrue(hit_1080.found)
                self.assertGreater(hit_1080.center[1], 880)

        # Draw a unique dish icon in recipe list (left panel), save as `dish_banh_mi.png`, verify CookingTask
        # respects `step_delay_sec=1.0`, clicks dish first, waits 1.0s, then clicks golden Nấu Ăn!
        f_cook_dish = f_cook.copy()
        cv2.rectangle(f_cook_dish, (180, 220), (260, 284), (210, 232, 245), -1)
        cv2.circle(f_cook_dish, (220, 252), 20, (45, 130, 215), -1)
        cv2.line(f_cook_dish, (206, 246), (234, 258), (245, 245, 245), 3)
        cfg_c, vis_c, inp_c, logs_c = self._make_env()
        tdir_c = Path(vis_c.templates_dir)
        tdir_c.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(tdir_c / "dish_banh_mi.png"), f_cook_dish[220:284, 180:260])
        vis_c.clear_cache()
        cfg_c.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "target_dish_template": "dish_banh_mi.png",
                        "open_kitchen_with_f": True,
                        "step_delay_sec": 1.0,
                    }
                }
            }
        )
        ctask = CookingTask(cfg_c, vis_c, inp_c, lambda lv, t, m: logs_c.append(m))
        ctask.reset()
        # Kitchen already open with captured dish visible -> skips F, clicks dish at ~(220, 252)
        self.assertEqual(ctask.step(Frame(width=1280, height=720, image=f_cook_dish), now=800.0), "clicking_cook")
        self.assertEqual(ctask.step(Frame(width=1280, height=720, image=f_cook_dish), now=800.1), "post_select_cook")
        self.assertLess(abs(inp_c.history[-1]["x"] - 220), 8)
        self.assertLess(abs(inp_c.history[-1]["y"] - 252), 8)
        # At +0.5s (< step_delay_sec=1.0s): still waiting patiently for game UI delay!
        self.assertEqual(ctask.step(Frame(width=1280, height=720, image=f_cook_dish), now=800.6), "post_select_cook")
        # At +1.1s (>= step_delay_sec=1.0s): clicks golden Nấu Ăn button!
        self.assertEqual(ctask.step(Frame(width=1280, height=720, image=f_cook_dish), now=801.2), "waiting_anim")
        self.assertGreater(inp_c.history[-1]["x"], 950)

        # 4b. User-captured `cook_button.png` at an arbitrary kitchen position (e.g. left-bottom x=150..310)
        # MUST be found & clicked when colored/active, AND rejected when grayed-out (out of ingredients)!
        f_custom_btn = base.copy()
        cv2.rectangle(f_custom_btn, (150, 560), (310, 602), (65, 190, 240), -1)
        cv2.putText(f_custom_btn, "Nau An", (180, 588), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (45, 40, 35), 2)
        cfg_cb, vis_cb, inp_cb, logs_cb = self._make_env()
        tdir_cb = Path(vis_cb.templates_dir)
        tdir_cb.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(tdir_cb / "cook_button.png"), f_custom_btn[560:602, 150:310])
        vis_cb.clear_cache()
        cbtask = CookingTask(cfg_cb, vis_cb, inp_cb, lambda lv, t, m: logs_cb.append(m))
        cbtask.reset()
        hit_custom = cbtask._find_cook_button_any(Frame(width=1280, height=720, image=f_custom_btn), ts=900.0, thresh=0.68)
        self.assertIsNotNone(hit_custom)
        assert hit_custom is not None and hit_custom.center is not None
        self.assertEqual(hit_custom.template_name, "cook_button.png")
        self.assertLess(abs(hit_custom.center[0] - 230), 8)
        self.assertLess(abs(hit_custom.center[1] - 581), 8)

        # Same button turned gray (out of ingredients) MUST be rejected by `_is_cook_button_active`!
        f_gray_btn = base.copy()
        cv2.rectangle(f_gray_btn, (150, 560), (310, 602), (138, 138, 138), -1)
        cv2.putText(f_gray_btn, "Nau An", (180, 588), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (65, 65, 65), 2)
        self.assertIsNone(cbtask._find_cook_button_any(Frame(width=1280, height=720, image=f_gray_btn), ts=901.0, thresh=0.68))

        # 4b2. Real-BGR Turbo 3-Stage Cooking Skip: menu disappears into cutscene -> auto-Esc at >=0.85s ->
        # Stage 2 showcase rapid safe-floor clicks -> kitchen button returns -> instant next dish (0 wasted wait)!
        cfg_sk, vis_sk, inp_sk, logs_sk = self._make_env()
        cfg_sk.save_user_overrides({"tasks": {"cooking": {"mode": "petit_loop", "open_kitchen_with_f": False, "target_count": 2}}})
        sktask = CookingTask(cfg_sk, vis_sk, inp_sk, lambda lv, t, m: logs_sk.append(m))
        sktask.reset()
        f_kit_bgr = base.copy()
        cv2.rectangle(f_kit_bgr, (960, 610), (1128, 651), (50, 200, 240), -1)  # Golden Nấu Ăn button
        cv2.putText(f_kit_bgr, "Nau An", (992, 637), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (55, 50, 42), 2)
        f_cut_bgr = np.full((720, 1280, 3), (38, 52, 78), dtype=np.uint8)      # Cutscene (no kitchen button, high motion!)
        cv2.circle(f_cut_bgr, (640, 360), 120, (120, 180, 230), -1)
        self.assertEqual(sktask.step(Frame(width=1280, height=720, image=f_kit_bgr), now=950.0), "waiting_anim")
        # 0.90s into cutscene (even WITHOUT top-right Esc badge) -> auto-detects cutscene & jumps to pressing_esc!
        self.assertEqual(sktask.step(Frame(width=1280, height=720, image=f_cut_bgr), now=950.90), "pressing_esc")
        self.assertEqual(sktask.step(Frame(width=1280, height=720, image=f_cut_bgr), now=950.95), "pressing_esc")
        self.assertEqual(inp_sk.history[-1]["target"], "escape")
        # 0.25s later still on Stage 2 Showcase (Đại Tiệc Kỳ Tích!) -> fires Stage 2 Esc pulse (locked off once Stage 3 appears!)
        esc_before_show = sum(1 for h in inp_sk.history if h.get("target") == "escape")
        self.assertEqual(sktask.step(Frame(width=1280, height=720, image=f_cut_bgr), now=951.20), "pressing_esc")
        self.assertEqual(inp_sk.history[-1]["action"], "press")
        self.assertEqual(inp_sk.history[-1]["target"], "escape")
        self.assertEqual(sum(1 for h in inp_sk.history if h.get("target") == "escape"), esc_before_show + 1)
        # Kitchen returns -> IMMEDIATELY counts dish #1 and returns straight to clicking_cook!
        self.assertEqual(sktask.step(Frame(width=1280, height=720, image=f_kit_bgr), now=951.40), "clicking_cook")
        self.assertEqual(sktask.metrics.extra["dishes_cooked"], 1)

        # 4c. MaaPetit Safe Cooking: purple/gold rare ingredient card in right-side ingredient panel!
        self.assertFalse(pixel_cv.detect_rare_ingredient_slot_pixel(base).found)
        f_rare = base.copy()
        # Epic purple card (BGR 215, 70, 175 => HSV H~142, S~172, V~215)
        cv2.rectangle(f_rare, (820, 380), (888, 448), (215, 70, 175), -1)
        hit_rare = pixel_cv.detect_rare_ingredient_slot_pixel(f_rare)
        self.assertTrue(hit_rare.found)
        self.assertIn("tím", hit_rare.detail)

        # 4d. Galactic Bazaar Rhythm Dance: real-BGR 60 FPS adaptive A / W / D lane pulse detection!
        from petit_assistant.tasks.rhythm_dance import RhythmDanceTask

        cfg_r, vis_r, inp_r, logs_r = self._make_env()
        rtask = RhythmDanceTask(cfg_r, vis_r, inp_r, lambda lv, t, m: logs_r.append(m))
        rtask.reset()
        stage_bg = np.full((720, 1280, 3), (48, 36, 62), dtype=np.uint8)
        # Warm up 3 idle frames -> 0 false triggers on steady stage background
        for idx in range(3):
            self.assertEqual(rtask.step(Frame(width=1280, height=720, image=stage_bg), now=100.0 + idx * 0.02), "listening")
        self.assertEqual(len(inp_r.history), 0)
        # Flash bright cyan note inside left (A: 0.365*1280=467, 0.805*720=580), then W, then D!
        for step_i, (cx_p, cy_p, color_bgr, exp_k) in enumerate(
            [
                (467, 580, (250, 235, 80), "a"),
                (640, 558, (80, 220, 255), "w"),
                (813, 580, (180, 95, 255), "d"),
            ]
        ):
            f_note = stage_bg.copy()
            cv2.circle(f_note, (cx_p, cy_p), 34, color_bgr, -1)
            t_hit = 101.0 + step_i * 0.30
            self.assertEqual(rtask.step(Frame(width=1280, height=720, image=f_note), now=t_hit), "hitting")
            self.assertEqual(inp_r.history[-1]["target"], exp_k)
            # Return to idle between beats
            rtask.step(Frame(width=1280, height=720, image=stage_bg), now=t_hit + 0.10)
        self.assertEqual(rtask.metrics.extra["notes_hit"], 3)

        # 5. Top-right `[Esc] Bỏ qua ⏭` skip prompt (pure-pixel + real `cook_esc_prompt.png` + `cook_skip_icon.png` instant Esc!)
        f_esc = base.copy()
        cv2.rectangle(f_esc, (1102, 24), (1134, 42), (55, 58, 65), -1)
        cv2.putText(f_esc, "Esc", (1104, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (238, 240, 242), 1)
        cv2.putText(f_esc, "Skip >>", (1142, 39), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (238, 242, 245), 2)
        self.assertTrue(pixel_cv.detect_cook_esc_pixel(f_esc).found)

        # 5b. Real bundled `cook_esc_prompt.png` AND RGBA `cook_skip_icon.png` pasted into top-right of 1280x720 cutscene
        # MUST trigger `CookingTask.step()` to press `escape` IMMEDIATELY on that exact same tick!
        builtin_dir = Path(__file__).resolve().parents[1] / "templates_builtin"
        real_esc_path = builtin_dir / "cook_esc_prompt.png"
        real_skip_path = builtin_dir / "cook_skip_icon.png"
        if real_esc_path.is_file() and real_skip_path.is_file():
            import shutil

            cfg_e, vis_e, inp_e, logs_e = self._make_env()
            tdir_e = Path(vis_e.templates_dir)
            tdir_e.mkdir(parents=True, exist_ok=True)
            shutil.copy2(real_esc_path, tdir_e / "cook_esc_prompt.png")
            shutil.copy2(real_skip_path, tdir_e / "cook_skip_icon.png")
            vis_e.clear_cache()
            cfg_e.save_user_overrides({"tasks": {"cooking": {"mode": "petit_loop", "open_kitchen_with_f": False}}})

            # Case A: Real `cook_esc_prompt.png` in top-right (1092, 24) -> instant Esc on the very first detection tick!
            etask = CookingTask(cfg_e, vis_e, inp_e, lambda lv, t, m: logs_e.append(m))
            etask.reset()
            self.assertEqual(etask.step(Frame(width=1280, height=720, image=f_kit_bgr), now=1200.0), "waiting_anim")
            esc_img = cv2.imread(str(real_esc_path), cv2.IMREAD_COLOR)
            assert esc_img is not None
            eh_r, ew_r = esc_img.shape[:2]
            f_cut_esc = np.full((720, 1280, 3), (48, 64, 92), dtype=np.uint8)
            f_cut_esc[24 : 24 + eh_r, 1092 : 1092 + ew_r] = esc_img
            before_esc_cnt = len(inp_e.history)
            self.assertEqual(etask.step(Frame(width=1280, height=720, image=f_cut_esc), now=1200.12), "pressing_esc")
            self.assertEqual(len(inp_e.history), before_esc_cnt + 1)
            self.assertEqual(inp_e.history[-1]["target"], "escape")

            # Case B: ONLY alpha-composited `cook_skip_icon.png` (⏭) in top-right (1205, 22) -> instant Esc on exact tick!
            etask2 = CookingTask(cfg_e, vis_e, inp_e, lambda lv, t, m: logs_e.append(m))
            etask2.reset()
            self.assertEqual(etask2.step(Frame(width=1280, height=720, image=f_kit_bgr), now=1210.0), "waiting_anim")
            skip_bgra = cv2.imread(str(real_skip_path), cv2.IMREAD_UNCHANGED)
            assert skip_bgra is not None and skip_bgra.shape[2] == 4
            sh_r, sw_r = skip_bgra.shape[:2]
            f_cut_ico = np.full((720, 1280, 3), (52, 74, 108), dtype=np.uint8)
            a_f = (skip_bgra[:, :, 3:4].astype(np.float32)) / 255.0
            roi_dst = f_cut_ico[22 : 22 + sh_r, 1205 : 1205 + sw_r].astype(np.float32)
            f_cut_ico[22 : 22 + sh_r, 1205 : 1205 + sw_r] = (
                skip_bgra[:, :, :3].astype(np.float32) * a_f + roi_dst * (1.0 - a_f)
            ).astype(np.uint8)
            before_ico_cnt = len(inp_e.history)
            self.assertEqual(etask2.step(Frame(width=1280, height=720, image=f_cut_ico), now=1210.12), "pressing_esc")
            self.assertEqual(len(inp_e.history), before_ico_cnt + 1)
            self.assertEqual(inp_e.history[-1]["target"], "escape")

        # 6. Cooking reward overlay (golden title + dimmed bottom continue strip)
        f_rw = np.full((720, 1280, 3), (62, 66, 70), dtype=np.uint8)
        cv2.putText(f_rw, "NHAN VAT PHAM", (505, 165), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (80, 198, 242), 4)
        cv2.putText(f_rw, "An bat ky de tiep tuc", (490, 658), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (235, 238, 240), 2)
        self.assertTrue(pixel_cv.detect_cook_reward_pixel(f_rw).found)

        # 7. Orange hollow "0" hunger digit + top-center low-stamina toast + monochrome empty food slot
        f_eat = base.copy()
        cv2.ellipse(f_eat, (1024, 576), (5, 8), 0, 0, 360, (25, 110, 235), 2)
        self.assertTrue(pixel_cv.detect_hunger_zero_pixel(f_eat).found)
        cv2.rectangle(f_eat, (425, 164), (855, 201), (62, 64, 66), -1)
        cv2.putText(f_eat, "Khong du the luc", (500, 190), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (236, 238, 240), 2)
        self.assertTrue(pixel_cv.detect_low_stamina_toast_pixel(f_eat).found)
        cv2.rectangle(f_eat, (1062, 550), (1116, 602), (65, 68, 72), -1)
        cv2.line(f_eat, (1074, 562), (1104, 592), (235, 235, 235), 3)
        cv2.line(f_eat, (1104, 562), (1074, 592), (235, 235, 235), 3)
        self.assertTrue(pixel_cv.detect_food_slot_empty_pixel(f_eat).found)

        # 8. Real-BGR FishingTask + fishing_cv (rod-equipped check + ocean shadows + cast reticle + red line + JSON!)
        from petit_assistant.core import fishing_cv

        # Draw thin diagonal white fishing rod silhouette in bottom-right idle slot + test bright beach sand rejection
        f_rod = base.copy()
        cv2.line(f_rod, (1134, 692), (1176, 648), (242, 242, 242), 3)
        cv2.line(f_rod, (1176, 648), (1174, 682), (242, 242, 242), 2)
        self.assertEqual(pixel_cv.detect_fishing_rod_status_pixel(f_rod), "equipped")
        self.assertEqual(pixel_cv.detect_rod_action_pixel(f_rod), "idle")
        self.assertEqual(pixel_cv.detect_fishing_rod_status_pixel(base), "not_equipped")
        # Bright sunlit beach sand spilling across ROD_ACTIVE_ROI_720 must NEVER cause false "active"!
        f_sand = f_rod.copy()
        cv2.rectangle(f_sand, (1190, 632), (1260, 712), (218, 226, 232), -1)
        self.assertEqual(pixel_cv.detect_rod_action_pixel(f_sand), "idle")
        f_wheel = base.copy()
        cv2.circle(f_wheel, (642, 206), 34, (72, 210, 245), -1)
        self.assertTrue(pixel_cv.detect_wheel_slot_highlighted_pixel(f_wheel).found)

        # 1920x1080 ocean frame with dark navy fish shadow & solid white aiming ring
        ocean_1080 = np.full((1080, 1920, 3), (185, 130, 35), dtype=np.uint8)
        cv2.ellipse(ocean_1080, (960, 480), (42, 18), 0, 0, 360, (95, 55, 18), -1)
        cands = fishing_cv.detect_fish_shadows_advanced(ocean_1080, target_quality="gold_priority")
        self.assertGreaterEqual(len(cands), 1)
        for c in cands:
            self.assertIs(type(c.cx), float)
            self.assertIs(type(c.cy), float)
            self.assertTrue(all(type(v) is int for v in c.box))

        # Shallow bright turquoise/teal coastal water with small moderate-contrast fish shadow MUST be detected!
        shallow_720 = np.full((720, 1280, 3), (175, 185, 95), dtype=np.uint8)
        cv2.ellipse(shallow_720, (640, 340), (24, 11), 0, 0, 360, (132, 138, 68), -1)
        cands_shallow = fishing_cv.detect_fish_shadows_advanced(shallow_720, target_quality="all")
        self.assertGreaterEqual(len(cands_shallow), 1)
        # Reticle white ring + red invalid ring + full FishingTask.step() on real BGR frames
        ret_frame = ocean_1080.copy()
        cv2.ellipse(ret_frame, (960, 480), (88, 54), 0, 0, 360, (245, 245, 245), 4)
        cv2.circle(ret_frame, (960, 480), 8, (245, 245, 245), -1)
        ret = fishing_cv.detect_cast_reticle(ret_frame)
        if ret is not None:
            self.assertIs(type(ret.cx), int)
            self.assertIs(type(ret.cy), int)

        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides({"tasks": {"fishing": {"auto_equip_rod": False}}})
        ftask = FishingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        ftask.reset()
        t = 500.0
        ftask.step(Frame(width=1920, height=1080, image=ocean_1080), now=t)
        ftask.step(Frame(width=1920, height=1080, image=ret_frame), now=t + 0.1)
        # Ensure taut red line + 3-tier ocean red-line CV + ReelBackgroundModel + JSON serialization all pass cleanly!
        f_taut = ocean_1080.copy()
        cv2.line(f_taut, (520, 320), (1120, 490), (42, 42, 250), 3)
        seg = vision.detect_taut_red_line(Frame(width=1920, height=1080, image=f_taut))
        self.assertIsNotNone(seg)
        assert seg is not None
        self.assertTrue(all(type(v) is int for v in seg))

        # Ocean Tier 3: thin crimson/magenta line alpha-blended over cyan-blue ocean water (H~153, R-G>=50) MUST be caught!
        f_ocean_cyan_red = np.full((720, 1280, 3), (190, 150, 45), dtype=np.uint8)
        cv2.line(f_ocean_cyan_red, (420, 250), (660, 350), (185, 82, 235), 3)
        self.assertIsNotNone(vision.detect_taut_red_line(Frame(width=1280, height=720, image=f_ocean_cyan_red)))

        # Ocean Tier 2: bright low-saturation AA red line over sunlit foam MUST be caught!
        f_ocean_aa_red = np.full((720, 1280, 3), (165, 165, 145), dtype=np.uint8)
        cv2.line(f_ocean_aa_red, (420, 250), (660, 350), (138, 125, 228), 3)
        self.assertIsNotNone(vision.detect_taut_red_line(Frame(width=1280, height=720, image=f_ocean_aa_red)))

        # Large solid 2D sunset pink sand blob MUST be rejected by continuous redness Top-Hat + ridge filter!
        f_sunset_blob = np.full((720, 1280, 3), (120, 130, 140), dtype=np.uint8)
        cv2.rectangle(f_sunset_blob, (200, 180), (900, 520), (80, 75, 225), -1)
        self.assertIsNone(vision.detect_taut_red_line(Frame(width=1280, height=720, image=f_sunset_blob)))

        # Static red pier railing learned via ReelBackgroundModel MUST be suppressed while a NEW ocean red line is caught!
        from petit_assistant.core.vision import ReelBackgroundModel

        bg_m = ReelBackgroundModel()
        lroi = cfg.get_roi("fishing_line_area", 1280, 720)
        f_pier = np.full((720, 1280, 3), (180, 140, 45), dtype=np.uint8)
        cv2.line(f_pier, (220, 200), (420, 200), (25, 28, 240), 3)
        bg_m.observe_safe(10.0, Frame(width=1280, height=720, image=f_pier), lroi)
        bg_m.observe_safe(10.4, Frame(width=1280, height=720, image=f_pier), lroi)
        self.assertIsNone(vision.detect_taut_red_line(Frame(width=1280, height=720, image=f_pier), roi=lroi, bg_model=bg_m))
        f_pier_plus_line = f_pier.copy()
        cv2.line(f_pier_plus_line, (540, 260), (760, 380), (25, 28, 242), 3)
        self.assertIsNotNone(
            vision.detect_taut_red_line(Frame(width=1280, height=720, image=f_pier_plus_line), roi=lroi, bg_model=bg_m)
        )
        diag = pixel_cv.run_pixel_diagnostics(f_bite)
        code, _, raw = AssistantWebApp._json_resp({"diag": diag, "np_int32": np.int32(42)})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["np_int32"], 42)

        # 9. Real-BGR Galactic Bazaar UNO / Amira Table Scanner + UnoAutoTask click verification
        from petit_assistant.core.uno_ai import DEFAULT_UNO_POINTS, UnoTableScanner
        from petit_assistant.tasks.uno_auto import UnoAutoTask

        uno_tbl = np.full((720, 1280, 3), (45, 42, 48), dtype=np.uint8)
        # Discard pile top card: bright Red at (0.535, 0.455) => (685, 328)
        cv2.rectangle(uno_tbl, (635, 268), (735, 388), (40, 45, 225), -1)
        # Bottom hand: dimmed Blue, bright/lifted Red (playable!), dimmed Green
        cv2.rectangle(uno_tbl, (360, 560), (436, 670), (110, 62, 28), -1)
        cv2.rectangle(uno_tbl, (560, 545), (636, 665), (40, 48, 235), -1)
        cv2.rectangle(uno_tbl, (760, 560), (836, 670), (35, 108, 35), -1)

        scanner = UnoTableScanner()
        tstate = scanner.scan(Frame(width=1280, height=720, image=uno_tbl), use_ocr=False)
        self.assertIsNotNone(tstate.top_card)
        self.assertEqual(tstate.top_card.color, "red")
        self.assertEqual([c.color for c in tstate.hand], ["blue", "red", "green"])
        self.assertTrue(tstate.hand[1].playable_hint)
        self.assertFalse(tstate.hand[0].playable_hint)
        self.assertTrue(tstate.is_my_turn)

        cfg_u, vis_u, inp_u, logs_u = self._make_env()
        utask = UnoAutoTask(cfg_u, vis_u, inp_u, lambda lv, t, m: logs_u.append(m))
        utask.reset()
        self.assertEqual(utask.step(Frame(width=1280, height=720, image=uno_tbl), now=600.0), "played_card")
        last_drag = inp_u.history[-1]
        self.assertEqual(last_drag["action"], "drag_from_to")
        self.assertLess(abs(last_drag["x"] - 598), 12)
        self.assertLess(abs(last_drag["y"] - 605), 12)
        self.assertLess(abs(last_drag["end_x"] - 685), 12)
        self.assertLess(abs(last_drag["end_y"] - 328), 12)
        self.assertNotIn("mouse_left", inp_u.held_inputs)

        # Wild 4-color picker overlay detection on real BGR
        uno_pick = uno_tbl.copy()
        swatch_bgr = {
            "color_red": (38, 42, 225),
            "color_yellow": (35, 215, 235),
            "color_green": (48, 198, 52),
            "color_blue": (225, 118, 38),
        }
        for pk, bgr in swatch_bgr.items():
            px, py = int(round(1280 * DEFAULT_UNO_POINTS[pk][0])), int(round(720 * DEFAULT_UNO_POINTS[pk][1]))
            cv2.rectangle(uno_pick, (px - 34, py - 34), (px + 34, py + 34), bgr, -1)
        pstate = scanner.scan(Frame(width=1280, height=720, image=uno_pick), use_ocr=False)
        self.assertTrue(pstate.color_picker_open)

    def test_cooking_custom_cook_button_template_mock(self) -> None:
        """Captured `cook_button.png` template is matched first and clicked at its exact center."""
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "open_kitchen_with_f": False,
                        "target_dish_template": "dish_sup.png",
                        "target_count": 1,
                    }
                }
            }
        )
        task = CookingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        t = 100.0
        f_kitchen = Frame(
            width=1280,
            height=720,
            mock_signals={
                "templates": {
                    "dish_sup.png": {"found": True, "confidence": 0.96, "rect": [200, 240, 40, 40]},
                    "cook_button.png": {"found": True, "confidence": 0.94, "rect": [250, 590, 120, 40]},
                }
            },
        )
        # Step 1: finds & clicks dish_sup.png
        self.assertEqual(task.step(f_kitchen, now=t), "post_select_cook")
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (220, 260))
        # Step 2: after step delay, finds & clicks captured cook_button.png at (310, 610)
        t += 0.45
        self.assertEqual(task.step(f_kitchen, now=t), "waiting_anim")
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (310, 610))
        self.assertTrue(any("ảnh mẫu nút Nấu Ăn" in m for m in logs))

    def test_maapetit_rare_guard_resident_hook_and_workbenches(self) -> None:
        """MaaPetit Safe Cooking rare guard, Resident Assist auto-hook, and N-P-K/Recipe workbenches."""
        from petit_assistant.companion.workbenches import search_recipes_by_ingredients, solve_compost_npk

        # 1. Cooking rare ingredient guard halts safely before clicking "Nấu Ăn"
        cfg, vision, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "open_kitchen_with_f": False,
                        "protect_rare_ingredients": True,
                    }
                }
            }
        )
        ctask = CookingTask(cfg, vision, inp, lambda lv, t, m: logs.append(m))
        ctask.reset()
        f_rare = Frame(
            width=1280,
            height=720,
            mock_signals={
                "pixel_rare_ingredient": "nguyên liệu hiếm tím (Đặc biệt)",
                "pixel_cook_btn": True,
            },
        )
        self.assertEqual(ctask.step(f_rare, now=10.0), "completed")
        self.assertEqual(len(inp.history), 0)
        self.assertTrue(any("Bảo vệ NL hiếm" in m for m in logs))

        # 2. Explore Assist Resident Auto-Hook Bite triggers reel automatically on bite badge
        cfg_e, vis_e, inp_e, logs_e = self._make_env()
        cfg_e.save_user_overrides({"tasks": {"explore_assist": {"auto_hook_bite": True}}})
        etask = ExploreAssistTask(cfg_e, vis_e, inp_e, lambda lv, t, m: logs_e.append(m))
        etask.reset()
        f_bite = Frame(width=1280, height=720, mock_signals={"pixel_bite": True})
        self.assertEqual(etask.step(f_bite, now=20.0), "hooked_bite")
        self.assertEqual(etask.metrics.extra["bites_hooked"], 1)

        # 3. MaaPetit N-P-K Zero-Overflow Compost Solver & Reverse Recipe Finder (parent category inference!)
        comp = solve_compost_npk(target_n=6, target_p=6, target_k=6, max_items=6)
        self.assertGreaterEqual(len(comp["solutions"]), 1)
        self.assertTrue(comp["solutions"][0]["zero_overflow"])
        self.assertEqual(comp["solutions"][0]["result_npk"], [6, 6, 6])

        rec = search_recipes_by_ingredients(["river_fish", "salt", "herb", "wheat", "butter"])
        ready_ids = {r["id"] for r in rec["craftable_now"]}
        self.assertIn("baked_bread", ready_ids)
        self.assertIn("grilled_fish", ready_ids)  # Inferred cat:fish from river_fish!

    def test_rhythm_dance_lane_pulse_demo_replay_and_template_modes(self) -> None:
        """Galactic Bazaar Rhythm Dance: lane_pulse, demo_replay (A/W/D on-beat), template_match & arrow VK keys."""
        from petit_assistant.core.window_win import key_name_to_vk
        from petit_assistant.tasks.rhythm_dance import RhythmDanceTask

        # Arrow keys registered in VK_MAP cleanly
        self.assertEqual(key_name_to_vk("left"), 0x25)
        self.assertEqual(key_name_to_vk("up"), 0x26)
        self.assertEqual(key_name_to_vk("right"), 0x27)
        self.assertEqual(key_name_to_vk("down"), 0x28)

        # 1. Lane Pulse mode with timing offset (+40ms)
        cfg, vis, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {"tasks": {"rhythm_dance": {"mode": "lane_pulse", "key_preset": "awd", "timing_offset_ms": 40}}}
        )
        rtask = RhythmDanceTask(cfg, vis, inp, lambda lv, t, m: logs.append(m))
        rtask.reset()
        rtask.step(Frame(width=1280, height=720, mock_signals={"rhythm_lanes": ["left"]}), now=10.00)
        self.assertEqual(len(inp.history), 0)  # Waiting 40ms offset
        rtask.step(Frame(width=1280, height=720, mock_signals={"rhythm_lanes": []}), now=10.05)
        self.assertEqual(inp.history[-1]["target"], "a")

        # 2. Call-and-Response Demo Replay mode (MaaPetit AssistRhythm style: A -> W -> D)
        cfg2, vis2, inp2, logs2 = self._make_env()
        cfg2.save_user_overrides(
            {"tasks": {"rhythm_dance": {"mode": "demo_replay", "key_preset": "awd", "demo_gap_sec": 0.6}}}
        )
        dtask = RhythmDanceTask(cfg2, vis2, inp2, lambda lv, t, m: logs2.append(m))
        dtask.reset()
        self.assertEqual(dtask.step(Frame(width=1280, height=720, mock_signals={"rhythm_demo_cue": "left"}), now=20.0), "recording_demo")
        self.assertEqual(dtask.step(Frame(width=1280, height=720, mock_signals={"rhythm_demo_cue": "up"}), now=20.4), "recording_demo")
        self.assertEqual(dtask.step(Frame(width=1280, height=720, mock_signals={"rhythm_demo_cue": "right"}), now=20.8), "recording_demo")
        self.assertEqual(len(inp2.history), 0)  # Silent during host demo!
        # After >= 0.6s pause -> replays beat #1 ('a') immediately at t=21.5, then 'w' at +0.4s, 'd' at +0.8s!
        self.assertEqual(dtask.step(Frame(width=1280, height=720), now=21.5), "replaying")
        self.assertEqual(inp2.history[-1]["target"], "a")
        dtask.step(Frame(width=1280, height=720), now=21.95)
        self.assertEqual(inp2.history[-1]["target"], "w")
        self.assertEqual(dtask.step(Frame(width=1280, height=720), now=22.35), "watching_demo")
        self.assertEqual([h["target"] for h in inp2.history], ["a", "w", "d"])
        self.assertEqual(dtask.metrics.extra["rounds_replayed"], 1)

    def test_wood_chopping_hold_f_vacuum_orchard_grid_and_explore_hold_pickup(self) -> None:
        """WoodChoppingTask: 3 axe swings -> non-blocking Hold [F] vacuum (plus extra pass if drop remains) + grid + Explore Hold-F."""
        from petit_assistant.tasks.wood_chopping import WoodChoppingTask

        # 1. Fixed Sequence Spot Assist: 3 swings -> settle -> hold_start('f') for 1.1s -> extra vacuum when [F] still visible -> next tree!
        cfg, vis, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "wood_chop": {
                        "mode": "spot_assist",
                        "pickup_mode": "fixed_sequence",
                        "swings_per_tree": 3,
                        "swing_interval_sec": 0.5,
                        "drop_settle_sec": 0.2,
                        "hold_pickup_ms": 1100,
                        "auto_extra_vacuum": True,
                        "target_trees": 1,
                    }
                }
            }
        )
        wtask = WoodChoppingTask(cfg, vis, inp, lambda lv, t, m: logs.append(m))
        wtask.reset()
        t = 50.0
        f_plain = Frame(width=1280, height=720)
        self.assertEqual(wtask.step(f_plain, now=t), "chopping")
        t += 0.55
        self.assertEqual(wtask.step(f_plain, now=t), "chopping")
        t += 0.55
        self.assertEqual(wtask.step(f_plain, now=t), "vacuum_settle")
        self.assertEqual(wtask.metrics.extra["total_swings"], 3)
        # Settle 0.25s -> starts holding F (`hold_start('f')`)
        t += 0.25
        self.assertEqual(wtask.step(f_plain, now=t), "vacuum_pickup")
        self.assertIn("f", inp.held_inputs)
        # Mid-hold (0.5s < 1.1s): still holding F cleanly!
        t += 0.5
        self.assertEqual(wtask.step(f_plain, now=t), "vacuum_pickup")
        self.assertIn("f", inp.held_inputs)
        # Finish 1.15s hold while `[F]` pickup prompt is STILL visible -> triggers smart 2nd Hold-F vacuum pass!
        t += 0.65
        f_still_drop = Frame(width=1280, height=720, mock_signals={"pixel_pickup": True})
        self.assertEqual(wtask.step(f_still_drop, now=t), "vacuum_pickup")
        self.assertIn("f", inp.held_inputs)
        # Finish 2nd Hold-F vacuum -> releases F and completes target_trees=1!
        t += 0.90
        self.assertEqual(wtask.step(f_plain, now=t), "completed")
        self.assertNotIn("f", inp.held_inputs)
        self.assertEqual(wtask.metrics.extra["trees_chopped"], 1)
        self.assertEqual(wtask.metrics.extra["vacuum_pickups"], 2)

        # 2. Orchard Grid (2x1, fixed_sequence): chops tree #1 -> moves right (`d`) -> chops tree #2 -> completes!
        cfg_g, vis_g, inp_g, logs_g = self._make_env()
        cfg_g.save_user_overrides(
            {
                "tasks": {
                    "wood_chop": {
                        "mode": "orchard_grid",
                        "pickup_mode": "fixed_sequence",
                        "swings_per_tree": 1,
                        "drop_settle_sec": 0.1,
                        "hold_pickup_ms": 400,
                        "auto_extra_vacuum": False,
                        "grid_cols": 2,
                        "grid_rows": 1,
                    }
                }
            }
        )
        gtask = WoodChoppingTask(cfg_g, vis_g, inp_g, lambda lv, t, m: logs_g.append(m))
        gtask.reset()
        t = 100.0
        self.assertEqual(gtask.step(f_plain, now=t), "vacuum_settle")
        t += 0.15
        self.assertEqual(gtask.step(f_plain, now=t), "vacuum_pickup")
        t += 0.45
        self.assertEqual(gtask.step(f_plain, now=t), "moving_next")
        t += 0.10
        self.assertEqual(gtask.step(f_plain, now=t), "chopping")
        self.assertEqual(inp_g.history[-1]["target"], "d")
        t += 0.10
        self.assertEqual(gtask.step(f_plain, now=t), "vacuum_settle")
        t += 0.15
        self.assertEqual(gtask.step(f_plain, now=t), "vacuum_pickup")
        t += 0.45
        self.assertEqual(gtask.step(f_plain, now=t), "completed")
        self.assertEqual(gtask.metrics.extra["trees_chopped"], 2)

        # 3. Explore Assist defaults to Hold-F multi-pickup vacuum & respects quick_tap option
        cfg_e, vis_e, inp_e, logs_e = self._make_env()
        cfg_e.save_user_overrides(
            {"tasks": {"explore_assist": {"pickup_action": "hold_vacuum", "hold_pickup_ms": 900}}}
        )
        etask = ExploreAssistTask(cfg_e, vis_e, inp_e, lambda lv, t, m: logs_e.append(m))
        etask.reset()
        self.assertEqual(etask.step(f_still_drop, now=200.0), "picked")
        self.assertEqual(inp_e.history[-1]["target"], "f")
        self.assertEqual(inp_e.history[-1]["hold_ms"], 900)
        cfg_e.save_user_overrides({"tasks": {"explore_assist": {"pickup_action": "quick_tap"}}})
        self.assertEqual(etask.step(f_still_drop, now=201.0), "picked")
        self.assertEqual(inp_e.history[-1]["action"], "fast_tap")

        # 4. Continuous hold_axe mode holds mouse_left for swings_per_tree * swing_interval_sec then releases cleanly
        cfg_h, vis_h, inp_h, logs_h = self._make_env()
        cfg_h.save_user_overrides(
            {
                "tasks": {
                    "wood_chop": {
                        "mode": "spot_assist",
                        "chop_input_mode": "hold_axe",
                        "swings_per_tree": 3,
                        "swing_interval_sec": 1.0,
                        "drop_settle_sec": 0.5,
                        "hold_pickup_ms": 600,
                        "auto_extra_vacuum": False,
                        "target_trees": 1,
                    }
                }
            }
        )
        htask = WoodChoppingTask(cfg_h, vis_h, inp_h, lambda lv, t, m: logs_h.append(m))
        htask.reset()
        self.assertEqual(htask.step(f_plain, now=300.0), "chopping")
        self.assertIn("mouse_left", inp_h.held_inputs)
        self.assertEqual(htask.step(f_plain, now=302.0), "chopping")
        self.assertIn("mouse_left", inp_h.held_inputs)
        self.assertEqual(htask.step(f_plain, now=303.1), "vacuum_settle")
        self.assertNotIn("mouse_left", inp_h.held_inputs)
        self.assertEqual(htask.metrics.extra["total_swings"], 3)

        # 5. Proactive Non-Sequential Pickup & Post-Chop Around-Scan (`pickup_mode="proactive_scan"`, DEFAULT!)
        cfg_p, vis_p, inp_p, logs_p = self._make_env()
        cfg_p.save_user_overrides(
            {
                "tasks": {
                    "wood_chop": {
                        "mode": "spot_assist",
                        "pickup_mode": "proactive_scan",
                        "scan_around_enabled": True,
                        "swings_per_tree": 2,
                        "swing_interval_sec": 0.5,
                        "drop_settle_sec": 0.3,
                        "hold_pickup_ms": 500,
                        "auto_extra_vacuum": True,
                        "target_trees": 0,
                    }
                }
            }
        )
        ptask = WoodChoppingTask(cfg_p, vis_p, inp_p, lambda lv, t, m: logs_p.append(m))
        ptask.reset()
        t = 400.0
        # 5a. Ground loot already visible BEFORE any chop -> IMMEDIATELY holds F without chopping first!
        self.assertEqual(ptask.step(f_still_drop, now=t), "vacuum_pickup")
        self.assertIn("f", inp_p.held_inputs)
        self.assertEqual(ptask.metrics.extra["total_swings"], 0)
        t += 0.55
        # Release F when clear -> resumes chopping (does NOT miscount trees_chopped!)
        self.assertEqual(ptask.step(f_plain, now=t), "chopping")
        self.assertNotIn("f", inp_p.held_inputs)
        self.assertEqual(ptask.metrics.extra["trees_chopped"], 0)
        self.assertEqual(ptask.metrics.extra["vacuum_pickups"], 1)

        # 5b. Finish 2 swings -> settle -> enters `scan_pickup_around` -> probes around -> spots OCR "Nhặt Gỗ"!
        t += 0.30
        self.assertEqual(ptask.step(f_plain, now=t), "chopping")
        t += 0.55
        self.assertEqual(ptask.step(f_plain, now=t), "vacuum_settle")
        t += 0.35
        self.assertEqual(ptask.step(f_plain, now=t), "scan_pickup_around")
        # Advance past in-place scan -> executes Probe 1 around tree -> OCR "Nhặt Gỗ" appears -> IMMEDIATELY holds F!
        t += 0.32
        self.assertEqual(ptask.step(f_plain, now=t), "scan_pickup_around")
        t += 0.05
        self.assertEqual(ptask.step(f_plain, now=t), "scan_pickup_around")
        self.assertEqual(inp_p.history[-1]["target"], "a")
        t += 0.05
        f_ocr_drop = Frame(width=1280, height=720, mock_signals={"ocr_text": "Nhặt Gỗ thông"})
        self.assertEqual(ptask.step(f_ocr_drop, now=t), "vacuum_pickup")
        self.assertIn("f", inp_p.held_inputs)
        # Finish vacuum + remaining probes with no more drops -> completes tree #1 -> waiting_next_tree
        t += 0.55
        self.assertEqual(ptask.step(f_plain, now=t), "scan_pickup_around")
        for _ in range(12):
            t += 0.30
            st = ptask.step(f_plain, now=t)
            if st == "waiting_next_tree":
                break
        self.assertEqual(ptask.state, "waiting_next_tree")
        self.assertEqual(ptask.metrics.extra["trees_chopped"], 1)

        # 5c. While walking in `waiting_next_tree`, spotting `[F] Nhặt` IMMEDIATELY triggers Hold-F vacuum!
        t += 0.30
        self.assertEqual(ptask.step(f_still_drop, now=t), "vacuum_pickup")
        self.assertIn("f", inp_p.held_inputs)
        t += 0.55
        self.assertEqual(ptask.step(f_plain, now=t), "waiting_next_tree")
        self.assertEqual(ptask.metrics.extra["trees_chopped"], 1)

    def test_uno_ai_rules_strategy_and_auto_task(self) -> None:
        """UNO/Amira AI rule engine, tactical strategy, Wild color memory, UNO shout & advisor-only mode."""
        from petit_assistant.core.uno_ai import DEFAULT_UNO_POINTS, UnoCard, UnoTableState, UnoTacticalAI
        from petit_assistant.tasks.uno_auto import UnoAutoTask

        ai = UnoTacticalAI()

        # 1. Preserve Wild + switch to dominant hand color when matching number allows color switch
        table_switch = UnoTableState(
            top_card=UnoCard(color="red", value="7"),
            hand=[
                UnoCard(color="red", value="2", index=0, center=(360, 620)),
                UnoCard(color="blue", value="7", index=1, center=(480, 620)),
                UnoCard(color="blue", value="9", index=2, center=(600, 620)),
                UnoCard(color="blue", value="skip", index=3, center=(720, 620)),
                UnoCard(color="wild", value="+4", index=4, center=(840, 620)),
            ],
            is_my_turn=True,
        )
        dec = ai.decide(table_switch, playstyle="balanced")
        self.assertEqual(dec.action, "play")
        self.assertEqual((dec.card.color, dec.card.value), ("blue", "7"))  # Switches to dominant Blue & saves +4!

        # 2. Penalty stacking: must stack +2 on pending +2 penalty (ignoring regular matching color!)
        table_stack = UnoTableState(
            top_card=UnoCard(color="yellow", value="+2"),
            hand=[
                UnoCard(color="yellow", value="9", index=0, center=(400, 620)),
                UnoCard(color="green", value="+2", index=1, center=(560, 620)),
            ],
            is_my_turn=True,
            pending_draw_penalty=2,
        )
        dec_stack = ai.decide(table_stack, allow_stack_draw=True)
        self.assertEqual(dec_stack.action, "play")
        self.assertEqual(dec_stack.card.value, "+2")
        # With stacking disabled -> must draw!
        self.assertEqual(ai.decide(table_stack, allow_stack_draw=False).action, "draw")

        # 3. Auto shout UNO when <= 2 cards & UNO button visible
        table_shout = UnoTableState(
            top_card=UnoCard(color="green", value="5"),
            hand=[
                UnoCard(color="green", value="8", index=0, center=(480, 620)),
                UnoCard(color="red", value="3", index=1, center=(620, 620)),
            ],
            is_my_turn=True,
            uno_button_visible=True,
        )
        self.assertEqual(ai.decide(table_shout, auto_shout_uno=True).action, "shout_uno")

        # 4. UnoAutoTask end-to-end: default drag_to_discard drags card smoothly up to discard pile!
        cfg, vis, inp, logs = self._make_env()
        cfg.save_user_overrides({"tasks": {"uno_auto": {"turn_delay_sec": 0.5, "auto_play": True, "drag_duration_ms": 140}}})
        utask = UnoAutoTask(cfg, vis, inp, lambda lv, t, m: logs.append(m))
        utask.reset()
        f_wild = Frame(
            width=1280,
            height=720,
            mock_signals={
                "uno_state": {
                    "top_card": {"color": "red", "value": "9"},
                    "hand": [
                        {"color": "wild", "value": "wild", "center": [500, 620], "playable": True},
                        {"color": "green", "value": "4", "center": [620, 620], "playable": False},
                        {"color": "green", "value": "+2", "center": [740, 620], "playable": False},
                    ],
                    "is_my_turn": True,
                }
            },
        )
        self.assertEqual(utask.step(f_wild, now=100.0), "played_card")
        drag_act = inp.history[-1]
        self.assertEqual(drag_act["action"], "drag_from_to")
        self.assertEqual((drag_act["x"], drag_act["y"]), (500, 620))
        self.assertEqual(
            (drag_act["end_x"], drag_act["end_y"]),
            (int(round(1280 * DEFAULT_UNO_POINTS["discard"][0])), int(round(720 * DEFAULT_UNO_POINTS["discard"][1]))),
        )
        self.assertNotIn("mouse_left", inp.held_inputs)
        self.assertEqual(utask._pending_wild_color, "green")

        # Cooldown active within 0.5s -> skips clicking
        self.assertEqual(utask.step(f_wild, now=100.2), "cooldown")
        self.assertEqual(len(inp.history), 1)

        # Wild picker opens after 0.6s -> clicks Green quadrant!
        f_pick = Frame(
            width=1280,
            height=720,
            mock_signals={"uno_state": {"color_picker_open": True, "is_my_turn": True, "hand": []}},
        )
        self.assertEqual(utask.step(f_pick, now=100.6), "picked_color")
        exp_gx = int(round(1280 * DEFAULT_UNO_POINTS["color_green"][0]))
        exp_gy = int(round(720 * DEFAULT_UNO_POINTS["color_green"][1]))
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (exp_gx, exp_gy))

        # 4b. Straight vertical `drag_up` gesture drags directly upward from card center
        cfg.save_user_overrides({"tasks": {"uno_auto": {"play_gesture": "drag_up", "turn_delay_sec": 0.4, "drag_duration_ms": 140}}})
        self.assertEqual(utask.step(f_wild, now=101.2), "played_card")
        up_act = inp.history[-1]
        self.assertEqual(up_act["action"], "drag_from_to")
        self.assertEqual(up_act["end_x"], 500)
        self.assertLess(up_act["end_y"], 400)

        # 5. Advisor-only mode (auto_play=False): computes advice without clicking or dragging!
        cfg.save_user_overrides({"tasks": {"uno_auto": {"auto_play": False, "turn_delay_sec": 0.4}}})
        before_clicks = len(inp.history)
        self.assertEqual(utask.step(f_wild, now=102.0), "advising")
        self.assertEqual(len(inp.history), before_clicks)
        self.assertIn("Đổi màu", utask.metrics.extra["last_advice"])

    def test_music_player_chord_transposition_search_api_and_auto_play(self) -> None:
        """Auto Instrument Music Player: D-major auto-transpose, real guitar strumming, phrasing, API & 250Hz playback."""
        from petit_assistant.core.music_engine import expand_chord_strokes, parse_chord_sheet, search_chords_online
        from petit_assistant.tasks.music_player import MusicPlayerTask

        # 1. Auto-transpose Canon in D (D A Bm F#m G D Em A) -> C Major (C G Am Em F C Dm G) -> exact keys a j k d f a s j!
        parsed = parse_chord_sheet("[D] Canon [A] in [Bm] D [F#m] song [G] play [D] on [Em] petit [A] guitar")
        self.assertEqual(parsed.transposed_semitones, -2)
        self.assertEqual([e.symbol for e in parsed.events], ["C", "G", "Am", "Em", "F", "C", "Dm", "G"])
        self.assertEqual([e.key for e in parsed.events], ["a", "j", "k", "d", "f", "a", "s", "j"])

        # 1b. Real guitar strumming rhythm (`ballad_quat` omits beat 2.0 tie & trims trailing up-strum at phrase_end!)
        mid_bar = expand_chord_strokes(4.0, strum_pattern="ballad_quat", phrase_end=False)
        self.assertEqual([b for b, _ in mid_bar], [0.0, 1.0, 1.5, 2.5, 3.0, 3.5])
        end_bar = expand_chord_strokes(4.0, strum_pattern="ballad_quat", phrase_end=True)
        self.assertEqual([b for b, _ in end_bar], [0.0, 1.0, 1.5, 2.5, 3.0])  # Breathes cleanly at end of phrase!
        stop_bar = expand_chord_strokes(2.0, strum_pattern="ballad_quat", accent_stop=True)
        self.assertEqual(stop_bar, [(0.0, "accent")])  # `G7!` dramatic stop!

        # 1c. Explicit beat notation (`C:2 G7!:2 | -:1 Am:3`) preserves beats, accent_stop, rest & phrase_end
        phrased = parse_chord_sheet("C:2 G7!:2 | -:1 Am:3")
        self.assertEqual([(e.symbol, e.beats, e.accent_stop, e.phrase_end) for e in phrased.events], [
            ("C", 2.0, False, False),
            ("G7", 2.0, True, True),
            ("-", 1.0, False, False),
            ("Am", 3.0, False, True),
        ])

        # 2. Melody Recorder 7-note Jianpu & letter sheet
        rec = parse_chord_sheet("1 1 5 5 6 6 5:2", instrument="recorder_notes", beats_per_chord=1.0)
        self.assertEqual([e.key for e in rec.events], ["a", "a", "j", "j", "k", "k", "j"])
        self.assertEqual(rec.events[-1].beats, 2.0)

        # 3. Accent-insensitive Vietnamese song library search + 100% compatibility check on ALL built-in songs!
        from petit_assistant.core.music_engine import BUILTIN_SONGS

        self.assertGreaterEqual(len(BUILTIN_SONGS), 30)
        for song in BUILTIN_SONGS:
            ps = parse_chord_sheet(
                song["sheet"],
                instrument=song["instrument"],
                beats_per_chord=song["beats_per_chord"],
                auto_transpose=True,
            )
            self.assertEqual(ps.fit_score, 100, f"Built-in song {song['id']} has non-native chords: {ps.approximated_chords}")

        # Song using missing chords (E7, Fm, Bb) reports fit_score < 100 and lists approximated_chords!
        hard_song = parse_chord_sheet("Am E7 Dm Fm Bb C", auto_transpose=False)
        self.assertLess(hard_song.fit_score, 100)
        self.assertIn("E7", hard_song.approximated_chords)

        hits = search_chords_online("noi nay co anh", allow_network=False)
        self.assertGreaterEqual(len(hits), 1)
        self.assertIn("Nơi Này Có Anh", hits[0]["title"])
        self.assertEqual(hits[0]["fit_score"], 100)

        # 4. MusicPlayerTask non-blocking hold_start/hold_end scheduling -> clean key-up articulation & completion!
        cfg, vis, inp, logs = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "music_player": {
                        "instrument": "guitar_chords",
                        "song_title": "Test Song",
                        "song_sheet": "C:2 G:2 | Am:2 F:2",
                        "bpm": 120,  # 0.5s per beat
                        "beats_per_chord": 2,
                        "strum_pattern": "single",
                        "lead_in_sec": 1.0,
                        "loop_song": False,
                    }
                }
            }
        )
        mtask = MusicPlayerTask(cfg, vis, inp, lambda lv, t, m: logs.append(m))
        mtask.reset()
        f_plain = Frame(width=1280, height=720)
        self.assertEqual(mtask.step(f_plain, now=500.0), "lead_in")
        self.assertEqual(len(inp.history), 0)
        # Chord #1 C ('a') at 501.0 -> released at 501.20 -> G ('j') at 502.0 -> Am ('k') at 503.0 -> F ('f') at 504.0 -> done at 505.1
        self.assertEqual(mtask.step(f_plain, now=501.05), "playing")
        self.assertIn("a", inp.held_inputs)
        self.assertEqual(mtask.step(f_plain, now=501.20), "playing")
        self.assertNotIn("a", inp.held_inputs)
        self.assertEqual(mtask.step(f_plain, now=502.05), "playing")
        self.assertEqual(mtask.step(f_plain, now=503.05), "playing")
        self.assertEqual(mtask.step(f_plain, now=504.05), "playing")
        self.assertEqual(mtask.step(f_plain, now=505.10), "completed")
        self.assertEqual(len(inp.held_inputs), 0)
        pressed_keys = [h["target"] for h in inp.history if h["action"] == "hold_start"]
        self.assertEqual(pressed_keys, ["a", "j", "k", "f"])

        # 5. REST API endpoints: /api/music/presets, /api/music/parse, /api/music/search
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        cfg_api = ConfigManager(user_path=Path(td.name) / "user_config.json")
        db_api = CompanionDB(Path(td.name) / "companion.db")
        orch_api = TaskOrchestrator(cfg_api, companion_db=db_api, use_mock=True)
        app = AssistantWebApp(cfg_api, db_api, orch_api)

        c1, _, r1 = app.handle_request("GET", "/api/music/presets")
        self.assertEqual(c1, 200)
        self.assertGreaterEqual(len(json.loads(r1.decode("utf-8"))["songs"]), 14)

        c2, _, r2 = app.handle_request(
            "POST",
            "/api/music/parse",
            json.dumps({"text": "D A Bm G", "instrument": "guitar_chords", "auto_transpose": True}).encode("utf-8"),
        )
        self.assertEqual(c2, 200)
        self.assertEqual(json.loads(r2.decode("utf-8"))["parsed"]["transposed_semitones"], -2)

        c3, _, r3 = app.handle_request(
            "POST",
            "/api/music/search",
            json.dumps({"query": "mot nha", "allow_network": False}).encode("utf-8"),
        )
        self.assertEqual(c3, 200)
        self.assertGreaterEqual(len(json.loads(r3.decode("utf-8"))["results"]), 1)

    def test_cooking_instant_esc_image_and_skip_icon_zero_delay(self) -> None:
        cfg, vis, inp, logs = self._make_env()
        # Even if an old user_config.json had stale bottom ROI, _esc_roi MUST auto-correct to top-right!
        cfg.save_user_overrides(
            {
                "rois": {"cooking_esc_area": [0.0, 0.78, 1.0, 0.22]},
                "tasks": {"cooking": {"mode": "petit_loop", "open_kitchen_with_f": False, "target_count": 2}},
            }
        )
        task = CookingTask(cfg, vis, inp, lambda lv, t, m: logs.append(m))
        task.reset()
        f_base = Frame(width=1280, height=720, origin_x=100, origin_y=50)
        esc_roi = task._esc_roi(f_base)
        self.assertEqual(esc_roi.top, 0)
        self.assertGreaterEqual(esc_roi.left, 900)

        # 1. Start cooking -> waiting_anim
        f_btn = Frame(width=1280, height=720, origin_x=100, origin_y=50, mock_signals={"pixel_cook_btn": {"rect": [960, 610, 168, 41]}})
        self.assertEqual(task.step(f_btn, now=100.0), "waiting_anim")

        # 2. `cook_esc_prompt.png` spotted at +0.10s -> MUST press Esc IMMEDIATELY on this exact same tick!
        f_esc_img = Frame(
            width=1280,
            height=720,
            origin_x=100,
            origin_y=50,
            mock_signals={"templates": {"cook_esc_prompt.png": {"confidence": 0.91, "rect": [1100, 22, 110, 26]}}},
        )
        before_n = len(inp.history)
        self.assertEqual(task.step(f_esc_img, now=100.10), "pressing_esc")
        self.assertEqual(len(inp.history), before_n + 1)
        self.assertEqual(inp.history[-1]["action"], "press")
        self.assertEqual(inp.history[-1]["target"], "escape")

        # 3. If `[Esc] Bỏ qua` is STILL visible after 2 presses, retry #3 presses Esc AND clicks the detected Esc coordinates!
        self.assertEqual(task.step(f_esc_img, now=100.34), "pressing_esc")
        self.assertEqual(inp.history[-1]["target"], "escape")
        self.assertEqual(task.step(f_esc_img, now=100.58), "pressing_esc")
        self.assertEqual(inp.history[-2]["target"], "escape")
        self.assertEqual(inp.history[-1]["action"], "click_at")
        self.assertEqual((inp.history[-1]["x"], inp.history[-1]["y"]), (100 + 1155, 50 + 35))

        # 4. Dish #2 using `cook_skip_icon.png` (⏭) -> ALSO presses Esc IMMEDIATELY on exact same tick!
        task.reset()
        inp.history.clear()
        self.assertEqual(task.step(f_btn, now=200.0), "waiting_anim")
        f_skip_ico = Frame(
            width=1280,
            height=720,
            origin_x=100,
            origin_y=50,
            mock_signals={"templates": {"cook_skip_icon.png": {"confidence": 0.93, "rect": [1205, 22, 22, 21]}}},
        )
        before_n2 = len(inp.history)
        self.assertEqual(task.step(f_skip_ico, now=200.10), "pressing_esc")
        self.assertEqual(len(inp.history), before_n2 + 1)
        self.assertEqual(inp.history[-1]["target"], "escape")


if __name__ == "__main__":
    unittest.main()
