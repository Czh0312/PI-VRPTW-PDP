"""Model 6 runs and objective-preserving container-cap sweeps."""
import argparse
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys
from importlib.metadata import version, PackageNotFoundError

from tools.configuration.benchmark import DEFAULT_CASE_ID as DEFAULT_CASE
from tools.configuration.loader import (PROJECT_ROOT, load_json, load_routing_case, resolve_project_path,
                                        routing_case_source, config_sources)
from tools.configuration.snapshots import collect_source_hashes, git_provenance, project_source_files
from models.common.no_batch.instance import load_instance
from models.common.period_cost import DEFAULT_ECONOMIC_CONFIG
from models.routing.service import solve_routing

def write_json(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')


def share_frontier_incumbents(problem, points, results):
    """Compare feasible schedules by the requested objective, never transfer proofs."""
    from models.common.no_batch.audit import audit_solution

    candidates = []
    for index, result in enumerate(results):
        if not result.get('feasible'):
            continue
        source = problem.with_options(pool_max=points[index]['pool_cap'])
        checked = audit_solution(source, result)
        if not checked['valid']:
            raise RuntimeError('Frontier incumbent failed independent audit')
        candidates.append((checked['objective'], checked['minimum_pool_for_schedule'],
                           checked['transport_cost'], index))
    for point, own in zip(points, results):
        native = own.get('audit', {}).get('objective') if own.get('feasible') else None
        point.update(objective=problem.objective_mode, objective_value=native,
                     search_status=point['status'], search_objective_value=native,
                     search_transport_cost=point['transport_cost'], source_pool_cap=point['pool_cap'])
        # All inputs except the upper limit are shared, including the fee schedule.
        choices = [c for c in candidates if c[1] <= point['pool_cap']]
        if not choices:
            continue
        value, pool, transport, index = min(choices)
        if native is not None and value >= native - 1e-8:
            continue
        if point['proven_infeasible'] or point['proven_optimal']:
            raise RuntimeError('Feasible incumbent contradicts an exact frontier certificate')
        checked = audit_solution(problem.with_options(pool_max=point['pool_cap']), results[index])
        if not checked['valid']:
            raise RuntimeError('Shared frontier incumbent failed independent audit')
        point.update(actual_pool=pool, transport_cost=transport, objective_value=value,
                     status='FEASIBLE_SHARED', source_pool_cap=points[index]['pool_cap'])
    return points


def run_case(config,fleet,*,output=None,case_path=None,pool_caps=None,initial_result=None,snapshot=None):
    config = {**config, 'economic_config': config.get('economic_config') or DEFAULT_ECONOMIC_CONFIG}
    problem=load_instance(config,fleet)
    out=resolve_project_path(output) if output else PROJECT_ROOT/'output/current/model_6'/datetime.now().strftime('%Y%m%dT%H%M%S_%f')
    if out.exists() and any(out.iterdir()):raise ValueError(f'Refusing to overwrite nonempty output directory: {out}')
    out.mkdir(parents=True,exist_ok=True)
    sources=project_source_files(('models/common','models/routing/model_6','models/routing/alns','tools/configuration','cli'))
    inputs=[]
    for key in ('data','orders','routing_config','operating_policy','distance_matrix','duration_matrix','algorithm_config',
                'dataset_metadata','benchmark_config','economic_config'):
        if isinstance(config.get(key),str):inputs.extend(config_sources(config[key]))
    if problem.cost_profile.config.get('evidence_file'):
        inputs.extend(config_sources(problem.cost_profile.config['evidence_file']))
    if case_path:inputs.extend(config_sources(routing_case_source(case_path, config)))
    copy_snapshot = bool(config.get('source_snapshot', True)) if snapshot is None else bool(snapshot)
    source_sha256 = collect_source_hashes(out, sources, copy_files=copy_snapshot)
    for i,source in enumerate(sorted(set(inputs))):
        target=out/'inputs'/f'{i:02d}_{source.name}';target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
    versions={}
    for package in ('numpy','scipy','gurobipy'):
        try:versions[package]=version(package)
        except PackageNotFoundError:versions[package]=None
    ownership = {o.id: o.satellite for o in problem.orders}
    assignment_fields = (dict(input_order_satellites=ownership, assignment_mode='free')
                         if problem.free_assignment else dict(order_satellites=ownership, assignment_mode='fixed'))
    scope = 'Free customer assignment' if problem.free_assignment else 'Fixed assignment'
    write_json(out/'manifest.json',dict(model=6,config=config,fleet=fleet,python=sys.version,
               **git_provenance(),
               source_snapshot_copied=copy_snapshot,
               policy=problem.operating_policy.as_dict(),options=problem.options,package_versions=versions,
               **assignment_fields,
               economic_profile=problem.cost_profile.config,economic_profile_hash=problem.cost_profile.hash,
               source_sha256=source_sha256,
               input_sha256={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(inputs))},
               order_count=problem.order_count, container_uses=problem.total,
               scope=scope+'; indivisible orders; no batches; all orders known; unlimited cleaning/storage'))
    if initial_result is not None:write_json(out/'initial_result.json',initial_result)
    caps=[problem.pool_max] if pool_caps is None else list(pool_caps)
    results=[];frontier=[];previous=initial_result
    for cap in caps:
        selected=problem.with_options(pool_max=cap)
        kwargs=dict(model=6,method=config.get('solver','alns'),problem=selected,
                    alns_time=config.get('alns_time',120),alns_iter=config.get('alns_iter',5000),seed=config.get('seed',42),
                    exact_time=config.get('exact_time',60))
        if kwargs['method']=='exact':
            kwargs.update(exact_backend=config.get('exact_backend','gurobi'),milp_options=config.get('milp_options'))
        elif previous is not None and previous.get('container_pool_size',problem.total)<=cap:
            kwargs['initial_result']=previous
        result = solve_routing(**kwargs)
        if result.get('feasible'):
            from models.common.no_batch.audit import audit_reported_solution
            checked = audit_reported_solution(selected, result)
            if not checked['valid']:
                raise RuntimeError(f"M6 results disagree with independent replay: {checked['errors'][:3]}")
            result['audit'] = checked
        results.append(result)
        result_path=out/('result.json' if pool_caps is None else f'pool_{cap}.json')
        write_json(result_path,result)
        row=dict(pool_cap=cap,actual_pool=result.get('container_pool_size'),transport_cost=result.get('info',{}).get('transport_cost'),
                 status=result['info']['status'],proven_optimal=result['info']['proven_optimal'],
                 proven_infeasible=result['info']['proven_infeasible'],runtime=result['info']['runtime'])
        row.update(objective=problem.objective_mode, objective_value=result['info'].get('objective'))
        frontier.append(row)
        print(json.dumps(row,ensure_ascii=False))
        if result.get('feasible'):previous=result
        if result['info']['proven_infeasible'] and all(x<=cap for x in caps[len(results):]):break
    if pool_caps is not None:
        share_frontier_incumbents(problem,frontier,results)
        with (out/'frontier.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(frontier[0]));writer.writeheader();writer.writerows(frontier)
        write_json(out/'frontier.json',dict(points=frontier,
                   interpretation='Limited-search feasible upper bounds unless proven_optimal. No solution found is not infeasibility.'))
    print(f'M6 output: {out}')
    return results[0] if pool_caps is None else results


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',type=int,choices=(6,),default=6)
    parser.add_argument('--case')
    parser.add_argument('--solver',choices=('exact','alns'))
    parser.add_argument('--exact-backend',choices=('highs','gurobi'))
    parser.add_argument('--exact-strategy',choices=('milp','auto'))
    parser.add_argument('--exact-time',type=float)
    parser.add_argument('--time',type=float)
    parser.add_argument('--iterations',type=int)
    parser.add_argument('--seed',type=int)
    parser.add_argument('--economic-config', help='每期成本参数')
    assignment = parser.add_mutually_exclusive_group()
    assignment.add_argument('--free-assignment', action='store_true', default=None,
                            help='联合选择每位顾客的前置仓，同一顾客的全部订单送取同仓')
    assignment.add_argument('--fixed-assignment', dest='free_assignment', action='store_false', default=None,
                            help='固定输入分仓（默认）')
    work_window = parser.add_mutually_exclusive_group()
    work_window.add_argument('--no-work-window', dest='no_work_window', action='store_true', default=None,
                             help='次日首单释放前恢复初始状态')
    work_window.add_argument('--fixed-work-window', dest='no_work_window', action='store_false', default=None,
                             help='复现配置中的固定作业窗口')
    collection = parser.add_mutually_exclusive_group()
    collection.add_argument('--partial-collection', action='store_true', default=None,
                            help='允许同仓已卸回的空箱按整单分次取走（默认）')
    collection.add_argument('--full-collection', dest='partial_collection', action='store_false', default=None,
                            help='复现每次取尽该仓全部就绪空箱的规则')
    parser.add_argument('--pool-max',type=int)
    parser.add_argument('--objective-mode',choices=('total_cost','transport','min_pool'),
                        help='正式求解使用 total_cost，其余选项用于诊断')
    parser.add_argument('--transport-budget',type=float)
    parser.add_argument('--e1-max-trips',type=int,help='Optional restriction; default safe total-demand bound')
    parser.add_argument('--milp-threads',type=int)
    parser.add_argument('--initial-result',help='Independently audited M6 JSON for ALNS')
    parser.add_argument('--frontier',action='store_true',help='Sweep pool caps using the selected objective (total_cost by default); budget per point')
    parser.add_argument('--pool-caps',type=int,nargs='+',help='Explicit caps using the selected objective; budget per point')
    parser.add_argument('--no-snapshot',dest='source_snapshot',action='store_false',default=None,
                        help='Skip copying source_snapshot/ (hashes and git metadata are still saved)')
    parser.add_argument('--output')
    args=parser.parse_args(argv)
    case_path = DEFAULT_CASE if args.case is None else args.case
    config, fleet = load_routing_case(case_path, model=args.model, use_pool_config=False)
    if args.source_snapshot is not None:
        config['source_snapshot'] = args.source_snapshot
    if args.case is None:
        config.update(alns_time=10, alns_iter=5000, exact_time=60)
    if config['model'] == 6 and (fleet.get('operating_policy') or {}).get('policy_version') != 'no_batch_container_cycle_v1':
        raise ValueError('Use the archived solver for old uniform Model 6 cases')
    config={**config,'model':6}
    if args.no_work_window is not None:
        config['no_work_window'] = args.no_work_window
    else:
        config.setdefault('no_work_window', True)
    if config.get('exact_backend') not in ('highs','gurobi'):
        config['exact_backend']='gurobi'
    for arg,key in (('solver','solver'),('exact_backend','exact_backend'),('exact_time','exact_time'),
                    ('time','alns_time'),('iterations','alns_iter'),('seed','seed'),('economic_config','economic_config')):
        if getattr(args,arg) is not None:config[key]=getattr(args,arg)
    options=dict(config.get('no_batch_options',{}))
    if args.free_assignment is not None:
        options['free_assignment'] = args.free_assignment
    if args.partial_collection is not None:
        options['partial_collection'] = args.partial_collection
    for arg,key in (('pool_max','pool_max'),('objective_mode','objective'),('transport_budget','transport_budget'),('e1_max_trips','e1_max_trips_per_vehicle')):
        if getattr(args,arg) is not None:options[key]=getattr(args,arg)
    if args.frontier or args.pool_caps:
        options['objective'] = args.objective_mode or 'total_cost'
    options.setdefault('objective', 'total_cost')
    config['no_batch_options']=options
    if args.milp_threads is not None:config['milp_options']={'threads':args.milp_threads}
    if args.initial_result and config.get('solver')=='exact':raise ValueError('--initial-result is for ALNS')
    initial=json.loads(resolve_project_path(args.initial_result).read_text(encoding='utf-8')) if args.initial_result else None
    if args.frontier and args.pool_caps:raise ValueError('Choose --frontier or --pool-caps')
    caps=args.pool_caps
    if args.frontier:
        problem = load_instance(config, fleet)
        caps = list(range(min(problem.total, problem.pool_max), 0, -1)) or [0]
    return run_case(config,fleet,case_path=case_path,output=args.output,pool_caps=caps,initial_result=initial)
