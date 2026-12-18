# -*- coding: utf-8 -*-
"""日内 T（先卖后买）实时信号 · 5 分钟 MACD 口径（2026-12-17 新建 · 老大定案版）

**策略目的**（老大原话）：
  持有底仓 → 当日冲高向上时**先卖出** → 当日跳水后**接回** → 必须完成一次完整 T
  · 当日没机会可以不做 T
  · 卖出后收盘前必须接回，**总股数不能变**
  · 目的：降低持仓成本

**经回测定案的规则**（2026-11-04 ~ 12-17，8 只票 × 5/15 分钟，201 次交易）
  ① **卖出触发**：5 分钟 MACD **死叉**，且**卖价 > 当日均价** ← 最关键的一条
     （裸信号 57% 胜率/亏 6230 元 → 加此条 70% 胜率/赚 33306 元）
     保留组卖价相对当日均价 +1.09%，筛掉组 −1.54%（差 2.63 个百分点）
  ② **接回触发**：卖出后出现 5 分钟 MACD **金叉**
  ③ **强制接回**：14:45 前未接回 → 按 14:45 收盘价买回（保证总股数不变）
  ④ **执行价**：信号根的**下一根开盘价**（保守，不用当根收盘价自欺）

**关键铁律**
  · 卖出后当日**必须接回**，宁可亏损也要恢复股数（否则变成追跌/减仓）
  · 接回是"认输离场"，所以**接回越早越好**——10 分钟就金叉接回是典型亏损单
  · 裸信号在 16 个"票×周期"组合里只有 3 个为正 → **必须加过滤条件**
  · 本脚本只出**信号**，不给点位预测、不给仓位建议

用法：
  python t_trade_signal.py --code 601138
  python t_trade_signal.py --code 601138 --capital 200000
  python t_trade_signal.py --all
"""
import argparse
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
for _m in ('min_macd', 't_trade_backtest'):
    _spec = importlib.util.spec_from_file_location(_m, os.path.join(_HERE, _m + '.py'))
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    globals()[_m] = _mod

POOL = ['601138', '002050', '600196', '002129', '601088', '600900', '02600', '09992']
NAMES = {'601138': '工业富联', '002050': '三花智控', '600196': '复星医药',
         '002129': 'TCL中环', '601088': '中国神华', '600900': '长江电力',
         '02600': '中铝H', '09992': '泡泡玛特'}


def analyze(code, capital=200000, period=5):
    rows, dif, dea, bar, vm = t_trade_backtest.load_bars(code, period)
    days = t_trade_backtest.split_days(rows)
    today = rows[-1]['dt'][:10]
    idx = days.get(today, [])
    if not idx:
        return None

    avg = sum(rows[x]['close'] for x in idx) / len(idx)
    day_hi = max(rows[x]['high'] for x in idx)
    day_lo = min(rows[x]['low'] for x in idx)
    last = rows[-1]
    last_i = len(rows) - 1

    # 找今日卖出信号（死叉 + 卖价>均价 + 次根开盘存在）
    sell = None
    for k in range(1, len(idx)):
        i, j = idx[k], idx[k - 1]
        if not (dif[j] >= dea[j] and dif[i] < dea[i]):
            continue
        if k + 1 >= len(idx):
            break
        sp = rows[idx[k + 1]]['open']
        if sp <= avg:
            continue
        sell = {'dt': rows[idx[k + 1]]['dt'], 'px': sp, 'k': k, 'i': i}
        break

    # 是否已接回
    bought = None
    if sell:
        for k in range(sell['k'] + 1, len(idx)):
            i, j = idx[k], idx[k - 1]
            if rows[i]['dt'][11:] > '14:45':
                break
            if dif[j] <= dea[j] and dif[i] > dea[i]:
                bought = {'dt': rows[i]['dt'], 'px': rows[i]['close'], 'k': k}
                break

    # 当前 MACD 状态
    cur = {'dif': dif[last_i], 'dea': dea[last_i], 'bar': bar[last_i],
           'cross_state': '金叉上方' if dif[last_i] > dea[last_i] else '死叉下方',
           'bar_shrinking': abs(bar[last_i]) < abs(bar[last_i - 1]) if last_i > 0 else None,
           'vol': last['vol'], 'vol_ma12': vm[last_i],
           'vol_ok': last['vol'] >= vm[last_i]}

    shares = t_trade_backtest.round_lot(capital / avg)
    profit = None
    if sell and bought:
        gross = (sell['px'] - bought['px']) * shares
        net = gross - t_trade_backtest.cost_sell(sell['px'] * shares) \
            - t_trade_backtest.cost_buy(bought['px'] * shares)
        profit = {'gross': gross, 'net': net}

    return {
        'code': code, 'name': NAMES.get(code, code), 'date': today,
        'last_dt': last['dt'], 'last_close': last['close'],
        'avg': avg, 'day_hi': day_hi, 'day_lo': day_lo,
        'sell': sell, 'bought': bought, 'cur': cur, 'shares': shares,
        'profit': profit, 'n_bars': len(idx),
    }


def print_one(r, capital):
    if not r:
        return
    print('─' * 66)
    print('%-8s %s  %s 收%.2f  均价%.2f  高%.2f 低%.2f'
          % (r['name'], r['code'], r['last_dt'], r['last_close'],
             r['avg'], r['day_hi'], r['day_lo']))
    c = r['cur']
    vtag = '放量✓' if c['vol_ok'] else '缩量✗'
    print('  MACD: DIF%+.3f DEA%+.3f 柱%+.3f  %s  量%.0f/MA12 %.0f %s'
          % (c['dif'], c['dea'], c['bar'], c['cross_state'],
             c['vol'], c['vol_ma12'], vtag))
    if r['sell']:
        s = r['sell']
        print('  📤 卖出信号已触发: %s 价 %.2f（高于当日均价 %+.2f%%）'
              % (s['dt'], s['px'], (s['px'] - r['avg']) / r['avg'] * 100))
        if r['bought']:
            b = r['bought']
            p = r['profit']
            print('  📥 已接回: %s 价 %.2f → 本次 T 净收益 %+.0f 元（毛 %+.0f）'
                  % (b['dt'], b['px'], p['net'], p['gross']))
            print('     ✅ 当日 T 已完成，总股数不变（%d 股）' % r['shares'])
        else:
            print('  ⚠️ 尚未接回 → 必须在 14:45 前买回（否则总股数改变）')
            print('     现价 %.2f 相对卖价 %+.2f%%'
                  % (r['last_close'], (r['last_close'] - r['sell']['px']) / r['sell']['px'] * 100))
    else:
        print('  ⏳ 暂无卖出信号（需 5分钟死叉 且 卖价>当日均价 %.2f）' % r['avg'])
    print('  参考: 上方 %.2f(今日高) ｜ 下方 %.2f(今日低) %.2f(均价)'
          % (r['day_hi'], r['day_lo'], r['avg']))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    a = ap.parse_args()

    codes = POOL if a.all else [a.code]
    print('=== 日内T 实时信号 · %d分钟 MACD · 底仓 %s 元 ==='
          % (a.period, format(a.capital, ',')))
    print('规则：死叉且卖价>当日均价 → 卖出；金叉 → 接回；14:45 前必须接回')
    for c in codes:
        r = analyze(c, a.capital, a.period)
        print_one(r, a.capital)


if __name__ == '__main__':
    main()
