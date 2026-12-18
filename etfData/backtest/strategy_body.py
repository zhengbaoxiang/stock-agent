# -*- coding: utf-8 -*-
"""
ETF 动量轮动策略 v7 · 策略主体（区域 3 提取版）

来源：ETF轮动策略_QMT内置版.py 区域 3（2026-09-01 最终版）

本模块只通过 curAPI.xxx() 访问外部能力，不依赖任何具体平台。
回测引擎加载后设置 curAPI = MockAPI(...) 即可运行。

策略参数通过 curAPI.g_get('etf_pools') 读取 ETF 池，
通过 curAPI.g_get('strategys').get('ETF轮动策略') 获取策略实例。
"""
import math
import numpy as np
import pandas as pd

# curAPI 由引擎注入（模块级全局）
curAPI = None

# ═══════════════════════════════════════════════════════════════════
# 策略业务日志开关
# ═══════════════════════════════════════════════════════════════════

class MyLog:
    def __init__(self, openLog):
        self.openLog = openLog

    def info(self, msg):
        self.openLog and curAPI.log_info(msg)

    def warn(self, msg):
        self.openLog and curAPI.log_warn(msg)


mylog = MyLog(True)   # True=打开策略日志；改 False 静音


# ═══════════════════════════════════════════════════════════════════
# 公共函数：行情/指标辅助
# ═══════════════════════════════════════════════════════════════════

# 成交量异常检测：当日累计量 / 近7日均量 > 2 倍 → 返回 True（异常，选标时跳过）；正常返回 None
def _get_volume_ratio(security, days=7, volume_threshold=2):
    try:
        hist_data = curAPI.history(security, days, ['volume'])
        if hist_data.empty or len(hist_data) < days:
            return None
        avg_volume = hist_data['volume'].mean()
        current_volume = curAPI.intraday_volume(security)
        if current_volume is None:
            return None
        if current_volume / avg_volume > volume_threshold:
            return True
        return None
    except Exception as e:
        curAPI.log_info(f"检查{security}成交量失败: {e}")
        return None


# 计算最新价格对比基准价的比值（止损/排除大跌用）
# 基准由策略参数 stoploss_base 决定：
#   'open'（默认，现状）：今日开盘价 —— 低开缺口不计入跌幅
#   'prev_close'          ：昨日收盘价 —— 低开即计入，堵住低开缺口漏洞
def cal_cur_to_open_ratio(security):
    cur = curAPI.current(security)
    # 停牌（day_open=0）直接返 0，防除零
    if cur.day_open == 0:
        mylog.info(f"[cal_cur_to_open_ratio] {security} {curAPI.name(security)} 停牌 (day_open=0), 返 0")
        return 0
    base = cur.day_open
    s = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    if s is not None and getattr(s, 'stoploss_base', 'open') == 'prev_close' and hasattr(curAPI, 'prev_close'):
        prev = curAPI.prev_close(security)
        if prev:
            base = prev
    return (cur.last_price - base) / base


# 计算斜率（RSRS：近18日 low→high 线性回归斜率）
def _get_slope(security, days=18):
    try:
        hist_data = curAPI.history(security, days, ['high', 'low'])
        if hist_data.empty or len(hist_data) < days:
            return None
        slope = np.polyfit(hist_data['low'].values, hist_data['high'].values, 1)[0]
        return slope
    except Exception as e:
        curAPI.log_info(f"计算{security} RSRS斜率失败: {e}")
        return None


