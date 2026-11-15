"""Template scaling and anchoring against a padded capture frame.

The macOS backend delivers a 16:9 canvas for windows that are not 16:9 by padding
the sides. Templates then have to scale with the *game viewport* (which is
height-driven) and anchor to that viewport's edges, not to the padded frame.
"""

import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from ok.feature.FeatureSet import FeatureSet, adjust_coordinates

SOURCE_WIDTH, SOURCE_HEIGHT = 1920, 1080
# A windowed 16:10 client on a 2x display, captured at point resolution: the game
# viewport is 864x559 inside a 994x559 sixteen-by-nine canvas.
VIEWPORT = (65, 0, 864, 559)


def write_coco(path: Path, boxes) -> None:
    """Write a minimal COCO file with generated source screenshots."""
    images = []
    annotations = []
    categories = []
    for index, (name, x, y, w, h) in enumerate(boxes):
        image_name = f'images/{index}.png'
        image_path = path.parent / image_name
        image_path.parent.mkdir(parents=True, exist_ok=True)
        screenshot = np.full((SOURCE_HEIGHT, SOURCE_WIDTH, 3), 30, dtype=np.uint8)
        screenshot[y:y + h, x:x + w] = 200
        cv2.imwrite(str(image_path), screenshot)
        images.append({'id': index, 'file_name': image_name,
                       'width': SOURCE_WIDTH, 'height': SOURCE_HEIGHT})
        categories.append({'id': index, 'name': name})
        annotations.append({'id': index, 'image_id': index, 'category_id': index,
                            'bbox': [x, y, w, h]})
    path.write_text(json.dumps({'images': images, 'annotations': annotations,
                                'categories': categories}))


def make_feature_set(directory: Path, boxes, content_rect=None) -> FeatureSet:
    coco = directory / 'coco_annotations.json'
    write_coco(coco, boxes)
    feature_set = FeatureSet(False, str(coco), default_horizontal_variance=0.002,
                             default_vertical_variance=0.002, default_threshold=0.8)
    feature_set.check_size(np.zeros((559, 994, 3), dtype=np.uint8))
    if content_rect is not None:
        feature_set.content_rect = content_rect
    return feature_set


class TestPaddedCanvasViewport(unittest.TestCase):

    def test_template_scales_with_the_viewport_shortest_side(self):
        """UMG scales the HUD by the shortest side: width here, because 16:10 is
        narrower than the 16:9 reference. Measured against the live client."""
        x, y, width, height, scale = adjust_coordinates(
            100, 100, 120, 60, VIEWPORT[2], VIEWPORT[3], SOURCE_WIDTH, SOURCE_HEIGHT)
        self.assertAlmostEqual(VIEWPORT[2] / SOURCE_WIDTH, scale, places=6)
        self.assertLess(scale, VIEWPORT[3] / SOURCE_HEIGHT)
        self.assertEqual(round(120 * scale), width)
        self.assertEqual(round(60 * scale), height)

    def test_edge_anchored_features_follow_the_viewport_edges(self):
        x, _, _, _, _ = adjust_coordinates(
            0, 0, 120, 60, VIEWPORT[2], VIEWPORT[3], SOURCE_WIDTH, SOURCE_HEIGHT)
        self.assertEqual(0, x)
        x, _, width, _, _ = adjust_coordinates(
            SOURCE_WIDTH - 120, 0, 120, 60, VIEWPORT[2], VIEWPORT[3], SOURCE_WIDTH, SOURCE_HEIGHT)
        self.assertEqual(VIEWPORT[2], x + width)

    def test_centered_feature_sits_in_the_middle_of_the_viewport(self):
        x, _, width, _, _ = adjust_coordinates(
            SOURCE_WIDTH // 2 - 60, 0, 120, 60, VIEWPORT[2], VIEWPORT[3],
            SOURCE_WIDTH, SOURCE_HEIGHT, hcenter=True)
        self.assertAlmostEqual(VIEWPORT[2] / 2 - width / 2, x, delta=1)


