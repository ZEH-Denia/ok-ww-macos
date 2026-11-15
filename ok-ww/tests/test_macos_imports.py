"""Import sentinels for the non-Windows platforms.

The task registry is imported lazily from ``config.config['onetime_tasks']`` /
``['trigger_tasks']``. Any module-level ``import win32api`` / ``win32con`` /
``BrowserInteraction`` breaks that registry on macOS without failing loudly:
``TaskExecutor`` logs the failed task and silently drops it, so the app starts
but the dropped task's dependants (AutoCombatTask, MouseResetTask, ...) vanish
from the GUI. These tests fail fast instead.
"""

import importlib
import sys
import unittest

import config


def task_targets():
    task_config = config.config
    for entry in (*task_config['onetime_tasks'], *task_config['trigger_tasks']):
        yield entry[0], entry[1]


@unittest.skipIf(sys.platform == 'win32', 'Windows-only task modules are expected here')
class TestMacosTaskRegistry(unittest.TestCase):

    def test_every_registered_task_imports_on_this_platform(self):
        failures = []
        for module_name, task_name in task_targets():
            try:
                importlib.import_module(module_name)
            except Exception as error:  # noqa: BLE001 - report every failing task
                failures.append(f'{task_name} ({module_name}): {type(error).__name__}: {error}')
        self.assertEqual([], failures, 'task modules failed to import on this platform')

    def test_windows_only_tasks_are_dropped_from_the_registry(self):
        names = {task_name for _, task_name in task_targets()}
        if sys.platform == 'darwin':
            self.assertNotIn('MultiAccountDailyTask', names)

    def test_no_pywin32_module_is_loaded(self):
        leaked = sorted({name.split('.')[0] for name in sys.modules if name.split('.')[0] == 'win32api'
                         or name.startswith(('win32', 'pywintypes', 'comtypes', 'pydirectinput'))})
        self.assertEqual([], leaked, f'Windows-only modules were imported: {leaked}')


@unittest.skipIf(sys.platform == 'win32', 'macOS configuration checks')
class TestMacosConfig(unittest.TestCase):

    def test_macos_platform_block_is_present(self):
        macos_config = config.config.get('macos')
        self.assertIsNotNone(macos_config, "config.py is missing the 'macos' platform block")
        self.assertEqual('com.kurogame.mingchao', macos_config['bundle_id'])
        self.assertEqual('MacForeground', macos_config['interaction'])
        # The in-process backend leads because SCStream dies with
        # SCStreamErrorDomain -3805 on this macOS build; ScreenCaptureKit remains as
        # the alternative for machines where the stream works.
        self.assertEqual(['CGWindowList', 'ScreenCaptureKit'], macos_config['capture_method'])

    def test_openvino_and_npu_stay_windows_only(self):
        params = config.config['ocr']['params']
        self.assertFalse(params['use_openvino'])
        self.assertFalse(params['use_npu'])


if __name__ == '__main__':
    unittest.main()
