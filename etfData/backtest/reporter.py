# -*- coding: utf-8 -*-
"""
etfData 回测引擎 · HTML 报告生成器（reporter.py）

报告结构（9/2 老大定 · 15:26 增补）：
  1. 指标卡片：总收益率 / 年化 / 最大回撤(含起止区间) / 夏普 / 胜率 / 交易次数
  2. 收益率曲线图（仅累计收益率 %，无回撤虚线 / 净值曲线）
  3. 年度收益方块（红涨绿跌，方块中心=收益率+收益额）
  4. 标的统计：累计收益 / 收益占比 / 胜率 / 卖出次数
  5. 交易记录：正序/倒序切换 + 标的过滤 + 日期范围过滤，成交时间精确到分，纯前端
  副标题含回测耗时；不要：净值曲线 / 回撤曲线 / 每日收益率分布 / 每日持仓记录

用法：
  >>> from reporter import HTMLReporter
  >>> reporter = HTMLReporter(result)
  >>> reporter.render('output/report.html')

  >>> HTMLReporter.render_comparison({'p1': r1, 'p2': r2}, 'compare.html')
"""
from datetime import datetime
from pathlib import Path
import json

from .backtest_engine import RunResult


ETF_NAMES = {
    '510180.SH': '上证180', '510300.SH': '沪深300', '159915.SZ': '创业板',
    '588220.SH': '科创板100', '501018.SH': '南方原油',
    '518880.SH': '黄金ETF', '513520.SH': '日经ETF',
    '513100.SH': '纳指100', '513020.SH': '港股科技',
    '511090.SH': '30年国债ETF',
}


def _etf_name(code):
    return ETF_NAMES.get(str(code), str(code))


# 多组对比曲线配色（11 组 + 余量）
COMPARISON_COLORS = [
    '#3182ce', '#e53e3e', '#38a169', '#d69e2e', '#805ad5', '#dd6b20',
    '#319795', '#d53f8c', '#718096', '#b7791f', '#00b5d8', '#6b46c1',
]

# 多组对比报告样式（普通字符串，花括号无需转义）
_CMP_CSS = '''
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f7fa;color:#2d3748;line-height:1.6}
.container{max-width:1400px;margin:0 auto;padding:28px 20px}
h1{font-size:24px;margin-bottom:4px}
.subtitle{color:#718096;font-size:13px;margin-bottom:24px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:24px}
.card{background:#fff;border-radius:8px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.card .label{font-size:12px;color:#718096;margin-bottom:4px}
.card .value{font-size:20px;font-weight:700}
.card .value.up{color:#c53030}.card .value.down{color:#38a169}
.chart-box{background:#fff;border-radius:8px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.chart-box h3{font-size:16px;margin-bottom:14px;color:#2d3748;border-left:3px solid #3182ce;padding-left:9px}
.chart{width:100%;height:440px}
.chart-tall{width:100%;height:520px}
.chart-bar{width:100%;height:400px}
.bar-row{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.table-box{background:#fff;border-radius:8px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08);overflow-x:auto}
.table-box h3{font-size:16px;margin-bottom:14px;color:#2d3748;border-left:3px solid #3182ce;padding-left:9px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{background:#edf2f7;padding:8px 12px;text-align:left;font-weight:600;white-space:nowrap}
td{padding:6px 12px;border-bottom:1px solid #e2e8f0;white-space:nowrap}
tr:hover{background:#f7fafc}
.num{text-align:right;font-variant-numeric:tabular-nums}
.note{color:#718096;max-width:340px;white-space:normal}
.base-row{background:#fffaf0}
.base-row td{font-weight:600}
.pnl-pos{color:#c53030}.pnl-neg{color:#38a169}
.tag{display:inline-block;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600}
.tag-buy{background:#fff5f5;color:#c53030}.tag-sell{background:#f0fff4;color:#38a169}
.yearly{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:4px}
.year-tile{border-radius:8px;padding:18px 12px;text-align:center;color:#fff;box-shadow:0 1px 3px rgba(0,0,0,.10)}
.year-tile .year{font-size:13px;opacity:.92;margin-bottom:6px;font-weight:600}
.year-tile .ret{font-size:24px;font-weight:800;margin-bottom:2px}
.year-tile .amt{font-size:13px;opacity:.95}
.year-up{background:linear-gradient(135deg,#c53030,#9b2c2c)}
.year-down{background:linear-gradient(135deg,#38a169,#276749)}
.trades-toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.tbtn{background:#2b6cb0;color:#fff;border:none;border-radius:6px;padding:6px 14px;font-size:12px;cursor:pointer}
.tbtn:hover{background:#3182ce}
.tbtn-ghost{background:#fff;color:#2b6cb0;border:1px solid #cbd5e1}
.tbtn-ghost:hover{background:#f7fafc}
.tsel{border:1px solid #cbd5e1;border-radius:6px;padding:6px 10px;font-size:12px;color:#4a5568;background:#fff;max-width:230px}
.trades-toolbar input[type=date]{border:1px solid #cbd5e1;border-radius:6px;padding:5px 8px;font-size:12px;color:#4a5568;background:#fff}
.range-label{font-size:12px;color:#718096}
.range-sep{color:#a0aec0}
.trades-wrap{max-height:620px;overflow:auto;border:1px solid #e2e8f0;border-radius:6px}
.trades-wrap thead th{position:sticky;top:0;z-index:1;background:#edf2f7}
.group-section{margin-top:40px;border-top:2px solid #cbd5e1;padding-top:22px}
.group-title{font-size:19px;margin-bottom:12px;color:#1a202c}
.group-note{font-size:13px;color:#718096;font-weight:400;margin-left:12px}
@media(max-width:900px){.bar-row{grid-template-columns:1fr}.cards{grid-template-columns:repeat(2,1fr)}}
'''


