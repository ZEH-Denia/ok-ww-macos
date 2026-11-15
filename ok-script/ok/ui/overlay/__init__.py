"""Platform-neutral game overlay implementations."""

import sys

if sys.platform == "win32":
    from ok.ui.overlay.win32_gdi import Win32GdiOverlay
else:
    Win32GdiOverlay = None

__all__ = ["Win32GdiOverlay"]
