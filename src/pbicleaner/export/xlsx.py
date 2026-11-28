"""Minimal .xlsx writer (standard library only).

Enough for audit reports: several sheets, bold coloured header, frozen header
row, auto-filter, column widths, numeric cells and per-row highlight styles.
Avoids depending on openpyxl so the tool keeps working on locked-down PCs.
"""
from __future__ import annotations

import zipfile
from datetime import datetime, timezone
from typing import Any, Iterable, Optional
from xml.sax.saxutils import escape

# style ids (cellXfs index)
NORMAL, HEADER, WARN, ERR, OK, TITLE, BOLD = 0, 1, 2, 3, 4, 5, 6

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="4">
 <font><sz val="10"/><name val="Segoe UI"/></font>
 <font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Segoe UI"/></font>
 <font><b/><sz val="16"/><color rgb="FF3B32B8"/><name val="Segoe UI"/></font>
 <font><b/><sz val="10"/><name val="Segoe UI"/></font>
</fonts>
<fills count="6">
 <fill><patternFill patternType="none"/></fill>
 <fill><patternFill patternType="gray125"/></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FF5B4FE0"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFFFF3DC"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFFDE8E8"/></patternFill></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFE5F6EE"/></patternFill></fill>
</fills>
<borders count="2">
 <border><left/><right/><top/><bottom/><diagonal/></border>
 <border><left/><right/><top/><bottom style="thin"><color rgb="FFE3E6EE"/></bottom><diagonal/></border>
</borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="7">
 <xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyBorder="1"><alignment vertical="top" wrapText="1"/></xf>
 <xf numFmtId="0" fontId="1" fillId="2" borderId="0" applyFont="1" applyFill="1"><alignment vertical="center"/></xf>
 <xf numFmtId="0" fontId="0" fillId="3" borderId="1" applyFill="1" applyBorder="1"><alignment vertical="top" wrapText="1"/></xf>
 <xf numFmtId="0" fontId="0" fillId="4" borderId="1" applyFill="1" applyBorder="1"><alignment vertical="top" wrapText="1"/></xf>
 <xf numFmtId="0" fontId="0" fillId="5" borderId="1" applyFill="1" applyBorder="1"><alignment vertical="top" wrapText="1"/></xf>
 <xf numFmtId="0" fontId="2" fillId="0" borderId="0" applyFont="1"/>
 <xf numFmtId="0" fontId="3" fillId="0" borderId="1" applyFont="1" applyBorder="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _clean(v: str) -> str:
    # remove characters not allowed in XML 1.0
    return "".join(ch for ch in v if ch in "\t\n\r" or ord(ch) >= 32)[:32000]


class Sheet:
    def __init__(self, name: str):
        self.name = name[:31]
        self.rows: list[tuple[list[Any], int]] = []
        self.widths: list[float] = []
        self.header_row: Optional[int] = None  # 0-based index of the table header
        self.ncols = 0

    def add(self, values: Iterable[Any], style: int = NORMAL) -> None:
        vals = list(values)
        self.ncols = max(self.ncols, len(vals))
        self.rows.append((vals, style))

    def header(self, values: Iterable[Any]) -> None:
        self.header_row = len(self.rows)
        self.add(values, HEADER)

    def _xml(self) -> str:
        widths = list(self.widths) or []
        if not widths:
            widths = [10.0] * self.ncols
            for vals, style in self.rows:
                if style == TITLE:
                    continue
                for i, v in enumerate(vals):
                    ln = max((len(x) for x in str(v if v is not None else "").split("\n")), default=0)
                    widths[i] = min(max(widths[i], ln * 1.1 + 2), 70)
        cols = "".join(f'<col min="{i+1}" max="{i+1}" width="{w:.1f}" customWidth="1"/>' for i, w in enumerate(widths))
        out = []
        for r, (vals, style) in enumerate(self.rows):
            cells = []
            for c, v in enumerate(vals):
                ref = f"{_col(c)}{r+1}"
                if v is None or v == "":
                    cells.append(f'<c r="{ref}" s="{style}"/>')
                elif isinstance(v, bool):
                    cells.append(f'<c r="{ref}" s="{style}" t="inlineStr"><is><t>{"Oui" if v else "Non"}</t></is></c>')
                elif isinstance(v, (int, float)):
                    cells.append(f'<c r="{ref}" s="{style}"><v>{v}</v></c>')
                else:
                    cells.append(f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(_clean(str(v)))}</t></is></c>')
            ht = ' ht="26" customHeight="1"' if style == TITLE else (' ht="20" customHeight="1"' if style == HEADER else "")
            out.append(f'<row r="{r+1}"{ht}>{"".join(cells)}</row>')
        pane = ""
        if self.header_row is not None:
            top = self.header_row + 2
            pane = (f'<sheetViews><sheetView workbookViewId="0"><pane ySplit="{top-1}" topLeftCell="A{top}" '
                    f'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
        filt = ""
        if self.header_row is not None and len(self.rows) > self.header_row + 1:
            filt = f'<autoFilter ref="A{self.header_row+1}:{_col(self.ncols-1)}{len(self.rows)}"/>'
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'{pane}<cols>{cols}</cols><sheetData>{"".join(out)}</sheetData>{filt}</worksheet>')


class Workbook:
    def __init__(self):
        self.sheets: list[Sheet] = []

    def sheet(self, name: str) -> Sheet:
        s = Sheet(name)
        self.sheets.append(s)
        return s

    def save(self, path) -> None:
        n = len(self.sheets)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                       '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                       '<Default Extension="xml" ContentType="application/xml"/>'
                       '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                       '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                       + "".join(f'<Override PartName="/xl/worksheets/sheet{i+1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(n))
                       + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                       '</Types>')
            z.writestr("_rels/.rels",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                       '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                       '</Relationships>')
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            z.writestr("docProps/core.xml",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                       'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                       'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                       '<dc:title>Audit pbicleaner</dc:title><dc:creator>pbicleaner</dc:creator>'
                       f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>')
            z.writestr("xl/workbook.xml",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                       + "".join(f'<sheet name="{escape(s.name)}" sheetId="{i+1}" r:id="rId{i+1}"/>' for i, s in enumerate(self.sheets))
                       + '</sheets>'
                       + ("<definedNames>" + "".join(
                           f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">'
                           f"'{escape(s.name)}'!$A${s.header_row+1}:${_col(s.ncols-1)}${len(s.rows)}</definedName>"
                           for i, s in enumerate(self.sheets) if s.header_row is not None and len(s.rows) > s.header_row + 1)
                          + "</definedNames>" if any(s.header_row is not None for s in self.sheets) else "")
                       + '</workbook>')
            z.writestr("xl/_rels/workbook.xml.rels",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       + "".join(f'<Relationship Id="rId{i+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i+1}.xml"/>' for i in range(n))
                       + f'<Relationship Id="rId{n+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                       '</Relationships>')
            z.writestr("xl/styles.xml", _STYLES)
            for i, s in enumerate(self.sheets):
                z.writestr(f"xl/worksheets/sheet{i+1}.xml", s._xml())
