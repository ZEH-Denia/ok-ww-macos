import importlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
import pytest
import pytest

from ok.device.capture_methods.macos import (
    FRAME_HEADER,
    PNG_FRAME_MAGIC,
    MacScreenCaptureMethod,
)
from ok.device.interaction_methods import macos as macos_interaction_module
from ok.device.interaction_methods.macos import MacForegroundInteraction
from ok.platform.macos import helper as helper_module
from ok.platform.macos.helper import MacOSHelper
from ok.platform.macos.window import MacWindow

screenshot_module = importlib.import_module("ok.gui.debug.Screenshot")
macos_window_module = importlib.import_module("ok.platform.macos.window")
find_annotation_font = screenshot_module.find_annotation_font


class FakeHelper:
    def __init__(self, windows=None):
        self.windows = windows or []
        self.commands = []
        self.list_calls = 0

    def list_windows(self, on_screen_only=True):
        self.list_calls += 1
        return list(self.windows)

    def run(self, *arguments, **_kwargs):
        self.commands.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")


def window_record(**overrides):
    result = {
        "windowID": 123,
        "pid": 456,
        "bundleIdentifier": "com.example.game",
        "ownerName": "Wuthering Waves",
        "title": "",
        "x": 100,
        "y": 50,
        "width": 1200,
        "height": 800,
        "onScreen": True,
        "active": True,
    }
    result.update(overrides)
    return result


def make_window(helper):
    stopped = threading.Event()
    stopped.set()
    return MacWindow(
        stopped,
        owner_name=["Wuthering Waves", "鸣潮"],
        helper=helper,
    )


def test_mac_window_selects_matching_active_window_and_converts_retina_coordinates():
    helper = FakeHelper(
        [
            window_record(windowID=1, ownerName="Other", active=True),
            window_record(windowID=2, active=False, width=1600, height=900),
            window_record(windowID=3, active=True),
        ]
    )
    window = make_window(helper)
    assert window.window_id == 3
    assert window.exists
    assert window.visible

    window.update_frame_size(2400, 1600)
    assert window.get_abs_cords(1200, 800) == pytest.approx((700, 450))
    assert window.capture_scaling == pytest.approx(2)
    assert window.scaling == pytest.approx(1)


def test_macos_helper_terminates_orphaned_streams_across_local_caches(
    monkeypatch,
    tmp_path,
):
    executable = tmp_path / "ok-macos-helper"
    executable.touch()
    helper = MacOSHelper(executable=executable)
    MacOSHelper._cleaned_executables.discard(str(executable.resolve()))

    class FakeProcess:
        def __init__(self, pid, ppid, command):
            self.pid = pid
            self.info = {"pid": pid, "ppid": ppid, "cmdline": command}
            self.terminated = False
            self.killed = False

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

    exact_path = str(executable.resolve())
    orphan = FakeProcess(10, 1, [exact_path, "stream", "123", "30"])
    active = FakeProcess(11, 99, [exact_path, "stream", "123", "30"])
    snapshot_orphan = FakeProcess(
        14,
        1,
        [exact_path, "snapshot-stream", "123", "5"],
    )
    active_snapshot = FakeProcess(
        15,
        99,
        [exact_path, "snapshot-stream", "123", "5"],
    )
    other_helper = FakeProcess(
        12,
        1,
        [str(Path("/other/ok-macos-helper")), "stream", "123", "30"],
    )
    finite_command = FakeProcess(13, 1, [exact_path, "list", "--all"])
    processes = [
        orphan,
        active,
        snapshot_orphan,
        active_snapshot,
        other_helper,
        finite_command,
    ]

    monkeypatch.setattr(helper_module.psutil, "process_iter", lambda _attrs: processes)
    monkeypatch.setattr(
        helper_module.psutil,
        "wait_procs",
        lambda candidates, timeout: (list(candidates), []),
    )

    assert helper.terminate_orphan_streams() == [10, 14, 12]
    assert orphan.terminated
    assert not active.terminated
    assert snapshot_orphan.terminated
    assert not active_snapshot.terminated
    assert other_helper.terminated
    assert not finite_command.terminated


def test_macos_helper_lists_windows_through_quartz_without_helper_command(
    monkeypatch,
    tmp_path,
):
    executable = tmp_path / "ok-macos-helper"
    executable.touch()
    helper = MacOSHelper(executable=executable)
    expected = [window_record()]
    calls = []

    monkeypatch.setattr(helper, "terminate_orphan_streams", lambda: [])
    monkeypatch.setattr(
        helper_module,
        "_quartz_window_records",
        lambda on_screen_only: calls.append(on_screen_only) or expected,
    )
    monkeypatch.setattr(
        helper,
        "run_json",
        lambda *_args, **_kwargs: pytest.fail(
            "window discovery must not invoke ScreenCaptureKit helper"
        ),
    )

    assert helper.list_windows(on_screen_only=False) == expected
    assert calls == [False]


def test_macos_helper_orphan_cleanup_degrades_when_process_listing_is_denied(
    monkeypatch,
    tmp_path,
):
    executable = tmp_path / "ok-macos-helper"
    executable.touch()
    helper = MacOSHelper(executable=executable)
    MacOSHelper._cleaned_executables.discard(str(executable.resolve()))
    monkeypatch.setattr(
        helper_module.psutil,
        "process_iter",
        lambda _attrs: (_ for _ in ()).throw(PermissionError("denied")),
    )

    assert helper.terminate_orphan_streams() == []


class FakeProcess:
    def __init__(self, payload):
        self.stdout = io.BytesIO(payload)
        self.stderr = io.BytesIO()

    def poll(self):
        return None


def test_screen_capture_prefers_configured_live_stream_by_default():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    capture = MacScreenCaptureMethod(
        window,
        threading.Event(),
        helper=helper,
        fps=30,
    )

    assert capture._stream_mode == "stream"
    assert capture._fresh_frame_timeout == pytest.approx(0.1)


