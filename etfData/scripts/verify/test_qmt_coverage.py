# -*- coding: utf-8 -*-
"""QMT内置版 数据覆盖检查逻辑的离线 mock 验证（不进 QMT 也能跑）

用假的 ContextInfo/get_market_data_ex/download_history_data 模拟 QMT 行为，
验证：面板区间解析、尾部缺口判定、头部回看窗判定、下载区间计算、日志含各标的起止日期。
"""
import importlib.util
import sys
from pathlib import Path

import pandas as pd

MOD_PATH = Path(r'D:\my\stock-agent\etfData\ETF轮动策略_QMT内置版.py')

spec = importlib.util.spec_from_file_location('qmt_mod', MOD_PATH)
mod = importlib.util.module_from_spec(spec)
sys.modules['qmt_mod'] = mod
spec.loader.exec_module(mod)

PASS = []
FAIL = []


def check(name, cond, detail=''):
    if cond:
        PASS.append(name)
    else:
        FAIL.append(f'{name} {detail}')


# ---------------- 假数据源 ----------------
class FakeStore:
    """{(code, period): [日期字符串...]}，日期为交易日（bdate_range 生成）"""

    def __init__(self):
        self.data = {}
        self.downloads = []

    def set_range(self, code, period, start, end):
        days = pd.bdate_range(start=start, end=end).strftime('%Y%m%d').tolist()
        if period == '1m':
            # 每天 2 根，索引形如 YYYYMMDDHHMMSS（QMT 1m 索引格式）
            idx = []
            for d in days:
                idx.append(d + '093100')
                idx.append(d + '100000')
        else:
            idx = days
        self.data[(code, period)] = idx

    def query(self, code, period, start_time, end_time, count):
        """模拟 QMT 语义：先按 [start_time, end_time] 过滤，count>0 则从最新往回取 count 根"""
        idx = self.data.get((code, period), [])
        lo = start_time or ''
        hi = end_time or ''
        out = [x for x in idx if (not lo or x[:8] >= lo) and (not hi or x[:8] <= hi)]
        if count and count > 0:
            out = out[-count:]
        return pd.DataFrame({'close': range(len(out))}, index=out)

    def fake_download(self, code, period, start, end):
        self.downloads.append((code, period, start, end))
        today = pd.Timestamp.now().strftime('%Y%m%d')
        e = end or today
        cur = self.data.get((code, period), [])
        new_lo = min([start] + [x[:8] for x in cur])
        new_hi = max([e] + [x[:8] for x in cur])
        self.set_range(code, period, new_lo, new_hi)


class FakeCtx:
    def __init__(self, store, do_back_test=True, start=None, end=None, stockcode='000300'):
        self._store = store
        self.do_back_test = do_back_test
        self.start = start
        self.end = end
        self.stockcode = stockcode
        self.period = '1m'

    def get_market_data_ex(self, fields, codes, period='1d', start_time='', end_time='',
                           count=-1, subscribe=False, **kw):
        c = codes[0]
        return {c: self._store.query(c, period, start_time, end_time, count)}


class FakeAPI:
    def __init__(self, pools):
        self.logs = []
        self._g = {'etf_pools': pools}

    def g_get(self, k, default=None):
        return self._g.get(k, default)

    def g_set(self, k, v):
        self._g[k] = v

    def log_info(self, m):
        self.logs.append(('I', m))

    def log_warn(self, m):
        self.logs.append(('W', m))

    def tail(self, n=999):
        return '\n'.join(f'{lvl} {m}' for lvl, m in self.logs[-n:])


def setup(store, pools=('510180.SH',), **ctxkw):
    mod.curAPI = FakeAPI(list(pools))
    mod.download_history_data = store.fake_download
    return FakeCtx(store, **ctxkw)


TODAY = pd.Timestamp.now().strftime('%Y%m%d')

