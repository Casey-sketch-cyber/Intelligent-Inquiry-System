"""离线复现从网站搜索结果切到 QQ 会话的单机流程。"""
from unittest.mock import Mock, patch

from inquiry import db, icnet, isolation, qq
from inquiry.runner import Runner, Task
from test_reliability import IsolatedTest


class WebHandoffTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.runner = Runner([])
        self.runner.win = object()
        self.runner.card_image = None
        self.task = Task(db.create_task("MODEL-Q1", 100), "MODEL-Q1", 100, "测试话术")
        self.company = "测试供应商"
        self.row = {"company": self.company, "index": 0, "qqs": [{"uin": "12345"}]}
        self.page, self.jump = Mock(), Mock()
        self.page.url = "https://www.ic.net.cn/search/MODEL-Q1.html"
        self.page.evaluate.return_value = self.company
        self.popup = None
        self.page.on.side_effect = self.listen
        self.icon = self.page.locator.return_value.nth.return_value.locator.return_value.locator.return_value.first
        self.icon.is_visible.return_value = True
        self.button = self.page.locator.return_value.locator.return_value.first
        self.button.click.side_effect = lambda **_: self.popup(self.jump)
        self.enterContext(patch.object(isolation, "ENABLED", False))
        self.enterContext(patch.object(icnet, "find_row", return_value=(self.page, self.row)))
        self.enterContext(patch.object(icnet.time, "sleep"))
        self.enterContext(patch.object(icnet, "settle_origin", return_value="qidian.qq.com"))
        self.runner.ok_origins = {"qidian.qq.com"}
        self.current = self.enterContext(patch.object(qq, "current_chat_name", return_value="原会话"))
        self.change = self.enterContext(patch.object(qq, "wait_chat_change", return_value=self.company))
        self.guard = self.enterContext(patch.object(qq, "require_qq_launch_allowed"))
        self.idle = self.enterContext(patch.object(self.runner, "idle"))

    def listen(self, event, handler):
        self.assertEqual(event, "popup")
        self.popup = handler

    def test_switching_away_at_site_confirmation_resumes_same_click(self):
        self.guard.side_effect = [None, None, qq.DesktopDeferred("已开启，请切回询价窗口"), None]
        with patch.object(qq, "require_assisted_foreground", side_effect=AssertionError("网页点击不需要 QQ 已经在前台")):
            self.assertEqual(self.runner.open_chat(self.task, self.row), self.company)
        self.idle.assert_called_once_with(1, poll=False)
        self.icon.click.assert_called_once()
        self.button.click.assert_called_once()
        self.assertEqual(self.guard.call_count, 4)
        self.assertEqual(self.change.call_args.args[1], "原会话")
        self.page.remove_listener.assert_called_once_with("popup", self.popup)

    def test_stop_during_confirmation_leaves_first_click_alone(self):
        self.guard.side_effect = [None, None, qq.DesktopDeferred("窗口已切走")]
        self.idle.side_effect = lambda *_, **__: setattr(self.runner, "_stop", True)
        with self.assertRaises(icnet.SearchCancelled):
            self.runner.open_chat(self.task, self.row)
        self.icon.click.assert_called_once()
        self.button.click.assert_not_called()
        self.change.assert_not_called()
        self.page.remove_listener.assert_called_once_with("popup", self.popup)

    def test_replaced_result_row_is_never_confirmed(self):
        self.guard.side_effect = [None, None, qq.DesktopDeferred("窗口已切走"), None]
        self.idle.side_effect = lambda *_, **__: setattr(self.page.evaluate, "return_value", "另一家")
        with self.assertRaisesRegex(icnet.QQLaunchFailed, "已变化"):
            self.runner.open_chat(self.task, self.row)
        self.icon.click.assert_called_once()
        self.button.click.assert_not_called()
        self.change.assert_not_called()

    def test_retry_keeps_open_chat_and_checks_identity_before_send(self):
        self.current.return_value = self.company
        with patch.object(self.runner, "wait_rate_limit", return_value=True), \
             patch.object(self.runner, "open_chat", return_value=self.company) as open_chat, \
             patch.object(qq, "wait_layout_stable"), patch.object(qq, "read_messages", return_value=[]), \
             patch.object(qq, "verify_supplier") as verify, \
             patch.object(qq, "send_text", side_effect=[qq.DesktopDeferred("输入前需要切回 QQ"), None]) as send:
            self.assertIsNone(self.runner.inquire(self.task, self.row))
            self.current.return_value = "其他会话"
            self.assertIsNone(self.runner.inquire(self.task, self.row))
            self.assertEqual(send.call_count, 1)
            self.current.return_value = self.company
            self.assertTrue(self.runner.inquire(self.task, self.row))
        open_chat.assert_called_once()
        self.assertEqual(verify.call_count, 2)
        verify.assert_called_with(self.runner.win, self.company, self.company)
        self.assertEqual(db.suppliers(self.task.id)[0]["status"], "sent")

    def test_waiting_for_qq_focus_checks_without_consuming_more_send_attempts(self):
        self.current.return_value = self.company
        lost = qq.QQForegroundRequired("QQ 暂时不在前台")
        with patch.object(self.runner, "wait_rate_limit", return_value=True) as rate, \
             patch.object(self.runner, "open_chat", return_value=self.company) as open_chat, \
             patch.object(qq, "wait_layout_stable"), patch.object(qq, "read_messages", return_value=[]), \
             patch.object(qq, "verify_supplier") as verify, patch("inquiry.dispatch.record_attempt") as attempt, \
             patch.object(qq, "require_assisted_foreground", side_effect=[lost, lost, None, None]), \
             patch.object(qq, "send_text", side_effect=[lost, None]) as send:
            def observe_wait(*args, **kwargs):
                self.assertEqual(attempt.call_count, 1)
                self.assertEqual(send.call_count, 1)
                self.assertFalse(kwargs["poll"])

            self.idle.side_effect = observe_wait
            self.assertTrue(self.runner.inquire(self.task, self.row))
        self.assertEqual(self.idle.call_count, 2)
        open_chat.assert_called_once()
        self.assertEqual(rate.call_count, 2)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(attempt.call_count, 2)
