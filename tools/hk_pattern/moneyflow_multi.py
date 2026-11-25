# -*- coding: utf-8 -*-
"""多源 A 股资金流融合层：东财 / 雪球 / 同花顺 / 新浪。

背景（2026-11-24 盘中实测）：
  - 单一数据源都有限流或覆盖缺口，必须多源互备
  - 各源的口径不同，混用会得出相反结论，必须显式区分：
      东财   f62        = 主力净额（超大单 + 大单），五档分单的唯一来源
      同花顺 净额        = 全单净额（流入 - 流出）
      雪球   amount     = 全单累计净额（与同花顺同口径）
      新浪   netamount  = 全单净额（实测恒等于 inamount - outamount）
    故统一字段 net_all（全单净额）与 net_main（主力净额）分别承载，
    绝不用单一字段混装两个口径——实测同花顺与东财的 TOP10 几乎不重叠，
    寒武纪在两边都进前三但数值相差 65%。

各源实测能力：
  | 源     | 盘中实时 | 全市场耗时 | 覆盖       | 五档 | 限流特征             |
  |--------|----------|------------|------------|------|----------------------|
  | 东财   | 是       | 1.3~31 秒  | 5580       | 是   | 累积式，连发后降 3%  |
  | 雪球   | 是       | 10.3 秒    | 5224/5580  | 否   | IP 级累积，打满封锁   |
  | 同花顺 | 是       | 11.7 秒    | 5219/5580  | 否   | 需 hexin-v，并发即限流 |
  | 新浪   | 否(昨收) | 0.85 秒    | 6455       | 否   | 稳定                 |

  覆盖缺口的实测成因：
  - 雪球缺 356 只北交所（92/83/87/43 开头），试遍 SZ/BJ/SH 前缀均为空
  - 同花顺同样不覆盖北交所（0/356）
  - 新浪完整覆盖北交所（356/356），是北交所的唯一资金流来源
  - 另有个别票当日停牌，各源均为空（成交量 0、现价 = 昨收）

用法：
    from moneyflow_multi import get_market_flow_multi

    # 融合全市场资金流，默认东财为主源（唯一提供五档分单）
    result = get_market_flow_multi()
    print(result['source'], result['realtime'], result['elapsed'], len(result['rows']))

    # 强制指定主源
    result = get_market_flow_multi(primary='xueqiu')

    # 只看主力口径（仅东财提供）
    rows = [r for r in result['rows'] if r['net_main'] is not None]
"""
import re
import time

import requests

import moneyflow as mf
import moneyflow_realtime as mr

# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------
UA_XQ = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/120.0 Safari/537.36'}
UA_UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/90.0.4430.85 Safari/537.36'}

# 熔断状态：{源名: 冷却截止时间戳}
_blocked_until = {}
COOLDOWN = 300.0

# 判定某源是否被限流的最低覆盖率。
# 东财限流后仍会返回少量数据（实测 1280/5580），只看「非空」会误判为成功；
# 雪球的正常覆盖率上限约 93.5%（缺北交所），故阈值取 0.5，两源都能正确判定。
MIN_COVER_RATIO = 0.5


def _is_blocked(source):
    return time.time() < _blocked_until.get(source, 0.0)


def _block(source, seconds=COOLDOWN):
    _blocked_until[source] = time.time() + seconds


def _unblock(source):
    _blocked_until.pop(source, None)


def _parse_amount(v):
    """解析同花顺的金额字符串：'1.72亿' -> 1.72e8，'3495.00万' -> 3.495e7。"""
    s = str(v).strip()
    try:
        if s.endswith('亿'):
            return float(s[:-1]) * 1e8
        if s.endswith('万'):
            return float(s[:-1]) * 1e4
        return float(s)
    except (TypeError, ValueError):
        return None


def xq_symbol(code):
    """雪球代码格式：SH/SZ + 代码。北交所雪球不支持，返回 None。"""
    if code.startswith(('60', '68')):
        return 'SH' + code
    if code.startswith(('43', '83', '87', '88', '92')):
        return None
    return 'SZ' + code


# --------------------------------------------------------------------------
# 1. 雪球：分钟级累计净额曲线
# --------------------------------------------------------------------------
XQ_FLOW = 'https://stock.xueqiu.com/v5/stock/capital/flow.json?symbol=%s&type=1'


