# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 数据访问层 A 方案：Parquet 直读（duckdb）

Tushare schema 适配：
  etf_daily:  ts_code, trade_date, open, high, low, close, pre_close, change,
              pct_chg, vol, amount, adj_factor, etf_name, ...
  etf_1min/5min: ts_code, trade_time, trade_date, open, high, low, close,
                 vol, amount, adj_factor

Code 格式：同时支持 QMT 式 '510180.SH' 和聚宽式 '510180.XSHG'，内部归一化为 .SH/.SZ。

用法：
  >>> ds = ParquetDataSource('backtest/data')
  >>> ds.history('510180.SH', 25, ['close'], '1d')
  >>> ds.history('510180.SH', 25, ['close'], '1d', end_date='20260801')
  >>> ds.codes('1d')  # ['510180.SH', '159915.SZ', ...]
"""
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
import duckdb
import pandas as pd


class ParquetDataSource:
    """统一数据访问接口（duckdb 读 parquet，对外暴露 pandas DataFrame）"""

    # 聚宽式 → QMT 式市场后缀映射
    _MKT_MAP = {'XSHG': 'SH', 'XSHE': 'SZ'}

    # period → (view_name, date_column)
    _PERIOD_META = {
        '1d': ('daily', 'trade_date'),
        '1m': ('minute_1m', 'trade_time'),
        '5m': ('minute_5m', 'trade_time'),
    }

    # 复权模式白名单（第 7 回对照实验，2026-09-03）
    _ADJ_MODES = ('none', 'hfq', 'qfq')

    def __init__(self, root, adj_mode='none'):
        """
        Args:
            root: 数据根目录（含 etf_daily.parquet + etf_1min/*.parquet + etf_5min/*.parquet）
            adj_mode: 复权模式（仅作用于预载后的日线/1m 价，vol 不受影响）：
                'none'：不复权（默认 = 现网行为，全部历史锚点此口径）
                'hfq' ：后复权 = raw × adj_factor（拆分/分红处价格连续，回测正确口径）
                'qfq' ：前复权 = raw × adj_factor / 锚定因子（锚 = 回测终点前最后一个
                        有效因子；与 hfq 只差每标的一个常数，收益率等价，仅整手取整
                        的舍入差异；无未来函数）
        """
        self.root = Path(root)
        self.con = duckdb.connect()
        # 内存预载存储（优化 #4）：{code: DataFrame}，index=trade_date
        self._daily_mem: dict[str, pd.DataFrame] = {}
        self._bar_cache: dict[tuple, object] = {}   # 优化 #3：current_bar 缓存
        # 1m 内存预载（盘中模式）：{code: {date: DataFrame(index=分钟时间戳)}}
        self._min_day: dict[str, dict] = {}
        # qfq 锚定因子：{code: 回测终点前最后一个有效 adj_factor}（preload_daily 时写入）
        self._latest_adj: dict[str, float] = {}
        self.set_adj_mode(adj_mode)
        self._setup_views()

    def set_adj_mode(self, mode):
        """设置复权模式（引擎每次 run 前调用；预载会按新模式重建内存帧）"""
        if mode not in self._ADJ_MODES:
            raise ValueError(f'adj_mode 必须是 {self._ADJ_MODES} 之一，收到: {mode!r}')
        self.adj_mode = mode

    def _setup_views(self):
        """创建内存视图（duckdb 读 parquet 无需额外索引）"""
        daily = self.root / 'etf_daily.parquet'
        if daily.exists():
            self.con.execute(
                f"CREATE VIEW IF NOT EXISTS daily AS "
                f"SELECT * FROM read_parquet('{daily.as_posix()}')"
            )

        for period, dirname in [('1m', 'etf_1min'), ('5m', 'etf_5min')]:
            data_dir = self.root / dirname
            if not data_dir.exists() or not list(data_dir.glob('*.parquet')):
                continue  # 目录缺失或为空 → 跳过，不建视图
            glob_pat = (data_dir / '*.parquet').as_posix()
            view_name = f'minute_{period}'
            self.con.execute(
                f"CREATE VIEW IF NOT EXISTS {view_name} AS "
                f"SELECT * FROM read_parquet('{glob_pat}', union_by_name=true)"
            )

    # ── 内存预载（优化 #4：一次性读入 → 逐 bar 查询走内存）──

    def preload_daily(self, codes, end=None):
        """一次性把指定标的的全部日线数据载入内存

        回测专用：引擎启动时调用一次。之后 history('1d') / current_bar('1d')
        直接走内存切片，不再逐次发 SQL。

        Args:
            codes: 标的列表（如 ['510180.SH', ...]）
            end: 回测终点 'YYYYMMDD'（qfq 锚定因子取该日之前的最后一个有效
                 adj_factor，保证前复权无未来函数；None=用全序列最后有效因子）
        """
        code_list = [self._normalize_code(c) for c in codes]
        in_clause = ', '.join(f"'{c}'" for c in code_list)
        daily = (self.root / 'etf_daily.parquet').as_posix()
        df = self.con.execute(f"""
            SELECT ts_code, trade_date, open, high, low, close, vol, adj_factor
            FROM read_parquet('{daily}')
            WHERE ts_code IN ({in_clause})
            ORDER BY ts_code, trade_date
        """).fetchdf()
        if df.empty:
            return 0
        end_ts = pd.Timestamp(self._to_iso(str(end)[:8])) if end else None
        n = 0
        for code, grp in df.groupby('ts_code'):
            frame = grp.set_index('trade_date')[['open', 'high', 'low', 'close', 'vol', 'adj_factor']]
            # ── 复权（第 7 回对照实验）：'none' 时 _apply_adj_frame 原样返回 ──
            frame = self._apply_adj_frame(frame, code, end_ts)
            self._daily_mem[code] = frame[['open', 'high', 'low', 'close', 'vol']]
            n += 1
        self._bar_cache.clear()
        return n

    # ── 复权工具（第 7 回对照实验，2026-09-03）──

    def _anchor_factor(self, f_series, end_ts=None):
        """qfq 锚定因子 = 回测终点前最后一个有效 adj_factor（无未来函数）。

        end_ts 缺省或终点前无因子时，退化为全序列最后一个有效因子；
        全 NaN 时回退 1.0（等价不复权）。
        """
        f_valid = f_series.dropna()
        if end_ts is not None and len(f_valid):
            f_up_to = f_valid[f_valid.index <= end_ts]
            if len(f_up_to):
                f_valid = f_up_to
        anchor = float(f_valid.iloc[-1]) if len(f_valid) else 1.0
        if not anchor or anchor != anchor:  # 0 / NaN 兜底
            anchor = 1.0
        return anchor

    def _apply_adj_frame(self, frame, code, end_ts=None):
        """对含 'adj_factor' 列的内存帧（index=时间）应用复权。

        adj_mode='none'：原样返回（历史行为逐位一致）。
        hfq: k = adj_factor           —— 拆分/分红处价格连续，回测正确口径。
        qfq: k = adj_factor / 锚定因子 —— 锚 = ≤ 回测终点的最后有效因子；
             与 hfq 只差每标的一个常数，收益率等价，仅整手舍入微差。

        锚定因子写入 self._latest_adj[code]，供 preload_intraday 复用，
        保证日线与 1m 同一复权基准。
        NaN 防御：先 ffill/bfill 再兜底 1.0（实测仅 588220 末 2 行，回测区间外）。
        """
        if self.adj_mode == 'none' or 'adj_factor' not in frame.columns:
            return frame
        anchor = self._anchor_factor(frame['adj_factor'], end_ts)
        self._latest_adj[code] = anchor
        f = frame['adj_factor'].ffill().bfill().fillna(1.0)
        k = f if self.adj_mode == 'hfq' else f / anchor
        out = frame.copy()
        for col in ('open', 'high', 'low', 'close'):
            out[col] = out[col] * k
        return out

    def get_prev_close(self, code, date_str):
        """前一交易日收盘价（从内存日线缓存 O(log n) 查）。

        Args:
            code: 标的代码
            date_str: 当前交易日 'YYYYMMDD'

        Returns:
            float；无前一交易日（回测首日）或未预载返回 None（调用方回退开盘价）
        """
        code = self._normalize_code(code)
        frame = self._daily_mem.get(code)
        if frame is None or len(frame) < 2:
            return None
        ts = pd.Timestamp(self._to_iso(str(date_str)[:8]))
        idx = frame.index
        pos = idx.searchsorted(ts, side='right')  # 第一个 > ts 的位置，之前全 ≤ ts
        if pos > 0 and idx[pos - 1] == ts:
            pos -= 1  # 去掉今日自身
        if pos < 1:
            return None
        return float(frame['close'].iloc[pos - 1])

    # ── 1m 内存预载（盘中时点模式）──

    def preload_intraday(self, codes, start=None, end=None):
        """把指定标的的 1m 数据按日分组载入内存（盘中时点模拟用）。

        Args:
            codes: 标的列表
            start / end: 'YYYYMMDD' 裁剪区间（回测区间，省内存）

        Returns:
            成功载入的标的数
        """
        n = 0
        lo = pd.Timestamp(self._to_iso(str(start)[:8])) if start else None
        hi = (pd.Timestamp(self._to_iso(str(end)[:8])) + pd.Timedelta(days=1)) if end else None
        for code in codes:
            code = self._normalize_code(code)
            fp = self.root / 'etf_1min' / f'{code}.parquet'
            if not fp.exists():
                continue
            try:
                df = pd.read_parquet(fp)
            except Exception as e:
                print(f"[数据] {code} 1m 读取失败，跳过盘中模式: {e}")
                continue
            df = df.reset_index()
            tt = pd.to_datetime(df['trade_time'])
            keep_cols = ['open', 'high', 'low', 'close', 'vol']
            has_adj = (self.adj_mode != 'none') and ('adj_factor' in df.columns)
            cols = keep_cols + (['adj_factor'] if has_adj else [])
            df = df.set_index(tt)[cols].sort_index()
            if lo is not None:
                df = df[df.index >= lo]
            if hi is not None:
                df = df[df.index < hi]
            if df.empty:
                continue
            if has_adj:
                # 与日线同基准：优先用 preload_daily 登记的锚定因子；
                # 缺省时退化为 1m 序列自身在回测终点前的最后有效因子
                anchor = self._latest_adj.get(code)
                if not anchor:
                    end_ts = (hi - pd.Timedelta(days=1)) if hi is not None else None
                    anchor = self._anchor_factor(df['adj_factor'], end_ts)
                    self._latest_adj[code] = anchor
                f = df['adj_factor'].ffill().bfill().fillna(1.0)
                k = f if self.adj_mode == 'hfq' else f / anchor
                for col in ('open', 'high', 'low', 'close'):
                    df[col] = df[col] * k
                df = df[keep_cols]
            days = {d: grp for d, grp in df.groupby(df.index.date)}
            self._min_day[code] = days
            n += 1
        return n

    def get_intraday_bar(self, code, dt):
        """取某标的在时刻 dt 的盘中快照（基于 1m 数据）。

        Returns:
            SimpleNamespace(price, day_open, cum_vol)；
            该日无 1m 数据（缺数据标的/停牌）返回 None，调用方回退日线收盘。

        ★ 时间戳语义（已用原始数据核验）：
          本库 1m bar 按**起始时刻**标注 —— 标签 09:30 的 bar 覆盖 [09:30:00, 09:31:00)
          且含开盘集合竞价，标签 15:00 的 bar 是收盘集合竞价。故：
          · 'bar_open'（第41回起默认）：price = 标签恰为 dt 的 bar 的 open（= dt 时刻最新成交价，
            聚宽 get_current_data().last_price 在该时刻就是这个量级），缺失时回退上一根 close；
            cum_vol 只累加 index < dt 的成交量（当前分钟成交量此刻尚未产生）。
          · 'close_inclusive'（历史口径，第35~40回锚点）：price = 最后一根 index <= dt 的 bar 的 close，
            即 dt+59 秒的价格 —— 用于 dt 时刻决策时属轻微前视。
        """
        frame_map = self._min_day.get(self._normalize_code(code))
        if frame_map is None:
            return None
        day_df = frame_map.get(dt.date() if hasattr(dt, 'date') else dt)
        if day_df is None or day_df.empty:
            return None
        day_open = float(day_df['open'].iloc[0])
        mode = getattr(self, 'intraday_price_mode', 'bar_open')

        if mode == 'bar_open':
            exact = day_df[day_df.index == dt]
            if not exact.empty:
                price = float(exact['open'].iloc[-1])
            else:
                before = day_df[day_df.index < dt]
                if before.empty:
                    return SimpleNamespace(price=day_open, day_open=day_open, cum_vol=0.0)
                price = float(before['close'].iloc[-1])
            # 当前分钟的成交量此刻尚未产生，只累计 dt 之前的分钟
            cum_vol = float(day_df[day_df.index < dt]['vol'].sum()) / 100.0
            return SimpleNamespace(price=price, day_open=day_open, cum_vol=cum_vol)

        upto = day_df[day_df.index <= dt]
        if upto.empty:
            return SimpleNamespace(price=day_open, day_open=day_open, cum_vol=0.0)
        price = float(upto['close'].iloc[-1])
        # 单位归一：1m vol 单位是「股」，日线 vol 是「手」（实证恒定 100 倍），
        # 统一除 100 转「手」，与日线口径一致（量能比过滤才不会失真）
        cum_vol = float(upto['vol'].sum()) / 100.0
        return SimpleNamespace(price=price, day_open=day_open, cum_vol=cum_vol)

    # ── 代码归一化 ──

    @classmethod
    def _normalize_code(cls, code):
        """'510180.XSHG' → '510180.SH'；已经是 .SH/.SZ 的直接返回"""
        if '.' not in code:
            return code
        sym, mkt = code.rsplit('.', 1)
        return f"{sym}.{cls._MKT_MAP.get(mkt, mkt)}"

    # ── 字段映射 ──

    _FIELD_MAP = {'volume': 'vol'}

    @classmethod
    def _map_fields(cls, fields):
        """将用户字段映射到 parquet 实际列名（'volume' → 'vol'）"""
        return [cls._FIELD_MAP.get(f, f) for f in fields]

    @classmethod
    def _unmap_fields(cls, df, fields):
        """将 parquet 列名反向映射回用户字段"""
        rev = {v: k for k, v in cls._FIELD_MAP.items()}
        renames = {}
        for f in fields:
            actual = cls._FIELD_MAP.get(f, f)
            if actual != f:
                renames[actual] = f
        if renames:
            df = df.rename(columns=renames)
        return df

    # ── 对外 API ──

    @staticmethod
    def _to_iso(date_str):
        """'20260701' -> '2026-07-01'（DuckDB 需要 ISO 格式比较日期）"""
        s = str(date_str)[:8]
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"

    def history(self, code, n, fields, period='1d', end_date=None):
        """历史 K 线（不含当日 partial bar）

        Args:
            code: 标的代码 '510180.SH' 或 '510180.XSHG'
            n: 取多少根 bar
            fields: 如 ['close'] / ['open','high','low','close','volume']
            period: '1d' / '1m' / '5m'
            end_date: 截止日期 'YYYYMMDD' 或 datetime。
                      未指定时返回最近 n 根。
                      指定时返回 end_date 当天及之前最近 n 根（不含 end_date 之后的）。

        Returns:
            pd.DataFrame（n 行，按时间升序，含请求的 fields）
            数据不足时返回部分行。
        """
        code = self._normalize_code(code)
        _, date_col = self._PERIOD_META[period]
        table = self._table(period)
        actual_fields = self._map_fields(fields)

        # ── 内存快路径（优化 #4）：日线且已预载 → 直接切片 ──
        if period == '1d' and code in self._daily_mem:
            frame = self._daily_mem[code]
            if all(f in frame.columns for f in actual_fields):
                if end_date is not None:
                    if isinstance(end_date, datetime):
                        end_ts = pd.Timestamp(end_date.date())
                    else:
                        end_ts = pd.Timestamp(self._to_iso(str(end_date)[:8]))
                    sub = frame.loc[:end_ts]
                else:
                    sub = frame
                out = sub.tail(n)[actual_fields].reset_index(drop=True)
                return self._unmap_fields(out, fields)
            # 字段不在内存帧里 → 落到 SQL 路径

        cols = ', '.join(f'"{f}"' for f in actual_fields)

        # WHERE 条件
        if end_date is not None:
            if isinstance(end_date, datetime):
                end_str = end_date.strftime('%Y%m%d')
            else:
                end_str = str(end_date)[:8]
            where = (
                f"ts_code = '{code}' "
                f"AND \"{date_col}\" <= '{self._to_iso(end_str)}'"
            )
        else:
            where = f"ts_code = '{code}'"

        sql = f"""
            SELECT {cols}
            FROM {table}
            WHERE {where}
            ORDER BY "{date_col}" DESC
            LIMIT {n}
        """
        df = self.con.execute(sql).fetchdf()
        # 翻转为时间升序
        df = df.iloc[::-1].reset_index(drop=True)
        df = self._unmap_fields(df, fields)
        return df

    def current_bar(self, code, period, date):
        """取某日最后一根 bar

        Args:
            code: 标的代码
            period: '1d' / '1m' / '5m'
            date: 'YYYYMMDD' 或 datetime

        Returns:
            SimpleNamespace(open, high, low, close, volume)
            无数据时所有字段为 0.0
        """
        code = self._normalize_code(code)
        _, date_col = self._PERIOD_META[period]
        table = self._table(period)

        if isinstance(date, datetime):
            date_str = date.strftime('%Y%m%d')
        else:
            date_str = str(date)[:8]

        # ── 优化 #3：同一 (code, period, date) 只查一次 ──
        cache_key = (code, period, date_str)
        if cache_key in self._bar_cache:
            return self._bar_cache[cache_key]

        empty = SimpleNamespace(open=0.0, high=0.0, low=0.0, close=0.0, volume=0.0)

        # ── 内存快路径（优化 #4）：日线且已预载 ──
        if period == '1d' and code in self._daily_mem:
            frame = self._daily_mem[code]
            ts = pd.Timestamp(self._to_iso(date_str))
            if ts in frame.index:
                row = frame.loc[ts]
                bar = SimpleNamespace(
                    open=float(row['open']), high=float(row['high']),
                    low=float(row['low']), close=float(row['close']),
                    volume=float(row['vol']),
                )
                self._bar_cache[cache_key] = bar
                return bar
            self._bar_cache[cache_key] = empty
            return empty

        iso = self._to_iso(date_str)
        sql = f"""
            SELECT open, high, low, close, vol as volume
            FROM {table}
            WHERE ts_code = '{code}'
              AND "{date_col}" >= '{iso} 00:00:00'
              AND "{date_col}" < '{iso} 23:59:59'
            ORDER BY "{date_col}" DESC
            LIMIT 1
        """
        df = self.con.execute(sql).fetchdf()
        if df.empty:
            self._bar_cache[cache_key] = empty
            return empty
        row = df.iloc[0]
        bar = SimpleNamespace(
            open=float(row['open']), high=float(row['high']),
            low=float(row['low']), close=float(row['close']),
            volume=float(row['volume']),
        )
        self._bar_cache[cache_key] = bar
        return bar

    def codes(self, period='1d'):
        """返回该周期下所有可用的标的代码列表（QMT 式 .SH/.SZ）"""
        table = self._table(period)
        sql = f"SELECT DISTINCT ts_code FROM {table} ORDER BY ts_code"
        df = self.con.execute(sql).fetchdf()
        return df['ts_code'].tolist()

    def date_range(self, code, period='1d'):
        """返回某标的在某周期下的首个和最后一个交易日

        Returns:
            (min_date, max_date) 均为字符串；无数据返回 (None, None)
        """
        code = self._normalize_code(code)
        _, date_col = self._PERIOD_META[period]
        table = self._table(period)
        sql = f"""
            SELECT MIN("{date_col}") as first, MAX("{date_col}") as last
            FROM {table}
            WHERE ts_code = '{code}'
        """
        df = self.con.execute(sql).fetchdf()
        if df.empty or df.iloc[0]['first'] is None:
            return None, None
        r = df.iloc[0]
        return str(r['first']), str(r['last'])

    def close(self):
        """关闭 duckdb 连接"""
        self.con.close()

    # ── 内部 ──

    def _table(self, period):
        return self._PERIOD_META[period][0]


# ── 简易自检 ──
if __name__ == '__main__':
    import sys
    root = Path(__file__).parent / 'data'
    ds = ParquetDataSource(root)

    print("=== codes('1d') 前 10 只 ===")
    print(ds.codes('1d')[:10])

    print("\n=== history('510180.SH', 5, ['close'], '1d') ===")
    print(ds.history('510180.SH', 5, ['close'], '1d'))

    print("\n=== current_bar('510180.SH', '1d', '20260820') ===")
    bar = ds.current_bar('510180.SH', '1d', '20260820')
    print(f"open={bar.open} high={bar.high} low={bar.low} close={bar.close} vol={bar.volume}")

    print("\n=== date_range('510180.SH', '1d') ===")
    print(ds.date_range('510180.SH', '1d'))

    ds.close()