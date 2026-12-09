"""只用替身验证 QQ 的原生无障碍请求和目标边界。"""

import threading
import unittest
from unittest.mock import Mock, patch

from inquiry import qq, qq_accessibility as accessibility


class RendererDetectionTests(unittest.TestCase):
    def test_accepts_only_visible_same_process_child_of_verified_qq(self):
        def enumerate_children(hwnd, callback, context):
            self.assertEqual(hwnd, 100)
            for child in (101, 102, 103, 104, 105):
                callback(child, context)

        classes = {100: "Chrome_WidgetWin_1", 105: "Button"}
        with patch.object(qq, "exe_of", return_value=r"D:\Apps\QQ.exe"), \
             patch.object(accessibility.win32gui, "GetClassName", side_effect=lambda hwnd: classes.get(hwnd, accessibility._RENDERER_CLASS)), \
             patch.object(accessibility.win32gui, "GetAncestor", side_effect=lambda hwnd, _mode: 999 if hwnd == 104 else 100), \
             patch.object(accessibility.win32gui, "IsWindowVisible", side_effect=lambda hwnd: hwnd != 103), \
             patch.object(accessibility.win32gui, "IsIconic", return_value=False), \
             patch.object(accessibility.win32process, "GetWindowThreadProcessId", side_effect=lambda hwnd: (2, 30 if hwnd == 102 else 10)), \
             patch.object(accessibility.win32gui, "EnumChildWindows", side_effect=enumerate_children):
            self.assertEqual(accessibility.renderer_handles(100), (101,))

    def test_non_qq_window_is_excluded_before_enumeration(self):
        with patch.object(qq, "exe_of", return_value=r"D:\Apps\Edge.exe"), \
             patch.object(accessibility.win32gui, "GetClassName", return_value="Chrome_WidgetWin_1"), \
             patch.object(accessibility.win32gui, "GetAncestor", return_value=100), \
             patch.object(accessibility.win32gui, "IsWindowVisible", return_value=True), \
             patch.object(accessibility.win32gui, "IsIconic", return_value=False), \
             patch.object(accessibility.win32process, "GetWindowThreadProcessId", return_value=(2, 10)), \
             patch.object(accessibility.win32gui, "EnumChildWindows") as enumerate_children:
            self.assertEqual(accessibility.renderer_handles(100), ())
        enumerate_children.assert_not_called()


class AccessibilityRequestTests(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.enterContext(patch.object(accessibility, "_request_lock", self.lock))
        self.enterContext(patch.object(accessibility, "_last_request", float("-inf")))
        self.foreground = self.enterContext(patch.object(accessibility.win32gui, "GetForegroundWindow", return_value=100))
        self.pid = self.enterContext(patch.object(accessibility, "_qq_pid", return_value=10))

    def test_rechecks_foreground_and_owner_before_each_request(self):
        self.foreground.side_effect = [100, 100, 300]
        with patch.object(accessibility, "_renderer_handles", return_value=(101, 102)), \
             patch.object(accessibility, "_is_renderer", return_value=True), \
             patch.object(accessibility, "_request_client_accessibility", return_value=True) as native, \
             patch.object(accessibility, "CoInitialize") as initialize, \
             patch.object(accessibility, "CoUninitialize") as uninitialize:
            self.assertTrue(accessibility.request_accessibility(100))
        native.assert_called_once_with(101)
        initialize.assert_called_once()
        uninitialize.assert_called_once()

    def test_reused_root_handle_cannot_request_renderer(self):
        self.pid.side_effect = [10, 20]
        with patch.object(accessibility, "_renderer_handles", return_value=(101,)), \
             patch.object(accessibility, "_request_client_accessibility") as native, \
             patch.object(accessibility, "CoInitialize"), patch.object(accessibility, "CoUninitialize"):
            self.assertFalse(accessibility.request_accessibility(100))
        native.assert_not_called()

    def test_probe_times_out_without_accumulating_workers(self):
        entered = threading.Event()
        unblock = threading.Event()

        def stalled_request(*_):
            entered.set()
            unblock.wait(3)
            return True

        with patch.object(accessibility, "_REQUEST_WAIT", 0.01), \
             patch.object(accessibility, "_wake_renderers", side_effect=stalled_request) as wake:
            try:
                self.assertFalse(accessibility.request_accessibility(100))
                self.assertTrue(entered.wait(1))
                self.assertFalse(accessibility.request_accessibility(100))
                self.assertTrue(self.lock.locked())
                wake.assert_called_once_with(100, 10)
            finally:
                unblock.set()
                self.assertTrue(self.lock.acquire(timeout=1))
                self.lock.release()
            self.assertFalse(accessibility.request_accessibility(100))
            wake.assert_called_once()

    def test_background_does_not_query_or_start_a_probe(self):
        self.foreground.return_value = 300
        with patch.object(accessibility, "_wake_renderers") as wake:
            self.assertFalse(accessibility.request_accessibility(100))
        wake.assert_not_called()
        self.pid.assert_not_called()

    def test_msaa_call_uses_client_object_and_requested_window(self):
        method = Mock(return_value=-2147024809)
        with patch.object(accessibility.ctypes, "WinDLL", return_value=Mock(AccessibleObjectFromWindow=method)):
            self.assertFalse(accessibility._request_client_accessibility(101))
        self.assertEqual(method.call_args.args[:2], (101, 0xFFFFFFFC))


if __name__ == "__main__":
    unittest.main()