def test_screen_capture_reader_removes_bgra_alpha_and_row_padding():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(window, stopped, helper=helper)

    # Two visible BGRA pixels plus one padded BGRA pixel.
    payload = bytes(
        [
            1,
            2,
            3,
            255,
            4,
            5,
            6,
            255,
            90,
            91,
            92,
            93,
        ]
    )
    header = FRAME_HEADER.pack(b"OKFR", 2, 1, 12, len(payload))
    capture._process = FakeProcess(header + payload)
    capture._read_frames()

    assert capture._latest_frame.shape == (1, 2, 3)
    np.testing.assert_array_equal(
        capture._latest_frame,
        np.array([[[1, 2, 3], [4, 5, 6]]], dtype=np.uint8),
    )
    assert window.capture_width == 2
    assert window.capture_height == 1
    assert capture._last_frame_at > 0
    assert capture._frame_sequence == 1


def test_screen_capture_reader_decodes_snapshot_stream_png():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    # This test only covers PNG decoding, so the 16:9 canvas mapping is disabled:
    # a 2x2 test frame would otherwise be padded to 16:9.
    capture = MacScreenCaptureMethod(window, stopped, helper=helper, canvas_mode="none")

    expected = np.array(
        [
            [[10, 20, 30], [40, 50, 60]],
            [[70, 80, 90], [100, 110, 120]],
        ],
        dtype=np.uint8,
    )
    encoded, png = cv2.imencode(".png", expected)
    assert encoded
    payload = png.tobytes()
    header = FRAME_HEADER.pack(PNG_FRAME_MAGIC, 2, 2, 0, len(payload))
    capture._process = FakeProcess(header + payload)
    capture._read_frames()

    np.testing.assert_array_equal(capture._latest_frame, expected)
    assert capture._frame_sequence == 1


def test_screen_capture_falls_back_after_scstream_connection_interruption():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(window, stopped, helper=helper)
    capture._stream_mode = "stream"
    capture._process = type(
        "FailedProcess",
        (),
        {
            "stderr": io.BytesIO(
                b"Error Domain=com.apple.ScreenCaptureKit.SCStreamErrorDomain "
                b"Code=-3805 application connection interrupted"
            ),
        },
    )()

    capture._read_stderr()

    assert capture._stream_mode == "screencapture"
    assert capture._fallback_requested


def test_first_frame_request_starts_system_fallback_immediately(monkeypatch):
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(
        window,
        stopped,
        helper=helper,
        first_frame_timeout=0,
    )
    capture._stream_mode = "stream"
    expected = np.ones((2, 2, 3), dtype=np.uint8)
    calls = []
    capture._stream_window_id = window.window_id

    def fake_start_stream():
        calls.append(("start", capture._stream_mode))
        capture._stream_mode = "screencapture"
        capture._fallback_requested = True
        return True

    def fake_close():
        calls.append(("close",))
        capture._latest_frame = None

    def fake_system_snapshot():
        calls.append(("system",))
        capture._latest_frame = expected
        return expected

    monkeypatch.setattr(capture, "_start_stream", fake_start_stream)
    monkeypatch.setattr(capture, "close", fake_close)
    monkeypatch.setattr(
        capture,
        "_capture_system_snapshot",
        fake_system_snapshot,
    )

    assert capture.do_get_frame() is expected
    assert calls == [
        ("start", "stream"),
        ("close",),
        ("system",),
    ]


def test_connected_completes_pending_system_fallback(monkeypatch):
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(window, stopped, helper=helper)
    expected = np.ones((2, 2, 3), dtype=np.uint8)
    calls = []

    class RunningProcess:
        def poll(self):
            return None

    capture._process = RunningProcess()
    capture._latest_frame = np.zeros((2, 2, 3), dtype=np.uint8)
    capture._fallback_requested = True

    def fake_get_frame():
        calls.append("get_frame")
        capture._fallback_requested = False
        capture._stream_mode = "screencapture"
        capture._latest_frame = expected
        capture._process = None
        return expected

    monkeypatch.setattr(capture, "do_get_frame", fake_get_frame)

    assert capture.connected()
    assert calls == ["get_frame"]


def test_system_screencapture_decodes_window_png(monkeypatch):
    helper = FakeHelper([window_record(width=1920, height=1080)])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(window, stopped, helper=helper)
    capture._stream_mode = "screencapture"
    expected = np.full((1080, 1920, 3), 77, dtype=np.uint8)
    commands = []

    def fake_run(command, **kwargs):
        commands.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(cv2, "imread", lambda *_args, **_kwargs: expected)

    frame = capture._capture_system_snapshot()

    np.testing.assert_array_equal(frame, expected)
    assert commands[0][0][:4] == [
        "/usr/sbin/screencapture",
        "-x",
        "-l",
        "123",
    ]
    assert commands[0][1]["timeout"] == 3
    assert capture.width == 1920
    assert capture.height == 1080


def make_capture(helper, **kwargs):
    window = make_window(helper)
    capture = MacScreenCaptureMethod(window, threading.Event(), helper=helper, **kwargs)
    return window, capture


def test_screen_capture_crops_window_chrome_and_maps_clicks_to_content():
    helper = FakeHelper([window_record(width=1920, height=1080)])
    window, capture = make_capture(helper, canvas_mode="crop_bars")

    frame = np.full((1080, 1920, 3), 120, dtype=np.uint8)
    frame[:30, :, :] = 0
    normalized = capture._normalize_content_frame(frame)
    window.update_frame_size(1920, 1080)
    capture._size = (1920, 1080)

    assert capture.canvas_transform["crop_y"] == 30
    # Content keeps its pixel size: only the chrome row is removed, nothing is
    # rescaled, so the templates keep matching 1:1.
    assert normalized.shape == (1050, 1920, 3)
    assert normalized[0].mean() > 100
    # Canvas (960, 54) sits 30px lower in the raw frame, and the 1080-point window
    # maps the 1080px raw frame 1:1: (100 + 960, 50 + 30 + 54).
    assert capture.get_abs_cords(960, 54) == pytest.approx(
        (window.x + 960, window.y + 30 + 54)
    )


