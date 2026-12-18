# -*- coding: utf-8 -*-
"""第40回补充：连续 2015-2026 单次回测（与聚宽连续回测同口径）。

用途：本地此前的回测都是「逐年独立起跑」，记录的是各年最大回撤；
      聚宽给的是「全区间连续净值最大回撤」（可跨年），两者不可直接比。
      本脚本按连续区间跑一次，直接产出 累计收益 + 全区间最大回撤 + 夏普。

口径：RunConfig 默认调度 / 10:00止损 10:31打分 10:33卖 10:35买 / intraday /
      day_open_source='daily' / hfq / 25日主动力 / 评分(0,5) / 满仓单押 /
      初始 10 万 / 20150101~20261030 / POOL7

成本口径由 CALIBERS 指定；默认跑 5 种，用于与聚宽实测逐方案对齐。
"""
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from r40_common import (POOL7, RunConfig, BacktestEngine, assert_schedule, init_worker,  # noqa: E402
                        get_ds, v8_params, v10_params, merge)

HERE = Path(__file__).parent
# 产物路径：R40_OUT 可给绝对路径（相对路径则落在本脚本目录）
_OUT_PATH = Path(os.environ.get('R40_OUT', 'r40_continuous.json'))
OUT = _OUT_PATH if _OUT_PATH.is_absolute() else HERE / _OUT_PATH
WORKERS = int(os.environ.get('R40_WORKERS', '4'))
START = '20150101'
END = '20261030'
CASH = 100_000.0

V8_SOFT = v8_params('soft')
STRATEGIES = {
    'v7': {},
    'v8.2': V8_SOFT,
    'v10.1': merge(V8_SOFT, v10_params(days=12, thr=0.0, mode='hard', metric='score')),
    'v10.2': merge(V8_SOFT, v10_params(days=12, thr=-0.03, mode='hard', metric='ret')),
}
CALIBERS = {
    'nocost': {'commission_rate': 0.0, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.0},
    'comm_only': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.0},
    'slip_buy': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.0},
    'slip_sell': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.001},
    'slip_both': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.001},
}
ONLY = os.environ.get('R40_CALIBERS', 'slip_buy')
ONLY_LIST = [c.strip() for c in ONLY.split(',') if c.strip()]
# 盘中取价模式 + 历史含当日 bar（聚宽对齐开关）
PRICE_MODE = os.environ.get('R40_PRICE_MODE', 'bar_open')
HISTORY_INCLUDE_TODAY = os.environ.get('R40_HISTORY_INCLUDE_TODAY', '0') == '1'
OUT_NAME = os.environ.get('R40_OUT', 'r40_continuous.json')
# RSRS 最少历史根数档位：21=基准口径（聚宽实盘=去门槛）/ 250=历史口径（逐位复现旧锚点）
RSRS_MIN_BARS_LIST = [int(x) for x in
                      os.environ.get('R40_RSRS_MIN_BARS', '21').split(',') if x.strip()]


def _worker(task):
    name, caliber, rsrs_min_bars = task
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        cfg = RunConfig(
            start=START, end=END, cash=CASH, etf_pools=list(POOL7),
            strategy_params=dict(STRATEGIES[name]),
            use_intraday=True, day_open_source='daily', adj_mode='hfq', output_dir=None,
        )
        for key, value in CALIBERS[caliber].items():
            setattr(cfg, key, value)
        cfg.intraday_price_mode = PRICE_MODE
        cfg.history_include_today = HISTORY_INCLUDE_TODAY
        cfg.rsrs_min_bars = rsrs_min_bars
        eng = BacktestEngine(get_ds(), cfg)
        res = eng.run()
        m = res.metrics
        return name, caliber, rsrs_min_bars, {
            'total_return': m.get('total_return', 0.0),
            'annual_return': m.get('annual_return', 0.0),
            'max_drawdown': m.get('max_drawdown', 0.0),
            'max_dd_start': m.get('max_dd_start'),
            'max_dd_end': m.get('max_dd_end'),
            'sharpe': m.get('sharpe', 0.0),
            'win_rate': m.get('win_rate', 0.0),
            'total_trades': m.get('total_trades', 0),
            'n_days': m.get('n_days', 0),
        }, None
    except Exception:
        import traceback
        return name, caliber, rsrs_min_bars, None, traceback.format_exc()


def main():
    assert_schedule()
    tasks = [(name, caliber, rsrs) for name in STRATEGIES for caliber in ONLY_LIST
             for rsrs in RSRS_MIN_BARS_LIST]
    print('连续回测组合=%d，区间 %s~%s，workers=%d，RSRS档=%s' % (
        len(tasks), START, END, WORKERS, RSRS_MIN_BARS_LIST), flush=True)
    results, errors = {}, []
    start = time.time()
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as executor:
        futures = {executor.submit(_worker, task): task for task in tasks}
        for done, future in enumerate(as_completed(futures), 1):
            name, caliber, rsrs_min_bars, result, error = future.result()
            if error:
                errors.append({'name': name, 'caliber': caliber, 'rsrs_min_bars': rsrs_min_bars,
                               'error': error[-1600:]})
                print('[FAIL] %s %s rsrs=%d' % (name, caliber, rsrs_min_bars), flush=True)
            else:
                key = '%s|%s' % (name, caliber)
                if len(RSRS_MIN_BARS_LIST) > 1:
                    key = '%s|rsrs%d' % (key, rsrs_min_bars)
                results[key] = result
                print('[%d/%d] %s %s rsrs=%d ret=%.4f%% mdd=%.4f%% (%.0fs)' % (
                    done, len(tasks), name, caliber, rsrs_min_bars, result['total_return'] * 100,
                    result['max_drawdown'] * 100, time.time() - start), flush=True)

    out = {
        'meta': {
            'round': '第1回基准：连续 2015-2026 单次回测（slip_buy + rsrs21 + bar_open）',
            'start': START, 'end': END, 'cash': CASH, 'pool': 'POOL7',
            'calibers': {c: CALIBERS[c] for c in ONLY_LIST},
            'intraday_price_mode': PRICE_MODE,
            'history_include_today': HISTORY_INCLUDE_TODAY,
            'rsrs_min_bars_list': RSRS_MIN_BARS_LIST,
            'elapsed_s': round(time.time() - start, 1),
        },
        'results': results,
        'errors': errors,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
    print('ERRORS=%d' % len(errors), flush=True)
    print('SAVED -> %s' % OUT, flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
