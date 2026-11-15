import ast
import re
import sys
import time
import unittest
from pathlib import Path

BASE_COMBAT = Path(__file__).resolve().parents[1] / 'src' / 'task' / 'BaseCombatTask.py'
BASE_WW = Path(__file__).resolve().parents[1] / 'src' / 'task' / 'BaseWWTask.py'


def load_method(path, class_name, name, extra_imports=()):
    module = ast.parse(path.read_text(encoding='utf-8'))
    class_node = next(node for node in module.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in class_node.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
    body = [
        ast.Import(names=[ast.alias(name='re', asname=None)]),
        ast.Import(names=[ast.alias(name='sys', asname=None)]),
        ast.Import(names=[ast.alias(name='time', asname=None)]),
        *extra_imports,
    ]
    compiled = ast.fix_missing_locations(ast.Module(body=[
        *body,
        ast.ClassDef(name='Holder', bases=[], keywords=[], decorator_list=[], body=[method]),
    ], type_ignores=[]))
    from ok import logger

    namespace = {'logger': logger}
    exec(compile(compiled, '<test>', 'exec'), namespace)
    return namespace['Holder'].__dict__[name]


class FakeChar:
    def __init__(self, is_main_dps):
        self.is_main_dps = is_main_dps
        self.name = 'main' if is_main_dps else 'support'


class FakeTask:
    def __init__(self, current, chars):
        self._current = current
        self.chars = chars

    def keep_current_char_only(self):
        return True

    def get_current_char(self, raise_exception=True):
        return self._current

    def log_info(self, *args, **kwargs):
        pass


class TestMainDpsLeftTheField(unittest.TestCase):

    def setUp(self):
        self.method = load_method(BASE_COMBAT, 'BaseCombatTask', 'main_dps_left_the_field')

    def test_no_signal_while_the_main_dps_is_in_the_field(self):
        main = FakeChar(True)
        task = FakeTask(main, [main, FakeChar(False)])
        self.assertFalse(self.method(task))

    def test_support_in_the_field_after_the_main_dps_is_treated_as_a_death(self):
        main = FakeChar(True)
        support = FakeChar(False)
        task = FakeTask(main, [main, support])
        self.method(task)                       # sees the main DPS first
        task._current = support
        self.assertFalse(self.method(task))     # within the grace period
        task._main_dps_absent_since = time.time() - 10
        self.assertTrue(self.method(task))      # grace elapsed -> death

    def test_no_signal_when_the_main_dps_was_never_seen(self):
        support = FakeChar(False)
        task = FakeTask(support, [FakeChar(True), support])
        self.assertFalse(self.method(task))

    def test_disabled_when_not_farming_with_one_character(self):
        main, support = FakeChar(True), FakeChar(False)
        task = FakeTask(support, [main, support])
        task.keep_current_char_only = lambda: False
        self.assertFalse(self.method(task))


@unittest.skipIf(sys.platform == 'win32', 'macOS only sweep')
class TestPickupSweepGating(unittest.TestCase):

    def test_collects_the_drop_that_lands_late(self):
        """The drop lands after the kill: waiting in place must pick it up."""
        method = load_method(BASE_WW, 'BaseWWTask', 'ensure_echo_collected')

        class Task:
            def __init__(self):
                self.checks = 0

            def pick_echo(self):
                self.checks += 1
                return self.checks > 3      # the echo lands after a few checks

            def find_echos(self):
                return []

            def send_key(self, *args, **kwargs):
                raise AssertionError('must not walk when the prompt is enough')

            def sleep(self, seconds):
                pass

            def log_debug(self, *args, **kwargs):
                pass

        task = Task()
        self.assertTrue(method(task, seconds=20.0))

    def test_gives_up_when_no_drop_ever_lands(self):
        method = load_method(BASE_WW, 'BaseWWTask', 'ensure_echo_collected')

        class Task:
            def pick_echo(self):
                return False

            def find_echos(self):
                return []

            def send_key(self, *args, **kwargs):
                raise AssertionError('nothing to walk to')

            send_key_down = send_key_up = send_key

            def sleep(self, seconds):
                pass

            def log_debug(self, *args, **kwargs):
                pass

        self.assertFalse(method(Task(), seconds=3.0))

    def test_nothing_on_the_ground_only_gets_a_short_verify(self):
        """A quick check is fine, a long wander is not (it circled for 25s once)."""
        method = load_method(BASE_WW, 'BaseWWTask', 'ensure_echo_collected')

        class Task:
            def __init__(self):
                self.walked = 0
                self.states = []

            def pick_echo(self):
                return False

            def find_echos(self):
                return []

            def send_key(self, *args, **kwargs):
                pass

            def send_key_down(self, *args, **kwargs):
                self.walked += 1

            def send_key_up(self, *args, **kwargs):
                pass

            def sleep(self, seconds):
                self.states.append(seconds)

            def log_debug(self, *args, **kwargs):
                pass

        task = Task()
        self.assertFalse(method(task, seconds=25.0))
        self.assertLessEqual(task.walked, 3, 'an empty arena must not be swept for long')

    def test_a_detected_drop_gets_the_full_sweep(self):
        method = load_method(BASE_WW, 'BaseWWTask', 'ensure_echo_collected')

        class Task:
            def __init__(self):
                self.walked = 0
                self.picked = 0

            def pick_echo(self):
                self.picked += 1
                return self.picked > 2      # absorbed on the third check

            def find_echos(self):
                return [object()]

            def send_key(self, *args, **kwargs):
                pass

            def send_key_down(self, *args, **kwargs):
                self.walked += 1

            def send_key_up(self, *args, **kwargs):
                pass

            def sleep(self, seconds):
                pass

            def log_debug(self, *args, **kwargs):
                pass

        task = Task()
        self.assertTrue(method(task, seconds=25.0))
        self.assertGreater(task.picked, 1)


if __name__ == '__main__':
    unittest.main()
