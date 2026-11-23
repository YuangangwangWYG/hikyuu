# -*- coding: utf-8 -*-
"""A 股资金流入流出数据获取（多源自动降级）。

数据源与可用性（实测 2026-11-23）：
  1. 新浪 MoneyFlow.ssl_qsfx_zjlrqs —— 个股逐日资金流向【稳定可用】
     字段：netamount 主力净流入, r0_net 超大单净流入, ratioamount 净占比,
           r0_ratio 超大单占比, r0x_ratio 超大单成交占比, turnover 换手%
  2. 东方财富 fflow/daykline —— 个股逐日资金流（主力/超大/大/中/小单五档）
     Referer 必须是具体页面路径，否则连接被重置；高频访问会被限流
  3. 东方财富 clist —— 全市场资金流排行 / 个股实时快照
  4. 新浪 MoneyFlow.ssl_bkzj_ssggzj —— 全市场个股资金流快照（大表）

用法：
    from moneyflow import get_daily_flow, get_realtime_flow, get_sina_flow, get_market_flow
    print(get_daily_flow('600863', 10))     # 自动选源
"""
import json
import time
import requests

EM_HIST = 'https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get'
EM_LIST = 'https://push2.eastmoney.com/api/qt/clist/get'
SINA_HIST = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
             'MoneyFlow.ssl_qsfx_zjlrqs?page=1&num={n}&sort=opendate&asc=0&daima={sym}')
SINA_SNAPSHOT = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'MoneyFlow.ssl_bkzj_ssggzj?daima={sym}')

# 东财按 Referer 分流：必须用具体页面路径，否则连接会被直接重置
H_EM = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/zjlx/list.html'}
H_EM_Q = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

# 东财 fflow/daykline 的字段顺序
EM_FIELDS = ['date', 'main_net', 'small_net', 'medium_net', 'large_net', 'xlarge_net',
             'main_ratio', 'small_ratio', 'medium_ratio', 'large_ratio', 'xlarge_ratio',
             'close', 'chg', 'f13', 'f14']

# 东财 clist 的资金流字段
EM_RT_FIELDS = 'f12,f14,f2,f3,f5,f6,f8,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87'


