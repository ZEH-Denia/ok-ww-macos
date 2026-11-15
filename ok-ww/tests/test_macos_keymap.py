"""Guard the macOS key map used by ok-ww.

The native helper rejects unknown key names ("Unsupported key: ..."), and a
rejected key is easy to miss at runtime: the task simply stops pressing it.
These tests cross-check every key ok-ww can send against the Swift helper's map.
"""

import re
import sys
import unittest
from pathlib import Path

import config

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
SWIFT_HELPER = REPO_ROOT / 'ok-script' / 'ok' / 'platform' / 'macos' / 'native_helper.swift'

KEY_CALL = re.compile(r"send_key(?:_down|_up)?\(\s*(?:after_sleep=\d+(?:\.\d+)?,\s*)?['\"]([^'\"]+)['\"]")
MOUSE_BUTTONS = {'left', 'right', 'middle'}


def swift_key_codes() -> set[str]:
    source = SWIFT_HELPER.read_text(encoding='utf-8')
    match = re.search(r'private let keyCodes: \[String: CGKeyCode\] = \[(.*?)\n\]', source, re.S)
    if not match:
        raise AssertionError(f'keyCodes dictionary not found in {SWIFT_HELPER}')
    return {name.lower() for name in re.findall(r'"([^"]+)"\s*:', match.group(1))}


def literal_keys_used_by_ok_ww() -> dict[str, set[str]]:
    """Collect send_key('x') style literals from the app source."""
    used: dict[str, set[str]] = {}
    for path in (APP_DIR / 'src').rglob('*.py'):
        for key in KEY_CALL.findall(path.read_text(encoding='utf-8', errors='ignore')):
            if key.isidentifier() or key.isprintable():
                used.setdefault(key.lower(), set()).add(path.name)
    return used


class TestMacosKeyMap(unittest.TestCase):

    def setUp(self):
        self.key_codes = swift_key_codes()

    def test_swift_helper_is_present(self):
        self.assertTrue(SWIFT_HELPER.is_file(), f'missing native helper source: {SWIFT_HELPER}')
        self.assertIn('esc', self.key_codes)
        self.assertIn('f2', self.key_codes)

    def test_every_configurable_game_hotkey_can_be_sent(self):
        from config import key_config_option

        missing = {
            name: key
            for name, key in key_config_option.default_config.items()
            if str(key).lower() not in self.key_codes
        }
        self.assertEqual({}, missing, f'game hotkeys missing from the macOS key map: {missing}')

    def test_every_literal_key_used_by_the_tasks_can_be_sent(self):
        literals = literal_keys_used_by_ok_ww()
        # Guard against a vacuous pass: these keys are definitely sent by tasks.
        # ('s' is sent through a variables-based direction list, so it is covered
        # by the config/hotkey checks above rather than the literal scan.)
        for expected in ('esc', 'f', 'w', 'a', 'd', 'm'):
            self.assertIn(expected, literals, f'key literal scan missed {expected!r}')
        # Menu keys ok-ww sends directly from the task layer.
        missing = {
            key: sorted(files)
            for key, files in literals.items()
            if key not in self.key_codes and key not in MOUSE_BUTTONS
        }
        self.assertEqual({}, missing, f'keys used by tasks but missing from the key map: {missing}')

    def test_mouse_buttons_are_supported(self):
        source = SWIFT_HELPER.read_text(encoding='utf-8')
        buttons = set(re.findall(r'case "(\w+)": return \.\w+', source))
        self.assertTrue(MOUSE_BUTTONS.issubset(buttons),
                        f'mouse buttons missing in the helper: {MOUSE_BUTTONS - buttons}')


@unittest.skipIf(sys.platform != 'darwin', 'macOS backend only')
class TestMacosRuntimeKeys(unittest.TestCase):

    def test_foreground_interaction_accepts_every_game_hotkey(self):
        from ok.device.interaction_methods.macos import MacForegroundInteraction
        from config import key_config_option

        for name, key in key_config_option.default_config.items():
            resolved = MacForegroundInteraction._key_name(key)
            self.assertTrue(resolved, f'{name} resolved to an empty key name')


if __name__ == '__main__':
    unittest.main()
