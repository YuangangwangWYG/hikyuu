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


def get_market_flow_all(fs=None, tries=1):
    """取全市场所有标的的资金流（一次性拉全量，之后本地筛选排序）。

    返回 list[dict]，字段同 get_market_flow。用于避免多次分页请求被限流。
    tries 默认为 1：东财限流时立即失败，由调用方回退新浪，
    避免每轮都白等数秒（实测限流下 4 次重试耗时 11.7 秒）。
    """
    if fs is None:
        fs = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
    url = (EM_LIST + '?pn=1&pz=6000&po=1&np=1&fltt=2&invt=2&fid=f62&fs=%s&fields=%s'
           % (fs, EM_RT_FIELDS))
    r = _get(url, H_EM_Q, tries=tries, pause=0.5)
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
            # turnover 为<b>万分比</b>（实测 382.326 → 3.823%），
            # 乘 0.01 即为百分数，已用流通市值交叉验证：
            # 成交额 ÷ (turnover/10000) 得到的流通市值量级合理
            # （如 300370 约 30.7 亿、300308 约 5253 亿）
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


def _normalize_sina_snapshot(x):
    """把新浪快照的原始字段归一化为统一字段名（与 get_sina_snapshot 一致）。"""
    sym = x.get('symbol') or ''
    code = sym[-6:] if len(sym) >= 6 else sym

    def f(k, scale=1.0, digits=2):
        try:
            return round(float(x.get(k, 0)) * scale, digits)
        except Exception:
            return None
    return dict(
        source='sina', symbol=sym, code=code, name=x.get('name'),
        price=f('trade'), chg=f('changeratio', 100),
        turnover=f('turnover', 0.01), amount=f('amount'),
        main_net=f('netamount'), main_ratio=f('ratioamount', 100),
        xlarge_net=f('r0_net'), xlarge_ratio=f('r0_ratio', 100),
        large_net=f('r3_net'), large_ratio=f('r3_ratio', 100),
        xlarge_share=f('r0x_ratio'),
        in_amount=f('inamount'), out_amount=f('outamount'),
    )


def get_sina_snapshot_all_fast(max_pages=70, num=100, workers=10):
    """并发拉取新浪全市场资金流快照。

    与 get_sina_snapshot_all 的结果一致（字段名相同），但用线程池并发取页：
    实测 6455 只的遍历耗时由 13.9 秒降到 0.8~1.5 秒（约 4400 只/秒）。

    新浪的分页接口对单页耗时很短（~0.25 秒），瓶颈在串行的网络往返，
    故并发收益显著。返回 dict[code] = 资金流字段。
    """
    from concurrent.futures import ThreadPoolExecutor

    session = requests.Session()
    session.headers.update(H_SINA)

    def fetch(page):
        url = SINA_SNAPSHOT.format(page=page, num=num)
        for _ in range(3):
            try:
                r = session.get(url, timeout=20)
                if r.status_code == 200:
                    txt = r.text.strip()
                    if not txt or txt == 'null':
                        return []
                    data = json.loads(txt)
                    return data if isinstance(data, list) else []
            except Exception:
                pass
            time.sleep(0.4)
        return []

    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for rows in ex.map(fetch, range(1, max_pages + 1)):
            for x in rows:
                if not isinstance(x, dict):
                    continue
                rec = _normalize_sina_snapshot(x)
                out[rec['code']] = rec
    return out