def em_secid(code):
    """东方财富市场前缀：沪市 1.，深/北 0."""
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def sina_sym(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def _get(url, headers, tries=3, timeout=10, pause=1.0):
    """带重试的 GET；限流类异常直接返回 None。

    东财对高频请求会直接断开连接，需重试 + 退避。
    """
    import random
    for i in range(tries):
        try:
            r = requests.get(url, timeout=timeout, headers=headers)
            if r.status_code == 200:
                return r
        except Exception:
            pass
        time.sleep(pause * (i + 1) + random.random() * 0.5)
    return None


# --------------------------------------------------------------------------
# 1. 新浪逐日资金流向（主力）
# --------------------------------------------------------------------------
def get_sina_flow(code, n=30):
    """新浪逐日资金流向。返回 list[dict]，按日期降序。"""
    sym = sina_sym(code)
    url = SINA_HIST.format(n=n, sym=sym)
    r = _get(url, H_SINA)
    if r is None:
        return []
    try:
        txt = r.text.strip()
        if not txt or txt == '[]':
            return []
        d = json.loads(txt)
    except Exception:
        return []
    out = []
    for x in d:
        def f(k, scale=1.0, digits=2):
            try:
                return round(float(x.get(k, 0)) * scale, digits)
            except Exception:
                return None
        out.append(dict(
            source='sina', date=x.get('opendate'), trade=x.get('trade'),
            chg=f('changeratio', 100), turnover=f('turnover'),
            main_net=f('netamount'), main_ratio=f('ratioamount', 100),
            xlarge_net=f('r0_net'), xlarge_ratio=f('r0_ratio', 100),
            xlarge_share=f('r0x_ratio'),
            large_ratio=f('cate_ra', 100),
            cate_amount=f('cate_na'),
            cnt_xlarge=x.get('cnt_r0x_ratio'),
        ))
    return out


# --------------------------------------------------------------------------
# 2. 东方财富逐日资金流（五档）
# --------------------------------------------------------------------------
def get_em_daily_flow(code, n=30):
    """东方财富日线资金流，返回 list[dict]。"""
    url = (EM_HIST + '?secid=%s&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,'
           'f56,f57,f58,f59,f60,f61,f62,f63,f64,f65&lmt=%d&klt=101' % (em_secid(code), n))
    r = _get(url, H_EM)
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    node = d.get('data') or {}
    out = []
    for line in node.get('klines') or []:
        p = line.split(',')
        row = dict(zip(EM_FIELDS, p))
        row['source'] = 'eastmoney'
        row['name'] = node.get('name')
        for k in ('main_net', 'small_net', 'medium_net', 'large_net', 'xlarge_net',
                  'main_ratio', 'small_ratio', 'medium_ratio', 'large_ratio',
                  'xlarge_ratio', 'close', 'chg'):
            try:
                row[k] = float(row[k])
            except Exception:
                row[k] = None
        # 统一到新浪口径的字段名
        row['main_ratio'] = row.get('main_ratio')
        row['xlarge_ratio'] = row.get('xlarge_ratio')
        row['turnover'] = None
        row['trade'] = row.get('close')
        out.append(row)
    return out


# --------------------------------------------------------------------------
# 3. 统一入口：自动降级取个股资金流
# --------------------------------------------------------------------------
def get_daily_flow(code, n=30):
    """取个股逐日资金流，自动降级：东财五档 → 新浪主力。

    返回统一字段：date, main_net, main_ratio, xlarge_net, xlarge_ratio,
    large_net, medium_net, small_net, close, chg, turnover, source
    """
    rows = get_em_daily_flow(code, n)
    if rows:
        return rows
    rows = get_sina_flow(code, n)
    for r in rows:
        r.setdefault('large_net', None)
        r.setdefault('medium_net', None)
        r.setdefault('small_net', None)
        r.setdefault('close', r.get('trade'))
    return rows


# --------------------------------------------------------------------------
# 4. 个股实时资金流快照
# --------------------------------------------------------------------------
# 说明：clist 单只查询(fs=b:CODE) 会被限流，改用 ulist.np 批量接口；
# 该接口可一次查多只，且返回主力/超大/大/中/小单五档净额与占比。
EM_ULIST = 'https://push2.eastmoney.com/api/qt/ulist.np/get'
EM_ULIST_FIELDS = ('f2,f3,f8,f12,f13,f14,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87')


def get_realtime_flow_batch(codes, tries=5):
    """批量取个股实时资金流快照，返回 list[dict]。

    codes 为不带市场前缀的代码列表。
    注意：东财 ulist 接口需要 fltt=2（返回小数口径），否则价格/占比是放大 100 倍的整数。
    """
    if not codes:
        return []
    secids = ','.join(em_secid(c) for c in codes)
    url = (EM_ULIST + '?secids=%s&fields=%s&fltt=2&invt=2'
           % (secids, EM_ULIST_FIELDS))
    r = _get(url, H_EM_Q, tries=tries, pause=1.2)
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    diff = (d.get('data') or {}).get('diff') or []
    if isinstance(diff, dict):
        diff = list(diff.values())
    out = []
    for x in diff:
        def g(k):
            """东财用 '-' 表示缺失；值可能是字符串形式。"""
            v = x.get(k)
            if v is None or v == '-':
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        out.append(dict(
            source='eastmoney', code=x.get('f12'), name=x.get('f14'),
            price=g('f2'), chg=g('f3'), turnover=g('f8'),
            main_net=g('f62'), main_ratio=g('f184'),
            xlarge_net=g('f66'), xlarge_ratio=g('f69'),
            large_net=g('f72'), large_ratio=g('f75'),
            medium_net=g('f78'), medium_ratio=g('f81'),
            small_net=g('f84'), small_ratio=g('f87'),
        ))
    return out


def get_realtime_flow(code):
    """个股实时资金流快照。

    优先用东财 ulist（可批量、快），失败则回退新浪快照（慢但稳）。
    """
    rows = get_realtime_flow_batch([code], tries=4)
    if rows:
        return rows[0]
    snap = get_sina_snapshot_all(max_pages=70, num=100)
    return snap.get(code)


# --------------------------------------------------------------------------
# 5. 全市场资金流排行（东财 clist）
# --------------------------------------------------------------------------
def get_market_flow(top=50, sort_field='f62', fs=None):
    """全市场按资金流排序（默认主力净流入额降序）。

    sort_field: f62 主力净流入 / f184 主力净占比 / f66 超大单净流入
    """
    if fs is None:
        fs = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
    url = (EM_LIST + '?pn=1&pz=%d&po=1&np=1&fltt=2&invt=2&fid=%s&fs=%s&fields=%s'
           % (top, sort_field, fs, EM_RT_FIELDS))
    r = _get(url, H_EM_Q)
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    diff = (d.get('data') or {}).get('diff') or []
    if isinstance(diff, dict):
        diff = list(diff.values())
    out = []
    for x in diff:
        out.append(dict(code=x.get('f12'), name=x.get('f14'), price=x.get('f2'),
                        chg=x.get('f3'), turnover=x.get('f8'), amount=x.get('f6'),
                        main_net=x.get('f62'), main_ratio=x.get('f184'),
                        xlarge_net=x.get('f66'), xlarge_ratio=x.get('f69'),
                        large_net=x.get('f72'), large_ratio=x.get('f75'),
                        medium_net=x.get('f78'), medium_ratio=x.get('f81'),
                        small_net=x.get('f84'), small_ratio=x.get('f87')))
    return out


def get_market_flow_all(fs=None):
    """取全市场所有标的的资金流（一次性拉全量，之后本地筛选排序）。

    返回 list[dict]，字段同 get_market_flow。用于避免多次分页请求被限流。
    """
    if fs is None:
        fs = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
    url = (EM_LIST + '?pn=1&pz=6000&po=1&np=1&fltt=2&invt=2&fid=f62&fs=%s&fields=%s'
           % (fs, EM_RT_FIELDS))
    r = _get(url, H_EM_Q, tries=4)
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    diff = (d.get('data') or {}).get('diff') or []
    if isinstance(diff, dict):
        diff = list(diff.values())
    out = []
    for x in diff:
        out.append(dict(code=x.get('f12'), name=x.get('f14'), price=x.get('f2'),
                        chg=x.get('f3'), turnover=x.get('f8'), amount=x.get('f6'),
                        main_net=x.get('f62'), main_ratio=x.get('f184'),
                        xlarge_net=x.get('f66'), xlarge_ratio=x.get('f69'),
                        large_net=x.get('f72'), large_ratio=x.get('f75'),
                        medium_net=x.get('f78'), medium_ratio=x.get('f81'),
                        small_net=x.get('f84'), small_ratio=x.get('f87')))
    return out


# --------------------------------------------------------------------------
# 6. 全市场个股资金流快照（新浪，支持分页）
# --------------------------------------------------------------------------
SINA_SNAPSHOT = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'MoneyFlow.ssl_bkzj_ssggzj?page={page}&num={num}')


