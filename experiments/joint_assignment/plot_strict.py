"""Chinese figures read only generated coordinates and audited paired tables."""
import argparse
from math import hypot
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

from .plot_phase8_caps import INK, MUTED, TEAL, RUST
from .strict_analysis import DATA, read, rows, require
from .phase8_cap_analysis import summary
from .strict_inputs import location

HAZE, BLUE, GRID = '#edf3f5', '#396b96', '#d7e3e8'


def title(fig, head, sub):
    fig.text(.043,.934,head,fontsize=18,color=INK,weight='bold')
    fig.text(.043,.877,sub,fontsize=10.8,color=MUTED)


def note(fig, body):
    fig.text(.043,.041,body,fontsize=9.8,color=MUTED)


def facilities(folder):
    fig = plt.figure(figsize=(12,7.5),facecolor='white')
    title(fig,'五个枢纽的移仓位置','各图使用相同尺度，总仓位于原点。每个枢纽只移动原先与总仓同址的一座前置仓。')
    panel = read(DATA/'design.json')['locations']
    for i,(hub,site) in enumerate(panel.items()):
        x0 = .045+i%3*.318
        y0 = .489 if i<3 else .092
        ax = fig.add_axes([x0,y0,.27,.325],facecolor='#f6f9fa')
        ax.set(xlim=(-11,12),ylim=(-8.4,9.4),aspect='equal',xticks=[-10,-5,0,5,10],yticks=[-5,0,5])
        ax.spines[:].set_visible(False)
        ax.tick_params(labelsize=8,length=0,pad=3,colors=MUTED)
        ax.grid(color=GRID,linewidth=.5)
        ax.set_axisbelow(True)
        stations = {r['node_id']:location(r) for r in rows(DATA/f"small/{hub}_007_R01.csv")
                    if r['node_type']=='s'}
        new = stations.pop(site['site'])
        a,b = [stations[k] for k in site['between']]
        ax.plot(*zip(a,b),color=BLUE,lw=1.4,alpha=.65)
        ax.plot(*zip((0,0),new),color=RUST,lw=1.7,ls=(0,(2,2)))
        ax.scatter(*zip(*stations.values()),s=40,c=TEAL,edgecolors='white',lw=.7,zorder=4)
        ax.scatter(0,0,s=72,marker='s',c=INK,edgecolors='white',lw=.8,zorder=5)
        ax.scatter(*new,s=71,marker='D',c=RUST,edgecolors='white',lw=.8,zorder=6)
        ax.set_title(hub+'   '+site['site']+'     '+f'{hypot(*new):.3f} km',loc='left',
                     fontsize=11,color=INK,fontweight='bold',pad=5)
    key = fig.add_axes([.676,.092,.285,.325],xlim=(0,1),ylim=(0,1))
    key.axis('off')
    for i,(marker,c,desc) in enumerate([('s',INK,'总仓及移仓前的位置'),('o',TEAL,'未移动的前置仓'),
                                       ('D',RUST,'移仓后的前置仓')]):
        y=.922-i*.165
        key.scatter(.046,y,s=62,marker=marker,c=c)
        key.text(.135,y,desc,va='center',fontsize=10.8,color=INK)
    for i,(color,style,desc) in enumerate([(BLUE,'-','用于计算中点的两座仓'),(RUST,':','移仓后到总仓的距离')]):
        y=.427-i*.165
        key.plot([.006,.092],[y,y],color=color,lw=1.9,ls=style)
        key.text(.135,y,desc,va='center',fontsize=10.8,color=INK)
    key.text(.008,.053,'坐标和距离单位均为千米',fontsize=9.6,color=MUTED)
    note(fig,'位置由原有设施坐标确定。图中距离为平面欧氏距离，移仓位置未经现场核实。')
    return fig


def overview(folder):
    data = {(r['reference'],r['pct']):r for r in rows(folder/'results/network.csv')
            if r['group']=='all' and r['origin']=='colocated'}
    econ = {r['pct']:r for r in rows(folder/'prices/network.csv')
            if r['group']=='all' and r['reference']=='joint'}
    fig = plt.figure(figsize=(12,7.45),facecolor='white')
    title(fig,'取消同址后，联合优化节省了多少','每格比较同一组订单。柱长为相对各自对照方案的合计成本节省率，各图纵轴量程不同。')
    caps = ('100','80','60','50')
    for i,(name,caption,top) in enumerate([('fixed','与固定最近仓相比',65),
                                           ('sequential','与先分仓后调度相比',7),
                                           ('paper','与自由选仓纸箱相比',80)]):
        ax = fig.add_axes([.068+i*.316,.486,.255,.29])
        ax.set_title(caption,loc='left',fontsize=12,color=INK,weight='bold',pad=11)
        ax.set_ylim(0,top)
        ax.spines[:].set_visible(False)
        ax.grid(axis='y',color=GRID,lw=.6)
        ax.set_axisbelow(True)
        ax.set_xticks(range(4),[x+'%' for x in caps])
        ax.tick_params(labelsize=9,length=0,pad=5,colors=MUTED)
        for col in range(2):
            xs = [x+(-.198 if not col else .198) for x in range(4)]
            color = TEAL if col else '#9db0bf'
            vals = [float((econ[p] if i==2 else data[name,p])['strict_pct' if col else 'old_pct']) for p in caps]
            ax.bar(xs,vals,width=.36,color=color)
            for x,y in zip(xs,vals):
                ax.text(x,y+.021*top,f'{y:.2f}' if i==1 else f'{y:.1f}',ha='center',va='bottom',color=INK,fontsize=8)
    for i,(color,desc) in enumerate([('#9db0bf','原始同址'),(TEAL,'严格异址')]):
        fig.add_artist(Rectangle((.38+i*.145,.374),.016,.019,color=color,transform=fig.transFigure))
        fig.text(.403+i*.145,.374,desc,fontsize=10,color=INK)
    ax = fig.add_axes([.044,.09,.91,.238],xlim=(0,1),ylim=(0,1))
    ax.axis('off')
    cols = [.02,.359,.544,.706,.909]
    for j,row in enumerate([['联合优化与先分仓后调度','共同可行','更便宜','持平','更贵']]+
                           [[f'箱池上限   {p}%',r['common'],r['new_wins'],
                             str(int(r['common'])-int(r['new_wins'])-int(r['new_losses'])),r['new_losses']]
                            for p in caps for r in [data['sequential',p]]]):
        if j%2==0:
            ax.add_patch(Rectangle((0,.81-j*.2),1,.19,color=HAZE))
        for i,item in enumerate(row):
            ax.text(cols[i],.90-j*.2,item,va='center',ha='center' if i else 'left',fontsize=10.5,
                    color=(TEAL if i==2 else RUST if i==4 else INK),weight='bold' if not j else 'normal')
    note(fig,'横轴为箱池上限。60% 与 50% 档各有 1 例先分仓后调度未找到解，分仓增益按 104 对计算。其余各组按 105 对计算。')
    return fig


