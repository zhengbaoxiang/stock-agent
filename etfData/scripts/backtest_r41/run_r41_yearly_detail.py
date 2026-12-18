# -*- coding: utf-8 -*-
"""第41回 · 逐年明细对照跑（供「连续 vs 逐年」路径分叉验证）。

用途：对指定 (年份 × 方案) 跑逐年独立回测并落盘每日净值/持仓/成交明细，
      与连续口径同段净值做逐日持仓比对，验证「跨年年界后是否当日重新同步」。

口径与第40回逐年完全一致：close_inclusive（第40回逐年数据使用的取价口径）、
单边滑点 slip_buy（与聚宽贴合口径）。year_window 沿用 r40/r41 公共定义。

用法：
  $env:R41_YD_TASKS='2022:v10.2,2023:v10.2,2024:v10.2,2021:v10.2,2026:v8.2,2026:v7,2024:v10.1'
  python run_r41_yearly_detail.py

产物：
  scripts/backtest_r41/out/year_close_inclusive_{scheme}_{year}_equity.csv / _positions.csv / _trades.csv
  scripts/backtest_r41/r41_yearly_detail_summary.json
"""
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from r41_common import POOL7, assert_schedule, init_worker, get_ds, year_window  # noqa: E402
from r40_common import v8_params, v10_params, merge  # noqa: E402

from backtest.backtest_engine import BacktestEngine, RunConfig  # noqa: E402

HERE = Path(__file__).parent
OUT_DIR = HERE / 'out'
OUT_DIR.mkdir(parents=True, exist_ok=True)
CASH = 100_000.0
PRICE_MODE = 'close_inclusive'   # 第40回逐年口径
COST = {'commission_rate': 1 / 10000, 'min_commission': 0.0,
        'slippage_buy': 0.001, 'slippage_sell': 0.0}   # slip_buy
# RSRS 历史口径：默认钉死 250（第41回逐年产物口径）——
# 第41回起引擎默认已改为 21（聚宽实盘口径），此处显式固定以保证历史产物可复现
RSRS_MIN_BARS = int(os.environ.get('R41_RSRS_MIN_BARS', '250'))

V8_SOFT = v8_params('soft')
STRATEGIES = {
    'v7': {},
    'v8.2': V8_SOFT,
    'v10.1': merge(V8_SOFT, v10_params(days=12, thr=0.0, mode='hard', metric='score')),
    'v10.2': merge(V8_SOFT, v10_params(days=12, thr=-0.03, mode='hard', metric='ret')),
}

_DEFAULT_TASKS = '2022:v10.2,2023:v10.2,2024:v10.2,2021:v10.2,2026:v8.2,2026:v7'


def _parse_tasks():
    raw = os.environ.get('R41_YD_TASKS', _DEFAULT_TASKS)
    tasks, seen = [], set()
    for chunk in raw.split(','):
        chunk = chunk.strip()
        if not chunk:
            continue
        year_s, scheme = chunk.split(':')
        year = int(year_s.strip())
        scheme = scheme.strip()
        if scheme not in STRATEGIES:
            raise SystemExit('未知方案 %s' % scheme)
        if (year, scheme) not in seen:
            seen.add((year, scheme))
            tasks.append((year, scheme))
    return tasks


def _worker(task):
    year, scheme = task
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        start, end = year_window(year)
        cfg = RunConfig(
            start=start, end=end, cash=CASH, etf_pools=list(POOL7),
            strategy_params=dict(STRATEGIES[scheme]),
            use_intraday=True, day_open_source='daily', adj_mode='hfq', output_dir=None,
        )
        for key, value in COST.items():
            setattr(cfg, key, value)
        cfg.intraday_price_mode = PRICE_MODE
        cfg.history_include_today = False
        # RSRS 历史口径：默认钉死 250（第41回产物口径）；第41回起引擎默认已改为 21（聚宽实盘口径）
        cfg.rsrs_min_bars = RSRS_MIN_BARS
        eng = BacktestEngine(get_ds(), cfg)
        res = eng.run()
        tag = 'year_%s_%s_%d' % (PRICE_MODE, scheme, year)
        res.equity_curve.to_csv(OUT_DIR / (tag + '_equity.csv'), index=False)
        res.daily_positions.to_csv(OUT_DIR / (tag + '_positions.csv'), index=False)
        res.trades.to_csv(OUT_DIR / (tag + '_trades.csv'), index=False)
        m = res.metrics
        return {
            'year': year, 'scheme': scheme, 'price_mode': PRICE_MODE,
            'total_return': m.get('total_return'),
            'max_drawdown': m.get('max_drawdown'),
            'max_dd_start': m.get('max_dd_start'),
            'max_dd_end': m.get('max_dd_end'),
            'sharpe': m.get('sharpe'),
            'win_rate': m.get('win_rate'),
            'total_trades': m.get('total_trades'),
            'n_days': m.get('n_days'),
        }, None
    except Exception:
        import traceback
        return None, traceback.format_exc()


def main():
    assert_schedule()
    tasks = _parse_tasks()
    workers = min(6, len(tasks))
    print('逐年明细任务=%d workers=%d' % (len(tasks), workers), flush=True)
    results, errors = [], []
    start = time.time()
    with ProcessPoolExecutor(max_workers=workers, initializer=init_worker) as executor:
        futures = {executor.submit(_worker, task): task for task in tasks}
        for done, future in enumerate(as_completed(futures), 1):
            summary, error = future.result()
            if error:
                errors.append({'task': futures[future], 'error': error[-1600:]})
                print('[FAIL] %s' % (futures[future],), flush=True)
            else:
                results.append(summary)
                print('[%d/%d] y=%d %s ret=%.2f%% mdd=%.2f%% dd=%s~%s (%.0fs)' % (
                    done, len(tasks), summary['year'], summary['scheme'],
                    summary['total_return'] * 100, summary['max_drawdown'] * 100,
                    summary['max_dd_start'], summary['max_dd_end'],
                    time.time() - start), flush=True)

    out = {
        'meta': {
            'round': '第41回：逐年明细对照（连续 vs 逐年路径分叉验证）',
            'cash': CASH, 'pool': 'POOL7', 'price_mode': PRICE_MODE,
            'cost': COST, 'tasks': [list(t) for t in tasks],
            'elapsed_s': round(time.time() - start, 1),
        },
        'results': results,
        'errors': errors,
    }
    (HERE / 'r41_yearly_detail_summary.json').write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print('ERRORS=%d' % len(errors), flush=True)
    print('SAVED -> %s' % (HERE / 'r41_yearly_detail_summary.json'), flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()