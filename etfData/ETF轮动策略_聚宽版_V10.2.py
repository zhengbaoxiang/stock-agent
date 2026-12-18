"""ETF 动量轮动策略 v10.2 · 聚宽
V8.2 软回撤过滤 + ret12_r3_hard 短期动量硬排除。
"""


import math
import numpy as np
import pandas as pd


# ── 行情状态：True=牛市(硬罚-11) / False=熊市震荡(软罚×0.2) ──
MARKET_IS_BULL = False

# ── 股池（7只；底部注释行可手动取消 # 启用）──

ETF_POOLS = [
    '159915.XSHE',  # 创业板
    '588220.XSHG',  # 科创板100
    '501018.XSHG',  # 南方原油
    '518880.XSHG',  # 黄金ETF
    '513520.XSHG',  # 日经225
    '513100.XSHG',  # 纳指100
    '513020.XSHG',  # 港股科技
    # '510180.XSHG',  # 上证180ETF华安（手动启用：取消 # 即入池，替换现有标的）
    # '510880.XSHG',  # 红利ETF（手动启用：取消 # 即入池，替换现有标的）
]

# 诊断日志（空列表=关闭）
CURRENT_DIAG_CODES = ['513100.XSHG']


# ── 区域 1：API 适配层 ──

class CurAPI:
    def __init__(self, context):
        self.context = context

    def positions(self):
        return list(self.context.portfolio.positions)

    def available_cash(self):
        return self.context.portfolio.available_cash

    def current_dt(self):
        return self.context.current_dt

    def history(self, security, n, fields, unit='1d'):
        return attribute_history(security, n, unit, fields)

    def intraday_volume(self, security):
        current_dt = self.current_dt()
        df_vol = get_price(
            security, start_date=current_dt.date(), end_date=current_dt,
            frequency='1m', fields=['volume'],
            skip_paused=False, fq='pre', panel=True, fill_paused=False,
        )
        if df_vol is None or df_vol.empty:
            return None
        return df_vol['volume'].sum()

    def current(self, security):
        try:
            cd = get_current_data()[security]
        except Exception as e:
            self.log_warn(f"[current] {security} get_current_data 取值异常: {e}")
            raise
        if security in CURRENT_DIAG_CODES:
            lp = getattr(cd, 'last_price', None)
            do = getattr(cd, 'day_open', None)
            paused = getattr(cd, 'paused', None)
            flag = ' ⚠存在0值' if (lp in (0, 0.0) or do in (0, 0.0)) else ''
            # self.log_warn(f"[current] {security} last_price={lp} day_open={do} paused={paused}{flag}")
        return cd

    def name(self, security):
        if security is None:
            return '空'
        try:
            return get_security_info(security).display_name
        except Exception:
            return "无"

    def order_target_value(self, security, amount):
        return order_target_value(security, amount)

    def run_daily(self, func, time):
        return run_daily(func, time=time)

    def log_info(self, msg):
        log.info(msg)

    def log_warn(self, msg):
        log.warn(msg)

    def log_set_level(self, category, level):
        try:
            log.set_level(category, level)
        except Exception:
            pass

    def g_get(self, name, default=None):
        return getattr(g, name, default)

    def g_set(self, name, value):
        g.__setattr__(name, value)


def refresh_curAPI(context):
    """聚宽每次回调都重建 curAPI（context 由 run_daily 传入）"""
    globals()['curAPI'] = CurAPI(context)


# ── 区域 2：聚宽入口 ──

def set_backtest():
    set_benchmark('000300.XSHG')
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_slippage(FixedSlippage(0.002), type='stock')
    set_slippage(FixedSlippage(0.001), type='fund')
    cost_configs = [
        ('stock', 0.0005, 2 / 10000, 5),
        ('fund', 0, 1 / 10000, 0),
        ('mmf', 0, 0, 0),
    ]
    for asset_type, close_tax, commission, min_comm in cost_configs:
        set_order_cost(
            OrderCost(open_tax=0, close_tax=close_tax,
                      open_commission=commission, close_commission=commission,
                      close_today_commission=0, min_commission=min_comm),
            type=asset_type,
        )


