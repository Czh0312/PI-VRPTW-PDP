"""Render paired cost changes from the two audited summaries only."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows

NAMES = dict(base='基础设置', waves='分波释放', stress='组合压力', medium='中等容量',
             tight='紧张容量', weight='仅限重量', volume='仅限容积', mixed='一箱与两箱混合')
INK, MUTED, TEAL, RUST = '#14314b', '#4b6476', '#08766e', '#a74326'


def draw(folder, path, pilot):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ('Microsoft YaHei', 'Noto Sans CJK SC', 'Source Han Sans SC', 'PingFang SC')
                 if f in fonts), None)
    if not font:
        raise ValueError('A Chinese font is required')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    if pilot:
        data = {(r['scenario'],r['policy']):r for r in rows(folder/'improvement/summary.csv')
                if r['reference']=='original' and r['group']=='all'}
        columns = [('fixed','最近仓'), ('sequential','先分仓'), ('joint','联合优化')]
        headings = [(s, 'all', title) for s,title in NAMES.items()]
        title = '同样的 6 秒预算，改进前后成本相差多少？'
        subtitle = 'R01 的 15 个开发例逐一复跑。每格上行是相对原版的合计节省率，下行是共同获解数。'
        foot = '按各策略自己的原版成本作分母。新增获解的任务只计入获解数，不参与成本差。'
        note = '每种策略的箱池上限均为总需求箱次。仅比较原版和最终版，首轮改进结果另表保留。'
    else:
        data = {(r['scenario'],r['value'],r['pct']):r for r in rows(folder/'results/summary.csv')
                if r['reference']=='sequential' and r['group'] in ('orders','all')}
        columns = [(str(k), f'{k}%') for k in (100,80,60,50)]
        headings = [('base','all','基础设置 · 全部'), ('base','7','基础设置 · 7 单'),
                    ('base','20','基础设置 · 20 单'), ('base','50','基础设置 · 50 单')]
        headings += [(s, 'all', title) for s,title in NAMES.items() if s!='base']
        title = '不同箱池上限下，联合优化相对先分仓的节省率'
        subtitle = '基础设置覆盖 105 个开发例，各配对情景覆盖 R01 的 15 例。每格下行为共同获解数与该组总数。'
        foot = '只比较相同订单、同一上限下两种策略都找到方案的算例。节省率按先分仓成本合计加权。'
        note = '每策略限时 6 秒，种子 42。上限按总箱次乘比例向上取整。图中保留原始成绩，未共享跨档路线。'

    height = 2.93 + .57*len(headings)
    fig = plt.figure(figsize=(10.5, height), facecolor='white')
    ax = fig.add_axes([0,0,1,1], xlim=(0,10.5), ylim=(0,height))
    ax.axis('off')

    def label(x, y, s, size=10, color=INK, bold=False, align='left'):
        ax.text(x, y, s, fontsize=size, color=color, ha=align, va='center',
                fontweight='bold' if bold else 'normal')

    label(.35, height-.37, title, 17, bold=True)
    label(.35, height-.78, subtitle, 10.5, MUTED)
    label(.35, height-1.30, '配对情景' if pilot else '情景与规模', 11, bold=True)
    width = 7.74/len(columns)
    for j, (_,header) in enumerate(columns):
        label(2.4+width*(j+.5), height-1.30, header, 11, bold=True, align='center')
    for i, (s, size, name) in enumerate(headings):
        y = height-1.85-i*.57
        label(.35, y, name, 10.6, bold=(i==0 or s in ('waves','tight')))
        for j, (k,_) in enumerate(columns):
            item = data[(s,k) if pilot else (s,size,k)]
            x = 2.4+width*(j+.5)
            metric = item['pooled_gain_pct']
            val = float(metric) if metric else 0.
            ink = TEAL if val>=.005 else RUST if val<=-.005 else MUTED
            text = '无共同解' if not metric else '0.00%' if abs(val)<.005 else f'{val:+.2f}%'
            fill = '#f0f3f6' if ink==MUTED else ink
            alpha = 1 if ink==MUTED else min(.25,.065+abs(val)*.009)
            ax.add_patch(Rectangle((x-width/2+.025,y-.257), width-.05, .514, fc=fill, alpha=alpha, lw=0))
            label(x, y+.082, text, 11, ink, True, 'center')
            label(x, y-.122, f"{item['common']} / {item['n']}", 8.5, MUTED, align='center')
    label(.35, .97, '正值表示节省', 10, TEAL, True)
    label(1.83, .97, '负值表示成本上升', 10, RUST, True)
    label(.35, .60, foot, 9.6, MUTED)
    label(.35, .29, note, 9.6, MUTED)
    if path.exists():
        raise FileExistsError(path)
    fig.savefig(path, dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--pilot', action='store_true')
    args = parser.parse_args()
    draw(args.folder, args.output, args.pilot)
