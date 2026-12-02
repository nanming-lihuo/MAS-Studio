"""Render verified optimization histories with Matplotlib; never rerun algorithms."""

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from verify_optimization_run import ALGORITHMS, NAMES, load, verify_attempt

LABELS = {'random_search': 'Random search', 'simulated_annealing': 'Simulated annealing',
          'genetic_algorithm': 'Genetic algorithm'}
COLORS = {'random_search': '#0072B2', 'simulated_annealing': '#D55E00', 'genetic_algorithm': '#009E73'}
STYLES = {'random_search': '-', 'simulated_annealing': '--', 'genetic_algorithm': '-.'}


def render(records, output, verification, separate=False):
    proof = load(verification)
    if proof.get('verified') is not True or proof.get('run_keys') != 3000 or proof.get('evaluations') != 30000000:
        raise ValueError('A successful full verification receipt is required')
    configs = list(records.glob('configs/*/config.json'))
    if len(configs) != 1:
        raise ValueError('Exactly one configuration is required')
    cfg = load(configs[0])
    if cfg['config_version'] != proof['config_version'] or cfg['source_hash'] != proof['source_hash']:
        raise ValueError('Verification belongs to a different configuration or source')
    if cfg['dimension'] != 100 or cfg['evaluation_budget'] != 10000:
        raise ValueError('Unexpected experiment dimensions or evaluation budget')
    groups = {(a, p): [] for a in ALGORITHMS for p in NAMES}
    for path in configs[0].parent.glob('runs/*/*/commit.json'):
        parts = path.parent.parent.name.split('__')
        groups[parts[0], parts[1]].append(path.parent)
    means = {}
    for group, paths in groups.items():
        if len(paths) != 100:
            raise ValueError('Every group must have 100 committed runs')
        histories, repeats = [], set()
        for path in paths:
            key, history, _, _ = verify_attempt(path, cfg)
            if tuple(key[:2]) != group or key[2] in repeats:
                raise ValueError('Duplicate or mismatched run key')
            repeats.add(key[2])
            histories.append(history)
        if repeats != set(range(1, 101)):
            raise ValueError('Incomplete repetitions')
        means[group] = array('d', (math.fsum(row)/100 for row in zip(*histories)))
    output.mkdir(parents=True, exist_ok=True)
    names = [f'{problem}.png' for problem in NAMES] if separate else ['convergence-overview.png']
    if any((output / name).exists() for name in names):
        raise ValueError('Refusing to overwrite an existing image')
    plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 10, 'axes.spines.top': False,
                         'axes.spines.right': False, 'axes.titleweight': 'bold'})
    if separate:
        panels = [plt.subplots(figsize=(10, 6), layout='constrained') for _ in NAMES]
        figures, axes = [p[0] for p in panels], [p[1] for p in panels]
    else:
        fig, grid = plt.subplots(5, 2, figsize=(15, 21), layout='constrained')
        figures, axes = [fig], list(grid.flat)
    scales = {}
    for ax, (problem, title) in zip(axes, NAMES.items()):
        values = [value for algorithm in ALGORITHMS for value in means[algorithm, problem]]
        low, high = min(values), max(values)
        for algorithm in ALGORITHMS:
            ax.plot(range(1, 10001), means[algorithm, problem], label=LABELS[algorithm],
                    color=COLORS[algorithm], linestyle=STYLES[algorithm], linewidth=1.7)
        scale = 'linear'
        if low > 0 and high/low > 1000:
            scale = 'log'
            ax.set_yscale('log')
        elif low <= 0 and high > 1000*max(abs(low), 1e-12):
            scale = 'symlog'
            ax.set_yscale('symlog', linthresh=max(abs(low), abs(high))*1e-4)
        scales[problem] = scale
        ax.set_title(title, loc='left', pad=10)
        ax.set_xlabel('Function evaluations')
        ax.set_ylabel('Mean best objective' + (f' ({scale})' if scale != 'linear' else ''))
        ax.set_xlim(1, 10000)
        ax.set_xticks([1, 2500, 5000, 7500, 10000], ['1', '2,500', '5,000', '7,500', '10,000'])
        ax.grid(True, which='major', alpha=.22, linewidth=.7)
        ax.legend(loc='best', frameon=False, fontsize=9)
        assert len(ax.lines) == 3 and all(len(line.get_xdata()) == 10000 for line in ax.lines)
    images = []
    for fig, name in zip(figures, names):
        subtitle = '100 dimensions | 100 runs per group | 10,000 evaluations per run'
        fig.suptitle(subtitle if separate else 'Optimization benchmarks · convergence comparison\n' + subtitle,
                     fontsize=12 if separate else 18)
        target = output / name
        fig.savefig(target, dpi=170, facecolor='white', metadata={'Description':
                    f"Generated from 3000 verified raw runs; config={cfg['config_version']}; source={cfg['source_hash']}"})
        plt.close(fig)
        data = target.read_bytes()
        assert data.startswith(b'\x89PNG\r\n\x1a\n')
        images.append({'image': name, 'sha256': hashlib.sha256(data).hexdigest()})
    receipt = {**(images[0] if not separate else {'images': images}),
               'config_version': cfg['config_version'], 'source_hash': cfg['source_hash'],
               'run_keys': 3000, 'evaluations': 30000000, 'series': 30, 'points_per_series': 10000,
               'aggregation': 'arithmetic mean of best-so-far values at the same evaluation index',
               'axis_scales': scales, 'original_13_delivery_outputs_unchanged': True,
               'renderer': 'Matplotlib', 'no_algorithm_or_model_requests': True}
    (output/'render-receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('records', 'output', 'verification'):
        parser.add_argument('--'+name, required=True, type=Path)
    parser.add_argument('--separate', action='store_true', help='Write one PNG per benchmark instead of the overview')
    args = parser.parse_args()
    print(json.dumps(render(args.records, args.output, args.verification, args.separate), ensure_ascii=False, indent=2))
