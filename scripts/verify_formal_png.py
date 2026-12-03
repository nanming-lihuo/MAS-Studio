"""Independently verify the formal x² PNG acceptance task through archived bytes."""

import csv
import hashlib
import io
import json
from pathlib import Path

import httpx
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]


def verify(client, state):
    detail = client.get('/runs/' + state['run_id']).raise_for_status().json()
    run = detail['run']['data']
    check = run.get('delivery_check') or {}
    if run.get('status') != 'passed' or not check.get('passed'):
        raise RuntimeError('平台尚未通过正式交付，不能进行成功验收')
    expected = {'results/data.csv', 'results/chart.png', 'results/report.md'}
    outputs = {item['path']: item for item in check['outputs']}
    if not expected <= outputs.keys():
        raise RuntimeError('正式归档必交清单缺少 CSV、PNG 或报告')
    bodies, hashes = {}, {}
    for path in sorted(expected):
        item = outputs[path]
        body = client.get('/projects/' + state['project_id'] + '/delivery-file',
                          params={'path': item['artifact']}).raise_for_status().content
        fingerprint = hashlib.sha256(body).hexdigest()
        if fingerprint != item['sha256']:
            raise RuntimeError('归档哈希不一致：' + path)
        bodies[path], hashes[path] = body, fingerprint
    reader = csv.DictReader(io.StringIO(bodies['results/data.csv'].decode('utf-8-sig')))
    if reader.fieldnames != ['x', 'y']:
        raise RuntimeError('CSV 列不符合原要求')
    rows = list(reader)
    if len(rows) != 11 or any(float(r['x']) != i or float(r['y']) != i*i for i, r in enumerate(rows)):
        raise RuntimeError('CSV 与原始 x=0..10、y=x*x 要求不符')
    png = bodies['results/chart.png']
    with Image.open(io.BytesIO(png)) as image:
        if image.format != 'PNG':
            raise RuntimeError('图表不是 PNG')
        image.verify()
    with Image.open(io.BytesIO(png)) as image:
        image.load()
        width, height = image.size
    if width < 800 or height < 500:
        raise RuntimeError('图表尺寸不足 800x500')
    evidence = outputs['results/chart.png']
    validation = evidence.get('validation') or {}
    if not evidence.get('download') or not validation.get('decoded'):
        raise RuntimeError('归档缺少二进制下载或完整解码证据')
    if validation.get('width') != width or validation.get('height') != height:
        raise RuntimeError('归档尺寸证据与实际字节不符')
    report = bodies['results/report.md'].decode('utf-8-sig')
    if not report.strip() or 'chart.png' not in report:
        raise RuntimeError('报告缺少正式 PNG 引用')
    return {'project_id': state['project_id'], 'run_id': state['run_id'],
            'archive_hashes': hashes, 'csv_rows': len(rows), 'formula_verified': True,
            'png': {'width': width, 'height': height, 'decoded': True},
            'report_png_reference': True, 'telemetry': detail.get('telemetry'),
            'visual_curve_and_report_accuracy': 'requires separate visual and semantic inspection'}


if __name__ == '__main__':
    state = json.loads((ROOT / 'data/png-formal-acceptance.json').read_text(encoding='utf-8'))
    with httpx.Client(base_url='http://127.0.0.1:8877/api', timeout=60) as client:
        result = verify(client, state)
    destination = ROOT / 'data/png-formal-acceptance-verification.json'
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
