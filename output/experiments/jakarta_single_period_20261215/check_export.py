from common_case import *
import re
def rows(p):
    with p.open(encoding='utf-8-sig',newline='') as src:
        return list(csv.DictReader(src))
def eq(a,b):
    assert abs(float(a)-float(b))<1.e-6,(a,b)
doc=(here/'单期成本与节省报告.md').read_text(encoding='utf-8')
links=re.findall(r'\]\(([^)]+)\)',doc)
assert all((here/p).is_file() for p in links) and len(links)==10
D,A,R,P,S=[rows(here/path) for path in ('15例成本与节省明细.csv','分规模汇总.csv','60次Gurobi限时记录.csv','60组分项费用与核验.csv','模型6不复用补充对照.csv')]
assert [len(x) for x in (D,A,R,P,S)]==[15,8,60,60,15]
assert len({(r['算例'],r['方案']) for r in R})==60
assert sum(r['获得可行解']=='是' for r in R)==read(here/'replay.json')['count']['native']
for r in R:
    trial=read(here/r['原始记录'])
    assert (r['获得可行解']=='是') == trial['valid']
    assert (r['求解器报告最优']=='是') == bool(trial['result']['info'].get('proven_optimal'))
    assert r['终止状态']==trial['result']['info']['status']
    if r['获得可行解']=='否':assert r['原始可行成本_元']==r['原始GAP_%']==''
    else:assert float(r['原始可行成本_元'])+1e-6>=float(r['最终入选成本_元'])
for p in P:
    r=read(here/p['方案文件'])
    eq(p['单期成本_元'],r['result']['cost']['total'])
    eq(p['单期成本_元'],sum(float(p[t]) for t in ('一级运输费_元','二级运输费_元','清洗费_元','纸箱采购或循环箱使用费_元')))
    eq(p['运输费_元'],.6592*float(p['一级_公里'])+.19288*float(p['二级_公里']))
    eq(p['清洗费_元'],.1*int(p['清洗箱次']))
    if p['方案'].startswith('M1'):eq(p['纸箱采购或循环箱使用费_元'],3.1*int(p['订单数']))
    else:eq(p['纸箱采购或循环箱使用费_元'],.28*int(p['循环箱占用_只']))
for d in D:
    for m in ('M5','M6'):
        pay=float(d[m+'_元'])
        eq(float(d[m+'使用费节省_元'])+float(d[m+'运费节省_元']),d[m+'较M3节省_元'])
        for symbol,ref in [('纸箱','纸箱M1_元'),('M3','不复用M3_元')]:
            base=float(d[ref])
            eq(d[m+'较'+symbol+'节省_元'],base-pay)
            eq(d[m+'较'+symbol+'节省率_%'],100*(base-pay)/base)
for a in A:
    group=[d for d in D if a['规模'].startswith('全部') or d['订单数']+'单'==a['规模']]
    def val(f):return sum(float(d[f]) for d in group)
    amt=val(a['方案']+'_元')
    eq(amt,a['方案合计_元'])
    eq(a['例均方案成本_元'],amt/len(group))
    eq(a['实体箱合计_只期'],val(a['方案']+'实体箱_只'))
    for key,ref in [('纸箱','纸箱M1_元'),('不复用','不复用M3_元')]:
        eq(a['较'+key+'合计节省_元'],val(ref)-amt)
        eq(a['较'+key+'汇总节省率_%'],100*(1-amt/val(ref)))
for s in S:
    assert (here/s['对照文件']).is_file()
    eq(float(s['M3_元'])-float(s['M6允许复用_元']), float(s['M3减M6不复用_元'])+float(s['M6不复用减M6允许复用_元']))
ids={k:{r['node_id'] for r in rows(new/cases[k]['file']) if r['node_type']=='c'} for k in keys}
for h in range(1,6):assert ids[f'CS{h}_007']<ids[f'CS{h}_020']<ids[f'CS{h}_050']
assert sum(map(len,ids.values()))==385 and len(set.union(*ids.values()))==250
print('OK. 15/15 customer sets, 60/60 cost & route records, 60/60 solver records, 15/15 controls, 8/8 summary rows, 10/10 report links.')
