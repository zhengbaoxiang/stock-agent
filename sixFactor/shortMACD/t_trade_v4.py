# -*- coding: utf-8 -*-
"""日内 T（先卖后买）v4 · 级联两阶段信号（老大 12/17 第三版口述）

**核心变更**：v3 要求「DIF 见顶」与「M 衰减」在同一根 5 分钟线同时成立 → 实战几乎不可能。
v4 改为**级联两阶段**：

  ┌── 卖出（armed → trigger）──────────────────────────────┐
  │ 阶段A「M 已触发」（armed）                              │
  │   · DIF > DEA > 0（多头区）                             │
  │   · M 处于红柱峰值之后并已开始衰减（M < 峰值 且 M < 前1根）│
  │   → 标记「已触发」，进入等待状态（armed），有效期 armed_max_bars │
  │ 阶段B「DIF 触发」→ 立刻卖出                              │
  │   · DIF 已见顶且当前不再创新高（DIF ≤ 当日峰值 且 DIF ≤ 前1根）│
  │   · armed 仍然有效                                        │
  │   · 位置过滤在 trigger 时刻检查：DIF > 前4日最高 / 价 > 当日均价 │
  │   · 信号时刻 ≤ 13:30                                      │
  └──────────────────────────────────────────────────────────┘

  ┌── 买入（armed → trigger）──────────────────────────────┐
  │ 阶段A「M 见底」（armed）                                  │
  │   · M < 0（绿柱区）                                       │
  │   · M 已从负值段谷底回升（M > rmin）                       │
  │   · 且 M 的增幅在缩减（M增速 < 前1根的增速）→ 见底确认       │
  │   → 标记「见底」                                          │
  │ 阶段B「DIF 止跌」→ 立刻买入                                │
  │   · DIF 不再创新低（DIF ≥ 前1根）                          │
  │   · armed 仍然有效                                        │
  │   → 接回（总股数不变）                                    │
  └──────────────────────────────────────────────────────────┘

**不变项**
  · 强制接回：14:45 前未接回 → 按 14:45 收盘价买回（总股数不能变）
  · 执行价：trigger 根的**下一根开盘价**
  · 成本：卖出 佣金0.025%(最低5元)+印花税0.05%+过户费0.001%；买入 佣金0.025%(最低5元)+过户费0.001%

用法：
  python t_trade_v4.py --code 601138 --capital 200000
  python t_trade_v4.py --code 601138 --grid
"""
import argparse
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('t_trade_backtest',
                                              os.path.join(_HERE, 't_trade_backtest.py'))
tb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tb)

_spec2 = importlib.util.spec_from_file_location('t_trade_v2',
                                               os.path.join(_HERE, 't_trade_v2.py'))
v2 = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(v2)

# 🔴 策略级股池（2026-12-18 老大：复星不适合本方法，删掉；后补 创业板ETF）
POOL = ['601138', '159915', '09992']
NAMES = dict(v2.NAMES)
NAMES['159915'] = '创业板ETF'

