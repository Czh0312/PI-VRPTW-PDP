"""Summarize audited development results by scenario, hub and size, holding order IDs fixed."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import fmean, median, pstdev

from tools.data.build_jakarta import csv_bytes
from tools.data.build_jakarta_v2 import rows
from .phase8_scenarios import SCENARIOS, require


def groups(data):
    yield 'all', 'all', data
    for field in ('orders', 'hub'):
        for key in sorted({r[field] for r in data}, key=int if field == 'orders' else str):
            yield field, key, [r for r in data if r[field] == key]


def operations(runs):
    metrics = ('boxes', 'pool', 'objective', 'e1_km', 'e2_km', 'candidates', 'active_sites',
               'delivery_lb', 'pickup_lb', 'out_trips', 'back_trips', 'e1_trips', 'e2_trips',
               'max_full_kg', 'max_full_vol', 'max_empty_kg', 'max_empty_vol')
    for scenario, policy in dict.fromkeys((r['scenario'], r['policy']) for r in runs):
        block = [r for r in runs if r['scenario'] == scenario and r['policy'] == policy]
        for field, key, cases in groups(block):
            ok = [r for r in cases if r['status'] == 'FEASIBLE']
            num_orders = sum(int(r['orders']) for r in ok)
            changed = sum(int(r['changed_nearest']) for r in ok)
            yield dict(scenario=scenario, policy=policy, group=field, value=key,
                       n=len(cases), feasible=len(ok), orders=num_orders, changed=changed,
                       changed_pct=100*changed/num_orders if num_orders else None,
                       colocated=sum(int(r['colocated_trips']) for r in ok),
                       only_colocated=sum(int(r['only_colocated']) for r in ok),
                       **{'mean_'+k: fmean(float(r[k]) for r in ok) if ok else None
                          for k in metrics})


def effects(pairs):
    # Use the same four successful runs for both gains in a comparison.
    base = {r['case']: r for r in pairs if r['scenario'] == 'base'}
    require(len(base) == 15 and all(r['gain'] for r in base.values()), 'Incomplete R01 baseline')
    for scenario in SCENARIOS:
        block = [r for r in pairs if r['scenario'] == scenario]
        require(len(block) == len(base) and {r['case'] for r in block} == set(base), scenario)
        for field, key, cases in groups(block):
            label = Counter(r['result'] for r in cases)
            common = [r for r in cases if r['gain']]
            gains = [float(r['gain']) for r in common]
            original = [float(base[r['case']]['gain']) for r in common]
            delta = [a-b for a, b in zip(gains, original)]
            yield dict(scenario=scenario, group=field, value=key, n=len(cases), common=len(common),
                       left_only=label['left_only'], right_only=label['right_only'], neither=label['neither'],
                       wins=label['win'], ties=label['tie'], losses=label['loss'],
                       gain_pct=100*sum(gains)/sum(float(r['left_cost']) for r in common) if common else None,
                       mean_gain=fmean(gains) if gains else None, sd_gain=pstdev(gains) if gains else None,
                       matched_base=fmean(original) if original else None,
                       mean_delta=fmean(delta) if delta else None,
                       median_delta=median(delta) if delta else None, sd_delta=pstdev(delta) if delta else None)


def plot(pairs, summary, path):
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import font_manager, pyplot as plt
    from matplotlib.patches import Rectangle

    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ('Microsoft YaHei', 'Noto Sans CJK SC', 'Source Han Sans SC', 'PingFang SC')
                 if f in fonts), None)
    require(font, 'A Chinese font is required')
    plt.rcParams.update({'font.family': font, 'axes.unicode_minus': False})
    ink, muted = '#142f43', '#456073'
    palette = {'win': ('#09796e', '联合更省'), 'tie': ('#e2eaf0', '同价'),
               'loss': ('#bf5134', '联合更贵'), 'right_only': ('#4277ac', '仅联合获解'),
               'neither': ('#475160', '均未获解'), 'left_only': ('#926698', '仅先分仓获解')}
    names = dict(base='原设置', waves='分波释放', use='用箱时长不同', medium='中等容量',
                 tight='紧张容量', weight='仅限重量', volume='仅限容积', hours='工时至 24 时',
                 relocate='同址站迁移', mixed='一箱与两箱混合', stress='组合压力')
    grid = {(r['scenario'], int(r['orders']), r['hub']): r['result'] for r in pairs}
    stats = {r['scenario']: r for r in summary if r['group'] == 'all'}
    fig = plt.figure(figsize=(11.4, 7.35), facecolor='white')
    ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 11.4), ylim=(0, 7.35))
    ax.axis('off')

    def label(x, y, text, size=10, color=ink, align='left', bold=False):
        ax.text(x, y, text, fontsize=size, color=color, va='center', ha=align,
                fontweight='bold' if bold else 'normal')

    label(.36, 6.96, '联合优化相对先分仓的成本变化', 18, bold=True)
    label(.36, 6.55, '同一列使用同一批订单。每种策略限时 6 秒，箱池上限为总需求箱次，种子 42。', 11, muted)
    x = .36
    for key, (color, title) in palette.items():
        if key in grid.values():
            ax.add_patch(Rectangle((x, 6.04), .16, .16, fc=color, lw=0))
            label(x+.24, 6.12, title, color=muted)
            x += 1.55
    label(.36, 5.54, '开发集 R01', 10, muted, bold=True)
    for group, size in enumerate((7, 20, 50)):
        center = 2.92 + group*2.04
        label(center, 5.70, f'{size} 单', 11, align='center', bold=True)
        for hub in range(1, 6):
            label(center+(hub-3)*.367, 5.39, f'CS{hub}', 8, muted, 'center')
    for x, value in [(8.48, '共同获解'), (9.51, '胜 / 平 / 负'), (10.67, '合计节省率')]:
        label(x, 5.54, value, 10, muted, 'center', True)
    for i, scenario in enumerate(SCENARIOS):
        y = 5.07 - i*.39
        label(.36, y, names[scenario], 10, bold=scenario in ('base', 'mixed'))
        for group, size in enumerate((7, 20, 50)):
            for hub in range(1, 6):
                x = 2.92 + group*2.04 + (hub-3)*.367
                color = palette[grid[scenario, size, f'CS{hub}']][0]
                ax.add_patch(Rectangle((x-.163, y-.152), .326, .304, fc=color, lw=0))
        s = stats[scenario]
        label(8.48, y, f"{s['common']} / {s['n']}", 10, align='center')
        label(9.51, y, f"{s['wins']} / {s['ties']} / {s['losses']}", 10, align='center')
        value = s['gain_pct']
        color = ink if not value else palette['win' if value > 0 else 'loss'][0]
        label(11.07, y, f'{value:.2f}%' if value is not None else '无', 10, color, 'right', True)
    ax.plot([.36, 11.07], [.88, .88], color='#dce3ea', linewidth=1)
    label(.36, .59, '合计节省率按共同获解的成本总额计算，正值表示联合优化更省。胜平负按算例计数。', 10, muted)
    label(.36, .28, '蓝色和深灰色格子表示限时内至少一方没有找到方案，未计入节省率。各行仅含 15 个开发算例。', 10, muted)
    fig.savefig(path, dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    runs = rows(args.report / 'runs.csv')
    pairs = [r for r in rows(args.report / 'pairs.csv') if r['reference'] == 'sequential']
    require(len(runs) == 585 and {r['seed'] for r in runs} == {'42'}, 'Unexpected pilot')
    summary = list(effects(pairs))
    files = {'effects.csv': csv_bytes(summary), 'operations.csv': csv_bytes(list(operations(runs)))}
    if args.check:
        for name, data in files.items():
            require((args.folder / name).read_bytes() == data, name)
    else:
        args.folder.mkdir(parents=True, exist_ok=False)
        for name, data in files.items():
            (args.folder / name).write_bytes(data)
        plot(pairs, summary, args.folder / 'policy.png')
    print(len(pairs), 'paired comparisons,', len(summary), 'groups')
