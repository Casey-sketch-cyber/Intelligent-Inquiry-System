"""模拟还原时的 Windows 写入错误。只读取依赖的格式常量，不打开系统剪贴板。"""
import unittest
from unittest.mock import Mock, patch

import win32clipboard as native

from inquiry import clipboard


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock(spec=native)
        for name in dir(native):
            if name.startswith("CF_") or name == "error":
                setattr(self.api, name, getattr(native, name))
        self.enterContext(patch.object(clipboard, "win", self.api))
        self.enterContext(patch.object(clipboard.time, "sleep"))
        self.text, self.image = native.CF_UNICODETEXT, native.CF_DIB
        self.original = {self.image: b"image", self.text: "原文"}
        self.contents = self.original.copy()
        self.sequence = 100
        self.api.GetClipboardSequenceNumber.side_effect = lambda: self.sequence
        self.api.EnumClipboardFormats.side_effect = [*self.original, 0]
        self.api.GetClipboardData.side_effect = self.contents.__getitem__
        self.api.GetClipboardDataHandle.side_effect = lambda fmt: fmt
        self.api.GetGlobalMemory.side_effect = self.contents.__getitem__
        self.api.EmptyClipboard.side_effect = self.empty
        self.api.SetClipboardText.side_effect = lambda data, fmt: self.write(fmt, data)
        self.api.SetClipboardData.side_effect = self.write
        self.errors = {}
        self.keys = Mock()

    def empty(self):
        self.contents.clear()
        self.sequence += 1

    def write(self, fmt, data):
        self.assertEqual(self.api.OpenClipboard.call_count, self.api.CloseClipboard.call_count + 1)
        if self.errors.get(data, 0):
            self.errors[data] -= 1
            raise native.error(5, "SetClipboardData", "模拟写入失败")
        self.contents[fmt] = data
        self.sequence += 1

    def test_transient_restore_failure_does_not_clear_previous_formats_or_paste_twice(self):
        self.errors["原文"] = 1
        restored = clipboard.paste("询价", self.keys)
        self.assertEqual(self.contents, self.original)
        self.assertEqual(restored, self.sequence)
        self.keys.assert_called_once()
        self.assertEqual(self.api.OpenClipboard.call_count, 2)
        self.assertEqual(self.api.EmptyClipboard.call_count, 2)

    def test_persistent_failure_restores_remaining_formats_and_stops(self):
        self.errors[b"image"] = 10
        with self.assertRaisesRegex(clipboard.ClipboardConflict, "未能完整还原"):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.contents, {self.text: "原文"})
        self.assertEqual(self.api.SetClipboardData.call_count, 3)
        self.keys.assert_called_once()

    def test_failed_temporary_write_also_protects_original(self):
        self.errors = {"询价": 1, "原文": 1}
        with self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", self.keys)
        self.assertEqual(self.contents, self.original)
        self.keys.assert_not_called()

    def test_external_copy_skips_restore_entirely(self):
        def copy(_):
            self.empty()
            self.contents[self.text] = "新内容"

        with self.assertRaises(clipboard.ClipboardConflict):
            clipboard.paste("询价", copy)
        self.assertEqual(self.contents, {self.text: "新内容"})
        self.assertEqual(self.api.EmptyClipboard.call_count, 1)
