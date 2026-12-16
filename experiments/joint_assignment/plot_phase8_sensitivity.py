"""Figures from the original matched results. Separate from the shared timetable supplement."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle
from tools.data.build_jakarta_v2 import rows
from .plot_phase8_caps import INK, MUTED, TEAL, RUST

BLUE = '#305c85'
GREY = '#d8e3e9'


def table(folder):
    return {(r['scenario'],r['pct'],r['value']):r for r in rows(folder/'results/summary.csv')
            if r['reference']=='sequential' and r['group'] in ('all','orders')}


def grid(folder):
    data = table(folder)
    fig = plt.figure(figsize=(11.6,7.6),facecolor='white')
    ax = fig.add_axes([0,0,1,1],xlim=(0,11.6),ylim=(0,7.6))
    ax.axis('off')

    def label(x,y,s,size=10,color=INK,bold=False,ha='left'):
        ax.text(x,y,s,color=color,ha=ha,va='center',fontsize=size,fontweight='bold' if bold else 'normal')

    label(.36,7.19,'清洗时长和运输费率如何影响联合优化的节省率',18,bold=True)
    label(.36,6.75,'对照为先按运费分仓再调度。每格使用同一批订单，以先分仓合计成本为分母。',11,MUTED)
    x0, width = 2.04, 1.13
    levels = [('wash0','0 分钟'),('base','15 分钟 · 基准'),('wash30','30 分钟'),('wash60','60 分钟'),
              ('ratio1','1 : 1'),('ratio2','2 : 1'),('base','3.42 : 1 · 基准'),('ratio5','5 : 1'),
              ('repeat','基准独立复跑')]
    label(.36,6.2,'清洗时长',11,bold=True)
    label(.36,3.73,'一级 / 二级运价',11,bold=True)
    for b,pct in enumerate(('60','50')):
        start = x0+b*(width*4+.2)
        label(start+width*2,6.2,f'箱池上限 {pct}%',12,BLUE,True,'center')
        for n,key in enumerate(('all','7','20','50')):
            x = start+width*(n+.5)
            label(x,5.84,'全部' if not n else key+' 单',10,MUTED,True,'center')
            for i,(level,title) in enumerate(levels):
                y = 5.45-i*.43-(.68 if i>=4 else 0)-(.14 if i==8 else 0)
                if b==n==0:
                    label(.36,y,title,10.5,BLUE if level=='base' else INK,level=='base')
                entry = data[level,pct,key]
                raw = entry['pooled_gain_pct']
                v = float(raw) if raw else 0.
                ink = TEAL if v>=.005 else RUST if v<=-.005 else MUTED
                text = '无共同解' if not raw else '0.00%' if abs(v)<.005 else f'{v:+.2f}%'
                fill, alpha = ('#f0f3f6',1.) if ink==MUTED else (ink,min(.26,.055+.009*abs(v)))
                ax.add_patch(Rectangle((x-width/2+.022,y-.195),width-.044,.39,facecolor=fill,lw=0,alpha=alpha))
                label(x,y,text,10.4,ink,n==0,'center')
    label(.36,.86,'正值为节省',10,TEAL,True)
    label(1.65,.86,'负值为成本上升',10,RUST,True)
    label(3.52,.86,'二级运价固定为 0.19288 元/公里。改变清洗时长时，单次清洗费保持 0.10 元。',9.8,MUTED)
    label(.36,.42,'每档 15 例，每规模 5 例。两组基准共用原始结果，独立复跑只用于衡量限时波动。每策略 6 秒，种子 42。',10,MUTED)
    return fig


def location(folder):
    data = table(folder)
    ops = {(r['scenario'],r['pct'],r['policy']):r for r in rows(folder/'results/operations.csv') if r['group']=='all'}
    fig = plt.figure(figsize=(11.6,6.35),facecolor='white')
    def label(x,y,s,size=10,c=INK,bold=False):
        fig.text(x,y,s,fontsize=size,color=c,fontweight='bold' if bold else 'normal')
    label(.04,.909,'保留车队、迁移同址站后，成本和节省率如何变化',18,bold=True)
    label(.04,.839,'五个枢纽各移动一处前置仓。每站保留 4 辆二级车，重新计算距离、行驶时间与最近仓。',11,MUTED)
    caps = ('100','80','60','50')
    names = [('base','同址',BLUE),('relocate','移仓',TEAL)]
    for i in range(2):
        ax = fig.add_axes([.069+i*.48,.218,.402,.46])
        label(.048+i*.48,.752,('联合优化平均成本（元/期）','联合相对先分仓节省率（%）')[i],12,bold=True)
        for j,(level,name,color) in enumerate(names):
            values = [float(ops[level,pct,'joint']['mean_objective'] if not i else
                            data[level,pct,'all']['pooled_gain_pct']) for pct in caps]
            bars=ax.bar([k+(j-.5)*.375 for k in range(4)],values,width=.344,color=color,label=name)
            ax.bar_label(bars,fmt='%.2f',padding=3,fontsize=9,color=color)
        ax.margins(y=.24)
        ax.axhline(0,color=MUTED,lw=.7)
        ax.set_xticks(range(4),[pct+'%' for pct in caps])
        ax.tick_params(axis='both',labelsize=10,colors=MUTED,length=0,pad=6)
        ax.set_axisbelow(True)
        ax.grid(axis='y',lw=.6,color=GREY)
        for side in ax.spines.values():
            side.set_visible(False)
        ax.legend(ncol=2,frameon=False,loc='upper center',bbox_to_anchor=(.5,1.13),fontsize=10)
    label(.04,.091,'横轴为箱池上限。两图每档均比较 15 个开发算例。右图负值代表联合方案在规定预算中更贵。',10,MUTED)
    label(.04,.036,'每个策略限时 6 秒，种子 42。移仓仅使用设施坐标选点，未验证实际道路和场地。',10,MUTED)
    return fig


def draw(folder,dest):
    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((n for n in ('Microsoft YaHei','Noto Sans CJK SC','Source Han Sans SC','PingFang SC')
                 if n in installed),None)
    if not font:
        raise ValueError('Install a Chinese font')
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    dest.mkdir(parents=True,exist_ok=False)
    for k,f in [('sensitivity',grid), ('relocation',location)]:
        fig = f(folder)
        fig.savefig(dest/(k+'.png'),dpi=155)
        plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('dest',type=Path)
    args = parser.parse_args()
    draw(args.folder,args.dest)
