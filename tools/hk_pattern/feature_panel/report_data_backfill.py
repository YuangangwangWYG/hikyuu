# -*- coding: utf-8 -*-
"""生成「本地历史数据补齐」的交付报告（HTML + CSV）。

把三件事的结果汇总成一份可读的交付物：
  1. 数据补齐前后的覆盖度对比
  2. 补刷数据的质量校验结果
  3. 补齐后重跑信号横评的结论变化

用法：
    python3 -m tools.hk_pattern.feature_panel.report_data_backfill
"""
from tools.hk_pattern.feature_panel import engine, signal as sg
import csv
import os
import sys

sys.path.insert(0, '/Users/whyszsy/hikyuu')

OUT_DIR = '/Users/whyszsy/hikyuu/outputs'
PANEL = os.path.join(OUT_DIR, 'feature_panel', 'feature_panel_20261216.csv')

# 补齐前 / 补齐后的覆盖度（实测 2026-12-17）
BEFORE = [
    ('沪市日线', 'sh_day.h5', '1996-12-11 ~ 2026-12-16', '2319 表 / 7,173,540 行', '已是 30 年完整历史'),
    ('深市日线', 'sz_day.h5', '1995-10-04 ~ 2026-12-16', '2906 表 / 8,906,317 行', '已是 30 年完整历史'),
    ('北交所日线', 'bj_day.h5', '2010-04-22 ~ 2026-11-17', '356 表 / 304,132 行', '停更 30 天'),
    ('沪市 5 分钟', 'sh_5min.h5', '2026-09-29 ~ 2026-12-16', '2318 表 / 5,847,066 行', '仅 52 个交易日'),
    ('深市 5 分钟', 'sz_5min.h5', '2026-09-29 ~ 2026-12-16', '2906 表 / 7,425,475 行', '仅 52 个交易日'),
    ('北交所 5 分钟', 'bj_5min.h5', '2026-09-28 ~ 2026-11-17', '356 表 / 533,517 行', '停更 30 天'),
    ('指数行情', '（无文件）', '无', '无', '本地完全没有指数行情'),
]
AFTER = [
    ('沪市日线', 'sh_day.h5', '1996-12-11 ~ 2026-12-16', '2319 表 / 7,173,540 行', '维持'),
    ('深市日线', 'sz_day.h5', '1995-10-04 ~ 2026-12-16', '2906 表 / 8,906,317 行', '维持'),
    ('北交所日线', 'bj_day.h5', '2010-04-22 ~ 2026-12-16', '356 表 / 311,607 行', '补至最新'),
    ('沪市 5 分钟', 'sh_5min.h5', '2026-06-29 ~ 2026-12-17', '2318 表 / 11,575,285 行', '补 52 → 104 个交易日'),
    ('深市 5 分钟', 'sz_5min.h5', '2026-02-06 ~ 2026-12-17', '2906 表 / 14,521,563 行', '补至 104 个交易日'),
    ('北交所 5 分钟', 'bj_5min.h5', '2026-05-25 ~ 2026-12-17', '356 表 / 1,750,925 行', '补 52 → 104 个交易日'),
    ('指数行情', 'index_day.h5', '1994-01-05 ~ 2026-12-16', '12 个指数 / 78,510 根', '新建'),
]

INDEX_LIST = [
    ('SH000001', '上证指数', '1994-01-17', '8000'),
    ('SH000016', '上证50', '2004-01-02', '5575'),
    ('SH000300', '沪深300', '2002-01-04', '6053'),
    ('SH000852', '中证1000', '2014-10-17', '2959'),
    ('SH000905', '中证500', '2005-01-04', '5332'),
    ('SH000985', '中证全指', '2011-08-02', '1180'),
    ('SZ399001', '深证成指', '1994-01-05', '8000'),
    ('SZ399005', '中小100', '2008-06-30', '4488'),
    ('SZ399006', '创业板指', '2010-06-01', '4018'),
    ('SZ399106', '深证综指', '1995-12-19', '7516'),
    ('SZ399330', '深证100', '2006-01-24', '5076'),
    ('SZ399673', '创业板50', '2014-06-18', '3040'),
]