def record_data():
    current_hold_list = curAPI.positions()
    current_hold = current_hold_list[0] if current_hold_list else None
    for code in curAPI.g_get('etf_pools', []):
        record(**{f"{curAPI.name(code)}": 1 if code == current_hold else 0})


def set_strategy_params(context):
    # 股池固定 = 顶部 ETF_POOLS（7 只；510180/510880 注释行可手动启用替换）
    g.etf_pools = list(ETF_POOLS)


def initialize(context):
    refresh_curAPI(context)   # 初始化即建 curAPI，避免首次回调前 curAPI 未定义（与 QMT/Ptrade 一致）
    set_backtest()
    set_strategy_params(context)
    log.set_level('order', 'error')

    g.base_proportion = [1]
    g.strategys = {}
    strategy_configs = [
        (0, 'ETF轮动策略', ETF_Rotation_Strategy102),
    ]
    for idx, name, strategy_class in strategy_configs:
        if idx < len(g.base_proportion) and g.base_proportion[idx] > 0:
            g.strategys[name] = strategy_class(index=idx, name=name)

    g.hold_list = []

    # 每分钟运行     
    # run_daily(func1, time='every_bar')  
    
    # 定时运行
    run_daily(strategy_ETF_stop_loss_by_cur_day, time='10:00')
    run_daily(strategy_ETF_calc, time='10:31')
    run_daily(strategy_ETF_sell, time='10:33')
    run_daily(strategy_ETF_buy, time='10:35')


# ── 区域 3：策略主体（三版逐字一致）──


class MyLog:
    def __init__(self, openLog):
        self.openLog = openLog

    def info(self, msg):
        self.openLog and curAPI.log_info(msg)

    def warn(self, msg):
        self.openLog and curAPI.log_warn(msg)


mylog = MyLog(True)   # True=打开业务日志（调仓/得分/买卖）；改 False 静音


def _get_volume_ratio(security, days=7, volume_threshold=2):
    try:
        hist_data = curAPI.history(security, days, ['volume'])
        if hist_data.empty or len(hist_data) < days:
            return
        avg_volume = hist_data['volume'].mean()
        current_volume = curAPI.intraday_volume(security)
        if current_volume is None:
            return
        _volume_ratio = current_volume / avg_volume
        if _volume_ratio > volume_threshold:
            return _volume_ratio > volume_threshold
    except Exception as e:
        curAPI.log_info(f"检查{security}成交量失败: {e}")
        return


def _is_price_below_open(security):
    cur = curAPI.current(security)
    return cur.last_price < cur.day_open


def cal_cur_to_open_ratio(security):
    cur = curAPI.current(security)
    if cur.day_open == 0:
        # 停牌 ETF day_open=0，除零会报错，直接返 0
        mylog.info(f"[cal_cur_to_open_ratio] {security} {curAPI.name(security)} 停牌(day_open=0), 返 0")
        return 0
    return (cur.last_price - cur.day_open) / cur.day_open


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


def _get_beta(security, lookback_days=250, window=20):
    try:
        hist_data = curAPI.history(security, lookback_days, ['high', 'low'])
        # 聚宽 attribute_history 会把历史自动补齐到 lookback_days 行（上市前用回填/模拟价），
        # 并自动过滤 NaN → 原「len(hist_data) < lookback_days → return」门槛在聚宽上永不触发（死代码）。
        # 已去掉该门槛：历史不足时用可得根数降级计算滚动斜率分布（与本地 rsrs_min_bars=21 档同口径）。
        # 下方 slope_list < 2 的保护保留（历史 <21 根时仍安全返回 None）。
        if hist_data.empty:
            return
        # ── 清洗：丢掉 high/low 含 NaN / ±Inf 的行（回填价可能带无效值）──
        frame = hist_data[['high', 'low']].replace([np.inf, -np.inf], np.nan).dropna()
        if len(frame) < window + 1:
            return None
        high = frame['high'].values.astype(float)
        low = frame['low'].values.astype(float)
        # ── 向量化：一次算出所有 20 日滚动窗口的 OLS 斜率 ──
        # 闭式解 cov(low, high) / var(low) ≡ np.polyfit(low, high, 1)[0]
        # 用 as_strided（numpy>=1.10）而非 sliding_window_view（>=1.20）——
        # 聚宽 numpy 版本未知，版本不符会在 except 里被吞成 return None（RSRS 整体失效）。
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


