"""Tests for self-learning Adaptive AI (Ultra-Fast Cooking + Smart Auto-Eat) and API endpoints."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager
from petit_assistant.core.adaptive_ai import AdaptiveAIStore, AutoEatAdaptiveAI, CookingAdaptiveAI
from petit_assistant.core.input_ctrl import MockInputController
from petit_assistant.core.models import Frame, Rect
from petit_assistant.core.vision import VisionEngine
from petit_assistant.tasks.cooking import CookingTask
from petit_assistant.tasks.runner import TaskOrchestrator
from petit_assistant.web.server import AssistantWebApp


class AdaptiveAITests(unittest.TestCase):
    def _make_env(self) -> tuple[Path, ConfigManager, VisionEngine, MockInputController, AdaptiveAIStore]:
        tmp = Path(tempfile.mkdtemp(prefix="pp_adaptive_ai_"))
        cfg = ConfigManager(user_path=tmp / "user_config.json")
        vis = VisionEngine(templates_dir=tmp / "templates", maafw_enabled=False)
        inp = MockInputController(dry_run=True, min_interval_ms=0, jitter_ms=0)
        ai = AdaptiveAIStore(storage_path=tmp / "adaptive_ai.json")
        return tmp, cfg, vis, inp, ai

    def test_cooking_ai_learns_prototypes_timings_and_persists(self) -> None:
        tmp, _, _, _, store = self._make_env()
        cai = store.cooking

        kitchen_sig = [0.65] * 12 + [0.40, 0.40, 0.45, 0.55] + [0.85, 0.90, 0.10, 0.10, 0.02, 0.15, 0.12, 0.05]
        cutscene_sig = [0.35] * 12 + [0.25, 0.30, 0.35, 0.25] + [0.02, 0.20, 0.55, 0.40, 0.01, 0.25, 0.10, 0.04]
        showcase_sig = [0.78] * 12 + [0.65, 0.60, 0.55, 0.60] + [0.01, 0.45, 0.08, 0.15, 0.05, 0.12, 0.15, 0.08]
        reward_sig = [0.28] * 12 + [0.20, 0.22, 0.20, 0.22] + [0.00, 0.15, 0.12, 0.06, 0.18, 0.72, 0.78, 0.12]

        f_k = Frame(1280, 720, mock_signals={"ai_cook_signature": kitchen_sig})
        f_c = Frame(1280, 720, mock_signals={"ai_cook_signature": cutscene_sig})
        f_s = Frame(1280, 720, mock_signals={"ai_cook_signature": showcase_sig})
        f_r = Frame(1280, 720, mock_signals={"ai_cook_signature": reward_sig})

        self.assertTrue(cai.observe_state("kitchen_ready", f_k))
        self.assertTrue(cai.observe_state("cutscene", f_c))
        self.assertTrue(cai.observe_state("showcase", f_s))
        self.assertTrue(cai.observe_state("reward", f_r))
        cai.record_cook_button_rect(f_k, Rect(960, 610, 168, 41))

        self.assertEqual(cai.classify_frame(f_k)[0], "kitchen_ready")
        self.assertEqual(cai.classify_frame(f_c)[0], "cutscene")
        self.assertEqual(cai.classify_frame(f_s)[0], "showcase")
        self.assertEqual(cai.classify_frame(f_r)[0], "reward")

        departed, div = cai.has_left_kitchen(f_c)
        self.assertTrue(departed)
        self.assertGreater(div, 0.15)
        self.assertFalse(cai.has_left_kitchen(f_k)[0])

        # Record improving dish cycles -> avg speeds up & time_saved_pct > 0
        cai.record_cycle_timing(total_cycle_sec=4.2, esc_delay_sec=0.30, reward_fade_sec=0.14, esc_retries=1, showcase_pulses=4)
        cai.record_cycle_timing(total_cycle_sec=2.1, esc_delay_sec=0.22, reward_fade_sec=0.12, esc_retries=1, showcase_pulses=3)
        cai.record_cycle_timing(total_cycle_sec=1.9, esc_delay_sec=0.20, reward_fade_sec=0.11, esc_retries=1, showcase_pulses=2)
        self.assertEqual(cai.dishes_learned, 3)
        self.assertGreater(cai.time_saved_pct(), 10.0)
        self.assertLess(cai.learned_esc_delay_sec, 0.30)

        # Persist to disk and reload cleanly
        self.assertTrue(store.save(force=True))
        reloaded = AdaptiveAIStore(storage_path=tmp / "adaptive_ai.json")
        self.assertEqual(reloaded.cooking.dishes_learned, 3)
        self.assertIsNotNone(reloaded.cooking.learned_btn_norm_rect)
        self.assertEqual(reloaded.cooking.classify_frame(f_s)[0], "showcase")

    def test_cooking_task_ai_stage2_rapid_esc_and_reward_fade_guard(self) -> None:
        _, cfg, vis, inp, store = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "open_kitchen_with_f": False,
                        "target_count": 2,
                        "fast_skip_showcase": True,
                        "ai_adaptive_enabled": True,
                        "stage2_rapid_esc": True,
                    }
                }
            }
        )
        # Pre-seed kitchen & cutscene signatures so AI skips cutscene immediately at learned_esc_delay_sec
        kitchen_sig = [0.65] * 12 + [0.40] * 4 + [0.85, 0.90, 0.10, 0.10, 0.02, 0.15, 0.12, 0.05]
        cutscene_sig = [0.30] * 12 + [0.25] * 4 + [0.00, 0.20, 0.55, 0.40, 0.01, 0.25, 0.10, 0.04]
        store.cooking.observe_state("kitchen_ready", Frame(1280, 720, mock_signals={"ai_cook_signature": kitchen_sig}))
        store.cooking.observe_state("cutscene", Frame(1280, 720, mock_signals={"ai_cook_signature": cutscene_sig}))
        store.cooking.learned_esc_delay_sec = 0.20

        logs: list[str] = []
        task = CookingTask(cfg, vis, inp, lambda lv, t, m: logs.append(m), adaptive_ai=store)
        task.reset()

        # 1. Kitchen ready -> clicks Cook -> waiting_anim
        f_btn = Frame(1280, 720, mock_signals={"pixel_cook_btn": {"rect": [960, 610, 168, 41]}, "ai_cook_signature": kitchen_sig})
        self.assertEqual(task.step(f_btn, now=100.0), "waiting_anim")

        # 2. Cutscene starts at +0.22s (NO explicit Esc template needed!) -> AI classifies cutscene & presses Esc immediately!
        f_cut = Frame(1280, 720, mock_signals={"ai_cook_signature": cutscene_sig})
        self.assertEqual(task.step(f_cut, now=100.22), "pressing_esc")
        self.assertEqual(inp.history[-1]["action"], "press")
        self.assertEqual(inp.history[-1]["target"], "escape")

        # 3. Stage 2 Showcase -> rapid Esc pulses every ~65ms (when opt-in `stage2_rapid_esc=True`)!
        f_show = Frame(1280, 720, mock_signals={"showcase_screen": True, "ai_cook_signature": [0.80] * 16 + [0.0] * 8})
        before_esc = len([h for h in inp.history if h["action"] == "press" and h["target"] == "escape"])
        self.assertEqual(task.step(f_show, now=100.38), "pressing_esc")
        self.assertEqual(task.step(f_show, now=100.47), "pressing_esc")
        after_esc = len([h for h in inp.history if h["action"] == "press" and h["target"] == "escape"])
        self.assertEqual(after_esc, before_esc + 2)
        self.assertGreaterEqual(len(store.cooking.showcase_clusters), 1)

        # 4. Stage 3 Reward Title starts fading in -> MUST PAUSE rapid Esc (0 extra Esc presses!)
        f_rw_fade = Frame(1280, 720, mock_signals={"pixel_cook_reward_title": True})
        esc_before_fade = len([h for h in inp.history if h["action"] == "press" and h["target"] == "escape"])
        self.assertEqual(task.step(f_rw_fade, now=100.52), "pressing_esc")
        self.assertEqual(len([h for h in inp.history if h["action"] == "press" and h["target"] == "escape"]), esc_before_fade)
        # Once learned_reward_fade_sec elapses -> jumps cleanly to confirming!
        self.assertEqual(task.step(f_rw_fade, now=100.70), "confirming")

        # 5. Confirming dismisses reward -> Dish #1 counted & learned in AI store!
        self.assertEqual(task.step(Frame(1280, 720), now=100.74), "cooldown")
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)
        self.assertEqual(store.cooking.dishes_learned, 1)

        # 6. Zero-wait return: as soon as kitchen button reappears at +0.06s -> jumps STRAIGHT back to clicking_cook!
        self.assertEqual(task.step(f_btn, now=100.80), "clicking_cook")

    def test_post_esc_cooked_products_screen_zero_delay_instant_click(self) -> None:
        _, cfg, vis, inp, store = self._make_env()
        cfg.save_user_overrides(
            {
                "tasks": {
                    "cooking": {
                        "mode": "petit_loop",
                        "open_kitchen_with_f": False,
                        "target_count": 2,
                        "fast_skip_showcase": True,
                        "ai_adaptive_enabled": True,
                        "stage2_rapid_esc": True,
                    }
                }
            }
        )
        logs: list[str] = []
        task = CookingTask(cfg, vis, inp, lambda lv, t, m: logs.append(m), adaptive_ai=store)
        task.reset()

        # 1. Start cooking -> Esc prompt -> presses Esc immediately
        f_btn = Frame(1280, 720, mock_signals={"pixel_cook_btn": {"rect": [960, 610, 168, 41]}})
        self.assertEqual(task.step(f_btn, now=200.0), "waiting_anim")
        f_esc = Frame(1280, 720, mock_signals={"pixel_cook_esc": True})
        self.assertEqual(task.step(f_esc, now=200.12), "pressing_esc")
        self.assertEqual(inp.history[-1]["target"], "escape")

        # 2. Immediately on the very next frame (+0.02s!) after Esc, the Cooked Products display screen appears ->
        # MUST click IMMEDIATELY on this exact tick (ZERO delay, straight to cooldown, dish #1 counted!)
        prod_sig = [0.26] * 12 + [0.35, 0.35, 0.30, 0.30] + [0.00, 0.14, 0.10, 0.05, 0.04, 0.70, 0.76, 0.14]
        f_prod = Frame(1280, 720, mock_signals={"pixel_cook_products": True, "ai_cook_signature": prod_sig})
        clicks_before = len([h for h in inp.history if h["action"] == "click_at"])
        self.assertEqual(task.step(f_prod, now=200.14), "cooldown")
        clicks_after = len([h for h in inp.history if h["action"] == "click_at"])
        self.assertEqual(clicks_after, clicks_before + 1)
        self.assertEqual(task.metrics.extra["dishes_cooked"], 1)
        self.assertIn("products_screen", store.cooking.prototypes)

        # 3. Kitchen returns at +0.04s -> IMMEDIATELY ready to cook Dish #2!
        self.assertEqual(task.step(f_btn, now=200.18), "clicking_cook")

        # 4. Geometry guard: upper-screen or square dish rects MUST NOT pollute `learned_btn_norm_rect`!
        fresh = CookingAdaptiveAI()
        fresh.record_cook_button_rect(f_btn, Rect(220, 180, 72, 72))  # Dish card in upper half -> rejected!
        self.assertIsNone(fresh.learned_btn_norm_rect)
        fresh.record_cook_button_rect(f_btn, Rect(960, 610, 168, 41))  # Valid bottom-half pill -> accepted!
        self.assertIsNotNone(fresh.learned_btn_norm_rect)
        self.assertIsNotNone(fresh.learned_button_search_roi(f_btn))

    def test_auto_eat_ai_learns_from_manual_and_auto_eating(self) -> None:
        tmp, _, _, _, store = self._make_env()
        eai = store.auto_eat

        equipped_vec = [0.42, 0.08, 0.25, 0.55, 0.62, 0.60]
        empty_vec = [0.00, 0.19, 0.78, 0.08, 0.34, 0.50]

        # 1. Player eats MANUALLY when stamina is at 24% -> AI observes stamina jump to 68% and learns threshold + gain!
        eai.observe_frame(
            task_name="fishing",
            features={"stamina_ratio": 0.24, "slot_vec": equipped_vec, "has_valid_hud": True},
            is_hungry=False,
            pixel_empty_slot=False,
            manual_food_key_pressed=False,
            now=10.0,
        )
        ev = eai.observe_frame(
            task_name="fishing",
            features={"stamina_ratio": 0.68, "slot_vec": equipped_vec, "has_valid_hud": True},
            is_hungry=False,
            pixel_empty_slot=False,
            manual_food_key_pressed=True,
            now=11.0,
        )
        self.assertEqual(ev["event"], "manual_eat_learned")
        self.assertEqual(eai.manual_eats_learned, 1)
        self.assertGreater(eai.learned_proactive_threshold, 0.16)
        self.assertIsNotNone(eai.equipped_slot_proto)

        # 2. Proactive eat now triggers when stamina drops below learned threshold!
        should_eat, why = eai.should_proactive_eat({"stamina_ratio": 0.15}, enabled=True)
        self.assertTrue(should_eat)
        self.assertIn("AI tự học", why)

        # 3. Bot performs auto-eat -> hunger clears after 1.1s -> AI verifies success & optimizes cooldown!
        eai.begin_auto_eat(
            task_name="wood_chop",
            features={"stamina_ratio": 0.05, "slot_vec": equipped_vec},
            is_hungry=True,
            now=40.0,
        )
        ev2 = eai.observe_frame(
            task_name="wood_chop",
            features={"stamina_ratio": 0.52, "slot_vec": equipped_vec, "has_valid_hud": True},
            is_hungry=False,
            pixel_empty_slot=False,
            now=41.1,
        )
        self.assertEqual(ev2["event"], "auto_eat_verified")
        self.assertEqual(eai.auto_eats_learned, 1)
        self.assertEqual(eai.success_rate_pct(), 100.0)
        self.assertGreater(eai.avg_eat_interval_sec, 0.0)

        # 4. Failed eat (still hungry after 3.3s with non-empty slot) -> AI automatically raises food_hold_ms!
        old_hold = eai.learned_food_hold_ms
        eai.begin_auto_eat(
            task_name="wood_chop",
            features={"stamina_ratio": 0.0, "slot_vec": equipped_vec},
            is_hungry=True,
            now=80.0,
        )
        ev3 = eai.observe_frame(
            task_name="wood_chop",
            features={"stamina_ratio": 0.0, "slot_vec": equipped_vec, "has_valid_hud": True},
            is_hungry=True,
            pixel_empty_slot=False,
            now=83.4,
        )
        self.assertEqual(ev3["event"], "auto_eat_failed")
        self.assertGreater(eai.learned_food_hold_ms, old_hold)

        # 5. Empty food slot learning distinguishes empty vs equipped
        eai.observe_frame(
            task_name="wood_chop",
            features={"stamina_ratio": 0.0, "slot_vec": empty_vec, "has_valid_hud": True},
            is_hungry=True,
            pixel_empty_slot=True,
            now=90.0,
        )
        self.assertTrue(eai.is_slot_empty_learned(empty_vec)[0])
        self.assertFalse(eai.is_slot_empty_learned(equipped_vec)[0])

        # 6. Persistence across restart
        store.save(force=True)
        reloaded = AdaptiveAIStore(storage_path=tmp / "adaptive_ai.json")
        self.assertEqual(reloaded.auto_eat.manual_eats_learned, 1)
        self.assertEqual(reloaded.auto_eat.auto_eats_learned, 1)
        self.assertEqual(reloaded.auto_eat.learned_food_hold_ms, eai.learned_food_hold_ms)

    def test_orchestrator_auto_eat_learning_and_web_api_endpoints(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="pp_ai_api_"))
        cfg = ConfigManager(user_path=tmp / "user_config.json")
        db = CompanionDB(tmp / "companion.db")
        orch = TaskOrchestrator(cfg, companion_db=db, use_mock=True)
        app = AssistantWebApp(cfg, db, orch)

        # Proactive stamina eat triggers automatically via orchestrator
        f_low = Frame(1280, 720, mock_signals={"stamina_ratio": 0.10, "food_slot_vec": [0.40, 0.08, 0.25, 0.55, 0.62, 0.60]})
        res = orch._check_and_auto_eat(f_low, "fishing")
        self.assertEqual(res, "ate")
        self.assertEqual(orch.auto_eat_count, 1)

        # Status API includes adaptive_ai telemetry
        code, _, raw_status = app.handle_request("GET", "/api/status")
        self.assertEqual(code, 200)
        status_json = json.loads(raw_status.decode("utf-8"))
        self.assertIn("adaptive_ai", status_json)
        self.assertIn("cooking", status_json["adaptive_ai"])
        self.assertIn("auto_eat", status_json["adaptive_ai"])

        # GET /api/ai/learning
        code2, _, raw_ai = app.handle_request("GET", "/api/ai/learning")
        self.assertEqual(code2, 200)
        ai_json = json.loads(raw_ai.decode("utf-8"))
        self.assertTrue(ai_json["ok"])

        # Seed cooking count & test POST /api/ai/reset
        orch.adaptive_ai.cooking.dishes_learned = 5
        code3, _, raw_reset = app.handle_request("POST", "/api/ai/reset", json.dumps({"scope": "cooking"}).encode("utf-8"))
        self.assertEqual(code3, 200)
        reset_json = json.loads(raw_reset.decode("utf-8"))
        self.assertEqual(reset_json["adaptive_ai"]["cooking"]["dishes_learned"], 0)

    def test_real_bgr_adaptive_ai_fast_button_signature_and_eat_features(self) -> None:
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            self.skipTest("OpenCV/NumPy required for synthetic BGR Adaptive AI tests")

        from petit_assistant.core.pixel_cv import detect_cook_reward_title_pixel

        # 1. Synthetic kitchen frame with golden Nấu Ăn button at (960, 610, 168, 41)
        img_k = np.full((720, 1280, 3), (45, 50, 58), dtype=np.uint8)
        img_k[610:651, 960:1128] = (45, 195, 245)  # Warm golden-amber BGR
        cv2.putText(img_k, "NAU AN", (982, 638), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2)
        f_k = Frame(1280, 720, image=img_k)

        cai = CookingAdaptiveAI()
        cai.record_cook_button_rect(f_k, Rect(960, 610, 168, 41))
        fast_hit = cai.fast_check_learned_cook_button(f_k)
        self.assertIsNotNone(fast_hit)
        assert fast_hit is not None
        self.assertTrue(fast_hit.found)
        self.assertEqual(fast_hit.source, "adaptive_ai_fast_btn")
        self.assertEqual(cai.fast_hits, 1)

        # Grayed-out button (empty ingredients) MUST be rejected by fast_check_learned_cook_button!
        img_gray = img_k.copy()
        img_gray[610:651, 960:1128] = (120, 120, 120)
        self.assertIsNone(cai.fast_check_learned_cook_button(Frame(1280, 720, image=img_gray)))

        # Real signature extraction & kitchen departure check
        self.assertTrue(cai.observe_state("kitchen_ready", f_k))
        img_cut = np.full((720, 1280, 3), (18, 22, 32), dtype=np.uint8)
        f_cut = Frame(1280, 720, image=img_cut)
        self.assertTrue(cai.has_left_kitchen(f_cut)[0])

        # 2. Synthetic reward title fade-in detection (<0.15ms)
        img_rw = np.full((720, 1280, 3), (35, 35, 42), dtype=np.uint8)
        cv2.rectangle(img_rw, (540, 150), (740, 182), (48, 198, 242), -1)
        rw_title = detect_cook_reward_title_pixel(img_rw)
        self.assertTrue(rw_title.found)

        # 2b. Synthetic post-Esc Cooked Products display screen (dimmed scrim + colorful dish cards +
        # bottom cream continue prompt, NO gold top title needed!) -> detected in <0.35ms!
        from petit_assistant.core.pixel_cv import detect_cook_products_screen_pixel

        img_prod = np.full((720, 1280, 3), (48, 56, 60), dtype=np.uint8)  # Dimmed olive-charcoal scrim
        # Bright cooked dish product cards in center
        cv2.rectangle(img_prod, (420, 270), (580, 440), (70, 185, 245), -1)
        cv2.rectangle(img_prod, (660, 270), (820, 440), (85, 215, 130), -1)
        # Bottom-center Vietnamese prompt `"Nhan vao man hinh de tiep tuc"` in bright cream
        cv2.putText(img_prod, "Nhan vao man hinh de tiep tuc", (450, 655), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (205, 224, 226), 2)
        prod_hit = detect_cook_products_screen_pixel(img_prod)
        self.assertTrue(prod_hit.found)
        self.assertGreater(prod_hit.confidence, 0.70)
        # Plain bright kitchen screen MUST NOT trigger products screen detector
        self.assertFalse(detect_cook_products_screen_pixel(img_k).found)
        # Even a dark-framed kitchen with a bright golden Nấu Ăn button MUST NOT trigger products screen detector!
        img_dark_kitchen = img_prod.copy()
        img_dark_kitchen[610:651, 960:1128] = (45, 195, 245)
        cv2.putText(img_dark_kitchen, "NAU AN", (982, 638), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2)
        self.assertFalse(detect_cook_products_screen_pixel(img_dark_kitchen).found)

        # 2c. Video-calibrated checks (v2.0.7):
        from petit_assistant.core.pixel_cv import (
            detect_cook_button_pixel,
            detect_cook_esc_pixel,
            detect_cook_reward_pixel,
        )

        # (i) Pastel lemon-cream "Nấu Ăn" button in bottom cooking bar (MAX=5 state in real game video!)
        img_pastel = np.full((720, 1280, 3), (75, 68, 82), dtype=np.uint8)
        img_pastel[612:654, 1020:1196] = (178, 224, 226)  # Pastel lemon-cream BGR (S~53, V~226, R-B=48)
        cv2.putText(img_pastel, "Nau An", (1055, 640), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (55, 58, 62), 2)
        pastel_hit = detect_cook_button_pixel(img_pastel)
        self.assertTrue(pastel_hit.found)
        self.assertTrue(CookingTask._is_cook_button_active(Frame(1280, 720, image=img_pastel), pastel_hit.rect))

        # (ii) Night-sky / dark-tree "[Esc] Bỏ Qua ⏭" top-right prompt (dark trees behind dark Esc badge!)
        img_night_esc = np.full((720, 1280, 3), (38, 26, 36), dtype=np.uint8)
        cv2.putText(img_night_esc, "Esc  Bo Qua >>", (1075, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.68, (242, 244, 246), 2)
        night_esc_hit = detect_cook_esc_pixel(img_night_esc)
        self.assertTrue(night_esc_hit.found)

        # (iii) Snowy-floor "Nhận Vật Phẩm" screen (dark top vignette + BRIGHT snow bottom V~185!)
        img_snow_rw = np.zeros((720, 1280, 3), dtype=np.uint8)
        img_snow_rw[:240, :] = (72, 54, 42)     # Dark navy top vignette
        img_snow_rw[240:, :] = (188, 178, 168)  # Bright frosted snowy lower half (V~188!)
        # Golden gift icon + "Nhan Vat Pham" at top-center
        cv2.putText(img_snow_rw, "* Nhan Vat Pham *", (510, 165), cv2.FONT_HERSHEY_SIMPLEX, 0.90, (75, 205, 245), 2)
        # 5 cooked dish circles in middle
        for cx in (420, 530, 640, 750, 860):
            cv2.circle(img_snow_rw, (cx, 355), 38, (230, 190, 95), -1)
        # Crisp bright white bottom prompt over bright snow
        cv2.putText(img_snow_rw, "Nhan vao man hinh de tiep tuc", (455, 650), cv2.FONT_HERSHEY_SIMPLEX, 0.80, (250, 250, 252), 2)
        self.assertTrue(detect_cook_reward_pixel(img_snow_rw).found)
        self.assertTrue(detect_cook_products_screen_pixel(img_snow_rw).found)

        # 3. Synthetic stamina bar (50% green fill) + colorful food slot extraction
        img_hud = np.full((720, 1280, 3), (50, 55, 60), dtype=np.uint8)
        # Stamina bar ROI: x=25..332, y=28..86 -> fill left half with vivid green
        img_hud[44:62, 26:180] = (60, 220, 80)
        # Food slot ROI: x=1056..1132, y=547..608 -> colorful orange dish icon
        img_hud[555:600, 1064:1124] = (40, 160, 240)
        feats = AutoEatAdaptiveAI.extract_eat_features(Frame(1280, 720, image=img_hud))
        self.assertIsNotNone(feats["stamina_ratio"])
        self.assertGreater(feats["stamina_ratio"], 0.35)
        self.assertLess(feats["stamina_ratio"], 0.65)
        self.assertIsNotNone(feats["slot_vec"])
        self.assertGreater(feats["slot_vec"][0], 0.30)


if __name__ == "__main__":
    unittest.main()