def get_xq_flow_batch(codes, workers=40, tries=2, session=None):
    """批量取雪球资金流，返回 dict[code] = dict。

    雪球接口只接受单只代码（逗号拼接会返回空 items），故逐只并发请求。
    实测全市场 5580 只并发 40 → 10.3 秒，连续 3 轮无衰减；
    但请求量打满后会触发 IP 级封锁（返回「访问提示」HTML 而非 JSON），
    故调用方需配合熔断。

    返回的 amount 是当日累计全单净额（元），末点即当前值。
    """
    from concurrent.futures import ThreadPoolExecutor

    s = session or requests.Session()
    out = {}
    targets = [(c, xq_symbol(c)) for c in codes]
    targets = [(c, sym) for c, sym in targets if sym]

    def fetch(code, sym):
        for _ in range(tries):
            try:
                r = s.get(XQ_FLOW % sym,
                          headers=dict(UA_XQ, Referer='https://xueqiu.com/S/%s' % sym),
                          timeout=12)
                if r.status_code != 200:
                    continue
                txt = r.text.strip()
                # 被封锁时返回 HTML 访问提示页
                if not txt.startswith('{'):
                    continue
                d = r.json()
                items = (d.get('data') or {}).get('items') or []
                if not items:
                    return (code, None)
                last = items[-1]
                return (code, {'net_all': last.get('amount'),
                               'points': len(items),
                               'last_ts': last.get('timestamp')})
            except Exception:
                pass
            time.sleep(0.3)
        return (code, None)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for code, rec in ex.map(lambda t: fetch(*t), targets):
            if rec:
                out[code] = rec
    return out


def get_xq_quote(code, session=None):
    """雪球个股快照（现价/涨跌幅/成交额），用于给资金流补价格。"""
    s = session or requests.Session()
    sym = xq_symbol(code)
    if not sym:
        return None
    try:
        r = s.get('https://stock.xueqiu.com/v5/stock/quote.json?symbol=%s' % sym,
                  headers=dict(UA_XQ, Referer='https://xueqiu.com/S/%s' % sym), timeout=12)
        txt = r.text.strip()
        if not txt.startswith('{'):
            return None
        q = (r.json().get('data') or {}).get('quote') or {}
        if q.get('current') in (None, 0):
            return None
        return dict(price=q.get('current'), chg=q.get('percentage'),
                    amount=(q.get('total_amount') or 0) or None,
                    turnover=q.get('turnover_rate'))
    except Exception:
        return None


# --------------------------------------------------------------------------
# 2. 新浪行情：批量补价格（0.55 秒覆盖 5580 只）
# --------------------------------------------------------------------------
SINA_QUOTE = 'https://hq.sinajs.cn/list='


def get_sina_quotes(codes, workers=20, chunk=100):
    """批量取新浪行情快照，返回 dict[code] = dict(price, chg, amount, turnover)。

    实测并发 20 / 每批 100 只 → 5580 只 0.55 秒，字段稳定。
    """
    from concurrent.futures import ThreadPoolExecutor

    def sym(code):
        return ('sh' if code.startswith(('60', '68')) else 'sz') + code

    def fetch(part):
        url = SINA_QUOTE + ','.join(sym(c) for c in part)
        for _ in range(3):
            try:
                r = requests.get(url, headers=mf.H_SINA, timeout=12)
                if r.status_code == 200:
                    return r.text
            except Exception:
                pass
            time.sleep(0.3)
        return ''

    chunks = [codes[i:i + chunk] for i in range(0, len(codes), chunk)]
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for txt in ex.map(fetch, chunks):
            for line in txt.split('\n'):
                if '="' not in line:
                    continue
                head, body = line.split('="', 1)
                body = body.rstrip('";')
                m = re.search(r'(sh|sz|bj)(\d{6})$', head.strip())
                if not m:
                    continue
                code = m.group(2)
                p = body.split(',')
                if len(p) < 10:
                    continue

                def f(i):
                    try:
                        return float(p[i])
                    except (TypeError, ValueError, IndexError):
                        return None
                # 新浪字段：0名称 1今开 2昨收 3现价 4最高 5最低 ... 8成交量(股) 9成交额(元)
                price = f(3)
                prev = f(2)
                chg = None
                if price is not None and prev:
                    chg = (price - prev) / prev * 100
                out[code] = dict(price=price, chg=chg, amount=f(9),
                                 prev_close=prev, name=p[0] or None)
    return out


