"""Tests for Fishing, Beachcombing, Farming, DailyNeighbors tasks and Orchestrator."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager, DEFAULT_CONFIG_PATH, PROJECT_ROOT
from petit_assistant.core.capture import MockScreenCapture
from petit_assistant.core.input_ctrl import MockInputController
from petit_assistant.core.models import BotStatus, Frame
from petit_assistant.core.vision import VisionEngine
from petit_assistant.core.window_win import MockWindowManager
from petit_assistant.tasks.beachcombing import BeachcombingTask
from petit_assistant.tasks.daily_neighbors import DailyNeighborsTask
from petit_assistant.tasks.farming import FarmingTask
from petit_assistant.tasks.fishing import FishingTask
from petit_assistant.tasks.runner import TaskOrchestrator


class TestTasksAndOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg = ConfigManager(
            default_path=DEFAULT_CONFIG_PATH,
            user_path=Path(self.tmpdir.name) / "user_config.json",
        )
        self.db = CompanionDB(
            db_path=Path(self.tmpdir.name) / "companion.db",
            seed_path=PROJECT_ROOT / "config" / "seed_companion_data.json",
        )
        self.vision = VisionEngine(Path(self.tmpdir.name) / "templates", enable_ocr=False)
        self.inp = MockInputController(dry_run=False, min_interval_ms=0, jitter_ms=0)
        self.logs: list[tuple[str, str, str]] = []

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _log(self, level: str, task: str, msg: str) -> None:
        self.logs.append((level, task, msg))

    def test_fishing_full_cycle_with_tension_control(self) -> None:
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 100.0

        # 1. Scanning water finds fish shadow -> immediately aims & casts!
        shadow_frame = Frame(1366, 768, mock_signals={"fish_shadow": {"rect": [650, 320, 60, 28], "confidence": 0.91}})
        self.assertEqual(task.step(shadow_frame, now=t), "waiting_bite")
        self.assertEqual(self.inp.history[-1]["action"], "aim_and_cast")

        # 2. Bite detected -> hooks & holds LMB unconditionally for 1.10s initial lift!
        t += 2.0
        bite_frame = Frame(1366, 768, mock_signals={"templates": {"fishing_bite.png": 0.91}})
        self.assertEqual(task.step(bite_frame, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 3. Past 1.10s, line stays clean -> keeps holding LMB
        t += 1.2
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": False}), now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 4. Line turns RED -> default ocean anti-snap (`pulse_78`: 45ms crisp flush -> 160ms hold -> 45ms flush)!
        t += 0.1
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": [450, 260, 640, 340]}), now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["tension_releases"], 1)
        # During 45ms flush (+20ms): stays released to guarantee >=1 non-input render frame!
        t += 0.02
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": [452, 262, 642, 342]}), now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        # After 45ms flush (+60ms): resumes 160ms high-duty pull so ocean fish never escapes!
        t += 0.04
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": [452, 262, 642, 342]}), now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["rapid_taps"], 1)
        # At +170ms hold (>=160ms): flushes 45ms again well below 0.80s snap ceiling!
        t += 0.17
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": [452, 262, 642, 342]}), now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)

        # 5. Line cools back clean for 2 frames -> resumes holding LMB!
        t += 0.1
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": False}), now=t), "reeling")
        t += 0.1
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"taut_red_line": False}), now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 6. Catch popup appears -> collects & finishes cycle!
        t += 1.0
        catch_frame = Frame(
            1366, 768, mock_signals={"templates": {"fishing_catch_ok.png": {"confidence": 0.95, "rect": [600, 420, 120, 40]}}}
        )
        self.assertEqual(task.step(catch_frame, now=t), "collecting")
        t += 0.5
        self.assertEqual(task.step(catch_frame, now=t), "cooldown")
        self.assertEqual(task.metrics.cycles_completed, 1)

    def test_fishing_empty_water_moves_spot_and_fail_retries_same_shadow(self) -> None:
        self.cfg.data["tasks"]["fishing"].update(
            {
                "auto_cast": True,
                "auto_move_spots": True,
                "bite_timeout_sec": 5.0,
                "cooldown_sec": 0.5,
            }
        )
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 100.0

        # Empty water (fish_shadow=False) -> moves to next spot after 1.6s scan!
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"fish_shadow": False}), now=t), "scanning_spot")
        t += 1.7
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"fish_shadow": False}), now=t), "moving_spot")
        t += 0.2
        self.assertEqual(task.step(Frame(1366, 768), now=t), "cooldown")
        self.assertEqual(task.metrics.extra["spots_moved"], 1)
        self.assertEqual(self.inp.history[-1]["target"], "d")

        # At new spot, shadow found -> bite -> fail popup -> retries casting at SAME shadow!
        t += 1.0
        self.assertEqual(task.step(Frame(1366, 768), now=t), "scanning_spot")
        self.assertEqual(
            task.step(Frame(1366, 768, mock_signals={"fish_shadow": True}), now=t),
            "waiting_bite",
        )
        t += 1.0
        self.assertEqual(
            task.step(Frame(1366, 768, mock_signals={"ocr_text": "You've got a bite!"}), now=t),
            "reeling",
        )
        t += 0.5
        self.assertEqual(
            task.step(Frame(1366, 768, mock_signals={"templates": {"fishing_fail.png": 0.9}}), now=t),
            "cooldown",
        )
        self.assertEqual(task.metrics.extra["retries"], 1)
        # Cooldown transitions directly to casting (retrying the same shadow!)
        t += 0.8
        self.assertEqual(task.step(Frame(1366, 768), now=t), "casting")

    def test_fishing_manual_cast_assist_uses_maapetit_engine(self) -> None:
        self.cfg.data["tasks"]["fishing"].update({"auto_cast": False, "initial_lift_sec": 1.10})
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 100.0

        # 1. Silently watches without touching mouse while user casts manually
        self.assertEqual(task.step(Frame(1366, 768), now=t), "watching_bite")
        self.assertEqual(len(self.inp.history), 0)

        # 2. Reel icon appears -> takes over with 1.10s hookset hold
        t += 0.5
        reel_frame = Frame(1366, 768, mock_signals={"templates": {"fishing_reel_icon.png": 0.86}})
        self.assertEqual(task.step(reel_frame, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 3. Past 1.10s, red line appears -> releases hold immediately
        t += 1.2
        red_frame = Frame(
            1366, 768, mock_signals={"templates": {"fishing_reel_icon.png": 0.86}, "taut_red_line": [450, 260, 640, 340]}
        )
        self.assertEqual(task.step(red_frame, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["tension_releases"], 1)

        # 4. Clean for 2 frames -> resumes continuous hold
        t += 0.1
        clean_frame = Frame(1366, 768, mock_signals={"templates": {"fishing_reel_icon.png": 0.86}, "taut_red_line": False})
        self.assertEqual(task.step(clean_frame, now=t), "reeling")
        t += 0.1
        self.assertEqual(task.step(clean_frame, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 5. Reel icon vanishes for >= 1.6s -> releases mouse and returns to watching_bite!
        t += 1.7
        self.assertEqual(task.step(Frame(1366, 768), now=t), "watching_bite")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.cycles_completed, 1)

    def test_fishing_rapid_click_tap_icon_with_red_line_guard(self) -> None:
        self.cfg.data["tasks"]["fishing"].update({"auto_cast": False})
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 100.0

        # 1. Rapid-click icon appears -> enters reeling in high-speed mash mode and fires 3-click burst!
        tap_frame = Frame(
            1366,
            768,
            mock_signals={"templates": {"fishing_tap_icon.png": 0.88}, "taut_red_line": False},
        )
        self.assertEqual(task.step(tap_frame, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["rapid_taps"], 3)
        self.assertEqual(self.inp.history[-1]["action"], "fast_tap")

        # 2. Continues firing rapid burst while safe
        t += 0.06
        self.assertEqual(task.step(tap_frame, now=t), "reeling")
        self.assertEqual(task.metrics.extra["rapid_taps"], 6)

        # 3. Line turns RED -> stops bursting immediately (enters 60ms relief first!)
        t += 0.06
        red_frame = Frame(
            1366,
            768,
            mock_signals={"templates": {"fishing_tap_icon.png": 0.88}, "taut_red_line": [450, 260, 640, 340]},
        )
        self.assertEqual(task.step(red_frame, now=t), "reeling")
        self.assertEqual(task.metrics.extra["rapid_taps"], 6)
        self.assertEqual(task.metrics.extra["fish_state"], "struggling")

        # 4. Line cools clean (RED_CLEAR_CONFIRM_FRAMES=1) -> resumes rapid-clicking immediately with zero dead wait!
        t += 0.06
        self.assertEqual(task.step(tap_frame, now=t), "reeling")
        self.assertEqual(task.metrics.extra["rapid_taps"], 9)
        t += 0.06
        self.assertEqual(task.step(tap_frame, now=t), "reeling")
        self.assertEqual(task.metrics.extra["rapid_taps"], 12)

    def test_fishing_78pct_red_hold_flush_and_cream_dialogue_catch(self) -> None:
        self.cfg.data["tasks"]["fishing"].update({"red_strategy": "pulse_78", "initial_lift_sec": 1.10})
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 300.0
        # Cast -> bite -> initial 1.10s hold
        self.assertEqual(
            task.step(Frame(1280, 720, mock_signals={"fish_shadow": {"rect": [600, 320, 56, 26], "confidence": 0.9}}), now=t),
            "waiting_bite",
        )
        t += 1.0
        self.assertEqual(
            task.step(Frame(1280, 720, mock_signals={"templates": {"fishing_bite.png": {"cc": 0.90, "sq": 0.85}}}), now=t),
            "reeling",
        )
        self.assertIn("mouse_left", self.inp.held_inputs)

        # Past 1.10s -> Red entry flushes LMB for 45ms, then re-holds for 160ms, then flushes again!
        t += 1.20
        f_red = Frame(1280, 720, mock_signals={"taut_red_line": [300, 250, 620, 360]})
        self.assertEqual(task.step(f_red, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)  # 45ms crisp flush on red entry
        t += 0.05
        self.assertEqual(task.step(f_red, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)  # Re-held LMB (78% duty cycle!)
        t += 0.17
        self.assertEqual(task.step(f_red, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)  # Flushed after 160ms red hold to reset 0.80s snap timer!

        # Zero-template cream catch dialogue bubble pops up -> releases LMB & presses Space to dismiss!
        t += 0.30
        f_cream = Frame(1280, 720, mock_signals={"catch_dialogue": True})
        self.assertEqual(task.step(f_cream, now=t), "collecting")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(self.inp.history[-1]["target"], "space")

    def test_fishing_closed_loop_reticle_aim_gold_only_and_hdr_heartbeat(self) -> None:
        self.cfg.data["tasks"]["fishing"].update(
            {"target_quality": "gold_only", "hdr_guard": True, "hdr_heartbeat_hold_sec": 0.48}
        )
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 400.0

        # 1. Ordinary fish shadow ignored under `gold_only` policy
        f_norm = Frame(1280, 720, mock_signals={"fish_shadow": {"rect": [610, 340, 60, 28]}})
        self.assertEqual(task.step(f_norm, now=t), "scanning_spot")

        # 2. Golden fish shadow + cast_reticle -> enters closed-loop `aiming_cast` holding LMB!
        t += 0.2
        f_gold = Frame(
            1280,
            720,
            mock_signals={
                "golden_fish_shadow": {"rect": [610, 320, 64, 30]},
                "cast_reticle": {"state": "miss", "cx": 520, "cy": 380},
            },
        )
        self.assertEqual(task.step(f_gold, now=t), "aiming_cast")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 3. Reticle misses -> steers relative mouse toward golden fish shadow!
        t += 0.05
        self.assertEqual(task.step(f_gold, now=t), "aiming_cast")
        self.assertEqual(self.inp.history[-1]["action"], "move_relative")
        self.assertGreater(self.inp.history[-1]["dx"], 0)

        # 4. Solid ring HIT -> releases LMB immediately and enters `waiting_bite`!
        t += 0.05
        f_hit = Frame(1280, 720, mock_signals={"cast_reticle": {"state": "hit", "cx": 640, "cy": 335}})
        self.assertEqual(task.step(f_hit, now=t), "waiting_bite")
        self.assertNotIn("mouse_left", self.inp.held_inputs)

        # 5. Bite -> past 1.10s initial lift -> HDR heartbeat flushes LMB after 0.48s safe hold!
        t += 1.0
        self.assertEqual(
            task.step(Frame(1280, 720, mock_signals={"templates": {"fishing_bite.png": {"cc": 0.90, "sq": 0.85}}}), now=t),
            "reeling",
        )
        self.assertIn("mouse_left", self.inp.held_inputs)
        t += 1.25  # past initial_lift (1.10s) and held >= 0.48s -> HDR micro-flush!
        self.assertEqual(task.step(Frame(1280, 720, mock_signals={"taut_red_line": False}), now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        t += 0.06  # past 45ms flush -> resumes 91% duty-cycle hold!
        self.assertEqual(task.step(Frame(1280, 720, mock_signals={"taut_red_line": False}), now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

    def test_beachcombing_pickup_and_patrol(self) -> None:
        self.cfg.data["tasks"]["beachcombing"]["mode"] = "long_sweep"
        self.cfg.data["tasks"]["beachcombing"]["patrol_enabled"] = True
        task = BeachcombingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()

        # Shared pickup prompt (`pickup_label.png` chữ "Nhặt" + OCR fallback)
        f1 = Frame(1920, 1080, mock_signals={"templates": {"pickup_label.png": 0.88}})
        self.assertEqual(task.step(f1, now=10.0), "picked")
        self.assertEqual(task.metrics.extra["items_picked"], 1)

        # Patrol step after pause
        f2 = Frame(1920, 1080, mock_signals={})
        self.assertEqual(task.step(f2, now=12.0), "patrolling")
        self.assertEqual(task.metrics.extra["patrol_steps"], 1)

        # OCR 'Nhặt' also triggers pickup on beach!
        f3 = Frame(1280, 720, mock_signals={"ocr_text": "[F] Nhặt Vỏ sò"})
        self.assertEqual(task.step(f3, now=12.5), "picked")
        self.assertEqual(task.metrics.extra["items_picked"], 2)

    def test_beachcombing_recorded_route_replay_and_pickup(self) -> None:
        from petit_assistant.core.route_recorder import RouteRecorder

        wm = MockWindowManager()
        rec = RouteRecorder(Path(self.tmpdir.name) / "beach_route.json", wm)
        rec.save_route(
            [
                {"keys": [], "dx": 0, "dy": 0, "duration_ms": 500},  # trimmed leading idle
                {"keys": ["w"], "dx": 85, "dy": -5, "duration_ms": 400},
                {"keys": ["w", "d"], "dx": -40, "dy": 0, "duration_ms": 400},
                {"keys": [], "dx": 0, "dy": 0, "duration_ms": 400},  # trimmed trailing idle
            ]
        )
        loaded = rec.load_route()
        self.assertEqual(len(loaded), 2)
        self.assertTrue(rec.get_info()["has_mouse_turns"])

        self.cfg.data["tasks"]["beachcombing"].update(
            {"mode": "recorded_route", "blind_interact_on_patrol": True, "route_loop": False}
        )
        task = BeachcombingTask(self.cfg, self.vision, self.inp, self._log, self.db, route_recorder=rec)
        task.reset()

        # Batch 1: replays W + mouse turn (+85, -5)
        self.assertEqual(task.step(Frame(1366, 768), now=10.0), "replaying_route")
        self.assertEqual(len(self.inp.held_inputs), 0)
        # Batch 2: replays W+D + mouse turn (-40, 0)
        self.assertEqual(task.step(Frame(1366, 768), now=10.7), "replaying_route")
        # Finishes route cleanly with exact summed mouse deltas
        self.assertEqual(task.step(Frame(1366, 768), now=11.3), "completed")
        self.assertEqual(len(self.inp.held_inputs), 0)
        rel_moves = [ev[1] for ev in self.inp.raw_events if ev[0] == "move_rel"]
        self.assertEqual(sum(dx for dx, _ in rel_moves), 45)  # 85 + (-40)
        self.assertEqual(sum(dy for _, dy in rel_moves), -5)

    def test_explore_assist_merged_route_and_pickup_all_vietnamese_nhat(self) -> None:
        from petit_assistant.core.route_recorder import RouteRecorder
        from petit_assistant.tasks.explore_assist import ExploreAssistTask

        wm = MockWindowManager()
        rec = RouteRecorder(Path(self.tmpdir.name) / "beach_route.json", wm)
        rec.save_route([{"keys": ["w"], "dx": 30, "dy": 0, "duration_ms": 300}], route_name="home_gather")

        # 1. Default pickup_all=True picks up EVERYTHING when 'Nhặt' (or diacritic-stripped 'Nhat') appears via OCR or template
        self.cfg.data["tasks"]["explore_assist"].update(
            {
                "mode": "resident",
                "auto_pickup": True,
                "pickup_all": True,
                "pickup_ocr_enabled": True,
                "pickup_blacklist": ["snowball"],  # ignored when pickup_all=True
            }
        )
        task = ExploreAssistTask(self.cfg, self.vision, self.inp, self._log, self.db, route_recorder=rec)
        task.reset()

        # OCR 'Nhặt' with zero templates -> picks up immediately!
        f_vi = Frame(1280, 720, mock_signals={"ocr_text": "[F] Nhặt Quả cầu tuyết"})
        self.assertEqual(task.step(f_vi, now=10.0), "picked")
        # OCR diacritic-variant 'Nhat' -> also picks up immediately!
        f_no_accent = Frame(1280, 720, mock_signals={"ocr_text": "F Nhat Hoa sao"})
        self.assertEqual(task.step(f_no_accent, now=10.5), "picked")
        # Optional `pickup_label.png` template -> picks up immediately!
        f_lbl = Frame(1280, 720, mock_signals={"templates": {"pickup_label.png": 0.88}})
        self.assertEqual(task.step(f_lbl, now=11.0), "picked")
        # OCR 'Hái' & unaccented 'Hai' -> picks up immediately!
        f_hai = Frame(1280, 720, mock_signals={"ocr_text": "[F] Hái Hoa dại"})
        self.assertEqual(task.step(f_hai, now=11.5), "picked")
        f_hai_no_accent = Frame(1280, 720, mock_signals={"ocr_text": "F Hai quả mọng"})
        self.assertEqual(task.step(f_hai_no_accent, now=12.0), "picked")
        # Optional `harvest_label.png` template -> picks up immediately!
        f_hlbl = Frame(1280, 720, mock_signals={"templates": {"harvest_label.png": 0.86}})
        self.assertEqual(task.step(f_hlbl, now=12.5), "picked")
        # Word-boundary guard: 'phải' must NOT falsely match 'hái'!
        f_false = Frame(1280, 720, mock_signals={"ocr_text": "Bạn phải đi tiếp"})
        self.assertEqual(task.step(f_false, now=13.0), "resident_active")
        self.assertEqual(task.metrics.extra["picked_up"], 6)

        # 2. Merged recorded route replay inside ExploreAssistTask (`mode="explore_route"`)
        self.cfg.data["tasks"]["explore_assist"]["mode"] = "explore_route"
        task.reset()
        self.assertEqual(task.step(Frame(1280, 720), now=20.0), "route_walking")
        self.assertEqual(task.step(Frame(1280, 720), now=21.0), "completed")

    def test_smart_nav_anti_stuck_camera_aim_and_item_seek(self) -> None:
        # 1. Fishing auto-centers camera when fish shadow is far to the right before casting
        fish = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        fish.reset()
        far_right_shadow = Frame(1366, 768, mock_signals={"fish_shadow": {"rect": [1120, 340, 60, 28], "confidence": 0.9}})
        self.assertEqual(fish.step(far_right_shadow, now=10.0), "aiming_camera")
        self.assertEqual(fish.metrics.extra["aim_adjusts"], 1)
        rel_dx = sum(ev[1][0] for ev in self.inp.raw_events if ev[0] == "move_rel")
        self.assertGreater(rel_dx, 0)  # rotated right toward fish shadow

        # Once centered, casts cleanly
        centered_shadow = Frame(1366, 768, mock_signals={"fish_shadow": {"rect": [660, 340, 60, 28], "confidence": 0.9}})
        self.assertEqual(fish.step(centered_shadow, now=10.5), "waiting_bite")

        # 2. Beachcombing visually steers toward an off-center collectible and runs anti-stuck dodge
        self.inp.raw_events.clear()
        beach = BeachcombingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        self.cfg.data["tasks"]["beachcombing"]["mode"] = "long_sweep"
        beach.reset()
        # Sees bright collectible on the right -> steers & picks up!
        glint_frame = Frame(1366, 768, mock_signals={"collectible_target": {"rect": [1020, 420, 30, 30], "confidence": 0.88}})
        self.assertEqual(beach.step(glint_frame, now=20.0), "smart_seeking")
        self.assertEqual(beach.metrics.extra["smart_seeks"], 1)

        # Simulate 2 consecutive stuck walking steps (scene_motion=0.5 < 2.4) -> triggers obstacle dodge!
        self.assertEqual(beach.step(Frame(1366, 768), now=24.0), "patrolling")
        self.assertEqual(beach.step(Frame(1366, 768, mock_signals={"scene_motion": 0.5}), now=25.0), "patrolling")
        self.assertEqual(beach.step(Frame(1366, 768, mock_signals={"scene_motion": 0.4}), now=26.0), "unstuck")
        self.assertEqual(beach.metrics.extra["unstuck_count"], 1)

    def test_cooking_cursor_batch_and_ocr_out_of_ingredients_stop(self) -> None:
        from petit_assistant.tasks.cooking import CookingTask

        wm = MockWindowManager(width=1366, height=768)
        self.cfg.data["tasks"]["cooking"].update(
            {
                "mode": "cursor_click",
                "target_count": 2,
                "cook_anim_sec": 2.0,
                "confirm_action": "space",
                "confirm_wait_sec": 0.5,
            }
        )
        task = CookingTask(self.cfg, self.vision, self.inp, self._log, self.db, window_manager=wm)
        task.reset()
        t = 10.0

        # Dish 1: click Cook -> wait anim -> confirm -> cooldown
        self.assertEqual(task.step(Frame(1366, 768), now=t), "waiting_anim")
        t += 2.2
        self.assertEqual(task.step(Frame(1366, 768), now=t), "confirming")
        t += 0.1
        self.assertEqual(task.step(Frame(1366, 768), now=t), "cooldown")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

        # Dish 2 -> hits target_count=2 -> completed!
        t += 0.6
        self.assertEqual(task.step(Frame(1366, 768), now=t), "clicking_cook")
        self.assertEqual(task.step(Frame(1366, 768), now=t), "waiting_anim")
        t += 2.2
        self.assertEqual(task.step(Frame(1366, 768), now=t), "confirming")
        t += 0.1
        self.assertEqual(task.step(Frame(1366, 768), now=t), "cooldown")
        t += 0.6
        self.assertEqual(task.step(Frame(1366, 768), now=t), "completed")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 2)

        # OCR out-of-ingredients stops immediately
        task.reset()
        self.assertEqual(
            task.step(Frame(1366, 768, mock_signals={"ocr_text": "Insufficient ingredients to cook"}), now=50.0),
            "completed",
        )

        # smart_auto mode detects cook_button.png and cook_confirm.png automatically
        self.cfg.data["tasks"]["cooking"].update({"mode": "smart_auto", "target_count": 1, "template_threshold": 0.65})
        task.reset()
        f_btn = Frame(1366, 768, mock_signals={"templates": {"cook_button.png": {"confidence": 0.72, "rect": [1050, 620, 140, 48]}}})
        self.assertEqual(task.step(f_btn, now=60.0), "waiting_anim")
        f_ok = Frame(1366, 768, mock_signals={"templates": {"cook_confirm.png": {"confidence": 0.80, "rect": [620, 560, 120, 44]}}})
        self.assertEqual(task.step(f_ok, now=61.0), "confirming")
        self.assertEqual(task.step(f_ok, now=61.2), "cooldown")
        self.assertEqual(task.step(Frame(1366, 768), now=62.5), "completed")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

    def test_cooking_windowed_1280x720_outside_cursor_guard_and_ocr_fallback(self) -> None:
        from petit_assistant.tasks.cooking import CookingTask

        class MutableCursorWM(MockWindowManager):
            def __init__(self) -> None:
                super().__init__(width=1280, height=720)
                self.cursor = (40, 200)  # Outside windowed game at origin (150, 80)

            def get_cursor_pos(self) -> tuple[int, int] | None:
                return self.cursor

        wm = MutableCursorWM()
        self.cfg.data["tasks"]["cooking"].update(
            {
                "mode": "cursor_click",
                "target_count": 1,
                "cook_anim_sec": 1.0,
                "confirm_action": "click_same",
                "confirm_wait_sec": 0.4,
            }
        )
        task = CookingTask(self.cfg, self.vision, self.inp, self._log, self.db, window_manager=wm)
        task.reset()
        before_clicks = len([h for h in self.inp.history if h["action"] == "click_at"])

        # Windowed 1280x720 positioned at screen (150, 80)
        win_frame = Frame(1280, 720, origin_x=150, origin_y=80)
        # Cursor is at (40, 200) outside game window -> MUST NOT click outside!
        self.assertEqual(task.step(win_frame, now=10.0), "clicking_cook")
        self.assertEqual(len([h for h in self.inp.history if h["action"] == "click_at"]), before_clicks)

        # User moves mouse onto Cook button inside 1280x720 window and holds steady for 0.6s
        wm.cursor = (1180, 680)
        self.assertEqual(task.step(win_frame, now=10.5), "clicking_cook")
        self.assertEqual(task.step(win_frame, now=11.15), "waiting_anim")
        clicks = [h for h in self.inp.history if h["action"] == "click_at"]
        self.assertEqual(len(clicks), before_clicks + 1)
        self.assertEqual((clicks[-1]["x"], clicks[-1]["y"]), (1180, 680))

        # Now test smart_auto OCR button finder at windowed 1280x720 (no cook_button.png required!)
        self.cfg.data["tasks"]["cooking"].update({"mode": "smart_auto", "target_count": 1})
        task.reset()
        f_ocr_cook = Frame(
            1280,
            720,
            origin_x=150,
            origin_y=80,
            mock_signals={"ocr_boxes": [{"text": "Start Cooking", "confidence": 0.94, "rect": [960, 580, 140, 44]}]},
        )
        self.assertEqual(task.step(f_ocr_cook, now=20.0), "waiting_anim")
        clicks = [h for h in self.inp.history if h["action"] == "click_at"]
        # Center of [960, 580, 140, 44] is (1030, 602) + window origin (150, 80) = (1180, 682)
        self.assertEqual((clicks[-1]["x"], clicks[-1]["y"]), (1180, 682))
        f_ocr_ok = Frame(
            1280,
            720,
            origin_x=150,
            origin_y=80,
            mock_signals={"ocr_boxes": [{"text": "Confirm", "confidence": 0.95, "rect": [580, 520, 120, 40]}]},
        )
        self.assertEqual(task.step(f_ocr_ok, now=21.2), "confirming")
        self.assertEqual(task.step(f_ocr_ok, now=21.3), "cooldown")
        clicks = [h for h in self.inp.history if h["action"] == "click_at"]
        self.assertEqual((clicks[-1]["x"], clicks[-1]["y"]), (150 + 640, 80 + 540))
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

    def test_cooking_petit_loop_f_dish1_esc_click_repeat_until_empty(self) -> None:
        from petit_assistant.tasks.cooking import CookingTask

        class HoverWM(MockWindowManager):
            def __init__(self) -> None:
                super().__init__(width=1280, height=720)
                self.cursor = (30, 30)  # Initially outside windowed 1280x720 at (120, 60)

            def get_cursor_pos(self) -> tuple[int, int] | None:
                return self.cursor

        wm = HoverWM()
        self.cfg.data["tasks"]["cooking"].update(
            {
                "mode": "petit_loop",
                "target_count": 0,  # Cook until out of ingredients
                "open_kitchen_with_f": True,
                "open_kitchen_wait_sec": 1.0,
                "cook_anim_sec": 2.0,
                "esc_to_summary_sec": 0.8,
                "confirm_action": "esc_then_click",
                "confirm_wait_sec": 0.6,
            }
        )
        task = CookingTask(self.cfg, self.vision, self.inp, self._log, self.db, window_manager=wm)
        task.reset()
        self.inp.history.clear()

        win = Frame(1280, 720, origin_x=120, origin_y=60)
        t = 100.0
        # 1. Press F to open kitchen
        self.assertEqual(task.step(win, now=t), "opening_kitchen")
        self.assertEqual(self.inp.history[-1]["action"], "press")
        self.assertEqual(self.inp.history[-1]["target"], "f")

        t += 1.1
        self.assertEqual(task.step(win, now=t), "clicking_cook")

        # 2. User hovers over 1st dish inside 1280x720 window -> locks & clicks 1st dish
        wm.cursor = (320, 260)
        self.assertEqual(task.step(win, now=t + 0.1), "clicking_cook")
        self.assertEqual(task.step(win, now=t + 0.75), "post_select_cook")
        self.assertEqual(self.inp.history[-1]["action"], "click_at")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (320, 260))

        # 3. Post-select check -> waiting_anim
        t += 1.2
        self.assertEqual(task.step(win, now=t), "waiting_anim")

        # 4. Dish finishes -> presses Esc
        t += 2.1
        self.assertEqual(task.step(win, now=t), "pressing_esc")
        self.assertEqual(task.step(win, now=t + 0.05), "pressing_esc")
        self.assertEqual(self.inp.history[-1]["action"], "press")
        self.assertEqual(self.inp.history[-1]["target"], "escape")

        # 5. Summary screen appears after esc_to_summary_sec -> Clicks inside 1280x720 window to return to kitchen
        t += 0.95
        self.assertEqual(task.step(win, now=t), "confirming")
        self.assertEqual(task.step(win, now=t + 0.05), "cooldown")
        self.assertEqual(self.inp.history[-1]["action"], "click_at")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (120 + 590, 60 + 660))
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

        # 6. Cooldown finishes -> goes straight back to clicking_cook (NO second F press!) & auto-clicks locked 1st dish!
        t += 0.75
        self.assertEqual(task.step(win, now=t), "clicking_cook")
        self.assertEqual(task.step(win, now=t + 0.05), "post_select_cook")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (320, 260))
        # Verify F was pressed only ONCE across multiple dishes
        f_presses = [h for h in self.inp.history if h["action"] == "press" and h["target"] == "f"]
        self.assertEqual(len(f_presses), 1)

        # 7. Out of ingredients OCR stops cleanly
        f_empty = Frame(1280, 720, origin_x=120, origin_y=60, mock_signals={"ocr_text": "Hết nguyên liệu nấu ăn"})
        self.assertEqual(task.step(f_empty, now=t + 0.2), "completed")

        # 8. Specific cropped dish image picker (`target_dish_template = "dish_sup_nam.png"`)
        self.cfg.data["tasks"]["cooking"].update(
            {
                "mode": "petit_loop",
                "target_dish_template": "dish_sup_nam.png",
                "target_count": 1,
                "open_kitchen_with_f": True,
            }
        )
        task.reset()
        self.inp.history.clear()
        # Kitchen already open with dish_sup_nam.png visible at [420, 310, 80, 80] -> skips F and clicks dish directly!
        f_dish = Frame(
            1280,
            720,
            origin_x=120,
            origin_y=60,
            mock_signals={"templates": {"dish_sup_nam.png": {"confidence": 0.91, "rect": [420, 310, 80, 80]}}},
        )
        self.assertEqual(task.step(f_dish, now=200.0), "clicking_cook")
        self.assertEqual(task.step(f_dish, now=200.1), "post_select_cook")
        # Verify F was skipped and exact dish center (120+460, 60+350) = (580, 410) was clicked
        self.assertEqual(self.inp.history[-1]["action"], "click_at")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (580, 410))

        # 9. Full OCR Esc -> OCR Reward "Ấn bất kỳ vào màn hình để tiếp tục" -> Repeat "Nấu Ăn" -> Stop on "Nguyên liệu không đủ"
        self.cfg.data["tasks"]["cooking"].update(
            {
                "mode": "petit_loop",
                "target_dish_template": "dish_sup_nam.png",
                "target_count": 0,
                "open_kitchen_with_f": False,
                "cook_anim_sec": 6.0,
                "esc_to_summary_sec": 1.2,
                "confirm_wait_sec": 0.6,
            }
        )
        task.reset()
        self.inp.history.clear()
        # Dish #1: click dish -> post_select_cook finds OCR "Nấu Ăn" -> clicks "Nấu Ăn" -> waiting_anim
        self.assertEqual(task.step(f_dish, now=300.0), "post_select_cook")
        f_cook_btn = Frame(
            1280,
            720,
            origin_x=120,
            origin_y=60,
            mock_signals={"ocr_boxes": [{"text": "Nấu Ăn", "confidence": 0.94, "rect": [960, 600, 140, 44]}]},
        )
        self.assertEqual(task.step(f_cook_btn, now=300.5), "waiting_anim")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (120 + 1030, 60 + 622))

        # During cooking, OCR spots "Esc" at 1.4s (before 6.0s timeout!) -> transitions to pressing_esc -> presses escape!
        f_esc = Frame(1280, 720, origin_x=120, origin_y=60, mock_signals={"ocr_text": "Nhấn Esc để thoát"})
        self.assertEqual(task.step(f_esc, now=301.9), "pressing_esc")
        self.assertEqual(task.step(f_esc, now=301.95), "pressing_esc")
        self.assertEqual(self.inp.history[-1]["target"], "escape")

        # After Esc, OCR spots "Nhận vật phẩm - Ấn bất kỳ vào màn hình để tiếp tục" -> confirming -> clicks screen!
        f_reward = Frame(
            1280,
            720,
            origin_x=120,
            origin_y=60,
            mock_signals={"ocr_text": "Nhận vật phẩm · Ấn bất kỳ vào màn hình để tiếp tục"},
        )
        self.assertEqual(task.step(f_reward, now=302.35), "confirming")
        self.assertEqual(task.step(f_reward, now=302.40), "cooldown")
        self.assertEqual(self.inp.history[-1]["action"], "click_at")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)

        # Dish #2: returns to clicking_cook and directly clicks "Nấu Ăn" again!
        self.assertEqual(task.step(Frame(1280, 720, origin_x=120, origin_y=60), now=303.1), "clicking_cook")
        self.assertEqual(task.step(f_cook_btn, now=303.2), "waiting_anim")
        self.assertEqual((self.inp.history[-1]["x"], self.inp.history[-1]["y"]), (120 + 1030, 60 + 622))

        # Out of ingredients (even unaccented OCR) stops immediately!
        f_no_ing = Frame(1280, 720, origin_x=120, origin_y=60, mock_signals={"ocr_text": "Nguyen lieu khong du"})
        self.assertEqual(task.step(f_no_ing, now=303.5), "completed")

    def test_farming_template_mode_registers_crop_timer(self) -> None:
        self.cfg.data["tasks"]["farming"]["mode"] = "template"
        task = FarmingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        before_timers = len(self.db.list_crop_timers())

        self.assertEqual(
            task.step(Frame(1920, 1080, mock_signals={"templates": {"farm_harvest.png": 0.9}}), now=10.0),
            "harvested",
        )
        self.assertEqual(
            task.step(Frame(1920, 1080, mock_signals={"templates": {"farm_water.png": 0.9}}), now=12.0),
            "watered",
        )
        self.assertEqual(
            task.step(Frame(1920, 1080, mock_signals={"templates": {"farm_plant.png": 0.9}}), now=14.0),
            "planted",
        )
        after_timers = len(self.db.list_crop_timers())
        self.assertEqual(after_timers, before_timers + 1)

    def test_farming_grid_auto_snake_no_templates_needed(self) -> None:
        self.cfg.data["tasks"]["farming"].update(
            {
                "mode": "grid_auto",
                "action_type": "plant",
                "grid_cols": 2,
                "grid_rows": 2,
                "tool_key": "mouse_left",
                "first_row_dir": "d",
                "next_row_dir": "s",
                "action_wait_sec": 0.5,
            }
        )
        task = FarmingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        before_timers = len(self.db.list_crop_timers())

        t = 10.0
        last_state = ""
        for _ in range(12):
            last_state = task.step(Frame(1366, 768), now=t)
            t += 1.0
            if last_state == "completed":
                break

        self.assertEqual(last_state, "completed")
        self.assertEqual(task.metrics.extra["plots_done"], 4)
        self.assertEqual(len(self.db.list_crop_timers()), before_timers + 1)
        pressed_targets = [e["target"] for e in self.inp.history if e["action"] == "press"]
        # Snake pattern for 2x2: act -> D -> act -> S -> act -> A -> act
        self.assertEqual(pressed_targets, ["mouse_left", "d", "mouse_left", "s", "mouse_left", "a", "mouse_left"])

    def test_farming_assist_walk_rhythm(self) -> None:
        self.cfg.data["tasks"]["farming"].update(
            {"mode": "assist_walk", "action_type": "water", "tool_key": "mouse_left", "action_wait_sec": 0.5}
        )
        task = FarmingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        self.assertEqual(task.step(Frame(1366, 768), now=10.0), "assist_walk")
        self.assertEqual(task.step(Frame(1366, 768), now=10.2), "assist_walk")  # throttled
        self.assertEqual(task.step(Frame(1366, 768), now=11.0), "assist_walk")  # fires again
        self.assertEqual(task.metrics.extra["watered"], 2)

    def test_daily_neighbors_reward_and_gift_hint(self) -> None:
        task = DailyNeighborsTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()

        # Claim reward
        f_claim = Frame(
            1920, 1080, mock_signals={"templates": {"claim_reward.png": {"confidence": 0.93, "rect": [1400, 300, 100, 40]}}}
        )
        self.assertEqual(task.step(f_claim, now=10.0), "claimed_reward")
        self.assertEqual(task.metrics.extra["rewards_claimed"], 1)

        # Dialogue with seeded neighbor 'Momo'
        f_dlg = Frame(
            1920,
            1080,
            mock_signals={
                "templates": {"dialogue_next.png": 0.9},
                "ocr_text": "Momo: Hello Planet Tender! Nice weather today!",
            },
        )
        self.assertEqual(task.step(f_dlg, now=12.0), "advancing_dialogue")
        self.assertIn("Momo", task.metrics.extra["detected_neighbor"])
        self.assertIn("Starberry Jam", task.metrics.extra["recommended_gifts"])

    def test_orchestrator_halts_and_releases_on_verification(self) -> None:
        cap = MockScreenCapture()
        wm = MockWindowManager()
        orch = TaskOrchestrator(
            self.cfg,
            companion_db=self.db,
            window_manager=wm,
            capture=cap,
            input_ctrl=self.inp,
            vision=self.vision,
            use_mock=True,
        )
        orch.active_task_name = "fishing"
        orch.tasks["fishing"].reset()
        orch.safety.start_session()
        self.inp.hold_start("mouse_left")

        cap.enqueue_signals({"ocr_text": "Please solve CAPTCHA verification"})
        status = orch.step_once()
        self.assertEqual(status, BotStatus.PAUSED_VERIFICATION)
        self.assertEqual(len(self.inp.held_inputs), 0)

    def test_explore_assist_blacklist_pickup_dialogue_and_auto_eat(self) -> None:
        from petit_assistant.tasks.explore_assist import ExploreAssistTask

        self.cfg.data["tasks"]["explore_assist"].update(
            {
                "auto_pickup": True,
                "pickup_all": False,
                "auto_dialogue": True,
                "auto_eat_stamina": True,
                "stamina_low_threshold": 0.20,
                "food_hotkey": "1",
                "pickup_blacklist": ["snowball", "trash"],
                "pickup_whitelist": [],
            }
        )
        task = ExploreAssistTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()

        # 1. Blacklisted item -> skipped!
        f_bad = Frame(1366, 768, mock_signals={"templates": {"interact_prompt.png": 0.9}, "ocr_text": "Pick up Snowball"})
        self.assertEqual(task.step(f_bad, now=10.0), "skipped_item")
        self.assertEqual(task.metrics.extra["skipped_blacklist"], 1)
        self.assertEqual(task.metrics.extra["picked_up"], 0)

        # 2. Normal item -> picked up!
        f_good = Frame(1366, 768, mock_signals={"templates": {"interact_prompt.png": 0.9}, "ocr_text": "Star Shell"})
        self.assertEqual(task.step(f_good, now=11.0), "picked")
        self.assertEqual(task.metrics.extra["picked_up"], 1)

        # 3. Dialogue advance
        f_dlg = Frame(1366, 768, mock_signals={"templates": {"dialogue_next.png": 0.9}})
        self.assertEqual(task.step(f_dlg, now=12.0), "advancing_dialogue")
        self.assertEqual(task.metrics.extra["dialogues_advanced"], 1)

        # 4. Low stamina -> auto-eat food key '1'
        f_low = Frame(1366, 768, mock_signals={"stamina_ratio": 0.12})
        self.assertEqual(task.step(f_low, now=20.0), "ate_food")
        self.assertEqual(task.metrics.extra["foods_eaten"], 1)
        self.assertEqual(self.inp.history[-1]["target"], "1")

    def test_fishing_golden_shadow_priority(self) -> None:
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()

        # Both golden and normal shadow present -> always prioritizes golden!
        f_gold = Frame(
            1366,
            768,
            mock_signals={
                "golden_fish_shadow": {"rect": [650, 320, 70, 34], "confidence": 0.95},
                "fish_shadow": {"rect": [200, 320, 60, 28], "confidence": 0.85},
            },
        )
        self.assertEqual(task.step(f_gold, now=11.0), "waiting_bite")
        self.assertEqual(task.metrics.extra["golden_shadows"], 1)

    def test_fishing_no_false_jerk_before_bite(self) -> None:
        self.cfg.data["tasks"]["fishing"].update(
            {
                "fishing_mode": "full_auto",
                "detect_fish_shadow": True,
                "bite_detect_mode": "auto",
                "cast_settle_sec": 2.0,
                "motion_threshold": 24.0,
                "template_threshold": 0.78,
            }
        )
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 100.0

        # 1. Cast at shadow
        f_shadow = Frame(1366, 768, mock_signals={"fish_shadow": True})
        self.assertEqual(task.step(f_shadow, now=t), "waiting_bite")
        actions_after_cast = len(self.inp.history)

        # 2. Huge landing splash at +0.5s (< cast_settle_sec=2.0s) MUST NOT jerk rod!
        t += 0.5
        f_splash = Frame(1366, 768, mock_signals={"motion": 45.0})
        self.assertEqual(task.step(f_splash, now=t), "waiting_bite")
        self.assertEqual(len(self.inp.history), actions_after_cast)

        # 3. Measure steady ocean wave baseline during settle (+1.3s -> motion=12.0),
        #    then after settle (+2.5s), wave motion=26.0 is BELOW adaptive threshold (12*2.2+8=34.4) -> NO false jerk!
        t += 0.8
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"motion": 12.0}), now=t), "waiting_bite")
        t += 1.2
        self.assertEqual(task.step(Frame(1366, 768, mock_signals={"motion": 26.0}), now=t), "waiting_bite")
        self.assertEqual(len(self.inp.history), actions_after_cast)

        # 4. If a bite template is present (even not yet found -> confidence 0.3), auto mode ignores motion spikes completely!
        t += 0.5
        f_wave_with_tmpl = Frame(
            1366, 768, mock_signals={"templates": {"fishing_bite.png": 0.30}, "motion": 60.0}
        )
        self.assertEqual(task.step(f_wave_with_tmpl, now=t), "waiting_bite")
        self.assertEqual(len(self.inp.history), actions_after_cast)

        # 5. Real bite icon arrives -> hooks immediately!
        t += 0.5
        f_real_bite = Frame(1366, 768, mock_signals={"templates": {"fishing_bite.png": 0.90}})
        self.assertEqual(task.step(f_real_bite, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

    def test_fishing_maapetit_mechanism_end_to_end(self) -> None:
        self.cfg.data["tasks"]["fishing"].update(
            {
                "fishing_mode": "full_auto",
                "reel_mode": "maapetit_smart",
                "red_strategy": "pulse_78",
                "tired_pull_style": "hold_pull",
                "use_multiscale_bite": True,
                "use_geometric_red_line": True,
                "initial_lift_sec": 1.10,
                "red_tap_interval_sec": 0.16,
                "red_tap_pulse_ms": 45,
                "red_clear_confirm_frames": 2,
                "template_threshold": 0.78,
                "bite_sq_threshold": 0.70,
            }
        )
        task = FishingTask(self.cfg, self.vision, self.inp, self._log, self.db)
        task.reset()
        t = 200.0

        # 1. Tab tool badge is calibrated & HIDDEN (player already cast manually) -> auto-skips cast into waiting_bite!
        f_already_cast = Frame(1366, 768, mock_signals={"templates": {"fishing_tool_tab.png": 0.15}})
        self.assertEqual(task.step(f_already_cast, now=t), "waiting_bite")
        self.assertEqual(len(self.inp.history), 0)

        # 2. Wrong-color bite match (high cc=0.88, low sq=0.25) is REJECTED by dual-metric check!
        t += 1.0
        f_bad_color = Frame(
            1366,
            768,
            mock_signals={"templates": {"fishing_tool_tab.png": 0.15, "fishing_bite.png": {"cc": 0.88, "sq": 0.25}}},
        )
        self.assertEqual(task.step(f_bad_color, now=t), "waiting_bite")

        # 3. Real golden hook bite (cc=0.90, sq=0.84) -> enters reeling and holds LMB!
        t += 0.5
        f_bite = Frame(
            1366,
            768,
            mock_signals={"templates": {"fishing_tool_tab.png": 0.15, "fishing_bite.png": {"cc": 0.90, "sq": 0.84}}},
        )
        self.assertEqual(task.step(f_bite, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)

        # 4. During initial hookset lift (< 1.10s), holds unconditionally even if early red flicker happens!
        t += 0.5
        f_early_red = Frame(1366, 768, mock_signals={"taut_red_line": [450, 260, 640, 340]})
        self.assertEqual(task.step(f_early_red, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["fish_state"], "hookset_lift")

        # 5. Past 1.10s: 1st taut red line -> releases hold; 2nd compatible red line -> locks LineRegionLock & pulse-taps!
        t += 0.8  # elapsed = 1.3s
        f_red1 = Frame(1366, 768, mock_signals={"taut_red_line": [450, 260, 640, 340]})
        self.assertEqual(task.step(f_red1, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["tension_releases"], 1)

        t += 0.10  # past 0.06s initial relief -> fires anti-snap pulse AND locks line region!
        f_red2 = Frame(1366, 768, mock_signals={"taut_red_line": [454, 262, 644, 342]})
        self.assertEqual(task.step(f_red2, now=t), "reeling")
        self.assertIsNotNone(task._line_lock.locked_rect)
        self.assertEqual(task.metrics.extra["rapid_taps"], 1)

        # 6. Clear confirmation requires 2 consecutive clean frames before resuming continuous hold!
        t += 0.08
        f_clean = Frame(1366, 768, mock_signals={"taut_red_line": False})
        self.assertEqual(task.step(f_clean, now=t), "reeling")
        self.assertNotIn("mouse_left", self.inp.held_inputs)  # 1/2 clean frames
        t += 0.08
        self.assertEqual(task.step(f_clean, now=t), "reeling")
        self.assertIn("mouse_left", self.inp.held_inputs)  # 2/2 clean frames -> resumed hold!

        # 7. Bottom-right `[Tab]` reappears for 2 consecutive frames -> instant catch completion!
        t += 0.2
        f_tab_back = Frame(1366, 768, mock_signals={"templates": {"fishing_tool_tab.png": 0.91}})
        self.assertEqual(task.step(f_tab_back, now=t), "reeling")  # 1/2 confirm
        t += 0.1
        self.assertEqual(task.step(f_tab_back, now=t), "cooldown")  # 2/2 -> landed!
        self.assertNotIn("mouse_left", self.inp.held_inputs)
        self.assertEqual(task.metrics.extra["catches"], 1)

    def test_orchestrator_one_click_routine_chains_tasks(self) -> None:
        cap = MockScreenCapture()
        wm = MockWindowManager()
        self.cfg.data["tasks"]["farming"].update(
            {"mode": "grid_auto", "grid_cols": 1, "grid_rows": 1, "action_wait_sec": 0.0}
        )
        orch = TaskOrchestrator(
            self.cfg,
            companion_db=self.db,
            window_manager=wm,
            capture=cap,
            input_ctrl=self.inp,
            vision=self.vision,
            use_mock=True,
        )
        # Setup 2-step routine deterministically without spawning background thread race
        orch._routine_queue = ["cooking"]
        orch.routine_total = 2
        orch.routine_step_index = 1
        orch.active_task_name = "farming"
        orch.tasks["farming"].reset()
        orch.safety.start_session()

        # Step 1: farming executes plot 1; clear animation wait; Step 2: farming finishes 'completed' -> auto-switches to 'cooking'!
        orch.step_once()
        orch.tasks["farming"]._next_allowed_ts = 0.0
        status = orch.step_once()
        self.assertEqual(status, BotStatus.RUNNING)
        self.assertEqual(orch.active_task_name, "cooking")
        self.assertEqual(orch.routine_step_index, 2)
        self.assertEqual(orch._routine_queue, [])

    def test_orchestrator_global_auto_eat_when_hungry(self) -> None:
        cap = MockScreenCapture()
        wm = MockWindowManager()
        self.cfg.data["auto_eat"].update(
            {"enabled": True, "food_key": "z", "cooldown_sec": 2.0, "stop_when_out_of_food": True}
        )
        orch = TaskOrchestrator(
            self.cfg,
            companion_db=self.db,
            window_manager=wm,
            capture=cap,
            input_ctrl=self.inp,
            vision=self.vision,
            use_mock=True,
        )
        orch.active_task_name = "beachcombing"
        orch.tasks["beachcombing"].reset()
        orch.safety.start_session()

        # 1. Hungry signal -> presses 'z' and increments auto_eat_count
        cap.enqueue_signals({"hunger_zero": True})
        self.assertEqual(orch.step_once(), BotStatus.RUNNING)
        self.assertEqual(orch.auto_eat_count, 1)
        self.assertEqual(self.inp.history[-1]["target"], "z")

        # 2. During active fishing reeling -> NEVER interrupts reeling!
        orch.active_task_name = "fishing"
        orch.tasks["fishing"].reset()
        orch.tasks["fishing"].state = "reeling"
        orch._last_auto_eat_ts = 0.0
        cap.enqueue_signals({"hunger_zero": True})
        orch.step_once()
        self.assertEqual(orch.auto_eat_count, 1)

        # 3. Empty food slot with stop_when_out_of_food=True -> stops safely!
        orch.active_task_name = "beachcombing"
        orch._last_auto_eat_ts = 0.0
        cap.enqueue_signals({"hunger_zero": True, "templates": {"food_empty.png": 0.92}})
        self.assertEqual(orch.step_once(), BotStatus.IDLE)


if __name__ == "__main__":
    unittest.main()
