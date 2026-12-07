"""BAT 自测：不联网、不花 token，把链路的每一跳单独钉住。

    python -m unittest discover -s tests -t .      # 在项目目录下执行

两个开关让测试与线上数据隔离：
- BAT_DATA_DIR：整个数据根挪到临时目录，不会写花 data/；
- BAT_WORKERS=0：测试自己一步一步驱动队列，不跑后台循环；
- BAT_DRY_RUN=1：模型那两步换成本地规则，于是**闭环本身**也能断言。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
import unittest

_TMP = tempfile.mkdtemp(prefix="bat-test-")
os.environ["BAT_DATA_DIR"] = _TMP
os.environ["BAT_WORKERS"] = "0"
os.environ["BAT_DRY_RUN"] = "1"

from starlette.testclient import TestClient  # noqa: E402

from bat import config, desk, observe, scheduler, store, web  # noqa: E402
from bat import cs_agent  # noqa: E402


def tearDownModule() -> None:
    shutil.rmtree(_TMP, ignore_errors=True)


class StoreTest(unittest.TestCase):
    def test_append_ids_and_ownership(self):
        a = store.append("user", "甲", "第一条", client="cid-a")
        b = store.append("user", "乙", "第二条", client="cid-b")
        c = store.append("cs", "客服", "回复甲", client="cid-a", reply_to=a["id"])
        self.assertEqual([a["id"], b["id"], c["id"]], [a["id"], a["id"] + 1, a["id"] + 2])
        self.assertEqual([m["content"] for m in store.all_messages("cid-a")], ["第一条", "回复甲"])
        self.assertEqual(len(store.all_messages("cid-b")), 1)

    def test_hidden_message_not_pending(self):
        store.append("user", "甲", "探针", client="cid-h", hidden=True)
        pending = [m["content"] for m in store.pending_user_messages()]
        self.assertNotIn("探针", pending)

    def test_retry_backoff_grows(self):
        store.note_failure(9901)
        first = store.retry_wait(9901)
        store.note_failure(9901)
        second = store.retry_wait(9901)
        self.assertGreater(first, 0)
        self.assertGreater(second, first)
        store.clear_failure(9901)
        self.assertEqual(store.retry_wait(9901), 0.0)

    def test_claim_is_idempotent(self):
        ticket_id = store.create_ticket(audience="学员", need="重复认领", owner="cid-c")
        self.assertTrue(store.claim_ticket(ticket_id))
        self.assertFalse(store.claim_ticket(ticket_id), "同一张单不能被第二个人开工")
        store.recover_in_progress(None, reason="测试收尾")

    def test_recover_in_progress(self):
        ticket_id = store.create_ticket(audience="学员", need="被强杀的工单", owner="cid-r")
        self.assertTrue(store.claim_ticket(ticket_id))
        self.assertEqual(store.tickets(status="in_progress")[-1]["id"], ticket_id)
        self.assertIn(ticket_id, store.recover_in_progress(None, reason="测试回收"))
        self.assertEqual(store.tickets(status="accepted")[-1]["id"], ticket_id)
        self.assertFalse(store.claim_ticket("BAT-不存在"))


class DeskTest(unittest.TestCase):
    def test_write_file_rejects_traversal(self):
        self.assertTrue(desk.write_file("T-1", "../escape.txt", "x").startswith("写不了"))
        self.assertTrue(desk.write_file("T-1", "/abs.txt", "x").startswith("写不了"))
        self.assertTrue(desk.write_file("T-1", "a/../../x.txt", "x").startswith("写不了"))
        self.assertEqual(desk.write_file("T-1", "index.html", "<html></html>"), "index.html")

    def test_file_count_limit(self):
        for i in range(config.DEV_MAX_FILES):
            self.assertFalse(
                desk.write_file("T-2", f"f{i}.html", "x").startswith("写不了"), f"f{i}"
            )
        self.assertTrue(desk.write_file("T-2", "overflow.html", "x").startswith("写不了"))
        # 覆盖已有文件不受数量限制
        self.assertEqual(desk.write_file("T-2", "f0.html", "y"), "f0.html")

    def test_empty_package_is_not_delivered(self):
        self.assertIsNone(desk.deliver("T-3", "空包"))

    def test_deliver_versioning(self):
        # 交付必须对着一张真工单：没这张单时会拒绝出包（模型写错工单号就是这么暴露的）
        ticket_id = store.create_ticket(audience="学员", need="版本链验证", owner="cid-desk")
        desk.write_file(ticket_id, "index.html", "<html>1</html>")
        first = desk.deliver(ticket_id, "第一版")
        self.assertEqual(first["delivery"], f"{ticket_id}-产品包.zip")
        second = desk.deliver(ticket_id, "第二版")
        self.assertEqual(second["delivery"], f"{ticket_id}-产品包-v2.zip")
        self.assertTrue((config.DELIVERABLES_DIR / first["delivery"]).is_file())
        self.assertTrue((config.DELIVERABLES_DIR / second["delivery"]).is_file())

    def test_deliver_without_ticket_is_refused(self):
        desk.write_file("T-幽灵", "index.html", "<html></html>")
        self.assertIsNone(desk.deliver("T-幽灵", "没有这张单"))

    def test_file_content_is_capped(self):
        """模型写长文直接把包撑大：写入时就截断，而不是等到打包才发现。"""
        limit = config.DEV_MAX_FILE_CHARS
        try:
            config.DEV_MAX_FILE_CHARS = 8
            desk.write_file("T-4", "long.txt", "0123456789abcdef")
            stored = (config.PACKAGES_DIR / "T-4" / "long.txt").read_text(encoding="utf-8")
            self.assertEqual(stored, "0123456789"[:8])
        finally:
            config.DEV_MAX_FILE_CHARS = limit


class ObserveTest(unittest.TestCase):
    def test_event_span_and_snapshot(self):
        observe.event("test.event", cid="cid-obs", note="hi")
        with observe.span("test.span", cid="cid-obs") as sp:
            sp["ok"] = True
        snap = observe.snapshot(recent=50, cid="cid-obs")
        kinds = [row["kind"] for row in snap["recent"]]
        self.assertIn("test.event", kinds)
        self.assertIn("test.span", kinds)
        self.assertIn("test.span", snap["timers"])
        self.assertGreater(snap["uptime_s"], 0)

    def test_trace_file_written(self):
        observe.event("test.trace", cid="cid-obs")
        self.assertIn("test.trace", config.TRACE_FILE.read_text(encoding="utf-8"))

    def test_timer_percentiles(self):
        for ms in (10, 20, 30, 40, 1000):
            observe.timer("test.pct", ms)
        row = observe.snapshot(recent=0)["timers"]["test.pct"]
        self.assertEqual(row["count"], 5)
        self.assertEqual(row["p50_ms"], 30.0)
        self.assertEqual(row["p95_ms"], 1000.0)  # 均值会被长尾带偏，p95 不会
        self.assertEqual(row["max_ms"], 1000.0)

    def test_trace_rotates_when_too_big(self):
        """事件流不能无限长：超上限要轮转一份，否则跑一周就是一个大文件。"""
        limit = config.TRACE_MAX_BYTES
        rotated = config.TRACE_FILE.with_name(config.TRACE_FILE.stem + ".1" + config.TRACE_FILE.suffix)
        try:
            config.TRACE_MAX_BYTES = 1
            observe.event("test.rotate", cid="cid-rot")
            self.assertTrue(rotated.is_file(), "超上限后应该有 trace.1")
        finally:
            config.TRACE_MAX_BYTES = limit
            rotated.unlink(missing_ok=True)


class SchedulerTest(unittest.TestCase):
    def test_errors_are_counted_and_loop_survives(self):
        calls = {"n": 0}

        async def boom():
            calls["n"] += 1
            raise ValueError("boom")

        runner = scheduler.Scheduler(
            [scheduler.Job("boom", boom, interval=0.01, timeout=0.5, max_delay=0.02)]
        )

        async def drive():
            runner.start()
            self.assertTrue(runner.running())
            await asyncio.sleep(0.15)
            await runner.stop()

        asyncio.run(drive())
        self.assertGreaterEqual(calls["n"], 2)  # 报错没把循环打死
        self.assertGreaterEqual(observe.snapshot(recent=0)["queues"]["boom"]["errors"], 2)
        self.assertFalse(runner.running())

    def test_timeout_is_bounded(self):
        async def hang():
            await asyncio.sleep(1.0)

        runner = scheduler.Scheduler(
            [scheduler.Job("hang", hang, interval=0.01, timeout=0.05, max_delay=0.02)]
        )

        async def drive():
            runner.start()
            await asyncio.sleep(0.12)
            await runner.stop()

        asyncio.run(drive())
        queue = observe.snapshot(recent=0)["queues"]["hang"]
        self.assertGreaterEqual(queue["errors"], 1)
        self.assertIn("timeout", str(queue.get("last_error", "")))


class BreakerTest(unittest.TestCase):
    """模型熔断：401 这类不会自愈的错误，不能让每条消息都白等十几秒。"""

    def tearDown(self):
        cs_agent.reset_breaker()

    def test_fails_open_then_success_closes(self):
        threshold = config.CS_BREAKER_THRESHOLD
        try:
            config.CS_BREAKER_THRESHOLD = 2
            self.assertFalse(cs_agent.breaker_state()["open"])
            cs_agent.note_model_result(False, "401 invalid key")
            self.assertFalse(cs_agent.breaker_state()["open"], "单次失败不该熔断")
            cs_agent.note_model_result(False, "401 invalid key")
            state = cs_agent.breaker_state()
            self.assertTrue(state["open"])
            self.assertGreater(state["remain_s"], 0)
            self.assertIn("401", state["last_error"])
            # 一次成功就完全复位，连升级档位也清掉
            cs_agent.note_model_result(True)
            state = cs_agent.breaker_state()
            self.assertFalse(state["open"])
            self.assertEqual(state["level"], 0)
            self.assertEqual(state["consecutive"], 0)
        finally:
            config.CS_BREAKER_THRESHOLD = threshold

    def test_cooldown_escalates_when_it_keeps_failing(self):
        cooldown = config.CS_BREAKER_COOLDOWN
        try:
            config.CS_BREAKER_COOLDOWN = 10.0
            cs_agent.note_model_result(False)
            cs_agent.note_model_result(False)
            first = cs_agent.breaker_state()
            # 冷却到期后（半开探测）又失败：必须重新打开，且冷却翻倍
            cs_agent._breaker["opened_at"] = time.time() - 11.0
            cs_agent.note_model_result(False)
            second = cs_agent.breaker_state()
            self.assertTrue(second["open"], "冷却结束后再次失败必须重新熔断")
            self.assertGreater(second["level"], first["level"])
            self.assertGreater(second["remain_s"], first["remain_s"])
        finally:
            config.CS_BREAKER_COOLDOWN = cooldown

    def test_build_defers_when_breaker_open(self):
        """模型不可用时不要开工：开工只会白失败一次，还把工单错记成 blocked。"""
        dry = config.DRY_RUN
        try:
            config.DRY_RUN = False
            cs_agent._breaker.update(
                consecutive=2, opened_at=time.time(), cooldown=60.0, level=1
            )
            ticket_id = store.create_ticket(audience="学员", need="熔断期开工", owner="cid-dv")
            asyncio.run(web._build_tickets())
            row = [t for t in store.tickets() if t["id"] == ticket_id][-1]
            self.assertEqual(row["status"], "accepted", "熔断期不得把工单拉进构建")
            self.assertEqual(int(row.get("attempts") or 0), 0, "不该消耗返工次数")
            self.assertGreater(
                observe.snapshot(recent=0)["counters"].get("dev.short_circuit", 0), 0
            )
            # 收尾：这张单不能留在 accepted 里，否则后续闭环用例会先拿到它
            store.update_ticket(ticket_id, status="blocked", comment="测试清理")
        finally:
            config.DRY_RUN = dry

    def test_drain_short_circuits_while_open(self):
        """熔断开着时，队列不得再调模型：直接给降级答复，且消息被认领。"""
        dry = config.DRY_RUN
        try:
            config.DRY_RUN = False  # 只有非演练模式才会走熔断短路
            cs_agent._breaker.update(
                consecutive=2, opened_at=time.time(), cooldown=60.0, level=1
            )
            msg = store.append("user", "甲", "熔断期的一句话", client="cid-brk")
            asyncio.run(web._drain_pending())
            replies = [m for m in store.all_messages("cid-brk") if m.get("reply_to") == msg["id"]]
            self.assertEqual(len(replies), 1)
            self.assertIn("恢复中", replies[0]["content"])
            self.assertNotIn(msg["id"], [m["id"] for m in store.pending_user_messages()])
        finally:
            config.DRY_RUN = dry


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(web.app)

    def test_rejects_message_without_cid(self):
        resp = self.client.post("/api/messages", json={"content": "无身份"})
        self.assertEqual(resp.status_code, 400)

    def test_probe_message_is_hidden(self):
        resp = self.client.post(
            "/api/messages", json={"content": "探针", "cid": "cid-p", "probe": True}
        )
        self.assertEqual(resp.status_code, 201)
        self.assertNotIn("探针", [m["content"] for m in store.pending_user_messages()])
        state = self.client.get("/api/state?since=0&cid=cid-p").json()
        self.assertEqual(state["messages"], [])

    def test_health_and_diag(self):
        health = self.client.get("/api/health").json()
        self.assertIn("uptime_s", health)
        self.assertIn("version", health)
        self.assertFalse(health["queues_running"])  # 测试里没起后台循环
        diag = self.client.get("/api/diag?n=5")
        self.assertEqual(diag.status_code, 200)
        self.assertIn("queues", diag.json())

    def test_health_exposes_breaker(self):
        health = self.client.get("/api/health").json()
        self.assertTrue("open" in health["breaker"])
        diag = self.client.get("/api/diag?n=3").json()
        self.assertTrue("open" in diag["breaker"])
        self.assertIsInstance(diag["timers"], dict)

    def test_pending_age_is_visible(self):
        """「pending: 3」看不出体验，「最老的等了 12s」才行；三个观测面都要带上。"""
        client = TestClient(web.app)
        store.append("user", "甲", "等回复的人", client="cid-age")
        state = client.get("/api/state?since=0&cid=cid-age").json()
        health = client.get("/api/health").json()
        diag = client.get("/api/diag?n=3").json()
        for body in (state, health, diag):
            self.assertIn("pending_oldest_s", body)
            self.assertGreaterEqual(body["pending_oldest_s"], 0)
        self.assertGreaterEqual(state["pending"], 1)

    def test_state_exposes_reply_to(self):
        client = TestClient(web.app)
        msg = store.append("user", "甲", "引用测试", client="cid-reply")
        store.append("cs", "客服", "回一句", client="cid-reply", reply_to=msg["id"])
        rows = client.get("/api/state?since=0&cid=cid-reply").json()["messages"]
        repl = [m for m in rows if m["role"] == "cs"][-1]
        self.assertEqual(repl["reply_to"], msg["id"])

    def test_package_traversal_blocked(self):
        for path in ("/packages/../../data/messages.jsonl", "/packages/__nope__/"):
            self.assertEqual(self.client.get(path).status_code, 404)


class ClosedLoopTest(unittest.TestCase):
    """演练模式下的完整闭环：消息 → 客服开单 → 研发出包 → 播报带文件卡片。"""

    def test_full_loop_without_model(self):
        cid = "cid-loop"
        client = TestClient(web.app)
        resp = client.post(
            "/api/messages",
            json={"content": "做个跳绳计数网页，手机能单手点", "cid": cid, "author": "小王"},
        )
        self.assertEqual(resp.status_code, 201)

        # 三段落轮流跑到「没有新活儿」：其他用例可能留下待办工单，
        # 一次只走一张的设计意味着这里必须多轮，不能只跑一圈。
        for _ in range(8):
            for step in (web._drain_pending, web._build_tickets, web._announce_tickets):
                asyncio.run(step())
            cards = [m for m in store.all_messages(cid) if m.get("file")]
            if cards:
                break

        state = client.get(f"/api/state?since=0&cid={cid}").json()
        roles = [m["role"] for m in state["messages"]]
        self.assertIn("user", roles)
        self.assertIn("cs", roles)

        cards = [m for m in state["messages"] if m.get("file")]
        self.assertTrue(cards, "闭环里应该有带交付文件的播报")
        card = cards[-1]
        self.assertTrue(card["file"].endswith(".zip"))
        self.assertTrue((config.DELIVERABLES_DIR / card["file"]).is_file())

        # 在线试用能打开，并且是演练模式写出来的那一页
        preview = client.get(f"/packages/{card['package']}/")
        self.assertEqual(preview.status_code, 200)
        self.assertIn("产品包已就绪", preview.text)

        ticket = [t for t in store.tickets(owner=cid)][-1]
        self.assertEqual(ticket["status"], "delivered")
        self.assertTrue(ticket["announced"])
        self.assertEqual(ticket["delivery"], card["file"])


if __name__ == "__main__":
    unittest.main()
