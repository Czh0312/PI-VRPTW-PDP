"""Visualize the two dispatch decisions and the measured runtime of the V10 panel."""
import argparse
from math import ceil
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows
from .common import EPS
from .gap_panel import read, require

INK, MUTED, BLUE, TEAL, RED = '#172E43', '#496276', '#2955A6', '#00665D', '#A53818'
PALE, MINT = '#E3EBFC', '#D9F1E9'


def label(ax, x, y, value, size=12, color=INK, align='left', bold=False):
    ax.text(x, y, value, ha=align, va='center', color=color, fontsize=size,
            weight='bold' if bold else 'normal')


def block(ax, x, y, w, h, color):
    ax.add_patch(Rectangle((x, y), w, h, facecolor=color, edgecolor='none'))


def sheet(height):
    fig = plt.figure(figsize=(13, height), facecolor='white')
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis('off')
    return fig, ax


def save(fig, path):
    with path.open('xb') as output:
        fig.savefig(output, dpi=130, format='png')
    plt.close(fig)


def seven(root, path):
    data = rows(root/'audit/seven.csv')
    items = sorted((r for r in data if r['arm'] == 'forward'), key=lambda r: -float(r['v9_gap']))
    reverse = {r['key']: r for r in data if r['arm'] == 'reverse'}
    require(len(items) == len(reverse) == 7, 'Expected the seven V9 pairs')
    fig, ax = sheet(7.1)
    label(ax, 4, 93, '原 7 组负收益的逐步改善', 22, bold=True)
    gain = sum(float(r['gain']) for r in items)
    label(ax, 96, 93, f'比 V9 节省 {gain:.3f} 元', 17, TEAL, 'right', True)
    label(ax, 4, 86, '正序成本，单位为元。每一步都保留此前最便宜的可行方案。最右列取两轮联合优化的较长用时。', 11.8, MUTED)
    for x, text in [(4, '情景与算例'), (22, '箱池'), (33, '原 V9'), (46, '加入第一套'),
                    (59, '再加第二套'), (72, '本轮先分仓'), (84, '采用候选'), (96, '用时')]:
        label(ax, x, 77.3, text, 11.5, MUTED, 'left' if x == 4 else 'right' if x == 96 else 'center', True)
    for i, r in enumerate(items):
        y = 69.7-8.05*i
        if i % 2 == 0:
            block(ax, 3, y-3.96, 94, 7.92, '#F3F6FA')
        case = ('普通  ' if r['scenario'] == 'strict' else '多箱  ') + r['case'].replace('_050_', ' ')
        label(ax, 4, y, case)
        label(ax, 22, y, r['pct']+'%', align='center')
        prices = [float(r[k]) for k in ('v9', 'first_cost', 'joint', 'sequential')]
        slot = int(r['selected'])
        for j, (x, price) in enumerate(zip((33, 46, 59, 72), prices)):
            changed = j in (1, 2) and price < prices[j-1]-EPS
            if changed:
                block(ax, x-5.5, y-3.1, 11, 6.2, MINT if j == 1 else PALE)
            color = (TEAL if j == 1 else BLUE) if changed else INK
            label(ax, x, y, f'{price:.3f}', 12.6, color, 'center', changed)
        label(ax, 84, y, ['原解', '第一套', '第二套'][slot], 12, [INK, TEAL, BLUE][slot], 'center', True)
        seconds = max(float(d['joint_wall']) for d in (r, reverse[r['key']]))
        label(ax, 96, y, f'{seconds:.2f} 秒', 11.5, INK, 'right')
    label(ax, 4, 11.7, '绿色标出第一套分仓带来的改善，蓝色标出第二套进一步降低的成本。两套都由联合搜索生成。', 11.2, MUTED)
    label(ax, 4, 5.8, '箱池按总需求的比例设上限。先分仓后调度的 6 秒总预算包含独立运费分仓。差值按未舍入成本计算。', 10.6, MUTED)
    save(fig, path)


def timing(root, path, repeats=()):
    items = rows(root/'audit/comparisons.csv')
    require(len(items) == 560, 'Incomplete timing results')
    require(len(repeats) in (0, 2), 'Supply both timing studies in order')
    limits = read(root/'plan.json')
    cap, margin = limits['seconds'], read(root/'dispatch.json')['margin']
    fig, ax = sheet(8.4 if repeats else 6.2)
    label(ax, 4, 92, '正逆序两轮的单次求解时间', 21, bold=True)
    label(ax, 4, 85, '每行 560 次求解。按 0.2 秒分组，柱高表示该时间段内的次数，各行使用同一比例。', 11.6, MUTED)
    series = [('V9 联合', 'v9_wall', '#657A8C', items), ('V10 原派单', 'joint_wall', '#946234', items)]
    for folder, title, color in zip(repeats, ('V10 调整派单', 'V10 复用计算'), ('#7B5891', TEAL)):
        data = rows(folder/'audit/comparisons.csv')
        require([(t['key'], t['arm']) for t in data] == [(t['key'], t['arm']) for t in items], folder)
        series.append((title, 'joint_wall', color, data))
    series.append(('先分仓后调度', 'fixed_wall', BLUE, items))
    def pos(t):
        return 19 + 50*t/cap
    groups = []
    for name, field, color, data in series:
        values = sorted(float(r[field]) for r in data)
        require(0 < values[0] <= values[-1] <= cap, field)
        bins = [0]*30
        for t in values:
            bins[min(int(t*30/cap), 29)] += 1
        groups.append((name, color, values, bins))
    peak = max(max(t[-1]) for t in groups)
    height = 58/len(groups)
    for x, title in zip((76, 85, 94), ('平均', '95% 分位', '最大')):
        label(ax, x, 75, title, 11.5, MUTED, 'center', True)
    for i, (name, color, values, bins) in enumerate(groups):
        y = 73-height*(i+1)
        label(ax, 4, y+.40*height, name, 12.3, color, bold=True)
        block(ax, pos(0), y-.12, 50, .24, '#C9D4DE')
        for b, n in enumerate(bins):
            block(ax, pos(b*cap/30)+.06, y, 50/30-.12, .81*height*n/peak, color)
        for x, val in zip((76, 85, 94), (mean(values), values[ceil(.95*len(values))-1], max(values))):
            label(ax, x, y+.40*height, f'{val:.3f}', 12.6, color, 'center', True)
    for t in range(7):
        label(ax, pos(t), 11.8, f'{t}', 10.7, MUTED, 'center')
    for t, text in [(cap-margin, f'停止搜索 {cap-margin:g} 秒'), (cap, f'总限时 {cap:g} 秒')]:
        ax.plot([pos(t)]*2, [15, 71], color=RED, linestyle='--', linewidth=.9)
        label(ax, pos(t), 75, text, 10.3, RED, 'right' if t < cap else 'center')
    label(ax, 4, 5.7, '单位为秒。先分仓计入实际运费分仓用时。批间的负载采样与等待单独记录。两轮运行的系统负载会变化。', 10.8, MUTED)
    save(fig, path)


def draw(root, repeats=()):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB',
                                                 'Noto Sans CJK SC', 'Heiti TC', 'Arial Unicode MS') if n in fonts)
    seven(root, root/'seven.png')
    timing(root, root/'timing.png', repeats)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--retests', type=Path, nargs=2, metavar=('GUARDED', 'CACHED'))
    args = parser.parse_args()
    draw(args.root, args.retests or ())
