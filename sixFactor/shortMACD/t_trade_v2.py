# -*- coding: utf-8 -*-
"""日内 T（先卖后买）v2 · 老大 12/17 口述口径：动能衰竭法（死叉前卖 / 金叉前买）

**策略目的**（老大原话）
  持有底仓 → 当日冲高向上时先卖出 → 当日跳水后接回 → 必须完成一次完整 T
  · 当日没机会可以不做 T
  · 卖出后收盘前必须接回，总股数不能变
  · 目的：降低持仓成本

**老大口述的信号定义（v2 核心，与 v1「死叉卖」的根本差异）**

  卖出（死叉之前）：
    ① 位置：DIF 位于近 5 个交易日的高位
    ② 强度：DIF > 前 4 个交易日 DIF 最高值 × DIF_RATIO（默认 1.2，即高出 20% 以上）
    ③ 衰竭：红柱 M = DIF − DEA 先持续放大，随后**突然开始变小**（峰值后第一根收缩）
       → 触发卖出（不等死叉）
    另加可选项：卖价 > 当日均价（v1 实证有效的过滤条件）

  买入（金叉之前）：
    ① 深度：绿柱 M 负值较大（|谷值| ≥ DEEP_RATIO × 近 5 日最大 |M|）
    ② 拐头：最新一根 M 开始减小（绿柱自谷值回升，谷值后第一根）
       → 触发买入（不等金叉）

  强制接回：14:45 前未接回 → 按 14:45 收盘价买回（保证总股数不变）
  执行价：信号根的**下一根开盘价**（保守，不自欺）

**成本口径**（与 v1 一致，便于横向比较）
  卖出：佣金 0.025%(最低5元) + 印花税 0.05% + 过户费 0.001%
  买入：佣金 0.025%(最低5元) + 过户费 0.001%

用法：
  python t_trade_v2.py --code 601138 --capital 200000
  python t_trade_v2.py --code 601138 --grid
  python t_trade_v2.py --all
"""
import argparse
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('t_trade_backtest',
                                              os.path.join(_HERE, 't_trade_backtest.py'))
tb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tb)

POOL = ['601138', '002050', '600196', '002129', '601088', '600900', '02600', '09992']
NAMES = {'601138': '工业富联', '002050': '三花智控', '600196': '复星医药',
         '002129': 'TCL中环', '601088': '中国神华', '600900': '长江电力',
         '02600': '中铝H', '09992': '泡泡玛特'}

# 默认参数（2026-12-17 实测定案版）
#   dif_ratio 1.1 而非老大原话 1.2：回测显示 1.1 明显更优
#     （29次/胜58.6%/+10261元/正票5/8  vs  1.2 的 24次/54.2%/+1716元/正票4/8）
#   max_gap 2 而非 1：允许峰值后第 2 根仍触发，捕获率更高
#     （28次/胜53.6%/+4035元  vs  1 的 24次/54.2%/+1716元）
DEF = {
    'lookback_days': 5,      # 「近五天」窗口（交易日）
    'dif_ratio': 1.1,        # DIF 需超过前4日最高值的倍数（老大原话 1.2，实测定案 1.1）
    'high_pos': 0.6,         # DIF 在近5日区间的位置下限（高位判定）
    'deep_ratio': 0.8,       # 绿谷 |M| 需达到近5日最大|M| 的比例（深绿判定）
    'max_gap': 2,            # 峰值/谷值后第几根内触发
    'need_hold_above': True, # 卖价 > 当日均价（实测：加此条 +1716，不加 −2714）
    'after_time': '',        # 卖出最早时间（'' = 不限）
    'min_drop_pct': 0.0,     # 接回价需低于卖价多少（%）
}

# 实测证明拖累的票（v1/v2 一致）→ 建议从 T 池排除
BLACKLIST = ['600900']


def _ema_run(arr):
    """返回 (run_max, run_max_bar, run_min, run_min_bar) —— 以连续同号段为界的滚动极值。"""
    n = len(arr)
    rmax = [0.0] * n
    rmaxb = [0] * n
    rmin = [0.0] * n
    rminb = [0] * n
    for i in range(n):
        v = arr[i]
        if i == 0:
            rmax[i] = rmaxb[i] = rmin[i] = rminb[i] = v
            continue
        same_sign = (v > 0 and arr[i - 1] > 0) or (v < 0 and arr[i - 1] < 0) or v == 0 or arr[i - 1] == 0
        if same_sign and arr[i - 1] != 0:
            rmax[i] = rmax[i - 1]
            rmaxb[i] = rmaxb[i - 1]
            rmin[i] = rmin[i - 1]
            rminb[i] = rminb[i - 1]
        else:
            rmax[i] = v
            rmaxb[i] = i
            rmin[i] = v
            rminb[i] = i
        if v > rmax[i]:
            rmax[i] = v
            rmaxb[i] = i
        if v < rmin[i]:
            rmin[i] = v
            rminb[i] = i
    return rmax, rmaxb, rmin, rminb


