"""
5分钟 MACD 日内做T信号观测策略类
=================================

**只做信号观测**：算 5 分钟 MACD → 判定卖点 → 打印日志。**不下单、不调仓。**

════════════════════════════════════════════════════════════════════════════
一、执行顺序总览（自上而下即调用顺序）
════════════════════════════════════════════════════════════════════════════

  【调度层】模块级函数
    strategy_t_macd_calc(context)                    ① 平台回调入口
      │  refresh_curAPI(context)                     ② 刷新平台上下文
      │  curAPI.g_get('strategys')['5minMACD信号']   ③ 取策略实例
      ▼
  【策略层】T_MACD_Signal_Strategy
    pre_calculate()                                  ④ 主入口：扫全池
      │  读股池 curAPI.g_get('t_macd_pools')
      │  for 每只标的:
      │    ├─ analyze(code)                          ⑤ 取数 → 计算
      │    │    ├─ curAPI.history(code, 250, '5m')    取 5 分钟收盘价序列
      │    │    └─ _calc(code, closes, times)        ★核心判定
      │    │         ├─ MACD 计算                    EMA12/EMA26→DIF，EMA9→DEA，M=DIF-DEA
      │    │         ├─ _run_extreme(M)              M 的连续同号段滚动极值
      │    │         ├─ _day_peak(dif, 当日索引)      当日内 DIF 滚动峰值
      │    │         └─ armed 状态机逐根重放          产出 signal/armed/status
      │    ├─ _log(r)                                ⑥ 单票明细日志
      │    └─ (结果入 results)
      └─ _summary(results)                           ⑦ 全池汇总日志

  【辅助层】仅在 _calc 内部被调用
    _run_extreme()  _day_peak()  _price()  _short()  _display_name()

════════════════════════════════════════════════════════════════════════════
二、信号口径（与回测 t_trade_v4.py 逐笔一致）
════════════════════════════════════════════════════════════════════════════
  卖出 armed  : DIF>DEA>0 且 M(=DIF-DEA) 在红柱峰后开始衰减
  卖出 trigger: armed 有效 + DIF 见顶不再新高 + 卖价>当日均价 + 时刻≤13:30
  armed 作废  : 超时40根 / 死叉 / M 创新高

════════════════════════════════════════════════════════════════════════════
三、集成（3 步，不改现有代码）
════════════════════════════════════════════════════════════════════════════
  1. 本文件类体追加到目标平台文件末尾
  2. initialize 里加：
       g.t_macd_pools = T_MACD_POOLS
       g.strategys['5minMACD信号'] = T_MACD_Signal_Strategy(index=1, name='5minMACD信号')
  3. 注册回调：run_daily(strategy_t_macd_calc, time='10:31')
     （每分钟轮询用 time='every_bar'）

  股池（暂定 2 只）：工业富联 ｜ 复星医药
"""

import numpy as np
import pandas as pd

# ══════════════════════════════════════════════════════════════════════
# 策略级观测股池
# ══════════════════════════════════════════════════════════════════════
# 🔴 这是**本策略专属**的股池，与全局自选股池（8 只）无关，不要混用：
#    · 全局自选股池  = 票池 v12（8 只）：富联/复星/中环/三花/泡泡/中铝H/神华/长电
#    · 本策略股池    = 仅 2 只：工业富联 + 复星医药（5分钟MACD日内做T只在这两只上验证过）
#    可在平台运行时用 g.t_macd_pools 覆盖本表。
# ── 代码格式按平台改（聚宽 .XSHG；Ptrade/QMT .SS）──
T_MACD_POOLS = [
    '601138.XSHG',   # 工业富联
    '600196.XSHG',   # 复星医药
]

# ── 平台取不到中文名时的兜底表（保证日志始终显示汉字股票名）──
_T_MACD_NAME_FALLBACK = {
    '601138': '工业富联',
    '600196': '复星医药',
}


