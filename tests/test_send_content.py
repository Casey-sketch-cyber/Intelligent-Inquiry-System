"""只使用假会话、假剪贴板，不读写本机剪贴板或发送真实按键。"""
import threading
import uuid
from unittest.mock import Mock, patch

from inquiry import clipboard, db, dispatch, isolation, jobs, qq, workbench
from inquiry.runner import Runner
from test_reliability import IsolatedTest


class MemoryClipboard:
    """只借用格式常量。写入时推进序号，以模拟用户或远程桌面在开锁后复制。"""

    error = OSError
    CF_UNICODETEXT, CF_TEXT, CF_OEMTEXT = 13, 1, 7
    CF_BITMAP, CF_DIB, CF_DIBV5, CF_LOCALE, CF_HDROP = 2, 8, 17, 16, 15
    HTML = 0xC002

    def __init__(self):
        self.contents = {self.CF_UNICODETEXT: "之前复制的内容", self.HTML: b"<b>test</b>\0"}
        self.sequence = 10
        self.opened = False

    def OpenClipboard(self):
        assert not self.opened
        self.opened = True

    def CloseClipboard(self):
        assert self.opened
        self.opened = False

    def GetClipboardSequenceNumber(self):
        return self.sequence

    def EnumClipboardFormats(self, fmt):
        assert self.opened
        order = [0, *self.contents, 0]
        return order[order.index(fmt) + 1]

    def GetClipboardFormatName(self, fmt):
        return "HTML Format" if fmt == self.HTML else "未知格式"

    def GetClipboardDataHandle(self, fmt):
        return fmt

    def GetClipboardData(self, fmt):
        assert self.opened
        return self.contents[fmt]

    GetGlobalMemory = GetClipboardData

    def EmptyClipboard(self):
        assert self.opened
        self.contents.clear()
        self.sequence += 1

    def SetClipboardData(self, fmt, data):
        assert self.opened
        self.contents[fmt] = data
        self.sequence += 1

    def SetClipboardText(self, data, fmt):
        self.SetClipboardData(fmt, data)

    def user_copy(self):
        assert not self.opened
        self.contents = {self.CF_UNICODETEXT: "刚刚复制的新内容"}
        self.sequence += 1


class ClipboardTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.clip = self.enterContext(patch.object(clipboard, "win", MemoryClipboard()))
        self.original = self.clip.contents.copy()
        self.keys = Mock()

    def test_restore_empty_and_image_clipboards(self):
        for original in ({}, {self.clip.CF_DIB: b"bitmap"}, self.original):
            with self.subTest(formats=list(original)):
                self.clip.contents = original.copy()
                def paste(version):
                    self.assertFalse(self.clip.opened)
                    self.assertEqual(self.clip.contents, {self.clip.CF_DIB: b"card"})
                    clipboard.check(version)

                restored = clipboard.paste(b"card", paste)
                self.assertEqual(self.clip.contents, original)
                clipboard.check(restored)

    def test_interrupted_paste_restores_data(self):
        self.keys.side_effect = qq.DesktopDeferred("已停止")
        with self.assertRaises(qq.DesktopDeferred):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.clip.contents, self.original)
        self.assertFalse(self.clip.opened)

    def test_replaced_before_paste_keeps_new_clipboard(self):
        close = self.clip.CloseClipboard
        def replace_on_unlock():
            close()
            if self.clip.contents.get(self.clip.CF_UNICODETEXT) == "询价":
                self.clip.user_copy()

        with patch.object(self.clip, "CloseClipboard", replace_on_unlock), self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.clip.contents, {self.clip.CF_UNICODETEXT: "刚刚复制的新内容"})
        self.keys.assert_not_called()

    def test_write_failure_rolls_back(self):
        put = self.clip.SetClipboardData

        def fail_write(fmt, data):
            if data == "询价":
                raise OSError()
            put(fmt, data)

        with patch.object(self.clip, "SetClipboardData", fail_write), self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.clip.contents, self.original)
        self.keys.assert_not_called()

    def test_truncated_clipboard_text_is_never_pasted(self):
        put = self.clip.SetClipboardData

        def truncate(fmt, data):
            put(fmt, "询" if data == "询价" else data)

        with patch.object(self.clip, "SetClipboardData", truncate), self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.clip.contents, self.original)
        self.keys.assert_not_called()

    def test_unknown_handle_format_never_cleared(self):
        for name in ("EmptyClipboard", "GetClipboardData", "GetClipboardDataHandle", "GetGlobalMemory"):
            self.enterContext(patch.object(self.clip, name, side_effect=AssertionError(name)))
        self.assertTrue(clipboard.formats_supported())
        for fmt in (14, 128, 0x200, 0xC310):
            with self.subTest(fmt=fmt):
                self.clip.contents = {**self.original, fmt: b"private"}
                self.assertFalse(clipboard.formats_supported())
                with self.assertRaises(clipboard.UnsupportedFormat) as raised:
                    clipboard.paste("询价", self.keys)
                self.assertEqual(raised.exception.sequence, 10)
                self.assertNotIn("private", str(raised.exception))
                self.assertFalse(self.clip.opened)
        self.assertEqual(self.clip.sequence, 10)
        self.keys.assert_not_called()

    def test_busy_clipboard_never_cleared(self):
        with patch.object(self.clip, "OpenClipboard", side_effect=OSError()), patch.object(clipboard.time, "sleep"), \
             self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.clip.sequence, 10)
        self.keys.assert_not_called()


class EditorReadTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.editor = Mock(ClassName="filled")
        self.text = Mock(ControlType=qq.auto.ControlType.TextControl, Name="ABC 100")
        self.walk = self.enterContext(patch.object(qq.auto, "WalkControl", return_value=[(self.text, 1)]))
        self.enterContext(patch.object(qq, "current_chat_name", return_value="会话"))
        self.enterContext(patch.object(qq, "editor_of", return_value=self.editor))

    def test_document_range_takes_precedence_over_partial_text_nodes(self):
        self.editor.GetPattern.return_value.DocumentRange.GetText.return_value = "ABC 100\r\n多出一行"
        with self.assertRaises(qq.DraftChanged):
            qq._verify_draft(None, "会话", "ABC 100")
        qq._verify_draft(None, "会话", "ABC 100\n多出一行")

    def test_value_pattern_when_text_pattern_unavailable(self):
        self.editor.GetPattern.side_effect = [None, Mock(Value="ABC 10 0")]
        with self.assertRaises(qq.DraftChanged):
            qq._verify_draft(None, "会话", "ABC 100")

    def test_text_only_fallback_preserves_spaces_and_refuses_images(self):
        self.editor.GetPattern.return_value = None
        self.assertEqual(qq.editor_text(self.editor), "ABC 100")
        self.walk.return_value.append((Mock(ControlType=qq.auto.ControlType.ImageControl), 1))
        with self.assertRaises(qq.DraftChanged):
            qq._verify_draft(None, "会话", "ABC 100")

    def test_unreadable_and_missing_editor_never_pass(self):
        self.editor.GetPattern.side_effect = RuntimeError("控件已销毁")
        with self.assertRaises(qq.DraftChanged):
            qq._verify_draft(None, "会话", "ABC 100")
        with patch.object(qq, "editor_of", return_value=None), self.assertRaises(qq.DraftChanged):
            qq._verify_draft(None, "会话", "ABC 100")

    def test_stop_during_final_button_position_check_never_clicks(self):
        win = Mock(NativeWindowHandle=1)
        rect = Mock(left=0, top=0, right=60, bottom=60)
        rect.width.return_value = rect.height.return_value = 60
        button = Mock(BoundingRectangle=rect)
        cancelled = Mock(return_value=False)

        def check_position(*args):
            cancelled.return_value = True
            return True

        with patch.object(qq, "require_assisted_foreground"), patch.object(qq, "pause"), \
             patch.object(qq, "_root_at", return_value=1), patch.object(qq.auto, "MoveTo"), \
             patch.object(qq, "activate", side_effect=check_position), self.assertRaises(qq.DesktopDeferred):
            qq.human_click(win, button, before_click=Mock(), cancelled=cancelled)
        qq.auto.Click.assert_not_called()


class SendContentTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.win = Mock()
        self.editor = Mock(ClassName="filled")
        self.editor.GetPattern.return_value = None
        self.button = Mock()
        self.source = "ABC 100 个"
        self.draft = self.source
        self.commit = Mock()
        self.clicks = []
        self.clip = self.enterContext(patch.object(clipboard, "win", MemoryClipboard()))
        self.keys = self.enterContext(patch.object(qq.auto, "SendKeys", side_effect=self.paste_text))
        self.modifiers = self.enterContext(patch.object(qq.win32api, "GetAsyncKeyState", return_value=0))
        self.enterContext(patch.object(qq, "_focus_editor"))
        self.focus = self.enterContext(patch.object(qq, "_editor_focused", return_value=True))
        self.enterContext(patch.object(qq, "activate", return_value=True))
        self.click = self.enterContext(patch.object(qq, "human_click", side_effect=self.click_button))
        for name in ("verify_supplier", "ensure_foreground", "require_assisted_foreground",
                     "wait_layout_stable", "pause"):
            self.enterContext(patch.object(qq, name))
        self.chat = self.enterContext(patch.object(qq, "current_chat_name", return_value="会话"))
        self.enterContext(patch.object(qq, "find", return_value=self.button))
        self.enterContext(patch.object(qq, "editor_of", return_value=self.editor))
        self.enterContext(patch.object(qq, "editor_text", side_effect=lambda _: self.draft))
        self.enterContext(patch.object(qq.time, "sleep"))
        self.enterContext(patch.object(qq.auto, "SetClipboardText", side_effect=AssertionError("禁止写入真实剪贴板")))

    def send(self):
        qq.send_text(self.win, self.source, "会话", company="公司", before_send=self.commit)

    def paste_text(self, keys, **kwargs):
        self.assertEqual(keys, "{Ctrl}v")
        self.assertFalse(self.clip.opened)
        self.draft = self.clip.contents[self.clip.CF_UNICODETEXT].replace("\n", "\r\n")
        self.pasted = self.draft
        self.editor.ClassName = "filled"

    def click_button(self, win, button, before_click, **kwargs):
        before_click()
        self.clicks.append(button)
        self.editor.ClassName = "is-empty"
        self.draft = ""
        return True

    def worker(self, *, special=True):
        self.editor.ClassName = "is-empty"
        self.draft = ""
        if special:
            self.clip.contents[0xC310] = b"private"
        for name, value in (("ENABLED", True), ("MODE", "worker"), ("ALLOW_SEND", True),
                            ("MANUAL", threading.Event()), ("DRAINING", threading.Event())):
            self.enterContext(patch.object(isolation, name, value))

    def type_events(self, events):
        self.assertFalse(self.clip.opened)
        self.assertEqual(len(events) % 2, 0)
        units = bytearray()
        for i, event in enumerate(events):
            key = event.union.ki
            self.assertEqual((event.type, key.wVk, key.dwFlags), (1, 0, 4 if i % 2 == 0 else 6))
            if i % 2:
                self.assertEqual(key.wScan, events[i - 1].union.ki.wScan)
            else:
                units.extend(key.wScan.to_bytes(2, "little"))
        self.draft = units.decode("utf-16-le")
        self.editor.ClassName = "filled"
        return len(events)

    def test_worker_types_literals_once_without_clipboard(self):
        self.worker()
        self.source = "测试 {Enter}{Ctrl}v+/% 1😀"
        original = self.clip.contents.copy()
        qq._send_unicode_events.side_effect = self.type_events
        with patch.object(clipboard, "win", None):
            self.send()
        qq._send_unicode_events.assert_called_once()
        self.keys.assert_not_called()
        self.assertEqual((self.clip.sequence, self.clip.contents), (10, original))
        self.commit.assert_called_once()
        self.assertEqual(self.clicks, [self.button])

    def test_text_uses_no_clipboard_even_when_plain_or_busy_and_changed(self):
        self.worker(special=False)
        # 即使两个控件都自称可写，也要触发编辑事件，且不能借用剪贴板。
        value = self.editor.GetPattern.return_value = Mock(IsReadOnly=False, Value="")
        qq._send_unicode_events.side_effect = self.type_events
        self.commit.side_effect = self.clip.user_copy
        with patch.object(clipboard, "win", None):
            self.send()
        self.assertEqual(self.clip.sequence, 11)
        self.assertEqual(self.clip.contents, {13: "刚刚复制的新内容"})
        self.assertEqual(self.clicks, [self.button])
        self.commit.assert_called_once()
        qq._send_unicode_events.assert_called_once()
        value.SetValue.assert_not_called()
        self.keys.assert_not_called()

    def test_initial_read_can_lag_but_must_match_twice(self):
        self.worker()
        qq._send_unicode_events.side_effect = self.type_events
        reads = iter(["", "ABC", self.source, self.source])
        def read(_):
            return next(reads, self.draft) if self.draft else ""

        with patch.object(qq, "editor_text", side_effect=read) as probe:
            self.send()
        self.assertGreaterEqual(probe.call_count, 6)
        qq._send_unicode_events.assert_called_once()
        self.assertEqual(self.clicks, [self.button])

    def test_delayed_nonempty_marker_only_waits_after_typing(self):
        self.worker()
        def lag(events):
            n = self.type_events(events)
            self.editor.ClassName = "is-empty"
            return n

        def refresh(_):
            if self.draft:
                self.editor.ClassName = "filled"

        qq._send_unicode_events.side_effect = lag
        with patch.object(qq.time, "sleep", side_effect=refresh):
            self.send()
        qq._send_unicode_events.assert_called_once()
        self.assertEqual(self.clicks, [self.button])

    def test_stop_while_waiting_for_editor_refresh_never_clicks(self):
        self.worker()
        stop = threading.Event()
        qq._send_unicode_events.side_effect = lambda events: len(events)
        with patch.object(qq.time, "sleep", side_effect=lambda _: stop.set()), \
             self.assertRaises(qq.DesktopDeferred):
            qq.send_text(self.win, self.source, "会话", company="公司", cancelled=stop.is_set,
                         before_send=self.commit)
        qq._send_unicode_events.assert_called_once()
        self.commit.assert_not_called()
        self.click.assert_not_called()

    def test_incomplete_or_edited_draft_never_allows_later_match(self):
        for readings in (["ABC"] * 21, [self.source, "ABC", self.source], ["新草稿", self.source]):
            with self.subTest(readings=readings), patch.object(qq, "editor_text", side_effect=readings), \
                 self.assertRaises(qq.DraftChanged):
                qq._wait_for_typed_draft(self.win, "会话", self.source, lambda: False)
        self.commit.assert_not_called()
        self.click.assert_not_called()

    def test_existing_draft_reports_only_difference_never_overwrites(self):
        self.worker()
        self.editor.ClassName = "filled"
        for actual, kind in ((self.source + "\n", "末尾多一个换行"), (self.source * 2, "正文重复"),
                             (self.source.replace(" ", "  "), "空白字符不同"), ("其他私密草稿", "内容不同")):
            self.draft = actual
            with self.subTest(kind=kind), self.assertRaisesRegex(qq.DraftChanged, "已有草稿") as ctx:
                self.send()
            self.assertIn(kind, str(ctx.exception))
            self.assertNotIn(self.source, str(ctx.exception))
            self.assertNotIn(self.draft, str(ctx.exception))
            self.assertEqual(self.draft, actual)
        qq._send_unicode_events.assert_not_called()
        self.keys.assert_not_called()
        self.commit.assert_not_called()

    def test_unconfirmed_input_never_retries_or_clicks(self):
        self.worker()
        for change in ("partial", "draft", "chat", "focus", "exception"):
            with self.subTest(change=change):
                self.editor.ClassName = "is-empty"
                self.draft = ""
                self.focus.return_value = True
                self.chat.return_value = "会话"
                self.clip.contents[0xC310] = b"private"
                def change_after_input(events):
                    n = self.type_events(events)
                    if change == "draft":
                        self.draft += "多余文字"
                    if change == "chat":
                        self.chat.return_value = "别的会话"
                    if change == "focus":
                        self.focus.return_value = False
                    if change == "exception":
                        raise OSError()
                    return n - 1 if change == "partial" else n

                qq._send_unicode_events.reset_mock()
                qq._send_unicode_events.side_effect = change_after_input
                with self.assertRaises(qq.DraftChanged):
                    self.send()
                qq._send_unicode_events.assert_called_once()
                self.assertTrue(self.draft)
                self.keys.assert_not_called()
                self.commit.assert_not_called()
                self.click.assert_not_called()

    def test_focus_lost_during_commit_prevents_click(self):
        self.worker()
        qq._send_unicode_events.side_effect = self.type_events
        self.commit.side_effect = lambda: setattr(self.focus, "return_value", False)
        with self.assertRaisesRegex(qq.DraftChanged, "焦点"):
            self.send()
        self.commit.assert_called_once()
        qq._send_unicode_events.assert_called_once()
        self.assertEqual(self.clicks, [])
        self.assertEqual(self.draft, self.source)

    def test_worker_checks_before_direct_input(self):
        self.worker()
        for change in ("shift", "manual", "draining", "readonly", "other_mode", "lost_focus"):
            with self.subTest(change=change):
                self.modifiers.return_value = 0x8000 if change == "shift" else 0
                if change == "lost_focus":
                    self.focus.side_effect = [True, True, False]
                with patch.object(isolation, "MODE", "vm" if change == "other_mode" else "worker"), \
                     patch.object(isolation, "ALLOW_SEND", change != "readonly"):
                    if change == "manual":
                        isolation.MANUAL.set()
                    if change == "draining":
                        isolation.DRAINING.set()
                    with self.assertRaises(qq.DesktopDeferred):
                        self.send()
                    isolation.MANUAL.clear()
                    isolation.DRAINING.clear()
                qq._send_unicode_events.assert_not_called()
        self.keys.assert_not_called()
        self.commit.assert_not_called()

    def test_stop_at_last_check_before_typing(self):
        self.worker()
        stop = threading.Event()
        self.modifiers.side_effect = lambda _: stop.set() or 0
        with self.assertRaises(qq.DesktopDeferred):
            qq.send_text(self.win, self.source, "会话", company="公司", cancelled=stop.is_set,
                         before_send=self.commit)
        self.assertTrue(stop.is_set())
        qq._send_unicode_events.assert_not_called()
        self.commit.assert_not_called()
        self.keys.assert_not_called()

    def test_worker_never_types_newlines_shortcuts_or_business_cards(self):
        self.worker()
        for data in ("一\r\n二", "一\t二", "一\u2028二", b"card"):
            with self.subTest(data=data), self.assertRaisesRegex(qq.DraftChanged, "记事本"):
                qq._paste_and_send(self.win, "会话", data, "图片" if isinstance(data, bytes) else "文字",
                                   "公司", before_send=self.commit)
        qq._send_unicode_events.assert_not_called()
        self.commit.assert_not_called()
        self.keys.assert_not_called()
        self.assertEqual(self.clip.sequence, 10)

    def test_worker_writes_multiline_once_with_writable_control(self):
        self.worker()
        self.source = "一\n二"
        value = Mock(IsReadOnly=False, Value="")
        self.editor.GetPattern.return_value = value
        self.button.GetPattern.return_value = None
        def fill(text):
            self.draft = text
            self.editor.ClassName = "filled"
            return True

        value.SetValue.side_effect = fill
        self.send()
        value.SetValue.assert_called_once_with(self.source)
        qq._send_unicode_events.assert_not_called()
        self.keys.assert_not_called()
        self.commit.assert_called_once()
        self.assertEqual(self.clip.sequence, 10)

    def test_paste_restores_text_and_html_before_commit(self):
        self.editor.ClassName = "is-empty"
        self.draft = ""
        self.source += "\n第二行"
        original = self.clip.contents.copy()
        self.commit.side_effect = lambda: self.assertEqual(self.clip.contents, original)
        self.send()
        self.keys.assert_called_once()
        self.commit.assert_called_once()
        self.assertEqual(self.clicks, [self.button])
        self.assertEqual(self.pasted, self.source.replace("\n", "\r\n"))
        self.assertEqual(self.draft, "")
        self.assertEqual(self.clip.contents, original)

    def test_focus_lost_while_preparing_paste(self):
        self.editor.ClassName = "is-empty"
        self.draft = ""
        original = self.clip.contents.copy()
        self.focus.side_effect = [True, False]
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.keys.assert_not_called()
        self.commit.assert_not_called()
        self.assertEqual(self.clip.contents, original)

    def test_user_copy_during_paste_keeps_new_content_and_draft(self):
        self.worker(special=False)
        self.source += "\n第二行"
        def copy(*args, **kwargs):
            self.paste_text(*args, **kwargs)
            self.clip.user_copy()

        self.keys.side_effect = copy
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.assertEqual(self.clip.contents, {self.clip.CF_UNICODETEXT: "刚刚复制的新内容"})
        self.assertEqual(self.draft, self.source.replace("\n", "\r\n"))
        qq._send_unicode_events.assert_not_called()
        self.click.assert_not_called()
        self.commit.assert_not_called()

    def test_user_copy_after_restore_blocks_click(self):
        self.editor.ClassName = "is-empty"
        self.draft = ""
        def copy(*args, **kwargs):
            self.clip.user_copy()
            return self.click_button(*args, **kwargs)

        self.click.side_effect = copy
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.assertEqual(self.clip.contents, {self.clip.CF_UNICODETEXT: "刚刚复制的新内容"})
        self.assertEqual(self.clicks, [])
        self.commit.assert_not_called()

    def test_edit_after_mouse_move_stops_before_click(self):
        def click(win, button, before_click, **kwargs):
            self.draft += "用户输入"
            before_click()
            self.clicks.append(button)
            self.editor.ClassName = "is-empty"
            return True

        with patch.object(qq, "human_click", side_effect=click), self.assertRaises(qq.DesktopDeferred):
            self.send()
        self.assertEqual(self.draft, self.source + "用户输入")
        self.assertEqual(self.clicks, [])
        self.commit.assert_not_called()

    def test_space_changes_in_existing_draft_are_significant(self):
        self.draft = "ABC 10 0 个"
        with patch.object(qq, "human_click") as click, self.assertRaises(qq.DesktopDeferred):
            self.send()
        click.assert_not_called()
        self.commit.assert_not_called()

    def test_background_rechecks_after_identity_check(self):
        self.editor.ClassName = "is-empty"
        self.draft = ""
        value = self.editor.GetPattern.return_value = Mock(IsReadOnly=False, Value="")
        def fill(text):
            self.draft = text
            self.editor.ClassName = "filled"

        def edit(*args, **kwargs):
            if self.draft:
                self.draft += "新增文字"

        value.SetValue.side_effect = fill
        invoke = self.button.GetPattern.return_value
        invoke.Invoke.side_effect = lambda: setattr(self.editor, "ClassName", "is-empty")
        with patch.object(qq, "verify_supplier", side_effect=edit), self.assertRaises(qq.DesktopDeferred):
            self.send()
        invoke.Invoke.assert_not_called()
        self.commit.assert_not_called()

    def test_background_stale_empty_flag_cannot_overwrite_user_text(self):
        self.editor.ClassName = "is-empty"
        value = self.editor.GetPattern.return_value = Mock(IsReadOnly=False, Value="用户的草稿")
        with self.assertRaises(qq.DraftChanged):
            self.send()
        value.SetValue.assert_not_called()
        self.button.GetPattern.return_value.Invoke.assert_not_called()

    def test_background_button_disappears_after_edit_never_uses_old_button(self):
        self.editor.GetPattern.return_value = Mock(IsReadOnly=False)
        with patch.object(qq, "find", side_effect=[self.button, None]), self.assertRaises(qq.DraftChanged):
            self.send()
        self.commit.assert_not_called()
        self.button.GetPattern.return_value.Invoke.assert_not_called()
        self.keys.assert_not_called()

    def test_foreground_stale_empty_flag_cannot_paste_over_user_text(self):
        self.editor.ClassName = "is-empty"
        self.draft = "已选中的用户草稿"
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.keys.assert_not_called()
        self.click.assert_not_called()
        self.assertEqual(self.clip.sequence, 10)

    def test_edit_while_recording_attempt_blocks_fallback_invoke(self):
        self.click.side_effect = None
        self.click.return_value = False
        self.commit.side_effect = lambda: setattr(self, "draft", "用户改动了内容")
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.commit.assert_called_once()
        self.button.GetPattern.return_value.Invoke.assert_not_called()
        self.assertEqual(self.draft, "用户改动了内容")

    def test_chat_changed_while_recording_attempt_blocks_click(self):
        self.commit.side_effect = lambda: setattr(self.chat, "return_value", "其他会话")
        with self.assertRaises(qq.DraftChanged):
            self.send()
        self.commit.assert_called_once()
        self.assertEqual(self.clicks, [])

    def test_card_requires_one_image_without_text(self):
        image = Mock(ControlType=qq.auto.ControlType.ImageControl)
        text = Mock(ControlType=qq.auto.ControlType.TextControl, Name="用户输入")
        with patch.object(qq.auto, "WalkControl") as walk:
            walk.return_value = [(image, 1)]
            qq._verify_draft(self.win, "会话", None)
            for controls in ([], [image, text], [image, image], [text]):
                walk.return_value = [(control, 1) for control in controls]
                with self.assertRaises(qq.DraftChanged):
                    qq._verify_draft(self.win, "会话", None)

    def test_job_with_edited_draft_waits_for_explicit_resume(self):
        item = jobs.submit({"request_id": uuid.uuid4().hex, "parts": [{"part": "ABC", "qty": 100}],
                            "template": "{part} {qty} 个"}, {})
        self.draft = "用户自己的草稿"
        def run(runner):
            runner.win = self.win
            runner.inquire(runner.tasks[0], {"company": "公司", "qqs": [{"uin": "12345"}]})

        with patch.object(Runner, "run", run), patch.object(Runner, "open_chat", return_value="会话"), \
             patch.object(Runner, "wait_rate_limit", return_value=True), patch.object(qq, "read_messages", return_value=[]):
            jobs.execute(item["id"])
        job = jobs.get(item["id"])
        self.assertEqual(job["status"], "stopped")
        self.assertIn("草稿", job["error"])
        self.assertNotIn(self.draft, job["error"])
        tid = item["task_ids"][0]
        self.assertEqual(db.suppliers(tid)[0]["status"], "waiting_desktop")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM send_attempt").fetchone()[0], 0)
        jobs.resume(item["id"])
        self.assertEqual(db.suppliers(tid)[0]["status"], "waiting_search")
        self.click.assert_not_called()
        self.keys.assert_not_called()

    def test_reply_with_edited_draft_never_retries_itself(self):
        _, _, sid, _ = self.fixture()
        item = workbench.queue_reply(sid, self.source, uuid.uuid4().hex)
        self.chat.return_value = item["chat_name"]
        self.draft = "回复里新增内容"
        with patch.object(qq, "open_recent", return_value=True), patch.object(qq, "verify_bound_history"):
            self.assertTrue(dispatch.process_one(self.win, {}))
            self.assertFalse(dispatch.process_one(self.win, {}))
        reply = workbench.outbox_for(sid)[0]
        self.assertEqual(reply["status"], "deferred")
        self.assertIn("草稿", reply["error"])
        self.click.assert_not_called()
        self.keys.assert_not_called()

    def test_card_conflict_does_not_repeat_confirmed_text(self):
        runner, task, _, _ = self.fixture()
        runner.card_image = "名片.jpg"
        row = {"company": "公司", "qqs": [{"uin": "67890"}]}
        with patch.object(runner, "open_chat", return_value="会话"), \
             patch.object(runner, "wait_rate_limit", return_value=True), \
             patch.object(qq, "read_messages", return_value=[]), patch.object(qq, "send_text") as send, \
             patch.object(qq, "send_image", side_effect=qq.DraftChanged("请核对草稿")):
            self.assertTrue(runner.inquire(task, row))
            self.assertTrue(runner.stop_requested())
            self.assertIn("文字询价已发", runner.pause_reason)
            self.assertFalse(runner.inquire(task, row))
        send.assert_called_once()
        record = next(s for s in db.suppliers(task.id) if s["company"] == "公司")
        self.assertEqual(record["status"], "sent")
        self.assertEqual(db.messages(record["id"], "out"), [task.text])
