# -*- coding: utf-8 -*-
"""成交额选股 — 单文件一体化（自 daily_pick.py + daily_checklist.py 抽取合并）

用法：
    python daily_top20_single.py                 # 输出到脚本同级 output/ 目录
    python daily_top20_single.py <输出目录>       # 指定输出目录（可选）

依赖：仅 requests（pip install requests），其余全部标准库。
数据源：东方财富 push2（成交额排行榜 + 实时行情）+ datacenter-web F10（主要财务指标）。

流程：
  1. 拉成交额 Top50（成交量前100、市值≥200亿 → 按成交额重排取前50）
  2. 硬过滤：剔除科创板 68 / 北交所 8、4 / ST / 停牌
  3. 逐只抓：push2 实时（PE_TTM = f164）+ F10 最新报告期（ROE/负债率/净利增速/毛利率/净利率）
  4. 三维评分（PE估值 + 风险 + 成长，各 1-5 分，满分 15）
  5. 行业加权（SECTOR_BONUS）+ 增速质量加减分 → 二次过滤（PE<100/ROE≥2%/负债<80%）→ adj_score Top20
  6. 6 关 Checklist（5 关★自动评分）→ 总分排序：Top5 通过 / 6-9 关注池 / 其余未通过
  7. 输出 3 份文件（同日覆盖）：
     - YYYY-MM-DD_1_top50_filtered.json
     - YYYY-MM-DD_2_top20_scored.json
     - YYYY-MM-DD_3_top20_checklist.md
  8. 观察池更新：Top5 **连续 2 个交易日**在榜才写入 watch_pool.json
     （2026-11-11 老大钦定；连续天数见 top5_streak.json；**最多 10 条**，超出按 added_at 淘汰最旧的）
     **无主动出池（2026-12-04 老大钦定 · 撤销 streak 出池）**：
     票一旦入池就留着，不因 streak 归零而出池；容量上限 10，超出按 added_at 倒序挤掉最旧的。
     streak 一律用 daily_top5 历史**重算**（修陈旧字段）但**不用于出池**；空跑（无实时数据）时跳过池变更。
     每条记录带 **入池次数** 字段（累计首次达到 streak>=2 的次数，断档后重新达标再 +1），
     由 pool_streak.compute_entry_counts() 从 daily_top5 历史回溯，供 Step2 买卖建议表展示。
"""

# 独立版:2026-12-18 从 sixFactor 抽出,仅依赖 requests,路径指向本模块目录
import json
import time
import sys
from datetime import datetime
from pathlib import Path
from collections import Counter

import requests

# Windows 控制台 GBK 编码兼容
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 东财为国内站点，禁用环境代理（trust_env=False），避免残留的
# HTTP_PROXY 指向未启动的本地代理（如 127.0.0.1:7892）导致连接失败
SESSION = requests.Session()
SESSION.trust_env = False

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "*/*",
    "Referer": "https://quote.eastmoney.com/",
}

# 默认输出目录：脚本所在目录下的 output\（可用命令行参数覆盖）
DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "output"

# ===== 东方财富排行榜 =====
EM_RANK_URL = "https://push2.eastmoney.com/api/qt/clist/get"
EM_RANK_PARAMS = {
    "pn": 1, "pz": 200, "po": 1, "np": 1, "fltt": 2, "invt": 2,
    "fid": "f5",
    "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+m:1+t:2",
    "fields": "f12,f14,f2,f3,f5,f6,f20,f21",
}


# ============ Step 1: 拉 Top50 成交额 ============
def fetch_top50(pages=10, min_mcap=200, top_n=50):
    """按成交量降序取前100，本地按成交额重排序，取前 top_n"""
    seen, all_rows = set(), []
    for p in range(1, pages + 1):
        params = dict(EM_RANK_PARAMS)
        params["pn"] = p
        params["pz"] = 200
        r = SESSION.get(EM_RANK_URL, params=params, headers=HEADERS, timeout=15)
        r.raise_for_status()
        diff = (r.json().get("data") or {}).get("diff") or []
        for row in diff:
            try:
                code = str(row.get("f12", "")).zfill(6)
                if code in seen:
                    continue
                if str(row.get("f2", "-")) == "-":
                    continue
                price = float(row.get("f2", 0))
                mkt_cap_yi = float(row.get("f20", 0) or 0) / 1e8
                if mkt_cap_yi < min_mcap:
                    continue
                seen.add(code)
                all_rows.append({
                    "code": code,
                    "name": row.get("f14", ""),
                    "price": price,
                    "change_pct": float(row.get("f3", 0)),
                    "volume_shou": float(row.get("f5", 0)),
                    "amount_yuan": float(row.get("f6", 0) or 0),
                    "amount_yi": float(row.get("f6", 0) or 0) / 1e8,
                    "mkt_cap_yi": mkt_cap_yi,
                })
            except (ValueError, TypeError):
                continue
    all_rows.sort(key=lambda r: r["volume_shou"], reverse=True)
    all_rows = all_rows[:100]
    all_rows.sort(key=lambda r: r["amount_yuan"], reverse=True)
    return all_rows[:top_n]