DEF = {
    'lookback_days': 5,
    'armed_max_bars': 40,   # armed 状态有效期（根）；超时重置
    'need_hold_above': False,   # 🔴 已废弃（2026-12-18）：原为「卖价 > 当日均价」
                                #    废除原因：① avg_price = 全日48根均价 → **含未来数据**，实盘拿不到
                                #    ② 事后检验证明它是「未来函数选点」：
                                #       被它保留的信号 卖出后50分钟平均涨 +0.15%
                                #       被它筛掉的信号 卖出后50分钟平均涨 +1.11%（筛掉的反而更好）
                                #    ③ 收益归因：保留均价 78次/胜率83.3%/+94,494（假）
                                #                  去掉均价 96次/胜率62.5%/−19,341（真实）
                                #    保留参数仅为兼容旧 opts，逻辑已不再生效
    # 🔴 已删除（2026-12-18 老大指令）：'max_day_gain_pct' 当日涨幅上限过滤
    #    这条是我自己加的，老大从没要求过 → 老大指令「超0.3%是个什么东西，给我加这个过滤，删除」
    #    废除原因：阈值是在「无 p30」口径下扫出来的，叠加 p30 后已漂移，且属过拟合边界
    #       涨幅≤0.3%（旧） 6笔 胜83.3% +4,285  强制接回1笔
    #       涨幅≤3.0%      11笔 胜63.6% +4,721  强制接回4笔
    #       无限制          14笔 胜71.4% +6,988  强制接回4笔
    #    代价：12-16 / 12-17 两天的信号（事后看都是盈利单）被这条挡住
    'sell_before': '13:15',    # 卖出最晚时间（老大 2026-12-18：13:30 → 13:15，只做 13:15 前）
    # 🆕 按标的覆盖卖出截止时间（老大 2026-12-18：创业板ETF 只上午卖，下午不卖）
    #   信号根时间戳是 bar 结束时刻、成交取下一根开盘 → 11:25 信号对应 11:30 开盘成交（上午最后一笔）
    'sell_before_map': {'159915': '11:25'},
    # 🆕 对比组（2026-12-18 老大要求）：分位统计对象换 M + M 一衰减就卖
    'p30_source': 'dif',      # 分位统计对象：'dif'（基准）| 'M'（对比组）
                             #   口径：'M' 时取「前4日+当日至今」所有 **正 M** 值的前30%门槛
    'sell_on_m_decay': True,  # 🔴 基准策略（2026-12-18 老大定案）：M 一衰减立刻卖
                              #   条件：DIF>DEA>0 且 M 已从红柱峰值回落且 M 连续收缩
                              #   （替代旧「DIF 两段式」卖出：armed M衰减 → DIF见顶 → 卖）
    'need_m_p30': False,      # True = 要求当前 M > p30(M) 才允许卖（仅对比组使用）
    'buy_need_m_rising': True, # 买入时要求 DIF 与 M **同时回暖**
                             #   阶段B 要求：DIF 止跌(dif[i]>=dif[i-1]) 且 M 回升(M[i]>M[i-1])
                             #   买入侧 armed 仍要求 M 见底（M<0 且自谷底回升且增速缩减）
    'max_gap': 6,              # DIF 见顶后允许几根内 trigger
    'buy_need_m_slowdown': True,  # 买入阶段A 是否要求 M 增幅缩减
    'buy_min_depth': 0.0,      # 绿谷深度要求（0 = 不要求）
    'min_drop_pct': 0.2,     # 接回价需低于卖价多少（%）；实测 0.2% 可把接回变成 5/5 全胜
    'take_profit_px': 0.5,   # 🔴 兜底接回：较卖出价跌幅 ≥ 该百分比（%）即接回，不等 MACD 买入信号
                             #    只在 take_profit_after 之后生效
                             #    老大 12/17 第六版：0.4元价差 → 改为跌幅 1%
                             #    实测（富联近一月）：1.0% → +8107 元；**0.5% → +8677 元（最优）**
                             #    关闭兜底 → +8257 元
                             #    生效时刻：13:00 +6577 → 13:30 +8017 → 14:00 +8677 → 14:30 +8827
                             #    （相对口径优势 = 跨价位通用，38元票与140元票可比）
    'take_profit_abs': 0.0,  # 旧口径：绝对价差（元）。0 = 关闭
    'quick_tp_px': 0,        # 🔴 已关闭（2026-12-18 13:19 老大指令「关闭吧」）
                             #    原为「卖出后跌幅≥N%无条件接回，不考虑时间」
                             #    关闭原因：提前接回常买在较高位，G3 口径净收益由 +6,306 降至 +3,455
                             #    保留代码开关（设 >0 即可开启），默认 0 = 不生效
    'quick_tp_map': {},      # 按标的覆盖 quick_tp_px（已清空，随 quick_tp 一并关闭）
    'need_dif_max4': False,  # 🔴 是否要求「DIF > 前4日最高」
                             #    实测定案：**False（去掉）**。这条是信号的主要卡点
                             #    （复星近一月 20 天里只有 3 天满足），
                             #    去掉后全池 8 只票全部改善：
                             #      保留 29 次 / 胜86.2% / +19922 元
                             #      去掉 77 次 / 胜84.4% / +50602 元
                             #    「近5日高位」已由 armed 阶段的 DIF>DEA>0 + DIF见顶 隐含保证
    'need_dif_p30': True,    # 🆕 DIF 分位过滤（老大 2026-12-18 要求）—— **已定案开启**
                             #    口径：对每个交易日 d，取「前4个交易日 + 当日截至当前bar」
                             #          的所有 **正 DIF** 值，升序排序后取**前30%**的门槛 p30。
                             #    判定：触发卖出时要求 当前 DIF > p30，否则不卖。
                             #    含义：DIF 必须处在近5日的高位区（前30%）才允许卖。
                             #    🔴 无未来数据：当日只用到当前 bar 为止的 DIF。
                             #    实测（11-05~12-18）：
                             #      全池8只  仅涨幅≤0.3%      49次 75.5% +29,764（强制18笔）
                             #      全池8只  仅p30             73次 61.6% −7,549（强制32笔）
                             #      全池8只  两者叠加           20次 80.0% +16,816（强制 5笔）← 定案
                             #      富联复星 两者叠加            6次 83.3%  +7,973（强制 1笔）
                             #    样本外（前段/后段均正，非过拟合）：
                             #      全池 前+8,192 后+8,624 ｜ 富联复星 前+3,205 后+4,769
                             #    分位阈值扫描（cut）全池：0.5→+32,100 ｜ 0.6→+17,258
                             #      ｜ **0.7→+16,816** ｜ 0.8→+10,803（0.7 为老大指定值，兼顾样本量）
    'take_profit_after': '14:00',  # 🔴 价差判断的最早生效时刻（老大：「两点之后判断价差」）
    'armed_invalidate_on_new_extreme': True,
                             # 🔴 2026-12-17 老大指出 bug：armed 标记在 M 创新极值后未作废
                             #    卖出侧：armed 后 M 涨破 armed 时的红柱峰值 → 动能重新扩张，
                             #            旧「已衰减」标记必须作废，重新等新的衰减
                             #    买入侧：armed 后 M 跌破 armed 时的绿柱谷底 → 下跌仍在继续，
                             #            旧「已见底」标记必须作废，重新等新的见底
                             #    实测影响：富联+复星近一月 18 笔中 4 笔在 armed 后 M 创新高
}


