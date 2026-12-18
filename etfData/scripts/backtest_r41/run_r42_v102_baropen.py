# -*- coding: utf-8 -*-
"""第42回 · v10.2 用修复后 1min 开盘价（bar_open）重跑连续 12 年。

背景：
  第41回把 1m 取价从「任务时刻+59s 的 bar close」修成「任务时刻那根 bar 的 open」
  (intraday_price_mode='bar_open')，并发现该修复没消掉 v10.2 对聚宽的回撤残差
  (bar_open 下 +5.93pp vs close_inclusive 下 +5.44pp)。
  本回单独把 v10.2 拉出来，用最新 1m 数据 + bar_open 口径独立重跑连续 12 年，
  复核收益/回撤，并与第41回 summary 逐位对账（确认引擎未漂移）。

口径（与第41回连续口径逐字一致）：
  区间 20150101~20261030 / 初始 10 万 / POOL7 / use_intraday=True /
  day_open_source='daily' / adj_mode='hfq' / 25 日主动力 / 评分(0,5) / 满仓单押 /
  调度 RunConfig 默认（10:00 止损 / 10:31 打分 / 10:33 卖 / 10:35 买）

策略：v10.2 = v8.2 软回撤 + ret12_r3 短期动量硬排
  v8_params('soft') ⊕ v10_params(days=12, thr=-0.03, mode='hard', metric='ret')

产物：
  scripts/backtest_r41/r42_v102_baropen_summary.json   （本次结果 + 与第41回对账）
  scripts/backtest_r41/out/r42_baropen_{caliber}_equity.csv  （每日净值）

环境变量：
  R42_WORKERS   并行进程数（默认 4）
  R42_CALIBERS  成本口径，逗号分隔（默认全部 5 档）
"""
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from r41_common import POOL7, assert_schedule, init_worker, get_ds  # noqa: E402
from r40_common import v8_params, v10_params, merge  # noqa: E402

from backtest.backtest_engine import BacktestEngine, RunConfig  # noqa: E402

OUT_DIR = HERE / 'out'
OUT_DIR.mkdir(parents=True, exist_ok=True)
START = os.environ.get('R42_START', '20150101')
END = os.environ.get('R42_END', '20261030')
TAG = '%s_%s' % (START, END)
CASH = 100_000.0
WORKERS = int(os.environ.get('R42_WORKERS', '4'))
PRICE_MODE = 'bar_open'
# RSRS 历史口径：默认钉死 250（与第41回连续产物 rsrs250 档对账）——
# 第41回起引擎默认已改为 21（聚宽实盘口径），可用 R42_RSRS_MIN_BARS=21 切换
RSRS_MIN_BARS = int(os.environ.get('R42_RSRS_MIN_BARS', '250'))

V8_SOFT = v8_params('soft')
STRATEGY = merge(V8_SOFT, v10_params(days=12, thr=-0.03, mode='hard', metric='ret'))

CALIBERS = {
    'nocost': {'commission_rate': 0.0, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.0},
    'comm_only': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.0},
    'slip_buy': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.0},
    'slip_sell': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.001},
    'slip_both': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.001},
}


def _parse_list(env_name, default):
    raw = os.environ.get(env_name, default)
    return [x.strip() for x in raw.split(',') if x.strip()]


def _worker(caliber):
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        cfg = RunConfig(
            start=START, end=END, cash=CASH, etf_pools=list(POOL7),
            strategy_params=dict(STRATEGY),
            use_intraday=True, day_open_source='daily', adj_mode='hfq', output_dir=None,
        )
        for key, value in CALIBERS[caliber].items():
            setattr(cfg, key, value)
        cfg.intraday_price_mode = PRICE_MODE
        cfg.history_include_today = False
        cfg.rsrs_min_bars = RSRS_MIN_BARS
        eng = BacktestEngine(get_ds(), cfg)
        res = eng.run()
        res.equity_curve.to_csv(OUT_DIR / ('r42_%s_baropen_%s_equity.csv' % (TAG, caliber)), index=False)
        res.daily_positions.to_csv(OUT_DIR / ('r42_%s_baropen_%s_positions.csv' % (TAG, caliber)), index=False)
        res.trades.to_csv(OUT_DIR / ('r42_%s_baropen_%s_trades.csv' % (TAG, caliber)), index=False)
        m = res.metrics
        return {
            'price_mode': PRICE_MODE, 'scheme': 'v10.2', 'caliber': caliber,
            'total_return': m.get('total_return'),
            'annual_return': m.get('annual_return'),
            'max_drawdown': m.get('max_drawdown'),
            'max_dd_start': m.get('max_dd_start'),
            'max_dd_end': m.get('max_dd_end'),
            'sharpe': m.get('sharpe'),
            'calmar': m.get('calmar'),
            'win_rate': m.get('win_rate'),
            'total_trades': m.get('total_trades'),
            'n_days': m.get('n_days'),
        }, None
    except Exception:
        import traceback
        return None, traceback.format_exc()


