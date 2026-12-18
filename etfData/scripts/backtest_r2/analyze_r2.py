# -*- coding: utf-8 -*-
"""第2回分析：读取 182 条回测 JSON → 稳健性优先口径的分析汇总。

老大评估铁律（2026-11-06）：最重要的不是几何收益多高，而是
  ① 每年都稳定赚钱（绝对正收益年数，非"跑赢基准"年数）
  ② 每年最大回撤尽可能低
  ③ 遇大跌（熊市年 2018/2022/2026）时的表现
几何收益/夏普为次要指标。百分比输出一律 1 位小数（2026-11-12 铁律）。

展示口径（2026-11-13 老大指示）：
  - 行序 = 固定顺序 v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，
    每方案 POOL7 在前；**不做稳健性重排**（重排显得乱），分析结论在报告文字里表达
  - 汇总表/stdout 不列 正年/逐年胜率/LOO正（14 组全部 12/12 全正，无区分度）；
    相关数字仍写入 JSON 供程序化使用

指标口径：
  cum      = prod(1+逐年ret) - 1（逐年独立起跑 10 万，历史"12年几何"累计口径）
  annual   = prod(1+ret)^(1/n) - 1（年化几何，辅助列）
  LOO      = leave-one-year-out：依次剔除 1 年后剩余 11 年的 cum；
             loo_pos = 12 个 LOO cum 中为正个数；loo_worst/loo_best = 最差/最好
  连续     = 20150101~20261030 单次回测：总收益 + 全区间最大回撤（可跨年）
  跨年回撤 = 连续回测 max_dd_start/max_dd_end 是否跨自然年；与逐年 worst_mdd 对照
  大跌年   = 2018 / 2022 / 2026 的逐年收益与回撤

用法：python scripts/backtest_r2/analyze_r2.py
输入：docs/data/第2回_7方案2池_182回测_20261113.json
输出：docs/data/第2回_分析汇总_20261113.json + stdout 摘要表
"""
import json
import sys
from operator import itemgetter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
IN_PATH = REPO / 'docs' / 'data' / '第2回_7方案2池_182回测_20261113.json'
OUT_PATH = REPO / 'docs' / 'data' / '第2回_分析汇总_20261113.json'

STRATEGY_ORDER = ['v10.2', 'v10.1', 'v9_soft', 'v9_hard', 'v8_soft', 'v8_hard', 'v7']
POOL_ORDER = ['POOL7', 'POOL8']
YEARS = list(range(2015, 2027))
BEAR_YEARS = [2018, 2022, 2026]


def pct(x):
    """百分比 1 位小数（老大铁律 2026-11-12）"""
    return '%.1f%%' % (x * 100)


def cum_of(rets):
    p = 1.0
    for r in rets:
        p *= (1.0 + r)
    return p - 1.0


def annual_of(rets):
    if not rets:
        return 0.0
    p = 1.0
    for r in rets:
        p *= (1.0 + r)
    return p ** (1.0 / len(rets)) - 1.0


def analyze_group(yearly, cont):
    """一组（策略×池）的逐年+连续结果 → 稳健性指标全集"""
    yearly_sorted = sorted(yearly, key=itemgetter('year'))
    rets = [r['total_return'] for r in yearly_sorted]
    mdds = [r['max_drawdown'] for r in yearly_sorted]
    by_year = {r['year']: r for r in yearly_sorted}

    pos_years = sum(1 for r in rets if r > 0)
    win_rate_years = pos_years / len(rets) if rets else 0.0

    # LOO：依次剔除 1 年
    loo_cums = []
    for i in range(len(rets)):
        remain = rets[:i] + rets[i + 1:]
        loo_cums.append({'drop_year': YEARS[i], 'cum': cum_of(remain)})
    loo_pos = sum(1 for x in loo_cums if x['cum'] > 0)
    loo_worst = min(loo_cums, key=itemgetter('cum'))
    loo_best = max(loo_cums, key=itemgetter('cum'))

    # 跨年回撤：连续回测回撤区间是否跨自然年
    dd_start = cont.get('max_dd_start') or ''
    dd_end = cont.get('max_dd_end') or ''
    cross_year = bool(dd_start and dd_end and dd_start[:4] != dd_end[:4])
    worst_year_mdd = max(mdds) if mdds else 0.0
    worst_year_mdd_name = YEARS[mdds.index(worst_year_mdd)] if mdds else None

    return {
        'yearly': [{'year': r['year'], 'ret': r['total_return'], 'mdd': r['max_drawdown'],
                    'sharpe': r.get('sharpe', 0.0), 'n_trades': r.get('n_trades', 0)}
                   for r in yearly_sorted],
        'pos_years': pos_years,
        'n_years': len(rets),
        'win_rate_years': win_rate_years,
        'worst_year': {'year': YEARS[rets.index(min(rets))], 'ret': min(rets)} if rets else None,
        'best_year': {'year': YEARS[rets.index(max(rets))], 'ret': max(rets)} if rets else None,
        'cum': cum_of(rets),
        'annual': annual_of(rets),
        'avg_mdd': sum(mdds) / len(mdds) if mdds else 0.0,
        'worst_year_mdd': worst_year_mdd,
        'worst_year_mdd_in': worst_year_mdd_name,
        'loo': {'pos': loo_pos, 'n': len(loo_cums),
                'worst': loo_worst, 'best': loo_best,
                'cums': loo_cums},
        'bear_years': {str(y): {'ret': by_year[y]['total_return'], 'mdd': by_year[y]['max_drawdown']}
                       for y in BEAR_YEARS if y in by_year},
        'continuous': {
            'total_return': cont['total_return'],
            'annual_return': cont.get('annual_return', 0.0),
            'max_drawdown': cont['max_drawdown'],
            'dd_start': dd_start, 'dd_end': dd_end,
            'cross_year_dd': cross_year,
            'dd_span_vs_worst_year_pp': (cont['max_drawdown'] - worst_year_mdd) * 100,
            'sharpe': cont.get('sharpe', 0.0),
            'n_trades': cont.get('n_trades', 0),
        },
    }