def _ema_run(arr):
    return v2._ema_run(arr)


def _buy_armed_valid(d, rows, dif, dea, M, idx, sell_k, upto_i, o):
    """卖出之后，判断第 upto_i 根时是否仍持有「有效的 M 见底 armed 标记」。

    严格复刻 build() 里的买入侧 armed 状态机（含 2026-12-17 新增的
    「M 创新低 → armed 作废」规则），避免 sim() 用事后扫描绕开作废逻辑。

    参数
      sell_k : 卖出根在 idx 内的序号
      upto_i : 判断根的**全局** bar 索引（= idx[upto_k]）
    返回 True 表示此刻 armed 有效，允许 DIF 止跌触发接回。
    """
    rmin, rminb = d['rmin'], d['rminb']
    # 全局索引 → 日内序号
    upto_k = None
    for kk, gi in enumerate(idx):
        if gi == upto_i:
            upto_k = kk
            break
    if upto_k is None:
        return False
    armed = None
    for k in range(sell_k + 1, upto_k + 1):
        i = idx[k]
        if armed is None:
            if M[i] < 0 and rminb[i] < i and M[i] > rmin[i] and M[i] > M[i - 1]:
                ok = True
                if o['buy_need_m_slowdown']:
                    if i - 1 >= 0:
                        cur = M[i] - M[i - 1]
                        prv = (M[i - 1] - M[i - 2]) if i >= 2 else None
                        if prv is not None and cur >= prv:
                            ok = False
                    else:
                        ok = False
                if ok:
                    armed = {'i': i, 'trough_M': rmin[i]}
        else:
            if i - armed['i'] > o['armed_max_bars']:
                armed = None
            elif o['armed_invalidate_on_new_extreme'] and M[i] < armed['trough_M']:
                armed = None
    return armed is not None


