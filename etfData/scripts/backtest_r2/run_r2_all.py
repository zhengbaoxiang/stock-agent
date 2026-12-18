# -*- coding: utf-8 -*-
"""第2回：7 方案 × 2 股池（14 组）×（12 逐年 + 1 连续）= 182 条回测。

基准口径（第1回定型，2026-11-13，全部显式钉死，不依赖引擎默认漂移）：
  成本 slip_buy（佣金万1双边 + 仅买入滑点 0.001 + 卖出无滑点）
  RSRS rsrs_min_bars=21（聚宽实盘=去门槛）
  取价 intraday_price_mode='bar_open'（1m bar 起始时刻标注，无前视）
  调度用引擎 RunConfig 默认并断言（10:00止损 / 10:31打分 / 10:33卖 / 10:35买）
  use_intraday=True / day_open_source='daily' / adj_mode='hfq' /
  25日主动力 / 评分(0,5) / 满仓单押 / 逐年独立起跑 10 万 / 连续 20150101~20261030

7 方案（与实盘策略文件一一对应）：
  v7       纯动量，无任何回撤过滤器
  v8_soft  昨收回撤带[-8%,-5%]（先涨>5%门槛）软罚 ×0.2
  v8_hard  昨收回撤带[-8%,-5%]（先涨>5%门槛）硬罚 -11
  v9_soft  今日价回撤带[-8%,-3%]（先涨>5%门槛）软罚 ×0.2
  v9_hard  今日价回撤带[-8%,-3%]（先涨>5%门槛）硬罚 -11
  v10.1    v8_soft + 12日回归动量分<0 硬排除（sm12_t0_hard）
  v10.2    v8_soft + 12日端点收益<-3% 硬排除（ret12_r3_hard）⭐现行实盘

2 股池：POOL7（引擎默认 7 只）/ POOL8（+510180.SH）

锚点自检（第1回基准档案，POOL7 连续，slip_buy+rsrs21+bar_open）：
  v7 9817.2%/24.0%  v8_soft 13670.6%/25.1%  v10.1 13182.6%/17.6%  v10.2 18150.2%/16.6%

用法：
  python scripts/backtest_r2/run_r2_all.py            # 全量 182 条
  R2_SMOKE=1 python scripts/backtest_r2/run_r2_all.py # 冒烟：1 条逐年（v7/POOL7/2015）
  R2_WORKERS=4                                        # 并行进程数（默认 4）
产物：docs/data/第2回_7方案2池_182回测_20261113.json
"""
import json
import os
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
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
    RunConfig, BacktestEngine, assert_schedule, get_ds, init_worker, run_one,
)
from r40_common import v8_params, v9_params, v10_params, merge  # noqa: E402

START = '20150101'
END = DATA_END                      # 20261030
WORKERS = int(os.environ.get('R2_WORKERS', '4'))
SMOKE = os.environ.get('R2_SMOKE', '0') == '1'
OUT = REPO / 'docs' / 'data' / '第2回_7方案2池_182回测_20261113.json'

# ── 基准成本口径（第1回定型：slip_buy）──
SLIP_BUY = {'commission_rate': 1 / 10000, 'min_commission': 0.0,
            'slippage_buy': 0.001, 'slippage_sell': 0.0}
RSRS_MIN_BARS = 21
PRICE_MODE = 'bar_open'

V8_SOFT = v8_params('soft')
STRATEGIES = {
    'v7': {},
    'v8_soft': V8_SOFT,
    'v8_hard': v8_params('hard'),
    'v9_soft': v9_params('soft'),
    'v9_hard': v9_params('hard'),
    'v10.1': merge(V8_SOFT, v10_params(days=12, thr=0.0, mode='hard', metric='score')),
    'v10.2': merge(V8_SOFT, v10_params(days=12, thr=-0.03, mode='hard', metric='ret')),
}
POOLS = {'POOL7': POOL7, 'POOL8': POOL8}

# 第1回基准锚点（POOL7 连续）：name -> (total_return%, max_drawdown%)
ANCHORS = {
    'v7': (9817.2, 24.0),
    'v8_soft': (13670.6, 25.1),
    'v10.1': (13182.6, 17.6),
    'v10.2': (18150.2, 16.6),
}
ANCHOR_TOL_PP = 0.1