# ---------------- 1. 纯函数：面板时间解析 ----------------
check('panel_YYYYMMDD', mod._to_yyyymmdd('20260111') == '20260111')
check('panel_int_-1', mod._to_yyyymmdd(-1) is None)
check('panel_str_-1', mod._to_yyyymmdd('-1') is None)
check('panel_None', mod._to_yyyymmdd(None) is None)
check('panel_dash', mod._to_yyyymmdd('2026-01-11') == '20260111')
_ms = int(pd.Timestamp('2026-01-11').timestamp() * 1000)
check('panel_ms_ts', mod._to_yyyymmdd(_ms) == '20260111', mod._to_yyyymmdd(_ms))
check('plus_days', mod._plus_days('20260101', -90) == '20251003', mod._plus_days('20260101', -90))
check('days_between', mod._days_between('20260101', '20260111') == 10)
check('days_between_bad', mod._days_between(None, '20260111') == 99999)

# ---------------- 2. 本地起止读取 + 上限标注 ----------------
st = FakeStore()
st.set_range('510180.SH', '1d', '20160104', '20260914')
s, e, rows, capped = mod._local_data_range(FakeCtx(st), '510180.SH', '1d')
check('range_1d_start', s == '20160104', s)
check('range_1d_end', e == '20260914', e)
check('range_1d_not_capped', capped is False)
st.set_range('510180.SH', '1m', '20240901', '20260914')
s1, e1, r1, cap1 = mod._local_data_range(FakeCtx(st), '510180.SH', '1m')
# 20240901 是周日 → bdate_range 首根落在 0902
check('range_1m_dates', (s1, e1) == ('20240902', '20260914'), (s1, e1))
check('range_1m_under_cap', cap1 is False and r1 > 0, (r1, cap1))
# 读取上限分支：临时把 1m cap 压到 10 根（count 从最新往回取 → 起点被截断、真实起点更早）
_old_cap = dict(mod.RANGE_SCAN_MAX_ROWS)
mod.RANGE_SCAN_MAX_ROWS['1m'] = 10
s2, e2, r2, cap2 = mod._local_data_range(FakeCtx(st), '510180.SH', '1m')
mod.RANGE_SCAN_MAX_ROWS.clear()
mod.RANGE_SCAN_MAX_ROWS.update(_old_cap)
check('range_cap_truncates', (r2, cap2) == (10, True), (r2, cap2))
check('range_cap_end_kept', e2 == e1, (e1, e2))
check('range_cap_start_later', s2 > s1, (s1, s2))
check('fmt_range_capped_text', '真实起点更早' in mod._fmt_range(s2, e2, r2, cap2))
check('fmt_range_normal', mod._fmt_range('20200101', '20260101', 100, False) == '本地 20200101~20260101（100根）')
check('range_missing', mod._local_data_range(FakeCtx(FakeStore()), 'X.SH', '1d')[2] == 0)

# ---------------- 3. 回测：数据完整覆盖 → 不下载 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', TODAY)
    st.set_range(c, '1m', '20191001', TODAY)
ctx = setup(st, do_back_test=True, start='20200101', end='20260111')
mod._auto_download_history(ctx)
check('full_cover_no_download', st.downloads == [], st.downloads)
log = mod.curAPI.tail()
check('log_has_panel_range', '面板区间 20200101~20260111' in log)
check('log_head_buffer', '20191003' in log, '头部基准=面板起点-90天')
for c in ('510180.SH', '000300.SH'):
    for p in ('1d', '1m'):
        line = [x for x in log.split('\n') if f'{c} {p}:' in x]
        check(f'log_range_{c}_{p}', bool(line) and '~' in line[0], line[:1])
check('log_summary_no_gap', '缺口 0 项' in log)

# ---------------- 4. 回测：尾部缺 → 按缺口补下 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', '20251201')
    st.set_range(c, '1m', '20191001', '20251201')
