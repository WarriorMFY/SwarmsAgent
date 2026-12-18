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
import secrets
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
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
DEFAULT_TASK_MAX_TOKENS = 10000
DEFAULT_TOOL_MAX_ROUNDS = 8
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
    return changed


def _normalize_node_links(items: list) -> bool:
    """为缺少 from/to 字段的节点补 None，表示不连接 UserInput/ShowUser。"""
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in ("from", "to"):
            if key not in item:
                item[key] = None
                changed = True
    return changed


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
        self.lock = threading.RLock()
        self._test_tokens: dict[str, dict] = {}
        self.data = self._load()
        self.runs: list[dict] = self._load_runs()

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
        raw_from = payload.get("from", existing.get("from") if existing else None)
        from_id = None if raw_from in (None, "") else raw_from
        if from_id is not None:
            if not isinstance(from_id, str) or (from_id != USER_INPUT and from_id not in node_ids):
                raise ApiError(400, "from 必须为空、UserInput 或已存在的节点 ID")
            if from_id == self_id:
                raise ApiError(400, "节点不能引用自身")
        raw_to = payload.get("to", existing.get("to") if existing else None)
        to_id = None if raw_to in (None, "") else raw_to
        if to_id is not None:
            if not isinstance(to_id, str) or (to_id != SHOW_USER and to_id not in node_ids):
                raise ApiError(400, "to 必须为空、ShowUser 或已存在的节点 ID")
            if to_id == self_id:
                raise ApiError(400, "节点不能引用自身")
        if from_id is not None and from_id == to_id:
            raise ApiError(400, "from 与 to 不能相同")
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
        return {
            "memberId": member_id,
            "nodePromptIds": node_prompt_ids,
            "taskMaxTokens": raw_budget,
            "toolNames": tool_names,
            "toolMaxRounds": raw_rounds,
            "from": from_id,
            "to": to_id,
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
    def add_node(self, payload: dict) -> dict:
        with self.lock:
            fields = self._validate_node(payload)
            fields = self._apply_node_prompt_content(fields, payload)
            used = {n.get("id") for n in self.data["workflow"]}
            n = 1
            while f"node-{n}" in used:
                n += 1
            self.data["workflow"].append({"id": f"node-{n}", **fields})
            return self._commit()

    def update_node(self, nid: str, payload: dict) -> dict:
        with self.lock:
            node = self._find_node(nid)
            if node is None:
                raise ApiError(404, "节点不存在")
            fields = self._validate_node(payload, existing=node)
            fields = self._apply_node_prompt_content(fields, payload)
            node.clear()
            node.update({"id": nid, **fields})
            return self._commit()

    def delete_node(self, nid: str) -> dict:
        with self.lock:
            node = self._find_node(nid)
            if node is None:
                raise ApiError(404, "节点不存在")
            refs = [
                n.get("id")
                for n in self.data["workflow"]
                if n is not node and (n.get("from") == nid or n.get("to") == nid)
            ]
            if refs:
                raise ApiError(409, f"节点正被节点 {'、'.join(refs)} 引用，请先调整工作流")
            self.data["workflow"] = [n for n in self.data["workflow"] if n is not node]
            return self._commit()

    # ---------- workflow run ----------
    def _workflow_order(self, nodes: list[dict]):
        """按拓扑序返回节点 ID 列表，以及每个节点的上游节点 ID 列表。"""
        ids = [n.get("id") for n in nodes]
        id_set = set(ids)
        indegree = {nid: 0 for nid in ids}
        adjacency = {nid: [] for nid in ids}
        incoming = {nid: [] for nid in ids}
        seen = set()
        for node in nodes:
            nid = node.get("id")
            pairs = []
            frm = node.get("from")
            if frm in id_set:
                pairs.append((frm, nid))
            to = node.get("to")
            if to in id_set:
                pairs.append((nid, to))
            for src, dst in pairs:
                if (src, dst) in seen:
                    continue
                seen.add((src, dst))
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

    def run_workflow(self, payload: dict, on_event=None) -> dict:
        raw_input = payload.get("input")
        if raw_input is None:
            user_input = ""
        elif isinstance(raw_input, str):
            user_input = raw_input.strip()
        else:
            raise ApiError(400, "输入提示词必须是文本")
        with self.lock:
            nodes = copy.deepcopy(self.data["workflow"])
            if not nodes:
                raise ApiError(400, "工作流中尚无节点，无法运行")
            order, incoming = self._workflow_order(nodes)
            node_map = {n.get("id"): n for n in nodes}
            prompt_map = {p.get("id"): p.get("content") or "" for p in self.data["prompts"]}
            member_map = {m.get("role"): m for m in self.data["members"]}
            model_map = {m.get("name"): m for m in self.data["models"]}
            plan = []
            available_tools = set(tool_registry.tool_names())
            for nid in order:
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
                    "sources": [src for src in incoming.get(nid, []) if src in node_map],
                    "useUserInput": node.get("from") == USER_INPUT,
                })

        run_id = (
            f"run-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(2)}"
        )
        record: dict = {
            "runId": run_id,
            "startedAt": _now_iso(),
            "endedAt": None,
            "status": "running",
            "input": user_input,
            "output": "",
            "error": "",
            "events": [],
        }
        with self.lock:
            self.runs.append(record)
            self._save_runs()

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
        steps = []
        total = len(plan)
        if on_event:
            on_event({
                "type": "start", "runId": run_id, "startedAt": record["startedAt"],
                "input": user_input, "order": [item["id"] for item in plan], "total": total,
            })
        try:
            for index, item in enumerate(plan, start=1):
                nid = item["id"]
                input_parts = []
                if item["useUserInput"] and user_input:
                    input_parts.append(user_input)
                input_parts.extend(outputs[src] for src in item["sources"] if src in outputs)
                node_input = "\n\n".join(input_parts)
                messages = []
                if item["system"]:
                    messages.append({"role": "system", "content": item["system"]})
                if node_input:
                    messages.append({"role": "user", "content": node_input})
                if not messages:
                    messages.append({"role": "user", "content": ""})
                input_prompt = "\n\n".join(p for p in (item["system"], node_input) if p)
                if on_event:
                    on_event({
                        "type": "node_start", "runId": run_id, "id": nid,
                        "memberId": item["role"], "index": index, "total": total,
                    })
                node_started = time.monotonic()
                tool_trace: list[dict] = []
                try:
                    reply, latency_ms = self._run_node_loop(
                        item, messages, nid, tool_trace, record_event, on_event
                    )
                except ApiError as exc:
                    failure_latency = int((time.monotonic() - node_started) * 1000)
                    if on_event:
                        on_event({
                            "type": "node_error", "runId": run_id, "id": nid,
                            "memberId": item["role"], "index": index, "total": total,
                            "error": exc.message, "latencyMs": failure_latency,
                            "toolCalls": tool_trace,
                        })
                    raise ApiError(exc.status, f"节点 {nid} 运行失败：{exc.message}")
                outputs[nid] = reply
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
                steps.append(step)
                if on_event:
                    on_event({
                        "type": "node_done", "runId": run_id, "id": nid,
                        "memberId": item["role"], "index": index, "total": total,
                        "outputPrompt": reply, "latencyMs": latency_ms,
                        "toolCalls": tool_trace,
                    })

            leaves = [nid for nid in order if node_map[nid].get("to") == SHOW_USER]
            if not leaves:
                # 未连接 ShowUser：结果仅在运行记录展示，按无下游的终端节点汇总
                leaves = [
                    nid for nid in order
                    if nid in outputs and not any(
                        other is not node_map[nid]
                        and (other.get("from") == nid or other.get("to") == nid)
                        for other in nodes
                    )
                ]
            final_output = "\n\n".join(outputs[nid] for nid in leaves if nid in outputs)
        except ApiError as exc:
            finish_run("failed", error=exc.message)
            setattr(exc, "runId", run_id)
            raise
        except Exception:
            finish_run("failed", error="服务器内部错误")
            raise
        finish_run("success", output=final_output)
        return {
            "ok": True, "runId": run_id, "output": final_output,
            "endedAt": record["endedAt"], "steps": steps,
        }

    def _call_model(
        self,
        item: dict,
        messages: list,
        nid: str,
        round_index: int,
        record_event,
        *,
        tools: list | None = None,
    ) -> dict:
        """发起一次模型调用，并把输入-思考-输出记入运行事件时间线。"""
        snapshot = copy.deepcopy(messages)
        started_at = _now_iso()
        started = time.monotonic()
        try:
            result = chat_run(
                item["model"], item["apiKey"], messages,
                max_tokens=item["maxTokens"], tools=tools,
            )
        except ApiError as exc:
            record_event({
                "type": "model_call", "at": started_at,
                "nodeId": nid, "memberId": item["role"], "round": round_index,
                "model": item["model"], "input": snapshot, "reasoning": "",
                "output": "", "ok": False, "error": exc.message,
                "latencyMs": int((time.monotonic() - started) * 1000),
            })
            raise
        record_event({
            "type": "model_call", "at": started_at,
            "nodeId": nid, "memberId": item["role"], "round": round_index,
            "model": item["model"], "input": snapshot,
            "reasoning": result.get("reasoning", ""), "output": result.get("content", ""),
            "ok": True, "error": "", "latencyMs": result["latencyMs"],
        })
        return result

    def _run_node_loop(self, item: dict, messages: list, nid: str, tool_trace: list, record_event, on_event=None) -> tuple[str, int]:
        """节点内 agent 循环：无工具时单次调用；绑定工具时执行 tool_calls 直到模型给出最终回复。"""
        tools = item.get("tools") or []
        started = time.monotonic()
        if not tools:
            result = self._call_model(item, messages, nid, 1, record_event)
            return result["reply"], result["latencyMs"]

        allowed = {t["function"]["name"] for t in tools}
        max_rounds = item.get("toolMaxRounds", DEFAULT_TOOL_MAX_ROUNDS)
        for round_index in range(1, max_rounds + 1):
            result = self._call_model(
                item, messages, nid, round_index, record_event, tools=tools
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

        def write_event(event: dict) -> None:
            nonlocal started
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
            if method == "PUT" and name is not None and action is None:
                return self._send_json(200, self.store.update_node(name, payload))
            if method == "DELETE" and name is not None and action is None:
                return self._send_json(200, self.store.delete_node(name))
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