def build(code, period=5, opts=None):
    o = dict(DEF)
    if opts:
        o.update(opts)
    sb = o.get('sell_before_map', {}).get(code, o['sell_before'])
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]
    rmax, rmaxb, rmin, rminb = _ema_run(M)
    days = tb.split_days(rows)
    day_keys = sorted(days.keys())

    # DIF 当日内滚动峰值
    dmax, dmaxb = [0.0] * len(rows), [0] * len(rows)
    for d in day_keys:
        seg = days[d]
        mx, mb = None, seg[0]
        for i in seg:
            if mx is None or dif[i] > mx:
                mx, mb = dif[i], i
            dmax[i], dmaxb[i] = mx, mb

    prev4 = {}
    for di, d in enumerate(day_keys):
        if di == 0:
            continue
        lo = max(0, di - (o['lookback_days'] - 1))
        prev4[d] = [i for dd in day_keys[lo:di] for i in days[dd]]

    # 🆕 DIF 分位过滤（p30）预计算
    #   口径：对每个交易日 d，取「前4个交易日 + 当日截至当前bar」的所有 **正 DIF** 值，
    #        升序排序后取前 30% 的门槛值 p30（即 70 分位位置）。
    #        触发卖出时要求：当前 DIF > p30。
    #   🔴 无未来数据：当日只用到当前 bar 为止的 DIF，不含未来根。
    dif_p30 = {}          # (day, bar_index_in_day) -> p30 门槛
    if o.get('need_dif_p30', False):
        for di, d in enumerate(day_keys):
            seg = days[d]
            prev_idx = prev4.get(d, [])
            # 前4日的正 DIF（静态部分）
            prev_pos = sorted([dif[i] for i in prev_idx if dif[i] > 0])
            for k, i in enumerate(seg):
                # 当日截至当前 bar（含当前）的正 DIF
                today_pos = [dif[j] for j in seg[:k + 1] if dif[j] > 0]
                pool = prev_pos + today_pos
                if not pool:
                    dif_p30[(d, k)] = None
                    continue
                pool.sort()
                # 前30% 的门槛：取 70 分位位置（升序索引 = len*0.7）
                cut = max(0, min(len(pool) - 1, int(round(len(pool) * 0.7)) - 1))
                dif_p30[(d, k)] = pool[cut]

    # 🆕 M 分位过滤（p30）预计算 —— 对比组用
    #   口径：与 DIF 版完全对称，取「前4个交易日 + 当日截至当前bar」的所有 **正 M** 值，
    #        升序排序后取前 30% 的门槛（70 分位位置）。
    #   🔴 无未来数据：当日只用到当前 bar 为止的 M。
    m_p30 = {}            # (day, bar_index_in_day) -> p30 门槛
    if o.get('need_m_p30', False) or o.get('p30_source', 'dif') == 'M':
        for di, d in enumerate(day_keys):
            seg = days[d]
            prev_idx = prev4.get(d, [])
            prev_pos = sorted([M[i] for i in prev_idx if M[i] > 0])
            for k, i in enumerate(seg):
                today_pos = [M[j] for j in seg[:k + 1] if M[j] > 0]
                pool = prev_pos + today_pos
                if not pool:
                    m_p30[(d, k)] = None
                    continue
                pool.sort()
                cut = max(0, min(len(pool) - 1, int(round(len(pool) * 0.7)) - 1))
                m_p30[(d, k)] = pool[cut]

    signals = {}
    for di, d in enumerate(day_keys):
        idx = days[d]
        prev = prev4.get(d, [])
        if len(prev) < 20:
            continue
        max4_dif = max(dif[i] for i in prev)
        # 当日均价：🔴 只用于「底仓股数」估算，不再作为卖出信号门槛
        #   （原 need_hold_above 门槛已废除 —— 它用全日均价 = 未来函数）
        avg_price = sum(rows[i]['close'] for i in idx) / len(idx)

        # ---------- 卖出：级联 ----------
        sell = None
        armed_s = None          # (bar_index, dt, M, dif)
        # 🆕 对比组：M 一衰减立刻卖（不等 DIF 见顶）
        #   条件：M 已从红柱峰值回落（M[i] < rmax[i]）且 M 在收缩（M[i] < M[i-1]）
        #   同时要求 DIF>DEA>0（红柱区）
        for k, i in enumerate(idx):
            if rows[i]['dt'][11:] > sb:
                break
            if not o.get('sell_on_m_decay', False):
                break
            if not (dif[i] > dea[i] > 0 and rmaxb[i] < i
                    and M[i] < rmax[i] and M[i] < M[i - 1]):
                continue
            # 触发时刻的位置过滤
            if o.get('need_dif_max4', False) and dif[i] <= max4_dif:
                continue
            if o['need_hold_above']:
                _run_avg = sum(rows[j]['close'] for j in idx[:k + 1]) / (k + 1)
                if rows[i]['close'] <= _run_avg:
                    continue
            # p30 过滤：按 p30_source 决定用 DIF 还是 M 的门槛
            if o.get('p30_source', 'dif') == 'M':
                if o.get('need_m_p30', False):
                    _p30 = m_p30.get((d, k))
                    if _p30 is not None and M[i] <= _p30:
                        continue
            else:
                if o.get('need_dif_p30', False):
                    _p30 = dif_p30.get((d, k))
                    if _p30 is not None and dif[i] <= _p30:
                        continue
            sell = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                    'dif': dif[i], 'dea': dea[i], 'M': M[i],
                    'p30': (m_p30.get((d, k)) if o.get('p30_source', 'dif') == 'M'
                            else dif_p30.get((d, k))),
                    'p30_source': o.get('p30_source', 'dif'),
                    'armed_dt': rows[i]['dt'], 'armed_M': float(M[i]),
                    'armed_dif': float(dif[i]),
                    'wait_bars': 0,
                    'peak_M': rmax[i], 'peak_dt': rows[rmaxb[i]]['dt'],
                    'peak_dif': dmax[i], 'peak_dif_dt': rows[dmaxb[i]]['dt'],
                    'max4': max4_dif,
                    'mode': 'M衰减直卖'}
            break

        # ---------- 卖出：级联（DIF 两段式，默认路径）----------
        # 🔴 对比组 sell_on_m_decay=True 时**不走这条路径**（M 一衰减就卖，不等 DIF 见顶）
        if sell is None and not o.get('sell_on_m_decay', False):
            for k, i in enumerate(idx):
                if rows[i]['dt'][11:] > sb:
                    break
                # —— 阶段A：M 已触发（armed）——
                if armed_s is None:
                    if dif[i] > dea[i] > 0 and rmaxb[i] < i \
                            and M[i] < rmax[i] and M[i] < M[i - 1]:
                        armed_s = {'i': i, 'dt': rows[i]['dt'], 'M': M[i],
                                   'dif': dif[i], 'dea': dea[i],
                                   # 🔴 记录 armed 时的红柱峰值 —— 后续 M 涨破它则 armed 作废
                                   'peak_M': rmax[i], 'peak_M_bar': rmaxb[i]}
                else:
                    # armed 超时 → 重置
                    if i - armed_s['i'] > o['armed_max_bars']:
                        armed_s = None
                    # 死叉 → armed 失效
                    elif dif[i] < dea[i]:
                        armed_s = None
                    # 🔴 M 创新高（涨破 armed 时的红柱峰值）→ 动能重新扩张，armed 作废
                    elif o['armed_invalidate_on_new_extreme'] \
                            and M[i] > armed_s['peak_M']:
                        armed_s = None

                # —— 阶段B：DIF 触发 ——
                if armed_s is None:
                    continue
                if not (dmaxb[i] < i and (i - dmaxb[i]) <= o['max_gap']):
                    continue
                if dif[i] > dmax[i] or dif[i] > dif[i - 1]:
                    continue
                # trigger 时刻的位置过滤
                if o.get('need_dif_max4', False) and dif[i] <= max4_dif:
                    continue
                if o['need_hold_above']:
                    # 🔴 口径修正（2026-12-18）：原用全日均价（含未来数据）→ 改为至今均价
                    _run_avg = sum(rows[j]['close'] for j in idx[:k + 1]) / (k + 1)
                    if rows[i]['close'] <= _run_avg:
                        continue
                # 🔴 已删除：当日涨幅上限过滤（max_day_gain_pct）—— 老大 2026-12-18 指令删除
                # 🆕 DIF 分位过滤 p30：当前 DIF 必须 > 「前4日+今日至今」所有正DIF的前30%门槛
                #    含义：DIF 处于近5日的高位区（前30%）才允许卖 → 避免在低位区误卖
                if o.get('need_dif_p30', False):
                    _p30 = dif_p30.get((d, k))
                    if _p30 is not None and dif[i] <= _p30:
                        continue
                sell = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                        'dif': dif[i], 'dea': dea[i], 'M': M[i],
                        'p30': dif_p30.get((d, k)) if o.get('need_dif_p30', False) else None,
                        'armed_dt': armed_s['dt'], 'armed_M': armed_s['M'],
                        'armed_dif': armed_s['dif'],
                        'wait_bars': i - armed_s['i'],
                        'peak_M': rmax[i], 'peak_dt': rows[rmaxb[i]]['dt'],
                        'peak_dif': dmax[i], 'peak_dif_dt': rows[dmaxb[i]]['dt'],
                        'max4': max4_dif}
                break

        # ---------- 买入：级联 ----------
        buy = None
        armed_b = None
        for k, i in enumerate(idx):
            # —— 阶段A：M 见底（armed）——
            if armed_b is None:
                if M[i] < 0 and rminb[i] < i and M[i] > rmin[i] and M[i] > M[i - 1]:
                    ok = True
                    if o['buy_need_m_slowdown']:
                        # M 增幅在缩减：当前增速 < 前一根的增速
                        if i - 1 >= 0:
                            cur = M[i] - M[i - 1]
                            prv = (M[i - 1] - M[i - 2]) if i >= 2 else None
                            if prv is not None and cur >= prv:
                                ok = False
                        else:
                            ok = False
                    if ok:
                        armed_b = {'i': i, 'dt': rows[i]['dt'], 'M': M[i],
                                   'dif': dif[i], 'dea': dea[i],
                                   # 🔴 记录 armed 时的绿柱谷底 —— 后续 M 跌破它则 armed 作废
                                   'trough_M': rmin[i], 'trough_bar': rminb[i]}
            else:
                if i - armed_b['i'] > o['armed_max_bars']:
                    armed_b = None
                # 🔴 M 创新低（跌破 armed 时的绿柱谷底）→ 下跌仍在继续，armed 作废
                elif o['armed_invalidate_on_new_extreme'] \
                        and M[i] < armed_b['trough_M']:
                    armed_b = None
            # —— 阶段B：DIF 止跌 → 买入 ——
            if armed_b is None:
                continue
            if i == 0:
                continue
            if dif[i] < dif[i - 1]:
                continue      # DIF 仍在创新低 → 继续等
            # 🆕 第三组：DIF 与 M 同时回暖才接回
            #   现行口径只要 DIF 止跌即可；本开关追加 M 当下也在回升
            if o.get('buy_need_m_rising', False) and M[i] <= M[i - 1]:
                continue      # M 未同步回暖 → 继续等
            if o['min_drop_pct'] > 0 and sell is not None:
                pass
            buy = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                   'M': M[i], 'dif': dif[i], 'dea': dea[i],
                   'armed_dt': armed_b['dt'], 'trough_M': rmin[i],
                   'trough_dt': rows[rminb[i]]['dt'],
                   'wait_bars': i - armed_b['i']}
            break

        signals[d] = {'sell': sell, 'buy': buy, 'avg': avg_price,
                      'day_hi': max(rows[i]['high'] for i in idx),
                      'day_lo': min(rows[i]['low'] for i in idx),
                      'max4_dif': max4_dif}

    return {'rows': rows, 'dif': dif, 'dea': dea, 'M': M, 'bar': bar,
            'days': days, 'day_keys': day_keys, 'signals': signals,
            'rmax': rmax, 'rmaxb': rmaxb, 'rmin': rmin, 'rminb': rminb,
            'dmax': dmax, 'dmaxb': dmaxb}


