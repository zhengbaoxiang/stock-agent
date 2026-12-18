"""ETF 动量轮动策略 v7 · 聚宽（基准版）
纯动量轮动，无回撤区间过滤器
"""

import math
import numpy as np
import pandas as pd

# 诊断日志（空列表=关闭）
CURRENT_DIAG_CODES = ['513100.XSHG']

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


# ── 区域 1：API 适配层 ──

class CurAPI:
    """API 适配层 —— 当前实现：聚宽

    initialize(context) 时注入 context，之后数据/日志/持仓/资金/时间全走这个实例。
    自建平台替换方法体时，保持方法名和签名不变即可。
    """

    def __init__(self, context):
        self.context = context   # 聚宽 context（portfolio / current_dt 都从这拿）

    # ----------------------- 账户三件套（持仓 / 资金 / 时间） -----------------------

    def positions(self):
        """持仓代码列表（聚宽式）"""
        return list(self.context.portfolio.positions)

    def available_cash(self):
        """可用现金（元）"""
        return self.context.portfolio.available_cash

    def current_dt(self):
        """当前回测/实时时间"""
        return self.context.current_dt

    # ----------------------- 数据获取 -----------------------

    def history(self, security, n, fields, unit='1d'):
        """历史 K 线（聚宽 attribute_history）"""
        return attribute_history(security, n, unit, fields)

    def intraday_volume(self, security):
        """当日累计成交量（聚宽 get_price 1m 成交量求和）"""
        current_dt = self.current_dt()
        df_vol = get_price(
            security,
            start_date=current_dt.date(),
            end_date=current_dt,
            frequency='1m',
            fields=['volume'],
            skip_paused=False,
            fq='pre',
            panel=True,
            fill_paused=False,
        )
        if df_vol is None or df_vol.empty:
            return None
        return df_vol['volume'].sum()

    def current(self, security):
        """实时行情快照（聚宽 get_current_data()[security]）

        [9/1] 停牌取值校验：诊断日志仅当标的在 CURRENT_DIAG_CODES 时输出
        （老大定：日志量大，只盯 513100 纳指100）。打印 get_current_data 返回的
        last_price / day_open / paused（停牌标志）原始值。返回对象原样返回。
        本方法直接决定日内跌幅计算（止损/选标排除）和当日现价动量计算（get_socre）。
        """
        try:
            cd = get_current_data()[security]
        except Exception as e:
            self.log_warn(f"[current] {security} get_current_data 取值异常: {e}（原样抛出，保持原行为）")
            raise
        if security in CURRENT_DIAG_CODES:
            lp = getattr(cd, 'last_price', None)
            do = getattr(cd, 'day_open', None)
            paused = getattr(cd, 'paused', None)
            flag = ' ⚠存在0值(疑似停牌/数据异常,跌幅与动量计算会失真)' if (lp in (0, 0.0) or do in (0, 0.0)) else ''
            # self.log_warn(f"[current] {security} get_current_data 返回: last_price={lp} day_open={do} paused={paused} name={getattr(cd, 'name', '?')}{flag}")
        return cd

    def name(self, security):
        """证券名称（聚宽 get_security_info）

        [2026-09-14 修复] None 短路：池内无持仓时 current_etf=None，
        get_security_info(None) 抛 ArgumentError；显式 return '空'。
        """
        if security is None:
            return '空'
        try:
            return get_security_info(security).display_name
        except Exception:
            return "无"

    # ----------------------- 交易 -----------------------

    def order_target_value(self, security, amount):
        """按目标金额下单（amount=0 即清仓）"""
        return order_target_value(security, amount)

    # ----------------------- 调度 -----------------------

    def run_daily(self, func, time):
        """注册每日定时任务（聚宽 run_daily 会给回调传 context，
        func 需能接受 context —— 区域 3 各包装函数用 context=None 默认参数兼容）"""
        return run_daily(func, time=time)

    # ----------------------- 日志 -----------------------

    def log_info(self, msg):
        log.info(msg)

    def log_warn(self, msg):
        log.warn(msg)

    def log_set_level(self, category, level):
        """聚宽特有：log.set_level('order', 'error') 过滤日志（自建平台方法体置空即可）"""
        try:
            log.set_level(category, level)
        except Exception:
            pass

    # ----------------------- 全局状态 g -----------------------

    def g_get(self, name, default=None):
        """读聚宽 g 对象属性"""
        return getattr(g, name, default)

    def g_set(self, name, value):
        """写聚宽 g 对象属性"""
        g.__setattr__(name, value)


