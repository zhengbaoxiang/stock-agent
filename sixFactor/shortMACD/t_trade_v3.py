# -*- coding: utf-8 -*-
"""日内 T（先卖后买）v3 · 老大 12/17 第二版口述口径

**v3 相对 v2 的三处变化**
  ① 去掉 DIF 倍数门槛（v2 的 dif_ratio=1.1）→ 只要求 **DIF > 前 4 个交易日 DIF 最高值**
  ② 卖出信号增加两条动能条件（必须同时成立）：
       - **DIF 自己先增后平/减**（DIF 自身见顶，不再是 M 单方面收缩）
       - **M = DIF − DEA 先增后衰减**（原条件保留）
  ③ 增加**时间限制**：卖出信号必须在 **13:30 之前**（尾盘冲高不卖）

**v3 卖出条件全表（缺一不可）**
  1. DIF > DEA > 0                （多头区）
  2. DIF > 前 4 个交易日 DIF 最高值  （近 5 日最高点）
  3. DIF 先增后平/减              （DIF 自身动能衰竭）
  4. M 先增后衰减                 （柱体衰竭）
  5. 信号时刻 ≤ 13:30
  （另保留：卖价 > 当日均价，实测不加为由盈转亏）

**买入条件**（沿用 v2，未变）
  - 绿柱 M 处于深谷（|谷值| ≥ 近 5 日最大 |M| 的 deep_ratio）
  - 谷后最新一根 M 开始回升
  - 14:45 前未接回 → 按 14:45 收盘价强制买回（总股数不能变）
  - 执行价 = 信号根的下一根开盘价

用法：
  python t_trade_v3.py --code 601138 --capital 200000
  python t_trade_v3.py --code 601138 --grid
  python t_trade_v3.py --all --live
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

POOL = v2.POOL
NAMES = v2.NAMES

DEF = {
    'lookback_days': 5,
    'deep_ratio': 0.8,       # 绿谷深浅阈值
    'max_gap': 2,            # 峰值后第几根内触发
    'dif_gap': 6,            # DIF 见顶后允许几根内触发（实测定案）
    'm_gap': 6,              # M 见顶后允许几根内触发（实测定案）
    'need_hold_above': True, # 卖价 > 当日均价
    'sell_before': '13:30',  # 🔴 卖出信号最晚时间（尾盘不卖）
    'min_drop_pct': 0.0,
    'require_dif_top': True,  # DIF 自身必须先增后平/减
    'require_m_top': True,    # M 必须先增后衰减
}


def _run_extreme(arr):
    """连续同号段内的滚动极值（与 v2._ema_run 同语义，单独实现避免耦合）。"""
    return v2._ema_run(arr)


def build(code, period=5, opts=None):
    o = dict(DEF)
    if opts:
        o.update(opts)
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]
    rmax, rmaxb, rmin, rminb = _run_extreme(M)
    days = tb.split_days(rows)
    day_keys = sorted(days.keys())

    # DIF 当日内滚动峰值（不用连续同号段 —— DIF 在正区间一路走高时，
    # 同号段峰值会永远等于当前值，导致「DIF 见顶」永不成立）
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

    signals = {}
    for di, d in enumerate(day_keys):
        idx = days[d]
        prev = prev4.get(d, [])
        if len(prev) < 20:
            continue
        max4_dif = max(dif[i] for i in prev)
        avg_price = sum(rows[i]['close'] for i in idx) / len(idx)

        sell = None
        for k, i in enumerate(idx):
            if rows[i]['dt'][11:] > o['sell_before']:
                break
            # ① 多头区
            if not (dif[i] > dea[i] > 0):
                continue
            # ② DIF > 前4日最高
            if dif[i] <= max4_dif:
                continue
            # ③ DIF 自身先增后平/减（当日内峰值已过，且当前不再新高）
            if o['require_dif_top']:
                if not (dmaxb[i] < i and (i - dmaxb[i]) <= o['dif_gap']):
                    continue
                if dif[i] > dmax[i] or dif[i] > dif[i - 1]:
                    continue
            # ④ M 先增后衰减
            if o['require_m_top']:
                if not (rmaxb[i] < i and (i - rmaxb[i]) <= o['m_gap']):
                    continue
                if M[i] > rmax[i] or M[i] > M[i - 1]:
                    continue
            # ⑤ 卖价 > 当日均价
            if o['need_hold_above'] and rows[i]['close'] <= avg_price:
                continue
            sell = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                    'dif': dif[i], 'dea': dea[i], 'M': M[i],
                    'peak_M': rmax[i], 'peak_dt': rows[rmaxb[i]]['dt'],
                    'peak_dif': dmax[i], 'peak_dif_dt': rows[dmaxb[i]]['dt'],
                    'max4': max4_dif}
            break

        buy = None
        for k, i in enumerate(idx):
            if M[i] >= 0 or rminb[i] >= i or (i - rminb[i]) > o['max_gap']:
                continue
            if not (M[i] > rmin[i] and M[i] > M[i - 1]):
                continue
            dab = max(abs(M[x]) for x in prev + idx[:k + 1])
            if dab > 0 and abs(rmin[i]) / dab >= o['deep_ratio']:
                buy = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                       'M': M[i], 'trough_M': rmin[i], 'trough_dt': rows[rminb[i]]['dt'],
                       'depth': abs(rmin[i]) / dab}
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
        shares = tb.round_lot(capital / avg)
        if shares <= 0:
            continue

        buy = None
        forced = False
        for k in range(s['k'] + 1, len(idx)):
            i = idx[k]
            if rows[i]['dt'][11:] > '14:45':
                break
            if M[i] < 0 and d['rminb'][i] < i and (i - d['rminb'][i]) <= o['m_gap']:
                if M[i] > d['rmin'][i] and M[i] > M[i - 1]:
                    if o['min_drop_pct'] <= 0 or \
                            (sell_px - rows[i]['close']) / sell_px * 100 >= o['min_drop_pct']:
                        buy = i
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

        gross = (sell_px - buy_px) * shares
        net = gross - tb.cost_sell(sell_px * shares) - tb.cost_buy(buy_px * shares)
        out.append({'day': day, 'sell_dt': rows[sell_i]['dt'], 'sell_px': sell_px,
                    'buy_dt': buy_dt, 'buy_px': buy_px, 'shares': shares,
                    'gross': gross, 'net': net, 'forced': forced,
                    'day_hi': sig['day_hi'], 'day_lo': sig['day_lo'],
                    'sell_dif': s['dif'], 'sell_M': s['M']})
    return out


def realtime(code, capital=200000, period=5, opts=None):
    o = dict(DEF)
    if opts:
        o.update(opts)
    d = build(code, period, o)
    sig = d['signals'].get(d['day_keys'][-1], {})
    return {'code': code, 'name': NAMES.get(code, code),
            'date': d['day_keys'][-1], 'signals': sig, 'data': d, 'opts': o}


def report(name, res):
    if not res:
        print('%-46s 无交易' % name)
        return
    nets = [r['net'] for r in res]
    wins = [r for r in res if r['net'] > 0]
    forced = [r for r in res if r['forced']]
    fw = [r for r in forced if r['net'] < 0]
    print('%-46s %2d次 胜%2d(%4.1f%%) 合计%+8.0f 均值%+7.1f | 强制%2d(亏%2d) %+.0f'
          % (name, len(res), len(wins), len(wins) / len(res) * 100,
             sum(nets), sum(nets) / len(res), len(forced), len(fw),
             sum(r['net'] for r in forced)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--from', dest='date_from', default=None)
    ap.add_argument('--to', dest='date_to', default=None)
    a = ap.parse_args()

    if a.grid:
        print('=== %s · %d分钟 · v3 参数网格 ===' % (a.code, a.period))
        variants = [
            ('V3 完整口径', {}),
            ('去掉 DIF 自身见顶', {'require_dif_top': False}),
            ('去掉 M 衰减', {'require_m_top': False}),
            ('两条都去掉(=只留位置)', {'require_dif_top': False, 'require_m_top': False}),
            ('不限制13:30', {'sell_before': '15:00'}),
            ('限制13:00', {'sell_before': '13:00'}),
            ('限制14:00', {'sell_before': '14:00'}),
            ('去掉卖价>均价', {'need_hold_above': False}),
        ]
        for nm, op in variants:
            report(nm, sim(a.code, a.capital, op, a.period))
        return

    codes = POOL if a.all else [a.code]
    print('=== v3 · %d分钟 · 底仓 %s 元 ===' % (a.period, format(a.capital, ',')))
    print('卖出：DIF>DEA>0 + DIF>前4日最高 + DIF见顶 + M衰减 + ≤13:30 + 价>均价')
    for c in codes:
        report('%s %s' % (NAMES.get(c, c), c),
               sim(c, a.capital, {}, a.period, a.date_from, a.date_to))


if __name__ == '__main__':
    main()
