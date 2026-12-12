"""Bounded document recipes. Manifests are data and never executable code."""
from __future__ import annotations

import re
from collections.abc import Callable
from html import escape

from .tools import TOOLS

_ID = re.compile(r"[a-z][a-z0-9-]{1,39}")
_RESERVED = {"agent", "auto", "meeting", "table", "search", "compare", "outline"}
_FIELDS = {"version", "id", "name", "description", "steps"}
_TOKEN = re.compile(r"\{\{(file|other|query)\}\}")
_FILES = ("name", "left", "right")
_REPORT_LIMIT = 2 * 1024 * 1024


def _text(value: object, field: str, maximum: int) -> None:
    if (not isinstance(value, str) or not 1 <= len(value) <= maximum
            or not value.strip() or not value.isprintable()):
        raise ValueError(f"{field}应为非空单行文字，最多 {maximum} 个字符")


def _filename(value: str) -> None:
    if (value != value.strip() or value in {".", ".."}
            or any(c in value for c in "/\\:")):
        raise ValueError("文件名不能含路径或首尾空白")


def _check_arg(key: str, value: object, spec: dict, *, template: bool) -> None:
    if spec.get("type") == "integer":
        if type(value) is not int or not spec.get("minimum", 1) <= value <= spec.get("maximum", 4_000_000):
            raise ValueError(f"参数 {key} 应为有效范围内的整数")
    elif spec.get("type") == "string":
        _text(value, f"参数 {key}", 512)
        if template:
            literal = _TOKEN.sub("", value)
            if "{" in literal or "}" in literal:
                raise ValueError("只支持 {{file}}、{{other}} 和 {{query}} 占位符")
            if _TOKEN.search(value):
                if key in _FILES and value not in ("{{file}}", "{{other}}"):
                    raise ValueError("文件参数只能填写完整文件名、{{file}} 或 {{other}}")
                return  # Validate expanded length and enum before dispatch.
        if key in _FILES:
            _filename(value)
        if not spec.get("minLength", 1) <= len(value) <= spec.get("maxLength", 512):
            raise ValueError(f"参数 {key} 长度不符合工具要求")
    else:
        raise ValueError(f"暂不支持参数 {key} 的类型")
    if "enum" in spec and value not in spec["enum"]:
        raise ValueError(f"参数 {key} 不在工具允许的选项中")


def validate_recipe(data: object, tools: dict[str, dict]) -> dict:
    """Validate against the supplied built-in tool catalog and return a clean copy."""
    if not isinstance(data, dict) or set(data) - {"enabled"} != _FIELDS:
        raise ValueError("插件需包含 version、id、name、description 和 steps，不能添加额外字段")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("插件版本必须是整数 1")
    if type(data.get("enabled", True)) is not bool:
        raise ValueError("enabled 必须为布尔值")
    rid = data["id"]
    if not isinstance(rid, str) or not _ID.fullmatch(rid):
        raise ValueError("插件 ID 需由 2–40 个小写字母、数字或连字符组成，并以字母开头")
    if rid in _RESERVED or rid in tools:
        raise ValueError("插件 ID 与内置功能重名")
    _text(data["name"], "插件名称", 60)
    _text(data["description"], "插件说明", 300)
    if not isinstance(data["steps"], list) or not 1 <= len(data["steps"]) <= 8:
        raise ValueError("每个插件需要 1–8 个步骤")

    steps = []
    for i, step in enumerate(data["steps"], 1):
        if not isinstance(step, dict) or set(step) != {"tool", "args"}:
            raise ValueError(f"第 {i} 步只能包含 tool 和 args")
        tool, args = step["tool"], step["args"]
        if not isinstance(tool, str) or tool == "save_artifact" or tool not in tools:
            raise ValueError(f"第 {i} 步必须使用内置文档工具")
        schema = tools[tool]["parameters"]
        props = schema.get("properties", {})
        if not isinstance(args, dict) or args.keys() - props.keys():
            raise ValueError(f"第 {i} 步参数格式有误或包含未知参数")
        missing = [key for key in schema.get("required", []) if key not in args]
        if missing:
            raise ValueError(f"第 {i} 步缺少参数 {'、'.join(missing)}")
        for key, value in args.items():
            _check_arg(key, value, props[key], template=True)
        steps.append({"tool": tool, "args": args.copy()})
    return {"version": 1, "id": rid, "name": data["name"], "description": data["description"],
            "steps": steps, "enabled": True}


def _markdown(text: str) -> str:
    return re.sub(r"([\\|[\]*_`~])", r"\\\1", escape(text, quote=False))


def _quoted(result: str) -> str:
    # Keep raw document text and CSV verbatim, without allowing an embedded
    # fence to close the block and create links or images in the export.
    width = max((len(m[0]) for m in re.finditer(r"`+", result)), default=0)
    fence = "`" * max(3, width + 1)
    return f"{fence}\n{result}\n{fence}"


def run_recipe(
    recipe: dict, prompt: str, names: list[str], invoke: Callable[[str, dict], str],
) -> str:
    """Resolve all inputs first. A failed step never publishes a partial report."""
    manifest = validate_recipe(recipe, TOOLS)
    if not recipe.get("enabled", True):
        raise ValueError("插件已停用，请先启用")
    bindings = dict(zip(("file", "other"), names))
    bindings["query"] = prompt

    def resolve(match: re.Match) -> str:
        key = match[1]
        if key not in bindings:
            raise ValueError("请先添加两份文件" if key == "other" else "请先添加一份文件")
        return bindings[key]

    for step in manifest["steps"]:
        props = TOOLS[step["tool"]]["parameters"].get("properties", {})
        for key, value in step["args"].items():
            if isinstance(value, str):
                # The substitution runs once, even for literal braces in user input.
                value = _TOKEN.sub(resolve, value)
                _check_arg(key, value, props[key], template=False)
                if key in _FILES and value not in names:
                    raise ValueError("插件指定的文件不在本次任务中，请检查文件名")
                step["args"][key] = value

    title = _markdown(manifest["name"])
    sections = [f"# {title}\n\n{_markdown(manifest['description'])}"]
    excerpts = []
    size = len(sections[0].encode())
    for i, step in enumerate(manifest["steps"], 1):
        tool, args = step["tool"], step["args"]
        sources = [args[key] for key in _FILES if key in args] or names
        citation = "、".join(_markdown(name) for name in sources) or "本次任务"
        result = invoke(tool, args)
        if len(result) > _REPORT_LIMIT:
            raise ValueError("插件报告超过 2 MB，请减少步骤或拆分文件")
        body = result if tool in ("outline", "extract_actions", "csv_profile") else _quoted(result)
        label = TOOLS[tool].get("name", tool)
        section = f"## {i}. {label}\n\n来源 · {citation}\n\n{body}"
        size += 2 + len(section.encode())
        if size > _REPORT_LIMIT:
            raise ValueError("插件报告超过 2 MB，请减少步骤或拆分文件")
        sections.append(section)
        excerpts.append(f"**{label}**\n\n{body if len(result) <= 220 else _quoted(result[:220] + '…')}")

    filename = manifest["id"] + ".md"
    invoke("save_artifact", {"name": filename, "content": "\n\n".join(sections)})
    return f"已完成「{title}」的 {len(excerpts)} 个步骤，完整报告见 `{filename}`。\n\n" + "\n\n".join(excerpts)
