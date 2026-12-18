# -*- coding: utf-8 -*-
"""第39回公共模块 · v7 + 短期动量过滤专项

铁律：
  · 时点严禁硬编码 SCHEDULE —— 必须用引擎 RunConfig 默认（拍板 10:33 卖 / 10:35 买），并断言
  · 回测口径：use_intraday=True / day_open_source='daily' / adj_mode='hfq'
              动量 25 日 / 评分区间 (0,5) / 满仓单押 / 每年独立起跑 10 万
              data_end=20261030 / 2015~2026
"""
import sys
import time
from pathlib import Path

REPO = Path(r'D:\my\stock-agent\etfData')
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backtest.backtest_engine import BacktestEngine, RunConfig, ETF_POOLS  # noqa: E402
from backtest.data_source import ParquetDataSource  # noqa: E402
from backtest import strategy_body  # noqa: E402

DATA_ROOT = REPO / 'backtest' / 'data'
DATA_END = '20261030'
YEARS = list(range(2015, 2027))
CASH = 100_000.0

POOL7 = list(ETF_POOLS)                # 引擎默认 7 只 = 实盘常驻池
POOL8 = POOL7 + ['510180.SH']          # 第35/38回口径：+510180（熊市预案首选）
FULL_POOL = POOL8                      # 预载全集：两个池都在其中，保证内存命中


class CachedDS(ParquetDataSource):
    """预载复用版数据源。

    引擎每次 run() 都会重新 preload_daily + preload_intraday，1m parquet 重读代价极高
    （第39回实测：单组约 25s，其中绝大部分是重复预载）。
    这里让 1d/1m 各只读一次 parquet，跨年份、跨配置复用。

    安全性：
      · hfq 模式下 _apply_adj_frame 用 k = adj_factor（与 end 参数无关），
        故 preload_daily 缓存与逐年 end 无关，结果逐位一致。
      · 1m 全区间预载覆盖 2015-01-01 ~ 2026-10-30，各年切片只是取用区间不同。
    """

    def __init__(self, root, adj_mode='hfq'):
        super().__init__(root, adj_mode=adj_mode)
        self._daily_done = False
        self._intraday_done = False
        self._intraday_count = 0

    def preload_daily(self, codes, end=None):
        if self._daily_done:
            return len(FULL_POOL)
        n = super().preload_daily(list(FULL_POOL), end='20261030')
        self._daily_done = True
        return n

    def preload_intraday(self, codes, start=None, end=None):
        if self._intraday_done:
            return self._intraday_count
        self._intraday_count = super().preload_intraday(
            list(FULL_POOL), start='20150101', end='20261030')
        self._intraday_done = True
        return self._intraday_count


_DS = None


def get_ds():
    """进程内单例数据源（配合多进程 worker：每进程一份）"""
    global _DS
    if _DS is None:
        _DS = CachedDS(str(DATA_ROOT), adj_mode='hfq')
    return _DS


def init_worker():
    """ProcessPoolExecutor initializer：预热本进程的数据源"""
    get_ds()

# 时点校验：直接用引擎默认 schedule，不在本文件硬编码任何时点
def assert_schedule():
    """校验引擎默认 schedule = 拍板值 10:33 卖 / 10:35 买。
    本模块不构造、不覆盖 schedule，只读引擎默认并断言，防止引擎默认被改后静默跑偏。"""
    sched = RunConfig().schedule
    mapping = {task: t for t, task in sched}
    assert mapping.get('sell') == '10:33', 'sell 时点必须为 10:33（拍板值），当前=%s' % sched
    assert mapping.get('buy') == '10:35', 'buy 时点必须为 10:35（拍板值），当前=%s' % sched
    return sched


def year_window(year):
    """自然年窗口；最后一年截到 DATA_END"""
    start = '%d0101' % year
    end = '%d1231' % year
    if year == YEARS[-1]:
        end = DATA_END
    return start, end