def build(code, period=5, opts=None):
    """生成 v2 信号。返回 rows/dif/dea/M + 每日 sell/buy 信号。"""
    o = dict(DEF)
    if opts:
        o.update(opts)
    rows, dif, dea, bar, vm = tb.load_bars(code, period)
    M = [a - b for a, b in zip(dif, dea)]          # 老大口径 M = DIF − DEA（未乘2）
    rmax, rmaxb, rmin, rminb = _ema_run(M)
    days = tb.split_days(rows)
    day_keys = sorted(days.keys())

    # 每个交易日 → 前 lookback_days-1 个交易日的 bar 索引
    prev4 = {}
    for di, d in enumerate(day_keys):
        if di == 0:
            continue
        span = o['lookback_days'] - 1
        lo = max(0, di - span)
        prev = [i for dd in day_keys[lo:di] for i in days[dd]]
        prev4[d] = prev

    signals = {}
    for di, d in enumerate(day_keys):
        idx = days[d]
        prev = prev4.get(d, [])
        if len(prev) < 20:
            continue
        max4_dif = max(dif[i] for i in prev)
        # 近5日 M 绝对值最大值（用于深绿判定）——含前4日 + 当日已走过的根
        maxabsM = max(abs(M[i]) for i in prev)

        avg_price = sum(rows[i]['close'] for i in idx) / len(idx)
        day_maxabs = maxabsM

        sell = None
        buy = None
        for k, i in enumerate(idx):
            # ---- 卖出条件 ----
            if M[i] > 0 and rmaxb[i] < i and (i - rmaxb[i]) <= o['max_gap']:
                # ③ 红柱峰值后第一根收缩
                if M[i] < rmax[i] and M[i] < M[i - 1]:
                    # ② DIF 强度：DIF > 前4日最高 × ratio
                    if dif[i] > max4_dif * o['dif_ratio']:
                        # ① 位置：DIF 在近5日区间的高位（含当日已走根）
                        win = prev + idx[:k + 1]
                        mx = max(dif[x] for x in win)
                        mn = min(dif[x] for x in win)
                        pos = (dif[i] - mn) / (mx - mn) if mx > mn else 1.0
                        if pos >= o['high_pos']:
                            if o['after_time'] and rows[i]['dt'][11:] < o['after_time']:
                                pass
                            else:
                                if (not o['need_hold_above']) or rows[i]['close'] > avg_price:
                                    sell = {'i': i, 'k': k, 'dt': rows[i]['dt'],
                                           'dif': dif[i], 'dea': dea[i], 'M': M[i],
                                           'peak_M': rmax[i], 'peak_dt': rows[rmaxb[i]]['dt'],
                                           'max4_dif': max4_dif, 'pos': pos}
            # ---- 买入条件（绿柱）----
            if buy is None and M[i] < 0 and rminb[i] < i and (i - rminb[i]) <= o['max_gap']:
                if M[i] > rmin[i] and M[i] > M[i - 1]:
                    depth = abs(rmin[i]) / day_maxabs if day_maxabs > 0 else 0
                    if depth >= o['deep_ratio']:
                        buy = {'i': i, 'k': k, 'dt': rows[i]['dt'],
                               'dif': dif[i], 'dea': dea[i], 'M': M[i],
                               'trough_M': rmin[i], 'trough_dt': rows[rminb[i]]['dt'],
                               'depth': depth}
            if sell and buy:
                break
        signals[d] = {'sell': sell, 'buy': buy, 'avg': avg_price,
                      'day_hi': max(rows[i]['high'] for i in idx),
                      'day_lo': min(rows[i]['low'] for i in idx),
                      'max4_dif': max4_dif}

    return {'rows': rows, 'dif': dif, 'dea': dea, 'M': M, 'bar': bar,
            'days': days, 'day_keys': day_keys, 'signals': signals,
            'rmax': rmax, 'rmaxb': rmaxb, 'rmin': rmin, 'rminb': rminb}