# 计算阈值（RSRS：近250日滚动20日斜率分布的 均值-2σ）
# ── 第41回修复：RSRS 历史不足 250 根的处理 ──────────────────────────────
# 旧行为（rsrs_min_bars=250，历史锚点口径）：历史不足 250 根 → 直接 return None
#   → _check_with_strength 返回 (None, 0) → select_target_etf 里 rsrs_pass is None
#   → 该标的被【整条剔除】，整个选标过程都不会考虑它。
#   本地日线起始日 = ETF 实际上市日（已核：513020 上市 2022-02-08、588220 上市 2023-09-15，
#   与本地 etf_daily.parquet 首根完全一致），故新上市标的上市后【整年】无法入选
#   （513020 剔除至 2023-02-16、588220 剔除至 2024-09-27、513520 剔除至 2020-07-03）。
# 默认行为（rsrs_min_bars=21，第41回起为默认 = 聚宽实盘口径）：历史 ≥21 根
#   （够算 2 个 20 日滚动窗口）即用【可得根数】降级计算斜率分布，不再整条剔除；不足 21 根才返回 None。
#   依据：聚宽 attribute_history 会把历史回填到 lookback_days(250) 行 → 聚宽上「250 根门槛」永不触发，
#   聚宽实盘行为 = 去门槛；本地默认已对齐（历史锚点口径 250 仍可显式指定以复现第35~40回）。
def _get_beta(security, lookback_days=250, window=20):
    try:
        # 最少可用根数（地板值）：
        #   21 （默认 = 聚宽实盘口径）→ 历史 ≥21 根（够算 2 个 20 日滚动窗口）即用可得根数计算
        #   250（历史锚点口径）      → 历史不足 250 根即返回 None（逐位复现第35~40回）
        min_bars = getattr(curAPI, 'rsrs_min_bars', 21) or 21
        hist_data = curAPI.history(security, lookback_days, ['high', 'low'])
        if hist_data.empty or len(hist_data) < min_bars:
            return None
        # ── 清洗：丢掉 high/low 含 NaN / ±Inf 的行 ──
        frame = hist_data[['high', 'low']].replace([np.inf, -np.inf], np.nan).dropna()
        if len(frame) < window + 1:
            return None
        high = frame['high'].values.astype(float)
        low = frame['low'].values.astype(float)
        # ── 向量化：一次算出所有 20 日滚动窗口的 OLS 斜率 ──
        # 闭式解 cov(low, high) / var(low) ≡ np.polyfit(low, high, 1)[0]
        # 等价性已实测（scripts/backtest_r41/verify_r41g_getbeta_equiv.py）：
        #   beta 最大相对差 2.3e-13，150 万次 slope>beta 判定 0 翻转，单次调用提速 ~75x
        n_win = len(low) - window + 1
        lo_w = np.lib.stride_tricks.as_strided(
            low, shape=(n_win, window), strides=(low.strides[0], low.strides[0]))
        hi_w = np.lib.stride_tricks.as_strided(
            high, shape=(n_win, window), strides=(high.strides[0], high.strides[0]))
        lo_c = lo_w - lo_w.mean(axis=1, keepdims=True)
        hi_c = hi_w - hi_w.mean(axis=1, keepdims=True)
        var_lo = (lo_c ** 2).sum(axis=1)
        var_hi = (hi_c ** 2).sum(axis=1)
        with np.errstate(invalid='ignore', divide='ignore'):
            slopes = (lo_c * hi_c).sum(axis=1) / var_lo
        # 剔除无效窗口：价格无波动(std=0) 或斜率非有限
        valid = np.isfinite(slopes) & (var_lo > 0) & (var_hi > 0)
        slope_list = slopes[valid]
        if len(slope_list) < 2:
            return None

        mean_slope = np.mean(slope_list)
        std_slope = np.std(slope_list)
        beta = mean_slope - 2 * std_slope
        return beta
    except Exception as e:
        curAPI.log_info(f"计算{security} RSRS Beta失败: {e}")
        return None


# RSRS 强度：斜率是否站上阈值 + 相对强度（选标二次过滤用）
def _check_with_strength(security):
    _slope = _get_slope(security)
    _beta = _get_beta(security)

    if _slope is None or _beta is None:
        return None, 0
    _strength = (_slope - _beta) / abs(_beta) if _beta != 0 else 0
    return _slope > _beta, _strength