def run_continuous(pool, params):
    """连续 20150101~20261030 单次回测（口径与 run_r40_continuous 一致，成本显式钉死）。"""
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
    m = eng.run().metrics
    return {
        'total_return': m.get('total_return', 0.0),
        'annual_return': m.get('annual_return', 0.0),
        'max_drawdown': m.get('max_drawdown', 0.0),
        'max_dd_start': m.get('max_dd_start'),
        'max_dd_end': m.get('max_dd_end'),
        'sharpe': m.get('sharpe', 0.0),
        'win_rate': m.get('win_rate', 0.0),
        'n_trades': m.get('total_trades', 0),
        'n_days': m.get('n_days', 0),
    }


def _worker(task):
    """task = (name, pool_label, kind, year)；kind ∈ {'yearly','continuous'}"""
    name, pool_label, kind, year = task
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    try:
        params = STRATEGIES[name]
        pool = POOLS[pool_label]
        if kind == 'yearly':
            m = run_one(year, pool, params, cost=dict(SLIP_BUY),
                        intraday_price_mode=PRICE_MODE, rsrs_min_bars=RSRS_MIN_BARS)
            m = {k: v for k, v in m.items() if k != 'diag'}
        else:
            m = run_continuous(pool, params)
        return task, m, None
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


def main():
    assert_schedule()
    tasks = build_tasks()
    if SMOKE:
        tasks = [('v7', 'POOL7', 'yearly', 2015)]
    total = len(tasks)
    print('第2回全矩阵：任务=%d，workers=%d，口径 slip_buy+rsrs%d+%s，区间 %s~%s' % (
        total, WORKERS, RSRS_MIN_BARS, PRICE_MODE, START, END), flush=True)

    results, errors = [], []
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=WORKERS, initializer=init_worker) as ex:
        futures = {ex.submit(_worker, t): t for t in tasks}
        for done, fut in enumerate(as_completed(futures), 1):
            task, m, err = fut.result()
            name, pool_label, kind, year = task
            if err:
                errors.append({'task': list(map(str, task)), 'error': err[-1600:]})
                print('[FAIL %d/%d] %s %s %s %s' % (done, total, name, pool_label, kind, year), flush=True)
            else:
                rec = {'strategy': name, 'pool': pool_label, 'kind': kind, 'year': year}
                rec.update(m)
                results.append(rec)
                print('[%d/%d] %s %s %s %s ret=%.2f%% mdd=%.2f%% (%.0fs)' % (
                    done, total, name, pool_label, kind, year,
                    m['total_return'] * 100, m['max_drawdown'] * 100, time.time() - t0), flush=True)
            if done % 20 == 0 and not SMOKE:
                _save(results, errors, t0, partial=True)

    _save(results, errors, t0, partial=False)
    print('ERRORS=%d / %d' % (len(errors), total), flush=True)
    if errors:
        raise SystemExit(1)


def _save(results, errors, t0, partial):
    anchor_report = _check_anchors(results)
    out = {
        'meta': {
            'round': '第2回：7方案×2股池×(12逐年+1连续)=182条',
            'date': '2026-11-13',
            'caliber': 'slip_buy(万1佣金+仅买滑点0.001) + rsrs_min_bars=21 + bar_open + hfq + 引擎默认调度',
            'start': START, 'end': END, 'cash': CASH,
            'strategies': {k: v for k, v in STRATEGIES.items()},
            'pools': {k: list(v) for k, v in POOLS.items()},
            'years': YEARS,
            'partial': partial,
            'elapsed_s': round(time.time() - t0, 1),
        },
        'results': results,
        'errors': errors,
        'anchor_check': anchor_report,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    if not partial:
        print('SAVED -> %s' % OUT, flush=True)
        for line in anchor_report:
            print('ANCHOR', line, flush=True)


def _check_anchors(results):
    """POOL7 连续 4 方案 vs 第1回基准档案（±0.1pp）。"""
    report = []
    cont = {(r['strategy'], r['pool']): r for r in results if r['kind'] == 'continuous'}
    for name, (exp_ret, exp_mdd) in ANCHORS.items():
        r = cont.get((name, 'POOL7'))
        if r is None:
            continue
        got_ret = r['total_return'] * 100
        got_mdd = r['max_drawdown'] * 100
        d_ret = got_ret - exp_ret
        d_mdd = got_mdd - exp_mdd
        ok = abs(d_ret) <= ANCHOR_TOL_PP and abs(d_mdd) <= ANCHOR_TOL_PP
        report.append('%s POOL7连续 ret=%.1f%%(基准%.1f%%,Δ%+.1fpp) mdd=%.1f%%(基准%.1f%%,Δ%+.1fpp) %s' % (
            name, got_ret, exp_ret, d_ret, got_mdd, exp_mdd, d_mdd, 'PASS' if ok else 'FAIL'))
    return report


if __name__ == '__main__':
    main()
