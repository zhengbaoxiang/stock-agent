# -*- coding: utf-8 -*-
"""校验 ETF_POOLS 单一列表制：现行 4 文件逐位一致 + 历史版本信息级列出

现行实盘组（LIVE，必须逐位一致，不一致 = FAIL）：
    ETF轮动策略_QMT内置版.py / ETF轮动策略_Ptrade版.py /
    ETF轮动策略_聚宽版_V10.2.py / backtest/backtest_engine.py

聚宽历史版本组（HIST，只打印不判定）：
    V7 / V8 / V9 / V10.1 —— 各自池不同（V9 为 POOL8，510180 常驻），
    不参与同步校验；改池时不需要动它们。

改池后必跑：python scripts/verify/check_pool_sync.py
退出码 0 = ALL PASS；非 0 = 有差异。
"""
import re
import io
import os
import sys

os.environ.pop('HTTP_PROXY', None)
os.environ.pop('HTTPS_PROXY', None)

# scripts/verify/check_pool_sync.py → 上三级 = etfData 根（零硬编码，可移植）
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FILES_LIVE = {
    'QMT内置版': 'ETF轮动策略_QMT内置版.py',
    'Ptrade版': 'ETF轮动策略_Ptrade版.py',
    '聚宽版_V10.2': 'ETF轮动策略_聚宽版_V10.2.py',
    'backtest_engine': os.path.join('backtest', 'backtest_engine.py'),
}
FILES_HIST = {
    '聚宽版_V7': 'ETF轮动策略_聚宽版_V7.py',
    '聚宽版_V8': 'ETF轮动策略_聚宽版_V8.py',
    '聚宽版_V9': 'ETF轮动策略_聚宽版_V9.py',
    '聚宽版_V10.1': 'ETF轮动策略_聚宽版_V10.1.py',
}

EXPECT_ACTIVE = ['159915', '588220', '501018', '518880', '513520', '513100', '513020']
EXPECT_COMMENTED = ['510180', '510880']

OLD_CONSTS = ('POOL_BASE', 'POOL_BEAR_PLAYBOOK', 'POOL_BOND_FALLBACK')


def read_and_parse(path):
    """返回 (全文, active_codes, commented_codes)；找不到 ETF_POOLS 定义时后两项为 None"""
    s = io.open(path, encoding='utf-8').read()
    m = re.search(r'ETF_POOLS = \[(.*?)\]', s, re.S)
    if not m:
        return s, None, None
    body = m.group(1)
    active = [c.split('.')[0] for c in re.findall(r"^\s*'([^']+)'", body, re.M)]
    commented = [c.split('.')[0] for c in re.findall(r"^\s*#\s*'([^']+)'", body, re.M)]
    return s, active, commented


fail = False

print('=== 现行实盘组（LIVE，必须逐位一致）===')
for name, rel in FILES_LIVE.items():
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        print(f'[FAIL] {name}: 文件不存在 {rel}')
        fail = True
        continue
    s, active, commented = read_and_parse(path)
    for old in OLD_CONSTS:
        if old in s:
            print(f'[FAIL] {name}: 残留旧常量 {old}')
            fail = True
    if active is None:
        print(f'[FAIL] {name}: 未找到 ETF_POOLS 定义')
        fail = True
        continue
    if active != EXPECT_ACTIVE:
        print(f'[FAIL] {name}: 启用池 {active} != 预期 {EXPECT_ACTIVE}')
        fail = True
    if commented != EXPECT_COMMENTED:
        print(f'[FAIL] {name}: 注释备用池 {commented} != 预期 {EXPECT_COMMENTED}')
        fail = True
    # 使用处必须是单行引用，不再有拼接
    # 9/18 聚宽版改造后 initialize 阶段不再有 curAPI 实例，g.etf_pools = list(ETF_POOLS) 也算合规
    use_single_line = (
        "g_set('etf_pools', list(ETF_POOLS))" in s
        or 'default_factory=_default_etf_pools' in s
        or 'g.etf_pools = list(ETF_POOLS)' in s
    )
    if not use_single_line:
        print(f'[FAIL] {name}: 使用处不是单行引用')
        fail = True
    if active == EXPECT_ACTIVE and commented == EXPECT_COMMENTED and use_single_line:
        print(f'[OK] {name}: active={len(active)} commented={commented}')

print()
print('=== 聚宽历史版本组（HIST，信息级，不判定）===')
for name, rel in FILES_HIST.items():
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        print(f'[INFO] {name}: 文件不存在（已删除？）{rel}')
        continue
    s, active, commented = read_and_parse(path)
    if active is None:
        print(f'[INFO] {name}: 未找到 ETF_POOLS 定义')
        continue
    print(f'[INFO] {name}: active={len(active)} {active} commented={commented}')

# backtest_engine: RunConfig 默认值 = 7 只
print()
sys.path.insert(0, ROOT)
from backtest.backtest_engine import RunConfig, ETF_POOLS  # noqa: E402
cfg = RunConfig()
if [c.split('.')[0] for c in cfg.etf_pools] != EXPECT_ACTIVE:
    print(f'[FAIL] RunConfig.etf_pools 默认值 = {cfg.etf_pools}')
    fail = True
else:
    print(f'[OK] RunConfig.etf_pools 默认值 = {len(cfg.etf_pools)} 只，与 LIVE 预期一致')
# 副本语义：改 config 不污染常量
cfg.etf_pools.append('000001.SH')
if len(ETF_POOLS) != len(EXPECT_ACTIVE) or '000001.SH' in ETF_POOLS:
    print('[FAIL] RunConfig.etf_pools 不是副本，污染了 ETF_POOLS')
    fail = True
else:
    print('[OK] RunConfig.etf_pools 为副本，常量不受污染')

print()
print('RESULT:', 'FAIL' if fail else 'ALL PASS')
sys.exit(1 if fail else 0)
