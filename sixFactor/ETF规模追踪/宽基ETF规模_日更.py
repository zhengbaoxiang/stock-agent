# -*- coding: utf-8 -*-
"""宽基ETF规模日度追踪（滚动口径 v2 · 每交易日早9:00一次）

口径
────
ETF 份额 T+1 披露：交易所于次日早 8:30 左右公布上一交易日份额。
因此 T 日（任意时刻）从东财 push2 读到的 f84 = 上一交易日的份额。

记录：份额归属日 share_date = 上一交易日；
     收盘价用 push2his 日K取 share_date 当日收盘 → 记录与运行时刻无关。
对比：前一日申赎额 = (本次份额 − 上一不同归属日份额) × 上一归属日收盘价
     同份额口径滚动，价格波动被完全隔离，纯份额差 = 真实资金进出。
首次运行只记基准，次日起才有对比输出。

数据
────
历史：宽基ETF规模_日度.csv（按份额日期去重，只追加不改写）
月度：宽基ETF规模_月度序列.json（季末锚点插值，静态）
缓存：宽基ETF规模_收盘价缓存.json
"""
import os, csv, json, datetime as dt
import requests
from concurrent.futures import ThreadPoolExecutor

BASE = r"C:/Users/Administrator/WorkBuddy/股票日常/stock-agent"
CSV_PATH = BASE + r"/宽基ETF规模_日度.csv"
MONTH_JSON = BASE + r"/宽基ETF规模_月度序列.json"
PX_CACHE = BASE + r"/宽基ETF规模_收盘价缓存.json"
ECHARTS = BASE + r"/echarts.min.js"

CODES = [
    ("510300", "华泰柏瑞沪深300ETF", "1", "华泰柏瑞300"),
    ("510310", "易方达沪深300ETF", "1", "易方达300"),
    ("510330", "华夏沪深300ETF", "1", "华夏300"),
    ("159919", "嘉实沪深300ETF", "0", "嘉实300"),
    ("588000", "华夏上证科创板50成份ETF", "1", "科创50"),
    ("159915", "易方达创业板ETF", "0", "创业板"),
    ("510050", "华夏上证50ETF", "1", "上证50"),
    ("512100", "南方中证1000ETF", "1", "中证1000"),
    ("510500", "南方中证500ETF", "1", "中证500"),
]
MK_OF = {c[0]: c[2] for c in CODES}
NAME_OF = {c[0]: c[1] for c in CODES}
SHORT_OF = {c[0]: c[3] for c in CODES}
# 折线图展示顺序：159915 首位大红
DISPLAY_ORDER = ["159915","510300","510310","510330","159919","588000","510050","512100","510500"]
CODE_COLORS = {"510300":"#5b8ff9","510310":"#61ddaa","510330":"#f6bd16","159919":"#f08bb4",
               "588000":"#7262fd","159915":"#ff2d2d","510050":"#9661bc","512100":"#f6903d",
               "510500":"#008685"}
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
SHARE_EPS = 0.3   # 份额变化率阈值(%)，低于此视为持平

CSV_FIELDS = ["份额日期", "抓取日期", "代码", "名称", "收盘价", "份额_亿份", "规模_亿元",
              "市值_亿元", "申赎额_亿元", "份额变化_亿份", "份额变化%", "收盘价变化%",
              "信号", "交叉验证偏差%", "记录时间"]


# ---------------- 交易日 ----------------
HOLIDAY = {"2026-01-01","2026-01-02","2026-02-16","2026-02-17","2026-02-18",
           "2026-04-06","2026-05-01","2026-06-19","2026-09-25","2026-10-01",
           "2026-10-02","2026-10-05","2026-10-06","2026-10-07"}

def is_trading_day(d):
    return d.weekday() < 5 and d.isoformat() not in HOLIDAY

def prev_trading_day(d):
    cur = d - dt.timedelta(days=1)
    while not is_trading_day(cur):
        cur -= dt.timedelta(days=1)
    return cur.isoformat()


