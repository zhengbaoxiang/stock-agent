# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 核心（backtest_engine.py）

基准配置（老大拍板：2026-09-02 定盘中时点，2026-09-03 开盘价口径切
QMT 实盘口径 · 池最终定为实盘同步的 7 只 = 对照实验第 5 回 G3 构型）:
    - 池: 7 只（第 5 回 G3「都删」最优池，与实盘 set_strategy_params 完全一致）：
      创业板 / 科创100 / 南方原油 / 黄金 / 日经 / 纳指100 / 港股科技
      （510180 上证180 与 511090 30年国债已剔除）
    - 模式: use_intraday=True → 盘中实盘时点（任务时刻 1m 真实价格；
      history 日线严格不含当日，今日动量不重复计算）
    - 任务表: 10:00 止损 / 10:31 打分 / 10:33 卖 / 10:35 买（与实盘一致）
    - 复权: adj_mode 默认 'hfq'（后复权，老大 9/3 15:53 拍板「以后都用后复权」）
    - 回归锚点:
        默认跑 = 第 5 回 G3 @ hfq + 第 8 回去罚分（2026-09-04 起重算：
               total_return ≈ 37.6737 / 夏普 ≈ 2.4313 / 回撤 ≈ 0.1700 /
               胜率 ≈ 0.576 / 198 笔；去罚分前锚点 36.5675，旧不复权 36.5689）
        11 年窗（2015 起点）@ hfq = 108.172315 / 夏普 1.9180 / 308 笔
        （第 8 回去罚分 (0,5)；去罚分前锚点 104.089650 / 1.9412 / 318 笔）
        显式传 8 只池（+511090）= 第 4 回 C1（36.149263 / 2.4759 / 210 笔，不复权口径）
        显式 day_open_source='1m_first' + 7 只池 = 第 5 回 G4（34.410972 / 205 笔，不复权口径）
        显式传旧 9 只池 + use_intraday=False = 第 1 回 BASE（+2229.78%，不复权口径）

用法：
  >>> from data_source import ParquetDataSource
  >>> from strategy_api import MockAPI
  >>> from backtest_engine import BacktestEngine, RunConfig
  >>>
  >>> config = RunConfig(start='20260101', end='20260630', cash=100000)
  >>> engine = BacktestEngine(ParquetDataSource('backtest/data'), config)
  >>> result = engine.run()
  >>> print(f"总收益: {result.total_return:.2%}")

输出：
  - RunResult 对象（metrics + equity_curve + trades + positions）
  - 落盘 CSV + log（可选，由 config 控制）
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
import json
import logging
import time
import pandas as pd
import numpy as np

from . import strategy_body
from .strategy_api import MockAPI


# =================================================================================
# 股池 ETF_POOLS（2026-09-14 16:36 老大拍板：单一列表制，改池只改这里，不再拆多个池变量）
# 4 文件股池定义统一（QMT内置版/Ptrade版/聚宽版_V10.2/backtest_engine.py），改池须 4 处同步
# 聚宽历史版本（V7/V8/V9/V10.1）不参与同步校验，改池时不需要动它们
# 当前实盘 = 常驻 7 只；熊市预案备用标的就列在池内注释里，取消 # 即启用
# 熊市预案实操（9/14 拍板）：
#   - 1 年震荡熊市 + 科技无机会 → 启用 510180（首选，多段强胜出）
#   - 2018 贸易战型 / 2026 红利强势 → 启用 510880（备选，仅 2026 短窗强胜出）
#   - 2018-2019 含反弹 / 2022-2023 阴跌震荡 → 不切换（现 7 只已最优）
# 判定标准："≥5pp 收益差才算胜出，否则差不多"（9/14 老大拍板）
# 拍板依据已提炼至 docs/回测基准_关键结论与条件参数_20261113.md（第1回基准文档）；旧报告已清理，可经 git 历史查回
# =================================================================================
ETF_POOLS = [
    '159915.SZ',  # 创业板
    '588220.SH',  # 科创板100
    '501018.SH',  # 南方原油
    '518880.SH',  # 黄金ETF
    '513520.SH',  # 日经225
    '513100.SH',  # 纳指100
    '513020.SH',  # 港股科技
    # ---- 熊市预案备用（当前不用，需要时取消 # 即启用）----
    # '510180.SH',  # 上证180ETF华安（熊市预案首选，多段强胜出）
    # '510880.SH',  # 红利ETF（熊市预案备选，仅 2026 短窗强胜出）
]


