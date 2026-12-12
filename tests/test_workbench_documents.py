"""Document import uses in-memory byte streams, never the user's path."""
from __future__ import annotations

import csv
import io
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from taiyi.workbench.documents import MAX_RAW, MAX_TEXT, extract


def _zip(parts: dict[str, str | bytes]) -> bytes:
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:
        for path, content in parts.items():
            z.writestr(path, content)
    return data.getvalue()


@pytest.mark.parametrize("codec", ["utf-8-sig", "gb18030", "utf-16", "utf-16-le", "utf-16-be"])
def test_text_encoding_and_line_endings(codec):
    text = "负责人,任务\r\nZach,Write SOP"
    assert extract("项目 明细.csv", text.encode(codec)) == ("项目 明细.csv", text.replace("\r", ""))


@pytest.mark.parametrize("name", [
    "", ".", "..", ".env", "x/secret", r"C:\test", "nul.txt", "x\x00", "x\n", "x\u202e.txt",
    "x:secret", "a" * 250, "x.", " foo", "foo ",
])
def test_not_a_filesystem_path(name):
    with pytest.raises(ValueError):
        extract(name, b"abc")


@pytest.mark.parametrize("data", [b"", b"    ", b"\x00\x01", b"\x89PNG\r\n", b"PK\x03\x04test"])
def test_reject_nontext(data):
    with pytest.raises(ValueError):
        extract("binary.txt", data)


def test_text_and_upload_limits_are_byte_limits():
    with pytest.raises(ValueError, match="8 MiB"):
        extract("big.pdf", b"X" * (MAX_RAW + 1))
    with pytest.raises(ValueError, match="1 MiB"):
        extract("notes.txt", ("字" * (MAX_TEXT // 3 + 1)).encode())
    assert len(extract("notes.txt", b"x" * MAX_TEXT)[1]) == MAX_TEXT


def test_word_paragraphs_and_table_cells():
    doc = """<w:document xmlns:w="urn:word"><w:body>
    <w:p><w:r><w:t>甲</w:t><w:tab/><w:t>乙</w:t><w:br/><w:t>丙</w:t></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>事项</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>分派</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    <w:p><w:del><w:r><w:delText>已删除</w:delText></w:r></w:del><w:r><w:t>完成</w:t></w:r></w:p>
    </w:body></w:document>"""
    name, text = extract("周报.DOCX", _zip({"word/document.xml": doc}))
    assert name == "周报.DOCX"
    assert text.splitlines() == ["甲\t乙", "丙", "事项\t分派", "完成"]


def test_first_nonempty_sheet_in_workbook_order_preserves_sparse_rows_and_cells():
    book = _zip({
        "xl/workbook.xml": '<workbook xmlns:r="urn:rel"><sheets><sheet r:id="s2"/>'
                           '<sheet r:id="s3"/><sheet r:id="s1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="s1" Target="worksheets/sheet1.xml"/>'
                                     '<Relationship Id="s2" Target="worksheets/sheet2.xml"/>'
                                     '<Relationship Id="s3" Target="/xl/worksheets/sheet3.xml"/></Relationships>',
        "xl/sharedStrings.xml": "<sst><si><r><t>部</t></r><r><t>门</t></r></si></sst>",
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c><v>123</v></c></row></sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": '<worksheet><sheetData/></worksheet>',
        "xl/worksheets/sheet3.xml": """<worksheet><sheetData>
            <row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>金额,元</t></is></c></row>
            <row r="3"><c r="A3" t="b"><v>1</v></c><c r="B3"><f>1+2</f></c>
            <c r="C3"><f>3+4</f><v>7</v></c></row>
            </sheetData></worksheet>""",
    })
    name, text = extract("销售.xlsx", book)
    assert name == "销售.xlsx.csv"
    assert list(csv.reader(io.StringIO(text))) == [
        ["部门", "", "金额,元"], ["", "", ""], ["TRUE", "", "7"],
    ]


@pytest.mark.parametrize("bad", [
    {"../bad": b""}, {"word/document.xml": b"broken"},
    {"word/document.xml": b'<!DOCTYPE x [<!ENTITY a "bad">]><document><body>&a;</body></document>'},
    {"word/document.xml": '<!DOCTYPE x><document/>'.encode("utf-16")},
    {"word/document.xml": "<a>" * 150 + "</a>" * 150},
    {"word/document.xml": b"1" * MAX_TEXT},
])
def test_malformed_or_unsafe_archive(bad):
    with pytest.raises(ValueError):
        extract("bad.docx", _zip(bad))


@pytest.mark.parametrize("row", [
    '<row r="1048576"><c r="XFD1048576"><v>1</v></c></row>',
    '<row><c t="s"><v>-1</v></c></row>',
    '<row><c r="ZZZ1"><v>1</v></c></row>',
    '<row><c><f>2+3</f></c></row>',
])
def test_invalid_sheet(row):
    with pytest.raises(ValueError):
        extract("bad.xlsx", _zip({
            "xl/worksheets/sheet1.xml": f"<worksheet><sheetData>{row}</sheetData></worksheet>",
        }))


def test_missing_pdf_reader_is_actionable(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(ValueError, match="pypdf"):
        extract("demo.pdf", b"%PDF-")


def test_pdf_text_blank_and_encrypted():
    pdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = pdf.PdfWriter()
    page = writer.add_blank_page(width=300, height=400)
    data = io.BytesIO()
    writer.write(data)
    with pytest.raises(ValueError, match="OCR"):
        extract("demo.pdf", data.getvalue())
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                             NameObject("/Subtype"): NameObject("/Type1"),
                                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    })})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 100 Td (Taiyi import) Tj ET")
    page[NameObject("/Contents")] = stream
    data = io.BytesIO()
    writer.write(data)
    assert "Taiyi import" in extract("demo.pdf", data.getvalue())[1]
    writer.encrypt("private")
    data = io.BytesIO()
    writer.write(data)
    with pytest.raises(ValueError, match="加密"):
        extract("demo.pdf", data.getvalue())
