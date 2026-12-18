# -*- coding: utf-8 -*-
"""第4回：14 组 ×（12 单年 + 1 连续）= 182 条，"收益低于 4%"区间统计。

老大需求（2026-12-08）：
  ① 单个年度：最大回撤 + 区间内连续收益低于 4 个点的时间范围（多少天、几个月）
  ② 连续长区间（考虑跨年）：连续区间内收益低于 4 个点的时间范围，全部罗列每个区间

区间口径（与第3回 5% 版同款定义，阈值改 4%）：
  锚点 = 期初权益日 / 上一次确认日的权益；首个满足 equity(t) >= anchor * 1.04 的
  交易日 t = 确认日；[锚点日, t 前一交易日] = 一段"收益持续低于 4%"区间。
  确认日权益成为新锚点继续切分；全部区间首尾相接、无缝覆盖、互不重叠；
  末尾未再确认的尾段记 confirmed=false（右截尾）。
  单年版：切分范围限定在该自然年内（期初 = 当年第一个交易日）。
  连续版：切分范围为 20150101~20261030 全区间，可跨年。

最大回撤区间：由逐日总权益曲线计算 peak→trough，并给出 recovery 日（若有）。

回测口径 = 第1回基准（与第2回 182 条完全一致，显式钉死）：
  slip_buy（万1佣金 + 仅买滑点 0.001 + 卖无滑点）+ rsrs_min_bars=21 + bar_open
  + hfq + 引擎默认调度（断言 10:33卖/10:35买）+ use_intraday=True
  + day_open_source='daily' + 单年独立起跑 10 万

自检：182 条 total_return / max_drawdown 全部与第2回 JSON 比对（±0.1pp）。

用法：
  python scripts/backtest_r4/run_r4_sub4.py             # 全量 182 条
  R4_SMOKE=1 python scripts/backtest_r4/run_r4_sub4.py  # 冒烟：v10.2|POOL7 一逐年+一连续
  R4_WORKERS=4                                           # 并行进程数（默认 4）
产物：docs/data/第4回_单年与跨年低于4pct区间_20261208.json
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
    POOL7, POOL8, YEARS, CASH, DATA_END,
    RunConfig, BacktestEngine, assert_schedule, get_ds, init_worker, year_window,
)
from r40_common import v8_params, v9_params, v10_params, merge  # noqa: E402

START = '20150101'
END = DATA_END                      # 20261030
THRESHOLD = 0.04                    # "低于 4 个点"
WORKERS = int(os.environ.get('R4_WORKERS', '4'))
SMOKE = os.environ.get('R4_SMOKE', '0') == '1'
OUT = REPO / 'docs' / 'data' / '第4回_单年与跨年低于4pct区间_20261208.json'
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


def compute_sub_periods(dates, totals, threshold=THRESHOLD):
    """按"4% 确认"事件切分权益曲线 → 全部"收益持续低于 threshold"区间。

    dates/totals：逐日日期（YYYYMMDD）与总权益，等长列表。
    返回区间列表，字段：
      start_date/end_date        区间起止（end = 最后一个收益仍 <4% 的交易日）
      confirm_date               突破 +4% 的确认日（尾段未达成为 None）
      confirmed                  是否已确认
      cross_year                 区间是否跨自然年
      n_trading_days             区间交易日数
      n_calendar_days / months   日历天数 / 月数（日历天/30.44）
      start_equity/end_equity    起止权益
      period_return              区间收益（end/start-1，<4%）
      min_return_in_period       区间内相对起点的最低收益（最深"未达 4%"程度）
    """
    periods = []
    anchor = 0
    n = len(totals)

    def _emit(a, e, confirm_idx):
        cal = _cal_days(dates[a], dates[e])
        base = totals[a]
        seg_min = min(totals[a:e + 1]) / base - 1.0
        return {
            'start_date': dates[a], 'end_date': dates[e],
            'confirm_date': dates[confirm_idx] if confirm_idx is not None else None,
            'confirmed': confirm_idx is not None,
            'cross_year': dates[a][:4] != dates[e][:4],
            'n_trading_days': e - a + 1,
            'n_calendar_days': cal, 'months': round(cal / 30.44, 1),
            'start_equity': round(base, 2), 'end_equity': round(totals[e], 2),
            'period_return': totals[e] / base - 1.0,
            'min_return_in_period': seg_min,
        }

    for i in range(1, n):
        if totals[i] >= totals[anchor] * (1.0 + threshold):
            periods.append(_emit(anchor, i - 1, i))
            anchor = i
    if anchor < n - 1:                      # 尾段未再确认（右截尾）
        periods.append(_emit(anchor, n - 1, None))
    return periods


def compute_dd_interval(dates, totals):
    """逐日权益 → 最大回撤区间（peak→trough）+ 修复日（若有）。"""
    n = len(totals)
    if n == 0:
        return None
    peak_i = 0
    best_dd = 0.0
    best_peak = 0
    best_trough = 0
    for i in range(n):
        if totals[i] > totals[peak_i]:
            peak_i = i
        dd = 1.0 - totals[i] / totals[peak_i]
        if dd > best_dd:
            best_dd = dd
            best_peak = peak_i
            best_trough = i
    recovery = None
    if best_dd > 0:
        target = totals[best_peak]
        for j in range(best_trough, n):
            if totals[j] >= target:
                recovery = dates[j]
                break
    return {
        'max_drawdown': best_dd,
        'peak_date': dates[best_peak], 'trough_date': dates[best_trough],
        'recovery_date': recovery,
        'dd_calendar_days': _cal_days(dates[best_peak], dates[best_trough]) if best_dd > 0 else 0,
        'dd_months': round(_cal_days(dates[best_peak], dates[best_trough]) / 30.44, 1) if best_dd > 0 else 0.0,
        'peak_to_recovery_days': (_cal_days(dates[best_peak], recovery) if recovery else None),
    }


def _run(start, end, pool, params):
    """跑一段回测，返回 (metrics, dates, totals)。口径与第2回一致。"""
    cfg = RunConfig(
        start=start, end=end, cash=CASH, etf_pools=list(pool),
        strategy_params=dict(params),
        use_intraday=True, day_open_source='daily', adj_mode='hfq', output_dir=None,
    )
    for key, value in SLIP_BUY.items():
        setattr(cfg, key, value)
    cfg.intraday_price_mode = PRICE_MODE
    cfg.history_include_today = False
    cfg.rsrs_min_bars = RSRS_MIN_BARS
    res = BacktestEngine(get_ds(), cfg).run()
    m = res.metrics
    ec = res.equity_curve
    dates = [str(d) for d in ec['date'].tolist()]
    totals = [float(v) for v in ec['total'].tolist()]
    return m, dates, totals


def run_year(name, pool_label, year):
    start, end = year_window(year)
    m, dates, totals = _run(start, end, POOLS[pool_label], STRATEGIES[name])
    return {
        'total_return': m.get('total_return', 0.0),
        'max_drawdown': m.get('max_drawdown', 0.0),
        'n_days': m.get('n_days', 0),
        'dd': compute_dd_interval(dates, totals),
        'periods': compute_sub_periods(dates, totals),
    }


def run_continuous(name, pool_label):
    m, dates, totals = _run(START, END, POOLS[pool_label], STRATEGIES[name])
    return {
        'total_return': m.get('total_return', 0.0),
        'max_drawdown': m.get('max_drawdown', 0.0),
        'n_days': m.get('n_days', 0),
        'dd': compute_dd_interval(dates, totals),
        'periods': compute_sub_periods(dates, totals),
    }


def _worker(task):
    name, pool_label, kind, year = task
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        if kind == 'yearly':
            rec = run_year(name, pool_label, year)
        else:
            rec = run_continuous(name, pool_label)
        return task, rec, None
    except Exception:
        import traceback
        return task, None, traceback.format_exc()


def build_tasks():
    tasks = []
    for name in STRATEGIES:
        for pool_label in POOLS:
            for year in YEARS:
                tasks.append((name, pool_label, 'yearly', year))
            tasks.append((name, pool_label, 'continuous', None))
    return tasks


def _check_vs_r2(results):
    """182 条 total_return/max_drawdown 与第2回逐条比对（±0.1pp）。"""
    if not R2_JSON.exists():
        return ['缺第2回 JSON，跳过自检：%s' % R2_JSON.name], 0, 0
    r2 = json.loads(R2_JSON.read_text(encoding='utf-8'))
    ref = {}
    for r in r2['results']:
        ref[(r['strategy'], r['pool'], r['kind'], r['year'])] = r
    lines = []
    n_ok = 0
    n_bad = 0
    for rec in results:
        key = (rec['strategy'], rec['pool'], rec['kind'], rec['year'])
        r = ref.get(key)
        if r is None:
            lines.append('%s ⚠ 第2回无对照' % (key,))
            n_bad += 1
            continue
        d_ret = (rec['total_return'] - r['total_return']) * 100
        d_mdd = (rec['max_drawdown'] - r['max_drawdown']) * 100
        if abs(d_ret) <= 0.1 and abs(d_mdd) <= 0.1:
            n_ok += 1
        else:
            n_bad += 1
            lines.append('%s FAIL ret Δ%+.2fpp mdd Δ%+.2fpp' % (key, d_ret, d_mdd))
    return lines, n_ok, n_bad


def _save(results, errors, t0, partial, check_lines=(), n_ok=0, n_bad=0):
    order = {'%s|%s|%s|%s' % t: i for i, t in enumerate(build_tasks())}

    def _key(rec):
        return order['%s|%s|%s|%s' % (rec['strategy'], rec['pool'], rec['kind'], rec['year'])]

    results = sorted(results, key=_key)
    out = {
        'meta': {
            'round': '第4回：14组×(12单年+1连续)=182条，收益低于4%区间统计（单年 + 跨年连续）',
            'date': '2026-12-08',
            'caliber': 'slip_buy(万1佣金+仅买滑点0.001) + rsrs_min_bars=21 + bar_open + hfq '
                       '+ 引擎默认调度（=第1回基准，与第2回 182 条一致）',
            'start': START, 'end': END, 'cash': CASH,
            'threshold': THRESHOLD,
            'definition': '锚点起 equity>=anchor*1.04 首个交易日为确认日；[锚点日,确认日前一交易日]'
                          '=一段收益持续低于4%区间；确认日权益为新锚点；尾段未达成记 confirmed=false',
            'display_order': ['%s|%s' % (n, p) for n in STRATEGIES for p in POOLS],
            'years': YEARS,
            'partial': partial,
            'elapsed_s': round(time.time() - t0, 1),
            'smoke': SMOKE,
            'r2_check': {'pass': n_ok, 'fail': n_bad, 'detail': check_lines},
        },
        'results': results,
        'errors': errors,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    return results


def main():
    assert_schedule()
    tasks = build_tasks()
    if SMOKE:
        tasks = [('v10.2', 'POOL7', 'yearly', 2022), ('v10.2', 'POOL7', 'continuous', None)]
    total = len(tasks)
    print('第4回：低于4%%区间统计（单年+跨年连续），任务=%d，workers=%d，区间 %s~%s' % (
        total, WORKERS, START, END), flush=True)

    results, errors = [], []
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as ex:
        futures = {ex.submit(_worker, t): t for t in tasks}
        for done, fut in enumerate(as_completed(futures), 1):
            task, rec, err = fut.result()
            name, pool_label, kind, year = task
            if err:
                errors.append({'task': list(map(str, task)), 'error': err[-1600:]})
                print('[FAIL %d/%d] %s %s %s %s' % (done, total, name, pool_label, kind, year), flush=True)
            else:
                item = {'strategy': name, 'pool': pool_label, 'kind': kind, 'year': year}
                item.update(rec)
                results.append(item)
                longest = max(rec['periods'], key=itemgetter('n_calendar_days')) if rec['periods'] else None
                print('[%d/%d] %s|%s %s %s ret=%.1f%% mdd=%.1f%% 区间数=%d 最长=%s (%.0fs)' % (
                    done, total, name, pool_label, kind, year,
                    rec['total_return'] * 100, rec['max_drawdown'] * 100,
                    len(rec['periods']),
                    ('%s~%s %.1f月' % (longest['start_date'], longest['end_date'], longest['months']))
                    if longest else '-',
                    time.time() - t0), flush=True)
            if done % 20 == 0 and not SMOKE:
                _save(results, errors, t0, partial=True)

    check_lines, n_ok, n_bad = ((), 0, 0) if SMOKE else _check_vs_r2(results)
    _save(results, errors, t0, partial=False, check_lines=check_lines, n_ok=n_ok, n_bad=n_bad)
    print('ERRORS=%d / %d' % (len(errors), total), flush=True)
    if not SMOKE:
        print('R2CHECK pass=%d fail=%d' % (n_ok, n_bad), flush=True)
        for line in check_lines[:20]:
            print('CHECK', line, flush=True)
    print('SAVED -> %s' % OUT, flush=True)
    if errors or n_bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
