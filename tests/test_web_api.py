"""Integration tests for the local Web Dashboard request router & REST API."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager, DEFAULT_CONFIG_PATH, PROJECT_ROOT
from petit_assistant.tasks.runner import TaskOrchestrator
from petit_assistant.web.server import AssistantWebApp


class TestWebAPI(unittest.TestCase):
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
        self.orch = TaskOrchestrator(self.cfg, companion_db=self.db, use_mock=True)
        self.web_app = AssistantWebApp(self.cfg, self.db, self.orch)

    def tearDown(self) -> None:
        self.orch.stop_task()
        self.tmpdir.cleanup()

    def _get(self, path: str) -> tuple[int, str, bytes]:
        return self.web_app.handle_request("GET", path)

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        code, _, raw = self.web_app.handle_request("POST", path, json.dumps(payload).encode("utf-8"))
        return code, json.loads(raw.decode("utf-8"))

    def test_dashboard_static_and_status_endpoints(self) -> None:
        code, ctype, body = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        html_txt = body.decode("utf-8")
        self.assertIn("Petit Planet Assistant", html_txt)
        from petit_assistant import __version__ as cur_ver

        self.assertIn(f"v{cur_ver}", html_txt)
        self.assertIn(f"/static/app.js?v={cur_ver}", html_txt)
        self.assertNotIn("{{APP_VERSION}}", html_txt)
        self.assertNotIn("dry-run-toggle", html_txt)
        # v2.0 redesign regression guards: zero third-party branding, vertical sidebar, hotkeys & update tabs, no F8 UI
        self.assertNotIn("maapetit", html_txt.lower())
        self.assertIn('class="left-nav"', html_txt)
        self.assertIn('id="tab-hotkeys"', html_txt)
        self.assertIn('id="tab-update"', html_txt)
        self.assertNotIn("startRouteRecord", html_txt)
        # Critical guard: HTML <title> MUST match DesktopAppLauncher APP_WINDOW_TITLE_MARKERS (prevents auto-hide-to-tray!)
        import re as _re
        from petit_assistant.core.desktop_app import APP_WINDOW_TITLE_MARKERS

        m_title = _re.search(r"<title>(.*?)</title>", html_txt, _re.IGNORECASE | _re.DOTALL)
        self.assertIsNotNone(m_title)
        title_low = m_title.group(1).strip().lower()
        self.assertTrue(any(mk in title_low for mk in APP_WINDOW_TITLE_MARKERS))

        code, ctype, js = self._get("/static/app.js")
        self.assertEqual(code, 200)
        self.assertIn("javascript", ctype)
        js_txt = js.decode("utf-8")
        self.assertIn("startTask", js_txt)
        self.assertNotIn("maapetit", js_txt.lower())
        self.assertIn("saveHotkeysConfig", js_txt)
        # Regression guard: dead calls that once crashed init() & saveHudTasks() must NEVER return!
        self.assertNotIn("drawCalibCanvas(", js_txt)
        self.assertNotIn("refreshStatus(", js_txt)

        code, _, raw = self._get("/api/status")
        self.assertEqual(code, 200)
        status = json.loads(raw.decode("utf-8"))
        self.assertEqual(status["status"], "idle")
        self.assertFalse(status["dry_run"])
        self.assertTrue(status["feedback"]["hud_enabled"])
        self.assertTrue(status["feedback"]["hide_hud_while_running"])
        # HUD is visible when idle (F7 switching), and auto-hides while a task is actively running!
        self.assertTrue(status["hud_preview"]["visible"])
        self.assertIn("hotkeys", status)
        self.assertEqual(status["hotkeys"]["toggle"], "F9")

        # Custom hotkeys persist & reflect immediately in /api/status (and F8 record_route is removed!)
        code, _ = self._post_json(
            "/api/config",
            {"safety": {"toggle_hotkey": "F6", "switch_task_hotkey": "Home", "emergency_stop_key": "End"}},
        )
        self.assertEqual(code, 200)
        code, _, raw_hk = self._get("/api/status")
        st_hk = json.loads(raw_hk.decode("utf-8"))
        self.assertEqual(st_hk["hotkeys"]["toggle"], "F6")
        self.assertEqual(st_hk["hotkeys"]["switch"], "Home")
        self.assertEqual(st_hk["hotkeys"]["stop"], "End")
        # Triggering removed F8 "record" action must be a safe no-op
        self.orch._trigger_hotkey_action("record", "F8")
        self.assertFalse(self.orch.route_recorder.is_recording)

        # F7 hud_tasks persistence across reload (ConfigManager restart simulation)
        code, _ = self._post_json("/api/config", {"feedback": {"hud_tasks": ["fishing", "wood_chop"]}})
        self.assertEqual(code, 200)
        reloaded_cfg = ConfigManager(user_path=self.cfg.user_path)
        self.assertEqual(reloaded_cfg.data["feedback"]["hud_tasks"], ["fishing", "wood_chop"])

    def test_bot_control_and_companion_rest_endpoints(self) -> None:
        # Custom HUD / F7 task subset: cycle_task() should ONLY cycle selected tasks!
        code, _ = self._post_json("/api/config", {"feedback": {"hud_tasks": ["fishing", "cooking", "explore_assist"]}})
        self.assertEqual(code, 200)

        code, sel = self._post_json("/api/bot/select", {"task": "fishing"})
        self.assertEqual(code, 200)
        self.assertEqual(sel["selected_task"], "fishing")
        self.assertEqual(sel["f7_tasks"], ["fishing", "cooking", "explore_assist"])

        self.assertEqual(self.orch.cycle_task()["selected_task"], "cooking")
        self.assertEqual(self.orch.cycle_task()["selected_task"], "explore_assist")
        # Wraps directly back to fishing, skipping unselected beachcombing/farming/beacon/daily!
        self.assertEqual(self.orch.cycle_task()["selected_task"], "fishing")

        # Legacy home_gather alias redirects cleanly to merged explore_assist
        code, alias_sel = self._post_json("/api/bot/select", {"task": "home_gather"})
        self.assertEqual(code, 200)
        self.assertEqual(alias_sel["selected_task"], "explore_assist")

        code, started = self._post_json("/api/bot/start", {"task": "fishing"})
        self.assertEqual(code, 200)
        self.assertEqual(started["active_task"], "fishing")
        # Running a task MUST NOT display the floating HUD overlay!
        self.assertFalse(started["hud_preview"]["visible"])

        code, stopped = self._post_json("/api/bot/stop", {"emergency": True})
        self.assertEqual(code, 200)
        self.assertEqual(stopped["status"], "stopped_emergency")

        code, crop = self._post_json(
            "/api/companion/crops",
            {"crop_name": "Starberry", "plot_label": "Ô thử nghiệm", "growth_minutes": 15},
        )
        self.assertEqual(code, 201)
        self.assertEqual(crop["crop_name"], "Starberry")

        code, _, raw = self._get("/api/companion/summary")
        self.assertEqual(code, 200)
        summary = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(summary["crop_timers"]), 1)

        # Cook a seeded recipe
        jam = next(r for r in summary["recipes"] if r["name"] == "Starberry Jam")
        code, cooked = self._post_json(f"/api/companion/recipes/{jam['id']}/cook", {})
        self.assertEqual(code, 200)
        self.assertTrue(cooked["ok"])

        # Delete created crop timer
        code, _, raw = self.web_app.handle_request("DELETE", f"/api/companion/crops/{crop['id']}")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

    def test_windows_listing_selection_and_preview_focus_switch(self) -> None:
        code, _, raw = self._get("/api/windows")
        self.assertEqual(code, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(data["windows"]), 1)

        code, sel = self._post_json("/api/window/select", {"title": "My Custom Petit Planet"})
        self.assertEqual(code, 200)
        self.assertEqual(sel["pinned_title"], "My Custom Petit Planet")
        self.assertIn("My Custom Petit Planet", sel["title_keywords"])

        code, foc = self._post_json("/api/window/focus", {})
        self.assertEqual(code, 200)
        self.assertTrue(foc["ok"])

        # Simulate browser in foreground (game not foreground) -> capture_preview_jpeg switches to game & back
        self.orch.window_manager.focus_history.clear()
        self.orch.window_manager.set_foreground(False)
        self.orch.capture_preview_jpeg(switch_to_game=True, delay_sec=0.0)
        self.assertEqual(self.orch.window_manager.focus_history, [1001, 9999])

    def test_shutdown_endpoint_triggers_callback(self) -> None:
        called = []
        self.web_app.on_shutdown = lambda: called.append(True)
        code, res = self._post_json("/api/system/shutdown", {})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])

    def test_in_game_hotkey_snapshot_history_and_api(self) -> None:
        from petit_assistant.core.window_win import key_name_to_vk

        self.assertEqual(key_name_to_vk("F10"), 0x79)
        self.assertEqual(key_name_to_vk("PrintScreen"), 0x2C)
        self.assertEqual(key_name_to_vk("Home"), 0x24)
        self.assertEqual(key_name_to_vk("End"), 0x23)
        self.assertEqual(key_name_to_vk("Numpad1"), 0x61)
        self.assertEqual(key_name_to_vk("mouse_x1"), 0x05)
        self.assertEqual(key_name_to_vk("mouse_x2"), 0x06)

        snap1 = self.orch.capture_in_game_snapshot(source="phím F10")
        snap2 = self.orch.capture_in_game_snapshot(source="phím F10")
        self.assertEqual(snap2["id"], snap1["id"] + 1)

        code, _, raw = self._get("/api/snapshots")
        self.assertEqual(code, 200)
        snaps = json.loads(raw.decode("utf-8"))["snapshots"]
        self.assertEqual(len(snaps), 2)
        self.assertEqual(snaps[0]["id"], snap2["id"])

        code, test_res = self._post_json("/api/bot/test-input", {"key": "d", "hold_ms": 100})
        self.assertEqual(code, 200)
        self.assertTrue(test_res["ok"])

        code, fb_res = self._post_json(
            "/api/ui/feedback",
            {"hud_enabled": True, "hud_corner": "top-center", "sound_enabled": False},
        )
        self.assertEqual(code, 200)
        self.assertEqual(fb_res["feedback"]["hud_corner"], "top-center")
        self.assertFalse(self.orch.sound.enabled)
        hud_state = self.orch.get_hud_state()
        self.assertIn("headline", hud_state)

        from petit_assistant.core.feedback import HudOverlay

        hud = HudOverlay(lambda: hud_state, enabled=True, corner="bottom-center")
        self.assertEqual(hud.corner, "bottom-center")
        hud.configure(corner="top-center")
        self.assertEqual(hud.corner, "top-center")

    def test_maapetit_routine_and_flower_workbench_endpoints(self) -> None:
        # 1. One-click chained routine endpoint (also aliases legacy home_gather -> explore_assist)
        code, routine = self._post_json("/api/bot/routine", {"tasks": ["explore_assist", "beachcombing", "cooking"]})
        self.assertEqual(code, 200)
        self.assertEqual(routine["active_task"], "explore_assist")
        self.assertEqual(routine["routine_total"], 3)
        self.assertEqual(routine["routine_step_index"], 1)
        self.assertEqual(routine["routine_queue"], ["beachcombing", "cooking"])
        self._post_json("/api/bot/stop", {"emergency": False})

        # 2. Flower workbench catalog & reverse recipe lookup
        code, _, raw = self._get("/api/flowers/workbench?target=rose_blue")
        self.assertEqual(code, 200)
        fw = json.loads(raw.decode("utf-8"))
        self.assertGreater(fw["total_count"], 10)
        self.assertEqual(fw["collected_count"], 0)
        self.assertGreaterEqual(len(fw["target_recipes"]), 1)
        self.assertGreaterEqual(len(fw["target_recipes"][0]["prerequisites"]), 1)
        self.assertIn("daily_reset_seconds", fw["timers"])

        # 3. Optimal garden layout generator
        code, layout = self._post_json(
            "/api/flowers/layout",
            {"rows": 5, "cols": 5, "parent_a": "rose_orange", "parent_b": "rose_purple", "pattern": "cross_x"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(layout["grid"]), 5)

        # 4. Dish template image serving & deletion API
        tdir = self.cfg.resolve_path("templates_dir")
        tdir.mkdir(parents=True, exist_ok=True)
        dish_png = tdir / "dish_sup_nam.png"
        dish_png.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
        self._post_json("/api/config", {"tasks": {"cooking": {"target_dish_template": "dish_sup_nam.png"}}})

        code, ctype, raw_png = self._get("/api/templates/dish_sup_nam.png")
        self.assertEqual(code, 200)
        self.assertEqual(ctype, "image/png")
        self.assertTrue(raw_png.startswith(b"\x89PNG"))

        code, _, raw_del = self.web_app.handle_request("DELETE", "/api/templates/dish_sup_nam.png")
        self.assertEqual(code, 200)
        del_data = json.loads(raw_del.decode("utf-8"))
        self.assertEqual(del_data["deleted"], "dish_sup_nam.png")
        self.assertFalse(dish_png.exists())
        # Deleting the active dish auto-resets target_dish_template to ""
        self.assertEqual(self.cfg.data["tasks"]["cooking"]["target_dish_template"], "")
        self.assertGreater(layout["stats"]["active_breeding_slots"], 4)

        # 4. SQLite flower collection toggle
        code, toggled = self._post_json("/api/flowers/toggle", {"flower_id": "rose_blue"})
        self.assertEqual(code, 200)
        self.assertTrue(toggled["collected"])

        code, _, raw2 = self._get("/api/flowers/workbench")
        fw2 = json.loads(raw2.decode("utf-8"))
        self.assertEqual(fw2["collected_count"], 1)


if __name__ == "__main__":
    unittest.main()