def test_screen_capture_pads_narrow_windows_to_the_16_9_template_canvas():
    helper = FakeHelper([window_record(width=1728, height=1117)])
    window, capture = make_capture(helper, canvas_mode="pad_16_9")

    frame = np.full((1117, 1728, 3), 120, dtype=np.uint8)
    canvas = capture._normalize_content_frame(frame)
    transform = capture.canvas_transform

    expected_width = int(round(1117 * 16 / 9))
    assert canvas.shape == (1117, expected_width, 3)
    assert transform["mode"] == "pad_16_9"
    assert transform["offset_x"] == (expected_width - 1728) // 2
    # The padded bars are black, the original content is untouched in the middle.
    assert canvas[0, 0].mean() == 0
    assert canvas[0, transform["offset_x"] + 10].mean() == pytest.approx(120)

    # A click inside the centred content maps back onto the same game pixel, and a
    # click on the left pad bar lands on the window's own left edge.
    window.update_frame_size(1728, 1117)
    capture._size = (expected_width, 1117)
    centre_x = transform["offset_x"] + 500
    assert capture.get_abs_cords(centre_x, 500) == pytest.approx(
        (window.x + 500, window.y + 500)
    )
    assert capture.get_abs_cords(0, 0) == pytest.approx(
        (window.x - transform["offset_x"], window.y)
    )


def test_screen_capture_auto_mode_needs_stable_letterbox_bars():
    helper = FakeHelper([window_record(width=1728, height=1117)])
    window, capture = make_capture(helper, canvas_mode="auto")

    letterboxed = np.full((1117, 1728, 3), 130, dtype=np.uint8)
    letterboxed[:72, :, :] = 0
    letterboxed[-72:, :, :] = 0

    for _ in range(capture._CANVAS_STABLE_FRAMES):
        canvas = capture._normalize_content_frame(letterboxed)

    transform = capture.canvas_transform
    assert transform["mode"] == "crop_bars"
    assert canvas.shape == (1117 - 144, 1728, 3)

    # A dark frame (fade / loading) never votes, so the mode stays undecided.
    helper2 = FakeHelper([window_record(width=1728, height=1117)])
    _, capture2 = make_capture(helper2, canvas_mode="auto")
    dark = np.zeros((1117, 1728, 3), dtype=np.uint8)
    capture2._normalize_content_frame(dark)
    assert capture2._canvas_decision == ""
    assert capture2.canvas_transform["mode"] == "none"

    # Without bars a 16:10 window is padded instead of cropped.
    helper3 = FakeHelper([window_record(width=1728, height=1117)])
    _, capture3 = make_capture(helper3, canvas_mode="auto")
    plain = np.full((1117, 1728, 3), 130, dtype=np.uint8)
    capture3._normalize_content_frame(plain)
    assert capture3._canvas_decision == ""
    assert capture3.canvas_transform["mode"] == "pad_16_9"
    for _ in range(capture3._CANVAS_STABLE_FRAMES):
        padded = capture3._normalize_content_frame(plain)
    assert capture3.canvas_transform["mode"] == "pad_16_9"
    assert padded.shape[1] == int(round(1117 * 16 / 9))

    # A window that already renders 16:9 must not be touched at all.
    helper4 = FakeHelper([window_record(width=1920, height=1080)])
    _, capture4 = make_capture(helper4, canvas_mode="auto")
    widescreen = np.full((1080, 1920, 3), 130, dtype=np.uint8)
    for _ in range(capture4._CANVAS_STABLE_FRAMES):
        untouched = capture4._normalize_content_frame(widescreen)
    assert capture4.canvas_transform["mode"] == "none"
    assert untouched.shape == widescreen.shape


def test_screen_capture_none_mode_keeps_the_raw_frame():
    helper = FakeHelper([window_record(width=1728, height=1117)])
    _, capture = make_capture(helper, canvas_mode="none")
    frame = np.full((1117, 1728, 3), 130, dtype=np.uint8)
    result = capture._normalize_content_frame(frame)
    assert result.shape == frame.shape
    assert capture.canvas_transform["mode"] == "none"


def title_bar_frame(content_height=468, title_bar=32, width=748, colour=42, noise_seed=5):
    """A windowed client capture: the frame includes the macOS title bar."""
    rng = np.random.default_rng(noise_seed)
    content = rng.integers(0, 255, (content_height, width, 3), dtype=np.uint8)
    if not title_bar:
        return content
    bar = np.full((title_bar, width, 3), colour, dtype=np.uint8)
    return np.vstack([bar, content])


def test_screen_capture_crops_the_window_title_bar_before_padding():
    """Windowed 16:10 client: 748x500 frame = 32px title bar + 748x468 content."""
    helper = FakeHelper([window_record(width=748, height=500)])
    _, capture = make_capture(helper, canvas_mode="auto")
    frame = title_bar_frame()

    for _ in range(capture._CANVAS_STABLE_FRAMES):
        canvas = capture._normalize_content_frame(frame)

    transform = capture.canvas_transform
    assert capture._split_border(frame)[0] == 32
    assert transform["crop_y"] == 32
    assert transform["mode"] == "pad_16_9"
    assert canvas.shape == (468, 832, 3)
    assert abs(canvas.shape[1] / canvas.shape[0] - 16 / 9) < 0.01
    # Clicks are mapped back through both the crop and the pad.
    assert transform["offset_x"] == (832 - 748) // 2


def test_screen_capture_rejects_a_chrome_crop_that_is_not_title_bar_sized():
    """A deep flat band at the top of a scene is content, not a macOS title bar."""
    helper = FakeHelper([window_record(width=748, height=500)])
    _, capture = make_capture(helper, canvas_mode="auto")
    rng = np.random.default_rng(9)
    frame = rng.integers(0, 255, (500, 748, 3), dtype=np.uint8)
    frame[:40] = 120  # flat, but a title bar is ~28pt, not 40

    assert capture._detect_title_bar(frame) == 0
    assert capture._split_border(frame)[0] == 0


def test_title_bar_detection_handles_dark_light_and_gradient_chrome():
    helper = FakeHelper([window_record(width=748, height=500)])
    _, capture = make_capture(helper, canvas_mode="auto")

    for colour in (28, 42, 230):
        assert capture._detect_title_bar(title_bar_frame(colour=colour)) == 32
    gradient = title_bar_frame()
    ramp = np.linspace(-4, 4, 32).reshape(-1, 1, 1)
    gradient[:32] = np.clip(gradient[:32].astype(int) + ramp, 0, 255).astype(np.uint8)
    assert capture._detect_title_bar(gradient) == 32
    # A fully detailed frame has no title bar, and neither does a small test frame.
    assert capture._detect_title_bar(title_bar_frame(title_bar=0)) == 0
    assert capture._detect_title_bar(np.zeros((40, 40, 3), dtype=np.uint8)) == 0
    # Retina capture (2x): the same 28pt title bar is ~64px.
    retina = title_bar_frame(content_height=1118, title_bar=64, width=1728)
    assert capture._detect_title_bar(retina) == 64


