# -*- coding: utf-8 -*-
"""第3回：14 组连续回测（20150101~20261030）"收益低于 5% 区间"统计。

老大需求（2026-11-16）：每个方案近 12 年连续回测，统计"收益低于 5 个点"的
最大时间区间（如连续 10 个月收益都低于 5%），给出各区间起止点。

区间口径（报告同款定义）：
  从锚点（初始权益日 / 上一次确认日的权益）起逐日累计，首个满足
  equity(t) >= anchor * 1.05 的交易日 t 记一次"5% 确认"；
  [锚点日, t 前一交易日] = 一段"收益持续低于 5%"区间
  （区间内每一天相对区间起点的收益都 < +5%）。
  确认日权益成为新锚点，继续切分，直至回测结束；
  末尾未再确认的尾段记为"未达成"区间（右截尾）。
  全部区间首尾相接、无缝覆盖 12 年，互不重叠。

回测口径 = 第1回基准（与第2回连续回测完全一致，显式钉死）：
  slip_buy（万1佣金+仅买滑点0.001+卖无滑点）+ rsrs_min_bars=21 + bar_open
  + hfq + 引擎默认调度 + use_intraday=True + day_open_source='daily'

自检：每组 total_return / max_drawdown 与第2回连续回测记录比对（±0.1pp），
确保权益曲线口径一致。

用法：
  python scripts/backtest_r3/run_r3_sub5.py            # 全量 14 组
  R3_SMOKE=1 python scripts/backtest_r3/run_r3_sub5.py # 冒烟：v10.2|POOL7 一组
  R3_WORKERS=4                                          # 并行进程数（默认 4）
产物：docs/data/第3回_连续回测低于5pct区间_20261116.json
"""
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from operator import itemgetter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
R39_DIR = HERE.parent / 'backtest_r39'
R40_DIR = HERE.parent / 'backtest_r40'
for _p in (R40_DIR, R39_DIR, REPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from r39_common import (  # noqa: E402
    POOL7, POOL8, CASH, DATA_END,
    RunConfig, BacktestEngine, assert_schedule, get_ds, init_worker,
)
from r40_common import v8_params, v9_params, v10_params, merge  # noqa: E402

START = '20150101'
END = DATA_END                      # 20261030
THRESHOLD = 0.05                    # "低于 5 个点"
WORKERS = int(os.environ.get('R3_WORKERS', '4'))
SMOKE = os.environ.get('R3_SMOKE', '0') == '1'
OUT = REPO / 'docs' / 'data' / '第3回_连续回测低于5pct区间_20261116.json'
R2_JSON = REPO / 'docs' / 'data' / '第2回_7方案2池_182回测_20261113.json'

# ── 基准成本口径（第1回定型：slip_buy）──
SLIP_BUY = {'commission_rate': 1 / 10000, 'min_commission': 0.0,
            'slippage_buy': 0.001, 'slippage_sell': 0.0}
RSRS_MIN_BARS = 21
PRICE_MODE = 'bar_open'

V8_SOFT = v8_params('soft')
STRATEGIES = {
    'v10.2': merge(V8_SOFT, v10_params(days=12, thr=-0.03, mode='hard', metric='ret')),
    'v10.1': merge(V8_SOFT, v10_params(days=12, thr=0.0, mode='hard', metric='score')),
    'v9_soft': v9_params('soft'),
    'v9_hard': v9_params('hard'),
    'v8_soft': V8_SOFT,
    'v8_hard': v8_params('hard'),
    'v7': {},
}   # 固定顺序（老大 2026-11-13 指示）：v10.2 → v10.1 → v9 → v8 → v7
POOLS = {'POOL7': POOL7, 'POOL8': POOL8}


def _cal_days(d0, d1):
    """YYYYMMDD 字符串 → 日历天数（含首尾）"""
    a = datetime.strptime(d0, '%Y%m%d')
    b = datetime.strptime(d1, '%Y%m%d')
    return (b - a).days + 1


def compute_sub5_periods(dates, totals, threshold=THRESHOLD):
    """按"5% 确认"事件切分权益曲线 → 全部"收益持续低于 threshold"区间。

    dates/totals：逐日日期（YYYYMMDD）与总权益，等长列表。
    返回区间列表，字段：
      start_date/end_date        区间起止（end = 最后一个收益仍 <5% 的交易日）
      confirm_date               突破 +5% 的确认日（尾段未达成为 None）
      confirmed                  是否已确认
      n_trading_days             区间交易日数
      n_calendar_days / months   日历天数 / 月数（日历天/30.44）
      start_equity/end_equity    起止权益
      period_return              区间收益（end/start-1，<5%）
    """
    periods = []
    anchor = 0
    n = len(totals)
    for i in range(1, n):
        if totals[i] >= totals[anchor] * (1.0 + threshold):
            e = i - 1                       # 最后一日仍 <5%
            cal = _cal_days(dates[anchor], dates[e])
            periods.append({
                'start_date': dates[anchor], 'end_date': dates[e],
                'confirm_date': dates[i], 'confirmed': True,
                'n_trading_days': e - anchor + 1,
                'n_calendar_days': cal, 'months': round(cal / 30.44, 1),
                'start_equity': round(totals[anchor], 2), 'end_equity': round(totals[e], 2),
                'period_return': totals[e] / totals[anchor] - 1.0,
            })
            anchor = i
    if anchor < n - 1:                      # 尾段未再确认（右截尾）
        e = n - 1
        cal = _cal_days(dates[anchor], dates[e])
        periods.append({
            'start_date': dates[anchor], 'end_date': dates[e],
            'confirm_date': None, 'confirmed': False,
            'n_trading_days': e - anchor + 1,
            'n_calendar_days': cal, 'months': round(cal / 30.44, 1),
            'start_equity': round(totals[anchor], 2), 'end_equity': round(totals[e], 2),
            'period_return': totals[e] / totals[anchor] - 1.0,
        })
    return periods


def run_continuous_periods(pool, params):
    """连续回测一次 → (metrics 摘要, 低于5%区间列表)。口径与第2回 run_continuous 一致。"""
    cfg = RunConfig(
        start=START, end=END, cash=CASH, etf_pools=list(pool),
        strategy_params=dict(params),
        use_intraday=True, day_open_source='daily', adj_mode='hfq', output_dir=None,
    )
    for key, value in SLIP_BUY.items():
        setattr(cfg, key, value)
    cfg.intraday_price_mode = PRICE_MODE
    cfg.history_include_today = False
    cfg.rsrs_min_bars = RSRS_MIN_BARS
    eng = BacktestEngine(get_ds(), cfg)
    res = eng.run()
    m = res.metrics
    ec = res.equity_curve
    dates = [str(d) for d in ec['date'].tolist()]
    totals = [float(v) for v in ec['total'].tolist()]
    metrics = {
        'total_return': m.get('total_return', 0.0),
        'max_drawdown': m.get('max_drawdown', 0.0),
        'n_days': m.get('n_days', 0),
    }
    return metrics, compute_sub5_periods(dates, totals)


def _worker(task):
    name, pool_label = task
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        metrics, periods = run_continuous_periods(POOLS[pool_label], STRATEGIES[name])
        return task, metrics, periods, None
    except Exception:
        import traceback
        return task, None, None, traceback.format_exc()


def _check_vs_r2(results):
    """与第2回连续回测的 total_return/max_drawdown 比对（±0.1pp）。"""
    report = []
    if not R2_JSON.exists():
        report.append('⚠ 缺第2回 JSON，跳过自检：%s' % R2_JSON.name)
        return report
    r2 = json.loads(R2_JSON.read_text(encoding='utf-8'))
    ref = {}
    for r in r2['results']:
        if r['kind'] == 'continuous':
            ref[(r['strategy'], r['pool'])] = r
    for rec in results:
        key = (rec['strategy'], rec['pool'])
        r = ref.get(key)
        if r is None:
            report.append('%s|%s ⚠ 第2回无对照' % key)
            continue
        d_ret = (rec['metrics']['total_return'] - r['total_return']) * 100
        d_mdd = (rec['metrics']['max_drawdown'] - r['max_drawdown']) * 100
        ok = abs(d_ret) <= 0.1 and abs(d_mdd) <= 0.1
        report.append('%s|%s ret=%.1f%%(第2回%.1f%%,Δ%+.1fpp) mdd=%.1f%%(%.1f%%,Δ%+.1fpp) %s' % (
            rec['strategy'], rec['pool'],
            rec['metrics']['total_return'] * 100, r['total_return'] * 100, d_ret,
            rec['metrics']['max_drawdown'] * 100, r['max_drawdown'] * 100, d_mdd,
            'PASS' if ok else 'FAIL'))
    return report


def main():
    assert_schedule()
    tasks = [(name, pool_label) for name in STRATEGIES for pool_label in POOLS]
    if SMOKE:
        tasks = [('v10.2', 'POOL7')]
    total = len(tasks)
    print('第3回：连续回测低于5%%区间统计，任务=%d，workers=%d，区间 %s~%s' % (
        total, WORKERS, START, END), flush=True)

    results, errors = [], []
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as ex:
        futures = {ex.submit(_worker, t): t for t in tasks}
        for done, fut in enumerate(as_completed(futures), 1):
            task, metrics, periods, err = fut.result()
            name, pool_label = task
            if err:
                errors.append({'task': list(task), 'error': err[-1600:]})
                print('[FAIL %d/%d] %s %s' % (done, total, name, pool_label), flush=True)
            else:
                longest = max(periods, key=itemgetter('n_calendar_days')) if periods else None
                n60 = sum(1 for p in periods if p['n_calendar_days'] >= 60)
                results.append({'strategy': name, 'pool': pool_label,
                                'metrics': metrics, 'n_periods': len(periods),
                                'periods': periods})
                print('[%d/%d] %s|%s ret=%.1f%% 区间数=%d ≥60天=%d 最长=%s~%s(%.1f月) (%.0fs)' % (
                    done, total, name, pool_label, metrics['total_return'] * 100,
                    len(periods), n60,
                    longest['start_date'] if longest else '-',
                    longest['end_date'] if longest else '-',
                    longest['months'] if longest else 0.0,
                    time.time() - t0), flush=True)

    # 固定顺序输出
    order = {'%s|%s' % (n, p): i for i, (n, p) in enumerate(tasks)}

    def _order_key(rec):
        return order['%s|%s' % (rec['strategy'], rec['pool'])]

    results.sort(key=_order_key)

    anchor_report = [] if SMOKE else _check_vs_r2(results)
    out = {
        'meta': {
            'round': '第3回：14组连续回测（20150101~20261030）收益低于5%区间统计',
            'date': '2026-11-16',
            'caliber': 'slip_buy(万1佣金+仅买滑点0.001) + rsrs_min_bars=21 + bar_open + hfq + 引擎默认调度（=第1回基准，与第2回连续回测一致）',
            'threshold': THRESHOLD,
            'definition': '锚点起 equity>=anchor*1.05 首个交易日为确认日；[锚点日,确认日前一交易日]=一段收益持续低于5%区间；确认日权益为新锚点；尾段未达成记 confirmed=false',
            'display_order': ['%s|%s' % (n, p) for n in STRATEGIES for p in POOLS],
            'elapsed_s': round(time.time() - t0, 1),
            'smoke': SMOKE,
        },
        'results': results,
        'errors': errors,
        'anchor_check': anchor_report,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print('ERRORS=%d / %d' % (len(errors), total), flush=True)
    for line in anchor_report:
        print('CHECK', line, flush=True)
    print('SAVED -> %s' % OUT, flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
