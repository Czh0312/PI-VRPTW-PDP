"""Draw cost strata and observed process timing from the V12 replay tables."""
import argparse
from pathlib import Path

from tools.data.build_jakarta_v2 import rows
from .gap_panel import read, require, sha
from .plot_retained import BLUE, INK, MUTED, RED, TEAL, block, label, save, sheet
from .plot_v11 import font

SCENARIOS = [('strict', '普通'), ('tight', '紧张'), ('mixed', '多箱')]


def verified(root, name):
    path = root/'audit'/name
    require(sha(path) == read(root/'evidence/files.json')['audit/'+name], name)
    return rows(path)


def costs(root, dest):
    data = {(r['arm'], r['scenario'], int(r['orders']), int(r['pct'])): r
            for r in verified(root, 'groups.csv') if r['benchmark'] == 'sequential'}
    require(len(data) == 92, 'Missing price strata')
    fig, ax = sheet(8.3)
    label(ax, 4, 94, '加入联合分仓后，各档箱池能节省多少？', 21, bold=True)
    label(ax, 96, 94, 'V12    /    每轮 1,260 组', 13, MUTED, 'right')
    label(ax, 4, 87, '相对从头重跑的加强版先分仓后调度。每格 35 组，按合计费用计算，取正序和逆序两轮节省率的较小值。', 12, MUTED)
    for x, name in [(4, '单量'), (14, '情景'), (31, '100%'), (44, '80%'), (57, '60%'), (70, '50%'),
                    (87.5, '节省金额（元）')]:
        label(ax, x, 79, name, 12.4, MUTED, 'left' if x < 20 else 'center', True)
    for i, n in enumerate((7, 20, 50)):
        for j, (s, name) in enumerate(SCENARIOS):
            y = 71.5-6.65*(3*i+j)-1.5*i
            if j == 1:
                label(ax, 4, y, f'{n} 单', 15, bold=True)
            label(ax, 14, y, name, 12.8)
            for k, cap in enumerate((100, 80, 60, 50)):
                rates = [float(data[a, s, n, cap]['percent']) for a in ('forward', 'reverse')]
                value = min(rates)
                x = 31+13*k
                shade, ink = ('#F1F4F7', MUTED)
                if value >= .00001:
                    shade, ink = ('#DAF0EA', TEAL) if value < 3 else (
                        ('#9ED9CB', '#114F48') if value < 8 else (TEAL, 'white'))
                elif value <= -.00001:
                    shade, ink = '#FCE3D7', RED
                block(ax, x-6.1, y-2.96, 12.2, 5.92, shade)
                price = f'{value:.2f}%' if abs(value) >= .00001 else '持平'
                label(ax, x, y, price, 12.6, ink, 'center', value >= 8)
            amount = min(float(data[a, s, n, 0]['saving']) for a in ('forward', 'reverse'))
            label(ax, 94, y, f'{amount:,.2f}', 13, TEAL if amount >= 0 else RED, 'right', True)
    label(ax, 4, 8.7, '箱池按当天需求量设上限。右列按每个情景的 140 组合计，取两轮节省金额的较小值。', 11.5, MUTED)
    label(ax, 4, 3.9, '绿色越深表示节省率越高。灰色表示持平，橙色表示联合优化更贵。每轮均使用独立的运费分仓。', 11.5, MUTED)
    save(fig, dest)


def timing(root, dest):
    sample = [r for r in verified(root, 'runs.csv') if r['scenario'] == 'tight' and r['orders'] == '50'
              and r['policy'] in ('joint', 'sequential')]
    require(len(sample) == 560, 'Expected two policies, two passes and 140 cases')
    fig, ax = sheet(7.5)
    label(ax, 4, 93, '紧张运力 50 单的实际耗时', 21, bold=True)
    label(ax, 96, 93, '每种方法 140 组 × 两轮', 13, MUTED, 'right')
    label(ax, 4, 86, '每个点代表一次求解。横轴为同一批任务启动前的一分钟系统负载，纵轴为计费耗时，包含运费分仓。', 11.8, MUTED)
    xmax = max(int(float(t['load'])) for t in sample)+1
    ymax = max(6.25, max(float(t['wall']) for t in sample)+.2)
    for x, policy, name, color in [(8, 'joint', '联合优化', TEAL), (56, 'sequential', '加强先分仓', BLUE)]:
        group = [t for t in sample if t['policy'] == policy]
        vals = sorted(float(t['wall']) for t in group)
        label(ax, x, 77.5, name, 14.3, color, bold=True)
        label(ax, x+39.5, 77.5, f'最长 {max(vals):.3f} 秒', 12.2, INK, 'right', True)
        chart = fig.add_axes([x/100, .237, .395, .482])
        chart.set_xlim(0, xmax)
        chart.set_ylim(0, ymax)
        chart.set_yticks(range(7))
        chart.tick_params(axis='both', colors=MUTED, labelsize=10.5, length=0, pad=4)
        chart.spines[['right', 'top']].set_visible(False)
        chart.spines[['left', 'bottom']].set_color('#B6C4D1')
        chart.grid(axis='y', color='#EBEDF1')
        chart.set_axisbelow(True)
        chart.axhline(6, color=RED, lw=1)
        chart.axhline(5.4, color=MUTED, lw=1, ls='--')
        for cut in ('0', '1'):
            pts = [t for t in group if t['cutoff'] == cut]
            if pts:
                chart.scatter([float(r['load']) for r in pts], [float(r['wall']) for r in pts],
                              color=color if cut == '0' else RED, marker='o' if cut == '0' else 'x',
                              s=18 if cut == '0' else 42, alpha=.52 if cut == '0' else 1., linewidths=1)
        text = f'中位数 {(vals[139]+vals[140])/2:.3f} 秒     第 95 百分位 {vals[265]:.3f} 秒'
        label(ax, x, 15, text, 11.5, INK)
        label(ax, x+39.5, 15, f"截断 {sum(int(t['cutoff']) for t in group)} 次", 11.5, MUTED, 'right')
    label(ax, 4, 6, '灰色虚线为 5.4 秒搜索停止检查点，红色实线为 6 秒整组时限。派单前等待单列，搜索中等待照常计时。', 11.5, MUTED)
    save(fig, dest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    font()
    costs(args.root, args.root/'costs.png')
    timing(args.root, args.root/'timing.png')
