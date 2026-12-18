"""ETF 动量轮动策略 v10.2 · Ptrade
动量轮动 + 回撤区间过滤器：MARKET_IS_BULL=True→硬罚(-11) / False→软罚(×0.2)
短期动量硬排除：近 12 日简单收益 < -3% → 硬罚(-11)
区域3 策略主体同步自 ETF轮动策略_聚宽版_V10.2.py（2026-11-13 审计同步，仅区域3；平台适配与入口保持本平台）
"""


import math
import numpy as np
import pandas as pd
from types import SimpleNamespace

# ── 行情状态：True=牛市(硬罚-11) / False=熊市震荡(软罚×0.2) ──
MARKET_IS_BULL = False

# 买入资金上限（实盘回测统一）
MAX_AVAILABLE_CASH = 10000

# ── 股池（7只；底部注释行可手动取消 # 启用）──

ETF_POOLS = [
    '159915.SZ',  # 创业板
    '588220.SS',  # 科创板100
    '501018.SS',  # 南方原油
    '518880.SS',  # 黄金ETF
    '513520.SS',  # 日经225
    '513100.SS',  # 纳指100
    '513020.SS',  # 港股科技
    # '510180.SS',  # 上证180ETF华安（手动启用：取消 # 即入池，替换现有标的）
    # '510880.SS',  # 红利ETF（手动启用：取消 # 即入池，替换现有标的）
]

# 诊断日志（空列表=关闭）
CURRENT_DIAG_CODES = ['513100.SS']


# ── 区域 1：API 适配层 ──

