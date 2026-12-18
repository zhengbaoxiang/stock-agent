"""ETF 动量轮动策略 v10.2 · QMT
动量轮动 + 回撤区间过滤器：MARKET_IS_BULL=True→硬罚(-11) / False→软罚(×0.2)
短期动量硬排除：近 12 日简单收益 < -3% → 硬罚(-11)
区域3 策略主体同步自 ETF轮动策略_聚宽版_V10.2.py（2026-11-13 审计同步，仅区域3；平台适配与入口保持本平台）
"""


import logging
import math
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
import numpy as np
import pandas as pd

# ── 行情状态：True=牛市(硬罚-11) / False=熊市震荡(软罚×0.2) ──
MARKET_IS_BULL = False

# 买入资金上限（实盘回测统一）
MAX_AVAILABLE_CASH = 10000

# ── 股池（7只；底部注释行可手动取消 # 启用）──

ETF_POOLS = [
    '159915.SZ',  # 创业板
    '588220.SH',  # 科创板100
    '501018.SH',  # 南方原油
    '518880.SH',  # 黄金ETF
    '513520.SH',  # 日经225
    '513100.SH',  # 纳指100
    '513020.SH',  # 港股科技
    # '510180.SH',  # 上证180ETF华安（手动启用：取消 # 即入池，替换现有标的）
    # '510880.SH',  # 红利ETF（手动启用：取消 # 即入池，替换现有标的）
]

# ── 平台特有配置 ──

# 账户约定（老大 9/1 定）：本券商版 QMT 无 API 返回账户 ID，不动态获取，按模式写死：
#   回测 = 'test'（QMT 虚拟账户）/ 实盘·模拟 = ACCOUNT_ID_LIVE
# 调仓细节看 QMT 客户端「回测报告 → 成交明细」
ACCOUNT_ID_BACKTEST = 'test'
ACCOUNT_ID_LIVE = '8891014592'


# 是否在 after_init 里自动下载历史数据（首次运行建议 True，本地数据补齐后再改 False）
AUTO_DOWNLOAD = True

# 1d 下载范围（默认 10 年）
DOWNLOAD_YEARS_1D = 10
# 1m 下载范围（默认 2 年，1m 数据量极大）
DOWNLOAD_YEARS_1M = 2
# 下载周期（主策略 1d 用于动量/RSRS；1m 用于 intraday_volume）
DOWNLOAD_PERIODS = ['1d', '1m']

# 额外固定下载标的：000300.SH = 沪深300 = QMT 主图品种（回测 bar 驱动源），
# 本地缺它 = 0 根回放 = handlebar 不触发，必须纳入每次检查
EXTRA_DOWNLOAD_CODES = ['000300.SH']

# ---- 数据覆盖检查（2026-09-14 老大要求：回测前对比面板区间与本地数据起止，缺就按缺口补下）----
# 回测模式不再无条件跳过下载：改为「面板回测区间 vs 本地数据起止」对比，缺头/缺尾按缺口区间补下；
# 无论回测还是实盘/模拟，检查与下载日志都逐标的打印本地数据起止日期。
CHECK_DATA_COVERAGE = True
# 读本地数据算起止日期的行数上限（count 是从最新往回取，达上限说明真实起点更早，日志会标注）
# 上限故意压低：一次读太多行会把 init 卡住（1m 一年约 6 万根）
RANGE_SCAN_MAX_ROWS = {'1d': 6000, '1m': 80000}
# 头部要求：面板回测起点前必须留够动量回看窗（35 根 1d ≈ 50 自然日），故按起点前 90 天要求覆盖
HEAD_BUFFER_DAYS = 90
# 头部探测窗：在 [起点-缓冲, 起点-缓冲+45天] 内能读到任意一根即算头部已覆盖
HEAD_PROBE_DAYS = 45
# 尾部容差：数据末端比基准结束日早 4 天以内视为正常（周末/节假日无交易），超过才判缺口
TAIL_TOLERANCE_DAYS = 4
# 尾部补下时往前多覆盖几天，避免接口边界漏一根
TAIL_OVERLAP_DAYS = 5
# 下载后验证异步落库的最长等待秒数（9/1 实证：调用后立即读读不到，稍后才进库）
DOWNLOAD_VERIFY_WAIT = 15
# 周期 → 全量下载年数（原 after_init 里的 years_map 提到模块级，两处检查共用）
DOWNLOAD_YEARS_MAP = {'1d': DOWNLOAD_YEARS_1D, '1m': DOWNLOAD_YEARS_1M}


# ── 区域 1：API 适配层 ──