def main():
    if not IN_PATH.exists():
        print('缺少输入：%s' % IN_PATH)
        raise SystemExit(1)
    data = json.loads(IN_PATH.read_text(encoding='utf-8'))
    results = data['results']
    if data.get('errors'):
        print('⚠ 输入 JSON 含 %d 条错误，先重跑失败任务' % len(data['errors']))
    if data['meta'].get('partial'):
        print('⚠ 输入 JSON 标记 partial=True（未跑完）')

    yearly_map = {}
    cont_map = {}
    for r in results:
        key = (r['strategy'], r['pool'])
        if r['kind'] == 'yearly':
            yearly_map.setdefault(key, []).append(r)
        else:
            cont_map[key] = r

    groups = {}
    missing = []
    for name in STRATEGY_ORDER:
        for pool in POOL_ORDER:
            key = (name, pool)
            ys = yearly_map.get(key, [])
            cont = cont_map.get(key)
            if len(ys) != len(YEARS) or cont is None:
                missing.append('%s|%s yearly=%d/12 cont=%s' % (name, pool, len(ys), bool(cont)))
                continue
            groups['%s|%s' % (name, pool)] = analyze_group(ys, cont)

    if missing:
        print('⚠ 缺任务：%s' % '; '.join(missing))

    # 展示顺序 = 固定顺序（STRATEGY_ORDER × POOL_ORDER，dict 插入序），不做稳健性重排
    ranked = list(groups.items())

    out = {
        'meta': {
            'round': '第2回分析汇总：7方案×2池 稳健性优先口径',
            'date': '2026-11-13',
            'source': IN_PATH.name,
            'caliber': data['meta']['caliber'],
            'anchor_check': data.get('anchor_check', []),
            'display_order': [k for k, _ in ranked],
            'missing': missing,
        },
        'groups': groups,
    }
    OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')

    # ── stdout 摘要（百分比 1 位小数；固定顺序；不列 正年/胜率/LOO正，14 组均 12/12 全正）──
    print('=' * 118)
    print('第2回摘要 · 固定顺序（v10.2 → v10.1 → v9_soft → v9_hard → v8_soft → v8_hard → v7，POOL7 在前）')
    print('=' * 118)
    hdr = ('%-16s %10s %8s %9s %9s %10s %8s' % (
        '组', 'cum累计', '年化', '逐年mdd均', '逐年mdd最', '连续收益', '连续mdd'))
    print(hdr)
    for key, g in ranked:
        print('%-16s %10s %8s %9s %9s %10s %8s' % (
            key,
            pct(g['cum']), pct(g['annual']),
            pct(g['avg_mdd']), pct(g['worst_year_mdd']),
            pct(g['continuous']['total_return']), pct(g['continuous']['max_drawdown'])))
    print('-' * 118)
    print('大跌年（2018/2022/2026）逐年收益 与 连续回撤跨年情况：')
    for key, g in ranked:
        bear = ' '.join('%s:%s' % (y, pct(v['ret'])) for y, v in sorted(g['bear_years'].items()))
        c = g['continuous']
        span = '%s~%s%s' % (c['dd_start'], c['dd_end'], '（跨年）' if c['cross_year_dd'] else '')
        print('  %-16s %s | 连续mdd区间 %s | 连续-逐年最深 %+0.1fpp' % (
            key, bear, span, c['dd_span_vs_worst_year_pp']))
    print('-' * 118)
    for line in data.get('anchor_check', []):
        print('ANCHOR', line)
    print('SAVED -> %s' % OUT_PATH)


if __name__ == '__main__':
    main()
