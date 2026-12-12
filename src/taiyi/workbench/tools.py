"""Pure document tools. File names are keys, never paths on the host."""
from __future__ import annotations

import csv
import difflib
import io
import re
from collections import Counter
from decimal import Decimal, localcontext
from html import escape
from itertools import islice
from typing import Iterable

_MAX_FILES = 100
_MAX_CHARS = 4_000_000
_MAX_REPORT = 48_000
_MAX_ROWS = 50_000
_MAX_CELLS = 250_000
_MAX_COLUMNS = 256


def _text(description: str) -> dict:
    return {"type": "string", "description": description, "minLength": 1, "maxLength": 512}


def _number(description: str, maximum: int) -> dict:
    return {"type": "integer", "description": description, "minimum": 1, "maximum": maximum}


def _spec(label: str, description: str, required: list[str], **properties: dict) -> dict:
    return {
        "name": label, "description": description,
        "parameters": {
            "type": "object", "properties": properties, "required": required,
            "additionalProperties": False,
        },
    }


_FILE = _text("已选文件的完整名称，含相对目录和扩展名")
TOOLS: dict[str, dict] = {
    "list_files": _spec("文件清单", "列出本次选中的文件、字符数和行数。", []),
    "read_file": _spec(
        "读取文件", "按行读取原文，返回行号。可分段读取长文。", ["name"], name=_FILE,
        start=_number("首行行号，从 1 开始", _MAX_CHARS),
        limit=_number("最多读取的行数，默认 160", 500),
    ),
    "search": _spec(
        "全文检索", "在选中的文件中按字面搜索，不区分大小写，返回文件名、行号及原文片段。",
        ["query"], query=_text("要查找的连续文字，不使用正则表达式"), name=_FILE,
    ),
    "csv_profile": _spec(
        "表格分析", "统计 CSV 或 TSV 的行数、缺失、重复与数值分布。可按指定列分组计数和求和。",
        ["name"], name=_FILE, group_by=_text("分组列的原始表头"), value=_text("待求和的数值列表头"),
        deduplicate={"type": "string", "enum": ["yes", "no"], "description": "是否去掉完全重复的数据行再统计，默认 no"},
    ),
    "csv_clean": _spec(
        "表格清洗", "去除单元格首尾空白、全空行及重复记录，处理公式风险，返回完整 CSV。",
        ["name"], name=_FILE,
    ),
    "extract_actions": _spec(
        "提取行动项", "从会议记录提取明确标记的待办、负责人和期限，附来源行号。", ["name"], name=_FILE,
    ),
    "outline": _spec(
        "文档提纲", "按源文件的标题和段落生成带行号的原文摘录。", ["name"], name=_FILE,
    ),
    "compare_files": _spec(
        "版本对比", "逐行对比两份文本，减号表示移除，加号表示新增，输出统一差异格式。",
        ["left", "right"], left=_text("旧文件全名"), right=_text("新文件全名"),
    ),
}


def _validate(tool: str, args: dict, files: dict[str, str]) -> None:
    if not isinstance(tool, str) or tool not in TOOLS:
        raise ValueError("不支持的文档工具")
    schema = TOOLS[tool]["parameters"]
    if not isinstance(args, dict) or args.keys() - schema["properties"].keys():
        raise ValueError("工具参数包含未声明的字段或格式不正确")
    for key in schema["required"]:
        if key not in args:
            raise ValueError(f"缺少参数 {key}")
    for key, value in args.items():
        spec = schema["properties"][key]
        if spec["type"] == "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                raise ValueError(f"{key} 应为 1 到 {spec['maximum']} 的整数")
        elif "enum" in spec:
            if value not in spec["enum"]:
                raise ValueError(f"{key} 只能是 yes 或 no")
        elif (not isinstance(value, str) or not value.strip() or len(value) > spec["maxLength"]
              or any(c in value for c in "\x00\r\n")):
            raise ValueError(f"{key} 应为非空的单行文字，最长 512 个字符")
    if not isinstance(files, dict) or len(files) > _MAX_FILES:
        raise ValueError(f"一次最多选择 {_MAX_FILES} 份文件")
    total = 0
    for name, text in files.items():
        if (not isinstance(name, str) or not name.strip() or len(name) > 512
                or not name.replace("　", " ").isprintable() or re.match(r"^[a-zA-Z]:", name)
                or any(part in {"", ".", ".."} for part in re.split(r"[/\\]", name))):
            raise ValueError("请使用不含上级目录或绝对路径的相对文件名")
        if not isinstance(text, str) or "\x00" in text:
            raise ValueError("仅支持文本内容")
        total += len(text)
        if total > _MAX_CHARS:
            raise ValueError("选中文本合计超过 400 万字符，请拆分后处理")
    for key in ("name", "left", "right"):
        if key in args and args[key] not in files:
            raise ValueError(f"未选中该文件，请从文件清单复制完整文件名（{key}）")


