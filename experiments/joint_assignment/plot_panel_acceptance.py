"""Show the worst of the two aggregate cost ratios and paired loss counts."""
import argparse
from pathlib import Path

from .plot_retained import INK, MUTED, RED, TEAL, block, font_manager, label, plt, require, rows, save, sheet


def draw(root):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB',
                                                 'Noto Sans CJK SC', 'Heiti TC', 'Arial Unicode MS') if n in fonts)
    stats = {(t['arm'], t['benchmark'], t['scenario'], int(t['orders']), int(t['pct'])): t
             for t in rows(root/'audit/groups.csv') if int(t['pct'])}
    losses = rows(root/'audit/persistent.csv')
    require(len(stats)==144, 'Expected two paired comparisons for all 36 groups')
    fig, ax = sheet(8.9)
    label(ax, 4, 94.5, '联合优化在 36 个分组中的节省率', 22, bold=True)
    label(ax, 96, 94.5, '每格 35 组   /   正逆序各一轮', 12, MUTED, 'right')
    label(ax, 4, 88.7, '取两轮中较低的分组节省率。正数表示联合优化更省，红色表示至少一轮的分组总成本更高。', 11.6, MUTED)
    for x, title in ((4, '情景'), (15.5, '订单量')):
        label(ax, x, 77, title, 11.7, MUTED, 'left' if x==4 else 'center', True)
    for x, title in ((36.8, '相对先分仓后调度'), (77.8, '相对固定最近仓')):
        label(ax, x, 82.2, title, 13.6, INK, 'center', True)
    for i, (level, title) in enumerate((('strict', '普通运力'), ('tight', '紧张运力'), ('mixed', '多箱'))):
        top = 70.5-20*i
        label(ax, 4, top-6.1, title, 12.2, INK, bold=True)
        for j, n in enumerate((7, 20, 50)):
            y = top-6.1*j
            label(ax, 15.5, y, f'{n} 单', 11.3, MUTED, 'center')
            for b, method in enumerate(('sequential', 'fixed')):
                for s, cap in enumerate((100, 80, 60, 50)):
                    x = 23.6+8.8*s+41*b
                    if i==j==0:
                        label(ax, x, 77, f'{cap}%', 10.9, MUTED, 'center', True)
                    both = [stats[a, method, level, n, cap] for a in ('forward', 'reverse')]
                    rate = min(float(t['percent']) if t['percent'] else 0. for t in both)
                    missing = any(int(t['missing']) for t in both)
                    worse = not missing and any(t['passed']=='0' for t in both)
                    if abs(rate) < .000001:
                        rate = 0.
                    text = '缺配对' if missing else (f'{rate:+.2f}%' if rate else '持平')
                    color = RED if worse or missing else TEAL if rate else MUTED
                    fill = ('#FBE0D6' if worse or missing else '#F1F4F7' if not rate else
                            '#DFF3EB' if rate < 5 else '#B7E4D4' if rate < 20 else '#97D8C5')
                    block(ax, x-4.24, y-2.87, 8.48, 5.74, fill)
                    label(ax, x, y, text, 11.25, color, 'center', worse or missing)
    notes = []
    for benchmark, text in (('sequential', '先分仓后调度'), ('fixed', '固定最近仓')):
        count = sum(row['benchmark']==benchmark for row in losses)
        notes.append(f'相对{text}有 {count} 组')
    label(ax, 4, 11.2, '两轮都更贵的算例中，'+'，'.join(notes)+'。同一算例可分别出现在两种对照中。', 11.7, INK)
    label(ax, 4, 5.7, '各列为箱池占总箱次的比例。节省率按每组的合计成本计算。普通和多箱 50 单采用 V10，其他组合见报告。', 11.2, MUTED)
    save(fig, root/'costs.png')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    draw(parser.parse_args().root)