def test_screen_capture_locks_the_chrome_rows_with_the_canvas_decision():
    """A later frame with a flat band must not move the locked crop."""
    helper = FakeHelper([window_record(width=748, height=500)])
    _, capture = make_capture(helper, canvas_mode="auto")
    frame = title_bar_frame()

    for _ in range(capture._CANVAS_STABLE_FRAMES):
        capture._normalize_content_frame(frame)
    assert capture._chrome_rows == 32

    shifted = title_bar_frame(noise_seed=42)
    shifted[:32] = 200  # same geometry, different title bar colour
    capture._normalize_content_frame(shifted)
    assert capture._chrome_rows == 32
    assert capture.canvas_transform["crop_y"] == 32


def test_healthy_screen_capture_stream_does_not_reenumerate_windows():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(window, stopped, helper=helper)
    capture._process = type(
        "RunningProcess",
        (),
        {"poll": lambda self: None},
    )()
    capture._stream_window_id = window.window_id
    initial_list_calls = helper.list_calls

    assert capture._start_stream()
    assert helper.list_calls == initial_list_calls


def test_live_stream_waits_for_a_new_frame_after_input():
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(
        window,
        stopped,
        helper=helper,
        fps=30,
    )
    old_frame = np.zeros((2, 2, 3), dtype=np.uint8)
    new_frame = np.ones((2, 2, 3), dtype=np.uint8)
    capture._process = type(
        "RunningProcess",
        (),
        {"poll": lambda self: None},
    )()
    capture._stream_window_id = window.window_id
    capture._latest_frame = old_frame
    capture._latest_signature = capture._frame_signature(old_frame)
    capture._last_frame_at = time.monotonic()
    capture._frame_sequence = 1
    capture._delivered_frame_sequence = 1
    capture.note_interaction()

    def publish_frame():
        time.sleep(0.02)
        with capture._frame_condition:
            capture._latest_frame = new_frame
            capture._latest_signature = capture._frame_signature(new_frame)
            capture._last_frame_at = time.monotonic()
            capture._frame_sequence = 2
            capture._pending_interaction_at = 0
            capture._pending_interaction_sequence = 0
            capture._pending_interaction_signature = None
            capture._frame_condition.notify_all()

    publisher = threading.Thread(target=publish_frame)
    publisher.start()
    frame = capture.do_get_frame()
    publisher.join(timeout=1)

    assert frame is new_frame
    assert capture._delivered_frame_sequence == 2


def test_stalled_screen_capture_stream_restarts_before_returning_frame(monkeypatch):
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(
        window,
        stopped,
        helper=helper,
        stale_frame_timeout=1,
    )
    capture._stream_mode = "stream"
    old_frame = np.zeros((2, 2, 3), dtype=np.uint8)
    new_frame = np.ones((2, 2, 3), dtype=np.uint8)
    capture._latest_frame = old_frame
    capture._last_frame_at = 1
    capture._stream_window_id = window.window_id
    calls = []

    def fake_close():
        calls.append("close")
        capture._latest_frame = None
        capture._last_frame_at = 0
        capture._stream_window_id = 0

    def fake_start_stream():
        calls.append("start")
        capture._latest_frame = new_frame
        capture._last_frame_at = time.monotonic()
        capture._stream_window_id = window.window_id
        return True

    monkeypatch.setattr(capture, "close", fake_close)
    monkeypatch.setattr(capture, "_start_stream", fake_start_stream)

    assert capture.do_get_frame() is new_frame
    assert calls == ["close", "start"]


def test_unchanged_capture_after_input_restarts_even_when_frames_are_arriving(
    monkeypatch,
):
    helper = FakeHelper([window_record()])
    window = make_window(helper)
    stopped = threading.Event()
    capture = MacScreenCaptureMethod(
        window,
        stopped,
        helper=helper,
        interaction_refresh_timeout=0.5,
    )
    capture._stream_mode = "stream"
    old_frame = np.zeros((2, 2, 3), dtype=np.uint8)
    new_frame = np.ones((2, 2, 3), dtype=np.uint8)
    capture._latest_frame = old_frame
    capture._latest_signature = capture._frame_signature(old_frame)
    capture._last_frame_at = time.monotonic()
    capture._stream_window_id = window.window_id
    capture.note_interaction()
    capture._pending_interaction_at = time.monotonic() - 1
    calls = []

    def fake_close():
        calls.append("close")
        capture._latest_frame = None
        capture._last_frame_at = 0
        capture._latest_signature = None
        capture._pending_interaction_at = 0
        capture._pending_interaction_signature = None
        capture._stream_window_id = 0

    def fake_start_stream():
        calls.append("start")
        capture._latest_frame = new_frame
        capture._latest_signature = capture._frame_signature(new_frame)
        capture._last_frame_at = time.monotonic()
        capture._stream_window_id = window.window_id
        return True

    monkeypatch.setattr(capture, "close", fake_close)
    monkeypatch.setattr(capture, "_start_stream", fake_start_stream)

    assert capture.do_get_frame() is new_frame
    assert calls == ["close", "start"]


class FakeCapture:
    width = 1200
    height = 800

    def get_abs_cords(self, x, y):
        return 100 + x / 2, 50 + y / 2


