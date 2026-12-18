"""接口与持久化自测：python tests/test_app.py"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server.py"


class MockLLMHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        auth = self.headers.get("Authorization", "")
        model = payload.get("model", "")
        if hasattr(self.server, "requests"):
            self.server.requests.append(payload)

        messages = payload.get("messages") or []
        last_user = ""
        if isinstance(messages, list):
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    last_user = str(msg.get("content") or "")
                    break

        def reply(status, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        if auth != "Bearer sk-valid-key" and not auth.startswith("Bearer sk-"):
            return reply(401, {"error": {"message": "invalid api key"}})
        if auth == "Bearer sk-invalid":
            return reply(401, {"error": {"message": "Authentication Fails, invalid api key"}})
        if getattr(self.server, "fail_model", None) == model:
            return reply(500, {"error": {"message": "model failure injected"}})
        if getattr(self.server, "flaky_remaining", 0) > 0:
            self.server.flaky_remaining -= 1
            return reply(500, {"error": {"message": "transient failure injected"}})
        if (model == "slow-run" and not payload.get("tools")
                and last_user != "请只回复两个字：通过"):
            time.sleep(1.2)
        if model == "empty-reply":
            return reply(200, {"model": model, "choices": [{"message": {"content": ""}}]})
        if model == "parallel-probe" and getattr(self.server, "barrier", None) is not None:
            try:
                self.server.barrier.wait(timeout=2)
            except threading.BrokenBarrierError:
                return reply(500, {"error": {"message": "parallel barrier timeout"}})
        if model == "broken-json":
            body = b"not-json"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        tools = payload.get("tools")
        if tools:
            if str(model).startswith("no-fc"):
                return reply(400, {"error": {"message": "This model does not support tools"}})
            tool_messages = [
                m for m in (messages if isinstance(messages, list) else [])
                if isinstance(m, dict) and m.get("role") == "tool"
            ]
            if tool_messages and model != "loop-forever":
                last_tool = str(tool_messages[-1].get("content") or "")
                return reply(200, {
                    "model": model,
                    "choices": [{
                        "message": {"role": "assistant", "content": f"工具结果：{last_tool}"},
                        "finish_reason": "stop",
                    }],
                })
            fn_name = tools[0]["function"]["name"]
            if model == "bad-tool" and fn_name != "function_call_probe":
                fn_name = "unregistered_tool"
            if fn_name == "ReadFile":
                read_path = "../outside.txt" if model == "read-outside" else "sample.txt"
                arguments = json.dumps({"path": read_path})
            elif fn_name == "WriteFile":
                write_path = "../outside.txt" if model == "read-outside" else "result.txt"
                arguments = json.dumps({"path": write_path, "content": "工具写入结果"})
            elif fn_name == "calculator":
                arguments = json.dumps({"expression": "(3+5)*2"})
            elif fn_name == "count_text":
                arguments = json.dumps({"text": "hello world"})
            else:
                arguments = "{}"
            return reply(200, {
                "model": model,
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_mock_1",
                            "type": "function",
                            "function": {"name": fn_name, "arguments": arguments},
                        }],
                    },
                    "finish_reason": "tool_calls",
                }],
            })
        reply_text = "通过" if last_user == "请只回复两个字：通过" or not last_user else (
            "回复[" + " / ".join(
                str(m.get("content") or "") for m in messages
                if isinstance(m, dict) and m.get("role") == "system"
            ) + "]:" + last_user
            if any(isinstance(m, dict) and m.get("role") == "system" for m in messages)
            else "回复:" + last_user
        )
        message = {"role": "assistant", "content": reply_text}
        if model == "reasoner":
            message["reasoning_content"] = "这是模型的思考过程"
        return reply(200, {
            "model": model,
            "choices": [{"message": message}],
            "usage": {"total_tokens": 58},
        })

    def log_message(self, *args):  # noqa: D401
        return


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, port: int):
        self.port = port

    def req(self, method: str, path: str, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        path = quote(path, safe="/%?=&")
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = raw.decode("utf-8", errors="replace")
        return res.status, parsed


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_file = Path(self.tmpdir.name) / "data.json"
        self.mock_server = ThreadingHTTPServer(("127.0.0.1", 0), MockLLMHandler)
        self.mock_server.requests = []
        self.mock_port = self.mock_server.server_address[1]
        self.mock_thread = threading.Thread(target=self.mock_server.serve_forever, daemon=True)
        self.mock_thread.start()
        self.port = free_port()
        self.proc = self._start(self.port, self.data_file)
        self.c = Client(self.port)

    def _start(self, port: int, data_file: Path):
        env = os.environ.copy()
        env["WF_MODEL_TEST_URL"] = f"http://127.0.0.1:{self.mock_port}/chat/completions"
        env["WF_MODEL_TEST_TIMEOUT"] = "5"
        env["WF_MODEL_RUN_TIMEOUT"] = "5"
        env["WF_READ_FILE_ROOT"] = str(Path(data_file).resolve().parent)
        proc = subprocess.Popen(
            [sys.executable, str(SERVER), "--port", str(port), "--data", str(data_file)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT),
            env=env,
        )
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                status, _ = Client(port).req("GET", "/api/state")
                if status == 200:
                    return proc
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("server failed to start")

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        for stream in (self.proc.stdout, self.proc.stderr) if self.proc else ():
            if stream:
                stream.close()
        self.mock_server.shutdown()
        self.mock_server.server_close()
        self.tmpdir.cleanup()

    # ---------- helpers ----------
    def run_model_test(self, name="deepseek-flash", key="sk-valid-key"):
        return self.c.req("POST", "/api/models/test", {"name": name, "key": key})

    def add_model(self, name="deepseek-flash", key="sk-valid-key", token=None):
        if token is None:
            status, data = self.run_model_test(name, key)
            if status != 200:
                return status, data
            token = data["testToken"]
        return self.c.req("POST", "/api/models", {"name": name, "key": key, "testToken": token})

    def update_model(self, old_name, name, key):
        status, data = self.run_model_test(name, key)
        if status != 200:
            return status, data
        return self.c.req("PUT", f"/api/models/{old_name}", {
            "name": name, "key": key, "testToken": data["testToken"],
        })

    def add_prompt(self, content="你是导演"):
        return self.c.req("POST", "/api/prompts", {"content": content})

    def add_member(self, role="导演", prompt_ids=None, model="deepseek-flash"):
        return self.c.req("POST", "/api/members", {
            "role": role,
            "rolePrompts": prompt_ids or [],
            "modelId": model,
        })

    # ---------- tests ----------
    def test_static_and_empty_state(self):
        status, html = self.c.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("ATELIER", html)
        status, css = self.c.req("GET", "/style.css")
        self.assertEqual(status, 200)
        self.assertIn("--gold", css)
        status, js = self.c.req("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertIn("/api/state", js)
        self.assertIn("timeline-toolbar", js)
        self.assertIn("timelineRegionHTML", js)
        self.assertIn("buildRunReportMarkdown", js)
        self.assertIn("export-run-md", js)
        self.assertIn("open-templates", js)
        self.assertIn("apply-template", js)
        self.assertIn("rollback-version", js)
        self.assertIn("export-workflow", js)
        self.assertIn("submit-import-node", js)
        self.assertIn("export-node", js)
        self.assertIn("open-batch", js)
        self.assertIn("startBatchRun", js)
        self.assertIn("buildBatchReportMarkdown", js)
        self.assertIn("export-batch-md", js)
        self.assertIn("open-diff", js)
        self.assertIn("diffRunsHTML", js)
        self.assertIn("buildDiffMarkdown", js)
        status, state = self.c.req("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state, {"prompts": [], "models": [], "members": [], "workflow": []})
        # 路径穿越防护
        status, _ = self.c.req("GET", "/../data.json")
        self.assertEqual(status, 404)

    def test_connectivity_gate_for_adding_model(self):
        # 未经测试直接添加应被拒绝
        status, err = self.c.req("POST", "/api/models", {
            "name": "deepseek-flash", "key": "sk-valid-key",
        })
        self.assertEqual(status, 400)
        self.assertIn("连通测试", err["error"])
        self.c.req("POST", "/api/models", {
            "name": "deepseek-flash", "key": "sk-valid-key", "testToken": "forged-token",
        })[0]
        self.assertEqual(self.c.req("GET", "/api/state")[1]["models"], [])

        # 密钥无效导致连通测试失败，且不签发令牌
        status, err = self.run_model_test("deepseek-flash", "sk-invalid")
        self.assertEqual(status, 502)
        self.assertIn("API 密钥无效", err["error"])
        self.assertIn("HTTP 401", err["error"])

        # 无有效回复 / 返回格式异常 也判定失败
        status, err = self.run_model_test("empty-reply", "sk-valid-key")
        self.assertEqual(status, 502)
        self.assertIn("未返回有效回复", err["error"])
        status, err = self.run_model_test("broken-json", "sk-valid-key")
        self.assertEqual(status, 502)
        self.assertIn("格式异常", err["error"])

        # 缺少字段
        status, _ = self.c.req("POST", "/api/models/test", {"name": "deepseek-flash", "key": "  "})
        self.assertEqual(status, 400)

        # 测试通过 -> 返回回复与一次性令牌
        status, result = self.run_model_test("deepseek-flash", "sk-valid-key")
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(result["reply"], "通过")
        self.assertEqual(result["prompt"], "请只回复两个字：通过")
        self.assertIsInstance(result["latencyMs"], int)
        self.assertTrue(result["supportsFunctionCall"])
        token = result["testToken"]
        self.assertTrue(token)

        # 令牌与名称/密钥绑定：换了密钥不能复用
        status, err = self.add_model("deepseek-flash", "sk-other", token=token)
        self.assertEqual(status, 400)
        self.assertIn("变更", err["error"])
        # 令牌不能跨模型名称使用
        status, err = self.add_model("deepseek-pro", "sk-valid-key", token=token)
        self.assertEqual(status, 400)

        # 正确的令牌可以添加一次
        status, state = self.add_model("deepseek-flash", "sk-valid-key", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(state["models"]), 1)

        # 令牌一次性：删除模型后也不能重复使用旧令牌
        self.c.req("DELETE", "/api/models/deepseek-flash")
        status, err = self.add_model("deepseek-flash", "sk-valid-key", token=token)
        self.assertEqual(status, 400)
        self.assertIn("连通测试", err["error"])
        self.assertEqual(self.c.req("GET", "/api/state")[1]["models"], [])

    def test_model_crud_and_validation(self):
        status, _ = self.add_model(name="", key="k")
        self.assertEqual(status, 400)
        status, _ = self.add_model(name="m1", key="   ")
        self.assertEqual(status, 400)
        status, state = self.add_model("deepseek-flash", "sk-abcdef123456")
        self.assertEqual(status, 200)
        self.assertEqual(state["models"][0], {
            "name": "deepseek-flash", "key": "sk-abcdef123456", "supportsFunctionCall": True,
        })
        status, err = self.add_model("deepseek-flash", "sk-other")
        self.assertEqual(status, 409)
        self.assertIn("已存在", err["error"])
        # 未修改名称与密钥时不需重新测试
        status, state = self.c.req("PUT", "/api/models/deepseek-flash", {
            "name": "deepseek-flash", "key": "sk-abcdef123456",
        })
        self.assertEqual(status, 200)
        # 配置未变但重新测试后，可凭令牌刷新能力标记
        status, retest = self.run_model_test("deepseek-flash", "sk-abcdef123456")
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/models/deepseek-flash", {
            "name": "deepseek-flash", "key": "sk-abcdef123456", "testToken": retest["testToken"],
        })
        self.assertEqual(status, 200)
        self.assertTrue(state["models"][0]["supportsFunctionCall"])
        # 修改配置需先通过连通测试
        status, err = self.c.req("PUT", "/api/models/deepseek-flash", {"name": "deepseek-v3", "key": "sk-new"})
        self.assertEqual(status, 400)
        self.assertIn("连通测试", err["error"])
        status, state = self.update_model("deepseek-flash", "deepseek-v3", "sk-new")
        self.assertEqual(status, 200)
        self.assertEqual(state["models"][0]["name"], "deepseek-v3")
        status, _ = self.c.req("DELETE", "/api/models/nope")
        self.assertEqual(status, 404)
        status, state = self.c.req("DELETE", "/api/models/deepseek-v3")
        self.assertEqual(status, 200)
        self.assertEqual(state["models"], [])

    def test_prompt_hash_and_crud(self):
        content = "你是导演，负责统筹全局。"
        status, state = self.add_prompt(content)
        self.assertEqual(status, 200)
        expected = hashlib.sha256(content.encode("utf-8")).hexdigest()
        self.assertEqual(state["prompts"], [{"id": expected, "content": content}])
        status, _ = self.add_prompt(content)
        self.assertEqual(status, 409)
        status, _ = self.add_prompt("   ")
        self.assertEqual(status, 400)
        new_content = content + "!"
        status, state = self.c.req("PUT", f"/api/prompts/{expected}", {"content": new_content})
        self.assertEqual(status, 200)
        new_id = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
        self.assertEqual(state["prompts"][0]["id"], new_id)
        status, _ = self.c.req("DELETE", f"/api/prompts/{expected}")
        self.assertEqual(status, 404)
        status, state = self.c.req("DELETE", f"/api/prompts/{new_id}")
        self.assertEqual(status, 200)
        self.assertEqual(state["prompts"], [])

    def test_member_references_and_rename_sync(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("deepseek-pro", "sk-2")
        _, s = self.add_prompt("prompt-A")
        pid_a = s["prompts"][0]["id"]
        _, s = self.add_prompt("prompt-B")
        pid_b = s["prompts"][1]["id"]

        status, _ = self.add_member("导演", [pid_a], "missing-model")
        self.assertEqual(status, 400)
        status, _ = self.add_member("导演", ["deadbeef"], "deepseek-flash")
        self.assertEqual(status, 400)
        status, _ = self.add_member("导演", [pid_a], "deepseek-flash")
        self.assertEqual(status, 200)
        status, state = self.c.req("GET", "/api/state")
        self.assertEqual(state["members"][0]["rolePrompts"], [pid_a])
        self.c.req("DELETE", "/api/members/" + "导演")

        # 正式创建（重复的提示词 ID 自动去重）
        status, state = self.add_member("导演", [pid_a, pid_a], "deepseek-flash")
        self.assertEqual(status, 200)
        self.assertEqual(state["members"][0]["rolePrompts"], [pid_a])
        status, _ = self.add_member("导演", [], "deepseek-flash")
        self.assertEqual(status, 409)
        status, state = self.add_member("产品经理", [pid_b], "deepseek-pro")
        self.assertEqual(status, 200)

        # 模型被引用不可删；重命名同步到成员
        status, err = self.c.req("DELETE", "/api/models/deepseek-flash")
        self.assertEqual(status, 409)
        self.assertIn("导演", err["error"])
        status, state = self.update_model("deepseek-flash", "deepseek-v3", "sk-1")
        self.assertEqual(status, 200)
        self.assertEqual(state["members"][0]["modelId"], "deepseek-v3")
        self.assertEqual(state["members"][1]["modelId"], "deepseek-pro")

        # 提示词被引用不可删；编辑内容后 ID 变化且成员引用同步
        status, _ = self.c.req("DELETE", f"/api/prompts/{pid_a}")
        self.assertEqual(status, 409)
        status, state = self.c.req("PUT", f"/api/prompts/{pid_a}", {"content": "prompt-A-v2"})
        self.assertEqual(status, 200)
        new_a = hashlib.sha256("prompt-A-v2".encode("utf-8")).hexdigest()
        self.assertEqual(state["members"][0]["rolePrompts"], [new_a])
        self.assertEqual(state["members"][1]["rolePrompts"], [pid_b])

        # 编辑成员：非法引用被拒绝
        status, _ = self.c.req("PUT", "/api/members/导演", {"modelId": "nope"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/members/导演", {"rolePrompts": ["nope"]})
        self.assertEqual(status, 400)
        status, state = self.c.req("PUT", "/api/members/导演", {
            "role": "产品经理", "modelId": "deepseek-v3", "rolePrompts": [new_a],
        })
        self.assertEqual(status, 409)

        # 解除引用后可删除
        status, state = self.c.req("PUT", "/api/members/导演", {"rolePrompts": []})
        self.assertEqual(status, 200)
        status, state = self.c.req("DELETE", f"/api/prompts/{new_a}")
        self.assertEqual(status, 200)
        self.assertEqual(len(state["prompts"]), 1)

    def test_workflow_nodes_and_cascades(self):
        # 无成员时不可建节点
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 400)

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("p")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")
        self.add_member("产品经理", [pid], "deepseek-flash")
        self.add_member("编剧", [pid], "deepseek-flash")

        # 校验成员 / 任务提示词 / from / to
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "不存在"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "nodePromptIds": ["deadbeef"]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "nodePromptIds": "deadbeef"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "from": "ShowUser"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "to": "UserInput"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "from": "node-1"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "taskMaxTokens": 0})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "taskMaxTokens": -5})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "taskMaxTokens": "abc"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "taskMaxTokens": 1.5})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "label": "x" * 41})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "label": 123})
        self.assertEqual(status, 400)
        for bad_retries in (-1, 6, "abc", 1.5, True):
            status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "maxRetries": bad_retries})
            self.assertEqual(status, 400)

        # 默认值：不连接 UserInput/ShowUser（from/to 为空列表），nodePromptIds 为空列表，taskMaxTokens 默认 10000
        status, state = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"], [{
            "id": "node-1", "memberId": "导演", "nodePromptIds": [],
            "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8,
            "labelSources": False, "label": "", "maxRetries": 0, "loopCount": 1, "branchRules": [], "from": [], "to": [],
        }])

        # 引用已有节点与任务提示词（单值入参兼容，统一存为列表）
        status, state = self.c.req("POST", "/api/workflow", {
            "memberId": "产品经理", "nodePromptIds": [pid], "from": "UserInput", "to": "node-1",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][1], {
            "id": "node-2", "memberId": "产品经理", "nodePromptIds": [pid],
            "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8,
            "labelSources": False, "label": "", "maxRetries": 0, "loopCount": 1, "branchRules": [], "from": ["UserInput"], "to": ["node-1"],
        })

        # 更新节点：自身引用 / 非法引用被拒绝
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"from": "node-1"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"to": "node-1"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"from": "ShowUser"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"from": "node-2", "to": "node-2"})
        self.assertEqual(status, 400)
        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "memberId": "编剧", "nodePromptIds": [pid], "taskMaxTokens": 2048,
            "from": "node-2", "to": "ShowUser",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0], {
            "id": "node-1", "memberId": "编剧", "nodePromptIds": [pid],
            "taskMaxTokens": 2048, "toolNames": [], "toolMaxRounds": 8,
            "labelSources": False, "label": "", "maxRetries": 0, "loopCount": 1, "branchRules": [], "from": ["node-2"], "to": ["ShowUser"],
        })

        # 提示词内容变更：节点 nodePromptIds 与成员引用同步
        status, state = self.c.req("PUT", f"/api/prompts/{pid}", {"content": "p2"})
        self.assertEqual(status, 200)
        new_pid = hashlib.sha256("p2".encode("utf-8")).hexdigest()
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [new_pid])
        status, _ = self.c.req("DELETE", f"/api/prompts/{new_pid}")
        self.assertEqual(status, 409)

        # 成员重命名同步节点 memberId；被节点引用时不可删
        status, state = self.c.req("PUT", "/api/members/编剧", {"role": "总编剧"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["memberId"], "总编剧")
        status, err = self.c.req("DELETE", "/api/members/总编剧")
        self.assertEqual(status, 409)
        self.assertIn("node-1", err["error"])

        # 被其他节点引用时不可删节点
        status, err = self.c.req("DELETE", "/api/workflow/node-1")
        self.assertEqual(status, 409)
        self.assertIn("node-2", err["error"])

        # 解除引用后删除，节点 ID 复用最小可用值
        status, state = self.c.req("PUT", "/api/workflow/node-2", {"to": "ShowUser"})
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": "UserInput", "nodePromptIds": []})
        self.assertEqual(status, 200)
        status, state = self.c.req("DELETE", "/api/workflow/node-1")
        self.assertEqual(status, 200)
        self.assertEqual([n["id"] for n in state["workflow"]], ["node-2"])
        status, state = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][-1]["id"], "node-1")

        # 不再被节点引用后可删除成员
        status, state = self.c.req("DELETE", "/api/members/总编剧")
        self.assertEqual(status, 200)
        self.assertEqual(len(state["members"]), 2)

    def test_node_task_prompt_add_and_list(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("角色提示词")
        role_pid = s["prompts"][0]["id"]
        self.add_member("导演", [role_pid], "deepseek-flash")

        # 创建节点时直接输入任务提示词：自动入库并绑定（列表结构）
        content_a = "请撰写分镜脚本。"
        pid_a = hashlib.sha256(content_a.encode("utf-8")).hexdigest()
        status, state = self.c.req("POST", "/api/workflow", {
            "memberId": "导演", "nodePromptContent": f"  {content_a}  ",
        })
        self.assertEqual(status, 200)
        self.assertIn({"id": pid_a, "content": content_a}, state["prompts"])
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [pid_a])

        # 再次提交相同内容：复用已有提示词，不重复入库与绑定
        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "nodePromptContent": content_a,
        })
        self.assertEqual(status, 200)
        self.assertEqual([p for p in state["prompts"] if p["id"] == pid_a], [{"id": pid_a, "content": content_a}])
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [pid_a])

        # 多选列表：可绑定多个任务提示词，且自动去重
        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "nodePromptIds": [pid_a, role_pid, pid_a],
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [pid_a, role_pid])

        # 追加新增提示词：保留已勾选列表并追加
        content_b = "结尾加一句旁白。"
        pid_b = hashlib.sha256(content_b.encode("utf-8")).hexdigest()
        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "nodePromptIds": [pid_a], "nodePromptContent": content_b,
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [pid_a, pid_b])
        self.assertIn({"id": pid_b, "content": content_b}, state["prompts"])

        # 校验：非列表 / 不存在 ID / 非文本内容
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"nodePromptIds": "x"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"nodePromptIds": ["nope"]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"nodePromptContent": 123})
        self.assertEqual(status, 400)

        # 提示词被节点列表引用时不可删；修改内容同步列表内引用
        status, err = self.c.req("DELETE", f"/api/prompts/{pid_b}")
        self.assertEqual(status, 409)
        self.assertIn("node-1", err["error"])
        new_content = content_b + "（修订）"
        new_pid_b = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
        status, state = self.c.req("PUT", f"/api/prompts/{pid_b}", {"content": new_content})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [pid_a, new_pid_b])

    def test_legacy_workflow_migration(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("wf_server", SERVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        legacy_file = Path(self.tmpdir.name) / "legacy.json"
        legacy_file.write_text(json.dumps({
            "prompts": [], "models": [], "members": [],
            "workflow": [{"id": "conn-1", "from": "产品经理", "to": "导演"}],
        }, ensure_ascii=False), encoding="utf-8")
        store = module.Store(legacy_file)
        self.assertEqual(store.snapshot()["workflow"], [
            {"id": "node-1", "memberId": "产品经理", "nodePromptIds": [], "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8, "labelSources": False, "label": "", "maxRetries": 0, "loopCount": 1, "branchRules": [], "from": ["UserInput"], "to": ["node-2"]},
            {"id": "node-2", "memberId": "导演", "nodePromptIds": [], "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8, "labelSources": False, "label": "", "maxRetries": 0, "loopCount": 1, "branchRules": [], "from": ["node-1"], "to": ["ShowUser"]},
        ])
        raw = json.loads(legacy_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["workflow"][0]["memberId"], "产品经理")
        self.assertEqual(raw["workflow"][0]["taskMaxTokens"], 10000)

        # 节点旧字段 nodePromptId（字符串）迁移为 nodePromptIds（列表）
        node_legacy = Path(self.tmpdir.name) / "legacy_node_prompt.json"
        node_legacy.write_text(json.dumps({
            "prompts": [{"id": "p1", "content": "任务"}],
            "models": [], "members": [],
            "workflow": [{
                "id": "node-1", "memberId": "导演", "nodePromptId": "p1",
                "from": "UserInput", "to": "ShowUser",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        store2 = module.Store(node_legacy)
        self.assertEqual(store2.snapshot()["workflow"][0]["nodePromptIds"], ["p1"])
        raw2 = json.loads(node_legacy.read_text(encoding="utf-8"))
        self.assertNotIn("nodePromptId", raw2["workflow"][0])
        self.assertEqual(raw2["workflow"][0]["nodePromptIds"], ["p1"])
        self.assertEqual(raw2["workflow"][0]["taskMaxTokens"], 10000)
        self.assertEqual(raw2["workflow"][0]["from"], ["UserInput"])
        self.assertEqual(raw2["workflow"][0]["to"], ["ShowUser"])

    def test_member_prompt_content_upsert(self):
        self.add_model("deepseek-flash", "sk-1")
        content = "你是导演，负责统筹全局。"
        pid = hashlib.sha256(content.encode("utf-8")).hexdigest()

        # 新增成员时直接输入角色提示词：自动入库并绑定
        status, state = self.c.req("POST", "/api/members", {
            "role": "导演", "modelId": "deepseek-flash", "promptContent": f"  {content}  ",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["prompts"], [{"id": pid, "content": content}])
        self.assertEqual(state["members"][0]["rolePrompts"], [pid])

        # 相同提示词内容复用已有条目，不重复入库
        status, state = self.c.req("POST", "/api/members", {
            "role": "编剧", "modelId": "deepseek-flash", "promptContent": content,
        })
        self.assertEqual(status, 200)
        self.assertEqual(len(state["prompts"]), 1)
        self.assertEqual(state["members"][1]["rolePrompts"], [pid])

        # 空提示词不绑定
        status, state = self.c.req("POST", "/api/members", {
            "role": "摄影", "modelId": "deepseek-flash", "promptContent": "   ",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["members"][2]["rolePrompts"], [])

        # 编辑成员时修改提示词内容：新内容入库，成员绑定更新
        new_content = "你是导演，负责统筹全局与节奏。"
        new_pid = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
        status, state = self.c.req("PUT", "/api/members/导演", {"promptContent": new_content})
        self.assertEqual(status, 200)
        self.assertIn({"id": new_pid, "content": new_content}, state["prompts"])
        self.assertEqual(state["members"][0]["rolePrompts"], [new_pid])

        # 清空提示词解除绑定
        status, state = self.c.req("PUT", "/api/members/导演", {"promptContent": ""})
        self.assertEqual(status, 200)
        self.assertEqual(state["members"][0]["rolePrompts"], [])

        # 非文本提示词被拒绝
        status, _ = self.c.req("POST", "/api/members", {
            "role": "制片", "modelId": "deepseek-flash", "promptContent": 123,
        })
        self.assertEqual(status, 400)

    def test_run_log_file(self):
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(status, 200)
        self.assertEqual(logs, {"runs": []})
        log_file = self.data_file.parent / "log.json"
        self.assertTrue(log_file.exists())
        self.assertEqual(json.loads(log_file.read_text(encoding="utf-8")), {"runs": []})

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("p")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)

        # 不再提供节点级日志写入接口
        status, _ = self.c.req("POST", "/api/workflow/node-1/logs", {
            "inputPrompt": "in", "outputPrompt": "out",
        })
        self.assertEqual(status, 404)

    def test_run_log_load_and_legacy_discard(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("wf_server", SERVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        legacy_dir = Path(self.tmpdir.name) / "legacy"
        legacy_dir.mkdir()
        data_file = legacy_dir / "data.json"
        data_file.write_text(json.dumps({
            "prompts": [], "models": [], "members": [], "workflow": [],
        }, ensure_ascii=False), encoding="utf-8")

        # 旧版按节点归档的日志直接丢弃重建为空 runs
        log_file = legacy_dir / "log.json"
        log_file.write_text(json.dumps({
            "node-1": [{"inputPrompt": "in", "outputPrompt": "out"}],
        }, ensure_ascii=False), encoding="utf-8")
        store = module.Store(data_file)
        self.assertEqual(store.runs_snapshot(), {"runs": []})
        self.assertEqual(json.loads(log_file.read_text(encoding="utf-8")), {"runs": []})

        # 合法 runs 文件重启后原样恢复
        saved = {"runs": [{
            "runId": "run-20261216-120000-abcd",
            "startedAt": "2026-12-16T12:00:00.000+08:00",
            "endedAt": "2026-12-16T12:00:01.000+08:00",
            "status": "success",
            "input": "任务", "output": "结果", "error": "",
            "events": [],
        }]}
        log_file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        store2 = module.Store(data_file)
        self.assertEqual(store2.runs_snapshot(), saved)

        # 遗留的 running 记录（服务重启前未收尾）加载时标记为失败并补结束时间
        interrupted = {"runs": [{
            "runId": "run-20261216-120001-beef",
            "startedAt": "2026-12-16T12:00:01.000+08:00",
            "endedAt": None,
            "status": "running",
            "input": "任务", "output": "", "error": "",
            "events": [{"seq": 1, "type": "model_call", "at": "2026-12-16T12:00:02.000+08:00"}],
        }]}
        log_file.write_text(json.dumps(interrupted, ensure_ascii=False), encoding="utf-8")
        store3 = module.Store(data_file)
        settled = store3.runs_snapshot()["runs"][0]
        self.assertEqual(settled["status"], "failed")
        self.assertEqual(settled["endedAt"], "2026-12-16T12:00:02.000+08:00")
        self.assertIn("运行中断", settled["error"])
        raw_disk = json.loads(log_file.read_text(encoding="utf-8"))["runs"][0]
        self.assertEqual(raw_disk["status"], "failed")

    def test_run_log_write_retry_and_tolerate_busy(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("wf_server", SERVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        workdir = Path(self.tmpdir.name) / "retry"
        workdir.mkdir()
        data_file = workdir / "data.json"
        data_file.write_text(json.dumps({
            "prompts": [], "models": [], "members": [], "workflow": [],
        }), encoding="utf-8")
        store = module.Store(data_file)
        store.runs.append({"runId": "run-retry", "status": "success", "events": []})

        real_replace = module.os.replace
        real_sleep = module.time.sleep
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError(5, "拒绝访问")
            return real_replace(src, dst)

        module.os.replace = flaky_replace
        module.time.sleep = lambda _seconds: None
        try:
            store._write_runs()
        finally:
            module.os.replace = real_replace
            module.time.sleep = real_sleep
        self.assertEqual(calls["n"], 3)
        log_file = workdir / "log.json"
        self.assertEqual(json.loads(log_file.read_text(encoding="utf-8")), {"runs": store.runs})
        self.assertEqual(list(workdir.glob("*.tmp")), [])

        # 写盘持续失败时 _save_runs 仅告警，不抛出异常中断运行
        original_write = store._write_runs
        store._write_runs = lambda: (_ for _ in ()).throw(PermissionError(5, "拒绝访问"))
        try:
            store._save_runs()
        finally:
            store._write_runs = original_write

    def test_workflow_run_and_logs(self):
        # 缺少输入提示词 / 无节点
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "   "})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "任务"})
        self.assertEqual(status, 400)

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是导演，负责统筹全局。")
        role_pid = s["prompts"][0]["id"]
        _, s = self.add_prompt("你是编剧，负责台词。")
        writer_pid = s["prompts"][1]["id"]
        _, s = self.add_prompt("请输出一份拍摄计划。")
        task_pid = s["prompts"][2]["id"]
        _, s = self.add_prompt("请确保节奏紧凑。")
        extra_pid = s["prompts"][3]["id"]
        self.add_member("导演", [role_pid], "deepseek-flash")
        self.add_member("编剧", [writer_pid], "deepseek-flash")

        # 建立链：UserInput -> node-1（导演，带两个任务提示词）-> node-2（编剧）-> ShowUser
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "导演", "nodePromptIds": [task_pid, extra_pid], "from": "UserInput",
        })
        self.assertEqual(status, 200)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "编剧"})
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-2", {"from": "node-1"})
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-2", {"to": "ShowUser"})
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"to": "node-2"})
        self.assertEqual(status, 200)

        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "  写一份拍摄计划  "})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual([step["id"] for step in result["steps"]], ["node-1", "node-2"])

        out1 = "回复[你是导演，负责统筹全局。\n\n请输出一份拍摄计划。\n\n请确保节奏紧凑。]:写一份拍摄计划"
        out2 = f"回复[你是编剧，负责台词。]:{out1}"
        self.assertEqual(result["output"], out2)
        self.assertEqual(result["steps"][0]["outputPrompt"], out1)
        self.assertEqual(result["steps"][1]["outputPrompt"], out2)

        # 运行请求：节点角色提示词 + 任务提示词作为 system，上游输出作为下游 user 输入
        self.assertEqual(len(self.mock_server.requests), 2)
        self.assertEqual(self.mock_server.requests[0]["max_tokens"], 10000)
        self.assertEqual(self.mock_server.requests[1]["max_tokens"], 10000)
        first_msgs = self.mock_server.requests[0]["messages"]
        self.assertEqual(first_msgs[0], {
            "role": "system",
            "content": "你是导演，负责统筹全局。\n\n请输出一份拍摄计划。\n\n请确保节奏紧凑。",
        })
        self.assertEqual(first_msgs[1], {"role": "user", "content": "写一份拍摄计划"})
        second_msgs = self.mock_server.requests[1]["messages"]
        self.assertEqual(second_msgs[0], {"role": "system", "content": "你是编剧，负责台词。"})
        self.assertEqual(second_msgs[1], {"role": "user", "content": out1})

        # 运行记录按 runId 归档到 log.json，与 data.json 分离
        log_file = self.data_file.parent / "log.json"
        self.assertTrue(result["runId"].startswith("run-"))
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(status, 200)
        runs = logs["runs"]
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual(run["runId"], result["runId"])
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["input"], "写一份拍摄计划")
        self.assertEqual(run["output"], out2)
        self.assertEqual(run["error"], "")
        self.assertTrue(run["startedAt"])
        self.assertTrue(run["endedAt"])
        events = run["events"]
        self.assertEqual([e["seq"] for e in events], [1, 2])
        self.assertEqual([e["type"] for e in events], ["model_call", "model_call"])
        first, second = events
        self.assertEqual(first["nodeId"], "node-1")
        self.assertEqual(first["memberId"], "导演")
        self.assertEqual(first["model"], "deepseek-flash")
        self.assertEqual(first["round"], 1)
        self.assertTrue(first["ok"])
        self.assertEqual(first["output"], out1)
        self.assertEqual(first["reasoning"], "")
        self.assertEqual(first["input"], [
            {"role": "system", "content": "你是导演，负责统筹全局。\n\n请输出一份拍摄计划。\n\n请确保节奏紧凑。"},
            {"role": "user", "content": "写一份拍摄计划"},
        ])
        self.assertEqual(second["nodeId"], "node-2")
        self.assertEqual(second["input"][1], {"role": "user", "content": out1})
        self.assertGreaterEqual(first["latencyMs"], 0)
        self.assertEqual(json.loads(log_file.read_text(encoding="utf-8")), logs)
        raw = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertEqual(list(raw.keys()), list(FIELDS_ORDER))

        # 再次运行追加新的 runId，并按节点 taskMaxTokens 传递 max_tokens
        status, _ = self.c.req("PUT", "/api/workflow/node-2", {"taskMaxTokens": 2048})
        self.assertEqual(status, 200)
        status, result2 = self.c.req("POST", "/api/workflow/run", {"input": "第二个任务"})
        self.assertEqual(status, 200)
        self.assertEqual(self.mock_server.requests[-1]["max_tokens"], 2048)
        self.assertNotEqual(result2["runId"], result["runId"])
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(len(logs["runs"]), 2)
        self.assertEqual(logs["runs"][-1]["runId"], result2["runId"])
        self.assertEqual(logs["runs"][-1]["status"], "success")

        # 第三个节点：验证成环时拒绝运行（node-1 -> node-2 -> node-3 -> node-1）
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        status, _ = self.c.req("PUT", "/api/workflow/node-3", {"from": "node-2"})
        self.assertEqual(status, 200)
        status, _ = self.c.req("PUT", "/api/workflow/node-2", {"to": "node-3"})
        self.assertEqual(status, 200)
        status, _ = self.c.req("PUT", "/api/workflow/node-3", {"to": "node-1"})
        self.assertEqual(status, 200)
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "环测试"})
        self.assertEqual(status, 400)
        self.assertIn("环", err["error"])

    def test_workflow_run_stream(self):
        # 校验阶段错误仍返回普通 JSON 400
        status, err = self.c.req("POST", "/api/workflow/run/stream", {"input": "  "})
        self.assertEqual(status, 400)
        self.assertIn("节点", err["error"])

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是导演。")
        role_pid = s["prompts"][0]["id"]
        self.add_member("导演", [role_pid], "deepseek-flash")
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "导演", "from": "UserInput", "to": "ShowUser",
        })
        self.assertEqual(status, 200)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"input": "写个计划"}, ensure_ascii=False).encode("utf-8")
        conn.request(
            "POST", "/api/workflow/run/stream", body=body,
            headers={"Content-Type": "application/json"},
        )
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        self.assertIn("application/x-ndjson", res.getheader("Content-Type") or "")
        raw = res.read().decode("utf-8")
        conn.close()

        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(
            [e["type"] for e in events],
            ["start", "node_start", "run_event", "node_done", "done"],
        )
        self.assertEqual(events[0]["order"], ["node-1"])
        self.assertTrue(events[0]["runId"].startswith("run-"))
        self.assertTrue(events[0]["startedAt"])
        self.assertEqual(events[0]["input"], "写个计划")
        self.assertEqual(events[1]["id"], "node-1")
        expected = "回复[你是导演。]:写个计划"
        run_event = events[2]
        self.assertEqual(run_event["runId"], events[0]["runId"])
        self.assertEqual(run_event["event"]["type"], "model_call")
        self.assertEqual(run_event["event"]["seq"], 1)
        self.assertEqual(run_event["event"]["output"], expected)
        self.assertEqual(events[3]["id"], "node-1")
        self.assertTrue(events[4]["ok"])
        self.assertEqual(events[4]["output"], expected)
        self.assertEqual(events[4]["steps"][0]["outputPrompt"], expected)
        self.assertTrue(events[4]["endedAt"])

        # 运行记录按 runId 归档，流式事件携带 runId
        self.assertEqual(events[4]["runId"], events[0]["runId"])
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(status, 200)
        run = logs["runs"][-1]
        self.assertEqual(run["runId"], events[0]["runId"])
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["output"], expected)
        self.assertEqual(run["events"][-1]["type"], "model_call")
        self.assertEqual(run["events"][-1]["output"], expected)

    def test_tools_loop_and_events(self):
        status, tools = self.c.req("GET", "/api/tools")
        self.assertEqual(status, 200)
        names = [item["name"] for item in tools]
        self.assertIn("calculator", names)
        self.assertIn("get_current_time", names)

        # 不支持 function calling 的模型：连通测试通过，但能力标记为 False
        status, result = self.run_model_test("no-fc-model", "sk-valid-key")
        self.assertEqual(status, 200)
        self.assertFalse(result["supportsFunctionCall"])
        status, state = self.add_model("no-fc-model", "sk-valid-key")
        self.assertEqual(status, 200)
        self.assertEqual(state["models"][0]["supportsFunctionCall"], False)

        status, result = self.run_model_test("deepseek-flash", "sk-valid-key")
        self.assertEqual(status, 200)
        self.assertTrue(result["supportsFunctionCall"])
        status, state = self.add_model("deepseek-flash", "sk-valid-key")
        self.assertEqual(status, 200)
        self.assertEqual(state["models"][1]["supportsFunctionCall"], True)

        _, s = self.add_prompt("你是导演。")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")

        # 节点工具字段校验
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "toolNames": ["nope"]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "toolNames": "calculator"})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "导演", "toolMaxRounds": 0})
        self.assertEqual(status, 400)
        status, state = self.c.req("POST", "/api/workflow", {
            "memberId": "导演", "toolNames": ["calculator", "calculator"], "toolMaxRounds": 3,
            "from": "UserInput",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["toolNames"], ["calculator"])
        self.assertEqual(state["workflow"][0]["toolMaxRounds"], 3)

        # 运行：节点内部进入工具调用循环
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "算一下"})
        self.assertEqual(status, 200)
        step = result["steps"][0]
        self.assertEqual(step["outputPrompt"], "工具结果：16")
        self.assertEqual(len(step["toolCalls"]), 1)
        call = step["toolCalls"][0]
        self.assertEqual(call["name"], "calculator")
        self.assertEqual(call["arguments"], json.dumps({"expression": "(3+5)*2"}))
        self.assertEqual(call["result"], "16")
        self.assertTrue(call["ok"])
        self.assertEqual(len(self.mock_server.requests), 2)
        first_req, second_req = self.mock_server.requests
        self.assertEqual(first_req["tools"][0]["function"]["name"], "calculator")
        self.assertEqual(first_req["messages"][0], {"role": "system", "content": "你是导演。"})
        self.assertEqual(first_req["messages"][1], {"role": "user", "content": "算一下"})
        second_msgs = second_req["messages"]
        self.assertEqual(second_msgs[-2]["role"], "assistant")
        self.assertEqual(second_msgs[-2]["content"], None)
        self.assertEqual(second_msgs[-2]["tool_calls"][0]["id"], "call_mock_1")
        self.assertEqual(
            second_msgs[-1],
            {"role": "tool", "tool_call_id": "call_mock_1", "content": "16"},
        )

        # 流式事件包含工具调用过程
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"input": "再算一次"}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/workflow/run/stream", body=body, headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        raw = res.read().decode("utf-8")
        conn.close()
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(
            [e["type"] for e in events],
            [
                "start", "node_start", "run_event", "node_tool_call",
                "run_event", "node_tool_result", "run_event", "node_done", "done",
            ],
        )
        self.assertEqual(
            [e["event"]["type"] for e in events if e["type"] == "run_event"],
            ["model_call", "tool_call", "model_call"],
        )
        tool_call_event = next(e for e in events if e["type"] == "node_tool_call")
        self.assertEqual(tool_call_event["name"], "calculator")
        self.assertEqual(tool_call_event["arguments"], json.dumps({"expression": "(3+5)*2"}))
        tool_result_event = next(e for e in events if e["type"] == "node_tool_result")
        self.assertTrue(tool_result_event["ok"])
        self.assertEqual(tool_result_event["result"], "16")
        node_done_event = next(e for e in events if e["type"] == "node_done")
        done_event = events[-1]
        self.assertEqual(node_done_event["toolCalls"][0]["name"], "calculator")
        self.assertEqual(done_event["steps"][0]["toolCalls"][0]["result"], "16")
        self.assertTrue(done_event["endedAt"])

        # 运行记录按时间顺序写入模型调用与工具调用事件
        status, logs = self.c.req("GET", "/api/log")
        run = logs["runs"][-1]
        self.assertEqual(
            [e["type"] for e in run["events"]],
            ["model_call", "tool_call", "model_call"],
        )
        self.assertEqual([e["seq"] for e in run["events"]], [1, 2, 3])
        tool_event = run["events"][1]
        self.assertEqual(tool_event["nodeId"], "node-1")
        self.assertEqual(tool_event["name"], "calculator")
        self.assertEqual(tool_event["input"], json.dumps({"expression": "(3+5)*2"}))
        self.assertEqual(tool_event["output"], "16")
        self.assertTrue(tool_event["ok"])
        self.assertEqual(tool_event["error"], "")
        self.assertEqual(run["events"][2]["output"], "工具结果：16")

        # 模型幻觉调用未绑定工具：错误文本回喂模型，循环继续收敛
        status, _ = self.add_model("bad-tool", "sk-valid-key")
        self.assertEqual(status, 200)
        self.add_member("幻觉", [pid], "bad-tool")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "幻觉", "toolNames": ["calculator"]})
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "算一下"})
        self.assertEqual(status, 200)
        bad_step = next(s for s in result["steps"] if s["id"] == "node-2")
        self.assertFalse(bad_step["toolCalls"][0]["ok"])
        self.assertIn("未绑定", bad_step["toolCalls"][0]["error"])
        self.assertIn("未绑定", bad_step["outputPrompt"])

        # 绑定工具但模型不支持 function calling：运行直接报错
        self.add_member("编剧", [pid], "no-fc-model")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "编剧", "toolNames": ["calculator"]})
        self.assertEqual(status, 200)
        self.c.req("PUT", "/api/workflow/node-3", {"from": "UserInput", "to": "ShowUser"})
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "算一下"})
        self.assertEqual(status, 400)
        self.assertIn("不支持 function calling", err["error"])

    def test_readfile_tool_workflow(self):
        sample = self.data_file.parent / "sample.txt"
        sample.write_text(
            "季度复盘：本季度完成了 ReadFile 工具接入，并验证了路径越界拦截。",
            encoding="utf-8",
        )

        status, tools = self.c.req("GET", "/api/tools")
        self.assertEqual(status, 200)
        names = [item["name"] for item in tools]
        self.assertEqual(names[0], "ReadFile")

        self.add_model("deepseek-flash", "sk-valid-key")
        _, s = self.add_prompt("你是文档助手。")
        pid = s["prompts"][0]["id"]
        self.add_member("文档助手", [pid], "deepseek-flash")
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "文档助手", "toolNames": ["ReadFile"], "toolMaxRounds": 4,
        })
        self.assertEqual(status, 200)

        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "读取 sample.txt 并总结"})
        self.assertEqual(status, 200)
        step = result["steps"][0]
        self.assertEqual(
            step["outputPrompt"],
            "工具结果：季度复盘：本季度完成了 ReadFile 工具接入，并验证了路径越界拦截。",
        )
        self.assertEqual(step["toolCalls"][0]["name"], "ReadFile")
        self.assertTrue(step["toolCalls"][0]["ok"])
        self.assertIn("季度复盘", step["toolCalls"][0]["result"])
        self.assertEqual(
            self.mock_server.requests[0]["tools"][0]["function"]["name"],
            "ReadFile",
        )

        # 路径越界：拒绝读取并回喂模型
        self.add_model("read-outside", "sk-valid-key")
        self.add_member("越界", [pid], "read-outside")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "越界", "toolNames": ["ReadFile"]})
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "读取外部文件"})
        self.assertEqual(status, 200)
        bad = next(s for s in result["steps"] if s["id"] == "node-2")
        self.assertFalse(bad["toolCalls"][0]["ok"])
        self.assertIn("根目录", bad["toolCalls"][0]["error"])

    def test_writefile_tool_workflow(self):
        status, tools = self.c.req("GET", "/api/tools")
        self.assertEqual(status, 200)
        names = [item["name"] for item in tools]
        self.assertIn("WriteFile", names)

        self.add_model("deepseek-flash", "sk-valid-key")
        _, s = self.add_prompt("你是文档助手。")
        pid = s["prompts"][0]["id"]
        self.add_member("文档助手", [pid], "deepseek-flash")
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "文档助手", "toolNames": ["WriteFile"], "from": "UserInput",
        })
        self.assertEqual(status, 200)

        # 根目录内写入成功（自动创建文件）
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "写结果"})
        self.assertEqual(status, 200)
        step = result["steps"][0]
        self.assertEqual(step["toolCalls"][0]["name"], "WriteFile")
        self.assertTrue(step["toolCalls"][0]["ok"])
        self.assertIn("已写入文件", step["outputPrompt"])
        written = self.data_file.parent / "result.txt"
        self.assertEqual(written.read_text(encoding="utf-8"), "工具写入结果")

        # 路径越界：拒绝写入并回喂模型
        self.add_model("read-outside", "sk-valid-key")
        self.add_member("越界写", [pid], "read-outside")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "越界写", "toolNames": ["WriteFile"]})
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "越界写"})
        self.assertEqual(status, 200)
        bad = next(s for s in result["steps"] if s["id"] == "node-2")
        self.assertFalse(bad["toolCalls"][0]["ok"])
        self.assertIn("根目录", bad["toolCalls"][0]["error"])
        self.assertFalse((self.data_file.parent.parent / "outside.txt").exists())

    def test_tool_loop_round_limit(self):
        status, _ = self.add_model("loop-forever", "sk-valid-key")
        self.assertEqual(status, 200)
        _, s = self.add_prompt("循环角色")
        pid = s["prompts"][0]["id"]
        self.add_member("循环", [pid], "loop-forever")
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "循环", "toolNames": ["get_current_time"], "toolMaxRounds": 2,
        })
        self.assertEqual(status, 200)
        self.mock_server.requests.clear()
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "跑一下"})
        self.assertEqual(status, 502)
        self.assertIn("最大轮数", err["error"])
        self.assertEqual(len(self.mock_server.requests), 2)

        # 失败的运行也会归档一条 failed 记录，保留已发生的模型与工具调用事件
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(status, 200)
        self.assertEqual(len(logs["runs"]), 1)
        failed = logs["runs"][0]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("最大轮数", failed["error"])
        self.assertEqual(failed["output"], "")
        self.assertTrue(failed["endedAt"])
        self.assertEqual(
            [e["type"] for e in failed["events"]],
            ["model_call", "tool_call", "model_call", "tool_call"],
        )
        tool_events = [e for e in failed["events"] if e["type"] == "tool_call"]
        self.assertEqual(
            [e["name"] for e in tool_events],
            ["get_current_time", "get_current_time"],
        )

    def test_run_records_model_reasoning(self):
        status, data = self.run_model_test("reasoner", "sk-valid-key")
        self.assertEqual(status, 200)
        status, _ = self.c.req("POST", "/api/models", {
            "name": "reasoner", "key": "sk-valid-key", "testToken": data["testToken"],
        })
        self.assertEqual(status, 200)
        _, s = self.add_prompt("你是思考者。")
        pid = s["prompts"][0]["id"]
        self.add_member("思考者", [pid], "reasoner")
        status, _ = self.c.req("POST", "/api/workflow", {"memberId": "思考者", "from": "UserInput"})
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "想一下"})
        self.assertEqual(status, 200)
        status, logs = self.c.req("GET", "/api/log")
        run = logs["runs"][-1]
        self.assertEqual(run["runId"], result["runId"])
        event = run["events"][0]
        self.assertEqual(event["type"], "model_call")
        self.assertEqual(event["reasoning"], "这是模型的思考过程")
        self.assertEqual(event["output"], "回复[你是思考者。]:想一下")

    def test_optional_input_output_nodes(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是导演。")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")

        # 节点可以不连接输入/输出节点；空字符串/None 等价于清除连接
        status, state = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], [])
        self.assertEqual(state["workflow"][0]["to"], [])
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": "UserInput", "to": "ShowUser"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], ["UserInput"])
        self.assertEqual(state["workflow"][0]["to"], ["ShowUser"])
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": "", "to": ""})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], [])
        self.assertEqual(state["workflow"][0]["to"], [])
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {"from": None, "to": None})
        self.assertEqual(status, 200)

        # 未连接 UserInput：不提供输入也能运行，节点只收到 system 提示词
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {})
        self.assertEqual(status, 200)
        self.assertEqual(result["output"], "通过")
        self.assertEqual(result["steps"][0]["inputPrompt"], "你是导演。")
        self.assertEqual(self.mock_server.requests[0]["messages"], [
            {"role": "system", "content": "你是导演。"},
        ])
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(logs["runs"][-1]["input"], "")

        # 输入提示词类型校验
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": 123})
        self.assertEqual(status, 400)

        # 连接 UserInput 后：源节点收到运行输入
        self.c.req("PUT", "/api/workflow/node-1", {"from": "UserInput"})
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "写个计划"})
        self.assertEqual(status, 200)
        self.assertEqual(self.mock_server.requests[0]["messages"], [
            {"role": "system", "content": "你是导演。"},
            {"role": "user", "content": "写个计划"},
        ])
        self.assertEqual(result["output"], "回复[你是导演。]:写个计划")

    def test_tree_fanout_fanin_workflow(self):
        self.add_model("deepseek-flash", "sk-1")
        roles = ("甲", "乙", "丙", "汇总")
        for role in roles:
            _, s = self.add_prompt(f"你是{role}。")
            self.add_member(role, [s["prompts"][-1]["id"]], "deepseek-flash")
            status, _ = self.c.req("POST", "/api/workflow", {"memberId": role})
            self.assertEqual(status, 200)

        # 甲 fan-out 到乙、丙；乙与丙 fan-in 到汇总；连接只声明一侧也可推断
        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "from": ["UserInput"], "to": ["node-2", "node-3"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], ["UserInput"])
        self.assertEqual(state["workflow"][0]["to"], ["node-2", "node-3"])
        status, _ = self.c.req("PUT", "/api/workflow/node-2", {
            "from": ["node-1"], "to": ["node-4"],
        })
        self.assertEqual(status, 200)
        status, _ = self.c.req("PUT", "/api/workflow/node-3", {
            "from": ["node-1"], "to": ["node-4"],
        })
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-4", {
            "from": ["node-2", "node-3"], "to": ["ShowUser"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][3]["from"], ["node-2", "node-3"])
        # 连接双向对称：更新一侧后对端同步
        self.assertEqual(state["workflow"][1]["from"], ["node-1"])
        self.assertEqual(state["workflow"][2]["from"], ["node-1"])
        self.assertEqual(state["workflow"][0]["to"], ["node-2", "node-3"])

        # 参数校验：列表类型 / 非法取值
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"from": {"bad": 1}})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"from": [123]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"to": ["UserInput"]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"from": ["ShowUser"]})
        self.assertEqual(status, 400)
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"from": ["node-4"]})
        self.assertEqual(status, 400)

        # 运行：乙、丙均收到甲的输出；汇总收到乙+丙的输出；ShowUser 取汇总输出
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "start"})
        self.assertEqual(status, 200)
        self.assertEqual([step["id"] for step in result["steps"]], ["node-1", "node-2", "node-3", "node-4"])
        out1 = "回复[你是甲。]:start"
        out2 = f"回复[你是乙。]:{out1}"
        out3 = f"回复[你是丙。]:{out1}"
        out4 = f"回复[你是汇总。]:{out2}\n\n{out3}"
        self.assertEqual(result["output"], out4)
        self.assertEqual(result["steps"][0]["outputPrompt"], out1)
        self.assertEqual(result["steps"][1]["outputPrompt"], out2)
        self.assertEqual(result["steps"][2]["outputPrompt"], out3)
        self.assertEqual(result["steps"][3]["inputPrompt"], f"你是汇总。\n\n{out2}\n\n{out3}")
        self.assertEqual(result["steps"][3]["outputPrompt"], out4)
        self.assertEqual(len(self.mock_server.requests), 4)

        # 多节点同时连接 ShowUser：按拓扑序汇总所有叶子输出
        status, _ = self.c.req("PUT", "/api/workflow/node-4", {"to": []})
        self.assertEqual(status, 200)
        status, state = self.c.req("PUT", "/api/workflow/node-2", {"to": ["node-4", "ShowUser"]})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][1]["to"], ["node-4", "ShowUser"])
        status, _ = self.c.req("PUT", "/api/workflow/node-3", {"to": ["node-4", "ShowUser"]})
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "start"})
        self.assertEqual(status, 200)
        self.assertEqual(result["output"], f"{out2}\n\n{out3}")

    def test_fan_in_label_sources(self):
        self.add_model("deepseek-flash", "sk-1")
        roles = ("甲", "乙", "汇总")
        for role in roles:
            _, s = self.add_prompt(f"你是{role}。")
            self.add_member(role, [s["prompts"][-1]["id"]], "deepseek-flash")
            status, _ = self.c.req("POST", "/api/workflow", {"memberId": role})
            self.assertEqual(status, 200)
        self.c.req("PUT", "/api/workflow/node-1", {"from": ["UserInput"], "to": ["node-3"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["UserInput"], "to": ["node-3"]})

        # 类型校验与默认值
        status, _ = self.c.req("PUT", "/api/workflow/node-3", {"labelSources": "yes"})
        self.assertEqual(status, 400)
        status, state = self.c.req("PUT", "/api/workflow/node-3", {
            "from": ["node-1", "node-2"], "to": ["ShowUser"], "labelSources": True,
        })
        self.assertEqual(status, 200)
        self.assertTrue(state["workflow"][2]["labelSources"])

        status, result = self.c.req("POST", "/api/workflow/run", {"input": "start"})
        self.assertEqual(status, 200)
        out1 = "回复[你是甲。]:start"
        out2 = "回复[你是乙。]:start"
        merged = f"【来源：node-1 · 甲】\n{out1}\n\n【来源：node-2 · 乙】\n{out2}"
        self.assertEqual(result["steps"][2]["inputPrompt"], f"你是汇总。\n\n{merged}")
        self.assertEqual(result["output"], f"回复[你是汇总。]:{merged}")

        # UserInput 也可标注来源
        self.c.req("PUT", "/api/workflow/node-1", {"labelSources": True})
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "start"})
        self.assertEqual(status, 200)
        self.assertEqual(result["steps"][0]["inputPrompt"], "你是甲。\n\n【用户输入】\nstart")

    def test_symmetric_link_sync(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是导演。")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")
        self.add_member("编剧", [pid], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.c.req("POST", "/api/workflow", {"memberId": "编剧"})

        # 单侧声明 to 自动补全对端 from
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"]})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["to"], ["node-2"])
        self.assertEqual(state["workflow"][1]["from"], ["node-1"])

        # 对端显式移除 from 时，本端 to 同步断开
        status, state = self.c.req("PUT", "/api/workflow/node-2", {"from": []})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["to"], [])
        self.assertEqual(state["workflow"][1]["from"], [])

        # 单侧声明 from 自动补全对端 to（重复项去重）；删除被引用的节点仍被拒绝
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": ["node-2", "node-2"]})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], ["node-2"])
        self.assertEqual(state["workflow"][1]["to"], ["node-1"])
        status, err = self.c.req("DELETE", "/api/workflow/node-1")
        self.assertEqual(status, 409)
        self.assertIn("node-2", err["error"])

        # 旧数据中单侧声明的连接在加载时也会补齐对称并回写
        import importlib.util
        spec = importlib.util.spec_from_file_location("wf_server_sym", SERVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        legacy = Path(self.tmpdir.name) / "one_sided.json"
        legacy.write_text(json.dumps({
            "prompts": [], "models": [], "members": [],
            "workflow": [
                {"id": "node-1", "memberId": "a", "from": "UserInput", "to": "node-2"},
                {"id": "node-2", "memberId": "b"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        snap = module.Store(legacy).snapshot()["workflow"]
        self.assertEqual(snap[0]["from"], ["UserInput"])
        self.assertEqual(snap[0]["to"], ["node-2"])
        self.assertEqual(snap[1]["from"], ["node-1"])
        raw = json.loads(legacy.read_text(encoding="utf-8"))
        self.assertEqual(raw["workflow"][1]["from"], ["node-1"])

    def test_parallel_branches_execute_concurrently(self):
        status, _ = self.add_model("parallel-probe", "sk-1")
        self.assertEqual(status, 200)
        _, s = self.add_prompt("你是并行者。")
        pid = s["prompts"][-1]["id"]
        self.add_member("并行者", [pid], "parallel-probe")
        for _ in range(2):
            status, _ = self.c.req("POST", "/api/workflow", {"memberId": "并行者", "from": ["UserInput"]})
            self.assertEqual(status, 200)

        # 两个并行分支必须在同一屏障内同时到达模型，串行执行会因超时失败
        self.mock_server.barrier = threading.Barrier(2)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 200)
        self.assertEqual([step["id"] for step in result["steps"]], ["node-1", "node-2"])
        self.assertEqual(result["output"], "回复[你是并行者。]:go\n\n回复[你是并行者。]:go")

    def test_parallel_stream_events(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是并行者。")
        pid = s["prompts"][-1]["id"]
        self.add_member("并行者", [pid], "deepseek-flash")
        for _ in range(2):
            status, _ = self.c.req("POST", "/api/workflow", {
                "memberId": "并行者", "from": "UserInput", "to": "ShowUser",
            })
            self.assertEqual(status, 200)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"input": "go"}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/workflow/run/stream", body=body, headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        raw = res.read().decode("utf-8")
        conn.close()
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(events[0]["type"], "start")
        self.assertEqual(events[0]["order"], ["node-1", "node-2"])
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(sorted(e["id"] for e in events if e["type"] == "node_start"), ["node-1", "node-2"])
        self.assertEqual(sorted(e["id"] for e in events if e["type"] == "node_done"), ["node-1", "node-2"])
        run_events = [e["event"] for e in events if e["type"] == "run_event"]
        self.assertEqual(sorted(ev["seq"] for ev in run_events), [1, 2])
        self.assertTrue(all(ev["type"] == "model_call" and ev["ok"] for ev in run_events))
        done = events[-1]
        self.assertEqual([step["id"] for step in done["steps"]], ["node-1", "node-2"])
        self.assertEqual(done["output"], "回复[你是并行者。]:go\n\n回复[你是并行者。]:go")

    def test_parallel_branch_failure(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("fail-run", "sk-2")
        _, s = self.add_prompt("你是执行者。")
        pid = s["prompts"][-1]["id"]
        self.add_member("失败者", [pid], "fail-run")
        self.add_member("正常者", [pid], "deepseek-flash")
        self.add_member("下游者", [pid], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "失败者", "from": "UserInput"})
        self.c.req("POST", "/api/workflow", {"memberId": "正常者", "from": "UserInput"})
        self.c.req("POST", "/api/workflow", {"memberId": "下游者"})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-1"], "to": ["ShowUser"]})

        self.mock_server.fail_model = "fail-run"
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 502)
        self.assertIn("节点 node-1 运行失败", err["error"])
        status, logs = self.c.req("GET", "/api/log")
        run = logs["runs"][-1]
        self.assertEqual(run["status"], "failed")
        self.assertIn("node-1", run["error"])
        # 失败分支的下游节点不应被调度执行
        self.assertFalse(any(ev.get("nodeId") == "node-3" for ev in run["events"]))

    def test_deep_tree_scheduling(self):
        self.add_model("deepseek-flash", "sk-1")
        roles = ("A", "B", "C", "D", "E", "F")
        for role in roles:
            _, s = self.add_prompt(f"你是{role}。")
            self.add_member(role, [s["prompts"][-1]["id"]], "deepseek-flash")
            status, _ = self.c.req("POST", "/api/workflow", {"memberId": role})
            self.assertEqual(status, 200)

        # 两层嵌套扇出/扇入：1->2,3；2->4；3->5；4,5->6
        self.c.req("PUT", "/api/workflow/node-1", {"from": ["UserInput"], "to": ["node-2", "node-3"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["node-4"]})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-1"], "to": ["node-5"]})
        self.c.req("PUT", "/api/workflow/node-4", {"from": ["node-2"], "to": ["node-6"]})
        self.c.req("PUT", "/api/workflow/node-5", {"from": ["node-3"], "to": ["node-6"]})
        status, state = self.c.req("PUT", "/api/workflow/node-6", {
            "from": ["node-4", "node-5"], "to": ["ShowUser"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][5]["from"], ["node-4", "node-5"])

        status, result = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 200)
        self.assertEqual([s["id"] for s in result["steps"]], [
            "node-1", "node-2", "node-3", "node-4", "node-5", "node-6",
        ])

        def reply(role, inp):
            return f"回复[你是{role}。]:{inp}"

        o1 = reply("A", "go")
        o2 = reply("B", o1)
        o3 = reply("C", o1)
        o4 = reply("D", o2)
        o5 = reply("E", o3)
        o6 = reply("F", f"{o4}\n\n{o5}")
        self.assertEqual(result["output"], o6)
        self.assertEqual(
            [step["outputPrompt"] for step in result["steps"]],
            [o1, o2, o3, o4, o5, o6],
        )

    def test_cancel_running_workflow(self):
        self.add_model("slow-run", "sk-1")
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是执行者。")
        pid = s["prompts"][-1]["id"]
        self.add_member("慢节点", [pid], "slow-run")
        self.add_member("下游", [pid], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "慢节点", "from": "UserInput"})
        self.c.req("POST", "/api/workflow", {"memberId": "下游"})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["ShowUser"]})

        result_box = {}

        def run():
            result_box["res"] = Client(self.port).req("POST", "/api/workflow/run", {"input": "go"})

        worker = threading.Thread(target=run)
        worker.start()
        run_id = None
        deadline = time.time() + 3
        while time.time() < deadline:
            status, logs = self.c.req("GET", "/api/log")
            if status == 200 and logs.get("runs"):
                last = logs["runs"][-1]
                if last.get("status") == "running":
                    run_id = last["runId"]
                    break
            time.sleep(0.05)
        self.assertIsNotNone(run_id)

        # 取消参数校验
        status, _ = self.c.req("POST", "/api/workflow/cancel", {})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow/cancel", {"runId": "run-missing"})
        self.assertEqual(status, 404)

        status, resp = self.c.req("POST", "/api/workflow/cancel", {"runId": run_id})
        self.assertEqual(status, 200)
        self.assertTrue(resp["cancelling"])
        worker.join(timeout=5)
        status, err = result_box["res"]
        self.assertEqual(status, 409)
        self.assertEqual(err["error"], "运行已取消")

        status, logs = self.c.req("GET", "/api/log")
        last = logs["runs"][-1]
        self.assertEqual(last["runId"], run_id)
        self.assertEqual(last["status"], "cancelled")
        self.assertEqual(last["error"], "运行已取消")
        # 下游节点不应再被调度
        self.assertFalse(any(ev.get("nodeId") == "node-2" for ev in last["events"]))
        # 已结束的运行不能再次取消
        status, _ = self.c.req("POST", "/api/workflow/cancel", {"runId": run_id})
        self.assertEqual(status, 409)

        # 流式运行取消：推送 node_cancelled 与 error 事件，不推送 done 与下游节点
        result_box.clear()

        def run_stream():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
            body = json.dumps({"input": "go2"}, ensure_ascii=False).encode("utf-8")
            conn.request("POST", "/api/workflow/run/stream", body=body,
                         headers={"Content-Type": "application/json"})
            res = conn.getresponse()
            result_box["stream_status"] = res.status
            result_box["stream_raw"] = res.read().decode("utf-8")
            conn.close()

        worker = threading.Thread(target=run_stream)
        worker.start()
        run_id2 = None
        deadline = time.time() + 3
        while time.time() < deadline:
            status, logs = self.c.req("GET", "/api/log")
            runs = logs.get("runs", [])
            if runs and runs[-1].get("status") == "running" and runs[-1].get("runId") != run_id:
                run_id2 = runs[-1]["runId"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(run_id2)
        status, _ = self.c.req("POST", "/api/workflow/cancel", {"runId": run_id2})
        self.assertEqual(status, 200)
        worker.join(timeout=5)
        self.assertEqual(result_box["stream_status"], 200)
        events = [json.loads(line) for line in result_box["stream_raw"].splitlines() if line.strip()]
        types = [e["type"] for e in events]
        self.assertIn("start", types)
        self.assertIn("node_cancelled", types)
        self.assertEqual(types[-1], "error")
        self.assertEqual(events[-1]["error"], "运行已取消")
        self.assertNotIn("done", types)
        self.assertFalse(any(e.get("type") == "node_start" and e.get("id") == "node-2" for e in events))

    def test_duplicate_node_copies_config(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是导演。")
        pid = s["prompts"][-1]["id"]
        self.add_member("导演", [pid], "deepseek-flash")
        status, state = self.c.req("POST", "/api/workflow", {
            "memberId": "导演", "nodePromptIds": [pid], "taskMaxTokens": 2048,
            "toolNames": ["calculator"], "toolMaxRounds": 3, "labelSources": True,
            "label": "主导演", "maxRetries": 2, "from": "UserInput",
        })
        self.assertEqual(status, 200)

        status, state = self.c.req("POST", "/api/workflow/node-1/copy")
        self.assertEqual(status, 200)
        self.assertEqual(len(state["workflow"]), 2)
        self.assertEqual(state["workflow"][1], {
            "id": "node-2", "memberId": "导演", "nodePromptIds": [pid],
            "taskMaxTokens": 2048, "toolNames": ["calculator"], "toolMaxRounds": 3,
            "labelSources": True, "label": "主导演", "maxRetries": 2, "loopCount": 1, "branchRules": [], "from": [], "to": [],
        })
        # 原节点连接与标签保持不变
        self.assertEqual(state["workflow"][0]["from"], ["UserInput"])
        self.assertEqual(state["workflow"][0]["label"], "主导演")
        status, _ = self.c.req("POST", "/api/workflow/node-99/copy")
        self.assertEqual(status, 404)

    def test_node_auto_retry(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是重试者。")
        pid = s["prompts"][-1]["id"]
        self.add_member("重试者", [pid], "deepseek-flash")
        status, _ = self.c.req("POST", "/api/workflow", {
            "memberId": "重试者", "from": "UserInput", "maxRetries": 1,
        })
        self.assertEqual(status, 200)

        # 第一次失败自动重试后成功
        self.mock_server.flaky_remaining = 1
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 200)
        self.assertEqual(result["output"], "回复[你是重试者。]:go")
        status, logs = self.c.req("GET", "/api/log")
        events = logs["runs"][-1]["events"]
        self.assertEqual([e["ok"] for e in events], [False, True])
        self.assertEqual([e["attempt"] for e in events], [1, 2])
        self.assertTrue(events[0]["willRetry"])

        # 重试耗尽后失败（maxRetries=1 共 2 次尝试）
        self.mock_server.flaky_remaining = 2
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 502)
        self.assertIn("节点 node-1 运行失败", err["error"])
        status, logs = self.c.req("GET", "/api/log")
        last = logs["runs"][-1]
        self.assertEqual(last["status"], "failed")
        self.assertEqual([e["ok"] for e in last["events"]], [False, False])
        self.assertEqual([e["attempt"] for e in last["events"]], [1, 2])
        self.assertTrue(last["events"][0]["willRetry"])
        self.assertFalse(last["events"][1]["willRetry"])

    def test_persistence_and_restart(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("持久化测试")
        pid = s["prompts"][0]["id"]
        self.add_member("导演", [pid], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        status, state = self.c.req("GET", "/api/state")

        raw = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertEqual(raw, state)
        self.assertTrue(list(FIELDS_ORDER) == list(raw.keys()))

        # 重启后数据保持一致
        self.proc.terminate()
        self.proc.wait(timeout=5)
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream:
                stream.close()
        self.proc = None
        port2 = free_port()
        proc2 = self._start(port2, self.data_file)
        try:
            status, state2 = Client(port2).req("GET", "/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(state2, state)
        finally:
            proc2.terminate()
            proc2.wait(timeout=5)
            for stream in (proc2.stdout, proc2.stderr):
                if stream:
                    stream.close()

    def test_concurrent_writes_stay_consistent(self):
        results = []
        lock = threading.Lock()

        def worker(i):
            ts, data = self.run_model_test(f"m-{i}", f"sk-{i}")
            if ts != 200:
                with lock:
                    results.append(ts)
                return
            status, _ = self.c.req("POST", "/api/models", {
                "name": f"m-{i}", "key": f"sk-{i}", "testToken": data["testToken"],
            })
            with lock:
                results.append(status)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, [200] * 12)
        status, state = self.c.req("GET", "/api/state")
        self.assertEqual(len(state["models"]), 12)
        raw = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertEqual(len(raw["models"]), 12)

    def test_resume_failed_run_reuses_snapshots(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("bad-model", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        _, s = self.add_prompt("你是乙。")
        p2 = s["prompts"][-1]["id"]
        _, s = self.add_prompt("你是丙。")
        p3 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [p2], "bad-model")
        self.add_member("丙", [p3], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("POST", "/api/workflow", {"memberId": "丙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["node-3"]})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-2"], "to": ["ShowUser"]})

        self.mock_server.fail_model = "bad-model"
        status, err = self.c.req("POST", "/api/workflow/run", {"input": "start"})
        self.assertEqual(status, 502)
        self.assertIn("节点 node-2 运行失败", err["error"])
        status, logs = self.c.req("GET", "/api/log")
        failed = logs["runs"][-1]
        failed_id = failed["runId"]
        self.assertEqual(failed["status"], "failed")
        out1 = "回复[你是甲。]:start"
        self.assertEqual(failed["nodeOutputs"], {"node-1": out1})
        self.assertEqual([step["id"] for step in failed["steps"]], ["node-1"])
        self.assertEqual(set(failed["nodeHashes"]), {"node-1", "node-2", "node-3"})
        # 快照与步骤已落盘
        on_disk = json.loads((self.data_file.parent / "log.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["runs"][-1]["nodeOutputs"], {"node-1": out1})

        # 继续运行校验：必须沿用原输入，来源必须存在；成功运行不能继续
        self.mock_server.fail_model = None
        self.mock_server.requests.clear()
        status, err = self.c.req("POST", "/api/workflow/run", {
            "resumeFrom": failed_id, "input": "other",
        })
        self.assertEqual(status, 400)
        self.assertIn("沿用原运行的输入", err["error"])
        status, _ = self.c.req("POST", "/api/workflow/run", {"resumeFrom": ""})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow/run", {"resumeFrom": "run-missing"})
        self.assertEqual(status, 404)

        status, result = self.c.req("POST", "/api/workflow/run", {"resumeFrom": failed_id})
        self.assertEqual(status, 200)
        out2 = f"回复[你是乙。]:{out1}"
        out3 = f"回复[你是丙。]:{out2}"
        self.assertEqual(result["output"], out3)
        self.assertEqual(result["resumedFrom"], failed_id)
        self.assertEqual(result["reused"], ["node-1"])
        self.assertEqual([step["id"] for step in result["steps"]],
                         ["node-1", "node-2", "node-3"])
        self.assertTrue(result["steps"][0]["reused"])
        self.assertEqual(result["steps"][0]["outputPrompt"], out1)
        self.assertEqual(result["steps"][1]["inputPrompt"], f"你是乙。\n\n{out1}")
        self.assertEqual(result["steps"][1]["outputPrompt"], out2)
        # 只重新调用未复用的节点
        self.assertEqual(len(self.mock_server.requests), 2)
        status, logs = self.c.req("GET", "/api/log")
        resumed = logs["runs"][-1]
        self.assertEqual(resumed["runId"], result["runId"])
        self.assertEqual(resumed["kind"], "workflow")
        self.assertEqual(resumed["resumedFrom"], failed_id)
        self.assertEqual(resumed["reusedNodeIds"], ["node-1"])
        self.assertEqual(resumed["nodeOutputs"],
                         {"node-1": out1, "node-2": out2, "node-3": out3})
        self.assertEqual([e["nodeId"] for e in resumed["events"]], ["node-2", "node-3"])
        self.assertEqual(resumed["input"], "start")
        status, _ = self.c.req("POST", "/api/workflow/run", {"resumeFrom": result["runId"]})
        self.assertEqual(status, 409)

    def test_resume_recomputes_when_config_changed(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("bad-model", "sk-1")
        prompts = {}
        for role in ("甲", "乙", "丙"):
            _, s = self.add_prompt(f"你是{role}。")
            prompts[role] = s["prompts"][-1]["id"]
        self.add_member("甲", [prompts["甲"]], "deepseek-flash")
        self.add_member("乙", [prompts["乙"]], "deepseek-flash")
        self.add_member("丙", [prompts["丙"]], "bad-model")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("POST", "/api/workflow", {"memberId": "丙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["node-3"]})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-2"], "to": ["ShowUser"]})

        self.mock_server.fail_model = "bad-model"
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 502)
        status, logs = self.c.req("GET", "/api/log")
        failed_id = logs["runs"][-1]["runId"]

        # 修改上游节点甲的提示词：甲与下游乙的快照均不应复用
        status, _ = self.c.req("PUT", f"/api/prompts/{prompts['甲']}", {"content": "你是甲二号。"})
        self.assertEqual(status, 200)
        status, _ = self.c.req("PUT", "/api/members/丙", {"modelId": "deepseek-flash"})
        self.assertEqual(status, 200)
        self.mock_server.fail_model = None
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"resumeFrom": failed_id})
        self.assertEqual(status, 200)
        self.assertEqual(result["reused"], [])
        self.assertEqual(len(self.mock_server.requests), 3)
        out1_new = "回复[你是甲二号。]:go"
        out2_new = f"回复[你是乙。]:{out1_new}"
        self.assertEqual(result["output"], f"回复[你是丙。]:{out2_new}")

        # 仅修改 node-2 配置：上游 node-1 仍可复用，node-2 与下游重算
        self.c.req("PUT", "/api/members/丙", {"modelId": "bad-model"})
        self.mock_server.fail_model = "bad-model"
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 502)
        status, logs = self.c.req("GET", "/api/log")
        failed_id2 = logs["runs"][-1]["runId"]
        self.assertEqual(set(logs["runs"][-1]["nodeOutputs"]), {"node-1", "node-2"})
        self.c.req("PUT", "/api/members/丙", {"modelId": "deepseek-flash"})
        status, _ = self.c.req("PUT", "/api/workflow/node-2", {"taskMaxTokens": 2048})
        self.assertEqual(status, 200)
        self.mock_server.fail_model = None
        self.mock_server.requests.clear()
        status, result2 = self.c.req("POST", "/api/workflow/run", {"resumeFrom": failed_id2})
        self.assertEqual(status, 200)
        self.assertEqual(result2["reused"], ["node-1"])
        self.assertEqual(len(self.mock_server.requests), 2)
        self.assertEqual(self.mock_server.requests[0]["max_tokens"], 2048)

    def test_node_rerun_uses_upstream_snapshots(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("bad-model", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        _, s = self.add_prompt("你是乙。")
        p2 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [p2], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙", "labelSources": True})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["ShowUser"]})
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 200)
        run_id = result["runId"]
        out1 = "回复[你是甲。]:go"
        user_for_node2 = f"【来源：node-1 · 甲】\n{out1}"
        out2 = f"回复[你是乙。]:{user_for_node2}"
        self.assertEqual(result["output"], out2)

        # 单节点重跑仅调用该节点，复用来源运行的上游输出快照
        self.mock_server.requests.clear()
        status, rerun = self.c.req("POST", "/api/workflow/node-2/rerun", {"runId": run_id})
        self.assertEqual(status, 200)
        self.assertTrue(rerun["ok"])
        self.assertEqual(rerun["nodeId"], "node-2")
        self.assertEqual(rerun["sourceRunId"], run_id)
        self.assertNotEqual(rerun["runId"], run_id)
        self.assertEqual(rerun["output"], out2)
        self.assertEqual(len(self.mock_server.requests), 1)
        self.assertEqual(self.mock_server.requests[0]["messages"][1],
                         {"role": "user", "content": user_for_node2})
        self.assertEqual(rerun["steps"][0]["inputPrompt"],
                         f"你是乙。\n\n{user_for_node2}")
        status, logs = self.c.req("GET", "/api/log")
        rec = logs["runs"][-1]
        self.assertEqual(rec["kind"], "node-rerun")
        self.assertEqual(rec["sourceRunId"], run_id)
        self.assertEqual(rec["rerunNodeId"], "node-2")
        self.assertEqual(rec["status"], "success")
        self.assertEqual(rec["nodeOutputs"], {"node-2": out2})
        self.assertEqual([e["nodeId"] for e in rec["events"]], ["node-2"])

        # 源节点重跑使用来源运行的用户输入；节点重跑记录不能继续运行
        self.mock_server.requests.clear()
        status, rerun1 = self.c.req("POST", "/api/workflow/node-1/rerun", {"runId": run_id})
        self.assertEqual(status, 200)
        self.assertEqual(rerun1["output"], out1)
        self.assertEqual(self.mock_server.requests[0]["messages"][1],
                         {"role": "user", "content": "go"})
        status, _ = self.c.req("POST", "/api/workflow/run", {"resumeFrom": rerun["runId"]})
        self.assertEqual(status, 409)

        # 参数与引用校验：缺 runId / 节点不存在 / 运行不存在
        status, _ = self.c.req("POST", "/api/workflow/node-2/rerun", {})
        self.assertEqual(status, 400)
        status, _ = self.c.req("POST", "/api/workflow/node-99/rerun", {"runId": run_id})
        self.assertEqual(status, 404)
        status, _ = self.c.req("POST", "/api/workflow/node-2/rerun", {"runId": "run-missing"})
        self.assertEqual(status, 404)

        # 来源运行没有上游输出快照时拒绝重跑
        self.c.req("PUT", "/api/members/甲", {"modelId": "bad-model"})
        self.mock_server.fail_model = "bad-model"
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "go2"})
        self.assertEqual(status, 502)
        status, logs = self.c.req("GET", "/api/log")
        failed_id = logs["runs"][-1]["runId"]
        self.assertEqual(logs["runs"][-1]["nodeOutputs"], {})
        status, err = self.c.req("POST", "/api/workflow/node-2/rerun", {"runId": failed_id})
        self.assertEqual(status, 409)
        self.assertIn("node-1", err["error"])
        self.assertIn("没有输出快照", err["error"])

        # 重跑失败记录为 failed，不影响来源运行
        self.mock_server.fail_model = None
        self.c.req("PUT", "/api/members/乙", {"modelId": "bad-model"})
        self.mock_server.fail_model = "bad-model"
        status, err = self.c.req("POST", "/api/workflow/node-2/rerun", {"runId": run_id})
        self.assertEqual(status, 502)
        self.assertIn("节点 node-2 重跑失败", err["error"])
        status, logs = self.c.req("GET", "/api/log")
        rec = logs["runs"][-1]
        self.assertEqual(rec["kind"], "node-rerun")
        self.assertEqual(rec["status"], "failed")
        self.assertIn("节点 node-2 重跑失败", rec["error"])
        self.assertEqual(rec["nodeOutputs"], {})
        base_rec = next(r for r in logs["runs"] if r["runId"] == run_id)
        self.assertEqual(base_rec["status"], "success")

    def test_resume_stream_marks_reused_nodes(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("bad-model", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        _, s = self.add_prompt("你是乙。")
        p2 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [p2], "bad-model")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["ShowUser"]})
        self.mock_server.fail_model = "bad-model"
        status, _ = self.c.req("POST", "/api/workflow/run", {"input": "go"})
        self.assertEqual(status, 502)
        status, logs = self.c.req("GET", "/api/log")
        failed_id = logs["runs"][-1]["runId"]
        self.mock_server.fail_model = None
        self.c.req("PUT", "/api/members/乙", {"modelId": "deepseek-flash"})

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"resumeFrom": failed_id}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/workflow/run/stream", body=body,
                     headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        raw = res.read().decode("utf-8")
        conn.close()
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        start = events[0]
        self.assertEqual(start["type"], "start")
        self.assertEqual(start["resumedFrom"], failed_id)
        self.assertEqual(start["reused"], ["node-1"])
        self.assertEqual(start["total"], 2)
        self.assertEqual(start["order"], ["node-1", "node-2"])
        self.assertEqual(start["input"], "go")
        node_starts = [e["id"] for e in events if e["type"] == "node_start"]
        self.assertEqual(node_starts, ["node-2"])
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertEqual(done["resumedFrom"], failed_id)
        self.assertEqual(done["reused"], ["node-1"])
        self.assertEqual([s["id"] for s in done["steps"]], ["node-1", "node-2"])
        self.assertTrue(done["steps"][0]["reused"])
        out1 = "回复[你是甲。]:go"
        self.assertEqual(done["steps"][1]["inputPrompt"], f"你是乙。\n\n{out1}")

        # 非失败/取消运行不能流式续跑，且在校验阶段返回普通 JSON
        status, err = self.c.req("POST", "/api/workflow/run/stream", {
            "resumeFrom": done["runId"],
        })
        self.assertEqual(status, 409)
        self.assertIn("仅失败或已取消的运行可以继续", err["error"])

    def test_conditional_branch_keyword_regex_and_skip(self):
        self.add_model("deepseek-flash", "sk-1")
        pids = {}
        for role in ("甲", "乙", "丙"):
            _, s = self.add_prompt(f"你是{role}。")
            pids[role] = s["prompts"][-1]["id"]
            self.add_member(role, [pids[role]], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("POST", "/api/workflow", {"memberId": "丙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2", "node-3"]})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["ShowUser"]})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-1"], "to": ["ShowUser"]})

        # 规则校验
        bad_rules = [
            ({"branchRules": "x"}, "规则列表"),
            ({"branchRules": ["x"]}, "对象"),
            ({"branchRules": [{"to": "node-1", "type": "keyword", "pattern": "a"}]}, "下游节点"),
            ({"branchRules": [{"to": "node-2", "type": "bad", "pattern": "a"}]}, "规则类型"),
            ({"branchRules": [{"to": "node-2", "type": "keyword", "pattern": "  "}]}, "不能为空"),
            ({"branchRules": [{"to": "node-2", "type": "keyword", "pattern": "|"}]}, "至少需要一个"),
            ({"branchRules": [{"to": "node-2", "type": "regex", "pattern": "["}]}, "正则表达式不合法"),
            ({"branchRules": [
                {"to": "node-2", "type": "default", "pattern": ""},
                {"to": "node-3", "type": "default", "pattern": ""},
            ]}, "最多只能设置一个默认分支"),
            ({"branchRules": [{"to": "node-2", "type": "default", "pattern": "x"}]}, "默认分支不能设置匹配内容"),
            ({"branchRules": [
                {"to": "node-2", "type": "keyword", "pattern": "a"},
                {"to": "node-2", "type": "default", "pattern": ""},
            ]}, "规则重复"),
        ]
        for payload, needle in bad_rules:
            status, err = self.c.req("PUT", "/api/workflow/node-1", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn(needle, err["error"])

        status, state = self.c.req("PUT", "/api/workflow/node-1", {
            "branchRules": [
                {"to": "node-2", "type": "keyword", "pattern": "pass|通过"},
                {"to": "node-3", "type": "default", "pattern": ""},
            ],
        })
        self.assertEqual(status, 200)
        self.assertEqual(len(state["workflow"][0]["branchRules"]), 2)

        # 关键词命中：只执行 node-2，node-3 被跳过
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "please pass"})
        self.assertEqual(status, 200)
        out1 = "回复[你是甲。]:please pass"
        out2 = f"回复[你是乙。]:{out1}"
        self.assertEqual(result["output"], out2)
        self.assertEqual([s["id"] for s in result["steps"]], ["node-1", "node-2", "node-3"])
        self.assertFalse(result["steps"][1].get("skipped"))
        self.assertTrue(result["steps"][2]["skipped"])
        self.assertEqual(result["steps"][2]["reason"], "条件分支未命中")
        self.assertEqual([r["model"] for r in self.mock_server.requests], ["deepseek-flash"] * 2)
        self.assertEqual(len(self.mock_server.requests), 2)
        status, logs = self.c.req("GET", "/api/log")
        rec = logs["runs"][-1]
        self.assertEqual(rec["skippedNodeIds"], ["node-3"])
        self.assertEqual(set(rec["nodeOutputs"]), {"node-1", "node-2"})
        self.assertEqual([e["nodeId"] for e in rec["events"]], ["node-1", "node-2"])

        # 未命中关键词 + 默认分支：只执行 node-3，node-2 被跳过；流式推送 node_skipped
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"input": "other"}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/workflow/run/stream", body=body,
                     headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        raw = res.read().decode("utf-8")
        conn.close()
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        skipped_events = [e for e in events if e["type"] == "node_skipped"]
        self.assertEqual([e["id"] for e in skipped_events], ["node-2"])
        self.assertEqual(skipped_events[0]["reason"], "条件分支未命中")
        node_starts = [e["id"] for e in events if e["type"] == "node_start"]
        self.assertEqual(node_starts, ["node-1", "node-3"])
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(any(s["id"] == "node-2" and s.get("skipped") for s in done["steps"]))
        out3 = "回复[你是丙。]:回复[你是甲。]:other"
        self.assertEqual(done["output"], out3)

        # 正则匹配覆盖默认分支：输出需匹配 ok + 数字
        status, _ = self.c.req("PUT", "/api/workflow/node-1", {
            "branchRules": [
                {"to": "node-2", "type": "regex", "pattern": r":ok\d+$"},
                {"to": "node-3", "type": "default", "pattern": ""},
            ],
        })
        self.assertEqual(status, 200)
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "ok123"})
        self.assertEqual(status, 200)
        self.assertEqual(result["output"], "回复[你是乙。]:回复[你是甲。]:ok123")
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "ok"})
        self.assertEqual(status, 200)
        self.assertEqual(result["output"], "回复[你是丙。]:回复[你是甲。]:ok")

    def test_conditional_branch_fan_in_with_skipped_branch(self):
        self.add_model("deepseek-flash", "sk-1")
        for role in ("甲", "乙", "丙", "丁"):
            _, s = self.add_prompt(f"你是{role}。")
            pid = s["prompts"][-1]["id"]
            self.add_member(role, [pid], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("POST", "/api/workflow", {"memberId": "丙"})
        self.c.req("POST", "/api/workflow", {"memberId": "丁"})
        self.c.req("PUT", "/api/workflow/node-1", {
            "to": ["node-2", "node-3"],
            "branchRules": [
                {"to": "node-2", "type": "keyword", "pattern": "yes"},
                {"to": "node-3", "type": "default", "pattern": ""},
            ],
        })
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["node-4"]})
        self.c.req("PUT", "/api/workflow/node-3", {"from": ["node-1"], "to": ["node-4"]})
        self.c.req("PUT", "/api/workflow/node-4", {"from": ["node-2", "node-3"], "to": ["ShowUser"]})

        status, result = self.c.req("POST", "/api/workflow/run", {"input": "yes go"})
        self.assertEqual(status, 200)
        out1 = "回复[你是甲。]:yes go"
        out2 = f"回复[你是乙。]:{out1}"
        out4 = f"回复[你是丁。]:{out2}"
        self.assertEqual(result["output"], out4)
        steps = {s["id"]: s for s in result["steps"]}
        self.assertTrue(steps["node-3"].get("skipped"))
        self.assertEqual(steps["node-4"]["inputPrompt"], f"你是丁。\n\n{out2}")
        self.assertEqual(steps["node-4"]["outputPrompt"], out4)
        status, logs = self.c.req("GET", "/api/log")
        self.assertEqual(logs["runs"][-1]["skippedNodeIds"], ["node-3"])
        # 跳过向后传播：node-3 的子节点 node-4 仍由 node-2 激活并执行
        self.assertEqual(set(logs["runs"][-1]["nodeOutputs"]), {"node-1", "node-2", "node-4"})

    def test_loop_node_fixed_iterations(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        _, s = self.add_prompt("你是乙。")
        p2 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [p2], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"], "loopCount": 2})
        self.c.req("PUT", "/api/workflow/node-2", {"from": ["node-1"], "to": ["ShowUser"]})

        # loopCount 校验
        for bad in (0, 21, "x", True):
            status, err = self.c.req("PUT", "/api/workflow/node-1", {"loopCount": bad})
            self.assertEqual(status, 400, bad)
            self.assertIn("循环次数", err["error"])
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"loopCount": "2"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["loopCount"], 2)

        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/run", {"input": "迭代"})
        self.assertEqual(status, 200)
        out1 = "回复[你是甲。]:迭代"
        iter2_user = f"迭代\n\n【上一次迭代结果】\n{out1}"
        out2 = f"回复[你是甲。]:{iter2_user}"
        final = f"回复[你是乙。]:{out2}"
        self.assertEqual(result["output"], final)
        self.assertEqual(len(self.mock_server.requests), 3)
        self.assertEqual(self.mock_server.requests[0]["messages"][1],
                         {"role": "user", "content": "迭代"})
        self.assertEqual(self.mock_server.requests[1]["messages"][1],
                         {"role": "user", "content": iter2_user})
        self.assertEqual(self.mock_server.requests[2]["messages"][1],
                         {"role": "user", "content": out2})
        steps = result["steps"]
        self.assertEqual([s["id"] for s in steps], ["node-1", "node-2"])
        self.assertEqual(steps[0]["iterations"], [out1, out2])
        self.assertEqual(steps[0]["loopCount"], 2)
        self.assertEqual(steps[0]["outputPrompt"], out2)
        self.assertEqual(steps[1]["outputPrompt"], final)
        self.assertNotIn("iterations", steps[1])
        status, logs = self.c.req("GET", "/api/log")
        rec = logs["runs"][-1]
        self.assertEqual([(e["nodeId"], e.get("iteration", 1)) for e in rec["events"]],
                         [("node-1", 1), ("node-1", 2), ("node-2", 1)])
        self.assertEqual(rec["nodeOutputs"], {"node-1": out2, "node-2": final})

        # 单节点重跑循环节点同样执行固定次数
        self.mock_server.requests.clear()
        status, rerun = self.c.req("POST", "/api/workflow/node-1/rerun", {"runId": rec["runId"]})
        self.assertEqual(status, 200)
        self.assertEqual(rerun["output"], out2)
        self.assertEqual(len(self.mock_server.requests), 2)
        step = rerun["steps"][0]
        self.assertEqual(step["iterations"], [out1, out2])
        self.assertEqual(step["loopCount"], 2)


    def test_templates_builtin_save_apply_delete(self):
        # 内置模板列表
        status, data = self.c.req("GET", "/api/templates")
        self.assertEqual(status, 200)
        builtin_ids = [t["id"] for t in data["templates"] if t["builtin"]]
        self.assertEqual(builtin_ids, [
            "builtin-pipeline", "builtin-fanout", "builtin-branch", "builtin-loop",
        ])
        self.assertIn("description", data["templates"][0])
        self.assertGreater(data["templates"][0]["nodeCount"], 0)

        # 空工作流不能保存模板；无成员不能套用内置模板
        status, err = self.c.req("POST", "/api/templates", {"name": "空"})
        self.assertEqual(status, 400)
        self.assertIn("尚无节点", err["error"])
        status, err = self.c.req("POST", "/api/templates/builtin-pipeline/apply", {})
        self.assertEqual(status, 400)
        self.assertIn("至少一个成员", err["error"])

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [], "deepseek-flash")

        # 顺序流水线：成员循环分配，默认字段齐全
        status, state = self.c.req("POST", "/api/templates/builtin-pipeline/apply", {})
        self.assertEqual(status, 200)
        nodes = state["workflow"]
        self.assertEqual([n["id"] for n in nodes], ["node-1", "node-2", "node-3"])
        self.assertEqual([n["memberId"] for n in nodes], ["甲", "乙", "甲"])
        self.assertEqual(nodes[0]["from"], ["UserInput"])
        self.assertEqual(nodes[0]["to"], ["node-2"])
        self.assertEqual(nodes[1]["from"], ["node-1"])
        self.assertEqual(nodes[1]["to"], ["node-3"])
        self.assertEqual(nodes[2]["from"], ["node-2"])
        self.assertEqual(nodes[2]["to"], ["ShowUser"])
        for node in nodes:
            self.assertEqual(node["taskMaxTokens"], 10000)
            self.assertEqual(node["toolNames"], [])
            self.assertEqual(node["toolMaxRounds"], 8)
            self.assertEqual(node["maxRetries"], 0)
            self.assertEqual(node["loopCount"], 1)
            self.assertEqual(node["branchRules"], [])
            self.assertEqual(node["nodePromptIds"], [])
            self.assertFalse(node["labelSources"])
            self.assertEqual(node["label"], "")

        # 空工作流套用时不产生自动快照
        status, versions = self.c.req("GET", "/api/versions")
        self.assertEqual(status, 200)
        self.assertEqual(versions["versions"], [])

        # 条件分支模板：branchRules 目标合法；套用前自动快照
        status, state = self.c.req("POST", "/api/templates/builtin-branch/apply", {})
        self.assertEqual(status, 200)
        status, versions = self.c.req("GET", "/api/versions")
        self.assertEqual(len(versions["versions"]), 1)
        self.assertTrue(versions["versions"][0]["auto"])
        self.assertIn("套用模板前", versions["versions"][0]["name"])
        self.assertIn("条件分支与默认分支", versions["versions"][0]["name"])
        self.assertEqual(versions["versions"][0]["nodeCount"], 3)
        by_id = {n["id"]: n for n in state["workflow"]}
        self.assertEqual(by_id["node-1"]["branchRules"], [
            {"to": "node-2", "type": "keyword", "pattern": "通过|OK"},
            {"to": "node-3", "type": "default", "pattern": ""},
        ])
        self.assertEqual(by_id["node-1"]["label"], "路由")
        self.assertEqual(by_id["node-4"]["from"], ["node-2", "node-3"])
        self.assertTrue(by_id["node-4"]["labelSources"])
        self.assertEqual(by_id["node-4"]["label"], "汇总")

        # 循环模板 / 并行模板
        status, state = self.c.req("POST", "/api/templates/builtin-loop/apply", {})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["loopCount"], 3)
        status, state = self.c.req("POST", "/api/templates/builtin-fanout/apply", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(state["workflow"]), 4)
        self.assertEqual(state["workflow"][0]["to"], ["node-2", "node-3"])
        self.assertEqual(state["workflow"][3]["from"], ["node-2", "node-3"])
        self.assertEqual(state["workflow"][3]["to"], ["ShowUser"])
        self.assertEqual(state["workflow"][3]["memberId"], "乙")

        # 不存在的模板
        status, _ = self.c.req("POST", "/api/templates/tpl-missing/apply", {})
        self.assertEqual(status, 404)

        # 保存当前工作流为模板
        status, err = self.c.req("POST", "/api/templates", {"name": "  "})
        self.assertEqual(status, 400)
        status, err = self.c.req("POST", "/api/templates", {"name": "x" * 41})
        self.assertEqual(status, 400)
        self.assertIn("40", err["error"])
        status, err = self.c.req("POST", "/api/templates", {"name": "ok", "description": "d" * 201})
        self.assertEqual(status, 400)
        status, err = self.c.req("POST", "/api/templates", {"name": "ok", "description": 123})
        self.assertEqual(status, 400)
        status, saved = self.c.req("POST", "/api/templates", {
            "name": "我的并行模板", "description": " 说明 ",
        })
        self.assertEqual(status, 200)
        created = saved["created"]
        self.assertFalse(created["builtin"])
        self.assertEqual(created["name"], "我的并行模板")
        self.assertEqual(created["description"], "说明")
        self.assertEqual(created["nodeCount"], 4)
        tid = created["id"]
        self.assertTrue(any(t["id"] == tid for t in saved["templates"]))
        self.assertTrue((self.data_file.parent / "templates.json").exists())
        # 重名冲突
        status, err = self.c.req("POST", "/api/templates", {"name": "我的并行模板"})
        self.assertEqual(status, 409)
        self.assertIn("已存在", err["error"])

        # 修改当前工作流后套用自定义模板可恢复保存时的配置
        status, state = self.c.req("POST", "/api/workflow/import", {
            "workflow": [
                {"id": "x", "memberId": "乙", "from": ["UserInput"], "to": ["ShowUser"]},
            ],
        })
        self.assertEqual(status, 200)
        self.assertEqual(len(state["workflow"]), 1)
        status, state = self.c.req("POST", f"/api/templates/{tid}/apply", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(state["workflow"]), 4)
        self.assertEqual(state["workflow"][0]["to"], ["node-2", "node-3"])

        # 内置模板不可删除，自定义模板可删除
        status, err = self.c.req("DELETE", "/api/templates/builtin-pipeline")
        self.assertEqual(status, 403)
        status, err = self.c.req("DELETE", "/api/templates/tpl-missing")
        self.assertEqual(status, 404)
        status, remaining = self.c.req("DELETE", f"/api/templates/{tid}")
        self.assertEqual(status, 200)
        self.assertFalse(any(t["id"] == tid for t in remaining["templates"]))
        # 持久化：重新读取文件不再包含已删除模板
        raw = json.loads((self.data_file.parent / "templates.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["templates"], [])

    def test_versions_snapshot_rollback_delete(self):
        # 空工作流不能创建快照
        status, err = self.c.req("POST", "/api/versions", {"name": "空"})
        self.assertEqual(status, 400)
        self.assertIn("尚无节点", err["error"])
        self.assertEqual(self.c.req("GET", "/api/versions")[1], {"versions": []})

        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("PUT", "/api/workflow/node-1", {"to": ["node-2"], "nodePromptIds": [p1]})
        self.c.req("PUT", "/api/workflow/node-2", {
            "from": ["node-1"], "to": ["ShowUser"], "label": "旧标签",
        })

        # 名称校验
        status, err = self.c.req("POST", "/api/versions", {"name": "x" * 41})
        self.assertEqual(status, 400)
        status, err = self.c.req("POST", "/api/versions", {"name": 123})
        self.assertEqual(status, 400)

        # 自动命名快照
        status, data = self.c.req("POST", "/api/versions", {})
        self.assertEqual(status, 200)
        auto_name = data["created"]["name"]
        self.assertTrue(auto_name.startswith("快照 "))
        self.assertFalse(data["created"]["auto"])
        self.assertEqual(data["created"]["nodeCount"], 2)

        # 命名快照 v1
        status, data = self.c.req("POST", "/api/versions", {"name": "v1"})
        self.assertEqual(status, 200)
        v1 = data["created"]
        self.assertEqual(v1["name"], "v1")
        self.assertEqual([v["name"] for v in data["versions"]], ["v1", auto_name])
        self.assertNotIn("workflow", data["versions"][0])

        # 修改工作流：改标签 + 增加节点
        self.c.req("PUT", "/api/workflow/node-2", {"label": "新标签"})
        self.c.req("POST", "/api/workflow", {"memberId": "乙", "from": ["node-2"], "to": ["ShowUser"]})
        status, state = self.c.req("GET", "/api/state")
        self.assertEqual(len(state["workflow"]), 3)
        self.assertEqual(state["workflow"][1]["label"], "新标签")

        # 回滚 v1：恢复 2 节点与旧标签，并生成“回滚前自动快照”
        status, state = self.c.req("POST", f"/api/versions/{v1['id']}/rollback", {})
        self.assertEqual(status, 200)
        self.assertEqual([n["id"] for n in state["workflow"]], ["node-1", "node-2"])
        self.assertEqual(state["workflow"][1]["label"], "旧标签")
        self.assertEqual(state["workflow"][1]["from"], ["node-1"])
        self.assertEqual(state["workflow"][1]["to"], ["ShowUser"])
        self.assertEqual(state["workflow"][0]["memberId"], "甲")
        self.assertEqual(state["workflow"][0]["nodePromptIds"], [p1])
        status, versions = self.c.req("GET", "/api/versions")
        names = [v["name"] for v in versions["versions"]]
        self.assertEqual(names[0], "回滚前自动快照")
        self.assertTrue(versions["versions"][0]["auto"])
        self.assertEqual(versions["versions"][0]["nodeCount"], 3)
        self.assertIn("v1", names)
        self.assertTrue((self.data_file.parent / "versions.json").exists())

        # 不存在的版本
        status, err = self.c.req("POST", "/api/versions/ver-missing/rollback", {})
        self.assertEqual(status, 404)
        status, err = self.c.req("DELETE", "/api/versions/ver-missing")
        self.assertEqual(status, 404)

        # 删除快照
        status, remaining = self.c.req("DELETE", f"/api/versions/{v1['id']}")
        self.assertEqual(status, 200)
        self.assertNotIn(v1["id"], [v["id"] for v in remaining["versions"]])
        raw = json.loads((self.data_file.parent / "versions.json").read_text(encoding="utf-8"))
        self.assertNotIn(v1["id"], [v["id"] for v in raw["versions"]])

    def test_workflow_export_import_and_single_node_import(self):
        self.add_model("deepseek-flash", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")
        self.add_member("乙", [], "deepseek-flash")
        self.c.req("POST", "/api/workflow", {"memberId": "甲", "from": ["UserInput"]})
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.c.req("PUT", "/api/workflow/node-1", {
            "to": ["node-2"], "nodePromptIds": [p1], "taskMaxTokens": 1234,
            "loopCount": 2, "maxRetries": 1, "label": "入口",
            "branchRules": [{"to": "node-2", "type": "keyword", "pattern": "go"}],
        })
        self.c.req("PUT", "/api/workflow/node-2", {
            "from": ["node-1"], "to": ["ShowUser"], "labelSources": True, "label": "出口",
        })

        # 导出当前工作流
        status, exported = self.c.req("GET", "/api/workflow/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["format"], "workflow-agents.workflow")
        self.assertEqual(exported["version"], 1)
        self.assertEqual(exported["nodeCount"], 2)
        state = self.c.req("GET", "/api/state")[1]
        self.assertEqual(exported["workflow"], state["workflow"])

        # 修改当前工作流后导入导出内容：恢复并生成自动快照
        self.c.req("POST", "/api/workflow", {"memberId": "乙"})
        self.assertEqual(len(self.c.req("GET", "/api/state")[1]["workflow"]), 3)
        status, state = self.c.req("POST", "/api/workflow/import", exported)
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"], exported["workflow"])
        status, versions = self.c.req("GET", "/api/versions")
        self.assertEqual(versions["versions"][0]["name"], "导入流程前自动快照")
        self.assertEqual(versions["versions"][0]["nodeCount"], 3)
        self.assertTrue(versions["versions"][0]["auto"])

        # 自定义 ID 重映射与单边连线的对称补全
        status, state = self.c.req("POST", "/api/workflow/import", {
            "workflow": [
                {"id": "a", "memberId": "甲", "from": ["UserInput"], "to": ["b", "c"],
                 "branchRules": [
                     {"to": "b", "type": "keyword", "pattern": "yes"},
                     {"to": "c", "type": "default", "pattern": ""},
                     {"to": "a", "type": "default", "pattern": ""},
                 ]},
                {"id": "b", "memberId": "乙", "from": ["a"], "to": ["d"]},
                {"id": "c", "memberId": "乙", "from": ["b"], "to": ["d"]},
                {"id": "d", "memberId": "甲", "from": ["d"], "to": ["ShowUser"]},
            ],
        })
        self.assertEqual(status, 400)  # 节点 d from 引用自身
        # 单边声明：c.from 指向 b，但 b.to 只声明 d；应补全 b.to 含 c
        status, state = self.c.req("POST", "/api/workflow/import", {
            "workflow": [
                {"id": "a", "memberId": "甲", "from": ["UserInput"], "to": ["b", "c"],
                 "branchRules": [
                     {"to": "b", "type": "keyword", "pattern": "yes"},
                     {"to": "c", "type": "default", "pattern": ""},
                     {"to": "a", "type": "default", "pattern": ""},
                 ]},
                {"id": "b", "memberId": "乙", "from": ["a"], "to": ["d"]},
                {"id": "c", "memberId": "乙", "from": ["b"], "to": ["d"]},
                {"id": "d", "memberId": "甲", "from": ["b", "c"], "to": ["ShowUser"]},
            ],
            "extra": "ignored",
        })
        self.assertEqual(status, 200)
        nodes = {n["id"]: n for n in state["workflow"]}
        self.assertEqual(list(nodes), ["node-1", "node-2", "node-3", "node-4"])
        self.assertEqual(nodes["node-1"]["branchRules"], [
            {"to": "node-2", "type": "keyword", "pattern": "yes"},
            {"to": "node-3", "type": "default", "pattern": ""},
        ])
        self.assertEqual(nodes["node-2"]["from"], ["node-1"])
        self.assertEqual(set(nodes["node-2"]["to"]), {"node-3", "node-4"})
        self.assertEqual(nodes["node-3"]["from"], ["node-2", "node-1"])
        self.assertIn("node-3", nodes["node-2"]["to"])
        self.assertEqual(nodes["node-4"]["from"], ["node-2", "node-3"])
        self.assertEqual(nodes["node-4"]["to"], ["ShowUser"])

        # 导入校验失败不改变当前工作流
        bad_payloads = [
            ("workflow", [], "节点列表"),
            ("workflow", "x", "节点列表"),
            ("workflow", ["x"], "必须是对象"),
            ("workflow", [{"id": "a", "memberId": "甲"}, {"id": "a", "memberId": "甲"}], "重复"),
            ("workflow", [{"id": "a", "memberId": "无"}], "不存在"),
            ("workflow", [{"id": "a", "memberId": "甲", "to": ["zz"]}], "不存在的节点"),
            ("workflow", [{"id": "a", "memberId": "甲", "from": ["ShowUser"]}], "ShowUser"),
            ("workflow", [{"id": "a", "memberId": "甲", "to": ["UserInput"]}], "UserInput"),
            ("workflow", [
                {"id": "a", "memberId": "甲", "from": ["b"], "to": ["b"]},
                {"id": "b", "memberId": "乙", "from": ["a"], "to": ["a"]},
            ], "相同的节点"),
            ("workflow", [{"id": "a", "memberId": "甲", "toolNames": ["nope"]}], "工具"),
            ("workflow", [{"id": "a", "memberId": "甲", "taskMaxTokens": 0}], "token"),
            ("workflow", [{"id": "a", "memberId": "甲", "loopCount": 21}], "循环次数"),
            ("workflow", [{"id": f"n{i}", "memberId": "甲"} for i in range(201)], "200"),
        ]
        before = self.c.req("GET", "/api/state")[1]
        versions_before = self.c.req("GET", "/api/versions")[1]
        for key, raw_nodes, needle in bad_payloads:
            status, err = self.c.req("POST", "/api/workflow/import", {key: raw_nodes})
            self.assertEqual(status, 400, (raw_nodes if isinstance(raw_nodes, str) else len(raw_nodes), err))
            self.assertIn(needle, err["error"])
        self.assertEqual(self.c.req("GET", "/api/state")[1], before)
        self.assertEqual(self.c.req("GET", "/api/versions")[1], versions_before)

        # 单节点导入：不复制连接与分支规则，过滤不存在的提示词
        status, err = self.c.req("POST", "/api/workflow/import-node", {})
        self.assertEqual(status, 400)
        status, err = self.c.req("POST", "/api/workflow/import-node", {"node": "x"})
        self.assertEqual(status, 400)
        status, err = self.c.req("POST", "/api/workflow/import-node", {
            "node": {"memberId": "无", "label": "x"},
        })
        self.assertEqual(status, 400)
        status, state = self.c.req("POST", "/api/workflow/import-node", {
            "node": {
                "id": "node-99", "memberId": "乙",
                "nodePromptIds": [p1, "missing-prompt"],
                "taskMaxTokens": 777, "toolNames": [], "toolMaxRounds": 4,
                "labelSources": True, "label": "导入节点", "maxRetries": 2,
                "loopCount": 3, "from": ["UserInput"], "to": ["ShowUser"],
                "branchRules": [{"to": "ShowUser", "type": "keyword", "pattern": "x"}],
            },
        })
        self.assertEqual(status, 200)
        imported = state["workflow"][-1]
        self.assertEqual(imported["id"], "node-5")
        self.assertEqual(imported["memberId"], "乙")
        self.assertEqual(imported["nodePromptIds"], [p1])
        self.assertEqual(imported["taskMaxTokens"], 777)
        self.assertEqual(imported["toolMaxRounds"], 4)
        self.assertTrue(imported["labelSources"])
        self.assertEqual(imported["label"], "导入节点")
        self.assertEqual(imported["maxRetries"], 2)
        self.assertEqual(imported["loopCount"], 3)
        self.assertEqual(imported["from"], [])
        self.assertEqual(imported["to"], [])
        self.assertEqual(imported["branchRules"], [])
        # 不影响其他节点的连接
        self.assertEqual(state["workflow"][0]["from"], ["UserInput"])
        self.assertEqual(state["workflow"][0]["to"], ["node-2", "node-3"])


    def test_batch_run_stream_history_and_failure(self):
        self.add_model("deepseek-flash", "sk-1")
        self.add_model("bad-model", "sk-1")
        _, s = self.add_prompt("你是甲。")
        p1 = s["prompts"][-1]["id"]
        self.add_member("甲", [p1], "deepseek-flash")

        # 空工作流时拒绝批量运行
        status, err = self.c.req("POST", "/api/workflow/batch", {"inputs": ["a"]})
        self.assertEqual(status, 400)
        self.assertIn("尚无节点", err["error"])
        self.assertEqual(self.c.req("GET", "/api/batches")[1], {"batches": []})
        self.c.req("POST", "/api/workflow", {
            "memberId": "甲", "from": ["UserInput"], "to": ["ShowUser"],
        })

        # 参数校验
        for payload, needle in [
            ({}, "至少需要一条"),
            ({"inputs": []}, "至少需要一条"),
            ({"inputs": "a"}, "至少需要一条"),
            ({"inputs": [123]}, "必须是文本"),
            ({"inputs": ["a", "  "]}, "不能为空"),
            ({"inputs": [f"x{i}" for i in range(51)]}, "50"),
            ({"inputs": ["a"], "name": "x" * 41}, "40"),
            ({"inputs": ["a"], "name": 12}, "文本"),
        ]:
            status, err = self.c.req("POST", "/api/workflow/batch", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn(needle, err["error"])

        # 同步批量：按序执行
        self.mock_server.requests.clear()
        status, result = self.c.req("POST", "/api/workflow/batch", {
            "inputs": [" alpha ", "beta"], "name": "回归批次",
        })
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "回归批次")
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["succeeded"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual([i["input"] for i in result["items"]], ["alpha", "beta"])
        self.assertEqual([i["output"] for i in result["items"]],
                         ["回复[你是甲。]:alpha", "回复[你是甲。]:beta"])
        self.assertTrue(all(i["runId"] for i in result["items"]))
        self.assertEqual(len(self.mock_server.requests), 2)

        # 运行记录打上批次标记
        status, logs = self.c.req("GET", "/api/log")
        tagged = [r for r in logs["runs"] if r.get("batchId") == result["batchId"]]
        self.assertEqual(len(tagged), 2)
        self.assertEqual([r["batchIndex"] for r in tagged], [1, 2])
        self.assertEqual([r["batchTotal"] for r in tagged], [2, 2])
        self.assertEqual({r["batchName"] for r in tagged}, {"回归批次"})

        # 批次汇总接口
        status, data = self.c.req("GET", "/api/batches")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["batches"]), 1)
        batch = data["batches"][0]
        self.assertEqual(batch["batchId"], result["batchId"])
        self.assertEqual(batch["name"], "回归批次")
        self.assertEqual(batch["total"], 2)
        self.assertEqual(batch["succeeded"], 2)
        self.assertEqual(batch["failed"], 0)
        self.assertEqual([i["input"] for i in batch["items"]], ["alpha", "beta"])
        self.assertEqual([i["status"] for i in batch["items"]], ["success", "success"])

        # 流式批量运行：自动命名 + 事件序列
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = json.dumps({"inputs": ["s1", "s2"]}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/workflow/batch/stream", body=body,
                     headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        raw = res.read().decode("utf-8")
        conn.close()
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        start = events[0]
        self.assertEqual(start["type"], "batch_start")
        self.assertTrue(start["name"].startswith("批量运行 "))
        self.assertEqual(start["total"], 2)
        item_starts = [e for e in events if e["type"] == "item_start"]
        self.assertEqual([e["index"] for e in item_starts], [1, 2])
        item_dones = [e for e in events if e["type"] == "item_done"]
        self.assertEqual([e["index"] for e in item_dones], [1, 2])
        self.assertEqual([e["output"] for e in item_dones],
                         ["回复[你是甲。]:s1", "回复[你是甲。]:s2"])
        nested = [e for e in events if e["type"] == "node_done"]
        self.assertEqual([e["batchIndex"] for e in nested], [1, 2])
        done = events[-1]
        self.assertEqual(done["type"], "batch_done")
        self.assertEqual(done["succeeded"], 2)

        # 单条失败不中断后续输入
        self.c.req("PUT", "/api/members/甲", {"modelId": "bad-model"})
        self.mock_server.fail_model = "bad-model"
        status, failed_batch = self.c.req("POST", "/api/workflow/batch", {
            "inputs": ["f1", "f2"], "name": "失败批次",
        })
        self.assertEqual(status, 200)
        self.assertFalse(failed_batch["ok"])
        self.assertEqual(failed_batch["total"], 2)
        self.assertEqual(failed_batch["succeeded"], 0)
        self.assertEqual(failed_batch["failed"], 2)
        self.assertEqual([i["status"] for i in failed_batch["items"]], ["failed", "failed"])
        self.assertTrue(all("失败" in i["error"] for i in failed_batch["items"]))
        self.assertTrue(all(i["runId"] for i in failed_batch["items"]))
        status, data = self.c.req("GET", "/api/batches")
        self.assertEqual(data["batches"][0]["batchId"], failed_batch["batchId"])
        self.assertEqual(data["batches"][0]["failed"], 2)

        # 流式错误参数返回普通 JSON 400
        status, err = self.c.req("POST", "/api/workflow/batch/stream", {"inputs": []})
        self.assertEqual(status, 400)
        self.assertIn("至少需要一条", err["error"])


FIELDS_ORDER = ("prompts", "models", "members", "workflow")


if __name__ == "__main__":
    unittest.main(verbosity=2)