def _default_etf_pools():
    """RunConfig.etf_pools 默认值 = 顶部 ETF_POOLS 的副本（改池只改顶部那一处）"""
    return list(ETF_POOLS)


# ═══════════════════════════════════════════════════════════════════
# 配置
# ═══════════════════════════════════════════════════════════════════

@dataclass
class RunConfig:
    """单次回测运行配置"""
    start: str = '20200101'          # 回测起点 YYYYMMDD
    end: str = '20260111'            # 回测终点 YYYYMMDD
    cash: float = 100_000.0          # 初始资金
    output_dir: Optional[str] = None  # 结果落盘目录（None=不落盘）
    
    # 股池默认 = 文件顶部 ETF_POOLS（单一列表制：改池/启用熊市预案都只改顶部那一处）
    # 2026-09-14 拍板：实盘保持常驻 7 只；510180 = 熊市预案首选、510880 = 备选、511090 不启用
    # 罚分：保持 off（24/24 池×段组合 on 劣，9/4 拍板完全成立）
    # 拍板依据已提炼至 docs/回测基准_关键结论与条件参数_20261113.md（旧报告已清理，可经 git 历史查回）
    # 回归锚点：默认配置跑 = 第 5 回 G3 @ hfq + 第 8 回去罚分（total_return ≈ 37.6737 /
    # 夏普 ≈ 2.4313 / 回撤 ≈ 0.1700 / 胜率 ≈ 57.6% / 198 笔，2020-01-01~2026-01-11 窗口；
    # 去罚分前锚点 36.5675，旧不复权 36.5689）
    # 显式加回 511090（8 只）= 第 4 回 C1（+3614.93% / 210 笔，不复权口径）
    etf_pools: list[str] = field(default_factory=_default_etf_pools)

    # 每日任务时间表（可配置，宽松模式下可按需调整）
    schedule: list[tuple[str, str]] = field(default_factory=lambda: [
        ('10:00', 'stop_loss'),
        ('10:31', 'calc'),
        ('10:33', 'sell'),
        ('10:35', 'buy'),
    ])

    # 策略参数覆盖（批量扫描用，如 {'momentum_day': 30}）
    strategy_params: dict = field(default_factory=dict)

    # 盘中时点模式：True 时 current()/成交量/成交价按任务时刻取 1m 数据，
    # schedule 时间点真实生效。默认 True = 基准（盘中实盘时点，第 3 回 I3）；
    # 显式传 False 可回到日线收盘模式（旧锚点 +2229.78% 对比用）
    use_intraday: bool = True

    # current().day_open（止损/买入排除的跌幅基准）来源：
    #   'daily'（默认，2026-09-03 老大拍板切 QMT 实盘口径）：当日 1d K 线 open
    #   '1m_first'：当日第一根 1m K 线 open（旧回测口径，保留对照用）
    # 第 4 回实验：daily 口径 +3614.93% / 夏普 2.48 / 210 笔，
    # ≠ 1m_first +3401.75% / 209 笔（2.24% 交易日两种开盘价不一致，见第 4 回文档）
    day_open_source: str = 'daily'

    # 复权模式（第 7 回对照实验，2026-09-03）：
    #   'hfq' ：后复权（默认，老大 9/3 15:53 拍板「以后都用后复权」；
    #           raw × adj_factor，拆分/分红处价格连续，回测正确口径）
    #   'none'：不复权（历史锚点口径。已知缺陷：513100 2022-01-14 一拆五
    #           在裸价上留 -80% 假摔，污染动量分。第 7 回实测本池与 hfq 几乎等价）
    #   'qfq' ：前复权（raw × adj_factor / 回测终点前最后有效因子，无未来函数；
    #           与 hfq 收益率等价，仅整手舍入微差。实盘可用前复权——老大 9/3 决定）
    # 注：全部历史锚点（第 1-6 回 + 第 7 回 G0）为 'none' 口径；
    #     'hfq' 口径回归锚点见本文件头部「回归锚点」段。
    adj_mode: str = 'hfq'

    # ETF交易成本（第1回基准 · 2026-11-13 老大定型 slip_buy）：
    #   佣金万1双边 + 仅买入滑点 0.001 + 卖出无滑点（用现价）。
    #   不做聚宽佣金对齐；显式设 slippage_sell 回 0.001 可做双边滑点口径对照。
    commission_rate: float = 0.0001
    min_commission: float = 0.0
    slippage_buy: float = 0.001
    slippage_sell: float = 0.0

    # 历史日线是否含当日 bar（聚宽 attribute_history 对齐开关，默认 False = 本地既有口径）
    history_include_today: bool = False

    # RSRS 阈值计算所需的最少历史日根数（第41回默认改为 21 = 聚宽实盘口径）：
    #   21 （默认）→ 历史 ≥21 根（够算 2 个 20 日滚动窗口）即用可得根数降级计算，
    #                新上市 ETF 不再整年被剔除 —— 与聚宽 attribute_history 回填后「去门槛」行为同口径
    #                （第41回实测：2022-11-15 聚宽选科技HK，与本地 rsrs21 档逐位一致，与 rsrs250 档不一致）
    #   250（历史口径）→ 历史不足 250 根时 RSRS 返回 None → 该标的被整条剔除
    #                复现第35~40回历史锚点时需显式指定（r39_common.run_one 默认已固定为 250）
    rsrs_min_bars: int = 21

    # 盘中取价方式（第41回起默认 bar_open = 修复前视后的正确口径）：
    #   'bar_open'（默认）      = 标签恰为任务时刻的 1m bar 的 open（= 该时刻最新成交价，
    #                            与聚宽 get_current_data().last_price 同量级），无前视；
    #   'close_inclusive'（历史）= 最后一根 index <= 任务时刻的 bar 的 close，
    #                            即任务时刻 +59 秒的价格（轻微前视）——
    #                            第35~40回全部历史锚点均为该口径，复现时需显式指定。
    intraday_price_mode: str = 'bar_open'


