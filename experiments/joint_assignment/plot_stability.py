"""Show paired stability separately from the level of the objective."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from tools.data.build_jakarta_v2 import rows
from .plot_phase8_caps import INK, MUTED, TEAL, RUST


def draw(folder):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next(s for s in ('Microsoft YaHei','Noto Sans CJK SC','PingFang SC') if s in fonts)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    folder = Path(folder)
    stats = rows(folder/'results/stability.csv')
    data = rows(folder/'results/repeats.csv')
    fig = plt.figure(figsize=(12,7.6),facecolor='white')
    def label(x,y,message,size=11,color=INK,bold=False):
        fig.text(x,y,message,fontsize=size,color=color,weight='bold' if bold else 'normal')
    label(.055,.918,'相同种子与预算下，两次求解有多大差异？',19,bold=True)
    label(.055,.864,'35 个紧张运力开发例   /   50 单   /   4 档箱池   /   每次 6 秒   /   种子 42',11,MUTED)
    for i,(policy,title) in enumerate([('sequential','先按运费分仓后调度'),('joint','联合优化')]):
        x = .055+.482*i
        label(x,.776,title,15,bold=True)
        label(x,.72,'版本           同一初解        终值平均绝对差        95% 分位',10,MUTED)
        ax = fig.add_axes([x+.044,.207,.365,.324])
        for j,(method,c) in enumerate([('v3b',RUST),('v4',TEAL)]):
            d = next(r for r in stats if r['method']==method and r['policy']==policy and r['pct']=='all')
            y = .662-j*.053
            for offset,s in zip((0,.085,.216,.338),(method.upper().replace('B','b'),
                           d['same_initial']+' / '+d['n'],f"{float(d['mae']):.3f} 元",f"{float(d['p95']):.3f} 元")):
                label(x+offset,y,s,11,c,True)
            values = sorted(float(r['abs_delta']) for r in data if r['policy']==policy and
                            r['method']==method and r['both_feasible']=='1')
            ax.step([0]+[100*(k+1)/len(values) for k in range(len(values))],
                    [values[0]]+values,where='pre',lw=2.2,color=c)
        ax.spines[:].set_visible(False)
        ax.set_xlim(0,100)
        ax.set_ylim(bottom=0)
        ax.set_xticks([0,20,40,60,80,100],[str(n)+'%' for n in range(0,101,20)])
        ax.grid(axis='y',color='#dfe8eb')
        ax.set_axisbelow(True)
        ax.tick_params(length=0,colors=MUTED,pad=6)
        ax.set_xlabel('按终值绝对差从小到大排列的任务分位',color=MUTED,labelpad=8)
        ax.text(0,1.06,'两次总成本绝对差（元）',transform=ax.transAxes,fontsize=10,color=MUTED)
    top = max(ax.get_ylim()[1] for ax in fig.axes)
    for ax in fig.axes:
        ax.set_ylim(0,top)
    label(.055,.062,'同一初解要求两次均有初解，且分仓与两级时刻表相同。终值按两次均可行的任务计算，曲线越低表示波动越小。',10,MUTED)
    with (folder/'stability.png').open('xb') as stream:
        fig.savefig(stream,format='png',dpi=155)
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    draw(parser.parse_args().folder)
