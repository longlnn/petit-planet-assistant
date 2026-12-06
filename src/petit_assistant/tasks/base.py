"""Base class for Petit Planet automation state-machine tasks."""

from __future__ import annotations

from abc import ABC, abstractmethod
import time
from typing import Any, Callable

from ..config import ConfigManager
from ..core.input_ctrl import InputController
from ..core.models import Frame, Rect, TaskMetrics
from ..core.smart_nav import SmartNavigator
from ..core.vision import VisionEngine


class BaseTask(ABC):
    name: str = "base"
    display_name: str = "Base Task"

    def __init__(
        self,
        config_manager: ConfigManager,
        vision: VisionEngine,
        input_ctrl: InputController,
        log_fn: Callable[[str, str, str], None],
        companion_db: Any = None,
    ) -> None:
        self.config_manager = config_manager
        self.vision = vision
        self.input_ctrl = input_ctrl
        self._log_fn = log_fn
        self.companion_db = companion_db
        self.metrics = TaskMetrics(task_name=self.name)
        self.prev_frame: Frame | None = None
        self.smart_nav = SmartNavigator(config_manager, vision, input_ctrl, self.log)

    @property
    def cfg(self) -> dict[str, Any]:
        return self.config_manager.data.get("tasks", {}).get(self.name, {})

    @property
    def keybinds(self) -> dict[str, str]:
        return self.config_manager.data.get("keybinds", {})

    def roi(self, roi_name: str, frame: Frame) -> Rect:
        return self.config_manager.get_roi(roi_name, frame.width, frame.height)

    def log(self, level: str, message: str) -> None:
        self._log_fn(level, self.name, message)

    def reset(self) -> None:
        self.prev_frame = None
        self.smart_nav.reset()
        self.metrics = TaskMetrics(task_name=self.name, state="idle", started_at=time.time())

    def on_stop(self) -> None:
        self.input_ctrl.release_all()
        self.metrics.state = "idle"

    @abstractmethod
    def step(self, frame: Frame, now: float | None = None) -> str:
        """Execute one non-blocking tick of the task state machine and return current state."""
