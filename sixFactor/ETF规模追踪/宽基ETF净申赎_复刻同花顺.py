#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
复刻同花顺「ETF 历史申购净流入」柱状图 —— 限制在 11 只宽基 ETF。
口径（与同花顺 iFinD 一致）：
  每日净申购份额 = 当日总份额 − 前一交易日总份额
  净申购金额(亿元) = 净申购份额 × 当日单位净值 / 1e8

增量缓存（v2）：
  首次全量拉 2 年数据后落盘 JSON（份额/净值/指数）；
  之后每次只补「缓存最后日期 − 5 天 ~ 今天」的重叠窗口，
  覆盖周末 + T+1 补披露 + 交易所回溯修正，几秒完成。
  --full 强制全量重拉覆盖缓存。

数据源（全部交易所/官方，可复算）：
  - 沪市份额：上交所 ETF 产品规模 commonQuery.do (COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L)，TOT_VOL 单位万份
  - 深市份额：深交所基金规模日报 ShowReport (scsj_fund_jjgm)，基金规模(份) 单位为份
  - 单位净值：天天基金 F10 lsjz 接口
  - 上证指数：东财 push2his
输出：自包含 HTML（ECharts 内联，离线可看）+ CSV 明细 + JSON 缓存
"""
import argparse
import io
import json
import os
import random
import sys
import time
import warnings
from datetime import datetime, timedelta

import pandas as pd
import requests

warnings.filterwarnings('ignore')

POOL = [
    ('510300', '沪深300ETF华泰柏瑞', 'SH'),
    ('510310', '沪深300ETF易方达', 'SH'),
    ('510330', '沪深300ETF华夏', 'SH'),
    ('159919', '沪深300ETF嘉实', 'SZ'),
    ('588000', '科创50ETF华夏', 'SH'),
    ('588080', '科创50ETF易方达', 'SH'),   # 12/14 加入：科创50第二大，888亿，覆盖率54%→87%
    ('159915', '创业板ETF易方达', 'SZ'),
    ('159952', '创业板ETF广发', 'SZ'),     # 12/14 加入：创业板第二大，238亿，覆盖率75%→87%
    ('510050', '上证50ETF华夏', 'SH'),
    ('512100', '中证1000ETF南方', 'SH'),
    ('510500', '中证500ETF南方', 'SH'),
]

# 对照图可叠加指数（东财 push2his secid）；上证指数沿用原 index 字段，供第一个叠加图使用
# name/code 暴露给前端做选项；secid 仅拉数用
INDEXES = [
    {'code': '000300', 'name': '沪深300', 'secid': '1.000300', 'color': '#2b6cb0'},
    {'code': '399006', 'name': '创业板指', 'secid': '0.399006', 'color': '#dd6b20'},
    {'code': '000688', 'name': '科创50', 'secid': '1.000688', 'color': '#805ad5'},
]

SSE_URL = 'https://query.sse.com.cn/commonQuery.do'
SSE_SQL = 'COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L'
SSE_H = {'Referer': 'https://www.sse.com.cn/',
         'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

SZSE_URL = 'https://www.szse.cn/api/report/ShowReport'
SZSE_H = {'Host': 'www.szse.cn',
          'Referer': 'https://www.szse.cn/market/fund/volume/etf/index.html',
          'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

LSJZ_URL = 'https://api.fund.eastmoney.com/f10/lsjz'
LSJZ_H = {'Referer': 'https://fundf10.eastmoney.com/', 'User-Agent': 'Mozilla/5.0'}

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, '宽基ETF净申赎_cache.json')
OVERLAP_DAYS = 5  # 增量重叠天数：覆盖周末 + T+1 补披露 + 回溯修正


def log(*a):
    print('[%s]' % datetime.now().strftime('%H:%M:%S'), *a, flush=True)


def fetch_sse(dates, workers=12):
    """上交所按日拉全量 ETF 份额（并发），返回 {code: {date: 份额(份)}}"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    out = {}

    def one(d):
        ds = '%s-%s-%s' % (d[:4], d[4:6], d[6:])
        p = {'isPagination': 'true', 'pageHelp.pageSize': '10000',
             'pageHelp.pageNo': '1', 'pageHelp.beginPage': '1',
             'pageHelp.cacheSize': '1', 'pageHelp.endPage': '1',
             'sqlId': SSE_SQL, 'STAT_DATE': ds}
        try:
            r = requests.get(SSE_URL, params=p, headers=SSE_H, timeout=20)
            return ds, r.json().get('result') or []
        except Exception as e:
            log('SSE', d, 'FAIL', repr(e)[:60])
            return ds, []

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, d) for d in dates]
        for fu in as_completed(futs):
            ds, res = fu.result()
            for row in res:
                code = str(row.get('SEC_CODE', ''))
                out.setdefault(code, {})[ds] = float(row['TOT_VOL']) * 10000
            done += 1
            if done % 100 == 0:
                log('  SSE 进度 %d/%d' % (done, len(dates)))
    return out