class CurAPI:
    """API 适配层 —— 当前实现：QMT 内置 Python (innerApi)

    init(ContextInfo) 时注入 context，之后数据/日志/持仓/资金/时间全走这个实例。
    策略主体不碰 context；股池使用 QMT 格式 '510180.SH' / '159915.SZ'。
    """

    def __init__(self, ContextInfo):
        self._ctx = ContextInfo
        self._g = {}
        self._log = logging.getLogger('etf_rotation')
        # account_id：无 API 返回账户，按模式直取常量（回测='test' / 实盘=写死，见全局开关区）
        is_bt_init = bool(getattr(ContextInfo, 'do_back_test', False))
        self._account_id = ACCOUNT_ID_BACKTEST if is_bt_init else ACCOUNT_ID_LIVE
        self._account_type = 'stock'
        self._strategy_name = 'etf_rotation'
        # subscribe 开关：回测=False（用本地数据）/ 实盘=True（订阅实时）
        self._subscribe = (not is_bt_init)
        # 回测模式标记（m_dAvailable 单位已确认回测/实盘都是元，见 available_cash docstring）
        self._is_backtest = is_bt_init

    # ----------------------- 账户三件套（持仓 / 资金 / 时间） -----------------------

    def _position_rows(self):
        """原始持仓行（positions 与清仓共用）：[{full_code, vol, can_use}]"""
        rows = []
        try:
            for p in get_trade_detail_data(self._account_id, self._account_type, 'position') or []:
                code = getattr(p, 'm_strInstrumentID', '')
                exchange = getattr(p, 'm_strExchangeID', '')
                if not code or not exchange:
                    continue
                rows.append({
                    'full_code': f"{code}.{exchange}",
                    'vol': int(getattr(p, 'm_nVolume', 0) or 0),            # 总持仓量
                    'can_use': int(getattr(p, 'm_nCanUseVolume', 0) or 0),  # 可卖量
                })
        except Exception as e:
            self._log.warning(f"_position_rows() 失败: {e}")
        return rows

    def positions(self):
        """持仓代码列表（QMT 式代码，如 '510180.SH'）；回测时 'test' 账户由 QMT 回测引擎自动维护虚拟持仓"""
        return [r['full_code'] for r in self._position_rows() if r['vol'] > 0]

    def available_cash(self):
        """账户可用现金（元）；失败返回 0.0。

        m_dAvailable 单位 = 元（回测/实盘都一样），永远不 /100 —— 8/31 已确认，
        证据链见原 docs/QMT运行机制学习笔记.md（2026-11-13 已删除，可经 git 历史查回）。
        """
        try:
            acc_list = get_trade_detail_data(self._account_id, self._account_type, 'account') or []
            if not acc_list:
                self._log.warning(f"[avail_cash] account={self._account_id} 拿不到账户数据，返回 0")
                return 0.0
            raw = float(getattr(acc_list[0], 'm_dAvailable', 0) or 0)
            # [2026-09-01 老大要求] 回测不限额度（让回测按 m_dAvailable 真实值跑），实盘仍按 MAX_AVAILABLE_CASH 限
            if self._is_backtest:
                cash = raw
                self._log.warning(f"[avail_cash] 模式=回测 account={self._account_id} m_dAvailable={raw} → 返回 {cash} 元（回测不限额度）")
            else:
                cash = min(raw, MAX_AVAILABLE_CASH)
                self._log.warning(f"[avail_cash] 模式=实盘 account={self._account_id} m_dAvailable={raw} → 返回 {cash} 元（上限 {MAX_AVAILABLE_CASH}）")
            return cash
        except Exception as e:
            self._log.warning(f"available_cash() 失败: {e}")
            return 0.0

    def current_dt(self):
        """当前 bar 时间（回测/实盘都准）；取不到 fallback 墙钟"""
        try:
            barpos = getattr(self._ctx, 'barpos', None)
            if barpos is None:
                return datetime.now()
            timetag = self._ctx.get_bar_timetag(barpos)
            if not timetag:
                return datetime.now()
            return datetime.fromtimestamp(timetag / 1000.0)
        except Exception:
            return datetime.now()

    # ----------------------- 数据获取 -----------------------

    @staticmethod
    def _empty_df(fields):
        class _EmptyDF(dict):
            empty = True
            def __init__(self, fields):
                super().__init__({f: [] for f in fields})
        return _EmptyDF(fields)

    def history(self, security, n, fields, unit='1d'):
        """历史 K 线（不含当日，镜像聚宽 attribute_history）

        传 n 拿 n 根。start_time 按 unit 给合理 buffer（避免每次从最早拉到当前，
        节省 QMT 内部遍历）。end_time=current_dt 让回测按 bar 推进。
        """
        try:
            end_dt = self.current_dt()
            end_date = end_dt.strftime('%Y%m%d')

            # 按 unit 推算 start_time 和 count buffer，避免全量遍历
            if unit in ('1m', '5m', '15m', '30m', '60m'):
                # 分钟线：5 日 buffer 足够（1m 主要用于 intraday_volume/现价）
                # [9/1] 停牌日查 1min 会用实时价填充（正常日秒级无问题）；本分钟线路径无调用点，
                # end_time 统一日期级以规避停牌场景，若未来启用须 Python 侧按 bar 时间截断
                start_dt = end_dt - timedelta(days=5)
                start_t = start_dt.strftime('%Y%m%d')
                end_t_param = end_dt.strftime('%Y%m%d')
                count_param = n + 30
            else:
                # 1d（默认）：策略最大用 250 日（_get_beta lookback_days=250），给 300 日 buffer
                start_dt = end_dt - timedelta(days=max(n * 2 + 30, 300))
                start_t = start_dt.strftime('%Y%m%d')
                end_t_param = end_date
                count_param = n + 10

            data = self._ctx.get_market_data_ex(
                list(fields), [security], period=unit,
                start_time=start_t, end_time=end_t_param, count=count_param,
                subscribe=self._subscribe,
            )
            df = data.get(security) if isinstance(data, dict) else data
            if df is None or (hasattr(df, 'empty') and df.empty):
                self._log.warning(
                    f"[history] {security} 拿不到数据（df 空）！"
                    f"raw data keys={list(data.keys()) if isinstance(data, dict) else 'N/A'}"
                )
                return self._empty_df(fields)
            # 去尾（当天 partial bar），取 tail(n)
            if hasattr(df, 'iloc') and len(df) > n:
                df = df.iloc[:-1]
            if hasattr(df, 'reset_index'):
                df = df.tail(n).reset_index(drop=True)
            return df
        except Exception as e:
            self._log.warning(f"history({security}) 失败: {e}")
            return self._empty_df(fields)

    def intraday_volume(self, security):
        """当日累计成交量

        [9/1 修复] 停牌日查 1min 会用实时价填充（正常日秒级无问题），故改日期级
        取本地数据；Python 侧截到 ≤ 当前 bar 再求和。
        """
        try:
            _dt = self.current_dt()
            _date = _dt.strftime('%Y%m%d')
            _end14 = _dt.strftime('%Y%m%d%H%M%S')
            data = self._ctx.get_market_data_ex(
                ['volume'], [security], period='1m',
                start_time=_date, end_time=_date,
                fill_data=True, subscribe=self._subscribe,
            )
            df = data.get(security) if isinstance(data, dict) else data
            if df is None or (hasattr(df, 'empty') and df.empty):
                return None
            _cut = int(_end14)
            _vol = 0.0
            for _i, _v in zip(df.index.tolist(), df['volume'].tolist()):
                _d = ''.join(ch for ch in str(_i) if ch.isdigit())
                if len(_d) >= 14 and int(_d[:14]) > _cut:
                    break
                _vol += float(_v)
            return _vol
        except Exception as e:
            self._log.warning(f"intraday_volume({security}) 失败: {e}")
            return None

    def current(self, security):
        """实时行情快照 .last_price / .day_open

        - day_open ← 今日 1d K 线的 open（9:30 开盘价）
        - last_price ← 今日 1m K 线截止当前时间的最后 1 根 close（现价）

        本方法直接决定日内跌幅计算（止损/选标排除）和当日现价动量计算（get_socre）。
        [9/1] 停牌日查 1min 线 QMT 会用实时价填充（正常日秒级无此问题），故 1m
        现价改用日期级取本地数据，Python 侧截到 ≤ 当前 bar（详见笔记待办#8）。
        """
        try:
            end_dt = self.current_dt()
            date_str = end_dt.strftime('%Y%m%d')

            # 1d 拿今日开盘价
            d1 = self._ctx.get_market_data_ex(
                ['open'], [security], period='1d',
                start_time=date_str, end_time=date_str, count=1,
                subscribe=self._subscribe,
            )
            df1 = d1.get(security) if isinstance(d1, dict) else d1
            day_open = float(df1['open'].iloc[-1]) if (df1 is not None and not df1.empty) else 0.0

            # 1m 拿现价：日期级取整日，Python 侧截到 ≤ 当前 bar 取最后 close
            _1m_end = end_dt.strftime('%Y%m%d%H%M%S')
            d2 = self._ctx.get_market_data_ex(
                ['close'], [security], period='1m',
                start_time=date_str, end_time=date_str,
                fill_data=True, subscribe=self._subscribe,
            )
            df2 = d2.get(security) if isinstance(d2, dict) else d2
            if df2 is not None and not df2.empty:
                _cut = int(_1m_end)
                _prices = []
                for _i, _v in zip(df2.index.tolist(), df2['close'].tolist()):
                    _d = ''.join(ch for ch in str(_i) if ch.isdigit())
                    if len(_d) >= 14 and int(_d[:14]) > _cut:
                        break
                    _prices.append(float(_v))
                last_price = _prices[-1] if _prices else float(df2['close'].iloc[-1])
            else:
                last_price = 0.0

            return SimpleNamespace(last_price=last_price, day_open=day_open)
        except Exception as e:
            self._log.warning(f"current({security}) 失败: {e}")
        return SimpleNamespace(last_price=0.0, day_open=0.0)

    def name(self, security):
        """证券名称

        [2026-09-14 修复] None 短路：池内无持仓/只有逆回购时 current_etf=None，
        get_instrument_detail(None) 会被 except 接住但语义不清；显式 return '空'。
        """
        if security is None:
            return '空'
        try:
            info = self._ctx.get_instrument_detail(security)
            return info.get('InstrumentName') or '无'
        except Exception:
            return '无'

    # ----------------------- 交易 -----------------------

    def order_target_value(self, security, amount):
        """按目标金额下单（amount=0 即清仓）；走 QMT passorder，回测时 'test' 账户由回测引擎自动模拟成交"""
        # 清仓：卖出该 code 全部可卖量
        if amount is None or amount <= 0:
            sold = 0
            for r in self._position_rows():
                if r['full_code'] == security and r['can_use'] > 0:
                    ret = passorder(24, 1101, self._account_id, security, 5, 0, r['can_use'],
                                    self._strategy_name, 2, 'ETF卖', self._ctx)
                    self._log.info(f"[order] SELL {security} vol={r['can_use']} -> {ret}")
                    sold += r['can_use']
            if sold == 0:
                self._log.info(f"[order] SELL {security} 无持仓可卖（positions 中无该代码或可卖量为 0）")
            return sold

        # 买入：金额 = min(请求金额, 可用现金)（现金上限已在 available_cash 内封顶）
        cash = self.available_cash()
        if cash <= 0:
            self._log.warning(f"[order] SKIP BUY {security}: available_cash={cash} ≤ 0（账户没余额）")
            return None
        _orig_amount = amount
        amount = min(amount, cash)
        self._log.warning(f"[order] BUY {security} 准备: 请求 {_orig_amount:.0f} 元 → 截断后 {amount:.0f} 元（可用现金 {cash:.0f}）")

        cur = self.current(security)
        price = cur.last_price if cur.last_price > 0 else cur.day_open
        if price <= 0:
            self._log.warning(f"[order] SKIP BUY {security}: 价格无效 {price}")
            return None
        volume = int(amount / price / 100) * 100   # 100 股一手, 向下取整
        if volume <= 0:
            self._log.warning(f"[order] SKIP BUY {security}: 金额 {amount:.0f} 不足一手 (price={price})")
            return None
        r = passorder(23, 1101, self._account_id, security, 5, 0, volume,
                      self._strategy_name, 2, 'ETF买', self._ctx)
        self._log.info(f"[order] BUY {security} vol={volume} price={price} amount={amount:.0f} -> {r}")
        return r

    # ----------------------- 日志 -----------------------
    # 定时调度不走这里：QMT 由 handlebar 按 bar 时间分发（见 handlebar 的 tasks 表）

    def log_info(self, msg):
        self._log.info(msg)

    def log_warn(self, msg):
        self._log.warning(msg)

    # ----------------------- 全局状态 g -----------------------

    def g_get(self, name, default=None):
        return self._g.get(name, default)

    def g_set(self, name, value):
        self._g[name] = value