def _check_with_strength(security):
    _slope = _get_slope(security)
    _beta = _get_beta(security)
    if _slope is None or _beta is None:
        return None, 0
    _strength = (_slope - _beta) / abs(_beta) if _beta != 0 else 0
    return _slope > _beta, _strength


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


def _calculate_rsi(security, timeperiod=14):
    try:
        hist = curAPI.history(security, timeperiod + 1, ['close'])
        if hist.empty or len(hist) < timeperiod + 1:
            return 50
        closes = hist['close'].values
        deltas = np.diff(closes)
        gains = (deltas > 0) * deltas
        losses = (deltas < 0) * -deltas
        avg_gain = np.mean(gains[-timeperiod:])
        avg_loss = np.mean(losses[-timeperiod:])
        if avg_loss == 0:
            return 100 if avg_gain > 0 else 50
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))
        return rsi
    except Exception as e:
        curAPI.log_info(f"计算 {security} RSI 失败: {e}")
        return 50


class Strategy:
    """策略基类"""

    def __init__(self, index, name):
        self.name = name


def strategy_ETF_stop_loss_by_cur_day(context=None):
    refresh_curAPI(context)
    mylog.info("----------- 10:00 -----------")
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.stop_loss_by_cur_day()


def strategy_ETF_calc(context=None):
    refresh_curAPI(context)
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.pre_calculate()


def strategy_ETF_sell(context=None):
    refresh_curAPI(context)
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.execute_sell()


def strategy_ETF_buy(context=None):
    refresh_curAPI(context)
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.execute_buy()


def strategy_ETF_check(context=None):
    refresh_curAPI(context)
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.check()


