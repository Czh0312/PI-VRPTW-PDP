"""Summarise paired one-period validated runs. All ratios use the named baseline."""
from common_case import *
a=read(here/'audit.json')
assert a['profile']==profile.hash
g=a['group']
order=sorted(g,key=lambda k:(g[k]['1']['n'],k))
trials={(t['k'],str(t['m'])):t for t in a['native']}
assert len(trials)==len(a['native'])==60
stats={(s['scope'],s['m']):s for s in a['summaries']}
C={str(n):[k for k in order if g[k]['1']['n']==n] for n in (7,20,50)}
C['all']=order
assert all(len(C[t])==5 for t in ('7','20','50'))
def pct(x,y):return (x-y)*100/x
def f(x,n=2):return f'{0 if abs(x)<1e-7 else x:,.{n}f}'
def yes(z):return '是' if z else '否'
def key(t):return '全部15例' if t=='all' else t+'单'
def col(m):return {'1':'M1 纸箱','3':'M3 期内不复用','5':'M5 优化批次','6':'M6 无批次'}[m]
def source(row):
    return dict(native='Gurobi 原始解',reference='单批构造',split='两批搜索',event='补充调度搜索或方案转换',control='期初一次领箱',refined='补充优化')[row['source']]
def narrow(t,m):return [trials[k,m] for k in C[t]]
def z(x):return 0. if abs(x)<1e-7 else x
def counted(m):return sum(g[k][str(m)]['verified'] for k in order)
def per(t,m):return stats[t,m]

assert all((here/'selected'/k/f'M{m}.json').exists() for k in order for m in models)
assert all((here/'control'/k/'M6.json').exists() for k in order)
rows=[];parts=[];native=[];supp=[]
for k in order:
    r=g[k]
    n=r['1']['n']; A=r['1']['cost'];B=r['3']['cost']
    row={'算例':k,'订单数':n,'纸箱M1_元':A,'不复用M3_元':B,'M3实体箱_只':r['3']['pool']}
    for m in ['5','6']:
        v=r[m];p='M'+m
        row.update({p+'_元':v['cost'],p+'实体箱_只':v['pool'],p+'较M3少用箱_只':n-v['pool'],
                    p+'较纸箱节省_元':A-v['cost'],p+'较纸箱节省率_%':pct(A,v['cost']),
                    p+'较M3节省_元':z(B-v['cost']),p+'较M3节省率_%':z(pct(B,v['cost'])),
                    p+'使用费节省_元':z(r['3']['box']-v['box']),p+'运费节省_元':z(r['3']['travel']-v['travel']),
                    p+'方案来源':source(v),p+'达到下界':yes(v['verified'])})
    row.update({'M6较M5节省_元':z(r['5']['cost']-r['6']['cost']),'M6较M5节省率_%':z(pct(r['5']['cost'],r['6']['cost'])),
                '各循环箱方案清洗费_元':n*0.1})
    rows.append(row)
    for m in ['1','3','5','6']:
        v=r[m];t=trials[k,m];cost=v['cost']
        assert abs(cost-v['box']-v['wash']-v['e1']-v['e2'])<1e-6
        assert abs(v['wash']-(n*.1 if m!='1' else 0))<1e-6
        parts.append({'算例':k,'订单数':n,'方案':col(m),'单期成本_元':cost,'纸箱采购或循环箱使用费_元':v['box'],
         '清洗费_元':v['wash'],'运输费_元':v['travel'],'一级运输费_元':v['e1'],'二级运输费_元':v['e2'],
         '发箱次':n,'循环箱占用_只':v['pool'] if m!='1' else None,'清洗箱次':n if m!='1' else 0,
         '复用箱次':n-v['pool'] if m!='1' else None,'一级_公里':v['dist1'],'二级_公里':v['dist2'],
         '一级趟次':v['trips1'],'二级趟次':v['trips2'],'一级单车最长累计占用_小时':v['maxtruck'],
         '二级单车最长累计占用_小时':v['maxvan'],'一级总车时':v['veh_h1'],'二级总车时':v['veh_h2'],
         'M5批次':v['batch'] if m=='5' else None,'入选来源':source(v),'构造器':v['solver'],'单期核验':'通过',
         '可用下界_元':v['lb'],'达到下界':yes(v['verified']),'可行成本与可用下界相对差_%':100*v['uppergap'],
         '对应原始状态':t['status'],'原始限时解_元':t['cost'],'方案文件':f'selected/{k}/M{m}.json'})
        native.append({'算例':k,'订单数':n,'方案':col(m),'随机种子':42,'求解限时_秒':30,'含建模实耗_秒':t['elapsed'],
            '终止状态':t['status'],'获得可行解':yes(t['ok']),'求解器报告最优':yes(t['opt']),
            '原始可行成本_元':t['cost'],'循环箱占用_只':t['pool'],'原始下界_元':t['lb'],
            '原始GAP_%':100*t['gap'] if t['gap']!=None else None,'最终入选成本_元':cost,
            '最终入选来源':source(v),'原始记录':f'native/{k}/M{m}.json'})
    w=r['0'];v=r['6'];F=w['cost']
    assert w['pool']==n and F>=v['cost']-1e-6 and F<=B+1e-6
    supp.append({'算例':k,'订单数':n,'M3_元':B,'M6期初一次领满且不复用_元':F,
        '不复用对照下界_元':w['lb'],'对照达到下界':yes(abs(F-w['lb'])<1e-5),
        'M6允许复用_元':v['cost'],'M6复用箱次':n-v['pool'],'M3减M6不复用_元':z(B-F),
        'M6不复用减M6允许复用_元':z(F-v['cost']),'M6对照节省率_%':z(pct(F,v['cost'])),
        '使用费节省_元':(n-v['pool'])*.28,'运费节省_元':z(w['travel']-v['travel']),
        '对照文件':f'control/{k}/M6.json'})
