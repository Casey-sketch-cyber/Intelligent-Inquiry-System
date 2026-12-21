"""覆盖 QQ 编辑器的真实接口形状、焦点和会话变化，不访问真实窗口。"""
from unittest.mock import Mock, patch

from inquiry import db, icnet, qq
from inquiry.identity import SendUncertainError
from inquiry.runner import Runner, Task
from test_reliability import IsolatedTest
from test_search_pacing import FakeClock
from ui import server


HINT = "按住 Win + Alt，使用语音输入文字"


class EditorGuardTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock(0)
        self.enterContext(patch.object(qq, "time", self.clock))
        self.editor = Mock(spec=qq.auto.Control, ClassName="ExEditor-qq-msg-editor is-empty", HasKeyboardFocus=True)
        self.enterContext(patch.object(qq, "editor_of", return_value=self.editor))
        self.chat = self.enterContext(patch.object(qq, "current_chat_name", return_value="会话"))
        self.front = self.enterContext(patch.object(qq, "activate", return_value=True))
        self.focus = self.enterContext(patch.object(qq.auto, "GetFocusedControl", return_value=None))
        self.enterContext(patch.object(qq.auto, "ControlsAreSame", side_effect=lambda a, b: a is b))
        self.nodes = self.enterContext(patch.object(qq.auto, "WalkControl", return_value=[]))
        self.text = Mock()
        self.value = Mock(Value="")
        self.text.DocumentRange.GetText.return_value = ""
        self.editor.GetPattern.side_effect = {qq.auto.PatternId.TextPattern: self.text,
                                               qq.auto.PatternId.ValuePattern: self.value}.get

    def test_status_distinguishes_minimized_and_missing_main_window(self):
        with (patch.object(qq, "_main_window_handles", return_value=[]) as handles,
              patch.object(qq.win32gui, "IsIconic", side_effect=lambda h: h == 1),
              patch.object(qq.win32gui, "ShowWindow") as show):
            self.assertFalse(server.qq_status()["ok"])
            handles.return_value = [1]
            self.assertFalse(server.qq_status()["ok"])
            self.assertIn("最小化", server.qq_status()["text"])
            handles.return_value = [1, 2]
            self.assertTrue(server.qq_status()["ok"])
            show.assert_not_called()

    def test_empty_placeholder_and_single_paragraph(self):
        for raw in ("", "\r\n", HINT, HINT + "\n", HINT + "\r\n"):
            with self.subTest(raw=raw):
                self.text.DocumentRange.GetText.return_value = raw
                self.value.Value = raw
                self.nodes.return_value = [(Mock(ControlType=qq.auto.ControlType.TextControl, Name=raw), 1)]
                qq._require_paste_target(None, "会话")
        self.editor.ClassName = "ExEditor-qq-msg-editor"
        with self.assertRaises(qq.DraftChanged):
            qq._require_paste_target(None, "会话")

    def test_conflicting_sources_never_allow_paste(self):
        for raw in (" ", "\n\n", " \r\n", HINT + "用户输入", "报价", None):
            for source in ("text", "value", "node"):
                if raw is None and source == "node":
                    continue
                with self.subTest(source=source, raw=raw), self.assertRaises(qq.DraftChanged):
                    self.text.DocumentRange.GetText.return_value = raw if source == "text" else ""
                    self.value.Value = raw if source == "value" else ""
                    self.nodes.return_value = [(Mock(ControlType=qq.auto.ControlType.TextControl,
                                                     Name=raw if source == "node" else ""), 1)]
                    qq._require_paste_target(None, "会话")
        self.nodes.return_value = [(Mock(ControlType=qq.auto.ControlType.ImageControl), 1)]
        with self.assertRaises(qq.DraftChanged):
            qq._require_paste_target(None, "会话")

    def test_focus_can_arrive_on_child_after_initial_click_only(self):
        self.editor.HasKeyboardFocus = False
        child = Mock()
        child.GetParentControl.return_value = self.editor
        self.focus.side_effect = [None, child, None]
        qq._require_paste_target(None, "会话", wait_focus=True)
        self.assertGreater(self.clock.now, 0)
        elapsed = self.clock.now
        with self.assertRaisesRegex(qq.DraftChanged, "焦点"):
            qq._require_paste_target(None, "会话")
        self.assertEqual(self.clock.now, elapsed)

    def test_stop_during_focus_wait_and_switch_before_paste(self):
        self.editor.HasKeyboardFocus = False
        with self.assertRaises(qq.DesktopDeferred):
            qq._require_paste_target(None, "会话", wait_focus=True, cancelled=lambda: self.clock.now > 0)
        self.chat.return_value = "其他会话"
        with self.assertRaisesRegex(qq.DraftChanged, "切换"):
            qq._require_paste_target(None, "会话", wait_focus=True)
        self.front.return_value = False
        with self.assertRaisesRegex(qq.DraftChanged, "前台"):
            qq._require_paste_target(None, "会话")

    def test_click_fallback_uses_generic_control_and_never_commits_without_invoke(self):
        button = Mock(spec=qq.auto.Control)
        commit = Mock()
        with (patch.object(qq, "find", return_value=button), patch.object(qq, "wait_layout_stable"),
              patch.object(qq, "verify_supplier"), patch.object(qq, "human_click", return_value=False),
              patch.object(qq, "_verify_draft")):
            button.GetPattern.return_value = None
            with self.assertRaises(qq.DraftChanged):
                qq._click_send(None, "会话", "文字", "公司", expected_text="测试", before_send=commit)
            commit.assert_not_called()
            button.GetPattern.return_value = invoke = Mock()
            invoke.Invoke.return_value = False
            with self.assertRaises(SendUncertainError):
                qq._click_send(None, "会话", "文字", "公司", expected_text="测试", before_send=commit)
            commit.assert_called_once()
            invoke.Invoke.assert_called_once()

    def test_after_submit_false_empty_or_switch_means_uncertain(self):
        self.value.Value = "原草稿还在"
        with self.assertRaises(SendUncertainError):
            qq._confirm_submit(None, "会话", "文字")
        self.value.Value = ""
        self.chat.side_effect = ["会话", "其他会话", "其他会话"]
        with self.assertRaises(SendUncertainError):
            qq._confirm_submit(None, "会话", "文字")


