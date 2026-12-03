"""Generate a supplemental PNG directly from the independently verified CSV."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

import httpx
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]


def render(state_file):
    state = json.loads(state_file.read_text(encoding='utf-8'))
    receipt_file = state_file.with_name(state_file.stem + '-verification.json')
    receipt = json.loads(receipt_file.read_text(encoding='utf-8'))
    if not (receipt.get('formula_verified') and receipt.get('run_id') == state['run_id']):
        raise ValueError('A matching independent verification receipt is required')
    with httpx.Client(base_url='http://127.0.0.1:8877/api', timeout=30) as client:
        client.get('/bootstrap').raise_for_status()
        detail = client.get('/runs/' + state['run_id']).raise_for_status().json()
        if detail['run']['data']['status'] != 'passed':
            raise ValueError('The source run has not passed delivery')
        output = next(item for item in detail['run']['data']['delivery_check']['outputs']
                      if item['path'] == 'results/trace.csv')
        payload = client.get('/projects/' + state['project_id'] + '/delivery-file',
                             params={'path': output['artifact']}).raise_for_status().content
        fingerprint = hashlib.sha256(payload).hexdigest()
        if fingerprint != receipt['archive_hashes']['results/trace.csv'] or fingerprint != output['sha256']:
            raise ValueError('CSV does not match the verified archived bytes')
        project = client.get('/projects/' + state['project_id']).raise_for_status().json()['project']
    rows = list(csv.DictReader(io.StringIO(payload.decode('utf-8-sig'))))
    steps = [int(row['step']) for row in rows]
    values = [float(row['objective']) for row in rows]
    root = Path(project['data']['root']).resolve()
    folder = root / 'supplements/gradient-descent'
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.resolve().is_relative_to(root):
        raise ValueError('Output directory leaves the project root')
    image = folder / 'convergence.png'
    metadata = folder / 'provenance.json'
    if image.exists():
        previous = json.loads(metadata.read_text(encoding='utf-8')) if metadata.is_file() else {}
        if previous.get('source_csv_sha256') == fingerprint and previous.get('png_sha256') == hashlib.sha256(image.read_bytes()).hexdigest():
            print(str(image), flush=True)
            return image
        raise FileExistsError('Existing supplemental PNG has different provenance')
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=200, layout='constrained')
    ax.plot(steps, values, color='#2563eb', linewidth=2, marker='o', markersize=3)
    ax.set(title='Gradient descent convergence', xlabel='Step', ylabel=r'Objective $f(x)=x^2$')
    ax.set_xlim(0, max(steps))
    ax.set_ylim(bottom=0)
    ax.grid(alpha=.2)
    ax.text(.98, .95, f'Initial x = 2 | Learning rate = 0.1\nSteps = {max(steps)}\nFinal objective = {values[-1]:.12g}',
            transform=ax.transAxes, ha='right', va='top', fontsize=9)
    fig.savefig(image, dpi=200, facecolor='white')
    plt.close(fig)
    proof = {'kind': 'supplemental_plot', 'run_id': state['run_id'],
             'source_csv_artifact': output['artifact'], 'source_csv_sha256': fingerprint,
             'png_sha256': hashlib.sha256(image.read_bytes()).hexdigest(),
             'renderer': 'Matplotlib from CSV', 'width': 1600, 'height': 900,
             'points': len(rows)}
    metadata.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding='utf-8')
    (folder / 'report.md').write_text(
        '# 梯度下降补充 PNG\n\n本图由 Matplotlib 读取已独立复算通过的正式 CSV 生成，尺寸 1600×900。'
        f'\n\n![收敛图](convergence.png)\n\n来源运行：`{state["run_id"]}`。'
        f'\n\nCSV SHA-256：`{fingerprint}`。\n', encoding='utf-8',
    )
    print(json.dumps({'png': str(image), **proof}, ensure_ascii=False, indent=2), flush=True)
    return image


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-name', default='fresh-gradient-acceptance-gemini4.json')
    args = parser.parse_args()
    if Path(args.state_name).name != args.state_name or not args.state_name.endswith('.json'):
        parser.error('Use a JSON filename under the data directory')
    render(ROOT / 'data' / args.state_name)
