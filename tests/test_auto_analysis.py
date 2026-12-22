"""自动回复建议只使用临时数据库、模拟聊天和模型返回，不接触客户环境。"""
import json
from unittest.mock import Mock, patch

from inquiry import analysis, db, incidents, llm, qq, workbench
from inquiry.history import HistorySnapshot
from test_reliability import IsolatedTest, message
from ui import server


def quote(*items):
    return {**llm.normalize({"status": "quoted", "unit_price": 8, "tax_included": False}),
            "reply_suggestions": list(items)}


class AutoAnalysisTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.runner, self.task, self.sid, _ = self.fixture()
        self.runner.async_analysis = True
        self.enterContext(patch.object(analysis, "ROOT", self.path))
        self.enterContext(patch.object(incidents, "_versions", return_value={}))
        (self.path / "settings.toml").write_text('[llm]\nmodel="deepseek-flash"', encoding="utf-8")
        self.client = server.app.test_client()
        self.url = f"/api/suppliers/{self.sid}"

    def collect(self, text="8未税"):
        snapshot = HistorySnapshot([message("anchor", self.task.text, True), message("r", text)], "anchor")
        with (patch.object(qq, "current_chat_name", return_value="恒佳达-张小姐"),
              patch.object(qq, "read_inquiry_history", return_value=snapshot)):
            self.assertTrue(self.runner.read_chat("恒佳达-张小姐", self.task, self.sid))

    def suggestions(self):
        return self.client.get(self.url + "/conversation").get_json()["suggestions"]

    def due(self):
        with db.connect() as c:
            c.execute("UPDATE analysis_job SET next_at=0 WHERE supplier_id=?", (self.sid,))

    def test_collection_to_quote_and_suggestions_without_open_or_post(self):
        self.collect()
        client = Mock()
        result = client.chat.completions.create.return_value
        result.choices = [Mock(message=Mock(content=json.dumps(quote("请问含税价是多少？", "批次和交期呢？"))))]
        with (patch.object(llm, "_client", return_value=client),
              patch.object(llm, "DEEPSEEK_BASE_URL", "https://api.deepseek.com")):
            self.assertTrue(analysis.process_one())
            self.collect()
            self.assertFalse(analysis.process_one())
        client.chat.completions.create.assert_called_once()
        request = client.chat.completions.create.call_args.kwargs
        self.assertIn("8未税", request["messages"][1]["content"])
        self.assertEqual(request["extra_body"]["thinking"]["type"], "disabled")
        self.assertEqual(self.suggestions()["items"], ["请问含税价是多少？", "批次和交期呢？"])
        self.assertEqual(self.suggestions()["source"], "deepseek")
        with db.connect() as c:
            data, valid = c.execute("SELECT data_json,valid FROM quote").fetchone()
            self.assertTrue(valid)
            self.assertEqual(json.loads(data)["unit_price"], 8)
            self.assertFalse(json.loads(data)["tax_included"])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)

    def test_polling_and_old_generate_button_do_not_take_over_lease(self):
        self.collect()
        def during_request(*args, **kwargs):
            self.assertEqual(self.suggestions()["status"], "processing")
            self.client.post(self.url + "/suggestions", json={})
            self.collect()
            self.assertFalse(analysis.process_one())
            return quote("确认一下交期。")

        with patch.object(llm, "parse_reply", side_effect=during_request) as model:
            self.assertTrue(analysis.process_one())
            self.assertEqual(self.suggestions()["status"], "done")
            self.client.post(self.url + "/suggestions", json={})
            self.assertFalse(analysis.process_one())
        model.assert_called_once()

    def test_new_incoming_drops_old_choices_and_cannot_reject_or_reuse_them(self):
        self.collect()
        with patch.object(llm, "parse_reply", return_value=quote("旧回复")):
            analysis.process_one()
        old = self.suggestions()
        db.replace_incoming(self.sid, ["8未税", "9含税"])
        workbench.enqueue_analysis(self.sid)
        self.assertEqual(self.suggestions()["items"], [])
        with self.assertRaises(ValueError):
            workbench.reject_suggestions(self.sid, old["digest"])
        with db.connect() as c:
            self.assertIsNone(c.execute("SELECT suggestions FROM analysis_job").fetchone()[0])

    def test_expired_lease_result_or_failure_cannot_replace_newer_result(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                db.replace_incoming(self.sid, ["报价", str(fail)])
                workbench.enqueue_analysis(self.sid)
                def delayed(*args, **kwargs):
                    self.due()
                    with patch.object(llm, "parse_reply", return_value=quote("第二次")):
                        self.assertTrue(analysis.process_one())
                    if fail:
                        raise TimeoutError()
                    return quote("第一次")

                with patch.object(llm, "parse_reply", side_effect=delayed):
                    analysis.process_one()
                self.assertEqual(self.suggestions()["items"], ["第二次"])
                self.assertEqual(self.suggestions()["status"], "done")

    def test_timeout_retries_are_bounded_and_do_not_leak_provider_errors(self):
        self.collect()
        with patch.object(llm, "parse_reply", side_effect=TimeoutError("secret-key-or-body")) as model:
            for attempt in range(3):
                self.due()
                self.assertTrue(analysis.process_one())
                self.assertFalse(analysis.process_one())
                current = self.suggestions()
                self.assertNotIn("secret-key-or-body", str(current))
                self.assertIn("超时", current["error"])
                if attempt < 2:
                    self.assertEqual(current["status"], "retrying")
                    self.assertGreater(current["retry_in"], 0)
                    self.assertFalse(current["items"])
                    self.client.post(self.url + "/suggestions", json={})
                    self.assertFalse(analysis.process_one())
            self.assertEqual(model.call_count, 3)
        self.assertEqual(current["status"], "failed")
        self.assertEqual(current["source"], "local")
        self.assertIn("含税", current["items"][0])
        self.assertEqual(db.messages(self.sid, "in"), ["8未税"])
        self.assertFalse(workbench.outbox_for(self.sid))
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM quote").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT error FROM analysis_job").fetchone()[0], "timeout")
        # 再次手动收集同一条回复，可以从已耗尽重试次数的失败中恢复。
        self.collect()
        with patch.object(llm, "parse_reply", return_value=quote("新结果")):
            self.assertTrue(analysis.process_one())
        self.assertEqual(self.suggestions()["items"], ["新结果"])

    def test_missing_key_gives_immediate_local_choices_without_model_quote(self):
        self.collect()
        with patch.object(llm, "parse_reply", side_effect=llm.MissingKey("private")):
            analysis.process_one()
        sug = self.suggestions()
        self.assertEqual(sug["status"], "failed")
        self.assertIn("密钥", sug["error"])
        self.assertEqual(sug["source"], "local")
        self.assertNotIn("private", str(sug))
        self.assertEqual(db.supplier(self.sid)["status"], "parse_pending")
        self.assertFalse(workbench.outbox_for(self.sid))

    def test_valid_quote_without_choices_stays_valid_and_has_labelled_local_choices(self):
        self.collect()
        with patch.object(llm, "parse_reply", return_value=quote()):
            analysis.process_one()
        sug = self.suggestions()
        self.assertTrue(sug["items"])
        self.assertEqual((sug["status"], sug["source"]), ("done", "local"))
        self.assertEqual(db.supplier(self.sid)["status"], "quoted")
        self.assertFalse(analysis.process_one())

    def test_upgrade_recovers_failed_or_missing_tasks_without_recollecting_or_opening(self):
        self.collect()
        with db.connect() as c:
            c.execute("UPDATE analysis_job SET attempts=3,status='failed',error='untrusted-old-secret'")
        self.assertNotIn("untrusted-old-secret", str(self.suggestions()))
        analysis.recover_pending()
        self.assertEqual(self.suggestions()["status"], "queued")
        with db.connect() as c:
            c.execute("DELETE FROM analysis_job")
        analysis.recover_pending()
        with patch.object(llm, "parse_reply", return_value=quote("自动补齐")):
            self.assertTrue(analysis.process_one())
        analysis.recover_pending()
        self.assertFalse(analysis.process_one())
        self.assertEqual(self.suggestions()["items"], ["自动补齐"])

    def test_historical_conversation_without_job_automatically_queues_once(self):
        db.add_message(self.sid, "in", "8未税")
        self.assertEqual(self.suggestions()["status"], "queued")
        self.assertEqual(self.suggestions()["status"], "queued")
        with patch.object(llm, "parse_reply", return_value=quote("自动补齐")) as model:
            self.assertTrue(analysis.process_one())
            self.assertFalse(analysis.process_one())
            model.assert_called_once()
        self.assertEqual(self.suggestions()["items"], ["自动补齐"])

    def test_read_failure_before_model_no_longer_appears_to_be_generating(self):
        self.collect()
        with patch.object(db, "messages", side_effect=OSError("private")):
            analysis.process_one()
        self.assertEqual(self.suggestions()["status"], "retrying")
        self.assertNotIn("private", str(self.suggestions()))
        self.assertLess(self.suggestions()["retry_in"], 10)

    def test_backfill_suggestions_does_not_replace_existing_quote(self):
        db.add_message(self.sid, "in", "8未税")
        db.update_supplier(self.sid, status="quoted", parsed_reply_hash=workbench.reply_digest(self.sid))
        db.save_quote(self.sid, {"status": "quoted", "unit_price": 8}, True)
        self.assertEqual(self.suggestions()["status"], "queued")
        with patch.object(llm, "parse_reply", return_value={"status": "asking", "unit_price": None,
                                                            "reply_suggestions": ["请问交期？"]}):
            self.assertTrue(analysis.process_one())
        self.assertEqual(self.suggestions()["items"], ["请问交期？"])
        self.assertEqual(db.supplier(self.sid)["status"], "quoted")
        with db.connect() as c:
            data, valid = c.execute("SELECT data_json,valid FROM quote").fetchone()
            self.assertTrue(valid)
            self.assertEqual(json.loads(data)["unit_price"], 8)

    def test_unverified_history_does_not_start_an_analysis_when_opened(self):
        db.add_message(self.sid, "in", "8未税")
        db.update_supplier(self.sid, status="identity_unverified")
        self.assertEqual(self.suggestions()["status"], "none")
        self.assertFalse(analysis.process_one())

    def test_failed_old_request_cannot_mark_new_messages_failed(self):
        self.collect()
        def delayed(*args, **kwargs):
            db.replace_incoming(self.sid, ["8未税", "可含税"])
            raise TimeoutError()

        with patch.object(llm, "parse_reply", side_effect=delayed):
            analysis.process_one()
        self.assertEqual(self.suggestions()["status"], "queued")
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT next_at FROM analysis_job").fetchone()[0], 0)