# --------------------------------------------------------------------------
# 3. 同花顺：全单流入/流出/净额（需 hexin-v 反爬校验头）
# --------------------------------------------------------------------------
def _ths_hexin_v():
    """生成同花顺的 hexin-v 请求头（由 ths.js 计算）。

    依赖 py_mini_racer 与 akshare 自带的 ths.js；
    两者缺失时返回 None，此时同花顺请求会被 401 拒绝。
    """
    try:
        import py_mini_racer
        from akshare.datasets import get_ths_js
        path = get_ths_js('ths.js')
        with open(path, encoding='utf-8') as f:
            js = f.read()
        ctx = py_mini_racer.MiniRacer()
        ctx.eval(js)
        return ctx.call('v')
    except Exception:
        return None


def _ths_headers(v_code):
    h = {
        'Accept': 'text/html, */*; q=0.01',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Connection': 'keep-alive',
        'Host': 'data.10jqka.com.cn',
        'Pragma': 'no-cache',
        'Referer': 'http://data.10jqka.com.cn/funds/hyzjl/',
        'User-Agent': UA_UA['User-Agent'],
        'X-Requested-With': 'XMLHttpRequest',
    }
    if v_code:
        h['hexin-v'] = v_code
    return h


def get_ths_flow(tries=2, max_fail=8, max_pages=None):
    """取同花顺个股资金流，返回 (rows, ok)。

    rows 为 list[dict]，字段：code, name, price, chg, turnover,
    net_all, in_amount, out_amount, amount。
    ok 为 False 表示被反爬拦截（hexin-v 失效）。

    实测同花顺对并发敏感：串行取 30 页成功 29/30（每页 0.25 秒），
    并发 3 与并发 6 都只成功 10/30，且因失败重试反而更慢（0.45~0.80 秒/页）。
    故这里保持串行，105 页约 26 秒。

    被限流时若逐页重试，105 页 × 重试等待会拖到 4 分钟以上，
    故连续失败 max_fail 页后立即放弃并返回已取到的部分。

    max_pages 限制最多取多少页（每页 50 只）：
    同花顺按涨跌幅排序，前若干页已覆盖活跃标的；
    盘中轮询场景用 max_pages=20（1000 只）可把耗时压到 5 秒内，
    且大幅降低触发限流的概率——实测取满 105 页后接口会锁数分钟。
    """
    from io import StringIO
    import pandas as pd
    from bs4 import BeautifulSoup

    v_code = _ths_hexin_v()
    headers = _ths_headers(v_code)

    def get(url):
        for i in range(tries):
            try:
                r = requests.get(url, headers=headers, timeout=20)
                if r.status_code == 200:
                    return r
            except Exception:
                pass
            time.sleep(0.4 * (i + 1))
        return None

    # 首页用于取得总页数
    r = get('http://data.10jqka.com.cn/funds/ggzjl/field/code/order/desc/ajax/1/free/1/')
    if r is None:
        return ([], False)
    try:
        soup = BeautifulSoup(r.text, features='lxml')
        span = soup.find(name='span', attrs={'class': 'page_info'})
        page_num = int(span.text.split('/')[1])
    except Exception:
        return ([], False)

    url = 'http://data.10jqka.com.cn/funds/ggzjl/field/zdf/order/desc/page/%d/ajax/1/free/1/'
    rows = []
    fails = 0
    last_page = min(page_num, max_pages) if max_pages else page_num
    for page in range(1, last_page + 1):
        rr = get(url % page)
        if rr is None:
            fails += 1
            if fails >= max_fail:
                break
            continue
        fails = 0
        try:
            df = pd.read_html(StringIO(rr.text))[0]
        except Exception:
            continue
        for _, x in df.iterrows():
            code = str(x.get('股票代码', '')).strip().zfill(6)
            if not code.isdigit() or len(code) != 6:
                continue
            rows.append(dict(
                source='ths', code=code, name=x.get('股票简称'),
                price=_f(x.get('最新价')), chg=_f(x.get('涨跌幅')),
                turnover=_f(x.get('换手率')),
                net_all=_parse_amount(_col(x, '净额')),
                in_amount=_parse_amount(_col(x, '流入资金')),
                out_amount=_parse_amount(_col(x, '流出资金')),
                amount=_parse_amount(_col(x, '成交额')),
            ))
    return (rows, True)


def _col(row, name):
    """按列名取值，兼容「净额」与「净额(元)」两种表头。

    同花顺原始 HTML 表头带「(元)」后缀，而 akshare 改名后的版本不带，
    两种都要能取到。
    """
    if name in row:
        return row[name]
    for k in row.keys():
        if str(k).startswith(name):
            return row[k]
    return None


def _f(v):
    try:
        return float(str(v).strip().rstrip('%'))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# 4. 东财：主力口径 + 五档
