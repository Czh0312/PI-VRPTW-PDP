"""Plot audited order coverage and stratification error, with no solver calls."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import Rectangle


def plot(folder, output):
    with (folder / 'distribution.csv').open(encoding='utf-8-sig', newline='') as stream:
        data = {(r['hub'], r['size'], r['split']): r for r in csv.DictReader(stream)
                if r['reference'] == 'eligible'}
    hubs = sorted({key[0] for key in data})
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ('Microsoft YaHei', 'Noto Sans CJK SC', 'Source Han Sans SC', 'PingFang SC')
                 if f in fonts), None)
    if not font:
        raise ValueError('A Chinese font is required')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    ink, muted, teal, blue, gray = '#132f44', '#485f70', '#12756e', '#6dadd3', '#e3e9ed'
    heat = LinearSegmentedColormap.from_list('deviation', ['#f1f5f8', '#a4cfde', '#205781'])
    fig = plt.figure(figsize=(12, 6.15), facecolor='white')
    ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 12), ylim=(0, 6.15))
    ax.axis('off')

    def label(x, y, value, size=10, color=ink, bold=False, align='left'):
        ax.text(x, y, value, ha=align, va='center', color=color, fontsize=size,
                fontweight='bold' if bold else 'normal')

    label(.4, 5.72, '雅加达订单抽样与分层偏差', 19, bold=True)
    label(.4, 5.25, '每个枢纽抽取 770 笔新订单，分成 30 个算例。每种规模汇总 10 组，再与该枢纽可抽订单比较。', 11, muted)
    label(.4, 4.63, '剔除旧样本后的订单去向', 13, bold=True)
    label(6.66, 4.63, '配送时段与最近仓联合分布偏差（百分点）', 12, bold=True)
    for x, color, title in [(.4, teal, '开发集'), (1.65, blue, '留出集'), (2.9, gray, '未抽取')]:
        ax.add_patch(Rectangle((x, 4.09), .15, .15, fc=color, lw=0))
        label(x+.23, 4.17, title, 10, muted)
    label(5.96, 4.17, '可抽单数', color=muted, align='right')
    for j, title in enumerate(('7 单', '20 单', '50 单', '全规模')):
        label(7.22 + 1.22*j, 4.17, title, color=muted, align='center')
    scale = 4.10 / max(int(r['reference_n']) for r in data.values())
    for i, hub in enumerate(hubs):
        y = 3.66 - i*.57
        label(.4, y, hub, 11, bold=True)
        total = int(data[hub, 'all', 'all']['reference_n'])
        dev, hold = (int(data[hub, 'all', group]['sample_n']) for group in ('development', 'holdout'))
        left = 1.03
        for value, color in [(dev, teal), (hold, blue), (total-dev-hold, gray)]:
            width = scale*value
            ax.add_patch(Rectangle((left, y-.18), width, .36, fc=color, lw=0))
            if width < .36:
                label(left+width+.065, y, str(value), 10, muted)
            else:
                label(left+width/2, y, str(value), 10, 'white' if color == teal else ink, align='center')
            left += width
        label(5.96, y, f'{total:,}', 11, align='right')
        for j, scope in enumerate(('small', 'medium', 'large', 'all')):
            value = float(data[hub, scope, 'all']['joint_tv_pp'])
            x = 7.22 + 1.22*j
            ax.add_patch(Rectangle((x-.59, y-.26), 1.18, .52, fc=heat(min(value/5, 1.)), lw=0))
            label(x, y, f'{value:.2f}', 11, 'white' if value >= 3.45 else ink, True, 'center')
    ax.plot([.4, 11.53], [.91, .91], color=gray, lw=1)
    label(.4, .61, '偏差取各“配送时段 × 最近仓”组合的占比绝对差之和的一半。颜色越深，样本与可抽总体的差异越大。', 10, muted)
    label(.4, .29, '同一原始订单只进入一个算例。同址不同单分别保留。留出集只核验输入，未用于求解。', 10, muted)
    with output.open('xb') as stream:
        fig.savefig(stream, format='png', dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    plot(args.folder, args.output)