# ── 区域 2：聚宽入口 ──

# 回测设置（聚宽特有，自建平台无需此函数）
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
            OrderCost(
                open_tax=0, close_tax=close_tax,
                open_commission=commission, close_commission=commission,
                close_today_commission=0, min_commission=min_comm,
            ),
            type=asset_type,
        )


# 绘制自定义数据（聚宽特有，自建平台无需此函数）
def record_data():
    current_hold_list = curAPI.positions()
    current_hold = current_hold_list[0] if current_hold_list else None
    for code in curAPI.g_get('etf_pools', []):
        record(**{f"{curAPI.name(code)}": 1 if code == current_hold else 0})


# ── 区域 3：策略主体 ──


# 策略参数设置
def set_strategy_params(context):
    g.etf_pools = list(ETF_POOLS)


def initialize(context):
    refresh_curAPI(context)
    set_backtest()
    set_strategy_params(context)
    log.set_level('order', 'error')

    g.base_proportion = [1]
    g.strategys = {}
    strategy_configs = [
        (0, 'ETF轮动策略', ETF_Rotation_Strategy6),
    ]
    for idx, name, strategy_class in strategy_configs:
        if idx < len(g.base_proportion) and g.base_proportion[idx] > 0:
            g.strategys[name] = strategy_class(index=idx, name=name)

    g.hold_list = []

    run_daily(strategy_ETF_stop_loss_by_cur_day, time='10:00')
    run_daily(strategy_ETF_calc, time='10:31')
    run_daily(strategy_ETF_sell, time='10:33')
    run_daily(strategy_ETF_buy, time='10:35')


class MyLog:
    def __init__(self, openLog):
        self.openLog = openLog

    def info(self, msg):
        self.openLog and curAPI.log_info(msg)

    def warn(self, msg):
        self.openLog and curAPI.log_warn(msg)


mylog = MyLog(True)  # Ptrade 调试期打开；想关掉改回 False


""" ====================== 公共函数 ====================== """

# 返回异常的成交量数值,有值表示有异常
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


# 计算最新价格是否低于开盘价
def _is_price_below_open(security):
    cur = curAPI.current(security)
    return cur.last_price < cur.day_open


# 计算最新价格对比开盘价格的比值
def cal_cur_to_open_ratio(security):
    cur = curAPI.current(security)
    # [2026-08-31] 停牌 ETF day_open=0 会触发 ZeroDivisionError,直接返 0
    if cur.day_open == 0:
        mylog.info(f"[cal_cur_to_open_ratio] {security} {curAPI.name(security)} 停牌 (day_open=0), 返 0")
        return 0
    return (cur.last_price - cur.day_open) / cur.day_open


# 计算斜率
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


# 计算阈值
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


# 计算强度
def _check_with_strength(security):
    _slope = _get_slope(security)
    _beta = _get_beta(security)

    if _slope is None or _beta is None:
        return None, 0
    _strength = (_slope - _beta) / abs(_beta) if _beta != 0 else 0
    return _slope > _beta, _strength


# 计算是否在均线上方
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


# 计算 RSI 相对强弱指数
def _calculate_rsi(security, timeperiod=14):
    try:
        hist = curAPI.history(security, timeperiod + 1, '1d', ['close']) if False else curAPI.history(security, timeperiod + 1, ['close'])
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
# -------------------------------------------------------

# 定义基类
class Strategy:
    def __init__(self, index, name):
        self.name = name


# -------------------- ETF轮动策略执行方法 --------------------
# [2026-09-18 fix] 5 个调度回调顶部现场重建 curAPI 写回模块 globals。
# 聚宽偶发回调（13:02 那种不在调度时间表的）走到 func 时能拿到正确实例；
# 即使顶层 curAPI = None 被聚宽 reload 时重置过，每次回调自己建一次，业务不会 AttributeError。
# 注意：context 是聚宽原生全局、跨 reload 稳定；CurAPI(context) 只是 __init__ 里 self.context=context，不抛错。
def refresh_curAPI(context):
    """聚宽每次回调都重建 curAPI（context 由 run_daily 传入）"""
    globals()['curAPI'] = CurAPI(context)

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