# --------------------------------------------------------------------------
def get_em_flow(codes, workers=8, batch=100, rounds=2, probe=True):
    """取东财全市场资金流，返回 dict[code] = dict。

    东财独有五档分单（超大/大/中/小），net_main 即主力净额（超大单 + 大单）；
    五档之和即全单净额，可补出 net_all。

    probe=True 时先用一个 20 只的小批探测可用性：东财被限流后
    全量请求会逐批重试，56 批 × 3 次重试 × 0.5~1.5 秒等待 ≈ 90 秒白等，
    故先用小批快速判定，能通再拉全量。
    """
    if probe:
        sample = codes[:20]
        t0 = time.time()
        test = mf.get_realtime_flow_batch_ro(sample, batch=20, workers=1, rounds=1)
        ok = sum(1 for r in test if r.get('main_net') is not None)
        if ok < len(sample) * 0.5:
            return {}
        print('  东财探测通过 (%d/%d, %.1f 秒)，开始全量' % (ok, len(sample), time.time() - t0))
    rows = mf.get_realtime_flow_batch_ro(codes, batch=batch, workers=workers, rounds=rounds)
    out = {}
    for r in rows:
        if not r.get('code'):
            continue
        tiers = (r.get('xlarge_net'), r.get('large_net'),
                 r.get('medium_net'), r.get('small_net'))
        net_all = sum(t for t in tiers if t is not None) if any(t is not None for t in tiers) else None
        out[r['code']] = dict(
            source='eastmoney', name=r.get('name'), price=r.get('price'),
            chg=r.get('chg'), turnover=r.get('turnover'), amount=r.get('amount'),
            net_main=r.get('main_net'), net_all=net_all, main_ratio=r.get('main_ratio'),
            xlarge_net=r.get('xlarge_net'), xlarge_ratio=r.get('xlarge_ratio'),
            large_net=r.get('large_net'), large_ratio=r.get('large_ratio'),
            medium_net=r.get('medium_net'), medium_ratio=r.get('medium_ratio'),
            small_net=r.get('small_net'), small_ratio=r.get('small_ratio'),
        )
    return out


# --------------------------------------------------------------------------
# 5. 融合主入口
# --------------------------------------------------------------------------
# 降级顺序：东财独有五档分单，是主力口径的唯一来源，故排第一；
# 雪球速度快、无累积限流时是最佳全覆盖源，但被封锁后需冷却 5 分钟；
# 同花顺覆盖全但无五档；新浪最稳，且是北交所的唯一资金流来源。
PRIORITY = ('eastmoney', 'xueqiu', 'ths', 'sina')