def sim(code, capital=200000, opts=None, period=5, date_from=None, date_to=None):
    o = dict(DEF)
    if opts:
        o.update(opts)
    d = build(code, period, o)
    rows, dif, dea, M = d['rows'], d['dif'], d['dea'], d['M']
    days = d['days']
    out = []
    for day in d['day_keys']:
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        sig = d['signals'].get(day)
        if not sig or not sig['sell']:
            continue
        idx = days[day]
        s = sig['sell']
        if s['k'] + 1 >= len(idx):
            continue
        sell_i = idx[s['k'] + 1]
        sell_px = rows[sell_i]['open']
        avg = sig['avg']
        shares = int(o.get('fixed_shares', 0)) or tb.round_lot(capital / avg)
        if shares <= 0:
            continue

        buy = None
        forced = False
        buy_reason = ''
        for k in range(s['k'] + 1, len(idx)):
            i = idx[k]
            if rows[i]['dt'][11:] > '14:45':
                break
            if buy is not None:
                break
            # —— 🆕 无条件接回（老大 2026-12-18）：卖出后跌幅 ≥ quick_tp_px 立即接回 ——
            #    🔴 不考虑时间：卖出后任意 bar 都生效（不受 take_profit_after 的 14:00 限制）
            _qtp = o.get('quick_tp_map', {}).get(code, o.get('quick_tp_px', 0))
            if _qtp > 0:
                px = rows[i]['close']
                if (sell_px - px) / sell_px * 100 >= _qtp:
                    buy = i
                    buy_reason = 'QT(跌幅≥%.1f%%·无时限)' % _qtp
                    break
            # —— 兜底接回（优先级最高）：跌幅达标即接回，不等 MACD 买入信号 ——
            #    🔴 只在 take_profit_after 之后生效（老大 12/17 第五版：两点之后判断）
            #    🔴 第六版：判断口径从「绝对价差」改为「相对卖出价的跌幅百分比」
            if o['take_profit_px'] > 0 and rows[i]['dt'][11:] >= o['take_profit_after']:
                px = rows[i]['close']
                if (sell_px - px) / sell_px * 100 >= o['take_profit_px']:
                    buy = i
                    buy_reason = 'TP(跌幅≥%.1f%%)' % o['take_profit_px']
                    break
            # —— 兜底接回（旧口径：绝对价差 ≥ N 元）——
            if o['take_profit_abs'] > 0 and rows[i]['dt'][11:] >= o['take_profit_after']:
                px = rows[i]['close']
                if (sell_px - px) >= o['take_profit_abs']:
                    buy = i
                    buy_reason = 'TP(价差≥%.2f元)' % o['take_profit_abs']
                    break
            # —— 阶段B：DIF 止跌（且当日已 armed 过 M 见底）——
            #    🔴 2026-12-17 修正：原实现是「事后扫描当日是否出现过 M 见底」，
            #    完全绕过了 armed 作废逻辑 → M 创新低后仍会被误判为有效标记。
            #    改为严格按 build() 的级联规则重算：只有「当前仍有效的 armed_b」
            #    才允许触发接回。
            if i >= 1 and dif[i] >= dif[i - 1] \
                    and (not o.get('buy_need_m_rising', False) or M[i] > M[i - 1]):
                if _buy_armed_valid(d, rows, dif, dea, M, idx, s['k'], i, o):
                    if o['min_drop_pct'] <= 0 or \
                            (sell_px - rows[i]['close']) / sell_px * 100 >= o['min_drop_pct']:
                        buy = i
                        buy_reason = 'MACD(DIF止跌)'
                        break
        if buy is not None:
            bi = idx.index(buy)
            buy_px = rows[idx[bi + 1]]['open'] if bi + 1 < len(idx) else rows[buy]['close']
            buy_dt = rows[buy]['dt']
        else:
            forced = True
            tgt = [i for i in idx if rows[i]['dt'][11:] <= '14:45']
            buy_px = rows[tgt[-1]]['close'] if tgt else rows[idx[-1]]['close']
            buy_dt = '14:45(强制)'
            buy_reason = '强制'

        gross = (sell_px - buy_px) * shares
        net = gross - tb.cost_sell(sell_px * shares, code) - tb.cost_buy(buy_px * shares, code)
        out.append({'day': day, 'sell_dt': rows[sell_i]['dt'], 'sell_px': sell_px,
                    'buy_dt': buy_dt, 'buy_px': buy_px, 'shares': shares,
                    'gross': gross, 'net': net, 'forced': forced,
                    'day_hi': sig['day_hi'], 'day_lo': sig['day_lo'],
                    'armed_dt': s['armed_dt'], 'wait_bars': s['wait_bars'],
                    'buy_reason': buy_reason})
    return out


