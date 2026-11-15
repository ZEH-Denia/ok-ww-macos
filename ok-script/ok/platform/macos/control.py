"""Stop controls for the foreground-only macOS backend.

On Windows the Qt GUI registers a global Start/Stop hotkey through
``RegisterHotKey``. macOS has no equivalent Win32 call, and while a task runs the
game owns the foreground, so the GUI cannot be clicked. This module provides two
independent ways out:

* ``corner_failsafe`` -- polls the cursor and stops when the user slams it into
  the top-left corner. Needs no permission beyond what input already needs.
* ``stop_hotkey``     -- a ``CGEventTap`` listening for one function key. The tap
  is throttled and purely a stop signal, never a keyboard recorder. If macOS
  denies the tap (Input Monitoring not granted), the corner failsafe remains.
"""

from __future__ import annotations

import threading
import time

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

# Quartz virtual key codes for the keys OK-WW offers in its settings.
KEY_CODES = {
    "f9": 101,
    "f10": 109,
    "f11": 103,
    "f12": 111,
}

CORNER_SIZE = 5


class StopController:
    """Watch for a manual stop request while a task is running."""

    def __init__(self, exit_event, on_stop, *, hotkey: str | None = "F9",
                 corner_failsafe: bool = True, poll_interval: float = 0.2,
                 on_hotkey=None):
        self.exit_event = exit_event
        self.on_stop = on_stop
        # The hotkey mirrors the Windows Start/Stop toggle; the corner failsafe
        # only ever stops, so it cannot restart a task by accident.
        self.on_hotkey = on_hotkey or on_stop
        self.hotkey = (hotkey or "").strip().lower() or None
        self.corner_failsafe = bool(corner_failsafe)
        self.poll_interval = max(0.05, float(poll_interval))
        self._stopped = False
        self._stop_fired = False
        self._last_hotkey = 0.0
        self._thread: threading.Thread | None = None
        self._hotkey_tap = None
        self._tap_thread: threading.Thread | None = None
        self.hotkey_active = False
        self.trigger = ""

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread is not None:
            return
        if not self.corner_failsafe and not self.hotkey:
            logger.info("macOS stop controls are disabled")
            return
        if self.hotkey:
            self._start_hotkey_tap()
        self._thread = threading.Thread(target=self._watch, daemon=True, name="macos-stop-watch")
        self._thread.start()
        logger.info(
            f"macOS stop controls active (hotkey={self.hotkey if self.hotkey_active else None}, "
            f"corner_failsafe={self.corner_failsafe})"
        )

    def stop(self) -> None:
        self._stopped = True
        if self._hotkey_tap is not None:
            try:
                import Quartz

                Quartz.CFMachPortInvalidate(self._hotkey_tap[1])
            except Exception:  # noqa: BLE001 - teardown must never raise
                pass

    # ----------------------------------------------------------------- hotkey tap
    def _start_hotkey_tap(self) -> None:
        key_code = KEY_CODES.get(self.hotkey)
        if key_code is None:
            logger.warning(f"unsupported macOS stop hotkey {self.hotkey!r}, expected one of {list(KEY_CODES)}")
            self.hotkey = None
            return
        try:
            import Quartz
        except ImportError:
            logger.warning("pyobjc Quartz is unavailable; stop hotkey disabled")
            self.hotkey = None
            return

        def handler(_proxy, event_type, event, _refcon):
            if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                return event
            if event_type == Quartz.kCGEventKeyDown:
                if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode) == key_code:
                    self.request_toggle(f"hotkey {self.hotkey}")
            return event

        mask = 1 << Quartz.kCGEventKeyDown
        try:
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault,
                mask,
                handler,
                None,
            )
        except Exception as error:  # noqa: BLE001
            logger.warning(f"could not create the stop hotkey tap: {error}")
            tap = None
        if not tap:
            logger.warning(
                "macOS refused the stop hotkey tap (grant Input Monitoring if you want it); "
                "the corner failsafe still works"
            )
            self.hotkey = None
            return

        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._hotkey_tap = (tap, source)

        def run_tap():
            loop = Quartz.CFRunLoopGetCurrent()
            Quartz.CFRunLoopAddSource(loop, source, Quartz.kCFRunLoopCommonModes)
            Quartz.CGEventTapEnable(tap, True)
            while not self._stopped and not self.exit_event.is_set():
                Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, 0.5, False)

        self._tap_thread = threading.Thread(target=run_tap, daemon=True, name="macos-stop-hotkey")
        self._tap_thread.start()
        self.hotkey_active = True

    # --------------------------------------------------------------- corner poll
    def _watch(self) -> None:
        while not self._stopped and not self.exit_event.is_set():
            if self.corner_failsafe and self.cursor_in_corner():
                self.request_stop("mouse moved to the top-left corner")
                return
            self.exit_event.wait(self.poll_interval)

    @staticmethod
    def cursor_in_corner() -> bool:
        try:
            import Quartz

            point = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
            return point.x <= CORNER_SIZE and point.y <= CORNER_SIZE
        except Exception:  # noqa: BLE001 - never let the failsafe crash a task
            return False

    # ---------------------------------------------------------------------- stop
    def request_stop(self, reason: str) -> None:
        """One-shot stop, used by the corner failsafe."""
        if self._stop_fired:
            return
        self._stop_fired = True
        self._fire(reason, self.on_stop)

    def request_toggle(self, reason: str) -> None:
        """Start/Stop toggle, used by the hotkey; debounced against key repeat."""
        now = time.monotonic()
        if now - self._last_hotkey < 0.5:
            return
        self._last_hotkey = now
        self._fire(reason, self.on_hotkey)

    def _fire(self, reason: str, callback) -> None:
        self.trigger = reason
        logger.warning(f"macOS stop control fired: {reason}")
        try:
            callback()
        except Exception as error:  # noqa: BLE001
            logger.error(f"macOS stop handler failed: {error}")


def install_stop_controls(app_config: dict, exit_event, on_stop, on_hotkey=None) -> StopController | None:
    """Create and start the stop controls described by the macOS config block."""
    import sys

    if sys.platform != "darwin":
        return None
    macos_config = app_config.get("macos")
    if not macos_config:
        return None
    if not (macos_config.get("stop_hotkey") or macos_config.get("corner_failsafe", True)):
        return None
    controller = StopController(
        exit_event,
        on_stop,
        hotkey=macos_config.get("stop_hotkey", "F9"),
        corner_failsafe=macos_config.get("corner_failsafe", True),
        on_hotkey=on_hotkey,
    )
    controller.start()
    return controller