def test_in_process_quartz_posts_mouse_and_keyboard_events(monkeypatch):
    created = []
    posted = []

    class Event:
        flags = 0

    class FakeQuartz:
        kCGEventFlagMaskAlternate = 1
        kCGEventFlagMaskControl = 2
        kCGEventFlagMaskShift = 4
        kCGEventFlagMaskCommand = 8
        kCGEventMouseMoved = 10
        kCGEventLeftMouseDown = 11
        kCGEventLeftMouseUp = 12
        kCGEventRightMouseDown = 13
        kCGEventRightMouseUp = 14
        kCGEventOtherMouseDown = 15
        kCGEventOtherMouseUp = 16
        kCGHIDEventTap = 20

        @staticmethod
        def CGEventCreateMouseEvent(_source, event_type, point, button):
            event = Event()
            created.append(("mouse", event_type, point, button, event))
            return event

        @staticmethod
        def CGEventCreateKeyboardEvent(_source, key_code, is_down):
            event = Event()
            created.append(("key", key_code, is_down, event))
            return event

        @staticmethod
        def CGEventSetFlags(event, flags):
            event.flags = flags

        @staticmethod
        def CGEventPost(tap, event):
            posted.append((tap, event))

    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz)
    monkeypatch.setattr(
        macos_interaction_module.time,
        "sleep",
        lambda _seconds: None,
    )

    assert macos_interaction_module._post_quartz_mouse(
        "click",
        100,
        200,
        "left",
        0.01,
        {"alt"},
    )
    assert macos_interaction_module._post_quartz_key(
        "press",
        "e",
        0.01,
        {"shift"},
    )

    assert [event[1] for event in created[:3]] == [10, 11, 12]
    assert all(event[-1].flags == 1 for event in created[:3])
    assert created[3][1:3] == (14, True)
    assert created[4][1:3] == (14, False)
    assert created[3][-1].flags == 4
    assert created[4][-1].flags == 4
    assert len(posted) == 5


def test_in_process_quartz_explicitly_clears_unrequested_key_modifiers(
    monkeypatch,
):
    created = []

    class Event:
        # Model a null Quartz source inheriting Fn before CGEventSetFlags.
        flags = 1 << 23

    class FakeQuartz:
        kCGEventFlagMaskAlternate = 1
        kCGEventFlagMaskControl = 2
        kCGEventFlagMaskShift = 4
        kCGEventFlagMaskCommand = 8
        kCGHIDEventTap = 20

        @staticmethod
        def CGEventCreateKeyboardEvent(_source, key_code, is_down):
            event = Event()
            created.append((key_code, is_down, event))
            return event

        @staticmethod
        def CGEventSetFlags(event, flags):
            event.flags = flags

        @staticmethod
        def CGEventPost(_tap, _event):
            pass

    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz)
    monkeypatch.setattr(
        macos_interaction_module.time,
        "sleep",
        lambda _seconds: None,
    )

    assert macos_interaction_module._post_quartz_key(
        "press",
        "q",
        0.01,
        set(),
    )
    assert [event.flags for _, _, event in created] == [0, 0]


def test_ok_root_keeps_stdlib_platform_alias_after_platform_package_import():
    import platform as stdlib_platform

    import ok
    import ok.platform.macos

    assert ok.platform is not stdlib_platform
    assert ok.py_platform is stdlib_platform
    assert callable(ok.py_platform.version)


def test_foreground_interaction_maps_frame_coordinates_and_blocks_background_input():
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    interaction = MacForegroundInteraction(FakeCapture(), window, helper=helper)

    interaction.click(200, 100, down_time=0.03)
    interaction.send_key("page_up")
    interaction.swipe(0, 0, 100, 50, duration=0.5)
    assert helper.commands[0] == ("mouse", "click", 200.0, 100.0, "left", 30)
    assert helper.commands[1] == ("key", "press", "pageup", 20)
    assert helper.commands[2] == (
        "mouse",
        "swipe",
        100.0,
        50.0,
        150.0,
        75.0,
        500,
    )


def test_foreground_interaction_keeps_modifier_attached_to_click():
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    interaction = MacForegroundInteraction(FakeCapture(), window, helper=helper)

    interaction.send_key_down("alt")
    interaction.click(200, 100, down_time=0.03)
    interaction.send_key_up("alt")

    assert helper.commands == [
        ("key", "down", "alt"),
        ("mouse", "modified-click", 200.0, 100.0, "left", 30, "alt"),
        ("key", "up", "alt"),
    ]


def test_foreground_interaction_centres_coordinate_free_combat_mouse_actions(
    monkeypatch,
):
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    monkeypatch.setattr(
        macos_interaction_module,
        "_cursor_position",
        lambda: (350.0, 450.0),
    )
    interaction = MacForegroundInteraction(FakeCapture(), window, helper=helper)

    interaction.click()
    interaction.mouse_down()
    interaction.mouse_up()

    assert helper.commands == [
        ("mouse", "click", 400.0, 250.0, "left", 20),
        ("mouse", "down", 400.0, 250.0, "left"),
        ("mouse", "up", 400.0, 250.0, "left"),
    ]


def test_foreground_interaction_uses_game_centre_when_cursor_is_unavailable(
    monkeypatch,
):
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    monkeypatch.setattr(
        macos_interaction_module,
        "_cursor_position",
        lambda: None,
    )
    interaction = MacForegroundInteraction(FakeCapture(), window, helper=helper)

    interaction.click()

    assert helper.commands == [
        ("mouse", "click", 400.0, 250.0, "left", 20),
    ]


def test_foreground_interaction_uses_in_process_quartz_for_combat_input(
    monkeypatch,
):
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    direct_calls = []
    direct_key_calls = []
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_mouse",
        lambda *args: direct_calls.append(args) or True,
    )
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_key",
        lambda *args: direct_key_calls.append(args) or True,
    )
    monkeypatch.setattr(
        macos_interaction_module,
        "_cursor_position",
        lambda: (350.0, 450.0),
    )
    interaction = MacForegroundInteraction(
        FakeCapture(),
        window,
        helper=helper,
        use_direct_mouse=True,
        use_direct_keys=True,
    )

    interaction.click(down_time=0.01)
    interaction.send_key("e", down_time=0.01)
    interaction.send_key_down("alt")
    interaction.send_key_up("alt")
    interaction.mouse_down()
    interaction.mouse_up()

    assert direct_calls == [
        ("click", 400.0, 250.0, "left", 0.01, set()),
        ("down", 400.0, 250.0, "left", 0, set()),
        ("up", 400.0, 250.0, "left", 0, set()),
    ]
    assert direct_key_calls == [
        ("press", "e", 0.01, set()),
        ("down", "alt", 0, set()),
        ("up", "alt", 0, set()),
    ]
    assert helper.commands == []