# ============ Step 2: 硬过滤 ============
def hard_filter(rows):
    """排除科创板(68)/北交所(8/4)/ST/停牌(price<=0)"""
    kept, excluded = [], []
    for r in rows:
        code, name, price = r["code"], r["name"], r.get("price", 0)
        if code.startswith("68"):
            excluded.append((code, name, "科创板")); continue
        if code.startswith(("8", "4")) and not code.startswith(("00", "6")):
            excluded.append((code, name, "北交所")); continue
        if "ST" in name.upper():
            excluded.append((code, name, "ST")); continue
        if price is None or price <= 0:
            excluded.append((code, name, "停牌")); continue
        kept.append(r)
    return kept, excluded


# ============ Step 3: 抓指标（push2 实时 + F10 财务）============
def em_market_prefix(code):
    if code.startswith(("60", "68", "90", "11", "13")):
        return "1"
    return "0"


def fetch_realtime(code):
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    secid = f"{em_market_prefix(code)}.{code}"
    fields = "f43,f48,f57,f58,f162,f163,f164,f165,f167,f168,f169,f170,f171,f173,f191,f192"
    try:
        r = SESSION.get(url, params={"secid": secid, "fields": fields, "invt": 2, "fltt": 2},
                        headers=HEADERS, timeout=8)
        return r.json().get("data") or {}
    except Exception as e:
        return {"error": str(e), "code": code}


def fetch_finance_main(code):
    url = "http://datacenter-web.eastmoney.com/api/data/get"
    sec_code = f"{code}.SH" if code.startswith(("60", "68", "90")) else f"{code}.SZ"
    params = {
        "type": "RPT_F10_FINANCE_MAINFINADATA",
        "sty": "APP_F10_MAINFINADATA",
        "filter": f'(SECUCODE="{sec_code}")',
        "p": "1", "ps": "5", "st": "REPORT_DATE", "sr": "-1",
    }
    try:
        r = SESSION.get(url, params=params, headers=HEADERS, timeout=8)
        result = (r.json().get("result") or {})
        return {"cols": result.get("cols") or [], "rows": (result.get("data") or [])[:8]}
    except Exception as e:
        return {"error": str(e), "code": code}


# ============ Step 4: 三维评分（PE + 风险 + 成长）============
def get_value(d, *keys):
    for k in keys:
        if d and k in d and d[k] is not None:
            try:
                return float(d[k])
            except (ValueError, TypeError):
                continue
    return None


def score_one(item):
    """单只股票：PE + 风险(ROE+负债) + 成长(净利润同比)"""
    rt = item.get("realtime", {})
    fin = item.get("finance", {})
    rows = (fin.get("rows") or [])
    latest = rows[0] if rows else {}

    pe_ttm = get_value(rt, "f164")
    roe = get_value(latest, "ROEJQ")
    debt = get_value(latest, "ZCFZL")
    yoy_np = get_value(latest, "PARENTNETPROFITTZ")
    gross_margin = get_value(latest, "XSMLL")
    net_margin = get_value(latest, "XSJLL")

    # PE 评分
    if pe_ttm is None or pe_ttm <= 0 or pe_ttm > 200:
        s_pe, t_pe = 1, "无TTM PE或极端高估"
    elif pe_ttm < 10:
        s_pe, t_pe = 5, "极低估"
    elif pe_ttm < 15:
        s_pe, t_pe = 4, "低估"
    elif pe_ttm < 20:
        s_pe, t_pe = 3, "合理"
    elif pe_ttm < 30:
        s_pe, t_pe = 2, "偏高"
    else:
        s_pe, t_pe = 1, "高估"

    # 风险评分
    if roe is None and debt is None:
        s_risk, t_risk = 1, "无数据"
    elif roe is not None and roe > 20 and debt is not None and debt < 40:
        s_risk, t_risk = 5, "ROE>20%且负债<40%"
    elif (roe is not None and roe > 15) or (debt is not None and debt < 50):
        s_risk, t_risk = 4, "ROE>15%或负债<50%"
    elif roe is not None and roe > 10:
        s_risk, t_risk = 3, "ROE>10%"
    elif roe is not None and 5 <= roe <= 10:
        s_risk, t_risk = 2, "ROE 5-10%"
    elif roe is not None and roe < 5:
        s_risk, t_risk = 1, "ROE<5%"
    elif debt is not None and debt > 70:
        s_risk, t_risk = 1, "负债>70%"
    else:
        s_risk, t_risk = 2, "其他"

    # 成长评分
    if yoy_np is None:
        s_grow, t_grow = 1, "无数据"
    elif yoy_np > 50:
        s_grow, t_grow = 5, "增速>50%"
    elif yoy_np > 30:
        s_grow, t_grow = 4, "增速30-50%"
    elif yoy_np > 15:
        s_grow, t_grow = 3, "增速15-30%"
    elif yoy_np > 5:
        s_grow, t_grow = 2, "增速5-15%"
    else:
        s_grow, t_grow = 1, "增速<5%或负增长"

    return {
        "pe_ttm": pe_ttm, "roe": roe, "debt_ratio": debt, "yoy_np": yoy_np,
        "gross_margin": gross_margin, "net_margin": net_margin,
        "score_pe": s_pe, "tag_pe": t_pe,
        "score_risk": s_risk, "tag_risk": t_risk,
        "score_grow": s_grow, "tag_grow": t_grow,
        "total_score": s_pe + s_risk + s_grow,
    }


