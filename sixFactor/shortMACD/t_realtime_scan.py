# -*- coding: utf-8 -*-
"""
日内 T · 实时卖点扫描器（v4 级联口径）

**用途**：盘中每分钟跑一次，拉最新 5 分钟 K 线，按 v4 策略（armed 级联）
实时判断「现在是否触发卖出信号」，把卖点标注出来。

**为什么不能用回测脚本直接跑**
  ① 回测用磁盘缓存（TTL 300s）→ 盘中拿到的是 5 分钟前的旧数据
  ② 回测是「扫一整天找第一个信号」→ 盘中要的是「此刻处于什么状态」
  ③ 回测不跟踪 armed 的实时生命周期（armed 建立 / 作废 / 重建）

**信号口径（与 t_trade_v4.py 完全一致）**
  卖出 armed  : DIF>DEA>0 且 M 在红柱峰后已开始衰减（M<峰值 且 M<前1根）
  卖出 trigger: armed 有效 + DIF 已见顶且不再创新高 + 卖价>当日均价 + 时刻≤13:30
  armed 作废  : 超时(40根) / 死叉 / 🔴 M 创新高（涨破 armed 时的红柱峰值）

用法:
  python t_realtime_scan.py                    # 扫默认 4 只
  python t_realtime_scan.py --codes 601138,002050
  python t_realtime_scan.py --all              # 扫全池 8 只
  python t_realtime_scan.py --watch            # 常驻，每 60 秒循环
  python t_realtime_scan.py --watch --interval 30
"""
import argparse
import datetime
import importlib.util
import json
import os
import signal
import sys
import time

# 🔴 常驻模式必须行缓冲，否则 stdout 被缓冲导致日志/监控看不到实时输出
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# 🔴 2026-12-17 实测：后台常驻进程会收到控制台 CTRL_CLOSE_EVENT，
#    默认触发 KeyboardInterrupt 导致进程退出（stdout 出现「Ctrl+C 退出」）。
#    对策：忽略 SIGINT / SIGBREAK，让进程只被显式 taskkill 才结束。
try:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
except Exception:
    pass
try:
    signal.signal(signal.SIGBREAK, signal.SIG_IGN)
except Exception:
    pass

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    p = os.path.join(_HERE, name + '.py')
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mm = _load('min_macd')
tb = _load('t_trade_backtest')
v4 = _load('t_trade_v4')

NAMES = v4.NAMES
DEF_CODES = ['601138', '002050', '002129', '09992']   # 富联/三花/中环/泡泡
ALL_CODES = v4.POOL


def now_str():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def in_trade_session():
    """A 股 09:30-11:30 / 13:00-15:00；港股 09:30-12:00 / 13:00-16:00。
    返回 (是否交易时段, 时段描述)"""
    t = datetime.datetime.now().time()
    for a, b, desc in [(9*60+30, 11*60+30, '上午 A 股段'),
                       (13*60, 15*60, '下午 A 股段'),
                       (9*60+30, 12*60, '上午港股段'),
                       (13*60, 16*60, '下午港股段')]:
        if a <= t.hour*60+t.minute <= b:
            return True, desc
    return False, '非交易时段'


def fetch_fresh(code, period=5):
    """🔴 绕过磁盘缓存拉最新分钟 K 线（TTL=0）。"""
    rows = mm.fetch_minutes(code, period, cache_ttl=0)
    return rows


def ema(values, n):
    k = 2.0 / (n + 1)
    out = []
    prev = None
    for x in values:
        if prev is None:
            out.append(x)
            prev = x
        else:
            prev = x * k + prev * (1 - k)
            out.append(prev)
    return out


def run_extreme(arr):
    """连续同号段滚动极值 = (run_max, run_max_bar, run_min, run_min_bar)"""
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
        same = ((v > 0 and arr[i-1] > 0) or (v < 0 and arr[i-1] < 0)
                or v == 0 or arr[i-1] == 0)
        if same and arr[i-1] != 0:
            rmax[i] = rmax[i-1]
            rmaxb[i] = rmaxb[i-1]
            rmin[i] = rmin[i-1]
            rminb[i] = rminb[i-1]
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


