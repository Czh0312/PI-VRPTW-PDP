"""Plot the V11 candidate comparison and two schedules of a same-assignment regression."""
import argparse
from pathlib import Path

from tools.data.build_jakarta_v2 import rows
from .gap_panel import read, require, sha
from .plot_retained import BLUE, INK, MUTED, RED, TEAL, block, font_manager, label, plt, save, sheet
from .v11_supply import REFERENCE

CASE = 'forward/routes/strict_CS1_007_R02_6_joint.json'


def font():
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB',
                                                 'Noto Sans CJK SC', 'Heiti TC', 'Arial Unicode MS') if n in fonts)


def compare(root, path):
    font()
    table = root/'audit/diagnostics.csv'
    require(sha(table) == read(root/'evidence/files.json')['audit/diagnostics.csv'], table)
    data = {(r['scope'], r['stage'], r['arm']): r for r in rows(table)}
    fig, ax = sheet(7.1)
    label(ax, 4, 93, '加入不同候选后，还有多少组比先分仓更贵？', 21, bold=True)
    for x, title, color in [(79, '正序', BLUE), (89, '逆序', TEAL)]:
        block(ax, x, 92, 2.6, 2, color)
        label(ax, x+3.4, 93, title, 12, color, bold=True)
    label(ax, 4, 85, '数字为落后组数，条长为该列中落后组数的占比。两类样本有重叠，各自独立统计。', 12, MUTED)
    label(ax, 4, 74, '允许使用的方案', 13.5, bold=True)
    stages = [('previous', '上轮联合方案'), ('joint_polished', '优化首套排程'),
              ('first_polished', '保留同仓不同班次'), ('cost', '加入第二套分仓')]
    for i, (_, title) in enumerate(stages):
        y = 64-13*i
        if i % 2 == 0:
            block(ax, 3, y-6.3, 94, 12.6, '#F4F7FA')
        label(ax, 4, y, title, 13, bold=i == 3)
    for x, key, title in [(28, 'full20', '20 单满箱池'), (65, 'same_map', '上轮同仓仍贵')]:
        n = int(data[key, 'previous', 'forward']['n'])
        label(ax, x, 74, f'{title}   /   {n} 组', 13.5, bold=True)
        for i, (stage, _) in enumerate(stages):
            for arm, dy, color in [('forward', 2.25, BLUE), ('reverse', -2.25, TEAL)]:
                t = data[key, stage, arm]
                value = int(t['loss'])
                require(int(t['n']) == n and 0 <= value <= n, t)
                y = 64-13*i+dy
                block(ax, x, y-1.15, 24, 2.3, '#DFE6EC')
                block(ax, x, y-1.15, 24*value/n, 2.3, color)
                label(ax, x+29, y, str(value), 12.6, color, 'right', True)
    label(ax, 4, 12.8, '各步使用本轮已生成的候选，不重新分配搜索时间。上轮联合方案单独取自历史验收。', 11.3, MUTED)
    label(ax, 4, 6.6, '对照为上一轮先分仓后调度。正序和逆序分别计分，未用复验成绩替换。', 11.3, MUTED)
    save(fig, path)


def draw(root, path):
    font()
    old, new = [read(p/CASE)['result'] for p in (REFERENCE, root)]
    require(sha(REFERENCE/CASE) == read(REFERENCE/'evidence/files.json')[CASE]
            and old['assignment'] == new['assignment'] and len(set(new['assignment'].values())) == 1, CASE)
    fig, ax = sheet(9.2)
    label(ax, 4, 94, '晚单提前装车后，二级配送如何重新配对', 22, bold=True)
    label(ax, 96, 94, '普通运力   /   CS1_007_R02   /   上限 6 箱', 12, MUTED, 'right')
    label(ax, 4, 88.3, '同一前置仓 S07。横条从车辆出发画到卸货结束，包含等待。圆点是送达顾客的时刻，右列按送达顺序列出订单尾号。', 11.45, MUTED)

    def x(t):
        return 18+59*(t/3600-7)/17

    def time(t):
        return f'{t//3600:02}:{t//60%60:02}'

    for top, r, name, color in ((79, old, '原联合优化', RED), (42, new, 'V11', TEAL)):
        cost = r['cost_components']
        label(ax, 4, top, name, 14, INK, bold=True)
        label(ax, 18, top, f"箱池 {r['container_pool_size']} 箱     一级 {cost['e1_distance']:.3f} 元     "
              f"二级 {cost['e2_distance']:.3f} 元", 12, MUTED)
        label(ax, 96, top, f"总成本   {r['info']['objective']:.3f} 元", 14, color, 'right', True)
        for h in [7, 10, 13, 16, 19, 22, 24]:
            xpos = x(h*3600)
            label(ax, xpos, top-4.8, f'{h:02}:00', 9.6, MUTED, 'center')
            ax.plot([xpos, xpos], [top-32.6, top-7.2], lw=.7, color='#DDE5E8', zorder=0)
        label(ax, 88, top-4.8, '装载量 / 订单', 10.8, MUTED, 'center')
        trucks = sorted(r['e1_trips'], key=lambda t: t['departure'])
        vans = sorted(r['e2_trips'], key=lambda t: t['vehicle_id'])
        for i, trip in enumerate(trucks+vans):
            row = top-9.2-i*4.3
            events = [e for e in trip['events'] if e['kind'] == 'd']
            a, b = x(trip['departure']), x(trip['return_complete'])
            if i < 2:
                title = '一级第'+str(i+1)+'趟'
                text = str(sum(t['quantity'] for t in events))+' 箱'
                fill = BLUE
            else:
                title = '二级车 '+str(trip['vehicle_id']+1)
                ids = [e['order_id'].split('_')[-2] for e in events]
                text = '  +  '.join(ids)
                fill = color if '1191' in ids else '#779197'
                for event in events:
                    ax.scatter([x(event['start'])], [row], s=34, color='white', edgecolors=fill, zorder=3, lw=1.3)
            label(ax, 4, row, title, 10.7, INK)
            block(ax, a, row-1, b-a, 2, fill)
            if b-a > 13:
                label(ax, a+.35, row, time(trip['departure']), 8.4, 'white', bold=True)
            else:
                label(ax, a-.65, row, time(trip['departure']), 9.2, fill, 'right', True)
            label(ax, 88, row, text, 11, fill if fill != '#779197' else INK, 'center', fill == color)
    decrease = old['cost_components']['e2_distance']-new['cost_components']['e2_distance']
    net = old['info']['objective']-new['info']['objective']
    block(ax, 3, 1.4, 94, 5.6, '#E2F3ED')
    label(ax, 4, 4.2, f'1191 随首趟出发，与 0727 配对。二级费用少 {decrease:.3f} 元，箱池多花 {decrease-net:.3f} 元。', 11.8, TEAL)
    label(ax, 96, 4.2, f'净省 {net:.3f} 元', 13, TEAL, 'right', True)
    save(fig, path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    draw(args.root, args.root/'dispatch.png')
    compare(args.root, args.root/'candidates.png')
