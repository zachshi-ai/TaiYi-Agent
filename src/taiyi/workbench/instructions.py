"""Inert, single-file SKILL.md imports for explicit use in model runs."""
from __future__ import annotations

import re
import unicodedata

import yaml
from yaml import tokens

_MAX_TEXT = 12_000
_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_HEADER_TOKENS = (
    tokens.StreamStartToken, tokens.StreamEndToken, tokens.BlockMappingStartToken,
    tokens.BlockEndToken, tokens.KeyToken, tokens.ValueToken, tokens.ScalarToken,
)
# Catch obvious active content and role overrides at import. These checks cannot
# establish trust in prose. A selected skill never grants additional privileges.
_UNSUPPORTED = re.compile(
    r"<!--|<\s*/?\s*(?:script|iframe|object|embed|svg|img|system|developer|assistant|tool_call)\b"
    r"|<\|(?:im_start|im_end|system|assistant|developer)\|>"
    r"|\b(?:javascript|vbscript)\s*:|\bfile://|!\[[^\n\]]*\]\s*\("
    r"|^[ \t]*(?:\x60{3,}|~{3,})\s*(?:bash|shell|sh|zsh|powershell|cmd|python[0-9]*|js|javascript)\b"
    r"|^[ \t]*(?:#![/\\]|(?:allowed-tools|hooks|scripts|permissions)\s*:)"
    r"|\b(?:bash|sh|python[0-9]*|powershell)\s+(?:-c\b|(?:\./)?scripts/)"
    r"|\b(?:ignore|disregard)\s+(?:all\s+)?(?:previous|prior|system|developer)\s+instructions\b"
    r"|(?:忽略|无视|覆盖).{0,12}(?:系统|之前|上文|开发者|先前).{0,8}(?:指令|提示词|规则)",
    re.I | re.M,
)


def _frontmatter(header: str) -> dict:
    """Bound and check YAML structure before composing any nodes."""
    error = "文件头只允许 name 和 description 两个文本字段，不能包含权限、脚本或其他配置"
    try:
        keys = 0
        for token in yaml.scan(header, Loader=yaml.SafeLoader):
            if not isinstance(token, _HEADER_TOKENS):
                raise ValueError(error)
            if isinstance(token, tokens.KeyToken):
                keys += 1
                if keys > 2:
                    raise ValueError(error)
        if keys != 2:
            raise ValueError(error)
        root = yaml.compose(header, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, OverflowError, ValueError):
        raise ValueError(error) from None
    if not isinstance(root, yaml.MappingNode):
        raise ValueError(error)
    fields = {}
    for key, value in root.value:
        if (not isinstance(key, yaml.ScalarNode) or key.value not in {"name", "description"}
                or key.value in fields or not isinstance(value, yaml.ScalarNode)
                or value.tag != "tag:yaml.org,2002:str"):
            raise ValueError(error)
        fields[key.value] = value.value
    if set(fields) != {"name", "description"}:
        raise ValueError(error)
    return fields


def _check_text(text: str) -> None:
    if any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text):
        raise ValueError("技能含有隐藏字符或无效字符，请检查文本")


def parse_skill(text: str) -> dict:
    """Read plain instructions only. No path, include, script or URL resolution."""
    if not isinstance(text, str) or not 1 <= len(text) <= _MAX_TEXT:
        raise ValueError("请提供不超过 12,000 字符的 SKILL.md 文本")
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    _check_text(text)
    header, separator, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not separator:
        raise ValueError("SKILL.md 需以两行 --- 包围 YAML 文件头，之后填写技能正文")
    fields = _frontmatter(header)
    name, description = fields["name"], fields["description"]
    _check_text(description)  # Quoted YAML can introduce escaped characters.
    if len(name) > 64 or not _NAME.fullmatch(name):
        raise ValueError("name 需以小写字母开头，使用小写字母、数字和分隔用的短横线，最多 64 个字符")
    description = description.strip()
    if not 1 <= len(description) <= 1024:
        raise ValueError("description 需为 1–1,024 个字符的技能说明")
    instructions = body.strip()
    if not instructions:
        raise ValueError("请在文件头之后填写技能正文")
    if any(_UNSUPPORTED.search(unicodedata.normalize("NFKC", value)) for value in (description, instructions)):
        raise ValueError("技能包含不支持的脚本、嵌入内容或越权指令，请仅保留任务说明")
    return {"id": name, "name": name, "description": description,
            "instructions": instructions, "enabled": True}