def analyze(code, capital=200000, period=5, opts=None):
    """实时分析单只票当前状态。返回 dict。"""
    o = dict(v4.DEF)
    if opts:
        o.update(opts)
    rows = fetch_fresh(code, period)
    if not rows:
        return {'code': code, 'error': '取数失败'}

    closes = [r['close'] for r in rows]
    # 🔴 标准 MACD(12,26,9)：DIF = EMA12 − EMA26，DEA = EMA9(DIF)
    ef = ema(closes, 12)
    es = ema(closes, 26)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema(dif, 9)
    M = [a - b for a, b in zip(dif, dea)]
    rmax, rmaxb, rmin, rminb = run_extreme(M)

    # 当日 DIF 滚动峰值（v4 的 dmax/dmaxb 口径）
    days = tb.split_days(rows)
    day_keys = sorted(days.keys())
    today = day_keys[-1]
    idx = days[today]
    n = len(rows)
    dmax = [0.0] * n
    dmaxb = [0] * n
    # 🔴 照抄 v4.build 的实现：用 mx is None 判起点，
    #    DIF 创新高时 dmaxb 必须同步更新（否则 dmaxb 永远停在首根）
    mx, mb = None, idx[0]
    for i in idx:
        if mx is None or dif[i] > mx:
            mx, mb = dif[i], i
        dmax[i], dmaxb[i] = mx, mb

    di = day_keys.index(today)
    prev = [i for dd in day_keys[max(0, di-4):di] for i in days[dd]]
    max4_dif = max((dif[i] for i in prev), default=0.0)
    avg_price = sum(rows[i]['close'] for i in idx) / len(idx)

    # —— 重放当日 armed 状态机，得到「此刻」的 armed 状态 ——
    armed = None
    armed_log = []
    signal = None
    for k, i in enumerate(idx):
        t = rows[i]['dt'][11:]
        if armed is None:
            if dif[i] > dea[i] > 0 and rmaxb[i] < i \
                    and M[i] < rmax[i] and M[i] < M[i-1]:
                armed = {'i': i, 'dt': rows[i]['dt'], 'M': M[i],
                         'dif': dif[i], 'dea': dea[i], 'peak_M': rmax[i]}
                armed_log.append(('建立', rows[i]['dt'], M[i], rmax[i]))
        else:
            if i - armed['i'] > o['armed_max_bars']:
                armed_log.append(('超时作废', rows[i]['dt'], M[i], armed['peak_M']))
                armed = None
            elif dif[i] < dea[i]:
                armed_log.append(('死叉作废', rows[i]['dt'], M[i], armed['peak_M']))
                armed = None
            elif o['armed_invalidate_on_new_extreme'] and M[i] > armed['peak_M']:
                armed_log.append(('M创新高作废', rows[i]['dt'], M[i], armed['peak_M']))
                armed = None

        # —— trigger 判定（与 v4 build() 一致）——
        if armed is None:
            continue
        if not (dmaxb[i] < i and (i - dmaxb[i]) <= o['max_gap']):
            continue
        if dif[i] > dmax[i] or dif[i] > dif[i-1]:
            continue
        if o.get('need_dif_max4', False) and dif[i] <= max4_dif:
            continue
        if o['need_hold_above']:
            # 🔴 口径修正（2026-12-18）：原用全日均价（含未来数据，实盘拿不到）
            #    改为「截至当前根的当日均价」—— 实盘实时可算
            _run_avg = sum(rows[j]['close'] for j in idx[:k + 1]) / (k + 1)
            if rows[i]['close'] <= _run_avg:
                continue
        if t > o['sell_before']:
            continue
        signal = {
            'dt': rows[i]['dt'], 'close': rows[i]['close'],
            'dif': dif[i], 'dea': dea[i], 'M': M[i],
            'armed_dt': armed['dt'], 'armed_M': armed['M'],
            'wait_bars': i - armed['i'],
            'peak_M': rmax[i], 'peak_dt': rows[rmaxb[i]]['dt'],
            'peak_dif': dmax[i], 'peak_dif_dt': rows[dmaxb[i]]['dt'],
        }
        break

    last = idx[-1]
    cur = {
        'dt': rows[last]['dt'], 'close': rows[last]['close'],
        'high': rows[last]['high'], 'low': rows[last]['low'],
        'dif': dif[last], 'dea': dea[last], 'M': M[last],
        'rmax': rmax[last], 'rmin': rmin[last],
    }
    # 当前是否已处于「卖出条件齐备但因时段被拦」
    blocked_by_time = False
    if armed is not None and signal is None:
        _run_avg_last = sum(rows[j]['close'] for j in idx) / len(idx)
        if (dmaxb[last] < last and (last - dmaxb[last]) <= o['max_gap']
                and dif[last] <= dmax[last] and dif[last] <= dif[last-1]
                and rows[last]['close'] > _run_avg_last
                and rows[last]['dt'][11:] > o['sell_before']):
            blocked_by_time = True

    return {
        'code': code, 'name': NAMES.get(code, code),
        'today': today, 'bars_today': len(idx),
        'total_bars': len(rows),
        'last_dt': rows[last]['dt'],
        'price': rows[last]['close'],
        'day_high': max(rows[i]['high'] for i in idx),
        'day_low': min(rows[i]['low'] for i in idx),
        'avg': avg_price,
        'dif': dif[last], 'dea': dea[last], 'M': M[last],
        'rmax': rmax[last], 'rmin': rmin[last],
        'dmax': dmax[last], 'dmaxb_dt': rows[dmaxb[last]]['dt'][11:],
        'max4_dif': max4_dif,
        'armed_active': armed is not None,
        'armed_dt': armed['dt'] if armed else None,
        'armed_M': armed['M'] if armed else None,
        'armed_peak_M': armed['peak_M'] if armed else None,
        'armed_wait': (last - armed['i']) if armed else None,
        'armed_log': armed_log[-6:],
        'signal': signal,
        'blocked_by_time': blocked_by_time,
        'sell_before': o['sell_before'],
    }