class CurAPI:
    """API 适配层 —— 当前实现：Ptrade

    initialize(context) 时注入 context，之后数据/日志/持仓/资金/时间全走这个实例。
    自建平台替换方法体时，保持方法名和签名不变即可。
    股池直接使用 Ptrade 格式，如 '510180.SS' / '159915.SZ'。
    """

    def __init__(self, context):
        self.context = context      # Ptrade context（portfolio / blotter.current_dt 都从这拿）
        self._g = {}                # 模拟聚宽 g 对象
        self._max_cash = MAX_AVAILABLE_CASH   # [2026-08-28] available_cash() 调试上限（实盘观察期 100）

    # ----------------------- 账户三件套（持仓 / 资金 / 时间） -----------------------

    def positions(self):
        """持仓代码列表（Ptrade 式代码，如 '510180.SS'）。
        Ptrade 的 context.portfolio.positions 是 dict，key 为 Ptrade 式代码，过滤掉空仓。"""
        pos_list = []
        try:
            portfolio_positions = self.context.portfolio.positions
            if isinstance(portfolio_positions, dict):
                for sym, pos in portfolio_positions.items():
                    if pos and getattr(pos, 'amount', 0) > 0:
                        pos_list.append(sym)
        except Exception:
            pass
        # 兜底：遍历 ETF 池用 get_position 查
        if not pos_list:
            for code in self.g_get('etf_pools', []):
                try:
                    p = get_position(code)
                    if p and p.amount > 0:
                        pos_list.append(code)
                except Exception:
                    pass
        return pos_list

    def available_cash(self):
        """可用现金（元），调试上限：最多返回 self._max_cash（实盘观察期 1000）"""
        try:
            return min(float(self.context.portfolio.cash), self._max_cash)
        except Exception:
            return 0.0

    def current_dt(self):
        """当前回测/实时时间"""
        return self.context.blotter.current_dt

    # ----------------------- 数据获取 -----------------------

    @staticmethod
    def _empty_df(fields):
        """空 DataFrame 替身：支持 .empty / ['field'] 两种访问"""
        class _EmptyDF(dict):
            empty = True
            def __init__(self, fields):
                super().__init__({f: [] for f in fields})
        return _EmptyDF(fields)

    def history(self, security, n, fields, unit='1d'):
        """历史 K 线（不含当日，镜像聚宽 attribute_history）

        Ptrade 单只股票传字符串 security 时直接返回 pandas.DataFrame，
        行索引 datetime，列索引为 fields。
        """
        try:
            df = get_history(n + 5, unit, list(fields), security, fq='dypre', include=False)
            return df.tail(n).reset_index(drop=True) if df is not None and not df.empty else self._empty_df(fields)
        except Exception as e:
            log.warning(f"history({security}) 失败: {e}")
            return self._empty_df(fields)

    def intraday_volume(self, security):
        """当日累计成交量（Ptrade 1m 成交量求和）"""
        sym = security
        try:
            # 240 是全天最大分钟数；盘中取会包含前一交易日数据，所以按当天日期过滤
            df = get_history(240, '1m', ['volume'], sym, fq='dypre', include=True)
            if df is None or getattr(df, 'empty', True):
                return None
            today = self.current_dt().date()
            df_today = df[df.index.date == today]
            return float(df_today['volume'].sum())
        except Exception as e:
            log.warning(f"intraday_volume({sym}) 失败: {e}")
            return None

    def current(self, security):
        """实时行情快照，返 .last_price / .day_open

        Ptrade 当前价优先用 get_snapshot 取实时快照；
        取不到时用 get_history 兜底（1m 取 close，1d 取 open）。

        [9/1] 停牌取值校验：多重诊断日志仅当标的在 CURRENT_DIAG_CODES 时输出
        （老大定：日志量大，只盯 513100 纳指100）。已知问题：停牌时 10:30 最新价
        在 Ptrade 拿不到。三级取值每一级的原始返回都打印，用于定位哪个 API 失效。
        本方法直接决定日内跌幅计算（止损/选标排除）和当日现价动量计算（get_socre）。
        """
        sym = security
        diag = sym in CURRENT_DIAG_CODES
        last = 0.0
        op = 0.0

        # 1) get_snapshot 取实时
        try:
            snapshot = get_snapshot([sym])
            info = snapshot.get(sym) if isinstance(snapshot, dict) else None
            if info is not None:
                last = float(info.get('last_px', last) or last)
                op = float(info.get('open_px', op) or op)
                # if diag:
                #     log.info(
                #         f"[current] {sym} ①get_snapshot OK: "
                #         f"last_px={info.get('last_px')} open_px={info.get('open_px')} "
                #         f"→ last={last} op={op}"
                #     )
            else:
                if diag:
                    log.warning(
                        f"[current] {sym} ①get_snapshot 无该标的数据! "
                        f"返回类型={type(snapshot).__name__} "
                        f"keys={list(snapshot.keys()) if isinstance(snapshot, dict) else 'N/A'} "
                        f"→ last={last} op={op}"
                    )
        except Exception as e:
            if diag:
                log.warning(f"[current] {sym} ①get_snapshot 异常: {e} → last={last} op={op}")

        # 2) 兜底 1m close（last_price）
        if last == 0:
            try:
                df = get_history(1, '1m', ['close'], sym, fq='dypre', include=False)
                if df is not None and not df.empty:
                    last = float(df['close'].iloc[-1])
                    if diag:
                        log.info(f"[current] {sym} ②1m兜底(现价) OK: close={df['close'].tolist()} → last={last}")
                else:
                    if diag:
                        log.warning(
                            f"[current] {sym} ②1m兜底(现价) 拿不到数据! "
                            f"df类型={type(df).__name__} empty={getattr(df, 'empty', 'N/A')}"
                        )
            except Exception as e:
                if diag:
                    log.warning(f"[current] {sym} ②1m兜底(现价) 异常: {e}")

        # 3) 兜底 1d open（day_open）—— 集合竞价/盘前 get_snapshot 常拿不到
        if op == 0:
            try:
                df = get_history(1, '1d', ['open'], sym, fq='dypre', include=False)
                if df is not None and not df.empty:
                    op = float(df['open'].iloc[-1])
                    if diag:
                        log.info(f"[current] {sym} ③1d兜底(开盘价) OK: open={df['open'].tolist()} → op={op}")
                else:
                    if diag:
                        log.warning(
                            f"[current] {sym} ③1d兜底(开盘价) 拿不到数据! "
                            f"df类型={type(df).__name__} empty={getattr(df, 'empty', 'N/A')}"
                        )
            except Exception as e:
                if diag:
                    log.warning(f"[current] {sym} ③1d兜底(开盘价) 异常: {e}")

        # [2026-08-31] 打印提示(cal_cur_to_open_ratio 已 8/31 加 if day_open==0: return 0 兜底)
        if diag:
            if op == 0 or last == 0:
                log.warning(
                    f"[current] {sym} 最终结果存在0值(疑似停牌/数据异常): "
                    f"last_price={last:.3f} day_open={op:.3f} "
                    f"→ 跌幅计算会走 cal_cur_to_open_ratio 的 day_open==0 兜底"
                )
            else:
                log.info(f"[current] {sym} 最终结果: last_price={last:.3f} day_open={op:.3f}")

        return SimpleNamespace(last_price=float(last), day_open=float(op))

    def name(self, security):
        """证券名称（Ptrade get_stock_name 返回 {code: name} dict）

        [2026-09-14 修复] None 短路：current_etf=None（池内无持仓/只有逆回购）时
        get_stock_name(None) 抛 IQInvalidArgument；直接 return '空'，不打 WARNING。
        业务逻辑不变：「not current_etf and target_etf」= 空仓建仓，照旧。
        """
        if security is None:
            return '空'
        try:
            info = get_stock_name(security)
            if isinstance(info, dict):
                return info.get(security) or '空'
            return info or '-'
        except Exception as e:
            mylog.warn(f"[name] 失败 security={security!r} err={type(e).__name__}: {e}")
            return '异常'

    # ----------------------- 交易 -----------------------

    def order_target_value(self, security, amount):
        """按目标金额下单（amount=0 即清仓）

        [2026-08-28 实盘观察期 100 元安全闸门]
        当 available_cash() <= 100 时，不发任何单（买入/卖出/止损清仓 全部拦截），
        只打 warn 日志告知"余额不足 暂停交易"。每日 4 任务的计算/选标/日志照常跑。
        """
        sym = security
        # ----------------卖出可以--------------------
        if amount is None or amount <= 0:
            return order_target(sym, 0)

        # ---买入要按阈值来-- 100 元安全闸门（实盘观察期）-----
        cash_now = self.available_cash()
        if cash_now <= 100:
            self.log_warn(
                f"余额不足 暂停交易: available_cash={cash_now:.2f} <= 100，"
                f"忽略买入 {curAPI.name(sym)}({sym}) {amount:.2f}"
            )
            return None

        return order_target_value(sym, amount)

    # ----------------------- 调度 -----------------------

    def run_daily(self, func, time):
        """注册每日定时任务（Ptrade 官方 run_daily，func 需接收 context）"""
        # 策略主体回调无参，这里用 lambda 把 context 吞掉
        return run_daily(self.context, lambda ctx: func(), time=time)

    # ----------------------- 日志 -----------------------

    def log_info(self, msg):
        log.info(msg)

    def log_warn(self, msg):
        log.warning(msg)

    def log_set_level(self, category, level):
        """Ptrade 不需要，留空"""
        pass

    # ----------------------- 全局状态 g -----------------------

    def g_get(self, name, default=None):
        """读模拟 g 对象属性"""
        return self._g.get(name, default)

    def g_set(self, name, value):
        """写模拟 g 对象属性"""
        self._g[name] = value