# ============ Step 5: 行业分散加权 → Top20 ============
SECTOR_BONUS = {
    "医药": 3.0, "科技/电子": 2.5, "新能源/制造": 1.5,
    "金融/传媒": 1.5, "玻纤/材料": 1.5, "工业/材料": 1.0,
    "有色/资源": 0.0,
}


def sector_of(name, code):
    """关键词匹配，无硬编码股票名单"""
    n = name
    if any(k in n for k in ("矿业", "钴业", "钨业", "稀土", "铜业", "钼业", "锌", "锗", "铝业", "资源")):
        return "有色/资源"
    if "巨石" in n or "玻纤" in n:
        return "玻纤/材料"
    if any(k in n for k in ("科技", "通讯", "光电", "微电", "芯", "电子", "富联", "精密", "立讯", "通富", "长电", "华天", "方正")):
        return "科技/电子"
    if any(k in n for k in ("医药", "药业", "康龙", "药明", "恒瑞")):
        return "医药"
    if any(k in n for k in ("风", "光伏", "锂", "多氟", "新源", "绿能", "新能")):
        return "新能源/制造"
    if any(k in n for k in ("传媒", "证券", "银行", "财富", "保险")):
        return "金融/传媒"
    return "工业/材料"


def passes(r):
    """硬性质量过滤"""
    pe = r.get("pe_ttm") or 0
    roe = r.get("roe") or 0
    debt = r.get("debt_ratio") or 0
    if pe <= 0 or pe > 100:
        return False
    if roe < 2:
        return False
    if debt > 80:
        return False
    return True


# ============ Step 6: 6 关 Checklist 自动评估 ============
def auto_check(r):
    """5 关均由财务指标自动算 ★1-5"""
    pe = r.get("pe_ttm") or 0
    roe = r.get("roe") or 0
    debt = r.get("debt_ratio") or 0
    growth = r.get("yoy_np") or 0
    gm = r.get("gross_margin")
    nm = r.get("net_margin")

    # 1. 好生意：ROE 主导
    if roe >= 20:
        good = 5
    elif roe >= 15:
        good = 4
    elif roe >= 10:
        good = 3
    elif roe >= 5:
        good = 2
    else:
        good = 1

    # 2. 护城河：毛利率 / 净利率
    if gm is not None:
        if gm >= 40 and nm is not None and nm >= 15:
            moat = 5
        elif gm >= 30:
            moat = 4
        elif gm >= 20:
            moat = 3
        elif gm >= 10:
            moat = 2
        else:
            moat = 1
    else:
        # 无毛利率时退化用 ROE+负债率
        if roe >= 15 and debt < 50:
            moat = 4
        elif roe >= 10 and debt < 60:
            moat = 3
        else:
            moat = 2

    # 3. 管理层：ROE 与 增速 的一致性
    if growth >= 30 and roe >= 10:
        mgmt = 4
    elif growth >= 15 and roe >= 5:
        mgmt = 3
    elif roe >= 5:
        mgmt = 3
    else:
        mgmt = 2

    # 4. 安全边际：PE（TTM）越低分越高
    if pe <= 0 or pe > 200:
        margin = 1
    elif pe < 10:
        margin = 5
    elif pe < 15:
        margin = 4
    elif pe < 20:
        margin = 3
    elif pe < 30:
        margin = 2
    else:
        margin = 1

    # 5. 能力圈：稀缺行业加成
    sector = r.get("sector", "")
    if sector in ("医药", "科技/电子"):
        understand = 4
    else:
        understand = 3

    return {"understand": understand, "good": good, "moat": moat,
            "mgmt": mgmt, "margin": margin, "total": understand + good + moat + mgmt + margin}


