"""Verify the user-approved same-environment pixels AND component positions."""
from __future__ import annotations
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from PIL import Image, ImageChops, ImageStat

SIZE = (1280, 720)
THRESHOLD = 40
MAXIMUM_RATIO = .03
MAXIMUM_BOX_DELTA = 2.
MAXIMUM_ORIGINAL_REGRESSION = .01


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare(expected: Path, actual: Path, output: Path, *, threshold: int = THRESHOLD) -> dict:
    """Whole frame -> 1280x720 Lanczos -> luminance -> abs(delta)>40.
    No crop, mask, alignment or colour fitting. Tall galleries/application
    scenes use the same algorithm; native design boxes are checked separately.
    """
    if threshold != THRESHOLD:
        raise ValueError('The approved pixel threshold is fixed at 40')
    with Image.open(expected) as source, Image.open(actual) as rendered:
        sizes = {'reference': list(source.size), 'actual': list(rendered.size)}
        reference = source.convert('RGB').resize(SIZE, Image.Resampling.LANCZOS).convert('L')
        current = rendered.convert('RGB').resize(SIZE, Image.Resampling.LANCZOS).convert('L')
    difference = ImageChops.difference(reference, current)
    significant = difference.point([0 if value <= threshold else 255 for value in range(256)])
    pixels = SIZE[0] * SIZE[1]
    changed = significant.histogram()[255]
    output.mkdir(parents=True, exist_ok=True)
    difference.save(output / 'absolute-difference.png')
    overlay = Image.blend(reference, current, .5).convert('RGB')
    overlay.paste(Image.new('RGB', SIZE, '#ff00b7'), mask=significant)
    overlay.save(output / 'significant-difference.png')
    return {'passed': changed / pixels <= MAXIMUM_RATIO, 'size': list(SIZE),
            'original_sizes': sizes, 'pixels': pixels, 'significant_pixels': changed,
            'significant_ratio': changed / pixels,
            'mean_absolute_luminance_difference': ImageStat.Stat(difference).mean[0],
            'threshold': threshold, 'maximum_significant_ratio': MAXIMUM_RATIO,
            'absolute_difference': str(output / 'absolute-difference.png'),
            'heatmap': str(output / 'significant-difference.png')}


def compare_box(reference: dict, actual: dict) -> dict:
    keys = ('x', 'y', 'width', 'height')
    if any(not isinstance(b.get(k), (int, float)) or isinstance(b.get(k), bool)
           or not math.isfinite(b[k]) for b in (reference, actual) for k in keys):
        return {'passed': False, 'reason': 'missing_or_non_finite_bounds'}
    if any(b['width'] < 0 or b['height'] < 0 for b in (reference, actual)):
        return {'passed': False, 'reason': 'negative_component_size'}
    delta = {key: abs(actual[key] - reference[key]) for key in keys}
    # Both edges matter: two small errors must not compound at the far edge.
    delta['right'] = abs(actual['x'] + actual['width'] - reference['x'] - reference['width'])
    delta['bottom'] = abs(actual['y'] + actual['height'] - reference['y'] - reference['height'])
    return {'passed': max(delta.values()) <= MAXIMUM_BOX_DELTA,
            'delta': delta, 'maximum_delta': max(delta.values()),
            'maximum_allowed_delta': MAXIMUM_BOX_DELTA}