def fetch_szse(start, end, want_codes=None):
    """深交所按区间拉 ETF 份额日报（自动按 3 个月分段，接口单次上限），返回 {code: {date: 份额(份)}}"""
    from dateutil.relativedelta import relativedelta
    out = {}
    cur = datetime.strptime(start, '%Y%m%d')
    fin = datetime.strptime(end, '%Y%m%d')
    seg = 0
    while cur <= fin:
        seg += 1
        nxt = min(cur + relativedelta(months=3) - timedelta(days=1), fin)
        p = {'SHOWTYPE': 'xlsx', 'CATALOGID': 'scsj_fund_jjgm', 'TABKEY': 'tab1',
             'txtStart': cur.strftime('%Y-%m-%d'), 'txtEnd': nxt.strftime('%Y-%m-%d'),
             'jjlb': 'ETF', 'random': str(random.random())}
        try:
            r = requests.get(SZSE_URL, params=p, headers=SZSE_H, timeout=60)
            df = pd.read_excel(io.BytesIO(r.content), engine='openpyxl')
            df = df.dropna(how='all')
            df.columns = [str(c).strip() for c in df.columns]
            if '基金代码' not in df.columns:
                log('SZSE seg%d 无数据列' % seg)
                cur = nxt + timedelta(days=1)
                continue
            code_s = pd.to_numeric(df['基金代码'], errors='coerce')
            df = df[code_s.notna()].copy()
            df['code'] = code_s[code_s.notna()].astype(int).astype(str).str.zfill(6)
            if want_codes:
                df = df[df['code'].isin(want_codes)]
            df['date'] = pd.to_datetime(df['日期'], errors='coerce').dt.strftime('%Y-%m-%d')
            vol = pd.to_numeric(df['基金规模(份)'].astype(str).str.replace(',', ''), errors='coerce')
            df['vol'] = vol
            for _, row in df.iterrows():
                if pd.notna(row['date']) and pd.notna(row['vol']):
                    out.setdefault(row['code'], {})[row['date']] = float(row['vol'])
            log('  SZSE 段%d %s~%s 命中%d行' % (seg, cur.strftime('%Y%m%d'), nxt.strftime('%Y%m%d'), len(df)))
        except Exception as e:
            log('SZSE seg%d FAIL %s' % (seg, repr(e)[:80]))
        cur = nxt + timedelta(days=1)
    return out


def fetch_nav(code, start, end):
    """天天基金历史单位净值，返回 {date: nav}（分页，pageSize 钳制 20）"""
    out = {}
    page = 1
    while True:
        p = {'fundCode': code, 'pageIndex': page, 'pageSize': 20,
             'startDate': start, 'endDate': end}
        try:
            r = requests.get(LSJZ_URL, params=p, headers=LSJZ_H, timeout=15)
            lst = (r.json().get('Data') or {}).get('LSJZList') or []
        except Exception:
            break
        if not lst:
            break
        for row in lst:
            nav = row.get('DWJZ')
            if nav not in (None, ''):
                out[row['FSRQ']] = float(nav)
        if len(lst) < 20:
            break
        page += 1
        if page > 40:
            break
    return out


def fetch_index(start, end, secid='1.000001'):
    """指数日线（东财 push2his），返回 {date: close}。默认上证指数（兼容原调用）"""
    u = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
    p = {'secid': secid, 'fields1': 'f1,f2,f3,f4,f5',
         'fields2': 'f51,f52,f53,f54,f55,f56', 'klt': '101', 'fqt': '0',
         'beg': start, 'end': end}
    out = {}
    try:
        r = requests.get(u, params=p, timeout=20)
        kl = (r.json().get('data') or {}).get('klines') or []
        for line in kl:
            parts = line.split(',')
            out[parts[0]] = float(parts[2])  # f53 收盘
    except Exception as e:
        log('INDEX FAIL', secid, repr(e)[:80])
    return out


