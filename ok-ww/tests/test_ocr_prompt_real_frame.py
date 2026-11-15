"""Integration test for the macOS OCR interaction-prompt fallback.

The F badge template only reaches ~0.15 on the App Store client (measured on live
frames, at exactly the annotated position), so pickup has to come from reading the
prompt's label. This test paints a realistic prompt onto a real captured frame and
runs the real OCR engine through ``BaseWWTask.find_f_by_ocr``, which is the only way
to validate the fallback without waiting for an in-game drop.

Skipped when no captured frame or OCR model is available.
"""

import json
import re
import sys
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
FRAME_CANDIDATES = (
    Path('/tmp/r7_combat_full.png'),
    Path('/tmp/okww_live.png'),
)
ANNOTATIONS = REPO_ROOT / 'ok-ww' / 'assets' / 'coco_annotations.json'


def load_annotated_box(name):
    """Return the scaled box for a feature, as the app would compute it."""
    if not ANNOTATIONS.is_file():
        return None
    data = json.loads(ANNOTATIONS.read_text(encoding='utf-8'))
    source = None
    for image in data.get('images', []):
        source = (image.get('width'), image.get('height'))
    for category in data.get('categories', []):
        if category.get('name') == name or category.get('key') == name:
            for annotation in data.get('annotations', []):
                if annotation.get('category_id') == category.get('id') and source:
                    x, y, w, h = annotation['bbox']
                    scale = min(1728 / source[0], 1118 / source[1])
                    return (x * scale + 130, y * scale, w * scale, h * scale)
    return None


class FakeBox:
    def __init__(self, x, y, width, height, name=''):
        self.x, self.y, self.width, self.height, self.name = x, y, width, height, name

    def copy(self, x_offset=0, y_offset=0, width_offset=0, height_offset=0, name=None):
        return FakeBox(self.x + x_offset, self.y + y_offset, self.width + width_offset,
                       self.height + height_offset, name or self.name)


@unittest.skipIf(sys.platform == 'win32', 'macOS only fallback')
class TestOcrPromptOnRealFrame(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        import cv2

        cls.cv2 = cv2
        cls.frame_path = next((p for p in FRAME_CANDIDATES if p.is_file()), None)
        if cls.frame_path is None:
            raise unittest.SkipTest('no captured frame available for the OCR test')
        cls.frame = cv2.imread(str(cls.frame_path))
        try:
            from onnxocr.onnx_paddleocr import ONNXPaddleOcr

            cls.ocr = ONNXPaddleOcr(use_npu=False, use_openvino=False)
        except Exception as error:  # noqa: BLE001
            raise unittest.SkipTest(f'OCR engine unavailable: {error}')

    CJK_FONTS = (
        '/System/Library/Fonts/PingFang.ttc',
        '/System/Library/Fonts/STHeiti Medium.ttc',
        '/Library/Fonts/Arial Unicode.ttf',
    )

    def _paint_label(self, frame, label, origin, size=30):
        """Draw the label with a real CJK font (cv2's Hershey fonts cannot)."""
        from PIL import Image, ImageDraw, ImageFont

        font = None
        for path in self.CJK_FONTS:
            if Path(path).is_file():
                try:
                    font = ImageFont.truetype(path, size)
                    break
                except OSError:
                    continue
        if font is None:
            raise unittest.SkipTest('no CJK font available to paint the prompt label')

        image = Image.fromarray(frame[:, :, ::-1])
        draw = ImageDraw.Draw(image)
        # The game draws prompt text with a dark outline so it stays readable on any
        # scenery; without it a painted white label on a bright frame is invisible.
        draw.text((origin[0], origin[1] - size), label, fill=(252, 252, 252), font=font,
                  stroke_width=3, stroke_fill=(18, 18, 18))
        return np.asarray(image)[:, :, ::-1].copy()

    def _task_with_prompt(self, label='吸收'):
        cv2 = self.cv2
        frame = self.frame.copy()
        height, width = frame.shape[:2]
        # Put the prompt where the game shows it: horizontal centre, slightly below.
        badge_w = badge_h = 30
        badge_x = width // 2 - 40
        badge_y = int(height * 0.52)
        cv2.rectangle(frame, (badge_x, badge_y), (badge_x + badge_w, badge_y + badge_h), (245, 245, 245), -1)
        cv2.putText(frame, 'F', (badge_x + 7, badge_y + badge_h - 8), cv2.FONT_HERSHEY_SIMPLEX,
                    0.9, (25, 25, 25), 2)
        text_x = badge_x + int(badge_w * 4.6)
        text_y = badge_y + badge_h - 2
        frame = self._paint_label(frame, label, (text_x, text_y), size=int(badge_h * 1.25))
        return frame, (badge_x, badge_y, badge_w, badge_h), (text_x, text_y)

    def test_fallback_locates_a_painted_prompt(self):
        import ast

        source = (REPO_ROOT / 'ok-ww' / 'src' / 'task' / 'BaseWWTask.py').read_text(encoding='utf-8')
        module = ast.parse(source)
        class_node = next(node for node in module.body
                          if isinstance(node, ast.ClassDef) and node.name == 'BaseWWTask')
        methods = [node for node in class_node.body
                   if isinstance(node, ast.FunctionDef) and node.name in ('find_f_by_ocr',)]
        compiled = ast.fix_missing_locations(ast.Module(body=[
            ast.Import(names=[ast.alias(name='re', asname=None)]),
            ast.Import(names=[ast.alias(name='sys', asname=None)]),
            ast.ImportFrom(module='ok', names=[ast.alias(name='logger', asname=None)], level=0),
            ast.ClassDef(name='Holder', bases=[], keywords=[], decorator_list=[], body=methods),
        ], type_ignores=[]))
        from ok import logger

        namespace = {'logger': logger}
        exec(compile(compiled, '<test>', 'exec'), namespace)
        find_f_by_ocr = namespace['Holder'].__dict__['find_f_by_ocr']

        frame, badge, text = self._task_with_prompt()
        ocr_engine = self.ocr

        class Task:
            _F_PROMPT_PATTERN = re.compile('吸收|调查|拾取|开启|Absorb')
            config = {'OCR Pickup Prompt (macOS)': True}
            f_search_box = FakeBox(text[0] - 260, text[1] - 260, 520, 520, 'search')

            @staticmethod
            def ocr(box=None, match=None, **kwargs):
                result = ocr_engine.ocr(frame)
                items = result[0] if result and isinstance(result[0], list) and result[0] \
                    and isinstance(result[0][0], (list, tuple)) else result
                boxes = []
                for item in items or []:
                    try:
                        corners, (value, score) = item[0], item[1]
                    except (IndexError, TypeError, ValueError):
                        continue
                    if match and not any(pattern.search(str(value)) for pattern in match):
                        continue
                    xs = [point[0] for point in corners]
                    ys = [point[1] for point in corners]
                    boxes.append(FakeBox(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys),
                                         str(value)))
                return boxes

        box = find_f_by_ocr(Task)
        self.assertIsNotNone(box, 'the painted 吸收 prompt should be found by OCR')
        # The returned box is the prompt label, which sits just right of the badge and
        # shares its vertical band.
        self.assertTrue(badge[0] <= box.x <= text[0] + 120,
                        f'label box x {box.x:.0f} should sit between the badge at {badge[0]} '
                        f'and the label at {text[0]}')
        self.assertLess(abs((box.y + box.height / 2) - (badge[1] + badge[3] / 2)), badge[3] * 1.5)


if __name__ == '__main__':
    unittest.main()
