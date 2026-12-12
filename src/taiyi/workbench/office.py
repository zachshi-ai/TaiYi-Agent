"""In-memory Office exports. Only trusted constants are used in XML attributes."""
from __future__ import annotations

import csv
import io
import re
from html import escape
from zipfile import ZIP_DEFLATED, ZipFile

from .documents import _name

_MAX_INPUT = 2 * 1024 * 1024
_MAX_XML = 24 * 1024 * 1024
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_NS = "http://schemas.openxmlformats.org"
_REL = f"{_NS}/officeDocument/2006/relationships"
_WORD = f"{_NS}/wordprocessingml/2006/main"
_EXCEL = f"{_NS}/spreadsheetml/2006/main"
_MIME = "application/vnd.openxmlformats-officedocument."


class _Xml(io.BytesIO):
    """Bound XML expansion before compressing repeated cell/paragraph markup."""

    def add(self, text: str):
        data = text.encode("utf-8")
        if self.tell() + len(data) > _MAX_XML:
            raise ValueError("生成的 Office 文档过大，请拆分后再导出")
        self.write(data)


def _relationships(*links: tuple[str, str]) -> str:
    items = "".join(f'<Relationship Id="rId{i}" Type="{_REL}/{kind}" Target="{path}"/>'
                    for i, (kind, path) in enumerate(links, 1))
    return f'<Relationships xmlns="{_NS}/package/2006/relationships">{items}</Relationships>'


def _package(main: str, family: str, parts: dict[str, tuple[str, str | bytes]]) -> bytes:
    folder, filename = main.split("/")
    overrides = "".join(f'<Override PartName="/{folder}/{path}" ContentType="{_MIME}{family}.{kind}+xml"/>'
                        for path, (kind, _) in parts.items())
    manifest = (
        f'<Types xmlns="{_NS}/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{overrides}</Types>'
    )
    links = [(kind, path) for path, (kind, _) in parts.items() if path != filename]
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED, compresslevel=4) as archive:
        archive.writestr("[Content_Types].xml", manifest)
        archive.writestr("_rels/.rels", _relationships(("officeDocument", main)))
        archive.writestr(f"{folder}/_rels/{filename}.rels", _relationships(*links))
        for path, (_, data) in parts.items():
            archive.writestr(f"{folder}/{path}", data)
    return output.getvalue()


def _word_styles() -> str:
    headings = "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{i}"><w:name w:val="heading {i}"/>'
        '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="240" w:after="160"/>'
        f'<w:outlineLvl w:val="{i-1}"/></w:pPr><w:rPr><w:b/><w:color w:val="17465A"/>'
        f'<w:sz w:val="{size}"/></w:rPr></w:style>'
        for i, size in enumerate((40, 32, 28, 26, 24, 22), 1)
    )
    return (
        f'<w:styles xmlns:w="{_WORD}"><w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="120" w:line="336" '
        'w:lineRule="auto"/></w:pPr><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" '
        'w:eastAsia="Microsoft YaHei"/><w:color w:val="223648"/><w:sz w:val="22"/>'
        f'<w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:style>{headings}</w:styles>'
    )


# Parse the small Markdown subset used by the workbench's own reports.
_INLINE = re.compile(r"\\[\\|\[\]*_~\x60]|\*\*([^*]+)\*\*|\x60([^\x60]+)\x60")
_DIVIDER = re.compile(r":?-+:?")
_HEADING = re.compile(r"(#{1,6})\s+(.+)")
_BULLET = re.compile(r"( *)[-*+]\s+(.+)")


def _runs(xml: _Xml, text: str, markdown: bool, header: bool = False):
    def run(value: str, bold: bool = False):
        if not value:
            return
        props = '<w:b/><w:color w:val="FFFFFF"/>' if header else ("<w:b/>" if bold else "")
        xml.add("<w:r>" + (f"<w:rPr>{props}</w:rPr>" if props else ""))
        for index, part in enumerate(value.split("\t")):
            if index:
                xml.add("<w:tab/>")
            if part:
                xml.add(f'<w:t xml:space="preserve">{escape(part, quote=False)}</w:t>')
        xml.add("</w:r>")

    if not markdown:
        run(text)
        return
    # Undo only the escapes emitted by tools._md; XML-escape again at the sink.
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    start = 0
    for token in _INLINE.finditer(text):
        run(text[start:token.start()])
        run(token[1] or token[2] or token[0][1:], bold=bool(token[1]))
        start = token.end()
    run(text[start:])


