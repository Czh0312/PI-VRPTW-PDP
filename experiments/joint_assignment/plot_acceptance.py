"""Two original cost comparisons, grouped by scenario, size and stock cap."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows
from .strict_experiment import require


def draw(root):
    names = {f.name for f in font_manager.fontManager.ttflist}
    font = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB','Noto Sans CJK SC',
                            'Heiti TC','Arial Unicode MS') if n in names)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    stats = {(r['scenario'],int(r['orders']),r['pct'],int(r['repeat'])):r
             for r in rows(root/'results/summary.csv')
             if r['control']=='sequential' and r['orders']!='all' and r['scenario']!='all'}
    require(len(stats)==90 and all(r['common']==r['n'] for r in stats.values()),'Incomplete comparisons')
    ink,muted = '#132E43','#475F71'
    fig = plt.figure(figsize=(12,8),facecolor='white')
    ax = fig.add_axes([0,0,1,1])
    ax.set(xlim=(0,1),ylim=(0,1))
    ax.set_axis_off()

    def text(x,y,label,pt=11,color=ink,align='center',bold=False):
        ax.text(x,y,label,fontsize=pt,color=color,ha=align,va='center',
                fontweight='bold' if bold else 'normal')

    text(.04,.945,'第八阶段   /   V5 三进程统一验收',20,align='left',bold=True)
    text(.04,.89,'联合优化相对先分仓的总成本节省率。每格分别列出第一轮、第二轮。绿色表示节省，橙色表示多花。',11,muted,'left')
    text(.04,.82,'开发情景',11,align='left',bold=True)
    text(.192,.82,'规模',11,bold=True)
    centers = (.30,.447,.594,.741,.895)
    for x,t in zip(centers,('100% 箱池','80% 箱池','60% 箱池','50% 箱池','四档合计')):
        text(x,.82,t,11,bold=True)
    for i,(name,title) in enumerate([('strict','普通运力'),('tight','紧张运力'),('mixed','多箱订单')]):
        top = .762-.214*i
        ax.plot([.04,.963],[top+.031]*2,color='#CFDCE3',lw=.85)
        text(.04,top-.067,title,12,align='left',bold=True)
        for j,n in enumerate((7,20,50)):
            y = top-.067*j
            text(.192,y,f'{n} 单')
            for x,pct in zip(centers,('100','80','60','50','all')):
                for rep in (1,2):
                    r = stats[name,n,pct,rep]
                    v = float(r['pooled_gain_pct'])
                    delta = -.033 if rep==1 else .033
                    color,fill = ('#884313','#F59243') if v<0 else ('#095B52','#48C7A5')
                    tie = abs(float(r['total_gain']))<=1e-6
                    ax.add_patch(Rectangle((x+delta-.0325,y-.027),.065,.054,
                        facecolor='#ECEFF1' if tie else fill,alpha=1 if tie else .12+.49*min(abs(v)/8,1),
                        edgecolor='none'))
                    label = '0.00' if tie else f'{v:+.2f}' if abs(v)>=.005 else ('+<.01' if v>0 else '-<.01')
                    text(x+delta,y,label,10,muted if tie else color,bold=pct=='all')
    ax.plot([.04,.963],[.16]*2,color='#CFDCE3',lw=.85)
    text(.04,.113,'单位为 %。每档 35 对，合计 140 对。节省率按先分仓成本之和加权，两轮分别统计。',10,muted,'left')
    text(.04,.067,'普通与紧张运力每单一箱。多箱情景使用普通运力，7、20、50 单分别需要 8、24、60 箱次。',10,muted,'left')
    with (root/'acceptance.png').open('xb') as stream:
        fig.savefig(stream,format='png',dpi=150)
    plt.close(fig)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    draw(cli.parse_args().folder)
