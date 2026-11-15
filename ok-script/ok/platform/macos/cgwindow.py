"""In-process CoreGraphics window capture for macOS.

ScreenCaptureKit's ``SCStream`` needs a helper process and, on some machines and
macOS builds, dies with ``SCStreamErrorDomain -3805`` ("the application connection
was interrupted") without ever delivering a frame. ``CGWindowListCreateImage``
still works in-process through PyObjC and is an order of magnitude faster than the
``screencapture(1)`` fallback (measured 22-26 ms/frame for a 1728x1182 window versus
4.3 FPS), so it is the preferred macOS backend.

Reading the pixels goes through a bitmap context drawn into a buffer we own.
Two alternatives were measured and rejected on macOS 27:

* ``CGDataProviderCopyData`` + ``bytes()``: leaks the image's backing store,
  ~7.9 MB per frame (6.3 GB after 800 frames) which ends a farming session.
* wrapping the capture in ``objc.autorelease_pool()``: far worse, ~30 MB per frame.
* explicitly ``CFRelease``-ing the returned objects: PyObjC owns them, so that
  crashes the process.

The bitmap context path holds steady at ~344 MB over 800 frames.
"""

from __future__ import annotations

import ctypes
import time
from pathlib import Path

import numpy as np

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)

_color_space = None


def quartz_available() -> bool:
    try:
        import Quartz  # noqa: F401

        return True
    except ImportError:
        return False


def _bitmap_color_space():
    global _color_space
    if _color_space is None:
        import Quartz

        _color_space = Quartz.CGColorSpaceCreateDeviceRGB()
    return _color_space


def looks_blank(image, uniformity=6.0, brightness=120.0) -> bool:
    """True when a captured frame carries no picture.

    On macOS 27 ``CGWindowListCreateImage`` stops returning the content of Metal-rendered
    windows: the window is fine, but the capture is a flat dark image (reported as
    "all pixels around 44/255" in MaaTools' fix for the same problem), and then every
    recogniser fails silently - a run looks like "nothing on screen" while the task
    carries on. A real game frame has strong variation (HUD, skill icons, terrain), so
    both tests are run on a small downsample.
    """
    try:
        import cv2
    except Exception:  # noqa: BLE001
        return False
    if image is None or image.size == 0:
        return True
    small = cv2.resize(image, (96, 54), interpolation=cv2.INTER_AREA)
    return bool(float(small.std()) < uniformity and float(small.max()) < brightness)


def _sck_fallback(window_id: int, helper=None, expect_size=None):
    """One-shot ScreenCaptureKit capture, for windows Quartz cannot image.

    Measured: a game window can report on screen and active through the window list
    while ``CGWindowListCreateImage`` hands back nothing at all (which stalls a farm
    run: every frame is empty). The helper already drives ``SCScreenshotManager`` for a
    single frame - no stream to lose, no -3805 - so it makes a good fallback.
    """
    import tempfile

    import cv2

    from .helper import MacOSHelper

    helper = helper or MacOSHelper()
    path = Path(tempfile.mkdtemp()) / 'sck.png'
    try:
        result = helper.run('snapshot', int(window_id), str(path), check=False, timeout=20)
    except Exception as error:  # noqa: BLE001 - fallback must never raise
        logger.debug(f'SCK snapshot failed: {error}')
        return None
    if not path.is_file():
        logger.debug(f'SCK snapshot produced no file: {(result.stderr or "").strip()[:200]}')
        return None
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        return None
    if expect_size:
        expected_width, expected_height = expect_size
        width, height = image.shape[1], image.shape[0]
        # A wildly different size means ScreenCaptureKit resolved another window (the
        # game keeps several around, measured: 3456x2168 instead of the window's
        # 1728x1182). Feeding that to the recognisers silently breaks every detection,
        # so it is rejected and the capture path re-selects the window instead.
        if (abs(width - expected_width) > max(8, expected_width * 0.05)
                or abs(height - expected_height) > max(8, expected_height * 0.05)):
            logger.warning(f'ScreenCaptureKit returned {width}x{height} for window '
                           f'{window_id}, expected about {expected_width}x{expected_height}: '
                           f'ignoring the frame')
            return None
    logger.info(f'captured window {window_id} through ScreenCaptureKit ({image.shape[1]}x{image.shape[0]})')
    return image


# Once Quartz has failed for a window it tends to keep failing for a while, and every
# fallback costs a helper process, so the working path is remembered briefly.
_sck_preference_until = 0.0
SCK_PREFERENCE_SECONDS = 30.0


def capture_window_image(window_id: int | None = None, *, helper=None, expect_size=None):
    """Capture one window (or the whole screen) as a BGR numpy array."""
    import Quartz

    global _sck_preference_until
    if window_id and time.monotonic() < _sck_preference_until:
        image = _sck_fallback(window_id, helper, expect_size)
        if image is not None:
            return image
        _sck_preference_until = 0.0  # ScreenCaptureKit failed too: try Quartz again

    rect = Quartz.CGRectNull
    if window_id:
        option = Quartz.kCGWindowListOptionIncludingWindow
        image = Quartz.CGWindowListCreateImage(
            rect, option, int(window_id), Quartz.kCGWindowImageBoundsIgnoreFraming)
    else:
        image = Quartz.CGWindowListCreateImage(
            rect,
            Quartz.kCGWindowListOptionOnScreenOnly,
            Quartz.kCGNullWindowID,
            Quartz.kCGWindowImageDefault,
        )
    if image is None:
        if not window_id:
            return None
        image = _sck_fallback(window_id, helper, expect_size)
        if image is not None:
            _sck_preference_until = time.monotonic() + SCK_PREFERENCE_SECONDS
        return image

    captured = image_to_bgr(image)
    if window_id and looks_blank(captured):
        # The window renders fine but Quartz handed back a flat frame (macOS 27 + Metal).
        # ScreenCaptureKit captures the real composited content, so prefer its result;
        # if it is no better the Quartz frame is returned rather than nothing, so a
        # genuinely dark scene does not put the capture path into a retry loop.
        logger.info(f'window {window_id} captured as a blank frame through Quartz, '
                    f'trying ScreenCaptureKit')
        fallback = _sck_fallback(window_id, helper, expect_size)
        if fallback is not None and not looks_blank(fallback):
            _sck_preference_until = time.monotonic() + SCK_PREFERENCE_SECONDS
            return fallback
    return captured


def image_to_bgr(image) -> np.ndarray | None:
    """Draw a CGImage into our own buffer and return it as BGR."""
    import Quartz

    width = int(Quartz.CGImageGetWidth(image))
    height = int(Quartz.CGImageGetHeight(image))
    if width <= 0 or height <= 0:
        return None

    buffer = (ctypes.c_ubyte * (width * 4 * height))()
    context = Quartz.CGBitmapContextCreate(
        buffer,
        width,
        height,
        8,
        width * 4,
        _bitmap_color_space(),
        Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaPremultipliedFirst,
    )
    if context is None:
        logger.warning("CGBitmapContextCreate returned None")
        return None
    # The context is released by PyObjC; calling CGContextRelease here crashes.
    Quartz.CGContextDrawImage(context, Quartz.CGRectMake(0, 0, width, height), image)
    pixels = np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 4)
    # Premultiplied BGRA written into our buffer, in the buffer's own byte order.
    return np.ascontiguousarray(pixels[:, :, :3])