def fmt(a, code=None):
    """单只票的一行输出。"""
    if a.get('error'):
        return '%-8s %s 取数失败: %s' % (NAMES.get(code, code), now_str(), a['error'])
    L = []
    L.append('%-8s %s | 价 %.2f (H%.2f/L%.2f 均价%.2f) | DIF%+.4f DEA%+.4f M%+.4f | 峰值M%+.4f'%(
        a['name'], a['last_dt'][11:], a['price'], a['day_high'], a['day_low'],
        a['avg'], a['dif'], a['dea'], a['M'], a['rmax']))
    if a['signal']:
        s = a['signal']
        L.append('   🔴 卖出信号已触发 @%s 价%.2f | armed %s (M%+.4f) 等待%d根 | DIF峰%+.4f@%s'%(
            s['dt'][11:], s['close'], s['armed_dt'][11:], s['armed_M'],
            s['wait_bars'], s['peak_dif'], s['peak_dif_dt'][11:]))
    elif a['armed_active']:
        L.append('   🟡 armed 有效(等待DIF见顶) armed=%s M%+.4f 峰值M%+.4f 已等%d根 | 卖出截止 %s'%(
            a['armed_dt'][11:], a['armed_M'], a['armed_peak_M'], a['armed_wait'],
            a['sell_before']))
    else:
        L.append('   ⚪ 无 armed（等待 M 衰减触发）| 卖出截止 %s'%a['sell_before'])
    if a.get('blocked_by_time'):
        L.append('   🟠 条件已齐但已过 %s 时限（尾盘冲高不卖）'%a['sell_before'])
    if a['armed_log']:
        L.append('   armed 轨迹: ' + ' → '.join(
            '%s@%s' % (t[0], t[1][11:]) for t in a['armed_log']))
    return '\n'.join(L)


def scan(codes, capital=200000, period=5, opts=None, verbose=True, log_dir=None,
         parallel=True):
    """并发扫描多只票（单只 12 秒 → 4 只并发约 12 秒，而非 48 秒）。"""
    out = []
    if parallel and len(codes) > 1:
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(max_workers=min(len(codes), 8)) as ex:
            futs = {}
            for c in codes:
                futs[ex.submit(analyze, c, capital, period, opts)] = c
            for fut in futs:
                c = futs[fut]
                try:
                    out.append(fut.result())
                except Exception as e:
                    out.append({'code': c, 'name': NAMES.get(c, c),
                                'error': str(e)[:90]})
        # 保持与 codes 同序
        order = {c: i for i, c in enumerate(codes)}
        out.sort(key=lambda r: order.get(r['code'], 999))
    else:
        for c in codes:
            try:
                a = analyze(c, capital, period, opts)
            except Exception as e:
                a = {'code': c, 'name': NAMES.get(c, c), 'error': str(e)[:90]}
            out.append(a)
    if verbose:
        for r in out:
            print(fmt(r, r['code']))
    # —— 追加写日志（供计划任务/守护任务读取）——
    if log_dir:
        try:
            os.makedirs(log_dir, exist_ok=True)
            today = datetime.date.today().isoformat()
            log_file = os.path.join(log_dir, 'T扫描日志-%s.txt' % today)
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write('\n[%s] %s\n' % (now_str(), '单次扫描'))
                for r in out:
                    f.write(fmt(r, r['code']) + '\n')
                    f.write('-' * 90 + '\n')
        except Exception:
            pass
    return out