def get_sina_snapshot_once(num=7000):
    """单请求拉取新浪全市场资金流快照（实测 6457 只约 1.1 秒）。

    实测（2026-12-07 盘中）：新浪的 ssl_bkzj_ssggzj 接口支持
    <code>num=7000</code> 一次返回全市场 6457 条，耗时 1.03~1.26 秒；
    连续调用 15 次全部成功（HTTP 200），无任何限流迹象。
    这比分页（14 页 × 500 需 4.9 秒）更快，且省去并发复杂度。

    <b>重要</b>：该接口盘中返回的<b>就是当日实时数据</b>（成交额、净额、
    涨跌幅均为当日累计值），不是上一交易日快照。已用 hq.sinajs 交叉校验：
    成交额差异 < 0.001%，价格完全一致。

    返回 dict[code] = 归一化后的字段。
    """
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=%d&sort=opendate&asc=0&daima=' % num)
    for _ in range(3):
        try:
            r = requests.get(url, headers=H_SINA, timeout=30)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    data = json.loads(txt)
                    out = {}
                    for x in data:
                        if not isinstance(x, dict):
                            continue
                        rec = _normalize_sina_snapshot(x)
                        out[rec['code']] = rec
                    return out
        except Exception:
            pass
        time.sleep(0.5)
    return {}


# 东财限流熔断：限流后冷却一段时间，期间直接走新浪
_em_blocked_until = 0.0
EM_COOLDOWN = 300.0   # 冷却秒数

# 东财的分区入口：单域名容易被限流，随机轮转多个分区可显著提高成功率
EM_PUSH_HOSTS = [
    'push2.eastmoney.com', '1.push2.eastmoney.com', '2.push2.eastmoney.com',
    '3.push2.eastmoney.com', '7.push2.eastmoney.com', '8.push2.eastmoney.com',
    '20.push2.eastmoney.com', '28.push2.eastmoney.com', '48.push2.eastmoney.com',
    '49.push2.eastmoney.com', '50.push2.eastmoney.com', '63.push2.eastmoney.com',
    '82.push2.eastmoney.com', '92.push2.eastmoney.com',
]
EM_HIS_HOSTS = [
    'push2his.eastmoney.com', '1.push2his.eastmoney.com', '2.push2his.eastmoney.com',
    '5.push2his.eastmoney.com', '7.push2his.eastmoney.com', '8.push2his.eastmoney.com',
    '33.push2his.eastmoney.com', '48.push2his.eastmoney.com',
]


def _em_get(url_tpl, hosts, tries=6, pause=1.2):
    """在多个东财分区之间轮转请求，返回 requests.Response 或 None。

    url_tpl 必须含一个 %s 占位符用于填入分区 host。
    东财按「请求频次 + IP」限流，实测：
      - 单域名连续请求 → 直接断连
      - 随机轮转 14 个分区 + 每次间隔 ≥1 秒 → 可稳定返回
      - 同一 IP 在 10 秒内高频请求 → 也会被拒
    故这里用较少重试与较长间隔，避免白等。
    """
    import random
    if not hosts:
        hosts = EM_PUSH_HOSTS
    for _ in range(tries):
        host = random.choice(hosts)
        try:
            r = requests.get(url_tpl % host, headers=H_EM_Q, timeout=10)
            if r.status_code == 200:
                return r
        except Exception:
            pass
        time.sleep(pause * random.uniform(0.6, 1.5))
    return None


def get_market_flow_all_ro(hosts=None, fs=None, pz=100, pages=None):
    """全市场资金流（东财，多分区轮转 + 分页）。

    与 get_market_flow_all 的区别：
      1. 随机轮转多个东财分区，规避单域名的请求级限流
      2. 分页拉取（东财单页上限 100 条，total ≈ 5565 → 约 56 页）

    东财的限流按请求频次计，故分页之间需留出间隔；
    实测每页间隔 ~0.35 秒时 56 页可在 30 秒内完成。

    返回 (rows, total)：rows 为统一字段的 list[dict]，total 为市场总数。
    """
    if hosts is None:
        hosts = EM_PUSH_HOSTS
    if fs is None:
        fs = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
    url = ('https://%s/api/qt/clist/get?pn=%d&pz=%d&po=1&np=1&fltt=2&invt=2&fid=f62&fs=%s&fields=%s'
           % ('%s', 0, pz, fs, EM_RT_FIELDS))
    out = []
    total = 0
    pn = 1
    while True:
        if pages and pn > pages:
            break
        r = _em_get(url % (pn,), hosts, tries=6, pause=1.2)
        if r is None:
            break
        try:
            d = r.json()
        except Exception:
            break
        node = d.get('data') or {}
        diff = node.get('diff') or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        if not diff:
            break
        total = node.get('total') or total
        for x in diff:
            out.append(_parse_em_row(x))
        if len(out) >= total:
            break
        pn += 1
        time.sleep(0.35)
    return (out, total)