def run_one(year, pool, params, collect_diag=False, cost=None, history_include_today=False,
            intraday_price_mode='bar_open', rsrs_min_bars=250):
    """跑单年回测。params = strategy_params 覆盖字典。返回关键指标。

    cost: 可选成本覆盖 dict（commission_rate / min_commission / slippage_buy / slippage_sell）。
          不传 = 显式钉死历史口径（万1佣金 + 双边 0.001 固定滑点，与聚宽 fund 口径一致；
                slippage_sell 钉回 0.001，不再跟随引擎 RunConfig 默认 slip_buy"卖出无滑点"，第1回基准起）；
          传 {'commission_rate': 0, 'slippage_buy': 0, 'slippage_sell': 0} = 无成本口径（复现历史基线）。
    history_include_today: True = 历史日线末根替换为任务时刻现价（模拟聚宽 attribute_history 含当日 bar）。
    intraday_price_mode: 盘中取价口径。默认 'bar_open' = 第41回起引擎默认（1m bar 按起始时刻标注，
            取任务时刻那根 bar 的 open，无 +59s 前视）；显式传 'close_inclusive' = 第35~40回原始口径。
    rsrs_min_bars: RSRS 阈值计算所需最少历史日根数（第41回新增）。
          默认 250 = 历史锚点口径（显式钉死，逐位复现第41回重跑产物）；
          ⚠ 引擎 RunConfig 默认已改为 21（聚宽实盘口径），此处必须显式传 250 才能复现旧锚点；
          传 21 = 修复档：历史 ≥21 根即用可得根数降级计算，不再把新上市标的整年剔除。
    """
    assert_schedule()
    start, end = year_window(year)
    cfg = RunConfig(
        start=start,
        end=end,
        cash=CASH,
        etf_pools=list(pool),
        strategy_params=dict(params),
        use_intraday=True,
        day_open_source='daily',
        adj_mode='hfq',
        output_dir=None,
    )
    if cost:
        for key, value in cost.items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)
    else:
        # 钉死历史成本口径（2026-11-13 第1回基准起引擎 RunConfig 默认改为 slip_buy：
        # 万1佣金 + 仅买入滑点 0.001 + 卖出无滑点）。本函数历史锚点 = 万1佣金 + 双边 0.001
        # 固定滑点（与聚宽 fund 口径一致），不传 cost 时显式把 slippage_sell 钉回 0.001，
        # 避免跟随引擎默认导致历史锚点漂移。须跑新口径的调用方显式传 cost。
        cfg.slippage_sell = 0.001
    if history_include_today:
        cfg.history_include_today = True
    if intraday_price_mode:
        cfg.intraday_price_mode = intraday_price_mode
    if rsrs_min_bars is not None:
        cfg.rsrs_min_bars = int(rsrs_min_bars)
    ds = get_ds()
    eng = BacktestEngine(ds, cfg)
    res = eng.run()
    m = res.metrics
    inst = strategy_body.curAPI.g_get('strategys', {}).get('ETF轮动策略')
    diag = list(getattr(inst, 'short_mom_diag', []) or []) if collect_diag else []
    return {
        'year': year,
        'total_return': m.get('total_return', 0.0),
        'annual_return': m.get('annual_return', 0.0),
        'max_drawdown': m.get('max_drawdown', 0.0),
        'sharpe': m.get('sharpe', 0.0),
        'win_rate': m.get('win_rate', 0.0),
        'n_trades': m.get('total_trades', 0),
        'n_days': m.get('n_days', 0),
        'trigger_count': getattr(inst, 'short_mom_trigger_count', 0),
        'diag': diag,
    }


def geo_mean(returns):
    """逐年收益 → 12 年几何收益（各年独立起跑，几何平均口径）"""
    import math
    if not returns:
        return 0.0
    prod = 1.0
    for r in returns:
        prod *= (1.0 + r)
    return prod ** (1.0 / len(returns)) - 1.0


def summarize(yearly):
    """一组配置的逐年结果 → 汇总指标"""
    rets = [y['total_return'] for y in yearly]
    mdds = [y['max_drawdown'] for y in yearly]
    return {
        'geo': geo_mean(rets),
        'avg_mdd': sum(mdds) / len(mdds) if mdds else 0.0,
        'worst_mdd': max(mdds) if mdds else 0.0,
        'worst_year_ret': min(rets) if rets else 0.0,
        'pos_years': sum(1 for r in rets if r > 0),
        'n_years': len(rets),
        'total_triggers': sum(y.get('trigger_count', 0) for y in yearly),
    }
