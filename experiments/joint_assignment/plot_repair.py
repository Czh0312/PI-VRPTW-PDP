"""Plot actual truck occupations and clean inventory for the largest V8 regression."""
import argparse
from collections import Counter
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from .audit_gap import ledger
from .gap_panel import read, require, route
from .plot_vans import clock
from .run_repair import V8

KEY = 'mixed_CS3_050_R03_30_joint'


def draw(root,path):
    j = next(j for j in read(root/'plan.json')['tasks'] if j['key']==KEY)
    old,new = [read(route(folder,'forward',j))['result'] for folder in (V8,root)]
    first,last = ledger('v8',j,old),ledger('v9',j,new)
    turn, = [r for r in last if r['path']=='S07d13|S07p13']
    tick = turn['clean_at']
    late = [r for r in last if r['load']==tick]
    require(len(first)==6 and len(last)==5 and len(late)==2 and sum(r['outbound'] for r in late)==19,KEY)
    names = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB',
                                                 'Noto Sans CJK SC','Heiti TC','Arial Unicode MS') if n in names)
    ink,muted,blue,green,gold = '#172E3B','#496476','#335E8B','#077566','#E8AF47'
    fig = plt.figure(figsize=(13.6,8.2),facecolor='white')
    def text(x,y,label,size,color=ink,bold=False,**opts):
        fig.text(x,y,label,fontsize=size,color=color,weight='bold' if bold else 'regular',va='center',**opts)

    text(.047,.937,'多用 2 个周转箱，一级车少跑 1 趟',23,bold=True)
    text(.047,.879,'多箱 CS3_050_R03   /   50 单，60 箱   /   箱池上限 30 箱   /   两辆一级车',12,muted)
    saving = old['info']['objective']-new['info']['objective']
    text(.952,.935,f'合计节省 {saving:.3f} 元',20,green,True,ha='right')
    a,b = (r['cost_components'] for r in (old,new))
    text(.952,.879,f"一级省 {a['e1_distance']-b['e1_distance']:.3f}    二级省 {a['e2_distance']-b['e2_distance']:.3f}    箱池多花 0.560",12,green,ha='right')
    start,end = 7,24.5
    def axes(bottom,height):
        ax = fig.add_axes([.127,bottom,.824,height])
        ax.set_xlim(start,end)
        ticks = [7,9,11,13,15,17,19,21,23,24]
        ax.set_xticks(ticks,[f'{h:02d}:00' for h in ticks])
        ax.tick_params(axis='both',colors=muted,length=0,pad=6,labelsize=10)
        ax.grid(axis='x',color='#E4EBEF',linewidth=.8)
        ax.set_axisbelow(True)
        for spine in ax.spines.values():
            spine.set_visible(False)
        return ax

    for y,version,r,logs,color in ((.624,'V8',old,first,blue),(.371,'V9',new,last,green)):
        ax = axes(y,.147)
        ax.set_ylim(-.5,1.5)
        ax.set_yticks([1,0],['一级车 1','一级车 2'])
        text(.047,y+.185,f"{version}     {len(logs)} 趟    ·    峰值 {r['container_pool_size']} 箱    ·    {r['info']['objective']:.3f} 元",14,color,True)
        if version=='V8':
            text(.951,y+.185,'色块表示从装车到回库卸完的时间，金色标出 15 分钟清洗期',11,muted,ha='right')
        else:
            text(.951,y+.185,f'{clock(tick)}    S07 的 13 箱清洗完成，两车同时装走 19 箱',11,green,True,ha='right')
            ax.axvline(tick/3600,color=ink,ls='--',lw=1.3,zorder=4)
        for t in logs:
            lo,hi,clean = [t[k]/3600 for k in ('load','returned','clean_at')]
            v = 1-t['vehicle']
            ax.add_patch(Rectangle((lo,v-.41),hi-lo,.82,facecolor=color))
            ax.add_patch(Rectangle((hi,v-.41),clean-hi,.82,facecolor=gold))
            sites = ' · '.join(dict.fromkeys(s[:3] for s in t['path'].split('|')))
            ax.text((lo+hi)/2,v,f"{sites}     送 {t['outbound']} / 收 {t['empties']}",ha='center',va='center',
                    fontsize=11,color='white',weight='bold')

    text(.047,.296,'仍在周转或清洗的箱数',13,bold=True)
    text(.951,.296,'同一时刻先记洗完入库，再记新装车',11,muted,ha='right')
    ax = axes(.111,.151)
    ax.set_ylim(-1,33)
    ax.set_yticks([0,10,20,30])
    ax.axhline(30,lw=1.,color=muted,ls=':')
    ax.axvline(tick/3600,color=ink,ls='--',lw=1.)
    for version,logs,color,style in [('V8',first,blue,'--'),('V9',last,green,'-')]:
        balance = Counter()
        for t in logs:
            balance[t['load']] += t['outbound']
            balance[t['clean_at']] -= t['empties']
        level,xs,ys = 0,[],[]
        for t,n in sorted(balance.items()):
            level += n
            xs.append(t/3600)
            ys.append(level)
        ax.step(xs+[end],ys+[0],where='post',label=version,color=color,lw=2.3,ls=style)
    ax.legend(loc='lower left',ncol=2,frameon=False,fontsize=11)
    text(.047,.039,'每段标注途经的前置仓及送出、回收的箱数。两版均回收并清洗 60 箱，清洗费均为 6.00 元。',10.5,muted)
    with path.open('xb') as stream:
        fig.savefig(stream,dpi=128,format='png')
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('path',type=Path)
    args = parser.parse_args()
    draw(args.root,args.path)