def auto_note(r):
    """自动生成一句话判断（无硬编码）"""
    pe = r.get("pe_ttm") or 0
    roe = r.get("roe") or 0
    debt = r.get("debt_ratio") or 0
    growth = r.get("yoy_np") or 0
    sector = r.get("sector", "")
    parts = []
    if pe < 15:
        parts.append("低估值")
    elif pe > 50:
        parts.append("PE 偏贵")
    if roe >= 15:
        parts.append("ROE 优秀")
    elif roe < 3:
        parts.append("ROE 弱")
    if debt > 70:
        parts.append("负债偏高")
    elif debt < 30:
        parts.append("负债健康")
    if growth > 100:
        parts.append("高增(警惕低基数)")
    elif 10 <= growth <= 80:
        parts.append("稳健增长")
    elif growth < 5:
        parts.append("增长乏力")
    summary = "、".join(parts) if parts else "数据中规中矩"
    return f"[{sector}] {summary}（自动评估，参考 stock-analyst 深度调研）"


# ============ Markdown 报告渲染 ============
def render_checklist_md(today, qt, chosen, results, passed, watched, failed):
    PASS_TOP_N = len(passed)
    sec_counter = Counter(r["sector"] for r in chosen)
    sector_dist = "、".join(f"{k} {v}家" for k, v in sec_counter.most_common())

    L = []
    L.append(f"# 成交额选股 — Top20 巴菲特 6 关 Checklist（{today}）\n")
    L.append(f"**数据时间**：{qt}")
    L.append(f"**数据源**：东方财富 push2（实时行情）+ F10 主要财务指标（最新报告期）")
    L.append(f"**筛选流程**：Top50（成交额）→ 硬过滤（科创/北交/ST/停牌 + PE<100/ROE≥2%/负债<80%）→ 行业分散加权 → Top20")
    L.append(f"**行业分布**：{sector_dist}\n")
    L.append("---\n")

    # 一、Top20 总览
    L.append("## 一、Top20 总览\n")
    L.append("| # | 代码 | 名称 | PE | ROE% | 负债% | 增速% | adj_score | 行业 |")
    L.append("|---|------|------|----|------|-------|-------|-----------|------|")
    for i, r in enumerate(chosen, 1):
        L.append(f"| {i} | {r['code']} | {r['name']} | {r['pe_ttm']:.1f} | {r['roe']:.1f} | "
                 f"{r['debt_ratio']:.1f} | {r['yoy_np']:.1f} | {r['adj_score']:.1f} | {r['sector']} |")
    L.append("\n---\n")

    # 二、6 关 Checklist 评分
    L.append("## 二、6 关 Checklist 评分（★1-5，按总分排序）\n")
    L.append("| 排序 | 股票 | 能力圈 | 好生意 | 护城河 | 管理层 | 安全边际 | 总分 | 结论 |")
    L.append("|------|------|--------|--------|--------|--------|----------|------|------|")
    for i, (r, chk) in enumerate(results, 1):
        mark = "✅ 通过" if i <= PASS_TOP_N else ("⚠️ 关注" if i <= PASS_TOP_N + len(watched) else "❌ 未通过")
        L.append(f"| {i} | {r['name']} ({r['code']}) | "
                 f"{'★' * chk['understand']} | {'★' * chk['good']} | {'★' * chk['moat']} | "
                 f"{'★' * chk['mgmt']} | {'★' * chk['margin']} | **{chk['total']}/25** | {mark} |")
    L.append("\n---\n")

    # 三、核心判断速览
    L.append("## 三、核心判断速览（通过名单）\n")
    for r, chk in passed:
        L.append(f"- **{r['name']} ({r['code']})** {chk['total']}/25｜PE {r['pe_ttm']:.1f} / "
                 f"ROE {r['roe']:.1f}% / 负债 {r['debt_ratio']:.1f}% / 增速 {r['yoy_np']:.1f}%｜{chk['note']}")
    L.append("\n---\n")

    # 四、Checklist 通过名单 Top5
    L.append(f"## 四、Checklist 通过名单（Top{PASS_TOP_N}）\n")
    L.append("| 排名 | 股票 | 代码 | PE | 总分 | 核心判断 | 仓位建议 |")
    L.append("|------|------|------|-----|------|---------|---------|")
    for rank, (r, chk) in enumerate(passed, 1):
        pos = "5-8%" if rank == 1 else "3-5%"
        L.append(f"| Top{rank} | {r['name']} | {r['code']} | {r['pe_ttm']:.1f} | "
                 f"{chk['total']}/25 | {chk['note']} | {pos} |")
    L.append("\n### 关注池（不立即买，等回调或确认）\n")
    L.append("| 排名 | 股票 | 代码 | 总分 | 关键看点 |")
    L.append("|------|------|------|------|---------|")
    for i, (r, chk) in enumerate(watched, 1):
        rank = i + PASS_TOP_N
        L.append(f"| {rank} | {r['name']} | {r['code']} | {chk['total']} | {chk['note']} |")
    L.append("\n### 未通过（自动剔除）\n")
    if failed:
        L.append("、".join(f"{r['name']}({chk['total']})" for r, chk in failed))
    else:
        L.append("（无）")
    L.append("\n\n---\n")

    # 五、关键洞察
    L.append("## 五、关键洞察\n")
    L.append(f"1. **行业分散**：本轮 Top20 行业分布为 {'、'.join(f'{k} {v}' for k, v in sec_counter.most_common())}，加权后避免单一板块扎堆。")
    L.append("2. **质量加权**：SECTOR_BONUS（医药+3、科技+2.5、新能源+1.5、金融+1.5、玻纤+1.5、工业+1、有色+0）+ 增速质量加减分，周期顶部风险高的资源股自然排在后段。")
    L.append("3. **硬过滤**：科创板/北交所/ST/停牌先行剔除，PE>100 / ROE<2% / 负债>80% 二次剔除。")
    L.append(f"4. **通过规则**：6 关总分排序取 Top{PASS_TOP_N} 为通过名单，第 {PASS_TOP_N+1}-{PASS_TOP_N+len(watched)} 名进关注池。\n")

    # 六、数据纪律
    L.append("## 六、数据纪律\n")
    L.append(f"- **数据时间锚**：实时行情 {qt}（东方财富 push2）；财务数据为 F10 最新报告期")
    L.append("- **数据源**：东方财富 push2 + F10（公开权威）")
    L.append("- **估值参考**：PE_TTM 来自 push2 f164 字段")
    L.append("- **CHECKS 评分规则**：5 关均**由财务指标自动计算**（好生意=ROE / 护城河=毛利率+ROE / 管理层=ROE+增速 / 安全边际=PE / 能力圈=行业稀缺度）")
    L.append("- **评估限制**：护城河/管理层为指标近似评估，**非 stock-analyst 深度调研**")
    if passed:
        names = "、".join(f"{r['name']}({chk['total']}/25)" for r, chk in passed)
        L.append(f"- **建议**：通过名单 {names} 如需建仓依据，建议让 stock-analyst 出深度报告\n")
    L.append("---\n")

    # 七、一句话总结
    L.append("## 一句话总结\n")
    if passed:
        t1 = passed[0]
        others = "、".join(f"{r['name']}({chk['total']}/25)" for r, chk in passed[1:])
        L.append(f"**Top1 = {t1[0]['name']} ({t1[0]['code']})** —— 总分 {t1[1]['total']}/25 居首；"
                 f"次选 {others}。关注池 {len(watched)} 只等回调或基本面确认，其余 {len(failed)} 只未通过自动剔除。")
    else:
        L.append("Top20 中无达标标的，需降低标准或等新数据。")

    return "\n".join(L)


