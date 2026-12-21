"""离线验证工作机小补丁，使用临时安装目录和本地文件锁。"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from inquiry import qq, runtime
from tools import qq_launch_patch as repair
from ui import service


class QQLaunchPatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "update"
        self.source = self.root / "inquiry"
        for path in (self.folder, self.source, self.root / "data"):
            path.mkdir()
        self.old, self.new = b"version = 1", b"version = 2"
        hashes = tuple(hashlib.sha256(x).hexdigest() for x in (self.old, self.new))
        files = {name: hashes for name in repair.FILES}
        for name in files:
            (self.source / name).write_bytes(self.old)
            (self.folder / name).write_bytes(self.new)
        override = patch.object(repair, "FILES", files)
        override.start()
        self.addCleanup(override.stop)
        self.ready = dict(service_pid=12, manual=True, manual_ready=True, running=False,
                          trial_running=False, committing=False, stopping=False)
        self.locked = dict(self.ready, running=True, manual_ready=False)

    def apply(self, first=None, second=None):
        call = Mock(side_effect=[first or self.ready, second or self.locked])
        return repair.install(self.root, self.folder, call)

    def assert_installed(self, data):
        for name in repair.FILES:
            self.assertEqual((self.source / name).read_bytes(), data)
        self.assertEqual(list(self.source.glob("*.tmp")), [])

    def test_backup_preserves_original_and_rerun_is_idempotent(self):
        backup = self.apply()
        self.assert_installed(self.new)
        for name in repair.FILES:
            self.assertEqual((backup / name).read_bytes(), self.old)
        self.assertIsNone(self.apply())
        self.assertEqual(list(backup.parent.iterdir()), [backup])

    def test_busy_or_changed_service_never_updates(self):
        for key in self.ready:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.apply(first=self.ready | {key: not self.ready[key]})
        for key in ("manual", "service_pid", "stopping", "trial_running", "committing"):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.apply(second=self.locked | {key: not self.locked[key]})
        with service.acquire_lock(self.root / "data/runner.lock"), self.assertRaises(RuntimeError):
            self.apply()
        self.assert_installed(self.old)

    def test_rejects_unknown_source_and_damaged_payload_before_writing(self):
        target = self.source / "runner.py"
        target.write_bytes(b"custom")
        with self.assertRaisesRegex(RuntimeError, "版本不符"):
            self.apply()
        self.assertEqual(target.read_bytes(), b"custom")
        self.assertEqual((self.source / "icnet.py").read_bytes(), self.old)
        target.write_bytes(self.old)
        (self.folder / "runner.py").write_bytes(b"broken")
        with self.assertRaisesRegex(RuntimeError, "校验失败"):
            self.apply()
        self.assert_installed(self.old)

    def test_intermediate_version_is_accepted_and_current_files_are_untouched(self):
        middle = b"version = 1.5"
        runner = self.source / "runner.py"
        runner.write_bytes(middle)
        other = self.source / "icnet.py"
        other.write_bytes(self.new)
        original, new = repair.FILES["runner.py"]
        repair.FILES["runner.py"] = (original, hashlib.sha256(middle).hexdigest(), new)
        backup = self.apply()
        self.assertEqual((backup / runner.name).read_bytes(), middle)
        self.assertFalse((backup / other.name).exists())
        self.assert_installed(self.new)

    def test_readonly_check_requires_installed_patch_and_never_pastes_or_logs_contact(self):
        call = Mock(return_value=self.ready)
        with self.assertRaisesRegex(RuntimeError, "先运行"):
            repair.check_editor(self.root, call)
        self.apply()
        with (patch.object(repair.time, "sleep"), patch("builtins.print") as output,
              patch.object(qq, "passive_main_window", return_value=object()),
              patch.object(qq, "current_chat_name", return_value="私有名称"),
              patch.object(qq, "_require_paste_target") as guard, patch.object(qq.clipboard, "paste") as paste,
              patch.object(qq.clipboard, "formats_supported", return_value=False) as formats,
              patch.object(qq, "send_text") as send):
            self.assertIsNone(repair.check_editor(self.root, call))
            guard.assert_called_once()
            self.assertIn("记事本", str(output.call_args_list))
            formats.side_effect = qq.clipboard.ClipboardConflict("剪贴板被占用")
            self.assertIn("剪贴板被占用", repair.check_editor(self.root, call))
            guard.side_effect = qq.DraftChanged("焦点未就绪")
            self.assertIn("焦点未就绪", repair.check_editor(self.root, call))
            self.assertNotIn("私有名称", str(output.call_args_list))
            paste.assert_not_called()
            send.assert_not_called()

    def test_final_replace_failure_restores_all_earlier_files(self):
        replace = repair.replace_file

        def deny_last(path, data):
            if path.name == "runner.py":
                raise PermissionError()
            replace(path, data)

        with patch.object(repair, "replace_file", side_effect=deny_last), \
                self.assertRaisesRegex(RuntimeError, "原程序已保留"):
            self.apply()
        self.assert_installed(self.old)
        self.apply()
        self.assert_installed(self.new)
