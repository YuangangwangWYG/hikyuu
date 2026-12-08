# -*- coding: utf-8 -*-
"""校验 HTML 表格结构：处理 colspan / rowspan 的真实列数。

用法：
    python3 check_html_tables.py report.html
"""
import re
import sys


def parse_tables(html):
    """返回 [[[cell_text, ...], ...], ...]，每张表按 rowspan/colspan 展开后的列数对齐。"""
    tables = []
    for tb in re.findall(r'<table.*?</table>', html, re.S):
        rows = []
        pending = {}          # 列索引 -> (剩余行数, 文本)
        for tr in re.findall(r'<tr.*?</tr>', tb, re.S):
            cells = []
            col = 0
            for m in re.finditer(r'<t[hd]([^>]*)>(.*?)</t[hd]>', tr, re.S):
                attrs, text = m.group(1), re.sub(r'<[^>]+>', '', m.group(2)).strip()
                cs = int((re.search(r'colspan="(\d+)"', attrs) or
                          re.match(r'', '')).group(1)) if re.search(r'colspan="(\d+)"', attrs) else 1
                rs = int(re.search(r'rowspan="(\d+)"', attrs).group(1)) \
                    if re.search(r'rowspan="(\d+)"', attrs) else 1
                # 跳过被上方 rowspan 占用的列
                while col in pending and pending[col][0] > 0:
                    cells.append(pending[col][1])
                    pending[col] = (pending[col][0] - 1, pending[col][1])
                    if pending[col][0] == 0:
                        del pending[col]
                    col += 1
                for k in range(cs):
                    cells.append(text)
                    if rs > 1:
                        pending[col + k] = (rs - 1, text)
                col += cs
            # 收尾：本行未覆盖的 pending 列
            while col in pending:
                cells.append(pending[col][1])
                pending[col] = (pending[col][0] - 1, pending[col][1])
                if pending[col][0] == 0:
                    del pending[col]
                col += 1
            rows.append(cells)
        tables.append(rows)
    return tables


def main():
    path = sys.argv[1]
    html = open(path, encoding='utf-8').read()
    left = set(re.findall(r'__[A-Z_]+__', html))
    if left:
        print('未替换的占位符: %s' % left)
    tables = parse_tables(html)
    ok = not left
    for i, rows in enumerate(tables):
        if not rows:
            print('table %d: 空' % i)
            continue
        hdr = len(rows[0])
        bad = [(j, len(r)) for j, r in enumerate(rows) if len(r) != hdr]
        print('table %d: %d 行, %d 列%s' % (
            i, len(rows), hdr, '' if not bad else '  错位行: %s' % bad[:5]))
        if bad:
            ok = False
    print('STRUCTURE', 'OK' if ok else 'FAIL')


if __name__ == '__main__':
    main()