def fetch_indexes(start, end):
    """对照图三个指数日线，返回 {code: {date: close}}"""
    out = {}
    for it in INDEXES:
        out[it['code']] = fetch_index(start, end, it['secid'])
        log('指数', it['name'], it['secid'], len(out[it['code']]), '点')
    return out


# ---------------- 增量缓存 ----------------

def load_cache():
    if not os.path.exists(CACHE_FILE):
        return None
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            c = json.load(f)
        if not isinstance(c.get('shares'), dict) or not c['shares']:
            return None
        log('读取缓存', os.path.basename(CACHE_FILE), '更新于', c.get('updated', '?'))
        return c
    except Exception as e:
        log('缓存读取失败（将全量重拉）', repr(e)[:80])
        return None


def save_cache(shares, nav_all, index_all, win_start, win_end, indexes_all=None):
    c = {
        'version': 3,
        'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'window': [win_start, win_end],
        'shares': shares,
        'nav': nav_all,
        'index': index_all,          # 上证指数（第一个叠加图沿用，口径不变）
        'indexes': indexes_all or {},  # 对照图可叠加指数 {code: {date: close}}
    }
    with open(CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(c, f, ensure_ascii=False)
    log('缓存已保存', os.path.basename(CACHE_FILE), round(os.path.getsize(CACHE_FILE) / 1024), 'KB')


def cache_last_date(shares):
    ds = set()
    for m in shares.values():
        ds |= set(m.keys())
    return max(ds) if ds else None


def refresh_data(days=730, full=False):
    """拉数据 + 落缓存，返回 (shares, nav, index, indexes, win_start, win_end)"""
    end = datetime.now().date()
    start = end - timedelta(days=days)
    end_s = end.strftime('%Y%m%d')
    start_s = start.strftime('%Y%m%d')

    cache = None if full else load_cache()
    if cache:
        last = cache_last_date(cache['shares'])
        inc_start = datetime.strptime(last, '%Y-%m-%d').date() - timedelta(days=OVERLAP_DAYS)
        log('增量模式：缓存至', last, '→ 补', inc_start.isoformat(), '~', end.isoformat())
    else:
        inc_start = start
        log('全量模式：窗口', start_s, '→', end_s)

    inc_start_s = inc_start.strftime('%Y%m%d')
    inc_start_iso = inc_start.isoformat()
    end_iso = end.isoformat()

    sh_codes = [c for c, n, m in POOL if m == 'SH']
    sz_codes = [c for c, n, m in POOL if m == 'SZ']

    # 1) 份额（只拉增量窗口）
    t0 = time.time()
    log('拉上交所份额...')
    inc_dates = []
    d = inc_start
    while d <= end:
        if d.weekday() < 5:
            inc_dates.append(d.strftime('%Y%m%d'))
        d += timedelta(days=1)
    sse_new = fetch_sse(inc_dates)
    log('上交所完成 %d 只 / %.1fs' % (len(sse_new), time.time() - t0))

    t0 = time.time()
    log('拉深交所份额...')
    szse_new = fetch_szse(inc_start_s, end_s, want_codes=sz_codes)
    log('深交所完成 %d 只 / %.1fs' % (len(szse_new), time.time() - t0))

    if cache:
        shares = cache['shares']
        nav_all = cache.get('nav', {})
        index_all = cache.get('index', {})
        indexes_all = cache.get('indexes', {})
    else:
        shares, nav_all, index_all, indexes_all = {}, {}, {}, {}
    for c, m in {**sse_new, **szse_new}.items():
        shares.setdefault(c, {}).update(m)

    # 2) 净值（只拉增量窗口）
    t0 = time.time()
    for code, name, mkt in POOL:
        if not shares.get(code):
            continue
        nav = fetch_nav(code, inc_start_iso, end_iso)
        if nav:
            nav_all.setdefault(code, {}).update(nav)
    log('净值完成 %.1fs' % (time.time() - t0))

    # 3) 指数
    # 上证指数：沿用原口径（只拉增量窗口），第一个叠加图不受影响
    index_all.update(fetch_index(inc_start_s, end_s))
    # 对照图三指数：缓存缺失任一 code 则全量回补两年，否则只补增量窗口
    idx_start_s = start_s if any(it['code'] not in indexes_all for it in INDEXES) else inc_start_s
    idx_new = fetch_indexes(idx_start_s, end_s)
    for code, m in idx_new.items():
        if m:  # 接口失败返回空时不落空壳，下次仍会全量重试
            indexes_all.setdefault(code, {}).update(m)

    # 4) 落盘缓存
    all_dates = set()
    for c in sh_codes:
        all_dates |= set(shares.get(c, {}).keys())
    win_start = min(all_dates) if all_dates else inc_start_iso
    win_end = max(all_dates) if all_dates else end_iso
    save_cache(shares, nav_all, index_all, win_start, win_end, indexes_all)
    return shares, nav_all, index_all, indexes_all, win_start, win_end


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=730, help='首次全量回看自然日数（有缓存时忽略）')
    ap.add_argument('--out', default='宽基ETF净申赎_复刻同花顺', help='输出文件名前缀')
    ap.add_argument('--full', action='store_true', help='强制全量重拉并覆盖缓存')
    args = ap.parse_args()

    shares, nav_all, index_all, indexes_all, win_start, win_end = refresh_data(args.days, args.full)
    ws, we = win_start.replace('-', ''), win_end.replace('-', '')

    # 组装明细（全量重算，纯内存）
    rows = []
    for code, name, mkt in POOL:
        sd = shares.get(code, {})
        if not sd:
            log('WARN 无份额数据', code, name)
            continue
        nav = nav_all.get(code, {})
        prev = None
        for dt in sorted(sd.keys()):
            vol = sd[dt]
            if prev is not None:
                prev_vol = prev[1]
                delta_share = vol - prev_vol
                unit_nav = nav.get(dt)
                rows.append({
                    'code': code, 'name': name, 'date': dt,
                    'share': vol, 'prev_share': prev_vol,
                    'delta_share_yi': delta_share / 1e8,
                    'nav': unit_nav,
                    'net_yi': delta_share * unit_nav / 1e8 if unit_nav else None,
                    'share_chg_pct': (delta_share / prev_vol * 100) if prev_vol else None,
                })
            prev = (dt, vol)

    df = pd.DataFrame(rows)
    if df.empty:
        log('无数据，退出')
        sys.exit(1)
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values(['date', 'code'])

    csv_path = args.out + '.csv'
    df.to_csv(csv_path, index=False, encoding='utf-8-sig')
    log('CSV', csv_path, len(df), '行')

    daily = df.groupby('date').agg(net_yi=('net_yi', 'sum'), n=('code', 'count')).reset_index()
    daily = daily[daily['n'] >= 3]

    # 每只最新披露日规模（亿）= 份额 × 单位净值（与月度末点同口径）
    scale_map = {}
    for c, n, m in POOL:
        sd = shares.get(c, {})
        nd = nav_all.get(c, {})
        scale_map[c] = round(sd[win_end] * nd[win_end] / 1e8, 1) if win_end in sd and win_end in nd else None

    summary = {
        'window': [ws, we],
        'index': {d: v for d, v in index_all.items()},
        # 对照图可叠加指数：数据与元信息供前端选项使用（不改动既有图）
        'indexes': {c: {d: v for d, v in m.items()} for c, m in indexes_all.items()},
        'index_meta': [{'code': it['code'], 'name': it['name'], 'color': it['color']} for it in INDEXES],
        'pool': [{'code': c, 'name': n, 'mkt': m} for c, n, m in POOL],
        'daily': [
            {'date': r['date'].strftime('%Y-%m-%d'),
             'net_yi': round(float(r['net_yi']), 3) if pd.notna(r['net_yi']) else None,
             'n': int(r['n'])}
            for _, r in daily.iterrows()
        ],
        'by_etf': [
            {'code': c, 'name': n, 'mkt': m, 'scale': scale_map.get(c),
             'dates': [x.strftime('%Y-%m-%d') for x in g['date']],
             'net_yi': [round(float(x), 3) if pd.notna(x) else None for x in g['net_yi']]}
            for (c, n, m), g in [
                ((code, name, mkt), df[(df['code'] == code)]) for code, name, mkt in POOL
            ]
        ],
    }
    # 月度总规模折线：读季末锚点序列，末点替换为缓存最新日的真实规模快照
    try:
        month_json = os.path.join(HERE, '宽基ETF规模_月度序列.json')
        with open(month_json, encoding='utf-8') as f:
            mj = json.load(f)
        last_dt = win_end  # 最新已披露交易日
        m_series = {f['code']: list(f['true']) for f in mj['funds']}
        m_total = list(mj['total_true'])
        snap_total = 0.0
        for code, name, mkt in POOL:
            sd = shares.get(code, {})
            nd = nav_all.get(code, {})
            if last_dt in sd and last_dt in nd:
                v = sd[last_dt] * nd[last_dt] / 1e8
                if code in m_series:
                    m_series[code][-1] = round(v, 2)
                snap_total += v
        m_total[-1] = round(snap_total, 2)
        months = list(mj['months'])
        months[-1] = last_dt
        summary['monthly'] = {
            'months': months,
            'total': [round(x, 1) for x in m_total],
            'series': {c: m_series[c] for c in m_series},
        }
        log('月度折线已注入', len(months), '点，末点', last_dt, '总规模', round(snap_total, 1))
    except Exception as e:
        log('月度折线注入失败', repr(e)[:80])

    js = json.dumps(summary, ensure_ascii=False)
    log('汇总交易日', len(daily), '最新',
        daily.iloc[-1]['date'].strftime('%Y-%m-%d') if len(daily) else '-',
        '当日净申购',
        round(float(daily.iloc[-1]['net_yi']), 2) if len(daily) and pd.notna(daily.iloc[-1]['net_yi']) else '-')

    # 日度两图（叠加+分类对照）默认视窗 = 近 4 个月；月度图 = 全量（近两年，start=0）
    dts = daily['date'].dt.strftime('%Y-%m-%d').tolist()
    if dts:
        cutoff4 = (datetime.strptime(dts[-1], '%Y-%m-%d') - timedelta(days=122)).strftime('%Y-%m-%d')
        zi = next((i for i, x in enumerate(dts) if x >= cutoff4), 0)
        zoom_start = round(zi / len(dts) * 100, 1)
    else:
        zoom_start = 0
    log('日度图默认视窗起点', str(zoom_start) + '%', '≈近4个月；月度图全量start=0')

    # 内联本地 echarts.min.js（自包含，离线可看）
    with open(os.path.join(HERE, 'echarts.min.js'), encoding='utf-8') as f:
        echarts_js = f.read()
    html = HTML_TPL.replace('__DATA__', js).replace(
        '__START__', ws).replace('__END__', we).replace(
        '__DATE__', datetime.now().strftime('%Y-%m-%d %H:%M')).replace(
        '__ECHARTS__', echarts_js).replace(
        '__ZOOM__', str(zoom_start)).replace(
        '__ZOOM_M__', '0')
    html_path = args.out + '.html'
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(html)
    log('HTML', html_path, len(html), '字符（ECharts 已内联）')