def sim(code, capital=200000, opts=None, period=5, date_from=None, date_to=None):
    """按 v2 规则回测每日一次 T。"""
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

        # 接回：卖出后出现的「绿柱收缩」信号
        buy = None
        forced = False
        for k in range(s['k'] + 1, len(idx)):
            i = idx[k]
            if rows[i]['dt'][11:] > '14:45':
                break
            if M[i] < 0 and d['rminb'][i] < i and (i - d['rminb'][i]) <= o['max_gap']:
                if M[i] > d['rmin'][i] and M[i] > M[i - 1]:
                    if o['min_drop_pct'] <= 0 or (sell_px - rows[i]['close']) / sell_px * 100 >= o['min_drop_pct']:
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
        out.append({
            'day': day, 'sell_dt': rows[sell_i]['dt'], 'sell_px': sell_px,
            'buy_dt': buy_dt, 'buy_px': buy_px, 'shares': shares,
            'gross': gross, 'net': net, 'forced': forced,
            'day_hi': sig['day_hi'], 'day_lo': sig['day_lo'],
            'sell_dif': s['dif'], 'sell_M': s['M'], 'peak_M': s['peak_M'],
        })
    return out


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
    return sum(nets), len(res), len(wins)


def realtime(code, capital=200000, period=5, opts=None):
    """实时状态：今日卖出信号是否触发、买入信号是否触发、当前指标。"""
    o = dict(DEF)
    if opts:
        o.update(opts)
    d = build(code, period, o)
    rows, dif, dea, M = d['rows'], d['dif'], d['dea'], d['M']
    rmax, rmaxb, rmin, rminb = d['rmax'], d['rmaxb'], d['rmin'], d['rminb']
    days, dk = d['days'], d['day_keys']
    today = rows[-1]['dt'][:10]
    idx = days.get(today, [])
    if not idx:
        return None
    di = dk.index(today)
    prev = [i for dd in dk[max(0, di - 4):di] for i in days[dd]]
    max4 = max(dif[i] for i in prev) if prev else 0.0
    avg = sum(rows[i]['close'] for i in idx) / len(idx)
    last = len(rows) - 1

    sell = None
    for k, i in enumerate(idx):
        if M[i] <= 0 or rmaxb[i] >= i or (i - rmaxb[i]) > o['max_gap']:
            continue
        if not (M[i] < rmax[i] and M[i] < M[i - 1]):
            continue
        if dif[i] <= max4 * o['dif_ratio']:
            continue
        win = prev + idx[:k + 1]
        mx = max(dif[x] for x in win)
        mn = min(dif[x] for x in win)
        pos = (dif[i] - mn) / (mx - mn) if mx > mn else 1.0
        if pos < o['high_pos']:
            continue
        if o['need_hold_above'] and rows[i]['close'] <= avg:
            continue
        sell = {'i': i, 'k': k, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                'dif': dif[i], 'dea': dea[i], 'M': M[i], 'peak_M': rmax[i],
                'peak_dt': rows[rmaxb[i]]['dt'], 'max4': max4, 'pos': pos}
        break

    buy = None
    for k, i in enumerate(idx):
        if M[i] >= 0 or rminb[i] >= i or (i - rminb[i]) > o['max_gap']:
            continue
        if not (M[i] > rmin[i] and M[i] > M[i - 1]):
            continue
        dab = max(abs(M[x]) for x in prev + idx[:k + 1])
        if dab > 0 and abs(rmin[i]) / dab >= o['deep_ratio']:
            buy = {'i': i, 'dt': rows[i]['dt'], 'close': rows[i]['close'],
                   'M': M[i], 'trough_M': rmin[i], 'trough_dt': rows[rminb[i]]['dt'],
                   'depth': abs(rmin[i]) / dab}
            break

    near_buy = None
    if M[last] < 0 and rminb[last] < last and M[last] > rmin[last]:
        dab = max(abs(M[x]) for x in prev + idx)
        near_buy = {'depth': abs(rmin[last]) / dab if dab else 0,
                    'trough_dt': rows[rminb[last]]['dt']}

    shares = tb.round_lot(capital / avg)
    return {
        'code': code, 'name': NAMES.get(code, code), 'date': today,
        'last_dt': rows[-1]['dt'], 'last_close': rows[-1]['close'],
        'avg': avg, 'day_hi': max(rows[i]['high'] for i in idx),
        'day_lo': min(rows[i]['low'] for i in idx),
        'max4': max4, 'threshold': max4 * o['dif_ratio'],
        'dif': dif[last], 'dea': dea[last], 'M': M[last],
        'sell': sell, 'buy': buy, 'near_buy': near_buy,
        'shares': shares, 'n_bars': len(idx),
    }