def test_direct_quartz_combat_input_is_blocked_when_game_loses_foreground(
    monkeypatch,
):
    helper = FakeHelper()
    foreground = {"value": True}
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: foreground["value"],
            "bring_to_front": lambda self: True,
        },
    )()
    direct_mouse_calls = []
    direct_key_calls = []
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_mouse",
        lambda *args: direct_mouse_calls.append(args) or True,
    )
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_key",
        lambda *args: direct_key_calls.append(args) or True,
    )
    interaction = MacForegroundInteraction(
        FakeCapture(),
        window,
        helper=helper,
        use_direct_mouse=True,
        use_direct_keys=True,
    )

    foreground["value"] = False
    interaction.click()
    interaction.mouse_down()
    interaction.send_key("e")
    interaction.send_key_down("alt")

    assert direct_mouse_calls == []
    assert direct_key_calls == []
    assert helper.commands == []


def test_foreground_interaction_falls_back_when_direct_quartz_fails(
    monkeypatch,
):
    helper = FakeHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_mouse",
        lambda *_args: False,
    )
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_key",
        lambda *_args: False,
    )
    interaction = MacForegroundInteraction(
        FakeCapture(),
        window,
        helper=helper,
        use_direct_mouse=True,
        use_direct_keys=True,
    )

    interaction.click(200, 100, down_time=0.03)
    interaction.send_key("e", down_time=0.03)

    assert helper.commands == [
        ("mouse", "click", 200.0, 100.0, "left", 30),
        ("key", "press", "e", 30),
    ]


def test_foreground_interaction_clears_modifier_even_when_key_up_fails():
    class FailingKeyUpHelper(FakeHelper):
        def run(self, *arguments, **_kwargs):
            self.commands.append(arguments)
            if arguments[:2] == ("key", "up"):
                raise helper_module.MacOSHelperError("key up failed")
            return subprocess.CompletedProcess(arguments, 0, "", "")

    helper = FailingKeyUpHelper()
    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: True,
            "bring_to_front": lambda self: True,
        },
    )()
    interaction = MacForegroundInteraction(FakeCapture(), window, helper=helper)

    interaction.send_key_down("alt")
    interaction.send_key_up("alt")
    interaction.click(200, 100)

    assert helper.commands[-1] == (
        "mouse",
        "click",
        200.0,
        100.0,
        "left",
        20,
    )

    window.is_foreground = lambda: False
    interaction.send_key("f2")
    assert len(helper.commands) == 3


def test_foreground_interaction_refocuses_before_skipping_input(monkeypatch):
    helper = FakeHelper()
    foreground = {"value": False}
    refocus_calls = []

    window = type(
        "Window",
        (),
        {
            "helper": helper,
            "is_foreground": lambda self: foreground["value"],
            "bring_to_front": lambda self: True,
        },
    )()

    def ensure_foreground(self, min_interval=2.0):
        refocus_calls.append(min_interval)
        # Simulate a successful activation: the window becomes frontmost.
        foreground["value"] = not refocus_calls[0] == "refuse"
        return True

    window.ensure_foreground = lambda min_interval=2.0: ensure_foreground(window, min_interval)

    clicks = []
    monkeypatch.setattr(
        macos_interaction_module,
        "_post_quartz_mouse",
        lambda *args: clicks.append(args) or True,
    )
    interaction = MacForegroundInteraction(
        FakeCapture(), window, helper=helper, use_direct_mouse=True
    )

    interaction.click(200, 100)
    assert len(refocus_calls) == 1
    assert len(clicks) == 1

    # Refocusing refused (another app keeps the foreground) -> input is skipped.
    foreground["value"] = False
    refocus_calls.clear()
    window.ensure_foreground = lambda min_interval=2.0: False
    interaction.click(200, 100)
    assert len(clicks) == 1


def test_mac_window_ensure_foreground_is_throttled_and_configurable(monkeypatch):
    helper = FakeHelper([window_record(active=False, onScreen=True)])
    window = MacWindow(threading.Event(), helper=helper, auto_focus=True)
    monkeypatch.setattr(macos_window_module.time, "monotonic", lambda: 100.0)

    assert window.ensure_foreground(2.0) is True
    assert len(helper.commands) == 1
    # A second call within the throttle window must not fight the user for focus.
    monkeypatch.setattr(macos_window_module.time, "monotonic", lambda: 101.0)
    assert window.ensure_foreground(2.0) is False
    assert len(helper.commands) == 1

    monkeypatch.setattr(macos_window_module.time, "monotonic", lambda: 103.0)
    assert window.ensure_foreground(2.0) is True
    assert len(helper.commands) == 2

    disabled = MacWindow(threading.Event(), helper=FakeHelper([window_record(active=False)]),
                         auto_focus=False)
    assert disabled.ensure_foreground(0.0) is False
    window.stop()
    disabled.stop()


def test_stop_controller_corner_failsafe_stops_exactly_once(monkeypatch):
    from ok.platform.macos.control import StopController

    exit_event = threading.Event()
    calls = []
    controller = StopController(
        exit_event,
        lambda: calls.append("stop"),
        hotkey=None,
        corner_failsafe=True,
        poll_interval=0.01,
    )
    monkeypatch.setattr(controller, "cursor_in_corner", lambda: True)
    controller.start()
    for _ in range(200):
        if calls:
            break
        time.sleep(0.01)
    controller.stop()
    assert calls == ["stop"]
    assert controller.trigger


def test_stop_controller_hotkey_debounces_and_never_starts_by_accident():
    from ok.platform.macos.control import StopController

    exit_event = threading.Event()
    stops = []
    toggles = []
    controller = StopController(
        exit_event,
        lambda: stops.append("stop"),
        hotkey="F9",
        corner_failsafe=False,
        on_hotkey=lambda: toggles.append("toggle"),
    )
    controller._last_hotkey = 0.0
    controller.request_toggle("hotkey F9")
    controller.request_toggle("hotkey F9")  # key repeat within the debounce window
    assert toggles == ["toggle"]

    # The corner failsafe is one-shot and must not restart a paused task.
    controller.request_stop("corner")
    controller.request_stop("corner")
    assert stops == ["stop"]


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS build only")
def test_native_helper_builds_and_reports_boolean_permissions():
    status = MacOSHelper().permissions(prompt=False)
    assert set(status) == {"accessibility", "screenRecording"}
    assert all(isinstance(value, bool) for value in status.values())


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS system font only")
def test_macos_screenshot_font_is_available():
    assert find_annotation_font() == "/System/Library/Fonts/Hiragino Sans GB.ttc"