def get_market_flow_multi(codes=None, primary='eastmoney', workers=40,
                          fallback=True, quote_source='sina', ths_pages=20):
    """融合多源资金流，返回 dict。

    返回结构：
      rows       list[dict]，统一字段
      source     实际使用的主源名
      sources    各源贡献的代码数
      elapsed    耗时（秒）
      caliber    口径说明

    统一字段（每个都有）：
      code, name, board, price, chg, turnover, amount
      net_all    全单净额（元）—— 雪球 / 同花顺 / 新浪有
      net_main   主力净额（元）—— 东财 / 新浪有
      net_ratio  主力净占比 %（仅东财有）
      xlarge_net / large_net / medium_net / small_net  五档分单（仅东财有）
      src        该行数据的来源
      caliber    该行 net 字段的口径标注
      realtime   该行是否盘中实时（新浪资金流是昨收快照，为 False）

    熔断策略：某个源被封锁后冷却 300 秒，期间直接跳过；
    主源不可用时按 PRIORITY 顺序自动降级。
    仅当所有实时源都不可用时才会退化到新浪（昨收数据），
    此时返回的 realtime 为 False，调用方必须自行判断是否可用。

    ths_pages 限制同花顺最多取多少页（每页 50 只，默认 20 页 = 1000 只）：
    同花顺取满 105 页后接口会锁数分钟，盘中轮询必须限页。
    设为 None 则取满全部页。
    """
    t0 = time.time()
    if codes is None:
        wl = mr.load_a_share_codes()
        codes = sorted(wl) if wl else []
    if not codes:
        return dict(rows=[], source='none', sources={}, elapsed=0.0, caliber='')

    src_stat = {}
    merged = {}

    # 字段优先级：同口径下实时源覆盖昨收源。
    # 东财/雪球/同花顺是盘中实时，新浪资金流是昨收快照，
    # 故新浪的 net_all 优先级最低（但它仍是北交所唯一来源）。
    FIELD_PRIORITY = {
        'net_all': ('eastmoney', 'ths', 'xueqiu', 'sina'),
        'net_main': ('eastmoney',),
    }
    # 实时源（盘中实时）与快照源（昨收）的区分
    REALTIME_SRC = ('eastmoney', 'xueqiu', 'ths')

    def _better(field, src, cur_src):
        """判断新源的同字段值是否应覆盖已有值。"""
        order = FIELD_PRIORITY.get(field)
        if not order:
            return False
        if cur_src is None:
            return True
        try:
            return order.index(src) < order.index(cur_src)
        except ValueError:
            return False

    def merge(code, rec):
        """把单源的记录并入结果。

        同口径的多源冲突时按 FIELD_PRIORITY 取更实时的源；
        不同口径（net_main 与 net_all）互不覆盖，分别保留。
        """
        cur = merged.setdefault(code, dict(
            code=code, name=None, board=mr.board_of(code), price=None, chg=None,
            turnover=None, amount=None, net_all=None, net_main=None, net_ratio=None,
            xlarge_net=None, xlarge_ratio=None, large_net=None, large_ratio=None,
            medium_net=None, medium_ratio=None, small_net=None, small_ratio=None,
            src=[], caliber=set(), realtime=False, _field_src={}))
        src = rec.get('source')
        for k, v in rec.items():
            if k == 'source' or v is None:
                continue
            if cur.get(k) is None:
                cur[k] = v
                if k in FIELD_PRIORITY:
                    cur['_field_src'][k] = src
            elif k in FIELD_PRIORITY and _better(k, src, cur['_field_src'].get(k)):
                cur[k] = v
                cur['_field_src'][k] = src
        if src:
            cur['src'].append(src)
            if src in REALTIME_SRC:
                cur['realtime'] = True
        if rec.get('net_main') is not None:
            cur['caliber'].add('主力')
        if rec.get('net_all') is not None:
            cur['caliber'].add('全单')
        return cur

    # ---- 分层取数 ----
    # 每个源有明确职责，互不重复消耗配额：
    #   东财  主口径：主力净额 + 五档分单（唯一提供五档的源）
    #   雪球  补全单口径：net_all，覆盖沪深（不含北交所）
    #   同花顺 补全单口径 + 流入/流出明细
    #   新浪  补北交所（雪球/同花顺均不覆盖）+ 补价格 + 兜底
    want = set(codes)
    used_primary = None
    sina_cache = {}

    def sina_snap():
        """新浪快照只取一次，缓存复用（避免重复请求 70 页）。"""
        if not sina_cache:
            sina_cache['d'] = mf.get_sina_snapshot_all_fast(max_pages=70, num=100, workers=10)
        return sina_cache['d']

    def pull(s):
        """取某个源的数据并并入，返回并入的条数；失败返回 -1。

        覆盖不足 MIN_COVER_RATIO 时视为该源被限流，返回 -1 触发熔断，
        避免在额度耗尽时继续消耗配额（东财限流后仍会返回少量数据，
        若只看「非空」会误判为成功）。
        """
        if s == 'eastmoney':
            got = get_em_flow(codes, workers=8)
            if not got or len(got) < len(codes) * MIN_COVER_RATIO:
                return -1
            for code, rec in got.items():
                merge(code, rec)
            return len(got)
        if s == 'xueqiu':
            got = get_xq_flow_batch(codes, workers=workers)
            if len(got) < len(codes) * MIN_COVER_RATIO:
                return -1
            for code, rec in got.items():
                merge(code, dict(source='xueqiu', net_all=rec['net_all']))
            return len(got)
        if s == 'ths':
            rows, ok = get_ths_flow(max_pages=ths_pages)
            if not ok or not rows:
                return -1
            hit = [r for r in rows if r['code'] in want]
            # 同花顺被限流时仍会返回部分页（实测 650/5580），
            # 只看「非空」会把残缺数据当成功，故按覆盖率判定。
            # 限页取数时覆盖率天然偏低，阈值相应放宽到 5%。
            ratio = 0.05 if ths_pages else MIN_COVER_RATIO
            if len(hit) < len(codes) * ratio:
                return -1
            for rec in hit:
                merge(rec['code'], rec)
            return len(hit)
        if s == 'sina':
            snap = sina_snap()
            if not snap:
                return -1
            hit = [c for c in snap if c in want]
            if len(hit) < len(codes) * MIN_COVER_RATIO:
                return -1
            for code in hit:
                rec = snap[code]
                # 新浪的 netamount 实测恒等于 inamount - outamount（全单净额），
                # 并非主力口径；主力口径只能用 r0_net（超大单）近似，故只给 net_all。
                net_all = None
                if rec.get('in_amount') is not None and rec.get('out_amount') is not None:
                    net_all = rec['in_amount'] - rec['out_amount']
                merge(code, dict(
                    source='sina', name=rec.get('name'), price=rec.get('price'),
                    chg=rec.get('chg'), turnover=rec.get('turnover'),
                    amount=rec.get('amount'), net_all=net_all))
            return len(hit)
        return -1

    # 主源：优先取到它，失败则按 PRIORITY 降级
    order = [primary] + [s for s in PRIORITY if s != primary]
    degraded = []
    for s in order:
        if s != primary and not fallback:
            break
        if _is_blocked(s):
            degraded.append(s)
            continue
        n = pull(s)
        if n < 0:
            _block(s)
            degraded.append(s)
            continue
        src_stat[s] = n
        if used_primary is None:
            used_primary = s
        # 主源已拿到即可收尾：剩余缺口（北交所等）由新浪一次性补齐，
        # 不必再消耗其它源的配额——多拉一个源会多等一个源的耗时。
        if used_primary == primary:
            break

    # ---- 补北交所等缺口（新浪覆盖最全，是北交所唯一资金流来源） ----
    missing = [c for c in codes if c not in merged]
    if missing:
        snap = sina_snap()
        for code in missing:
            rec = snap.get(code)
            if not rec:
                continue
            net_all = None
            if rec.get('in_amount') is not None and rec.get('out_amount') is not None:
                net_all = rec['in_amount'] - rec['out_amount']
            merge(code, dict(
                source='sina', name=rec.get('name'), price=rec.get('price'),
                chg=rec.get('chg'), turnover=rec.get('turnover'),
                amount=rec.get('amount'), net_all=net_all))
        src_stat.setdefault('sina', len(snap))

    # ---- 补价格 ----
    need_quote = [c for c, r in merged.items()
                  if r.get('price') is None and r.get('chg') is None]
    if need_quote and quote_source == 'sina':
        quotes = get_sina_quotes(need_quote)
        for code, q in quotes.items():
            r = merged.get(code)
            if not r:
                continue
            if r.get('price') is None:
                r['price'] = q.get('price')
            if r.get('chg') is None:
                r['chg'] = q.get('chg')
            if r.get('amount') is None:
                r['amount'] = q.get('amount')
            if r.get('name') is None:
                r['name'] = q.get('name')

    # ---- 输出 ----
    rows = []
    for code, r in merged.items():
        caliber = '+'.join(sorted(r['caliber'])) if r['caliber'] else '无'
        r['src'] = '+'.join(sorted(set(r['src'])))
        r['caliber'] = caliber
        r['net_all_src'] = r['_field_src'].get('net_all')
        r['net_main_src'] = r['_field_src'].get('net_main')
        del r['_field_src']
        rows.append(r)
    rows.sort(key=lambda x: (x['net_main'] if x['net_main'] is not None
                             else x['net_all'] or 0), reverse=True)
    rt = sum(1 for r in rows if r['realtime'])
    # 实时性判定：只要有任一盘中实时源贡献了数据即视为实时。
    # 不能用「实时行占比过半」——同花顺限页时只覆盖 950/5580（17%），
    # 但这些正是活跃标的的实时净额，占比低不代表数据不实时。
    live_src = [s for s in src_stat if s in REALTIME_SRC]
    is_rt = bool(live_src)
    warn = ''
    if not is_rt and rows:
        warn = ('所有盘中实时源均不可用（%s），已退化为新浪昨收快照；'
                '本轮数据非盘中实时，不可用于实时决策'
                % ('、'.join(degraded) if degraded else '无实时源可用'))
    return dict(rows=rows, source=used_primary or 'none', sources=src_stat,
                elapsed=time.time() - t0,
                realtime=is_rt, realtime_count=rt,
                live_sources=live_src,
                degraded=degraded, warning=warn,
                caliber='net_main=主力口径(超大单+大单，仅东财)；'
                        'net_all=全单口径(流入-流出，雪球/同花顺/新浪)，两者不可混用')