# ---------------- 抓数 ----------------
def fetch_live():
    """push2 实时接口：f84=最新已披露份额(上一交易日), f43=现价, f116=实时市值"""
    def q(item):
        code, name, mk, short = item
        r = requests.get("https://push2.eastmoney.com/api/qt/stock/get",
                         params={"secid": f"{mk}.{code}", "fields": "f43,f57,f58,f84,f116"},
                         headers=H, timeout=20)
        j = r.json()["data"]
        return dict(code=code, name=name, short=short,
                    price=round(j["f43"] / 1000, 4),
                    share=round(j["f84"] / 1e8, 4),
                    mktcap=round(j["f116"] / 1e8, 4))
    with ThreadPoolExecutor(max_workers=9) as ex:
        return list(ex.map(q, CODES))


def fetch_close_all(share_date):
    """push2his 日K取 share_date 当日收盘价（带缓存）。9只并发。"""
    cache = {}
    if os.path.exists(PX_CACHE):
        cache = json.load(open(PX_CACHE, encoding="utf-8"))
    if share_date in cache and len(cache[share_date]) == 9:
        return cache[share_date]
    beg = (dt.date.fromisoformat(share_date) - dt.timedelta(days=12)).strftime("%Y%m%d")
    end = share_date.replace("-", "")
    def q(code):
        r = requests.get("https://push2his.eastmoney.com/api/qt/stock/kline/get",
                         params={"secid": f"{MK_OF[code]}.{code}", "fields1": "f1,f2,f3",
                                 "fields2": "f51,f53", "klt": 101, "fqt": 0,
                                 "beg": beg, "end": end},
                         headers=H, timeout=20)
        ks = r.json()["data"]["klines"]
        px, pdate = None, ""
        for k in ks:                      # 取 ≤ share_date 的最后一条
            d, c = k.split(",")[:2]
            if d <= share_date:
                px, pdate = float(c), d
        return code, px, pdate
    with ThreadPoolExecutor(max_workers=9) as ex:
        res = list(ex.map(q, [c[0] for c in CODES]))
    closes = {}
    for code, px, pdate in res:
        if px is None:
            raise RuntimeError(f"{code} 未取到 {share_date} 收盘价")
        if pdate != share_date:
            print(f"[警告] {code} 最新K线为 {pdate}（非 {share_date}），按 {pdate} 收盘价记录")
        closes[code] = px
    cache[share_date] = closes
    json.dump(cache, open(PX_CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return closes


# ---------------- CSV ----------------
def read_csv():
    if not os.path.exists(CSV_PATH):
        return []
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as fp:
        return list(csv.DictReader(fp))

def write_csv(rows):
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CSV_FIELDS})

def append_csv(new_rows):
    rows = read_csv() + new_rows
    write_csv(rows)
    return len(rows)


# ---------------- 信号 ----------------
def judge(d_share_pct, d_px):
    """以份额变动为准；价格方向区分抄底/追高"""
    if d_share_pct <= -SHARE_EPS:
        return "流出", "dn"
    if d_share_pct >= SHARE_EPS:
        return ("抄底流入", "up") if d_px < 0 else ("追高流入", "up")
    return "持平", "flat"


def streak_days(hist, code, cur_flow):
    """连续净申购天数（含本次）"""
    rows = [r for r in hist if r["代码"] == code and r.get("申赎额_亿元", "") != ""]
    n = 1 if cur_flow and cur_flow > 0 else 0
    for r in reversed(rows):
        if float(r["申赎额_亿元"]) > 0:
            n += 1
        else:
            break
    return n if cur_flow and cur_flow > 0 else 0


