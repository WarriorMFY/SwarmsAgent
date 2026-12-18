#!/usr/bin/env python3
"""提示词工程工作台后端：以单个 JSON 文件为唯一数据源，仅使用标准库。"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import mimetypes
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
WEB_DIR = PROJECT_DIR / "Html"
DEFAULT_DATA_FILE = PROJECT_DIR / "Data" / "data.json"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
import tools as tool_registry  # noqa: E402

MODEL_TEST_URL = os.environ.get(
    "WF_MODEL_TEST_URL", "https://api.deepseek.com/chat/completions"
)
MODEL_TEST_PROMPT = "请只回复两个字：通过"
MODEL_TEST_TIMEOUT = float(os.environ.get("WF_MODEL_TEST_TIMEOUT", "30"))
MODEL_RUN_TIMEOUT = float(os.environ.get("WF_MODEL_RUN_TIMEOUT", "120"))
MODEL_RUN_MAX_TOKENS = int(os.environ.get("WF_MODEL_RUN_MAX_TOKENS", "8192"))
RETRY_BASE_DELAY = float(os.environ.get("WF_RETRY_DELAY", "0.5"))
MAX_NODE_RETRIES = 5
DEFAULT_TASK_MAX_TOKENS = 10000
DEFAULT_TOOL_MAX_ROUNDS = 8
MAX_NODE_LOOP = 20
BRANCH_RULE_TYPES = ("keyword", "regex", "default")
MAX_BRANCH_PATTERN = 200
PARALLEL_NODE_WORKERS = int(os.environ.get("WF_PARALLEL_WORKERS", "8"))
TEST_TOKEN_TTL = 600

PROBE_TOOL_NAME = "function_call_probe"
PROBE_TOOL_DEFINITION = {
    "type": "function",
    "function": {
        "name": PROBE_TOOL_NAME,
        "description": "连通性探测工具：用于确认模型是否支持 function calling，无副作用。",
        "parameters": {
            "type": "object",
            "properties": {"echo": {"type": "string", "description": "任意短字符串"}},
            "additionalProperties": False,
        },
    },
}
PROBE_PROMPT = "这是一次工具调用能力探测，请立即调用 function_call_probe 工具，参数 echo 传 \"ok\"。"

FIELDS = ("prompts", "models", "members", "workflow")

USER_INPUT = "UserInput"
SHOW_USER = "ShowUser"

BUILTIN_TEMPLATES = [
    {
        "id": "builtin-pipeline", "name": "顺序流水线", "builtin": True,
        "description": "3 个节点串联：用户输入 → 节点1 → 节点2 → 节点3 → 展示给用户；成员按现有成员顺序自动分配。",
        "workflow": [
            {"id": "node-1", "from": ["UserInput"], "to": ["node-2"]},
            {"id": "node-2", "from": ["node-1"], "to": ["node-3"]},
            {"id": "node-3", "from": ["node-2"], "to": ["ShowUser"]},
        ],
    },
    {
        "id": "builtin-fanout", "name": "并行分支与汇总", "builtin": True,
        "description": "1 个分流节点并行执行两个分支后汇总到第 4 个节点并输出。",
        "workflow": [
            {"id": "node-1", "from": ["UserInput"], "to": ["node-2", "node-3"]},
            {"id": "node-2", "from": ["node-1"], "to": ["node-4"]},
            {"id": "node-3", "from": ["node-1"], "to": ["node-4"]},
            {"id": "node-4", "from": ["node-2", "node-3"], "to": ["ShowUser"],
             "labelSources": True, "label": "汇总"},
        ],
    },
    {
        "id": "builtin-branch", "name": "条件分支与默认分支", "builtin": True,
        "description": "上游节点按关键词「通过|OK」路由到分支一，否则走默认分支二，再汇聚输出。",
        "workflow": [
            {"id": "node-1", "from": ["UserInput"], "to": ["node-2", "node-3"], "label": "路由",
             "branchRules": [
                 {"to": "node-2", "type": "keyword", "pattern": "通过|OK"},
                 {"to": "node-3", "type": "default", "pattern": ""},
             ]},
            {"id": "node-2", "from": ["node-1"], "to": ["node-4"], "label": "通过分支"},
            {"id": "node-3", "from": ["node-1"], "to": ["node-4"], "label": "默认分支"},
            {"id": "node-4", "from": ["node-2", "node-3"], "to": ["ShowUser"],
             "labelSources": True, "label": "汇总"},
        ],
    },
    {
        "id": "builtin-loop", "name": "固定次数循环", "builtin": True,
        "description": "第 1 个节点循环 3 次迭代后交给第 2 个节点输出，适合打磨/润色场景。",
        "workflow": [
            {"id": "node-1", "from": ["UserInput"], "to": ["node-2"],
             "loopCount": 3, "label": "迭代打磨"},
            {"id": "node-2", "from": ["node-1"], "to": ["ShowUser"], "label": "最终输出"},
        ],
    },
]


def _now_iso() -> str:
    """带本地时区的 ISO 8601 时间戳（毫秒精度）。"""
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def _migrate_workflow(items: list) -> list:
    """兼容旧版连线结构 {id, from: role, to: role}，转换为节点对象。"""
    if not items or all(isinstance(item, dict) and "memberId" in item for item in items):
        return items
    roles: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        for role in (item.get("from"), item.get("to")):
            if isinstance(role, str) and role and role not in roles:
                roles.append(role)
    nodes = []
    for index, role in enumerate(roles):
        nodes.append({
            "id": f"node-{index + 1}",
            "memberId": role,
            "nodePromptIds": [],
            "from": USER_INPUT if index == 0 else f"node-{index}",
            "to": SHOW_USER if index == len(roles) - 1 else f"node-{index + 2}",
        })
    return nodes


def _normalize_node_prompts(items: list) -> bool:
    """将旧版 nodePromptId（字符串）字段迁移为 nodePromptIds（列表）。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        if "nodePromptId" in item:
            legacy = item.pop("nodePromptId")
            if not isinstance(item.get("nodePromptIds"), list):
                if isinstance(legacy, str) and legacy:
                    item["nodePromptIds"] = [legacy]
                elif isinstance(legacy, list):
                    item["nodePromptIds"] = [
                        pid for pid in legacy if isinstance(pid, str) and pid
                    ]
                else:
                    item["nodePromptIds"] = []
            changed = True
        elif not isinstance(item.get("nodePromptIds"), list):
            item["nodePromptIds"] = []
            changed = True
    return changed


def _normalize_node_budget(items: list) -> bool:
    """为缺少任务最大token预算的节点写入默认值。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        budget = item.get("taskMaxTokens")
        if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
            item["taskMaxTokens"] = DEFAULT_TASK_MAX_TOKENS
            changed = True
    return changed


def _normalize_branch_rules(raw, to_ids: list[str] | None = None) -> list[dict]:
    """归一化条件分支规则：过滤非法项，保留声明顺序；to_ids 限定合法下游目标。"""
    if not isinstance(raw, list):
        return []
    allowed = None
    if to_ids is not None:
        allowed = {t for t in to_ids if isinstance(t, str) and t not in (SHOW_USER, USER_INPUT)}
    rules: list[dict] = []
    seen_targets: set[str] = set()
    has_default = False
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        target = entry.get("to")
        rtype = entry.get("type")
        pattern = entry.get("pattern", "")
        if not isinstance(target, str) or not target or target in seen_targets:
            continue
        if allowed is not None and target not in allowed:
            continue
        if rtype not in BRANCH_RULE_TYPES or not isinstance(pattern, str):
            continue
        pattern = pattern.strip()
        if rtype == "default":
            if has_default or pattern:
                continue
            has_default = True
        else:
            if not pattern or len(pattern) > MAX_BRANCH_PATTERN:
                continue
            if rtype == "regex":
                try:
                    re.compile(pattern)
                except re.error:
                    continue
            elif not any(term.strip() for term in pattern.split("|")):
                continue
        rules.append({"to": target, "type": rtype, "pattern": pattern})
        seen_targets.add(target)
    return rules


def _normalize_node_tools(items: list) -> bool:
    """为缺少工具字段的节点写入默认值：toolNames=[]，toolMaxRounds=8。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        if not isinstance(item.get("toolNames"), list):
            item["toolNames"] = []
            changed = True
        rounds = item.get("toolMaxRounds")
        if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds <= 0:
            item["toolMaxRounds"] = DEFAULT_TOOL_MAX_ROUNDS
            changed = True
        retries = item.get("maxRetries")
        if (not isinstance(retries, int) or isinstance(retries, bool)
                or retries < 0 or retries > MAX_NODE_RETRIES):
            item["maxRetries"] = 0
            changed = True
        if not isinstance(item.get("labelSources"), bool):
            item["labelSources"] = False
            changed = True
        if not isinstance(item.get("label"), str):
            item["label"] = ""
            changed = True
        loop_count = item.get("loopCount")
        if (not isinstance(loop_count, int) or isinstance(loop_count, bool)
                or loop_count < 1 or loop_count > MAX_NODE_LOOP):
            item["loopCount"] = 1
            changed = True
        to_ids = item.get("to") if isinstance(item.get("to"), list) else []
        raw_rules = item.get("branchRules")
        normalized_rules = _normalize_branch_rules(raw_rules, to_ids)
        if normalized_rules != raw_rules:
            item["branchRules"] = normalized_rules
            changed = True
    return changed


def _coerce_links(value) -> list[str]:
    """把旧版单值连接（null/字符串）或列表归一化为去重后的字符串列表。"""
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        result: list[str] = []
        for item in value:
            if isinstance(item, str) and item and item not in result:
                result.append(item)
        return result
    return []


def _normalize_node_links(items: list) -> bool:
    """把节点 from/to 统一为列表：[] 表示不连接 UserInput/ShowUser，兼容旧版单值。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in ("from", "to"):
            if key not in item:
                item[key] = []
                changed = True
                continue
            normalized = _coerce_links(item[key])
            if normalized != item[key]:
                item[key] = normalized
                changed = True
    return changed


def _workflow_edges(nodes: list[dict]) -> list[tuple[str, str]]:
    """汇总节点间有向边（兼容单边只声明 from 或 to 一侧），去重并保持声明顺序。"""
    id_set = {n.get("id") for n in nodes}
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(src: str, dst: str) -> None:
        if src in id_set and dst in id_set and src != dst and (src, dst) not in seen:
            seen.add((src, dst))
            edges.append((src, dst))

    for node in nodes:
        nid = node.get("id")
        for frm in node.get("from") or []:
            if isinstance(frm, str):
                add(frm, nid)
        for to in node.get("to") or []:
            if isinstance(to, str):
                add(nid, to)
    return edges


def _symmetrize_node_links(items: list) -> bool:
    """把单边声明的节点连接补全为双向对称，保持旧数据可用。"""
    id_set = {n.get("id") for n in items if isinstance(n, dict)}
    node_map = {n.get("id"): n for n in items if isinstance(n, dict)}
    changed = False
    for node in items:
        if not isinstance(node, dict):
            continue
        nid = node.get("id")
        for src in list(node.get("from") or []):
            if src not in id_set or src == nid:
                continue
            src_to = node_map[src].get("to")
            if not isinstance(src_to, list):
                src_to = []
                node_map[src]["to"] = src_to
            if nid not in src_to:
                src_to.append(nid)
                changed = True
        for dst in list(node.get("to") or []):
            if dst not in id_set or dst == nid:
                continue
            dst_from = node_map[dst].get("from")
            if not isinstance(dst_from, list):
                dst_from = []
                node_map[dst]["from"] = dst_from
            if nid not in dst_from:
                dst_from.append(nid)
                changed = True
    return changed


def _node_fingerprint(node: dict, prompt_map: dict, member_map: dict) -> str:
    """节点配置与上游连接的指纹：续跑时用于判断旧输出快照是否仍然有效。"""
    role = node.get("memberId") or ""
    member = member_map.get(role) or {}
    prompts = [prompt_map.get(pid, "") for pid in (member.get("rolePrompts") or [])]
    prompts.extend(prompt_map.get(pid, "") for pid in (node.get("nodePromptIds") or []))
    payload = {
        "memberId": role,
        "modelId": member.get("modelId") or "",
        "prompts": prompts,
        "taskMaxTokens": node.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS),
        "toolNames": list(node.get("toolNames") or []),
        "toolMaxRounds": node.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS),
        "labelSources": bool(node.get("labelSources")),
        "maxRetries": int(node.get("maxRetries") or 0),
        "loopCount": int(node.get("loopCount") or 1),
        "branchRules": list(node.get("branchRules") or []),
        "from": sorted(node.get("from") or []),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _prepare_node_messages(
    item: dict, user_input: str, outputs: dict, node_map: dict
) -> tuple[list[dict], str]:
    """按节点配置组装模型消息：拼接用户输入与上游输出（可选来源标注）。"""
    input_parts = []
    label = item["labelSources"]
    if item["useUserInput"] and user_input:
        input_parts.append(f"【用户输入】\n{user_input}" if label else user_input)
    for src in item["sources"]:
        if src not in outputs:
            continue
        if label:
            src_member = (node_map.get(src) or {}).get("memberId") or ""
            prefix = f"【来源：{src}" + (f" · {src_member}" if src_member else "") + "】"
            input_parts.append(f"{prefix}\n{outputs[src]}")
        else:
            input_parts.append(outputs[src])
    node_input = "\n\n".join(input_parts)
    messages = []
    if item["system"]:
        messages.append({"role": "system", "content": item["system"]})
    if node_input:
        messages.append({"role": "user", "content": node_input})
    if not messages:
        messages.append({"role": "user", "content": ""})
    input_prompt = "\n\n".join(p for p in (item["system"], node_input) if p)
    return messages, input_prompt


def _select_branch_targets(item: dict, output: str, child_ids) -> set[str]:
    """根据节点条件分支规则评估输出文本，返回命中的直接下游节点 ID 集合。"""
    children = set(child_ids)
    rules = item.get("branchRules") or []
    if not rules:
        return children
    text = output or ""
    text_lower = text.lower()
    default_target = None
    for rule in rules:
        target = rule.get("to")
        if target not in children:
            continue
        rtype = rule.get("type")
        if rtype == "default":
            if default_target is None:
                default_target = target
            continue
        pattern = rule.get("pattern") or ""
        if not pattern:
            continue
        if rtype == "keyword":
            terms = [term.strip().lower() for term in pattern.split("|") if term.strip()]
            if any(term in text_lower for term in terms):
                return {target}
        elif rtype == "regex":
            try:
                if re.search(pattern, text, re.MULTILINE):
                    return {target}
            except re.error:
                continue
    if default_target is not None:
        return {default_target}
    return set()


def _normalize_models(items: list) -> bool:
    """为缺少 function calling 能力标记的模型补默认值 False。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        if not isinstance(item.get("supportsFunctionCall"), bool):
            item["supportsFunctionCall"] = False
            changed = True
    return changed


