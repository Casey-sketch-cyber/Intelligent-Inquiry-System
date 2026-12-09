"""单机网页唤起和 QQ 实际输入使用各自的前台条件；测试不操作桌面。"""
import unittest
from unittest.mock import Mock, patch

import win32gui
import win32process

from inquiry import browser, isolation, qq
from ui import service


RESULT = "https://www.ic.net.cn/search/MODEL-Q1.html"


class InquiryWindowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(win32gui, "GetClassName", return_value="Chrome_WidgetWin_1"))
        self.enterContext(patch.object(win32gui, "IsIconic", return_value=False))
        self.enterContext(patch.object(win32gui, "IsWindowVisible", return_value=True))
        self.enterContext(patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 21)))
        self.arguments = self.enterContext(patch.object(browser, "_edge_arguments", return_value=[
            "msedge.exe", f"--user-data-dir={browser.PROFILE_DIR}", f"--remote-debugging-port={browser.CDP_PORT}"]))
        self.address = self.enterContext(patch.object(browser, "_edge_address", return_value=RESULT))

    def test_search_requires_the_dedicated_profile_and_its_visible_result(self):
        self.assertTrue(browser.is_inquiry_window(567, RESULT))
        self.address.return_value = RESULT.replace("https://", "")
        self.assertTrue(browser.is_inquiry_window(567, RESULT))
        self.address.return_value = RESULT + "?page=2"
        self.assertFalse(browser.is_inquiry_window(567, RESULT))
        self.address.return_value = RESULT
        self.assertFalse(browser.is_inquiry_window(567, RESULT.replace("ic.net.cn", "ic.net.cn.example")))
        self.arguments.return_value = ["msedge.exe", "--user-data-dir=D:/personal", "--remote-debugging-port=9333"]
        self.assertFalse(browser.is_inquiry_window(567, RESULT))

    def test_workbench_requires_own_profile_app_window_and_active_service(self):
        url = "http://127.0.0.1:8765/"
        self.arguments.return_value = ["msedge.exe", f"--user-data-dir={browser.DATA_DIR / 'ui_edge_profile'}",
                                       f"--app={url}"]
        with patch.object(win32gui, "GetWindowText", return_value="运行日志 · 天芯智能询价系统") as title, \
             patch.object(service, "existing_url", return_value=url) as active:
            self.assertTrue(browser.is_inquiry_window(567, RESULT))
            active.return_value = "http://127.0.0.1:9000/"
            self.assertFalse(browser.is_inquiry_window(567, RESULT))
            active.return_value = url
            title.return_value = "另一个网页 - Microsoft Edge"
            self.assertFalse(browser.is_inquiry_window(567, RESULT))


class QQLaunchPermissionTests(unittest.TestCase):
    def setUp(self):
        self.win = Mock(NativeWindowHandle=123)
        self.page = Mock(url=RESULT)
        self.enterContext(patch.object(isolation, "ENABLED", False))
        self.enterContext(patch.object(qq, "FOREGROUND_ASSIST", True))
        self.enterContext(patch.object(win32gui, "IsWindow", return_value=True))
        self.minimized = self.enterContext(patch.object(win32gui, "IsIconic", return_value=False))
        self.foreground = self.enterContext(patch.object(win32gui, "GetForegroundWindow", return_value=567))
        self.owned = self.enterContext(patch.object(browser, "is_inquiry_window", return_value=True))

    def test_browser_can_open_chat_but_cannot_receive_qq_input(self):
        qq.require_qq_launch_allowed(self.win, self.page)
        with self.assertRaisesRegex(qq.DesktopDeferred, "已开启"):
            qq.require_assisted_foreground(self.win)
        self.foreground.return_value = self.win.NativeWindowHandle
        qq.require_assisted_foreground(self.win)
        qq.require_qq_launch_allowed(self.win, self.page)
        self.owned.assert_called_once_with(567, RESULT)

    def test_wrong_window_or_switch_during_browser_check_defers(self):
        self.owned.return_value = False
        with self.assertRaisesRegex(qq.DesktopDeferred, "已开启"):
            qq.require_qq_launch_allowed(self.win, self.page)
        self.owned.return_value = True
        self.foreground.side_effect = [567, 890]
        with self.assertRaisesRegex(qq.DesktopDeferred, "等待打开"):
            qq.require_qq_launch_allowed(self.win, self.page)

    def test_disabled_and_minimized_report_the_actual_condition(self):
        with patch.object(qq, "FOREGROUND_ASSIST", False):
            with self.assertRaisesRegex(qq.DesktopDeferred, "未开启"):
                qq.require_qq_launch_allowed(self.win, self.page)
        self.minimized.return_value = True
        with self.assertRaisesRegex(qq.DesktopDeferred, "已最小化"):
            qq.require_qq_launch_allowed(self.win, self.page)
        self.owned.assert_not_called()
