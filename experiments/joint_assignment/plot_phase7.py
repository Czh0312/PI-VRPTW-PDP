"""Render the certified paper vs audited M6 break-even evidence."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from .phase7 import SIZES, pool
from .phase7_analysis import PAPER


def plot(folder):
    def rows(name):
        with (folder/f'{name}.csv').open(encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))

    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ('Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC',
                             'Source Han Sans SC', 'PingFang SC') if f in installed), None)
    if not font:
        raise ValueError('A Chinese font is required')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    data = {(r['policy'], int(r['size']), int(r['cap'])):r for r in rows('summary') if r['model']=='6'}
    required = {(int(r['size']), r['case'][:3]):r for r in rows('minimum') if r['policy']=='joint'}
    if not all(r['certified'] == 'True' for r in required.values()):
        raise ValueError('Minimum profitable stock has not been certified for every case')
    dark, muted = '#163346', '#476479'
    colors = ('#566F91', '#00806D', '#C34416')
    fig, panels = plt.subplots(2, 2, figsize=(12.6, 8.45), gridspec_kw={'height_ratios':[1.17, .83]})
    fig.subplots_adjust(left=.076, right=.963, top=.785, bottom=.126, hspace=.69, wspace=.23)
    fig.text(.048, .939, '循环箱何时比一次性纸箱省钱', fontsize=22, color=dark, weight='bold')
    fig.text(.048, .891, '纸箱单价高于曲线时，已验证的循环方案更便宜。每个点按五个枢纽合计费用计算。', fontsize=11, color=muted)
    headings = [('A    自由分仓的纸箱持平价', '元/只    ·    按箱池上限占订单数的比例'),
                ('B    固定最近仓的纸箱持平价', '元/只    ·    仅显示五个枢纽均找到排程的档位'),
                ('C    自由分仓最少需要多少只循环箱', '纸箱每只 3.10 元时，以下最低可行箱量均能节省费用'),
                ('D    50 单自由分仓的持平价构成', '元/单    ·    运费增量、实体箱使用费、清洗费')]
    for ax, (title, subtitle) in zip(panels.flat, headings):
        ax.set_title(title, loc='left', fontsize=14, color=dark, pad=27, weight='bold')
        ax.text(0, 1.055, subtitle, transform=ax.transAxes, fontsize=10, color=muted)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=7, colors=muted, labelsize=10)
        ax.set_axisbelow(True)
    levels = [100, 90, 80, 70, 60, 50, 45, 40, 35, 30, 25]
    for j, policy in enumerate(('joint','fixed')):
        ax = panels[0,j]
        ax.grid(axis='y', color='#DAE4E9', lw=.8)
        ax.set_xlim(103, 15)
        ax.set_xticks([100,90,80,70,60,50,40,25], ['100%', '90%', '80%', '70%', '60%', '50%', '40%', '25%'])
        ax.set_ylim((.2,.96) if j == 0 else (0,3.68))
        if j:
            ax.axhline(PAPER, linewidth=1.45, linestyle='--', color=muted, alpha=.9)
            ax.text(102, PAPER+.1, '纸箱基准 3.10 元', color=muted, fontsize=10)
        for q, color, marker in zip(SIZES, colors, ('s','o','D')):
            ys = [float(data[policy,q,pool(q,pct)]['paper_star'] or 'nan') for pct in levels]
            ax.plot(levels, ys, c=color, lw=2.15, marker=marker, markersize=6.8,
                    markeredgecolor='white', markeredgewidth=.8, label=f'{q} 单')
            if not j:
                ax.annotate(f'{ys[-1]:.3f}', (levels[-1],ys[-1]), xytext=(6,0),
                            textcoords='offset points', ha='left', va='center', color=color, fontsize=10)
    fig.legend(*panels[0,0].get_legend_handles_labels(), loc='upper right', bbox_to_anchor=(.974,.955),
               frameon=False, ncol=3, labelcolor=dark, fontsize=11)
    ax = panels[1,0]
    ax.set(xlim=(-.93, 5), ylim=(-.05, 3.85))
    ax.set_xticks([])
    ax.set_yticks([])
    for j in range(5):
        ax.text(j+.5, 3.42, f'CS{j+1}', ha='center', va='center', color=muted, fontsize=11)
    for i, (q, color) in enumerate(zip(SIZES,colors)):
        ax.text(-.12, 2.5-i, f'{q} 单', ha='right', va='center', fontsize=11, color=color)
        for j in range(5):
            ax.add_patch(Rectangle((j+.03,2-i+.05), .94,.9, facecolor=color, alpha=.105))
            ax.text(j+.5, 2.5-i, required[q, f'CS{j+1}']['min_profitable'], ha='center', va='center',
                    fontsize=15, color=dark)
    ax = panels[1,1]
    percents = [100,60,50,25]
    ax.set(ylim=(-.55, 3.65), xlim=(0,1.0))
    ax.set_yticks(range(4), [f'{p}%' for p in percents[::-1]])
    ax.set_xticks([])
    for i, pct in enumerate(percents[::-1]):
        row = data['joint', 50, pool(50, pct)]
        pos = 0.
        for k, col in zip(('transport_per_order', 'box_per_order', 'wash_per_order'), ('#B4502B','#00806D','#587495')):
            value = float(row[k])
            ax.barh(i, value, .59, left=pos, color=col)
            ax.text(pos+value/2, i, f'{value:.2f}', color='white', fontsize=9 if value >= .1 else 8,
                    ha='center', va='center')
            pos += value
        ax.text(pos+.014, i, f'{pos:.3f}', color=dark, va='center', fontsize=11)
    for x, title, color in [(.61,'运费增量','#B4502B'),(.752,'实体箱使用费','#00806D'),(.91,'清洗费','#587495')]:
        fig.text(x,.088,'■ '+title,fontsize=9,ha='center',color=color)
    fig.text(.048, .035, '纸箱运费已达到下界。循环方案取已核验排程中费用最低者。箱池上限向上取整，按实际占用量计费。', fontsize=10, color=muted)
    fig.savefig(folder/'parity.png', dpi=170, facecolor='white')
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    plot(parser.parse_args().folder)
