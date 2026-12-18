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
        if model == "empty-reply":
            return reply(200, {"model": model, "choices": [{"message": {"content": ""}}]})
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

        # 默认值：不连接 UserInput/ShowUser（from/to 为 null），nodePromptIds 为空列表，taskMaxTokens 默认 10000
        status, state = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"], [{
            "id": "node-1", "memberId": "导演", "nodePromptIds": [],
            "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8,
            "from": None, "to": None,
        }])

        # 引用已有节点与任务提示词
        status, state = self.c.req("POST", "/api/workflow", {
            "memberId": "产品经理", "nodePromptIds": [pid], "from": "UserInput", "to": "node-1",
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][1], {
            "id": "node-2", "memberId": "产品经理", "nodePromptIds": [pid],
            "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8,
            "from": "UserInput", "to": "node-1",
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
            "from": "node-2", "to": "ShowUser",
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
            {"id": "node-1", "memberId": "产品经理", "nodePromptIds": [], "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8, "from": "UserInput", "to": "node-2"},
            {"id": "node-2", "memberId": "导演", "nodePromptIds": [], "taskMaxTokens": 10000, "toolNames": [], "toolMaxRounds": 8, "from": "node-1", "to": "ShowUser"},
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

        # 节点可以不连接输入/输出节点；空字符串等价于清除连接
        status, state = self.c.req("POST", "/api/workflow", {"memberId": "导演"})
        self.assertEqual(status, 200)
        self.assertIsNone(state["workflow"][0]["from"])
        self.assertIsNone(state["workflow"][0]["to"])
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": "UserInput", "to": "ShowUser"})
        self.assertEqual(status, 200)
        self.assertEqual(state["workflow"][0]["from"], "UserInput")
        self.assertEqual(state["workflow"][0]["to"], "ShowUser")
        status, state = self.c.req("PUT", "/api/workflow/node-1", {"from": "", "to": ""})
        self.assertEqual(status, 200)
        self.assertIsNone(state["workflow"][0]["from"])
        self.assertIsNone(state["workflow"][0]["to"])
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


FIELDS_ORDER = ("prompts", "models", "members", "workflow")


if __name__ == "__main__":
    unittest.main(verbosity=2)