def watch(codes, capital=200000, period=5, interval=60, opts=None,
          log_dir=None, out_dir=None):
    """常驻模式：每 interval 秒扫描一轮。

    每轮写入日志文件（追加），信号变化时额外写入提醒文件 + 控制台高亮。
    """
    log_dir = log_dir or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '_realtime')
    out_dir = out_dir or log_dir
    os.makedirs(log_dir, exist_ok=True)
    today = datetime.date.today().isoformat()
    log_file = os.path.join(log_dir, 'T扫描日志-%s.txt' % today)
    alert_file = os.path.join(log_dir, '卖出信号提醒.txt')

    print('🔴 实时扫描启动 · 每 %d 秒一轮 · 票: %s' % (interval, ','.join(codes)))
    print('日志: %s' % log_file)
    print('提醒: %s' % alert_file)
    print('Ctrl+C 退出\n')

    last_sig = {}
    while True:
        ts = now_str()
        try:
            ok, desc = in_trade_session()
            res = []
            for c in codes:
                try:
                    res.append(analyze(c, capital, period, opts))
                except Exception as e:
                    res.append({'code': c, 'name': NAMES.get(c, c),
                                'error': str(e)[:90]})
            # —— 写日志 ——
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write('\n[%s] %s\n' % (ts, desc))
                for r in res:
                    f.write(fmt(r, r['code']) + '\n')
                    f.write('-' * 90 + '\n')
            # —— 信号变化提醒 ——
            for r in res:
                if r.get('error'):
                    continue
                sig = r.get('signal')
                key = r['code']
                cur = sig['dt'] if sig else None
                if cur and last_sig.get(key) != cur:
                    msg = ('[%s] 🔴 %s(%s) 卖出信号 @%s 价%.2f | armed %s 等%d根 | DIF峰%+.4f@%s'
                           % (ts, r['name'], r['code'], sig['dt'][11:], sig['close'],
                              sig['armed_dt'][11:], sig['wait_bars'],
                              sig['peak_dif'], sig['peak_dif_dt'][11:]))
                    print('\n' + msg + '\n')
                    with open(alert_file, 'a', encoding='utf-8') as f:
                        f.write(msg + '\n')
                elif not cur and last_sig.get(key):
                    msg = ('[%s] ⚪ %s(%s) 信号已消失（armed 作废/超时）'
                           % (ts, r['name'], r['code']))
                    print('\n' + msg + '\n')
                    with open(alert_file, 'a', encoding='utf-8') as f:
                        f.write(msg + '\n')
                last_sig[key] = cur
            # —— 状态快照（给 automation 读取）——
            snap = os.path.join(out_dir, 'T实时状态-%s.json' % today)
            with open(snap, 'w', encoding='utf-8') as f:
                json.dump({'ts': ts, 'session': desc,
                           'stocks': res}, f, ensure_ascii=False, indent=1)
        except KeyboardInterrupt:
            print('\n已退出')
            break
        except Exception as e:
            print('轮询异常: %s' % str(e)[:120])
        time.sleep(interval)


