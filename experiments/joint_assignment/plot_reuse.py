"""Plot paired cost, distribution of outcomes and the stock effect of dispatch timing."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle
from tools.data.build_jakarta_v2 import rows
from .common import K1,K2
from .plot_phase8_caps import INK, MUTED, TEAL, RUST

BLUE = '#416690'
LINE = '#dee7eb'


def draw(folder):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next(s for s in ('Microsoft YaHei','Noto Sans CJK SC','PingFang SC') if s in fonts)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    fig = plt.figure(figsize=(12,9.3),facecolor='white')
    fig.text(.055,.944,'运力紧张时，重新安排一级补货和清洗复用能省多少？',fontsize=18,weight='bold',color=INK)
    fig.text(.055,.901,'50 单开发集  ·  5 个枢纽  ·  每档 35 对  ·  每种策略 6 秒  ·  种子 42',fontsize=11,color=MUTED)
    fig.text(.055,.846,'联合优化相对先分仓后调度的总成本节省率',fontsize=13.5,weight='bold',color=INK)
    fig.text(.055,.811,'每档先加总两种策略的成本再计算节省率。正值表示联合优化更便宜。',fontsize=10,color=MUTED)
    table = {(r['arm'],r['pct']):r for r in rows(folder/'development/all50/summary.csv')
             if r['group']=='all'}
    caps = ['100','80','60','50','all']
    ax = fig.add_axes([.087,.565,.86,.211])
    for i,(arm,label,color) in enumerate([('v2','同机 V2',BLUE),('v3','协同调度 V3',TEAL)]):
        fig.add_artist(Rectangle((.692+i*.125,.842),.017,.016,transform=fig.transFigure,color=color))
        fig.text(.716+i*.125,.842,label,color=INK,fontsize=10)
        values = [float(table[arm,cap]['pooled_gain_pct']) for cap in caps]
        xs = [x+(i-.5)*.315 for x in range(5)]
        ax.bar(xs,values,width=.28,color=color)
        for x,y in zip(xs,values):
            ax.annotate(f'{y:+.2f}%',(x,y),xytext=(0,4 if y>=0 else -4),textcoords='offset points',
                        ha='center',va='bottom' if y>=0 else 'top',fontsize=10,color=color,weight='bold')
    ax.axhline(0,color='#9aaab2',lw=.9)
    ax.set_xticks(range(5),[c+'% 箱池' for c in caps[:-1]]+['四档合计'])
    ax.margins(y=.20,x=.04)
    ax.yaxis.set_major_formatter('{x:g}%')
    style(ax)
    v = table['v3','all']
    delta = float(v['previous_cost'])-float(v['candidate_cost'])
    cells = [('一级运输',float(v['e1_km_gain'])*K1),('二级运输',float(v['e2_km_gain'])*K2),
             ('包装',float(v['packaging_gain'])),('净节省',delta)]
    fig.text(.055,.485,'V3 四档合计成本差额',fontsize=12.7,weight='bold',color=INK)
    fig.text(.286,.486,'先分仓减联合方案，单位为元。负值表示这项费用增加。',fontsize=10,color=MUTED)
    for i,(label,x) in enumerate(cells):
        left = .055+i*.226
        fig.add_artist(Rectangle((left,.401),.211,.059,transform=fig.transFigure,color='#eff4f6'))
        fig.text(left+.012,.424,label,fontsize=10,color=INK)
        fig.text(left+.197,.421,f'{x:+,.2f}',fontsize=11.8,ha='right',weight='bold',color=RUST if x<0 else TEAL)
    fig.text(.055,.34,'同一条路线，延后装车如何影响用箱峰值',fontsize=13.5,weight='bold',color=INK)
    fig.text(.055,.304,'CS2 的 R01 满额联合方案。固定旧版车辆、分仓与送取顺序，仅重排时刻。占用量包括清洗中的箱子。',fontsize=10,color=MUTED)
    events = [r for r in rows(folder/'diagnosis/trucks.csv') if r['key']=='tight_CS2_050_R01_50_joint']
    ax = fig.add_axes([.087,.095,.86,.176])
    for arm,color,name in [('archive',RUST,'原排程'),('fixed_routes',TEAL,'等待洗净')]:
        curve = {}
        for r in events:
            if r['arm']==arm:
                for key,n,sign in [('load','outbound',1),('clean_at','empties',-1)]:
                    if r[key]:
                        t = int(r[key])/3600
                        curve[t] = curve.get(t,0)+sign*int(r[n])
        x,y = [6.8],[0]
        for t,delta in sorted(curve.items()):
            x.append(t)
            y.append(y[-1]+delta)
        ax.step(x+[24.5],y+[0],where='post',lw=2.0,color=color,label=f'{name}峰值 {max(y)} 只')
        ax.scatter(x[1:],y[1:],s=18,color=color)
    ax.set_xlim(6.8,24.5)
    ax.set_ylim(-1,36)
    ax.set_xticks([7,10,13,16,19,22,24],[f'{h:02d}:00' for h in (7,10,13,16,19,22,24)])
    ax.set_yticks([0,10,20,30],['0','10','20','30 只'])
    style(ax)
    ax.legend(loc='upper left',ncol=2,frameon=False,labelcolor=INK,fontsize=9.6)
    fig.text(.055,.024,'下图仅用于解释调度机制，未作为限时实验的初解。上图四档重复使用同一批订单，不能视为 140 个独立算例。',color=MUTED,fontsize=9.6)
    return fig


def style(ax):
    ax.set_axisbelow(True)
    ax.grid(axis='y',color=LINE,lw=.7)
    ax.tick_params(length=0,colors=MUTED,pad=6,labelsize=9.5)
    ax.spines[:].set_visible(False)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    fig = draw(args.folder)
    with (args.folder/'reuse.png').open('xb') as f:
        fig.savefig(f,format='png',dpi=138)
    plt.close(fig)