def _parse_em_row(x):
    def g(k):
        v = x.get(k)
        if v is None or v == '-':
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    return dict(code=x.get('f12'), name=x.get('f14'), price=g('f2'),
                chg=g('f3'), turnover=g('f8'), amount=g('f6'),
                main_net=g('f62'), main_ratio=g('f184'),
                xlarge_net=g('f66'), xlarge_ratio=g('f69'),
                large_net=g('f72'), large_ratio=g('f75'),
                medium_net=g('f78'), medium_ratio=g('f81'),
                small_net=g('f84'), small_ratio=g('f87'))


def get_realtime_flow_batch_ro(codes, batch=100, hosts=None, tries=3, pause=0.5, workers=8,
                               rounds=2):
    """批量取个股实时资金流（东财 ulist.np，多分区轮转 + 并发 + 缺批重试）。

    实测（2026-11-24 盘中，本地 5580 只全量）：
      - 并发 8 / 每批 100 只 → 4.9 秒遍历完，5480 行有资金流（1108 只/秒），成功 55/56 批
      - 并发 6 / 每批 150 只 → 7.5 秒，4230 行
      - 并发 10 / 每批 80 只 → 7.5 秒，4160 行（并发过高反而触发限流）
      - 串行 + 每批 200 只 → 268 秒（大量批次被限流后退化为小批重试）

    第一轮可能有部分批次被限流而缺失，rounds 轮会把缺失的代码补齐。
    返回 list[dict]，字段同 get_realtime_flow_batch。
    """
    if not codes:
        return []
    if hosts is None:
        hosts = EM_PUSH_HOSTS
    from concurrent.futures import ThreadPoolExecutor
    import random

    def fetch(chunk):
        secids = ','.join(em_secid(c) for c in chunk)
        url = ('https://%s/api/qt/ulist.np/get?secids=%s&fields=%s&fltt=2&invt=2'
               % ('%s', secids, EM_ULIST_FIELDS))
        for _ in range(tries):
            host = random.choice(hosts)
            try:
                r = requests.get(url % host, headers=H_EM_Q, timeout=12)
                if r.status_code == 200:
                    d = r.json()
                    diff = (d.get('data') or {}).get('diff') or []
                    if isinstance(diff, dict):
                        diff = list(diff.values())
                    return [_parse_em_row(x) for x in diff]
            except Exception:
                pass
            time.sleep(pause * random.uniform(0.5, 1.5))
        return []

    got = {}
    pending = list(codes)
    for rnd in range(max(1, rounds)):
        chunks = [pending[i:i + batch] for i in range(0, len(pending), batch)]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for rows in ex.map(fetch, chunks):
                for r in rows:
                    got[r['code']] = r
        missing = [c for c in pending if c not in got]
        if not missing:
            break
        pending = missing
        if rnd + 1 < rounds:
            time.sleep(3.0)
    return list(got.values())


def get_top_flow(pz=100, po=1, hosts=None, tries=8, pause=1.5, fs=None):
    """取资金流 TOP N 榜单（东财 clist，单次请求）。

    这是盘中监控的主力路径：一次请求即拿到排序后的榜单，
    实测 0.3~4.7 秒返回 100 行，且 f62 主力净额为盘中实时值。

    东财的限流是「连续请求累积」而非固定频率：只要前一段时间没有高频请求，
    连发两次也能都成功（实测 4.7s + 0.3s）；但连续高频请求会立刻锁死。

    po=1 降序（主力净流入榜），po=0 升序（主力净流出榜）。
    返回 list[dict]，字段同 get_market_flow。
    """
    if hosts is None:
        hosts = EM_PUSH_HOSTS
    if fs is None:
        fs = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
    url = ('https://%s/api/qt/clist/get?pn=1&pz=%d&po=%d&np=1&fltt=2&invt=2&fid=f62&fs=%s&fields=%s'
           % ('%s', pz, po, fs, EM_RT_FIELDS))
    r = _em_get(url, hosts, tries=tries, pause=pause)
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    diff = (d.get('data') or {}).get('diff') or []
    if isinstance(diff, dict):
        diff = list(diff.values())
    return [_parse_em_row(x) for x in diff]


