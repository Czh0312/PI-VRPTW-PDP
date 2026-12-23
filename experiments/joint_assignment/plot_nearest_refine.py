"""Plot the actual resupply chain for the largest of the five nearest-site recoveries."""
import argparse
from pathlib import Path

from .plot_retained import BLUE, INK, MUTED, TEAL, block, font_manager, label, plt, read, require, rows, save, sheet

AMBER = '#CB6813'


def clock(t):
    h, s = divmod(int(t), 3600)
    return ('次日 ' if h >= 24 else '')+f'{h%24:02}:{s//60:02}:{s%60:02}'


def draw(root):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB',
                                                 'Noto Sans CJK SC', 'Heiti TC', 'Arial Unicode MS') if n in fonts)
    item = max((r for r in rows(root/'audit/focus.csv') if r['arm']=='forward'), key=lambda r: float(r['saving']))
    rec = read(root/'forward'/'routes'/(item['key']+'.json'))
    j, result = rec['job'], rec['result']
    trips = result['e1_trips']
    require(len(trips)==3 and len({t['vehicle_id'] for t in trips})==1 and j['boxes']==j['orders']==20
            and result['container_pool_size']==j['cap']==10, 'Expected one truck and a half pool')
    wash = j['wash_min']*60
    def x(t):
        return 19 + 76*(t/3600-7)/18
    fig, ax = sheet(7.4)
    label(ax, 4, 93, '10 只箱子如何完成 20 箱次配送', 22, bold=True)
    label(ax, 96, 93, f"比上一版省 {float(item['saving']):.2f} 元", 16, TEAL, 'right', True)
    label(ax, 4, 86.2, f"{j['case']}    普通运力，固定最近仓，同一辆一级车连续出车三趟", 12.3, MUTED)
    for xx, color, title in ((62, BLUE, '装车至卸回完成'), (83, AMBER, '清洗 15 分钟')):
        block(ax, xx, 85, 1.7, 2.4, color)
        label(ax, xx+2.3, 86.2, title, 10.6, MUTED)
    for h in range(7, 26, 3):
        at = x(h*3600)
        ax.plot([at]*2, [50.5, 76], color='#DCE5ED', lw=.7, zorder=-1)
        label(ax, at, 78.2, f'{h:02}:00' if h<24 else '次日 01:00', 10.7, MUTED, 'center')
    for xx, tok in [(4, '车次'), (18, '开始装车'), (35, '发车'), (53, '卸回完成'), (71, '清洗完成'), (90, '洗净箱去向')]:
        label(ax, xx, 44, tok, 11.4, MUTED, 'left' if xx==4 else 'center', True)
    stock = j['cap']
    for i, t in enumerate(trips):
        y, row = 70-i*8, 37-i*8
        n, returned = (sum(len(e['order_ids']) for e in t['events'] if e['kind']==k) for k in ('d', 'p'))
        clean = t['return_complete']+wash
        require(n==stock and (i==2 or clean==trips[i+1]['loading_start']), j['key'])
        stock = returned
        start, end, ready = map(x, (t['loading_start'], t['return_complete'], clean))
        label(ax, 4, y, f'第 {i+1} 趟', 12.5, bold=True)
        block(ax, start, y-2.75, end-start, 5.5, BLUE)
        block(ax, end, y-2.75, ready-end, 5.5, AMBER)
        label(ax, (start+end)/2, y, f'送 {n} 箱    收 {returned} 箱', 11.5, 'white', 'center', True)
        if i < 2:
            ax.plot([ready, ready], [y-5.25, y+2.75], color=AMBER, lw=1, ls='--')
        if i%2 == 0:
            block(ax, 3, row-3.9, 94, 7.8, '#F2F6FA')
        label(ax, 4, row, f'第 {i+1} 趟', 11.8, INK)
        for xx, tick in zip((18, 35, 53, 71), (t['loading_start'], t['departure'], t['return_complete'], clean)):
            label(ax, xx, row, clock(tick), 11.6, TEAL if xx==71 else INK, 'center')
        label(ax, 90, row, f'{returned} 只用于第 {i+2} 趟' if i<2 else f'{returned} 只全部归库', 11.3, TEAL, 'center')
    require(stock==j['cap'], j['key'])
    label(ax, 4, 9.5, '前两趟只取下一趟要用的空箱。两次清洗完成后，车辆立即装车。最后一趟把剩余空箱全部带回总仓。', 12, INK)
    label(ax, 4, 4.3, f"箱池费 2.80 元，20 箱次清洗费 2.00 元。总成本由 {float(item['prefix_cost']):.2f} 元降至 {float(item['cost']):.2f} 元。", 11, MUTED)
    save(fig, root/'turnover.png')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    draw(parser.parse_args().root)