def test_screenshot_font_lookup_does_not_require_windows_environment(monkeypatch):
    expected_font = "/System/Library/Fonts/Hiragino Sans GB.ttc"
    monkeypatch.delenv("WINDIR", raising=False)
    monkeypatch.setattr(screenshot_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        screenshot_module.os.path,
        "isfile",
        lambda path: path == expected_font,
    )

    assert find_annotation_font() == expected_font


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows import guard")
def test_gui_hotkey_modules_import_without_windows_ctypes():
    debug_tab = importlib.import_module("ok.gui.debug.DebugTab")
    start_card = importlib.import_module("ok.gui.start.StartCard")

    assert debug_tab.windll is None
    assert start_card.windll is None


def test_screen_capture_picks_up_the_chrome_that_appears_after_the_canvas_locked():
    """A game that was still loading must not keep an uncropped canvas forever."""
    helper = FakeHelper([window_record(width=748, height=500)])
    _, capture = make_capture(helper, canvas_mode="auto")
    rng = np.random.default_rng(21)

    # Loading state: no title bar visible, so the canvas locks on the full frame.
    loading = rng.integers(0, 255, (500, 748, 3), dtype=np.uint8)
    for _ in range(capture._CANVAS_STABLE_FRAMES):
        capture._normalize_content_frame(loading)
    assert capture._chrome_rows == 0
    assert capture.canvas_transform["crop_y"] == 0

    # The game finished loading and now draws the title bar.
    loaded = title_bar_frame()
    for _ in range(capture._CANVAS_STABLE_FRAMES):
        capture._normalize_content_frame(loaded)
    assert capture._chrome_rows == 32
    assert capture.canvas_transform["crop_y"] == 32


def test_chrome_height_is_remembered_and_reused_on_a_flat_screen(tmp_path, monkeypatch):
    """A session that opens on a flat UI (the map screen) still gets the right canvas."""
    cache_path = Path(os.environ['OKWW_MACOS_CANVAS_CACHE'])
    first = FakeHelper([window_record(width=750, height=500)])
    _, capture = make_capture(first, canvas_mode='auto')
    for _ in range(capture._CANVAS_STABLE_FRAMES):
        capture._normalize_content_frame(title_bar_frame())
    assert capture._chrome_rows == 32
    assert cache_path.is_file()

    # New session, now on a screen whose top rows are flat like the title bar.
    second = FakeHelper([window_record(width=750, height=500)])
    _, fresh = make_capture(second, canvas_mode='auto')
    flat = np.full((500, 748, 3), 24, dtype=np.uint8)
    for _ in range(fresh._CANVAS_STABLE_FRAMES):
        fresh._normalize_content_frame(flat)
    assert fresh._chrome_rows == 32, 'the remembered title bar height should be reused'
    assert fresh.canvas_transform['crop_y'] == 32


@pytest.fixture(autouse=True)
def _isolate_canvas_cache(tmp_path, monkeypatch):
    """Every test starts with an empty learned-title-bar cache."""
    monkeypatch.setenv('OKWW_MACOS_CANVAS_CACHE', str(tmp_path / 'macos_canvas.json'))


class TestScreenCaptureKitFallback(unittest.TestCase):
    """Quartz returns nothing for some windows; ScreenCaptureKit reads them."""

    def setUp(self):
        import ok.platform.macos.cgwindow as module

        self.module = module
        self.original_preference = module._sck_preference_until
        module._sck_preference_until = 0.0

    def tearDown(self):
        self.module._sck_preference_until = self.original_preference

    def test_quartz_failure_falls_back_to_screen_capture_kit(self):
        import Quartz

        calls = []

        def fake_fallback(window_id, helper=None, expect_size=None):
            calls.append(window_id)
            return np.full((5, 5, 3), 7, dtype=np.uint8)

        original_quartz = Quartz.CGWindowListCreateImage
        original_fallback = self.module._sck_fallback
        Quartz.CGWindowListCreateImage = lambda *args, **kwargs: None
        self.module._sck_fallback = fake_fallback
        try:
            image = self.module.capture_window_image(4321)
        finally:
            Quartz.CGWindowListCreateImage = original_quartz
            self.module._sck_fallback = original_fallback
        self.assertIsNotNone(image)
        self.assertEqual(calls, [4321])
        self.assertEqual(image.shape, (5, 5, 3))

    def test_once_screen_capture_kit_works_it_is_preferred(self):
        import Quartz

        fallback_calls = []

        def fake_fallback(window_id, helper=None, expect_size=None):
            fallback_calls.append(window_id)
            return np.full((4, 4, 3), 3, dtype=np.uint8)

        quartz_calls = []

        def fake_quartz(*args, **kwargs):
            quartz_calls.append(1)
            return None

        original_quartz = Quartz.CGWindowListCreateImage
        original_fallback = self.module._sck_fallback
        Quartz.CGWindowListCreateImage = fake_quartz
        self.module._sck_fallback = fake_fallback
        try:
            self.module.capture_window_image(99)
            self.module.capture_window_image(99)
        finally:
            Quartz.CGWindowListCreateImage = original_quartz
            self.module._sck_fallback = original_fallback
        self.assertEqual(len(fallback_calls), 2, 'the working path must be reused')
        self.assertEqual(len(quartz_calls), 1, 'Quartz must not be retried while the '
                                               'preference is active')

    def test_a_wrongly_sized_frame_is_rejected(self):
        """A frame from another window must not reach the recognisers."""
        import Quartz

        original_fallback = self.module._sck_fallback
        try:
            self.module._sck_fallback = original_fallback
            self.module._sck_preference_until = 0.0
            self.module.Quartz = Quartz
            # Size check happens inside the real fallback: give it a fake helper run.
            import numpy as np
            import tempfile
            from pathlib import Path as _Path

            import cv2

            directory = _Path(tempfile.mkdtemp())
            wrong = directory / 'wrong.png'
            cv2.imwrite(str(wrong), np.zeros((100, 200, 3), dtype=np.uint8))

            class FakeHelper:
                def run(self, *arguments, check=False, timeout=10):
                    class Result:
                        stderr = ''
                    # pretend the helper wrote the file where it was asked to
                    cv2.imwrite(str(arguments[2]), np.zeros((100, 200, 3), dtype=np.uint8))
                    return Result()

            image = original_fallback(1234, FakeHelper(), expect_size=(864, 1182))
        finally:
            self.module._sck_fallback = original_fallback
        self.assertIsNone(image, 'a 200x100 frame for an 864x1182 window must be rejected')