def session_loop(codes, capital=200000, period=5, interval=60, opts=None,
                 log_dir=None, max_minutes=75):
    """单次启动 → 循环跑完整个交易时段（不依赖常驻进程存活）。

    🔴 沙箱/会话环境会周期性回收后台进程（实测 3~4 轮后被杀），
    所以真正的分钟级执行者 = 「定时任务触发一次 → 本函数内部循环 N 轮」。
    A 股时段 09:30-11:30 + 13:00-15:00 共 4 小时 → 75 分钟循环即可覆盖。
    每轮结束写日志 + 状态 JSON，信号变化写提醒文件。
    """
    log_dir = log_dir or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '_realtime')
    os.makedirs(log_dir, exist_ok=True)
    today = datetime.date.today().isoformat()
    log_file = os.path.join(log_dir, 'T扫描日志-%s.txt' % today)
    alert_file = os.path.join(log_dir, '卖出信号提醒.txt')
    snap_file = os.path.join(log_dir, 'T实时状态-%s.json' % today)

    last_sig = {}
    t_end = time.time() + max_minutes * 60
    rnd = 0
    print('🔴 时段循环启动 · 每 %d 秒一轮 · 最多 %d 分钟 · 票: %s'
          % (interval, max_minutes, ','.join(codes)), flush=True)
    print('日志: %s' % log_file, flush=True)

    while time.time() < t_end:
        rnd += 1
        ts = now_str()
        try:
            ok, desc = in_trade_session()
            res = scan(codes, capital, period, opts, verbose=False)
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write('\n[%s] 第%d轮 | %s\n' % (ts, rnd, desc))
                for r in res:
                    f.write(fmt(r, r['code']) + '\n')
                    f.write('-' * 90 + '\n')
            for r in res:
                if r.get('error'):
                    continue
                sig = r.get('signal')
                key = r['code']
                cur = sig['dt'] if sig else None
                if cur and last_sig.get(key) != cur:
                    msg = ('[%s] 第%d轮 🔴 %s(%s) 卖出信号 @%s 价%.2f | armed %s 等%d根 | DIF峰%+.4f@%s'
                           % (ts, rnd, r['name'], r['code'], sig['dt'][11:], sig['close'],
                              sig['armed_dt'][11:], sig['wait_bars'],
                              sig['peak_dif'], sig['peak_dif_dt'][11:]))
                    print(msg, flush=True)
                    with open(alert_file, 'a', encoding='utf-8') as f:
                        f.write(msg + '\n')
                elif not cur and last_sig.get(key):
                    msg = ('[%s] 第%d轮 ⚪ %s(%s) 信号消失（armed 作废/超时）'
                           % (ts, rnd, r['name'], r['code']))
                    print(msg, flush=True)
                    with open(alert_file, 'a', encoding='utf-8') as f:
                        f.write(msg + '\n')
                last_sig[key] = cur
            with open(snap_file, 'w', encoding='utf-8') as f:
                json.dump({'ts': ts, 'round': rnd, 'session': desc,
                           'stocks': res}, f, ensure_ascii=False, indent=1)
        except Exception as e:
            print('第%d轮异常: %s' % (rnd, str(e)[:120]), flush=True)
        # 睡到下一轮
        time.sleep(interval)

    print('时段循环结束（共 %d 轮）' % rnd, flush=True)
    return rnd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--codes', default=','.join(DEF_CODES))
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--capital', type=float, default=200000)
    ap.add_argument('--period', type=int, default=5)
    ap.add_argument('--watch', action='store_true')
    ap.add_argument('--session-loop', action='store_true',
                    help='一次启动循环跑完整个交易时段（推荐给定时任务用）')
    ap.add_argument('--max-minutes', type=int, default=75)
    ap.add_argument('--interval', type=int, default=60)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--log-dir', default=None)
    a = ap.parse_args()

    codes = ALL_CODES if a.all else [c.strip() for c in a.codes.split(',') if c.strip()]

    if a.session_loop:
        session_loop(codes, a.capital, a.period, a.interval,
                     log_dir=a.log_dir, max_minutes=a.max_minutes)
        return

    if a.watch:
        watch(codes, a.capital, a.period, a.interval, log_dir=a.log_dir)
        return

    ok, desc = in_trade_session()
    res = scan(codes, a.capital, a.period, log_dir=a.log_dir)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print('=' * 100)
        print('日内T实时卖点扫描 · %s · %s · %s' % (
            now_str(), desc, '交易日' if ok else '非交易时段'))
        print('策略: v4级联 armed(M衰减)→trigger(DIF见顶) | 卖出≤%s | 每次3000股'
              % v4.DEF['sell_before'])
        print('=' * 100)


if __name__ == '__main__':
    main()