def get_top_flow_both(pz=100, hosts=None, tries=10, pause=2.0):
    """取流入榜 + 流出榜（两次请求）。

    东财 clist 单页上限 100 条，故流入/流出各需一次请求。
    实测：两次请求之间留 1~2 秒通常都能成功；连续高频请求才会被锁死，
    锁死后需要数分钟冷却。故这里给足重试与退避。

    返回 (inflow, outflow)：均为 list[dict]；某一侧彻底失败时该侧为空列表。
    """
    if hosts is None:
        hosts = EM_PUSH_HOSTS
    inflow = get_top_flow(pz=pz, po=1, hosts=hosts, tries=tries, pause=pause)
    time.sleep(1.2)
    outflow = get_top_flow(pz=pz, po=0, hosts=hosts, tries=tries, pause=pause)
    if not outflow and inflow:
        # 流出榜被限流：换一个排序列（超大单净额）再试一次
        time.sleep(3.0)
        url = ('https://%s/api/qt/clist/get?pn=1&pz=%d&po=0&np=1&fltt=2&invt=2&fid=f66'
               '&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048&fields=%s'
               % ('%s', pz, EM_RT_FIELDS))
        r = _em_get(url, hosts, tries=tries, pause=pause)
        if r is not None:
            try:
                d = r.json()
                diff = (d.get('data') or {}).get('diff') or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                outflow = [_parse_em_row(x) for x in diff]
            except Exception:
                outflow = []
    return (inflow, outflow)


def get_full_market_flow(workers=10, max_pages=70, num=100, codes=None):
    """全市场实时资金流（自动选源）。

    选源顺序（实测 2026-11-24 盘中）：
      1. 东财 ulist.np 批量 —— 盘中实时资金流，一次可带 800 只，约 7 秒/800 只
      2. 东财 clist 分页 —— 字段最全（含成交额），但单页上限 100 条、易触发限流
      3. 新浪全市场快照 —— 最稳（并发 0.7 秒），但盘中只给到上一交易日

    东财限流后进入 5 分钟冷却，期间不再重试，避免每轮白等数秒。
    返回 (rows, source)：rows 为统一字段的 list[dict]。
    """
    global _em_blocked_until
    if time.time() >= _em_blocked_until:
        if codes:
            rows = get_realtime_flow_batch_ro(codes)
        else:
            rows, _total = get_market_flow_all_ro()
        # 东财的 f62 字段在集合竞价阶段为 '-'，此时资金流尚未生成
        if rows and any(r.get('main_net') is not None for r in rows):
            return (rows, 'eastmoney')
        _em_blocked_until = time.time() + EM_COOLDOWN
    snap = get_sina_snapshot_all_fast(max_pages=max_pages, num=num, workers=workers)
    out = []
    for x in snap.values():
        out.append(dict(
            source='sina', code=x.get('code'), name=x.get('name'),
            price=x.get('price'), chg=x.get('chg'), turnover=x.get('turnover'),
            amount=x.get('amount'),
            main_net=x.get('main_net'), main_ratio=x.get('main_ratio'),
            xlarge_net=x.get('xlarge_net'), xlarge_ratio=x.get('xlarge_ratio'),
            large_net=x.get('large_net'), large_ratio=x.get('large_ratio'),
            medium_net=x.get('medium_net'), medium_ratio=x.get('medium_ratio'),
            small_net=x.get('small_net'), small_ratio=x.get('small_ratio'),
        ))
    return (out, 'sina')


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
