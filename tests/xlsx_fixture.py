"""Minimal Excel fixture writer for source adapter tests."""

from html import escape


def sheet_xml(headers, rows):
    def excel_col(index):
        s = ""
        n = index + 1
        while n:
            n, k = divmod(n - 1, 26)
            s = chr(65 + k) + s
        return s

    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
        '<cols><col min="1" max="43" width="18" customWidth="1"/></cols><sheetData>',
    ]

    def row_xml(items, rnum, header=False):
        v = ['<row r="%d">' % rnum]
        for j, x in enumerate(items):
            text = str(x if x is not None else "")
            # Store codes as text to prevent rounding and formula injection.
            v.append(
                '<c r="%s%d" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>'
                % (excel_col(j), rnum, ' s="1"' if header else "", escape(text, quote=False))
            )
        v.append("</row>")
        return "".join(v)

    parts.append(row_xml(headers, 1, True))
    for i, row in enumerate(rows, 2):
        parts.append(row_xml(row[: len(headers)] + [""] * max(0, len(headers) - len(row)), i))
    parts.append('</sheetData><autoFilter ref="A1:AQ%d"/></worksheet>' % (1 + len(rows)))
    return "".join(parts).encode("utf-8")
