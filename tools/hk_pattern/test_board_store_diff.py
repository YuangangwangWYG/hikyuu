# -*- coding: utf-8 -*-
"""board_store.diff_batches 的单元测试。

覆盖三类差异（进榜/出榜/变动）、排序、以及几类边界：
批次不存在、payload 非法 JSON、中文键与英文键的单位换算。

用法：
    python3 tools/hk_pattern/test_board_store_diff.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from board_store import BoardStore  # noqa: E402

FAILED = []


def check(cond, msg):
    """断言并记录结果（不抛异常，最后统一报告）。"""
    print(('  PASS  ' if cond else '  FAIL  ') + msg)
    if not cond:
        FAILED.append(msg)


def make_store():
    """建一个临时库。"""
    return BoardStore(os.path.join(tempfile.mkdtemp(), 'test.db'))


def test_basic(st):
    """三类差异的判定。"""
    print('\n[1] 三类差异')
    old = st.write('surge', '急拉榜', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.0, 'chg': 1.0,
         'net': 100.0, 'amount': 1000.0},
        {'rank': 2, 'code': '000002', 'name': '乙', 'price': 20.0, 'chg': 2.0,
         'net': 200.0, 'amount': 2000.0},
        {'rank': 3, 'code': '000003', 'name': '丙', 'price': 30.0, 'chg': 3.0,
         'net': 300.0, 'amount': 3000.0},
    ], ts='2026-12-23 10:00:00')
    new = st.write('surge', '急拉榜', [
        {'rank': 1, 'code': '000002', 'name': '乙', 'price': 21.0, 'chg': 2.5,
         'net': 250.0, 'amount': 2100.0},
        {'rank': 2, 'code': '000003', 'name': '丙', 'price': 30.0, 'chg': 3.0,
         'net': 300.0, 'amount': 3000.0},
        {'rank': 4, 'code': '000004', 'name': '丁', 'price': 40.0, 'chg': 4.0,
         'net': 400.0, 'amount': 4000.0},
    ], ts='2026-12-23 10:05:00')

    d = st.diff_batches('surge', old, new)
    check(set(d.keys()) == {'entered', 'left', 'changed'},
          '返回 entered/left/changed 三个键')
    check([r['code'] for r in d['entered']] == ['000004'], 'entered = 000004')
    check([r['code'] for r in d['left']] == ['000001'], 'left = 000001')
    check(sorted(r['code'] for r in d['changed']) == ['000002', '000003'],
          'changed = 000002, 000003')

    print('\n[2] 每行的字段')
    e = d['entered'][0]
    check(e['code'] == '000004' and e['name'] == '丁' and e['rank'] == 4,
          'entered 含 code/name/rank')
    check(e['old'] is None and e['new'] is not None,
          "entered 的 'old' 为 None、'new' 有值")
    check(e['new'].get('price') == 40.0, "entered 的 new['price'] == 40.0")

    lv = d['left'][0]
    check(lv['code'] == '000001' and lv['rank'] == 1, 'left 含 code/rank')
    check(lv['old'] is not None and lv['new'] is None,
          "left 的 'old' 有值、'new' 为 None")

    c = [r for r in d['changed'] if r['code'] == '000002'][0]
    check(c['old_rank'] == 2 and c['new_rank'] == 1, 'changed 含 old_rank/new_rank')
    check(c['old'].get('price') == 20.0 and c['new'].get('price') == 21.0,
          'changed 的 old/new 各带关键数值')
    check(set(c['old'].keys()) >= {'price', 'chg', 'net', 'amount'},
          "changed 的 old 含 price/chg/net/amount 四个键")

    print('\n[3] 名次变与数值变都算 changed')
    c3 = [r for r in d['changed'] if r['code'] == '000003'][0]
    check(c3['old_rank'] == 3 and c3['new_rank'] == 2,
          '数值相同但名次 3→2，也列入 changed')

    a = st.write('v1', '数值变', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.0, 'chg': 1.0,
         'net': 100.0, 'amount': 1000.0}], ts='2026-12-23 10:20:00')
    b = st.write('v1', '数值变', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.5, 'chg': 1.0,
         'net': 100.0, 'amount': 1000.0}], ts='2026-12-23 10:25:00')
    dv = st.diff_batches('v1', a, b)
    check(len(dv['changed']) == 1, '名次相同但 price 变化 → changed 非空')
    check(dv['changed'][0]['old']['price'] == 10.0 and
          dv['changed'][0]['new']['price'] == 10.5,
          '能看出 price 从 10.0 变到 10.5')


def test_edge(st):
    """边界条件。"""
    print('\n[4] 两轮完全相同')
    a = st.write('same', '相同', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.0}],
        ts='2026-12-23 11:00:00')
    b = st.write('same', '相同', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.0}],
        ts='2026-12-23 11:05:00')
    d = st.diff_batches('same', a, b)
    check(not d['entered'] and not d['left'] and not d['changed'],
          '两轮相同 → 三个列表都为空')

    print('\n[5] 批次不存在')
    d2 = st.diff_batches('same', 'no_such', 'also_no_such')
    check(d2['entered'] == [] and d2['left'] == [] and d2['changed'] == [],
          '两轮都不存在 → 三个空列表')
    d3 = st.diff_batches('same', 'no_such', b)
    check(len(d3['entered']) == 1 and d3['left'] == [] and d3['changed'] == [],
          '旧轮不存在 → 新轮全部算进榜，不抛异常')

    print('\n[6] payload 不是合法 JSON')
    st.conn.execute(
        "insert into board_row (batch_id, kind, ts, rank, code, name, board, payload) "
        "values (?,?,?,?,?,?,?,?)",
        ('20261223_110000_same', 'same', '2026-12-23 11:00:00', 2,
         '000009', '坏行', '', 'not-json{'))
    st.conn.commit()
    d4 = st.diff_batches('same', '20261223_110000_same', b)
    check(isinstance(d4, dict) and 'entered' in d4, '坏 JSON 行不导致异常')

    print('\n[7] 排序按 rank 升序')
    st.write('zz', '测试', [
        {'rank': 5, 'code': 'B', 'name': 'B'},
        {'rank': 1, 'code': 'A', 'name': 'A'},
        {'rank': 3, 'code': 'C', 'name': 'C'},
    ], ts='2026-12-23 12:00:00')
    st.write('zz', '测试', [
        {'rank': 5, 'code': 'B', 'name': 'B'},
    ], ts='2026-12-23 12:05:00')
    bs = st.batches('zz', 2)
    d5 = st.diff_batches('zz', bs[1]['batch_id'], bs[0]['batch_id'])
    check([r['code'] for r in d5['left']] == ['A', 'C'],
          'left 按 rank 升序 → A(1), C(3)')
    check(d5['changed'] == [], '名次与数值都没变 → 不算 changed')


def test_units(st):
    """单位换算：英文键已是元，中文列名带单位。"""
    print('\n[8] 英文键不重复乘')
    a = st.write('u1', '英文键', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 10.0, 'chg': 1.0,
         'net': 100000000.0, 'amount': 1000000000.0}],
        ts='2026-12-23 13:00:00')
    b = st.write('u1', '英文键', [
        {'rank': 1, 'code': '000001', 'name': '甲', 'price': 11.0, 'chg': 1.0,
         'net': 100000000.0, 'amount': 1000000000.0}],
        ts='2026-12-23 13:05:00')
    d = st.diff_batches('u1', a, b)
    v = d['changed'][0]['new']
    check(v.get('net') == 100000000.0, '英文键 net=1亿 → 仍是 1 亿')
    check(v.get('amount') == 1000000000.0, '英文键 amount=10亿 → 仍是 10 亿')

    print('\n[9] 中文「全单净额(万)」乘 1e4')
    c = st.write('u2', '中文键', [
        {'代码': '000001', '名称': '甲', '现价': '18.98', '涨跌幅%': '10.03',
         '全单净额(万)': '148131.1', '成交额(亿)': '21.954', 'rank': 1}],
        ts='2026-12-23 13:10:00')
    e = st.write('u2', '中文键', [
        {'代码': '000001', '名称': '甲', '现价': '18.98', '涨跌幅%': '10.03',
         '全单净额(万)': '148131.1', '成交额(亿)': '21.954', 'rank': 2}],
        ts='2026-12-23 13:15:00')
    d2 = st.diff_batches('u2', c, e)
    v2 = d2['changed'][0]['new']
    check(v2.get('net') == 1481311000.0, '148131.1万 → 1481311000 元')
    check(v2.get('amount') == 2195400000.0, '21.954亿 → 2195400000 元')
    check(v2.get('price') == 18.98, "字符串 '18.98' → 18.98")
    check(v2.get('chg') == 10.03, "字符串 '10.03' → 10.03")

    print('\n[10] 中文「主力净流入(亿)」乘 1e8')
    f = st.write('u3', '板块', [
        {'板块': '电子', '涨跌幅%': '-3.19', '成交额(亿)': '2942.554',
         '主力净流入(亿)': '-155.4', 'rank': 1}],
        ts='2026-12-23 13:20:00')
    g = st.write('u3', '板块', [
        {'板块': '电子', '涨跌幅%': '-3.19', '成交额(亿)': '2942.554',
         '主力净流入(亿)': '-155.4', 'rank': 2}],
        ts='2026-12-23 13:25:00')
    d3 = st.diff_batches('u3', f, g)
    v3 = d3['changed'][0]['new']
    check(v3.get('net') == -15540000000.0, '-155.4亿 → -15540000000 元')
    check(v3.get('amount') == 294255400000.0, '2942.554亿 → 294255400000 元')

    print('\n[11] 同口径数值相同 → 不该误判为变化')
    h = st.write('u4', '中文同', [
        {'代码': '000001', '名称': '甲', '现价': '18.98',
         '全单净额(万)': '148131.1', 'rank': 1}],
        ts='2026-12-23 13:30:00')
    i = st.write('u4', '中文同', [
        {'代码': '000001', '名称': '甲', '现价': '18.98',
         '全单净额(万)': '148131.1', 'rank': 1}],
        ts='2026-12-23 13:35:00')
    d4 = st.diff_batches('u4', h, i)
    check(not d4['changed'], '两轮中文键数值相同 → 不算 changed')


def test_real_db():
    """在真实时序库上跑一轮，验证回填的中文键行也能取到值。"""
    db = '/Users/whyszsy/hikyuu/monitor_snapshots/boards.db'
    if not os.path.exists(db):
        print('\n[12] 真实数据库（跳过：%s 不存在）' % db)
        return
    print('\n[12] 真实数据库')
    st = BoardStore(db)
    try:
        bs = st.batches('alerts', 2)
        if len(bs) < 2:
            print('     （alerts 批次不足 2 轮，跳过）')
            return
        d = st.diff_batches('alerts', bs[1]['batch_id'], bs[0]['batch_id'])
        rows = d['changed'] or d['entered'] or d['left']
        if not rows:
            check(False, '真实数据上没算出差异')
            return
        row = rows[0]
        v = row.get('new') or row.get('old') or {}
        print('     样例 %s %s → price=%s chg=%s net=%s' % (
            row['code'], row['name'], v.get('price'), v.get('chg'), v.get('net')))
        check(v.get('price') is not None, '回填行的 price 取到值（不是 None）')
        check(v.get('net') is not None, '回填行的 net 取到值（不是 None）')
        if v.get('net') and v.get('amount'):
            ratio = v['net'] / v['amount'] * 100
            print('     net/amount = %.2f%%' % ratio)
            check(abs(ratio) < 200, 'net 与 amount 量级自洽')
    finally:
        st.close()


def main():
    print('=== board_store.diff_batches 测试 ===')
    st = make_store()
    try:
        test_basic(st)
        test_edge(st)
        test_units(st)
    finally:
        st.close()
    test_real_db()

    print('\n' + '=' * 50)
    if FAILED:
        print('失败 %d 项：' % len(FAILED))
        for f in FAILED:
            print('  - %s' % f)
        return 1
    print('全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