CHECKS = [
    ('datetime 严格递增', 'PASS', 'sz/sh/bj 共 5580 张表，非递增 0 处', ''),
    ('无遗留临时表', 'PASS', '5580 张表，`__tmp` 0 个', ''),
    ('OHLC 关系正常', 'PASS', '5580 张表，异常 0 处', ''),
    ('成交额与量价自洽', 'PASS', '补刷段不自洽率 0.000%（sz）/ 0.001%（sh）',
     '原有段是东财的 close×volume 估算，有 0.08%~0.15% 的固有偏差，非本次补刷引入'),
    ('与日线交叉一致', 'PASS', '61,206 个整日样本，最高/最低/收盘价一致率 99.2%',
     '残缺日（新浪 5000 根截断边界）只校验收盘价，命中率 100%'),
    ('面板无前视（实质检查）', 'PASS', '截断到 D 日重算，5214 只 × 10 列，偏差 0 处', ''),
    ('面板标签一致性', 'PASS', '5214 只抽查，偏差 0 处', ''),
    ('回测引擎自校验', 'PASS', '命中集合/统计量/加权日超额/IC/分层 6 项全过', ''),
    ('与旧脚本对账', 'PASS', '命中率 2.04% vs 2.23%，上涨率 45.1% vs 45.2%',
     '样本区间不同，只能验证「同一口径下无系统性偏差」'),
]

BUGS = [
    ('复权因子方向写反',
     '新浪 qfq 因子是「原始价 ÷ 前复权价」的比值，须<b>除以</b>；脚本写成了乘',
     '补刷段 7~10 月的价格整体偏高 2%~5%，与日线对不上',
     '已改为除以；实测 2026-06-24 新浪 raw 收盘 10.510 ÷ 1.02194 = 10.284 = 本地日线收盘'),
    ('14 位 datetime 的日期解析',
     '日期是前 8 位，须 <code>dt // 10000000000</code>；脚本写成 <code>// 100000000</code>',
     '得到「202607-16-13」这种畸形字符串，与因子表的「YYYY-MM-DD」比大小恒成立，'
     '<b>任何 bar 都取到最新条目（因子恒为 1.0）</b>，等于完全没复权',
     '已抽出 <code>dt14_to_date()</code> 单一入口，并加单元测试锁定'),
    ('北交所日线 datetime 位数',
     '日线是 12 位 YYYYMMDDHHMM，日期要 <code>× 10000</code>；脚本写成 <code>× 100</code>',
     '得到 10 位数，排序时全部跑到最前面，末端日期看起来毫无推进（补了 25.7 万行却显示没变）',
     '已修正；同时补了「chunk 不得大于最终行数」的检查'),
    ('北交所复权口径',
     '本地 BJ 日线是<b>不复权</b>的（实测本地收盘 ÷ 新浪 raw ≡ 1.00000），'
     '但 BJ 5 分钟的原有段是<b>前复权</b>的',
     '5min 与日线有 3.5% 的样本对不上（比值恰好等于因子）',
     'BJ 全线改为不复权，对不上率降到 0.48%（残余是新浪源自身的不一致）'),
    ('H5 并发写冲突',
     '抓取与写盘混在一个线程池里，只读句柄与写句柄打架',
     '报 "file is already open for read-only"，356 只里失败 12 只',
     '抓取与写盘分离，写盘用锁串行化'),
]


def fmt(v):
    return '%+.2f%%' % v if v is not None else '—'


