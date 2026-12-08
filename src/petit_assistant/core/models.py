"""Shared data models for vision, windowing, safety, and automation tasks."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Any


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", int(self.x))
        object.__setattr__(self, "y", int(self.y))
        object.__setattr__(self, "width", int(self.width))
        object.__setattr__(self, "height", int(self.height))

    @property
    def left(self) -> int:
        return self.x

    @property
    def top(self) -> int:
        return self.y

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    client_rect: Rect
    is_foreground: bool


@dataclass
class Frame:
    """Captured screen frame. `image` is a BGR numpy ndarray when OpenCV is installed, or None in mock mode."""

    width: int
    height: int
    timestamp: float = field(default_factory=time.time)
    image: Any = None
    origin_x: int = 0
    origin_y: int = 0
    screen_width: int = 0
    screen_height: int = 0
    mock_signals: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.width = int(self.width)
        self.height = int(self.height)
        self.origin_x = int(self.origin_x)
        self.origin_y = int(self.origin_y)
        self.screen_width = int(self.screen_width) if int(self.screen_width) > 0 else self.width
        self.screen_height = int(self.screen_height) if int(self.screen_height) > 0 else self.height

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Map an image-space pixel coordinate `(x, y)` to physical desktop screen coordinates."""
        sx = self.origin_x + int(round(float(x) * (self.screen_width / float(max(1, self.width)))))
        sy = self.origin_y + int(round(float(y) * (self.screen_height / float(max(1, self.height)))))
        return (sx, sy)


@dataclass
class MatchResult:
    found: bool
    confidence: float
    rect: Rect | None = None
    template_name: str = ""
    source: str = "template"

    def __post_init__(self) -> None:
        self.found = bool(self.found)
        self.confidence = float(self.confidence)

    @property
    def center(self) -> tuple[int, int] | None:
        return self.rect.center if self.rect else None


class BotStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED_USER = "paused_user"
    PAUSED_FOCUS = "paused_focus"
    PAUSED_VERIFICATION = "paused_verification"
    STOPPED_EMERGENCY = "stopped_emergency"
    STOPPED_TIME_LIMIT = "stopped_time_limit"
    ERROR = "error"


@dataclass
class SafetyCheckResult:
    allowed: bool
    status: BotStatus
    reason: str = ""
    requires_manual_action: bool = False


@dataclass
class TaskLogEntry:
    timestamp: float
    level: str
    task: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "level": self.level,
            "task": self.task,
            "message": self.message,
        }


@dataclass
class TaskMetrics:
    task_name: str
    state: str = "idle"
    actions_performed: int = 0
    cycles_completed: int = 0
    last_detection: str = ""
    last_action: str = ""
    started_at: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_name": self.task_name,
            "state": self.state,
            "actions_performed": self.actions_performed,
            "cycles_completed": self.cycles_completed,
            "last_detection": self.last_detection,
            "last_action": self.last_action,
            "started_at": self.started_at,
            "extra": self.extra,
        }