class HTMLReporter:
    """HTML 回测报告生成器（echarts CDN）"""

    def __init__(self, result: RunResult, title: str = "ETF 轮动回测报告"):
        self.result = result
        self.title = title

    def render(self, output_path: str) -> str:
        html = self._build()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(html, encoding='utf-8')
        return output_path

    # ── 内部 ──

    def _build(self):
        r = self.result
        m = r.metrics
        eq = getattr(r, 'equity_curve', None)
        tr = getattr(r, 'trades', None)

        return self._assemble_html(
            config_start=r.config.start,
            config_end=r.config.end,
            cash=r.config.cash,
            cards=self._make_cards(m),
            equity_dates=eq['date'].astype(str).tolist() if eq is not None and not eq.empty else [],
            return_values=self._calc_return_curve(eq),
            yearly=self._calc_yearly(eq),
            symbol_stats=self._make_symbol_stats(getattr(r, 'symbol_stats', None)),
            trades=self._make_trades(tr),
            trades_default_start=self._trades_bound(tr, r.config.start, first=True),
            trades_default_end=self._trades_bound(tr, r.config.end, first=False),
            elapsed=getattr(r, 'elapsed_seconds', None),
        )

    @staticmethod
    def _trades_bound(tr, fallback, first=True):
        """交易日期过滤框默认值：取实际成交的首/末日，无成交退回回测区间"""
        try:
            if tr is not None and not tr.empty:
                ds = tr['date'].astype(str)
                return ds.min() if first else ds.max()
        except Exception:
            pass
        return fallback

    @staticmethod
    def _make_cards(m):
        dd_str = '{:.2%}'.format(m.get('max_drawdown', 0))
        dd_start, dd_end = m.get('max_dd_start'), m.get('max_dd_end')
        if dd_start and dd_end:
            dd_str += '（{} ~ {}）'.format(dd_start, dd_end)
        items = [
            ('总收益率',  '{:+.2%}'.format(m.get('total_return', 0))),
            ('年化收益率', '{:+.2%}'.format(m.get('annual_return', 0))),
            ('最大回撤',  dd_str),
            ('夏普比率',  '{:.2f}'.format(m.get('sharpe', 0))),
            ('胜率',     '{:.1%}'.format(m.get('win_rate', 0))),
            ('交易次数',  str(m.get('total_trades', 0))),
        ]
        return items

    @staticmethod
    def _calc_return_curve(eq):
        """累计收益率曲线（%）：(total/initial - 1)*100"""
        if eq is None or eq.empty:
            return []
        initial = float(eq.iloc[0]['total'])
        if initial <= 0:
            return [0.0] * len(eq)
        return [round((float(v) / initial - 1) * 100, 4) for v in eq['total']]

    @staticmethod
    def _calc_yearly(eq):
        """年度收益统计：[{year, ret, profit}]

        每年收益 = (年末权益/年初权益 - 1)；首年年初 = 初始资金。
        收益额 = 年末权益 - 年初权益。
        """
        if eq is None or eq.empty:
            return []
        out = []
        eq = eq.copy()
        eq['_year'] = eq['date'].astype(str).str[:4]
        initial = float(eq.iloc[0]['total'])
        base = initial  # 当前年度年初权益
        for year, grp in eq.groupby('_year', sort=True):
            end_v = float(grp.iloc[-1]['total'])
            ret = (end_v / base - 1) if base > 0 else 0.0
            out.append({
                'year': str(year),
                'ret': round(ret, 4),
                'profit': round(end_v - base, 2),
            })
            base = end_v
        return out

    @staticmethod
    def _make_symbol_stats(ss):
        """标的统计行（引擎已算好）"""
        if ss is None or len(ss) == 0:
            return []
        out = []
        for _, row in ss.iterrows():
            code = str(row.get('code', ''))
            out.append({
                'code': code,
                'name': _etf_name(code),
                'total_pnl': float(row.get('total_pnl', 0)),
                'realized_pnl': float(row.get('realized_pnl', 0)),
                'unrealized_pnl': float(row.get('unrealized_pnl', 0)),
                'share': float(row.get('share', 0)),
                'n_sells': int(row.get('n_sells', 0)),
                'win_rate': float(row.get('win_rate', 0)),
            })
        return out

    @staticmethod
    def _make_trades(tr):
        if tr is None or tr.empty:
            return []
        out = []
        for _, row in tr.iterrows():
            code = str(row.get('code', ''))
            pnl_val = None
            if 'pnl' in row:
                try:
                    pnl_val = float(row['pnl'])
                except (ValueError, TypeError):
                    pnl_val = None
            out.append({
                'date': str(row.get('date', '')),
                'time': str(row.get('time', '') or ''),
                'code': code,
                'name': _etf_name(code),
                'direction': str(row.get('direction', '')),
                'price': round(float(row.get('price', 0)), 3),
                'shares': int(row.get('shares', 0)),
                'cost': round(float(row.get('cost', 0)), 0),
                'pnl': pnl_val,
            })
        # 按成交时间（date+time）正序内嵌，正/倒序由前端切换
        out.sort(key=lambda t: t['date'] + t['time'])
        return out

    # ── HTML ──

    def _assemble_html(self, config_start, config_end, cash, cards,
                       equity_dates, return_values,
                       yearly, symbol_stats, trades,
                       trades_default_start, trades_default_end,
                       elapsed=None):
        # 同页多报告时各实例用独立 DOM id 前缀，避免 getElementById 冲突
        uid = getattr(self, '_chart_id', 'chart-equity')

        # 指标卡片
        cards_html = ''
        for label, value in cards:
            v = str(value)
            if v.startswith('+'):
                cls = 'up'
            elif v.startswith('-') and '%' in v:
                cls = 'down'
            else:
                cls = ''
            cards_html += (
                f'<div class="card"><div class="label">{label}</div>'
                f'<div class="value {cls}">{v}</div></div>\n'
            )

        # 年度收益方块（红涨绿跌）
        yearly_html = ''
        for y in yearly:
            cls = 'year-up' if y['ret'] >= 0 else 'year-down'
            yearly_html += (
                f'<div class="year-tile {cls}">'
                f'<div class="year">{y["year"]}</div>'
                f'<div class="ret">{y["ret"]*100:+.2f}%</div>'
                f'<div class="amt">&yen;{y["profit"]:+,.0f}</div>'
                f'</div>\n'
            )

        # 标的统计行
        sym_rows = ''
        for s in symbol_stats:
            pnl_cls = 'pnl-pos' if s['total_pnl'] > 0 else 'pnl-neg' if s['total_pnl'] < 0 else ''
            sym_rows += (
                f'<tr><td>{s["code"]}</td><td>{s["name"]}</td>'
                f'<td class="{pnl_cls}">{s["total_pnl"]:+,.0f}</td>'
                f'<td>{s["share"]*100:+.1f}%</td>'
                f'<td>{s["win_rate"]*100:.1f}%</td>'
                f'<td>{s["n_sells"]}</td>'
                f'<td>{s["realized_pnl"]:+,.0f}</td>'
                f'<td>{s["unrealized_pnl"]:+,.0f}</td></tr>\n'
            )

        # 交易表格：JSON 内嵌 + 前端渲染（正/倒序切换 + 标的过滤 + 日期范围过滤）
        t_start = '{}-{}-{}'.format(trades_default_start[:4], trades_default_start[4:6], trades_default_start[6:])
        t_end = '{}-{}-{}'.format(trades_default_end[:4], trades_default_end[4:6], trades_default_end[6:])
        trades_json = json.dumps(trades, ensure_ascii=False)

        # 标的过滤下拉（按首次成交顺序去重）
        seen, symbol_options = set(), ''
        for t in trades:
            if t['code'] not in seen:
                seen.add(t['code'])
                symbol_options += '<option value="{0}">{0} {1}</option>'.format(t['code'], t['name'])

        elapsed_str = ' | 回测耗时: {:.1f}s'.format(elapsed) if elapsed else ''

        gen_time = datetime.now().strftime('%Y-%m-%d %H:%M')

        css = f'''
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f7fa;color:#2d3748;line-height:1.6}}
.container{{max-width:1400px;margin:0 auto;padding:28px 20px}}
h1{{font-size:24px;margin-bottom:4px}}
.subtitle{{color:#718096;font-size:13px;margin-bottom:24px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:24px}}
.card{{background:#fff;border-radius:8px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.card .label{{font-size:12px;color:#718096;margin-bottom:4px}}
.card .value{{font-size:20px;font-weight:700}}
.card .value.up{{color:#c53030}}.card .value.down{{color:#38a169}}
.chart-box{{background:#fff;border-radius:8px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.chart-box h3{{font-size:16px;margin-bottom:14px;color:#2d3748;border-left:3px solid #3182ce;padding-left:9px}}
.chart{{width:100%;height:440px}}
.table-box{{background:#fff;border-radius:8px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08);overflow-x:auto}}
.table-box h3{{font-size:16px;margin-bottom:14px;color:#2d3748;border-left:3px solid #3182ce;padding-left:9px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th{{background:#edf2f7;padding:8px 12px;text-align:left;font-weight:600;white-space:nowrap}}
td{{padding:6px 12px;border-bottom:1px solid #e2e8f0;white-space:nowrap}}
tr:hover{{background:#f7fafc}}
.tag{{display:inline-block;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600}}
.tag-buy{{background:#fff5f5;color:#c53030}}.tag-sell{{background:#f0fff4;color:#38a169}}
.pnl-pos{{color:#c53030}}.pnl-neg{{color:#38a169}}
.yearly{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:4px}}
.year-tile{{border-radius:8px;padding:18px 12px;text-align:center;color:#fff;box-shadow:0 1px 3px rgba(0,0,0,.10)}}
.year-tile .year{{font-size:13px;opacity:.92;margin-bottom:6px;font-weight:600}}
.year-tile .ret{{font-size:24px;font-weight:800;margin-bottom:2px}}
.year-tile .amt{{font-size:13px;opacity:.95}}
.year-up{{background:linear-gradient(135deg,#c53030,#9b2c2c)}}
.year-down{{background:linear-gradient(135deg,#38a169,#276749)}}
.trades-toolbar{{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}}
.tbtn{{background:#2b6cb0;color:#fff;border:none;border-radius:6px;padding:6px 14px;font-size:12px;cursor:pointer}}
.tbtn:hover{{background:#3182ce}}
.tbtn-ghost{{background:#fff;color:#2b6cb0;border:1px solid #cbd5e1}}
.tbtn-ghost:hover{{background:#f7fafc}}
.tsel{{border:1px solid #cbd5e1;border-radius:6px;padding:6px 10px;font-size:12px;color:#4a5568;background:#fff;max-width:230px}}
.trades-toolbar input[type=date]{{border:1px solid #cbd5e1;border-radius:6px;padding:5px 8px;font-size:12px;color:#4a5568;background:#fff}}
.range-label{{font-size:12px;color:#718096}}
.range-sep{{color:#a0aec0}}
.trades-wrap{{max-height:620px;overflow:auto;border:1px solid #e2e8f0;border-radius:6px}}
.trades-wrap thead th{{position:sticky;top:0;z-index:1;background:#edf2f7}}
@media(max-width:768px){{.cards{{grid-template-columns:repeat(2,1fr)}}}}
'''

        embedded = bool(getattr(self, '_chart_id', None))
        h1_html = '' if embedded else '<h1>{}</h1>'.format(self.title)

        body_html = f'''
<div class="container">
{h1_html}
<div class="subtitle">回测区间: {config_start} ~ {config_end} | 初始资金: &yen;{cash:,.0f}{elapsed_str} | 生成: {gen_time}</div>
<div class="cards">{cards_html}</div>
<div class="chart-box"><h3>收益率曲线（累计收益率 %）</h3><div id="{uid}" class="chart"></div></div>
<div class="chart-box"><h3>年度收益</h3><div class="yearly">{yearly_html}</div></div>
<div class="table-box"><h3>标的统计（累计收益 = 已实现 + 期末浮动）</h3>
<table><thead><tr><th>代码</th><th>名称</th><th>累计收益</th><th>收益占比</th><th>胜率</th><th>卖出次数</th><th>已实现</th><th>浮动</th></tr></thead><tbody>
{sym_rows}</tbody></table></div>
<div class="table-box"><h3>交易记录（共 {len(trades)} 笔，默认按成交时间倒序）</h3>
<div class="trades-toolbar">
<button id="{uid}-sort-toggle" class="tbtn" type="button">切换为正序 ↑</button>
<select id="{uid}-symbol-filter" class="tsel"><option value="">全部标的</option>{symbol_options}</select>
<span class="range-label">日期范围</span>
<input type="date" id="{uid}-date-start" value="{t_start}" min="{t_start}" max="{t_end}">
<span class="range-sep">~</span>
<input type="date" id="{uid}-date-end" value="{t_end}" min="{t_start}" max="{t_end}">
<button id="{uid}-filter-reset" class="tbtn tbtn-ghost" type="button">重置</button>
<span id="{uid}-trades-count" class="range-label"></span>
</div>
<div class="trades-wrap">
<table><thead><tr><th>成交时间</th><th>代码</th><th>名称</th><th>方向</th><th>价格</th><th>股数</th><th>金额</th><th>盈亏</th></tr></thead>
<tbody id="{uid}-trades-body"></tbody></table>
</div></div>
</div>
<script>
(function(){{
var dates={json.dumps(equity_dates)};
var ret={json.dumps(return_values)};

var c=echarts.init(document.getElementById('{uid}'));
c.setOption({{
tooltip:{{trigger:'axis',axisPointer:{{type:'cross'}},formatter:function(ps){{
var s=ps[0].axisValue;
ps.forEach(function(p){{s+='<br>'+p.marker+p.seriesName+': '+(p.value>0?'+':'')+Number(p.value).toFixed(2)+'%'}});
return s;
}}}},
grid:{{left:64,right:32,top:48,bottom:64}},
xAxis:{{type:'category',data:dates,boundaryGap:false,axisLabel:{{rotate:45,fontSize:10}}}},
yAxis:{{type:'value',name:'收益率 %',scale:true,axisLabel:{{formatter:'{{value}}%'}}}},
dataZoom:[{{type:'inside'}},{{type:'slider',height:18,bottom:10,borderColor:'#cbd5e1'}}],
series:[
{{name:'累计收益率',type:'line',data:ret,lineStyle:{{color:'#3182ce',width:2}},areaStyle:{{color:'rgba(49,130,206,0.08)'}},symbol:'none',smooth:true}}
]
}});
window.addEventListener('resize',function(){{c.resize()}});
}})();
(function(){{
var TRADES={trades_json};
var DEFAULT_START='{t_start}';
var DEFAULT_END='{t_end}';
var sortDesc=true;
function $(id){{return document.getElementById('{uid}-'+id)}}
function fmtDate(d){{return d.slice(0,4)+'-'+d.slice(4,6)+'-'+d.slice(6,8)}}
function render(){{
var s=$('date-start').value.replace(/-/g,'');
var e=$('date-end').value.replace(/-/g,'');
var sym=$('symbol-filter').value;
var rows=TRADES.filter(function(t){{return t.date>=s&&t.date<=e&&(!sym||t.code===sym)}});
rows.sort(function(a,b){{var ka=a.date+(a.time||''),kb=b.date+(b.time||'');return sortDesc?(ka<kb?1:-1):(ka<kb?-1:1)}});
var html='';
for(var i=0;i<rows.length;i++){{
var t=rows[i];
var tag=t.direction.toUpperCase().indexOf('BUY')>=0?'tag-buy':'tag-sell';
var pnlStr='-',pnlCls='';
if(t.pnl!==null&&t.pnl!==undefined){{
pnlStr=(t.pnl>0?'+':'')+t.pnl.toLocaleString('zh-CN',{{maximumFractionDigits:0}});
pnlCls=t.pnl>0?'pnl-pos':(t.pnl<0?'pnl-neg':'');
}}
var ts=fmtDate(t.date)+(t.time?' '+t.time:'');
html+='<tr><td>'+ts+'</td><td>'+t.code+'</td><td>'+t.name+'</td>'
+'<td><span class="tag '+tag+'">'+t.direction+'</span></td>'
+'<td>'+t.price.toFixed(3)+'</td><td>'+t.shares.toLocaleString('zh-CN')+'</td>'
+'<td>'+t.cost.toLocaleString('zh-CN',{{maximumFractionDigits:0}})+'</td>'
+'<td class="'+pnlCls+'">'+pnlStr+'</td></tr>';
}}
$('trades-body').innerHTML=html;
$('trades-count').textContent='当前显示 '+rows.length+' / '+TRADES.length+' 笔';
}}
$('sort-toggle').addEventListener('click',function(){{
sortDesc=!sortDesc;
this.textContent=sortDesc?'切换为正序 ↑':'切换为倒序 ↓';
render();
}});
$('symbol-filter').addEventListener('change',render);
$('date-start').addEventListener('change',render);
$('date-end').addEventListener('change',render);
$('filter-reset').addEventListener('click',function(){{
$('date-start').value=DEFAULT_START;
$('date-end').value=DEFAULT_END;
$('symbol-filter').value='';
render();
}});
render();
}})();
</script>'''

        if embedded:
            # 嵌入模式（对比报告分节）：只输出 style + 正文，
            # 文档外壳与 echarts CDN 由外层页面提供，避免 11 组重复加载 1MB 库
            return '<style>{}</style>\n{}'.format(css, body_html)

        return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{self.title}</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.min.js"></script>