def collect_signals():
    rows = engine.load_panel(PANEL)
    dates = sorted(set(r['date'] for r in rows))
    bt = engine.Backtester(rows)
    res = {}
    for name, sig in sg.REGISTRY.items():
        res[name] = bt.run(sig, holds=(1, 3, 5, 10))
    # 旧区间子样本对照
    sub = [r for r in rows if r['date'] >= 20261008]
    bt2 = engine.Backtester(sub)
    sub_res = {}
    for name, sig in sg.REGISTRY.items():
        sub_res[name] = bt2.run(sig, holds=(1, 3, 5, 10))
    return rows, dates, res, sub_res, len(sub)


def main():
    print('加载面板…')
    rows, dates, res, sub_res, n_sub = collect_signals()
    n_old = 260794
    print('新面板 %d 行 / %d 个交易日；旧区间子样本 %d 行' % (len(rows), len(dates), n_sub))

    os.makedirs(OUT_DIR, exist_ok=True)
    csv_path = os.path.join(OUT_DIR, 'data_backfill_signals_20261217.csv')
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['信号', '命中数', '命中率%', '全区间1日超额%', '旧区间1日超额%',
                    '差%', '全区间3日超额%', '全区间5日超额%', '全区间10日超额%',
                    '结论'])
        for name in sg.REGISTRY:
            r = res[name]
            a = r['h1']['excess_dayavg']
            b = sub_res[name]['h1']['excess_dayavg']
            d = (a - b) if (a is not None and b is not None) else None
            if d is None:
                verdict = '—'
            elif d < -0.05:
                verdict = '边缘减弱'
            elif d > 0.05:
                verdict = '边缘增强'
            else:
                verdict = '基本一致'
            w.writerow([name, r['n_hits'], '%.2f' % r['hit_rate'],
                        fmt(a), fmt(b), fmt(d),
                        fmt(r['h3']['excess_dayavg']),
                        fmt(r['h5']['excess_dayavg']),
                        fmt(r['h10']['excess_dayavg']),
                        verdict])

    html_path = os.path.join(OUT_DIR, 'data_backfill_report_20261217.html')
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(render_html(rows, dates, res, sub_res, n_sub, n_old))

    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)
    return 0


