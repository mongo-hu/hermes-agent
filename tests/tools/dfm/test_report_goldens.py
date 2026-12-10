"""Guard the approved visual comparison math independently of the renderer."""
import importlib.util
from pathlib import Path

from PIL import Image
import pytest


SCRIPT = Path(__file__).resolve().parents[3] / 'scripts/verify_dfm_report_goldens.py'
spec = importlib.util.spec_from_file_location('report_goldens', SCRIPT)
goldens = importlib.util.module_from_spec(spec)
spec.loader.exec_module(goldens)


def test_luminance_threshold_is_strict_and_full_frame(tmp_path):
    original = tmp_path / 'original.png'
    actual = tmp_path / 'actual.png'
    Image.new('RGB', (1280, 720), (0, 0, 0)).save(original)
    current = Image.new('RGB', (1280, 720), (40, 40, 40))
    # A threshold-equal background is unchanged. Exactly one whole row is >40.
    current.paste((41, 41, 41), (0, 0, 1280, 1))
    current.save(actual)
    result = goldens.compare(original, actual, tmp_path / 'diff')
    assert result['significant_pixels'] == 1280
    assert result['pixels'] == 1280 * 720
    assert result['significant_ratio'] == pytest.approx(1 / 720)
    assert result['passed']


def test_uses_grayscale_not_maximum_rgb_channel(tmp_path):
    original, actual = tmp_path / 'original.png', tmp_path / 'actual.png'
    Image.new('RGB', (1280, 720), (0, 0, 0)).save(original)
    Image.new('RGB', (1280, 720), (100, 0, 0)).save(actual)
    assert goldens.compare(original, actual, tmp_path / 'diff')['significant_pixels'] == 0


def test_whole_tall_scene_is_resized_not_cropped(tmp_path):
    original, actual = tmp_path / 'original.png', tmp_path / 'actual.png'
    Image.new('RGB', (2560, 2442), 'black').save(original)
    current = Image.new('RGB', (2560, 2442), 'black')
    current.paste('white', (0, 1221, 2560, 2442))
    current.save(actual)
    result = goldens.compare(original, actual, tmp_path / 'diff')
    assert result['size'] == [1280, 720]
    assert result['significant_ratio'] == pytest.approx(.5, abs=.003)
    assert not result['passed']


def test_component_boundaries_gate_independently_of_pixels():
    box = {'x': 56, 'y': 100, 'width': 380, 'height': 500}
    assert goldens.compare_box(box, {**box, 'x': 58})['passed']
    assert not goldens.compare_box(box, {**box, 'x': 58.01})['passed']
    assert not goldens.compare_box(box, {**box, 'x': 57.5, 'width': 381.5})['passed']
    assert not goldens.compare_box(box, {**box, 'width': float('nan')})['passed']
    assert not goldens.compare_box(box, {**box, 'height': -1})['passed']
