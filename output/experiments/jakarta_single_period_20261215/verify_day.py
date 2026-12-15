from common_case import *
from collections import defaultdict,Counter
prior=here/'earlier'
snapshot=read(here/'audit.json')
def phase(r):
    return any(any(u['kind']=='p' and v['kind']=='d' for u,v in zip(t['events'],t['events'][1:])) for t in r['e1_trips'])
def verify_route(k,m,p,r):
    a=verify(p,m,r)
    assert not phase(r)
    assert r['economic_profile_hash']==profile.hash==p.cost_profile.hash
    comp=r['cost']['components']
    assert all(comp[part]==0 for part in ('e1_work','e2_work','e1_vehicles','e2_vehicles'))
    assert comp.get('container_wear',0)==0
    assert abs(comp.get('cleaning',0)-(p.total*.1 if m!=1 else 0))<1e-7
    if m==1:assert all(e['kind']=='d' for t in r['e1_trips']+r['e2_trips'] for e in t['events'])
    else:
        pending=defaultdict(dict)
        for t in r['e2_trips']:
            for e in t['events']:
                if e['kind']=='p':pending[t['satellite_id']][e['order_id']]=t['return_complete']
        picked=[]
        for t in r['e1_trips']:
            for e in t['events']:
                if e['kind']=='p':picked.append((e['start'],e['site_id'],t.get('batch_id'),e))
        if m==5: cuts={b['id']:b['cutoff'] for b in r['operating_policy']['batches']}
        if m==3:assert len(picked)==len(pending)
        for start,s,b,e in sorted(picked,key=lambda x:x[0]):
            cutoff=cuts[b] if m==5 else start
            assert start>=cutoff
            ids={oid for oid,end in pending[s].items() if end<=cutoff}
            assert len(ids)==e['quantity']>0,(k,m,b,start,cutoff,len(ids),e)
            if m==6: assert ids==set(e['order_ids'])
            for oid in ids:del pending[s][oid]
        assert not any(pending.values())
    return a
def main():
    assert profile.hash==JointCostProfile(read(original/'economic_single_period.json')).hash
    previous=read(prior/'audit.json')
    assert snapshot['profile']==previous['profile']==profile.hash
    d=[];summary=[];count=Counter();status=Counter()
    for k in sorted(keys,key=lambda k:(k[-3:],k)):
        vals=snapshot['group'][k]
        for m in models:
            p,cfg=inst(k,m)
            live,fl=load_routing_case(original/cases[k]['file'],model=m)
            new_p=(no_batch if m==6 else batch)(live,fl)
            assert new_p.cost_profile.hash==profile.hash
            assert tuple(new_p.orders)==tuple(p.orders) and vars(new_p.fleet)==vars(p.fleet)
            assert new_p.operating_policy==p.operating_policy
            v=vals[str(m)]
            raw=read(here/'native'/k/f'M{m}.json')
            assert raw['seed']==42 and raw['seconds']==30
            assert raw['result']['info']['status'] not in ('AUDIT_FAILED','INFEASIBLE')
            if raw['valid']:
                verify_route(k,m,new_p,raw['result']);count['native']+=1
            r=saved(here/'selected'/k/f'M{m}.json',k,m)
            chk=verify_route(k,m,new_p,r)
            assert abs(chk['cost']['total']-v['cost'])<1e-6
            count['final']+=1;count['truck']+=len(r['e1_trips'])
            ntrip=len(r['e1_trips'])
            wait_count=0;longest=0
            for t in r['e1_trips']:
                events=t['events']
                for a,b in zip(events,events[1:]):
                    if (a['kind'],b['kind'])==('d','p') and a['site_id']==b['site_id']:
                        tmin=(b['start']-a['start'])/(60*r.get('time_tick_subdivision',1))-15
                        if tmin>1e-5:
                            wait_count+=1;longest=max(longest,tmin)
            if m!=1:
                d.append({'算例':k,'模型':'M'+str(m),'一级趟数':ntrip,'一级取后再送趟数':0,
                          '同站送完等候回收趟数':wait_count,'同站最长等待_分钟':longest,
                          '一批收齐或按截点或动态收齐':'通过','清洗箱次':new_p.total,
                          '人工费_元':0,'项目默认加载复验':'通过'})
            if m!=6: continue
            ctrl=saved(here/'control'/k/'M6.json',k,6)
            verify_route(k,6,new_p,ctrl)
            count['control']+=1
            assert abs(ctrl['cost']['total']-vals['3']['cost'])<1e-6
            before=read(prior/'selected'/k/'M6.json')['result']
            check=audit6(new_p,copy.deepcopy(before),repeat=False)
            errors={e['code'] for e in check['errors']}
            assert not errors-{'E1_INCOMPLETE_COLLECTION','E1_PHASE_VIOLATION'},errors
            old=previous['group'][k]['6']['cost']
            reason='、'.join(t for code,t in [('E1_PHASE_VIOLATION','同趟取后再送'),('E1_INCOMPLETE_COLLECTION','取箱时未收齐')] if code in errors)
            status[reason or '原方案仍可行']+=1
            summary.append({'算例':k,'模型3成本_元':vals['3']['cost'],'原模型6_元':old,'新模型6_元':v['cost'],
                    '新减旧_元':round(v['cost']-old,8),'上轮方案按新规则复核':reason or '原方案仍可行',
                    '上轮M6箱数':before['container_pool_size'],'本轮M6箱数':r['container_pool_size']})
    table('一级运输与取箱核验.csv',d)
    table('模型6新旧规则对照.csv',summary)
    assert count['final']==60 and count['control']==15
    print(dict(count),dict(status))
    dump(here/'replay.json',dict(count=dict(count),history=dict(status)))
if __name__=='__main__':main()