class ETF_Rotation_Strategy102(Strategy):
    """ETF 轮动策略 v10.2（V8.2软回撤 + ret12硬排除）。"""

    def __init__(self, index, name):
        super().__init__(index, name)

        self.momentum_day = 25  # 动量计算周期 25 天
        # [2026-09-04] 随单日急跌罚分机制一并停用（原因见 get_socre 内注释，取消注释即回滚）：
        # self.single_thresold = 0.95  # 近五日有单次下跌 4%
        self.total_thresold = 0.95  # 近五日累计下跌 5%

        self.enable_stop_loss_by_cur_day = True   # 检查当日下跌，大跌的不买或者卖出
        self.stoploss_limit_by_cur_day = -0.03   # 当日亏损 -3%

        self.enable_volume_check = True           # 成交量检测

        # 动量分生效区间（与 backtest/strategy_body.py 回测口径一致）
        #   score_min 调低 → 纳入负动量乃至罚分标的
        #   score_max 调高 → 放过年化爆表的超高得分标的
        #   震荡市可临时把 score_min 提到 0.5，强制"弱趋势日主动持现"（第23回：回撤均值 13.32%→11.54%）
        self.score_min = 0.0
        self.score_max = 5.0

        # 回撤区间过滤器开关（False = 完全回退 v7 行为）
        self.pullback_filter_enable = True

        # 短期动量硬排除（第40回 10.2 组合：v8软回撤 + ret12_r3_hard；默认启用）
        #   口径：近 12 个交易日简单收益率 < -3% → 硬排除（-11）
        self.short_mom_filter_enable = True
        self.short_mom_days = 12
        self.short_mom_threshold = -0.03

        self.target_to_buy = ''
        self.target_to_sell = ''

    # ── 回撤区间过滤器（v8）──
    # 识别"先涨后回调"的危险形态：动量分已确认上行趋势，但近 20 日从阶段高点
    # 回撤 5~8%（趋势松动，不是超卖反弹）；深跌（>8%）不罚。
    #   硬罚（牛市）：score = -11，直接排除
    #   软罚（熊市/震荡）：score × 0.2，降级保留
    # 参数内聚在本方法顶部局部常量；罚分模式由文件顶部 MARKET_IS_BULL 派生。
    def _check_pullback_filter(self, code, score):
        """回撤区间过滤器：判定 + 罚分一体。

        Args:
            code: 标的代码
            score: 该标的当前动量分（调用方保证 score > 0 才传入）

        Returns:
            罚分后的最终动量分：未触发返回原 score；硬罚 -11；软罚 score × 0.2
        """
        PENALTY_MODE = 'hard' if MARKET_IS_BULL else 'soft'
        SOFT_MULTIPLIER = 0.2   # 软罚乘数（扫描结论 0.2 最优）
        HARD_PENALTY = -11.0    # 硬罚分值（须 < 0，被 score>0 过滤排除）
        PULLBACK_W = 20         # 回撤观察窗口（交易日）；长窗铁证 20 > 10
        PULLBACK_LO = -0.08     # 回撤下界：深于此属超卖反弹区，不罚
        PULLBACK_HI = -0.05     # 回撤上界：浅于此属正常波动，不罚
        PRIOR_UP_W = 25         # 先涨观察窗口（交易日），与 momentum_day 对齐
        PRIOR_UP_TH = 0.05      # 先涨阈值：前 25 日累计涨幅 > 5%

        if not self.pullback_filter_enable:
            return score

        try:
            # 回撤窗口 + 先涨窗口 + 缓冲
            need = max(PULLBACK_W, PRIOR_UP_W + 1) + 2
            hist = curAPI.history(code, need, ['close'])
            closes = hist['close'].values

            if len(closes) < PRIOR_UP_W + 2:
                return score  # 历史数据不足，不触发

            # 前 N 日涨幅：昨日收盘 vs (N+1) 日前收盘
            ret_pre = closes[-2] / closes[-2 - PRIOR_UP_W] - 1.0
            if ret_pre <= PRIOR_UP_TH:
                return score  # 先涨条件不满足

            # W 日回撤：昨日收盘 vs W 日内最高收盘
            recent = closes[-PULLBACK_W:]
            dd = closes[-1] / recent.max() - 1.0
            if PULLBACK_LO <= dd <= PULLBACK_HI:
                if PENALTY_MODE == 'hard':
                    mylog.info(
                        f"[回撤过滤] {code} {curAPI.name(code)} "
                        f"前{PRIOR_UP_W}日涨{ret_pre*100:.1f}% "
                        f"{PULLBACK_W}日回撤{dd*100:.1f}% → 硬罚排除({HARD_PENALTY:.0f})"
                    )
                    return HARD_PENALTY
                mylog.info(
                    f"[回撤过滤] {code} {curAPI.name(code)} "
                    f"前{PRIOR_UP_W}日涨{ret_pre*100:.1f}% "
                    f"{PULLBACK_W}日回撤{dd*100:.1f}% → 软罚降级 {score:.3f}→{score*SOFT_MULTIPLIER:.3f}(×{SOFT_MULTIPLIER})"
                )
                return score * SOFT_MULTIPLIER

            return score
        except Exception as e:
            mylog.info(f"[回撤过滤] {code} 检查失败: {e}")
            return score

    # ── 短期动量硬排除（v10.2 = ret口径·12日·跌幅>3%）──
    def _short_momentum_return(self, code, days=12):
        """短期简单收益率：近 N 个交易日跨度收益。

        与回测口径 backtest/strategy_body.py::_short_momentum_return 完全一致：
        价格序列 = 最近 N 根日线收盘 + 今日现价（盘中模式 history 已排除当日日线）。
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

    def _check_short_momentum_filter(self, code, score):
        """短期动量掉头时硬排除；关闭开关或数据异常时保持 V8 原分数。"""
        if not self.short_mom_filter_enable:
            return score
        try:
            short_ret = self._short_momentum_return(code, self.short_mom_days)
            if short_ret is None:
                return score
            if short_ret < self.short_mom_threshold:
                mylog.info(
                    f"[短期动量] {code} {curAPI.name(code)} "
                    f"{self.short_mom_days}日收益{short_ret*100:.2f}% "
                    f"< {self.short_mom_threshold*100:.0f}% → 硬罚排除(-11)"
                )
                return -11.0
            return score
        except Exception as e:
            mylog.info(f"[短期动量] {code} 检查失败: {e}")
            return score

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
            available_cash = curAPI.available_cash()
            if available_cash > 100:
                mylog.warn(f"买入 {curAPI.name(target_code)}({target_code}), 金额{available_cash:.2f}")
                curAPI.order_target_value(target_code, available_cash)

    # ── 初始预计算 ──
    def pre_calculate(self):

        etf_list = []
        for etf in curAPI.g_get('etf_pools', []):
            if self.enable_stop_loss_by_cur_day:
                ratio = cal_cur_to_open_ratio(etf)
                if ratio <= self.stoploss_limit_by_cur_day:
                    mylog.info(f"{etf} {curAPI.name(etf)} 进入跌幅达到 {ratio * 100:.2f}%, 已排除")
                    continue
            etf_list.append(etf)

        code_list = self.get_etf_rank(etf_list)
        target_etf = self.select_target_etf(code_list)

        current_etf = None
        for hold_etf in curAPI.positions():
            if hold_etf in curAPI.g_get('etf_pools', []):
                current_etf = hold_etf
                break

        mylog.info(f"当前持仓为：{curAPI.name(current_etf)}，今日目标：{curAPI.name(target_etf)}")

        if current_etf and current_etf != target_etf:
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

    # ── 获取 etf 排行榜（含回撤过滤器）──
    def get_etf_rank(self, etf_list):
        df_scores_data = pd.DataFrame(index=etf_list, columns=["annualized_returns", "r2", "score"])

        for code in etf_list:
            score = self.get_socre(code, self.momentum_day)

            # v10.2 短期动量硬排除：默认启用；先判短动量(ret12/-3%)，再沿用 V8 回撤过滤。
            if score > 0:
                score = self._check_short_momentum_filter(code, score)

            # 回撤区间过滤器 —— 仅当成绩为正时才二次过滤（score<=0 本就会被排除）
            if score > 0:
                score = self._check_pullback_filter(code, score)

            df_scores_data.loc[code, "score"] = score

        sorted_scores = df_scores_data.sort_values('score', ascending=False)

        index_rank = [(etf, row["score"]) for etf, row in sorted_scores.iterrows()]
        score_str = " > ".join([f"{curAPI.name(etf)}:{score:.3f}" for etf, score in index_rank[:5]])
        mylog.info(f"ETF初始得分: {score_str}")

        valid_etfs = sorted_scores[(sorted_scores['score'] > self.score_min) &
                                   (sorted_scores['score'] < self.score_max)]

        return valid_etfs.index.tolist()

    # ── 计算动量分 ──
    def get_socre(self, stock, momentum_day=25):
        try:
            hist_data = curAPI.history(stock, momentum_day, ['close'])
            prices = hist_data['close'].values

            current_data = curAPI.current(stock)
            prices = np.append(hist_data["close"].values, current_data.last_price)

            log_prices = np.log(prices)
            weights = np.linspace(1, 2, len(log_prices))

            x = np.arange(len(log_prices))
            y = np.log(prices)
            slope, intercept = np.polyfit(x, y, 1, w=weights)

            annualized_returns = math.pow(math.exp(slope), 250) - 1

            y_pred = slope * x + intercept
            ss_res = np.sum(weights * (y - y_pred) ** 2)
            ss_tot = np.sum(weights * (y - np.mean(y)) ** 2)
            r_squared = 1 - (ss_res / ss_tot) if ss_tot != 0 else 0

            momentum_score = annualized_returns * r_squared

            # ── [2026-09-04] 单日急跌罚分已停用 ──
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

    # ── 日内亏损检查卖出 ──
    def stop_loss_by_cur_day(self):
        if not self.enable_stop_loss_by_cur_day:
            curAPI.log_info("[stop_loss] 日内止损开关关闭，跳过")
            return

        current_hold_list = curAPI.positions()
        if not current_hold_list:
            curAPI.log_info("[stop_loss] 无持仓，无需检查")
            return
        for hold_etf in current_hold_list:
            cur_ratio = cal_cur_to_open_ratio(hold_etf)
            curAPI.log_info(f"[stop_loss] {hold_etf} {curAPI.name(hold_etf)}："
                            f"距开盘跌幅={cur_ratio * 100:.2f}%"
                            f"（止损线 {self.stoploss_limit_by_cur_day * 100:.1f}%）")
            if cur_ratio < self.stoploss_limit_by_cur_day:
                curAPI.log_warn(f"{hold_etf} {curAPI.name(hold_etf)} "
                                f"距离开盘价跌幅 {cur_ratio * 100:.2f}% 清仓处理")
                curAPI.order_target_value(hold_etf, 0)

    def check(self):
        pass
