# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · 数据访问层 B 方案：QMT 内置数据（xtdata 读取本地缓存）

依赖：xtquant 包（随 QMT 客户端分发），QMT 需至少运行过一次以登录并下载数据。

数据完整性策略：
  - __init__ 时自动扫描所有标的+周期的本地数据覆盖情况
  - 缺失时尝试 download_history_data（需要 QMT 在线），失败则报缺
  - 回测读取走 get_local_data（纯本地，最快）

接口：与 ParquetDataSource 完全一致 ——
  history() / current_bar() / codes() / date_range() / close()

Code 格式：QMT 式 '510180.SH'（也接受聚宽式 '510180.XSHG'，内部归一化）

用法：
  >>> ds = QmtDataSource(['510180.SH', '159915.SZ', '513100.SH'])
  >>> ds.history('510180.SH', 25, ['close'], '1d')
  >>> ds.doctor()  # 数据完整性自检
"""
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta
import pandas as pd


class QmtDataSource:
    """B 方案：QMT 内置数据源（xtdata 读本地缓存 + 自动补全）"""

    # 聚宽式 → QMT 式市场后缀映射
    _MKT_MAP = {'XSHG': 'SH', 'XSHE': 'SZ'}

    # period → xtdata period 参数（直传）
    _PERIODS = ('1d', '1m', '5m')

    def __init__(self, codes, periods=('1d', '1m'), auto_download=True,
                 download_start='20150101'):
        """
        Args:
            codes: ETF 池代码列表 ['510180.SH', ...]（QMT 式或聚宽式均可）
            periods: 需要的数据周期，默认 ('1d', '1m')
            auto_download: True=缺失时自动下载（需要 QMT 在线），False=仅检查不下载
            download_start: 下载数据起点日期 'YYYYMMDD'，默认 2015-01-01
        """
        self.codes = [self._normalize_code(c) for c in codes]
        self.periods = [p for p in periods if p in self._PERIODS]
        self._download_start = str(download_start)[:8]
        self._connected = False

        # 尝试导入 xtdata
        try:
            from xtquant import xtdata
            self._xtdata = xtdata
        except ImportError:
            self._connected = False
            print("[QMT数据源] ⚠ xtquant 未安装（需随 QMT 客户端分发），"
                  "QMT 数据源不可用。请用 A 方案 ParquetDataSource。")
            return

        # 探测 QMT 连接状态（get_full_tick 为空列表快速探测）
        try:
            _ = self._xtdata.get_full_tick([])
            self._connected = True
        except Exception as e:
            # 读本地数据不需要连接；连接仅用于下载
            self._connected = False

        if auto_download:
            self.download_missing()

    # ── 代码归一化 ──

    @classmethod
    def _normalize_code(cls, code):
        """'510180.XSHG' → '510180.SH'；已经是 .SH/.SZ 的直接返回"""
        if '.' not in code:
            return code
        sym, mkt = code.rsplit('.', 1)
        return f"{sym}.{cls._MKT_MAP.get(mkt, mkt)}"

    # ── 日期工具 ──

    @staticmethod
    def _to_qmt_date(val):
        """datetime 或 'YYYYMMDD' → 'YYYYMMDD' 字符串"""
        if isinstance(val, datetime):
            return val.strftime('%Y%m%d')
        return str(val)[:8]

    @staticmethod
    def _offset_date(date_str, days):
        """'20260801' - 30 days → '20260702'（简单版）"""
        dt = datetime.strptime(str(date_str)[:8], '%Y%m%d')
        return (dt - timedelta(days=days)).strftime('%Y%m%d')

    # ── 数据完整性 ──

    def _has_data(self, code, period, min_rows=10):
        """检查本地是否有该标的该周期 >= min_rows 的数据"""
        try:
            data = self._xtdata.get_local_data(
                ['close'], code, period, count=min_rows,
            )
            if data is None:
                return False
            if isinstance(data, pd.DataFrame):
                return len(data) >= min_rows
            # 可能返回 dict {code: df}
            if isinstance(data, dict):
                df = data.get(code)
                return df is not None and not df.empty and len(df) >= min_rows
            return False
        except Exception:
            return False

    def download_missing(self):
        """扫描缺失数据并尝试下载

        Returns:
            dict: {period: {'ok': N, 'missing': N, 'failed': N}}
        """
        report = {}
        for period in self.periods:
            missing = []
            for code in self.codes:
                if not self._has_data(code, period, min_rows=5):
                    missing.append(code)

            report[period] = {'ok': len(self.codes) - len(missing),
                              'missing': len(missing), 'failed': 0}

            if not missing:
                continue

            if not self._connected:
                print(f"[QMT数据源] ⚠ {period}: {len(missing)} 只缺少数据，"
                      f"但 QMT 未连接，无法自动下载。请先启动 QMT 客户端。")
                print(f"  缺失标的: {missing}")
                continue

            print(f"[QMT数据源] {period}: 下载 {len(missing)} 只缺失标的 ...")
            for code in missing:
                try:
                    self._xtdata.download_history_data(
                        code, period,
                        start_time=self._download_start,
                        end_time='',
                    )
                    # 验证下载结果
                    if self._has_data(code, period, min_rows=5):
                        report[period]['failed'] -= 1  # 先不减，后面统一算
                    else:
                        print(f"  ✗ {code} {period}: 下载后仍缺数据")
                        report[period]['failed'] += 1
                except Exception as e:
                    print(f"  ✗ {code} {period}: 下载失败 - {e}")
                    report[period]['failed'] += 1

        return report

    def doctor(self):
        """数据完整性自检报告

        Returns:
            dict: 详细覆盖信息；同时打印到 stdout
        """
        print("\n" + "=" * 60)
        print("  QMT 数据源 · 数据完整性自检")
        print("=" * 60)
        print(f"  QMT 连接: {'✓ 在线' if self._connected else '✗ 离线（读取本地缓存）'}")
        print(f"  标的数: {len(self.codes)}")
        print(f"  周期: {', '.join(self.periods)}")

        total_ok = total_miss = 0
        details = {}

        for period in self.periods:
            ok_codes = []
            miss_codes = []
            for code in self.codes:
                if self._has_data(code, period, min_rows=10):
                    ok_codes.append(code)
                else:
                    miss_codes.append(code)
            details[period] = {'ok': ok_codes, 'missing': miss_codes}
            total_ok += len(ok_codes)
            total_miss += len(miss_codes)

            status = '✓ 全部覆盖' if not miss_codes else \
                     f'⚠ 缺 {len(miss_codes)}/{len(self.codes)} 只'
            print(f"\n  [{period}] {status}")
            if miss_codes:
                print(f"    缺失: {', '.join(miss_codes)}")

        print(f"\n  总计: {total_ok} OK / {total_miss} 缺失")
        print("=" * 60 + "\n")
        return details

    # ── 对外 API（与 ParquetDataSource 完全一致）──

    def history(self, code, n, fields, period='1d', end_date=None):
        """历史 K 线（不含当日 partial bar）

        Args:
            code: 标的代码 '510180.SH' 或 '510180.XSHG'
            n: 取多少根 bar
            fields: 如 ['close'] / ['open','high','low','close','volume']
            period: '1d' / '1m' / '5m'
            end_date: 截止日期 'YYYYMMDD' 或 datetime。
                      未指定时返回最近 n 根。
                      指定时返回 end_date 当天及之前最近 n 根。

        Returns:
            pd.DataFrame（n 行，按时间升序，索引为时间，含请求的 fields）
            数据不足时返回部分行或空 DataFrame。
        """
        code = self._normalize_code(code)

        if end_date is not None:
            end_str = self._to_qmt_date(end_date)
            # 多取一些，再截取最后 n 根（避免交易日不足）
            fetch_start = self._offset_date(end_str, n * 2 + 20)
            data = self._xtdata.get_local_data(
                field_list=list(fields),
                stock_code=[code],
                period=period,
                start_time=fetch_start,
                end_time=end_str,
                count=-1,
            )
        else:
            data = self._xtdata.get_local_data(
                field_list=list(fields),
                stock_code=[code],
                period=period,
                count=n + 5,  # 多取几根以防缺
            )

        # 解析返回格式：可能是 DataFrame 或 {code: DataFrame}
        if isinstance(data, dict):
            df = data.get(code)
        else:
            df = data

        if df is None or (hasattr(df, 'empty') and df.empty):
            return pd.DataFrame(columns=list(fields))

        # 确保列为小写字段名
        if isinstance(df.columns, pd.MultiIndex):
            # xtdata 某些版本返回 MultiIndex，取第一层
            df.columns = df.columns.get_level_values(0)

        # 只保留请求的字段
        avail_fields = [f for f in fields if f in df.columns]
        if not avail_fields:
            return pd.DataFrame(columns=list(fields))
        df = df[avail_fields].copy()

        # 排序（升序），取最后 n 根
        df = df.sort_index()
        df = df.tail(n).reset_index(drop=False)

        # 重命名 index 列为 'time'（如果 index 有名字）
        if 'index' in df.columns:
            df = df.rename(columns={'index': 'time'})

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
        date_str = self._to_qmt_date(date)

        data = self._xtdata.get_local_data(
            field_list=['open', 'high', 'low', 'close', 'volume'],
            stock_code=[code],
            period=period,
            start_time=date_str,
            end_time=date_str,
            count=-1,
        )

        if isinstance(data, dict):
            df = data.get(code)
        else:
            df = data

        if df is None or (hasattr(df, 'empty') and df.empty):
            return SimpleNamespace(open=0.0, high=0.0, low=0.0,
                                   close=0.0, volume=0.0)

        # 取最后一根
        row = df.iloc[-1]
        return SimpleNamespace(
            open=float(row.get('open', 0)),
            high=float(row.get('high', 0)),
            low=float(row.get('low', 0)),
            close=float(row.get('close', 0)),
            volume=float(row.get('volume', 0)),
        )

    def codes(self, period='1d'):
        """返回已配置的标的代码列表（QMT 式 .SH/.SZ）"""
        return list(self.codes)

    def date_range(self, code, period='1d'):
        """返回某标的某周期下的首尾交易日

        Returns:
            (min_date_str, max_date_str) 或 (None, None)
        """
        code = self._normalize_code(code)
        try:
            data = self._xtdata.get_local_data(
                field_list=['close'],
                stock_code=[code],
                period=period,
                count=-1,
            )
            if isinstance(data, dict):
                df = data.get(code)
            else:
                df = data
            if df is None or (hasattr(df, 'empty') and df.empty):
                return None, None
            idx = df.index
            return str(idx.min()), str(idx.max())
        except Exception:
            return None, None

    def close(self):
        """释放资源（xtdata 无需显式关闭）"""
        pass


# ── 简易自检 ──
if __name__ == '__main__':
    # 用 QMT 内置版 ETF 池
    etf_pools = [
        '510180.SH',  # 上证180
        '159915.SZ',  # 创业板
        '588220.SH',  # 科创板100
        '501018.SH',  # 南方原油
        '518880.SH',  # 黄金ETF
        '513520.SH',  # 日经ETF
        '513100.SH',  # 纳指100
        '513020.SH',  # 港股科技
        '511090.SH',  # 30年国债ETF
    ]

    ds = QmtDataSource(etf_pools, auto_download=False)
    ds.doctor()

    if ds._connected or ds._xtdata is not None:
        print("=== history('510180.SH', 5, ['close'], '1d') ===")
        print(ds.history('510180.SH', 5, ['close'], '1d'))

        print("\n=== current_bar('510180.SH', '1d', '20260820') ===")
        bar = ds.current_bar('510180.SH', '1d', '20260820')
        print(f"open={bar.open} high={bar.high} low={bar.low} "
              f"close={bar.close} vol={bar.volume}")

        print("\n=== date_range('510180.SH', '1d') ===")
        print(ds.date_range('510180.SH', '1d'))