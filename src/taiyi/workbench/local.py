"""Deterministic document workflows for the local workbench.

All reads, transformations and downloads go through the same scoped, observable
tool callback as the model loop. The local router deliberately supports only
a small set of explicit tasks. Free-form questions need the model route.
"""
from __future__ import annotations

import re
from collections.abc import Callable

Invoke = Callable[[str, dict], str]

_SEARCH = re.compile(
    r"(?:搜索|搜一下|查找|查一下|检索|搜寻|搜一搜|找到|找出|"
    r"\b(?:search(?:\s+for)?|find|grep|look\s+for)\b)\s*[：:]?\s*",
    re.IGNORECASE,
)
_QUOTES = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'", chr(96): chr(96)}
_TABLE_EXTENSIONS = (".csv", ".tsv")
_HELP = "本地模式支持整理会议行动项、分析表格、搜索原文、对比两个版本和提取提纲。请明确一项任务，或切换到模型模式。"


def _is_table(name: str) -> bool:
    return name.lower().endswith(_TABLE_EXTENSIONS)


def _route(prompt: str, names: list[str]) -> str:
    p = prompt.casefold()
    if re.search(r"不要|不用|无需|别再|是什么|怎么用|如何使用|\b(?:don't|do not|never|what is|how to)\b", p):
        raise ValueError(_HELP)
    if _SEARCH.search(p):
        return "search"
    if re.search(r"对比|比对|比较|差异|两个版本的变化|\b(?:compare|diff|differences?)\b", p):
        return "compare"
    if re.search(r"行动项|待办|会议纪要|会议记录|整理会议|跟进事项|任务清单|\b(?:action items?|meeting|todos?)\b", p):
        return "meeting"
    if re.search(r"表格|数据分析|分析数据|去重|清洗|按.{1,65}(?:分组|汇总|统计|求和|合计|计数)|\b(?:csv|tsv|xlsx|clean|deduplicate|group by)\b", p):
        return "table"
    if all(map(_is_table, names)) and re.search(r"分析|统计|汇总|合计|\b(?:analy[sz]e|sum|profile|summari[sz]e)\b", p):
        return "table"
    if re.search(r"提纲|大纲|摘要|总结|概括|要点|梳理|整理资料|汇总文档|\b(?:outline|summary|summari[sz]e)\b", p):
        return "outline"
    raise ValueError(_HELP)


def _query(prompt: str, *, literal: bool) -> str:
    if literal and prompt:
        return prompt
    match = _SEARCH.search(prompt)
    text = prompt[match.end():] if match else prompt
    if match:
        text = re.sub(r"^(?:关键词|关键字|包含|关于)\s*[：:]?\s*", "", text)
    if text and text[0] in _QUOTES:
        query, end, _ = text[1:].partition(_QUOTES[text[0]])
        if not end:
            raise ValueError("请补全搜索词的引号。")
    elif match:
        query = re.sub(r"(?:[，,]\s*)?(?:并|并且|同时|，|,)\s*(?:标注|给出|列出|注明|显示|返回|附上|提供|输出|保留).*$", "", text)
        query = query.removesuffix("。")
    else:
        query = text
    if not query.strip():
        raise ValueError("请提供搜索词，例如 搜索“延期”。")
    return query.strip()