# 现价是否在 N 日均线上方（选标二次过滤用，默认20日）
def _check_above_ma(security, days=20):
    try:
        hist = curAPI.history(security, days, ['close'])
        if len(hist) < days:
            return False
        ma_n = hist['close'].mean()
        current_price = curAPI.current(security).last_price
        return current_price >= ma_n
    except Exception as e:
        curAPI.log_warn(f"计算{security} {days}日均线失败: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════
# 策略基类
# ═══════════════════════════════════════════════════════════════════

class Strategy:
    def __init__(self, index, name):
        self.name = name


# ═══════════════════════════════════════════════════════════════════
# handlebar 4 任务分发入口（按名称从 g 取策略实例执行）
# ═══════════════════════════════════════════════════════════════════

def strategy_ETF_calc():
    s = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s and s.pre_calculate()


def strategy_ETF_sell():
    s = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s and s.execute_sell()


def strategy_ETF_buy():
    s = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s and s.execute_buy()


def strategy_ETF_stop_loss_by_cur_day():
    s = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s and s.stop_loss_by_cur_day()


# ═══════════════════════════════════════════════════════════════════
# ETF轮动策略 v7
# ═══════════════════════════════════════════════════════════════════

class ETF_Rotation_Strategy6(Strategy):
    def __init__(self, index, name):
        super().__init__(index, name)

        self.momentum_day = 25  # 动量计算周期 25天
        # [2026-09-04] 随单日急跌罚分机制一并停用（原因见 get_socre 内注释，取消注释即回滚）：
        # self.single_thresold = 0.95  # 近五日有单次下跌 4%
        self.total_thresold = 0.95  # 近五日累计下跌   5%

        self.enable_stop_loss_by_cur_day = True  # 检查当日下跌，大跌的不买或者卖出
        self.stoploss_limit_by_cur_day = -0.03  # 当日亏损 -3%

        self.enable_volume_check = True  # 成交量检测

        # ── 对照实验参数（默认值 = 现网行为，不影响 BASE 结果）──
        # 动量序列里"今日价"的处理：
        #   'dup' （默认，现状）：25根日线（含今日日线收盘）+ 今日现价 → 今日价重复计入 2 次
        #   'once'              ：25根日线（截至昨日）+ 今日现价 → 今日价只计 1 次
        #   'off'               ：仅 25根日线（截至昨日）→ 动量完全不含今日价
        self.momentum_today = 'dup'
        # 止损/买入排除的跌幅基准：'open'=今日开盘（默认）/ 'prev_close'=昨日收盘
        self.stoploss_base = 'open'
        # [2026-09-03 对照实验 6] get_etf_rank 初筛的动量分生效区间（实盘行为 = 0 < score < 5）：
        #   valid_etfs = score > score_min 且 score < score_max
        #   score_min 调低 → 纳入负动量乃至 -8 单日急跌罚分标的（罚分恰好 -8，下限 > -8 时恒被排除）
        #   score_max 调高 → 放过年化爆表的超高得分标的
        #   默认值 = 现网行为，不影响任何历史锚点
        self.score_min = 0.0
        self.score_max = 5.0

        self.target_to_buy = ''   # 每日最优etf
        self.target_to_sell = ''  # 计划卖出的

        # ── 回撤区间过滤器（v8 / v9；默认全关 = v7 行为，历史锚点逐位不变）──
        # 默认 pullback_filter_enable=False → get_etf_rank 不走过滤器 → 与改造前完全一致。
        self.pullback_filter_enable = False      # False = 完全回退 v7 行为
        self.pullback_penalty_mode = 'none'      # 'none' | 'hard'(v8.1) | 'soft'(v8.2)
        self.pullback_metric_version = 'v8'      # 'v8' | 'v9'（口径版本，见 _check_pullback_filter）
        self.pullback_soft_multiplier = 0.2      # 软罚乘数（扫描结论 0.2 最优）
        self.pullback_hard_penalty = -11.0       # 硬罚分值（须 < 0，被 score>0 过滤排除）
        self.pullback_trigger_count = 0          # 触发次数（诊断用，不影响选股）
        # 回撤触发区间（[lo, hi]），2026-11-06 第33回起可配置：
        #   hi = 区间上界：回撤浅于此属正常波动，不罚（dd <= hi 才进带）
        #   lo = 区间下界：None = 无下界 = 「深度单调罚」（取消深跌超卖豁免区，
        #        回撤越深越该罚，不再因为跌太深而免罚）；数值 = 带内下界（dd >= lo 才进带）
        #   默认 -0.08 / -0.05 = 第26~32回 v8/v9 窄带，逐位不变（历史锚点安全）
        self.pullback_lo = -0.08
        self.pullback_hi = -0.05

        # ── 短期动量过滤器（v7 扩展；默认全关 = v7 行为，历史锚点逐位不变）──
        # 目的：过滤"连续拉升后突然掉头"的品种——主动量分(25日)仍确认上行趋势，
        #       但短期(8/15/20日)动量已转负 = 拐头下跌，此时买入往往接在阶段顶部。
        # 开关关闭时 get_etf_rank 里整段短路，行为与改造前完全一致。
        self.short_mom_filter_enable = False    # False = 完全回退 v7 行为
        self.short_mom_days = 15                # 短期动量窗口（交易日）：对照 8 / 15 / 20
        self.short_mom_metric = 'score'         # 'score'=复用 get_socre(年化×R²) | 'ret'=短期简单收益率
        self.short_mom_threshold = 0.0          # 短期动量分 < 此值才触发（0 = 负分即触发）
        self.short_mom_penalty_mode = 'hard'    # 'hard'(排除) | 'soft'(降级保留)
        self.short_mom_hard_penalty = -11.0     # 硬罚分值（须 < 0，被 score>0 过滤排除）
        self.short_mom_soft_multiplier = 0.2    # 软罚乘数（沿用 v8.2 扫描结论 0.2）
        self.short_mom_trigger_count = 0        # 触发次数（诊断用，不影响选股）
        self.short_mom_diag = []                # 触发明细（诊断用：code/date/short_score/score）

        # ── 双过滤器接入顺序（2026-11-12 第40回补充验证项）──
        #   'momentum_first'（默认）：先短期动量（v10）、后回撤过滤（v8/v9）
        #   'pullback_first'：先回撤过滤、后短期动量（第40回原始顺序，供复现对照）
        # 两段独立：hard 返回常数 -11，soft 返回 score×0.2，触发判定均不依赖输入 score。
        # 因此复合次序可交换，最终 score 一致；仅各段的诊断触发计数归属可能不同。
        self.filter_order = 'momentum_first'

    # ── 执行卖出 ──

    def execute_sell(self):
        target_code = self.target_to_sell
        if target_code:
            current_hold_list = curAPI.positions()
            for code in current_hold_list:
                if code == target_code:
                    mylog.warn(f"卖出 {curAPI.name(code)}({code})")
                    curAPI.order_target_value(code, 0)
            return

    # ── 执行买入 ──

    def execute_buy(self):
        target_code = self.target_to_buy
        if target_code:
            available_cash = curAPI.available_cash()   # 已含上限
            if available_cash > 100:                    # ≤100 元不够一手，放弃
                mylog.warn(f"买入 {curAPI.name(target_code)}({target_code}), 金额{available_cash:.2f}")
                curAPI.order_target_value(target_code, available_cash)

    # ── 初始预计算 ──

    def pre_calculate(self):
        mylog.info("-----------pre_calculate-----------")

        etf_list = []
        for etf in curAPI.g_get('etf_pools', []):
            if self.enable_stop_loss_by_cur_day:
                ratio = cal_cur_to_open_ratio(etf)
                if ratio <= self.stoploss_limit_by_cur_day:
                    mylog.info(f"{etf} {curAPI.name(etf)} 进入跌幅达到 {ratio * 100:.2f}%, 已排除")
                    continue
            etf_list.append(etf)

        # 根据动量分和日内跌幅，初步过滤
        code_list = self.get_etf_rank(etf_list)

        target_etf = self.select_target_etf(code_list)

        # 检查当前持仓，拿到持仓的etf.默认只买一个etf
        current_etf = None
        for hold_etf in curAPI.positions():
            if hold_etf in curAPI.g_get('etf_pools', []):
                current_etf = hold_etf
                break

        mylog.info(f"当前持仓为：{curAPI.name(current_etf)}，今日目标：{curAPI.name(target_etf)}")

        if (current_etf and current_etf != target_etf):
            self.target_to_sell = current_etf
            self.target_to_buy = target_etf
            mylog.warn(f"ETF轮动调仓: 卖出：{curAPI.name(current_etf)} -> 买入：{curAPI.name(target_etf)}")
        elif not current_etf and target_etf:
            self.target_to_sell = None
            self.target_to_buy = target_etf
            mylog.warn(f"ETF轮动建仓: ：{curAPI.name(target_etf)}({target_etf})")
        elif current_etf == target_etf:
            self.target_to_sell = None
            self.target_to_buy = None
            mylog.warn(f"KEEP")

        return

    # ── 回撤区间过滤器（v8 / v9）──
    # 识别"先涨后回调"的危险形态：动量分已确认上行趋势，但近 20 日从阶段高点
    # 回撤 5~8%（趋势松动，不是超卖反弹）；深跌（>8%）不罚。
    #   硬罚（v8.1）：score = -11，直接排除
    #   软罚（v8.2）：score × 0.2，降级保留
    # 口径版本（pullback_metric_version）：
    #   'v8'：回撤分子 = closes[-1]（最近已完成交易日收盘）；涨幅分子 = closes[-2]（再前一日收盘）
    #   'v9'：回撤分子 = 今日当前价 last_price；涨幅分子 = closes[-1]（最近已完成交易日收盘）
    # 参数内聚在本方法顶部局部常量；罚分模式由 self.pullback_penalty_mode 决定。
    # 触发区间由 self.pullback_lo / self.pullback_hi 决定（第33回起可配置）：
    #   in_band = (dd <= hi) and (lo is None or dd >= lo)
    #   lo=None 即「深度单调罚」：取消深跌超卖豁免区，回撤越深越该罚。
    def _check_pullback_filter(self, code, score):
        """回撤区间过滤器：判定 + 罚分一体。返回罚分后的最终动量分。"""
        PULLBACK_W = 20         # 回撤观察窗口（交易日）；长窗铁证 20 > 10
        PRIOR_UP_W = 25         # 先涨观察窗口（交易日），与 momentum_day 对齐
        PRIOR_UP_TH = 0.05      # 先涨阈值：前 25 日累计涨幅 > 5%
        is_v9 = self.pullback_metric_version == 'v9'
        pullback_lo = self.pullback_lo   # None = 无下界（深度单调罚）
        pullback_hi = self.pullback_hi

        try:
            need = max(PULLBACK_W, PRIOR_UP_W + 1) + 2
            hist = curAPI.history(code, need, ['close'])
            closes = hist['close'].values

            if len(closes) < PRIOR_UP_W + 2:
                return score  # 历史数据不足，不触发

            # 先涨条件：涨幅终点 v8=closes[-2] / v9=closes[-1]（跨度均为 25 个交易日间隔）
            if is_v9:
                ret_pre = closes[-1] / closes[-1 - PRIOR_UP_W] - 1.0
            else:
                ret_pre = closes[-2] / closes[-2 - PRIOR_UP_W] - 1.0
            if ret_pre <= PRIOR_UP_TH:
                return score  # 先涨条件不满足

            if is_v9:
                # 回撤用今日当前价：窗口 = 最近 20 个已完成交易日收盘 + 今日价
                today_px = curAPI.current(code).last_price
                window = list(closes[-PULLBACK_W:])
                if today_px and today_px > 0:
                    window.append(today_px)
                    dd = today_px / max(window) - 1.0
                else:
                    dd = closes[-1] / max(window) - 1.0
            else:
                # 回撤用最近已完成交易日收盘
                recent = closes[-PULLBACK_W:]
                dd = closes[-1] / recent.max() - 1.0

            in_band = (dd <= pullback_hi) and (pullback_lo is None or dd >= pullback_lo)
            if in_band:
                self.pullback_trigger_count += 1
                if self.pullback_penalty_mode == 'hard':
                    return self.pullback_hard_penalty
                return score * self.pullback_soft_multiplier

            return score
        except Exception as e:
            mylog.info(f"[回撤过滤] {code} 检查失败: {e}")
            return score

    def _short_momentum_return(self, code, days):
        """短期简单收益率（'ret' 口径专用）：近 N 个交易日跨度收益。

        与 get_socre 的 'dup' 口径对齐：价格序列 = 最近 N 根日线收盘 + 今日现价。
          · 盘中模式：history 已排除当日日线 → 序列 = 截至昨日 N 根 + 今日价，跨度 N 个间隔
          · 日线模式：history 含当日日线 → 序列含今日日线 + 今日价（今日价重复计入，与 get_socre 一致）
        返回 None = 数据不足/异常（调用方按"不触发"处理，避免误杀）。
        """
        try:
            hist = curAPI.history(code, days + 1, ['close'])
            closes = hist['close'].values
            if len(closes) < days + 1:
                return None
            window = [float(x) for x in closes[-days:]]
            today = curAPI.current(code).last_price
            if today and today > 0:
                window.append(float(today))
            else:
                return None
            base = window[0]
            if base <= 0:
                return None
            return window[-1] / base - 1.0
        except Exception as e:
            mylog.info(f"[短期动量] {code} 收益率计算失败: {e}")
            return None

    # ── 短期动量过滤器（v7 扩展，独立方法，不改动 _check_pullback_filter）──
    # 识别"连续拉升后突然掉头"的形态：
    #   主动量分(25日) > 0 —— 长期趋势仍向上（这是入选的前提）
    #   短期动量分(N日) < 0 —— 近 N 日已掉头向下 → 接在阶段顶部，风险高
    # 短期动量分直接复用 get_socre：同一回归口径（年化收益 × R²），只是把窗口
    # 从 25 日换成 N 日，因此短窗与长窗分值不可直接比较（权重 linspace(1,2) 随
    # 窗口自适应），阈值须按实测分布标定。
    #
    # 分数控制（short_mom_threshold）——解决"排除掉回调几天后续涨的品种"：
    #   'score' 口径（复用 get_socre，年化×R²）：
    #     = 0.0    短期动量分为负即排除（**唯一有实际操作空间的取值**）
    #     = -0.5   实测只触发 0.9%~5.3%（几乎不改变选标）
    #     = -1.0   实测【0 次触发】= 完全不过滤的 no-op
    #     原因：年化 + R² 双重缩放把"小幅下跌"压到 [-0.9, 0] 区间，
    #           负值下限天然被压缩 → 放宽档在数学上不存在（详见第39回 §三 发现①）
    #   'ret' 口径（短期简单收益率，_short_momentum_return）：
    #     = 0.0    短期收益 < 0 即排除（较严）
    #     = -0.03  短期跌幅 > 3% 才排除（**实测甜点**：收益最高 + 最坏年回撤最低）
    #     = -0.05  跌幅 > 5% 才排除（更宽松，收益回落）
    #   分数控制只作用于"是否触发"，触发后的处理由 penalty_mode 决定：
    #     'hard' 排除（返回 -11，被 score>0 过滤直接剔掉）
    #     'soft' 降级保留（score × 0.2，仍可作为次优候选参与轮动）
    #   实盘建议：15 日窗口 + hard + （score/0 或 ret/-0.03），详见第39回报告
    def _check_short_momentum_filter(self, code, score):
        """短期动量过滤器：判定 + 罚分一体。返回罚分后的最终动量分。

        与 _check_pullback_filter 完全独立：两者可叠加使用，互不干扰。
        """
        try:
            if getattr(self, 'short_mom_metric', 'score') == 'ret':
                short_score = self._short_momentum_return(code, self.short_mom_days)
                if short_score is None:
                    return score  # 数据不足/异常 → 不触发，避免误杀
            else:
                short_score = self.get_socre(code, self.short_mom_days)
                # get_socre 内部异常时返回 -99（计算失败，非真实掉头）→ 不触发，避免误杀
                if short_score <= -90:
                    return score
            if short_score >= self.short_mom_threshold:
                return score  # 短期动量未掉头 → 不触发

            self.short_mom_trigger_count += 1
            try:
                self.short_mom_diag.append({
                    'code': code,
                    'date': curAPI.current_dt().strftime('%Y%m%d'),
                    'short_score': round(float(short_score), 6),
                    'score': round(float(score), 6),
                })
            except Exception:
                pass  # 诊断记录失败不影响选股

            if self.short_mom_penalty_mode == 'hard':
                return self.short_mom_hard_penalty
            return score * self.short_mom_soft_multiplier
        except Exception as e:
            mylog.info(f"[短期动量过滤] {code} 检查失败: {e}")
            return score

    # ── 获取etf排行榜 ──
    def get_etf_rank(self, etf_list):
        df_scores_data = pd.DataFrame(index=etf_list, columns=["annualized_returns", "r2", "score"])

        for code in etf_list:
            score = self.get_socre(code, self.momentum_day)

            # 两段独立过滤器默认「短期动量 v10 → 回撤 v8/v9」，顺序可为历史回测复现覆盖。
            # 任一段触发即返回该段罚分；score<=0 即被排除、后续段不覆盖前段。
            filters = []
            if self.short_mom_filter_enable:
                filters.append(self._check_short_momentum_filter)
            if self.pullback_filter_enable:
                filters.append(self._check_pullback_filter)
            if getattr(self, 'filter_order', 'momentum_first') == 'pullback_first':
                filters.reverse()
            for _f in filters:
                if score > 0:
                    score = _f(code, score)

            df_scores_data.loc[code, "score"] = score

        sorted_scores = df_scores_data.sort_values('score', ascending=False)

        index_rank = [(etf, row["score"]) for etf, row in sorted_scores.iterrows()]
        score_str = " > ".join([f"{curAPI.name(etf)}:{float(score):.3f}" for etf, score in index_rank[:5]])
        mylog.info(f"ETF初始得分: {score_str}")

        valid_etfs = sorted_scores[(sorted_scores['score'] > self.score_min) & (sorted_scores['score'] < self.score_max)]

        return valid_etfs.index.tolist()

    # ── 计算动量分 ──

    def get_socre(self, stock, momentum_day=25):
        try:
            mode = getattr(self, 'momentum_today', 'dup')
            intraday = getattr(curAPI, 'use_intraday', False)
            if intraday:
                # 盘中模式：history 已自动排除当日日线 → 序列 = 截至昨日的 N 根收盘
                # 【动量防重复不变量】history(1d) 的最后一根严格早于今日（MockAPI
                # 在盘中模式把日线 end 截到昨日），今日动量仅由 last_price 这一个
                # 来源提供——历史序列与今日价两源不重叠，今日只计 1 次。
                # 修改这里或 MockAPI.history 的截断逻辑时必须保持该不变量。
                hist_close = curAPI.history(stock, momentum_day, ['close'])["close"].values
                prices = hist_close if mode == 'off' else np.append(hist_close, curAPI.current(stock).last_price)
            elif mode == 'dup':
                # 现状：近25日收盘（含今日日线）+ 当日现价
                hist_data = curAPI.history(stock, momentum_day, ['close'])
                hist_close = hist_data["close"].values
                prices = np.append(hist_close, curAPI.current(stock).last_price)
            else:
                # 排除今日日线：多取 1 根后丢弃最后一根（今日）
                hist_data = curAPI.history(stock, momentum_day + 1, ['close'])
                hist_close = hist_data["close"].values[:-1]
                prices = hist_close if mode == 'off' else np.append(hist_close, curAPI.current(stock).last_price)

            log_prices = np.log(prices)
            weights = curAPI.g_get('momentum_weights', None) or np.linspace(1, 2, len(log_prices))  # [2026-09-14 第12回] 权重参数化扩展,默认行为零变化

            x = np.arange(len(log_prices))
            y = np.log(prices)
            slope, intercept = np.polyfit(x, y, 1, w=weights)

            annualized_returns = math.pow(math.exp(slope), 250) - 1

            y_pred = slope * x + intercept
            ss_res = np.sum(weights * (y - y_pred) ** 2)
            ss_tot = np.sum(weights * (y - np.mean(y)) ** 2)
            r_squared = 1 - (ss_res / ss_tot) if ss_tot != 0 else 0

            momentum_score = annualized_returns * r_squared

            # ── [2026-09-04 老大拍板] 单日急跌罚分机制（-8）停用 ──
            # 原规则：近 3 日任一日较前收盘单日跌超 5%（阈值 single_thresold=0.95）→ 动量分盖为 -8。
            # （__init__ 注释「近五日有单次下跌 4%」有误：实为跌超 5%、窗口为近 3 日。）
            # 停用原因（见 docs/对照实验记录_第8回_无罚分真实得分区间敏感性_20260903.md）：
            #   1) 罚分日多为反弹前夜而非下跌起点：11 年 207 次罚分事件 +25d 中位 +3.62%
            #      （胜率 64.7%）≫ 无条件基准 +1.03%，防飞刀规则样本内净贡献为负；
            #   2) -8 把真实动量（年化收益×R² 连续值）盖成离散假分，扭曲候选排序；
            #   3) 去罚分且保留 (0,5)：11 年窗 104.09x→108.17x，6 年窗 36.57x→37.67x，回撤/胜率不劣。
            # 老大 9/4 决定：去掉罚分机制，区间保持 (0,5)，接受弱市日清仓持现行为。代码注释保留以便回滚。
            # if min(prices[-1] / prices[-2], prices[-2] / prices[-3], prices[-3] / prices[-4]) < self.single_thresold:
            #     momentum_score = -8

            return momentum_score
        except Exception as e:
            mylog.info(f"计算{stock}动量得分失败: {e}")
            return -99

    # ── 二次过滤 ──

    def select_target_etf(self, code_list):
        target_etf = None
        for stock in code_list:
            if _get_volume_ratio(stock) is not None:
                continue

            rsrs_pass, stock_strength = _check_with_strength(stock)

            mylog.info(f"{curAPI.name(stock)}, rsrs_pass:{rsrs_pass}, strength:{stock_strength:.3f}, "
                       f"五日线上:{_check_above_ma(stock, 5)},十日线上:{_check_above_ma(stock, 10)}")

            if rsrs_pass is None or not rsrs_pass:
                continue
            if stock_strength > 0.15:
                return stock
            elif stock_strength > 0.03 and _check_above_ma(stock, 5):
                return stock
            elif _check_above_ma(stock, 10):
                return stock

        return None

    # ── 日内止损 ──

    def stop_loss_by_cur_day(self):
        if not self.enable_stop_loss_by_cur_day:
            curAPI.log_info("[stop_loss] 日内止损开关关闭，跳过")
            return

        current_hold_list = curAPI.positions()
        if not current_hold_list:
            curAPI.log_info("[stop_loss] 无持仓，无需检查，直接返回（不会调 current()）")
            return
        for hold_etf in current_hold_list:
            cur = curAPI.current(hold_etf)
            cur_price, open_price = cur.last_price, cur.day_open
            cur_ratio = cal_cur_to_open_ratio(hold_etf)
            base_desc = '开盘' if getattr(self, 'stoploss_base', 'open') == 'open' else '昨收'
            curAPI.log_info(f"[stop_loss] {hold_etf} {curAPI.name(hold_etf)}：现价={cur_price} 基准({base_desc})跌幅={cur_ratio * 100:.2f}%"
                            f"（止损线 {self.stoploss_limit_by_cur_day * 100:.1f}%）")
            if cur_ratio < self.stoploss_limit_by_cur_day:
                curAPI.log_warn(f"{hold_etf} {curAPI.name(hold_etf)} 距基准价跌幅 {cur_ratio * 100:.2f}% 清仓处理")
                curAPI.order_target_value(hold_etf, 0)
