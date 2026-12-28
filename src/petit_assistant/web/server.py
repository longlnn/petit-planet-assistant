"""Local HTTP server (stdlib ThreadingHTTPServer) serving Dashboard UI + REST API."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .. import __version__ as APP_VERSION
from ..calibrate.tool import RECOMMENDED_TEMPLATES, sanitize_template_filename, save_template_crop
from ..companion.db import CompanionDB
from ..companion.flowers import (
    BREEDING_RECIPES,
    FLOWER_CATALOG,
    compute_live_timers,
    find_recipes_for,
    generate_optimal_layout,
)
from ..companion.workbenches import (
    get_workbench_catalog,
    search_recipes_by_ingredients,
    solve_compost_npk,
)
from ..config import BUNDLE_ROOT, IS_FROZEN, ConfigManager, seed_builtin_templates
from ..core.music_engine import (
    BUILTIN_SONGS,
    DEFAULT_PETIT_KEYS,
    GUITAR_CHORD_SLOTS,
    RECORDER_NOTE_SLOTS,
    parse_chord_sheet,
    search_chords_online,
)
from ..core.updater import AppUpdater
from ..tasks.runner import TaskOrchestrator

STATIC_DIR = (BUNDLE_ROOT / "web" / "static") if IS_FROZEN else (Path(__file__).resolve().parent / "static")


class AssistantWebApp:
    """Holds shared app state, pure request dispatcher, and ThreadingHTTPServer builder."""

    def __init__(
        self,
        config_manager: ConfigManager,
        db: CompanionDB,
        orchestrator: TaskOrchestrator,
        on_shutdown: Callable[[], None] | None = None,
        on_hide_to_tray: Callable[[], None] | None = None,
        hud: Any = None,
        updater: AppUpdater | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.db = db
        self.orchestrator = orchestrator
        self.on_shutdown = on_shutdown
        self.on_hide_to_tray = on_hide_to_tray
        self.hud = hud
        self.updater = updater if updater is not None else AppUpdater(on_request_shutdown=on_shutdown)

    @staticmethod
    def _json_default(obj: Any) -> Any:
        if hasattr(obj, "item") and callable(obj.item):
            return obj.item()
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

    @staticmethod
    def _json_resp(payload: Any, status: int = HTTPStatus.OK) -> tuple[int, str, bytes]:
        return (
            int(status),
            "application/json; charset=utf-8",
            json.dumps(payload, ensure_ascii=False, default=AssistantWebApp._json_default).encode("utf-8"),
        )

    def _serve_static(self, rel_path: str) -> tuple[int, str, bytes]:
        target = (STATIC_DIR / rel_path.lstrip("/")).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            return self._json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
            html_txt = target.read_text(encoding="utf-8")
            ver_tag = f"v{APP_VERSION}" if not str(APP_VERSION).startswith("v") else str(APP_VERSION)
            html_txt = html_txt.replace("{{APP_VERSION}}", ver_tag)
            html_txt = html_txt.replace('href="/static/styles.css"', f'href="/static/styles.css?v={APP_VERSION}"')
            html_txt = html_txt.replace('src="/static/app.js"', f'src="/static/app.js?v={APP_VERSION}"')
            return int(HTTPStatus.OK), ctype, html_txt.encode("utf-8")
        return int(HTTPStatus.OK), (ctype or "application/octet-stream"), target.read_bytes()

    def handle_request(self, method: str, raw_path: str, raw_body: bytes = b"") -> tuple[int, str, bytes]:
        parsed = urlparse(raw_path)
        path = parsed.path
        query = parse_qs(parsed.query)
        m = method.upper()
        try:
            if m == "GET":
                return self._handle_get(path, query)
            if m == "POST":
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                return self._handle_post(path, body)
            if m == "DELETE":
                return self._handle_delete(path, query)
            return self._json_resp({"error": "Method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)
        except ValueError as exc:
            return self._json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            return self._json_resp({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_get(self, path: str, query: dict[str, list[str]] | None = None) -> tuple[int, str, bytes]:
        q = query or {}
        if path == "/" or path == "/index.html":
            return self._serve_static("index.html")
        if path.startswith("/static/"):
            return self._serve_static(path[len("/static/"):])
        if path == "/api/status":
            return self._json_resp(self.orchestrator.get_status())
        if path == "/api/windows":
            wins = self.orchestrator.window_manager.list_visible_windows()
            matched = self.orchestrator.window_manager.find_game_window()
            return self._json_resp(
                {
                    "matched_hwnd": matched.hwnd if matched else None,
                    "windows": [
                        {
                            "hwnd": w.hwnd,
                            "title": w.title,
                            "width": w.client_rect.width,
                            "height": w.client_rect.height,
                            "is_foreground": w.is_foreground,
                        }
                        for w in wins
                    ],
                }
            )
        if path == "/api/config":
            return self._json_resp(
                {
                    "config": self.config_manager.data,
                    "recommended_templates": RECOMMENDED_TEMPLATES,
                    "installed_templates": self.orchestrator.vision.list_templates(),
                }
            )
        if path == "/api/companion/summary":
            summary = self.db.get_summary()
            summary["timers"] = compute_live_timers()
            return self._json_resp(summary)
        if path == "/api/flowers/workbench":
            coll = self.db.list_flower_collection()
            catalog = [dict(f, collected=bool(coll.get(f["id"], False))) for f in FLOWER_CATALOG]
            families = sorted({f["family"] for f in FLOWER_CATALOG})
            target_id = (q.get("target", [""])[0] or "").strip()
            return self._json_resp(
                {
                    "catalog": catalog,
                    "families": families,
                    "recipes": BREEDING_RECIPES,
                    "target_recipes": find_recipes_for(target_id) if target_id else [],
                    "collected_count": sum(1 for f in catalog if f["collected"]),
                    "total_count": len(catalog),
                    "timers": compute_live_timers(),
                }
            )
        if path == "/api/workbenches/catalog":
            return self._json_resp(get_workbench_catalog())
        if path == "/api/update/status":
            return self._json_resp(self.updater.get_status())
        if path == "/api/ai/learning":
            return self._json_resp({"ok": True, "adaptive_ai": self.orchestrator.adaptive_ai.get_summary()})
        if path == "/api/pixel/diagnostics":
            switch_flag = (q.get("switch", ["0"])[0] or "0") in ("1", "true", "yes")
            return self._json_resp(self.orchestrator.run_pixel_diagnostics_now(switch_to_game=switch_flag))
        if path == "/api/snapshots":
            return self._json_resp({"snapshots": self.orchestrator.list_snapshots()})
        if path.startswith("/api/templates/"):
            raw_name = path[len("/api/templates/") :]
            safe_name = sanitize_template_filename(raw_name)
            tdir = self.config_manager.resolve_path("templates_dir").resolve()
            target = (tdir / safe_name).resolve()
            if not str(target).startswith(str(tdir)) or not target.is_file():
                return self._json_resp({"error": f"Không tìm thấy template {safe_name}."}, HTTPStatus.NOT_FOUND)
            return int(HTTPStatus.OK), "image/png", target.read_bytes()
        if path.startswith("/api/snapshots/") and path.endswith(".jpg"):
            raw_id = path[len("/api/snapshots/") : -len(".jpg")]
            snap = self.orchestrator.get_snapshot(int(raw_id))
            if snap is None or snap.get("jpeg") is None:
                return self._json_resp(
                    {"error": f"Không tìm thấy dữ liệu ảnh cho snapshot #{raw_id}."},
                    HTTPStatus.NOT_FOUND,
                )
            return int(HTTPStatus.OK), "image/jpeg", snap["jpeg"]
        if path == "/api/music/presets":
            return self._json_resp(
                {
                    "songs": BUILTIN_SONGS,
                    "default_keys": list(DEFAULT_PETIT_KEYS),
                    "guitar_slots": list(GUITAR_CHORD_SLOTS),
                    "recorder_slots": list(RECORDER_NOTE_SLOTS),
                }
            )
        if path == "/api/preview.jpg":
            switch_flag = (q.get("switch", ["1"])[0] or "1") not in ("0", "false", "no")
            try:
                delay_sec = max(0.0, min(10.0, float(q.get("delay", ["0"])[0])))
            except ValueError:
                delay_sec = 0.0
            jpg, err = self.orchestrator.capture_preview_jpeg(switch_to_game=switch_flag, delay_sec=delay_sec)
            if jpg is None:
                return self._json_resp({"error": err or "Không thể chụp màn hình game."}, HTTPStatus.NOT_FOUND)
            return int(HTTPStatus.OK), "image/jpeg", jpg
        # --- Offline Planning Workbenches ---
        if path == "/api/workbenches/compost":
            res = solve_compost_npk(
                target_n=int(body.get("n", 6)),
                target_p=int(body.get("p", 6)),
                target_k=int(body.get("k", 6)),
                max_items=int(body.get("max_items", 6)),
                allowed_ids=body.get("allowed_ids"),
            )
            return self._json_resp(res)
        if path == "/api/workbenches/recipes":
            res = search_recipes_by_ingredients(
                owned_ids=body.get("owned_ids") or [],
                buff_filter=str(body.get("buff_filter", "all")),
                query=str(body.get("query", "")),
            )
            return self._json_resp(res)

        # --- Auto Instrument Music Player (Online Chord Search & Sheet Parser) ---
        if path == "/api/music/search":
            q_str = str(body.get("query", "")).strip()
            allow_net = bool(body.get("allow_network", True))
            # Reuse Gemini API key if user configured one in music_player or uno_auto
            m_cfg = self.config_manager.data.get("tasks", {}).get("music_player", {})
            u_cfg = self.config_manager.data.get("tasks", {}).get("uno_auto", {})
            gkey = str(body.get("gemini_api_key") or m_cfg.get("gemini_api_key") or u_cfg.get("gemini_api_key") or "").strip()
            results = search_chords_online(q_str, gemini_api_key=gkey, allow_network=allow_net)
            return self._json_resp({"ok": True, "query": q_str, "results": results})
        if path == "/api/music/parse":
            parsed = parse_chord_sheet(
                str(body.get("text", "")),
                title=str(body.get("title", "Bài hát tùy chỉnh")),
                instrument=str(body.get("instrument", "guitar_chords")),
                bpm=int(body.get("bpm", 96)),
                beats_per_chord=float(body.get("beats_per_chord", 4.0)),
                auto_transpose=bool(body.get("auto_transpose", True)),
                custom_keys=body.get("custom_keys"),
            )
            return self._json_resp({"ok": True, "parsed": parsed.to_dict()})

        return self._json_resp({"error": "Unknown endpoint"}, HTTPStatus.NOT_FOUND)

    def _handle_post(self, path: str, body: dict[str, Any]) -> tuple[int, str, bytes]:
        # --- Bot control ---
        if path == "/api/update/check":
            return self._json_resp(self.updater.check(force=True))
        if path == "/api/update/apply":
            self.orchestrator.stop_task()
            return self._json_resp(self.updater.start_update(force_reinstall=bool(body.get("force", False))))
        if path == "/api/ai/reset":
            scope = str(body.get("scope", "all")).strip() or "all"
            summary = self.orchestrator.adaptive_ai.reset(scope)
            self.orchestrator.add_log("info", "system", f"🧠 Đã đặt lại bộ nhớ AI Tự học ({scope}).")
            return self._json_resp({"ok": True, "scope": scope, "adaptive_ai": summary})
        if path == "/api/system/hide-to-tray":
            if self.on_hide_to_tray is not None:
                import threading

                threading.Timer(0.18, self.on_hide_to_tray).start()
            return self._json_resp(
                {
                    "ok": True,
                    "hidden": True,
                    "message": "Đã ẩn bảng hệ thống xuống khay. Nhấp chuột phải biểu tượng dưới khay -> Open để mở lại.",
                }
            )
        if path == "/api/system/shutdown":
            self.orchestrator.stop_task()
            if self.on_shutdown is not None:
                import threading

                threading.Timer(0.25, self.on_shutdown).start()
            return self._json_resp({"ok": True, "message": "Đang tắt tiến trình nền Petit Planet Assistant..."})
        if path == "/api/bot/select":
            task_name = str(body.get("task", "fishing"))
            return self._json_resp(self.orchestrator.select_task(task_name))
        if path == "/api/bot/start":
            task_name = str(body.get("task", "fishing"))
            return self._json_resp(self.orchestrator.start_task(task_name))
        if path == "/api/bot/routine":
            tasks = body.get("tasks", [])
            if not isinstance(tasks, list):
                raise ValueError("Danh sách tasks phải là mảng.")
            return self._json_resp(self.orchestrator.start_routine([str(t) for t in tasks]))
        if path == "/api/bot/stop":
            emergency = bool(body.get("emergency", False))
            return self._json_resp(self.orchestrator.stop_task(emergency=emergency))
        if path == "/api/bot/dry-run":
            enabled = bool(body.get("enabled", True))
            self.orchestrator.set_dry_run(enabled)
            return self._json_resp(self.orchestrator.get_status())
        if path == "/api/bot/test-input":
            key = str(body.get("key", "d")).strip() or "d"
            hold_ms = int(body.get("hold_ms", 300))
            res = self.orchestrator.test_game_input(key=key, hold_ms=hold_ms)
            return self._json_resp(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
        if path == "/api/route/start":
            rname = body.get("route_name")
            return self._json_resp(self.orchestrator.start_route_recording(route_name=rname, focus_game=True))
        if path == "/api/route/stop":
            return self._json_resp(self.orchestrator.stop_route_recording())
        if path == "/api/ui/feedback":
            fb_update: dict[str, Any] = {}
            if "hud_enabled" in body:
                fb_update["hud_enabled"] = bool(body["hud_enabled"])
            if "hide_hud_while_running" in body:
                fb_update["hide_hud_while_running"] = bool(body["hide_hud_while_running"])
            if "hud_corner" in body:
                fb_update["hud_corner"] = str(body["hud_corner"])
            if "sound_enabled" in body:
                fb_update["sound_enabled"] = bool(body["sound_enabled"])
                self.orchestrator.sound.enabled = fb_update["sound_enabled"]
            updated = self.config_manager.save_user_overrides({"feedback": fb_update})
            if self.hud is not None:
                self.hud.configure(
                    enabled=fb_update.get("hud_enabled"),
                    corner=fb_update.get("hud_corner"),
                )
            return self._json_resp({"ok": True, "feedback": updated.get("feedback", {})})

        # --- Config & Calibration ---
        if path == "/api/window/focus":
            ok, msg = self.orchestrator.focus_game_window()
            return self._json_resp({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
        if path == "/api/window/select":
            title = str(body.get("title", "")).strip()
            if not title:
                raise ValueError("Tiêu đề cửa sổ không được để trống.")
            existing = list(self.config_manager.data.get("window", {}).get("title_keywords", []))
            if title not in existing:
                existing.insert(0, title)
            updated = self.config_manager.save_user_overrides(
                {"window": {"title_keywords": existing, "pinned_title": title}}
            )
            self.orchestrator.window_manager.set_keywords(
                existing,
                updated.get("window", {}).get("exclude_title_keywords"),
                pinned_title=title,
            )
            return self._json_resp(
                {
                    "ok": True,
                    "pinned_title": title,
                    "title_keywords": existing,
                    "status": self.orchestrator.get_status(),
                }
            )
        if path == "/api/config":
            updated = self.config_manager.save_user_overrides(body)
            win_cfg = updated.get("window", {})
            self.orchestrator.window_manager.set_keywords(
                win_cfg.get("title_keywords", ["Petit Planet", "PetitPlanet", "星布谷地"]),
                win_cfg.get("exclude_title_keywords"),
                pinned_title=str(win_cfg.get("pinned_title", "")),
            )
            self.orchestrator.vision.set_reference_size(
                int(win_cfg.get("reference_width", 1920)),
                int(win_cfg.get("reference_height", 1080)),
            )
            if "maafw" in body:
                self.orchestrator.apply_maafw_config(updated.get("maafw", {}))
            return self._json_resp({"config": updated})
        if path == "/api/templates/restore-defaults":
            overwrite = bool(body.get("overwrite", False))
            restored = seed_builtin_templates(self.config_manager.resolve_path("templates_dir"), overwrite=overwrite)
            self.orchestrator.vision.clear_cache()
            return self._json_resp(
                {
                    "restored": restored,
                    "templates": self.orchestrator.vision.list_templates(),
                }
            )
        if path == "/api/calibrate/crop":
            name = sanitize_template_filename(str(body.get("template_name", "")))
            norm_box = body.get("norm_box", [])
            frame = None
            snap_id = body.get("snapshot_id")
            if snap_id is not None:
                snap = self.orchestrator.get_snapshot(int(snap_id))
                if snap is not None:
                    frame = snap.get("frame")
            if frame is None:
                frame = self.orchestrator.last_frame
            if frame is None:
                win = self.orchestrator.window_manager.find_game_window()
                frame = self.orchestrator.capture.grab(win.client_rect if win else None)
            saved = save_template_crop(
                frame,
                self.config_manager.resolve_path("templates_dir"),
                name,
                norm_box,
            )
            overrides: dict[str, Any] = {
                "window": {"reference_width": frame.width, "reference_height": frame.height}
            }
            # Auto-expand matching ROI around the cropped template so CV never misses due to UI layout differences
            rec_match = next((t for t in RECOMMENDED_TEMPLATES if t["file"] == saved.name), None)
            roi_name = rec_match["roi"] if rec_match else ("cooking_recipe_area" if saved.name.startswith("dish_") else None)
            expanded_roi: list[float] | None = None
            if roi_name and len(norm_box) == 4:
                nx, ny, nw, nh = [float(v) for v in norm_box]
                pad_x, pad_y = 0.08, 0.08
                rx1 = max(0.0, nx - pad_x)
                ry1 = max(0.0, ny - pad_y)
                rx2 = min(1.0, nx + nw + pad_x)
                ry2 = min(1.0, ny + nh + pad_y)
                cur = self.config_manager.data.get("rois", {}).get(roi_name)
                if isinstance(cur, list) and len(cur) == 4:
                    cx1, cy1 = float(cur[0]), float(cur[1])
                    cx2, cy2 = cx1 + float(cur[2]), cy1 + float(cur[3])
                    rx1, ry1 = min(rx1, cx1), min(ry1, cy1)
                    rx2, ry2 = max(rx2, cx2), max(ry2, cy2)
                expanded_roi = [round(rx1, 4), round(ry1, 4), round(rx2 - rx1, 4), round(ry2 - ry1, 4)]
                overrides["rois"] = {roi_name: expanded_roi}

            self.config_manager.save_user_overrides(overrides)
            self.orchestrator.vision.set_reference_size(frame.width, frame.height)
            self.orchestrator.vision.clear_cache()
            return self._json_resp(
                {
                    "saved": saved.name,
                    "reference_size": [frame.width, frame.height],
                    "updated_roi": expanded_roi,
                    "templates": self.orchestrator.vision.list_templates(),
                }
            )

        # --- Companion: Daily tasks ---
        if path == "/api/companion/daily":
            created = self.db.add_daily_task(
                title=str(body.get("title", "")),
                category=str(body.get("category", "general")),
                notes=str(body.get("notes", "")),
            )
            return self._json_resp(created, HTTPStatus.CREATED)
        if path.startswith("/api/companion/daily/") and path.endswith("/toggle"):
            tid = int(path.split("/")[4])
            updated = self.db.toggle_daily_task(tid)
            if updated is None:
                return self._json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return self._json_resp(updated)

        # --- Companion: Crop timers ---
        if path == "/api/companion/crops":
            created = self.db.add_crop_timer(
                crop_name=str(body.get("crop_name", "Starberry")),
                plot_label=str(body.get("plot_label", "")),
                growth_minutes=float(body.get("growth_minutes", 45)),
            )
            return self._json_resp(created, HTTPStatus.CREATED)
        if path.startswith("/api/companion/crops/") and path.endswith("/harvest"):
            cid = int(path.split("/")[4])
            return self._json_resp({"ok": self.db.harvest_crop_timer(cid)})

        # --- Companion: Neighbors ---
        if path == "/api/companion/neighbors":
            favs = body.get("favorite_gifts", [])
            dis = body.get("disliked_gifts", [])
            if isinstance(favs, str):
                favs = [x.strip() for x in favs.split(",") if x.strip()]
            if isinstance(dis, str):
                dis = [x.strip() for x in dis.split(",") if x.strip()]
            created = self.db.add_neighbor(
                name=str(body.get("name", "")),
                species=str(body.get("species", "Fuzzy Neighbor")),
                affinity_level=int(body.get("affinity_level", 1)),
                favorite_gifts=favs,
                disliked_gifts=dis,
                notes=str(body.get("notes", "")),
            )
            return self._json_resp(created, HTTPStatus.CREATED)
        if path.startswith("/api/companion/neighbors/") and path.endswith("/interact"):
            nid = int(path.split("/")[4])
            updated = self.db.update_neighbor_interaction(
                nid,
                gifted_today=body.get("gifted_today"),
                talked_today=body.get("talked_today"),
                affinity_level=body.get("affinity_level"),
            )
            if updated is None:
                return self._json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return self._json_resp(updated)

        # --- Companion: Inventory & Recipes ---
        if path == "/api/companion/inventory":
            item = self.db.upsert_inventory_item(
                item_name=str(body.get("item_name", "")),
                quantity=int(body.get("quantity", 0)),
                category=str(body.get("category", "Nguyên liệu")),
            )
            return self._json_resp(item, HTTPStatus.CREATED)
        if path == "/api/companion/recipes":
            rec = self.db.add_recipe(
                name=str(body.get("name", "")),
                ingredients=body.get("ingredients", {}),
                category=str(body.get("category", "Món ăn")),
                buff=str(body.get("buff", "")),
                notes=str(body.get("notes", "")),
            )
            return self._json_resp(rec, HTTPStatus.CREATED)
        if path.startswith("/api/companion/recipes/") and path.endswith("/cook"):
            rid = int(path.split("/")[4])
            ok, msg = self.db.cook_recipe(rid)
            return self._json_resp({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        # --- Companion: Events ---
        if path == "/api/companion/events":
            ev = self.db.add_event(
                title=str(body.get("title", "")),
                event_type=str(body.get("event_type", "custom")),
                schedule_text=str(body.get("schedule_text", "")),
                notes=str(body.get("notes", "")),
            )
            return self._json_resp(ev, HTTPStatus.CREATED)
        if path.startswith("/api/companion/events/") and path.endswith("/toggle"):
            eid = int(path.split("/")[4])
            updated = self.db.toggle_event(eid)
            if updated is None:
                return self._json_resp({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return self._json_resp(updated)

        # --- Flower Crossbreeding Workbench ---
        if path == "/api/flowers/layout":
            layout = generate_optimal_layout(
                rows=int(body.get("rows", 5)),
                cols=int(body.get("cols", 5)),
                parent_a=str(body.get("parent_a", "rose_orange")),
                parent_b=str(body.get("parent_b", "rose_purple")),
                pattern=str(body.get("pattern", "cross_x")),
            )
            return self._json_resp(layout)
        if path == "/api/flowers/toggle":
            fid = str(body.get("flower_id", "")).strip()
            res = self.db.toggle_flower_collected(fid, collected=body.get("collected"))
            return self._json_resp(res)

        # --- Offline Planning Workbenches ---
        if path == "/api/workbenches/compost":
            res = solve_compost_npk(
                target_n=int(body.get("n", 6)),
                target_p=int(body.get("p", 6)),
                target_k=int(body.get("k", 6)),
                max_items=int(body.get("max_items", 6)),
                allowed_ids=body.get("allowed_ids"),
            )
            return self._json_resp(res)
        if path == "/api/workbenches/recipes":
            res = search_recipes_by_ingredients(
                owned_ids=body.get("owned_ids") or [],
                buff_filter=str(body.get("buff_filter", "all")),
                query=str(body.get("query", "")),
            )
            return self._json_resp(res)

        # --- Auto Instrument Music Player (Online Chord Search & Sheet Parser) ---
        if path == "/api/music/search":
            q_str = str(body.get("query", "")).strip()
            allow_net = bool(body.get("allow_network", True))
            # Reuse Gemini API key if user configured one in music_player or uno_auto
            m_cfg = self.config_manager.data.get("tasks", {}).get("music_player", {})
            u_cfg = self.config_manager.data.get("tasks", {}).get("uno_auto", {})
            gkey = str(body.get("gemini_api_key") or m_cfg.get("gemini_api_key") or u_cfg.get("gemini_api_key") or "").strip()
            results = search_chords_online(q_str, gemini_api_key=gkey, allow_network=allow_net)
            return self._json_resp({"ok": True, "query": q_str, "results": results})
        if path == "/api/music/parse":
            parsed = parse_chord_sheet(
                str(body.get("text", "")),
                title=str(body.get("title", "Bài hát tùy chỉnh")),
                instrument=str(body.get("instrument", "guitar_chords")),
                bpm=int(body.get("bpm", 96)),
                beats_per_chord=float(body.get("beats_per_chord", 4.0)),
                auto_transpose=bool(body.get("auto_transpose", True)),
                custom_keys=body.get("custom_keys"),
            )
            return self._json_resp({"ok": True, "parsed": parsed.to_dict()})

        return self._json_resp({"error": "Unknown endpoint"}, HTTPStatus.NOT_FOUND)

    def _handle_delete(self, path: str, query: dict[str, list[str]] | None = None) -> tuple[int, str, bytes]:
        if path == "/api/route":
            q = query or {}
            rname = (q.get("name", ["beach"])[0] or "beach").strip()
            return self._json_resp(self.orchestrator.clear_route(route_name=rname))
        if path.startswith("/api/templates/"):
            raw_name = path[len("/api/templates/") :]
            safe_name = sanitize_template_filename(raw_name)
            tdir = self.config_manager.resolve_path("templates_dir").resolve()
            target = (tdir / safe_name).resolve()
            if not str(target).startswith(str(tdir)) or not target.is_file():
                return self._json_resp({"error": f"Không tìm thấy template {safe_name}."}, HTTPStatus.NOT_FOUND)
            target.unlink()
            self.orchestrator.vision.clear_cache()
            # Clear selected dish if user deleted the currently selected dish photo
            cur_dish = str(self.config_manager.data.get("tasks", {}).get("cooking", {}).get("target_dish_template", ""))
            if cur_dish == safe_name:
                self.config_manager.save_user_overrides({"tasks": {"cooking": {"target_dish_template": ""}}})
            return self._json_resp({"deleted": safe_name, "templates": self.orchestrator.vision.list_templates()})
        parts = [p for p in path.split("/") if p]
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "companion":
            resource, raw_id = parts[2], int(parts[3])
            if resource == "daily":
                return self._json_resp({"ok": self.db.delete_daily_task(raw_id)})
            if resource == "crops":
                return self._json_resp({"ok": self.db.delete_crop_timer(raw_id)})
            if resource == "neighbors":
                return self._json_resp({"ok": self.db.delete_neighbor(raw_id)})
            if resource == "recipes":
                return self._json_resp({"ok": self.db.delete_recipe(raw_id)})
            if resource == "events":
                return self._json_resp({"ok": self.db.delete_event(raw_id)})
        return self._json_resp({"error": "Unknown DELETE target"}, HTTPStatus.NOT_FOUND)

    def build_server(self, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
        app = self

        class RequestHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _dispatch(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                status, content_type, data = app.handle_request(method, self.path, raw_body)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

            def do_DELETE(self) -> None:  # noqa: N802
                self._dispatch("DELETE")

        return ThreadingHTTPServer((host, port), RequestHandler)