class ResumeTests(IsolatedTest):
    def test_disappearing_or_unstable_title_never_passes(self):
        for sequence in (["新", None, None, "新", "新"], ["新", "旧", "旧", "旧", "旧"]):
            with (patch.object(qq, "time", FakeClock(0)), patch.object(qq, "current_chat_name", side_effect=sequence)):
                self.assertIsNone(qq.wait_chat_change(None, "旧", timeout=1.4))

    def test_same_chat_needs_foreground_and_matching_company_and_does_not_grant_browser_permission(self):
        clock = FakeClock(0)
        runner = Runner([])
        runner.ok_origins = set()
        with (patch.object(qq, "time", clock), patch.object(qq, "current_chat_name", return_value="已开会话"),
              patch.object(qq, "profile_company", return_value="示例芯片公司") as profile,
              patch.object(qq, "activate", return_value=True) as active,
              patch.object(icnet, "settle_origin", return_value="wpa.qq.com"),
              patch.object(icnet, "save_ok_origins") as save, patch.object(icnet, "qq_launch_error", return_value=None)):
            self.assertEqual(runner._await_qq_launch("示例芯片公司", launch=Mock(), dedicated=False), "已开会话")
            self.assertLess(clock.now, 3)
            save.assert_not_called()
            for foreground, company in ((False, "示例芯片公司"), (True, None), (True, "其他公司")):
                active.return_value, profile.return_value = foreground, company
                self.assertIsNone(qq.wait_chat_change(None, "已开会话", timeout=2, same_company="示例芯片公司"))

    def test_resume_keeps_original_number_or_pauses(self):
        task = Task(db.create_task("MODEL", 10), "MODEL", 10, "询价")
        original = {"uin": "12345"}
        other = {"uin": "23456"}
        row = {"company": "示例芯片公司", "qqs": [original]}
        sid = db.add_supplier(task.id, row)
        db.update_supplier(sid, status="waiting_search")
        runner = Runner([])
        with (patch.object(runner, "wait_rate_limit", return_value=True),
              patch.object(runner, "open_chat", side_effect=qq.DraftChanged("未发送")) as open_chat):
            runner.inquire(task, dict(row, qqs=[other, original]))
            self.assertEqual(open_chat.call_args.args[1]["qqs"], [original])
            runner = Runner([])
            with patch.object(runner, "open_chat") as missing:
                runner.inquire(task, dict(row, qqs=[other]))
                missing.assert_not_called()
                self.assertTrue(runner.stop_requested())
                self.assertEqual(db.supplier(sid)["qq_uin"], original["uin"])
                self.assertIsNone(db.supplier(sid)["sent_at"])