# ═══════════════════════════════════════════════════════════════════
# 回测结果
# ═══════════════════════════════════════════════════════════════════

@dataclass
class RunResult:
    """单次回测运行结果"""
    config: RunConfig
    equity_curve: pd.DataFrame         # date, total, cash, position_value
    trades: pd.DataFrame               # date, code, direction, price, shares, cost, pnl
    daily_positions: pd.DataFrame      # date, code, shares, weight
    metrics: dict                      # 见 metrics.py
    logs: list[str]                    # 逐日日志
    symbol_stats: pd.DataFrame = None  # code, realized_pnl, unrealized_pnl, total_pnl,
                                       # share, n_sells, win_rate（每标的盈亏统计）
    start_dt: datetime = None
    end_dt: datetime = None
    elapsed_seconds: float = None    # 回测耗时（秒）

    @property
    def total_return(self) -> float:
        return self.metrics.get('total_return', 0.0)

    @property
    def max_drawdown(self) -> float:
        return self.metrics.get('max_drawdown', 0.0)

    def summary(self) -> str:
        m = self.metrics
        return (
            f"总收益: {m.get('total_return', 0):+.2%}  "
            f"年化: {m.get('annual_return', 0):+.2%}  "
            f"最大回撤: {m.get('max_drawdown', 0):.2%}  "
            f"夏普: {m.get('sharpe', 0):.2f}  "
            f"胜率: {m.get('win_rate', 0):.1%}"
        )


# ═══════════════════════════════════════════════════════════════════
# 回测引擎
# ═══════════════════════════════════════════════════════════════════

