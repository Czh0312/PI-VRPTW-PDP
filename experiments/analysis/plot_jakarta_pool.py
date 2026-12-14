"""Plot audited Jakarta reuse and unit costs, retaining coverage for each cap."""
import argparse
import csv
from math import ceil
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter


def draw(rows, seconds, output):
    data = [r for r in rows if int(r['seconds']) == seconds]
    found = [r for r in data if r.get('cost_cny')]
    sizes = sorted({int(r['orders']) for r in data})
    caps = sorted({int(r['cap_pct']) for r in data}, reverse=True)
    if not found:
        raise ValueError('No audited points for this budget')
    # Share both axes across time budgets so the same point stays in place.
    audited = [r for r in rows if r['cost_cny']]
    xmax = max(60, 10 * ceil(max(float(r['reuse_pct']) for r in audited) / 10))
    ymax = 20 * ceil(max(float(r['cny_per_order']) for r in audited) / 20)
    colors = {'5': '#af531a', '6': '#006f71'}
    shapes = {'5': '^', '6': 'o'}
    dark, light = '#172e44', '#526677'
    plt.rcParams.update({'font.family': 'sans-serif',
                         'font.sans-serif': ['Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC',
                                             'Arial Unicode MS', 'DejaVu Sans'],
                         'axes.unicode_minus': False, 'text.color': dark,
                         'xtick.color': light, 'ytick.color': light})
    fig = plt.figure(figsize=(4.4 * len(sizes) + 0.8, 7.25))
    grid = fig.add_gridspec(2, len(sizes), height_ratios=[3.2, 1.25], left=.062, right=.976,
                            top=.805, bottom=.075, hspace=.29, wspace=.18)
    fig.text(.045, .928, '雅加达配送的日内复用率与每单成本', fontsize=21)
    fig.text(.045, .877, f'每次冷启动 {seconds} 秒    /    每个点代表一份经审计的可行方案，重合的点会叠加',
             fontsize=11, color=light)
    fig.legend(handles=[Line2D([], [], color=colors[m], linestyle='', marker=shapes[m],
                              markersize=8, label=f'M{m}') for m in colors], ncol=2, frameon=False,
               loc='upper right', bbox_to_anchor=(.979, .96), handletextpad=.3, fontsize=12)
    for col, q in enumerate(sizes):
        ax = fig.add_subplot(grid[0, col])
        ax.set_title(f'{q} 单', fontsize=14, loc='left', pad=10)
        ax.set(xlim=(-3, xmax+3), ylim=(0, ymax+4), xticks=range(0, xmax+1, 20),
               yticks=range(0, ymax+1, 20))
        ax.xaxis.set_major_formatter(PercentFormatter(100, decimals=0))
        ax.set_axisbelow(True)
        ax.grid(axis='y', color='#dbe3e7', linewidth=.8)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=5, labelsize=10)
        if col == 0:
            ax.set_ylabel('元 / 单', color=light, fontsize=11)
        ax.set_xlabel('日内复用率', color=light, fontsize=10)
        panel = [r for r in data if int(r['orders']) == q]
        for m in colors:
            points = [r for r in panel if r['model'] == m and r['cost_cny']]
            ax.scatter([float(r['reuse_pct']) for r in points],
                       [float(r['cny_per_order']) for r in points],
                       marker=shapes[m], s=37, alpha=.70, edgecolors='none', color=colors[m])
        counts = fig.add_subplot(grid[1, col])
        counts.set_axis_off()
        counts.set(xlim=(-.12, len(caps)+.55), ylim=(0, 4.1))
        counts.text(0, 3.54, '找到可行解的次数 / 总次数', fontsize=10.5)
        counts.text(0, 2.55, '上限', color=light, fontsize=10)
        for i, pct in enumerate(caps, 1):
            counts.text(i, 2.55, f'{pct}%', ha='center', fontsize=10, color=light)
        for m, y in [('5', 1.56), ('6', .56)]:
            counts.text(0, y, 'M'+m, va='center', color=colors[m], fontsize=11)
            for i, pct in enumerate(caps, 1):
                attempts = [r for r in panel if r['model'] == m and int(r['cap_pct']) == pct]
                n = sum(bool(r['cost_cny']) for r in attempts)
                counts.barh(y, .89, left=i-.445, height=.82, color=colors[m], alpha=.04+.18*n/len(attempts))
                counts.text(i, y, f'{n}/{len(attempts)}', ha='center', va='center', fontsize=10)
    fig.text(.045, .026, '上限按当日订单数的比例向上取整。复用率按实际所需实体箱数计算。未找到方案的尝试只计入下方总次数。',
             fontsize=10, color=light)
    fig.savefig(output, dpi=150, facecolor='white')
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path)
    parser.add_argument('--seconds', type=int, default=20)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.runs.open(encoding='utf-8') as source:
        draw(list(csv.DictReader(source)), args.seconds, args.output)