def _cells(line: str) -> list[str]:
    # An escaped pipe in the original material belongs to its cell.
    line = line.strip()
    parts = []
    start = 0
    for token in re.finditer(r"\\.|[|]", line):
        if token[0] == "|":
            parts.append(line[start:token.start()].strip())
            start = token.end()
            if len(parts) > 64:
                raise ValueError("Word 表格最多支持 63 列")
    if not parts:
        return []
    parts.append(line[start:].strip())
    if not parts[-1]:
        parts.pop()
    return parts if parts[0] else parts[1:]


def _word_table(xml: _Xml, lines: list[str], index: int, headers: list[str], rules: list[str]) -> int:
    if len(headers) > 63:
        raise ValueError("Word 表格最多支持 63 列")
    # Reserve room for the actual task while keeping dates and source lines together.
    widths = ([4600, 1450, 2100, 1450] if headers == ["行动项原文", "负责人", "期限", "来源"]
              else [9600 // len(headers)] * len(headers))
    borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:color="CEDDE4"/>'
                      for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    xml.add('<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
            f'<w:tblBorders>{borders}</w:tblBorders></w:tblPr><w:tblGrid>')
    xml.add("".join(f'<w:gridCol w:w="{width}"/>' for width in widths) + "</w:tblGrid>")

    def row(cells, header=False):
        xml.add("<w:tr>")
        if header:
            xml.add("<w:trPr><w:tblHeader/></w:trPr>")
        for value, rule, width in zip(cells, rules, widths):
            xml.add(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>')
            if header:
                xml.add('<w:shd w:val="clear" w:fill="17465A"/>')
            xml.add('</w:tcPr><w:p><w:pPr><w:spacing w:before="60" w:after="60"/>')
            if rule.endswith(":"):
                xml.add('<w:jc w:val="center"/>' if rule.startswith(":") else '<w:jc w:val="right"/>')
            xml.add("</w:pPr>")
            _runs(xml, value, True, header)
            xml.add("</w:p></w:tc>")
        xml.add("</w:tr>")

    row(headers, True)
    index += 2
    while index < len(lines):
        values = _cells(lines[index])
        if len(values) != len(headers):
            break
        row(values)
        index += 1
    xml.add("</w:tbl>")
    return index


def _docx(content: str, markdown: bool) -> bytes:
    if content.count("\n") > 50_000:
        raise ValueError("Word 文档行数过多，请拆分后导出")
    lines = content.removesuffix("\n").split("\n")
    xml = _Xml()
    xml.add(f'<w:document xmlns:w="{_WORD}"><w:body>')
    i = 0
    fence = ""
    while i < len(lines):
        line = lines[i]
        if markdown and fence:
            i += 1
            if line.strip() == fence:
                fence = ""
                continue
            # Preserve raw search snippets without interpreting their Markdown.
            xml.add('<w:p><w:pPr><w:shd w:fill="F0F5F6"/><w:spacing w:after="60"/>'
                    '<w:ind w:left="120" w:right="120"/></w:pPr>')
            _runs(xml, line, False)
            xml.add("</w:p>")
            continue
        if markdown and (start := re.fullmatch(r"(`{3,})[A-Za-z0-9_+.-]*", line.strip())):
            fence = start[1]
            i += 1
            continue
        if markdown and "|" in line and i + 1 < len(lines) and "|" in lines[i + 1]:
            rules = _cells(lines[i + 1])
            if rules and all(_DIVIDER.fullmatch(rule) for rule in rules):
                headers = _cells(line)
                if len(headers) == len(rules):
                    i = _word_table(xml, lines, i, headers, rules)
                    continue
        i += 1
        if markdown and not line.strip():
            continue
        xml.add("<w:p>")
        if markdown and (heading := _HEADING.fullmatch(line)):
            xml.add(f'<w:pPr><w:pStyle w:val="Heading{len(heading[1])}"/></w:pPr>')
            line = heading[2]
        elif markdown and (bullet := _BULLET.fullmatch(line)):
            indent = 360 + min(len(bullet[1]), 12) * 180
            xml.add(f'<w:pPr><w:ind w:left="{indent}" w:hanging="300"/></w:pPr>')
            line = "•  " + bullet[2]
        _runs(xml, line, markdown)
        xml.add("</w:p>")
    xml.add('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1200" w:right="1153" '
            'w:bottom="1200" w:left="1153" w:header="600" w:footer="600" w:gutter="0"/>'
            '</w:sectPr></w:body></w:document>')
    return _package("word/document.xml", "wordprocessingml", {
        "document.xml": ("document.main", xml.getvalue()), "styles.xml": ("styles", _word_styles()),
    })


def _column(number: int) -> str:
    name = ""
    while number:
        number, digit = divmod(number - 1, 26)
        name = chr(65 + digit) + name
    return name


def _excel_styles() -> str:
    # Match the decimal places in each source field, including trailing zeros.
    formats = "".join(f'<numFmt numFmtId="{163 + n}" formatCode="0.{"0" * n}"/>' for n in range(1, 15))
    decimals = "".join(
        f'<xf xfId="0" numFmtId="{163 + n}" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
        for n in range(1, 15)
    )
    return (
        f'<styleSheet xmlns="{_EXCEL}"><numFmts count="14">{formats}</numFmts><fonts count="2">'
        '<font><name val="Microsoft YaHei"/><sz val="11"/></font>'
        '<font><name val="Microsoft YaHei"/><b/><color rgb="FFFFFFFF"/><sz val="11"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF17465A"/></patternFill></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="16"><xf xfId="0" numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '<xf xfId="0" numFmtId="0" fontId="1" fillId="2" borderId="0" applyFont="1" applyFill="1" '
        f'applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>{decimals}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )


_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


def _xlsx(content: str, delimiter: str) -> bytes:
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    widths = []
    rows = _Xml()
    count = cells = 0
    try:
        for row in reader:
            if not count and not row:
                continue
            count += 1
            cells += len(row)
            if count > 50_001 or len(row) > 256 or cells > 250_000:
                raise ValueError("Excel 最多支持 5 万条记录、256 列、25 万个单元格")
            rows.add('<row r="1" ht="26" customHeight="1">' if count == 1 else f'<row r="{count}">')
            for j, value in enumerate(row):
                if len(value.encode("utf-16-le")) > 2 * 32767:
                    raise ValueError(f"第 {count} 行有单元格超过 Excel 的 32767 字符限制")
                if j == len(widths):
                    widths.append(12)
                width = len(value) + sum(ord(c) > 127 for c in value)
                widths[j] = max(widths[j], min(48, width + 4))
                ref = _column(j + 1) + str(count)
                # Only unambiguous decimals within Excel's 15-digit precision.
                # All other values, including formula syntax, are literal strings.
                if count > 1 and len(value.lstrip("-").replace(".", "")) <= 15 and _NUMBER.fullmatch(value):
                    digits = len(value.partition(".")[2])
                    style = f' s="{1 + digits}"' if digits else ""
                    rows.add(f'<c r="{ref}"{style} t="n"><v>{value}</v></c>')
                else:
                    style = ' s="1"' if count == 1 else ""
                    rows.add(f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">'
                             f'{escape(value, quote=False)}</t></is></c>')
            rows.add("</row>")
    except csv.Error:
        raise ValueError(f"第 {reader.line_num} 行表格格式有误，请检查引号和字段长度") from None
    if not widths:
        raise ValueError("表格中没有可导出的内容")
    book = (f'<workbook xmlns="{_EXCEL}" xmlns:r="{_REL}"><sheets>'
            '<sheet name="数据" sheetId="1" r:id="rId1"/></sheets></workbook>')
    extent = f"A1:{_column(len(widths))}{count}"
    columns = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
                      for i, w in enumerate(widths, 1))
    sheet = (f'<worksheet xmlns="{_EXCEL}"><dimension ref="{extent}"/>'
             '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
             'activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" '
             f'sqref="A2"/></sheetView></sheetViews><cols>{columns}</cols><sheetData>').encode()
    sheet += rows.getvalue() + f'</sheetData><autoFilter ref="{extent}"/></worksheet>'.encode()
    return _package("xl/workbook.xml", "spreadsheetml", {
        "workbook.xml": ("sheet.main", book), "worksheets/sheet1.xml": ("worksheet", sheet),
        "styles.xml": ("styles", _excel_styles()),
    })


def to_office(name: str, content: str) -> tuple[str, bytes]:
    """Create a downloadable DOCX or XLSX without reading or writing host files."""
    stem, _, ext = _name(name).rpartition(".")
    ext = ext.lower()
    if not stem or ext not in {"md", "txt", "csv", "tsv"}:
        raise ValueError("只支持将 Markdown、TXT 导出为 Word，将 CSV、TSV 导出为 Excel")
    if not isinstance(content, str) or len(content) > _MAX_INPUT or _INVALID.search(content):
        raise ValueError("文件过大或包含无法写入 Office 的字符")
    if len(content.encode()) > _MAX_INPUT:
        raise ValueError("单个导出文件的原文不能超过 2 MiB")
    content = content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not content.strip():
        raise ValueError("文件没有可导出的内容")
    if ext in ("md", "txt"):
        return stem + ".docx", _docx(content, ext == "md")
    return stem + ".xlsx", _xlsx(content, "," if ext == "csv" else "\t")
