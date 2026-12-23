"""Visualize the two real vehicle timelines of one fixed-assignment half-stock case."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from .audit_reuse import ledger
from .gap_panel import read, require

KEY = 'strict_CS4_050_R03_25_joint'


def draw(root,path):
    rec = read(root/'forward/routes'/(KEY+'.json'))
    run = rec['result']
    base = rec['prefix']['result']
    j = rec['job']
    require(j['key']==KEY and base['assignment']==run['assignment'] and j['wash_min']==15,KEY)
    names = {f.name for f in font_manager.fontManager.ttflist}
    font = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB','Noto Sans CJK SC',
                            'Heiti TC','Arial Unicode MS') if n in names)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    colors = dict(S03='#295681',S05='#117867')
    gold,ink,muted,rule = '#E6A145','#112F45','#466178','#D6E2EA'
    fig = plt.figure(figsize=(12.4,7.1),facecolor='white')
    ax = fig.add_axes([0,0,1,1])
    ax.set(xlim=(0,1),ylim=(0,1))
    ax.axis('off')

    def text(x,y,s,size=11,color=ink,ha='left',bold=False):
        ax.text(x,y,s,fontsize=size,color=color,ha=ha,va='center',weight='bold' if bold else 'normal')

    def box(x,y,width,h,c):
        ax.add_patch(Rectangle((x,y-h/2),width,h,fc=c,ec='none'))

    def pos(seconds):
        return .143 + .804*(seconds/3600-7)/17

    text(.043,.929,'同一分仓，一级车怎样少跑一趟',21,bold=True)
    text(.044,.86,'普通运力    /    CS4_050_R03    /    50 单，箱池上限 25 箱',11,muted)
    for x,c,name in [(.595,colors['S03'],'S03 仓'),(.714,colors['S05'],'S05 仓'),(.825,gold,'清洗 15 分钟')]:
        box(x,.86,.015,.021,c)
        text(x+.023,.86,name,10,muted)
    ax.plot([.044,.957],[.818,.818],lw=1,color=rule)
    for name,y,r in [('V6',.763,base),('V7',.46,run)]:
        events = ledger(name,j,r)
        text(.044,y,name,15,bold=True)
        text(.142,y,f"{len(events)} 趟一级车     ·     实际箱池 {r['container_pool_size']} 箱     ·     总成本 {r['info']['objective']:.2f} 元",12,bold=True)
        for v in range(2):
            mid = y-.083-.083*v
            text(.044,mid,'一级车 '+str(v+1),11,muted)
            box(.143,mid,.804,.062,'#EFF4F7')
        for tick in (7,10,13,16,19,22,24):
            x = pos(tick*3600)
            ax.plot([x,x],[y-.201,y-.047],color=rule,lw=.7,zorder=0)
            text(x,y-.231,f'{tick:02}:00',9.5,muted,'center')
        for t in events:
            mid = y-.083-.083*t['vehicle']
            a,b,c = map(pos,[t['load'],t['returned'],t['clean_at']])
            site = t['path'][:3]
            require(t['path']==f"{site}d{t['outbound']}|{site}p{t['outbound']}",t)
            box(a,mid,b-a,.062,colors[site])
            box(b,mid,c-b,.062,gold)
            text((a+b)/2,mid,f"{site}  ·  {t['outbound']} 箱",10.7,'white','center',True)
    ax.plot([.044,.957],[.184,.184],lw=1,color=rule)
    text(.044,.128,'14:23:26，第一趟送往 S05 的 9 个箱子清洗完成。加上尚未使用的 6 个箱子，第二趟可以装走 14 箱。',11.2,bold=True)
    text(.044,.069,'色条从装车开始，包含行驶、等候及返库卸箱。黄色段为箱子清洗时间。V7 合并了 S05 的 5 箱与 9 箱两趟任务。',10.3,muted)
    with path.open('xb') as stream:
        fig.savefig(stream,dpi=120,format='png')
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('path',type=Path)
    args = parser.parse_args()
    draw(args.root,args.path)
