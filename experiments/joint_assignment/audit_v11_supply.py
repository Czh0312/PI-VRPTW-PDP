"""Independent replay of the expensive proposal generator discarded during V11 design."""
import argparse
from pathlib import Path

from tools.data.build_jakarta_v2 import json_bytes
from . import audit_panel_acceptance as panel, v11_supply
from .audit_gap import check_first, csv
from .audit_stable_freight import seal, timings
from .gap_panel import caps, problem, read, require
from .stable_seed import identity, signature


def report(root, check=False):
    cfg = v11_supply.settings()
    require(read(root/'supply.json') == cfg and len(list(root.glob('*/transport/*.json'))) == 490, root)
    index, rows = {}, []
    for j in cfg['first']:
        p = problem(j)
        q = p.with_options(free_assignment=True, pool_max=p.total, objective='transport')
        row = dict(key=j['key'], orders=j['orders'], scenario=j['scenario'])
        for a in cfg['arms']:
            r, code = check_first(root/a, j, p)
            path = caps.first_path(root/a, j)
            val = r['result']
            info = val['info']
            require(r['job'] == j and r['arm'] == a and val['feasible'] and r['final_id'] == identity(val, q)
                    and info['method'] == val['solver'] == 'panel_freight' and info['partial_collection']
                    and 0 < r['search_seconds'] <= info['runtime'] <= r['wall'], path)
            item = panel.log_record(r, path, cfg, 'freight')
            require(item['sha256'] == code, path)
            index[a, j['key']] = item
            row.update({a+'_'+k: v for k, v in dict(cutoff=int(r['cutoff']), wall=r['wall'],
                        home=signature(val['assignment']), final=r['final_id'],
                        cost=info['objective'], work=signature(info['dispatch'])).items()})
        for k in ('home', 'work', 'cost', 'final'):
            row['same_'+k] = int(row['forward_'+k] == row['reverse_'+k])
        rows.append(row)
    logs = panel.admissions(root, cfg, 'freight', index)
    stats = dict(n=len(index), seconds=timings([r['wall'] for r in index.values()]),
                 late=sum(r['late'] for r in index.values()), cutoff=sum(r['cutoff'] for r in index.values()),
                 peak_load=max(t['peak_load'] for t in logs),
                 **{k: sum(t[k] for t in rows) for k in rows[0] if k.startswith('same_')})
    seal(root, {'pairs.csv': csv(rows), 'admission.csv': csv(logs), 'summary.json': json_bytes(stats)},
         ('audit_v11_supply', 'audit_panel_acceptance', 'audit_stable_freight', 'verify_phase8_caps'), check)
    print(stats)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    report(args.root, args.check)
