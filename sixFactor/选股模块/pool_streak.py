# -*- coding: utf-8 -*-
"""Top5 连续在榜计数（2026-11-11 老大钦定 · 2026-11-25 修复）

规则（老大原话：连续两天都在 top5 的，才写入观测池）：
  - 今日 Top5 且 streak == 1（首次或断档后重新进榜） → **不入池**，仅记 streak = 1
  - 今日 Top5 且 streak >= 2（连续第 2 天及以上）   → **入池**
  - 已在池内的票，今日 Top5   → 刷新 streak，**不动 added_at**（不再无限续命）
  - 已在池内的票，今日非 Top5 → streak **归零**（断一天即断连续），**票仍留在池里**直到被 15 上限淘汰

连续按**交易日**算，不是自然日：相邻两天必须是交易日历上真正相邻的交易日（周五→下周一算相邻）。

===== 2026-11-25 修复（老大钦定）=====
旧实现把「非 Top5 归零」的重置循环**整个挂在 `is_new_day` 分支内** → 同日重跑时归零与递增**双双被跳过**，
实测三个后果：
  ① 上午在 Top5、下午跌出的票 streak 不归零 → 明天重回 Top5 即 streak=2，**误达连续 2 日门槛入池**
     （实际只上榜 1 天）—— 本轮实证：兴业银锡 000426
  ② 上午不在 Top5、下午才进 Top5 的票当天拿不到 streak（停在 0）→ 明天重回 Top5 只记 1 天，
     **永远差一天进不了池** —— 本轮实证：中国铝业 601600
  ③ 盘前无实时数据（选股 0 只）时会把**全部** streak 归零

新实现：改为 **按交易日的 Top5 历史派生**
  - 状态文件持久化 `daily_top5`：{交易日: [该日 Top5 代码]}；同日重跑以**最后一次跑批**为准（覆盖）
  - streak 每次由历史**重算**：某票连续出现在最近 N 个**相邻交易日**的 Top5 里 → streak = N
  - 于是：同日重跑幂等（不重复计数）／非 Top5 必然归零（不再漏）／无数据不污染（空跑不写记录）／可审计可回溯
"""

# 独立版:2026-12-18 从 sixFactor/live 抽出,路径指向本模块目录
import json
from pathlib import Path as _Path
from datetime import date, datetime, timedelta
from pathlib import Path

STREAK_FILE = Path(__file__).resolve().parent / "data" / "pool" / "top5_streak.json"

# 入池门槛：连续 N 个交易日进 Top5
STREAK_REQUIRED = 2

# daily_top5 历史保留窗口（按「有记录的交易日」计），防状态文件无限膨胀
HISTORY_KEEP_DAYS = 60


# ============================================================
# 交易日历（akshare 优先，失败退化为工作日推断）
# ============================================================
_TRADE_DATES_CACHE = None


def _load_trade_dates() -> list:
    """取交易日列表（升序，缓存）。akshare 失败则退化为「周一至周五」近似。"""
    global _TRADE_DATES_CACHE
    if _TRADE_DATES_CACHE is not None:
        return _TRADE_DATES_CACHE
    try:
        import akshare as ak
        _TRADE_DATES_CACHE = sorted({str(x) for x in ak.tool_trade_date_hist_sina()["trade_date"]})
    except Exception as e:
        print(f"  [WARN] 交易日历加载失败，退化为工作日近似: {type(e).__name__}: {str(e)[:80]}")
        _TRADE_DATES_CACHE = []
    return _TRADE_DATES_CACHE


def is_trade_day(d: date) -> bool:
    """判断是否交易日。交易日历可用时以日历为准，否则用工作日近似。"""
    tds = _load_trade_dates()
    if tds:
        return d.isoformat() in set(tds)
    return d.weekday() < 5


def prev_trade_day(d: date) -> date:
    """上一个交易日（不含 d 本身）。日历不可用时退化为「上一个工作日」。"""
    tds = _load_trade_dates()
    if tds:
        cands = [x for x in tds if x < d.isoformat()]
        if cands:
            return date.fromisoformat(cands[-1])
    cur = d - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur


def _prev_trade_day_str(d: str) -> str:
    """'YYYY-MM-DD' 的上一个交易日字符串。"""
    tds = _load_trade_dates()
    if tds:
        cands = [x for x in tds if x < d]
        if cands:
            return cands[-1]
    cur = date.fromisoformat(d) - timedelta(days=1)
    while cur.weekday() >= 5:
        cur -= timedelta(days=1)
    return cur.isoformat()