def verify(capture_path: Path, output: Path) -> dict:
    capture = json.loads(capture_path.read_text(encoding='utf-8'))
    if capture.get('complete') is not True:
        raise ValueError('Capture is incomplete')
    if capture.get('source_unchanged') is not True or capture['source_before'] != capture['source_after']:
        raise ValueError('Source changed during capture')
    if not {'page', 'header', 'card', 'check', 'matrix-cell', 'model', 'footer'} <= set(capture.get('selector_catalog', {})):
        raise ValueError('Required component groups are not covered')
    rows = capture['rows']
    ids = {(r['scene_id'], r['theme']) for r in rows}
    if len(rows) != 36 or len(ids) != 36 or Counter(r['theme'] for r in rows) != {'light': 18, 'dark': 18}:
        raise ValueError('Exactly 18 unique scenes in both themes are required')
    if {r['scene_id'] for r in rows if r['theme'] == 'light'} != {r['scene_id'] for r in rows if r['theme'] == 'dark'}:
        raise ValueError('Both themes must cover the same scene set')
    output.mkdir(parents=True, exist_ok=False)
    results = []
    for row in rows:
        folder = output / row['theme'] / row['scene_id']
        paths = {k: Path(row[k]) for k in ('actual', 'reference_redraw', 'original')}
        for key, path in paths.items():
            if sha(path) != row['sha256'][key]:
                raise ValueError(f'Changed capture image: {key} {path}')
        pairs = {
            'actual_vs_redraw': compare(paths['reference_redraw'], paths['actual'], folder / 'actual-vs-redraw'),
            'redraw_vs_original': compare(paths['original'], paths['reference_redraw'], folder / 'redraw-vs-original'),
            'actual_vs_original': compare(paths['original'], paths['actual'], folder / 'actual-vs-original'),
        }
        boxes = [{**b, 'comparison': compare_box(b['reference_bounds'], b['actual_bounds'])} for b in row['components']]
        complete = bool(boxes) and len(boxes) == len(row['actual_inventory']) == len(row['reference_inventory']) and not row.get('unmatched')
        boxes_passed = complete and all(b['comparison']['passed'] for b in boxes)
        regression = pairs['actual_vs_original']['significant_ratio'] - pairs['redraw_vs_original']['significant_ratio']
        original_passed = regression <= MAXIMUM_ORIGINAL_REGRESSION
        result = {**row, **pairs, 'components': boxes, 'inventory_complete': complete,
                  'component_positions_passed': boxes_passed,
                  'maximum_component_delta': max((b['comparison'].get('maximum_delta', 1e99) for b in boxes), default=1e99),
                  'original_regression': regression, 'original_regression_passed': original_passed,
                  'passed': pairs['actual_vs_redraw']['passed'] and boxes_passed and original_passed}
        results.append(result)
        print(json.dumps({'scene_id': row['scene_id'], 'theme': row['theme'], 'passed': result['passed'],
                          'same_environment_ratio': pairs['actual_vs_redraw']['significant_ratio'],
                          'component_positions_passed': boxes_passed}, ensure_ascii=True), flush=True)
    evidence = {
        'schema_version': 'dfm.report-golden/v2',
        'approval': 'User approval 2026-11-26: same-environment pixels AND component boxes; retain original PNG comparisons.',
        'capture_manifest': str(capture_path), 'capture_manifest_sha256': sha(capture_path),
        'verifier_sha256': sha(Path(__file__)), 'environment': capture['environment'],
        'method': 'Full frame resized to 1280x720 with Pillow Lanczos, then RGB luminance (L), absolute grayscale difference >40. No crop, mask or alignment.',
        'pixel_threshold': THRESHOLD, 'maximum_significant_ratio': MAXIMUM_RATIO,
        'maximum_component_delta': MAXIMUM_BOX_DELTA, 'maximum_original_regression': MAXIMUM_ORIGINAL_REGRESSION,
        'passed': all(r['passed'] for r in results) and not capture.get('script_errors') and not capture.get('external_requests') and not capture.get('unexpected_external'),
        'results': results}
    (output / 'golden-comparison.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    table = ['正式渲染黄金对照（2026-11-26 用户批准口径）', '', evidence['method'],
             '组件按原生1280设计网格独立核对，不随截图归一化缩放；主要组件需≤2设计单位。', '',
             '| 场景 | 主题 | 正式/重绘 | 重绘/原图 | 正式/原图 | 原图差异增加 | 最大位置差 | 结论 |',
             '| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |']
    for r in results:
        table.append(f"| {r['scene_id']} | {r['theme']} | {r['actual_vs_redraw']['significant_ratio']:.3%} | {r['redraw_vs_original']['significant_ratio']:.3%} | {r['actual_vs_original']['significant_ratio']:.3%} | {r['original_regression']*100:.3f}百分点 | {r['maximum_component_delta']:.3f} | {'通过' if r['passed'] else '不通过'} |")
    (output / '黄金对照结果.txt').write_text('\n'.join(table) + '\n', encoding='utf-8')
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('capture_manifest', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    return 0 if verify(args.capture_manifest.resolve(), args.output.resolve())['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
