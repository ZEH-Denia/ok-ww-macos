import ast
import re
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src' / 'combat' / 'CombatCheck.py'


def load_method(name):
    """Extract one method so it can be tested without the whole app."""
    module = ast.parse(SRC.read_text(encoding='utf-8'))
    class_node = next(node for node in module.body
                      if isinstance(node, ast.ClassDef) and node.name == 'CombatCheck')
    method = next(node for node in class_node.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
    consts = [node for node in class_node.body
              if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'OBJECTIVE_BOX']
    pattern = [node for node in class_node.body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'CLEARED_OBJECTIVE']
    compiled = ast.fix_missing_locations(ast.Module(body=[
        ast.Import(names=[ast.alias(name='re', asname=None)]),
        ast.Import(names=[ast.alias(name='sys', asname=None)]),
        ast.Import(names=[ast.alias(name='time', asname=None)]),
        ast.ImportFrom(module='ok', names=[ast.alias(name='find_boxes_by_name', asname=None)], level=0),
        ast.ImportFrom(module='ok', names=[ast.alias(name='logger', asname=None)], level=0),
        ast.ClassDef(name='Holder', bases=[], keywords=[], decorator_list=[],
                     body=[*pattern, *consts, method]),
    ], type_ignores=[]))
    from ok import logger

    namespace = {'logger': logger}
    exec(compile(compiled, '<test>', 'exec'), namespace)
    return namespace['Holder'].__dict__[name]


class FakeBox:
    def __init__(self, name):
        self.name = name
        self.x = self.y = 0
        self.width = self.height = 10


class FakeTask:
    OBJECTIVE_BOX = (0.0, 0.14, 0.36, 0.40)
    CLEARED_OBJECTIVE = re.compile('领取奖励|挑战成功|挑战结束|通关')

    def __init__(self, texts):
        self.texts = texts
        self.ocr_calls = 0

    def box_of_screen(self, *args, **kwargs):
        return 'objective box'

    def ocr(self, box=None, match=None, **kwargs):
        self.ocr_calls += 1
        return [FakeBox(text) for text in self.texts]


@unittest.skipIf(sys.platform == 'win32', 'macOS only signal')
class TestChallengeCleared(unittest.TestCase):

    def test_cleared_text_is_detected(self):
        method = load_method('challenge_cleared')
        self.assertTrue(method(FakeTask(['领取奖励'])))
        self.assertTrue(method(FakeTask(['挑战成功'])))

    def test_fighting_objective_is_not_cleared(self):
        method = load_method('challenge_cleared')
        self.assertFalse(method(FakeTask(['击败敌人'])))

    def test_result_is_sticky_so_one_missed_frame_does_not_resume_the_fight(self):
        method = load_method('challenge_cleared')
        task = FakeTask(['领取奖励'])
        self.assertTrue(method(task))
        # Next frames read 击败敌人 again (the objective of the next round), but within
        # the sticky window the challenge still counts as cleared.
        task.texts = ['击败敌人']
        task._cleared_checked_at = 0  # force a fresh read
        self.assertTrue(method(task))

    def test_reads_are_throttled(self):
        method = load_method('challenge_cleared')
        task = FakeTask(['击败敌人'])
        method(task)
        calls = task.ocr_calls
        for _ in range(5):
            method(task)
        self.assertEqual(calls, task.ocr_calls, 'throttled reads must not re-run OCR')


if __name__ == '__main__':
    unittest.main()
