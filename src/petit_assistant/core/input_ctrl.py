"""OS-level input controller using Windows SendInput (with Dry-Run and Mock support).

No memory injection or game hooking is used. Tracks held keys/buttons so emergency stop
always cleanly releases every active input.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
import random
import sys
import time
from typing import Any

from .window_win import IS_WINDOWS, key_name_to_vk

if IS_WINDOWS:
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1

    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_SCANCODE = 0x0008

    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    MOUSEEVENTF_ABSOLUTE = 0x8000

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]


class InputController(ABC):
    def __init__(
        self,
        dry_run: bool = True,
        min_interval_ms: int = 180,
        jitter_ms: int = 90,
    ) -> None:
        self.dry_run = dry_run
        self.min_interval_ms = max(0, int(min_interval_ms))
        self.jitter_ms = max(0, int(jitter_ms))
        self.held_inputs: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self._last_action_ts: float = 0.0
        self.blocked_count: int = 0
        self.last_error: str = ""

    def set_dry_run(self, enabled: bool) -> None:
        if enabled and not self.dry_run:
            self.release_all()
        self.dry_run = bool(enabled)

    def _pace(self) -> None:
        if self.min_interval_ms <= 0:
            return
        target_gap = (self.min_interval_ms + random.randint(0, self.jitter_ms)) / 1000.0
        elapsed = time.monotonic() - self._last_action_ts
        if elapsed < target_gap:
            time.sleep(target_gap - elapsed)
        self._last_action_ts = time.monotonic()

    def _record(self, action: str, target: str, **meta: Any) -> None:
        entry = {
            "timestamp": time.time(),
            "dry_run": self.dry_run,
            "action": action,
            "target": target,
            **meta,
        }
        self.history.append(entry)
        if len(self.history) > 300:
            self.history = self.history[-300:]

    def press(self, binding: str, hold_ms: int = 75, *, fast: bool = False) -> None:
        """Press and release a keyboard key or mouse button ('mouse_left', 'mouse_right')."""
        if fast:
            self._last_action_ts = time.monotonic()
        else:
            self._pace()
        self._record("press", binding, hold_ms=hold_ms)
        if self.dry_run:
            return
        self._raw_down(binding)
        self.held_inputs.add(binding)
        try:
            time.sleep(max(0.01, hold_ms / 1000.0))
        finally:
            self._raw_up(binding)
            self.held_inputs.discard(binding)

    def fast_tap(
        self,
        binding: str,
        hold_ms: int = 32,
        count: int = 1,
        gap_ms: int = 38,
    ) -> int:
        """High-speed unthrottled tap/burst for rapid-click minigames (e.g. Petit Planet fishing).

        Bypasses the general 180-270ms menu pacing delay so the assistant can click ~10-12 times/sec
        while still using realistic micro-jitter and safe try/finally release.
        """
        n = max(1, min(8, int(count)))
        base_hold = max(14, int(hold_ms))
        base_gap = max(16, int(gap_ms))
        for i in range(n):
            h_ms = max(12, base_hold + random.randint(-5, 6))
            self._record("fast_tap", binding, hold_ms=h_ms)
            if not self.dry_run:
                self._raw_down(binding)
                self.held_inputs.add(binding)
                try:
                    time.sleep(h_ms / 1000.0)
                finally:
                    self._raw_up(binding)
                    self.held_inputs.discard(binding)
                if i < n - 1:
                    g_ms = max(14, base_gap + random.randint(-6, 8))
                    time.sleep(g_ms / 1000.0)
        self._last_action_ts = time.monotonic()
        return n

    def press_combo(self, bindings: list[str], hold_ms: int = 400) -> None:
        """Atomically hold multiple keys (e.g. ['w', 'd'] or ['shift', 'd']) for hold_ms then release all."""
        clean = [str(b).strip().lower() for b in bindings if str(b).strip()]
        if not clean:
            time.sleep(max(0.01, min(0.4, hold_ms / 1000.0)))
            return
        self._pace()
        self._record("press_combo", "+".join(clean), hold_ms=hold_ms)
        if self.dry_run:
            return
        for b in clean:
            self._raw_down(b)
            self.held_inputs.add(b)
        try:
            time.sleep(max(0.02, hold_ms / 1000.0))
        finally:
            for b in reversed(clean):
                self._raw_up(b)
                self.held_inputs.discard(b)

    def hold_start(self, binding: str) -> None:
        if binding in self.held_inputs:
            return
        self._record("hold_start", binding)
        self.held_inputs.add(binding)
        if not self.dry_run:
            self._raw_down(binding)

    def hold_end(self, binding: str) -> None:
        if binding not in self.held_inputs:
            return
        self._record("hold_end", binding)
        self.held_inputs.discard(binding)
        if not self.dry_run:
            self._raw_up(binding)

    def click_at(
        self,
        screen_x: int,
        screen_y: int,
        button: str = "mouse_left",
        *,
        fast: bool = False,
    ) -> None:
        ix, iy = int(screen_x), int(screen_y)
        if fast:
            elapsed = time.monotonic() - self._last_action_ts
            if elapsed < 0.045:
                time.sleep(0.045 - elapsed)
            self._last_action_ts = time.monotonic()
        else:
            self._pace()
        self._record("click_at", button, x=ix, y=iy)
        if self.dry_run:
            return
        self._raw_move(ix, iy)
        time.sleep(0.025 if fast else 0.045)
        # Micro relative mouse nudge triggers a real hardware-style WM_MOUSEMOVE / WM_INPUT
        # so Unity / Unreal windowed UI EventSystem always registers PointerEnter before click.
        self._raw_move_relative(1, 0)
        time.sleep(0.015 if fast else 0.025)
        self._raw_move_relative(-1, 0)
        time.sleep(0.020 if fast else 0.040)
        self._raw_down(button)
        time.sleep(0.060 if fast else 0.095)
        self._raw_up(button)

    def drag_from_to(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        button: str = "mouse_left",
        *,
        duration_ms: int = 340,
        steps: int = 16,
        park_after: tuple[int, int] | None = None,
    ) -> None:
        """Smoothly grab at (start_x, start_y), drag to (end_x, end_y), and release (Unity UI drag-friendly)."""
        sx, sy = int(start_x), int(start_y)
        ex, ey = int(end_x), int(end_y)
        dur_ms = max(120, min(1200, int(duration_ms)))
        n_steps = max(4, min(40, int(steps)))
        self._last_action_ts = time.monotonic()
        self._record(
            "drag_from_to",
            button,
            x=sx,
            y=sy,
            end_x=ex,
            end_y=ey,
            duration_ms=dur_ms,
            steps=n_steps,
        )
        if self.dry_run:
            return
        # 1. Hover & micro-nudge so Unity EventSystem registers PointerEnter / lifts the card
        self._raw_move(sx, sy)
        time.sleep(0.045)
        self._raw_move_relative(1, 0)
        time.sleep(0.018)
        self._raw_move_relative(-1, 0)
        time.sleep(0.032)

        # 2. Press & hold left mouse button, drag smoothly with ease-out curve, then release safely
        self._raw_down(button)
        self.held_inputs.add(button)
        try:
            time.sleep(0.080)
            step_sleep = (dur_ms / 1000.0) / float(n_steps)
            for idx in range(1, n_steps + 1):
                frac = idx / float(n_steps)
                # Quadratic ease-out: quick initial pull past Unity pixelDragThreshold, gentle drop-in
                eased = 1.0 - (1.0 - frac) * (1.0 - frac)
                cx = int(round(sx + (ex - sx) * eased))
                cy = int(round(sy + (ey - sy) * eased))
                self._raw_move(cx, cy)
                time.sleep(step_sleep)
            time.sleep(0.075)
        finally:
            self._raw_up(button)
            self.held_inputs.discard(button)

        if park_after is not None:
            time.sleep(0.045)
            self._raw_move(int(park_after[0]), int(park_after[1]))

    def aim_and_cast(
        self,
        screen_x: int,
        screen_y: int,
        button: str = "mouse_left",
        hold_ms: int = 380,
        rel_dx: int = 0,
        rel_dy: int = 0,
    ) -> None:
        """Hold cast button, steer 3D cast reticle via relative mouse delta, then release to cast."""
        ix, iy, ih = int(screen_x), int(screen_y), int(hold_ms)
        rdx, rdy = int(rel_dx), int(rel_dy)
        self._pace()
        self._record(
            "aim_and_cast",
            button,
            x=ix,
            y=iy,
            hold_ms=ih,
            rel_dx=rdx,
            rel_dy=rdy,
        )
        if self.dry_run:
            return
        self._raw_down(button)
        self.held_inputs.add(button)
        try:
            total_s = max(0.18, ih / 1000.0)
            if rdx != 0 or rdy != 0:
                pre_s = min(0.18, total_s * 0.45)
                time.sleep(pre_s)
                steps = 3
                step_dx = int(round(rdx / steps))
                step_dy = int(round(rdy / steps))
                for _ in range(steps):
                    self._raw_move_relative(step_dx, step_dy)
                    time.sleep(0.035)
                rem = total_s - pre_s - (steps * 0.035)
                if rem > 0.02:
                    time.sleep(rem)
            else:
                time.sleep(total_s)
        finally:
            self._raw_up(button)
            self.held_inputs.discard(button)

    def move_to(self, screen_x: int, screen_y: int) -> None:
        """Move cursor to absolute screen coordinate (screen_x, screen_y) safely respecting dry_run."""
        ix, iy = int(screen_x), int(screen_y)
        self._record("move_to", "mouse", x=ix, y=iy)
        if self.dry_run:
            return
        self._raw_move(ix, iy)

    def move_relative(self, dx: int, dy: int) -> None:
        """Send relative mouse delta (dx, dy) for 3D camera rotation."""
        ix, iy = int(dx), int(dy)
        if ix == 0 and iy == 0:
            return
        self._record("move_relative", "mouse", dx=ix, dy=iy)
        if self.dry_run:
            return
        self._raw_move_relative(ix, iy)

    def replay_motion_batch(self, steps: list[dict[str, Any]]) -> None:
        """Smoothly replay a batch of recorded movement + camera-turn steps and release all keys on exit.

        Each step is {'keys': [...], 'dx': int, 'dy': int, 'duration_ms': int}.
        Distributes (dx, dy) evenly over ~20ms slices with zero integer rounding loss so 3D camera
        steering matches the original recorded coastline angle accurately.
        """
        if not steps:
            return
        total_dx = sum(int(s.get("dx", 0)) for s in steps)
        total_dy = sum(int(s.get("dy", 0)) for s in steps)
        total_ms = sum(int(s.get("duration_ms", 0)) for s in steps)
        all_keys = sorted({str(k).lower() for s in steps for k in s.get("keys", [])})
        self._record(
            "replay_batch",
            "+".join(all_keys) or "camera",
            steps=len(steps),
            duration_ms=total_ms,
            dx=total_dx,
            dy=total_dy,
        )
        if self.dry_run:
            return

        active: set[str] = set()
        try:
            for step in steps:
                desired = {str(k).strip().lower() for k in step.get("keys", []) if str(k).strip()}
                for k in list(active - desired):
                    self._raw_up(k)
                    self.held_inputs.discard(k)
                    active.discard(k)
                for k in sorted(desired - active):
                    self._raw_down(k)
                    self.held_inputs.add(k)
                    active.add(k)

                dur_ms = max(15, int(step.get("duration_ms", 40)))
                dx = int(step.get("dx", 0))
                dy = int(step.get("dy", 0))
                slices = max(1, min(25, int(round(dur_ms / 20.0))))
                slice_sec = (dur_ms / 1000.0) / float(slices)

                sent_x = 0
                sent_y = 0
                for idx in range(1, slices + 1):
                    target_x = int(round(dx * idx / float(slices)))
                    target_y = int(round(dy * idx / float(slices)))
                    step_x = target_x - sent_x
                    step_y = target_y - sent_y
                    if step_x or step_y:
                        self._raw_move_relative(step_x, step_y)
                        sent_x = target_x
                        sent_y = target_y
                    time.sleep(slice_sec)
        finally:
            for k in list(active):
                try:
                    self._raw_up(k)
                except Exception:
                    pass
                self.held_inputs.discard(k)

    def release_all(self) -> None:
        """Emergency release of every currently held key or mouse button."""
        for binding in list(self.held_inputs):
            self.held_inputs.discard(binding)
            self._record("release_all", binding)
            if not self.dry_run:
                try:
                    self._raw_up(binding)
                except Exception:
                    pass

    @abstractmethod
    def _raw_down(self, binding: str) -> None:
        pass

    @abstractmethod
    def _raw_up(self, binding: str) -> None:
        pass

    @abstractmethod
    def _raw_move(self, screen_x: int, screen_y: int) -> None:
        pass

    @abstractmethod
    def _raw_move_relative(self, dx: int, dy: int) -> None:
        pass


class WindowsSendInputController(InputController):
    """Sends standard Windows keyboard scan-codes & mouse events via Win32 SendInput."""

    def _send_input(self, inp: Any) -> bool:
        if not IS_WINDOWS:
            raise RuntimeError("WindowsSendInputController requires Windows.")
        ctypes.set_last_error(0)
        sent = int(_user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp)))
        if sent == 0:
            err = ctypes.get_last_error()
            self.blocked_count += 1
            if err == 5:
                self.last_error = (
                    "Windows chặn SendInput (Error 5 - Access Denied). "
                    "Game đang chạy quyền Administrator — hãy chạy run_windows.bat bằng Run as administrator!"
                )
            else:
                self.last_error = f"Windows SendInput trả về 0 (Win32 error={err})."
            return False
        self.last_error = ""
        return True

    def _raw_down(self, binding: str) -> None:
        b = binding.strip().lower()
        if b == "mouse_left":
            inp = _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN)))
            self._send_input(inp)
            return
        if b == "mouse_right":
            inp = _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_RIGHTDOWN)))
            self._send_input(inp)
            return
        vk = key_name_to_vk(b)
        scan = _user32.MapVirtualKeyW(vk, 0)
        flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if b in ("left", "up", "right", "down", "insert") else 0)
        inp = _INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags)),
        )
        self._send_input(inp)

    def _raw_up(self, binding: str) -> None:
        b = binding.strip().lower()
        if b == "mouse_left":
            inp = _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP)))
            self._send_input(inp)
            return
        if b == "mouse_right":
            inp = _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_RIGHTUP)))
            self._send_input(inp)
            return
        vk = key_name_to_vk(b)
        scan = _user32.MapVirtualKeyW(vk, 0)
        flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP | (
            KEYEVENTF_EXTENDEDKEY if b in ("left", "up", "right", "down", "insert") else 0
        )
        inp = _INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags)),
        )
        self._send_input(inp)

    def _raw_move(self, screen_x: int, screen_y: int) -> None:
        if not IS_WINDOWS:
            raise RuntimeError("WindowsSendInputController requires Windows.")
        ix, iy = int(screen_x), int(screen_y)
        _user32.SetCursorPos(ix, iy)
        # Send virtual-desktop absolute SendInput move so Unity UI EventSystem registers PointerEnter
        # accurately in windowed mode (e.g. 1280x720) and on multi-monitor / DPI-scaled desktops.
        vx = int(_user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(_user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(_user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        vh = int(_user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if vw <= 0 or vh <= 0:
            vx, vy = 0, 0
            vw = max(1, int(_user32.GetSystemMetrics(0)))
            vh = max(1, int(_user32.GetSystemMetrics(1)))
            flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
        else:
            flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        abs_x = max(0, min(65535, int(round((ix - vx) * 65535.0 / float(max(1, vw - 1))))))
        abs_y = max(0, min(65535, int(round((iy - vy) * 65535.0 / float(max(1, vh - 1))))))
        inp = _INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=_MOUSEINPUT(dx=abs_x, dy=abs_y, dwFlags=flags)),
        )
        self._send_input(inp)
        # Re-assert exact pixel coordinates after SendInput in case of 125%/150% fractional DPI rounding
        _user32.SetCursorPos(ix, iy)

    def _raw_move_relative(self, dx: int, dy: int) -> None:
        inp = _INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=_MOUSEINPUT(dx=int(dx), dy=int(dy), dwFlags=MOUSEEVENTF_MOVE)),
        )
        self._send_input(inp)


class MockInputController(InputController):
    """Records all input actions in memory without touching the OS."""

    def __init__(self, dry_run: bool = False, min_interval_ms: int = 0, jitter_ms: int = 0) -> None:
        super().__init__(dry_run=dry_run, min_interval_ms=min_interval_ms, jitter_ms=jitter_ms)
        self.raw_events: list[tuple[str, Any]] = []

    def _raw_down(self, binding: str) -> None:
        self.raw_events.append(("down", binding))

    def _raw_up(self, binding: str) -> None:
        self.raw_events.append(("up", binding))

    def _raw_move(self, screen_x: int, screen_y: int) -> None:
        self.raw_events.append(("move", (screen_x, screen_y)))

    def _raw_move_relative(self, dx: int, dy: int) -> None:
        self.raw_events.append(("move_rel", (int(dx), int(dy))))