# curAPI 在 init(ContextInfo) 里实例化
curAPI = None

# ----------------------- 全局运行状态（init / handlebar 共用） -----------------------
# _initialized: init 幂等守卫（QMT 会反复回调 init，只真正执行一次）
_initialized = False
# _fired: handlebar 已触发的 bar_key 集合 "<period>#<date>#<HH:MM>"（TICK 每秒多次，按分钟去重）
_fired = set()


# =================================================================================
# 历史数据检查 + 自动下载（after_init 调用）
#   回测模式：面板回测区间 vs 本地数据起止对比，缺头/缺尾按缺口区间补下
#   实盘/模拟：本地缺数据的标的按 DOWNLOAD_YEARS_* 全量补下
#   两种模式都逐标的打印本地数据起止日期
# =================================================================================

def _to_yyyymmdd(v):
    """QMT 面板时间归一化 → 'YYYYMMDD'；读不到（-1 / None / 空）返回 None

    面板值可能是 'YYYYMMDD' 字符串、'YYYY-MM-DD'、13 位毫秒时间戳或 -1（8/31 实测过 -1）。
    """
    if v is None:
        return None
    s = str(v).strip()
    if not s or s in ('-1', '-1.0', '?', 'None'):
        return None
    digits = ''.join(ch for ch in s if ch.isdigit())
    if not digits:
        return None
    try:
        if len(digits) == 8:
            return digits
        if len(digits) == 13:                       # 毫秒时间戳
            return datetime.fromtimestamp(int(digits) / 1000).strftime('%Y%m%d')
        if len(digits) == 10:                       # 秒时间戳
            return datetime.fromtimestamp(int(digits)).strftime('%Y%m%d')
    except Exception:
        return None
    return None


