import ast
import os
import sys
import unittest
from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / 'src' / 'task' / 'BaseWWTask.py'


def load_method(name):
    """Extract one method from BaseWWTask so it can be tested without the app."""
    module = ast.parse(SRC.read_text(encoding='utf-8'))
    class_node = next(node for node in module.body
                      if isinstance(node, ast.ClassDef) and node.name == 'BaseWWTask')
    method = next((node for node in class_node.body
                   if isinstance(node, ast.FunctionDef) and node.name == name), None)
    assert method is not None, f'BaseWWTask should define {name}'
    compiled = ast.fix_missing_locations(ast.Module(body=[
        ast.Import(names=[ast.alias(name='re', asname=None)]),
        ast.Import(names=[ast.alias(name='sys', asname=None)]),
        ast.ImportFrom(module='ok', names=[ast.alias(name='logger', asname=None)], level=0),
        ast.ClassDef(name='Holder', bases=[], keywords=[], decorator_list=[], body=[method]),
    ], type_ignores=[]))
    namespace = {}
    exec(compile(compiled, '<test>', 'exec'), namespace)
    return namespace['Holder'].__dict__[name]


class FakeBox:
    def __init__(self, x, y, width, height, name=''):
        self.x, self.y, self.width, self.height, self.name = x, y, width, height, name

    def copy(self, x_offset=0, y_offset=0, width_offset=0, height_offset=0, name=None):
        return FakeBox(self.x + x_offset, self.y + y_offset,
                       self.width + width_offset, self.height + height_offset,
                       name or self.name)

    def __repr__(self):
        return f'Box({self.x:.0f},{self.y:.0f},{self.width:.0f}x{self.height:.0f},{self.name})'


class FakeTask:
    import re as _re

    _F_PROMPT_PATTERN = _re.compile('吸收|调查|拾取|开启|Absorb|Pick')
    PICK_UP_TEXT = ['吸收', 'Absorb']

    def __init__(self, texts, enabled=True):
        self.texts = texts
        self.config = {'OCR Pickup Prompt (macOS)': enabled}
        self.search_box = FakeBox(800, 500, 200, 300, 'f_search_box')

    @property
    def f_search_box(self):
        return self.search_box

    def ocr(self, box=None, match=None):
        self.requested = (box, match)
        return self.texts


@unittest.skipIf(sys.platform == 'win32', 'macOS only fallback')
class TestOcrPickupPrompt(unittest.TestCase):

    def test_returned_box_is_the_prompt_label(self):
        method = load_method('find_f_by_ocr')
        label = FakeBox(1000, 560, 40, 16, '吸收')
        box = method(FakeTask([label]))
        self.assertIsNotNone(box)
        self.assertEqual('pick_up_label_ocr', box.name)
        # The label is part of the prompt, so it is returned unchanged: callers only
        # need "is there a prompt", and no guessed badge offset can drift.
        self.assertEqual((label.x, label.y, label.width, label.height),
                         (box.x, box.y, box.width, box.height))

    def test_no_text_means_no_prompt(self):
        method = load_method('find_f_by_ocr')
        self.assertIsNone(method(FakeTask([])))

    def test_option_can_turn_the_fallback_off(self):
        method = load_method('find_f_by_ocr')
        label = FakeBox(1000, 560, 40, 16, '吸收')
        self.assertIsNone(method(FakeTask([label], enabled=False)))

    def test_target_text_is_passed_through_to_the_ocr(self):
        method = load_method('find_f_by_ocr')
        task = FakeTask([FakeBox(1000, 560, 40, 16, 'Absorb')])
        import re

        pattern = re.compile('吸收|Absorb')
        method(task, pattern)
        self.assertEqual([pattern], task.requested[1])
        self.assertEqual(task.search_box, task.requested[0])


if __name__ == '__main__':
    unittest.main()
