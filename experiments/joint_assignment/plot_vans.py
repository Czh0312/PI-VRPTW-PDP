"""Plot actual van departure/return intervals at the same warehouse and assignment."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt

from .audit_vans import partners
from .gap_panel import read, require
from .run_vans import V7

KEY = 'mixed_CS3_050_R02_60_joint'
SITE = 'S02'


def clock(t):
    return f'{t//3600:02}:{t//60%60:02}:{t%60:02}'


def draw(root,path):
    data = [read(d/'forward/routes'/(KEY+'.json')) for d in (V7,root)]
    old,new = (r['result'] for r in data)
    a,b = partners(old),partners(new)
    changed = {k for k in a if a[k]!=b[k]}
    require(len(changed)==4 and old['assignment']==new['assignment'] and
            old['container_pool_size']==new['container_pool_size']==60,KEY)
    names = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB',
                                                 'Noto Sans CJK SC','Heiti TC','Arial Unicode MS') if n in names)
    blue,green,ink,muted = '#205084','#007363','#132e42','#485f71'
    fig = plt.figure(figsize=(12.8,7.6),facecolor='white')
    def text(x,y,label,size,color=ink,bold=False,**opts):
        fig.text(x,y,label,fontsize=size,color=color,weight='bold' if bold else 'regular',va='center',**opts)
    text(.055,.94,'同一前置仓，4 个订单怎样重新配对',22,bold=True)
    text(.055,.885,'多箱 CS3_050_R02   /   S02 仓   /   满箱池 60 箱   /   4 辆二级车，两个版本各 9 趟',12,muted)
    saves = old['info']['objective']-new['info']['objective']
    text(.95,.94,f'节省 {saves:.3f} 元',19,green,True,ha='right')
    text(.95,.885,f'二级里程减少 {saves/data[0]["job"]["e2_rate"]:.3f} km',12,green,ha='right')
    for r,top,label,color in [(old,.81,'V7',blue),(new,.49,'V8',green)]:
        ax = fig.add_axes([.119,top-.234,.83,.195])
        trips = [t for t in r['e2_trips'] if t['satellite_id']==SITE]
        pick, = [(t,e) for t in r['e1_trips'] for e in t['events'] if e['site_id']==SITE and e['kind']=='p']
        truck,stop = pick
        require(len(trips)==9 and stop['start']==max(t['return_complete'] for t in trips),label)
        washed = truck['return_complete']+data[0]['job']['wash_min']*60
        text(.055,top,label,15,color,True)
        text(.119,top,f"一级车 {clock(stop['start'])} 取走 {stop['quantity']} 箱，{clock(washed)} 洗完",12,color,True)
        ax.set_xlim(7,22.15)
        ax.set_ylim(3.46,-.46)
        ax.set_yticks(range(4),[f'车 {v}' for v in range(4)])
        ax.set_xticks(range(7,23,2),[f'{h:02d}:00' for h in range(7,23,2)])
        ax.set_axisbelow(True)
        ax.grid(axis='x',color='#dee6ec',lw=.9)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.tick_params(length=0,pad=6,labelsize=10,colors=muted)
        for t in trips:
            ids = [e['order_id'] for e in t['events'] if e['kind']=='d']
            start,end = t['departure']/3600,t['return_complete']/3600
            v = t['vehicle_id']
            highlight = any(o in changed for o in ids)
            ax.barh(v,end-start,height=.76,left=start,color=color if highlight else '#e8eff4',
                    edgecolor='white',linewidth=.8)
            note = ' + '.join(k.split('_')[-2] for k in ids)
            ax.text((start+end)/2,v,note,ha='center',va='center',color='white' if highlight else muted,
                    fontsize=10.5 if end-start>2.25 else 9,weight='bold' if highlight else 'regular')
        ax.axvline(stop['start']/3600,color=color,ls='--',lw=1.25)
    text(.055,.14,'V8 让 1615 和 1742 同车，1230 和 2033 同车。一级车晚取箱 1 小时 8 分 8 秒，仍能在下一周期前洗完。',12,bold=True)
    text(.055,.08,'色条从二级车出发画到回仓卸完，含途中等待。深色标出重新配对的订单，虚线为一级车开始取箱的时刻。',11,muted)
    with path.open('xb') as stream:
        fig.savefig(stream,dpi=130,format='png')
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('path',type=Path)
    args = parser.parse_args()
    draw(args.root,args.path)
