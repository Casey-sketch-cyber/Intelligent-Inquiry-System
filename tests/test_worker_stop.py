"""双机停止链路。使用临时库、模拟 QQ 和受本测试控制的执行进程。"""
import os
import sys
import threading
import time
import uuid
from unittest.mock import Mock, patch

from inquiry import collection, db, dispatch, icnet, isolation, jobs, qq, workbench
from inquiry.runner import Runner, Task
from lanhost import worker
from lanhost.executor import Executor
from test_reliability import IsolatedTest
from test_search_pacing import FakeClock
from ui import server


class WorkerStopTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.multiple(isolation, ENABLED=True, MODE="worker", ALLOW_SEND=True,
                                         MANUAL=threading.Event(), DRAINING=threading.Event()))
        self.proc = Mock(returncode=0)
        self.proc.poll.return_value = None
        self.enterContext(patch.object(server, "RUN", dict(proc=self.proc, kind="run", started=1, label="测试")))
        self.client = server.app.test_client()
        self.remote = worker.handler({})
        self.addCleanup(self.finish)

    def finish(self):
        self.proc.poll.return_value = 0
        server.run_state()

    def submit(self):
        return jobs.submit({"request_id": uuid.uuid4().hex, "parts": [{"part": "ABC", "qty": 10}],
                            "template": "{part} {qty}"}, {})

    def test_stopping_remains_visible_after_runner_acknowledges(self):
        runner = Runner([])
        self.assertEqual(self.client.post("/api/stop").status_code, 200)
        self.assertTrue(runner.stop_requested())
        self.assertTrue(server.run_state()["stopping"])
        self.assertTrue(server.run_state()["stop_ack"])
        self.assertEqual(self.remote("POST", "/api/worker/resume", b"", "")[0], 409)

    def test_repeated_stop_clears_flag_only_after_exit(self):
        runner = Runner([])
        self.client.post("/api/stop")
        self.assertTrue(runner.stop_requested())
        self.client.post("/api/stop")
        self.assertTrue(runner.stop_requested())
        self.finish()
        self.assertFalse(server.STOP_FILE.exists())
        self.assertFalse(server.run_state()["stopping"])
        self.assertTrue(isolation.MANUAL.is_set())
        self.assertEqual(self.remote("POST", "/api/worker/resume", b"", "")[0], 200)
        self.assertFalse(isolation.MANUAL.is_set())

    def test_idle_stop_covers_all_queues_from_either_entry(self):
        self.finish()
        for path in ("/api/worker/pause", "/api/stop"):
            with self.subTest(path=path):
                _, _, sid, _ = self.fixture()
                item = workbench.queue_reply(sid, "测试回复", str(uuid.uuid4()))
                job = self.submit()
                collection.start(uuid.uuid4().hex)
                self.assertEqual(self.remote("POST", path, b"{}", "application/json")[0], 200)
                self.assertTrue(isolation.MANUAL.is_set())
                self.assertEqual(collection.status()["phase"], "paused")
                self.assertEqual(jobs.get(job["id"])["status"], "stopped")
                self.assertEqual(workbench.outbox_for(sid)[0]["status"], "deferred")
                self.assertFalse(server.STOP_FILE.exists())
                self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/resume").status_code, 409)
                self.assertEqual(self.remote("POST", "/api/worker/resume", b"", "")[0], 200)
                self.assertEqual(jobs.get(job["id"])["status"], "stopped")
                self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/resume").status_code, 200)
                with patch.object(server, "start_reply_worker") as start:
                    self.assertEqual(self.client.post(f"/api/outbox/{item['id']}/retry").status_code, 200)
                    start.assert_called_once()
                self.assertEqual(collection.start(uuid.uuid4().hex)["phase"], "queued")

    def attempts(self):
        with db.connect() as c:
            return [r[0] for r in c.execute("SELECT kind FROM send_attempt ORDER BY id")]

    def test_stop_during_preparation_or_after_commit(self):
        runner = Runner([])
        runner.win = object()
        runner.card_image = self.path / "测试.png"
        task = Task(db.create_task("ABC", 1), "ABC", 1, "测试询价")
        row = {"company": "测试公司", "qqs": [{"uin": "12345"}]}
        self.enterContext(patch.object(runner, "open_chat", return_value="已核对会话"))
        self.enterContext(patch.object(qq, "wait_layout_stable"))
        self.enterContext(patch.object(qq, "verify_supplier"))
        self.enterContext(patch("inquiry.selfcheck.require_open_pane"))
        self.enterContext(patch.object(qq, "read_messages", return_value=[]))

        def stop_before(*args, before_send, **kwargs):
            self.client.post("/api/stop")
            before_send()
            self.fail("停止后不应允许提交")

        with patch.object(qq, "send_text", side_effect=stop_before):
            self.assertFalse(runner.inquire(task, row))
        self.assertEqual(self.attempts(), [])
        self.assertEqual(db.suppliers(task.id)[0]["status"], "waiting_search")
        self.finish()
        self.remote("POST", "/api/worker/resume", b"", "")
        runner = Runner([])
        runner.win = object()
        runner.card_image = self.path / "测试.png"
        self.proc.poll.return_value = None
        server.RUN["proc"] = self.proc

        def stop_after(*args, before_send, **kwargs):
            before_send()
            self.client.post("/api/stop")
            self.assertTrue(server.run_state()["committing"])

        with patch.object(runner, "open_chat", return_value="已核对会话"), \
                patch.object(qq, "send_text", side_effect=stop_after), patch.object(qq, "send_image") as image:
            self.assertTrue(runner.inquire(task, row))
            image.assert_not_called()
        self.assertEqual(self.attempts(), ["inquiry"])
        self.assertEqual(db.suppliers(task.id)[0]["status"], "sent")
        self.assertFalse(server.run_state()["committing"])

    def test_cancelled_reply_cannot_be_reclaimed_during_preparation(self):
        _, _, sid, _ = self.fixture()
        workbench.queue_reply(sid, "模拟正文", str(uuid.uuid4()))

        def stop(*args, before_send, **kwargs):
            self.client.post("/api/stop")
            before_send()
            self.fail("暂停回复不应再被认领")

        with patch("inquiry.selfcheck.require_ready"), patch("inquiry.selfcheck.require_open_pane"), \
                patch.object(qq, "open_recent", return_value=True), patch.object(qq, "verify_supplier"), \
                patch.object(qq, "verify_bound_history"), patch.object(qq, "send_text", side_effect=stop):
            self.assertTrue(dispatch.process_one(object(), {}))
        self.assertEqual(self.attempts(), [])
        self.assertEqual(workbench.outbox_for(sid)[0]["status"], "deferred")

    def test_cooperative_waits_cancel_within_one_second(self):
        for fn, error in (
            (lambda stop: qq.pause(2, 2, stop), qq.DesktopDeferred),
            (lambda stop: qq.wait_layout_stable(object(), cancelled=stop), qq.DesktopDeferred),
            (lambda stop: qq.verify_supplier(object(), "测试公司", "会话", cancelled=stop), qq.DesktopDeferred),
            (lambda stop: icnet.settle_origin(Mock(url="https://wpa.qq.com"), cancelled=stop), icnet.SearchCancelled),
            (lambda stop: icnet._wait(2, stop), icnet.SearchCancelled),
        ):
            clock = FakeClock(0)
            with self.subTest(wait=fn), patch.object(qq, "time", clock), patch.object(icnet, "time", clock), \
                    patch.object(qq, "find", return_value=None), patch.object(qq, "current_chat_name", return_value="会话"), \
                    patch.object(qq, "profile_company", return_value=None), self.assertRaises(error):
                fn(lambda: clock.now > 0)
            self.assertLessEqual(clock.now, 1)

    def test_timeout_stops_only_owned_executor_tree_and_recovers_without_polling(self):
        self.assertEqual(server.STOP_TIMEOUT, 15)
        job = self.submit()
        sid = db.add_supplier(job["task_ids"][0], {"company": "测试公司"})
        with db.connect() as c:
            c.execute("UPDATE inquiry_job SET status='running'")
            c.execute("UPDATE task SET status='running'")
        dispatch.begin_send(sid, "inquiry", lambda: False, chat="会话")
        self.enterContext(patch("inquiry.incidents.record"))
        # 子进程独占桌面锁并阻塞，模拟卡在 UIA 的执行器。禁止调用真实 QQ。
        child = ("import msvcrt,time; f=open('runner.lock','a+'); "
                 "msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1); time.sleep(45)")
        parent = f"import subprocess,sys; subprocess.run([sys.executable,'-B','-c',{child!r}])"
        with (self.path / "executor.log").open("w", encoding="utf-8") as output:
            proc = Executor([sys.executable, "-B", "-c", parent], cwd=self.path, env=dict(os.environ), output=output)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        server.RUN["proc"] = proc
        deadline = time.monotonic() + 6
        while not server.lock_held() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(server.lock_held())
        started = time.monotonic()
        with patch.object(server, "STOP_TIMEOUT", .35):
            self.assertEqual(self.client.post("/api/stop").status_code, 200)
            first = server.RUN["stop_id"]
            self.client.post("/api/stop")
            self.assertEqual(server.RUN["stop_id"], first)
            while server.RUN.get("stop_id") and time.monotonic() - started < 5:
                time.sleep(.05)
        self.assertFalse(server.lock_held())
        self.assertIsNotNone(proc.poll())
        self.assertFalse(server.STOP_FILE.exists())
        self.assertIn("强制停止", server.RUN["stop_result"])
        self.assertIn("待核实", server.RUN["stop_result"])
        self.assertEqual(jobs.get(job["id"])["status"], "interrupted")
        self.assertEqual(db.supplier(sid)["status"], "send_uncertain")
        with self.assertRaises(ValueError):
            jobs.resume(job["id"])
        self.assertEqual(self.attempts(), ["inquiry"])

    def test_obsolete_watchdog_never_stops_new_run(self):
        server._watch_stop("旧请求", self.proc, 0)
        self.proc.kill.assert_not_called()

    def test_stop_after_click_only_confirms_and_never_retries(self):
        from inquiry.identity import SendUncertainError
        clock = FakeClock(0)
        button = Mock()
        invoke = button.GetInvokePattern.return_value.Invoke
        stopped = threading.Event()
        invoke.side_effect = stopped.set
        with patch.object(qq, "time", clock), patch.object(qq, "current_chat_name", return_value="会话"), \
                patch.object(qq, "verify_supplier"), patch.object(qq, "wait_layout_stable"), \
                patch.object(qq, "human_click", return_value=False), patch.object(qq, "find", return_value=button), \
                patch.object(qq, "editor_of", return_value=None), patch.object(qq, "_verify_draft"):
            with self.assertRaises(SendUncertainError):
                qq._click_send(object(), "会话", "文字", "公司", expected_text="测试发送", cancelled=stopped.is_set)
        invoke.assert_called_once()
        self.assertGreater(clock.now, 0)
        self.assertLessEqual(clock.now, 5)

    def test_stop_does_not_change_confirmed_text_while_card_is_pending(self):
        _, _, sid, _ = self.fixture()
        dispatch.begin_send(sid, "card", lambda: False)
        with patch("inquiry.incidents.record"):
            self.client.post("/api/stop")
            self.assertTrue(server.run_state()["committing"])
            self.finish()
        self.assertEqual(db.supplier(sid)["status"], "sent")
        self.assertIn("名片发送中断", db.supplier(sid)["error"])
        self.assertIn("待核实", server.run_state()["stop_result"])

    def test_interrupted_collection_does_not_start_another_round_on_its_own(self):
        self.fixture()
        rid = uuid.uuid4().hex
        collection.start(rid)
        server.RUN.update(kind="collect", collection_id=rid)
        self.proc.poll.return_value = self.proc.returncode = 1
        server.run_state()
        self.assertEqual(collection.status()["phase"], "interrupted")
        collection.start(uuid.uuid4().hex)
        with patch.object(qq, "ready_main_window") as ready:
            collection.process_round(rid)
            ready.assert_not_called()
        self.assertEqual(collection.status()["phase"], "queued")