class T_MACD_Signal_Strategy:
    """5分钟 MACD 日内做T信号观测（v4 级联口径）。只观测，不交易。"""

    # ════════════════════════════════════════════════════════════════════
    # 构造与参数
    # ════════════════════════════════════════════════════════════════════

    def __init__(self, index=0, name='5minMACD信号'):
        """【执行顺序 0】实例化时一次性设定参数，不做任何取数。

        index / name : 与平台 g.strategys 字典对齐的标识
        """
        self.index = index
        self.name = name

        self.min_bars = 250          # 取5分钟线根数（实测250根时EMA误差=0）
        self.sell_before = '13:30'   # 尾盘冲高不卖
        self.max_gap = 6             # DIF见顶后允许几根内触发
        self.armed_max_bars = 40     # armed 有效期
        # ↓ 以下 4 项为「接回」逻辑参数，当前观测版未启用（仅做卖出侧观测），保留备查
        self.min_drop_pct = 0.2      # 接回需跌幅≥0.2%
        self.tp_drop_pct = 0.5       # 14:00后跌幅≥0.5%兜底接回
        self.tp_after = '14:00'
        self.force_before = '14:45'

        self._last_sig = {}          # code -> 上轮信号时刻（用于变化提醒去重）

    # ════════════════════════════════════════════════════════════════════
    # ① 调度层
    # ════════════════════════════════════════════════════════════════════

    def strategy_t_macd_calc(self, context=None):
        """【执行顺序 1】平台回调入口：刷新上下文 → 取策略实例 → 触发扫描。

        聚宽  : run_daily(strategy_t_macd_calc, time='10:31')
        Ptrade: curAPI.run_daily(strategy_t_macd_calc, '10:31')
        """
        refresh_curAPI(context)
        s = curAPI.g_get('strategys', {}).get('5minMACD信号')
        if s:
            s.pre_calculate()

    # ════════════════════════════════════════════════════════════════════
    # ② 主入口
    # ════════════════════════════════════════════════════════════════════

    def pre_calculate(self):
        """【执行顺序 2】主入口：读股池 → 逐票分析 → 逐票日志 → 汇总日志。

        返回值：list of dict（每只标的的判定结果，供上层二次加工）
        """
        pools = curAPI.g_get('t_macd_pools', None) or T_MACD_POOLS
        mylog.info("=========== 5分钟MACD 做T信号观测 ===========")
        results = []
        for code in pools:
            try:
                r = self.analyze(code)
            except Exception as e:
                curAPI.log_warn(f"[5minMACD] {self._display_name(code)} 分析异常: {e}")
                continue
            if r:
                results.append(r)
                self._log(r)
        self._summary(results)
        return results

    # ════════════════════════════════════════════════════════════════════
    # ③ 取数入口
    # ════════════════════════════════════════════════════════════════════

    def analyze(self, code):
        """【执行顺序 3】实盘取数入口：向平台要 5 分钟线 → 转交 _calc 判定。

        平台接口：curAPI.history(code, 250, ['close'], unit='5m')
        """
        df = curAPI.history(code, self.min_bars, ['close'], unit='5m')
        if df is None or getattr(df, 'empty', True) or len(df) < 60:
            curAPI.log_warn(f"[5minMACD] {self._display_name(code)} 5分钟数据不足，跳过")
            return None
        return self._calc(code, np.asarray(df['close'].values, dtype=float), df.index)

    def analyze_hist(self, rows, code=None):
        """【执行顺序 3'】回放入口（开发期校验用）：不走平台接口，直接喂历史行。

        rows = [{'dt','open','close','high','low'}, ...]
        """
        if not rows or len(rows) < 60:
            return None
        closes = np.asarray([r['close'] for r in rows], dtype=float)
        idx = pd.to_datetime([r['dt'] for r in rows])
        return self._calc(code, closes, idx)

    # ════════════════════════════════════════════════════════════════════
    # ④ 核心判定
    # ════════════════════════════════════════════════════════════════════

    def _calc(self, code, closes, times):
        """【执行顺序 4】★核心：MACD 计算 → 极值/峰值 → armed 状态机 → 出信号。

        输入：closes 收盘价序列、times datetime 序列
        输出：dict（status=SELL/ARMED/NONE，含 signal/armed/trail/blocked 等字段）
        """
        # ① MACD 计算：DIF = EMA12 − EMA26，DEA = EMA9(DIF)，M = DIF − DEA
        s = pd.Series(closes)
        dif = (s.ewm(span=12, adjust=False).mean()
               - s.ewm(span=26, adjust=False).mean()).values
        dea = pd.Series(dif).ewm(span=9, adjust=False).mean().values
        M = dif - dea

        # ② M 的连续同号段滚动极值（红柱峰值 / 绿柱谷值）
        rmax, rmaxb = self._run_extreme(M, hi=True)
        rmin, rminb = self._run_extreme(M, hi=False)

        # ③ 按交易日切分，取最后一个交易日为「当日」
        days = {}
        for i, t in enumerate(times):
            days.setdefault(pd.Timestamp(t).strftime('%Y-%m-%d'), []).append(i)
        keys = list(days.keys())
        idx = days[keys[-1]]

        # 🔴 预热守卫：当日之前历史<20根 → EMA未收敛 → 跳过（防首日误报）
        if sum(len(days[k]) for k in keys[:-1]) < 20:
            curAPI.log_warn(f"[5minMACD] {self._display_name(code)} "
                            f"当日前历史<20根，EMA未收敛，跳过")
            return None

        # ④ 当日 DIF 滚动峰值（🔴 必须当日内滚动，见 _day_peak 说明）
        dmax, dmaxb = self._day_peak(dif, idx)

        # ⑤ 末根时间 / 至今均价（仅用于日志展示，不作信号门槛）
        last = idx[-1]
        last_t = pd.Timestamp(times[last]).strftime('%H:%M')
        run_avg = float(closes[idx].mean())   # 截至当前根的当日均价（实盘可得）

        # ⑥ armed 状态机逐根重放
        armed = None      # 当前 armed 标记（含建立根、峰值 M）
        trail = []        # 状态变迁轨迹（建立/作废原因+时刻）
        signal = None     # 命中卖出条件时的信号快照
        for i in idx:
            t = pd.Timestamp(times[i]).strftime('%H:%M')

            # 6.1 建立 armed：DIF>DEA>0 且 M 已从红柱峰值回落（rmaxb<i 表示峰值在更早的根）
            if armed is None:
                if dif[i] > dea[i] > 0 and rmaxb[i] < i and M[i] < rmax[i] and M[i] < M[i - 1]:
                    armed = {'i': i, 'dt': t, 'M': M[i], 'peak_M': rmax[i]}
                    trail.append(('建立', t))
            # 6.2 armed 作废判定：超时 / 死叉 / M 创新高
            else:
                why = None
                if i - armed['i'] > self.armed_max_bars:
                    why = '超时作废'
                elif dif[i] < dea[i]:
                    why = '死叉作废'
                elif M[i] > armed['peak_M']:
                    why = 'M创新高作废'
                if why:
                    trail.append((why, t))
                    armed = None

            # 6.3 trigger 判定（armed 有效的每根都查）
            if armed is None:
                continue
            # 条件1：DIF 当日见顶，且见顶后不超过 max_gap 根
            if not (dmaxb[i] < i and i - dmaxb[i] <= self.max_gap):
                continue
            # 条件2：DIF 不再创新高（既不超当日峰值，也不再高于上一根）
            if dif[i] > dmax[i] or dif[i] > dif[i - 1]:
                continue
            # 条件3：时刻不晚于 sell_before（尾盘冲高不卖）
            # 🔴 原「卖价 > 当日均价」条件已于 2026-12-18 废除：
            #    该均价用全日48根均价 = 含未来数据，实盘拿不到；
            #    且事后检验证明它筛掉的信号反而更好卖（详见 docs 第六章）。
            if t > self.sell_before:
                continue
            # 全部满足 → 记录卖出信号并停止重放
            signal = {'dt': t, 'close': float(closes[i]), 'dif': float(dif[i]),
                      'M': float(M[i]), 'armed_dt': armed['dt'],
                      'armed_M': float(armed['M']), 'wait_bars': i - armed['i'],
                      'peak_dif': float(dmax[i]),
                      'peak_dif_dt': pd.Timestamp(times[dmaxb[i]]).strftime('%H:%M')}
            break

        # ⑦ 状态归类
        if signal:
            status = 'SELL'      # 已满足卖出条件
        elif armed:
            status = 'ARMED'     # 已标记待卖，等 DIF 见顶确认
        else:
            status = 'NONE'      # 未触发

        # ⑧ 条件齐但已过时限（尾盘冲高被 sell_before 拦下）
        blocked = (signal is None and armed is not None
                   and dmaxb[last] < last and last - dmaxb[last] <= self.max_gap
                   and dif[last] <= dmax[last] and dif[last] <= dif[last - 1]
                   and last_t > self.sell_before)

        return {
            'code': code, 'name': self._display_name(code), 'status': status,
            'signal': signal, 'armed': armed, 'trail': trail[-6:], 'blocked': blocked,
            'time': pd.Timestamp(times[last]).strftime('%Y-%m-%d %H:%M'),
            'price': self._price(code), 'close': float(closes[last]),
            'high': float(closes[idx].max()), 'low': float(closes[idx].min()),
            'avg': run_avg, 'dif': float(dif[last]), 'dea': float(dea[last]), 'M': float(M[last]),
        }

    # ════════════════════════════════════════════════════════════════════
    # ⑤ 内部工具（静态方法 / 私有）
    # ════════════════════════════════════════════════════════════════════

    @staticmethod
    def _run_extreme(arr, hi=True):
        """【工具 1】连续同号段滚动极值 → (values, bar_indices)。

        hi=True 取最大值，否则取最小值。
        用于：M（MACD 柱）红柱峰值定位、绿柱谷值定位。
        """
        n = len(arr)
        vals = np.empty(n)
        idxs = np.zeros(n, dtype=int)
        for i in range(n):
            v = arr[i]
            if i == 0:
                vals[i] = v
                continue
            same = ((v > 0 and arr[i - 1] > 0) or (v < 0 and arr[i - 1] < 0)
                    or v == 0 or arr[i - 1] == 0)
            if same and arr[i - 1] != 0:
                vals[i], idxs[i] = vals[i - 1], idxs[i - 1]
            else:
                vals[i], idxs[i] = v, i
            better = (v > vals[i]) if hi else (v < vals[i])
            if better:
                vals[i], idxs[i] = v, i
        return vals, idxs

    @staticmethod
    def _day_peak(dif, idx):
        """【工具 2】当日内 DIF 滚动峰值 → (values, bar_indices)。

        🔴 必须按当日重置；若用「连续同号段峰值」，DIF 一路走高时峰值永远等于当前值
        →「DIF见顶」永不成立 → 漏报信号。
        """
        n = len(dif)
        vals = np.zeros(n)
        idxs = np.zeros(n, dtype=int)
        mx, mb = None, idx[0]
        for i in idx:
            if mx is None or dif[i] > mx:
                mx, mb = float(dif[i]), i
            vals[i], idxs[i] = mx, mb
        return vals, idxs

    @staticmethod
    def _short(code):
        """【工具 3】取 6 位数字代码（兼容 .XSHG / .SS 后缀）。"""
        return str(code).split('.')[0]

    def _display_name(self, code):
        """【工具 4】取中文股票名 → 日志显示用。

        优先用平台 curAPI.name(code)；平台查不到或返回仍是代码时，
        回退到内置兜底表；再不行才显示代码本身。
        """
        if not code:
            return '未知标的'
        short = self._short(code)
        try:
            nm = curAPI.name(code)
            if nm:
                nm = str(nm).strip()
                # 平台返回的若是纯代码/空，等同于没查到 → 走兜底
                if nm and nm != short and not nm.isdigit():
                    return nm
        except Exception:
            pass
        return _T_MACD_NAME_FALLBACK.get(short, short)

    def _price(self, code):
        """【工具 5】取当前实时价（失败返回 0.0）。"""
        try:
            p = curAPI.current(code).last_price
            return float(p) if p else 0.0
        except Exception:
            return 0.0

    # ════════════════════════════════════════════════════════════════════
    # ⑥ 日志输出
    # ════════════════════════════════════════════════════════════════════

    def _log(self, r):
        """【执行顺序 5】单票明细日志：行情快照 + 状态说明 + 轨迹 + 变化提醒。"""
        nm = r['name']
        curAPI.log_info(
            f"[5minMACD] {nm} {r['time']} | "
            f"价{r['price']:.2f} 均价{r['avg']:.2f} H{r['high']:.2f}/L{r['low']:.2f} | "
            f"DIF{r['dif']:+.4f} DEA{r['dea']:+.4f} M{r['M']:+.4f}")

        if r['status'] == 'SELL':
            s = r['signal']
            curAPI.log_warn(
                f"  🔴 卖出信号 @ {s['dt']} 价{s['close']:.2f} | armed {s['armed_dt']} "
                f"(M{s['armed_M']:+.4f}) 等{s['wait_bars']}根 | "
                f"DIF峰{s['peak_dif']:+.4f}@{s['peak_dif_dt']} | 【仅观测，未下单】")
        elif r['status'] == 'ARMED':
            a = r['armed']
            curAPI.log_info(f"  🟡 armed有效 armed={a['dt']} M{a['M']:+.4f} "
                            f"峰值M{a['peak_M']:+.4f} | 还需DIF见顶确认，现在卖是抢跑")
        else:
            curAPI.log_info("  ⚪ 无armed（等待M衰减触发）")

        if r['blocked']:
            curAPI.log_info(f"  🟠 条件已齐但已过 {self.sell_before} 时限（尾盘冲高不卖）")
        if r['trail']:
            curAPI.log_info("  armed轨迹: " + " → ".join(f"{a[0]}@{a[1]}" for a in r['trail']))

        # 变化提醒：新增信号 / 信号消失
        cur = r['signal']['dt'] if r['signal'] else None
        prev = self._last_sig.get(r['code'])
        if cur and prev != cur:
            curAPI.log_warn(f"  🔔 新增卖出信号: {nm} @ {cur}")
        elif not cur and prev:
            curAPI.log_info(f"  ⚪ 卖出信号消失: {nm}（armed作废/超时）")
        self._last_sig[r['code']] = cur

    def _summary(self, results):
        """【执行顺序 6】全池汇总日志：按状态分组列出中文股票名。"""
        if not results:
            curAPI.log_info("[5minMACD] 无可分析标的")
            return
        curAPI.log_info("----------- 5分钟MACD 观测结论 -----------")
        for st, icon in (('SELL', '🔴 满足卖出条件'), ('ARMED', '🟡 已标记待卖(等DIF见顶)'),
                         ('NONE', '⚪ 未触发')):
            g = [r for r in results if r['status'] == st]
            if not g:
                continue
            if st == 'SELL':
                txt = '、'.join(f"{r['name']}@{r['signal']['dt']}({r['signal']['close']:.2f})"
                                for r in g)
                curAPI.log_warn(f"{icon}: {txt}")
            else:
                curAPI.log_info(f"{icon}: {'、'.join(r['name'] for r in g)}")
        curAPI.log_info("【本策略仅做信号观测，不执行任何买卖】")


# ══════════════════════════════════════════════════════════════════════
# 模块级调度回调（平台直接挂这个函数）
# ══════════════════════════════════════════════════════════════════════

def strategy_t_macd_calc(context=None):
    """【执行顺序 0】平台调度回调（模块级）：刷新上下文 → 取策略实例 → 触发扫描。

    聚宽  : run_daily(strategy_t_macd_calc, time='10:31')
    Ptrade: curAPI.run_daily(strategy_t_macd_calc, '10:31')
    """
    refresh_curAPI(context)
    s = curAPI.g_get('strategys', {}).get('5minMACD信号')
    if s:
        s.pre_calculate()