def credential_fingerprint(name: str, key: str) -> str:
    return hashlib.sha256(f"{name}\0{key}".encode("utf-8")).hexdigest()


def _chat(
    model_name: str,
    api_key: str,
    messages: list,
    *,
    timeout: float,
    max_tokens: int,
    temperature: float = 0.0,
    timeout_label: str = "连通测试",
    empty_reply_message: str = "模型未返回有效回复，连通测试未通过",
    tools: list | None = None,
    tool_choice=None,
) -> dict:
    """向模型发送一次真实对话请求，返回回复内容与 tool_calls；失败抛出 ApiError。"""
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
    request = urllib.request.Request(
        MODEL_TEST_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "PromptAtelier/1.0",
        },
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = _provider_error_detail(exc)
        hints = {
            400: "请求参数有误",
            401: "API 密钥无效或已过期",
            402: "账户余额不足",
            403: "无权访问该模型",
            404: "模型不存在或接口地址有误",
            429: "请求过于频繁，请稍后重试",
        }
        hint = hints.get(exc.code, "模型服务返回错误" if exc.code < 500 else "模型服务暂时不可用")
        message = f"{hint} (HTTP {exc.code})"
        if detail:
            message += f"：{detail}"
        raise ApiError(502, message)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            raise ApiError(502, f"{timeout_label}超时（{timeout:g}s），请检查网络或接口地址")
        raise ApiError(502, f"无法连接到模型服务：{reason}")
    latency_ms = int((time.monotonic() - started) * 1000)
    try:
        data = json.loads(raw)
        choice = data["choices"][0]
        message = choice["message"]
        raw_content = message.get("content")
        content = "" if raw_content is None else str(raw_content)
        reply = content.strip()
        tool_calls = message.get("tool_calls") or []
        if not isinstance(tool_calls, list):
            tool_calls = []
        finish_reason = choice.get("finish_reason")
        raw_reasoning = message.get("reasoning_content")
        if raw_reasoning is None:
            raw_reasoning = message.get("reasoning")
        reasoning = "" if raw_reasoning is None else str(raw_reasoning)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ApiError(502, "模型服务返回格式异常，无法解析回复")
    if not reply and not tool_calls:
        if finish_reason == "length":
            raise ApiError(
                502,
                f"{empty_reply_message}：已达到最大输出 token（max_tokens={max_tokens}），"
                "模型可能把额度耗在推理过程中，请调大 token 预算",
            )
        raise ApiError(502, empty_reply_message)
    return {
        "reply": reply,
        "content": content,
        "reasoning": reasoning,
        "message": message,
        "toolCalls": tool_calls,
        "latencyMs": latency_ms,
        "model": data.get("model") or model_name,
        "finishReason": finish_reason,
    }


def chat_completion(model_name: str, api_key: str) -> dict:
    """连通测试：发送固定提示词并校验模型回复。"""
    return _chat(
        model_name,
        api_key,
        [{"role": "user", "content": MODEL_TEST_PROMPT}],
        timeout=MODEL_TEST_TIMEOUT,
        max_tokens=512,
    )


def chat_run(
    model_name: str,
    api_key: str,
    messages: list,
    max_tokens: int = MODEL_RUN_MAX_TOKENS,
    tools: list | None = None,
) -> dict:
    """工作流节点执行：发送对话消息并返回模型回复（可带工具定义）。"""
    return _chat(
        model_name,
        api_key,
        messages,
        timeout=MODEL_RUN_TIMEOUT,
        max_tokens=max_tokens,
        temperature=0.7,
        timeout_label="模型请求",
        empty_reply_message="模型未返回有效回复",
        tools=tools,
    )


def probe_function_calling(model_name: str, api_key: str) -> bool:
    """探测模型是否支持 function calling：请求失败或未返回探测工具调用均判定为不支持。"""
    try:
        result = _chat(
            model_name,
            api_key,
            [{"role": "user", "content": PROBE_PROMPT}],
            timeout=MODEL_TEST_TIMEOUT,
            max_tokens=1024,
            temperature=0.0,
            timeout_label="工具调用探测",
            tools=[PROBE_TOOL_DEFINITION],
            tool_choice={"type": "function", "function": {"name": PROBE_TOOL_NAME}},
        )
    except ApiError:
        return False
    for call in result["toolCalls"]:
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict) and fn.get("name") == PROBE_TOOL_NAME:
            return True
    return False


def _provider_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict):
            text = err.get("message") or err.get("code") or ""
        else:
            text = str(err or parsed.get("message") or "")
        return str(text).strip()[:200]
    except Exception:  # noqa: BLE001
        return ""


def empty_state() -> dict:
    return {field: [] for field in FIELDS}


def prompt_id(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def clean_text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"{field}不能为空")
    return value.strip()


