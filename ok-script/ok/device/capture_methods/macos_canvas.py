"""16:9 canvas mapping shared by the macOS capture backends.

A Mac runs the client at the display's own ratio (16:10.3 on a MacBook) while the
OK-WW templates were authored for 16:9, and a windowed client is captured together
with its title bar. Both backends must therefore agree on how a captured frame is
mapped onto the canvas the matcher expects: crop the window chrome, crop detected
letterbox bars, or pad the sides, and publish the geometry so template coordinates
and clicks can be translated back.
"""

from __future__ import annotations

import os
import time
import zlib
from pathlib import Path

import numpy as np

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)


class MacCanvasMapping:
    """Map a captured macOS window onto the 16:9 canvas the templates expect."""

    # How many consecutive frames must agree on the canvas mode before it is
    # locked (a cut-scene fade to black must not lock it in), and the hard cap on
    # how many frames may be inspected before falling back to the current vote.
    _CANVAS_STABLE_FRAMES = 3
    _CANVAS_MAX_PRIME_FRAMES = 30
    # Frames below this size are not in-game geometry (synthetic test frames,
    # window thumbnails) and are passed through untouched.
    _MIN_CANVAS_WIDTH = 320
    _MIN_CANVAS_HEIGHT = 180
    # Bars smaller than this are window chrome / rounding, not letterboxing.
    _MIN_LETTERBOX_BARS = 4
    # The macOS title bar is ~28pt; a 2x capture makes it ~56px.
    _MIN_CHROME_ROWS = 12
    _MAX_CHROME_ROWS = 64
    # How long a session keeps looking for the window chrome after locking the
    # canvas (a game that was still loading when the first frames arrived).
    _CHROME_PROBE_SECONDS = 30.0

    def init_canvas(self, canvas_mode: str = "auto", capture_scale: float = 0.0) -> None:
        self.capture_scale = max(0.0, float(capture_scale or 0.0))
        # 0 keeps the screen's native pixel density (Retina 2x); 1.0 captures at
        # point resolution, i.e. the resolution OK-WW's templates are calibrated
        # against. Template matching cost scales with area, so 1.0 is the
        # recommended value on 2x displays.
        self.capture_scale = max(0.0, float(capture_scale or 0.0))
        # auto | none | crop_bars | pad_16_9 -- see _normalize_content_frame.
        canvas_mode = (canvas_mode or "auto").strip().lower()
        self.canvas_mode = canvas_mode if canvas_mode in ("auto", "none", "crop_bars", "pad_16_9") else "auto"
        self._content_top_rows = 0
        self._raw_frame_height = 0
        self._canvas_candidate_size = (0, 0)
        self._chrome_rows = 0
        self._chrome_probe = None
        self._chrome_streak = 0
        self._locked_bars = None
        self._chrome_probe_deadline = time.monotonic() + self._CHROME_PROBE_SECONDS
        self._chrome_cache = self._load_chrome_cache()
        self._canvas_decision = ""
        self._canvas_vote = ""
        self._canvas_vote_streak = 0
        self._canvas_votes_seen = 0
        self._canvas_transform = {
            "mode": "none",
            "crop_x": 0,
            "crop_y": 0,
            "offset_x": 0,
            "offset_y": 0,
            "raw_size": (0, 0),
            "canvas_size": (0, 0),
            "content_rect": (0, 0, 0, 0),
        }

    @staticmethod
    def _detect_top_border(frame: np.ndarray) -> int:
        """Detect a narrow black macOS window border above rendered content."""
        height = frame.shape[0]
        if height <= 1:
            return 0
        row_means = frame.mean(axis=(1, 2))
        non_black = np.flatnonzero(row_means > 2)
        if non_black.size == 0:
            return 0
        top = int(non_black[0])
        max_border = max(1, min(height // 10, 120))
        return top if 0 < top <= max_border else 0

    def _split_border(self, frame: np.ndarray) -> tuple[int, dict]:
        """Separate macOS window chrome from game letterboxing.

        A symmetric black band above and below the content is the game's own
        letterbox; a thin leading band with no matching bottom band is the window
        frame drawn by the compositor.
        """
        bars = self._measure_bars(frame)
        symmetric = (
            bars["top"] >= self._MIN_LETTERBOX_BARS
            and bars["bottom"] >= self._MIN_LETTERBOX_BARS
        )
        if not symmetric:
            # The compositor border over a borderless window is colour based and
            # reliable; the title bar needs cross-frame confirmation.
            chrome = self._detect_top_border(frame)
            if not chrome:
                chrome = self._confirm_chrome(frame, self._detect_title_bar(frame))
            if chrome:
                bars = self._measure_bars(frame[chrome:, :, :])
                return chrome, bars
        return 0, bars

    def _expected_chrome_rows(self, frame: np.ndarray) -> int:
        """Pixels a standard 28pt macOS title bar occupies in this capture."""
        window_points = getattr(self.mac_window, "width", 0) or 0
        if window_points <= 0:
            return 0
        pixels_per_point = frame.shape[1] / window_points
        return int(round(28 * pixels_per_point))

    def _detect_title_bar(self, frame: np.ndarray) -> int:
        """Detect the macOS window title bar, which the capture includes.

        A windowed client is captured together with its title bar, so the frame is
        taller than the render area and its ratio is wrong. Measured on a real
        864x591 capture the title bar looks like this::

            rows  0- 9  std ~3-8    flat chrome
            rows 10-23  std ~22     traffic lights + window title
            rows 24-31  std  0      flat chrome
            row     32  std ~44     game content starts

        so the detector looks for a *sharp, title-bar-sized* transition with a flat
        run immediately above it, instead of a fully flat strip (which a real title
        bar with its buttons never is). A flat sky at the top of a scene is rejected
        by the two-frame confirmation in ``_confirm_chrome``.
        """
        height, width = frame.shape[:2]
        if height < 80 or width < 80:
            return 0
        expected = self._expected_chrome_rows(frame)
        if expected <= 0:
            return 0
        # A standard title bar is ~28pt: accept a small window around that, which
        # keeps a deep flat band that belongs to the scene out.
        min_chrome = max(self._MIN_CHROME_ROWS, expected - 6)
        max_chrome = min(expected + 8, self._MAX_CHROME_ROWS)
        if max_chrome <= min_chrome:
            max_chrome = min_chrome + 1
        search = min(int(height * 0.15), max_chrome + 4)
        if search <= min_chrome:
            return 0
        grey = frame[:search + 1].mean(axis=2)
        row_std = grey.std(axis=1)
        content_limit = 14.0
        flat_limit = 10.0
        for index in range(min_chrome, min(search, max_chrome + 1)):
            if row_std[index] < content_limit:
                continue
            if float(row_std[index]) - float(row_std[index - 1]) < 6.0:
                continue
            # The rows right above the content must be flat chrome (not scenery).
            run = 0
            cursor = index - 1
            while cursor >= 0 and row_std[cursor] <= flat_limit:
                run += 1
                cursor -= 1
            if run < max(4, index // 4):
                continue
            return index
        return 0

    def _confirm_chrome(self, frame: np.ndarray, candidate: int) -> int:
        """Confirm a chrome candidate across frames.

        Window chrome never changes while the game keeps rendering, so a strip that
        stays pixel-identical while the rows below it move is chrome; a uniform
        band that belongs to the scene moves with it. If the scene is static the
        candidate is accepted after ``_CANVAS_STABLE_FRAMES`` identical frames.
        """
        if candidate <= 0:
            self._chrome_probe = None
            self._chrome_streak = 0
            return 0
        strip = frame[:candidate].mean(axis=(1, 2))
        below = frame[candidate:candidate + max(8, candidate)].mean(axis=(1, 2))
        probe = self._chrome_probe
        self._chrome_probe = (candidate, strip, below)
        if probe is not None and abs(probe[0] - candidate) <= 2:
            self._chrome_streak += 1
            strip_diff = float(np.abs(strip - probe[1]).mean())
            scene_diff = float(np.abs(below - probe[2]).mean())
            if strip_diff <= 2.0 and scene_diff >= 2.0:
                logger.info(
                    f"window chrome confirmed at {candidate}px (chrome moved {strip_diff:.2f}, "
                    f"scene moved {scene_diff:.2f})")
                return candidate
            if strip_diff > 6.0:
                # The "chrome" changes with the scene: it is scenery, not chrome.
                self._chrome_streak = 0
                return 0
        else:
            self._chrome_streak = 1
        if self._chrome_streak >= self._CANVAS_STABLE_FRAMES:
            logger.info(f"window chrome accepted at {candidate}px after {self._chrome_streak} stable frames")
            return candidate
        return 0

    def _normalize_content_frame(self, frame: np.ndarray) -> np.ndarray:
        """Map the captured window onto the 16:9 canvas the templates expect.

        Modes:
        * ``none``      -- raw frame, only the macOS window chrome row is removed
        * ``crop_bars`` -- remove the near-black letterbox bars the game renders
        * ``pad_16_9``  -- keep all content and pad the width to a 16:9 canvas
        * ``auto``      -- crop when stable letterbox bars are detected, otherwise pad

        The explicit modes apply immediately. ``auto`` votes over the first frames
        and locks the winner after ``_CANVAS_STABLE_FRAMES`` agreeing observations
        (or ``_CANVAS_MAX_PRIME_FRAMES``); until then the current vote is applied,
        which at worst costs one FeatureSet reload when the sizes differ.
        """
        raw_height, raw_width = frame.shape[:2]
        if (raw_width, raw_height) != self._canvas_candidate_size:
            self._reset_canvas(raw_width, raw_height)

        # Synthetic and thumbnail-sized frames carry no in-game geometry: leave
        # them alone instead of padding a test pattern to 16:9.
        if raw_width < self._MIN_CANVAS_WIDTH or raw_height < self._MIN_CANVAS_HEIGHT:
            self._canvas_decision = "none"
            self._canvas_vote = "none"
            self._canvas_transform = {
                "mode": "none",
                "crop_x": 0,
                "crop_y": 0,
                "offset_x": 0,
                "offset_y": 0,
                "raw_size": (raw_width, raw_height),
                "canvas_size": (raw_width, raw_height),
                "content_rect": (0, 0, raw_width, raw_height),
            }
            return np.ascontiguousarray(frame)

        if self._canvas_decision and self._locked_bars is not None:
            # Steady state: reuse the locked geometry instead of measuring the row
            # and column profiles again on every frame (they cost ~10 ms at 2x).
            bars = self._locked_bars
        else:
            chrome_candidate, bars = self._split_border(frame)
            self._observe_canvas(frame, chrome_candidate, bars)

        # A game that is still loading may present a window whose chrome cannot be
        # confirmed yet; keep probing for a while so a session that locked the
        # canvas without the title bar can still pick it up (the feature set reloads
        # once when that happens).
        if (
            not self._chrome_rows
            and self._canvas_decision
            and time.monotonic() < self._chrome_probe_deadline
        ):
            late_chrome, late_bars = self._split_border(frame)
            if late_chrome:
                self._chrome_rows = late_chrome
                self._remember_chrome(late_chrome)
                self._locked_bars = dict(late_bars)
                self._canvas_decision = ""
                self._canvas_vote = ""
                self._canvas_vote_streak = 0
                self._canvas_votes_seen = 0
                logger.info(
                    f"window chrome found late ({late_chrome}px); re-locking the canvas")

        decision = self._canvas_decision or self._canvas_vote or "none"
        # The chrome height is locked with the decision so a frame that happens to
        # start with a flat band cannot move the crop around mid-session.
        chrome = self._chrome_rows
        crop_x = 0
        crop_y = chrome
        crop_bottom = crop_right = 0
        if decision == "crop_bars":
            crop_y += bars["top"]
            crop_x = bars["left"]
            crop_bottom = bars["bottom"]
            crop_right = bars["right"]

        content = frame[
            crop_y:raw_height - crop_bottom,
            crop_x:raw_width - crop_right,
            :,
        ]
        content_width, content_height = content.shape[1], content.shape[0]

        offset_x = offset_y = 0
        if decision == "pad_16_9":
            canvas_width = max(content.shape[1], int(round(content.shape[0] * 16 / 9)))
            if canvas_width > content.shape[1]:
                canvas = np.zeros((content.shape[0], canvas_width, 3), dtype=content.dtype)
                offset_x = (canvas_width - content.shape[1]) // 2
                canvas[:, offset_x:offset_x + content.shape[1]] = content
                content = canvas

        self._canvas_transform = {
            "mode": decision,
            "crop_x": crop_x,
            "crop_y": crop_y,
            "offset_x": offset_x,
            "offset_y": offset_y,
            "raw_size": (raw_width, raw_height),
            "canvas_size": (content.shape[1], content.shape[0]),
            # Where the game viewport sits inside the delivered frame: feature
            # templates scale with this rect and anchor to its edges.
            "content_rect": (offset_x, offset_y, content_width, content_height),
        }
        return np.ascontiguousarray(content)

    def _observe_canvas(self, frame: np.ndarray, chrome: int, bars: dict) -> None:
        """Pick and lock the canvas mode; explicit modes apply on the first frame."""
        if chrome and not self._chrome_rows:
            # Lock the chrome height as soon as it is found, whatever the mode.
            self._chrome_rows = chrome
            logger.info(f"window chrome rows locked to {chrome}")
            self._remember_chrome(chrome)
        if self.canvas_mode in ("none", "crop_bars", "pad_16_9"):
            if self._canvas_decision != self.canvas_mode:
                self._canvas_decision = self.canvas_mode
                self._locked_bars = dict(bars)
                logger.info(f"canvas mode forced to {self.canvas_mode}")
            return
        if self._canvas_decision:
            return

        # A fully black frame (fade, load screen) carries no geometry information.
        if float(frame.mean()) < 5 and self._canvas_votes_seen < self._CANVAS_MAX_PRIME_FRAMES:
            self._canvas_votes_seen += 1
            return

        content_height = frame.shape[0] - self._chrome_rows - bars["top"] - bars["bottom"]
        content_width = frame.shape[1] - bars["left"] - bars["right"]
        letterbox = (
            bars["top"] >= self._MIN_LETTERBOX_BARS
            and bars["bottom"] >= self._MIN_LETTERBOX_BARS
            and content_height > 0
            and abs(content_width / content_height - 16 / 9) < 0.05
        )
        frame_ratio = frame.shape[1] / frame.shape[0] if frame.shape[0] else 0
        already_16_9 = abs(frame_ratio - 16 / 9) < 0.02

        if letterbox:
            vote = "crop_bars"
        elif already_16_9:
            vote = "none"
        else:
            vote = "pad_16_9"

        self._canvas_votes_seen += 1
        if vote == self._canvas_vote:
            self._canvas_vote_streak += 1
        else:
            self._canvas_vote = vote
            self._canvas_vote_streak = 1

        if self._canvas_vote_streak >= self._CANVAS_STABLE_FRAMES:
            self._canvas_decision = self._canvas_vote
            self._locked_bars = dict(bars)
            logger.info(
                "ScreenCaptureKit canvas locked "
                f"mode={self._canvas_decision} chrome={self._chrome_rows} bars={bars} "
                f"frame={frame.shape[1]}x{frame.shape[0]}"
            )
        elif self._canvas_votes_seen >= self._CANVAS_MAX_PRIME_FRAMES:
            self._canvas_decision = self._canvas_vote
            self._locked_bars = dict(bars)
            logger.warning(f"macOS canvas priming timed out, using {self._canvas_decision}")

    def _chrome_cache_path(self):
        try:
            # OKWW_MACOS_CANVAS_CACHE lets tests (and debugging) keep the learned
            # title bar height out of the real app cache.
            override = os.environ.get('OKWW_MACOS_CANVAS_CACHE')
            if override:
                return Path(override)
            from ok.util.file import get_path_relative_to_exe

            return Path(get_path_relative_to_exe('cache')) / 'macos_canvas.json'
        except Exception:  # noqa: BLE001 - cache is an optimisation only
            return None

    def _chrome_cache_key(self) -> str:
        window = self.mac_window
        return f'{getattr(window, "width", 0)}x{getattr(window, "height", 0)}'

    def _load_chrome_cache(self) -> dict:
        path = self._chrome_cache_path()
        if path is None or not path.is_file():
            return {}
        try:
            import json

            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except Exception as error:  # noqa: BLE001
            logger.debug(f'ignoring unreadable macOS canvas cache: {error}')
            return {}

    def _remember_chrome(self, chrome_rows: int) -> None:
        """Remember the title bar height for this window size.

        Detection is scene dependent: on a flat, dark UI (the map screen) the title
        bar has no contrast with the content, so a session that starts there would
        keep an uncropped canvas and every template would be off by ~64px at 2x.
        """
        key = self._chrome_cache_key()
        if not key or self._chrome_cache.get(key) == chrome_rows:
            return
        path = self._chrome_cache_path()
        if path is None:
            return
        self._chrome_cache[key] = chrome_rows
        try:
            import json

            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self._chrome_cache, ensure_ascii=False, indent=2), encoding='utf-8')
            logger.info(f'remembered window chrome {chrome_rows}px for window {key}')
        except Exception as error:  # noqa: BLE001
            logger.debug(f'could not store the macOS canvas cache: {error}')

    def _reset_canvas(self, raw_width: int, raw_height: int) -> None:
        self._canvas_candidate_size = (raw_width, raw_height)
        # Start from the remembered title bar height (if any) so a session that opens
        # on a flat screen still gets a correct canvas; detection can still revise it.
        cached = self._chrome_cache.get(self._chrome_cache_key())
        self._chrome_rows = int(cached) if isinstance(cached, int) and 0 < cached < raw_height // 4 else 0
        self._chrome_probe = None
        self._chrome_streak = 0
        self._locked_bars = None
        self._chrome_probe_deadline = time.monotonic() + self._CHROME_PROBE_SECONDS
        self._content_top_rows = 0
        self._canvas_decision = ""
        self._canvas_vote = ""
        self._canvas_vote_streak = 0
        self._canvas_votes_seen = 0
        self._canvas_transform = {
            "mode": "none",
            "crop_x": 0,
            "crop_y": 0,
            "offset_x": 0,
            "offset_y": 0,
            "raw_size": (raw_width, raw_height),
            "canvas_size": (raw_width, raw_height),
            "content_rect": (0, 0, raw_width, raw_height),
        }

    @staticmethod
    def _leading_black_border(means: np.ndarray) -> int:
        """Count the leading near-black rows/columns in a mean profile."""
        count = 0
        for value in means:
            if value > 2:
                break
            count += 1
        return count

    def _measure_bars(self, frame: np.ndarray) -> dict:
        if frame.shape[0] <= 1 or frame.shape[1] <= 1:
            return {"top": 0, "bottom": 0, "left": 0, "right": 0}
        row_means = frame.mean(axis=(1, 2))
        col_means = frame.mean(axis=(0, 2))
        return {
            "top": self._leading_black_border(row_means),
            "bottom": self._leading_black_border(row_means[::-1]),
            "left": self._leading_black_border(col_means),
            "right": self._leading_black_border(col_means[::-1]),
        }

    @property
    def canvas_transform(self) -> dict:
        return dict(self._canvas_transform)

    def get_abs_cords(self, x, y):
        transform = self._canvas_transform
        raw_x = x - transform["offset_x"] + transform["crop_x"]
        raw_y = y - transform["offset_y"] + transform["crop_y"]
        return self.mac_window.get_abs_cords(raw_x, raw_y)

    @staticmethod
    def _frame_signature(frame: np.ndarray) -> int:
        """Return a cheap signature that detects a frozen repeated image."""
        y_step = max(1, frame.shape[0] // 36)
        x_step = max(1, frame.shape[1] // 64)
        sample = frame[::y_step, ::x_step]
        return zlib.crc32(sample.tobytes())
