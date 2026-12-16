"""Second backend for Jakarta subproblems that do not attain the distance bound."""
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from models.routing.model_6.exact import solve_exact
from .bounds import floor
from .common import BOX, EPS, WASH, check_profile
from .small import check_native, jobs, samples


def rerun(folder):
    check_profile()
    with ZipFile(folder/'solutions.zip') as primary, ZipFile(folder/'recheck.zip', 'x', compression=ZIP_DEFLATED) as z:
        for name, p in samples():
            if not name.startswith('CS'):
                continue
            records = json.loads(primary.read(name+'.json'))['records']
            checks = {}
            for i, (sites, sub) in enumerate(jobs(p)):
                old = records[i]['result']
                extra = (BOX+WASH)*p.total if sub.objective_mode == 'transport' else 0.
                price = old['info'].get('objective', float('inf'))+extra
                if price <= floor(p, sites, sub.objective_mode, sub.pool_max)+EPS:
                    continue
                r = solve_exact(sub, time_limit=15, backend='highs')
                r.pop('audit', None)
                check_native(sub, r)
                checks[str(i)] = dict(sites=sites, result=r)
            z.writestr(name+'.json', json.dumps(checks, allow_nan=False))
            print(name, len(checks), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    rerun(parser.parse_args().folder)