ctx = setup(st, do_back_test=True, start='20200101', end='20260111')
mod._auto_download_history(ctx)
check('tail_gap_downloaded', len(st.downloads) == 4, st.downloads)
d0 = [d for d in st.downloads if d[1] == '1d'][0]
check('tail_dl_start_overlap', d0[2] == mod._plus_days('20251201', -mod.TAIL_OVERLAP_DAYS), d0)
check('tail_dl_end_is_panel_end', d0[3] == '20260111', d0)
check('tail_gap_logged', '尾部缺 41 天' in mod.curAPI.tail(), mod._plus_days('20251201', -5))
s, e, rows, _ = mod._local_data_range(ctx, '510180.SH', '1d')
# 面板结束日 20260111 是周日 → 下载后数据落到最后一个交易日 20260109（差 2 天在 TAIL_TOLERANCE 内）
check('tail_fixed_after_dl', e == '20260109', e)
check('tail_fixed_logged', 'OK（等待 0s）' in mod.curAPI.tail())
check('tail_summary', '缺口 4 项，已补下 4 项' in mod.curAPI.tail())
# 幂等：补完再查一遍不应重复下载（否则每次启动都白下一遍）
st.downloads.clear()
mod.curAPI.logs.clear()
mod._auto_download_history(ctx)
check('tail_idempotent', st.downloads == [], st.downloads)
check('tail_idempotent_ok_log', '缺口 0 项' in mod.curAPI.tail())

# ---------------- 5. 回测：头部缺（回看窗不够）→ 从 起点-90天 补到数据起点 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20240102', TODAY)
    st.set_range(c, '1m', '20240102', TODAY)
ctx = setup(st, do_back_test=True, start='20200101', end='20201231')
mod._auto_download_history(ctx)
check('head_gap_downloaded', len(st.downloads) == 4, st.downloads)
h0 = [d for d in st.downloads if d[1] == '1d'][0]
check('head_dl_start', h0[2] == '20191003', h0)
check('head_dl_end_is_data_start', h0[3] == '20240102', h0)
check('head_gap_logged', '头部未覆盖 20191003' in mod.curAPI.tail())

# ---------------- 6. 回测：本地完全无数据 → 全区间补下 ----------------
st = FakeStore()
ctx = setup(st, do_back_test=True, start='20200101', end='20260111')
mod._auto_download_history(ctx)
check('empty_downloaded', len(st.downloads) == 4, st.downloads)
check('empty_dl_range', all(d[2] == '20191003' and d[3] == '20260111' for d in st.downloads), st.downloads)
check('empty_logged', '本地无数据' in mod.curAPI.tail())

# ---------------- 7. 面板时间读不到（-1）→ 尾部基准退回今天 ----------------
st = FakeStore()
stale = mod._plus_days(TODAY, -30)
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', stale)
    st.set_range(c, '1m', '20191001', stale)
ctx = setup(st, do_back_test=True, start=-1, end=-1)
mod._auto_download_history(ctx)
log = mod.curAPI.tail()
check('panel_-1_warn', '面板回测结束日读不到' in log)
check('panel_-1_fallback_today', f'尾部基准退回用今天 {TODAY}' in log)
check('panel_-1_downloaded', len(st.downloads) == 4, st.downloads)
check('panel_-1_dl_end_today', all(d[3] == TODAY for d in st.downloads), st.downloads)

# ---------------- 8. 尾部只差 1-4 天（周末/节假日）→ 不算缺口 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', mod._plus_days(TODAY, -3))
    st.set_range(c, '1m', '20191001', mod._plus_days(TODAY, -3))
ctx = setup(st, do_back_test=True, start='20200101', end=TODAY)
mod._auto_download_history(ctx)
check('tolerance_no_download', st.downloads == [], st.downloads)

# ---------------- 9. AUTO_DOWNLOAD=False → 只报告不下载 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', '20251201')
    st.set_range(c, '1m', '20191001', '20251201')