def _load_r41_baropen():
    """第41回 summary 里 bar_open × v10.2 的历史结果，用于对账"""
    p = HERE / 'r41_continuous_summary.json'
    if not p.exists():
        return {}
    s = json.loads(p.read_text(encoding='utf-8'))
    out = {}
    for r in s.get('results', []):
        if r.get('price_mode') == 'bar_open' and r.get('scheme') == 'v10.2':
            out[r.get('caliber')] = r
    return out


def main():
    assert_schedule()
    calibers = _parse_list('R42_CALIBERS', 'nocost,comm_only,slip_buy,slip_sell,slip_both')
    print('第42回 v10.2 · %s 取价 · 连续 %s~%s · POOL7 · 成本口径 %s · workers=%d' % (
        PRICE_MODE, START, END, calibers, WORKERS), flush=True)
    results, errors = [], []
    start = time.time()
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as executor:
        futures = {executor.submit(_worker, cal): cal for cal in calibers}
        for done, future in enumerate(as_completed(futures), 1):
            summary, error = future.result()
            if error:
                errors.append({'task': futures[future], 'error': error[-1600:]})
                print('[FAIL] %s' % (futures[future],), flush=True)
            else:
                results.append(summary)
                print('[%d/%d] %s ret=%.4f%% mdd=%.4f%% (%.0fs)' % (
                    done, len(futures), summary['caliber'],
                    summary['total_return'] * 100, summary['max_drawdown'] * 100,
                    time.time() - start), flush=True)

    order = {c: i for i, c in enumerate(CALIBERS)}
    results.sort(key=lambda r: order.get(r['caliber'], 99))

    # 与第41回同口径结果对账（确认引擎未漂移、结果可复现）
    r41 = _load_r41_baropen()
    crosscheck = []
    for r in results:
        old = r41.get(r['caliber'])
        if not old:
            continue
        crosscheck.append({
            'caliber': r['caliber'],
            'r42_ret': r['total_return'], 'r41_ret': old.get('total_return'),
            'ret_diff_pp': (r['total_return'] - old.get('total_return')) * 100,
            'r42_mdd': r['max_drawdown'], 'r41_mdd': old.get('max_drawdown'),
            'mdd_diff_pp': (r['max_drawdown'] - old.get('max_drawdown')) * 100,
            'r42_dd_start': r.get('max_dd_start'), 'r41_dd_start': old.get('max_dd_start'),
            'r42_dd_end': r.get('max_dd_end'), 'r41_dd_end': old.get('max_dd_end'),
            'r42_trades': r.get('total_trades'), 'r41_trades': old.get('total_trades'),
        })

    out = {
        'meta': {
            'round': '第42回：v10.2 修复后 1min 开盘价(bar_open) 连续 12 年重跑',
            'strategy': 'v10.2 = v8.2软回撤 + ret12_r3短期动量硬排(days=12,thr=-0.03,mode=hard,metric=ret)',
            'price_mode': PRICE_MODE,
            'start': START, 'end': END, 'cash': CASH, 'pool': 'POOL7',
            'calibers': calibers,
            'data_dir': str((HERE.parents[1] / 'backtest' / 'data' / 'etf_1min').resolve()),
            'elapsed_s': round(time.time() - start, 1),
        },
        'results': results,
        'crosscheck_vs_r41': crosscheck,
        'errors': errors,
    }
    (HERE / ('r42_v102_baropen_%s_summary.json' % TAG)).write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print('ERRORS=%d' % len(errors), flush=True)
    print('SAVED -> %s' % (HERE / ('r42_v102_baropen_%s_summary.json' % TAG)), flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