class Store:
    def __init__(self, path: Path, log_path: Path | None = None):
        self.path = Path(path)
        self.log_path = Path(log_path) if log_path else self.path.parent / "log.json"
        self.templates_path = self.path.parent / "templates.json"
        self.versions_path = self.path.parent / "versions.json"
        self.lock = threading.RLock()
        self._test_tokens: dict[str, dict] = {}
        self._run_cancels: dict[str, threading.Event] = {}
        self.data = self._load()
        self.runs: list[dict] = self._load_runs()
        self.templates: list[dict] = self._load_store_list(self.templates_path, "templates")
        self.versions: list[dict] = self._load_store_list(self.versions_path, "versions")

    # ---------- connectivity test tokens ----------
    def _prune_tokens(self) -> None:
        now = time.time()
        for token in [t for t, info in self._test_tokens.items() if info["expires"] < now]:
            self._test_tokens.pop(token, None)

    def issue_test_token(self, name: str, key: str, supports_function_call: bool = False) -> str:
        with self.lock:
            self._prune_tokens()
            token = secrets.token_urlsafe(24)
            self._test_tokens[token] = {
                "fingerprint": credential_fingerprint(name, key),
                "expires": time.time() + TEST_TOKEN_TTL,
                "supportsFunctionCall": bool(supports_function_call),
            }
            return token

    def _verify_test_token(self, token, name: str, key: str) -> str:
        self._prune_tokens()
        if not isinstance(token, str) or token not in self._test_tokens:
            raise ApiError(400, "请先完成「进行对话-回复」连通测试并通过")
        if self._test_tokens[token]["fingerprint"] != credential_fingerprint(name, key):
            raise ApiError(400, "模型名称或密钥已变更，请重新进行连通测试")
        return token

    def test_model(self, payload: dict) -> dict:
        name = clean_text(payload.get("name"), "模型名称")
        key = clean_text(payload.get("key"), "API 密钥")
        result = chat_completion(name, key)
        supports_function_call = probe_function_calling(name, key)
        token = self.issue_test_token(name, key, supports_function_call)
        return {
            "ok": True,
            "prompt": MODEL_TEST_PROMPT,
            "reply": result["reply"],
            "latencyMs": result["latencyMs"],
            "supportsFunctionCall": supports_function_call,
            "testToken": token,
        }

    # ---------- persistence ----------
    def _load(self) -> dict:
        if not self.path.exists() or self.path.stat().st_size == 0:
            data = empty_state()
            self._write(data)
            return data
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"数据文件不是合法 JSON：{self.path} ({exc})") from exc
        if not isinstance(raw, dict):
            raise RuntimeError(f"数据文件顶层必须是对象：{self.path}")
        data = {}
        for field in FIELDS:
            value = raw.get(field, [])
            if value is None:
                value = []
            if not isinstance(value, list):
                raise RuntimeError(f"数据文件字段 {field} 必须是列表：{self.path}")
            data[field] = value
        migrated = _migrate_workflow(data["workflow"])
        changed = migrated is not data["workflow"]
        if changed:
            data["workflow"] = migrated
        if _normalize_node_prompts(data["workflow"]):
            changed = True
        if _normalize_node_links(data["workflow"]):
            changed = True
        if _symmetrize_node_links(data["workflow"]):
            changed = True
        if _normalize_node_budget(data["workflow"]):
            changed = True
        if _normalize_node_tools(data["workflow"]):
            changed = True
        if _normalize_models(data["models"]):
            changed = True
        if changed:
            self._write(data)
        return data

    def _load_runs(self) -> list[dict]:
        """加载运行记录（runs 列表）；旧版按节点归档的日志直接丢弃重建。"""
        if not self.log_path.exists() or self.log_path.stat().st_size == 0:
            runs: list[dict] = []
            self._atomic_write(self.log_path, {"runs": runs})
            return runs
        try:
            raw = json.loads(self.log_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"日志文件不是合法 JSON：{self.log_path} ({exc})") from exc
        if isinstance(raw, dict) and isinstance(raw.get("runs"), list):
            runs = [run for run in raw["runs"] if isinstance(run, dict)]
            if self._settle_interrupted_runs(runs):
                self._atomic_write(self.log_path, {"runs": runs})
            return runs
        runs = []
        self._atomic_write(self.log_path, {"runs": runs})
        return runs

    @staticmethod
    def _settle_interrupted_runs(runs: list[dict]) -> bool:
        """服务重启后遗留的 running 记录已不可能继续，标记为失败并补结束时间。"""
        changed = False
        for run in runs:
            if run.get("status") != "running":
                continue
            run["status"] = "failed"
            if not run.get("error"):
                run["error"] = "运行中断（服务重启或进程退出）"
            if not run.get("endedAt"):
                events = run.get("events") or []
                last = events[-1] if events and isinstance(events[-1], dict) else {}
                run["endedAt"] = last.get("at") or run.get("startedAt") or _now_iso()
            changed = True
        return changed

    def _atomic_write(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            # Windows 下目标文件可能被杀毒/编辑器/读取者短暂占用，os.replace 会报 PermissionError，退避重试
            for attempt in range(10):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _write(self, data: dict) -> None:
        self._atomic_write(self.path, data)

    def _write_runs(self) -> None:
        self._atomic_write(self.log_path, {"runs": self.runs})

    def _save_runs(self) -> None:
        """落盘运行记录；瞬时写盘失败只告警不中断运行，内存记录完整，下次写入时补落盘。"""
        try:
            self._write_runs()
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 写入运行记录失败（下次写入时重试）：{exc}", flush=True)

    def _commit(self) -> dict:
        self._write(self.data)
        return copy.deepcopy(self.data)

    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.data)

    def runs_snapshot(self) -> dict:
        with self.lock:
            return {"runs": copy.deepcopy(self.runs)}

    # ---------- templates / versions / import-export ----------
    @staticmethod
    def _load_store_list(path: Path, key: str) -> list[dict]:
        if not path.exists() or path.stat().st_size == 0:
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        items = raw.get(key) if isinstance(raw, dict) else None
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def _save_templates(self) -> None:
        self._atomic_write(self.templates_path, {"templates": self.templates})

    def _save_versions(self) -> None:
        self._atomic_write(self.versions_path, {"versions": self.versions})

    @staticmethod
    def _version_summary(version: dict) -> dict:
        return {
            "id": version.get("id"),
            "name": version.get("name"),
            "createdAt": version.get("createdAt"),
            "auto": bool(version.get("auto")),
            "nodeCount": version.get("nodeCount", len(version.get("workflow") or [])),
        }

    def _versions_payload(self) -> dict:
        return {"versions": [self._version_summary(v) for v in reversed(self.versions)]}

    def _templates_payload(self) -> dict:
        items = []
        for tpl in BUILTIN_TEMPLATES:
            items.append({
                "id": tpl["id"], "name": tpl["name"],
                "description": tpl.get("description", ""), "builtin": True,
                "createdAt": "", "nodeCount": len(tpl.get("workflow") or []),
            })
        for tpl in self.templates:
            items.append({
                "id": tpl.get("id"), "name": tpl.get("name"),
                "description": tpl.get("description", ""), "builtin": False,
                "createdAt": tpl.get("createdAt", ""),
                "nodeCount": len(tpl.get("workflow") or []),
            })
        return {"templates": items}

    def _find_template(self, tid: str):
        for tpl in BUILTIN_TEMPLATES:
            if tpl.get("id") == tid:
                return tpl
        for tpl in self.templates:
            if tpl.get("id") == tid:
                return tpl
        return None

    def _make_version(self, *, name: str, auto: bool = False) -> dict:
        version = {
            "id": f"ver-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
                  f"{secrets.token_hex(2)}",
            "name": name,
            "createdAt": _now_iso(),
            "auto": bool(auto),
            "nodeCount": len(self.data["workflow"]),
            "workflow": copy.deepcopy(self.data["workflow"]),
        }
        self.versions.append(version)
        if len(self.versions) > 30:
            self.versions = self.versions[-30:]
        self._save_versions()
        return version

    def _validate_replacement_nodes(self, raw_nodes, *, source_label: str = "工作流") -> list[dict]:
        """校验并重编号一批节点（模板套用 / 导入 / 回滚共用），需在持有锁时调用。"""
        if not isinstance(raw_nodes, list) or not raw_nodes:
            raise ApiError(400, f"{source_label}中尚无节点")
        if len(raw_nodes) > 200:
            raise ApiError(400, f"{source_label}的节点数量不能超过 200 个")
        id_map: dict[str, str] = {}
        old_ids: list[str] = []
        for idx, item in enumerate(raw_nodes):
            if not isinstance(item, dict):
                raise ApiError(400, f"{source_label}的第 {idx + 1} 个节点必须是对象")
            old_id = item.get("id")
            if not isinstance(old_id, str) or not old_id:
                old_id = f"item-{idx}"
            if old_id in id_map:
                raise ApiError(400, f"{source_label}中存在重复节点 ID：{old_id}")
            id_map[old_id] = f"node-{idx + 1}"
            old_ids.append(old_id)
        existing_prompt_ids = {p.get("id") for p in self.data["prompts"]}
        member_roles = {m.get("role") for m in self.data["members"]}
        remapped: list[dict] = []
        for idx, item in enumerate(raw_nodes):
            old_id = old_ids[idx]
            role = item.get("memberId")
            if not isinstance(role, str) or role not in member_roles:
                raise ApiError(400, f"节点「{old_id}」引用的成员「{role}」不存在")

            def remap_refs(value, *, allow_user: bool, allow_show: bool, key: str) -> list[str]:
                if value not in (None, "") and not isinstance(value, (str, list)):
                    raise ApiError(400, f"节点「{old_id}」的 {key} 必须是字符串或列表")
                mapped: list[str] = []
                for ref in _coerce_links(value):
                    if ref == USER_INPUT:
                        if not allow_user:
                            raise ApiError(400, f"节点「{old_id}」的 {key} 不能包含 UserInput")
                        new_ref = USER_INPUT
                    elif ref == SHOW_USER:
                        if not allow_show:
                            raise ApiError(400, f"节点「{old_id}」的 {key} 不能包含 ShowUser")
                        new_ref = SHOW_USER
                    elif ref in id_map:
                        new_ref = id_map[ref]
                    else:
                        raise ApiError(400, f"节点「{old_id}」引用了不存在的节点「{ref}」")
                    if new_ref == id_map[old_id]:
                        raise ApiError(400, "节点不能引用自身")
                    if new_ref not in mapped:
                        mapped.append(new_ref)
                return mapped

            from_ids = remap_refs(item.get("from"), allow_user=True, allow_show=False, key="from")
            to_ids = remap_refs(item.get("to"), allow_user=False, allow_show=True, key="to")
            rules: list[dict] = []
            raw_rules = item.get("branchRules")
            if isinstance(raw_rules, list):
                for rule in raw_rules:
                    if not isinstance(rule, dict):
                        continue
                    new_target = id_map.get(rule.get("to"))
                    if new_target is None or new_target not in to_ids:
                        continue
                    rules.append({
                        "to": new_target,
                        "type": rule.get("type"),
                        "pattern": rule.get("pattern", ""),
                    })
            prompt_ids = [
                pid for pid in (item.get("nodePromptIds") or [])
                if isinstance(pid, str) and pid in existing_prompt_ids
            ]
            remapped.append({
                "id": id_map[old_id],
                "memberId": role,
                "nodePromptIds": prompt_ids,
                "taskMaxTokens": item.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS),
                "toolNames": item.get("toolNames", []),
                "toolMaxRounds": item.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS),
                "labelSources": item.get("labelSources", False),
                "label": item.get("label", ""),
                "maxRetries": item.get("maxRetries", 0),
                "loopCount": item.get("loopCount", 1),
                "branchRules": rules,
                "from": from_ids,
                "to": to_ids,
            })
        old_workflow = self.data["workflow"]
        try:
            self.data["workflow"] = remapped
            validated: list[dict] = []
            for node in remapped:
                fields = self._validate_node(node, existing=node)
                validated.append({"id": node["id"], **fields})
            _symmetrize_node_links(validated)
            return validated
        finally:
            self.data["workflow"] = old_workflow

    def templates_snapshot(self) -> dict:
        with self.lock:
            return self._templates_payload()

    def save_template(self, payload: dict) -> dict:
        name = clean_text(payload.get("name"), "模板名称")
        if len(name) > 40:
            raise ApiError(400, "模板名称不能超过 40 个字符")
        description = payload.get("description", "")
        if description is None:
            description = ""
        if not isinstance(description, str):
            raise ApiError(400, "模板说明必须是文本")
        description = description.strip()
        if len(description) > 200:
            raise ApiError(400, "模板说明不能超过 200 个字符")
        with self.lock:
            if not self.data["workflow"]:
                raise ApiError(400, "工作流中尚无节点，无法保存模板")
            if any(t.get("name") == name for t in self.templates):
                raise ApiError(409, f"模板「{name}」已存在")
            tpl = {
                "id": f"tpl-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
                      f"{secrets.token_hex(2)}",
                "name": name,
                "description": description,
                "createdAt": _now_iso(),
                "workflow": copy.deepcopy(self.data["workflow"]),
            }
            self.templates.append(tpl)
            self._save_templates()
            result = self._templates_payload()
            result["created"] = {
                "id": tpl["id"], "name": tpl["name"], "description": tpl["description"],
                "builtin": False, "createdAt": tpl["createdAt"],
                "nodeCount": len(tpl["workflow"]),
            }
            return result

    def delete_template(self, tid: str) -> dict:
        if any(tpl.get("id") == tid for tpl in BUILTIN_TEMPLATES):
            raise ApiError(403, "内置模板不可删除")
        with self.lock:
            before = len(self.templates)
            self.templates = [t for t in self.templates if t.get("id") != tid]
            if len(self.templates) == before:
                raise ApiError(404, "模板不存在")
            self._save_templates()
            return self._templates_payload()

    def apply_template(self, tid: str) -> dict:
        with self.lock:
            tpl = self._find_template(tid)
            if tpl is None:
                raise ApiError(404, "模板不存在")
            raw_nodes = copy.deepcopy(tpl.get("workflow") or [])
            if tpl.get("builtin"):
                members = self.data["members"]
                if not members:
                    raise ApiError(400, "请先创建至少一个成员，再套用内置模板")
                for idx, node in enumerate(raw_nodes):
                    node["memberId"] = members[idx % len(members)]["role"]
            validated = self._validate_replacement_nodes(raw_nodes, source_label="模板")
            if self.data["workflow"]:
                self._make_version(name=f"套用模板前 · {tpl.get('name', '')}", auto=True)
            self.data["workflow"] = validated
            return self._commit()

    def versions_snapshot(self) -> dict:
        with self.lock:
            return self._versions_payload()

    def create_version(self, payload: dict) -> dict:
        raw_name = payload.get("name", "")
        if raw_name is None:
            raw_name = ""
        if not isinstance(raw_name, str):
            raise ApiError(400, "快照名称必须是文本")
        name = raw_name.strip()
        if len(name) > 40:
            raise ApiError(400, "快照名称不能超过 40 个字符")
        with self.lock:
            if not self.data["workflow"]:
                raise ApiError(400, "工作流中尚无节点，无法创建版本快照")
            if not name:
                name = f"快照 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            version = self._make_version(name=name)
            result = self._versions_payload()
            result["created"] = self._version_summary(version)
            return result

    def rollback_version(self, vid: str) -> dict:
        with self.lock:
            version = next((v for v in self.versions if v.get("id") == vid), None)
            if version is None:
                raise ApiError(404, "版本快照不存在")
            validated = self._validate_replacement_nodes(
                version.get("workflow") or [], source_label="版本快照"
            )
            if self.data["workflow"]:
                self._make_version(name="回滚前自动快照", auto=True)
            self.data["workflow"] = validated
            return self._commit()

    def delete_version(self, vid: str) -> dict:
        with self.lock:
            before = len(self.versions)
            self.versions = [v for v in self.versions if v.get("id") != vid]
            if len(self.versions) == before:
                raise ApiError(404, "版本快照不存在")
            self._save_versions()
            return self._versions_payload()

    def export_workflow(self) -> dict:
        with self.lock:
            return {
                "format": "workflow-agents.workflow",
                "version": 1,
                "exportedAt": _now_iso(),
                "nodeCount": len(self.data["workflow"]),
                "workflow": copy.deepcopy(self.data["workflow"]),
            }

    def import_workflow(self, payload: dict) -> dict:
        raw = payload.get("workflow", payload.get("nodes")) if isinstance(payload, dict) else payload
        if not isinstance(raw, list) or not raw:
            raise ApiError(400, "导入内容必须是包含 workflow 节点列表的 JSON 对象")
        with self.lock:
            validated = self._validate_replacement_nodes(raw, source_label="导入流程")
            if self.data["workflow"]:
                self._make_version(name="导入流程前自动快照", auto=True)
            self.data["workflow"] = validated
            return self._commit()

    def import_node(self, payload: dict) -> dict:
        raw = payload.get("node") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            raise ApiError(400, "导入内容必须是包含 node 对象的 JSON")
        with self.lock:
            raw_prompt_ids = raw.get("nodePromptIds")
            if not isinstance(raw_prompt_ids, list):
                raw_prompt_ids = []
            node_payload = {
                "memberId": raw.get("memberId"),
                "nodePromptIds": [
                    pid for pid in raw_prompt_ids
                    if isinstance(pid, str) and self._find_prompt(pid) is not None
                ],
                "taskMaxTokens": raw.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS),
                "toolNames": raw.get("toolNames", []),
                "toolMaxRounds": raw.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS),
                "labelSources": raw.get("labelSources", False),
                "label": raw.get("label", ""),
                "maxRetries": raw.get("maxRetries", 0),
                "loopCount": raw.get("loopCount", 1),
                "branchRules": [],
                "from": [],
                "to": [],
            }
            return self.add_node(node_payload)

    # ---------- lookups ----------
    def _find_model(self, name: str):
        for model in self.data["models"]:
            if model.get("name") == name:
                return model
        return None

    def _find_prompt(self, pid: str):
        for prompt in self.data["prompts"]:
            if prompt.get("id") == pid:
                return prompt
        return None

    def _find_member(self, role: str):
        for member in self.data["members"]:
            if member.get("role") == role:
                return member
        return None

    def _find_node(self, nid: str):
        for node in self.data["workflow"]:
            if node.get("id") == nid:
                return node
        return None

    def _validate_member_refs(self, role_prompts, model_id) -> tuple[list, str]:
        if not isinstance(role_prompts, list):
            raise ApiError(400, "rolePrompts 必须是提示词 ID 列表")
        valid_prompt_ids = {p.get("id") for p in self.data["prompts"]}
        result: list[str] = []
        for pid in role_prompts:
            if not isinstance(pid, str) or pid not in valid_prompt_ids:
                raise ApiError(400, "引用了不存在的提示词")
            if pid not in result:
                result.append(pid)
        if not isinstance(model_id, str) or not model_id:
            raise ApiError(400, "请为成员选择模型")
        if self._find_model(model_id) is None:
            raise ApiError(400, f"引用的模型「{model_id}」不存在")
        return result, model_id

    def _validate_node(self, payload: dict, existing: dict | None = None) -> dict:
        member_id = payload.get("memberId", existing.get("memberId") if existing else None)
        if not isinstance(member_id, str) or self._find_member(member_id) is None:
            raise ApiError(400, "节点引用的成员不存在")
        if "nodePromptIds" in payload:
            raw_prompt_ids = payload.get("nodePromptIds")
        elif "nodePromptId" in payload:
            legacy = payload.get("nodePromptId")
            if legacy in (None, ""):
                raw_prompt_ids = []
            elif isinstance(legacy, str):
                raw_prompt_ids = [legacy]
            else:
                raw_prompt_ids = legacy
        else:
            raw_prompt_ids = existing.get("nodePromptIds", []) if existing else []
        if not isinstance(raw_prompt_ids, list):
            raise ApiError(400, "nodePromptIds 必须是提示词 ID 列表")
        node_prompt_ids: list[str] = []
        for pid in raw_prompt_ids:
            if not isinstance(pid, str) or self._find_prompt(pid) is None:
                raise ApiError(400, "节点引用的提示词不存在")
            if pid not in node_prompt_ids:
                node_prompt_ids.append(pid)
        node_ids = {n.get("id") for n in self.data["workflow"]}
        self_id = existing.get("id") if existing else None

        def parse_links(key: str) -> list[str]:
            raw = payload.get(key, existing.get(key) if existing else [])
            if raw in (None, ""):
                return []
            if isinstance(raw, str):
                raw = [raw]
            elif not isinstance(raw, list):
                raise ApiError(400, f"{key} 必须是字符串、字符串列表或留空")
            result_links: list[str] = []
            for ref in raw:
                if not isinstance(ref, str) or not ref:
                    raise ApiError(400, f"{key} 的每一项必须是非空字符串")
                if ref not in result_links:
                    result_links.append(ref)
            return result_links

        from_ids = parse_links("from")
        for from_id in from_ids:
            if from_id != USER_INPUT and from_id not in node_ids:
                raise ApiError(400, "from 只能包含 UserInput 或已存在的节点 ID")
            if from_id == self_id:
                raise ApiError(400, "节点不能引用自身")
        to_ids = parse_links("to")
        for to_id in to_ids:
            if to_id != SHOW_USER and to_id not in node_ids:
                raise ApiError(400, "to 只能包含 ShowUser 或已存在的节点 ID")
            if to_id == self_id:
                raise ApiError(400, "节点不能引用自身")
        if set(from_ids) & set(to_ids):
            raise ApiError(400, "from 与 to 不能引用相同的节点")
        raw_budget = payload.get("taskMaxTokens")
        if raw_budget is None:
            raw_budget = existing.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS) if existing else DEFAULT_TASK_MAX_TOKENS
        if isinstance(raw_budget, str) and raw_budget.strip().isdigit():
            raw_budget = int(raw_budget.strip())
        if not isinstance(raw_budget, int) or isinstance(raw_budget, bool) or raw_budget <= 0:
            raise ApiError(400, "任务最大token预算必须是正整数")
        raw_tools = payload.get("toolNames")
        if raw_tools is None:
            raw_tools = existing.get("toolNames", []) if existing else []
        if not isinstance(raw_tools, list):
            raise ApiError(400, "toolNames 必须是工具名称列表")
        available_tools = set(tool_registry.tool_names())
        tool_names: list[str] = []
        for tname in raw_tools:
            if not isinstance(tname, str) or tname not in available_tools:
                raise ApiError(400, f"节点引用的工具「{tname}」不存在")
            if tname not in tool_names:
                tool_names.append(tname)
        raw_rounds = payload.get("toolMaxRounds")
        if raw_rounds is None:
            raw_rounds = existing.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS) if existing else DEFAULT_TOOL_MAX_ROUNDS
        if isinstance(raw_rounds, str) and raw_rounds.strip().isdigit():
            raw_rounds = int(raw_rounds.strip())
        if not isinstance(raw_rounds, int) or isinstance(raw_rounds, bool) or raw_rounds <= 0:
            raise ApiError(400, "工具最大调用轮数必须是正整数")
        raw_label_sources = payload.get(
            "labelSources", existing.get("labelSources", False) if existing else False
        )
        if not isinstance(raw_label_sources, bool):
            raise ApiError(400, "上游来源标注开关必须是布尔值")
        raw_label = payload.get("label", existing.get("label", "") if existing else "")
        if raw_label is None:
            raw_label = ""
        if not isinstance(raw_label, str):
            raise ApiError(400, "节点标签必须是文本")
        node_label = raw_label.strip()
        if len(node_label) > 40:
            raise ApiError(400, "节点标签不能超过 40 个字符")
        raw_retries = payload.get("maxRetries")
        if raw_retries is None:
            raw_retries = existing.get("maxRetries", 0) if existing else 0
        if isinstance(raw_retries, str) and raw_retries.strip().isdigit():
            raw_retries = int(raw_retries.strip())
        if (not isinstance(raw_retries, int) or isinstance(raw_retries, bool)
                or raw_retries < 0 or raw_retries > MAX_NODE_RETRIES):
            raise ApiError(400, f"失败重试次数必须是 0-{MAX_NODE_RETRIES} 的整数")
        raw_loop = payload.get("loopCount")
        if raw_loop is None:
            raw_loop = existing.get("loopCount", 1) if existing else 1
        if isinstance(raw_loop, str) and raw_loop.strip().isdigit():
            raw_loop = int(raw_loop.strip())
        if (not isinstance(raw_loop, int) or isinstance(raw_loop, bool)
                or raw_loop < 1 or raw_loop > MAX_NODE_LOOP):
            raise ApiError(400, f"循环次数必须是 1-{MAX_NODE_LOOP} 的整数")
        branch_targets = [t for t in to_ids if t != SHOW_USER]
        raw_rules = payload.get("branchRules")
        if raw_rules is None:
            source_rules = existing.get("branchRules", []) if existing else []
            raw_rules = [
                entry for entry in (source_rules if isinstance(source_rules, list) else [])
                if isinstance(entry, dict) and entry.get("to") in to_ids
            ]
        if not isinstance(raw_rules, list):
            raise ApiError(400, "branchRules 必须是规则列表")
        branch_rules: list[dict] = []
        seen_targets: set[str] = set()
        has_default = False
        for entry in raw_rules:
            if not isinstance(entry, dict):
                raise ApiError(400, "branchRules 的每一项必须是对象")
            target = entry.get("to")
            if not isinstance(target, str) or target not in branch_targets:
                raise ApiError(400, "条件分支目标必须是当前节点的下游节点 ID")
            if target in seen_targets:
                raise ApiError(400, f"条件分支目标 {target} 规则重复")
            rtype = entry.get("type")
            if rtype not in BRANCH_RULE_TYPES:
                raise ApiError(400, "条件分支规则类型必须是 keyword、regex 或 default")
            pattern = entry.get("pattern", "")
            if pattern is None:
                pattern = ""
            if not isinstance(pattern, str):
                raise ApiError(400, "条件分支匹配内容必须是文本")
            pattern = pattern.strip()
            if rtype == "default":
                if has_default:
                    raise ApiError(400, "每个节点最多只能设置一个默认分支")
                if pattern:
                    raise ApiError(400, "默认分支不能设置匹配内容")
                has_default = True
            else:
                if not pattern:
                    raise ApiError(400, "条件分支匹配内容不能为空")
                if len(pattern) > MAX_BRANCH_PATTERN:
                    raise ApiError(400, f"条件分支匹配内容不能超过 {MAX_BRANCH_PATTERN} 个字符")
                if rtype == "keyword":
                    if not any(term.strip() for term in pattern.split("|")):
                        raise ApiError(400, "关键词分支至少需要一个非空关键词")
                elif rtype == "regex":
                    try:
                        re.compile(pattern)
                    except re.error as exc:
                        raise ApiError(400, f"正则表达式不合法：{exc}") from exc
            branch_rules.append({"to": target, "type": rtype, "pattern": pattern})
            seen_targets.add(target)
        return {
            "memberId": member_id,
            "nodePromptIds": node_prompt_ids,
            "taskMaxTokens": raw_budget,
            "toolNames": tool_names,
            "toolMaxRounds": raw_rounds,
            "labelSources": raw_label_sources,
            "label": node_label,
            "maxRetries": raw_retries,
            "loopCount": raw_loop,
            "branchRules": branch_rules,
            "from": from_ids,
            "to": to_ids,
        }

    def _apply_node_prompt_content(self, fields: dict, payload: dict) -> dict:
        """若提交了 nodePromptContent，则按内容入库并追加到任务提示词列表。"""
        if "nodePromptContent" not in payload:
            return fields
        content = payload.get("nodePromptContent")
        if content is not None and not isinstance(content, str):
            raise ApiError(400, "任务提示词必须是文本")
        for pid in self._resolve_prompt_content(content, label="任务提示词"):
            if pid not in fields["nodePromptIds"]:
                fields["nodePromptIds"].append(pid)
        return fields

    # ---------- models ----------
    def add_model(self, payload: dict) -> dict:
        name = clean_text(payload.get("name"), "模型名称")
        key = clean_text(payload.get("key"), "API 密钥")
        with self.lock:
            if self._find_model(name) is not None:
                raise ApiError(409, f"模型「{name}」已存在")
            token = self._verify_test_token(payload.get("testToken"), name, key)
            supports = bool(self._test_tokens[token].get("supportsFunctionCall", False))
            self.data["models"].append({
                "name": name,
                "key": key,
                "supportsFunctionCall": supports,
            })
            result = self._commit()
            self._test_tokens.pop(token, None)
            return result

    def update_model(self, old_name: str, payload: dict) -> dict:
        with self.lock:
            model = self._find_model(old_name)
            if model is None:
                raise ApiError(404, "模型不存在")
            new_name = clean_text(payload.get("name"), "模型名称") if "name" in payload else old_name
            if "key" in payload:
                new_key = clean_text(payload.get("key"), "API 密钥")
            else:
                new_key = model.get("key", "")
            if new_name != old_name:
                if self._find_model(new_name) is not None:
                    raise ApiError(409, f"模型「{new_name}」已存在")
            token = None
            supports = None
            credentials_changed = new_name != old_name or new_key != model.get("key", "")
            if credentials_changed:
                token = self._verify_test_token(payload.get("testToken"), new_name, new_key)
                supports = bool(self._test_tokens[token].get("supportsFunctionCall", False))
                for member in self.data["members"]:
                    if member.get("modelId") == old_name:
                        member["modelId"] = new_name
            elif payload.get("testToken") is not None:
                # 名称与密钥未变时，允许凭新测试令牌刷新 function calling 能力标记
                token = self._verify_test_token(payload.get("testToken"), new_name, new_key)
                supports = bool(self._test_tokens[token].get("supportsFunctionCall", False))
            model["name"] = new_name
            model["key"] = new_key
            if supports is not None:
                model["supportsFunctionCall"] = supports
            elif not isinstance(model.get("supportsFunctionCall"), bool):
                model["supportsFunctionCall"] = False
            result = self._commit()
            if token:
                self._test_tokens.pop(token, None)
            return result

    def delete_model(self, name: str) -> dict:
        with self.lock:
            model = self._find_model(name)
            if model is None:
                raise ApiError(404, "模型不存在")
            refs = [m.get("role") for m in self.data["members"] if m.get("modelId") == name]
            if refs:
                raise ApiError(409, f"模型正被成员 {'、'.join(refs)} 引用，请先调整成员配置")
            self.data["models"] = [m for m in self.data["models"] if m is not model]
            return self._commit()

    # ---------- prompts ----------
    def add_prompt(self, payload: dict) -> dict:
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ApiError(400, "提示词内容不能为空")
        pid = prompt_id(content)
        with self.lock:
            if self._find_prompt(pid) is not None:
                raise ApiError(409, "相同内容的提示词已存在")
            self.data["prompts"].append({"id": pid, "content": content})
            return self._commit()

    def update_prompt(self, old_id: str, payload: dict) -> dict:
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ApiError(400, "提示词内容不能为空")
        new_id = prompt_id(content)
        with self.lock:
            prompt = self._find_prompt(old_id)
            if prompt is None:
                raise ApiError(404, "提示词不存在")
            if new_id == old_id:
                return self._commit()
            if self._find_prompt(new_id) is not None:
                raise ApiError(409, "修改后与已有提示词内容相同")
            prompt["id"] = new_id
            prompt["content"] = content
            for member in self.data["members"]:
                refs = member.get("rolePrompts", [])
                updated: list[str] = []
                for pid in refs:
                    mapped = new_id if pid == old_id else pid
                    if mapped not in updated:
                        updated.append(mapped)
                member["rolePrompts"] = updated
            for node in self.data["workflow"]:
                refs = node.get("nodePromptIds")
                if not isinstance(refs, list):
                    continue
                updated: list[str] = []
                for pid in refs:
                    mapped = new_id if pid == old_id else pid
                    if mapped not in updated:
                        updated.append(mapped)
                node["nodePromptIds"] = updated
            return self._commit()

    def delete_prompt(self, pid: str) -> dict:
        with self.lock:
            prompt = self._find_prompt(pid)
            if prompt is None:
                raise ApiError(404, "提示词不存在")
            refs = [m.get("role") for m in self.data["members"] if pid in m.get("rolePrompts", [])]
            if refs:
                raise ApiError(409, f"提示词正被成员 {'、'.join(refs)} 引用，请先解除引用")
            node_refs = [
                n.get("id")
                for n in self.data["workflow"]
                if pid in (n.get("nodePromptIds") or [])
            ]
            if node_refs:
                raise ApiError(409, f"提示词正被节点 {'、'.join(node_refs)} 引用，请先解除引用")
            self.data["prompts"] = [p for p in self.data["prompts"] if p is not prompt]
            return self._commit()

    def _resolve_prompt_content(self, content, label: str = "角色提示词") -> list[str]:
        """按内容入库提示词（已存在则复用），返回绑定 ID 列表。"""
        if content is None:
            return []
        if not isinstance(content, str):
            raise ApiError(400, f"{label}必须是文本")
        text = content.strip()
        if not text:
            return []
        pid = prompt_id(text)
        if self._find_prompt(pid) is None:
            self.data["prompts"].append({"id": pid, "content": text})
        return [pid]

    # ---------- members ----------
    def add_member(self, payload: dict) -> dict:
        role = clean_text(payload.get("role"), "角色名称")
        with self.lock:
            if self._find_member(role) is not None:
                raise ApiError(409, f"角色「{role}」已存在")
            refs, model_id = self._validate_member_refs([], payload.get("modelId"))
            if "promptContent" in payload:
                if payload.get("promptContent") is not None and not isinstance(payload.get("promptContent"), str):
                    raise ApiError(400, "角色提示词必须是文本")
                refs = self._resolve_prompt_content(payload.get("promptContent"))
            else:
                refs, model_id = self._validate_member_refs(
                    payload.get("rolePrompts", []), model_id
                )
            self.data["members"].append(
                {"role": role, "rolePrompts": refs, "modelId": model_id}
            )
            return self._commit()

    def update_member(self, old_role: str, payload: dict) -> dict:
        with self.lock:
            member = self._find_member(old_role)
            if member is None:
                raise ApiError(404, "成员不存在")
            new_role = clean_text(payload.get("role"), "角色名称") if "role" in payload else old_role
            if new_role != old_role and self._find_member(new_role) is not None:
                raise ApiError(409, f"角色「{new_role}」已存在")
            refs = payload.get("rolePrompts", member.get("rolePrompts", []))
            model_id = payload.get("modelId", member.get("modelId"))
            refs, model_id = self._validate_member_refs(refs, model_id)
            if "promptContent" in payload:
                content = payload.get("promptContent")
                if content is not None and not isinstance(content, str):
                    raise ApiError(400, "角色提示词必须是文本")
                refs = self._resolve_prompt_content(content)
            if new_role != old_role:
                for node in self.data["workflow"]:
                    if node.get("memberId") == old_role:
                        node["memberId"] = new_role
            member["role"] = new_role
            member["rolePrompts"] = refs
            member["modelId"] = model_id
            return self._commit()

    def delete_member(self, role: str) -> dict:
        with self.lock:
            member = self._find_member(role)
            if member is None:
                raise ApiError(404, "成员不存在")
            node_refs = [n.get("id") for n in self.data["workflow"] if n.get("memberId") == role]
            if node_refs:
                raise ApiError(409, f"成员正被节点 {'、'.join(node_refs)} 引用，请先调整工作流")
            self.data["members"] = [m for m in self.data["members"] if m is not member]
            return self._commit()

    # ---------- workflow ----------
    def _sync_node_links(self, node: dict, old_from: list[str], old_to: list[str]) -> None:
        """保存节点后同步对端的 to/from，保证边双向一致且删除连接时两端同时断开。"""
        node_map = {n.get("id"): n for n in self.data["workflow"]}
        nid = node.get("id")
        new_from = [x for x in (node.get("from") or []) if x in node_map]
        new_to = [x for x in (node.get("to") or []) if x in node_map]
        for src in old_from:
            if src in node_map and src not in new_from:
                src_node = node_map[src]
                src_node["to"] = [x for x in (src_node.get("to") or []) if x != nid]
        for dst in old_to:
            if dst in node_map and dst not in new_to:
                dst_node = node_map[dst]
                dst_node["from"] = [x for x in (dst_node.get("from") or []) if x != nid]
        for src in new_from:
            src_node = node_map[src]
            if nid not in (src_node.get("to") or []):
                src_node["to"] = [*(src_node.get("to") or []), nid]
        for dst in new_to:
            dst_node = node_map[dst]
            if nid not in (dst_node.get("from") or []):
                dst_node["from"] = [*(dst_node.get("from") or []), nid]

    def add_node(self, payload: dict) -> dict:
        with self.lock:
            fields = self._validate_node(payload)
            fields = self._apply_node_prompt_content(fields, payload)
            used = {n.get("id") for n in self.data["workflow"]}
            n = 1
            while f"node-{n}" in used:
                n += 1
            added = {"id": f"node-{n}", **fields}
            self.data["workflow"].append(added)
            self._sync_node_links(added, [], [])
            return self._commit()

    def update_node(self, nid: str, payload: dict) -> dict:
        with self.lock:
            node = self._find_node(nid)
            if node is None:
                raise ApiError(404, "节点不存在")
            fields = self._validate_node(payload, existing=node)
            fields = self._apply_node_prompt_content(fields, payload)
            old_from = list(node.get("from") or [])
            old_to = list(node.get("to") or [])
            node.clear()
            node.update({"id": nid, **fields})
            self._sync_node_links(node, old_from, old_to)
            return self._commit()

    def duplicate_node(self, nid: str) -> dict:
        """复制节点配置（成员、提示词、预算、工具、来源标注），不复制上下游连接。"""
        with self.lock:
            source = self._find_node(nid)
            if source is None:
                raise ApiError(404, "节点不存在")
            used = {n.get("id") for n in self.data["workflow"]}
            n = 1
            while f"node-{n}" in used:
                n += 1
            copied = {
                "id": f"node-{n}",
                "memberId": source.get("memberId"),
                "nodePromptIds": list(source.get("nodePromptIds") or []),
                "taskMaxTokens": source.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS),
                "toolNames": list(source.get("toolNames") or []),
                "toolMaxRounds": source.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS),
                "labelSources": bool(source.get("labelSources")),
                "label": source.get("label") or "",
                "maxRetries": source.get("maxRetries", 0),
                "loopCount": source.get("loopCount", 1),
                "branchRules": copy.deepcopy(source.get("branchRules") or []),
                "from": [],
                "to": [],
            }
            self.data["workflow"].append(copied)
            return self._commit()

    def delete_node(self, nid: str) -> dict:
        with self.lock:
            node = self._find_node(nid)
            if node is None:
                raise ApiError(404, "节点不存在")
            refs = [
                n.get("id")
                for n in self.data["workflow"]
                if n is not node
                and (nid in (n.get("from") or []) or nid in (n.get("to") or []))
            ]
            if refs:
                raise ApiError(409, f"节点正被节点 {'、'.join(refs)} 引用，请先调整工作流")
            self.data["workflow"] = [n for n in self.data["workflow"] if n is not node]
            return self._commit()

    # ---------- workflow run ----------
    def _workflow_order(self, nodes: list[dict]):
        """按拓扑序返回节点 ID 列表，以及每个节点的上游节点 ID 列表（支持多入多出）。"""
        ids = [n.get("id") for n in nodes]
        indegree = {nid: 0 for nid in ids}
        adjacency = {nid: [] for nid in ids}
        incoming = {nid: [] for nid in ids}
        for src, dst in _workflow_edges(nodes):
            adjacency[src].append(dst)
            incoming[dst].append(src)
            indegree[dst] += 1
        queue = [nid for nid in ids if indegree[nid] == 0]
        order: list[str] = []
        while queue:
            nid = queue.pop(0)
            order.append(nid)
            for nxt in adjacency[nid]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(ids):
            raise ApiError(400, "工作流存在环，无法运行")
        return order, incoming

    def _build_plan(
        self,
        nodes: list[dict],
        order: list[str],
        incoming: dict,
        only_ids: set[str] | None = None,
    ):
        """校验节点引用并构建执行计划（需在持有锁时调用）；only_ids 可只计划指定节点。"""
        node_map = {n.get("id"): n for n in nodes}
        prompt_map = {p.get("id"): p.get("content") or "" for p in self.data["prompts"]}
        member_map = {m.get("role"): m for m in self.data["members"]}
        model_map = {m.get("name"): m for m in self.data["models"]}
        available_tools = set(tool_registry.tool_names())
        order_index = {nid: idx for idx, nid in enumerate(order)}
        plan = []
        for nid in order:
            if only_ids is not None and nid not in only_ids:
                continue
            node = node_map[nid]
            role = node.get("memberId")
            member = member_map.get(role)
            if member is None:
                raise ApiError(400, f"节点 {nid} 引用的成员「{role}」不存在")
            model_name = member.get("modelId")
            model = model_map.get(model_name)
            if model is None:
                raise ApiError(400, f"节点 {nid} 的成员「{role}」引用的模型「{model_name}」不存在")
            api_key = model.get("key") or ""
            if not api_key:
                raise ApiError(400, f"模型「{model_name}」缺少 API 密钥")
            node_tool_names = node.get("toolNames") or []
            for tname in node_tool_names:
                if not isinstance(tname, str) or tname not in available_tools:
                    raise ApiError(400, f"节点 {nid} 引用的工具「{tname}」不存在")
            tools_payload = tool_registry.openai_tools(node_tool_names) if node_tool_names else []
            if tools_payload and not model.get("supportsFunctionCall"):
                raise ApiError(
                    400,
                    f"节点 {nid} 绑定了工具，但模型「{model_name}」不支持 function calling，"
                    "请在模型配置中重新测试该模型以确认能力",
                )
            system_parts = []
            for pid in member.get("rolePrompts", []):
                content = prompt_map.get(pid, "").strip()
                if content:
                    system_parts.append(content)
            for pid in node.get("nodePromptIds") or []:
                content = prompt_map.get(pid, "").strip()
                if content:
                    system_parts.append(content)
            plan.append({
                "id": nid,
                "role": role,
                "model": model_name,
                "apiKey": api_key,
                "maxTokens": node.get("taskMaxTokens", DEFAULT_TASK_MAX_TOKENS),
                "tools": tools_payload,
                "toolMaxRounds": node.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS),
                "system": "\n\n".join(system_parts),
                "sources": sorted(
                    (src for src in incoming.get(nid, []) if src in node_map),
                    key=lambda src: order_index[src],
                ),
                "useUserInput": USER_INPUT in (node.get("from") or []),
                "labelSources": bool(node.get("labelSources")),
                "maxRetries": int(node.get("maxRetries") or 0),
                "loopCount": max(1, min(MAX_NODE_LOOP, int(node.get("loopCount") or 1))),
                "branchRules": copy.deepcopy(node.get("branchRules") or []),
                "hash": _node_fingerprint(node, prompt_map, member_map),
            })
        return plan, node_map, prompt_map, member_map, model_map

    def cancel_run(self, payload: dict) -> dict:
        """请求取消正在运行的运行；各分支在下一次检查点停止并跳过下游节点。"""
        raw_run_id = payload.get("runId")
        if not isinstance(raw_run_id, str) or not raw_run_id.strip():
            raise ApiError(400, "runId 不能为空")
        run_id = raw_run_id.strip()
        with self.lock:
            event = self._run_cancels.get(run_id)
            if event is not None:
                event.set()
                return {"ok": True, "runId": run_id, "cancelling": True}
            run = next((r for r in self.runs if r.get("runId") == run_id), None)
            if run is None:
                raise ApiError(404, "运行记录不存在")
            if run.get("status") != "running":
                raise ApiError(409, f"运行已结束（{run.get('status')}），无需取消")
            raise ApiError(409, "运行不在当前服务中执行，无法取消")

    def run_workflow(self, payload: dict, on_event=None) -> dict:
        raw_input = payload.get("input")
        if raw_input is None:
            user_input = ""
        elif isinstance(raw_input, str):
            user_input = raw_input.strip()
        else:
            raise ApiError(400, "输入提示词必须是文本")
        raw_resume = payload.get("resumeFrom")
        resume_from = None
        if raw_resume is not None:
            if not isinstance(raw_resume, str) or not raw_resume.strip():
                raise ApiError(400, "resumeFrom 必须是非空字符串")
            resume_from = raw_resume.strip()
        reusable_ids: list[str] = []
        base_outputs: dict[str, str] = {}
        base_steps: dict[str, dict] = {}
        with self.lock:
            nodes = copy.deepcopy(self.data["workflow"])
            if not nodes:
                raise ApiError(400, "工作流中尚无节点，无法运行")
            order, incoming = self._workflow_order(nodes)
            node_map = {n.get("id"): n for n in nodes}
            if resume_from:
                base_run = next((r for r in self.runs if r.get("runId") == resume_from), None)
                if base_run is None:
                    raise ApiError(404, "来源运行记录不存在")
                if base_run.get("kind") == "node-rerun":
                    raise ApiError(409, "节点重跑记录不支持继续运行")
                if base_run.get("status") not in ("failed", "cancelled"):
                    raise ApiError(
                        409, f"仅失败或已取消的运行可以继续（当前为 {base_run.get('status')}）"
                    )
                base_input = base_run.get("input")
                base_input = base_input.strip() if isinstance(base_input, str) else ""
                if raw_input is not None and user_input != base_input:
                    raise ApiError(400, "继续运行需沿用原运行的输入，如需修改输入请新建运行")
                user_input = base_input
            plan, node_map, prompt_map, member_map, model_map = self._build_plan(
                nodes, order, incoming
            )
            hashes = {item["id"]: item["hash"] for item in plan}
            if resume_from:
                raw_outputs = base_run.get("nodeOutputs")
                if isinstance(raw_outputs, dict):
                    base_outputs = {
                        k: v for k, v in raw_outputs.items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                raw_hashes = base_run.get("nodeHashes")
                base_hashes = (
                    {k: v for k, v in raw_hashes.items()
                     if isinstance(k, str) and isinstance(v, str)}
                    if isinstance(raw_hashes, dict) else {}
                )
                raw_steps = base_run.get("steps")
                if isinstance(raw_steps, list):
                    for step in raw_steps:
                        if isinstance(step, dict) and isinstance(step.get("id"), str):
                            base_steps[step["id"]] = step
                # 仅复用配置与上游连接未变、且所有上游节点也可复用的输出快照
                reusable_set: set[str] = set()
                changed = True
                while changed:
                    changed = False
                    for nid in order:
                        if nid in reusable_set or nid not in base_outputs:
                            continue
                        if nid in base_hashes and base_hashes[nid] != hashes[nid]:
                            continue
                        deps = [src for src in incoming.get(nid, []) if src in node_map]
                        if all(src in reusable_set for src in deps):
                            reusable_set.add(nid)
                            changed = True
                reusable_ids = [nid for nid in order if nid in reusable_set]

        run_id = (
            f"run-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(2)}"
        )
        record: dict = {
            "runId": run_id,
            "startedAt": _now_iso(),
            "endedAt": None,
            "status": "running",
            "kind": "workflow",
            "input": user_input,
            "output": "",
            "error": "",
            "events": [],
            "steps": [],
            "nodeOutputs": {},
            "nodeHashes": {nid: hashes[nid] for nid in order},
            "skippedNodeIds": [],
        }
        if resume_from:
            record["resumedFrom"] = resume_from
            record["reusedNodeIds"] = list(reusable_ids)
        cancel_event = threading.Event()
        with self.lock:
            self._run_cancels[run_id] = cancel_event
            self.runs.append(record)
            self._save_runs()

        def release_cancel() -> None:
            with self.lock:
                self._run_cancels.pop(run_id, None)

        def record_event(event: dict) -> None:
            with self.lock:
                stored = {"seq": len(record["events"]) + 1, **event}
                record["events"].append(stored)
                self._save_runs()
            if on_event:
                on_event({"type": "run_event", "runId": run_id, "event": stored})

        def finish_run(status: str, *, output: str = "", error: str = "") -> None:
            with self.lock:
                record["status"] = status
                record["endedAt"] = _now_iso()
                record["output"] = output
                record["error"] = error
                self._save_runs()

        outputs: dict[str, str] = {}
        steps_by_id: dict[str, dict] = {}
        reused_set = set(reusable_ids)
        if resume_from:
            for nid in reusable_ids:
                outputs[nid] = base_outputs[nid]
                base_step = base_steps.get(nid)
                if isinstance(base_step, dict):
                    step = copy.deepcopy(base_step)
                    step["reused"] = True
                else:
                    step = {
                        "id": nid,
                        "memberId": (node_map.get(nid) or {}).get("memberId") or "",
                        "inputPrompt": "",
                        "outputPrompt": outputs[nid],
                        "latencyMs": 0,
                        "toolCalls": [],
                        "reused": True,
                    }
                steps_by_id[nid] = step
            with self.lock:
                record["nodeOutputs"] = {nid: outputs[nid] for nid in reusable_ids}
                record["steps"] = [steps_by_id[nid] for nid in order if nid in steps_by_id]
                self._save_runs()
        total = len(plan)
        item_map = {item["id"]: item for item in plan}
        index_map = {item["id"]: index for index, item in enumerate(plan, start=1)}
        active_ids = [nid for nid in order if nid not in reused_set]
        all_children: dict[str, list[str]] = {nid: [] for nid in order}
        parents: dict[str, list[str]] = {nid: [] for nid in active_ids}
        for nid in order:
            node_parents = [src for src in item_map[nid]["sources"] if src in item_map]
            if nid in active_ids:
                parents[nid] = node_parents
            for src in node_parents:
                all_children[src].append(nid)
        resolved_counts = {nid: 0 for nid in active_ids}
        activated = {nid: len(parents[nid]) == 0 for nid in active_ids}
        node_state = {nid: "pending" for nid in active_ids}
        skipped_ids: list[str] = []
        ready_queue: list[str] = []
        if on_event:
            start_event = {
                "type": "start", "runId": run_id, "startedAt": record["startedAt"],
                "input": user_input, "order": [item["id"] for item in plan], "total": total,
            }
            if resume_from:
                start_event["resumedFrom"] = resume_from
                start_event["reused"] = list(reusable_ids)
            on_event(start_event)

        def persist_steps() -> None:
            with self.lock:
                record["steps"] = [steps_by_id[nid] for nid in order if nid in steps_by_id]
                record["skippedNodeIds"] = list(skipped_ids)
                self._save_runs()

        def mark_skipped(nid: str, reason: str) -> None:
            node_state[nid] = "skipped"
            skipped_ids.append(nid)
            item = item_map[nid]
            step = {
                "id": nid,
                "memberId": item["role"],
                "inputPrompt": "",
                "outputPrompt": "",
                "latencyMs": 0,
                "toolCalls": [],
                "skipped": True,
                "reason": reason,
            }
            steps_by_id[nid] = step
            persist_steps()
            if on_event:
                on_event({
                    "type": "node_skipped", "runId": run_id, "id": nid,
                    "memberId": item["role"], "index": index_map[nid],
                    "total": total, "reason": reason,
                })

        def settle() -> None:
            """按拓扑序结算：父节点已全部解析的节点要么就绪，要么被跳过并继续向后传播。"""
            changed = True
            while changed:
                changed = False
                for nid in active_ids:
                    if node_state[nid] != "pending":
                        continue
                    if resolved_counts[nid] != len(parents[nid]):
                        continue
                    if activated[nid]:
                        node_state[nid] = "ready"
                        ready_queue.append(nid)
                    else:
                        reason = "上游节点已跳过" if any(
                            node_state.get(src) == "skipped" for src in parents[nid]
                        ) else "条件分支未命中"
                        mark_skipped(nid, reason)
                        for child in all_children[nid]:
                            if child in resolved_counts:
                                resolved_counts[child] += 1
                        changed = True

        def resolve_outgoing(parent_nid: str, output: str) -> None:
            children = all_children.get(parent_nid, [])
            active_children = [child for child in children if child in resolved_counts]
            if not active_children:
                return
            selected = _select_branch_targets(item_map[parent_nid], output, children)
            for child in active_children:
                resolved_counts[child] += 1
                if child in selected:
                    activated[child] = True
            settle()

        def prepare_node(item: dict) -> tuple[list[dict], str]:
            return _prepare_node_messages(item, user_input, outputs, node_map)

        def execute_node(
            item: dict, index: int, messages: list[dict], input_prompt: str
        ) -> tuple[str, str, dict]:
            nid = item["id"]
            if cancel_event.is_set():
                raise ApiError(409, "运行已取消")
            if on_event:
                on_event({
                    "type": "node_start", "runId": run_id, "id": nid,
                    "memberId": item["role"], "index": index, "total": total,
                })
            node_started = time.monotonic()
            tool_trace: list[dict] = []
            try:
                reply, latency_ms, iteration_outputs = self._run_node_iterations(
                    item, messages, nid, tool_trace, record_event, on_event, cancel_event
                )
                if cancel_event.is_set():
                    raise ApiError(409, "运行已取消")
            except ApiError as exc:
                failure_latency = int((time.monotonic() - node_started) * 1000)
                cancelled = cancel_event.is_set()
                if on_event:
                    on_event({
                        "type": "node_cancelled" if cancelled else "node_error",
                        "runId": run_id, "id": nid,
                        "memberId": item["role"], "index": index, "total": total,
                        "error": "运行已取消" if cancelled else exc.message,
                        "latencyMs": failure_latency, "toolCalls": tool_trace,
                    })
                if cancelled:
                    raise ApiError(409, "运行已取消")
                raise ApiError(exc.status, f"节点 {nid} 运行失败：{exc.message}")
            with self.lock:
                if self._find_node(nid) is None:
                    raise ApiError(409, f"节点 {nid} 已被删除，运行已中止")
            step = {
                "id": nid,
                "memberId": item["role"],
                "inputPrompt": input_prompt,
                "outputPrompt": reply,
                "latencyMs": latency_ms,
                "toolCalls": tool_trace,
            }
            if len(iteration_outputs) > 1:
                step["iterations"] = iteration_outputs
                step["loopCount"] = len(iteration_outputs)
            if on_event:
                on_event({
                    "type": "node_done", "runId": run_id, "id": nid,
                    "memberId": item["role"], "index": index, "total": total,
                    "outputPrompt": reply, "latencyMs": latency_ms,
                    "toolCalls": tool_trace,
                })
            return nid, reply, step

        try:
            workers = max(1, min(total, PARALLEL_NODE_WORKERS))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                running: dict = {}
                first_error: Exception | None = None

                def submit_node(nid: str) -> None:
                    item = item_map[nid]
                    messages, input_prompt = prepare_node(item)
                    future = pool.submit(execute_node, item, index_map[nid], messages, input_prompt)
                    running[future] = nid

                def drain_ready() -> None:
                    while ready_queue:
                        nid = ready_queue.pop(0)
                        if node_state.get(nid) != "ready":
                            continue
                        if first_error is not None or cancel_event.is_set():
                            continue
                        node_state[nid] = "running"
                        submit_node(nid)

                # 续跑复用节点按条件分支规则激活下游；无上游节点直接就绪
                if resume_from:
                    for nid in reusable_ids:
                        resolve_outgoing(nid, outputs.get(nid, ""))
                settle()
                drain_ready()
                while running:
                    if cancel_event.is_set() and first_error is None:
                        first_error = ApiError(409, "运行已取消")
                    done_futures, _ = wait(running.keys(), return_when=FIRST_COMPLETED)
                    for future in done_futures:
                        nid = running.pop(future)
                        try:
                            done_nid, reply, step = future.result()
                        except Exception as exc:  # noqa: BLE001
                            if first_error is None:
                                first_error = exc
                            continue
                        outputs[done_nid] = reply
                        steps_by_id[done_nid] = step
                        node_state[done_nid] = "done"
                        with self.lock:
                            record["nodeOutputs"][done_nid] = reply
                        persist_steps()
                        if first_error is not None:
                            continue
                        if cancel_event.is_set():
                            first_error = ApiError(409, "运行已取消")
                            continue
                        resolve_outgoing(done_nid, reply)
                        drain_ready()
                if first_error is not None:
                    if cancel_event.is_set():
                        raise ApiError(409, "运行已取消")
                    raise first_error
            steps = [steps_by_id[nid] for nid in order if nid in steps_by_id]

            edges = _workflow_edges(nodes)
            leaves = [nid for nid in order if SHOW_USER in (node_map[nid].get("to") or [])]
            leaf_outputs = [outputs[nid] for nid in leaves if nid in outputs]
            if not leaf_outputs:
                # 未连接 ShowUser 或 ShowUser 分支未命中：按已执行的无下游终端节点汇总
                has_downstream = {src for src, _dst in edges}
                terminal_leaves = [
                    nid for nid in order
                    if nid in outputs and nid not in has_downstream
                ]
                leaf_outputs = [outputs[nid] for nid in terminal_leaves]
            final_output = "\n\n".join(leaf_outputs)
        except ApiError as exc:
            if cancel_event.is_set():
                finish_run("cancelled", error="运行已取消")
                release_cancel()
                cancelled = ApiError(409, "运行已取消")
                setattr(cancelled, "runId", run_id)
                raise cancelled from exc
            finish_run("failed", error=exc.message)
            release_cancel()
            setattr(exc, "runId", run_id)
            raise
        except Exception:
            finish_run("failed", error="服务器内部错误")
            release_cancel()
            raise
        finish_run("success", output=final_output)
        release_cancel()
        result = {
            "ok": True, "runId": run_id, "output": final_output,
            "endedAt": record["endedAt"], "steps": steps,
        }
        if resume_from:
            result["resumedFrom"] = resume_from
            result["reused"] = list(reusable_ids)
        return result

    def run_batch(self, payload: dict, on_event=None) -> dict:
        """按顺序逐条运行工作流：单条失败不中断后续输入，结果与运行记录关联为同一批次。"""
        raw_inputs = payload.get("inputs") if isinstance(payload, dict) else None
        if not isinstance(raw_inputs, list) or not raw_inputs:
            raise ApiError(400, "批量运行至少需要一条输入")
        if len(raw_inputs) > 50:
            raise ApiError(400, "批量运行一次最多支持 50 条输入")
        inputs: list[str] = []
        for idx, item in enumerate(raw_inputs):
            if not isinstance(item, str):
                raise ApiError(400, f"第 {idx + 1} 条输入必须是文本")
            text = item.strip()
            if not text:
                raise ApiError(400, f"第 {idx + 1} 条输入不能为空")
            if len(text) > 10000:
                raise ApiError(400, f"第 {idx + 1} 条输入不能超过 10000 个字符")
            inputs.append(text)
        raw_name = payload.get("name", "")
        if raw_name is None:
            raw_name = ""
        if not isinstance(raw_name, str):
            raise ApiError(400, "批次名称必须是文本")
        name = raw_name.strip()
        if len(name) > 40:
            raise ApiError(400, "批次名称不能超过 40 个字符")
        if not name:
            name = f"批量运行 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        with self.lock:
            if not self.data["workflow"]:
                raise ApiError(400, "工作流中尚无节点，无法运行")
        batch_id = (
            f"batch-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(2)}"
        )
        total = len(inputs)
        started_at = _now_iso()
        items: list[dict] = []
        if on_event:
            on_event({
                "type": "batch_start", "batchId": batch_id, "name": name,
                "total": total, "inputs": inputs, "startedAt": started_at,
            })
        for idx, text in enumerate(inputs, start=1):
            item_started = time.monotonic()
            if on_event:
                on_event({
                    "type": "item_start", "batchId": batch_id, "index": idx,
                    "total": total, "input": text,
                })

            def forward(event: dict, idx: int = idx) -> None:
                if not on_event:
                    return
                wrapped = dict(event)
                wrapped["batchId"] = batch_id
                wrapped["batchIndex"] = idx
                wrapped["batchTotal"] = total
                on_event(wrapped)

            entry = {
                "index": idx, "input": text, "status": "success",
                "runId": "", "output": "", "error": "", "latencyMs": 0,
            }
            try:
                result = self.run_workflow({"input": text}, on_event=forward if on_event else None)
                entry["runId"] = result.get("runId", "")
                entry["output"] = result.get("output", "")
                entry["endedAt"] = result.get("endedAt") or _now_iso()
            except ApiError as exc:
                entry["status"] = "cancelled" if exc.message == "运行已取消" else "failed"
                entry["error"] = exc.message
                entry["runId"] = getattr(exc, "runId", "") or ""
                entry["endedAt"] = _now_iso()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                entry["status"] = "failed"
                entry["error"] = "服务器内部错误"
                entry["endedAt"] = _now_iso()
            entry["latencyMs"] = int((time.monotonic() - item_started) * 1000)
            if entry["runId"]:
                with self.lock:
                    rec = next((r for r in self.runs if r.get("runId") == entry["runId"]), None)
                    if rec is not None:
                        rec["batchId"] = batch_id
                        rec["batchName"] = name
                        rec["batchIndex"] = idx
                        rec["batchTotal"] = total
                        self._save_runs()
            items.append(entry)
            if on_event:
                on_event({"type": "item_done", "batchId": batch_id, **entry})
            if entry["status"] == "cancelled":
                for rest_idx in range(idx + 1, total + 1):
                    skipped = {
                        "index": rest_idx, "input": inputs[rest_idx - 1],
                        "status": "cancelled", "runId": "", "output": "",
                        "error": "批次已取消", "latencyMs": 0, "endedAt": _now_iso(),
                    }
                    items.append(skipped)
                    if on_event:
                        on_event({"type": "item_done", "batchId": batch_id, **skipped})
                break
        succeeded = sum(1 for entry in items if entry["status"] == "success")
        failed = sum(1 for entry in items if entry["status"] == "failed")
        cancelled_count = sum(1 for entry in items if entry["status"] == "cancelled")
        return {
            "ok": failed == 0 and cancelled_count == 0,
            "batchId": batch_id, "name": name, "total": total,
            "succeeded": succeeded, "failed": failed, "cancelled": cancelled_count,
            "startedAt": started_at, "endedAt": _now_iso(), "items": items,
        }

    def batches_snapshot(self) -> dict:
        with self.lock:
            groups: dict[str, dict] = {}
            for run in self.runs:
                bid = run.get("batchId")
                if not isinstance(bid, str) or not bid:
                    continue
                group = groups.get(bid)
                if group is None:
                    group = {
                        "batchId": bid,
                        "name": run.get("batchName") or bid,
                        "total": run.get("batchTotal") or 0,
                        "items": [],
                    }
                    groups[bid] = group
                group["items"].append({
                    "index": run.get("batchIndex") or len(group["items"]) + 1,
                    "runId": run.get("runId"),
                    "input": run.get("input") or "",
                    "status": run.get("status"),
                    "output": run.get("output") or "",
                    "error": run.get("error") or "",
                    "startedAt": run.get("startedAt"),
                    "endedAt": run.get("endedAt"),
                })
            batches = list(groups.values())
            for batch in batches:
                batch["items"].sort(key=lambda item: item.get("index") or 0)
                batch["succeeded"] = sum(
                    1 for item in batch["items"] if item["status"] == "success"
                )
                batch["failed"] = sum(
                    1 for item in batch["items"] if item["status"] == "failed"
                )
            batches.reverse()
            return {"batches": batches}

    def rerun_node(self, nid: str, payload: dict) -> dict:
        """基于某次运行保存的上游输出快照单独重跑一个节点，并生成一条新的运行记录。"""
        raw_run_id = payload.get("runId")
        if not isinstance(raw_run_id, str) or not raw_run_id.strip():
            raise ApiError(400, "runId 不能为空")
        source_run_id = raw_run_id.strip()
        with self.lock:
            nodes = copy.deepcopy(self.data["workflow"])
            node = next((n for n in nodes if n.get("id") == nid), None)
            if node is None:
                raise ApiError(404, "节点不存在")
            base_run = next((r for r in self.runs if r.get("runId") == source_run_id), None)
            if base_run is None:
                raise ApiError(404, "来源运行记录不存在")
            raw_outputs = base_run.get("nodeOutputs")
            base_outputs = (
                {k: v for k, v in raw_outputs.items()
                 if isinstance(k, str) and isinstance(v, str)}
                if isinstance(raw_outputs, dict) else {}
            )
            base_input = base_run.get("input") if isinstance(base_run.get("input"), str) else ""
            order, incoming = self._workflow_order(nodes)
            node_map = {n.get("id"): n for n in nodes}
            index_of = {nid_i: idx for idx, nid_i in enumerate(order)}
            upstream = sorted(
                (src for src in incoming.get(nid, []) if src in node_map),
                key=lambda src: index_of[src],
            )
            missing = [src for src in upstream if src not in base_outputs]
            if missing:
                raise ApiError(409, f"上游节点 {'、'.join(missing)} 在该运行中没有输出快照，无法重跑")
            plan, node_map, _prompt_map, _member_map, _model_map = self._build_plan(
                nodes, order, incoming, only_ids={nid}
            )
            item = plan[0]
        outputs = {src: base_outputs[src] for src in item["sources"] if src in base_outputs}
        messages, input_prompt = _prepare_node_messages(item, base_input, outputs, node_map)

        run_id = (
            f"run-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(2)}"
        )
        record: dict = {
            "runId": run_id,
            "startedAt": _now_iso(),
            "endedAt": None,
            "status": "running",
            "kind": "node-rerun",
            "sourceRunId": source_run_id,
            "rerunNodeId": nid,
            "input": base_input,
            "output": "",
            "error": "",
            "events": [],
            "steps": [],
            "nodeOutputs": {},
            "nodeHashes": {nid: item["hash"]},
        }
        cancel_event = threading.Event()
        with self.lock:
            self._run_cancels[run_id] = cancel_event
            self.runs.append(record)
            self._save_runs()

        def release_cancel() -> None:
            with self.lock:
                self._run_cancels.pop(run_id, None)

        def record_event(event: dict) -> None:
            with self.lock:
                stored = {"seq": len(record["events"]) + 1, **event}
                record["events"].append(stored)
                self._save_runs()

        def finish(status: str, *, output: str = "", error: str = "") -> None:
            with self.lock:
                record["status"] = status
                record["endedAt"] = _now_iso()
                record["output"] = output
                record["error"] = error
                self._save_runs()

        tool_trace: list[dict] = []
        try:
            reply, latency_ms, iteration_outputs = self._run_node_iterations(
                item, messages, nid, tool_trace, record_event, None, cancel_event
            )
            if cancel_event.is_set():
                raise ApiError(409, "运行已取消")
        except ApiError as exc:
            cancelled = cancel_event.is_set()
            message = "运行已取消" if cancelled else f"节点 {nid} 重跑失败：{exc.message}"
            finish("cancelled" if cancelled else "failed", error=message)
            release_cancel()
            failed = ApiError(409 if cancelled else exc.status, message)
            setattr(failed, "runId", run_id)
            raise failed from exc
        except Exception:
            finish("failed", error="服务器内部错误")
            release_cancel()
            raise
        step = {
            "id": nid,
            "memberId": item["role"],
            "inputPrompt": input_prompt,
            "outputPrompt": reply,
            "latencyMs": latency_ms,
            "toolCalls": tool_trace,
        }
        if len(iteration_outputs) > 1:
            step["iterations"] = iteration_outputs
            step["loopCount"] = len(iteration_outputs)
        with self.lock:
            record["nodeOutputs"] = {nid: reply}
            record["steps"] = [step]
        finish("success", output=reply)
        release_cancel()
        return {
            "ok": True, "runId": run_id, "sourceRunId": source_run_id,
            "nodeId": nid, "output": reply, "endedAt": record["endedAt"],
            "steps": [step],
        }

    def _run_node_iterations(
        self, item: dict, messages: list, nid: str, tool_trace: list,
        record_event, on_event=None, cancel_event=None,
    ) -> tuple[str, int, list[str]]:
        """执行节点的固定次数循环：后续迭代会把上一次输出附加上下文。"""
        loop_count = max(1, min(MAX_NODE_LOOP, int(item.get("loopCount") or 1)))
        base_messages = copy.deepcopy(messages)
        iteration_outputs: list[str] = []
        prev_output = ""
        total_latency_ms = 0
        for iteration in range(1, loop_count + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise ApiError(409, "运行已取消")
            iter_messages = copy.deepcopy(base_messages)
            if iteration > 1:
                hint = f"【上一次迭代结果】\n{prev_output}"
                user_idx = next(
                    (i for i in range(len(iter_messages) - 1, -1, -1)
                     if iter_messages[i].get("role") == "user"),
                    None,
                )
                if user_idx is not None:
                    content = iter_messages[user_idx].get("content") or ""
                    iter_messages[user_idx]["content"] = f"{content}\n\n{hint}" if content else hint
                else:
                    iter_messages.append({"role": "user", "content": hint})
            reply, latency_ms = self._run_node_loop(
                item, iter_messages, nid, tool_trace, record_event, on_event, cancel_event,
                iteration=iteration,
            )
            prev_output = reply
            total_latency_ms += latency_ms
            iteration_outputs.append(reply)
        return prev_output, total_latency_ms, iteration_outputs

    def _call_model(
        self,
        item: dict,
        messages: list,
        nid: str,
        round_index: int,
        record_event,
        *,
        tools: list | None = None,
        cancel_event=None,
        iteration: int = 1,
    ) -> dict:
        """发起一次模型调用（失败时按节点 maxRetries 自动重试），并记入运行事件时间线。"""
        snapshot = copy.deepcopy(messages)
        retries = int(item.get("maxRetries") or 0)
        attempt = 0
        while True:
            attempt += 1
            started_at = _now_iso()
            started = time.monotonic()
            try:
                result = chat_run(
                    item["model"], item["apiKey"], messages,
                    max_tokens=item["maxTokens"], tools=tools,
                )
            except ApiError as exc:
                cancelled = cancel_event is not None and cancel_event.is_set()
                retryable = (
                    (exc.status == 429 or exc.status >= 500)
                    and "API 密钥" not in exc.message
                )
                will_retry = retryable and not cancelled and attempt <= retries
                failed_event = {
                    "type": "model_call", "at": started_at,
                    "nodeId": nid, "memberId": item["role"], "round": round_index,
                    "model": item["model"], "input": snapshot, "reasoning": "",
                    "output": "", "ok": False, "error": exc.message,
                    "attempt": attempt, "willRetry": will_retry,
                    "latencyMs": int((time.monotonic() - started) * 1000),
                }
                if iteration > 1:
                    failed_event["iteration"] = iteration
                record_event(failed_event)
                if will_retry:
                    delay = RETRY_BASE_DELAY * attempt
                    if cancel_event is not None:
                        cancel_event.wait(delay)
                        if cancel_event.is_set():
                            raise ApiError(409, "运行已取消")
                    else:
                        time.sleep(delay)
                    continue
                raise
            ok_event = {
                "type": "model_call", "at": started_at,
                "nodeId": nid, "memberId": item["role"], "round": round_index,
                "model": item["model"], "input": snapshot,
                "reasoning": result.get("reasoning", ""), "output": result.get("content", ""),
                "ok": True, "error": "", "attempt": attempt, "willRetry": False,
                "latencyMs": result["latencyMs"],
            }
            if iteration > 1:
                ok_event["iteration"] = iteration
            record_event(ok_event)
            return result

    def _run_node_loop(self, item: dict, messages: list, nid: str, tool_trace: list, record_event, on_event=None, cancel_event=None, iteration: int = 1) -> tuple[str, int]:
        """节点内 agent 循环：无工具时单次调用；绑定工具时执行 tool_calls 直到模型给出最终回复。"""
        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise ApiError(409, "运行已取消")

        check_cancelled()
        tools = item.get("tools") or []
        started = time.monotonic()
        if not tools:
            result = self._call_model(
                item, messages, nid, 1, record_event, cancel_event=cancel_event,
                iteration=iteration,
            )
            return result["reply"], result["latencyMs"]

        allowed = {t["function"]["name"] for t in tools}
        max_rounds = item.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS)
        for round_index in range(1, max_rounds + 1):
            check_cancelled()
            result = self._call_model(
                item, messages, nid, round_index, record_event, tools=tools,
                cancel_event=cancel_event, iteration=iteration,
            )
            tool_calls = result["toolCalls"]
            if not tool_calls:
                reply = result["reply"]
                if not reply:
                    raise ApiError(502, "模型未返回有效回复")
                return reply, int((time.monotonic() - started) * 1000)
            messages.append({
                "role": "assistant",
                "content": result["content"] or None,
                "tool_calls": tool_calls,
            })
            for call in tool_calls:
                check_cancelled()
                call = call if isinstance(call, dict) else {}
                call_id = str(call.get("id") or f"call-{round_index}-{len(tool_trace) + 1}")
                fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                name = str(fn.get("name") or "")
                arguments = fn.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
                if on_event:
                    on_event({
                        "type": "node_tool_call", "id": nid, "memberId": item["role"],
                        "round": round_index, "callId": call_id,
                        "name": name, "arguments": arguments,
                    })
                tool_started = time.monotonic()
                tool_started_at = _now_iso()
                ok = True
                error = ""
                if name not in allowed:
                    ok = False
                    error = f"工具「{name}」未绑定到当前节点"
                    output = error
                else:
                    try:
                        output = tool_registry.execute(name, arguments)
                    except tool_registry.ToolError as exc:
                        ok = False
                        error = str(exc)
                        output = f"工具执行失败：{error}"
                tool_latency = int((time.monotonic() - tool_started) * 1000)
                messages.append({"role": "tool", "tool_call_id": call_id, "content": output})
                entry = {
                    "round": round_index,
                    "callId": call_id,
                    "name": name,
                    "arguments": arguments,
                    "result": output,
                    "ok": ok,
                    "latencyMs": tool_latency,
                }
                if error:
                    entry["error"] = error
                tool_trace.append(entry)
                record_event({
                    "type": "tool_call", "at": tool_started_at,
                    "nodeId": nid, "memberId": item["role"], "round": round_index,
                    **(({"iteration": iteration} if iteration > 1 else {})),
                    "callId": call_id, "name": name, "input": arguments,
                    "output": output, "ok": ok, "error": error, "latencyMs": tool_latency,
                })
                if on_event:
                    event = {
                        "type": "node_tool_result", "id": nid, "memberId": item["role"],
                        "round": round_index, "callId": call_id, "name": name, "ok": ok,
                        "result": output, "latencyMs": tool_latency,
                    }
                    if error:
                        event["error"] = error
                    on_event(event)
        raise ApiError(502, f"工具调用超过最大轮数（{max_rounds} 轮），已终止")


class Handler(BaseHTTPRequestHandler):
    server_version = "PromptAtelier/1.0"

    @property
    def store(self) -> Store:
        return self.server.store  # type: ignore[attr-defined]

    # ---------- helpers ----------
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_len)
        except ValueError:
            raise ApiError(400, "无效的请求长度")
        if length == 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ApiError(413, "请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        return data

    def _serve_static(self, path: str) -> None:
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in target.parents and target != WEB_DIR.resolve():
            raise ApiError(404, "资源不存在")
        if not target.is_file():
            raise ApiError(404, "资源不存在")
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            mime += "; charset=utf-8"
        self._send(200, target.read_bytes(), mime)

    def _stream_workflow_run(self, payload: dict) -> None:
        started = False
        write_lock = threading.Lock()

        def write_event(event: dict) -> None:
            nonlocal started
            with write_lock:
                if not started:
                    started = True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()

        try:
            result = self.store.run_workflow(payload, on_event=write_event)
        except ApiError as exc:
            if not started:
                self._send_json(exc.status, {"error": exc.message})
            else:
                write_event({
                    "type": "error", "error": exc.message,
                    "runId": getattr(exc, "runId", None),
                })
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            if not started:
                self._send_json(500, {"error": "服务器内部错误"})
            else:
                write_event({"type": "error", "error": "服务器内部错误"})
            return
        write_event({"type": "done", **result})

    def _stream_workflow_batch(self, payload: dict) -> None:
        started = False
        write_lock = threading.Lock()

        def write_event(event: dict) -> None:
            nonlocal started
            with write_lock:
                if not started:
                    started = True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()

        try:
            result = self.store.run_batch(payload, on_event=write_event)
        except ApiError as exc:
            if not started:
                self._send_json(exc.status, {"error": exc.message})
            else:
                write_event({"type": "batch_done", "ok": False, "error": exc.message})
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            if not started:
                self._send_json(500, {"error": "服务器内部错误"})
            else:
                write_event({"type": "batch_done", "ok": False, "error": "服务器内部错误"})
            return
        write_event({"type": "batch_done", **result})

    def _dispatch(self, method: str, path: str) -> None:
        segs = [unquote(s) for s in path.strip("/").split("/") if s]
        resource = segs[1] if len(segs) > 1 else ""
        name = segs[2] if len(segs) > 2 else None
        action = segs[3] if len(segs) > 3 else None
        payload = self._read_json() if method in ("POST", "PUT") else {}

        if resource == "models":
            if method == "POST" and name == "test":
                return self._send_json(200, self.store.test_model(payload))
            if method == "POST" and name is None:
                return self._send_json(200, self.store.add_model(payload))
            if method == "PUT" and name is not None:
                return self._send_json(200, self.store.update_model(name, payload))
            if method == "DELETE" and name is not None:
                return self._send_json(200, self.store.delete_model(name))
        elif resource == "prompts":
            if method == "POST" and name is None:
                return self._send_json(200, self.store.add_prompt(payload))
            if method == "PUT" and name is not None:
                return self._send_json(200, self.store.update_prompt(name, payload))
            if method == "DELETE" and name is not None:
                return self._send_json(200, self.store.delete_prompt(name))
        elif resource == "members":
            if method == "POST" and name is None:
                return self._send_json(200, self.store.add_member(payload))
            if method == "PUT" and name is not None:
                return self._send_json(200, self.store.update_member(name, payload))
            if method == "DELETE" and name is not None:
                return self._send_json(200, self.store.delete_member(name))
        elif resource == "workflow":
            if method == "POST" and name is None:
                return self._send_json(200, self.store.add_node(payload))
            if method == "POST" and name == "run" and action is None:
                return self._send_json(200, self.store.run_workflow(payload))
            if method == "POST" and name == "run" and action == "stream":
                return self._stream_workflow_run(payload)
            if method == "POST" and name == "batch" and action is None:
                return self._send_json(200, self.store.run_batch(payload))
            if method == "POST" and name == "batch" and action == "stream":
                return self._stream_workflow_batch(payload)
            if method == "POST" and name == "cancel" and action is None:
                return self._send_json(200, self.store.cancel_run(payload))
            if method == "POST" and name == "import" and action is None:
                return self._send_json(200, self.store.import_workflow(payload))
            if method == "POST" and name == "import-node" and action is None:
                return self._send_json(200, self.store.import_node(payload))
            if method == "POST" and name is not None and action == "copy":
                return self._send_json(200, self.store.duplicate_node(name))
            if method == "POST" and name is not None and action == "rerun":
                return self._send_json(200, self.store.rerun_node(name, payload))
            if method == "PUT" and name is not None and action is None:
                return self._send_json(200, self.store.update_node(name, payload))
            if method == "DELETE" and name is not None and action is None:
                return self._send_json(200, self.store.delete_node(name))
        elif resource == "templates":
            if method == "POST" and name is None:
                return self._send_json(200, self.store.save_template(payload))
            if method == "POST" and name is not None and action == "apply":
                return self._send_json(200, self.store.apply_template(name))
            if method == "DELETE" and name is not None and action is None:
                return self._send_json(200, self.store.delete_template(name))
        elif resource == "versions":
            if method == "POST" and name is None:
                return self._send_json(200, self.store.create_version(payload))
            if method == "POST" and name is not None and action == "rollback":
                return self._send_json(200, self.store.rollback_version(name))
            if method == "DELETE" and name is not None and action is None:
                return self._send_json(200, self.store.delete_version(name))
        raise ApiError(404, "接口不存在")

    def _handle_api(self, method: str) -> None:
        path = urlsplit(self.path).path
        try:
            if method == "GET":
                if path == "/api/state":
                    self._send_json(200, self.store.snapshot())
                    return
                if path == "/api/log":
                    self._send_json(200, self.store.runs_snapshot())
                    return
                if path == "/api/tools":
                    self._send_json(200, tool_registry.describe_tools())
                    return
                if path == "/api/templates":
                    self._send_json(200, self.store.templates_snapshot())
                    return
                if path == "/api/versions":
                    self._send_json(200, self.store.versions_snapshot())
                    return
                if path == "/api/workflow/export":
                    self._send_json(200, self.store.export_workflow())
                    return
                if path == "/api/batches":
                    self._send_json(200, self.store.batches_snapshot())
                    return
                raise ApiError(404, "接口不存在")
            if not path.startswith("/api/"):
                raise ApiError(404, "接口不存在")
            self._dispatch(method, path)
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self._send_json(500, {"error": "服务器内部错误"})

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._handle_api("GET")
            return
        try:
            self._serve_static(path)
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})

    def do_POST(self):  # noqa: N802
        self._handle_api("POST")

    def do_PUT(self):  # noqa: N802
        self._handle_api("PUT")

    def do_DELETE(self):  # noqa: N802
        self._handle_api("DELETE")

    def log_message(self, fmt, *args):  # noqa: A003
        return


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, store: Store):
        super().__init__(addr, Handler)
        self.store = store


def main() -> None:
    parser = argparse.ArgumentParser(description="提示词工程工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", default=str(DEFAULT_DATA_FILE))
    parser.add_argument("--log", default=None)
    args = parser.parse_args()

    store = Store(Path(args.data), Path(args.log) if args.log else None)
    server = AppServer((args.host, args.port), store)
    print(f"Prompt Atelier running at http://{args.host}:{args.port}", flush=True)
    print(f"Data file: {store.path.resolve()}", flush=True)
    print(f"Log file: {store.log_path.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