<style>{css}</style>
</head>
<body>
{body_html}
</body>
</html>'''

    @staticmethod
    def render_comparison(results: dict, output_path: str,
                          title: str = "回测参数对比") -> str:
        """多组参数对比（分节依次输出）"""
        parts = []
        for i, (name, r) in enumerate(results.items()):
            rep = HTMLReporter(r, f"{title} · {name}")
            rep._chart_id = f'cmp-{i}'
            parts.append(f'<section style="margin-bottom:48px">{rep._build()}</section>')
        full = (
            '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="UTF-8">'
            f'<title>{title}</title>'
            '<script src="https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.min.js"></script>'
            '</head><body style="background:#f5f7fa">'
            + '\n'.join(parts) + '</body></html>'
        )
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(full, encoding='utf-8')
        return output_path

    @staticmethod
    def render_multi_comparison(results: dict, output_path: str,
                                title: str = "回测对比",
                                notes: dict = None) -> str:
        """多组对照组对比报告

        内容：排名表（按夏普降序）+ 收益率曲线叠加 + 总收益/夏普柱状对比 + 每组完整报告。

        Args:
            results: {label: RunResult}
            notes: {label: 改动说明}

        Returns:
            输出路径
        """
        notes = notes or {}
        items = sorted(results.items(),
                       key=lambda kv: kv[1].metrics.get('sharpe', 0), reverse=True)

        # ── 排名表 ──
        rows_html = ''
        for i, (label, r) in enumerate(items):
            m = r.metrics
            dd_start, dd_end = m.get('max_dd_start'), m.get('max_dd_end')
            dd_rng = '（{} ~ {}）'.format(dd_start, dd_end) if dd_start and dd_end else ''
            tr_cls = ' class="base-row"' if str(label).startswith('BASE') else ''
            ret = m.get('total_return', 0)
            ret_cls = 'pnl-pos' if ret > 0 else 'pnl-neg' if ret < 0 else ''
            rows_html += (
                f'<tr{tr_cls}><td>{i + 1}</td><td><b>{label}</b></td>'
                f'<td class="note">{notes.get(label, "")}</td>'
                f'<td class="num {ret_cls}">{ret * 100:+.2f}%</td>'
                f'<td class="num">{m.get("annual_return", 0) * 100:+.2f}%</td>'
                f'<td class="num">{m.get("max_drawdown", 0) * 100:.2f}%{dd_rng}</td>'
                f'<td class="num">{m.get("sharpe", 0):.2f}</td>'
                f'<td class="num">{m.get("calmar", 0):.2f}</td>'
                f'<td class="num">{m.get("win_rate", 0) * 100:.1f}%</td>'
                f'<td class="num">{m.get("total_trades", 0)}</td></tr>\n'
            )

        # ── 曲线叠加数据（按日期对齐，缺日补 null）──
        all_dates = set()
        curve_maps = []
        for label, r in items:
            eq = r.equity_curve
            if eq is None or eq.empty:
                curve_maps.append((label, {}))
                continue
            dates = eq['date'].astype(str).tolist()
            vals = HTMLReporter._calc_return_curve(eq)
            all_dates.update(dates)
            curve_maps.append((label, dict(zip(dates, vals))))
        all_dates = sorted(all_dates)
        fmt_dates = ['{}-{}-{}'.format(d[:4], d[4:6], d[6:]) for d in all_dates]
        series = [{
            'name': label, 'type': 'line', 'symbol': 'none',
            'lineStyle': {'width': 1.6},
            'data': [m_.get(d) for d in all_dates],
        } for label, m_ in curve_maps]

        # ── 柱状对比数据 ──
        ret_bar = [{'name': l, 'value': round(r.metrics.get('total_return', 0) * 100, 2)}
                   for l, r in sorted(items, key=lambda kv: kv[1].metrics.get('total_return', 0),
                                      reverse=True)]
        sharpe_bar = [{'name': l, 'value': r.metrics.get('sharpe', 0)}
                      for l, r in sorted(items, key=lambda kv: kv[1].metrics.get('sharpe', 0),
                                         reverse=True)]

        # ── 每组完整报告（独立 DOM id）──
        sections_html = ''
        for i, (label, r) in enumerate(items):
            rep = HTMLReporter(r, '{} · #{} {}'.format(title, i + 1, label))
            rep._chart_id = 'grp-{}'.format(i)
            sections_html += (
                '<section class="group-section">'
                '<h2 class="group-title">#{} {}<span class="group-note">{}</span></h2>'
                '{}</section>\n'
            ).format(i + 1, label, notes.get(label, ''), rep._build())

        # ── 图表 JS（普通字符串 + 占位符替换，避免 f-string 花括号转义）──
        script = '''
