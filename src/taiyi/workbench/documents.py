"""Bounded, in-memory extraction of text from files the user explicitly supplied."""
from __future__ import annotations

import csv
import io
import re
import stat
import unicodedata
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

MAX_RAW = 8 * 1024 * 1024
MAX_TEXT = 1024 * 1024
_XML_LIMIT = 6 * MAX_TEXT
_BAD_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_DEVICE = re.compile(r"(?:con|aux|nul|prn|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
_CELL = re.compile(r"([A-Z]{1,3})([1-9]\d{0,6})")
_SHEET = re.compile(r"xl/worksheets/([^/]+)\.xml")


class _Invalid(ValueError):
    """Only these errors are safe to display to the user."""


class _Output:
    """Stop expansion while reading, including repeated Excel shared strings."""

    def __init__(self):
        self.buffer = io.StringIO()
        self.remaining = MAX_TEXT

    def write(self, text: str):
        size = len(text) if text.isascii() else len(text.encode("utf-8"))
        if size > self.remaining:
            raise _Invalid("提取的文字超过 1 MiB，请拆分文件再导入。")
        self.remaining -= size
        self.buffer.write(text)


def _name(name: str) -> str:
    if not isinstance(name, str) or not name or name.startswith(".") or name != name.strip():
        raise _Invalid("请使用普通文件名，不要包含目录或隐藏文件。")
    if (
        any(unicodedata.category(c).startswith("C") or c in '/\\:*?"<>|' for c in name)
        or name.endswith(".") or _DEVICE.match(name) or len(name.encode("utf-8")) > 240
    ):
        raise _Invalid("文件名含特殊字符或过长，请重命名后再导入。")
    return name


def _plain(data: bytes) -> str:
    if data.startswith((b"PK\x03\x04", b"%PDF-", b"\xd0\xcf\x11\xe0", b"\x89PNG", b"\xff\xd8\xff")):
        raise _Invalid("文件内容与文本格式不符，请检查扩展名。")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    # UTF-16 without a byte order mark is only inferred from a strong alternating
    # NUL pattern. Arbitrary binary data must not be decoded as UTF-16 by default.
    if b"\0" in data and len(data) % 2 == 0:
        for side, codec in ((1, "utf-16-le"), (0, "utf-16-be")):
            if data[side::2].count(0) >= max(2, len(data) // 5) and 0 not in data[1 - side::2]:
                return data.decode(codec)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


class _Tree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.nodes = self.depth = 0

    def doctype(self, *args):
        raise _Invalid("文档包含不支持的 DTD 或实体声明。")

    def start(self, tag, attrs):
        self.nodes += 1
        self.depth += 1
        if self.depth > 96 or self.nodes > 200_000:
            raise _Invalid("文档结构过于复杂，请拆分后再导入。")
        return super().start(tag.rsplit("}", 1)[-1], attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag.rsplit("}", 1)[-1])


def _xml(archive: ZipFile, path: str) -> ET.Element:
    if archive.getinfo(path).file_size > _XML_LIMIT:
        raise _Invalid("文档中的 XML 过大，请拆分后再导入。")
    with archive.open(path) as source:
        data = source.read(_XML_LIMIT + 1)
    if len(data) > _XML_LIMIT:
        raise _Invalid("文档中的 XML 过大，请拆分后再导入。")
    return ET.fromstring(data, parser=ET.XMLParser(target=_Tree()))


def _check_archive(archive: ZipFile):
    seen = set()
    total = 0
    for item in archive.infolist():
        name = item.orig_filename
        total += item.file_size
        if (name in seen or not name or name.startswith("/") or "\\" in name
                or ":" in name or _BAD_CONTROL.search(name)
                or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))
                or stat.S_ISLNK(item.external_attr >> 16)):
            raise _Invalid("Office 文档包含无效或重复的内部路径。")
        seen.add(name)
        if item.flag_bits & 1:
            raise _Invalid("暂不支持加密文档，请解密后导入。")
        if (len(seen) > 1024 or total > 48 * MAX_TEXT
                or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or item.file_size > max(128 * 1024, 200 * item.compress_size)):
            raise _Invalid("文档解压体积或压缩比超出限制，请拆分后再导入。")


def _docx(archive: ZipFile, out: _Output):
    root = _xml(archive, "word/document.xml")
    body = root.find("body")
    if body is None:
        raise _Invalid("Word 文档没有正文。")

    def emit(node, parent=""):
        if node.tag == "t":
            out.write(node.text or "")
        elif node.tag == "tab":
            out.write("\t")
        elif node.tag in ("br", "cr"):
            out.write("\n")
        elif node.tag not in ("del", "moveFrom"):
            previous = None
            for child in node:
                if previous == child.tag == "tc":
                    out.write("\t")
                if previous == child.tag == "p" and node.tag == "tc":
                    out.write(" ")
                emit(child, node.tag)
                previous = child.tag
            if node.tag == "tr" or (node.tag == "p" and parent != "tc"):
                out.write("\n")

    emit(body)


