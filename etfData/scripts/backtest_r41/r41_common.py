# -*- coding: utf-8 -*-
"""第41回公共模块 · 修复 1m 取价口径后重跑第40回（交叉验证）。

★ 本回修复的唯一变量：盘中取价口径（其余口径与第40回逐字一致）

问题（第40回追查聚宽差异时发现）：
  本地 1m 数据按**起始时刻**标注 —— 标签 09:30 的 bar 含开盘集合竞价、标签 15:00 的 bar 是收盘集合竞价，
  故标签 10:31 的 bar 覆盖 [10:31:00, 10:31:59)。
  而旧引擎 `get_intraday_bar` 取「标签 ≤ 任务时刻的最后一根 bar 的 close」，
  等于用**任务时刻 +59 秒**的价格做决策（轻微前视），且 cum_vol 把当分钟成交量算进"当日累计量"。

修复：
  intraday_price_mode = 'bar_open'
  · 取价 = 标签恰为任务时刻那根 bar 的 **open**（= 该分钟首笔成交价 = 聚宽 get_current_data().last_price 量级）
  · cum_vol 只累加 index < 任务时刻 的分钟（当前分钟成交量此刻尚未产生）

其余口径（与第40回一致，便于交叉验证）：
  调度 RunConfig 默认 / 10:00止损 10:31打分 10:33卖 10:35买 / use_intraday=True /
  day_open_source='daily' / adj_mode='hfq' / 25日主动力 / 评分(0,5) / 满仓单押 /
  逐年独立起跑 10 万 / 2015~2026 / data_end=20261030 / POOL7 + POOL8

成本口径：
  nocost   佣金0 + 无滑点（与第40回主实验同口径，用于隔离"取价修复"这一个变量）
  slip_buy 佣金万1双向 + 仅买侧 0.001（聚宽实测贴近口径，用于与聚宽对齐）
"""
import os
import sys
from pathlib import Path

R40_DIR = Path(__file__).resolve().parent.parent / 'backtest_r40'
if str(R40_DIR) not in sys.path:
    sys.path.insert(0, str(R40_DIR))

from r40_common import (  # noqa: E402
    POOL7, POOL8, YEARS, CASH, DATA_ROOT, DATA_END,
    RunConfig, BacktestEngine, ParquetDataSource, strategy_body,
    assert_schedule, get_ds, init_worker, year_window,
    v8_params, v9_params, v10_params, merge, cum_of, annual_of, summarize,
)
from r39_common import run_one as _run_one  # noqa: E402

PRICE_MODE = 'bar_open'

# ── RSRS 最少历史根数（第41回第二变量）──
#   250（默认 = 历史口径）：历史不足 250 根 → RSRS 返回 None → 该标的被整条剔除
#   21 （修复档）        ：历史 ≥21 根即用可得根数降级计算，不再把新上市标的整年剔除
# 由环境变量 R41_RSRS_MIN_BARS 控制（逗号分隔可跑多档），默认只跑 250（与第40回逐位一致）。
RSRS_MIN_BARS_LIST = [int(x) for x in
                      os.environ.get('R41_RSRS_MIN_BARS', '250').split(',') if x.strip()]

COST_CALIBERS = {
    'nocost': {'commission_rate': 0.0, 'min_commission': 0.0, 'slippage_buy': 0.0, 'slippage_sell': 0.0},
    'slip_buy': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.0},
    'slip_both': {'commission_rate': 1 / 10000, 'min_commission': 0.0, 'slippage_buy': 0.001, 'slippage_sell': 0.001},
}


def run_one41(year, pool, params, cost=None, rsrs_min_bars=250):
    """第41回单年回测：固定 bar_open 取价口径（修复后）+ 可选 RSRS 修复档。

    rsrs_min_bars: 250 = 历史口径（逐位复现旧行为）；21 = 修复档（降级计算）。
    """
    return _run_one(year, pool, params, cost=COST_CALIBERS['nocost'] if cost is None else cost,
                    intraday_price_mode=PRICE_MODE, rsrs_min_bars=rsrs_min_bars)


# ── 第40回阶段A 等价配置（短期动量窗口扩展 10/12 日，ret+score 口径）──

def thr_tag(t):
    return 'r0' if t == 0.0 else ('r3' if t == -0.03 else 'r5')


def days_configs():
    """与 run_r40_days.py::build_configs 完全一致的 16 组"""
    cfgs = []
    for d in (10, 12):
        for t in (0.0, -0.03, -0.05):
            for m in ('hard', 'soft'):
                cfgs.append(('ret%d_%s_%s' % (d, thr_tag(t), m), {
                    'short_mom_filter_enable': True,
                    'short_mom_metric': 'ret',
                    'short_mom_days': d,
                    'short_mom_threshold': t,
                    'short_mom_penalty_mode': m,
                }))
    for d in (10, 12):
        for m in ('hard', 'soft'):
            cfgs.append(('sm%d_t0_%s' % (d, m), {
                'short_mom_filter_enable': True,
                'short_mom_metric': 'score',
                'short_mom_days': d,
                'short_mom_threshold': 0.0,
                'short_mom_penalty_mode': m,
            }))
    return cfgs


# ── 第40回阶段B 等价配置（v8/v9/v10 交互矩阵 11 组）──

def matrix_configs(v10_label='sm12_t0_hard', v10_metric='score', v10_days=12, v10_thr=0.0):
    """与 run_r40_matrix.py::build_configs 等价；v10 参数默认取第40回选优结果 sm12_t0_hard。"""
    p10h = v10_params(days=v10_days, thr=v10_thr, mode='hard', metric=v10_metric)
    p10s = v10_params(days=v10_days, thr=v10_thr, mode='soft', metric=v10_metric)
    return [
        ('BASE', {}),
        ('v8_soft', v8_params('soft')),
        ('v8_hard', v8_params('hard')),
        ('v9_soft', v9_params('soft')),
        ('v9_hard', v9_params('hard')),
        ('v10_hard', p10h),
        ('v10_soft', p10s),
        ('10.8', merge(v8_params('soft'), p10h)),
        ('10.8h', merge(v8_params('hard'), p10h)),
        ('10.9', merge(v9_params('soft'), p10h)),
        ('10.9h', merge(v9_params('hard'), p10h)),
    ]


# ── 第40回三方案组合等价配置（v8_soft × 三种短期动量）──

def three_configs():
    """与 run_r40_v8soft_three.py::configs 等价"""
    v8soft = v8_params('soft')
    return [
        ('v8_soft', v8soft),
        ('10.8_ret12_r3_hard', merge(v8soft, v10_params(days=12, thr=-0.03, mode='hard', metric='ret'))),
        ('10.8_ret15_r3_hard', merge(v8soft, v10_params(days=15, thr=-0.03, mode='hard', metric='ret'))),
        ('10.8_sm12_t0_hard', merge(v8soft, v10_params(days=12, thr=0.0, mode='hard', metric='score'))),
    ]
