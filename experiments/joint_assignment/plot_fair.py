"""Plot the signed cost accounts of the paired V9 exceptions, with no solver calls."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows
from .common import EPS
from .gap_panel import require


def draw(root,path,arm='forward'):
    losses = [r for r in rows(root/'audit/losses.csv') if r['arm']==arm]
    require(losses,arm)
    n = len(losses)
    matched = sum(int(r['changed_orders'])==0 for r in losses)
    total = sum(float(r['gap']) for r in losses)
    peak = max(float(r['gap']) for r in losses)
    direction = '正序' if arm=='forward' else '逆序'
    names = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams['font.family'] = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB',
                                                 'Noto Sans CJK SC','Heiti TC','Arial Unicode MS') if n in names)
    ink,muted,red,green = '#172F3C','#4F6575','#A4371D','#006358'
    fig = plt.figure(figsize=(13,3.65+.62*n),facecolor='white')
    ax = fig.add_axes([0,0,1,1])
    ax.set_xlim(0,100)
    ax.set_ylim(-2.25,n+3.6)
    ax.axis('off')
    def label(x,y,value,size=12,color=ink,align='left',bold=False):
        ax.text(x,y,value,ha=align,va='center',fontsize=size,color=color,weight='bold' if bold else 'regular')
    def block(x,y,w,h,color):
        ax.add_patch(Rectangle((x,y),w,h,facecolor=color,edgecolor='none'))
    label(4,n+2.76,f'联合优化仍然更贵的 {n} 组算例',21,bold=True)
    label(96,n+2.76,f'合计多花 {total:.3f} 元',18,red,'right',True)
    label(4,n+1.94,f'V9  ·  {direction}  ·  50 单     /     联合优化减去先分仓后调度，单位为元。{matched} 组分仓完全相同。',12,muted)
    for x,name in [(4,'运力与算例'),(23,'箱池'),(32,'改仓单数'),(43,'一级运输'),(55,'二级配送'),(67,'箱池费'),(76,'总差额')]:
        label(x,n+.87,name,11,muted,'left' if x in (4,76) else 'center',True)
    for i,r in enumerate(losses):
        y = n-i-.17
        kind = '普通' if r['scenario']=='strict' else '多箱'
        name = r['case'].replace('_050_',' ')
        if i%2==0:
            block(3,y-.48,94,.96,'#F3F6F7')
        label(4,y,f'{kind}  {name}')
        label(23,y,r['pct']+'%',align='center')
        label(32,y,r['changed_orders'],align='center')
        terms = [float(r[f]) for f in ('e1','e2','pool_cost')]
        gap = float(r['gap'])
        require(abs(sum(terms)-gap)<EPS,r['key'])
        for x,v in zip((43,55,67),terms):
            if abs(v)<EPS:
                label(x,y,'0',12,muted,'center')
            else:
                block(x-5.32,y-.38,10.64,.76,'#FCE5DD' if v>0 else '#D6EFE9')
                label(x,y,f'{v:+.3f}',12,red if v>0 else green,'center')
        block(76,y-.16,12*gap/peak,.32,'#CE5833')
        label(96,y,f'{gap:.3f}',12,ink,'right',True)
    label(4,-.48,'红色表示联合优化多花，绿色表示节省。总差额按未舍入金额计算。',11,muted)
    label(4,-1.35,'箱池列为允许使用的比例。改仓单数按两种方法最终分配到不同前置仓的订单计。各组清洗费相同。',10.7,muted)
    with path.open('xb') as stream:
        fig.savefig(stream,dpi=130,format='png')
    plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('path',type=Path)
    parser.add_argument('--arm',choices=['forward','reverse'],default='forward')
    args = parser.parse_args()
    draw(args.root,args.path,args.arm)
