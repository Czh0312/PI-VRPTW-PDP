"""Show every feasible Jakarta cold start, with attempt counts beside each panel."""
import argparse
import csv
from math import ceil
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt


def draw(rows, output):
    budgets = {int(r['seconds']) for r in rows}
    if len(budgets) != 1:
        raise ValueError('Plot one common time budget at a time')
    models = [('m5', 'M5', '#ae531b', '^'), ('before', '原 M6', '#75869a', 's'),
              ('m6', '新 M6', '#006f71', 'o')]
    panels = sorted({(int(r['orders']), int(r['cap'])) for r in rows}, key=lambda p: (p[0], -p[1]))
    nrows = ceil(len(panels) / 2)
    ink, muted = '#162e42', '#51677c'
    plt.rcParams.update({'font.family': 'sans-serif',
                         'font.sans-serif': ['Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC',
                                             'Arial Unicode MS', 'DejaVu Sans'],
                         'axes.unicode_minus': False, 'text.color': ink, 'xtick.color': muted,
                         'ytick.color': muted})
    fig, axes = plt.subplots(nrows, 2, figsize=(12.6, 1.95 + 3.45*nrows), squeeze=False)
    fig.subplots_adjust(left=.073, right=.974, top=.757 if nrows > 1 else .64,
                        bottom=.11 if nrows > 1 else .17, hspace=.62, wspace=.2)
    fig.text(.045, .929, '雅加达紧箱池下的可行解与每单成本', fontsize=20)
    fig.text(.045, .875, f'每次独立冷启动 {budgets.pop()} 秒。每个标记代表一份可行方案，图上方列出有解次数 / 尝试次数。',
             fontsize=11, color=muted)
    for ax, (q, cap) in zip(axes.flat, panels):
        size = [r for r in rows if int(r['orders']) == q]
        group = [r for r in size if int(r['cap']) == cap]
        # All panels of the same order count use the same cost scale.
        costs = [float(r[k+'_cost_cny'])/q for k, *_ in models for r in size if r[k+'_cost_cny']]
        upper = max(20, 20 * ceil(max(costs, default=0) / 20))
        hubs = sorted({r['case'].split('_')[0] for r in group})
        seeds = sorted({int(r['seed']) for r in group})
        ax.set(xlim=(-.5, len(hubs)-.5), ylim=(0, upper+3),
               xticks=range(len(hubs)), xticklabels=hubs, yticks=range(0, upper+1, 20))
        ax.set_ylabel('元 / 单', fontsize=10)
        ax.set_axisbelow(True)
        ax.grid(axis='y', linewidth=.8, color='#dae2e7')
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=5)
        ax.text(0, 1.21, f'{q} 单 · {cap} 箱', transform=ax.transAxes, fontsize=14)
        for i, (k, label, color, marker) in enumerate(models):
            points = [r for r in group if r[k+'_cost_cny']]
            xs = [hubs.index(r['case'].split('_')[0]) + .22*(i-1)
                  + .18*((seeds.index(int(r['seed']))+.5)/len(seeds)-.5) for r in points]
            ys = [float(r[k+'_cost_cny'])/q for r in points]
            ax.scatter(xs, ys, color=color, marker=marker, s=35, alpha=.85, edgecolors='none',
                       label=f'{label}   {len(points)}/{len(group)}')
        ax.legend(frameon=False, ncol=3, loc='lower left', bbox_to_anchor=(-.02, 1.012),
                  fontsize=10.5, handletextpad=.15, borderaxespad=0, columnspacing=1.8)
    for unused in list(axes.flat)[len(panels):]:
        unused.set_visible(False)
    fig.text(.045, .035, '同一枢纽内按模型分组。横向错开各随机种子以减少重叠。未找到可行解时留空，费用比较仅使用双方都有解的配对。',
             color=muted, fontsize=10)
    fig.savefig(output, dpi=150, facecolor='white')
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pairs', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.pairs.open(encoding='utf-8') as file:
        draw(list(csv.DictReader(file)), args.output)