def _panel_backtest_range(ContextInfo):
    """读面板设置的回测区间 → (start8, end8)，读不到的一侧为 None"""
    return (_to_yyyymmdd(getattr(ContextInfo, 'start', None)),
            _to_yyyymmdd(getattr(ContextInfo, 'end', None)))


def _plus_days(d8, n):
    """'YYYYMMDD' 加减 n 天 → 'YYYYMMDD'"""
    return (datetime.strptime(d8, '%Y%m%d') + timedelta(days=n)).strftime('%Y%m%d')


def _days_between(a8, b8):
    """b8 - a8 的自然日天数；解析失败按 99999 处理（宁可多下一次也不漏）"""
    try:
        return (datetime.strptime(b8, '%Y%m%d') - datetime.strptime(a8, '%Y%m%d')).days
    except Exception:
        return 99999


def _local_data_range(ContextInfo, code, period):
    """读本地数据起止日期 → (起 'YYYYMMDD', 止 'YYYYMMDD', 行数, 是否达读取上限)

    count 是「从最新往回取 N 根」，所以达上限时返回的起点比真实起点晚（日志会标注）。
    无数据 / 读取异常 → (None, None, 0, False)。
    """
    cap = RANGE_SCAN_MAX_ROWS.get(period, 6000)
    try:
        d = ContextInfo.get_market_data_ex(
            ['close'], [code], period=period,
            start_time='19900101', end_time='', count=cap,
            subscribe=False,
        )
        df = d.get(code) if isinstance(d, dict) else None
        if df is None or df.empty or len(df) == 0:
            return (None, None, 0, False)
        idx = df.index
        # 1d 索引 'YYYYMMDD'，1m 索引 'YYYYMMDDHHMMSS' → 都取前 8 位当日期
        return (str(idx[0])[:8], str(idx[-1])[:8], len(df), len(df) >= cap)
    except Exception:
        return (None, None, 0, False)