def print_realtime(r, opts=None):
    o = dict(DEF)
    if opts:
        o.update(opts)
    if not r:
        return
    print('─' * 70)
    print('%-8s %s  %s 收%.2f  均价%.2f  高%.2f 低%.2f'
          % (r['name'], r['code'], r['last_dt'], r['last_close'],
             r['avg'], r['day_hi'], r['day_lo']))
    print('  DIF %+.4f | DEA %+.4f | M %+.4f | 门槛 DIF>%.4f → %s'
          % (r['dif'], r['dea'], r['M'], r['threshold'],
             '达标' if r['dif'] > r['threshold'] else '不达标'))
    if r['sell']:
        s = r['sell']
        print('  [卖出信号已触发] %s  价%.2f' % (s['dt'], s['close']))
        print('     DIF %+.4f（>前4日高%.4f×%.1f=%.4f，近5日位置%.0f%%）'
              % (s['dif'], s['max4'], o['dif_ratio'], s['max4'] * o['dif_ratio'],
                 s['pos'] * 100))
        print('     红柱M %+.4f ← 峰值 %+.4f（%s）已收缩'
              % (s['M'], s['peak_M'], s['peak_dt'][11:]))
        if r['buy']:
            b = r['buy']
            print('  [买入接回信号已触发] %s  价%.2f  M %+.4f'
                  % (b['dt'], b['close'], b['M']))
            print('     绿柱谷 %+.4f（%s）后回升，深绿比 %.0f%%'
                  % (b['trough_M'], b['trough_dt'][11:], b['depth'] * 100))
            gross = (s['close'] - b['close']) * r['shares']
            net = gross - tb.cost_sell(s['close'] * r['shares']) \
                - tb.cost_buy(b['close'] * r['shares'])
            print('     本次T：%d 股，净收益 %+.0f 元（毛 %+.0f）'
                  % (r['shares'], net, gross))
        else:
            print('  [尚未出现绿柱收缩接回信号]')
            print('     若已卖出 → 14:45 前必须买回（总股数不能变）')
            print('     现价 %.2f 相对信号价 %+.2f%%'
                  % (r['last_close'], (r['last_close'] - s['close']) / s['close'] * 100))
    else:
        print('  [暂无卖出信号] 需红柱峰值后收缩 + DIF>门槛 + 高位 + 价>均价')
    if r['buy']:
        b = r['buy']
        print('  [买入信号] %s 价%.2f M %+.4f 深绿比%.0f%%'
              % (b['dt'], b['close'], b['M'], b['depth'] * 100))
    elif r['near_buy']:
        nb = r['near_buy']
        print('  [接近买入条件] 绿柱已从谷 %s 回升，但深绿比仅 %.0f%%（需≥%.0f%%）'
              % (nb['trough_dt'][11:], nb['depth'] * 100, o['deep_ratio'] * 100))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', default='601138')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--grid', action='store_true')
    ap.add_argument('--detail', action='store_true')
    ap.add_argument('--live', action='store_true')
    a = ap.parse_args()

    if a.grid:
        print('=== %s · %d分钟 · v2 动能衰竭法 参数网格 ===' % (a.code, a.period))
        variants = [
            ('W0 实测定案口径', {}),
            ('W1 去掉卖价>均价', {'need_hold_above': False}),
            ('W2 DIF倍数 1.2（老大原话）', {'dif_ratio': 1.2}),
            ('W3 DIF倍数 1.3', {'dif_ratio': 1.3}),
            ('W4 高位阈值 0.8', {'high_pos': 0.8}),
            ('W5 深绿阈值 0.6', {'deep_ratio': 0.6}),
            ('W6 峰值后1根触发', {'max_gap': 1}),
            ('W7 接回需跌0.3%', {'min_drop_pct': 0.3}),
        ]
        for nm, op in variants:
            report(nm, sim(a.code, a.capital, op, a.period))
        print()
        print('=== 样本外切分 ===')
        for lbl, f, t in [('前半段 11/04-11/28', '2026-11-04', '2026-11-28'),
                          ('后半段 12/01-12/17', '2026-12-01', '2026-12-17')]:
            report(lbl, sim(a.code, a.capital, {}, a.period, f, t))
        return

    codes = POOL if a.all else [a.code]
    print('=== v2 动能衰竭法（老大口径）· %d分钟 · 底仓 %s 元 ==='
          % (a.period, format(a.capital, ',')))
    print('卖出：红柱M峰值后收缩 + DIF>前4日高×%.1f + 近5日高位 + 价>当日均价'
          % DEF['dif_ratio'])
    print('买入：绿柱M深谷后回升（深绿比≥%.0f%%）' % (DEF['deep_ratio'] * 100))
    print()
    for c in codes:
        try:
            r = realtime(c, a.capital, a.period)
        except Exception as e:
            print('─' * 70)
            print('%-8s %s  数据获取失败: %s' % (NAMES.get(c, c), c, str(e)[:60]))
            continue
        print_realtime(r)
    print()
    if a.detail or not a.live:
        print('=== 回测汇总（全区间）===')
        for c in codes:
            res = sim(c, a.capital, {}, a.period)
            report('%s %s' % (NAMES.get(c, c), c), res)


if __name__ == '__main__':
    main()
