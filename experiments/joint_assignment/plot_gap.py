"""Plot the fixed cohort, retaining the original and matched reference labels."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows


def draw(root,full,path):
    names = {f.name for f in font_manager.fontManager.ttflist}
    font = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB','Noto Sans CJK SC',
                            'Heiti TC','Arial Unicode MS') if n in names)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    data = rows(root/'audit/groups.csv')+rows(full/'audit/combined_groups.csv')
    table = {(r['comparison'],r['pct'],r.get('gate','')):r for r in data
             if r['scope']=='focus' and not r['scenario']}
    ink,muted,rule = '#15374B','#50687A','#D6E2E7'
    teal,orange,grey = '#08796D','#B64A1A','#97ABB8'
    fig = plt.figure(figsize=(12.5,7.3),facecolor='white')
    ax = fig.add_axes([0,0,1,1])
    ax.set(xlim=(0,1),ylim=(0,1))
    ax.axis('off')

    def text(x,y,s,size=11,color=ink,align='left',bold=False):
        ax.text(x,y,s,fontsize=size,color=color,ha=align,va='center',weight='bold' if bold else 'normal')

    def box(x,y,width,h,c):
        ax.add_patch(Rectangle((x,y-h/2),width,h,fc=c,ec='none'))

    def line(y):
        ax.plot([.043,.957],[y,y],lw=.9,color=rule)

    text(.042,.936,'联合优化为什么更贵，哪些改动有效',21,bold=True)
    text(.044,.873,'固定追踪 180 组历史负收益算例    /    普通运力 86 组，多箱 94 组    /    50 单，三进程，每次 6 秒',11,muted)
    line(.83)
    text(.043,.78,'V5 在哪里错过了先分仓方案',14,bold=True)
    text(.043,.733,'按历史分仓和路线回放，单位为组',10,muted)
    labels = [('absent','未进入候选集'),('no_topology','未构造出路线'),('screened_out','可行但未入围'),
              ('finalist','入围后未选中'),('same_map','同分仓，调度更贵')]
    for i,(name,label) in enumerate(labels):
        r = table['historical','',name]
        n = int(r['n'])
        y = .672-.061*i
        text(.043,y,label,10.5)
        box(.207,y,n*.00275,.031,orange if name=='screened_out' else '#61849A')
        text(.217+n*.00275,y,str(n),11,bold=True)

    ax.plot([.478,.478],[.393,.797],color=rule,lw=.9)
    text(.513,.78,'同规则下，联合优化比先分仓多花多少',14,bold=True)
    text(.513,.733,'差额合计（元）    橙色为多花，绿色为节省',10,muted)
    for x,label in zip((.557,.679,.798,.917),('箱池上限','V5','V6','分档汇总')):
        text(x,.669,label,10,muted,'center',True)
    for i,cap in enumerate(('100','80','60','50','')):
        y = .611-i*.054
        text(.557,y,cap+'%' if cap else '合计',11,ink,'center',not cap)
        for x,code in zip((.679,.798,.917),('matched','v6','reverse')):
            value = float(table[code,cap,'']['objective_delta'])
            box(x-.053,y,.106,.044,'#FCF1E9' if value>0 else '#E6F5F1')
            text(x,y,f'{value:+.2f}',11,orange if value>0 else teal,'center',not cap)
    line(.348)
    text(.043,.302,'分档汇总后，两次提交顺序下的结果',13,bold=True)
    for x,hue,title in [(.597,teal,'更便宜'),(.739,grey,'持平'),(.855,orange,'更贵')]:
        box(x,.302,.016,.019,hue)
        text(x+.023,.302,title,10,muted)
    for y,arm,label in [(.232,'reverse','逆序'),(.178,'forward','正序')]:
        text(.043,y,label,11)
        x = .113
        for field,hue in zip(('win','tie','loss'),(teal,grey,orange)):
            n = int(table[arm,'',''][field])
            width = .844*n/180
            box(x,y,width,.042,hue)
            text(x+width/2,y,str(n),10,'white','center',True)
            x += width
    text(.043,.107,'分档汇总按箱池上限选方法。满箱池采用单趟补充实验，其余三档沿用 V6。表格使用逆序结果，两轮未择优。',10,muted)
    text(.043,.063,'历史对照使用全取规则。本次先分仓与联合优化均允许整单部分回收。两次联合优化共用本次先分仓对照。',10,muted)
    with path.open('xb') as stream:
        fig.savefig(stream,dpi=130,format='png')
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root','full','path'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    draw(args.root,args.full,args.path)