class BacktestEngine:
    """ETF 动量轮动回测引擎

    按交易日历逐日推进，每天执行 4 任务（stop_loss / calc / sell / buy），
    记录权益曲线、交易、持仓快照，完成后计算指标。
    """

    def __init__(self, data_source, config: RunConfig):
        """
        Args:
            data_source: ParquetDataSource 实例
            config: RunConfig
        """
        self.ds = data_source
        self.config = config
        self.logger = logging.getLogger('backtest_engine')

    def run(self) -> RunResult:
        """执行回测，返回 RunResult"""
        config = self.config
        t0 = time.perf_counter()

        # 0pre. 复权模式（第 7 回对照实验）：默认 'hfq'（老大 9/3 拍板「以后都用后复权」）
        if hasattr(self.ds, 'set_adj_mode'):
            self.ds.set_adj_mode(getattr(config, 'adj_mode', 'hfq'))

        # 0. 内存预载（优化 #4）：池内标的日线一次性读入内存
        #    之后逐日查询走内存切片，不再逐次发 SQL
        #    end 传给数据层用于确定 qfq 锚定因子（不裁剪数据）
        preload = getattr(self.ds, 'preload_daily', None)
        if callable(preload):
            try:
                n = preload(config.etf_pools, end=config.end)
                print(f"[引擎] 内存预载 {n} 只标的日线数据")
            except Exception as e:
                print(f"[引擎] 内存预载失败，回退逐次 SQL: {e}")

        # 0b. 盘中时点模式：额外预载 1m 数据（按回测区间裁剪）
        if config.use_intraday:
            preload_min = getattr(self.ds, 'preload_intraday', None)
            if callable(preload_min):
                try:
                    n = preload_min(config.etf_pools, config.start, config.end)
                    print(f"[引擎] 盘中模式：预载 {n} 只标的 1m 数据")
                except Exception as e:
                    print(f"[引擎] 1m 预载失败，盘中模式降级为日线: {e}")

        # 1. 初始化 MockAPI + 策略
        api = MockAPI(
            self.ds,
            initial_cash=config.cash,
            commission_rate=config.commission_rate,
            min_commission=config.min_commission,
            slippage_buy=config.slippage_buy,
            slippage_sell=config.slippage_sell,
        )
        api.use_intraday = bool(config.use_intraday)
        api.open_source = getattr(config, 'day_open_source', '1m_first')
        api.history_include_today = bool(getattr(config, 'history_include_today', False))
        # RSRS 最少历史根数（21=默认聚宽口径 / 250=历史锚点口径）
        api.rsrs_min_bars = int(getattr(config, 'rsrs_min_bars', 21))
        price_mode = getattr(config, 'intraday_price_mode', 'close_inclusive')
        # 注意：intraday_price_mode 是运行时动态属性，不能用 hasattr 做守卫（会恒为 False 导致开关失效）
        self.ds.intraday_price_mode = price_mode
        strategy_body.curAPI = api

        # 2. 设置 ETF 池
        api.g_set('etf_pools', list(config.etf_pools))

        # 3. 注册策略实例
        strategy_instance = strategy_body.ETF_Rotation_Strategy6(index=0, name='ETF轮动策略')
        api.g_set('strategys', {'ETF轮动策略': strategy_instance})

        # 3b. 覆盖策略参数（批量扫描用）
        for k, v in config.strategy_params.items():
            if hasattr(strategy_instance, k):
                setattr(strategy_instance, k, v)
                api.log_info(f"[引擎] 策略参数覆盖: {k}={v}")

        # 4. 获取交易日历（用第一只 ETF 的 1d 索引）
        sample_code = config.etf_pools[0] if config.etf_pools else '159915.SZ'
        trading_days = self._get_trading_days(sample_code, config.start, config.end)

        if not trading_days:
            raise RuntimeError(f"回测区间 {config.start}~{config.end} 内无交易日")

        api.log_info(f"[引擎] 回测 {config.start} ~ {config.end} 共 {len(trading_days)} 个交易日, "
                     f"初始资金 {config.cash:.0f}")

        # 5. 逐日循环
        equity_records = []    # [(date, total, cash, position_value)]
        trade_records = []     # [{date, code, direction, price, shares, cost, pnl}]
        position_snapshots = []  # [{date, code, shares, weight}]
        schedule = config.schedule

        func_map = {
            'stop_loss': strategy_body.strategy_ETF_stop_loss_by_cur_day,
            'calc': strategy_body.strategy_ETF_calc,
            'sell': strategy_body.strategy_ETF_sell,
            'buy': strategy_body.strategy_ETF_buy,
        }

        for day in trading_days:
            api._set_current_date(day)
            holdings = dict(api.virtual_holdings_detail())

            for task_time, fname in schedule:
                # 每个任务推进到精确时刻（日线模式下价格与时刻无关，行为不变；
                # 盘中模式下 current()/成交量按该时刻取 1m 价）
                try:
                    api._set_current_dt(datetime.strptime(f"{day} {task_time}", '%Y%m%d %H:%M'))
                except Exception:
                    pass
                try:
                    func_map[fname]()
                except Exception as e:
                    api.log_warn(f"[引擎] {day} {fname} 异常: {e}")
                # 逐任务对比持仓变化 → 成交时间 = 任务时刻（精确到分）
                cur_holdings = dict(api.virtual_holdings_detail())
                self._record_trades(trade_records, day, task_time, holdings, cur_holdings)
                holdings = cur_holdings

            # 记录当日权益
            date_str = day
            total = api.virtual_total_value()
            cash = api.available_cash()
            pos_val = total - cash
            equity_records.append((date_str, total, cash, pos_val))

            # 记录持仓快照
            for code, h in holdings.items():
                weight = h['market_value'] / total if total > 0 else 0
                position_snapshots.append({
                    'date': date_str, 'code': code,
                    'shares': h['shares'], 'weight': round(weight, 4),
                })

            # 收集日志
            api.drain_logs()

        # 6. 构建结果 DataFrame
        equity_df = pd.DataFrame(equity_records, columns=['date', 'total', 'cash', 'position_value'])
        trades_df = pd.DataFrame(trade_records) if trade_records else pd.DataFrame(
            columns=['date', 'time', 'code', 'direction', 'price', 'shares', 'cost', 'pnl'])
        positions_df = pd.DataFrame(position_snapshots) if position_snapshots else pd.DataFrame(
            columns=['date', 'code', 'shares', 'weight'])

        # 7. 计算指标
        metrics = self._calc_metrics(equity_df, trades_df)

        # 7b. 每标的盈亏统计（累计收益 / 占比 / 胜率）
        symbol_stats = self._calc_symbol_stats(trades_df, equity_df)

        # 8. 收集全部日志
        all_logs = api.drain_logs()

        result = RunResult(
            config=config,
            equity_curve=equity_df,
            trades=trades_df,
            daily_positions=positions_df,
            metrics=metrics,
            logs=all_logs,
            symbol_stats=symbol_stats,
            start_dt=datetime.strptime(config.start, '%Y%m%d'),
            end_dt=datetime.strptime(config.end, '%Y%m%d'),
            elapsed_seconds=round(time.perf_counter() - t0, 2),
        )

        # 9. 落盘（如果配置了 output_dir）
        if config.output_dir:
            self._save_result(result, Path(config.output_dir))

        return result

    # ── 交易日历 ──

    def _get_trading_days(self, code, start, end):
        """从 parquet 获取回测区间的交易日列表"""
        def _iso(s):
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        try:
            import duckdb
            daily = (Path(self.ds.root) / 'etf_daily.parquet').as_posix()
            con = duckdb.connect()
            rows = con.execute(f"""
                SELECT DISTINCT CAST(trade_date AS VARCHAR) as d
                FROM read_parquet('{daily}')
                WHERE ts_code = '{code}'
                  AND trade_date >= '{_iso(start)}'
                  AND trade_date <= '{_iso(end)}'
                ORDER BY d
            """).fetchall()
            con.close()
            return [r[0][:10].replace('-', '') for r in rows if r[0]]
        except Exception as e:
            import traceback
            traceback.print_exc()
            return []

    # ── 交易记录 ──

    def _record_trades(self, records, date_str, task_time, prev, cur):
        """通过持仓变化反推交易（成交时间 = 触发任务时刻）"""
        all_codes = set(prev.keys()) | set(cur.keys())
        for code in all_codes:
            p_shares = prev.get(code, {}).get('shares', 0) if code in prev else 0
            c_shares = cur.get(code, {}).get('shares', 0) if code in cur else 0
            if p_shares == c_shares:
                continue
            # 成交价：盘中模式=任务时刻 1m 价；日线模式=当日收盘价
            price = 0.0
            if getattr(self.config, 'use_intraday', False):
                try:
                    dt = datetime.strptime(f"{date_str} {task_time}", '%Y%m%d %H:%M')
                    ibar = self.ds.get_intraday_bar(code, dt)
                    if ibar is not None and ibar.price > 0:
                        price = ibar.price
                except Exception:
                    price = 0.0
            if price <= 0:
                bar = self.ds.current_bar(code, '1d', date_str)
                price = bar.close if bar.close > 0 else (cur.get(code, {}).get('cost', 0) if code in cur else 0)

            if c_shares > p_shares:
                # 买入成交价上浮固定滑点，手续费按成交额计算。
                shares = c_shares - p_shares
                fill_price = price + self.config.slippage_buy
                gross = shares * fill_price
                commission = max(gross * self.config.commission_rate, self.config.min_commission)
                records.append({
                    'date': date_str, 'time': task_time, 'code': code, 'direction': 'BUY',
                    'price': round(fill_price, 4), 'shares': shares,
                    'cost': round(gross + commission, 2), 'commission': round(commission, 2), 'pnl': 0.0,
                })
            else:
                # 卖出成交价下浮固定滑点，卖出手续费计入已实现盈亏。
                shares = p_shares - c_shares
                fill_price = max(0.0, price - self.config.slippage_sell)
                gross = shares * fill_price
                commission = max(gross * self.config.commission_rate, self.config.min_commission)
                cost = prev.get(code, {}).get('cost', price)
                pnl = (fill_price - cost) * shares - commission
                records.append({
                    'date': date_str, 'time': task_time, 'code': code, 'direction': 'SELL',
                    'price': round(fill_price, 4), 'shares': shares,
                    'cost': round(gross, 2), 'commission': round(commission, 2), 'pnl': round(pnl, 2),
                })

    # ── 每标的盈亏统计 ──

    def _calc_symbol_stats(self, trades_df, equity_df):
        """按标的统计：已实现盈亏 / 浮动盈亏 / 总盈亏 / 收益占比 / 卖出次数 / 胜率

        实现方式：按时间正序回放成交记录，维护每标的持仓股数与加权平均成本；
        期末浮动盈亏 = 剩余股数 × (末日收盘 - 平均成本)。
        收益占比 = 该标的总盈亏 / 回测总盈亏。
        """
        empty = pd.DataFrame(columns=[
            'code', 'realized_pnl', 'unrealized_pnl', 'total_pnl',
            'share', 'n_sells', 'win_rate'])
        if trades_df is None or trades_df.empty:
            return empty

        holdings = {}    # code -> {'shares': int, 'cost': float}
        realized = {}    # code -> float
        n_sells = {}
        n_wins = {}

        sort_cols = ['date', 'time'] if 'time' in trades_df.columns else ['date']
        for _, row in trades_df.sort_values(sort_cols).iterrows():
            code = str(row['code'])
            direction = str(row['direction']).upper()
            shares = int(row['shares'])
            price = float(row['price'])

            if direction == 'BUY':
                h = holdings.get(code, {'shares': 0, 'cost': 0.0})
                new_shares = h['shares'] + shares
                if new_shares > 0:
                    # 'cost' 列为买入总支出（含滑点与手续费），摊薄为每股成本
                    paid = float(row.get('cost', price * shares))
                    h['cost'] = (h['shares'] * h['cost'] + paid) / new_shares
                h['shares'] = new_shares
                holdings[code] = h
            elif direction == 'SELL':
                pnl = float(row.get('pnl', 0.0) or 0.0)
                realized[code] = realized.get(code, 0.0) + pnl
                n_sells[code] = n_sells.get(code, 0) + 1
                if pnl > 0:
                    n_wins[code] = n_wins.get(code, 0) + 1
                h = holdings.get(code)
                if h:
                    h['shares'] = max(0, h['shares'] - shares)

        # 期末收盘价（取最后一个交易日的 1d bar）
        last_date = str(equity_df.iloc[-1]['date']) if not equity_df.empty else None

        # 总盈亏（用于占比）
        total_profit = 0.0
        if not equity_df.empty:
            total_profit = float(equity_df.iloc[-1]['total']) - float(equity_df.iloc[0]['total'])

        rows = []
        for code in sorted(set(list(realized.keys()) + list(holdings.keys()))):
            h = holdings.get(code, {'shares': 0, 'cost': 0.0})
            real_pnl = realized.get(code, 0.0)
            unreal = 0.0
            if h['shares'] > 0 and last_date:
                try:
                    bar = self.ds.current_bar(code, '1d', last_date)
                    if bar.close > 0:
                        unreal = h['shares'] * (bar.close - h['cost'])
                except Exception:
                    unreal = 0.0
            total_pnl = real_pnl + unreal
            share = (total_pnl / total_profit) if total_profit != 0 else 0.0
            sells = n_sells.get(code, 0)
            win_rate = (n_wins.get(code, 0) / sells) if sells > 0 else 0.0
            rows.append({
                'code': code,
                'realized_pnl': round(real_pnl, 2),
                'unrealized_pnl': round(unreal, 2),
                'total_pnl': round(total_pnl, 2),
                'share': round(share, 4),
                'n_sells': sells,
                'win_rate': round(win_rate, 4),
            })

        df = pd.DataFrame(rows)
        # 按总盈亏降序
        return df.sort_values('total_pnl', ascending=False).reset_index(drop=True)

    # ── 指标计算 ──

    @staticmethod
    def _calc_metrics(equity_df, trades_df):
        """计算回测核心指标"""
        if equity_df.empty:
            return {}

        initial = equity_df.iloc[0]['total']
        final = equity_df.iloc[-1]['total']
        total_return = (final / initial - 1) if initial > 0 else 0

        # 年化收益
        n_days = len(equity_df)
        annual_return = (final / initial) ** (252 / n_days) - 1 if initial > 0 and n_days > 0 else 0

        # 最大回撤（同时记录回撤区间：峰值日 → 谷值日）
        peak = initial
        max_dd = 0.0
        peak_date = equity_df.iloc[0]['date']
        dd_start, dd_end = None, None
        cur_peak_date = peak_date
        for _, row in equity_df.iterrows():
            v = row['total']
            if v >= peak:
                peak = v
                cur_peak_date = row['date']
            dd = (peak - v) / peak
            if dd > max_dd:
                max_dd = dd
                dd_start, dd_end = cur_peak_date, row['date']

        # 夏普比率
        if n_days >= 2:
            daily_returns = equity_df['total'].pct_change().dropna()
            mean_ret = daily_returns.mean()
            std_ret = daily_returns.std()
            sharpe = (mean_ret / std_ret * np.sqrt(252)) if std_ret and std_ret > 0 else 0.0
        else:
            daily_returns = pd.Series(dtype=float)
            sharpe = 0.0

        # 卡玛比率
        calmar = annual_return / max_dd if max_dd > 0 else 0.0

        # 胜率
        sells = trades_df[trades_df['direction'] == 'SELL'] if not trades_df.empty else pd.DataFrame()
        total_trades = len(sells)
        winning_trades = len(sells[sells['pnl'] > 0]) if total_trades > 0 else 0
        win_rate = winning_trades / total_trades if total_trades > 0 else 0.0

        # 平均盈亏比
        if total_trades > 0:
            wins = sells[sells['pnl'] > 0]['pnl']
            losses = sells[sells['pnl'] < 0]['pnl']
            avg_win = wins.mean() if len(wins) > 0 else 0
            avg_loss = abs(losses.mean()) if len(losses) > 0 else 0
            profit_factor = avg_win / avg_loss if avg_loss > 0 else float('inf')
        else:
            profit_factor = 0.0

        return {
            'total_return': round(total_return, 6),
            'annual_return': round(annual_return, 6),
            'max_drawdown': round(max_dd, 6),
            'max_dd_start': dd_start,
            'max_dd_end': dd_end,
            'sharpe': round(sharpe, 4),
            'calmar': round(calmar, 4),
            'win_rate': round(win_rate, 4),
            'total_trades': total_trades,
            'winning_trades': winning_trades,
            'profit_factor': round(profit_factor, 4) if profit_factor != float('inf') else 999.0,
            'n_days': n_days,
        }

    # ── 结果落盘 ──

    def _save_result(self, result, output_dir):
        output_dir.mkdir(parents=True, exist_ok=True)
        result.equity_curve.to_csv(output_dir / 'equity_curve.csv', index=False)
        result.trades.to_csv(output_dir / 'trades.csv', index=False)
        result.daily_positions.to_csv(output_dir / 'positions.csv', index=False)
        with open(output_dir / 'config.json', 'w') as f:
            json.dump({
                'start': result.config.start, 'end': result.config.end,
                'cash': result.config.cash, 'etf_pools': result.config.etf_pools,
            }, f, indent=2, ensure_ascii=False)
        with open(output_dir / 'metrics.json', 'w') as f:
            json.dump(result.metrics, f, indent=2, ensure_ascii=False)
        with open(output_dir / 'logs.txt', 'w', encoding='utf-8') as f:
            f.write('\n'.join(result.logs))
        print(f"[落盘] {output_dir}: equity_curve.csv / trades.csv / positions.csv / metrics.json / logs.txt")


# ═══════════════════════════════════════════════════════════════════
# CLI 入口
# ═══════════════════════════════════════════════════════════════════

def run_one(config: RunConfig = None, **kwargs):
    """便捷入口：直接跑一次回测

    >>> result = run_one(RunConfig(start='20260101', end='20260630', cash=100000))
    >>> print(result.summary())
    """
    if config is None:
        config = RunConfig(**kwargs)
    from .data_source import ParquetDataSource
    ds = ParquetDataSource(Path(__file__).parent / 'data')
    engine = BacktestEngine(ds, config)
    return engine.run()
