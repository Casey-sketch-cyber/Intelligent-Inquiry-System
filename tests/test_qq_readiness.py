"""用替身验证 QQ 开始检查，不操作真实桌面或发送消息。"""
import unittest
from unittest.mock import Mock, patch

from inquiry import isolation, qq


class QQWindowDetectionTests(unittest.TestCase):
    def test_normal_geometry_identifies_a_minimized_main_window(self):
        def enumerate_windows(callback, context):
            for hwnd in (123, 456, 789):
                callback(hwnd, context)

        with patch.object(qq.win32gui, "EnumWindows", side_effect=enumerate_windows), \
             patch.object(qq.win32gui, "GetClassName", return_value="Chrome_WidgetWin_1"), \
             patch.object(qq.win32gui, "GetWindowText", return_value="QQ"), \
             patch.object(qq.win32gui, "IsWindowVisible", return_value=True), \
             patch.object(qq.win32process, "GetWindowThreadProcessId", side_effect=lambda hwnd: (1, hwnd)), \
             patch.object(qq, "exe_of", side_effect=lambda pid: r"D:\Apps\Edge.exe" if pid == 789 else r"D:\Apps\QQ.exe"), \
             patch.object(qq.win32gui, "IsIconic", side_effect=lambda hwnd: hwnd == 123), \
             patch.object(qq.win32gui, "GetWindowPlacement", return_value=(0, 0, None, None, (0, 0, 800, 600))), \
             patch.object(qq.win32gui, "GetWindowRect", return_value=(0, 0, 200, 100)):
            self.assertEqual(qq.main_window_status()["code"], "minimized")


class QQReadinessTests(unittest.TestCase):
    def setUp(self):
        self.hwnd = 123
        self.win = Mock(NativeWindowHandle=self.hwnd)
        self.candidates = self.enterContext(patch.object(qq, "_main_window_handles", return_value=[(self.hwnd, False)]))
        self.control = self.enterContext(patch.object(qq.auto, "ControlFromHandle", return_value=self.win))
        self.find = self.enterContext(patch.object(qq, "find", return_value=None))
        self.warm = self.enterContext(patch.object(qq, "warm_up", return_value=False))
        self.foreground = self.enterContext(patch.object(qq.win32gui, "GetForegroundWindow", return_value=456))
        self.restore = self.enterContext(patch.object(qq.win32gui, "ShowWindow"))
        self.renderers = self.enterContext(patch.object(qq.qq_accessibility, "renderer_handles", return_value=()))
        self.recovery = self.enterContext(patch.object(qq.qq_accessibility, "request_accessibility", return_value=False))
        self.enterContext(patch.object(isolation, "ENABLED", False))

    def assert_wait_reason(self, expected):
        with self.assertRaises(qq.MainWindowUnavailable) as error:
            qq.ready_main_window()
        self.assertEqual(error.exception.code, expected)

    def test_absent_or_minimized_has_distinct_status_without_opening_qq(self):
        for candidates, expected in (([], "not_found"), ([(self.hwnd, True)], "minimized")):
            with self.subTest(expected=expected):
                self.candidates.return_value = candidates
                status = qq.main_window_status()
                self.assertFalse(status["ok"])
                self.assertEqual(status["code"], expected)
                self.assert_wait_reason(expected)
        self.control.assert_not_called()
        self.warm.assert_not_called()
        self.restore.assert_not_called()

    def test_polling_only_checks_for_window(self):
        self.assertEqual(qq.main_window_status()["code"], "window_detected")
        self.control.assert_not_called()
        self.foreground.assert_not_called()
        self.restore.assert_not_called()

    def test_covering_qq_waits_until_user_brings_it_forward(self):
        self.assert_wait_reason("needs_foreground")
        self.warm.assert_called_once_with(self.win, 3)
        self.recovery.assert_not_called()

        self.foreground.return_value = self.hwnd
        self.find.return_value = object()
        self.assertIs(qq.ready_main_window(), self.win)
        self.warm.assert_called_once()
        self.restore.assert_not_called()

    def test_readable_background_window_needs_no_foreground_or_document_warm_up(self):
        self.find.return_value = object()
        self.assertIs(qq.ready_main_window(), self.win)
        self.foreground.assert_not_called()
        self.warm.assert_not_called()
        self.restore.assert_not_called()

    def test_foreground_with_no_conversations_is_distinct_from_unreadable_ui(self):
        self.foreground.return_value = self.hwnd
        self.warm.return_value = True
        self.assert_wait_reason("messages_unavailable")

        self.control.side_effect = OSError("控件仍不可用")
        self.assert_wait_reason("controls_unavailable")
        self.restore.assert_not_called()

    def test_initializing_accessibility_can_make_conversation_list_readable(self):
        self.warm.return_value = True
        self.find.side_effect = [None, object()]
        self.assertIs(qq.ready_main_window(), self.win)
        self.warm.assert_called_once_with(self.win, 3)

    def test_render_window_works_when_main_window_tree_is_unreadable(self):
        renderer = Mock(NativeWindowHandle=321)
        self.renderers.return_value = (321,)

        def control(hwnd):
            if hwnd == self.hwnd:
                raise OSError("主窗口控件不可读")
            return renderer

        self.control.side_effect = control
        self.find.side_effect = lambda surface, _name: object() if surface is renderer else None
        ready = qq.ready_main_window()
        self.assertEqual(ready.NativeWindowHandle, self.hwnd)
        self.assertIs(ready.content, renderer)
        ready.Control(searchDepth=3)
        ready.DocumentControl(searchDepth=3)
        renderer.Control.assert_called_once_with(searchDepth=3)
        renderer.DocumentControl.assert_called_once_with(searchDepth=3)
        self.recovery.assert_not_called()
        self.restore.assert_not_called()

    def test_native_recovery_rereads_controls_before_accepting_ready(self):
        self.foreground.return_value = self.hwnd
        self.recovery.return_value = True
        self.find.side_effect = [None, object()]
        self.assertIs(qq.ready_main_window(), self.win)
        self.recovery.assert_called_once_with(self.hwnd)

        self.find.side_effect = None
        self.assert_wait_reason("controls_unavailable")

    def test_passive_window_requests_no_native_wake_up(self):
        self.foreground.return_value = self.hwnd
        self.assertIsNone(qq.main_window())
        self.recovery.assert_not_called()

    def test_dedicated_worker_keeps_using_the_top_level_control(self):
        self.foreground.return_value = self.hwnd
        with patch.object(isolation, "ENABLED", True):
            self.assert_wait_reason("controls_unavailable")
        self.renderers.assert_not_called()
        self.recovery.assert_not_called()


if __name__ == "__main__":
    unittest.main()
