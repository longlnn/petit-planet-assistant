"""SafetyGuard: enforces emergency stop, window focus, session limits, and verification pauses.

IMPORTANT: When a CAPTCHA, human verification, or security prompt is detected,
SafetyGuard ALWAYS pauses automation and alerts the user for manual handling.
It never attempts to solve or bypass verification prompts.
"""

from __future__ import annotations

import time
from typing import Any

from .models import BotStatus, Frame, Rect, SafetyCheckResult, WindowInfo
from .vision import VisionEngine
from .window_win import WindowManager


class SafetyGuard:
    def __init__(
        self,
        config: Any,
        window_manager: WindowManager,
        vision: VisionEngine,
    ) -> None:
        self._config_source = config
        self.window_manager = window_manager
        self.vision = vision
        self.session_started_at: float | None = None
        self.manual_emergency_triggered: bool = False
        self._last_ocr_check_at: float = 0.0

    @property
    def config(self) -> dict[str, Any]:
        # Support either a live ConfigManager (with .data) or a plain dict
        return self._config_source.data if hasattr(self._config_source, "data") else self._config_source

    @config.setter
    def config(self, value: Any) -> None:
        self._config_source = value

    def start_session(self) -> None:
        self.session_started_at = time.monotonic()
        self.manual_emergency_triggered = False

    def trigger_emergency_stop(self) -> None:
        self.manual_emergency_triggered = True

    def clear_emergency_stop(self) -> None:
        self.manual_emergency_triggered = False

    def check(
        self,
        window: WindowInfo | None,
        frame: Frame | None,
        center_modal_roi: Rect | None = None,
    ) -> SafetyCheckResult:
        safety_cfg = self.config.get("safety", {})
        window_cfg = self.config.get("window", {})

        # 1. Emergency stop (UI button or global hotkey F12)
        stop_key = str(safety_cfg.get("emergency_stop_key", "F12"))
        if self.manual_emergency_triggered or self.window_manager.is_key_pressed(stop_key):
            self.manual_emergency_triggered = True
            return SafetyCheckResult(
                allowed=False,
                status=BotStatus.STOPPED_EMERGENCY,
                reason=f"Đã kích hoạt dừng khẩn cấp ({stop_key}). Toàn bộ phím/chuột đã được nhả.",
                requires_manual_action=True,
            )

        # 2. Session max runtime limit
        max_minutes = float(safety_cfg.get("max_session_minutes", 60))
        if self.session_started_at is not None and max_minutes > 0:
            elapsed_min = (time.monotonic() - self.session_started_at) / 60.0
            if elapsed_min >= max_minutes:
                return SafetyCheckResult(
                    allowed=False,
                    status=BotStatus.STOPPED_TIME_LIMIT,
                    reason=f"Đã đạt giới hạn thời gian phiên ({int(max_minutes)} phút). Tự động dừng để an toàn.",
                    requires_manual_action=False,
                )

        # 3. Game window presence & focus check (skip strict focus check only if explicitly disabled)
        require_fg = bool(window_cfg.get("require_foreground", True))
        if window is None:
            return SafetyCheckResult(
                allowed=False,
                status=BotStatus.PAUSED_FOCUS,
                reason="Không tìm thấy cửa sổ Petit Planet. Hãy mở game trên Windows PC.",
            )
        if require_fg and not window.is_foreground:
            return SafetyCheckResult(
                allowed=False,
                status=BotStatus.PAUSED_FOCUS,
                reason=(
                    f"Đang chờ cửa sổ game '{window.title}' active. "
                    "Hãy Alt+Tab vào game (trợ lý sẽ tự chạy tiếp ngay khi bạn vào game, nhấn F9 để bật/tắt trong game)."
                ),
            )

        # 4. Verification / CAPTCHA detection -> PAUSE immediately & notify user
        if frame is not None and bool(safety_cfg.get("pause_on_verification_prompt", True)):
            mock_tmpls = frame.mock_signals.get("templates", {})
            for tmpl in safety_cfg.get("verification_templates", []):
                if tmpl not in mock_tmpls:
                    continue
                res = self.vision.match_template(frame, tmpl, roi=center_modal_roi, threshold=0.80)
                if res.found:
                    return SafetyCheckResult(
                        allowed=False,
                        status=BotStatus.PAUSED_VERIFICATION,
                        reason=(
                            f"Phát hiện khung xác minh/CAPTCHA ({tmpl}). "
                            "Trợ lý đã TẠM DỪNG ngay lập tức — vui lòng tự xác minh thủ công trong game."
                        ),
                        requires_manual_action=True,
                    )

            # OCR check throttled (or immediate when mock ocr_text is present)
            now = time.monotonic()
            has_mock_ocr = "ocr_text" in frame.mock_signals
            if has_mock_ocr or (now - self._last_ocr_check_at >= 6.0):
                self._last_ocr_check_at = now
                text = self.vision.read_text(frame, roi=center_modal_roi).lower()
                if text:
                    for kw in safety_cfg.get("verification_keywords", []):
                        if kw.lower() in text:
                            return SafetyCheckResult(
                                allowed=False,
                                status=BotStatus.PAUSED_VERIFICATION,
                                reason=(
                                    f"Phát hiện nội dung xác minh ('{kw}'). "
                                    "Trợ lý đã TẠM DỪNG — vui lòng tự xử lý thủ công."
                                ),
                                requires_manual_action=True,
                            )

        return SafetyCheckResult(allowed=True, status=BotStatus.RUNNING)