def _lines(text: str):
    for i, line in enumerate(io.StringIO(text, newline=None), 1):
        yield i, line.removesuffix("\n")


def _bounded(parts: Iterable[str]) -> str:
    result, remaining = [], _MAX_REPORT
    for part in parts:
        if len(part) > remaining:
            result.append("…（内容过长，仅展示部分结果）")
            break
        result.append(part)
        remaining -= len(part) + 1
    return "\n".join(result)


def _clip(text: str, length: int = 250) -> str:
    return text if len(text) <= length else text[:length] + "…"


def _md(text: str) -> str:
    single = " ".join(text.splitlines())
    return re.sub(r"([\\|\[\]*_~\x60])", r"\\\1", escape(single, quote=False))


def _read(text: str, start: int = 1, limit: int = 160) -> str:
    lines = islice(_lines(text), start - 1, start + limit - 1)
    result = _bounded(f"{i}: {line}" if len(line) <= 8000 else f"{i}: {line[:8000]}…（本行过长，已截断）"
                      for i, line in lines)
    if not result and start > 1:
        raise ValueError("起始行超出文件范围")
    return result or "（空文件）"


def _search(query: str, files: dict[str, str]) -> str:
    needle = query.casefold()
    results = []
    count = 0
    for name, text in files.items():
        for i, raw in _lines(text):
            folded = raw.casefold()
            index = folded.find(needle)
            if index == -1:
                continue
            count += 1
            if len(results) < 100:
                if index > 0 and len(folded) != len(raw):
                    # Case folding can expand a single character, e.g. ß → ss.
                    remaining = index
                    for index, char in enumerate(raw):
                        remaining -= len(char.casefold())
                        if remaining < 0:
                            break
                left = max(0, index - 80)
                snippet = ("…" if left else "") + _clip(raw[left:], len(needle) + 200)
                results.append(f"{name}:{i}  {snippet}")
    return _bounded([f"共匹配 {count} 行，最多展示 100 行。", *results])


def _prose(text: str):
    """Keep physical source line numbers but skip Markdown fenced examples."""
    fence = None
    for i, raw in _lines(text):
        line = raw.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]).strip():
                fence = None
        elif line.startswith(("\x60\x60\x60", "~~~")):
            fence = line[:3]
        else:
            yield i, line


def _outline(name: str, text: str) -> str:
    def entries():
        yield f"## {_md(name)} · 原文提纲"
        last_heading = False
        structured = False
        for i, line in _prose(text):
            if not line:
                continue
            title = re.match(r"^(?:#{1,6}\s+|第[一二三四五六七八九十百\d]+[章节篇]|[一二三四五六七八九十]+、)", line)
            excerpt = _md(_clip(line, 180))
            if title:
                structured = True
                yield f"- **第 {i} 行**　{excerpt}"
            elif last_heading:
                yield f"  - 第 {i} 行　{excerpt}"
            elif not structured or re.match(r"^(?:[-*•]|\d+[.)、])\s*", line):
                yield f"- 第 {i} 行　{excerpt}"
            last_heading = bool(title)
    return _bounded(entries()) if text.strip() else "文件为空，无法提取提纲。"


_ACTION = re.compile(
    r"(?:(?:^|[\s:：])TODO\b|\bACTION ITEM\b|\[\s\]|^(?:待办(?:事项)?|行动项|下一步|@\S+\s+to\b)|负责人[：:]|"
    r"\b(?:owner|assignee)\s*[:=])", re.I,
)
_SECTION = re.compile(r"^(?:待办事项|待办|行动项|下一步|todos?|action items?)\s*[:：]?$", re.I)
_OWNER = re.compile(
    r"(?:负责人|责任人|执行人|owner|assignee)\s*[:：=]\s*@?([\w.·-]{1,45})"
    r"|(?:^|[\s，,：:])@([\w.·-]{1,45})"
    r"|(?:^|[\s，,：:])(?:由)?([\u4e00-\u9fff]{2,6}|[A-Za-z.-]+)\s*负责", re.I,
)
_DATE = (
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]?|"
    r"(?:本|下|这)?(?:周|星期)[一二三四五六日天]|今天|明天|后天|月底|"
    r"(?:next )?(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|tomorrow))"
    r"(?:[ ]{0,8}(?:上午|下午|下班)?(?:\d{1,2}[:：]\d{2}|\d{1,2}点)?)?"
)
_DUE = re.compile(
    r"(?:截止(?:时间|日期)?|期限|完成时间|\bdue(?: date)?\b|\bby\b|deadline)\s{0,12}[:：=]?\s{0,12}(" +
    _DATE + r")|(" + _DATE + r")\s{0,12}(?:以前|之前|前|截止)", re.I,
)