table('15例成本与节省明细.csv',rows)
table('60组分项费用与核验.csv',parts)
table('60次Gurobi限时记录.csv',native)
table('模型6不复用补充对照.csv',supp)
agg=[]
for t in C:
    for m in (5,6):
        s=stats[t,m];q=s['count'];u=narrow(t,str(m))
        assert abs(s['cost']-sum(g[k][str(m)]['cost'] for k in C[t]))<1e-6
        assert abs(s['cost']+s['direct']-s['C3'])<1e-6
        assert abs(s['cost']+s['Psave']-s['C1'])<1e-6
        agg.append({'规模':key(t),'算例数':q,'方案':'M'+str(m),'订单出现次数':s['q'],
            '例均纸箱_元':s['C1']/q,'例均不复用_元':s['C3']/q,'例均方案成本_元':s['cost']/q,
            '较纸箱例均节省_元':s['Psave']/q,'较纸箱汇总节省率_%':s['Ppct'],'较纸箱各例节省率均值_%':s['PAmean'],
            '较不复用例均节省_元':s['direct']/q,'较不复用汇总节省率_%':s['Bpct'],'较不复用各例节省率均值_%':s['BAmean'],
            '纸箱合计_元':s['C1'],'不复用合计_元':s['C3'],'方案合计_元':s['cost'],'较纸箱合计节省_元':s['Psave'],
            '较不复用合计节省_元':s['direct'],'实体箱合计_只期':s['pool'],'少占用_只期':s['boxes'],
            '占用降幅_%':100*s['boxes']/s['q'],'使用费合计_元':s['fee'],'清洗费合计_元':s['wash'],
            '运输合计_元':s['transport'],'较不复用省使用费_元':s['material'],'较不复用省运费_元':s['route'],
            '低于纸箱例数':s['paperwin'],'低于不复用例数':s['win'],'持平不复用例数':q-s['win'],
            '原始获解例数':sum(w['ok'] for w in u),'最终达到下界例数':s['proof']})
table('分规模汇总.csv',agg)

L=[]
def say(s=''):L.append(s)
def grid(head,lines):
    say()
    say('| '+' | '.join(head)+' |')
    say('|:---|'+'---:|'*(len(head)-1))
    for line in lines:
        assert len(line)==len(head),line
        say('| '+' | '.join(map(str,line))+' |')
    say()