# ============ Step 7: 观察池（Top5 → watch_pool.json，最多 10 条，按加入时间倒序）============
POOL_FILE = Path(__file__).resolve().parent / "data" / "pool" / "watch_pool.json"  # 观察股池：六指标计算绘图.py 三池合并读取
POOL_MAX = 10          # 2026-12-04 老大钦定：上限 15 → 10
POOL_TOP_N = 5


def _load_held_codes() -> set:
    """读持仓台账，取当前有持仓的代码集合（保留给其他脚本用）。"""
    buy_file = Path(__file__).resolve().parent / "data" / "pool" / "buy_stock.json"
    if not buy_file.exists():
        return set()
    try:
        raw = json.loads(buy_file.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  ⚠️ 持仓台账读取失败: {e}", file=sys.stderr)
        return set()
    trades = raw.get("trades") or {}
    if isinstance(trades, dict):
        return {str(v.get("code") or k).split("@")[0] for k, v in trades.items()}
    return set()


def update_pool(results, now_str, dry_run=False):
    """把本次筛选 Top5 写入观察池。

    2026-11-11 老大钦定（重构 S1）：**连续两天都在 Top5 的，才写入观察池**
    - streak 由 pool_streak.update_streak() 按交易日维护
    - 今日 Top5 且 streak == 1 → 不入池（仅累计连续天数）
    - 今日 Top5 且 streak >= 2 → 入池，added_at = 首次连续达标日
    - 已在池内的票 → 刷新 streak，**不动 added_at**（不再无限续命）

    2026-12-04 老大钦定（**撤销出池规则** · 回到原逻辑）：
    - ❌ 撤销：streak==0 且无持仓 → 出池。
      原因（老大原话）：出池规则用 streak 筛，池里留下的全是"连续在榜"的票，
      而连续在榜意味着基本面稳 = 走势稳 → **入池的都是大涨或大跌的票**，
      跟六指标要找的「冰点反抽」完全错位，**很难触发买入信号**。
    - ✅ 恢复原逻辑：**没有主动出池**，只按容量上限淘汰。
    - 容量上限 **15 → 10**：超过 10 只时按 `added_at` 倒序挤掉最旧的。
    - 新增字段 **`入池次数`**：该票累计「连续 2 天进 Top5 达标」的次数，
      从 `daily_top5` 历史回溯计算（断档后重新达标再 +1），
      用于第二步买卖建议表展示。
    - streak 字段仍以 daily_top5 历史**重算**为准（修陈旧字段，但**不用于出池**）。
    - **空跑保护**：skipped=True（盘前无实时数据）时不做任何池变更。

    返回 (新增名单, 刷新名单, 容量淘汰名单, 暂不入池名单, streak明细)
    """
    import pool_streak

    today = datetime.strptime(now_str[:10], "%Y-%m-%d").date()
    top5_codes = [r["code"] for r, _ in results[:POOL_TOP_N]]
    streaks, streak_info = pool_streak.update_streak(top5_codes, today)

    # 入池次数：从 daily_top5 历史回溯累计「首次达到 streak>=2」的次数
    entry_counts = pool_streak.compute_entry_counts(streak_info.get("daily_top5") or {}, today)

    pool = []
    if POOL_FILE.exists():
        try:
            pool = json.loads(POOL_FILE.read_text(encoding="utf-8")).get("stocks") or []
        except Exception as e:
            print(f"  ⚠️ 股池文件读取失败，将重建: {e}", file=sys.stderr)

    by_code = {s.get("code"): s for s in pool if s.get("code")}
    added, updated, pending = [], [], []

    # ===== 空跑保护：Top5 为空（盘前无实时数据）→ 不做任何池变更 =====
    empty_run = bool(streak_info.get("skipped"))
    if empty_run:
        print("  ⚠️ 空跑（无实时数据）：观察池不做变更", file=sys.stderr)

    # ===== streak 字段刷新（实算，不用于出池）=====
    if not empty_run:
        for code, s in by_code.items():
            s["streak"] = streaks.get(code, 0)
            s["入池次数"] = entry_counts.get(code, 0)

    for i, (r, chk) in enumerate(results[:POOL_TOP_N], 1):
        code = r["code"]
        streak = streaks.get(code, 1)
        in_pool = code in by_code

        # 入池门槛：连续 2 天 Top5；已在池内的票不受此门槛限制
        if not in_pool and streak < pool_streak.STREAK_REQUIRED:
            pending.append(f"{r['name']}({streak})")
            continue

        entry = {
            "code": r["code"],
            "name": r["name"],
            "added_at": now_str,          # 加入自选时间（已在池内的票保持原值，见下）
            "sector": r.get("sector"),
            "pe_ttm": round(r["pe_ttm"], 2) if r.get("pe_ttm") is not None else None,
            "roe": round(r["roe"], 2) if r.get("roe") is not None else None,
            "debt_ratio": round(r["debt_ratio"], 2) if r.get("debt_ratio") is not None else None,
            "yoy_np": round(r["yoy_np"], 2) if r.get("yoy_np") is not None else None,
            "checklist_total": chk["total"],
            "rank": i,
            "note": chk["note"],
        }
        if r["code"] in by_code:
            # 已在池内：保持原 added_at（不再无限续命），只刷新基本面信息 + streak
            old_added = by_code[r["code"]].get("added_at", now_str)
            entry["added_at"] = old_added
            entry["streak"] = streak
            entry["入池次数"] = entry_counts.get(code, 0)
            by_code[r["code"]].update(entry)
            updated.append(r["name"])
        else:
            entry["streak"] = streak
            entry["入池次数"] = entry_counts.get(code, 0)
            by_code[r["code"]] = entry
            added.append(r["name"])

    stocks = sorted(by_code.values(), key=lambda s: s.get("added_at", ""), reverse=True)
    dropped = stocks[POOL_MAX:]
    stocks = stocks[:POOL_MAX]

    payload = {
        "updated_at": now_str,
        "max": POOL_MAX,
        "count": len(stocks),
        "_入场规则": f"连续 {pool_streak.STREAK_REQUIRED} 个交易日进 Top5 才入池(2026-11-11 老大钦定)",
        "_出池规则": "无主动出池；超过容量上限 10 时按 added_at 倒序淘汰最旧的(2026-12-04 老大钦定)",
        "_入池次数口径": "streak 由 <2 首次达到 >=2 记 1 次，断档后重新达标再 +1；"
                         "0 表示该票在 daily_top5 可回溯历史(2026-09-04 起)内从未达标，属旧格式入池",
        "stocks": stocks,
    }

    if dry_run:
        print(f"  [DRY-RUN] 观察池将变为 {len(stocks)}/{POOL_MAX}（未写盘）", file=sys.stderr)
        print(f"  [DRY-RUN] 容量淘汰 {len(dropped)} 只："
              f"{'、'.join(s.get('name', s.get('code')) for s in dropped) or '无'}", file=sys.stderr)
    else:
        POOL_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # streak 计数落盘（daily_top5 历史一并写入；空跑时不落盘，避免污染状态）
    if not streak_info.get("skipped"):
        pool_streak.save_streak(streaks, today, streak_info.get("daily_top5"))
    else:
        print(f"  ⚠️ {streak_info.get('skip_reason')}，streak 状态未变更")

    streak_detail = {r["name"]: streaks.get(r["code"], 0) for r, _ in results[:POOL_TOP_N]}
    return added, updated, dropped, pending, streak_detail


# ============ 主流程 ============
def main():
    # 参数： [输出目录(可选)] [--dry-run]
    #   --dry-run：观察池只打印出池/淘汰清单，**不写 watch_pool.json**
    argv = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry_run = "--dry-run" in sys.argv[1:]
    data_dir = Path(argv[0]).resolve() if argv else DEFAULT_DATA_DIR
    data_dir.mkdir(parents=True, exist_ok=True)

    today = datetime.now().strftime("%Y-%m-%d")
    query_time = datetime.now().isoformat()

    # Step 1
    print("Step 1: 拉 Top50 成交额...", file=sys.stderr)
    top50 = fetch_top50()
    print(f"  Top50 拉取完成", file=sys.stderr)

    # Step 2
    print("Step 2: 硬过滤...", file=sys.stderr)
    filtered, excluded = hard_filter(top50)
    print(f"  原始 {len(top50)} → 保留 {len(filtered)}，剔除 {len(excluded)}", file=sys.stderr)
    for c, n, why in excluded:
        print(f"  剔除 {c} {n} ({why})", file=sys.stderr)

    # Step 3+4
    print(f"Step 3+4: 抓指标 + 评分 ({len(filtered)} 只)...", file=sys.stderr)
    enriched = []
    for i, r in enumerate(filtered, 1):
        rt = fetch_realtime(r["code"])
        fin = fetch_finance_main(r["code"])
        item = {**r, "realtime": rt, "finance": fin}
        item.update(score_one(item))
        enriched.append(item)
        if i % 10 == 0:
            print(f"  进度 {i}/{len(filtered)}", file=sys.stderr)
        time.sleep(0.15)

    # 输出 1: top50_filtered
    out1 = data_dir / f"{today}_1_top50_filtered.json"
    out1.write_text(json.dumps({
        "query_time": query_time,
        "filter": {"step1": "东方财富成交额榜前50",
                   "step2": "硬过滤（科创/北交/ST/停牌）",
                   "step3": "F10 财务 + push2 实时",
                   "step4": "三维评分 PE+风险+成长"},
        "top50_raw": top50,
        "excluded": [{"code": c, "name": n, "reason": w} for c, n, w in excluded],
        "filtered_scored": enriched,
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[已写入] {out1}", file=sys.stderr)

    # Step 5: 加权 → Top20
    print("Step 5: 行业分散加权 → Top20...", file=sys.stderr)
    for r in enriched:
        r["sector"] = sector_of(r["name"], r["code"])
        bonus = SECTOR_BONUS.get(r["sector"], 0)
        growth = r.get("yoy_np") or 0
        roe = r.get("roe") or 0
        quality = 0
        if 5 <= growth <= 80:
            quality += 1
        elif growth > 300:
            quality -= 1
        if roe >= 15:
            quality += 0.5
        r["adj_score"] = round(r["total_score"] + bonus + quality, 2)

    candidates = [r for r in enriched if passes(r)]
    candidates.sort(key=lambda r: r["adj_score"], reverse=True)
    top20 = candidates[:20]

    print(f"  过滤后候选: {len(candidates)} 只 | 最终 Top20: {len(top20)} 只", file=sys.stderr)
    print(f"\n{'#':<3} {'代码':<7} {'名称':<10} {'PE':>6} {'ROE%':>5} {'负债%':>6} {'增速%':>7} {'原分':>4} {'加分':>5} {'行业':<12}")
    for i, r in enumerate(top20, 1):
        bonus = r["adj_score"] - r["total_score"]
        print(f"{i:<3} {r['code']:<7} {r['name']:<10} {r['pe_ttm']:>6.1f} {r['roe']:>5.1f} "
              f"{r['debt_ratio']:>6.1f} {r['yoy_np']:>7.1f} {r['total_score']:>4} {bonus:>5.2f} {r['sector']:<12}")

    print("\n=== Top20 行业分布 ===")
    for k, v in Counter(r["sector"] for r in top20).most_common():
        print(f"  {k}: {v}")

    # 输出 2: top20_scored
    out2 = data_dir / f"{today}_2_top20_scored.json"
    out2.write_text(json.dumps({
        "query_time": query_time,
        "filter": "PE<100, ROE>=2%, 负债<80%, 行业分散加权",
        "sector_bonus": SECTOR_BONUS,
        "count": len(top20),
        "candidates": top20,
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[已写入] {out2}", file=sys.stderr)

    # Step 6: 6 关 Checklist
    print("\n========== Step 6: 6 关 Checklist + 报告 ==========", file=sys.stderr)
    PASS_TOP_N = 5
    WATCH_TOP_N = 4
    results = [(r, {**auto_check(r), "note": auto_note(r)}) for r in top20]
    results.sort(key=lambda x: x[1]["total"], reverse=True)
    passed, watched, failed = [], [], []
    for i, (r, chk) in enumerate(results, 1):
        if i <= PASS_TOP_N:
            passed.append((r, chk))
        elif i <= PASS_TOP_N + WATCH_TOP_N:
            watched.append((r, chk))
        else:
            failed.append((r, chk))

    qt = query_time[:19].replace("T", " ")
    text = render_checklist_md(today, qt, top20, results, passed, watched, failed)
    out3 = data_dir / f"{today}_3_top20_checklist.md"
    out3.write_text(text, encoding="utf-8")
    print(f"[已写入] {out3}（{len(text.encode('utf-8'))} 字节）", file=sys.stderr)

    # Step 7: 观察池更新（Top5 连续 2 天才入池）
    print("\n========== Step 7: 观察池更新 ==========", file=sys.stderr)
    added, updated, dropped, pending, streak_detail = update_pool(results, qt, dry_run=dry_run)
    if dry_run:
        print("[DRY-RUN] 未写 watch_pool.json", file=sys.stderr)
    else:
        print(f"[已写入] {POOL_FILE}", file=sys.stderr)

    # 控制台交付摘要
    print("\n========== 通过名单 Top5 ==========")
    for rank, (r, chk) in enumerate(passed, 1):
        print(f"Top{rank}  {r['name']} ({r['code']})  {chk['total']}/25  PE {r['pe_ttm']:.1f}  {chk['note']}")
    print("\n关注池: " + "、".join(f"{r['name']}({chk['total']})" for r, chk in watched))
    print("未通过: " + "、".join(f"{r['name']}({chk['total']})" for r, chk in failed))

    if dry_run:
        print("\n========== [DRY-RUN] 观察池变化预览 ==========")
    else:
        pool_data = json.loads(POOL_FILE.read_text(encoding="utf-8"))
        print(f"\n========== 股池（{pool_data['count']}/{POOL_MAX}，按加入时间倒序）==========")
        print(f"{'#':<3} {'代码':<7} {'名称':<10} {'加入时间':<19} {'行业':<12} {'PE':>6} {'入池次数':>8}")
        for i, s in enumerate(pool_data["stocks"], 1):
            pe = s.get("pe_ttm") or 0
            print(f"{i:<3} {s['code']:<7} {s['name']:<10} {s['added_at']:<19} {str(s.get('sector')):<12} {pe:>6.1f} {s.get('入池次数', 0):>8}")
    msg = f"本次: 新增 {len(added)}（{'、'.join(added) if added else '无'}）| 已在池刷新 {len(updated)}（{'、'.join(updated) if updated else '无'}）"
    if pending:
        msg += f" | 连续不足2天暂不入池 {len(pending)}（{'、'.join(pending)}）"
    if dropped:
        msg += f" | 容量淘汰 {len(dropped)}（{'、'.join(d.get('name') or d.get('code') for d in dropped)}）"
    print(msg)
    if streak_detail:
        print("Top5 连续天数: " + "、".join(f"{k}={v}天" for k, v in streak_detail.items()))
    print("\n✅ 全流程完成（单文件版）")


if __name__ == "__main__":
    main()