def _fmt_range(start8, end8, rows, capped):
    """把起止日期拼成日志用的一行文本"""
    if not rows:
        return '本地无数据'
    return f'本地 {start8}~{end8}（{rows}根{"，达读取上限故真实起点更早" if capped else ""}）'


def _has_data_in_window(ContextInfo, code, period, start8, end8):
    """[start8, end8] 窗口内本地能否读到任意一根（end8 传 '' = 至今）"""
    try:
        d = ContextInfo.get_market_data_ex(
            ['close'], [code], period=period,
            start_time=start8, end_time=end8 or '', count=1,
            subscribe=False,
        )
        df = d.get(code) if isinstance(d, dict) else None
        return df is not None and not df.empty
    except Exception:
        return False


def _normalize_main_code(ContextInfo):
    """主图品种代码归一化（回测 bar 驱动源，必须纳入数据检查）

    ContextInfo.stockcode 可能不带后缀（如 '000300'）：先查固定清单 EXTRA_DOWNLOAD_CODES，
    再试 .SH/.SZ 探本地数据，都不行默认 .SH。after_init 的数据覆盖检查用本函数把主图品种纳入清单。
    """
    mc = getattr(ContextInfo, 'stockcode', None)
    if not mc:
        return None
    mc = str(mc)
    if '.' in mc:
        return mc
    for cand in EXTRA_DOWNLOAD_CODES:
        if cand.split('.')[0] == mc:
            return cand
    for sfx in ('.SH', '.SZ'):
        c2 = mc + sfx
        try:
            d = ContextInfo.get_market_data_ex(['close'], [c2], period='1d', count=1, subscribe=False)
            df = d.get(c2) if isinstance(d, dict) else None
            if df is not None and not df.empty:
                return c2
        except Exception:
            pass
    return mc + '.SH'


def _download_range(ContextInfo, code, period, start8, end8, reason):
    """按区间补下历史数据并验证落库 → True=下载后该区间已能读到

    QMT 内置只有 4 参版 download_history_data(code, period, startTime, endTime)，默认下全字段
    （含 RSRS 需要的 high/low）；download_history_data2 属 xtquant 外部库，内置环境没有。
    """
    if 'download_history_data' not in globals():
        curAPI.log_warn(f"[下载] {code} {period} {reason}，但当前环境无 download_history_data 函数"
                        f"（非 QMT 客户端内置 Python）→ 请手动去「数据管理」补：勾 {period}，标的 {code}，区间 {start8}~{end8 or '今'}")
        return False
    try:
        curAPI.log_info(f"[下载] {code} {period} 补下 {start8} ~ {end8 or '今'}（原因：{reason}）")
        download_history_data(code, period, start8, end8)
    except Exception as e:
        curAPI.log_warn(f"[下载] {code} {period} 下载异常: {e}")
        return False

    # 验证：下载可能异步落库，立即读不到不算失败，每 5s 重读一次，最多等 DOWNLOAD_VERIFY_WAIT 秒
    ok = _has_data_in_window(ContextInfo, code, period, start8, end8)
    waited = 0
    while not ok and waited < DOWNLOAD_VERIFY_WAIT:
        time.sleep(5)
        waited += 5
        ok = _has_data_in_window(ContextInfo, code, period, start8, end8)
    s8, e8, rows, capped = _local_data_range(ContextInfo, code, period)
    if ok:
        curAPI.log_info(f"[下载] {code} {period} OK（等待 {waited}s）→ {_fmt_range(s8, e8, rows, capped)}")
    else:
        curAPI.log_warn(f"[下载] {code} {period} 验证读不到（已重试等待 {waited}s：可能仍在异步落库，或数据源无此区间；"
                        f"若该标的上市日晚于回测起点则属正常、补不了）"
                        f" → {_fmt_range(s8, e8, rows, capped)}；请手动去「数据管理」补 {period} {start8}~{end8 or '今'}")
    return ok


def _check_codes(ContextInfo):
    """本次要检查/下载的标的清单：池内 + 固定额外标的 + 主图品种（去重保序）"""
    pools = curAPI.g_get('etf_pools') or ETF_POOLS
    codes = list(pools) + list(EXTRA_DOWNLOAD_CODES)
    mc = _normalize_main_code(ContextInfo)
    if mc:
        codes.append(mc)
    return list(dict.fromkeys(codes))


