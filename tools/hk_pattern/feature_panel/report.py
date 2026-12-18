# -*- coding: utf-8 -*-
"""统一回测器的输出：横向对比表（CSV + HTML）。

<b>为什么要有统一的输出</b>：回测结论散落在各脚本的 HTML 里，
没法放在一起比。这里输出的表格每一行是一个信号、每一列是同一个口径的指标，
直接能看出哪个信号更好。

<b>表格包含</b>
  1. <b>信号横评表</b>：每个信号一行，列出命中数、命中率、各持有期的收益与超额
  2. <b>分层分析表</b>：某个信号按某个特征分位分层，看它是否只在特定状态下有效
  3. <b>IC 表</b>：各特征列与未来收益的秩相关（信息系数）及稳定性
"""
import csv
import os


def _f(v, d=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (d, v, suffix)


def _p(v, d=2, suffix='%'):
    if v is None:
        return '-'
    return '%.*f%s' % (d, v, suffix)


# ---------------------------------------------------------------- CSV

def write_compare_csv(path, results, holds):
    """信号横评 CSV。"""
    cols = ['信号', '说明', '命中数', '命中率%', '覆盖交易日']
    for h in holds:
        k = 'h%d' % h
        cols += ['%d日命中数' % h, '%d日命中均值%%' % h, '%d日命中中位%%' % h,
                 '%d日命中胜率%%' % h, '%d日基准均值%%' % h,
                 '%d日超额%%' % h, '%d日加权日超额%%' % h,
                 '%d日按日超额%%' % h, '%d日超额胜率%%' % h,
                 '%d日p10%%' % h, '%d日p90%%' % h]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in results:
            row = [r['signal'], r.get('desc', ''), r['n_hits'],
                   '%.2f' % r['hit_rate'], r['dates_hit']]
            for h in holds:
                k = r['h%d' % h]
                row += [k['hit_n'],
                        '%.4f' % k['hit_avg'] if k['hit_avg'] is not None else '',
                        '%.4f' % k['hit_med'] if k['hit_med'] is not None else '',
                        '%.2f' % k['hit_win'] if k['hit_win'] is not None else '',
                        '%.4f' % k['base_avg'] if k['base_avg'] is not None else '',
                        '%.4f' % k['excess_avg'] if k['excess_avg'] is not None else '',
                        '%.4f' % k['excess_dayavg'] if k['excess_dayavg'] is not None else '',
                        '%.4f' % k['excess_byday'] if k['excess_byday'] is not None else '',
                        '%.2f' % k['excess_dayavg_win'] if k['excess_dayavg_win'] is not None else '',
                        '%.4f' % k['hit_p10'] if k['hit_p10'] is not None else '',
                        '%.4f' % k['hit_p90'] if k['hit_p90'] is not None else '']
            w.writerow(row)
    return path


def write_layered_csv(path, layers, signal_name, feature):
    """分层分析 CSV。"""
    cols = ['信号', '特征', '分位层', '样本数', '均值%', '中位%', '胜率%', '标准差%']
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for L in layers:
            w.writerow([signal_name, feature, L['quantile'], L['n'],
                        '%.4f' % L['avg'] if L['avg'] is not None else '',
                        '%.4f' % L['med'] if L['med'] is not None else '',
                        '%.2f' % L['win'] if L['win'] is not None else '',
                        '%.4f' % L['std'] if L['std'] is not None else ''])
    return path


def write_ic_csv(path, ics):
    """IC 表 CSV。"""
    cols = ['特征', '持有期', '方法', '交易日数', 'IC均值', 'IC标准差', 'IC_IR',
            'IC绝对值均值', 'IC为正占比%']
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for x in ics:
            w.writerow([x['feature'], x['hold'], x['method'], x['n_dates'],
                        '%.4f' % x['ic_mean'], '%.4f' % x['ic_std'],
                        '%.4f' % x['ic_ir'] if x['ic_ir'] is not None else '',
                        '%.4f' % x['ic_abs_mean'],
                        '%.2f' % x['ic_pos_ratio']])
    return path


# ---------------------------------------------------------------- HTML

HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{title}</title>
<style>
body{{font-family:-apple-system,"PingFang SC",sans-serif;margin:24px;color:#222;background:#fafafa}}
h1{{font-size:22px;margin-bottom:4px}}
h2{{font-size:16px;margin:26px 0 8px}}
.sub{{color:#666;font-size:13px;margin-bottom:18px}}
.note{{background:#e8f4fd;border-left:4px solid #31708f;padding:12px 16px;margin:16px 0;font-size:13px;line-height:1.9}}
.warn{{background:#fff8e1;border-left:4px solid #f0ad4e;padding:12px 16px;margin:16px 0;font-size:13px;line-height:1.9}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:13px}}
th,td{{border:1px solid #e0e0e0;padding:6px 8px;text-align:right;white-space:nowrap}}
th{{background:#f5f5f5;font-weight:600}}
td.l,th.l{{text-align:left}}
.pos{{color:#d9534f;font-weight:600}}
.neg{{color:#3c763d;font-weight:600}}
</style></head><body>
<h1>{title}</h1>
<div class="sub">{subtitle}</div>
{note}
{body}
</body></html>
"""


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else '')


def write_html(path, results, holds, layers=None, ic_rows=None, meta=None,
               oos_rows=None):
    """生成 HTML 报告。"""
    body = []

    # 信号横评表
    h = holds[0]
    body.append('<h2>信号横评（主口径：持有 %d 个交易日）</h2>' % h)
    head = ('<tr><th class="l">#</th><th class="l">信号</th><th>命中数</th>'
            '<th>命中率</th><th>命中均值</th><th>中位数</th><th>胜率</th>'
            '<th>基准均值</th><th>超额(均值)</th><th>加权日超额</th>'
            '<th>按日超额</th><th>p10</th><th>p90</th></tr>')
    trs = []
    for i, r in enumerate(results, 1):
        k = r['h%d' % h]
        trs.append(
            '<tr><td class="l">%d</td><td class="l">%s</td><td>%d</td>'
            '<td>%.2f%%</td><td class="%s">%s</td><td class="%s">%s</td>'
            '<td>%.1f%%</td><td class="%s">%s</td><td class="%s">%s</td>'
            '<td class="%s">%s</td><td class="%s">%s</td>'
            '<td>%s</td><td>%s</td></tr>'
            % (i, r['signal'], r['n_hits'], r['hit_rate'],
               _cls(k['hit_avg']), _f(k['hit_avg']),
               _cls(k['hit_med']), _f(k['hit_med']),
               k['hit_win'] if k['hit_win'] is not None else '-',
               _cls(k['base_avg']), _f(k['base_avg']),
               _cls(k['excess_avg']), _f(k['excess_avg']),
               _cls(k['excess_dayavg']), _f(k['excess_dayavg']),
               _cls(k['excess_byday']), _f(k['excess_byday']),
               _f(k['hit_p10']), _f(k['hit_p90'])))
    body.append('<table>' + head + ''.join(trs) + '</table>')

    # 多持有期
    if len(holds) > 1:
        body.append('<h2>各持有期对比</h2>')
        head = ('<tr><th class="l">信号</th>'
                + ''.join('<th>%d日超额</th><th>%d日加权日超额</th>' % (x, x)
                          for x in holds) + '</tr>')
        trs = []
        for r in results:
            cells = []
            for x in holds:
                k = r['h%d' % x]
                cells.append('<td class="%s">%s</td><td class="%s">%s</td>'
                             % (_cls(k['excess_avg']), _f(k['excess_avg']),
                                _cls(k['excess_dayavg']), _f(k['excess_dayavg'])))
            trs.append('<tr><td class="l">%s</td>%s</tr>'
                       % (r['signal'], ''.join(cells)))
        body.append('<table>' + head + ''.join(trs) + '</table>')

    # 样本外检验
    if oos_rows:
        body.append('<h2>样本外检验（前半 vs 后半）</h2>')
        head = ('<tr><th class="l">信号</th><th>前半超额</th><th>后半超额</th>'
                '<th>前后同号</th><th>量级一致</th><th>前半样本</th>'
                '<th>后半样本</th></tr>')
        trs = []
        for name, o in oos_rows:
            e1 = o['first']['excess']
            e2 = o['second']['excess']
            trs.append('<tr><td class="l">%s</td>'
                       '<td class="%s">%s</td><td class="%s">%s</td>'
                       '<td>%s</td><td>%s</td><td>%d</td><td>%d</td></tr>'
                       % (name, _cls(e1), _f(e1), _cls(e2), _f(e2),
                          '是' if o['same_sign'] else '<b style="color:#c00">否</b>',
                          '是' if o['consistent'] else '<b style="color:#c00">否</b>',
                          o['first']['n'], o['second']['n']))
        body.append('<table>' + head + ''.join(trs) + '</table>')
        body.append('<div class="warn"><b>怎么读这张表</b>：'
                    '前后两半超额同号且量级接近 → 信号有稳定 alpha；'
                    '差异巨大 → 参数是拟合出来的，不可用。'
                    '分割日 %s。</div>' % oos_rows[0][1]['split_date'])

    # 分层
    if layers:
        body.append('<h2>分层分析：%s 按 %s 分 5 层</h2>' % (
            layers.get('signal', ''), layers.get('feature', '')))
        head = ('<tr><th class="l">分位层</th><th>样本数</th><th>均值</th>'
                '<th>中位数</th><th>胜率</th><th>标准差</th></tr>')
        trs = []
        for L in layers['rows']:
            trs.append('<tr><td class="l">Q%d</td><td>%d</td>'
                       '<td class="%s">%s</td><td class="%s">%s</td>'
                       '<td>%.1f%%</td><td>%s</td></tr>'
                       % (L['quantile'], L['n'], _cls(L['avg']), _f(L['avg']),
                          _cls(L['med']), _f(L['med']), L['win'],
                          _f(L['std'])))
        body.append('<table>' + head + ''.join(trs) + '</table>')

    # IC
    if ic_rows:
        body.append('<h2>特征 IC（秩相关，与 %d 日收益）</h2>' % holds[0])
        head = ('<tr><th class="l">特征</th><th>IC均值</th><th>IC_IR</th>'
                '<th>IC绝对值均值</th><th>IC为正占比</th><th>交易日数</th></tr>')
        trs = []
        for x in ic_rows:
            trs.append('<tr><td class="l">%s</td><td class="%s">%+.4f</td>'
                       '<td class="%s">%s</td><td>%+.4f</td><td>%.1f%%</td>'
                       '<td>%d</td></tr>'
                       % (x['feature'], _cls(x['ic_mean']), x['ic_mean'],
                          _cls(x['ic_ir']),
                          '%+.4f' % x['ic_ir'] if x['ic_ir'] is not None else '-',
                          x['ic_abs_mean'], x['ic_pos_ratio'], x['n_dates']))
        body.append('<table>' + head + ''.join(trs) + '</table>')

    note = ('<div class="note"><b>口径说明</b><br>'
            '· <b>无前视</b>：信号在 T 日收盘后即可知 → 买入 T+1 开盘价 → '
            '卖出第 H 个交易日收盘价（与面板标签 fwd_ret{H}d 完全一致）<br>'
            '· <b>基准</b>：同一批样本中「未命中」的样本（同日全市场等权）<br>'
            '· <b>超额(均值)</b>：命中组均值 − 基准均值（受大盘整体涨跌影响）<br>'
            '· <b>加权日超额</b>：逐样本「自身收益 − 当日纯基准」再平均（<b>按样本加权</b>，'
            '最可比）<br>'
            '· <b>按日超额</b>：先算每日「命中组均值 − 基准均值」再按日等权平均（参考用）<br>'
            '· <b>两者差异大</b>说明超额集中在少数几天（信号在特定市况下批量命中），'
            '而非稳定的 alpha —— 这是判断信号是否可用的关键<br>'
            '· 未计交易成本（佣金、印花税、冲击成本）</div>')

    html = HTML_TMPL.format(
        title='信号横评报告',
        subtitle=meta or '',
        note=note,
        body=''.join(body))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    return path