def get_sina_snapshot(page=1, num=100):
    """新浪全市场个股资金流快照（单页），返回 list[dict]。

    原始字段单位：changeratio 为小数(0.10=10%)，turnover 为倍数(271.7=27.17%)，
    ratioamount / r0_ratio 为小数(0.043=4.3%)，netamount 为元。
    """
    url = SINA_SNAPSHOT.format(page=page, num=num)
    r = _get(url, H_SINA)
    if r is None:
        return []
    try:
        d = json.loads(r.text.strip() or '[]')
    except Exception:
        return []
    out = []
    for x in d:
        if not isinstance(x, dict):
            continue
        sym = x.get('symbol') or ''
        code = sym[-6:] if len(sym) >= 6 else sym

        def f(k, scale=1.0, digits=2):
            try:
                return round(float(x.get(k, 0)) * scale, digits)
            except Exception:
                return None
        out.append(dict(
            source='sina', symbol=sym, code=code, name=x.get('name'),
            price=f('trade'), chg=f('changeratio', 100),
            turnover=f('turnover', 0.01), amount=f('amount'),
            main_net=f('netamount'), main_ratio=f('ratioamount', 100),
            xlarge_net=f('r0_net'), xlarge_ratio=f('r0_ratio', 100),
            xlarge_share=f('r0x_ratio'),
            in_amount=f('inamount'), out_amount=f('outamount'),
        ))
    return out


def get_sina_snapshot_all(max_pages=70, num=100):
    """拉取新浪全市场资金流快照（分页直到返回空）。

    返回 dict[code] = 资金流字段。这是当前最稳定的全市场资金流来源。
    注意：接口按代码排序分页，沪市代码排在第 40 页之后，
    故 max_pages 需足够大（70 页 ≈ 7000 只）。
    """
    out = {}
    for page in range(1, max_pages + 1):
        rows = get_sina_snapshot(page, num)
        if not rows:
            break
        for x in rows:
            out[x['code']] = x
    return out


if __name__ == '__main__':
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else '600863'
    print('== 个股逐日资金流 %s ==' % code)
    for row in get_daily_flow(code, 8):
        print('  %s [%-9s] 主力%+.0f万(%+.2f%%) 超大单%+.0f万(%+.2f%%) 收%s 涨跌%s%% 换手%s' % (
            row.get('date'), row.get('source'),
            (row.get('main_net') or 0) / 1e4, row.get('main_ratio') or 0,
            (row.get('xlarge_net') or 0) / 1e4, row.get('xlarge_ratio') or 0,
            row.get('close') or row.get('trade'), row.get('chg'), row.get('turnover')))
    print('\n== 实时快照 ==')
    for rt in get_realtime_flow_batch([code]):
        print('  %s %s 价%s 涨%s%% 主力%+.0f万(%s%%) 超大%+.0f万 大%+.0f万 中%+.0f万 小%+.0f万' % (
            rt['code'], rt['name'], rt['price'], rt['chg'],
            rt['main_net'] / 1e4, rt['main_ratio'], rt['xlarge_net'] / 1e4,
            rt['large_net'] / 1e4, rt['medium_net'] / 1e4, rt['small_net'] / 1e4))
    print('\n== 全市场主力净流入 TOP10 ==')
    for x in get_market_flow(10):
        print('  %s %-8s %+.0f万(%s%%) 涨%s%%' % (
            x['code'], x['name'], x['main_net'] / 1e4, x['main_ratio'], x['chg']))