class TestContentRectOffset(unittest.TestCase):

    def test_loaded_features_use_the_viewport_scale_and_pad_offset(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            canvas_only = make_feature_set(tmp, [('left_feature', 0, 0, 120, 60)])
            canvas_only.ensure_feature('left_feature')
            padded = make_feature_set(tmp, [('left_feature', 0, 0, 120, 60)],
                                      content_rect=VIEWPORT)
            padded.ensure_feature('left_feature')

        viewport_scale = min(VIEWPORT[2] / SOURCE_WIDTH, VIEWPORT[3] / SOURCE_HEIGHT)
        expected_width = round(120 * viewport_scale)

        self.assertEqual(VIEWPORT[0], padded.box_dict['left_feature'].x,
                         'a padded canvas must shift templates by the pad width')
        self.assertEqual(expected_width, padded.box_dict['left_feature'].width)
        self.assertEqual(round(60 * viewport_scale), padded.box_dict['left_feature'].height)
        # Without the content rect the same frame is scaled by the padded width,
        # which is exactly the mismatch this mechanism exists to avoid.
        self.assertNotEqual(canvas_only.box_dict['left_feature'].width, expected_width)

    def test_check_size_reloads_when_the_content_rect_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            feature_set = make_feature_set(tmp, [('left_feature', 0, 0, 120, 60)])
            frame = np.zeros((559, 994, 3), dtype=np.uint8)

            feature_set.content_rect_provider = lambda: VIEWPORT
            feature_set.check_size(frame)
            self.assertEqual(VIEWPORT, feature_set.content_rect)
            self.assertEqual((864, 559, 65, 0), feature_set.viewport())

            feature_set.content_rect_provider = lambda: None
            feature_set.check_size(frame)
            self.assertIsNone(feature_set.content_rect)
            self.assertEqual((994, 559, 0, 0), feature_set.viewport())

    def test_provider_failure_is_tolerated(self):
        def broken():
            raise RuntimeError('boom')

        with tempfile.TemporaryDirectory() as directory:
            feature_set = make_feature_set(Path(directory), [('left_feature', 0, 0, 120, 60)])
            feature_set.content_rect_provider = broken
            feature_set.check_size(np.zeros((559, 994, 3), dtype=np.uint8))
            self.assertIsNone(feature_set.content_rect)
            self.assertEqual((994, 559, 0, 0), feature_set.viewport())


class TestContentRectProvider(unittest.TestCase):
    """The app-level provider that feeds the capture geometry into the matcher."""

    def setUp(self):
        import ok
        from types import SimpleNamespace

        self.ok = ok
        self.original = getattr(ok.og, 'device_manager', None)
        self.namespace = SimpleNamespace
        ok.og.device_manager = SimpleNamespace(capture_method=SimpleNamespace(
            canvas_transform=None))

    def tearDown(self):
        self.ok.og.device_manager = self.original

    def _set_transform(self, transform):
        self.ok.og.device_manager.capture_method.canvas_transform = transform

    def test_padded_canvas_reports_the_viewport(self):
        self._set_transform({'mode': 'pad_16_9', 'offset_x': 65, 'offset_y': 0,
                             'canvas_size': (994, 559), 'content_rect': VIEWPORT})
        self.assertEqual(VIEWPORT, self.ok.current_canvas_content_rect())

    def test_unpadded_frame_reports_nothing(self):
        self._set_transform({'mode': 'none', 'offset_x': 0, 'offset_y': 0,
                             'canvas_size': (864, 559), 'content_rect': (0, 0, 864, 559)})
        self.assertIsNone(self.ok.current_canvas_content_rect())

    def test_missing_transform_is_tolerated(self):
        self.assertIsNone(self.ok.current_canvas_content_rect())


if __name__ == '__main__':
    unittest.main()
