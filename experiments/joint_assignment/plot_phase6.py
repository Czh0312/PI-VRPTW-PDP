"""Four matched contrasts for the audited M6 sensitivity study."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator

from .common import K1, K2
from .phase6 import CAPS, RATIOS, SIZES, WASHES


def plot(folder):
    with (folder/'summary.csv').open(encoding='utf-8-sig') as source:
        cells = {(int(r['size']), r['level'], int(r['cap_pct'])): r for r in csv.DictReader(source)}
    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ('Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC',
                             'Source Han Sans SC', 'PingFang SC') if f in installed), None)
    if not font:
        raise ValueError('A Chinese font such as Noto Sans CJK SC is required')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    colors = ('#64758C', '#00826E', '#C64A18')
    dark, muted = '#183547', '#476479'
    fig, panels = plt.subplots(2, 2, figsize=(12, 8.25))
    fig.subplots_adjust(left=.083, right=.965, top=.79, bottom=.125, hspace=.59, wspace=.24)
    fig.text(.054, .933, '四个因素如何改变联合优化的收益', fontsize=21, color=dark, weight='bold')
    fig.text(.054, .886, '每个点汇总 5 个枢纽与 3 个配对种子。两种策略各限时 6 秒。', fontsize=11, color=muted)
    specs = [
        ('A    箱池上限占订单数的比例', '相对先分仓的费用降幅', 'stock'),
        ('B    清洗时长', '箱池上限 60% 时的费用降幅', 'wash'),
        ('C    一级与二级每公里费率之比', '箱池上限 60% 时的费用降幅', 'rate'),
        ('D    移除同址仓的影响', '移除后降幅减去保留时降幅，单位为百分点', 'away'),
    ]
    for ax, (title, subtitle, kind) in zip(panels.flat, specs):
        ax.set_title(title, loc='left', fontsize=14, color=dark, weight='bold', pad=25)
        ax.text(0, 1.045, subtitle, transform=ax.transAxes, color=muted, fontsize=10)
        ax.set_axisbelow(True)
        ax.spines[:].set_visible(False)
        ax.grid(axis='y', color='#DFE6E8', lw=.8)
        ax.tick_params(length=0, labelsize=10, pad=7, colors=muted)
        ax.axhline(0, lw=1, color='#9CADB8')
        ax.yaxis.set_major_locator(MaxNLocator(5))
        if kind != 'away':
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:g}%'))
        for j, (n, color) in enumerate(zip(SIZES, colors)):
            if kind == 'away':
                ys = [float(cells[n, 'away', pct]['shift_pp']) for pct in CAPS]
                xs = [i+(j-1)*.23 for i in range(len(CAPS))]
                ax.bar(xs, ys, color=color, width=.21, zorder=3)
                for x, y in zip(xs, ys):
                    ax.annotate(f'{y:+.1f}' if abs(y) >= .05 else '0', (x,y), xytext=(0, 4 if y >= 0 else -5),
                                textcoords='offset points', ha='center', va='bottom' if y >= 0 else 'top',
                                color=color, fontsize=9)
                ax.set_xticks(range(3), [f'上限 {pct}%' for pct in CAPS])
                ax.margins(y=.23)
                continue
            if kind == 'stock':
                limits = [100, 90, 80, 70, 60, 50]
                points = [(i, 'stock', pct) for i,pct in enumerate(limits) if (n,'stock',pct) in cells]
                ax.set_xticks(range(len(limits)), [f'{x}%' for x in limits])
            else:
                levels = {'stock': 15, **WASHES} if kind == 'wash' else {'stock': K1/K2, **RATIOS}
                points = sorted((v, k, 60) for k, v in levels.items())
                labels = [f'{x} 分钟' if kind == 'wash' else f'{x:.2f}' if k == 'stock' else str(x) for x,k,_ in points]
                ax.set_xticks([x for x,_,_ in points], labels)
            ys = [float(cells[n, k, pct]['gain_pct']) for _, k, pct in points]
            ax.plot([x for x,_,_ in points], ys, color=color, lw=2.25, marker=('s','o','D')[j],
                    markeredgecolor='white', markeredgewidth=.9, markersize=7, label=f'{n} 单')
            ax.margins(x=.055, y=.14)
    lo = min(ax.get_ylim()[0] for ax in list(panels.flat)[:3])
    hi = max(ax.get_ylim()[1] for ax in list(panels.flat)[:3])
    for ax in list(panels.flat)[:3]:
        ax.set_ylim(lo, hi)
    fig.legend(*panels[0,0].get_legend_handles_labels(), loc='upper right', bbox_to_anchor=(.974,.952),
               frameon=False, ncol=3, fontsize=11, labelcolor=dark, columnspacing=1.35)
    fig.text(.054, .039, '降幅按合计费用计算。A、B、C 中负值表示联合方案更贵。D 中正值表示移除同址仓后联合优化的优势扩大。', fontsize=10, color=muted)
    fig.savefig(folder/'sensitivity.png', dpi=160, facecolor='white')
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    plot(parser.parse_args().folder)