def report(name, res):
    if not res:
        print('%-44s 无交易' % name)
        return
    nets = [r['net'] for r in res]
    wins = [r for r in res if r['net'] > 0]
    forced = [r for r in res if r['forced']]
    fw = [r for r in forced if r['net'] < 0]
    waits = [r['wait_bars'] for r in res]
    print('%-44s %2d次 胜%2d(%4.1f%%) 合计%+8.0f 均值%+7.1f | 强制%2d(亏%2d) | armed→卖出中位%d根'
          % (name, len(res), len(wins), len(wins) / len(res) * 100,
             sum(nets), sum(nets) / len(res), len(forced), len(fw),
             sorted(waits)[len(waits) // 2] if waits else 0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--from', dest='date_from', default=None)
    ap.add_argument('--to', dest='date_to', default=None)
    a = ap.parse_args()

    if a.grid:
        print('=== %s · %d分钟 · v4 级联 参数网格 ===' % (a.code, a.period))
        variants = [
            ('V4 完整（买入需M增速缩减）', {}),
            ('买入不要求M增速缩减', {'buy_need_m_slowdown': False}),
            ('armed有效期 20根', {'armed_max_bars': 20}),
            ('armed有效期 60根', {'armed_max_bars': 60}),
            ('DIF见顶容忍 3根', {'max_gap': 3}),
            ('DIF见顶容忍 10根', {'max_gap': 10}),
            ('不限制13:30', {'sell_before': '15:00'}),
            ('去掉卖价>均价', {'need_hold_above': False}),
        ]
        for nm, op in variants:
            report(nm, sim(a.code, a.capital, op, a.period))
        return

    print('=== v4 级联 · %d分钟 · 底仓 %s 元 ===' % (a.period, format(a.capital, ',')))
    print('卖出：M衰减(armed) → DIF见顶(trigger) → 卖出｜≤13:30')
    print('买入：M见底(armed) → DIF止跌(trigger) → 接回｜14:45 强制接回')
    report('%s %s' % (NAMES.get(a.code, a.code), a.code),
           sim(a.code, a.capital, {}, a.period, a.date_from, a.date_to))


if __name__ == '__main__':
    main()
