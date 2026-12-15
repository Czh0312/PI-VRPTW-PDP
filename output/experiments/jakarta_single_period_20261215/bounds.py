"""No-reissue diagnostic and conservative route-independent lower bounds."""
from events import *
def floor(x):
    # Look at each physical truck's continuous time-ordered walk including
    # depot returns. Any prefix (suffix) visiting marked sites is no shorter
    # than a shortest two-open-path cover (reverse the suffix).
    visits=[]
    for s in x.sites:
        d=x.day
        last=min(o.delivery_window[1]-x.tt[s,o.customer]-d.e2_dispatch_prep_time for o in x.local[s])
        first=max(max(o.pickup_window[0],o.delivery_window[0]+o.service_time+o.min_use_time)+o.service_time+
                  x.tt[o.customer,s]+d.e2_return_unload_time for o in x.local[s])
        visits.append((s,last,first))
    travel_lb=x.hop(x.d,x.all,True)[0]
    crit=None
    for t in sorted({z for s,a,b in visits for z in (a,b)}):
        e=x.mask(s for s,a,b in visits if a<=t)
        l=x.mask(s for s,a,b in visits if b>=t)
        v=x.paths(e)[0]+x.paths(l)[0]
        if v>travel_lb:
            travel_lb=v;crit=t
    # A box assigned to a delivery at t occupies stock at least over [t-pre,t+post).
    # Minimum overlap with interval [a,b) occurs at a time-window endpoint.
    seg=[]
    for o in x.p.orders:
        s=o.satellite
        pre=d.e1_load_time+x.tt[x.d,s]+x.p.service(s)+d.e2_dispatch_prep_time+x.tt[s,o.customer]
        post=2*o.service_time+o.min_use_time+x.tt[o.customer,s]+d.e2_return_unload_time+x.p.service(s)+x.tt[s,x.d]+d.depot_return_unload_time+d.cleaning_duration
        l,u=o.delivery_window
        seg.append((l-pre,l+post,u-pre,u+post))
    assert all(x.tt[i,j]<=x.tt[i,k]+x.tt[k,j] for i,j,k in product(x.net,repeat=3))
    pts=sorted({t for tup in seg for t in tup})
    min_n=1
    def overlap(x1,x2):return max(0,min(b,x2)-max(a,x1))
    for a,b in combinations(pts,2):
        required=sum(min(overlap(f,g),overlap(j,k)) for f,g,j,k in seg)
        min_n=max(min_n,(required+b-a-1)//(b-a))
    f2=sum(x.match(s,x.nloc[s])[0] for s in x.sites)
    return dict(e1_lb=travel_lb*w1,e2_lb=f2*w2,cut_tick=crit,pool_lb=min_n,cost_lb=travel_lb*w1+f2*w2+x.n*c+min_n*h)
def run(k):
    x=Case(k)
    result=floor(x)
    z=next((s for s in x.sites if x.dd[s,x.d]<1e-10),None)
    b=x.nloc[z] if z else 0
    bound=x.n*h+(x.match(z,b)[0]*w2 if z else 0)
    r0=saved(here/'reference'/k/'M6.json',k,6)
    r,num=extra6(x,z,[(0,b,0,bound)],r0)
    assert r['container_pool_size']==x.n
    assert len({t['loading_start'] for t in r['e1_trips']})==1
    verify(x.ps[6],6,r)
    best=saved(here/'event'/k/'M6.json',k,6)
    assert best['cost']['total']+1e-6>=result['cost_lb']
    assert best['container_pool_size']>=result['pool_lb']
    result.update(case=k,unreused6=r['cost']['total'],unreused6_lb=result['cost_lb']+(x.n-result['pool_lb'])*h)
    assert result['unreused6_lb']<=result['unreused6']+1e-6
    dump(here/'control'/k/'M6.json',stamped(k,6,r))
    print(k,round(result['unreused6'],3),round(result['unreused6_lb'],3),result['pool_lb'],round(result['cost_lb'],4),flush=True)
    return result
if __name__=='__main__':
    dump(here/'bounds.json',[run(k) for k in keys])
