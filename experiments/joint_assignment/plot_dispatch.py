"""Compare four complete panels without selecting the best solver for each case."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle
from tools.data.build_jakarta_v2 import rows
from .plot_phase8_caps import INK, MUTED, TEAL, RUST
from .common import K1,K2

BLUE = '#376599'
GREY = '#808d98'
LIGHT = '#e1e9ec'


def draw(folder):
    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next(f for f in ('Microsoft YaHei','Noto Sans CJK SC','PingFang SC') if f in installed)
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    table = {(r['arm'],r['pct']):r for r in rows(folder/'results/summary.csv')
             if r['scenario']=='tight' and r['group']=='all'}
    fig = plt.figure(figsize=(12,8.6),facecolor='white')
    fig.text(.052,.932,'紧张运力下，联合优化与先分仓后调度的成本差异',fontsize=18,weight='bold',color=INK)
    fig.text(.052,.885,'两种策略使用相同总预算。箱池按总箱次设上限，每档 15 对开发算例。正值表示联合优化更便宜。',fontsize=11,color=MUTED)
    arms = [('archive','旧版存档',GREY),('repeat','旧版同机复跑',BLUE),('v2','新版路径与补货',TEAL),
            ('sync','补充实验 · 等待洗净',RUST)]
    caps = ('100','80','60','50')
    ax = fig.add_axes([.085,.478,.88,.296])
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0,pad=7,labelsize=10,colors=MUTED)
    ax.set_xticks(range(4),[x+'%' for x in caps])
    ax.grid(axis='y',c=LIGHT,linewidth=.7)
    ax.set_axisbelow(True)
    ax.axhline(0,c=MUTED,lw=.9)
    ax.set_ylabel('合计节省率（%）',fontsize=10.5,color=MUTED)
    for i,(arm,name,color) in enumerate(arms):
        fig.add_artist(Rectangle((.095+i*.219,.82),.016,.017,transform=fig.transFigure,color=color))
        fig.text(.117+i*.219,.819,name,fontsize=10.5,color=INK)
        vals = [float(table[arm,p]['pooled_gain_pct']) for p in caps]
        xs = [x+(i-1.5)*.196 for x in range(4)]
        ax.bar(xs,vals,width=.171,color=color)
        for x,y in zip(xs,vals):
            ax.text(x,y+(.19 if y>=0 else -.19),f'{y:.2f}',ha='center',
                    va='bottom' if y>=0 else 'top',fontsize=9,color=INK)
    ax.margins(y=.18,x=.032)
    fig.text(.052,.388,'60 组配对的金额分解',fontsize=13.5,weight='bold',color=INK)
    fig.text(.29,.39,'先分仓成本减联合方案成本，单位为元。不同箱池档位重复使用同一组订单。',fontsize=9.7,color=MUTED)
    area = fig.add_axes([.051,.099,.90,.257],xlim=(0,1),ylim=(0,5))
    area.axis('off')
    labels = [['版本','一级运费差','二级运费差','包装费差','总差额','胜 / 平 / 负']]
    for arm,name,_ in arms:
        r = table[arm,'all']
        vals = [float(r['e1_km_gain'])*K1,float(r['e2_km_gain'])*K2,
                float(r['packaging_gain']),float(r['previous_cost'])-float(r['candidate_cost'])]
        labels.append([name,*[f'{x:+.2f}' for x in vals],f"{r['wins']} / {r['ties']} / {r['losses']}"])
    for j,line in enumerate(labels):
        if j%2==0:
            area.add_patch(Rectangle((0,4-j),1,1,color='#eff4f6'))
        for i,(x,word) in enumerate(zip([.018,.283,.452,.606,.752,.91],line)):
            color = INK if not j or i in (0,5) else RUST if word.startswith('-') else TEAL
            area.text(x,4.5-j,word,ha='center' if i else 'left',va='center',fontsize=10.7,
                      color=color,weight='bold' if not j or i==4 else 'normal')
    fig.text(.052,.042,'每次 6 秒、种子 42。旧版同机复跑用于观察限时波动，补充实验在整组上独立重跑，各版本分别报告。',fontsize=10,color=MUTED)
    return fig


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    fig = draw(args.folder)
    with (args.folder/'tight.png').open('xb') as f:
        fig.savefig(f,format='png',dpi=135)
    plt.close(fig)