def get_source_status():
    """返回各源的熔断状态，便于排查。"""
    now = time.time()
    return {s: round(_blocked_until.get(s, 0.0) - now, 1) if _is_blocked(s) else 0.0
            for s in PRIORITY}


# --------------------------------------------------------------------------
# 6. 输出
# --------------------------------------------------------------------------
CSV_FIELDS = ['排名', '代码', '名称', '板块', '现价', '涨跌幅%', '换手%',
              '主力净额(万)', '主力净占比%', '超大单(万)', '大单(万)', '中单(万)', '小单(万)',
              '全单净额(万)', '成交额(万)', '是否涨停', '数据源', '口径', '实时']


def build_rows(result):
    """把融合结果转成扁平的输出行。"""
    rows = []
    for i, r in enumerate(result['rows'], 1):
        net_main = r.get('net_main')
        net_all = r.get('net_all')
        rows.append({
            '排名': i,
            '代码': r['code'],
            '名称': r.get('name'),
            '板块': r.get('board'),
            '现价': r.get('price'),
            '涨跌幅%': round(r['chg'], 2) if r.get('chg') is not None else None,
            '换手%': r.get('turnover'),
            '主力净额(万)': round(net_main / 1e4, 1) if net_main is not None else None,
            '主力净占比%': r.get('net_ratio'),
            '超大单(万)': (round(r['xlarge_net'] / 1e4, 1)
                       if r.get('xlarge_net') is not None else None),
            '大单(万)': (round(r['large_net'] / 1e4, 1)
                      if r.get('large_net') is not None else None),
            '中单(万)': (round(r['medium_net'] / 1e4, 1)
                      if r.get('medium_net') is not None else None),
            '小单(万)': (round(r['small_net'] / 1e4, 1)
                      if r.get('small_net') is not None else None),
            '全单净额(万)': round(net_all / 1e4, 1) if net_all is not None else None,
            '成交额(万)': round(r['amount'] / 1e4, 1) if r.get('amount') else None,
            '是否涨停': '是' if (r.get('chg') or 0) >= mr.limit_pct(r['code'], r.get('name')) else '',
            '数据源': r.get('src'),
            '口径': r.get('caliber'),
            '实时': '是' if r.get('realtime') else '否',
        })
    return rows