def sensitivity(folder):
    names = [('strict','基准'),('waves','分波释放'),('use','异质用箱'),('medium','中等运力'),
             ('tight','紧张运力'),('mixed','多箱订单'),('stress','组合压力'),
             ('wash0','清洗 0 分钟'),('wash30','清洗 30 分钟'),('wash60','清洗 60 分钟'),
             ('ratio1','运价比 1'),('ratio2','运价比 2'),('ratio5','运价比 5')]
    pairs = [r for r in rows(folder/'results/pairs.csv') if r['case'].endswith('R01')
             and r['reference']=='sequential' and r['pct'] in ('60','50')]
    for r in pairs:
        for k in ('gain','left_cost','right_cost'):
            r[k] = float(r[k]) if r[k] else None
    metrics = {}
    for tag,_ in names:
        for pct in ('60','50'):
            block = [r for r in pairs if r['scenario']==tag and r['pct']==pct]
            require(len(block)==15, (tag,pct))
            metrics[tag,pct] = summary(block)
    scale = max(abs(r['pooled_gain_pct'] or 0.) for r in metrics.values()) or 1.
    fig = plt.figure(figsize=(11.7,8.65),facecolor='white')
    title(fig,'不同运营条件下的联合优化增益','相对先按运费分仓再调度，正值表示联合优化的合计成本更低。每行每档含 15 个 R01 开发算例。')
    ax = fig.add_axes([.037,.1,.932,.742],xlim=(0,1),ylim=(0,14.4))
    ax.axis('off')
    for k,pct in enumerate(('60','50')):
        x0=.18+k*.419
        for x,label in [(x0+.101,'箱池上限 '+pct+'%'),(x0+.259,'共同可行'),(x0+.355,'胜 / 平 / 负')]:
            ax.text(x,13.81,label,ha='center',va='center',fontsize=10.3,weight='bold',color=INK)
        ax.plot([x0+.043]*2,[.05,13.16],color=GRID,lw=.9,zorder=2)
    for i,(name,label) in enumerate(names):
        y=12.61-i
        if i%2==0:
            ax.add_patch(Rectangle((0,y-.476),1,.96,color=HAZE,zorder=1))
        ax.text(.018,y,label,ha='left',va='center',color=INK,fontsize=10.2,weight='bold' if not i else 'normal')
        for k,pct in enumerate(('60','50')):
            x0=.18+k*.419
            r = metrics[name,pct]
            value = r['pooled_gain_pct']
            color = TEAL if (value or 0)>=0 else RUST
            if value is not None:
                span = abs(value)*.105/scale
                ax.add_patch(Rectangle((x0+.043 if value>=0 else x0+.043-span,y-.126),
                                       span,.252,color=color,zorder=4))
            ax.text(x0+.209,y,f'{value:.2f}%' if value is not None else '—',ha='right',va='center',
                    color=color,fontsize=10.3)
            ax.text(x0+.259,y,str(r['common']),ha='center',va='center',color=INK,fontsize=10)
            ax.text(x0+.355,y,f"{r['wins']} / {r['ties']} / {r['losses']}",
                    ha='center',va='center',color=INK,fontsize=10)
    note(fig,'仅用共同可行例计算节省率。不同情景的共同可行数可能不同，逐例匹配后的变化另见 matched.csv。')
    return fig


def draw(folder,dest,picks):
    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((n for n in ('Microsoft YaHei','Noto Sans CJK SC','Source Han Sans SC','PingFang SC')
                 if n in installed),None)
    require(font,'Install a Chinese font')
    plt.rcParams.update({'font.family':font,'axes.unicode_minus':False})
    dest.mkdir(parents=True,exist_ok=True)
    for k,render in [('facilities',facilities),('comparison',overview),('sensitivity',sensitivity)]:
        if picks and k not in picks:
            continue
        fig = render(folder)
        with (dest/(k+'.png')).open('xb') as stream:
            fig.savefig(stream,format='png',dpi=140)
        plt.close(fig)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--only',nargs='+',choices=('facilities','comparison','sensitivity'))
    args = parser.parse_args()
    draw(args.folder,args.dest,args.only)
