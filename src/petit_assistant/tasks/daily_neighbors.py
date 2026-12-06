"""Daily tasks & Fuzzy Neighbors assistant module.

Features:
  - Auto-claims daily reward buttons (`claim_reward.png`)
  - Advances Neighbor dialogues (`dialogue_next.png`)
  - Uses OCR (when available) to recognize the Neighbor's name on screen and surface
    their favorite gifts from the Companion DB in real time.
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from .base import BaseTask


class DailyNeighborsTask(BaseTask):
    name = "daily_neighbors"
    display_name = "Nhiệm vụ hằng ngày & Neighbors"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.state = "idle"
        self.last_step_ts: float = 0.0

    def reset(self) -> None:
        super().reset()
        self.state = "monitoring"
        self.last_step_ts = 0.0
        self.metrics.state = self.state
        self.metrics.extra = {
            "rewards_claimed": 0,
            "dialogues_advanced": 0,
            "detected_neighbor": None,
            "recommended_gifts": [],
        }

    def _lookup_neighbor_hint(self, text: str) -> None:
        if not text or self.companion_db is None:
            return
        low = text.lower()
        try:
            neighbors = self.companion_db.list_neighbors()
        except Exception:
            return
        for nb in neighbors:
            base_name = nb["name"].split("(")[0].strip().lower()
            if base_name and base_name in low:
                self.metrics.extra["detected_neighbor"] = nb["name"]
                self.metrics.extra["recommended_gifts"] = nb.get("favorite_gifts", [])
                return

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        interval = float(cfg.get("dialogue_interval_sec", 1.2))
        thresh = float(cfg.get("template_threshold", 0.78))

        if self.last_step_ts and (ts - self.last_step_ts) < interval:
            self.prev_frame = frame
            return self.state

        # 1. Claim daily rewards if visible
        if bool(cfg.get("auto_claim_rewards", True)):
            claim_roi = self.roi("claim_button_area", frame)
            claim = self.vision.match_template(frame, "claim_reward.png", roi=claim_roi, threshold=thresh)
            if claim.found and claim.center:
                cx, cy = claim.center
                self.input_ctrl.click_at(frame.origin_x + cx, frame.origin_y + cy)
                self.metrics.actions_performed += 1
                self.metrics.cycles_completed += 1
                self.metrics.extra["rewards_claimed"] = self.metrics.extra.get("rewards_claimed", 0) + 1
                self.metrics.last_detection = f"nút nhận thưởng ({claim.confidence:.2f})"
                self.metrics.last_action = f"Nhấn nhận thưởng tại ({cx}, {cy})"
                self.log("info", "Phát hiện nút nhận thưởng hằng ngày -> đã nhấn nhận.")
                self.last_step_ts = ts
                self.state = "claimed_reward"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state

        # 2. Neighbor dialogue assist + favorite gift hint
        if bool(cfg.get("auto_advance_dialogue", True)):
            dlg_roi = self.roi("dialogue_area", frame)
            dlg = self.vision.match_template(frame, "dialogue_next.png", roi=dlg_roi, threshold=thresh)
            if dlg.found:
                ocr_text = self.vision.read_text(frame, roi=dlg_roi)
                if ocr_text:
                    self._lookup_neighbor_hint(ocr_text)
                next_key = self.keybinds.get("dialogue_next", "space")
                self.input_ctrl.press(next_key, hold_ms=70)
                self.metrics.actions_performed += 1
                self.metrics.extra["dialogues_advanced"] = (
                    self.metrics.extra.get("dialogues_advanced", 0) + 1
                )
                self.metrics.last_detection = f"hội thoại ({dlg.confidence:.2f})"
                self.metrics.last_action = f"Tiếp tục hội thoại ({next_key.upper()})"
                hint = self.metrics.extra.get("detected_neighbor")
                if hint:
                    gifts = ", ".join(self.metrics.extra.get("recommended_gifts", []))
                    self.log("info", f"Đang trò chuyện cùng {hint} — Quà yêu thích: {gifts}")
                else:
                    self.log("info", f"Đã chuyển câu thoại tiếp theo ({next_key.upper()}).")
                self.last_step_ts = ts
                self.state = "advancing_dialogue"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state

        self.state = "monitoring"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
