"""Cost decomposition for the 23 preselected V4b losses, in yuan per run."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from tools.data.build_jakarta_v2 import rows
from .common import EPS
from .compare_search import require


def draw(main,control):
    font_names = {f.name for f in font_manager.fontManager.ttflist}
    cjk = next(n for n in ('PingFang SC','Microsoft YaHei','Hiragino Sans GB','Noto Sans CJK SC',
                           'Heiti TC','Arial Unicode MS') if n in font_names)
    plt.rcParams.update({'font.family':cjk,'axes.unicode_minus':False})
    data = rows(main/'results/focus.csv')
    lower = {x['joint_key']:x for x in rows(control/'results/focus.csv')}
    require(len(data)==len(lower)==23 and set(lower)=={x['joint_key'] for x in data},'Cohort mismatch')
    ink,muted = '#132C43','#486078'
    fig = plt.figure(figsize=(11.4,10.6),facecolor='white')
    ax = fig.add_axes([0,0,1,1])
    ax.set_axis_off()

    def label(x,y,s,size=10,color=ink,align='left',bold=False):
        ax.text(x,y,s,fontsize=size,color=color,ha=align,va='center',
                fontweight='bold' if bold else 'normal')

    label(.045,.953,'23 组联合优化连续两轮成本较高的算例',19,bold=True)
    label(.045,.913,'每格为两轮的平均成本差（联合优化减先分仓，元）。橙色表示多花，绿色表示节省。',11,muted)
    xs = [.295,.39,.485,.58,.70,.80,.91]
    label(.437,.852,'原 V4b 成本分解',11,align='center',bold=True)
    label(.75,.852,'同机交错复跑',11,align='center',bold=True)
    label(.91,.852,'独立复验',11,align='center',bold=True)
    label(.045,.815,'开发算例',10,muted)
    label(.212,.815,'箱池',10,muted,align='center')
    for x,t in zip(xs,('一级运费','二级运费','包装','总差额','V4b','V5','V5')):
        label(x,.815,t,10,muted,align='center')
    def extra(row,method):
        keys = [method+'_'+str(i)+'_gain' for i in (1,2)]
        return -sum(float(row[k]) for k in keys)/2 if all(row[k] for k in keys) else None
    step = .0295
    previous = ''
    for i,row in enumerate(sorted(data,key=lambda r:(r['case'],-int(r['pct'])))):
        y = .779-i*step
        if previous!=row['case']:
            ax.plot([.045,.96],[y+step/2]*2,color='#BFCED7',linewidth=.8)
            label(.045,y,row['case'].replace('_050_',' / '),10,bold=True)
            previous = row['case']
        label(.212,y,row['pct']+'%',9,muted,align='center')
        amounts = [float(row['archive_mean_'+s]) for s in ('extra_e1','extra_e2','extra_pack','gap_objective')]
        amounts += [extra(row,'v4b'),extra(row,'v5'),extra(lower[row['joint_key']],'v5')]
        for j,(x,v) in enumerate(zip(xs,amounts)):
            color,background,alpha = muted,'#E8EDF1',.47
            if v is not None and abs(v)>EPS:
                color,background = ('#7D370F','#E88C46') if v>0 else ('#065545','#49BEA7')
                alpha = .095+.43*min(abs(v)/6,1)
            ax.add_patch(Rectangle((x-.046,y-step*.46),.092,step*.92,fc=background,alpha=alpha,ec='none'))
            s = '缺解' if v is None else '0.00' if abs(v)<=EPS else f'{v:+.2f}' if abs(v)>=.005 else ('+<0.01' if v>0 else '-<0.01')
            label(x,y,s,9,color,'center',j>=3)
    label(.045,.076,'固定样本来自 10 个 50 单开发例。各列均保留两轮成绩，箱池上限相同。',10,muted)
    label(.045,.048,'同机交错复跑使用 8 个进程。独立复验只运行 V5，使用 3 个进程。各任务种子 42，预算 6 秒。',10,muted)
    ax.set(xlim=(0,1),ylim=(0,1))
    with (main/'focus.png').open('xb') as stream:
        fig.savefig(stream,format='png',dpi=150)
    plt.close(fig)


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('main',type=Path)
    cli.add_argument('control',type=Path)
    args = cli.parse_args()
    draw(args.main,args.control)
