"""Cost migration between stages of the sequential policy, by pool cap."""
import argparse
from pathlib import Path

from .plot_retained import (INK, MUTED, TEAL, RED, block, font_manager, label, plt, require, rows, save, sheet)


def draw(root):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB',
                                                 'Noto Sans CJK SC', 'Heiti TC', 'Arial Unicode MS') if n in fonts)
    data = rows(root/'audit/control_change.csv')
    require(len(data) == 560, 'Expected two runs for each cap')
    fig, ax = sheet(6.6)
    label(ax, 4, 92, '先分仓后调度的成本变化', 22, bold=True)
    label(ax, 96, 92, '50 单   /   每档 70 组', 14, MUTED, 'right', True)
    label(ax, 4, 84, '各档最终总成本合计，新分仓减原分仓，单位为元。两轮均使用原 V9 锁仓调度。', 12, MUTED)
    for pos, title in [(4, '箱池上限'), (16, '方向'), (33, '一级运输'), (48, '二级配送'), (62, '箱池'), (81, '总成本变化')]:
        label(ax, pos, 75.5, title, 11.7, MUTED, 'left' if pos == 4 else 'center', True)
    limit = 150.
    for i, pct in enumerate(('100', '80', '60', '50')):
        y = 65-i*14.2
        if not i % 2:
            block(ax, 3, y-6.95, 94, 13.9, '#F2F6FA')
        label(ax, 4, y, pct+'%', 14, bold=True)
        for arm, title, h in [('forward', '正序', y+3.2), ('reverse', '逆序', y-3.2)]:
            group = [r for r in data if r['pct'] == pct and r['arm'] == arm]
            require(len(group) == 70, (pct, arm))
            fees = [sum(float(r[k]) for r in group) for k in ('e1', 'e2', 'pool_cost', 'objective_delta')]
            for pos, fee in zip((33, 48, 62), fees):
                label(ax, pos, h, f'{fee:+.2f}', 12, INK, 'center')
            label(ax, 16, h, title, 11.5, MUTED, 'center')
            cost = fees[-1]
            require(abs(cost-sum(fees[:-1])) < 1e-6 and abs(cost) <= limit, (pct, arm))
            right = cost > 0
            color = RED if right else TEAL
            width = cost/limit*9
            block(ax, 81+min(width, 0), h-1.55, abs(width), 3.1, color)
            label(ax, 81+width+(1 if right else -1), h, f'{cost:+.2f}', 11.8, color,
                  'left' if right else 'right', True)
    ax.plot([81, 81], [15.3, 72], color=MUTED, lw=.65)
    label(ax, 4, 7.2, '同一算例的清洗费固定。总成本按未舍入值计算。绿色表示节省，红色表示增加。联合优化的成本保持不变。', 11.3, MUTED)
    save(fig, root/'control.png')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    draw(parser.parse_args().root)