# ETF轮动策略，继承自策略基类
class ETF_Rotation_Strategy6(Strategy):
    def __init__(self, index, name):
        super().__init__(index, name)

        self.momentum_day = 25  # 动量计算周期 25天
        # [2026-09-04] 随单日急跌罚分机制一并停用（原因见 get_socre 内注释，取消注释即回滚）：
        # self.single_thresold = 0.95  # 近五日有单次下跌 4%
        self.total_thresold = 0.95  # 近五日累计下跌   5%

        self.enable_stop_loss_by_cur_day = True  #检查当日下跌，大跌的不买或者卖出
        self.stoploss_limit_by_cur_day = -0.03  # 当日亏损 -3%

        self.enable_volume_check = True  #成交量检测

        self.target_to_buy = ''   # 每日最优etf
        self.target_to_sell = ''  # 计划卖出的

    # 执行卖出
    def execute_sell(self):
        target_code = self.target_to_sell
        if target_code:
            current_hold_list = curAPI.positions()
            for code in current_hold_list:
                if code == target_code:
                    mylog.warn(f"卖出 {curAPI.name(code)}({code})")
                    curAPI.order_target_value(code, 0)
            return

    def execute_buy(self):
        target_code = self.target_to_buy
        if target_code:
            available_cash = curAPI.available_cash()
            if available_cash > 100:
                mylog.warn(f"买入 {curAPI.name(target_code)}({ target_code}), 金额{available_cash:.2f}")
                curAPI.order_target_value(target_code, available_cash)

    # 初始预计算
    def pre_calculate(self):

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

    # 获取etf排行榜
    def get_etf_rank(self, etf_list):
        df_scores_data = pd.DataFrame(index=etf_list, columns=["annualized_returns", "r2", "score"])

        for code in etf_list:
            score = self.get_socre(code, self.momentum_day)
            df_scores_data.loc[code, "score"] = score

        sorted_scores = df_scores_data.sort_values('score', ascending=False)

        index_rank = [(etf, row["score"]) for etf, row in sorted_scores.iterrows()]
        score_str = " > ".join([f"{curAPI.name(etf)}:{score:.3f}" for etf, score in index_rank[:5]])
        mylog.info(f"ETF初始得分: {score_str}")

        valid_etfs = sorted_scores[(sorted_scores['score'] > 0) & (sorted_scores['score'] < 5)]

        return valid_etfs.index.tolist()

    # 计算动量分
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

    # 再次进行过滤,返回符合买入条件的目标etf
    def select_target_etf(self, code_list):
        target_etf = None
        for stock in code_list:
            if _get_volume_ratio(stock) is not None:
                continue

            rsrs_pass, stock_strength = _check_with_strength(stock)

            mylog.info(f"{curAPI.name(stock)}, rsrs_pass:{rsrs_pass}, strength:{stock_strength:.3f}, 五日线上:{_check_above_ma(stock, 5)},十日线上:{_check_above_ma(stock, 10)}")

            if rsrs_pass is None or not rsrs_pass:
                continue
            if stock_strength > 0.15:
                return stock
            elif stock_strength > 0.03 and _check_above_ma(stock, 5):
                return stock
            elif _check_above_ma(stock, 10):
                return stock

        return None


    # 10点日内亏损检查卖出
    def stop_loss_by_cur_day(self):
        # [2026-09-01] 方法级诊断日志（老大要求）：不受 current() 的 513100 白名单限制，
        # 一眼确认 10:00 是否执行、持仓几只、每只取到的 cur/open 和跌幅
        if not self.enable_stop_loss_by_cur_day:
            curAPI.log_info("[stop_loss] 日内止损开关关闭，跳过")
            return

        current_hold_list = curAPI.positions()
        if not current_hold_list:
            curAPI.log_info("[stop_loss] 无持仓，无需检查，直接返回（不会调 current()）")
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

    # 异常检测（预留占位：后期加定时检查防下午意外情况，老大 9/3 定保留空方法）
    def check(self):
        pass