def _sheets(archive: ZipFile) -> list[str]:
    names = archive.namelist()
    if "xl/workbook.xml" not in names:
        return sorted(n for n in names if _SHEET.fullmatch(n))
    book = _xml(archive, "xl/workbook.xml")
    relations = _xml(archive, "xl/_rels/workbook.xml.rels")
    paths = {}
    for rel in relations.findall("Relationship"):
        target = rel.get("Target", "")
        path = target[1:] if target.startswith("/") else "xl/" + target.removeprefix("./")
        if rel.get("TargetMode") != "External" and _SHEET.fullmatch(path):
            paths[rel.get("Id")] = path
    ordered = []
    for sheet in book.findall("sheets/sheet"):
        rid = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
        if rid and rid in paths:
            ordered.append(paths[rid])
    if len(set(ordered)) != len(ordered):
        raise _Invalid("Excel 文档包含重复工作表。")
    return ordered


def _rich(node: ET.Element) -> str:
    return "".join(t.text or "" for t in [*node.findall("t"), *node.findall("r/t")])


def _cell_text(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t")
    value = cell.findtext("v", "")
    if kind == "inlineStr":
        inline = cell.find("is")
        return _rich(inline) if inline is not None else ""
    if kind == "s":
        if not value.isascii() or not value.isdigit() or int(value) >= len(shared):
            raise _Invalid("Excel 共享字符串索引无效。")
        return shared[int(value)]
    if kind == "b" and value in ("0", "1"):
        return "TRUE" if value == "1" else "FALSE"
    # Values of formula cells come exclusively from their saved cache.
    return value


def _xlsx(archive: ZipFile, out: _Output):
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = [_rich(item) for item in _xml(archive, "xl/sharedStrings.xml").findall("si")]
    for path in _sheets(archive):
        data = _xml(archive, path).find("sheetData")
        if data is None:
            continue
        rows = []
        width = previous = 0
        remaining = MAX_TEXT
        for row in data.findall("row"):
            number = int(row.get("r", previous + 1))
            if not previous < number <= 1_048_576:
                raise _Invalid("Excel 行号无效。")
            previous = number
            values = {}
            column = 0
            for cell in row.findall("c"):
                ref = cell.get("r")
                if ref is not None:
                    match = _CELL.fullmatch(ref)
                    if not match or int(match[2]) != number:
                        raise _Invalid("Excel 单元格坐标无效。")
                    column = 0
                    for letter in match[1]:
                        column = column * 26 + ord(letter) - 64
                else:
                    column += 1
                if column > 16_384 or column in values:
                    raise _Invalid("Excel 列号无效或单元格重复。")
                text = _cell_text(cell, shared)
                if text:
                    remaining -= len(text)
                    if remaining < 0:
                        raise _Invalid("提取的文字超过 1 MiB，请拆分文件再导入。")
                    values[column] = text
                    width = max(width, column)
            if values:
                rows.append((number, values))
        if not rows:
            continue
        if width * rows[-1][0] > MAX_TEXT:
            raise _Invalid("Excel 空白行列过多，请删除无用的空白区域。")
        writer = csv.writer(out, lineterminator="\n")
        previous = 0
        for number, values in rows:
            for _ in range(number - previous - 1):
                writer.writerow([""] * width)
            writer.writerow(values.get(col, "") for col in range(1, width + 1))
            previous = number
        return
    raise _Invalid("Excel 中没有可读取的数据，请检查工作表或保存公式计算结果。")


def _pdf(data: bytes, out: _Output):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise _Invalid("当前版本未安装 pypdf，无法读取 PDF。请先导出为文本。") from None
    reader = PdfReader(io.BytesIO(data), xref_stream_maximum_entries=200_000)
    if reader.is_encrypted:
        raise _Invalid("暂不支持加密 PDF，请解密后导入。")
    if len(reader.pages) > 200:
        raise _Invalid("PDF 超过 200 页，请拆分后再导入。")
    for page in reader.pages:
        text = page.extract_text()
        if text and text.strip():
            out.write(text.rstrip() + "\n")
    if not out.buffer.tell():
        raise _Invalid("PDF 没有可提取的文字，扫描件请先做 OCR 识别。")


def extract(name: str, data: bytes) -> tuple[str, str]:
    """Return the logical filename and extracted text, never opening a user path."""
    name = _name(name)
    if not isinstance(data, bytes) or not data:
        raise _Invalid("文件为空或内容无效。")
    if len(data) > MAX_RAW:
        raise _Invalid("单个文件不能超过 8 MiB。")
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    out = _Output()
    try:
        if suffix in ("docx", "xlsx"):
            if data.startswith(b"\xd0\xcf\x11\xe0"):
                raise _Invalid("暂不支持加密或旧版 Office 文档，请另存为未加密的新版格式。")
            with ZipFile(io.BytesIO(data)) as archive:
                _check_archive(archive)
                if suffix == "docx":
                    _docx(archive, out)
                else:
                    _xlsx(archive, out)
                    name += ".csv"
        elif suffix == "pdf":
            _pdf(data, out)
        else:
            out.write(_plain(data))
        text = out.buffer.getvalue().replace("\r\n", "\n").replace("\r", "\n")
        if _BAD_CONTROL.search(text):
            raise _Invalid("文件含二进制内容，请导入文本文件或支持的文档。")
        if not text.strip():
            raise _Invalid("文件中没有可读取的文字。")
        return name, text
    except _Invalid:
        raise
    except UnicodeError:
        raise _Invalid("无法识别文本编码，请转换为 UTF-8 后重试。") from None
    except Exception:
        raise _Invalid("无法解析文件，请检查文档格式和完整性，确认未加密。") from None