b5,b6=per('all',5),per('all',6)
large5,large6=per('50',5),per('50',6)
prior=read(here/'earlier'/'audit.json')
old6=next(v for v in prior['summaries'] if v['scope']=='all' and v['m']==6)
replay=read(here/'replay.json')
assert all(abs(g[k]['3']['cost']-g[k]['0']['cost'])<1e-6 for k in order)
def inputs_csv(file):
    with (here/file).open(encoding='utf-8-sig') as h:return list(csv.DictReader(h))
def format_raw(k,m):
    t=trials[k,m]
    return f(t['cost']) if t['ok'] else '未获解'
say('# 雅加达单期成本对比 · 一级车辆同趟先送后取')
say()
say('2026 年 12 月 15 日　｜　CS1–CS5　｜　人民币元　｜　固定月薪，清洗按箱次计')
say()
say(f"**同一批订单使用纸箱与循环箱的成本差距，主要来自包装费。** 即使全天不复用，模型 3 相对纸箱的汇总成本也下降 {f(pct(b5['C1'],b5['C3']))}%。在此基础上，模型 5 和 6 相对模型 3 分别再省 {f(b5['Bpct'])}% 和 {f(b6['Bpct'])}%。")
say()
say('以下金额采用本轮 Gurobi 原始解和单独补充搜索中通过单期审计的最低成本方案。20 单、50 单的模型 5 和 6 均未证明最优，不能据此断言节省空间已经用尽。')
say()
say('## 1　15 例总体表现')
grid(['方案','例均成本','例均较纸箱省','较纸箱节省率','例均较 M3 省','较 M3 节省率','比 M3 便宜'],
    [[col('1'),f(b5['C1']/15),'—','—','—','—','—'],
     [col('3'),f(b5['C3']/15),f((b5['C1']-b5['C3'])/15),f(pct(b5['C1'],b5['C3']))+'%','—','—','—']]+
    [[col(str(b['m'])),f(b['cost']/15),f(b['Psave']/15),f(b['Ppct'])+'%',f(b['direct']/15),f(b['Bpct'])+'%',str(b['win'])+'/15'] for b in (b5,b6)])
say(f"两个模型在 15 例中都比纸箱便宜。与模型 3 持平的情况，模型 5 有 {15-b5['win']} 例，模型 6 有 {15-b6['win']} 例。模型 6 较模型 5 合计少支出 {f(b5['cost']-b6['cost'])} 元，降幅 {f(pct(b5['cost'],b6['cost']))}%。")
say()
say('同一枢纽的 7、20、50 单为嵌套抽样，15 例合计有 385 次订单记录，对应 250 笔不同订单。合计金额仅供配对比较，不能外推为企业一天的账单。节省率用组内节省总额除以对应基准成本总额。结果先计算后舍入，尾差来自显示精度。')
say()
say('## 2　按规模比较')
say()
say('每组 5 个枢纽。金额为该组 5 例合计。')
grid(['规模','模型','方案成本','较纸箱省','较纸箱省幅','较 M3 省','较 M3 省幅','少用箱（只·期）'],
    [[key(t),'M'+str(m),f(s['cost']),f(s['Psave']),f(s['Ppct'])+'%',f(s['direct'],3),f(s['Bpct'])+'%',s['boxes']] for t in ['7','20','50','all'] for m in (5,6) for s in [per(t,m)]])
say('### 五个 50 单算例')
grid(['枢纽','M1 纸箱','M3 不复用','M5','M5 较 M3 省','M5 箱数','M6','M6 较 M3 省','M6 箱数'],
    [[k[:3],f(g[k]['1']['cost']),f(g[k]['3']['cost']),*[x for m in ('5','6') for x in (f(g[k][m]['cost']),f(g[k]['3']['cost']-g[k][m]['cost'],3),g[k][m]['pool'])]] for k in C['50']]+
    [['合计',f(large5['C1']),f(large5['C3']),f(large5['cost']),f(large5['direct'],3),large5['pool'],f(large6['cost']),f(large6['direct'],3),large6['pool']]])