# ---------------- 主流程 ----------------
def run():
    today_d = dt.date.today()
    today = today_d.isoformat()
    now = dt.datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")

    if not is_trading_day(today_d):
        print(f"[跳过] {today} 非交易日，不抓数不入库")
        return None

    share_date = prev_trading_day(today_d)   # f84 恒为上一交易日份额
    hist = read_csv()
    dup = [r for r in hist if r["份额日期"] == share_date]
    if dup:
        print(f"[跳过] 份额归属日 {share_date} 已入库（{dup[0]['记录时间']}），不重复记录")
        return None

    snap = fetch_live()
    closes = fetch_close_all(share_date)
    print(f"[抓取] {len(snap)} 只 · 份额归属日 {share_date} · {stamp}")

    # 对比基准：份额日期不同的最近一组记录
    base_sdate = ""
    prev_by_code = {}
    for r in reversed(hist):
        sd = r["份额日期"]
        if sd != share_date:
            base_sdate = sd
            break
    if base_sdate:
        prev_by_code = {r["代码"]: r for r in hist if r["份额日期"] == base_sdate}

    rows = []
    for s in snap:
        code = s["code"]
        px = closes[code]
        size = round(s["share"] * px, 4)
        dev = round(abs(size - s["mktcap"]) / s["mktcap"] * 100, 4) if s["mktcap"] else 0
        p = prev_by_code.get(code)
        if p:
            sh0 = float(p["份额_亿份"])
            px0 = float(p["收盘价"])
            flow = round((s["share"] - sh0) * px0, 4)   # ★ 前一日真实申赎额
            d_share = round(s["share"] - sh0, 4)
            d_share_pct = round(d_share / sh0 * 100, 3) if sh0 else 0
            d_px = round((px / px0 - 1) * 100, 3) if px0 else 0
            sig, cls = judge(d_share_pct, d_px)
        else:
            flow = ""; d_share = ""; d_share_pct = ""; d_px = ""
            sig, cls = "基准记录", "flat"
        s.update(close=px, size=size, dev=dev, flow=flow, d_share=d_share,
                 d_share_pct=d_share_pct, d_px=d_px, sig=sig, sigcls=cls)
        rows.append({
            "份额日期": share_date, "抓取日期": today,
            "代码": code, "名称": s["name"], "收盘价": px,
            "份额_亿份": s["share"], "规模_亿元": size, "市值_亿元": s["mktcap"],
            "申赎额_亿元": flow, "份额变化_亿份": d_share, "份额变化%": d_share_pct,
            "收盘价变化%": d_px, "信号": sig, "交叉验证偏差%": dev, "记录时间": stamp,
            "sigcls": cls,
        })

    n = append_csv(rows)
    print(f"[入库] 份额归属日 {share_date} · {len(rows)} 行 · CSV 累计 {n} 行")

    for r in rows:
        fl = r["申赎额_亿元"]
        r["streak"] = streak_days(hist, r["代码"], float(fl) if fl != "" else None)

    tot_px = sum(r["规模_亿元"] for r in rows)
    tot_sh = sum(r["份额_亿份"] for r in rows)
    has_base = bool(base_sdate)
    t_flow = sum(r["申赎额_亿元"] for r in rows) if has_base else 0
    t_dsh = sum(r["份额变化_亿份"] for r in rows) if has_base else 0

    html = build_html(rows, today, share_date, stamp, base_sdate, tot_px, tot_sh, t_flow, t_dsh)
    out = BASE + f"/{today}-宽基ETF规模日报.html"
    open(out, "w", encoding="utf-8").write(html)
    print(f"[报告] {out}")

    # 控制台摘要
    print(f"\n=== 宽基ETF规模 · 抓取 {today} · 份额归属日 {share_date} ===")
    print(f"总规模 {tot_px:,.0f} 亿（{share_date} 收盘价口径）· 总份额 {tot_sh:,.1f} 亿份")
    if has_base:
        print(f"★ {share_date} 真实申赎额 {t_flow:+,.1f} 亿（vs {base_sdate}，份额差×{base_sdate}收盘价）")
        for r in sorted(rows, key=lambda x: -(x["申赎额_亿元"] if x["申赎额_亿元"] != "" else 0)):
            print(f"  {r['代码']} {r['名称'][:8]:<9} 规模{r['规模_亿元']:>7.0f} "
                  f"申赎{r['申赎额_亿元']:+7.1f} 份额{r['份额变化%']:+6.2f}% "
                  f"价{r['收盘价变化%']:+6.2f}% [{r['信号']}]")
    else:
        print(f"📌 首日基准记录（{share_date} 收盘后状态）：明早运行第二次即可对比得出下一归属日的申购情况")

    write_summary(rows, today, share_date, stamp, base_sdate, tot_px, tot_sh, t_flow, t_dsh)
    return rows


