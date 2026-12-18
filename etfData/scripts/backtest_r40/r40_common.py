# -*- coding: utf-8 -*-
"""第40回公共模块 · v10 选优 + v8/v9/v10 交互矩阵

复用第39回基础（r39_common）：口径断言 / CachedDS 预载复用 / 池定义 / 逐年独立起跑。

★ 口径统一（本回起强制）：
  历史第35~38回的"12年几何"= **累计收益率** cum = prod(1+r) - 1（A_v8软P7 = 20240.97%）
  本回起所有收益指标一律用累计口径，并额外给出"年化几何" = cum^(1/n) - 1 作为辅助列。
  两者关系：cum_annual = prod(1+r)^(1/n) - 1
"""
import sys
from pathlib import Path

R39_DIR = Path(__file__).resolve().parent.parent / 'backtest_r39'
if str(R39_DIR) not in sys.path:
    sys.path.insert(0, str(R39_DIR))

from r39_common import (  # noqa: E402
    POOL7, POOL8, YEARS, CASH, DATA_ROOT, DATA_END,
    RunConfig, BacktestEngine, ParquetDataSource, strategy_body,
    assert_schedule, get_ds, init_worker, year_window, run_one,
)


def cum_of(rets):
    """累计收益率（历史口径）：prod(1+r) - 1"""
    p = 1.0
    for r in rets:
        p *= (1.0 + r)
    return p - 1.0


def annual_of(rets):
    """年化几何：prod(1+r)^(1/n) - 1（注意：要用乘积本身，不能用已减1的 cum）"""
    if not rets:
        return 0.0
    p = 1.0
    for r in rets:
        p *= (1.0 + r)
    return p ** (1.0 / len(rets)) - 1.0


def summarize(yearly):
    """一组配置的逐年结果 → 汇总（累计口径为主 + 年化辅助）"""
    rets = [y['total_return'] for y in yearly]
    mdds = [y['max_drawdown'] for y in yearly]
    return {
        'cum': cum_of(rets),              # 累计收益率（历史口径，主指标）
        'annual': annual_of(rets),        # 年化几何（辅助）
        'avg_mdd': sum(mdds) / len(mdds) if mdds else 0.0,
        'worst_mdd': max(mdds) if mdds else 0.0,
        'worst_year_ret': min(rets) if rets else 0.0,
        'pos_years': sum(1 for r in rets if r > 0),
        'n_years': len(rets),
        'total_triggers': sum(y.get('trigger_count', 0) for y in yearly),
    }


# ── 三个过滤器的标准参数组（可组合）──

def v8_params(mode='soft'):
    """v8 = 回撤过滤器（实盘三版口径：v8 昨收回撤 + 窄带[-8,-5]）"""
    return {
        'pullback_filter_enable': True,
        'pullback_metric_version': 'v8',
        'pullback_penalty_mode': mode,
        'pullback_lo': -0.08,
        'pullback_hi': -0.05,
    }


def v9_params(mode='soft', lo=-0.08, hi=-0.03):
    """v9 = 回撤过滤器（今日价回撤 + 浅带[-8,-3]，第38回震荡市冠军口径）"""
    return {
        'pullback_filter_enable': True,
        'pullback_metric_version': 'v9',
        'pullback_penalty_mode': mode,
        'pullback_lo': lo,
        'pullback_hi': hi,
    }


def v10_params(days=15, thr=-0.03, mode='hard', metric='ret'):
    """v10 = 短期动量过滤器（第39回选优结论：ret 口径 · 15 日 · 跌幅>3% · 硬排除）"""
    return {
        'short_mom_filter_enable': True,
        'short_mom_metric': metric,
        'short_mom_days': days,
        'short_mom_threshold': thr,
        'short_mom_penalty_mode': mode,
    }


def merge(*dicts):
    """合并多组策略参数（后写覆盖先写）"""
    out = {}
    for d in dicts:
        out.update(d)
    return out
