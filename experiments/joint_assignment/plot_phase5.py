"""Render the audited policy comparison without running any additional searches."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager as fm, pyplot as plt
from matplotlib.patches import Rectangle

from .phase5 import CAPS, SIZES


def plot(folder):
    with (folder/'summary.csv').open(encoding='utf-8-sig') as f:
        data = {(int(r['size']), int(r['cap_pct'])): r for r in csv.DictReader(f)}
    font = next((n for n in ('Hiragino Sans GB', 'Heiti SC', 'Microsoft YaHei', 'Noto Sans CJK SC',
                             'Source Han Sans SC', 'PingFang SC') if n in {f.name for f in fm.fontManager.ttflist}), None)
    if not font:
        raise ValueError('A Chinese font such as Noto Sans CJK SC is needed to render the chart')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    fig = plt.figure(figsize=(12, 5.95), facecolor='white')
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 5.95)
    ax.axis('off')
    navy, muted = '#123042', '#445f70'

    def label(x, y, text, size, color=navy, align='center', weight='normal'):
        ax.text(x, y, text, fontsize=size, color=color, ha=align, va='center', fontweight=weight)

    label(.45, 5.51, '自由分仓联合优化能节省多少成本？', 20, align='left', weight='bold')
    label(.45, 5.08, '每格汇总五个枢纽、五个配对种子。上行为费用降幅，下行为平均每期节省额。', 11, muted, 'left')
    label(.52, 4.03, '箱池上限', 11, muted, 'left')
    for row, pct in enumerate(CAPS):
        y = 3.35-row*1.04
        label(.48, y, f'{pct}%', 15, align='left')
    for col, (name, title) in enumerate([('fixed', '相对固定最近仓'), ('sequential', '相对先分仓后调度')]):
        x0 = 1.63 + col*5.12
        label(x0+2.4, 4.52, title, 14, weight='bold')
        for i, size in enumerate(SIZES):
            x = x0+i*1.60
            label(x+.78, 4.03, f'{size} 单', 11, muted)
            for j, pct in enumerate(CAPS):
                y = 3.35-j*1.04
                r = data[size, pct]
                gain, amount = float(r[name+'_gain_pct']), float(r[name+'_gain'])
                color = ('#fbe2d4' if gain < -.005 else '#eff2f4' if gain < .005 else '#d9efec'
                         if gain < 5 else '#9ad9ce' if gain < 15 else '#287e7f' if gain < 40 else '#11535f')
                ink = 'white' if gain >= 15 else '#903b21' if gain < -.005 else navy
                ax.add_patch(Rectangle((x, y-.49), 1.55, .98, fc=color, lw=0))
                label(x+.775, y+.12, f'{gain:.2f}%' if abs(gain) >= .005 else '0.00%', 15, ink, weight='bold')
                label(x+.775, y-.21, f'{amount:.2f} 元' if abs(amount) >= .005 else '0.00 元', 10, ink)
    label(.45, .39, '箱池上限按订单数乘以比例后向上取整。负数表示联合优化费用更高。每种策略限时 6 秒，先分仓用前 3 秒选仓。', 10, muted, 'left')
    fig.savefig(folder/'comparison.png', dpi=170)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    plot(parser.parse_args().folder)