# curAPI 在 initialize(context) 里实例化
curAPI = None





# 部署方式：整个文件复制到 Ptrade 策略编辑器；运行周期设 1 分钟
#   （10:00/10:31/10:33/10:35 定时任务由 run_daily 触发，预计算固定 10:31）
# 与聚宽/QMT 的差异：
#   1. run_daily(context, func, time) 在 initialize 注册，func 接收 context
#   2. 当前行情 get_snapshot / 历史 get_history（单只直接返回 DataFrame）
#   3. 持仓 get_position(security).amount；资金 context.portfolio.cash
#   4. 代码格式用 Ptrade 式，如 '510180.SS' / '159915.SZ'
# [2026-08-28] 实盘观察期 100 元安全闸门：available_cash() <= 100 时打 warn 直接 return，
#   不发任何单（覆盖买入/卖出/止损清仓全部路径）；计算/选标/止损判断照常跑

# ── 区域 2：Ptrade 入口 ──
# =================================================================================

# 回测参数，似乎回测不了，先放着吧
def set_backtest():
    set_fixed_slippage(fixedslippage=0.001)                  # 固定滑点 0.001，对齐聚宽 fund 滑点
    set_commission(commission_ratio=0.0001, min_commission=0.0, type='ETF')  # ETF佣金万1，最低0
    set_volume_ratio(volume_ratio=0.25)                      # 单笔委托最大成交为该周期市场可成交总量的 1/4
    set_limit_mode('LIMIT')                                  # 按成交量限制撮合