(function(){
var c=echarts.init(document.getElementById('cmp-curves'));
c.setOption({
color:__COLORS__,
tooltip:{trigger:'axis',axisPointer:{type:'cross'},valueFormatter:function(v){return v==null?'-':(v>0?'+':'')+Number(v).toFixed(2)+'%'}},
legend:{type:'scroll',top:0,textStyle:{fontSize:11}},
grid:{left:64,right:32,top:48,bottom:64},
xAxis:{type:'category',data:__DATES__,boundaryGap:false,axisLabel:{rotate:45,fontSize:10}},
yAxis:{type:'value',name:'收益率 %',scale:true,axisLabel:{formatter:'{value}%'}},
dataZoom:[{type:'inside'},{type:'slider',height:18,bottom:10}],
series:__SERIES__
});
window.addEventListener('resize',function(){c.resize()});
})();
(function(){
function bar(elId,data,color,fmt){
var c=echarts.init(document.getElementById(elId));
c.setOption({
tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
grid:{left:170,right:56,top:24,bottom:24},
xAxis:{type:'value'},
yAxis:{type:'category',inverse:true,data:data.map(function(d){return d.name}),axisLabel:{fontSize:11}},
series:[{type:'bar',barWidth:14,
data:data.map(function(d){return {value:d.value,itemStyle:{color:d.value>=0?color:'#38a169'}}}),
label:{show:true,position:'right',fontSize:11,formatter:function(p){return fmt(p.value)}}}]
});
window.addEventListener('resize',function(){c.resize()});
}
bar('cmp-ret',__RET_BAR__,'#c53030',function(v){return (v>0?'+':'')+v.toFixed(1)+'%'});
bar('cmp-sharpe',__SHARPE_BAR__,'#2b6cb0',function(v){return v.toFixed(2)});
})();
'''
        script = (script
                  .replace('__COLORS__', json.dumps(COMPARISON_COLORS))
                  .replace('__DATES__', json.dumps(fmt_dates))
                  .replace('__SERIES__', json.dumps(series, ensure_ascii=False))
                  .replace('__RET_BAR__', json.dumps(ret_bar, ensure_ascii=False))
                  .replace('__SHARPE_BAR__', json.dumps(sharpe_bar, ensure_ascii=False)))

        gen_time = datetime.now().strftime('%Y-%m-%d %H:%M')
        r0 = items[0][1]
        subtitle = '回测区间: {} ~ {} | 初始资金: &yen;{:,.0f} | 共 {} 组 | 生成: {}'.format(
            r0.config.start, r0.config.end, r0.config.cash, len(items), gen_time)

        html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.min.js"></script>
<style>{_CMP_CSS}</style>
</head>
<body>
<div class="container">
<h1>{title}</h1>
<div class="subtitle">{subtitle}</div>
<div class="table-box"><h3>排名表（按夏普比率降序）</h3>
<table><thead><tr><th>排名</th><th>组别</th><th>改动说明</th><th>总收益</th><th>年化</th>
<th>最大回撤</th><th>夏普</th><th>卡玛</th><th>胜率</th><th>交易次数</th></tr></thead>
<tbody>{rows_html}</tbody></table></div>
<div class="chart-box"><h3>收益率曲线叠加对比</h3><div id="cmp-curves" class="chart-tall"></div></div>
<div class="bar-row">
<div class="chart-box"><h3>总收益对比（%）</h3><div id="cmp-ret" class="chart-bar"></div></div>
<div class="chart-box"><h3>夏普比率对比</h3><div id="cmp-sharpe" class="chart-bar"></div></div>
</div>
{sections_html}
</div>
<script>{script}</script>
</body>
</html>'''
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(html, encoding='utf-8')
        return output_path