def write_csv(path, rows):
    """输出 CSV（utf-8-sig，Excel 可直接打开）。"""
    import csv
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='', extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print('CSV 已写入 %s (%d 行)' % (path, len(rows)))


def write_html(path, result, rows, top=100):
    """输出 HTML 报告（自包含，无外部依赖）。

    按净额分成净流入 / 净流出两个区块各取一半，
    只按降序排会让流出端完全看不到。
    """
    from collections import Counter
    board_cnt = Counter(r.get('board') for r in result['rows'])
    src_cnt = Counter(r.get('src') for r in result['rows'])

    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    def num(v, digits=1):
        return '-' if v is None else ('%.*f' % (digits, v))

    def net_of(r):
        """取该行用于排序的净额：优先主力口径，缺失时用全单口径。"""
        return r.get('主力净额(万)') if r.get('主力净额(万)') is not None \
            else (r.get('全单净额(万)') or 0)

    inflow = sorted([r for r in rows if net_of(r) > 0], key=net_of, reverse=True)
    outflow = sorted([r for r in rows if net_of(r) < 0], key=net_of)
    half = max(1, top // 2)
    picked = inflow[:half] + outflow[:half]

    trs = []
    for i, r in enumerate(picked, 1):
        nm = r.get('主力净额(万)')
        cls = '' if nm is None else ('pos' if nm > 0 else ('neg' if nm < 0 else 'flat'))
        na = r.get('全单净额(万)')
        ncls = '' if na is None else ('pos' if na > 0 else ('neg' if na < 0 else 'flat'))
        # 单元格顺序与表头严格一致：# 代码 名称 板块 现价 主力净额 全单净额
        # 换手 成交额 超大单 主力占比 来源
        trs.append(
            '<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td><td class="tag">%s</td>'
            '<td class="num">%s</td><td class="num %s">%s</td><td class="num %s">%s</td>'
            '<td class="num">%s</td><td class="num">%s</td>'
            '<td class="num">%s</td><td class="num">%s</td>'
            '<td class="mono">%s</td></tr>'
            % (i, esc(r['代码']), esc(r.get('名称') or ''), esc(r.get('板块') or ''),
               num(r.get('现价'), 2), cls, num(nm),
               ncls, num(na),
               num(r.get('换手%'), 2), num(r.get('成交额(万)'), 0),
               num(r.get('超大单(万)')), num(r.get('主力净占比%'), 2),
               esc(r.get('数据源') or '')))
    split = ('<tr class="split"><td colspan="12">净流出 TOP%d</td></tr>' % half
             if len(outflow[:half]) else '')
    trs_html = '\n'.join(trs[:half]) + ('\n' + split + '\n' if split else '') \
        + '\n'.join(trs[half:])

    rt_txt = '盘中实时' if result['realtime'] else '非实时（已退化为昨收快照）'
    warn = ('<div class="warn">%s</div>' % esc(result['warning'])) if result.get('warning') else ''
    html = HTML_TPL.replace('{{TIME}}', mr.ts())
    html = html.replace('{{SOURCE}}', esc(result['source']))
    html = html.replace('{{REALTIME}}', rt_txt)
    html = html.replace('{{ELAPSED}}', '%.2f' % result['elapsed'])
    html = html.replace('{{TOTAL}}', '%d' % len(result['rows']))
    html = html.replace('{{SRC_CNT}}', ' ｜ '.join('%s %d' % (k, v) for k, v in src_cnt.most_common()))
    html = html.replace('{{BOARD_CNT}}', ' ｜ '.join('%s %d' % (k, v) for k, v in board_cnt.most_common()))
    html = html.replace('{{CALIBER}}', esc(result['caliber']))
    html = html.replace('{{WARN}}', warn)
    html = html.replace('{{ROWS}}', trs_html)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>多源资金流融合报告</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 16px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:8px 24px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.warn{background:#fff8e6;border:1px solid #f0c36d;border-radius:8px;padding:12px 16px;margin-bottom:14px;color:#7a5c00}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto}
table{border-collapse:collapse;width:100%;min-width:900px}
th,td{padding:8px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.tag{color:#57606a}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{color:#57606a;font-size:12px;margin-top:12px;line-height:1.8}
tr.split td{background:#eef2f6;font-weight:600;color:#42484f;text-align:center;padding:6px 10px}
</style></head><body>
<h1>多源资金流融合报告</h1>
<div class="meta">
<span><b>时间</b>{{TIME}}</span>
<span><b>主源</b>{{SOURCE}}</span>
<span><b>实时性</b>{{REALTIME}}</span>
<span><b>耗时</b>{{ELAPSED}} 秒</span>
<span><b>总数</b>{{TOTAL}} 只</span>
</div>
<div class="meta">
<span><b>来源分布</b>{{SRC_CNT}}</span>
<span><b>板块分布</b>{{BOARD_CNT}}</span>
</div>
<div class="meta"><span><b>口径</b>{{CALIBER}}</span></div>
{{WARN}}
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>主力净额(万)</th>
<th>全单净额(万)</th><th>换手%</th><th>成交额(万)</th><th>超大单(万)</th><th>主力占比%</th><th>来源</th></tr></thead>
<tbody>
<tr class="split"><td colspan="12">净流入 TOP</td></tr>
{{ROWS}}
</tbody></table></div>
<p class="note">
主力净额 = 超大单 + 大单（东财口径，仅东财提供，且含五档分单）；<br>
全单净额 = 流入 - 流出（雪球 / 同花顺 / 新浪口径）。<br>
两者口径不同、数值不可比，切勿混用排序或求和。<br>
表格上半为净流入，下半为净流出；「-」表示该源不提供此字段。
</p>
</body></html>
"""


def main():
    import argparse
    ap = argparse.ArgumentParser(description='多源 A 股资金流融合')
    ap.add_argument('--primary', default='eastmoney',
                    help='主源: eastmoney/xueqiu/ths/sina')
    ap.add_argument('--codes', default='', help='只查指定标的（逗号分隔）')
    ap.add_argument('--out', default='/Users/whyszsy/hikyuu/moneyflow_multi.csv', help='CSV 输出路径')
    ap.add_argument('--html', default='', help='HTML 报告输出路径')
    ap.add_argument('--top', type=int, default=100, help='HTML 报告展示条数')
    args = ap.parse_args()

    codes = [c.strip() for c in args.codes.split(',') if c.strip()] or None
    result = get_market_flow_multi(codes=codes, primary=args.primary)
    print('主源 %s | 实时 %s | 耗时 %.2f 秒 | %d 只'
          % (result['source'], result['realtime'], result['elapsed'], len(result['rows'])))
    print('各源贡献: %s' % result['sources'])
    if result.get('warning'):
        print('警告: %s' % result['warning'])
    rows = build_rows(result)
    write_csv(args.out, rows)
    if args.html:
        write_html(args.html, result, rows, top=args.top)


if __name__ == '__main__':
    main()