# An assignment needs a named subject and a concrete deliverable verb.
# A date alone (e.g. the meeting date) is never evidence of a deadline.
_ASSIGNMENT = re.compile(
    r"^(?:(?:TODO|行动项|待办)\s{0,4}[:：]\s{0,4}|\[\s\]\s{0,4})?"
    r"(?P<request>请由|请|麻烦|由)?\s{0,4}@?"
    r"(?P<who>[\u4e00-\u9fff]{2,4}?|[A-Za-z][A-Za-z.-]{0,30})\s{0,4}"
    r"(?P<lead>负责)?\s{0,4}"
    r"(?:(?:最晚)?(?:于|在)?\s{0,4}(?P<when>" + _DATE + r")\s{0,4}(?:以前|之前|前)?\s{0,4})?"
    r"(?:完成|跟进|提交|整理|确认|对接|安排|推进|更新|检查|交付|落实|发送|提供|输出|补齐|反馈|同步|发布)"
    r"(?!了|过)(?=[^，。！？、；\s])", re.I,
)


def _assignment(item: str) -> re.Match | None:
    match = _ASSIGNMENT.match(item)
    if not match or not (match["lead"] or match["request"]):
        return None
    if not match["lead"] and not match["when"]:
        return None
    if re.search(r"[?？]|是否|不再|无需|不用|不必|不要|未确认|如果|假设|已完成|已取消|待确认", item):
        return None
    if re.search(r"^(?:请问|问|讨论|例如|建议|预计|此前|昨天)|(?:谁|不|未|没|曾|已|可能|能否|暂时)$", match["who"]):
        return None
    return match


def _actions(name: str, text: str) -> str:
    def rows():
        section = False
        hits = 0
        for i, line in _prose(text):
            item = re.sub(r"^(?:[-*•#]+|\d+[.)、])\s*", "", line)
            if not item:
                section = False
                continue
            if _SECTION.fullmatch(item):
                section = True
                continue
            if line.startswith("#"):
                section = False
                continue
            if re.match(r"^(?:\[[xX✓]\]|DONE\b|已完成|已取消|暂无|无待办|无行动项)", item, re.I):
                continue
            assignment = _assignment(item)
            if not (assignment or (section and item != line) or _ACTION.search(item)):
                continue
            owner = _OWNER.search(item)
            due = _DUE.search(item)
            who = assignment["who"] if assignment else (owner[owner.lastindex] if owner else "未注明")
            when = due[due.lastindex].strip() if due else "未注明"
            if not due and assignment and assignment["when"]:
                when = assignment["when"].strip()
            if hits == 0:
                yield f"## {_md(name)} · 候选行动项\n\n| 行动项原文 | 负责人 | 期限 | 来源 |\n|---|---|---|---|"
            hits += 1
            yield f"| {_md(_clip(item, 500))} | {_md(who)} | {_md(when)} | 第 {i} 行 |"
        if not hits:
            yield f"在 {_md(name)} 中未找到明确标记的行动项。"
    return _bounded(rows())


def _table(name: str, text: str) -> tuple[list[str], list[list[str]], int]:
    raw = text.lstrip("\ufeff")
    first = next((s for _, s in _lines(raw) if s.strip()), "")
    delimiter = "\t" if name.lower().endswith(".tsv") or ("\t" in first and "," not in first) else ","
    reader = csv.reader(io.StringIO(raw, newline=""), delimiter=delimiter, strict=True, skipinitialspace=True)
    headers, rows, blanks = [], [], 0
    try:
        for row in reader:
            row = [cell.strip() for cell in row]
            if not any(row):
                blanks += 1
                continue
            if len(row) > _MAX_COLUMNS or len(rows) >= _MAX_ROWS or (len(rows) + 1) * len(row) > _MAX_CELLS:
                raise ValueError("表格过大，最多支持 5 万行、256 列和 25 万个单元格，请拆分后处理")
            if not headers:
                headers = row
                if not all(headers) or len(set(headers)) != len(headers):
                    raise ValueError("表头含空白或重名的列，请先为各列指定唯一名称")
            elif len(row) != len(headers):
                raise ValueError(f"第 {reader.line_num} 行的列数与表头不一致")
            else:
                rows.append(row)
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行无法解析，请检查引号及字段长度") from exc
    if not headers:
        raise ValueError("表格缺少表头")
    return headers, rows, blanks


def _sheet_safe(cell: str) -> str:
    # Untrusted formulas must not execute when opened by a spreadsheet.
    leading = cell.lstrip("\ufeff\u200b \t\r\n")
    if leading.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        if not re.fullmatch(r"-[0-9]+(?:\.[0-9]+)?", cell):
            return "'" + cell
    return cell