say(f"这 5 例覆盖 250 笔不同订单。模型 3 合计使用 250 只·期。模型 5 少用 {large5['boxes']} 只·期，使用费少 {f(large5['material'])} 元，运费多 {f(-large5['route'],3)} 元。模型 6 少用 {large6['boxes']} 只·期，使用费少 {f(large6['material'])} 元，运费多 {f(-large6['route'],3)} 元。三者每例清洗 50 箱次，费用均为 5 元。")
say()
say('## 3　成本构成与新旧规则的影响')
grid(['15 例累计','箱池（只·期）','采购或箱池费','清洗费','一级运费','二级运费','合计'],
     [[col(m),sum(g[k][m]['pool'] for k in order) if m!='1' else '—',*[f(sum(g[k][m][part] for k in order)) for part in ('box','wash','e1','e2','cost')]] for m in ('1','3','5','6')])
for b in (b5,b6):
    say(f"- 模型 {b['m']} 共少占用 {b['boxes']} 只·期，使用费少 {f(b['material'])} 元，运费{'少' if b['route']>=0 else '多'} {f(abs(b['route']),3)} 元，净省 {f(b['direct'])} 元。")
say()
say(f"上轮模型 6 较 M3 节省 {f(old6['direct'])} 元（{f(old6['Bpct'])}%），本轮节省 {f(b6['direct'])} 元（{f(b6['Bpct'])}%）。用新约束回放上轮路线，有 6 例出现同趟取后再送，集中在 7 单和 20 单。这 6 例本轮合计增加 {f(b6['cost']-old6['cost'])} 元。CS3 的 50 单旧方案在 S09 取箱时遗漏了已经卸回的空箱。本轮调整了取箱分配，成本未变。其余 8 例旧路线仍然符合新约束。")
say()
say('这些差额比较两轮找到的可行方案，受限时求解和补充搜索质量影响。额外构造的 M6 期初一次领齐、期内不再用箱的对照方案在 15 例中逐例与 M3 同价。该对照还限定了领箱时刻。M3、M5 和 M6 的回收时点、趟数与调度自由度仍不同，不能把全部成本差解释为箱池费下降。')
say()
say('## 4　模型和费用口径')
say()
say('- 采用雅加达都市区企业典型日公开数据的配送位置、重量与时窗。统一最近前置仓、车队和直线距离。每单一箱、07:00 可发货、客户至少使用 60 分钟及取箱时间窗为研究假设。金额采用国内价格情景，缺少当地企业实付费用。')
say('- 单期按当天 07:00 至次日 07:00 计算。纸箱模型 1 只送货。模型 3、5、6 的一级车辆每趟可以纯送、纯取、先送后取。开始取箱后要回总仓才能再次配送。车辆允许等候，二级车可交错送取。')
say('- 模型 3 在每个前置仓当期空箱都已卸回后一次取走。模型 5 在每批次按该批截点取走符合条件的空箱。模型 6 在取箱开始时一次取走该站全部未取的已卸回空箱，同时刻卸回的箱子计入当次。回到总仓、完成卸货清洗后才可重新发出。')
say('- 用 Q 表示配送箱次，用 N 表示本期占用的实体箱数。各自的运输费 T 为一级公里数 × 0.6592 加二级公里数 × 0.19288。固定薪酬、自有车辆固定费、等待时间、附加损耗均不计费。启用车辆数、车辆可用性、时间窗和等待占用仍有作业约束。')
say('- 纸箱成本为 3.10Q + T。循环箱成本为 0.28N + 0.10Q + T，使用费按 14 元除以假设寿命 50 个运营期计算。初末库存均为洁净箱，每次使用后清洗一次，清洗 15 分钟，未设置清洗工位容量。期内复用减少 N，清洗次数仍为 Q。')
say()
checks=inputs_csv('一级运输与取箱核验.csv')
ntrips=sum(int(r['一级趟数']) for r in checks)
assert not any(int(r['一级取后再送趟数']) for r in checks)
say(f"入选的 3 个循环箱模型共 {ntrips} 趟一级运输，同趟取后再送 0 次。其中 {sum(int(r['同站送完等候回收趟数']) for r in checks)} 趟有同一前置仓送完后等候取箱的时间，最长 {f(max(float(r['同站最长等待_分钟']) for r in checks)/60)} 小时。统一先送后取并未消除长时间等候。该模型核算车辆占用，不验证个人司机的换班安排。")
say()
say('## 5　原始求解和独立核验')
say()
say('Gurobi 11.0.3，每个算例和模型各一次，随机种子 42，单次限时 30 秒，单次求解单线程。模型 1、3、5 的目标为 cost，模型 6 为 total_cost，均最小化当期总成本。模型 6 与其余模型分组运行，部分时段两组并行。原始求解记录中的实耗还包括建模、提取和核验。')
grid(['模型','7 单获解','20 单获解','50 单获解','合计获解','求解器报告最优','入选解达到可用下界'],
    [[col(m),*[f"{sum(q['ok'] for q in narrow(t,m))}/{len(C[t])}" for t in ('7','20','50','all')],str(sum(q['opt'] for q in narrow('all',m)))+'/15',str(counted(m))+'/15'] for m in ('1','3','5','6')])
