"""节点工具注册表：工具元数据与实现均以代码为准（服务端白名单）。

节点只在 data.json 中保存 toolNames 引用，运行时按名称取元数据与实现。
"""

from __future__ import annotations

import ast
import datetime
import json
import operator
import os
from pathlib import Path

MAX_RESULT_CHARS = 4000
MAX_READ_BYTES = 256 * 1024
MAX_WRITE_BYTES = 256 * 1024
DEFAULT_READ_ROOT = Path(__file__).resolve().parents[3]


class ToolError(Exception):
    """工具执行失败：错误文本会作为工具结果回喂给模型。"""


def _get_current_time(arguments: dict) -> str:
    timezone = arguments.get("timezone")
    if timezone is not None and not isinstance(timezone, str):
        raise ToolError("timezone 必须是字符串")
    if timezone and timezone.strip():
        try:
            from zoneinfo import ZoneInfo

            now = datetime.datetime.now(ZoneInfo(timezone.strip()))
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"无法识别的时区：{timezone}") from exc
    else:
        now = datetime.datetime.now()
    return now.isoformat(timespec="seconds")


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval_expr(node: ast.AST):
    if isinstance(node, ast.Expression):
        return _eval_expr(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise ToolError("表达式只允许数字常量")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_expr(node.left)
        right = _eval_expr(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ToolError("指数过大")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_expr(node.operand))
    raise ToolError("表达式只允许数字与 + - * / % ** ( )")


def _calculator(arguments: dict) -> str:
    expression = arguments.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise ToolError("expression 必须是非空字符串")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"表达式语法错误：{exc.msg}") from exc
    value = _eval_expr(tree)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _count_text(arguments: dict) -> str:
    text = arguments.get("text")
    if not isinstance(text, str):
        raise ToolError("text 必须是字符串")
    return json.dumps(
        {
            "characters": len(text),
            "nonWhitespaceCharacters": len("".join(text.split())),
            "lines": len(text.splitlines()),
        },
        ensure_ascii=False,
    )


def _file_root() -> Path:
    return Path(
        os.environ.get("WF_FILE_ROOT")
        or os.environ.get("WF_READ_FILE_ROOT")
        or DEFAULT_READ_ROOT
    ).resolve()


def _resolve_file_target(raw, action: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("path 必须是非空字符串")
    root = _file_root()
    candidate = Path(raw.strip())
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ToolError(f"路径超出允许{action}的根目录：{root}")
    return target


def _read_file(arguments: dict) -> str:
    raw = arguments.get("path")
    target = _resolve_file_target(raw, "读取")
    if not target.exists():
        raise ToolError(f"文件不存在：{raw.strip()}")
    if not target.is_file():
        raise ToolError(f"目标不是文件：{raw.strip()}")
    data = target.read_bytes()
    if len(data) > MAX_READ_BYTES:
        data = data[:MAX_READ_BYTES]
    if b"\x00" in data:
        raise ToolError("目标疑似二进制文件，无法作为文本读取")
    for encoding in ("utf-8-sig", "gbk"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    if not text.strip():
        return "（文件为空）"
    return text


def _write_file(arguments: dict) -> str:
    raw = arguments.get("path")
    target = _resolve_file_target(raw, "写入")
    content = arguments.get("content")
    if not isinstance(content, str):
        raise ToolError("content 必须是字符串")
    data = content.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ToolError(f"写入内容过大（{len(data)} 字节），超过上限 {MAX_WRITE_BYTES} 字节")
    if target.exists() and target.is_dir():
        raise ToolError(f"目标路径是目录，无法写入文件：{raw.strip()}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return f"已写入文件：{raw.strip()}（{len(content)} 字符）"


_TOOLS: dict[str, dict] = {
    "ReadFile": {
        "name": "ReadFile",
        "description": "读取本地根目录内的文本文件内容。path 为相对根目录的文件路径，例如 workspace/notes.md。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "要读取的文件路径，相对于允许读取的根目录"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "handler": _read_file,
    },
    "WriteFile": {
        "name": "WriteFile",
        "description": "向本地根目录内写入文本文件（不存在则创建，存在则覆盖，自动创建父目录）。path 为相对根目录的文件路径，例如 workspace/result.md。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "要写入的文件路径，相对于允许写入的根目录"},
                "content": {"type": "string", "description": "要写入的完整文本内容"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        "handler": _write_file,
    },
    "get_current_time": {
        "name": "get_current_time",
        "description": "返回当前日期与时间（ISO 8601）。可传 timezone，如 Asia/Shanghai。",
        "parameters": {
            "type": "object",
            "properties": {
                "timezone": {"type": "string", "description": "可选，IANA 时区名；缺省使用服务器本地时间"},
            },
            "additionalProperties": False,
        },
        "handler": _get_current_time,
    },
    "calculator": {
        "name": "calculator",
        "description": "计算只包含数字与 + - * / % ** ( ) 的算术表达式，返回计算结果。",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "算术表达式，例如 (3+5)*2"},
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
        "handler": _calculator,
    },
    "count_text": {
        "name": "count_text",
        "description": "统计一段文本的字符数、非空白字符数与行数，返回 JSON。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "需要统计的文本"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "handler": _count_text,
    },
}


def tool_names() -> list[str]:
    return list(_TOOLS)


def describe_tools() -> list[dict]:
    """供前端展示的工具元数据列表。"""
    return [
        {"name": spec["name"], "description": spec["description"], "parameters": spec["parameters"]}
        for spec in _TOOLS.values()
    ]


def openai_tools(names: list[str]) -> list[dict]:
    """把工具名称列表转为 OpenAI 兼容的 tools 参数，未知名称抛出 KeyError。"""
    result = []
    for name in names:
        spec = _TOOLS.get(name)
        if spec is None:
            raise KeyError(name)
        result.append({
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        })
    return result


def execute(name: str, arguments) -> str:
    """执行工具并返回文本结果；失败抛出 ToolError（由调用方回喂给模型）。"""
    spec = _TOOLS.get(name)
    if spec is None:
        raise ToolError(f"工具不存在：{name}")
    if isinstance(arguments, str):
        raw = arguments.strip()
        if not raw:
            args = {}
        else:
            try:
                args = json.loads(raw)
            except ValueError as exc:
                raise ToolError(f"参数不是合法 JSON：{exc}") from exc
    elif isinstance(arguments, dict):
        args = arguments
    else:
        raise ToolError("工具参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise ToolError("工具参数必须是 JSON 对象")
    try:
        result = spec["handler"](args)
    except ToolError:
        raise
    except ZeroDivisionError as exc:
        raise ToolError("除数不能为 0") from exc
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"工具执行异常：{exc}") from exc
    text = str(result)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n…（结果已截断，共 {len(text)} 字符）"
    return text