def _clean(headers: list[str], rows: list[list[str]]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    for row in [headers, *dict.fromkeys(tuple(row) for row in rows)]:
        writer.writerow(_sheet_safe(cell) for cell in row)
    return output.getvalue()


def _numeric(cell: str) -> Decimal | None:
    if len(cell) <= 60 and re.fullmatch(r"[-+]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", cell):
        return Decimal(cell.replace(",", ""))
    return None


def _profile(name: str, headers: list[str], rows: list[list[str]], blanks: int,
             group_by: str | None, value: str | None, deduplicate: bool) -> str:
    for key in (group_by, value):
        if key and key not in headers:
            raise ValueError(f"表格中找不到列“{key}”，请使用表头原名")
    unique = dict.fromkeys(tuple(row) for row in rows)
    original = len(rows)
    duplicate = original - len(unique)
    if deduplicate:
        rows = [list(row) for row in unique]
    basis = f"去重后统计 {len(rows)} 行" if deduplicate else "统计保留重复记录"
    title = f"## {_md(name)} · 表格概况"
    counts = (f"数据行 {original}，列数 {len(headers)}，空白行 {blanks}，重复行 {duplicate}。"
              f"{basis}，空白值不参与求和。")
    lines = [title, counts, ""]
    with localcontext() as ctx:
        ctx.prec = 128
        if group_by or value:
            group = headers.index(group_by) if group_by else None
            column = headers.index(value) if value else None
            sizes, sums, missing = Counter(), Counter(), Counter()
            for i, row in enumerate(rows, 1):
                key = row[group] if group is not None else "全部"
                sizes[key] += 1
                if column is None:
                    continue
                if not row[column]:
                    missing[key] += 1
                    continue
                number = _numeric(row[column])
                if number is None:
                    raise ValueError(f"数据记录 {i} 的“{value}”不是普通十进制数，未计算合计")
                sums[key] += number
            lines += [f"| {_md(group_by or '范围')} | 记录数 |" +
                      (f" 空值 | {_md(value)} 合计 |" if value else ""),
                      "|---|---:|" + ("---:|---:|" if value else "")]
            for key, size in sizes.items():
                total = str(sums[key]) if key in sums else "—"
                lines.append(f"| {_md(key) or '（空白）'} | {size} |" +
                             (f" {missing[key]} | {total} |" if value else ""))
        else:
            lines += ["| 列名 | 空值 | 不同非空值 | 最小值 | 最大值 | 合计 |", "|---|---:|---:|---:|---:|---:|"]
            for i, header in enumerate(headers):
                filled = [row[i] for row in rows if row[i]]
                nums = [_numeric(cell) for cell in filled]
                stats = "— | — | —"
                if nums and None not in nums:
                    stats = f"{min(nums)} | {max(nums)} | {sum(nums)}"
                lines.append(f"| {_md(header)} | {len(rows) - len(filled)} | {len(set(filled))} | {stats} |")
    return _bounded(lines)


def _diff(left: str, right: str, files: dict[str, str]) -> str:
    a, b = files[left], files[right]
    if a == b:
        return "两份文件内容完全相同。"
    if a.count("\n") + b.count("\n") > 8000 or len(a) + len(b) > 500_000:
        raise ValueError("对比范围过大，请先选取较短的片段")
    old, new = a.splitlines(keepends=True), b.splitlines(keepends=True)
    if len(old) + len(new) > 8002 or len(old) * len(new) > 4_000_000:
        raise ValueError("对比行数过多，请拆分文件后重试")
    changes = difflib.unified_diff(old, new, fromfile=left, tofile=right)
    return _bounded(s.rstrip("\n") if s.endswith("\n") else s + "\n\\ No newline at end of file" for s in changes)


def execute(tool: str, args: dict, files: dict[str, str]) -> str:
    """Evaluate on caller-provided strings only. CSV output is never truncated."""
    _validate(tool, args, files)
    name = args.get("name")
    if tool == "list_files":
        return "\n".join(f"{n}　{len(t)} 字符　{sum(1 for _ in _lines(t))} 行"
                         for n, t in files.items()) or "尚未选择文件。"
    if tool == "search":
        return _search(args["query"], {name: files[name]} if name else files)
    if tool == "compare_files":
        return _diff(args["left"], args["right"], files)
    text = files[name]
    if tool == "read_file":
        return _read(text, args.get("start", 1), args.get("limit", 160))
    if tool == "outline":
        return _outline(name, text)
    if tool == "extract_actions":
        return _actions(name, text)
    headers, rows, blanks = _table(name, text)
    if tool == "csv_clean":
        return _clean(headers, rows)
    return _profile(name, headers, rows, blanks, args.get("group_by"), args.get("value"),
                    args.get("deduplicate") == "yes")