say('60 次原始求解中 39 次得到通过核验的可行解，29 次报告最优。其余 21 次在限时内未获解，原始金额与 GAP 留空。所有 20 单的模型 5、6 都需要补充搜索。50 单的模型 5、6 在 30 秒内获得的原始解均高于相应的 M3 基准。不得将前文节省率作为纯 Gurobi 限时成绩。')
say()
grid(['50 单','M5 限时','M5 入选','M5 下界','M6 限时','M6 入选','M6 下界'],
    [[k[:3],*[x for m in ('5','6') for x in (format_raw(k,m),f(g[k][m]['cost']),f(g[k][m]['lb']))]] for k in C['50']])
say('纸箱与不复用基准分别用一级最短闭合路径、至多两条开放路径覆盖往返下界，配合二级单点与两点配送最短覆盖，再构造满足时窗和容量的路线。两种基准各 15 例均有可行解达到独立下界。CS5 的 50 单 M3 原始求解未获解，报告下界比独立核验的可行成本高约 0.0000415 元。原始数值保留在限时记录中，汇总采用与可行成本吻合的独立下界。')
say()
say('模型 5 补充比较单批、两批和多批排程。模型 6 重新检查满足新规则的候选路线、首末趟装运和动态回收。独立下界考虑不同时刻必须覆盖的站点、二级最低配送里程和最低占箱量，再与可用的原始下界比较。入选费用与下界之差只用于标识剩余不确定性。')
say()
say('所有入选方案使用项目默认入口重新加载，复核了 15 份原始订单、费率、模型目标、逐趟里程、时窗、车辆、库存、取箱集合及资金构成。核验覆盖 60 份入选方案、39 份原始可行解和 15 份补充对照。单种子实验不检验多种子稳定性。')
say()
say('## 6　对应文件')
say()
for label,filename in [
    ('15 例成本、节省金额和箱数','15例成本与节省明细.csv'),('分规模金额和比例','分规模汇总.csv'),
    ('60 份入选方案的分项费用及下界','60组分项费用与核验.csv'),('60 次原始求解记录','60次Gurobi限时记录.csv'),
    ('一级车辆的送取顺序、等待时长及回收核验','一级运输与取箱核验.csv'),('模型 6 新旧方案逐例对照','模型6新旧规则对照.csv'),
    ('模型 6 期初一次领齐对照','模型6不复用补充对照.csv'),('本次单期费率','../../../data/jakarta/economic_single_period.json'),
    ('每份方案的核算数据','audit.json'),('历史与现行规则复核','replay.json')]:
    assert (here/filename).is_file()
    say(f'- [{label}]({filename})')
say()
say('原始输出保存在 native，补充方案分别位于 reference、split、event、control，入选路线保存在 selected。可从项目根目录用项目启动器依次执行 audit.py、verify_day.py 和 report.py，利用已有求解记录复核结果。')
(here/'单期成本与节省报告.md').write_text('\n'.join(L)+'\n',encoding='utf-8')
print('verified',len(rows),len(parts),len(native),len(agg))