def write_summary(rows, today, share_date, stamp, base_sdate, tot_px, tot_sh, t_flow, t_dsh):
    """精简 Markdown 摘要（自动化任务只读这个，不碰大 HTML）"""
    out = BASE + f"/宽基ETF规模_最新摘要_{today}.md"
    has_base = bool(base_sdate)
    dev_max = max(r["交叉验证偏差%"] for r in rows)

    L = [f"# 宽基ETF规模日报 · 抓取 {today}", ""]
    if has_base:
        if t_flow > 0:
            head = f"资金净流入：{share_date} 真实申购 {t_flow:+,.1f} 亿"
        elif t_flow < 0:
            head = f"资金净流出：{share_date} 真实赎回 {t_flow:+,.1f} 亿"
        else:
            head = f"资金基本持平：{share_date} 申赎 {t_flow:+,.1f} 亿"
    else:
        head = f"首日基准记录：份额归属日 {share_date}，共 {tot_sh:,.1f} 亿份 / {tot_px:,.0f} 亿元已入库；下次运行起输出申赎对比"
    L += [f"**结论**：{head}", ""]
    L.append(f"- 份额归属日：{share_date}（ETF份额 T+1，交易所次日早8:30披露上一交易日份额）")
    L.append(f"- 总规模：{tot_px:,.0f} 亿（{share_date} 收盘价口径）· 总份额 {tot_sh:,.1f} 亿份")
    if has_base:
        L.append(f"- ★ {share_date} 真实申赎额：**{t_flow:+,.1f} 亿**（vs {base_sdate}）")
        L.append(f"　计算式：(本次份额 − {base_sdate}份额) × {base_sdate}收盘价，价格波动已隔离")
        L.append(f"- 份额净变化：{t_dsh:+,.1f} 亿份")
        n_buy = sum(1 for r in rows if r["信号"] == "抄底流入")
        n_chase = sum(1 for r in rows if r["信号"] == "追高流入")
        n_out = sum(1 for r in rows if r["信号"] == "流出")
        n_flat = sum(1 for r in rows if r["信号"] == "持平")
        L.append(f"- 信号分布：抄底流入 {n_buy} / 追高流入 {n_chase} / 流出 {n_out} / 持平 {n_flat}")
    L.append(f"- 交叉验证偏差最大：{dev_max:.4f}%（盘中运行时市值为实时值，偏差大属预期；早9:00运行时应 <0.1%）")
    L.append(f"- 抓取时间：{stamp}")
    L += ["", "## 9只明细", "",
          "| 代码 | 名称 | 收盘价 | 份额(亿份) | 份额% | 规模(亿) | 申赎额(亿) | 信号 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: -(x["申赎额_亿元"] if x["申赎额_亿元"] != "" else 0)):
        flow = "—" if r["申赎额_亿元"] == "" else f'{r["申赎额_亿元"]:+.1f}'
        dsh = "—" if r["份额变化%"] == "" else f'{r["份额变化%"]:+.2f}%'
        L.append(f'| {r["代码"]} | {r["名称"][:8]} | {r["收盘价"]:.3f} | {r["份额_亿份"]:,.1f} | '
                 f'{dsh} | {r["规模_亿元"]:,.0f} | {flow} | {r["信号"]} |')
    L += ["", "## 口径",
          "★ 前一日真实申赎额 = (本次份额 − 上次份额) × 上次收盘价 —— 剔除价格影响的纯资金进出",
          "信号以份额变动为准：抄底流入=份额增+价跌 / 追高流入=份额增+价涨 / 流出=份额减 / 持平=份额变化率≤0.3%",
          "", "## 边界",
          f"- ETF 份额 T+1 披露，{share_date} 的份额今早 8:30 后才可拿到；报告反映的是上一交易日申赎，非今日盘中动向",
          "- 「主力」指 ETF 一级市场申赎资金，不等同二级市场主力席位",
          "- 月度曲线历史点为季末线性插值（基金规模法定按季披露）",
          "- 数据源：东财 push2（f84份额/f116市值）+ push2his 日K收盘价"]
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print(f"[摘要] {out}")


# ---------------- HTML ----------------
def build_html(rows, today, share_date, stamp, base_sdate, tot_px, tot_sh, t_flow, t_dsh):
    ec = open(ECHARTS, encoding="utf-8").read()
    has_base = bool(base_sdate)

    n_buy = sum(1 for r in rows if r["信号"] == "抄底流入")
    n_chase = sum(1 for r in rows if r["信号"] == "追高流入")
    n_out = sum(1 for r in rows if r["信号"] == "流出")

    # 申赎额柱状图（有基准才渲染）
    bar_html = ""
    bar_script = ""
    if has_base:
        order = sorted(rows, key=lambda x: x["申赎额_亿元"])
        bar_names = [f'{r["名称"][:6]}({r["代码"]})' for r in order]
        flow_vals = [r["申赎额_亿元"] for r in order]
        baropt = {
            "backgroundColor": "transparent", "animation": False,
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"},
                        "backgroundColor": "rgba(24,28,36,.96)", "borderColor": "#3a4250",
                        "textStyle": {"color": "#e8ecf2", "fontSize": 12}},
            "grid": {"left": 180, "right": 86, "top": 20, "bottom": 34},
            "xAxis": {"type": "value", "axisLine": {"lineStyle": {"color": "#4a5260"}},
                      "axisLabel": {"color": "#9aa3b2", "fontSize": 11, "splitNumber": 4},
                      "splitLine": {"lineStyle": {"color": "#262c36"}}},
            "yAxis": {"type": "category", "data": bar_names,
                      "axisLine": {"lineStyle": {"color": "#4a5260"}},
                      "axisLabel": {"color": "#c8d0dc", "fontSize": 11.5, "margin": 10}},
            "series": [{"name": f"{share_date} 申赎额(亿)", "type": "bar", "barWidth": "55%",
                        "data": [{"value": v,
                                  "itemStyle": {"color": "#f04a5a" if v >= 0 else "#2ebd85"},
                                  "label": {"show": True, "position": "right" if v >= 0 else "left",
                                            "color": "#c8d0dc", "fontSize": 10.5,
                                            "formatter": ("+" if v >= 0 else "") + f"{v:.1f}"}}
                                 for v in flow_vals]}],
        }
        bar_html = (f'<div class="card"><h2>{share_date} 真实申赎额 · vs {base_sdate}'
                    f'<span class="hint">单位：亿元 ｜ 红=净申购 绿=净赎回 ｜ 份额差×{base_sdate}收盘价，已剔除价格影响</span></h2>'
                    f'<div id="barchart"></div></div>')
        bar_script = ("var bc=echarts.init(document.getElementById('barchart'),null,{renderer:'canvas'});"
                      f"bc.setOption({json.dumps(baropt, ensure_ascii=False)});"
                      "window.addEventListener('resize',function(){bc.resize()});")

    # 月度折线（末点替换为最新规模）
    mj = json.load(open(MONTH_JSON, encoding="utf-8"))
    m_series = {f["code"]: list(f["true"]) for f in mj["funds"]}
    m_total = list(mj["total_true"])
    for f in mj["funds"]:
        r = next(x for x in rows if x["代码"] == f["code"])
        m_series[f["code"]][-1] = r["规模_亿元"]
    m_total[-1] = round(tot_px, 2)

    ss = []
    for code in DISPLAY_ORDER:
        col = CODE_COLORS[code]
        ss.append({"name": f"{SHORT_OF[code]}({code})", "type": "line", "yAxisIndex": 0,
                   "symbol": "none", "lineStyle": {"width": 2.2 if code == "159915" else 1.7, "color": col},
                   "itemStyle": {"color": col}, "data": m_series[code],
                   "emphasis": {"focus": "series", "lineStyle": {"width": 3.5}}})
    ss.append({"name": "总规模(右轴)", "type": "line", "yAxisIndex": 1, "symbol": "none",
               "lineStyle": {"width": 3, "color": "#ffd700", "type": "dashed"},
               "itemStyle": {"color": "#ffd700"}, "data": m_total, "z": 10,
               "emphasis": {"focus": "series"}})
    lineopt = {
        "backgroundColor": "transparent", "animation": False,
        "legend": {"type": "plain", "bottom": 30, "left": "center", "right": "auto",
                   "textStyle": {"color": "#c8d0dc", "fontSize": 11.5}, "itemWidth": 20,
                   "itemHeight": 9, "itemGap": 14},
        "tooltip": {"trigger": "axis", "backgroundColor": "rgba(24,28,36,.96)",
                    "borderColor": "#3a4250", "textStyle": {"color": "#e8ecf2", "fontSize": 12}},
        "grid": {"left": 66, "right": 84, "top": 26, "bottom": 104},
        "xAxis": {"type": "category", "data": [m[:7] for m in mj["months"]],
                  "axisLine": {"lineStyle": {"color": "#4a5260"}},
                  "axisLabel": {"color": "#9aa3b2", "fontSize": 10, "interval": 2, "rotate": 30,
                                "showMinLabel": True, "showMaxLabel": True}},
        "yAxis": [
            {"type": "value", "name": "单只(亿)", "nameTextStyle": {"color": "#9aa3b2", "fontSize": 10},
             "axisLabel": {"color": "#9aa3b2", "fontSize": 10},
             "splitLine": {"lineStyle": {"color": "#262c36"}}},
            {"type": "value", "name": "总(亿)", "nameTextStyle": {"color": "#d8c069", "fontSize": 10},
             "axisLabel": {"color": "#d8c069", "fontSize": 10}, "splitLine": {"show": False}}],
        "dataZoom": [{"type": "inside"}, {"type": "slider", "height": 16, "bottom": 4,
                     "backgroundColor": "#1b2029", "fillerColor": "rgba(91,143,249,.18)",
                     "borderColor": "#3a4250", "handleStyle": {"color": "#5b8ff9"},
                     "textStyle": {"color": "#8f98a8"}}],
        "series": ss,
    }

    # 明细表
    SIG_CLS = {"抄底流入": "up", "追高流入": "up", "流出": "dn", "持平": "flat", "基准记录": "flat"}
    trows = []
    sort_key = (lambda x: -x["申赎额_亿元"]) if has_base else (lambda x: -x["规模_亿元"])
    for r in sorted(rows, key=sort_key):
        cls = SIG_CLS.get(r["信号"], "flat")
        st = r.get("streak", 0)
        st_txt = f'<span style="color:#f6bd16">{st}日</span>' if st >= 2 else ""
        dpx = "—" if r["收盘价变化%"] == "" else f'{r["收盘价变化%"]:+.2f}%'
        dsh = "—" if r["份额变化%"] == "" else f'{r["份额变化%"]:+.2f}%'
        flow = "—" if r["申赎额_亿元"] == "" else f'<b>{r["申赎额_亿元"]:+.1f}</b>'
        trows.append(
            f'<tr><th style="color:{CODE_COLORS.get(r["代码"], "#c8d0dc")}">{r["名称"][:7]}<br><span>{r["代码"]}</span></th>'
            f'<td>{r["收盘价"]:.3f}</td><td>{dpx}</td>'
            f'<td>{r["份额_亿份"]:,.1f}</td><td class="{cls}">{dsh}</td>'
            f'<td>{r["规模_亿元"]:,.0f}</td><td class="flow">{flow}</td>'
            f'<td><span class="tag {cls}">{r["信号"]}</span> {st_txt}</td></tr>')
    flow_tot = f'<b>{t_flow:+.1f}</b>' if has_base else "—"
    dsh_tot = f'{t_dsh:+.1f}亿份' if has_base else "—"
    trows.append(
        f'<tr class="totalrow"><th>合计<br><span>9只</span></th><td>—</td><td>—</td>'
        f'<td>{tot_sh:,.1f}</td><td>{dsh_tot}</td><td class="tot">{tot_px:,.0f}</td>'
        f'<td class="flow">{flow_tot}</td><td></td></tr>')

    # 结论
    if has_base:
        top = sorted(rows, key=lambda x: -x["申赎额_亿元"])[:3]
        txt = " / ".join(f'{r["名称"][:6]} {r["申赎额_亿元"]:+.1f}亿' for r in top)
        if t_flow > 0:
            verdict = (f"🟢 <b>资金净流入</b>：{share_date} 真实申购 <b>{t_flow:+,.1f} 亿</b>（vs {base_sdate}）。"
                       f"流入最多：{txt}。")
        elif t_flow < 0:
            verdict = (f"🔴 <b>资金净流出</b>：{share_date} 真实赎回 <b>{t_flow:+,.1f} 亿</b>（vs {base_sdate}）。"
                       f"变动最大：{txt}。")
        else:
            verdict = f"⚪ <b>资金基本持平</b>：{share_date} 申赎 {t_flow:+,.1f} 亿。"
        verdict += (f'<br><span style="color:#8f98a8;font-size:12px">'
                    f'信号分布：抄底流入 {n_buy} / 追高流入 {n_chase} / 流出 {n_out}。'
                    f'份额归属日 {share_date}（T+1，次日早8:30披露）。</span>')
        banner = (f'<div class="ok">✅ <b>已入库</b>：份额归属日 {share_date} 写入 '
                  f'`宽基ETF规模_日度.csv`，对比基准 {base_sdate}。</div>')
    else:
        verdict = (f"📌 <b>首日基准记录</b>：份额归属日 {share_date}，9只合计 {tot_sh:,.1f} 亿份 / "
                   f"{tot_px:,.0f} 亿元已入库。<b>下一次运行</b>（明早 9:00）将对比得出 {share_date} 之后"
                   f"一个交易日的真实申购情况。")
        banner = (f'<div class="ok">✅ <b>基准已入库</b>：{share_date} 份额与规模写入 '
                  f'`宽基ETF规模_日度.csv`，作为下次比对基准。</div>')

    dev_max = max(r["交叉验证偏差%"] for r in rows)
    kpi_flow = (f'<div class="kpi"><div class="l">★ {share_date} 真实申赎</div>'
                f'<div class="v {"g" if t_flow >= 0 else "r"}">{t_flow:+,.1f} 亿</div></div>'
                if has_base else
                f'<div class="kpi"><div class="l">★ 真实申赎</div>'
                f'<div class="v" style="color:#8f98a8">首日基准</div></div>')

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>宽基ETF规模日报 {today}</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#0e1116;color:#e6e9ef;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1500px;margin:0 auto;padding:18px 22px 60px}}
.card{{background:#151a22;border:1px solid #252c38;border-radius:12px;padding:16px 18px;margin-bottom:18px}}
#chart{{width:100%;height:580px}}#barchart{{width:100%;height:400px}}
.kpis{{display:flex;gap:12px;flex-wrap:wrap;margin:6px 0 4px}}
.kpi{{background:#1b212b;border:1px solid #2b3441;border-radius:10px;padding:11px 15px;min-width:170px}}
.kpi .l{{color:#8f98a8;font-size:12px}}.kpi .v{{font-size:21px;font-weight:700;margin-top:3px;color:#f2f4f8}}
.kpi .v.g{{color:#f04a5a}}.kpi .v.r{{color:#2ebd85}}.kpi .v.y{{color:#ffd700}}
h2{{font-size:15px;margin:2px 0 12px;color:#dbe2ec;display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}}
.hint{{color:#8f98a8;font-size:11.5px;font-weight:400}}
.scroll{{overflow-x:auto}}table{{border-collapse:collapse;font-size:12px;white-space:nowrap;width:100%}}
th,td{{border-bottom:1px solid #242b36;padding:7px 8px;text-align:right;color:#b8c1cf}}
thead th{{background:#1b212b;color:#9aa3b2}}
tbody th{{text-align:left;font-weight:600}}tbody th span{{color:#6f7887;font-weight:400;font-size:10px}}
td.up{{color:#f04a5a}}td.dn{{color:#2ebd85}}td.flat{{color:#8f98a8}}
td.flow{{color:#e8c96a}}
td.tot{{color:#ffd700;font-weight:600}}.totalrow th{{color:#ffd700!important}}
.tag{{display:inline-block;padding:1px 7px;border-radius:4px;font-size:11px}}
.tag.up{{background:rgba(240,74,90,.18);color:#f04a5a}}
.tag.dn{{background:rgba(46,189,133,.18);color:#2ebd85}}
.tag.flat{{background:rgba(143,152,168,.16);color:#9aa3b2}}
.concl{{background:rgba(91,143,249,.08);border-left:3px solid #5b8ff9;padding:12px 16px;border-radius:4px;color:#dbe2ec;margin:10px 0;font-size:13px;line-height:1.8}}
.ok{{background:rgba(97,221,170,.09);border-left:3px solid #61ddaa;padding:10px 14px;border-radius:4px;color:#7fe3bb;margin:10px 0;font-size:13px}}
.note{{color:#8f98a8;font-size:12px;line-height:1.9}}.note b{{color:#dbe2ec}}
</style></head><body><div class="wrap">
<div class="card">
<h2>宽基ETF规模日报 · 抓取 {today} · 份额归属日 {share_date}</h2>
<div class="kpis">
<div class="kpi"><div class="l">总规模（{share_date}收盘价）</div><div class="v y">{tot_px:,.0f} 亿</div></div>
<div class="kpi"><div class="l">总份额</div><div class="v">{tot_sh:,.1f} 亿份</div></div>
{kpi_flow}
</div>
{banner}
<div class="concl">{verdict}<br>
<span style="color:#8f98a8;font-size:12px">
抓取 {stamp} · 交叉验证偏差最大 {dev_max:.4f}%（盘中运行时市值为实时值，偏差大属预期）</span></div>
</div>
{bar_html}
<div class="card"><h2>月度规模趋势（2024-03 起）<span class="hint">单位：亿元 ｜ 末点={share_date} 快照 ｜ 黄虚线=总规模（右轴）</span></h2><div id="chart"></div></div>
<div class="card"><h2>9只明细<span class="hint">收盘价/份额均归属 {share_date}</span></h2><div class="scroll"><table><thead><tr><th>基金</th><th>收盘价</th><th>价格%</th>
<th>份额(亿份)</th><th>份额%</th><th>规模(亿元)</th><th>申赎额<br>亿</th><th>信号</th></tr></thead>
<tbody>{''.join(trows)}</tbody></table></div></div>
<div class="card note">
<b>滚动口径</b>：ETF 份额 T+1 披露（交易所次日早 8:30 公布上一交易日份额），每早 9:00 抓一次即拿到最新完整数据。<br>
· <b style="color:#e8c96a">真实申赎额 = (本次份额 − 上次份额) × 上次收盘价</b> —— 同份额口径滚动，价格波动被完全隔离，纯份额差 = 真金白银进出<br>
· 规模 = 份额 × 归属日收盘价（push2his 日K），记录与运行时刻无关<br>
<b>信号定义</b>：🟢抄底流入=份额增+价跌（越跌越买）｜🔴追高流入=份额增+价涨｜流出=份额减(净赎回)｜持平=份额变化率绝对值 ≤ {SHARE_EPS}%<br>
<b>数据来源</b>：东财 push2（f84份额/f116市值）+ push2his 日K收盘价；历史读 `宽基ETF规模_日度.csv`；月度曲线读 `宽基ETF规模_月度序列.json`（季末锚点插值）。<br>
<b>局限</b>：① 报告反映上一交易日申赎，非当日盘中动向；② 「主力」指 ETF 一级市场申赎资金，不等同二级市场主力席位；③ 月度历史点为季末线性插值。
</div></div>
<script>{ec}</script><script>
var c=echarts.init(document.getElementById('chart'),null,{{renderer:'canvas'}});
c.setOption({json.dumps(lineopt, ensure_ascii=False)});
window.addEventListener('resize',function(){{c.resize()}});
{bar_script}
</script></body></html>"""


if __name__ == "__main__":
    run()