def _coverage_check_backtest(ContextInfo, codes):
    """回测模式：面板回测区间 vs 本地数据起止对比，缺头/缺尾按缺口区间补下（老大 2026-09-14 要求）

    对比基准：
      尾部 = 面板回测结束日；面板读不到（8/31 实测 ContextInfo.start/end = -1）→ 退回用今天，
             这样数据陈旧照样能查出来，且日志会明说基准是退回来的。
      头部 = 面板回测开始日 - HEAD_BUFFER_DAYS（动量要 35 根 1d，起点前必须留有回看窗，
             否则回测首日就拿不到足够历史）。
    回测区间本身仍以面板为准，代码不写死（老大 9/1 拍板）。
    """
    panel_start, panel_end = _panel_backtest_range(ContextInfo)
    today8 = datetime.now().strftime('%Y%m%d')
    ref_end = panel_end or today8
    ref_start = _plus_days(panel_start, -HEAD_BUFFER_DAYS) if panel_start else None
    if panel_end is None:
        curAPI.log_warn(f"[数据] 面板回测结束日读不到（ContextInfo.end=-1，8/31 实测过）→ 尾部基准退回用今天 {today8}；"
                        f"回测区间仍以面板设置为准")

    curAPI.log_info(f"[数据] 回测覆盖检查：面板区间 {panel_start or '?'}~{panel_end or '?'} | "
                    f"要求覆盖 {ref_start or '(头部不限)'}~{ref_end} | {len(codes)} 只 × {DOWNLOAD_PERIODS} | "
                    f"AUTO_DOWNLOAD={AUTO_DOWNLOAD}")

    _t0 = time.time()
    total_gap = total_fixed = 0
    for code in codes:
        for period in DOWNLOAD_PERIODS:
            s8, e8, rows, capped = _local_data_range(ContextInfo, code, period)
            need = f'需 {ref_start or "(头部不限)"}~{ref_end}'
            if rows == 0:
                problems = ['本地无数据']
                short = ['本地无数据']
                head_missing = tail_missing = True
                dl_start = ref_start or _plus_days(today8, -DOWNLOAD_YEARS_MAP.get(period, 10) * 365)
                dl_end = ref_end
            else:
                problems = []
                short = []
                tail_gap = _days_between(e8, ref_end)
                tail_missing = tail_gap > TAIL_TOLERANCE_DAYS
                if tail_missing:
                    problems.append(f'尾部缺 {tail_gap} 天（数据止 {e8} < 需 {ref_end}）')
                    short.append(f'尾部缺{tail_gap}天')
                head_missing = False
                if ref_start and not _has_data_in_window(
                        ContextInfo, code, period, ref_start, _plus_days(ref_start, HEAD_PROBE_DAYS)):
                    head_missing = True
                    problems.append(f'头部未覆盖 {ref_start}（数据起 {s8}，回看窗不够）')
                    short.append('头部未覆盖回看窗')
                if not problems:
                    curAPI.log_info(f"[数据] {code} {period}: {_fmt_range(s8, e8, rows, capped)} | {need} | OK")
                    continue
                if head_missing and tail_missing:
                    dl_start, dl_end = ref_start, ref_end
                elif head_missing:
                    dl_start, dl_end = ref_start, s8
                else:
                    dl_start, dl_end = _plus_days(e8, -TAIL_OVERLAP_DAYS), ref_end

            total_gap += 1
            curAPI.log_warn(f"[数据] {code} {period}: {_fmt_range(s8, e8, rows, capped)} | {need} | "
                            f"缺 → {'；'.join(problems)}")
            if not AUTO_DOWNLOAD:
                curAPI.log_warn(f"[下载] AUTO_DOWNLOAD=False → 只报告不下载，请手动补 {code} {period} {dl_start}~{dl_end or '今'}")
                continue
            if _download_range(ContextInfo, code, period, dl_start, dl_end, '＋'.join(short)):
                total_fixed += 1

    curAPI.log_info(f"[数据] 覆盖检查完成（耗时 {time.time() - _t0:.1f}s）：{len(codes)} 只 × {len(DOWNLOAD_PERIODS)} 周期，"
                    f"缺口 {total_gap} 项，已补下 {total_fixed} 项"
                    + ('' if total_gap else '（本地数据完整覆盖回测区间）'))