class TestBlankFrameDetection(unittest.TestCase):
    """macOS 27 hands back flat frames for Metal windows; they must not be trusted."""

    def test_a_flat_dark_frame_is_blank(self):
        from ok.platform.macos.cgwindow import looks_blank

        flat = np.full((1182, 1728, 3), 44, dtype=np.uint8)
        self.assertTrue(looks_blank(flat), 'the MaaTools flat 44/255 frame must be detected')

    def test_a_real_looking_frame_is_not_blank(self):
        from ok.platform.macos.cgwindow import looks_blank

        rng = np.random.default_rng(7)
        busy = rng.integers(0, 255, size=(1182, 1728, 3), dtype=np.uint8)
        self.assertFalse(looks_blank(busy))

    def test_a_dark_but_structured_frame_is_not_blank(self):
        """Night scenes are dark yet recognised fine, so variation must be respected."""
        from ok.platform.macos.cgwindow import looks_blank

        dark = np.full((1182, 1728, 3), 30, dtype=np.uint8)
        dark[100:200, 100:900] = 200      # HUD and skill icons
        self.assertFalse(looks_blank(dark))

    def test_a_blank_quartz_frame_triggers_the_screen_capture_kit_path(self):
        import Quartz

        from ok.platform.macos import cgwindow

        calls = []

        def fake_fallback(window_id, helper=None, expect_size=None):
            calls.append(window_id)
            rng = np.random.default_rng(3)
            return rng.integers(0, 255, size=(1182, 1728, 3), dtype=np.uint8)

        original_quartz = Quartz.CGWindowListCreateImage
        original_bgr = cgwindow.image_to_bgr
        original_fallback = cgwindow._sck_fallback
        original_preference = cgwindow._sck_preference_until
        cgwindow._sck_preference_until = 0.0
        Quartz.CGWindowListCreateImage = lambda *args, **kwargs: object()
        cgwindow.image_to_bgr = lambda image: np.full((1182, 1728, 3), 44, dtype=np.uint8)
        cgwindow._sck_fallback = fake_fallback
        try:
            result = cgwindow.capture_window_image(4321, expect_size=(1728, 1182))
        finally:
            Quartz.CGWindowListCreateImage = original_quartz
            cgwindow.image_to_bgr = original_bgr
            cgwindow._sck_fallback = original_fallback
            cgwindow._sck_preference_until = original_preference
        self.assertEqual(calls, [4321], 'a blank Quartz frame must trigger the fallback')
        self.assertGreater(int(result.std()), 6)

    def test_a_good_quartz_frame_does_not_trigger_the_fallback(self):
        import Quartz

        from ok.platform.macos import cgwindow

        calls = []
        original_quartz = Quartz.CGWindowListCreateImage
        original_bgr = cgwindow.image_to_bgr
        original_fallback = cgwindow._sck_fallback
        original_preference = cgwindow._sck_preference_until
        cgwindow._sck_preference_until = 0.0
        Quartz.CGWindowListCreateImage = lambda *args, **kwargs: object()
        cgwindow.image_to_bgr = lambda image: np.random.default_rng(5).integers(
            0, 255, size=(1182, 1728, 3), dtype=np.uint8)
        cgwindow._sck_fallback = lambda *a, **k: calls.append(1)
        try:
            cgwindow.capture_window_image(4321, expect_size=(1728, 1182))
        finally:
            Quartz.CGWindowListCreateImage = original_quartz
            cgwindow.image_to_bgr = original_bgr
            cgwindow._sck_fallback = original_fallback
            cgwindow._sck_preference_until = original_preference
        self.assertEqual(calls, [], 'a healthy frame must not cost an extra capture')


class TestWindowLayerSelection(unittest.TestCase):
    """The game keeps extra windows around; layer 0 tells the real ones apart."""

    def _window(self, window_id, width, height, layer, on_screen=True, active=False):
        from ok.platform.macos.window import MacWindowInfo

        return MacWindowInfo.from_dict({
            'windowID': window_id, 'pid': 1, 'bundleIdentifier': 'com.kurogame.mingchao',
            'ownerName': '鸣潮', 'title': '', 'x': 0, 'y': 0, 'width': width,
            'height': height, 'onScreen': on_screen, 'active': active, 'layer': layer,
        })

    def test_menu_bar_sized_window_is_not_selected(self):
        from ok.platform.macos.window import MacWindow

        window = MacWindow.__new__(MacWindow)
        window.bundle_ids = ['com.kurogame.mingchao']
        window.owner_names = []
        window.titles = None
        window.window_id = 0
        window._unusable_windows = {}
        stripped = [self._window(11, 1728, 33, layer=24),      # the menu bar strip
                    self._window(22, 864, 591, layer=0)]       # the game content window
        chosen = MacWindow._select_window(window, stripped)
        self.assertEqual(chosen.window_id, 22, 'the layer-0 content window must win')

    def test_largest_layer_zero_window_still_wins_by_area(self):
        from ok.platform.macos.window import MacWindow

        window = MacWindow.__new__(MacWindow)
        window.bundle_ids = ['com.kurogame.mingchao']
        window.owner_names = []
        window.titles = None
        window.window_id = 0
        window._unusable_windows = {}
        stripped = [self._window(31, 900, 600, layer=0), self._window(32, 1600, 900, layer=0)]
        chosen = MacWindow._select_window(window, stripped)
        self.assertEqual(chosen.window_id, 32)