# ============================================================
# streak 读写
# ============================================================
def load_streak() -> dict:
    """读 streak 文件，返回 {code: streak}"""
    if not STREAK_FILE.exists():
        return {}
    try:
        raw = json.loads(STREAK_FILE.read_text(encoding="utf-8"))
        return dict(raw.get("streaks") or {})
    except Exception as e:
        print(f"  [WARN] streak 文件读取失败，按空处理: {type(e).__name__}: {str(e)[:80]}")
        return {}


def load_streak_meta() -> dict:
    """读 streak 文件元信息（含 last_trade_date / daily_top5）"""
    if not STREAK_FILE.exists():
        return {}
    try:
        return json.loads(STREAK_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def compute_streaks(daily: dict, today: date) -> dict:
    """由 daily_top5 历史**重算** streak。

    规则：某票若出现在「最近一个已记录交易日」及其往前**连续相邻的交易日**（按交易日历判定）
    的 Top5 里，则 streak = 连续出现的天数；断一整天即归零。

    断链语义（关键）：向前回溯时，**下一个交易日必须有记录**才算「连续」——
    若某个相邻交易日**没有记录**（当日没跑选股），说明该日证据缺失，链条到此为止。
    若该日**有记录但该票不在 Top5**，则是明确断档，归零。

    daily: {"YYYY-MM-DD": [code, ...]}
    """
    today_s = today.isoformat()
    days = sorted(d for d in (daily or {}) if d <= today_s)
    if not days:
        return {}

    all_codes = set()
    for d in days:
        all_codes.update(daily.get(d) or [])

    streaks = {}
    last_day = days[-1]
    for code in all_codes:
        n = 0
        cur = last_day
        while True:
            if code in set(daily.get(cur) or []):
                n += 1
                pd = _prev_trade_day_str(cur)
                # 上一个交易日没有记录 → 证据缺失 → 断链（该日是否在榜未知，不能算连续）
                if pd is None or pd not in daily:
                    break
                cur = pd
            else:
                break
        streaks[code] = n
    return streaks


def update_streak(top5_codes: list, today: date) -> tuple:
    """按今日 Top5 更新连续在榜计数。

    返回 (new_streaks, meta_info)
      new_streaks: {code: streak} 新的完整计数表
      meta_info:   {'is_new_day': bool, 'prev_trade_date': str, 'entered': [code],
                    'dropped': [code], 'daily_top5': dict, 'skipped': bool}
    """
    meta = load_streak_meta()
    last_date = meta.get("last_trade_date") or ""
    old_streaks = dict(meta.get("streaks") or {})
    # 旧格式文件（存在但无 daily_top5 字段）走兼容路径；
    # 文件不存在 = 全新开始，直接用新模型（否则新模型永远拿不到历史）
    legacy = STREAK_FILE.exists() and "daily_top5" not in meta
    daily = {d: [str(c) for c in (v or [])] for d, v in (meta.get("daily_top5") or {}).items()}

    today_s = today.isoformat()
    top5 = [str(c) for c in top5_codes]
    top5_set = set(top5)
    is_new_day = (last_date != today_s)
    prev_td_s = prev_trade_day(today).isoformat()

    # —— 空跑（盘前无实时数据 / 选股 0 只）：不污染任何状态 ——
    if not top5_set:
        return dict(old_streaks), {
            "is_new_day": is_new_day,
            "prev_trade_date": prev_td_s,
            "entered": [],
            "dropped": [],
            "daily_top5": daily,
            "skipped": True,
            "skip_reason": "本次 Top5 为空（无实时数据），不更新 streak",
        }

    if legacy:
        # —— 旧格式兼容路径：至少修掉「同日重跑不归零」的老 bug ——
        streaks = dict(old_streaks)
        for code in list(streaks.keys()):
            if code not in top5_set and streaks[code] > 0:
                streaks[code] = 0
        for code in top5:
            old = streaks.get(code, 0)
            if is_new_day:
                streaks[code] = old + 1 if (last_date == prev_td_s and old > 0) else 1
            elif old <= 0:
                streaks[code] = 1
    else:
        # —— 新模型：记录当日 Top5（同日重跑以最后一次跑批为准）→ 由历史重算 streak ——
        daily[today_s] = sorted(top5_set)
        streaks = compute_streaks(daily, today)
        # 只保留「近期在过榜」的票：出现过即留（含 0，表示断档），从未出现过的旧脏键清掉
        recent_codes = set()
        for d in sorted(daily.keys())[-HISTORY_KEEP_DAYS:]:
            recent_codes.update(daily.get(d) or [])
        streaks = {k: v for k, v in streaks.items() if k in recent_codes}

    entered = []
    for code in top5:
        new = streaks.get(code, 0)
        old = old_streaks.get(code, 0)
        if new >= STREAK_REQUIRED and old < STREAK_REQUIRED:
            entered.append(code)

    return streaks, {
        "is_new_day": is_new_day,
        "prev_trade_date": prev_td_s,
        "entered": entered,
        "dropped": [],
        "daily_top5": daily,
        "skipped": False,
    }


def compute_entry_counts(daily: dict, today: date) -> dict:
    """由 daily_top5 历史**回溯**每票的累计「入池次数」。

    一次「入池事件」= 该票的 streak 由 <2 首次达到 >=2（即连续 2 个交易日进 Top5 达标）。
    - 达标后 streak 继续往上走（3/4/5…）**不重复计数**
    - 断档（当日不在 Top5 → streak 归零）后重新达标 → **再 +1**

    🔴 口径铁律：每个日期的 streak **直接复用 compute_streaks(daily, 该日)** 计算，
    与实际入池判断（update_streak → compute_streaks）**完全同一口径**，
    禁止另写一套链条判定（否则链条断裂日会出现两个数字对不上）。

    返回: {code: 入池次数}
    """
    today_s = today.isoformat()
    days = sorted(d for d in (daily or {}) if d <= today_s)
    if not days:
        return {}

    counts = {}
    prev_streak = {}          # code -> 上一处理日的 streak（断档日归零）
    for d in days:
        day_codes = set(daily.get(d) or [])
        # 当日 streak：与实际入池判断同源
        streaks_d = compute_streaks(daily, date.fromisoformat(d))
        for code in day_codes:
            n = streaks_d.get(code, 0)
            if n >= STREAK_REQUIRED and prev_streak.get(code, 0) < STREAK_REQUIRED:
                counts[code] = counts.get(code, 0) + 1
            prev_streak[code] = n
        # 当日不在 Top5 的票 → streak 归零（断档），下次重新达标算新一次入池
        for code in list(prev_streak.keys()):
            if code not in day_codes:
                prev_streak[code] = 0
    return counts


def save_streak(streaks: dict, today: date, daily: dict = None) -> None:
    """写回 streak 文件（含 daily_top5 历史）。"""
    if daily is None:
        daily = {d: list(v or []) for d, v in (load_streak_meta().get("daily_top5") or {}).items()}

    # 保留最近 HISTORY_KEEP_DAYS 个有记录的交易日，防文件无限膨胀
    days = sorted(daily.keys())
    if len(days) > HISTORY_KEEP_DAYS:
        keep = set(days[-HISTORY_KEEP_DAYS:])
        daily = {d: v for d, v in daily.items() if d in keep}

    payload = {
        "_说明": "Top5 连续在榜计数(按交易日)。streak>=2 才写入观察池。2026-11-11 重构。",
        "_daily_top5_说明": ("按交易日的 Top5 集合（代码）。同日重跑以最后一次跑批为准（覆盖）。"
                             "streak 由本表派生：某票连续出现在相邻交易日的 Top5 里才计数，断一天归零。"
                             "2026-11-25 修复：旧实现同日重跑不归零，导致误入池/差一天。"),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "last_trade_date": today.isoformat(),
        "streak_required": STREAK_REQUIRED,
        "streaks": streaks,
        "daily_top5": {d: sorted(set(v or [])) for d, v in sorted(daily.items())},
    }
    STREAK_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    import sys
    # 自检：python pool_streak.py <YYYY-MM-DD> [code1,code2,...]
    d = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    codes = sys.argv[2].split(",") if len(sys.argv) > 2 else []
    s, info = update_streak(codes, d)
    print(json.dumps({"streaks": s, "info": {k: v for k, v in info.items() if k != "daily_top5"}},
                     ensure_ascii=False, indent=2))