ctx = setup(st, do_back_test=True, start='20200101', end='20260111')
_old = mod.AUTO_DOWNLOAD
mod.AUTO_DOWNLOAD = False
mod._auto_download_history(ctx)
mod.AUTO_DOWNLOAD = _old
check('auto_off_no_download', st.downloads == [], st.downloads)
check('auto_off_manual_hint', '请手动补 510180.SH 1d' in mod.curAPI.tail())

# ---------------- 10. 无 download_history_data 函数 → 给手动指引 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20160104', '20251201')
    st.set_range(c, '1m', '20191001', '20251201')
ctx = setup(st, do_back_test=True, start='20200101', end='20260111')
del mod.download_history_data
mod._auto_download_history(ctx)
check('no_dhd_hint', '手动去「数据管理」补' in mod.curAPI.tail())
check('no_dhd_no_crash', True)

# ---------------- 11. 实盘/模拟模式：只补「本地缺失」，并打印起止 ----------------
st = FakeStore()
for c in ('510180.SH', '000300.SH'):
    st.set_range(c, '1d', '20240102', TODAY)      # 有数据但起点晚 → 实盘模式不按面板区间补
    st.set_range(c, '1m', '20240102', TODAY)
ctx = setup(st, do_back_test=False)
mod.download_history_data = st.fake_download
mod._auto_download_history(ctx)
log = mod.curAPI.tail()
check('live_mode_banner', '实盘/模拟模式' in log)
check('live_mode_prints_range', '本地 20240102~' in log, log[-600:])
check('live_mode_prints_target', f'目标范围 {mod._plus_days(TODAY, -3650)} ~ 今' in log)
check('live_mode_no_tail_download', st.downloads == [], st.downloads)
check('live_mode_skip_summary', '全部 2 只本地已有，跳过' in log)

st2 = FakeStore()                                  # 510180.SH 的 1m 完全缺 → 补 2 年
for c in ('510180.SH', '000300.SH'):
    st2.set_range(c, '1d', '20160104', TODAY)
st2.set_range('000300.SH', '1m', '20191001', TODAY)
ctx2 = setup(st2, do_back_test=False)
mod.download_history_data = st2.fake_download
mod._auto_download_history(ctx2)
check('live_mode_dl_missing', [(d[0], d[1]) for d in st2.downloads] == [('510180.SH', '1m')], st2.downloads)
check('live_mode_dl_range_1m_2y',
      st2.downloads[0][2] == mod._plus_days(TODAY, -365 * mod.DOWNLOAD_YEARS_1M) and st2.downloads[0][3] == '',
      st2.downloads[0])
check('live_mode_summary', '成功 1 跳过 3 失败 0' in mod.curAPI.tail())

# ---------------- 12. 标的清单：池 + 额外 + 主图归一化去重 ----------------
st = FakeStore()
ctx = setup(st, pools=('510180.SH', '510300.SH'), do_back_test=False, stockcode='000300')
check('codes_dedup_main', mod._check_codes(ctx) == ['510180.SH', '510300.SH', '000300.SH'], mod._check_codes(ctx))
ctx = setup(st, pools=('510180.SH',), do_back_test=False, stockcode='510500')
check('codes_main_with_suffix_probe', mod._check_codes(ctx)[-1] == '510500.SH', mod._check_codes(ctx))

# ---------------- 13. 日志样例（argv 带 demo 时打印，给老大看 QMT 里长什么样）----------------
if 'demo' in sys.argv:
    st = FakeStore()
    for c in ('510180.SH', '000300.SH'):
        st.set_range(c, '1d', '20160104', '20251201')
        st.set_range(c, '1m', '20191001', '20251201')
    ctx = setup(st, pools=('510180.SH',), do_back_test=True, start='20200101', end='20260111')
    mod._auto_download_history(ctx)
    print('\n===== 样例日志：回测面板 20200101~20260111，本地数据止于 20251201 =====')
    print(mod.curAPI.tail())

print(f'PASS {len(PASS)}  FAIL {len(FAIL)}')
for f in FAIL:
    print('  [FAIL]', f)
sys.exit(1 if FAIL else 0)