def _column(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and _QUOTES.get(text[0]) == text[-1]:
        return text[1:-1].strip()
    return text


def _grouping(prompt: str) -> dict[str, str]:
    """Extract exact column names. Never guess the target amount column."""
    p = prompt.strip().rstrip("。.!！")
    cn = re.search(r"按(?:照)?\s*(.{1,64}?)\s*(分组|汇总|求和|统计|合计|计数)", p)
    en = re.search(r"\bgroup\s+by\s+(.{1,64}?)(?:,?\s+(?:and\s+)?sum\s+(.{1,64})|$)", p, re.I)
    rev = re.search(r"\bsum\s+(.{1,64}?)\s+by\s+(.{1,64})$", p, re.I)
    if cn:
        group = _column(cn[1])
        tail = p[cn.end():].lstrip(" ，,、")
        if cn[2] == "分组" and re.match(r"^(?:并)?(?:导出|生成|保存|输出|下载)", tail):
            tail = ""
        tail = re.sub(r"^(?:并)?(?:汇总|求和|统计|合计)\s*", "", tail)
        value = re.split(r"[，,。！；;]|(?:并|再)(?:导出|生成|清洗|去重|保存|输出|下载)", tail, 1)[0]
        value = re.sub(r"(?:的)?(?:总和|合计|之和|求和)$", "", value)
        if cn[2] == "计数" or value.strip() in ("条数", "行数", "记录数", "笔数", "计数"):
            value = ""
    elif en:
        group, value = _column(en[1]), en[2] or ""
    elif rev:
        group, value = _column(rev[2]), rev[1]
    elif re.search(r"分组|按(?:照)?.{1,64}(?:平均|最大|最小)|\bgroup\s+by\b", p, re.I):
        raise ValueError("请指定分组列和统计方式，例如 按部门计数 或 按部门汇总金额。")
    else:
        return {}
    if not group:
        raise ValueError("请在“按”和“汇总”之间写明分组列名。")
    columns = {"group_by": group}
    if value := _column(value):
        columns["value"] = value
    return columns


def _code(value: str) -> str:
    """Isolate filenames from Markdown headings and link syntax."""
    ticks = chr(96) * (1 + max((len(s) for s in re.findall(chr(96) + "+", value)), default=0))
    return f"{ticks} {value} {ticks}"


def _preview(text: str, limit: int = 1200) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（节选，更多内容见下载文件）"


def _save(invoke: Invoke, name: str, content: str) -> None:
    invoke("save_artifact", {"name": name, "content": content})


def run_local(prompt: str, names: list[str], invoke: Invoke, *, workflow: str = "auto") -> str:
    """Run on the selected virtual files only, never the host filesystem."""
    if not names:
        raise ValueError("请先添加要处理的文件。")
    if len(names) > 8:
        raise ValueError("一次最多处理 8 个文件。")
    prompt = prompt.strip()
    auto = workflow == "auto"
    if auto:
        workflow = _route(prompt, names)

    if workflow == "search":
        query = _query(prompt, literal=not auto)
        hits = invoke("search", {"query": query})
        report = f"# 检索结果\n\n关键词 {_code(query)} · 检索范围 {len(names)} 个文件\n\n"
        report += "\n".join("    " + line for line in hits.splitlines())
        _save(invoke, "检索结果.md", report + "\n")
        return f"已在 {len(names)} 个文件中检索“{query}”。\n\n{_preview(hits)}"

    if workflow == "compare":
        if len(names) != 2:
            raise ValueError("请按原版、新版的顺序选择两个文件。")
        left, right = names
        diff = invoke("compare_files", {"left": left, "right": right})
        _save(invoke, "版本对比.diff", diff.rstrip("\n") + "\n")
        return f"已按行对比 {left} → {right}。\n\n{_preview(diff)}"

    if workflow == "table":
        tables = [n for n in names if _is_table(n)]
        if not tables:
            raise ValueError("请添加 CSV、TSV 或已转换为 CSV 的 Excel 工作表。")
        grouping = _grouping(prompt)
        if re.search(r"去重|清洗|\b(?:clean|deduplicate)\b", prompt, re.I) and not re.search(
            r"不(?:要|用)?去重|保留重复|without deduplication", prompt, re.I
        ):
            grouping["deduplicate"] = "yes"
        sections = ["# 数据分析", "各表独立统计。清洗副本移除了全空行、首尾空白和重复记录。"]
        cleaned = []
        for index, name in enumerate(tables, 1):
            profile = invoke("csv_profile", {"name": name, **grouping})
            filename = f"清洗结果-{index:02d}.csv"
            cleaned.append((filename, invoke("csv_clean", {"name": name})))
            sections.extend([profile, f"清洗副本 {_code(filename)}"])
        if len(tables) < len(names):
            sections.insert(2, f"本次跳过 {len(names) - len(tables)} 个非表格文件。")
        for filename, content in cleaned:
            _save(invoke, filename, content)
        title = "数据分析"
    elif workflow in ("meeting", "outline"):
        title = "会议行动项" if workflow == "meeting" else "文档提纲"
        sections = [f"# {title}", f"共 {len(names)} 份材料。行号对应导入后的文本，便于回查原文。"]
        for name in names:
            if workflow == "meeting":
                sections.append(invoke("extract_actions", {"name": name}))
            outline = invoke("outline", {"name": name})
            if not outline.startswith("## "):  # empty document
                outline = f"## {_code(name)}\n\n{outline}"
            sections.append(outline)
    else:
        raise ValueError(_HELP)

    report = "\n\n".join(sections) + "\n"
    _save(invoke, f"{title}.md", report)
    return _preview(report)