HTML_TPL = r'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>宽基ETF净申购复刻 · __START__-__END__</title>
<script>__ECHARTS__</script>
<style>
body{font-family:-apple-system,"Microsoft YaHei",sans-serif;margin:24px;background:#fff;color:#1a1a1a}
h1{font-size:20px;margin:0 0 4px} .sub{color:#666;font-size:13px;margin-bottom:18px}
.card{border:1px solid #e5e5e5;border-radius:6px;padding:14px;margin-bottom:16px}
.note{background:#fff8e6;border-left:3px solid #e6a700;padding:10px 12px;font-size:13px;line-height:1.7;margin-bottom:18px}
.chart{width:100%;height:440px}
table{border-collapse:collapse;width:100%;font-size:12px} th,td{border-bottom:1px solid #eee;padding:5px 8px;text-align:right}
th:first-child,td:first-child{text-align:left}
.up{color:#d32029}.down{color:#0f8a3c}
.idx-pick{font-size:13px;color:#555;margin:0 0 8px}
.idx-pick button{border:1px solid #ddd;background:#fff;color:#555;font-size:12px;padding:4px 11px;margin-right:6px;border-radius:4px;cursor:pointer}
.idx-pick button.on{background:#2b6cb0;border-color:#2b6cb0;color:#fff}
</style></head><body>
<h1>宽基ETF 历史净申购净流入（复刻同花顺口径）</h1>
<div class="sub">窗口 __START__ — __END__ ｜ 生成 __DATE__ ｜ 11 只宽基 ｜ 单位：亿元</div>
<div class="card"><div id="chart-month" class="chart" style="height:520px"></div></div>
<div class="card"><div id="chart-overlay" class="chart" style="height:560px"></div></div>
<div class="card">
<div class="idx-pick" id="idx-pick">叠加指数：
<button type="button" data-code="" class="on">不叠加</button>
<button type="button" data-code="000300">沪深300</button>
<button type="button" data-code="399006">创业板指</button>
<button type="button" data-code="000688">科创50</button>
</div>
<div id="chart-group" class="chart" style="height:480px"></div></div>
<div class="card">
<b>11 只宽基 · 分段净申购</b>
<table id="tbl"><thead><tr><th>ETF</th><th>规模(亿)</th><th>昨日(亿)</th><th>近5日(亿)</th><th>近20日(亿)</th></tr></thead><tbody></tbody></table>
</div>
<div class="note">
<b>口径</b>：每日净申购金额 =（当日份额 − 前一日份额）× 当日单位净值。份额来自沪深交易所每日规模日报（官方披露），净值来自天天基金 F10。
<br><b>与同花顺一致性</b>：同花顺 iFinD 折线图同为「份额差 × 净值」口径，理论上应一致；差异可能来自 ① 净值取值日（本报告用当日净值，同花顺可能用前一日）② 份额折算/拆分未调整 ③ 沪深份额披露时点不同。
<br><b>月度图</b>：历史点为季末锚点插值（基金规模法定按季披露），末点替换为最新披露日的交易所份额×单位净值快照，非当日盘中。
<br><b>边界</b>：份额=净申购代理指标，无法识别持有人，份额增≠国家队买；金额是量级估算非实际现金流。T 日盘后披露、T+1 确认，非实时。
</div>
<script>
const D = __DATA__;
const RED='#d32029', GREEN='#0f8a3c';
function col(v){return v>=0?RED:GREEN}
const dates = D.daily.map(x=>x.date), vals = D.daily.map(x=>x.net_yi);
const axisStyle={axisLabel:{color:'#666',fontSize:11},axisLine:{lineStyle:{color:'#ccc'}}};

// 叠加图：净申购柱状(左轴) + 上证指数折线(右轴) + dataZoom 拖动
const idx = D.index || {};
const idxDates = Object.keys(idx).sort(), idxVals = idxDates.map(d=>idx[d]);
echarts.init(document.getElementById('chart-overlay')).setOption({
  title:{text:'叠加图 · 宽基ETF每日净申购 vs 上证指数',subtext:'拖动底部滑块选日期范围',left:'center',textStyle:{fontSize:15}},
  tooltip:{trigger:'axis',axisPointer:{type:'cross'}},
  legend:{data:['宽基净申购(亿)','上证指数'],top:38},
  grid:{left:60,right:70,top:80,bottom:130},
  xAxis:{type:'category',data:dates,...axisStyle,axisLabel:{rotate:45,color:'#666',fontSize:10}},
  yAxis:[
    {type:'value',name:'净申购(亿元)',...axisStyle,splitLine:{lineStyle:{color:'#f0f0f0'}}},
    {type:'value',name:'上证指数',...axisStyle,splitLine:{show:false},scale:true}
  ],
  dataZoom:[
    {type:'inside',xAxisIndex:0,filterMode:'none',start:__ZOOM__,end:100},
    {type:'slider',xAxisIndex:0,height:28,bottom:20,filterMode:'none',
     start:__ZOOM__,end:100,brushSelect:true}
  ],
  series:[
    {name:'宽基净申购(亿)',type:'bar',data:vals.map(v=>({value:v,itemStyle:{color:col(v)}})),yAxisIndex:0},
    {name:'上证指数',type:'line',data:idxVals,yAxisIndex:1,smooth:false,
     lineStyle:{color:'#2b6cb0',width:2},itemStyle:{color:'#2b6cb0'},symbol:'circle',symbolSize:4}
  ]
});

// 分类对照：沪深300(4只合计) / 创业板(2只合计) / 科创板(2只合计)
const GROUPS = [
  {name:'沪深300', codes:['510300','510310','510330','159919'], color:'#2b6cb0'},
  {name:'创业板',   codes:['159915','159952'], color:'#dd6b20'},
  {name:'科创板',   codes:['588000','588080'], color:'#805ad5'}
];
const groupSeries = GROUPS.map(g=>{
  const members = D.by_etf.filter(e=>g.codes.includes(e.code));
  const data = dates.map((d,i)=> members.reduce((s,e)=>{
    const j = e.dates.indexOf(d);
    return s + (j>=0 && e.net_yi[j]!=null ? e.net_yi[j] : 0);
  },0));
  return {name:g.name, type:'bar', data:data, itemStyle:{color:g.color}};
});
// 扩充：可叠加指数（沪深300/创业板指/科创50），也可不叠加；默认不叠加，原三柱逻辑不变
const idxMeta = D.index_meta || [], idxMap = D.indexes || {};
const baseY = () => ({type:'value',name:'净申购(亿元)',...axisStyle,splitLine:{lineStyle:{color:'#f0f0f0'}}});
const idxY = name => ({type:'value',name:name,...axisStyle,splitLine:{show:false},scale:true});
function idxLine(code){
  if(!code) return null;
  const meta = idxMeta.find(x=>x.code===code), m = idxMap[code] || {};
  if(!meta || !Object.keys(m).length) return null;
  // dates 截至最新披露日；指数当日盘中价自然落不到 category 上，口径自动与申购对齐
  // 只返回名称与数据；叠加态用与第一个叠加图相同的蓝色折线样式
  return {name:meta.name, data:dates.map(d=>(m[d]!=null?m[d]:null))};
}
const groupTitle = '沪深300 / 创业板 / 科创板 · 每日申购对照';
const groupSub = '沪深300=4只合计 · 创业板/科创板=各2只合计 · 拖动底部滑块选日期';
const groupChart = echarts.init(document.getElementById('chart-group'));
groupChart.setOption({
  title:{text:groupTitle,subtext:groupSub,left:'center',textStyle:{fontSize:15}},
  tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
  legend:{data:GROUPS.map(g=>g.name),top:42},
  grid:{left:60,right:30,top:90,bottom:130},
  xAxis:{type:'category',data:dates,...axisStyle,axisLabel:{rotate:45,color:'#666',fontSize:10}},
  yAxis:[baseY()],
  dataZoom:[
    {type:'inside',xAxisIndex:0,start:__ZOOM__,end:100},
    {type:'slider',xAxisIndex:0,height:28,bottom:20,start:__ZOOM__,end:100,brushSelect:true}
  ],
  series:groupSeries.map(s=>({...s}))
});
let curIdx = '';
const OVERLAY_BLUE = '#2b6cb0';  // 与第一个叠加图同色
function setIdxOverlay(code){
  curIdx = code || '';
  const line = idxLine(curIdx);
  let opt;
  if (line) {
    // 叠加态：与第一个叠加图同款 —— 单柱(合计净申购, 流入红/流出绿) + 蓝色指数折线(右轴)
    opt = {
      title:{text:'每日申购对照 · 宽基净申购 vs '+line.name,
             subtext:'拖动底部滑块选日期范围 · 右轴='+line.name,left:'center',textStyle:{fontSize:15}},
      tooltip:{trigger:'axis',axisPointer:{type:'cross'}},
      legend:{data:['宽基净申购(亿)',line.name],top:42},
      grid:{left:60,right:70,top:80,bottom:130},
      yAxis:[baseY(),idxY(line.name)],
      series:[
        {name:'宽基净申购(亿)',type:'bar',data:vals.map(v=>({value:v,itemStyle:{color:col(v)}})),yAxisIndex:0},
        {name:line.name,type:'line',data:line.data,yAxisIndex:1,smooth:false,
         lineStyle:{color:OVERLAY_BLUE,width:2},itemStyle:{color:OVERLAY_BLUE},
         symbol:'circle',symbolSize:4}
      ]
    };
  } else {
    // 不叠加：原三柱单轴，原样还原
    opt = {
      title:{text:groupTitle,subtext:groupSub,left:'center',textStyle:{fontSize:15}},
      tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
      legend:{data:GROUPS.map(g=>g.name),top:42},
      grid:{left:60,right:30,top:90,bottom:130},
      yAxis:[baseY()],
      series:groupSeries.map(s=>({...s}))
    };
  }
  // 只换 series/yAxis 等，dataZoom 不传 → 用户已拖动的日期范围保持不变
  groupChart.setOption(opt,{replaceMerge:['series','yAxis']});
  document.querySelectorAll('#idx-pick button').forEach(b=>b.classList.toggle('on',b.dataset.code===curIdx));
}
document.querySelectorAll('#idx-pick button').forEach(b=>b.addEventListener('click',()=>setIdxOverlay(b.dataset.code)));

// 月度总规模折线（季末锚点插值 + 末点今日快照）
if (D.monthly) {
  const MC = {'510300':'#5b8ff9','510310':'#61ddaa','510330':'#f6bd16','159919':'#f08bb4',
              '588000':'#7262fd','588080':'#b37feb','159915':'#ff2d2d','159952':'#ff7a45',
              '510050':'#9661bc','512100':'#f6903d','510500':'#008685'};
  const MN = {'510300':'沪深300','510310':'沪深300E','510330':'沪深300H','159919':'沪深300J',
              '588000':'科创50','588080':'科创50E','159915':'创业板','159952':'创业板G',
              '510050':'上证50','512100':'中证1000','510500':'中证500'};
  // 顺序与「分段净申购」表 TBL_ORDER 保持一致
  const order = ['159915','159952','588000','588080','510050','510300','510310','510330','159919','510500','512100'];
  const mser = order.filter(c=>D.monthly.series[c]).map(c=>({
    name:(MN[c]||c)+'('+c+')', type:'line', yAxisIndex:0, symbol:'none',
    lineStyle:{width:c==='159915'?2.2:1.7,color:MC[c]}, itemStyle:{color:MC[c]},
    data:D.monthly.series[c], emphasis:{focus:'series',lineStyle:{width:3.5}}
  }));
  mser.push({name:'总规模(右轴)',type:'line',yAxisIndex:1,symbol:'none',
    lineStyle:{width:3,color:'#b8860b',type:'dashed'},itemStyle:{color:'#b8860b'},
    data:D.monthly.total,z:10,emphasis:{focus:'series'}});
  echarts.init(document.getElementById('chart-month')).setOption({
    title:{text:'月度规模趋势（季末锚点插值 · 末点=最新披露日快照）',subtext:'单位：亿元 ｜ 黄虚线=总规模(右轴)',left:'center',textStyle:{fontSize:15}},
    tooltip:{trigger:'axis',axisPointer:{type:'cross'}},
    legend:{data:mser.map(s=>s.name),bottom:34,type:'plain',textStyle:{color:'#666',fontSize:11},itemWidth:18,itemHeight:9},
    grid:{left:66,right:84,top:78,bottom:126},
    xAxis:{type:'category',data:D.monthly.months.map(m=>m.slice(0,7)),...axisStyle,
      axisLabel:{color:'#666',fontSize:10,interval:2,rotate:30}},
    yAxis:[
      {type:'value',name:'单只(亿)',...axisStyle,splitLine:{lineStyle:{color:'#f0f0f0'}}},
      {type:'value',name:'总(亿)',nameTextStyle:{color:'#b8860b',fontSize:10},axisLabel:{color:'#b8860b',fontSize:10},splitLine:{show:false}}
    ],
    dataZoom:[{type:'inside',start:__ZOOM_M__,end:100},{type:'slider',height:20,bottom:4,start:__ZOOM_M__,end:100}],
    series:mser
  });
}

// 分段净申购表：近20日 / 近5日 / 昨日
const tb = document.querySelector('#tbl tbody');
const sum = a => a.reduce((x,y)=>x+y,0);
const tail = (arr,n) => arr.filter(v=>v!==null).slice(-n);
const cell = v => '<td class="'+(v>=0?'up':'down')+'">'+(v!==null&&!isNaN(v)?v.toFixed(2):'-')+'</td>';
const numCell = v => '<td>'+(v!==null&&v!==undefined&&!isNaN(v)?v.toFixed(1):'-')+'</td>';
const agg = {d20:0,d5:0,d1:0,scale:0};
// 显示顺序：创业板 → 科创板 → 上证50 → 沪深300 → 中证500/1000
const TBL_ORDER = ['159915','159952','588000','588080','510050',
                   '510300','510310','510330','159919','510500','512100'];
const ordered = TBL_ORDER.map(c=>D.by_etf.find(e=>e.code===c)).filter(Boolean)
  .concat(D.by_etf.filter(e=>!TBL_ORDER.includes(e.code)));
ordered.forEach(e=>{
  const v20 = sum(tail(e.net_yi,20)), v5 = sum(tail(e.net_yi,5));
  const valid = e.net_yi.filter(v=>v!==null);
  const v1 = valid.length?valid[valid.length-1]:null;
  agg.d20+=v20; agg.d5+=v5; agg.d1+=(v1||0); agg.scale+=(e.scale||0);
  const tr = document.createElement('tr');
  tr.innerHTML = '<td>'+e.code+' '+e.name+'</td>'+numCell(e.scale)+cell(v1)+cell(v5)+cell(v20);
  tb.appendChild(tr);
});
const trSum = document.createElement('tr');
trSum.innerHTML = '<td><b>合计</b></td>'+numCell(agg.scale)+cell(agg.d1)+cell(agg.d5)+cell(agg.d20);
tb.appendChild(trSum);
</script></body></html>'''


if __name__ == '__main__':
    main()
