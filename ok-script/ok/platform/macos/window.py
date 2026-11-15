"""ScreenCaptureKit-backed macOS application-window discovery and geometry."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Pattern

from ok.platform.macos.helper import MacOSHelper
from ok.util.logger import Logger

logger = Logger.get_logger(__name__)


@dataclass(frozen=True)
class MacWindowInfo:
    """Serializable geometry and application identity for one macOS window."""

    window_id: int
    pid: int
    bundle_id: str
    owner_name: str
    title: str
    x: float
    y: float
    width: float
    height: float
    on_screen: bool
    active: bool
    # Normal app windows sit on layer 0; the menu bar, Dock and floating widgets do not,
    # which is how the game's extra windows are told apart from its content window.
    layer: int = 0

    @classmethod
    def from_dict(cls, value: dict) -> "MacWindowInfo":
        return cls(
            window_id=int(value.get("windowID", 0)),
            pid=int(value.get("pid", 0)),
            bundle_id=str(value.get("bundleIdentifier") or ""),
            owner_name=str(value.get("ownerName") or ""),
            title=str(value.get("title") or ""),
            x=float(value.get("x", 0)),
            y=float(value.get("y", 0)),
            width=float(value.get("width", 0)),
            height=float(value.get("height", 0)),
            on_screen=bool(value.get("onScreen", False)),
            active=bool(value.get("active", False)),
            layer=int(value.get("layer", 0) or 0),
        )


def _matches(value: str, candidates: list[str | Pattern[str]]) -> bool:
    if not candidates:
        return True
    value_folded = value.casefold()
    for candidate in candidates:
        if hasattr(candidate, "search"):
            if candidate.search(value):
                return True
        elif str(candidate).casefold() == value_folded:
            return True
    return False


class MacWindow:
    """Track one macOS game window while preserving the HwndWindow-facing API."""

    def __init__(
        self,
        exit_event,
        bundle_id: str | list[str] | None = None,
        title: str | Pattern[str] | list[str | Pattern[str]] | None = None,
        owner_name: str | list[str] | None = None,
        *,
        helper: MacOSHelper | None = None,
        global_config=None,
        device_manager=None,
        poll_interval: float = 0.5,
        auto_focus: bool = True,
    ):
        self.app_exit_event = exit_event
        self.stop_event = threading.Event()
        self._refresh_lock = threading.Lock()
        self.helper = helper or MacOSHelper()
        self.device_manager = device_manager
        self.global_config = global_config
        self.poll_interval = poll_interval
        # macOS input is foreground-only, so a task silently stops working the
        # moment the game loses focus. Re-activate it (throttled) while running.
        self.auto_focus = bool(auto_focus)
        self._last_focus_attempt = 0.0
        self._focus_attempts = 0
        self.bundle_ids = self._as_list(bundle_id)
        self.titles = self._as_list(title)
        self.owner_names = self._as_list(owner_name)
        self.window_id = 0
        self.hwnd = 0
        self.pid = 0
        self.bundle_id = ""
        self.owner_name = ""
        self.title = ""
        self.exe_full_path = None
        self.x = 0.0
        self.y = 0.0
        self.width = 0
        self.height = 0
        self.window_width = 0
        self.window_height = 0
        self.capture_width = 0
        self.capture_height = 0
        # Window geometry and Quartz input use points. Capture frames use pixels.
        # Keep `scaling` at 1 for Qt overlay geometry and expose the pixel ratio
        # separately so callers do not accidentally divide point coordinates twice.
        self.scaling = 1.0
        self.capture_scaling = 1.0
        self.real_x_offset = 0
        self.real_y_offset = 0
        self.real_width = 0
        self.real_height = 0
        self.exists = False
        self.visible = False
        self.pos_valid = False
        self.frame_aspect_ratio = 0
        self.hwnds = []
        self.top_hwnd = 0
        self._last_error = 0.0
        self.do_update_window_size()
        # Windows that the compositor will not hand an image for (splash screens,
        # dead ids). They can still be listed, and the old selection preferred the
        # current id forever, so the capture kept retrying a window that never yields
        # a frame (measured: 30 failures in a row on id 4825 while 4819 worked).
        self._unusable_windows = {}
        self.thread = threading.Thread(
            target=self.update_window_size,
            daemon=True,
            name="macos-window-update",
        )
        self.thread.start()

    @staticmethod
    def _as_list(value):
        if value is None:
            return []
        return value if isinstance(value, list) else [value]

    @property
    def capture_target_signature(self):
        return (
            self.window_id,
            self.pid,
            self.x,
            self.y,
            self.width,
            self.height,
        )

    @property
    def hwnd_title(self):
        return self.title

    def update_window(
        self,
        title=None,
        bundle_id=None,
        owner_name=None,
        **_ignored,
    ):
        if title is not None:
            self.titles = self._as_list(title)
        if bundle_id is not None:
            self.bundle_ids = self._as_list(bundle_id)
        if owner_name is not None:
            self.owner_names = self._as_list(owner_name)
        self.do_update_window_size()

    def update_frame_size(self, width: int, height: int):
        self.capture_width = int(width)
        self.capture_height = int(height)
        if width > 0 and height > 0:
            self.frame_aspect_ratio = width / height
            point_scale_x = self.width / width if self.width else 1.0
            self.capture_scaling = (
                1.0 / point_scale_x if point_scale_x else 1.0
            )

    def _unusable(self) -> dict:
        # Built lazily so the test doubles that bypass __init__ still work.
        store = getattr(self, '_unusable_windows', None)
        if store is None:
            store = {}
            self._unusable_windows = store
        return store

    def invalidate_window(self, window_id: int | None = None) -> None:
        """Remember that a window cannot be captured, so it is not selected again."""
        target = window_id or self.window_id
        if not target:
            return
        self._unusable()[int(target)] = time.monotonic()
        logger.info(f'macOS window {target} cannot be captured, excluding it for now')

    def _usable_window(self, window_id: int) -> bool:
        store = self._unusable()
        stamp = store.get(int(window_id))
        if stamp is None:
            return True
        if time.monotonic() - stamp > 30.0:
            del store[int(window_id)]
            return True
        return False

    def _select_window(self, windows: list[MacWindowInfo]) -> MacWindowInfo | None:
        selected = []
        candidates = [window for window in windows if window.width > 10 and window.height > 10]
        # Normal app windows are on layer 0; the menu bar, the Dock, notification banners
        # and floating widgets are not, and the game keeps a menu-bar-sized window around
        # (1728x33) that used to be picked up. Layer 0 wins when there is one.
        normal_layer = [window for window in candidates if getattr(window, 'layer', 0) == 0]
        if normal_layer:
            candidates = normal_layer
        on_screen = [window for window in candidates if getattr(window, 'on_screen', False)]
        # Prefer windows that are actually on screen: a stale entry for a window that
        # is gone (or hidden) made is_foreground() false forever, so the port kept
        # re-activating the game and never acted ("the bot just stands there").
        for window in (on_screen or candidates):
            if window.width <= 10 or window.height <= 10:
                continue
            if not self._usable_window(window.window_id):
                continue
            if self.bundle_ids and not _matches(window.bundle_id, self.bundle_ids):
                continue
            if self.owner_names and not _matches(window.owner_name, self.owner_names):
                continue
            if self.titles and not _matches(window.title, self.titles):
                continue
            selected.append(window)
        if not selected:
            return None
        # The game keeps several windows around (a content window, title strips, and
        # sometimes a full-screen-sized one), and picking the wrong one is silently
        # destructive: the canvas locks onto it and every detection fails. The size of
        # the last window that actually worked is the most reliable discriminator, so it
        # wins over "largest area".
        known = getattr(self, '_known_good_size', None)

        def size_matches(item):
            if not known:
                return False
            width, height = known
            return (abs(item.width - width) <= max(8, width * 0.05)
                    and abs(item.height - height) <= max(8, height * 0.05))

        selected.sort(
            key=lambda item: (
                size_matches(item),
                item.window_id == self.window_id,
                item.active,
                item.on_screen,
                item.width * item.height,
            ),
            reverse=True,
        )
        chosen = selected[0]
        if size_matches(chosen):
            logger.debug(f'window {chosen.window_id} matches the last working size {known}')
        return chosen

    def remember_good_size(self, width, height):
        """Record the size of a window that just produced a usable frame."""
        if width and height and (width, height) != getattr(self, '_known_good_size', None):
            self._known_good_size = (width, height)
            logger.debug(f'remembering working window size {width}x{height}')

    def find(self) -> MacWindowInfo | None:
        windows = [
            MacWindowInfo.from_dict(item)
            for item in self.helper.list_windows(on_screen_only=False)
        ]
        found = self._select_window(windows)
        if found is not None and found.on_screen:
            return found
        # The in-process list can report this client's windows as off screen even when
        # they are plainly visible (measured: all of them), and then is_foreground() can
        # never be true. Ask the helper, which uses ScreenCaptureKit, but not on every
        # poll - it costs a process spawn.
        now = time.monotonic()
        if now - getattr(self, '_helper_list_at', 0.0) < 2.0:
            return found
        self._helper_list_at = now
        helper_windows = [
            MacWindowInfo.from_dict(item)
            for item in self.helper.list_windows_via_helper()
        ]
        helper_found = self._select_window(helper_windows)
        if helper_found is not None and helper_found.on_screen:
            logger.debug(f'using the helper window list, window {helper_found.window_id} is on screen')
            return helper_found
        return found

    def do_update_window_size(self):
        if not self._refresh_lock.acquire(blocking=False):
            return
        try:
            found = self.find()
            old_geometry = (
                self.visible,
                self.x,
                self.y,
                self.width,
                self.height,
                self.window_id,
            )
            if found is None:
                # Keep nothing stale around: a leftover id made is_foreground() false
                # forever (and the capture retry the same dead window), which looked
                # exactly like "the bot does nothing".
                if self.window_id:
                    logger.info(f'tracked macOS window {self.window_id} is gone')
                self.window_id = 0
                self.hwnd = 0
                self.exists = False
                self.visible = False
                self.pos_valid = False
                return
            self.window_id = found.window_id
            self.hwnd = found.window_id
            self.pid = found.pid
            self.bundle_id = found.bundle_id
            self.owner_name = found.owner_name
            self.title = found.title
            self.x = found.x
            self.y = found.y
            self.width = round(found.width)
            self.height = round(found.height)
            self.window_width = self.width
            self.window_height = self.height
            self.real_width = self.width
            self.real_height = self.height
            self.exists = True
            self.visible = found.active
            self.pos_valid = found.on_screen
            new_geometry = (
                self.visible,
                self.x,
                self.y,
                self.width,
                self.height,
                self.window_id,
            )
            if new_geometry != old_geometry:
                self._emit_window_update()
        except Exception as exc:
            if time.monotonic() - self._last_error > 5:
                logger.error(f"macOS window refresh failed: {exc}")
                self._last_error = time.monotonic()
        finally:
            self._refresh_lock.release()

    def _emit_window_update(self):
        try:
            from ok.gui.Communicate import communicate

            communicate.window.emit(
                self.visible,
                self.x,
                self.y,
                self.window_width,
                self.window_height,
                self.width,
                self.height,
                self.scaling,
            )
        except ImportError:
            pass

    def update_window_size(self):
        while not self.app_exit_event.is_set() and not self.stop_event.is_set():
            try:
                self.do_update_window_size()
            except Exception as error:  # noqa: BLE001 - the tracker must never die
                # A single helper timeout used to kill this thread, which left
                # window_id pointing at a window that no longer existed and made
                # every later capture fail with "returned no image".
                logger.warning(f'macOS window refresh failed, retrying: {error}')
            self.stop_event.wait(self.poll_interval)

    def get_abs_cords(self, x: float, y: float) -> tuple[float, float]:
        """Convert captured-frame pixels to global macOS point coordinates."""
        source_width = self.capture_width or self.width or 1
        source_height = self.capture_height or self.height or 1
        return (
            self.x + x * self.width / source_width,
            self.y + y * self.height / source_height,
        )

    def get_top_window_cords(self, x, y):
        return x, y

    def is_foreground(self):
        return self.exists and self.visible and self.pos_valid

    def bring_to_front(self):
        # Always refresh first: the tracked pid/window can be from a previous game
        # instance, and activating a dead pid never brings the new one forward.
        self.do_update_window_size()
        if not self.pid:
            return False
        result = self.helper.run("activate", self.pid, check=False)
        if result.returncode == 0:
            self.do_update_window_size()
            return True
        # NSRunningApplication.activateWithOptions is refused once the process is a
        # known TCC client but has no Accessibility grant ("Failed to activate"), so
        # fall back to LaunchServices activation, which needs no permission at all.
        logger.info(
            f"helper activation refused ({result.stderr.strip() or 'unknown reason'}); "
            "asking LaunchServices to activate the game")
        if self._activate_via_launch_services():
            return True
        return False

    def _activate_via_launch_services(self) -> bool:
        import subprocess

        candidates = []
        if self.bundle_id:
            candidates.append(['open', '-b', self.bundle_id])
        if self.owner_name:
            candidates.append(['open', '-a', self.owner_name])
        for command in candidates:
            try:
                completed = subprocess.run(command, capture_output=True, text=True, timeout=5)
            except Exception as error:  # noqa: BLE001
                logger.debug(f"{command} failed: {error}")
                continue
            if completed.returncode != 0:
                logger.debug(f"{command} returned {completed.returncode}: {completed.stderr.strip()}")
                continue
            # Activation is asynchronous; give the window server a moment, then
            # report the truth from the refreshed geometry.
            for _ in range(6):
                time.sleep(0.05)
                self.do_update_window_size()
                if self.is_foreground():
                    return True
            return False
        return False

    def ensure_foreground(self, min_interval: float = 2.0) -> bool:
        """Keep the game in front, because macOS input is foreground-only.

        Returns True when the tracked app is (now) frontmost. Re-activation is
        throttled so a user who deliberately switched away is not fought for
        focus every frame.
        """
        if self.is_foreground():
            self._focus_attempts = 0
            return True
        if not self.auto_focus or not self.exists:
            return False
        now = time.monotonic()
        if now - self._last_focus_attempt < max(0.1, float(min_interval)):
            return False
        self._last_focus_attempt = now
        self._focus_attempts += 1
        # A task that needs the game in front will retry every few seconds; logging
        # each retry buries the log when the user is working in another app, so only
        # the first one and every tenth after that are reported.
        if self._focus_attempts == 1 or self._focus_attempts % 10 == 0:
            logger.info(f"macOS game window is not in front, activating it again "
                        f"(attempt {self._focus_attempts})")
        return self.bring_to_front()

    def try_resize_to(self, _resize_to):
        """Window resizing is deliberately not part of the foreground MVP."""
        return False

    def stop(self):
        self.stop_event.set()

    def __str__(self):
        return (
            f"macos_{self.bundle_id}_{self.owner_name}_{self.title}_"
            f"{self.width}x{self.height}_{self.window_id}"
        )
