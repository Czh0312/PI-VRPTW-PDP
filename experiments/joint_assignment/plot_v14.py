"""Cost and timing figures based on sealed V14 and V13 records only."""
import argparse
from pathlib import Path
from statistics import mean

from . import audit_v14 as audit
from .gap_panel import require
from .plot_retained import BLUE, INK, MUTED, RED, TEAL, block, label, save, sheet
from .plot_v11 import font
from .plot_v12 import SCENARIOS
from .report_v14 import verified

ARMS = ('forward', 'reverse')


def costs(panel, path):
    groups = {(r['arm'], r['scenario'], int(r['orders']), int(r['pct'])): r
              for r in verified(panel, 'groups.csv') if r['benchmark'] == 'sequential'}
    require(len(groups) == 92, 'Missing paired strata')
    fig, ax = sheet(8.0)
    label(ax, 4, 94, 'V14 联合优化相对加强版先分仓的节省率', 20, bold=True)
    label(ax, 96, 94, '每轮 1,260 组   /   三进程同步启动', 12.5, MUTED, 'right')
    label(ax, 4, 87, '每格 35 组，按对照合计成本计算。百分比和每行节省金额均取正序、逆序的较小值。', 12.5, MUTED)
    for x, text in [(4, '订单数'), (15, '情景'), (32, '满箱池'), (45, '80%'), (58, '60%'), (71, '半箱池'), (95, '节省金额（元）')]:
        label(ax, x, 78.7, text, 12.5, MUTED, 'left' if x < 25 else 'right' if x == 95 else 'center', True)
    for i, n in enumerate((7, 20, 50)):
        for j, (scenario, title) in enumerate(SCENARIOS):
            y = 71.4-(3*i+j)*6.65-1.35*i
            if j == 1:
                label(ax, 4, y, f'{n} 单', 14, bold=True)
            label(ax, 15, y, title, 12.8)
            for k, cap in enumerate((100, 80, 60, 50)):
                rate = min(float(groups[a, scenario, n, cap]['percent']) for a in ARMS)
                x = 32+13*k
                if abs(rate) < 1e-5:
                    bg, fg, text = '#EEF2F6', MUTED, '持平'
                else:
                    bg, fg = (('#FCE3D7', RED) if rate < 0 else ('#DBF0EB', TEAL) if rate < 3 else
                              ('#98D8C5', '#074840') if rate < 8 else (TEAL, 'white'))
                    text = f'{rate:.2f}%'
                block(ax, x-6.2, y-3, 12.4, 6, bg)
                label(ax, x, y, text, 13, fg, 'center', rate >= 8)
            total = min(float(groups[a, scenario, n, 0]['saving']) for a in ARMS)
            label(ax, 94, y, f'{total:,.2f}', 13, TEAL if total >= 0 else RED, 'right', True)
    label(ax, 4, 8.5, '箱池上限按总箱数计算。绿色越深，节省率越高。灰色表示持平，橙色表示联合优化更贵。', 11.5, MUTED)
    label(ax, 4, 3.8, '每种方法均限 6 秒。先分仓对照从原始输入独立计算运费，运费搜索的 3 秒上限计入总预算。', 11.5, MUTED)
    save(fig, path)


