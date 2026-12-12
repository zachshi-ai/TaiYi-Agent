"""Check exported Office files independently of the workbench UI."""
from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest

from taiyi.workbench.documents import extract
from taiyi.workbench.office import to_office
from taiyi.workbench.tools import execute


def _parts(data):
    with ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        return {path: ET.fromstring(archive.read(path)) for path in archive.namelist()}


def _meeting():
    name = "研发 & 工程.txt"
    files = {name: "TODO 审核 A|B <附件>，负责人：张三，截止：周五\n"}
    actions = execute("extract_actions", {"name": name}, files)
    return "# 项目周会\n\n" + actions + "\n\n- **注意**　请复核数据。\n"


def test_docx_real_meeting_report():
    name, data = to_office("项目周会.MD", _meeting())
    assert name == "项目周会.docx"
    parts = _parts(data)
    doc = parts["word/document.xml"]
    assert len(doc.findall(".//{*}pStyle")) == 2
    assert len(doc.findall(".//{*}tbl/{*}tr")) == 2
    assert len(doc.findall(".//{*}tr/{*}tc")) == 8
    assert doc.find(".//{*}tblHeader") is not None
    assert doc.find(".//{*}b") is not None
    _, text = extract(name, data)
    assert "研发 & 工程.txt" in text and "审核 A|B <附件>" in text
    assert "行动项原文\t负责人\t期限\t来源" in text
    assert "•  注意　请复核数据。" in text
    assert "---" not in text and "**" not in text


def test_txt_literal_content_with_tabs_whitespace_and_markup():
    original = "# **原文** & <w:fldSimple/> \n\t缩进\n\n  不解析 &amp; "
    name, data = to_office("周报.修订.txt", original)
    doc = _parts(data)["word/document.xml"]
    assert name == "周报.修订.docx"
    assert doc.find(".//{*}fldSimple") is None
    assert doc.find(".//{*}pStyle") is None
    assert extract(name, data)[1] == original + "\n"


def test_xlsx_types_precision_freeze_and_no_external_actions():
    values = ["00123", "1234567890123456", "0.1234567890123456", "1e10", "12.34", "-8",
              "=SUM(A1:B2)", "+1", "-1+1", "@cmd", " =1+1", "</t><f>9</f><t>", "A&B"]
    name, data = to_office("明细.CSV", "\ufeff内容\r\n" + "\r\n".join(values))
    assert name == "明细.xlsx"
    parts = _parts(data)
    doc = parts["xl/worksheets/sheet1.xml"]
    assert doc.find(".//{*}pane").get("state") == "frozen"
    assert doc.find(".//{*}pane").get("topLeftCell") == "A2"
    assert doc.find(".//{*}autoFilter").get("ref") == f"A1:A{len(values) + 1}"
    assert not doc.findall(".//{*}f")
    assert all(el.get("TargetMode") != "External" for part in parts.values() for el in part.iter())
    cells = doc.findall(".//{*}c")
    assert [c.get("r") for c in cells if c.get("t") == "n"] == ["A6", "A7"]
    assert extract(name, data)[1].splitlines() == ["内容", *values]


def test_tsv_quoted_fields_multiline_empty_cells_and_columns_after_z():
    columns = [f"编号{i}" for i in range(28)]
    row = [""] * 25 + ['"多行\n内容"', '"a\tb"', '"双""引号"']
    name, data = to_office("产品.tsv", "\t".join(columns) + "\n" + "\t".join(row))
    sheet = _parts(data)["xl/worksheets/sheet1.xml"]
    assert sheet.find(".//{*}dimension").get("ref") == "A1:AB2"
    assert sheet.find('.//{*}c[@r="AA2"]/{*}is/{*}t').text == "a\tb"
    assert extract(name, data)[1].endswith('"多行\n内容",a\tb,"双""引号"\n')


@pytest.mark.parametrize(("name", "text"), [
    ("../x.md", "x"), ("con.txt", "x"), ("abc.json", "{}"), ("a.pdf", "x"),
    ("a.txt", " \n"), ("a.md", "\ud800"), ("a.csv", "x\0y"), ("data.tsv", "x\ufffe"),
    ("a.txt", "字" * 700_000), ("a.md", "\n" * 50_001 + "x"), ("a.csv", 'a\n"unclosed'),
    ("a.csv", "列\n" + "a" * 32768), ("a.csv", "列\n" + "😀" * 16384),
    ("a.tsv", "\t" * 256 + "x"), ("a.csv", "x\n" * 50_002),
])
def test_invalid_unsupported_and_oversize_inputs_fail_cleanly(name, text):
    with pytest.raises(ValueError):
        to_office(name, text)


def test_python_docx_can_read_report_when_available():
    docx = pytest.importorskip("docx")
    _, data = to_office("周报.md", _meeting())
    doc = docx.Document(io.BytesIO(data))
    assert doc.paragraphs[0].style.name == "Heading 1"
    assert doc.paragraphs[1].style.name == "Heading 2"
    assert "A|B <附件>" in doc.tables[0].cell(1, 0).text


def test_openpyxl_can_read_sheet_when_available():
    openpyxl = pytest.importorskip("openpyxl")
    _, data = to_office("订单.csv", "单号,金额,备注,身份证号\n001,9.250,=1+2,123456789012345678")
    sheet = openpyxl.load_workbook(io.BytesIO(data)).active
    assert sheet.freeze_panes == "A2"
    assert sheet["A1"].font.bold
    assert sheet["B2"].number_format == "0.000"
    assert sheet["C2"].data_type == "s"
    assert list(sheet.values)[1] == ("001", 9.25, "=1+2", "123456789012345678")


def test_docx_quoted_evidence_preserves_literal_text_without_markdown_fences():
    report = "# 报告\n````\n# **证据**\n```\n| A | B |\n|---|---|\n````\n## 结论"
    name, data = to_office("复核.md", report)
    doc = _parts(data)["word/document.xml"]
    assert len(doc.findall(".//{*}pStyle")) == 2 and not doc.findall(".//{*}tbl")
    assert extract(name, data)[1].splitlines() == [
        "报告", "# **证据**", "```", "| A | B |", "|---|---|", "结论",
    ]
