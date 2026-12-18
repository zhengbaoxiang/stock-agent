# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 策略 API 解耦层

定义 StrategyAPI Protocol（策略体可调用的所有方法），
以及 MockAPI（回测引擎注入实现）。策略体 0 改动即可在回测中运行。

设计原则：
  1. StrategyAPI 是纯接口（Protocol），不依赖任何平台
  2. MockAPI 在回测时按 bar 推进，替代真实 CurAPI
  3. 策略体只通过 curAPI 访问外部能力，不直接调平台 API

用法（回测引擎中）：
  >>> api = MockAPI(data_source, initial_cash=100000)
  >>> api._set_current_date('20260801')
  >>> df = api.history('510180.SH', 25, ['close'], '1d')
"""
from __future__ import annotations
from typing import Protocol, Any
from types import SimpleNamespace
from datetime import datetime, timedelta
import pandas as pd


# ═══════════════════════════════════════════════════════════════════
# StrategyAPI：策略体契约（Protocol）
# ═══════════════════════════════════════════════════════════════════

class StrategyAPI(Protocol):
    """策略体对外部能力的最小接口要求

    QMT 内置版 / Ptrade 版 / 聚宽版的 CurAPI、MockAPI（回测）都实现此接口。
    策略体不 import 此文件，它只是契约文档。
    """

    def history(self, security: str, n: int, fields: list[str], unit: str = '1d') -> pd.DataFrame:
        """历史 K 线（不含当日 partial bar），取最近 n 根"""
        ...

    def current(self, security: str) -> SimpleNamespace:
        """当前行情快照 .last_price / .day_open"""
        ...

    def intraday_volume(self, security: str) -> float | None:
        """当日累计成交量"""
        ...

    def positions(self) -> list[str]:
        """当前持仓代码列表"""
        ...

    def available_cash(self) -> float:
        """账户可用现金（元）"""
        ...

    def order_target_value(self, security: str, amount: float) -> Any:
        """按目标金额下单（amount=0 清仓）"""
        ...

    def current_dt(self) -> datetime:
        """当前 bar 时间（回测时由引擎推进，实盘时取系统时间）"""
        ...

    def name(self, security: str) -> str:
        """证券名称"""
        ...

    def g_get(self, name: str, default: Any = None) -> Any:
        ...

    def g_set(self, name: str, value: Any) -> None:
        ...

    def log_info(self, msg: str) -> None:
        ...

    def log_warn(self, msg: str) -> None:
        ...


# ═══════════════════════════════════════════════════════════════════
# MockAPI：回测引擎注入实现
# ═══════════════════════════════════════════════════════════════════

class MockAPI:
    """回测容器内的虚拟 CurAPI

    所有数据查询走 ParquetDataSource，交易走虚拟账户。
    引擎每推进一个 bar，就调用 _set_current_dt() 更新当前时间。
    """

    def __init__(self, data_source, initial_cash: float = 100000.0,
                 commission_rate: float = 0.0001, min_commission: float = 0.0,
                 slippage_buy: float = 0.001, slippage_sell: float = 0.0):
        """
        Args:
            data_source: ParquetDataSource 实例
            initial_cash: 初始资金（元）
        """
        self._ds = data_source
        self._g: dict[str, Any] = {}
        self._log_lines: list[str] = []
        self._current_dt: datetime = datetime.now()
        self.use_intraday = False   # 盘中时点模式（引擎设置）：current()/成交量按任务时刻取 1m 价
        self.open_source = '1m_first'  # day_open 来源：'1m_first'=当日首根1m open / 'daily'=当日1d open（QMT 实盘口径）
        # 历史日线是否含当日 bar（聚宽 attribute_history 行为对齐开关）：
        #   False（默认）：盘中模式 history 只到昨日 → 序列 = 昨日往前 N 根 + 今日现价（本地既有口径）
        #   True          ：history 末根 = 今日现价（模拟聚宽当日未完成 bar）→ 序列末两点重复今日现价
        self.history_include_today = False
        # RSRS 阈值计算所需的最少历史日根数（第41回默认 = 21，与聚宽实盘口径一致）：
        #   21 （默认）→ 历史 ≥21 根即用「可得根数」降级计算滚动斜率分布，
        #               新上市 ETF 不再因不足 250 天被整条剔除
        #   250（历史口径）→ 历史不足 250 根时 RSRS 直接返回 None（该标的被整条剔除）
        # 由 RunConfig.rsrs_min_bars 注入（引擎启动时设置）。
        self.rsrs_min_bars = 21
        self.commission_rate = float(commission_rate)
        self.min_commission = float(min_commission)
        self.slippage_buy = float(slippage_buy)
        self.slippage_sell = float(slippage_sell)

        # 虚拟账户
        self._virtual_cash = float(initial_cash)
        self._virtual_holdings: dict[str, dict] = {}  # {code: {shares: int, cost: float}}

    # ── 时间推进（引擎调用）──

    def _set_current_dt(self, dt: datetime):
        """按 bar 推进当前时间（回测引擎每个 bar 调用一次）"""
        self._current_dt = dt

    def _set_current_date(self, date_str: str):
        """按日推进（晴用 '20260801' 格式）"""
        self._current_dt = datetime.strptime(date_str, '%Y%m%d').replace(hour=10, minute=0)

    # ── StrategyAPI 实现 ──

    def history(self, security, n, fields, unit='1d'):
        """历史 K 线（日线模式含当日日线；盘中模式默认排除当日日线，防未来函数）

        history_include_today=True 时（聚宽 attribute_history 对齐档）：末根收盘替换为
        任务时刻现价，模拟聚宽"当日未完成日线 bar 已进入历史序列"的行为。
        """
        end_dt = self._current_dt
        if self.use_intraday and unit == '1d' and not self.history_include_today:
            # 盘中时刻当日的日 K 尚未走完，日线序列只到昨日（动量/RSRS/均线/量能全部防未来函数）
            end_dt = end_dt - timedelta(days=1)
        frame = self._ds.history(security, n, fields, period=unit, end_date=end_dt)
        if self.use_intraday and unit == '1d' and self.history_include_today and not frame.empty:
            try:
                last_price = self.current(security).last_price
                if last_price and last_price > 0:
                    frame = frame.copy()
                    frame.iloc[-1, list(frame.columns).index('close')] = float(last_price)
            except Exception:
                pass
        return frame

    def current(self, security):
        """当前行情快照

        日线模式（默认）：当日日线 bar → last_price=收盘, day_open=开盘
        盘中模式：任务时刻的 1m 价；该日无 1m 数据时回退日线
        """
        if self.use_intraday:
            ibar = self._ds.get_intraday_bar(security, self._current_dt)
            if ibar is not None and ibar.price > 0:
                day_open = ibar.day_open
                if self.open_source == 'daily':
                    # QMT 实盘口径：day_open 取当日 1d K 线 open（理论=集合竞价价，
                    # 与首根 1m open 应等价；取不到时回退 1m 口径）
                    dbar = self._ds.current_bar(security, '1d', self._current_dt)
                    if dbar.open > 0:
                        day_open = dbar.open
                return SimpleNamespace(last_price=ibar.price, day_open=day_open)
        bar = self._ds.current_bar(security, '1d', self._current_dt)
        return SimpleNamespace(last_price=bar.close, day_open=bar.open)

    def prev_close(self, security):
        """前一交易日收盘价（止损基准 'prev_close' 用；首日返回 None）"""
        date_str = self._current_dt.strftime('%Y%m%d')
        return self._ds.get_prev_close(security, date_str)

    def intraday_volume(self, security):
        """当日累计成交量（盘中模式=任务时刻前累计 1m 量；日线模式=日线 vol）"""
        if self.use_intraday:
            ibar = self._ds.get_intraday_bar(security, self._current_dt)
            if ibar is not None and ibar.cum_vol > 0:
                return ibar.cum_vol
        bar = self._ds.current_bar(security, '1d', self._current_dt)
        return float(bar.volume) if bar.volume > 0 else None

    def positions(self):
        """当前虚拟持仓代码列表"""
        return [c for c, h in self._virtual_holdings.items() if h.get('shares', 0) > 0]

    def available_cash(self):
        """虚拟账户可用现金"""
        return self._virtual_cash

    def order_target_value(self, security, amount):
        """虚拟下单（按目标金额）

        amount <= 0：清仓该标的
        amount > 0 ：按当前价折算 100 股一手买入
        """
        if amount is None or amount <= 0:
            # 清仓
            if security in self._virtual_holdings:
                h = self._virtual_holdings[security]
                shares = h.get('shares', 0)
                cost = h.get('cost', 0.0)
                if shares > 0:
                    cur = self.current(security)
                    price = cur.last_price if cur.last_price > 0 else cur.day_open
                    if price <= 0:
                        self.log_warn(f"[mock-order] SELL {security} 跳过：价格无效 {price}")
                        return 0
                    fill_price = max(0.0, price - self.slippage_sell)
                    gross = shares * fill_price
                    commission = max(gross * self.commission_rate, self.min_commission)
                    proceeds = gross - commission
                    self._virtual_cash += proceeds
                    h['shares'] = 0
                    pnl = (fill_price - cost) * shares - commission
                    self.log_info(f"[mock-order] SELL {security} {shares}股 @ {fill_price:.4f} "
                                  f"commission={commission:.2f} 盈亏 {pnl:+.0f} 现金 {self._virtual_cash:.0f}")
            return 0

        # 买入
        cash = self._virtual_cash
        if cash <= 0:
            self.log_warn(f"[mock-order] SKIP BUY {security}: 现金 {cash} ≤ 0")
            return None
        amount = min(amount, cash)

        cur = self.current(security)
        price = cur.last_price if cur.last_price > 0 else cur.day_open
        if price <= 0:
            self.log_warn(f"[mock-order] SKIP BUY {security}: 价格无效 {price}")
            return None
        fill_price = price + self.slippage_buy
        volume = int(amount / fill_price / (1.0 + self.commission_rate) / 100) * 100
        if volume <= 0:
            self.log_info(f"[mock-order] SKIP BUY {security}: {amount:.0f} 不足一手 (price={price})")
            return None

        gross = volume * fill_price
        commission = max(gross * self.commission_rate, self.min_commission)
        total_cost = gross + commission
        while volume > 0 and total_cost > cash:
            volume -= 100
            gross = volume * fill_price
            commission = max(gross * self.commission_rate, self.min_commission) if volume else 0.0
            total_cost = gross + commission
        if volume <= 0:
            self.log_info(f"[mock-order] SKIP BUY {security}: 现金 {cash:.0f} 不足一手")
            return None

        self._virtual_cash -= total_cost
        if security in self._virtual_holdings and self._virtual_holdings[security].get('shares', 0) > 0:
            old = self._virtual_holdings[security]
            old_shares = old['shares']
            old_cost = old.get('cost', price)
            new_shares = old_shares + volume
            new_cost = (old_shares * old_cost + total_cost) / new_shares
            self._virtual_holdings[security] = {'shares': new_shares, 'cost': new_cost}
        else:
            self._virtual_holdings[security] = {'shares': volume, 'cost': total_cost / volume}

        self.log_info(f"[mock-order] BUY {security} {volume}股 @ {fill_price:.4f} "
                      f"commission={commission:.2f} cost={total_cost:.2f} 现金 {self._virtual_cash:.0f}")
        return volume

    def current_dt(self):
        return self._current_dt

    def name(self, security):
        """证券名称（简化为代码）"""
        return security

    def g_get(self, name, default=None):
        return self._g.get(name, default)

    def g_set(self, name, value):
        self._g[name] = value

    def log_info(self, msg):
        self._log_lines.append(f"[INFO] {msg}")

    def log_warn(self, msg):
        self._log_lines.append(f"[WARN] {msg}")

    # ── 虚拟账户查询（引擎用）──

    def virtual_total_value(self):
        """虚拟账户总权益 = 现金 + 持仓市值"""
        position_value = 0.0
        for code, h in self._virtual_holdings.items():
            if h.get('shares', 0) <= 0:
                continue
            bar = self._ds.current_bar(code, '1d', self._current_dt)
            position_value += h['shares'] * bar.close
        return self._virtual_cash + position_value

    def virtual_holdings_detail(self):
        """虚拟持仓详情，返回 {code: {shares, cost, market_value}}"""
        result = {}
        for code, h in self._virtual_holdings.items():
            if h.get('shares', 0) <= 0:
                continue
            bar = self._ds.current_bar(code, '1d', self._current_dt)
            result[code] = {
                'shares': h['shares'],
                'cost': h.get('cost', 0.0),
                'market_value': h['shares'] * bar.close,
            }
        return result

    def drain_logs(self) -> list[str]:
        """取出并清空日志缓存"""
        lines = self._log_lines[:]
        self._log_lines.clear()
        return lines