def timing(panel, load, path):
    paid = verified(panel, 'freight.csv')
    pressure = verified(load, 'runs.csv')
    require(len(paid) == 2520 and len(pressure) == 136, 'Incomplete timing records')
    tasks = [r for r in audit.verified(audit.PREVIOUS, audit.DIGEST, 'audit/freight.csv') if int(r['cutoff'])]
    tasks.extend(r for r in audit.verified(audit.DELAY, audit.DELAY_DIGEST, 'audit/runs.csv') if int(r['cutoff']))
    require(len(tasks) == 3, 'Expected the three historical interruptions')
    fig, ax = sheet(8.9)
    label(ax, 4, 94.5, '独立运费搜索和末轮调度的时间余量', 20, bold=True)
    label(ax, 96, 94.5, '第八阶段   /   V14', 12.5, MUTED, 'right')
    label(ax, 4, 87, '全量验收中，独立运费搜索平均占用多少 CPU 时间？', 14, bold=True)
    for x, color, txt in [(68, '#A4BDDB', 'V13 复验版'), (84, TEAL, 'V14')]:
        block(ax, x, 85.8, 2, 2.25, color)
        label(ax, x+2.8, 87, txt, 11.6)
    strata = [('7 单', [r for r in paid if r['orders'] == '7']), ('20 单', [r for r in paid if r['orders'] == '20']),
              ('紧张 50 单', [r for r in paid if r['orders'] == '50' and r['scenario'] == 'tight']),
              ('普通及多箱 50 单', [r for r in paid if r['orders'] == '50' and r['scenario'] != 'tight'])]
    groups = [[mean(float(r[k]) for r in data) for k in ('previous_cpu', 'cpu')] for _, data in strata]
    scale = 52/max(max(t) for t in groups)
    for i, ((name, data), pair) in enumerate(zip(strata, groups, strict=True)):
        y = 79-7.25*i
        label(ax, 4, y, name, 12.5, bold=True)
        label(ax, 25.5, y, f'{len(data)} 次', 11.3, MUTED, 'right')
        for value, delta, color in zip(pair, (1.45, -1.45), ('#A4BDDB', TEAL)):
            block(ax, 28, y+delta-1.2, value*scale, 2.4, color)
            label(ax, 28.7+value*scale, y+delta, f'{value:.3f} 秒', 10.6, INK)
        label(ax, 96, y, f'{100*(pair[1]/pair[0]-1):+.1f}%', 12.5, TEAL if pair[1] <= pair[0] else MUTED, 'right', True)
    ax.plot([4, 96], [51.7]*2, color='#CED9E4', lw=1)
    label(ax, 4, 46.5, '在原预算中加入历史等待后，三组异常能完成多少次迭代？', 14, bold=True)
    for x, txt in [(4, '紧张运力 / 任务'), (32, '模拟等待'), (46, 'V13 截断时'), (60, 'V14 正序'), (73, 'V14 逆序'), (94, 'V14 最长耗时')]:
        label(ax, x, 39.4, txt, 11.7, MUTED, 'left' if x == 4 else 'right' if x == 94 else 'center', True)
    for i, ref in enumerate(tasks):
        key, name = ref['key'], ref['case']
        control = key.endswith('sequential')
        num = 'first_iterations' if control else 'iterations'
        clock = 'first_seconds' if control else 'wall'
        pair = [r for r in pressure if r['key'] == key and r['mode'] == 'observed']
        require([r['arm'] for r in pair] == list(ARMS), key)
        y = 32.3-8.4*i
        block(ax, 3.5, y-3.6, 93, 7.2, '#F2F6FB')
        label(ax, 4.4, y+1.5, name, 11.7, bold=True)
        kind = '运费搜索' if control else '联合优化'
        label(ax, 4.4, y-1.65, f"{kind} · {ref['cap']} 箱", 10.5, MUTED)
        label(ax, 32, y, f"{float(pair[0]['requested']):.3f} 秒", 11.8, INK, 'center')
        label(ax, 46, y, f"{int(ref['iterations']):,}", 12, RED, 'center', True)
        for x, row in zip((60, 73), pair):
            label(ax, x, y, f"{int(row[num]):,}", 12, RED if int(row['cutoff']) else TEAL, 'center', True)
        label(ax, 94, y, f"{max(float(r[clock]) for r in pair):.3f} / {3 if control else 6} 秒", 11.8, INK, 'right')
    label(ax, 4, 8, '上图使用进程 CPU 时间，两版实际系统负载不同。下表使用包含暂停的实际耗时，红色数字表示搜索截断。', 11.3, MUTED)
    label(ax, 4, 3.7, '前两行只统计独立运费阶段，最后一行统计联合优化全程。模拟等待计入总时限，补测不替换正式结果。', 11.3, MUTED)
    save(fig, path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('load', type=Path)
    args = parser.parse_args()
    font()
    costs(args.panel, args.panel/'costs.png')
    timing(args.panel, args.load, args.panel/'timing.png')