def _full_download_check(ContextInfo, codes):
    """实盘/模拟模式：本地缺数据的标的按 DOWNLOAD_YEARS_* 全量补下，并逐标的打印本地起止日期"""
    curAPI.log_info("[下载] 启动自动下载检查（实盘/模拟模式）...")
    has_dhd = 'download_history_data' in globals()
    curAPI.log_info(f"[下载] 环境探测: download_history_data={has_dhd}")
    if not has_dhd:
        curAPI.log_warn("[下载] 当前环境无 download_history_data 函数（非 QMT 客户端内置 Python），只打印数据起止，跳过下载")

    today8 = datetime.now().strftime('%Y%m%d')
    _t0 = time.time()
    total_ok = total_skip = total_fail = 0
    for period in DOWNLOAD_PERIODS:
        start = _plus_days(today8, -DOWNLOAD_YEARS_MAP.get(period, 10) * 365)
        to_dl = []
        for code in codes:
            s8, e8, rows, capped = _local_data_range(ContextInfo, code, period)
            curAPI.log_info(f"[下载] {period} {code}: {_fmt_range(s8, e8, rows, capped)} | 目标范围 {start} ~ 今")
            if rows < 10:
                to_dl.append(code)
        if not to_dl:
            curAPI.log_info(f"[下载] {period}: 全部 {len(codes)} 只本地已有，跳过")
            total_skip += len(codes)
            continue

        curAPI.log_info(f"[下载] {period}: 待下 {len(to_dl)} 只（本地缺失），范围 {start} ~ 今")
        ok_cnt = 0
        for i, code in enumerate(to_dl):
            curAPI.log_info(f"[下载]   [{i+1}/{len(to_dl)}] {code} {period}")
            if _download_range(ContextInfo, code, period, start, '', '本地缺失'):
                ok_cnt += 1
        total_ok += ok_cnt
        total_skip += len(codes) - len(to_dl)
        total_fail += len(to_dl) - ok_cnt

    curAPI.log_info(f"[下载] 完成（耗时 {time.time() - _t0:.1f}s）：成功 {total_ok} 跳过 {total_skip} 失败 {total_fail}")


def _auto_download_history(ContextInfo):
    """数据检查 + 自动下载总入口（after_init 触发）

    2026-09-14 升级（老大要求）：
      - 回测模式不再无条件跳过 —— 改为「面板回测结束时间 vs 本地数据结束时间」对比，
        数据不全就按缺口区间重新下载（原来只查「本地完全没有」，数据陈旧查不出来）；
      - 两种模式的检查/下载日志都逐标的打印本地数据起止日期。
    """
    if not CHECK_DATA_COVERAGE and getattr(ContextInfo, 'do_back_test', False):
        curAPI.log_info("[下载] CHECK_DATA_COVERAGE=False，回测模式跳过数据检查")
        return

    codes = _check_codes(ContextInfo)
    if not codes:
        curAPI.log_warn("[下载] 标的清单为空（ETF 池未设置），跳过检查")
        return

    if getattr(ContextInfo, 'do_back_test', False):
        _coverage_check_backtest(ContextInfo, codes)
    else:
        _full_download_check(ContextInfo, codes)





# 部署方式：QMT 客户端 策略编辑器 -> 粘贴 -> 编译 -> 关联资金账号 -> 运行
#   实盘/回测统一由 handlebar 按 bar 时间驱动，到 10:00/10:31/10:33/10:35 执行对应任务

# ── 区域 2：QMT 入口 ──
# =================================================================================

# 策略参数设置
def set_strategy_params():
    # 股池固定 = 顶部 ETF_POOLS（7 只；510180/510880 注释行可手动启用替换）
    # MARKET_IS_BULL 仅控制罚分模式（硬/软），不联动股池
    curAPI.g_set('etf_pools', list(ETF_POOLS))


