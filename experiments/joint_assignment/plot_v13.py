"""Generate V13 cost and timing figures exclusively from verified panel tables."""
import argparse
from collections import defaultdict
from pathlib import Path

from .gap_panel import read, require
from .plot_retained import BLUE, INK, MUTED, RED, TEAL, block, label, save, sheet
from .plot_v11 import font
from .plot_v12 import SCENARIOS, verified

ARMS = ('forward', 'reverse')


def costs(root, target):
    data = {(t['arm'], t['scenario'], int(t['orders']), int(t['pct'])): t
            for t in verified(root, 'groups.csv') if t['benchmark'] == 'sequential'}
    require(len(data) == 92, 'Expected nine scenario/size pairs and 36 strata per arm')
    fig, ax = sheet(8.1)
    label(ax, 4, 94, '联合优化相对加强版先分仓后调度的节省率', 20, bold=True)
    name = 'V13 复验版' if read(root/'plan.json').get('release_duplicate') else 'V13 首版'
    label(ax, 96, 94, f'{name}   /   每轮 1,260 组', 12.5, MUTED, 'right')
    label(ax, 4, 87, '同一原始输入、同批启动，每种方法 6 秒。按合计费用计算，取正序和逆序两轮节省率的较小值。', 12.5, MUTED)
    label(ax, 4, 79, '单量', 12.5, MUTED, bold=True)
    label(ax, 14, 79, '情景', 12.5, MUTED, bold=True)
    for i, title in enumerate(('100%', '80%', '60%', '50%')):
        label(ax, 31+12.5*i, 79, title, 13, MUTED, 'center', True)
    label(ax, 87, 79, '节省金额（元）', 12.5, MUTED, 'center', True)
    for i, n in enumerate((7, 20, 50)):
        for j, (s, name) in enumerate(SCENARIOS):
            y = 71.6-6.65*(3*i+j)-1.4*i
            if j == 1:
                label(ax, 4, y, f'{n} 单', 14.5, bold=True)
            label(ax, 14, y, name, 12.8)
            for k, cap in enumerate((100, 80, 60, 50)):
                rate = min(float(data[a, s, n, cap]['percent']) for a in ARMS)
                x = 31+12.5*k
                if abs(rate) < .00001:
                    shade, ink, text = '#EEF2F6', MUTED, '持平'
                else:
                    shade, ink = (('#FCE3D7', RED) if rate < 0 else ('#DAF0EA', TEAL) if rate < 3
                                  else ('#98D8C5', '#074840') if rate < 8 else (TEAL, 'white'))
                    text = f'{rate:.2f}%'
                block(ax, x-5.97, y-3., 11.94, 6., shade)
                label(ax, x, y, text, 12.7, ink, 'center', rate >= 8)
            amount = min(float(data[a, s, n, 0]['saving']) for a in ARMS)
            label(ax, 93, y, f'{amount:,.2f}', 13, TEAL if amount >= 0 else RED, 'right', True)
    label(ax, 4, 8.4, '四列百分比表示箱池上限占总需求的比例，每格覆盖 35 组。右侧金额按每行 140 组合计，取两轮较小值。', 11.5, MUTED)
    label(ax, 4, 3.8, '绿色越深，节省率越高。灰色表示持平，橙色表示联合优化更贵。每次先分仓均独立计算运费并计时。', 11.5, MUTED)
    save(fig, target)


def timing(root, target):
    flags = [r for r in verified(root, 'runs.csv') if r['focus'].startswith('V12')
             or r['key'] == 'mixed_CS1_050_R06_48_joint']
    groups = defaultdict(list)
    for t in verified(root, 'stages.csv'):
        if t['policy'] == 'joint':
            groups[t['key'], t['arm']].append(t)
    by = {(r['key'], r['arm']): r for r in flags}
    jobs = sorted({r['key'] for r in flags}, key=lambda k: (by[k, 'forward']['focus'] or 'V13', k))
    require(len(jobs) == 6 and len(by) == 12, 'Timing exceptions')
    fig, ax = sheet(8.9)
    name = 'V13 复验版' if read(root/'plan.json').get('release_duplicate') else 'V13 首版'
    label(ax, 4, 94, f'六组重点算例，{name}把时间花在哪里？', 20, bold=True)
    label(ax, 96, 94, '50 单   /   每条为一次独立求解', 12.2, MUTED, 'right')
    label(ax, 4, 87, '前四组在 V12 提前停止，第五组在 V12 两轮都更贵，最后一组在 V13 首版提前停止。灰色区域预留给导出和检查。', 11.8, MUTED)
    colors = dict(construct='#94B7DC', rebuild=BLUE, partners='#CB7318', locked='#64B9A5', polish=TEAL, export='#75899B')
    names = ('构造', '路线调整', '跨仓配对', '锁仓调度', '末轮调度', '导出和检查')
    for i, (key, text) in enumerate(zip(colors, names, strict=True)):
        x = 4+15.3*i
        block(ax, x, 78.6, 2, 2.5, colors[key])
        label(ax, x+2.8, 79.8, text, 11.6)
    left, scale = 28, 9.8
    block(ax, left+5.7*scale, 12, .3*scale, 57.5, '#E2E9EF')
    for t in range(7):
        x = left+t*scale
        label(ax, x, 72.5, str(t), 11, MUTED, 'center')
        ax.plot([x, x], [12, 69.5], lw=.7, color='#CDD8E1', zorder=0)
    label(ax, 4, 72.5, '情景与箱池上限', 11.5, MUTED)
    label(ax, 96, 72.5, '耗时（秒）', 11.5, MUTED, 'right')
    for i, key in enumerate(jobs):
        one = by[key, 'forward']
        mid = 64.8-9.5*i
        label(ax, 4, mid+1.8, one['case'], 11.8, bold=True)
        name = '普通' if one['scenario'] == 'strict' else '多箱'
        label(ax, 4, mid-2.1, f"{name} · {one['cap']} 箱", 10.8, MUTED)
        for a, dy, title in [('forward', 1.95, '正序'), ('reverse', -1.95, '逆序')]:
            row, spans = by[key, a], groups[key, a]
            y = mid+dy
            label(ax, 25.8, y, title, 10.5, MUTED, 'right')
            wall = float(row['wall'])
            for span in spans:
                start, duration = float(span['start']), float(span['duration'])
                block(ax, left+start*scale, y-1.45, duration*scale, 2.9, colors[span['stage']])
            end = float(spans[-1]['end'])
            block(ax, left+end*scale, y-1.45, (wall-end)*scale, 2.9, colors['export'])
            label(ax, 96, y, f"{wall:.3f}", 11, RED if int(row['cutoff']) else INK, 'right')
    label(ax, 4, 5.5, '横轴为从求解开始计入的秒数。红色耗时表示搜索截断。批前等待不计入图中，跨仓配对很短时呈橙色细线。', 11.5, MUTED)
    save(fig, target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    font()
    costs(args.root, args.root/'costs.png')
    timing(args.root, args.root/'timing.png')
