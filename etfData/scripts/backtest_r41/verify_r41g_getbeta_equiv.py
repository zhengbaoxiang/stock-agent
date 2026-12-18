# -*- coding: utf-8 -*-
"""第41回-G · _get_beta 优化等价性验证（改代码前必跑）

目的：
  聚宽 _get_beta 的优化（NaN/Inf 整行清洗 + sliding_window_view 向量化闭式 OLS 斜率）
  要与旧实现（逐窗口 np.polyfit）**数值等价**，才能安全替换而不影响选标结果。

验证内容（全部用本地真实日线数据）：
  1) 本地日线 high/low 是否存在 NaN / ±Inf（决定清洗是否有实际作用）
  2) beta_old vs beta_new：最大绝对差 / 最大相对差
  3) 选标判定 slope > beta 是否发生翻转（这才是真正影响结果的量）
  4) 耗时对比（优化提速幅度）

口径说明：
  盘中模式（use_intraday=True, history_include_today=False）下，
  交易日 D 的 history(sec, 250) 返回 D 之前（含）最近 250 根日线 → 用 daily 行 [i-250:i] 模拟。

用法：
  python verify_r41g_getbeta_equiv.py [--step 5]
"""
import argparse
import sys
import time
from pathlib import Path

import numpy as np

REPO = Path(r'D:\my\stock-agent\etfData')
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / 'scripts' / 'backtest_r39') not in sys.path:
    sys.path.insert(0, str(REPO / 'scripts' / 'backtest_r39'))

from r39_common import POOL7, POOL8, get_ds  # noqa: E402

WINDOW = 20


# ── 旧实现（逐窗口 polyfit，与当前线上代码一致）──────────────────────────
def beta_old(low, high, window=WINDOW):
    slope_list = []
    for i in range(len(low) - window + 1):
        lo = low[i:i + window]
        hi = high[i:i + window]
        if len(lo) < window or len(hi) < window:
            continue
        if np.any(np.isnan(lo)) or np.any(np.isnan(hi)):
            continue
        if np.any(np.isinf(lo)) or np.any(np.isinf(hi)):
            continue
        if np.std(lo) == 0 or np.std(hi) == 0:
            continue
        slope_list.append(np.polyfit(lo, hi, 1)[0])
    if len(slope_list) < 2:
        return None, None
    arr = np.array(slope_list)
    return float(np.mean(arr) - 2 * np.std(arr)), arr


# ── 新实现（整行清洗 + 向量化闭式解）────────────────────────────────────
def beta_new(low, high, window=WINDOW):
    frame_lo = np.asarray(low, dtype=float)
    frame_hi = np.asarray(high, dtype=float)
    mask = np.isfinite(frame_lo) & np.isfinite(frame_hi)
    lo = frame_lo[mask]
    hi = frame_hi[mask]
    if len(lo) < window + 1:
        return None, None
    lo_w = np.lib.stride_tricks.sliding_window_view(lo, window)
    hi_w = np.lib.stride_tricks.sliding_window_view(hi, window)
    lo_c = lo_w - lo_w.mean(axis=1, keepdims=True)
    hi_c = hi_w - hi_w.mean(axis=1, keepdims=True)
    var = (lo_c ** 2).sum(axis=1)
    with np.errstate(invalid='ignore', divide='ignore'):
        slopes = (lo_c * hi_c).sum(axis=1) / var
    valid = np.isfinite(slopes) & (np.std(lo_w, axis=1) > 0) & (np.std(hi_w, axis=1) > 0)
    slope_list = slopes[valid]
    if len(slope_list) < 2:
        return None, None
    return float(np.mean(slope_list) - 2 * np.std(slope_list)), slope_list


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--step', type=int, default=5, help='每隔多少个交易日抽样一次')
    args = ap.parse_args()

    ds = get_ds()
    codes = list(dict.fromkeys(list(POOL8)))

    print('=' * 78)
    print('第41回-G · _get_beta 优化等价性验证')
    print('=' * 78)

    nan_rows = 0
    inf_rows = 0
    total_rows = 0
    max_abs = 0.0
    max_rel = 0.0
    flips = 0
    compares = 0
    n_none_mismatch = 0
    t_old = 0.0
    t_new = 0.0
    n_cases = 0

    for code in codes:
        frame = ds.history(code, 100000, ['high', 'low'], period='1d')
        if frame is None or frame.empty:
            print('  [SKIP] %s 无日线数据' % code)
            continue
        high = frame['high'].values.astype(float)
        low = frame['low'].values.astype(float)
        total_rows += len(low)
        nan_rows += int(np.isnan(low).sum() + np.isnan(high).sum())
        inf_rows += int(np.isinf(low).sum() + np.isinf(high).sum())

        for i in range(0, len(low), args.step):
            win_lo = low[max(0, i - 250):i]
            win_hi = high[max(0, i - 250):i]
            if len(win_lo) < 21:
                continue
            n_cases += 1

            t0 = time.perf_counter()
            b_old, s_old = beta_old(win_lo, win_hi)
            t1 = time.perf_counter()
            b_new, s_new = beta_new(win_lo, win_hi)
            t2 = time.perf_counter()
            t_old += t1 - t0
            t_new += t2 - t1

            if (b_old is None) != (b_new is None):
                n_none_mismatch += 1
                continue
            if b_old is None:
                continue
            d = abs(b_old - b_new)
            max_abs = max(max_abs, d)
            denom = max(abs(b_old), 1e-12)
            max_rel = max(max_rel, d / denom)
            # 选标判定翻转：slope > beta
            for s in s_old:
                compares += 1
                if (s > b_old) != (s > b_new):
                    flips += 1

    print()
    print('【1】本地日线数据体检（POOL8 全部标的）')
    print('  日线总行数            : %d' % total_rows)
    print('  high/low 含 NaN 的个数: %d' % nan_rows)
    print('  high/low 含 ±Inf 个数 : %d' % inf_rows)
    print('  → NaN/Inf 存在与否决定「整行清洗」是否改变结果：%s'
          % ('会改变（存在无效值）' if (nan_rows or inf_rows) else '不会改变（数据全干净）'))

    print()
    print('【2】beta_old vs beta_new 数值等价')
    print('  抽样案例数            : %d' % n_cases)
    print('  beta 最大绝对差       : %.6e' % max_abs)
    print('  beta 最大相对差       : %.6e' % max_rel)
    print('  None 判定不一致案例数 : %d' % n_none_mismatch)

    print()
    print('【3】选标判定 slope > beta 翻转次数（关键指标）')
    print('  比较次数              : %d' % compares)
    print('  翻转次数              : %d' % flips)
    print('  → 翻转=0 即表示选标结果逐位不变')

    print()
    print('【4】耗时对比（单次 _get_beta 调用）')
    print('  旧实现(逐窗口polyfit) : %.4f ms' % (t_old / max(1, n_cases) * 1000))
    print('  新实现(向量化闭式解)   : %.4f ms' % (t_new / max(1, n_cases) * 1000))
    if t_new > 0:
        print('  提速倍数               : %.1fx' % (t_old / t_new))

    print()
    verdict = 'PASS' if (flips == 0 and n_none_mismatch == 0) else 'FAIL'
    print('=' * 78)
    print('结论: %s —— %s' % (verdict, '优化与旧实现行为等价，可安全替换'
                              if verdict == 'PASS' else '存在行为差异，禁止直接替换'))
    print('=' * 78)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