def init(ContextInfo):
    """策略初始化（幂等：QMT 多次回调也只真正执行一次）"""
    global curAPI, _initialized

    # 幂等守卫：QMT 会反复回调 init，直接 return 防 logger handler 累积（同一日志打 N 份）
    if _initialized:
        return

    # init 全程吞异常，不让 QMT 视为「init 失败」而重启
    try:
        curAPI = CurAPI(ContextInfo)

        # 日志 handler：先清空再加防重复；不加 asctime（QMT 自带时间戳）；关 propagate 防冒泡 root 双份输出
        curAPI._log.handlers.clear()
        curAPI._log.setLevel(logging.INFO)
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(levelname)s - %(message)s'))
        curAPI._log.addHandler(handler)
        curAPI._log.propagate = False

        set_strategy_params()

        strategys = curAPI.g_get('strategys', {}) or {}
        strategys['ETF轮动策略'] = ETF_Rotation_Strategy102(index=0, name='ETF轮动策略')
        curAPI.g_set('strategys', strategys)

        curAPI.log_info(
            f"[启动诊断] account_id={curAPI._account_id!r}（回测='test' 虚拟账户 / 实盘=写死） "
            f"account_type={curAPI._account_type!r} subscribe={curAPI._subscribe}"
        )
        curAPI.log_info("QMT ETF 轮动策略初始化完成")

        # ---- 启动诊断：模式 / 面板回测区间 / 主图品种周期 / 字段完整性 ----
        # 数据覆盖（够不够这次回测用）不在这里查，统一由 after_init 逐标的对比并自动补下
        is_bt = bool(getattr(ContextInfo, 'do_back_test', False))
        curAPI.log_info(f"[启动诊断] 模式: {'回测' if is_bt else '实盘/模拟'}")
        if is_bt:
            # [2026-09-01 老大要求] 回测区间完全由面板设置，代码不写死；
            # 这里只读面板值打印，面板没设 → QMT 引擎 0 bar 回放，日志能看出来
            curAPI.log_info(
                f"[启动诊断] 回测区间(面板设置): "
                f"{getattr(ContextInfo, 'start', '?')} ~ {getattr(ContextInfo, 'end', '?')}"
                f"（数据覆盖检查见 after_init 的 [数据] 日志）"
            )
        # 主图品种/周期 = 回测 bar 驱动源；该品种本地缺对应周期数据 → 0 根回放（静默，笔记第十章）
        curAPI.log_info(f'[启动] 主图品种={getattr(ContextInfo, "stockcode", "?")} '
                        f'主图周期={getattr(ContextInfo, "period", "?")}（回测bar驱动源）')
        # 字段验证：RSRS 必需 high/low（用池内第一只查，510180 已不在常驻池）
        try:
            _probe_code = (curAPI.g_get('etf_pools') or ETF_POOLS)[0]
            d = curAPI._ctx.get_market_data_ex(
                ['open', 'high', 'low', 'close', 'volume'], [_probe_code],
                period='1d', count=1, subscribe=False,
            )
            df = d.get(_probe_code) if isinstance(d, dict) else None
            if df is not None and not df.empty:
                cols = list(df.columns) if hasattr(df, 'columns') else []
                missing = [f for f in ['open', 'high', 'low', 'close', 'volume'] if f not in cols]
                if missing:
                    curAPI.log_warn(f'[启动] {_probe_code} 字段缺失: {missing}（RSRS 需要 high/low，去 QMT「数据管理」补）')
                else:
                    curAPI.log_info(f'[启动] 字段验证 OK（{_probe_code} open/high/low/close/volume 都有）')
        except Exception as e:
            curAPI.log_warn(f'[启动] 字段验证失败: {e}')

        # 清空去重 set（防止跨天/重启后 _fired 累积误判）
        _fired.clear()
        curAPI.log_info(
            f"[init] 启动任务预告：10:00 止损（距开盘跌超3%清仓）→ 10:31 calc → 10:33 卖 → 10:35 买"
            f"（实盘单次买入 ≤ {MAX_AVAILABLE_CASH} 元 / 回测不限额度）"
        )
        curAPI.log_info("[init] 初始化完成，handlebar 就绪，业务日志由 mylog 输出")
    except Exception as e:
        # init 任何异常都吞掉，不让 QMT 触发 auto-restart
        try:
            if curAPI is not None and getattr(curAPI, '_log', None) is not None:
                curAPI.log_info(f"[init] 内部异常已吞掉（不触发 QMT 重启）: {e}")
        except Exception:
            pass

    # 不管成败都置位：保证后续 init() 直接 return（避免反复累积 handler）
    # 真正需要 reload 时由用户 Ctrl+F7 重新编译
    _initialized = True


def after_init(ContextInfo):
    """QMT 在 init 之后专门触发的事件 —— 用于下载历史数据（官方标准做法）"""
    # 幂等守卫（QMT 偶尔也会多次回调 after_init）
    if getattr(after_init, '_done', False):
        return
    try:
        if AUTO_DOWNLOAD:
            _auto_download_history(ContextInfo)
    except Exception as e:
        try:
            curAPI.log_warn(f"[after_init] 异常: {e}")
        except Exception:
            pass
    after_init._done = True


def handlebar(ContextInfo):
    """QMT 盘中/回测入口 —— 分钟级策略（10:00/10:31/10:33/10:35 调度 4 任务）
    TICK 每秒多 tick → 用 (date, time_str) 去重，每天最多 4 次触发。
    """
    # 跳过历史 bar：实盘过滤重放的旧 bar；回测不滤（不然只有最后一天 is_last_bar=True）
    is_bt = bool(getattr(ContextInfo, 'do_back_test', False))
    if not is_bt and not ContextInfo.is_last_bar():
        return

    dt = curAPI.current_dt()
    if dt is None:
        return
    date_str = dt.strftime('%Y-%m-%d')
    time_str = dt.strftime('%H:%M')       # bar_key 按分钟去重
    bar_key = f"{getattr(ContextInfo, 'period', '1m')}#{date_str}#{time_str}"
    if bar_key in _fired:
        return
    _fired.add(bar_key)
    # 每日任务调度表：时间 → (任务名, 执行函数)
    # [2026-09-01 老大要求] calc 改 10:31 起执行
    tasks = {
        '10:00': ('stop_loss', strategy_ETF_stop_loss_by_cur_day),
        '10:31': ('calc',      strategy_ETF_calc),
        '10:33': ('sell',      strategy_ETF_sell),
        '10:35': ('buy',       strategy_ETF_buy),
    }
    hit = tasks.get(time_str)
    if hit:
        if time_str == '10:00':
            curAPI.log_info(f"--------[handlebar] start ------")
        curAPI.log_info(f"[handlebar] 触发任务 bar_key={bar_key}")
        name, fn = hit
        try:
            fn()
        except Exception as e:
            curAPI.log_warn(f"[handlebar] {time_str} {name} FAIL: {e}")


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
