"""Multi-route recorder for WASD + 3D mouse-camera walking routes (F8 in-game).

Supports separate named routes ('beach', 'home_gather', 'flower_garden', 'fishing_coast')
so beachcombing, around-the-house gathering, flower care, and fishing never overwrite each other.
Captures W/A/S/D/Shift/RMB + exact Win32 Raw Input mouse deltas (dx, dy).
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from .window_win import IS_WINDOWS, RawMouseTracker, WindowManager

RECORDED_KEYS = ("w", "a", "s", "d", "shift", "mouse_right")
KNOWN_ROUTES = ("beach", "home_gather", "flower_garden", "fishing_coast", "wood_forest")


class RouteRecorder:
    """Polls WASD/Shift/RMB keys + Raw Input mouse (dx, dy) and manages named route JSON files."""

    def __init__(
        self,
        route_path: Path,
        window_manager: WindowManager,
        mouse_tracker: RawMouseTracker | None = None,
    ) -> None:
        # `route_path` is legacy beach_route.json path; sibling `routes/<name>.json` holds other named routes
        self.route_path = Path(route_path)
        self.routes_dir = self.route_path.parent / "routes"
        self.window_manager = window_manager
        self.mouse_tracker = mouse_tracker or RawMouseTracker()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.is_recording: bool = False
        self.recording_route_name: str = "beach"
        self._segments: list[dict[str, Any]] = []
        self._started_at: float = 0.0

    @staticmethod
    def _clean_route_name(route_name: str | None) -> str:
        raw = (route_name or "beach").strip().lower()
        if not raw or raw == "beach":
            return "beach"
        safe = re.sub(r"[^a-z0-9_-]+", "_", raw).strip("_")
        return safe or "beach"

    def path_for(self, route_name: str = "beach") -> Path:
        name = self._clean_route_name(route_name)
        if name == "beach":
            return self.route_path
        return self.routes_dir / f"{name}.json"

    def load_route(self, route_name: str = "beach") -> list[dict[str, Any]]:
        target = self.path_for(route_name)
        if not target.exists():
            return []
        try:
            with target.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            segs = data.get("segments", []) if isinstance(data, dict) else []
            out: list[dict[str, Any]] = []
            for s in segs:
                if not isinstance(s, dict):
                    continue
                dur = int(s.get("duration_ms", 0))
                dx = int(s.get("dx", 0))
                dy = int(s.get("dy", 0))
                if dur >= 30 or dx != 0 or dy != 0:
                    out.append(
                        {
                            "keys": list(s.get("keys", [])),
                            "dx": dx,
                            "dy": dy,
                            "duration_ms": max(30, dur),
                        }
                    )
            return out
        except Exception:
            return []

    def save_route(self, segments: list[dict[str, Any]], route_name: str = "beach") -> dict[str, Any]:
        cleaned = self._normalize_segments(segments)
        target = self.path_for(route_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        has_mouse = any((s.get("dx", 0) != 0 or s.get("dy", 0) != 0) for s in cleaned)
        payload = {
            "route_name": self._clean_route_name(route_name),
            "saved_at": time.time(),
            "segment_count": len(cleaned),
            "total_duration_sec": round(sum(s["duration_ms"] for s in cleaned) / 1000.0, 2),
            "has_mouse_turns": has_mouse,
            "segments": cleaned,
        }
        with target.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        return payload

    def clear_route(self, route_name: str = "beach") -> bool:
        target = self.path_for(route_name)
        if target.exists():
            target.unlink()
            return True
        return False

    def get_info(self, route_name: str = "beach") -> dict[str, Any]:
        name = self._clean_route_name(route_name)
        segs = self.load_route(name)
        total_ms = sum(int(s.get("duration_ms", 0)) for s in segs)
        has_mouse = any((int(s.get("dx", 0)) != 0 or int(s.get("dy", 0)) != 0) for s in segs)
        with self._lock:
            recording_this = self.is_recording and self.recording_route_name == name
            live_elapsed = round(time.monotonic() - self._started_at, 1) if recording_this else 0.0
        return {
            "route_name": name,
            "is_recording": recording_this,
            "recording_elapsed_sec": live_elapsed,
            "has_route": len(segs) > 0,
            "has_mouse_turns": has_mouse,
            "segment_count": len(segs),
            "total_duration_sec": round(total_ms / 1000.0, 1),
        }

    def get_all_routes_info(self) -> dict[str, dict[str, Any]]:
        return {name: self.get_info(name) for name in KNOWN_ROUTES}

    @staticmethod
    def _normalize_segments(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        segs: list[dict[str, Any]] = []
        for s in raw:
            keys = sorted(str(k).lower() for k in s.get("keys", []) if str(k).lower() in RECORDED_KEYS)
            dx = int(s.get("dx", 0))
            dy = int(s.get("dy", 0))
            dur = int(s.get("duration_ms", 0))
            if dur < 30 and dx == 0 and dy == 0:
                continue
            segs.append({"keys": keys, "dx": dx, "dy": dy, "duration_ms": max(30, dur)})

        while segs and not segs[0]["keys"] and segs[0]["dx"] == 0 and segs[0]["dy"] == 0:
            segs.pop(0)
        while segs and not segs[-1]["keys"] and segs[-1]["dx"] == 0 and segs[-1]["dy"] == 0:
            segs.pop()

        merged: list[dict[str, Any]] = []
        for s in segs:
            if (
                merged
                and merged[-1]["keys"] == s["keys"]
                and merged[-1]["dx"] == 0
                and merged[-1]["dy"] == 0
                and s["dx"] == 0
                and s["dy"] == 0
            ):
                merged[-1]["duration_ms"] += s["duration_ms"]
            else:
                merged.append(s)
        return merged

    @staticmethod
    def _beep(start: bool) -> None:
        if not IS_WINDOWS:
            return
        try:
            import winsound  # type: ignore

            if start:
                winsound.Beep(720, 70)
                winsound.Beep(1040, 90)
            else:
                winsound.Beep(1040, 70)
                winsound.Beep(720, 110)
        except Exception:
            pass

    def start(self, route_name: str = "beach") -> dict[str, Any]:
        target_name = self._clean_route_name(route_name)
        with self._lock:
            if self.is_recording:
                return self.get_info(self.recording_route_name)
            self._segments = []
            self._stop_event.clear()
            self.is_recording = True
            self.recording_route_name = target_name
            self._started_at = time.monotonic()
            self.mouse_tracker.start()
            self.mouse_tracker.consume_delta()
            self._thread = threading.Thread(target=self._record_loop, name="route-recorder", daemon=True)
            self._thread.start()
        self._beep(start=True)
        return self.get_info(target_name)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_recording:
                return self.get_info(self.recording_route_name)
            target_name = self.recording_route_name
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self.mouse_tracker.stop()
        with self._lock:
            self.is_recording = False
            recorded = list(self._segments)
        if recorded:
            self.save_route(recorded, route_name=target_name)
        self._beep(start=False)
        return self.get_info(target_name)

    def _record_loop(self) -> None:
        last_ts = time.monotonic()
        while not self._stop_event.is_set():
            self._stop_event.wait(0.04)
            now = time.monotonic()
            dur_ms = max(20, int(round((now - last_ts) * 1000)))
            last_ts = now
            pressed = [k for k in RECORDED_KEYS if self.window_manager.is_key_pressed(k)]
            dx, dy = self.mouse_tracker.consume_delta()
            with self._lock:
                self._segments.append(
                    {
                        "keys": pressed,
                        "dx": int(dx),
                        "dy": int(dy),
                        "duration_ms": dur_ms,
                    }
                )
