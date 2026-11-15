"""In-process CoreGraphics capture backend for macOS.

Preferred over the ScreenCaptureKit backend on machines where ``SCStream`` fails
(it dies with ``SCStreamErrorDomain -3805`` on this build without ever delivering a
frame) and over the ``screencapture(1)`` fallback, which costs a process spawn per
frame (4.3 FPS measured versus 119 FPS in-process).

Measured on a live client: capture 8.4 ms/frame for a 1728x1182 window, and the
delivered frames match ok-ww's templates at the expected positions.
"""

from __future__ import annotations

import threading
import time

import cv2
import numpy as np

from ok.device.capture_methods.base import BaseCaptureMethod
from ok.device.capture_methods.macos_canvas import MacCanvasMapping
from ok.platform.macos.cgwindow import capture_window_image, quartz_available
from ok.platform.macos.window import MacWindow
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)


class CGWindowListCaptureMethod(MacCanvasMapping, BaseCaptureMethod):
    """Pull frames from the window itself, inside this process."""

    name = "CGWindowList"
    description = "In-process CoreGraphics window capture"

    def __init__(
        self,
        mac_window: MacWindow,
        exit_event,
        *,
        helper=None,
        fps: int = 30,
        capture_scale: float = 2.0,
        canvas_mode: str = "auto",
        **kwargs,
    ):
        super().__init__()
        self.mac_window = mac_window
        self.exit_event = exit_event
        self.helper = helper or mac_window.helper
        self.fps = max(1, int(fps))
        self.init_canvas(canvas_mode, capture_scale)
        self._latest_frame: np.ndarray | None = None
        self._latest_signature: int | None = None
        self._frame_sequence = 0
        self._last_frame_at = 0.0
        self._last_capture_at = 0.0
        self._capture_failures = 0
        self._frame_lock = threading.Lock()
        self._logged_geometry = False

    # ------------------------------------------------------------------ capture
    def _scale_native(self, frame: np.ndarray) -> np.ndarray:
        """Downscale the native capture the way SCStream's scale argument would."""
        scale = self.capture_scale
        if scale <= 0:
            return frame
        target_width = getattr(self.mac_window, 'width', 0)
        if not target_width:
            return frame
        target_width = int(round(target_width * scale))
        if target_width <= 0 or target_width == frame.shape[1]:
            return frame
        ratio = target_width / frame.shape[1]
        return cv2.resize(frame, (target_width, max(1, int(round(frame.shape[0] * ratio)))),
                          interpolation=cv2.INTER_AREA)

    def do_get_frame(self):
        if self.exit_event is not None and self.exit_event.is_set():
            return None

        # Pace from the start of the previous frame, so the capture and conversion
        # work counts towards the interval instead of adding to it (a 22 ms capture
        # otherwise yields ~18 FPS against a 30 FPS target).
        interval = 1.0 / self.fps
        now = time.monotonic()
        elapsed = now - self._last_capture_at
        if elapsed < interval:
            time.sleep(interval - elapsed)
        self._last_capture_at = time.monotonic()

        failed_id = self.mac_window.window_id
        expected = None
        try:
            width = getattr(self.mac_window, 'width', 0) or 0
            height = getattr(self.mac_window, 'height', 0) or 0
            if width and height:
                # Quartz hands back the window at the display's pixel density, which is
                # what capture_scale records; the fallback must match it.
                scale = float(getattr(self, 'capture_scale', 2.0) or 2.0)
                expected = (int(round(width * scale)), int(round(height * scale)))
        except Exception:  # noqa: BLE001 - a missing size only skips the check
            expected = None
        native = capture_window_image(failed_id, expect_size=expected)
        if native is None:
            self._capture_failures += 1
            if self._capture_failures in (1, 30, 300):
                logger.warning(
                    f"CGWindowList returned no image for window {self.mac_window.window_id} "
                    f"({self._capture_failures} times); is the window minimized or gone?")
            if self._capture_failures % max(1, self.fps // 2) == 0:
                # An off-screen window cannot be captured: ask for it back, which
                # is also what the task needs for input to be delivered.
                ensure = getattr(self.mac_window, 'ensure_foreground', None)
                if callable(ensure):
                    ensure(1.0)
            if self._capture_failures in (1, 5, 25, 100):
                # Re-select immediately: waiting for the poll left the bot blind for
                # seconds (and a whole run failed) when a stale id was tracked. The
                # window is only blacklisted after a run of failures - one failure is
                # normal while a screen transition is happening, and blacklisting on
                # the first one made the tracker bounce to another transient window.
                if self._capture_failures >= 5:
                    invalidate = getattr(self.mac_window, 'invalidate_window', None)
                    if callable(invalidate):
                        invalidate(failed_id)
                refresh = getattr(self.mac_window, 'do_update_window_size', None)
                if callable(refresh):
                    try:
                        refresh()
                    except Exception as error:  # noqa: BLE001
                        logger.debug(f'window re-selection failed: {error}')
                # The tracked id may be a window that has since gone away (a startup
                # or splash window): re-select synchronously instead of waiting for
                # the poll, and keep the log honest about which id is being tried.
                refresh = getattr(self.mac_window, 'do_update_window_size', None)
                if callable(refresh):
                    try:
                        refresh()
                    except Exception as error:  # noqa: BLE001
                        logger.debug(f'window re-selection failed: {error}')
                    if self.mac_window.window_id != failed_id:
                        logger.info(f'capture target changed {failed_id} -> '
                                    f'{self.mac_window.window_id}, retrying')
            return self._latest_frame

        self._capture_failures = 0
        # The window must know the frame size it is being captured at, because clicks
        # convert frame pixels back to window points with it: a stale (point sized)
        # value silently puts every click at half distance from the window origin.
        self.mac_window.update_frame_size(native.shape[1], native.shape[0])
        # A frame that arrived is proof the window is the right one: remember its size so
        # the tracker prefers it over the game's other windows (see _select_window).
        remember = getattr(self.mac_window, 'remember_good_size', None)
        if callable(remember):
            scale = float(getattr(self, 'capture_scale', 2.0) or 2.0)
            remember(int(round(native.shape[1] / scale)), int(round(native.shape[0] / scale)))
        frame = self._scale_native(native)
        canvas = self._normalize_content_frame(frame)
        if not self._logged_geometry:
            self._logged_geometry = True
            logger.info(
                f"CGWindowList capture active: native {native.shape[1]}x{native.shape[0]} → "
                f"canvas {canvas.shape[1]}x{canvas.shape[0]} ({self.canvas_transform['mode']})")

        with self._frame_lock:
            self._latest_frame = canvas
            self._latest_signature = self._frame_signature(canvas)
            self._frame_sequence += 1
            self._last_frame_at = time.monotonic()
        return canvas

    # ------------------------------------------------------------- backend API
    def connected(self):
        return bool(getattr(self.mac_window, 'exists', False) and self._capture_failures < 5)

    def clickable(self):
        return self.mac_window.is_foreground()

    def note_interaction(self):
        """Frames are always pulled fresh, so nothing to schedule."""

    @property
    def hwnd_window(self):
        return self.mac_window

    @property
    def window(self):
        return self.mac_window

    def close(self):
        self._latest_frame = None
        self._canvas_candidate_size = (0, 0)


def cgwindow_available() -> bool:
    return quartz_available()
