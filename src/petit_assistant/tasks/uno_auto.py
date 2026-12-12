"""AI-powered Auto-UNO (Amira) player & live tactical advisor for Petit Planet Galactic Bazaar.

Supports:
  - Local Tactical Heuristic AI + Pure-Pixel HSV & OCR Card Reader (`local_ai` — 100% offline, <5ms)
  - Optional Google Gemini Multimodal Vision AI (`gemini_hybrid`, `gemini-2.5-flash`) with seamless
    fallback to `local_ai`
  - Full Petit Planet Amira / UNO rules: color/number matching, `+2`/`+4` stacking, optimal Wild
    color selection, automatic `"Amira! / UNO!"` shout when down to 1 card, and Advisor-Only mode.
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from ..core.uno_ai import (
    COLOR_VI,
    DEFAULT_HAND_ROI,
    DEFAULT_UNO_POINTS,
    UnoDecision,
    UnoTableScanner,
    UnoTacticalAI,
    query_gemini_uno_move,
)
from .base import BaseTask


class UnoAutoTask(BaseTask):
    name = "uno_auto"
    display_name = "AI Đánh bài UNO (Amira)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.scanner = UnoTableScanner()
        self.ai = UnoTacticalAI()
        self.state: str = "watching"
        self._last_action_ts: float = 0.0
        self._last_gemini_ts: float = 0.0
        self._cards_played: int = 0
        self._cards_drawn: int = 0
        self._uno_shouts: int = 0
        self._pending_wild_color: str = ""
        self._last_advice: str = ""

    def reset(self) -> None:
        super().reset()
        self.state = "watching"
        self._last_action_ts = 0.0
        self._last_gemini_ts = 0.0
        self._cards_played = 0
        self._cards_drawn = 0
        self._uno_shouts = 0
        self._pending_wild_color = ""
        self._last_advice = ""
        self.metrics.state = self.state
        self.metrics.extra = {
            "ai_engine": str(self.cfg.get("ai_engine", "local_ai")),
            "playstyle": str(self.cfg.get("playstyle", "balanced")),
            "cards_played": 0,
            "cards_drawn": 0,
            "uno_shouts": 0,
            "top_card": "",
            "hand_count": 0,
            "last_advice": "",
        }

    def _table_points(self) -> dict[str, list[float]]:
        custom = self.cfg.get("table_points")
        merged = {k: list(v) for k, v in DEFAULT_UNO_POINTS.items()}
        if isinstance(custom, dict):
            for k, v in custom.items():
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    merged[k] = [float(v[0]), float(v[1])]
        return merged

    def _click_norm(self, frame: Frame, nx: float, ny: float, *, double_click: bool = False) -> tuple[int, int]:
        sx, sy = frame.to_screen(frame.width * nx, frame.height * ny)
        self._click_screen(sx, sy, double_click=double_click)
        return (sx, sy)

    def _click_screen(self, sx: int, sy: int, *, double_click: bool = False) -> None:
        try:
            self.input_ctrl.click_at(sx, sy, fast=True)
        except TypeError:
            self.input_ctrl.click_at(sx, sy)
        if double_click and not self.input_ctrl.dry_run:
            time.sleep(0.16)
            try:
                self.input_ctrl.click_at(sx, sy, fast=True)
            except TypeError:
                self.input_ctrl.click_at(sx, sy)

    def _play_card_gesture(
        self,
        frame: Frame,
        sx: int,
        sy: int,
        pts: dict[str, list[float]],
        *,
        gesture: str,
        drag_duration_ms: int,
    ) -> str:
        """Execute card play gesture: drag_to_discard (default for Petit Planet Amira), drag_up, double_click, or click."""
        g = str(gesture or "drag_to_discard").strip().lower()
        if g in ("drag_to_discard", "drag_up"):
            if g == "drag_up":
                ex = sx
                ey = max(int(frame.to_screen(0, frame.height * 0.20)[1]), int(sy - round(frame.height * 0.34)))
            else:
                dx_n, dy_n = pts.get("discard", DEFAULT_UNO_POINTS["discard"])[:2]
                ex, ey = frame.to_screen(frame.width * dx_n, frame.height * dy_n)
                # Ensure meaningful upward drag (>= 24% frame height) even if discard anchor is low
                min_up_y = int(sy - round(frame.height * 0.24))
                if ey > min_up_y:
                    ey = max(int(frame.to_screen(0, frame.height * 0.22)[1]), min_up_y)
            park_xy = frame.to_screen(frame.width * 0.86, frame.height * 0.45)
            if hasattr(self.input_ctrl, "drag_from_to"):
                self.input_ctrl.drag_from_to(
                    sx,
                    sy,
                    ex,
                    ey,
                    duration_ms=drag_duration_ms,
                    steps=16,
                    park_after=park_xy,
                )
            else:
                self._click_screen(sx, sy, double_click=False)
            return f"kéo bài ({sx}, {sy}) → ({ex}, {ey})"

        if g == "double_click":
            self._click_screen(sx, sy, double_click=True)
            return f"nhấp đúp ({sx}, {sy})"

        self._click_screen(sx, sy, double_click=False)
        return f"click ({sx}, {sy})"

    def _execute_decision(
        self,
        frame: Frame,
        decision: UnoDecision,
        pts: dict[str, list[float]],
        *,
        play_gesture: str,
        drag_duration_ms: int,
    ) -> str:
        if decision.action == "pick_color":
            target_c = self._pending_wild_color or decision.wild_color or "red"
            self._pending_wild_color = ""
            pt_key = f"color_{target_c}"
            nx, ny = pts.get(pt_key, DEFAULT_UNO_POINTS["color_red"])[:2]
            if decision.click_norm is not None and decision.source == "gemini_ai":
                nx, ny = decision.click_norm
            xy = self._click_norm(frame, nx, ny)
            self.metrics.actions_performed += 1
            self.metrics.last_action = f"🎨 Chọn màu {COLOR_VI.get(target_c, target_c)} tại {xy}"
            self.log("info", f"{self.metrics.last_action} — {decision.reason}")
            return "picked_color"

        if decision.action == "shout_uno":
            nx, ny = pts.get("uno_btn", DEFAULT_UNO_POINTS["uno_btn"])[:2]
            if decision.click_norm is not None and decision.source == "gemini_ai":
                nx, ny = decision.click_norm
            xy = self._click_norm(frame, nx, ny)
            self._uno_shouts += 1
            self.metrics.actions_performed += 1
            self.metrics.extra["uno_shouts"] = self._uno_shouts
            self.metrics.last_action = f"📢 Hô UNO / Amira! tại {xy}"
            self.log("info", self.metrics.last_action)
            return "shouted_uno"

        if decision.action == "draw":
            nx, ny = pts.get("draw", DEFAULT_UNO_POINTS["draw"])[:2]
            if decision.click_norm is not None and decision.source == "gemini_ai":
                nx, ny = decision.click_norm
            xy = self._click_norm(frame, nx, ny)
            self._cards_drawn += 1
            self.metrics.actions_performed += 1
            self.metrics.extra["cards_drawn"] = self._cards_drawn
            self.metrics.last_action = f"🃏 Rút bài tại {xy} ({decision.reason})"
            self.log("info", self.metrics.last_action)
            return "drew_card"

        if decision.action == "play":
            if decision.card is not None and decision.card.center is not None:
                sx, sy = frame.to_screen(decision.card.center[0], decision.card.center[1])
                action_desc = self._play_card_gesture(
                    frame,
                    sx,
                    sy,
                    pts,
                    gesture=play_gesture,
                    drag_duration_ms=drag_duration_ms,
                )
                if decision.card.color == "wild" or decision.card.value in ("wild", "+4"):
                    self._pending_wild_color = decision.wild_color
            elif decision.click_norm is not None:
                sx, sy = frame.to_screen(
                    frame.width * decision.click_norm[0],
                    frame.height * decision.click_norm[1],
                )
                action_desc = self._play_card_gesture(
                    frame,
                    sx,
                    sy,
                    pts,
                    gesture=play_gesture,
                    drag_duration_ms=drag_duration_ms,
                )
                self._pending_wild_color = decision.wild_color
            else:
                return "watching"

            self._cards_played += 1
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed = self._cards_played
            self.metrics.extra["cards_played"] = self._cards_played
            self.metrics.last_action = f"🃏 {decision.reason} · {action_desc}"
            self.log("info", self.metrics.last_action)
            return "played_card"

        return "watching"

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        ai_engine = str(cfg.get("ai_engine", "local_ai")).strip().lower()
        playstyle = str(cfg.get("playstyle", "balanced")).strip().lower()
        allow_stack = bool(cfg.get("allow_stack_draw", True))
        auto_shout = bool(cfg.get("auto_shout_uno", True))
        auto_play = bool(cfg.get("auto_play", True))
        raw_gesture = str(cfg.get("play_gesture", "")).strip().lower()
        if raw_gesture in ("drag_to_discard", "drag_up", "double_click", "click"):
            play_gesture = raw_gesture
        else:
            play_gesture = "double_click" if bool(cfg.get("double_click_play", False)) else "drag_to_discard"
        drag_duration_ms = max(140, min(1000, int(cfg.get("drag_duration_ms", 340))))
        turn_delay = max(0.35, min(5.0, float(cfg.get("turn_delay_sec", 1.2))))
        use_ocr = bool(cfg.get("use_ocr", True))
        pts = self._table_points()
        hand_roi = cfg.get("hand_roi") if isinstance(cfg.get("hand_roi"), list) else DEFAULT_HAND_ROI

        self.metrics.extra["ai_engine"] = ai_engine
        self.metrics.extra["playstyle"] = playstyle

        # Wait between moves so card-play animations settle cleanly
        if self._last_action_ts > 0.0 and (ts - self._last_action_ts) < turn_delay:
            self.state = "cooldown"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        # 1. Scan live table state via fast CV + optional OCR
        table = self.scanner.scan(
            frame,
            points=pts,
            hand_roi_norm=hand_roi,
            vision=self.vision,
            use_ocr=use_ocr,
        )
        self.metrics.extra["top_card"] = table.top_card.label_vi() if table.top_card else "Chưa rõ"
        self.metrics.extra["hand_count"] = len(table.hand)

        # 2. Choose AI Brain: Optional Gemini Vision AI (when key present & turn active) -> Local Tactical AI fallback
        decision: UnoDecision | None = None
        gemini_key = str(cfg.get("gemini_api_key", "")).strip()
        if (
            ai_engine == "gemini_hybrid"
            and gemini_key
            and frame.image is not None
            and (ts - self._last_gemini_ts) >= max(1.8, turn_delay)
            and (table.is_my_turn or table.color_picker_open or not table.hand)
        ):
            self._last_gemini_ts = ts
            decision = query_gemini_uno_move(
                frame,
                api_key=gemini_key,
                model=str(cfg.get("gemini_model", "gemini-2.5-flash") or "gemini-2.5-flash"),
                playstyle=playstyle,
                allow_stack_draw=allow_stack,
            )

        if decision is None:
            decision = self.ai.decide(
                table,
                playstyle=playstyle,
                allow_stack_draw=allow_stack,
                auto_shout_uno=auto_shout,
            )

        self._last_advice = decision.reason
        self.metrics.extra["last_advice"] = decision.reason
        self.metrics.last_detection = f"🧠 {decision.reason}"

        if decision.action == "wait":
            self.state = "watching"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        if not auto_play:
            self.state = "advising"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        new_state = self._execute_decision(
            frame,
            decision,
            pts,
            play_gesture=play_gesture,
            drag_duration_ms=drag_duration_ms,
        )
        if new_state != "watching":
            self._last_action_ts = ts
        self.state = new_state
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