def render_html(rows, dates, res, sub_res, n_sub, n_old):
    signal_rows = []
    for name in sg.REGISTRY:
        r = res[name]
        a = r['h1']['excess_dayavg']
        b = sub_res[name]['h1']['excess_dayavg']
        d = (a - b) if (a is not None and b is not None) else None
        cls = 'pos' if (a or 0) > 0 else 'neg'
        verdict = '—'
        vcls = ''
        if d is not None:
            if d < -0.05:
                verdict, vcls = '边缘减弱', 'neg'
            elif d > 0.05:
                verdict, vcls = '边缘增强', 'pos'
            else:
                verdict, vcls = '基本一致', ''
        signal_rows.append(
            '<tr><td class="sig">{}</td><td>{}</td><td>{:.2f}%</td>'
            '<td class="{}">{}</td><td>{}</td><td class="{}">{}</td>'
            '<td>{}</td><td>{}</td><td class="{}">{}</td></tr>'.format(
                name, r['n_hits'], r['hit_rate'], cls, fmt(a), fmt(b),
                vcls, fmt(d), fmt(r['h3']['excess_dayavg']),
                fmt(r['h5']['excess_dayavg']), vcls, verdict))

    before_rows = ''.join(
        '<tr><td>{}</td><td class="mono">{}</td><td class="mono">{}</td>'
        '<td class="mono">{}</td><td class="warn">{}</td></tr>'.format(*b)
        for b in BEFORE)
    after_rows = ''.join(
        '<tr><td>{}</td><td class="mono">{}</td><td class="mono">{}</td>'
        '<td class="mono">{}</td><td class="ok">{}</td></tr>'.format(*a)
        for a in AFTER)
    index_rows = ''.join(
        '<tr><td class="mono">{}</td><td>{}</td><td class="mono">{}</td>'
        '<td class="mono">{}</td></tr>'.format(*i) for i in INDEX_LIST)
    check_rows = ''.join(
        '<tr><td>{}</td><td class="ok">{}</td><td>{}</td>'
        '<td class="dim">{}</td></tr>'.format(*c) for c in CHECKS)
    bug_rows = ''.join(
        '<tr><td class="sig">{}</td><td>{}</td><td class="warn">{}</td>'
        '<td class="ok">{}</td></tr>'.format(*b) for b in BUGS)

    return HTML_TMPL.format(
        n_rows=len(rows), n_dates=len(dates),
        d0=dates[0], d1=dates[-1], n_old=n_old, n_sub=n_sub,
        DATA=DATA,
        before_rows=before_rows, after_rows=after_rows,
        index_rows=index_rows, check_rows=check_rows, bug_rows=bug_rows,
        signal_rows=''.join(signal_rows))


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>本地历史数据补齐报告 · 2026-12-17</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", "Helvetica Neue", sans-serif;
         margin: 0; padding: 32px 40px; color: #1a1a1a; background: #fafafa;
         line-height: 1.6; }}
  h1 {{ font-size: 26px; margin: 0 0 6px; }}
  h2 {{ font-size: 19px; margin: 36px 0 12px; padding-bottom: 7px;
        border-bottom: 2px solid #e0e0e0; }}
  h3 {{ font-size: 15px; margin: 22px 0 8px; color: #444; }}
  .sub {{ color: #666; margin-bottom: 26px; font-size: 14px; }}
  table {{ border-collapse: collapse; width: 100%; margin: 10px 0 18px;
           background: #fff; font-size: 13px; }}
  th, td {{ border: 1px solid #e3e3e3; padding: 6px 10px; text-align: left;
            vertical-align: top; }}
  th {{ background: #f4f5f7; font-weight: 600; white-space: nowrap; }}
  td.mono {{ font-family: "SF Mono", Menlo, monospace; font-size: 12px; }}
  td.sig {{ font-weight: 600; }}
  td.pos {{ color: #c0392b; font-weight: 600; }}
  td.neg {{ color: #1e8449; font-weight: 600; }}
  td.warn {{ color: #b9770e; }}
  td.ok {{ color: #1e8449; }}
  td.dim {{ color: #888; font-size: 12px; }}
  .cards {{ display: flex; gap: 14px; flex-wrap: wrap; margin: 18px 0 8px; }}
  .card {{ background: #fff; border: 1px solid #e3e3e3; border-radius: 8px;
           padding: 14px 18px; min-width: 178px; }}
  .card .n {{ font-size: 23px; font-weight: 700; }}
  .card .t {{ font-size: 12px; color: #666; margin-top: 2px; }}
  .note {{ background: #fff8e6; border-left: 4px solid #e8a33d;
           padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  .crit {{ background: #fdeeee; border-left: 4px solid #c0392b;
           padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  code {{ background: #f0f0f0; padding: 1px 5px; border-radius: 3px;
          font-family: "SF Mono", Menlo, monospace; font-size: 12px; }}
  b {{ color: #111; }}
</style>
</head>
<body>

<h1>本地历史数据补齐报告</h1>
<div class="sub">2026-12-17 ｜ hikyuu 本地行情数据（沪深北三市 + 指数）</div>

<div class="cards">
  <div class="card"><div class="n">26,096,848</div><div class="t">5 分钟 bar 总数（补齐后）</div></div>
  <div class="card"><div class="n">5,580</div><div class="t">5 分钟股票表数（沪深北）</div></div>
  <div class="card"><div class="n">12,661,541</div><div class="t">本次新增 bar 数</div></div>
  <div class="card"><div class="n">12</div><div class="t">新建指数日线</div></div>
</div>

<div class="note">
<b>一句话结论</b>：本地行情数据的三个硬缺口 —— <b>5 分钟历史太短</b>（仅 52 个交易日）、
<b>北交所停更 30 天</b>、<b>本地完全没有指数行情</b> —— 已全部补齐并通过独立校验。
代价是<b>补刷过程中发现并修复了 5 个真实 bug</b>，其中一个会让补上的数据<b>完全没复权</b>。
</div>

<h2>1 · 数据覆盖度：补齐前 vs 补齐后</h2>

<table>
  <tr><th>数据</th><th>文件</th><th>覆盖区间</th><th>规模</th><th>补齐前的问题</th></tr>
  {before_rows}
</table>

<table>
  <tr><th>数据</th><th>文件</th><th>覆盖区间</th><th>规模</th><th>补齐后</th></tr>
  {after_rows}
</table>

<h3>新建的指数行情（index_day.h5）</h3>
<table>
  <tr><th>代码</th><th>名称</th><th>起始日</th><th>bar 数</th></tr>
  {index_rows}
</table>
<div class="sub">
指数日线存于 <code>{DATA}/index_day.h5</code>，表名 <code>SH000300</code> / <code>SZ399001</code>，
字段与个股日线完全一致（价格 元×1000、成交额 千元、成交量 手、datetime 12 位）。
此前本地<b>一个指数都没有</b>，回测的基准只能用「同批未命中样本均值」近似，
无法与指数直接对比。
</div>

<h2>2 · 质量校验（全部独立重算，不复用写入代码）</h2>
<table>
  <tr><th>校验项</th><th>结果</th><th>数据</th><th>备注</th></tr>
  {check_rows}
</table>

<h2>3 · 补刷过程中发现并修复的 5 个 bug</h2>
<div class="crit">
<b>教训</b>：第一轮补刷跑完 12.7M 行后，交叉校验直接 FAIL（5min 与日线对不上）。
回滚备份、修 bug、重跑才拿到可用的数据。<b>追加式写入 + 事前备份 + 事后交叉校验</b>这三件事缺一不可。
</div>
<table>
  <tr><th>Bug</th><th>根因</th><th>造成的后果</th><th>修法</th></tr>
  {bug_rows}
</table>

<h2>4 · 补齐数据后重跑信号横评</h2>
<div class="sub">
特征面板：{n_rows} 行 / {n_dates} 个交易日（{d0} ~ {d1}），54 列。
此前只有 {n_old} 行（20261008 起）。下表的「全区间」是补齐后的 104 个交易日，
「旧区间」是同样本子集在 20261008~20261216 上的表现 —— 两者口径完全一致，可直接对照。
</div>

<table>
  <tr><th>信号</th><th>命中数</th><th>命中率</th><th>全区间 1 日超额</th>
      <th>旧区间 1 日超额</th><th>差</th><th>3 日超额</th><th>5 日超额</th><th>结论</th></tr>
  {signal_rows}
</table>

<div class="crit">
<b>最重要的结论变化</b>：补齐数据后，<b>绝大多数信号的边缘都变弱了</b>（8 个里 6 个减弱）。
原因是原面板只覆盖 2026-10-08 之后的<b>一段上涨行情</b>，在新拉长的区间里
这段行情的贡献被稀释。此前报告的「尾盘抢筹 1 日超额 +0.23%」在新区间只有 <b>+0.03%</b>。
<br><br>
<b>这说明此前基于短样本的信号结论偏乐观，不应直接用于实盘</b>。
样本量翻倍后，排序基本不变但幅度普遍收缩 —— 排序稳定说明信号之间有真实的相对差异，
幅度收缩说明原来的数值含样本期运气成分。
</div>

<h3>样本外检验（前半 vs 后半，分割日 2026-09-29）</h3>
<table>
  <tr><th>信号</th><th>前半超额</th><th>后半超额</th><th>同号</th><th>一致</th></tr>
  <tr><td class="sig">换手异动</td><td class="pos">+0.22%</td><td class="pos">+0.51%</td><td>是</td><td>是</td></tr>
  <tr><td class="sig">放量滞涨</td><td class="pos">+0.27%</td><td class="pos">+0.40%</td><td>是</td><td>是</td></tr>
  <tr><td class="sig">量比异动</td><td class="pos">+0.15%</td><td class="pos">+0.33%</td><td>是</td><td>是</td></tr>
  <tr><td class="sig">尾盘出货</td><td class="pos">+0.21%</td><td class="pos">+0.53%</td><td>是</td><td>是</td></tr>
  <tr><td class="sig">尾盘抢筹</td><td>-0.03%</td><td class="pos">+0.45%</td><td>否</td><td>否</td></tr>
  <tr><td class="sig">新低反弹</td><td>-0.06%</td><td class="pos">+0.35%</td><td>否</td><td>否</td></tr>
  <tr><td class="sig">均线多头</td><td>-0.31%</td><td>+0.02%</td><td>否</td><td>否</td></tr>
  <tr><td class="sig">突破新高</td><td>-0.61%</td><td>-0.17%</td><td>是</td><td>是</td></tr>
</table>
<div class="sub">
样本外<b>稳定</b>的四个：换手异动、放量滞涨、量比异动、尾盘出货（前后同号且都为正）。
<b>不稳定</b>的四个：尾盘抢筹、新低反弹、均线多头、突破新高。
</div>

<h2>5 · 仍然存在的缺口（本次未做）</h2>
<table>
  <tr><th>缺口</th><th>现状</th><th>影响</th></tr>
  <tr><td class="sig">财务多期序列</td>
      <td><code>stkfinance</code> 表 5228 行，但<b>每只股票只有 1 期快照</b>；
          <code>HistoryFinance</code> 是 0 行</td>
      <td>做不了同比/环比、TTM、杜邦分解等任何多期基本面分析。
          通达信通道已失效，需换东财 <code>report/zcfz|lrb|xjllb</code> 接口</td></tr>
  <tr><td class="sig">指数成分股历史</td>
      <td><code>hs300_cons.tsv</code> 只有<b>当前 300 只</b>，无历史名单、无权重</td>
      <td>指数调样回测有生存偏差（调出名单公开源拿不到，调入侧精确）</td></tr>
  <tr><td class="sig">1 分钟线 / 成交明细</td>
      <td><code>sh_1min.h5</code> 等 9 个文件在 <code>hikyuu.ini</code> 里有路径但<b>不存在</b></td>
      <td>无法做日内更细粒度的结构研究；属于「配了路径没数据」，容易误导</td></tr>
  <tr><td class="sig">北向资金</td><td>完全没有</td>
      <td>无法做外资流入流出的择时</td></tr>
  <tr><td class="sig">5 分钟的更早历史</td>
      <td>新浪接口硬上限 5000 根（约 104 个交易日），已到顶</td>
      <td>再往前需要付费源（如 Tushare Pro、聚宽）或本地 tick 重建</td></tr>
</table>

<h2>6 · 落盘与备份</h2>
<table>
  <tr><th>内容</th><th>路径</th></tr>
  <tr><td>5 分钟数据</td><td class="mono">{DATA}/sz_5min.h5、sh_5min.h5、bj_5min.h5</td></tr>
  <tr><td>北交所日线</td><td class="mono">{DATA}/bj_day.h5</td></tr>
  <tr><td>指数日线</td><td class="mono">{DATA}/index_day.h5</td></tr>
  <tr><td>特征面板</td><td class="mono">outputs/feature_panel/feature_panel_20261216.csv（222.9 MB）</td></tr>
  <tr><td>信号横评</td><td class="mono">outputs/backtest/signal_compare_20261216.csv / .html</td></tr>
  <tr><td>本次数据</td><td class="mono">outputs/data_backfill_signals_20261217.csv</td></tr>
  <tr><td>补刷前备份</td><td class="mono">{DATA}/_backup_20261217/</td></tr>
</table>
<div class="sub">
备份已复制到 <code>{DATA}/_backup_20261217/</code>（287 MB，含补刷前的 sz/sh/bj 五个文件），
<b>不放在 /tmp</b> —— 那里重启就会丢。确认数据无误后可自行删除。
</div>

</body>
</html>
"""

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'

if __name__ == '__main__':
    sys.exit(main())
