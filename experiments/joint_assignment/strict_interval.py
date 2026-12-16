"""Integer overlap and same-site travel certificates for minimum initial stock."""
import argparse
from pathlib import Path

import numpy as np

from models.common.no_batch.bounds import physical_bounds
from .strict_experiment import instance, plan, read, require
from .verify_strict import csv, output_files


def overlaps(spans):
    """Each tuple holds a shortest occupancy at the earliest and latest delivery."""
    a = np.asarray(spans, dtype=np.int64)
    ends = np.unique(a)
    i,j = np.triu_indices(len(ends),1)
    left,right = ends[i],ends[j]
    width = right-left
    # Overlap of a moving interval with a fixed interval is minimized at an endpoint.
    early = np.minimum(right[:,None],a[:,1])-np.maximum(left[:,None],a[:,0])
    late = np.minimum(right[:,None],a[:,3])-np.maximum(left[:,None],a[:,2])
    work = np.maximum(0,np.minimum(early,late))
    total = work.sum(axis=1)
    energy = (total+width-1)//width
    e = energy.argmax()
    # For the k largest forced occupations, each box can host at most floor(width/d)
    # of them where d is the k-th largest overlap. No order is split across boxes.
    work.sort(axis=1)
    sizes = work[:,::-1]
    capacity = width[:,None]//np.maximum(1,sizes)
    k = np.arange(1,len(a)+1)
    bound = np.where(sizes>0, (k+capacity-1)//capacity, 0)
    s,t = np.unravel_index(bound.argmax(),bound.shape)
    return dict(energy_lb=int(energy[e]),start_s=int(left[e]),end_s=int(right[e]),work_s=int(total[e]),
                count_lb=int(bound[s,t]),pack_start_s=int(left[s]),pack_end_s=int(right[s]),
                units=int(t+1),overlap_s=int(sizes[s,t]),per_box=int(capacity[s,t]))


def certificates(p):
    physical = physical_bounds(p)
    for method in ('fixed','joint'):
        spans = []
        for o in p.orders:
            sites = physical['by_site'][o.id]
            options = [sites[o.satellite]] if method=='fixed' else list(sites.values())
            # Do not combine a distant van's distance with a different truck's nearest satellite.
            pre = min(x['issue_to_delivery']+x['transfer_to_customer'] for x in options)
            post = min(x['pickup_to_ready']+x['ready_to_clean'] for x in options)+o.service_time+o.min_use_time
            lo,hi = min(x['delivery_lb'] for x in options),o.delivery_window[1]
            require(lo<=hi and pre>0 and post>0, o.id)
            spans.extend([(lo-pre,lo+post,hi-pre,hi+post)]*o.count)
        yield method,overlaps(spans)


def compute(folder):
    spec = read(folder/'plan.json')
    require(plan(folder,spec['workers'])==spec, 'Changed source')
    data = []
    for job in spec['tasks']:
        if job['scenario']=='strict' and job['policy']=='joint' and job['labels']==[100]:
            p = instance(job).with_options(free_assignment=True)
            for method,cert in certificates(p):
                data.append(dict(case=job['case'],policy=method,**cert))
    require(len(data)==210, 'Missing proof')
    return data


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    result = compute(args.folder)
    output_files(args.folder/'intervals',{'stock.csv':csv(result)},args.check)
    print(len(result),'certificates')