# 策略参数设置
def set_strategy_params():
    # 股池固定 = 顶部 ETF_POOLS（7 只；510180/510880 注释行可手动启用替换）
    # MARKET_IS_BULL 仅控制罚分模式（硬/软），不联动股池
    curAPI.g_set('etf_pools', list(ETF_POOLS))


def initialize(context):
    """Ptrade 初始化入口，仅启动时调用一次"""
    global curAPI
    curAPI = CurAPI(context)

    curAPI.log_info(" ----------Ptrade ETF 轮动策略初始化 ------------------")

    set_benchmark('000300.SS')       # 沪深300作为基准
    # 非交易场景，设置回测参数
    if not is_trade():
        set_backtest()

    set_strategy_params()

    # 设置股票池（Ptrade 数据/持仓接口依赖 universe，直接用 Ptrade 式代码）
    set_universe(curAPI.g_get('etf_pools', []))
    curAPI.g_set('base_proportion', [1])
    strategys = curAPI.g_get('strategys', {}) or {}
    strategys['ETF轮动策略'] = ETF_Rotation_Strategy102(index=0, name='ETF轮动策略')
    curAPI.g_set('strategys', strategys)
    curAPI.g_set('hold_list', [])

    # 注册日内 6 个定时任务（Ptrade 官方 run_daily）
    # 股票策略回测中，当回测周期为分钟时，time的取值指定在09:31~11:30与13:00~15:00之间，
    # 当回测周期为日时， 无论设定值是多少都只会在15:00执行；交易中不受此时间限制。

    # 调试：注释掉原 4 个定时任务，改成按当前时间自动排：首个任务当前+3 分钟，后续每个再+1 分钟
    # [2026-08-31] 预计算时间从 10:29 改为 10:30：部分 ETF 9:30~10:29 可能停牌，1m K 线可能未完整,10:30 给更多时间形成有效数据
    # [2026-09-01 老大要求] calc 改 10:31 起执行
    curAPI.run_daily(strategy_ETF_stop_loss_by_cur_day, '10:00')
    curAPI.run_daily(strategy_ETF_calc, '10:31')
    curAPI.run_daily(strategy_ETF_sell, '10:33')
    curAPI.run_daily(strategy_ETF_buy, '10:35')

    # import datetime
    # _base = datetime.datetime.now() + datetime.timedelta(minutes=3)
    # for _i, _f in enumerate([strategy_ETF_stop_loss_by_cur_day, strategy_ETF_calc,
    #                            strategy_ETF_sell, strategy_ETF_buy]):
    #     curAPI.run_daily(_f, (_base + datetime.timedelta(minutes=_i)).strftime('%H:%M'))

    curAPI.log_info("Ptrade ETF 轮动策略初始化完成")


def handle_data(context, data):
    """Ptrade 盘中入口，按运行周期调用（建议 1 分钟）

    定时任务已交给 run_daily，这里不需要再轮询时间。不确定回测需不需要这里，先保留
    """
    pass


# ── 区域 3：策略主体（同步自聚宽 V10.2 · 2026-11-13 审计）──
#         只通过 curAPI.xxx() 访问外部能力，不直接调用任何平台 API
#         与聚宽版唯一差异：任务函数内无 refresh_curAPI(context)（本平台入口不重建 curAPI）
# =================================================================================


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
    mylog.info("----------- 10:00 -----------")
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.stop_loss_by_cur_day()


def strategy_ETF_calc(context=None):
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.pre_calculate()


def strategy_ETF_sell(context=None):
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.execute_sell()


def strategy_ETF_buy(context=None):
    s4ETF = curAPI.g_get('strategys', {}).get('ETF轮动策略')
    s4ETF and s4ETF.execute_buy()


def strategy_ETF_check(context=None):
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
